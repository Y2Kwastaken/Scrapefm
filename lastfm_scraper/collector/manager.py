"""Runs one collection at a time on a background thread (one browser, one writer)."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper.collector.collector import RESUMABLE, Collector, continuable_run, recover_interrupted
from lastfm_scraper.collector.fetcher import Fetcher
from lastfm_scraper.collector.lock import CollectorLock
from lastfm_scraper.config import Settings, get_settings
from lastfm_scraper.db import CollectionEvent, CollectionRun

log = logging.getLogger(__name__)


class CollectionBusyError(RuntimeError):
    """Another run is already active (in this process, or another one holds the collector lock)."""


class CollectionManager:
    def __init__(self, session_factory: sessionmaker[Session], fetcher_factory: Callable[[], Fetcher],
                 settings: Settings | None = None, recover: bool = True) -> None:
        self.session_factory = session_factory
        self.fetcher_factory = fetcher_factory
        self.settings = settings or get_settings()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._run_id: int | None = None
        self._run_settings = self.settings
        self._process_lock = CollectorLock(self.settings.collector_lock_file)
        if recover:
            self.recover()

    # ------------------------------------------------------------------ control

    @property
    def active_run_id(self) -> int | None:
        return self._run_id if self.is_running else None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def run_settings(self) -> Settings:
        """The settings of the run launched last (the active run's while one runs): the manager's own,
        or a per-run copy (see :meth:`_settings_for`)."""
        return self._run_settings

    @property
    def stop_requested(self) -> bool:
        """A stop was requested and the run hasn't ended yet."""
        return self._stop.is_set() and self.is_running

    def start(self, username: str, mode: str = "incremental", steps: list[str] | None = None,
              resume_unfinished: bool = True, max_pages: int | None = None,
              overrides: dict | None = None) -> tuple[int, bool]:
        """Start a run for ``username``; returns (run_id, resumed).

        With ``resume_unfinished`` a paused/stopped/failed run of the same mode is continued
        instead of starting over, so its checkpoint isn't wasted. ``max_pages`` sets the page
        budget for this run only (see ``Settings.max_pages_per_run``; it counts the run's pages
        across resumes). ``overrides``: other ``Settings`` values for this run only (the desktop app's
        scraping settings: pacing, cooldown, retries); the run keeps them until it ends."""
        run_settings = self._settings_for(max_pages, overrides)
        with self._lock:
            self._ensure_idle()
            self._acquire_process_lock()
            try:
                collector = Collector(self.session_factory, None, self.settings)   # only creates the run
                run_id, resumed = None, False
                if resume_unfinished:
                    with self.session_factory() as s:
                        prior = continuable_run(s, username, mode, steps)
                        if prior is not None:
                            run_id, resumed = prior.id, True
                if run_id is None:
                    run_id = collector.create_run(username, mode, steps)
                self._launch(run_id, run_settings)
            except BaseException:
                self._process_lock.release()
                raise
            return run_id, resumed

    def resume(self, run_id: int, max_pages: int | None = None, overrides: dict | None = None) -> int:
        """Resume a paused/stopped/failed run; ``max_pages`` and ``overrides`` as in :meth:`start`."""
        run_settings = self._settings_for(max_pages, overrides)
        with self._lock:
            self._ensure_idle()
            self._acquire_process_lock()
            try:
                with self.session_factory() as s:
                    run = s.get(CollectionRun, run_id)
                    if run is None:
                        raise LookupError(f"no run {run_id}")
                    if run.status not in RESUMABLE:
                        raise ValueError(f"run {run_id} is {run.status}; only {', '.join(RESUMABLE)} runs can be resumed")
                self._launch(run_id, run_settings)
            except BaseException:
                self._process_lock.release()
                raise
            return run_id

    def stop(self, wait: float | None = None) -> int | None:
        """Ask the active run to stop after the current page. Returns its id (None if idle)."""
        run_id = self.active_run_id
        if run_id is None:
            return None
        self._stop.set()
        with self.session_factory() as s:
            s.add(CollectionEvent(run_id=run_id, kind="stop_requested", message="stop requested"))
            s.commit()
        if wait:
            self.wait(wait)
        return run_id

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the active run ends. True if it ended."""
        t = self._thread
        if t is not None:
            t.join(timeout)
            return not t.is_alive()
        return True

    # ------------------------------------------------------------------ status

    def status(self) -> dict:
        with self.session_factory() as s:
            run = s.get(CollectionRun, self._run_id) if self._run_id else None
            if run is None:
                run = s.scalars(select(CollectionRun).order_by(CollectionRun.id.desc())).first()
            last_event = None
            if run is not None:
                ev = s.scalars(select(CollectionEvent).where(CollectionEvent.run_id == run.id)
                               .order_by(CollectionEvent.id.desc())).first()
                if ev is not None:
                    last_event = {"at": ev.at, "kind": ev.kind, "level": ev.level, "message": ev.message,
                                  "url": ev.url}
            other = None if self.is_running else self._process_lock.holder_pid()
            if other == os.getpid():
                other = None                # our own lock, held for a moment by a start or recovery
            return {
                "running": self.is_running or other is not None,   # in any process
                "in_this_process": self.is_running,
                "other_pid": other,
                "stop_requested": self.stop_requested,
                "run": _run_summary(run) if run is not None else None,
                "last_event": last_event,
            }

    # ------------------------------------------------------------------ internals

    def _ensure_idle(self) -> None:
        if self.is_running:
            raise CollectionBusyError(f"run {self._run_id} is already active; stop it first")

    def _acquire_process_lock(self) -> None:
        """Held from launch until the worker ends; the caller releases it if the launch fails."""
        if not self._process_lock.acquire():
            raise CollectionBusyError(f"another process is collecting ({self._process_lock.path} is locked); "
                                      "stop it first")

    def recover(self) -> int:
        """Mark runs left 'running' by a dead process as stopped, unless another process is live.

        Returns how many runs were marked stopped (0 when another process holds the lock)."""
        if not self._process_lock.acquire():
            log.info("A collection is live in another process (%s is locked); leaving its run as it is",
                     self._process_lock.path)
            return 0
        try:
            n = recover_interrupted(self.session_factory)
        finally:
            self._process_lock.release()
        if n:
            log.warning("Marked %d interrupted run(s) as stopped; resume them explicitly", n)
        return n

    def _settings_for(self, max_pages: int | None, overrides: dict | None = None) -> Settings:
        """Settings for one run: the manager's own, or a copy with that run's ``overrides`` (already
        validated ``Settings`` values) and page budget."""
        update = dict(overrides or {})
        if max_pages is not None:
            if max_pages < 1:
                raise ValueError("max_pages must be at least 1")
            update["max_pages_per_run"] = max_pages
        return self.settings.model_copy(update=update) if update else self.settings

    def _launch(self, run_id: int, settings: Settings) -> None:
        self._stop = threading.Event()
        self._run_id = run_id
        self._run_settings = settings
        self._thread = threading.Thread(target=self._worker, args=(run_id, self._stop, settings),
                                        name=f"collector-run-{run_id}", daemon=True)
        self._thread.start()

    def _worker(self, run_id: int, stop: threading.Event, settings: Settings) -> None:
        fetcher = None
        try:
            try:
                fetcher = self.fetcher_factory()
            except Exception as exc:  # noqa: BLE001 - e.g. chromedriver can't start
                log.exception("Could not create a fetcher for run %s", run_id)
                self._mark_failed(run_id, f"could not start the fetcher: {type(exc).__name__}: {exc}")
                return
            Collector(self.session_factory, fetcher, settings, stop).run(run_id)
        except Exception:  # noqa: BLE001 - the collector records its own failures; this is a last resort
            log.exception("Collector thread for run %s crashed", run_id)
        finally:
            try:
                self._release_if_running(run_id)
                if fetcher is not None:
                    try:
                        fetcher.close()
                    except Exception:  # noqa: BLE001
                        log.debug("fetcher.close() failed", exc_info=True)
            finally:
                self._process_lock.release()    # last: the browser (and its profile dir) is closed by now

    def _mark_failed(self, run_id: int, error: str) -> None:
        with self.session_factory() as s:
            run = s.get(CollectionRun, run_id)
            if run is not None and run.status in ("pending", "running") + RESUMABLE:
                run.status = "failed"
                run.error = error
                s.add(CollectionEvent(run_id=run_id, kind="error", level="error", message=error))
                s.commit()

    def _release_if_running(self, run_id: int) -> None:
        """Never leave a run marked 'running' once its thread is gone."""
        try:
            with self.session_factory() as s:
                run = s.get(CollectionRun, run_id)
                if run is not None and run.status == "running":
                    run.status = "stopped"
                    run.pause_reason = "collector thread ended unexpectedly"
                    s.add(CollectionEvent(run_id=run_id, kind="run_interrupted", level="error",
                                          message="collector thread ended while the run was running"))
                    s.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not release run %s", run_id)


def _run_summary(run: CollectionRun) -> dict:
    idx = int((run.checkpoint or {}).get("step_index", 0))
    return {
        "id": run.id, "username": run.user.username, "mode": run.mode, "status": run.status,
        "steps": run.steps, "current_step": run.current_step, "step_index": idx,
        "pages_fetched": run.pages_fetched, "pause_reason": run.pause_reason, "error": run.error,
        "stats": run.stats, "checkpoint": run.checkpoint, "created_at": run.created_at,
        "started_at": run.started_at, "finished_at": run.finished_at, "updated_at": run.updated_at,
    }
