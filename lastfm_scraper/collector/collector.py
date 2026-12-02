"""Resumable collection runs.

A run is a list of steps (profile, scrobbles, loved, charts, reports, tags). Each
step walks pages and commits after every page together with its checkpoint, so a
run can stop at any point (CAPTCHA, stop request, crash) and resume at the page
that was not yet stored.

Modes:
* ``full``        – the whole scrobble history, walked in calendar-year windows
                    (newest first). Past windows don't shift while new plays arrive.
* ``incremental`` – library pages from the newest down to the sync watermark (the point
                    the last completed scrobble sync reached). Falls back to ``full``
                    when no sync has completed yet.

On an access challenge (CAPTCHA, block, cooldown, ...) the run is *paused*: the event
is recorded, the checkpoint kept, and nothing is retried until someone resumes it.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import traceback
from collections.abc import Callable
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper.collector import urls
from lastfm_scraper.collector.fetcher import AccessChallengeError, Fetcher, FetchError
from lastfm_scraper.config import Settings, get_settings
from lastfm_scraper.db import ChartSnapshot, CollectionEvent, CollectionRun, User, utcnow
from lastfm_scraper.ingest import Ingestor
from lastfm_scraper.scraper.parsers import (
    ParseError,
    ReportUnavailable,
    parse_library,
    parse_listening_report,
    parse_loved,
    parse_profile,
    parse_tags,
    parse_top_albums,
    parse_top_artists,
    parse_top_tracks,
)
from lastfm_scraper.scraper.parsers.common import zone

log = logging.getLogger(__name__)

ALL_STEPS = ("profile", "scrobbles", "loved", "charts", "reports", "tags")
MODES = ("full", "incremental")
RESUMABLE = ("paused", "stopped", "failed")
_CHART_PARSERS = {"artists": parse_top_artists, "albums": parse_top_albums, "tracks": parse_top_tracks}
_EARLIEST_YEAR = 2002   # Last.fm launched in 2002


class CollectionAnomaly(RuntimeError):
    """The site served something that would make the walk skip data; fail (resumable) instead."""


class StopRequested(Exception):
    pass


class BudgetExhausted(Exception):
    pass


class RunContext:
    """What a step handler gets: DB session, ingestor, fetch helper, and its checkpoint state."""

    def __init__(self, collector: Collector, session: Session, run: CollectionRun) -> None:
        self.c = collector
        self.s = session
        self.run = run
        self.ing = Ingestor(session)
        self.user: User = run.user
        self.step: str = run.current_step or ""
        self.state: dict[str, Any] = dict(run.checkpoint.get("state") or {})
        self._stats: dict[str, dict] = {k: dict(v) for k, v in (run.stats or {}).items()}

    @property
    def tz(self) -> tzinfo:
        """The user's Last.fm timezone: fallback for pages missing their timezone footer."""
        return zone(self.user.timezone) or timezone.utc

    # -- fetching -----------------------------------------------------------

    def fetch(self, page_url: str, parser: Callable[..., Any], /, **parser_kwargs: Any) -> Any:
        """Fetch one page (honouring stop requests and the page budget) and parse it."""
        self.c.check_stop()
        budget = self.c.settings.max_pages_per_run
        if budget is not None and self.run.pages_fetched >= budget:
            raise BudgetExhausted(f"page budget of {budget} reached")
        log.info("[run %s] %s: GET %s", self.run.id, self.step, page_url)
        html = self._fetch_with_retries(page_url)
        self.run.pages_fetched += 1
        try:
            return parser(html, **parser_kwargs)
        except ReportUnavailable:
            raise
        except ParseError as exc:
            # Usually a one-off bad load (seen once in ~50 library pages); the same URL parsed
            # fine moments later. Keep the bad HTML for diagnosis and load the page once more.
            dump = self._dump_unparsed(page_url, html)
            log.warning("[run %s] unparseable page (%s); loading it once more", self.run.id, exc)
            self.event("parse_retry", f"{exc} — loading the page once more", level="warning", url=page_url,
                       data={"dump": str(dump) if dump else None})
            self.s.commit()
            self.c.check_stop()
            html = self._fetch_with_retries(page_url)
            self.run.pages_fetched += 1
            return parser(html, **parser_kwargs)

    def _dump_unparsed(self, page_url: str, html: str) -> Path | None:
        directory = self.c.settings.debug_dump_dir
        if directory is None:
            return None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{int(time.time())}-unparsed-{re.sub(r'[^A-Za-z0-9]+', '_', page_url)[:120]}.html"
            path.write_text(html, encoding="utf-8")
            return path
        except OSError:
            log.exception("could not save the unparseable page")
            return None

    def _fetch_with_retries(self, page_url: str) -> str:
        """Retry transient failures (browser crash, network) with backoff. Access challenges
        (AccessChallengeError) are never retried: they propagate and pause the run."""
        settings = self.c.settings
        attempt = 0
        while True:
            try:
                return self.c.fetcher.fetch(page_url)
            except FetchError as exc:
                attempt += 1
                if attempt > settings.fetch_retries:
                    raise
                wait = settings.fetch_retry_backoff * attempt
                log.warning("[run %s] fetch failed (%s); retry %d/%d in %.0fs", self.run.id, exc, attempt,
                            settings.fetch_retries, wait)
                self.event("fetch_retry", f"{exc} — retry {attempt}/{settings.fetch_retries} in {wait:.0f}s",
                           level="warning", url=page_url)
                self.s.commit()   # the retry notice is visible while we wait
                if self.c.stop_event.wait(wait):
                    raise StopRequested() from None

    # -- bookkeeping ------------------------------------------------------------

    def stat(self, **values: int) -> None:
        """Add to this step's counters (e.g. pages, inserted, existing)."""
        bucket = self._stats.setdefault(self.step, {})
        for k, v in values.items():
            bucket[k] = bucket.get(k, 0) + v

    def event(self, kind: str, message: str, *, level: str = "info", url: str | None = None,
              data: dict | None = None) -> None:
        self.s.add(CollectionEvent(run_id=self.run.id, kind=kind, level=level, step=self.step or None,
                                   url=url, message=message, data=data))

    def save(self) -> None:
        """Commit the page's data together with the checkpoint that points past it."""
        self.run.checkpoint = {**self.run.checkpoint, "state": dict(self.state)}
        self.run.stats = {k: dict(v) for k, v in self._stats.items()}
        self.s.commit()


