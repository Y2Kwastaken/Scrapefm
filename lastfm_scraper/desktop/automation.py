"""What the desktop app does on its own, and how fast a run goes; Qt-free, fed by the backend's polls.

* :class:`RunMeter`: pages per minute and the time left of the run being collected, and a summary of
  each collecting session (start or resume until it halts): pages, new scrobbles, retries, duration.
* :func:`auto_resume_run`: with auto-resume on, the run a CAPTCHA paused is resumed once its cooldown
  ends, at most :data:`MAX_AUTO_RESUMES` times in a row (a manual start or resume resets the count).
  Never after a block, a login problem, a failure or a stop; never when the cooldown was ended by hand;
  never with no cooldown (no cooldown, no "cooldown over" moment).
* :func:`sync_due`: with a sync interval set, an incremental run for the profile collected longest
  ago, once its last completed run is older than the interval. Only when nothing collects, no
  cooldown runs, and the shown run isn't paused by the site.

Both are off by default (QSettings group ``automation``); the CLI and ``serve`` never do either.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime

from lastfm_scraper.desktop import model

GROUP = "automation"                # the QSettings group
MAX_AUTO_RESUMES = 3
AUTO_RESUME_KINDS = ("captcha", "cooldown")
SYNC_HOURS_MAX = 168
SYNC_GRACE_S = 120.0                # no sync in the app's first two minutes
RATE_WINDOW_S = 600.0               # the pace is measured over the last ten minutes
RATE_MIN_SPAN_S = 45.0
RETRY_KINDS = ("parse_retry", "fetch_retry")


@dataclass(frozen=True)
class Prefs:
    auto_resume: bool = False
    sync_hours: int = 0             # 0 = off

    def as_dict(self) -> dict:
        return {"auto_resume": self.auto_resume, "sync_hours": self.sync_hours}


def parse_prefs(raw: dict | None) -> Prefs:
    """Stored or shown values (QSettings gives strings) as :class:`Prefs`; anything invalid = off."""
    raw = raw or {}
    auto = raw.get("auto_resume", False)
    auto = auto.strip().lower() in ("true", "1", "yes") if isinstance(auto, str) else bool(auto)
    hours, error = check_sync_hours(raw.get("sync_hours", 0))
    return Prefs(auto, 0 if error else hours)


def check_sync_hours(value: object) -> tuple[int, str | None]:
    """``(hours, error message or None)`` for the "sync every N hours" input."""
    text = "" if value is None else str(value).strip()
    if text == "":
        return 0, None
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        return 0, "Sync interval: enter a whole number of hours"
    if not math.isfinite(number) or number != int(number):
        return 0, "Sync interval: enter a whole number of hours"
    if not 0 <= number <= SYNC_HOURS_MAX:
        return 0, f"Sync interval: 0–{SYNC_HOURS_MAX} h"
    return int(number), None


# --------------------------------------------------------------------------- pace and summary

@dataclass(frozen=True)
class Pace:
    pages_per_min: float | None
    eta_s: float | None             # until stored reaches the profile's total


@dataclass(frozen=True)
class SessionSummary:
    run_id: int
    status: str                     # how it halted: paused | stopped | failed | completed
    pages: int
    scrobbles: int
    seconds: float
    started_at: datetime            # UTC, for counting the session's retry events

    def text(self, retries: int = 0) -> str:
        parts = [_count(self.pages, "page"), f"+{self.scrobbles:,} scrobbles"]
        if retries:
            parts.append(_count(retries, "retry", "retries"))
        parts.append(duration(self.seconds))
        return "This session: " + ", ".join(parts) + "."


class RunMeter:
    """Feed it every snapshot (:meth:`update`); it tracks the run being collected."""

    def __init__(self) -> None:
        self._run_id: int | None = None
        self._start: tuple[float, int, int, datetime] | None = None  # (time, pages, stored, UTC) at session start
        self._samples: deque[tuple[float, int, int]] = deque()

    def update(self, snap: model.Snapshot, now: float, total: int | None = None
               ) -> tuple[Pace, SessionSummary | None]:
        run = snap.run
        collecting = snap.owner != "none" and run is not None and run["status"] == "running"
        summary = None
        if self._run_id is not None and (not collecting or run["id"] != self._run_id):
            summary = self._end(snap, now)
        if not collecting:
            return Pace(None, None), summary
        pages, stored = run["pages_fetched"] or 0, snap.stored_scrobbles or 0
        if self._run_id is None:
            self._run_id, self._start = run["id"], (now, pages, stored, datetime.now(UTC))
            self._samples.clear()
        if not self._samples or self._samples[-1][1:] != (pages, stored):
            self._samples.append((now, pages, stored))
        while len(self._samples) > 2 and now - self._samples[1][0] > RATE_WINDOW_S:
            self._samples.popleft()
        return self._pace(now, pages, stored, total), summary

    def _pace(self, now: float, pages: int, stored: int, total: int | None) -> Pace:
        t0, p0, s0 = self._samples[0]
        span = now - t0
        if span < RATE_MIN_SPAN_S or pages - p0 < 2:
            return Pace(None, None)
        per_min = (pages - p0) / span * 60
        eta = None
        if total and total > stored and stored > s0:
            eta = (total - stored) / ((stored - s0) / span)
        return Pace(per_min, eta)

    def _end(self, snap: model.Snapshot, now: float) -> SessionSummary | None:
        run_id, start = self._run_id, self._start
        self._run_id, self._start = None, None
        self._samples.clear()
        run = snap.run
        if run is None or run["id"] != run_id or start is None:
            return None             # another run is shown: its numbers aren't this session's
        return SessionSummary(run_id, run["status"], max(0, (run["pages_fetched"] or 0) - start[1]),
                              max(0, (snap.stored_scrobbles or 0) - start[2]), now - start[0], start[3])


def with_summary(notes: list[model.Notification], summary: SessionSummary | None,
                 retries: int = 0) -> list[model.Notification]:
    """Add the session summary to its run's notification (a stop, which has none, gets one)."""
    if summary is None or summary.status == "running":
        return notes
    text = summary.text(retries)
    tag = f"#{summary.run_id}"
    out, used = [], False
    for note in notes:
        if not used and note.kind in ("completed", "failed", "captcha", "login", "budget", "blocked") \
                and tag in note.body:
            note = model.Notification(note.kind, note.title, f"{note.body} {text}")
            used = True
        out.append(note)
    if not used and summary.status == "stopped":
        out.append(model.Notification("stopped", f"Run {tag} stopped", f"Run {tag} stopped. {text}"))
    return out