class Collector:
    def __init__(self, session_factory: sessionmaker[Session], fetcher: Fetcher | None,
                 settings: Settings | None = None, stop_event: threading.Event | None = None) -> None:
        self.session_factory = session_factory
        self.fetcher = fetcher
        self.settings = settings or get_settings()
        self.stop_event = stop_event or threading.Event()

    def check_stop(self) -> None:
        if self.stop_event.is_set():
            raise StopRequested()

    # ------------------------------------------------------------------ run lifecycle

    def create_run(self, username: str, mode: str = "incremental", steps: list[str] | None = None) -> int:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        steps = list(steps or self.settings.collect_steps)
        unknown = [s for s in steps if s not in ALL_STEPS]
        if unknown:
            raise ValueError(f"unknown steps {unknown}; choose from {ALL_STEPS}")
        with self.session_factory() as s:
            user = Ingestor(s).get_or_create_user(username)
            run = CollectionRun(user_id=user.id, mode=mode, status="pending", steps=steps,
                                checkpoint={"step_index": 0, "state": {}}, stats={})
            s.add(run)
            s.flush()
            s.add(CollectionEvent(run_id=run.id, kind="run_created", message=f"{mode} run for {username}: {steps}"))
            s.commit()
            return run.id

    def run(self, run_id: int) -> str:
        """Execute (or resume) a run until it completes, pauses, stops or fails. Returns the status."""
        with self.session_factory() as s:
            run = s.get(CollectionRun, run_id)
            if run is None:
                raise ValueError(f"no run {run_id}")
            if run.status not in ("pending",) + RESUMABLE:
                raise ValueError(f"run {run_id} is {run.status}; only pending/{'/'.join(RESUMABLE)} runs can run")
            resumed = run.status != "pending"
            run.status = "running"
            run.pause_reason = None
            run.error = None
            run.started_at = run.started_at or utcnow()
            s.add(CollectionEvent(run_id=run.id, kind="run_resumed" if resumed else "run_started",
                                  message=f"{'resuming' if resumed else 'starting'} at step "
                                          f"{run.checkpoint.get('step_index', 0)} of {run.steps}"))
            s.commit()
            log.info("Run %s (%s, %s) %s", run.id, run.user.username, run.mode, "resumed" if resumed else "started")
            return self._execute(s, run)

    def _execute(self, s: Session, run: CollectionRun) -> str:
        ctx = RunContext(self, s, run)
        try:
            idx = int(run.checkpoint.get("step_index", 0))
            while idx < len(run.steps):
                step = run.steps[idx]
                ctx.step = run.current_step = step
                if not ctx.state:
                    ctx.event("step_started", f"step {step} started")
                    s.commit()
                getattr(self, f"_step_{step}")(ctx)
                ctx.event("step_completed", f"step {step} completed", data=ctx._stats.get(step))
                idx += 1
                ctx.state = {}
                run.checkpoint = {"step_index": idx, "state": {}}
                ctx.save()
            run.status = "completed"
            run.current_step = None
            run.finished_at = utcnow()
            ctx.user.last_collected_at = run.finished_at
            ctx.event("run_completed", f"completed after {run.pages_fetched} pages", data=run.stats)
            s.commit()
            log.info("Run %s completed (%d pages)", run.id, run.pages_fetched)
        except AccessChallengeError as exc:
            self._halt(s, run, "paused", exc.kind, str(exc), url=exc.url, level="warning",
                       reason=f"{exc.kind}: {exc}")
        except BudgetExhausted as exc:
            self._halt(s, run, "paused", "budget", str(exc), reason=str(exc))
        except StopRequested:
            self._halt(s, run, "stopped", "run_stopped", "stop requested", reason="stop requested")
        except Exception as exc:  # noqa: BLE001 - recorded and surfaced via status
            log.exception("Run %s failed", run.id)
            self._halt(s, run, "failed", "error", f"{type(exc).__name__}: {exc}", level="error",
                       error=f"{type(exc).__name__}: {exc}", data={"traceback": traceback.format_exc()[-4000:]})
        return run.status

    def _halt(self, s: Session, run: CollectionRun, status: str, kind: str, message: str, *,
              url: str | None = None, level: str = "info", reason: str | None = None,
              error: str | None = None, data: dict | None = None) -> None:
        """Drop the half-processed page, keep the last committed checkpoint, record why we stopped.

        If the run's own session is unusable (e.g. the database errored mid-commit), a fresh
        session is used; if even that fails the run stays 'running' and is recovered as
        'stopped' by the manager/next startup."""
        run_id, step = run.id, run.current_step
        for attempt in ("same session", "fresh session"):
            session = s if attempt == "same session" else self.session_factory()
            try:
                session.rollback()
                fresh = session.get(CollectionRun, run_id)
                fresh.status = status
                fresh.pause_reason = reason if status != "failed" else None
                fresh.error = error
                session.add(CollectionEvent(run_id=run_id, kind=kind, level=level, step=step, url=url,
                                            message=message, data=data))
                session.commit()
                run.status = status
                log.warning("Run %s %s at step %s: %s", run_id, status, step, message)
                return
            except Exception:  # noqa: BLE001
                log.exception("Could not record run %s as %s (%s)", run_id, status, attempt)
            finally:
                if session is not s:
                    session.close()
        run.status = status

    # ------------------------------------------------------------------ steps

    def _step_profile(self, ctx: RunContext) -> None:
        profile = ctx.fetch(urls.profile(ctx.user.username, self.settings.base_url), parse_profile)
        _, result = ctx.ing.ingest_profile(profile, run_id=ctx.run.id)
        ctx.stat(pages=1, inserted=result.inserted, existing=result.existing)
        ctx.save()

    def _step_scrobbles(self, ctx: RunContext) -> None:
        mode = ctx.state.get("mode") or ctx.run.mode
        if mode == "incremental" and "since" not in ctx.state:
            since = ctx.user.scrobbles_synced_through
            if since is None:
                ctx.event("info", "no completed scrobble sync yet: collecting the full history")
                mode = "full"
            else:
                ctx.state.update(mode="incremental", since=since.isoformat(), page=1)
        if mode == "full":
            self._scrobbles_full(ctx)
        else:
            self._scrobbles_incremental(ctx)
        self._finish_scrobbles(ctx)

    def _scrobbles_full(self, ctx: RunContext) -> None:
        """Walk the library in calendar-year windows, newest first, every page of every window."""
        st = ctx.state
        if "windows" not in st:
            since = ctx.user.scrobbling_since
            first_year = since.year if since else _EARLIEST_YEAR
            this_year = datetime.now(ctx.tz).year
            # The current year's `to` is Dec 31 so plays made during the run land in it.
            windows = [[f"{y}-01-01", f"{y}-12-31"] for y in range(this_year, first_year - 1, -1)]
            if first_year > _EARLIEST_YEAR:
                # Plays can be timestamped before the account existed (imports): one catch-all window.
                windows.append([f"{_EARLIEST_YEAR}-01-01", f"{first_year - 1}-12-31"])
            st.update(mode="full", windows=windows, wi=0, page=1, win={})
        today = datetime.now(ctx.tz).date()
        while st["wi"] < len(st["windows"]):
            start, end = st["windows"][st["wi"]]
            url = urls.library(ctx.user.username, st["page"], date.fromisoformat(start), date.fromisoformat(end),
                               self.settings.base_url)
            page = ctx.fetch(url, parse_library, url=url, tz=ctx.tz)
            outcome = self._scrobble_page(ctx, page, label=f"{start[:4]}" if start[:4] == end[:4] else f"{start}..{end}",
                                          stable=date.fromisoformat(end) < today, verify=True)
            if outcome == "next":
                st["page"] += 1
            elif outcome == "rescan":
                st["page"] = 1
            else:
                seen = st["win"].get("seen", 0)
                ctx.event("window_completed", f"{start}..{end}: {seen} scrobbles read "
                          f"(window {st['wi'] + 1} of {len(st['windows'])})", data={"seen": seen})
                st.update(wi=st["wi"] + 1, page=1, win={})
            ctx.save()

    def _scrobbles_incremental(self, ctx: RunContext) -> None:
        """Newest pages first, down to the sync watermark of the last completed scrobbles step."""
        st = ctx.state
        st.setdefault("win", {})
        since = datetime.fromisoformat(st["since"])
        while True:
            url = urls.library(ctx.user.username, st["page"], base=self.settings.base_url)
            page = ctx.fetch(url, parse_library, url=url, tz=ctx.tz)
            outcome = self._scrobble_page(ctx, page, label="recent", stable=False, verify=False)
            oldest = datetime.fromisoformat(st["win"]["oldest"]) if st["win"].get("oldest") else None
            if outcome == "rescan":
                st["page"] = 1
            elif outcome == "done" or (oldest is not None and oldest < since):
                ctx.save()
                return
            else:
                st["page"] += 1
            ctx.save()

    def _scrobble_page(self, ctx: RunContext, page, *, label: str, stable: bool, verify: bool) -> str:
        """Ingest one library page and decide what comes next: "next", "done" or "rescan".

        Guards against silent gaps: a page number the site didn't serve, an empty page in the
        middle of a list, rows deleted while paging (rescan), and — when ``verify`` — a window
        whose rows don't add up to the total the site reports for it (rescanned once).
        """
        st = ctx.state
        w = st.setdefault("win", {})
        requested = st["page"]
        pg = page.pagination
        if pg.current_page != requested:
            if requested > pg.total_pages:
                ctx.event("list_shrank", f"{label}: page {requested} no longer exists ({pg.total_pages} pages); "
                          "list got shorter while paging", level="warning")
                return self._window_done(ctx, label, verify)
            raise CollectionAnomaly(f"{label}: asked for page {requested}, the site served page {pg.current_page}")
        if not page.rows and pg.current_page < pg.total_pages:
            raise CollectionAnomaly(f"{label}: page {requested} of {pg.total_pages} has no rows")

        carry_ok = stable
        if requested == 1:
            w.update(total=page.total, seen=0, carry=[], grew=0)
        elif page.total is not None and w.get("total") is not None and page.total != w["total"]:
            delta = page.total - w["total"]
            w["total"] = page.total
            if delta < 0 and not w.get("rescanned"):
                ctx.event("list_shrank", f"{label}: {-delta} scrobble(s) disappeared while paging; rescanning",
                          level="warning", data={"delta": delta})
                w.update(rescanned=True)
                return "rescan"
            w["grew"] = w.get("grew", 0) + max(delta, 0)
            ctx.event("list_grew", f"{label}: list changed by {delta:+d} while paging; boundary rows are "
                      "de-duplicated conservatively", level="info" if delta > 0 else "warning")
            carry_ok = False
        elif page.total is not None and w.get("total") == page.total:
            carry_ok = True        # nothing moved between the previous page and this one

        carry = {(tid, datetime.fromisoformat(m)): n for tid, m, n in w.get("carry", [])} if carry_ok else None
        result = ctx.ing.ingest_scrobbles(ctx.user, page.rows, run_id=ctx.run.id, carry=carry)
        w["carry"] = [[tid, m.isoformat(), n] for (tid, m), n in result.tail.items()]
        w["seen"] = w.get("seen", 0) + result.rows
        if result.oldest is not None:
            w["oldest"] = result.oldest.isoformat()
        if result.newest is not None and (st.get("newest") is None or result.newest.isoformat() > st["newest"]):
            st["newest"] = result.newest.isoformat()
        skipped = result.skipped - sum(1 for r in page.rows if r.now_playing)
        if skipped > 0:
            ctx.event("rows_skipped", f"{label} page {requested}: {skipped} row(s) without track or time",
                      level="warning", data={"skipped": skipped})
        ctx.stat(pages=1, inserted=result.inserted, existing=result.existing, skipped=max(skipped, 0))
        if page.rows and pg.current_page < pg.total_pages:
            return "next"
        return self._window_done(ctx, label, verify)

    def _window_done(self, ctx: RunContext, label: str, verify: bool) -> str:
        w = ctx.state.get("win", {})
        total, seen = w.get("total"), w.get("seen", 0)
        if verify and total is None and seen > 0:
            # The page header had no total (markup change?): completeness can't be checked.
            ctx.event("window_unverified", f"{label}: the site showed no scrobble total; {seen} rows read, "
                      "completeness not verified", level="warning", data={"seen": seen})
        if not verify or total is None or seen >= total:
            return "done"
        missing = total - seen
        if not w.get("rescanned"):
            ctx.event("window_incomplete", f"{label}: read {seen} of {total} scrobbles; rescanning the window once",
                      level="warning", data={"total": total, "seen": seen})
            ctx.state["win"] = {"rescanned": True}
            return "rescan"
        ctx.event("window_incomplete", f"{label}: still {missing} of {total} scrobbles unread after a rescan",
                  level="warning", data={"total": total, "seen": seen, "missing": missing})
        ctx.stat(missing=missing)
        return "done"

    def _finish_scrobbles(self, ctx: RunContext) -> None:
        """Advance the sync watermark and compare stored plays with the site's total."""
        st = ctx.state
        candidates = [v for v in (st.get("newest"), st.get("since")) if v]
        if candidates:
            ctx.user.scrobbles_synced_through = datetime.fromisoformat(max(candidates))
        stored = ctx.ing.scrobble_count(ctx.user)
        site_total = ctx.user.total_scrobbles
        if site_total is not None:
            level = "warning" if stored < site_total else "info"
            ctx.event("coverage", f"{stored} scrobbles stored; the profile reported {site_total}",
                      level=level, data={"stored": stored, "site_total": site_total})

    def _step_loved(self, ctx: RunContext) -> None:
        st = ctx.state
        st.setdefault("page", 1)
        st.setdefault("seen", [])
        while True:
            url = urls.loved(ctx.user.username, st["page"], self.settings.base_url)
            page = ctx.fetch(url, parse_loved, url=url, tz=ctx.tz)
            result = ctx.ing.ingest_loved(ctx.user, page.rows)
            st["seen"] = sorted(set(st["seen"]) | result.ids)
            ctx.stat(pages=1, inserted=result.inserted, existing=result.existing)
            if page.rows and page.pagination.current_page < page.pagination.total_pages:
                st["page"] += 1
                ctx.save()
                continue
            removed = ctx.ing.finalize_loved(ctx.user, set(st["seen"]))
            if removed:
                ctx.event("loved_removed", f"{removed} loved tracks no longer listed", data={"removed": removed})
            ctx.stat(removed=removed)
            ctx.save()
            return

    def _step_charts(self, ctx: RunContext) -> None:
        st = ctx.state
        if "items" not in st:
            st.update(items=[[k, p] for k in self.settings.chart_kinds for p in self.settings.chart_periods],
                      i=0, page=1, snapshot_id=None)
        max_pages = max(1, self.settings.chart_max_pages)
        while st["i"] < len(st["items"]):
            kind, period = st["items"][st["i"]]
            if st["snapshot_id"] is None:
                st["snapshot_id"] = ctx.ing.begin_chart(ctx.user, kind, period, run_id=ctx.run.id).id
            snap = ctx.s.get(ChartSnapshot, st["snapshot_id"])
            url = urls.chart(ctx.user.username, kind, period, st["page"], self.settings.base_url)
            page = ctx.fetch(url, _CHART_PARSERS[kind], url=url, tz=ctx.tz)
            result = ctx.ing.add_chart_page(snap, page)
            ctx.stat(pages=1, inserted=result.inserted)
            total = page.pagination.total_pages
            if page.rows and st["page"] < min(total, max_pages):
                st["page"] += 1
            else:
                ctx.ing.finish_chart(snap, complete=st["page"] >= total or not page.rows)
                st.update(i=st["i"] + 1, page=1, snapshot_id=None)
            ctx.save()

    def _step_reports(self, ctx: RunContext) -> None:
        st = ctx.state
        st.setdefault("i", 0)
        periods = self.settings.report_periods
        while st["i"] < len(periods):
            period = periods[st["i"]]
            url = urls.report(ctx.user.username, period, self.settings.base_url)
            try:
                report = ctx.fetch(url, parse_listening_report)
            except ReportUnavailable as exc:
                # e.g. monthly/yearly reports of accounts without Last.fm Pro: nothing to store
                ctx.event("report_unavailable", f"{period} report {exc.reason}: {exc}", url=url,
                          data={"period": period, "reason": exc.reason})
                ctx.stat(pages=1, unavailable=1)
            else:
                stored = ctx.ing.ingest_report(ctx.user, report)
                ctx.stat(pages=1, stored=1 if stored else 0)
            st["i"] += 1
            ctx.save()

    def _step_tags(self, ctx: RunContext) -> None:
        st = ctx.state
        st.setdefault("page", 1)
        st.setdefault("seen", [])
        while True:
            page = ctx.fetch(urls.tags(ctx.user.username, st["page"], self.settings.base_url), parse_tags)
            result = ctx.ing.ingest_tags(ctx.user, page.tags)
            st["seen"] = sorted(set(st["seen"]) | result.ids)
            ctx.stat(pages=1, inserted=result.inserted, existing=result.existing)
            if page.tags and page.pagination.current_page < page.pagination.total_pages:
                st["page"] += 1
                ctx.save()
                continue
            ctx.ing.finalize_tags(ctx.user, set(st["seen"]))
            ctx.save()
            return


def latest_resumable_run(s: Session, username: str, mode: str | None = None) -> CollectionRun | None:
    q = (select(CollectionRun).join(User).where(User.username_key == username.lower(),
                                                 CollectionRun.status.in_(RESUMABLE))
         .order_by(CollectionRun.id.desc()))
    if mode:
        q = q.where(CollectionRun.mode == mode)
    return s.scalars(q).first()


def continuable_run(s: Session, username: str, mode: str, steps: list[str] | None = None) -> CollectionRun | None:
    """The unfinished run a start with ``resume_unfinished`` continues: the latest resumable run of
    ``username`` in ``mode``, if it has the same steps (any steps when ``steps`` is None)."""
    prior = latest_resumable_run(s, username, mode)
    if prior is not None and (steps is None or list(steps) == list(prior.steps)):
        return prior
    return None


def recover_interrupted(session_factory: sessionmaker[Session]) -> int:
    """Runs left 'running' by a process that died: mark them stopped (resumable)."""
    with session_factory() as s:
        n = 0
        for run in s.scalars(select(CollectionRun).where(CollectionRun.status == "running")):
            run.status = "stopped"
            run.pause_reason = "process exited while running"
            s.add(CollectionEvent(run_id=run.id, kind="run_interrupted", level="warning",
                                  message="found running at startup; marked stopped (resumable)"))
            n += 1
        s.commit()
        return n