def duration(seconds: float) -> str:
    """"45 s", "12 min", "3 h 05 min"."""
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s} s"
    m = round(s / 60)
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min"


def _count(n: int, word: str, plural: str | None = None) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {plural or word + 's'}"


# --------------------------------------------------------------------------- decisions

def auto_resume_run(prev: model.Snapshot | None, cur: model.Snapshot, prefs: Prefs) -> int | None:
    """The run to resume now that its CAPTCHA cooldown is over, or None."""
    if not prefs.auto_resume or prev is None or prev.cooldown is None or cur.cooldown is not None:
        return None
    run = cur.run
    if not cur.can_resume or run is None or run["id"] != cur.resumable_run_id:
        return None
    return run["id"] if model.pause_kind(run) in AUTO_RESUME_KINDS else None


def sync_due(cur: model.Snapshot, prefs: Prefs, profiles: list[dict], now: datetime,
             attempts: dict[str, datetime]) -> str | None:
    """The profile to sync now, or None. ``profiles``: :func:`model.users` rows; ``attempts``:
    username -> when the app last started a sync for it (one try per interval, even if it failed)."""
    if prefs.sync_hours <= 0 or not cur.can_start or cur.owner != "none" or cur.cooldown is not None:
        return None
    if cur.profile_in_use or cur.needs_recovery:
        return None
    if model.pause_kind(cur.run) in model.CHALLENGE_KINDS:
        return None                 # the site pushed back: wait for the user
    interval = prefs.sync_hours * 3600
    due = []
    for p in profiles:
        last = _utc(p.get("last_collected_at"))
        if last is None:
            continue                # never collected completely: the user starts the first run
        tried = attempts.get(p["username"])
        if (now - last).total_seconds() >= interval and (tried is None or (now - tried).total_seconds() >= interval):
            due.append((last, p["username"]))
    return min(due)[1] if due else None


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
