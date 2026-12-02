"""The app's backend thread: owns the collection manager and the database, polls the model.

``BackendWorker`` is moved to a ``QThread`` (see :func:`start_backend`). Everything that touches
SQLite or the manager runs there; the GUI thread only receives plain dicts and lists through
queued signals and sends requests back through queued slots.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QMetaObject, QObject, Qt, QThread, QTimer, Signal, Slot
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper.collector import BrowserFetcher, CollectionBusyError, CollectionManager, Fetcher
from lastfm_scraper.config import Settings
from lastfm_scraper.desktop import model

log = logging.getLogger(__name__)

EVENT_BACKLOG = 50          # events sent on the first poll
RECENT_RUNS = 20


class BackendWorker(QObject):
    snapshotReady = Signal(dict)        # flat, QML-friendly view of model.Snapshot (see snapshot_dict)
    eventsAppended = Signal(list)       # new events, oldest first
    runsReady = Signal(list)            # recent runs, newest first; only sent when they changed
    notificationsReady = Signal(list)   # model.transitions() as dicts; the 2b tray shows them
    actionFinished = Signal(str)        # "" on success, else the error message of start/stop/resume

    def __init__(self, settings: Settings, session_factory: sessionmaker[Session] | None = None,
                 fetcher_factory: Callable[[], Fetcher] | None = None,
                 active_interval_ms: int = 1000, idle_interval_ms: int = 5000,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.session_factory = session_factory
        self.fetcher_factory = fetcher_factory or (lambda: BrowserFetcher(settings))
        self.active_interval_ms = active_interval_ms
        self.idle_interval_ms = idle_interval_ms
        self.manager: CollectionManager | None = None
        self._engine = None
        self._timer: QTimer | None = None
        self._prev: model.Snapshot | None = None
        self._last_event_id: int | None = None
        self._runs: list[dict] | None = None

    # ------------------------------------------------------------------ lifecycle (worker thread)

    @Slot()
    def startup(self) -> None:
        """Connected to ``QThread.started``: open the database, create the manager, start polling."""
        try:
            if self.session_factory is None:
                self.session_factory = self._open_database()
            # The manager's startup recovery only marks runs stopped when nobody holds the collector lock.
            self.manager = CollectionManager(self.session_factory, self.fetcher_factory, self.settings)
        except Exception as exc:  # noqa: BLE001 - shown in the window instead of a dead "Starting…"
            log.exception("could not open the database")
            self.actionFinished.emit(f"could not open the database: {type(exc).__name__}: {exc}")
            return
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self.poll()

    @Slot()
    def shutdown(self) -> None:
        """Stop polling and close the database; call on the worker thread before quitting it."""
        if self._timer is not None:
            self._timer.stop()
        if self.manager is not None and self.manager.is_running:
            # TODO(2b): quit while collecting = stop after the current page, force-quit after 150 s.
            self.manager.stop()
        if self._engine is not None:
            self._engine.dispose()

    def _open_database(self) -> sessionmaker[Session]:
        from lastfm_scraper.db import make_engine, make_session_factory
        from lastfm_scraper.db.migrate import upgrade

        url = self.settings.database_url
        if url.startswith("sqlite:///"):
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        self._engine = make_engine(url)
        upgrade(self._engine)
        return make_session_factory(self._engine)

    # ------------------------------------------------------------------ control (worker thread)

    @Slot(str, str, int)
    def start(self, username: str, mode: str, max_pages: int) -> None:
        """Start (or continue an unfinished run of the same mode); ``max_pages`` <= 0: no budget."""
        self._act(lambda: self.manager.start(username, mode, max_pages=max_pages if max_pages > 0 else None))

    @Slot(int, int)
    def resume(self, run_id: int, max_pages: int) -> None:
        """Resume a run. ``max_pages`` counts the run's pages across resumes, so the caller passes
        ``pages_fetched + N`` for "N more pages"; <= 0: no budget."""
        self._act(lambda: self.manager.resume(run_id, max_pages=max_pages if max_pages > 0 else None))

    @Slot()
    def stop(self) -> None:
        """Stop the active run after the current page."""
        self._act(self.manager.stop)

    def _act(self, action: Callable[[], object]) -> None:
        try:
            action()
        except (CollectionBusyError, LookupError, ValueError) as exc:
            self.actionFinished.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - surfaced in the UI, not fatal to the app
            log.exception("collection action failed")
            self.actionFinished.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.actionFinished.emit("")
        self.poll()

    # ------------------------------------------------------------------ polling (worker thread)

    @Slot()
    def poll(self) -> None:
        try:
            self._poll()
        except Exception:  # noqa: BLE001 - e.g. the database is locked for a moment; try again next tick
            log.exception("polling the collection state failed")
            active = False
        else:
            active = self._prev is not None and self._prev.owner != "none"
        if self._timer is not None:
            self._timer.start(self.active_interval_ms if active else self.idle_interval_ms)

    def _poll(self) -> None:
        snap = model.snapshot(self.session_factory, self.settings, self.manager)
        if snap.needs_recovery and self.manager is not None and self.manager.recover():
            snap = model.snapshot(self.session_factory, self.settings, self.manager)
        with self.session_factory() as s:
            if self._last_event_id is None:
                events = model.events_since(s, None, limit=EVENT_BACKLOG)
            else:
                events = model.events_since(s, self._last_event_id)
            runs = [run_row(r) for r in model.recent_runs(s, RECENT_RUNS)]
        notes = model.transitions(self._prev, snap)
        self._prev = snap
        if events:
            self._last_event_id = events[-1]["id"]
        elif self._last_event_id is None:
            self._last_event_id = 0
        self.snapshotReady.emit(snapshot_dict(snap))
        if events:
            self.eventsAppended.emit([event_row(e) for e in events])
        if runs != self._runs:
            self._runs = runs
            self.runsReady.emit(runs)
        if notes:
            self.notificationsReady.emit([{"kind": n.kind, "title": n.title, "body": n.body} for n in notes])


# --------------------------------------------------------------------------- thread helpers

def start_backend(worker: BackendWorker) -> QThread:
    """Move ``worker`` to a new thread and start it (``startup`` runs there)."""
    thread = QThread()
    thread.setObjectName("backend")
    worker.moveToThread(thread)
    thread.started.connect(worker.startup)
    thread.start()
    return thread


def stop_backend(worker: BackendWorker, thread: QThread, timeout_ms: int = 10_000) -> bool:
    """Run ``shutdown`` on the worker thread, then end the thread. True if it ended in time."""
    if thread.isRunning():
        QMetaObject.invokeMethod(worker, "shutdown", Qt.ConnectionType.BlockingQueuedConnection)
        thread.quit()
    return thread.wait(timeout_ms)


# --------------------------------------------------------------------------- plain-data conversion

def snapshot_dict(snap: model.Snapshot) -> dict:
    """The snapshot as QML-friendly scalars: 0 / "" / -1 stand for "none"."""
    run = snap.run or {}
    steps = run.get("steps") or []
    until = snap.cooldown["until"].timestamp() * 1000 if snap.cooldown else 0.0
    return {
        "state": snap.state, "owner": snap.owner, "otherPid": snap.other_pid or 0,
        "runId": run.get("id") or 0, "runStatus": run.get("status") or "",
        "username": run.get("username") or "", "mode": run.get("mode") or "",
        "currentStep": run.get("current_step") or "", "stepIndex": run.get("step_index") or 0,
        "stepCount": len(steps), "pagesFetched": run.get("pages_fetched") or 0,
        "pauseReason": run.get("pause_reason") or "", "pauseKind": snap.pause_kind or "",
        "runError": run.get("error") or "",
        "canStart": snap.can_start, "canResume": snap.can_resume, "canStop": snap.can_stop,
        "resumableRunId": snap.resumable_run_id or 0, "cooldownUntil": until,
        "accountConfigured": snap.account_configured,
        "storedScrobbles": -1 if snap.stored_scrobbles is None else snap.stored_scrobbles,
        "needsRecovery": snap.needs_recovery,
    }


def run_row(run: dict) -> dict:
    return {"runId": run["id"], "status": run["status"], "username": run["username"], "mode": run["mode"],
            "pages": run["pages_fetched"], "started": _local(run["started_at"] or run["created_at"]),
            "updated": _local(run["updated_at"])}


def event_row(ev: dict) -> dict:
    return {"eventId": ev["id"], "runId": ev["run_id"] or 0, "at": _local(ev["at"]), "level": ev["level"],
            "kind": ev["kind"], "step": ev["step"] or "", "message": ev["message"] or ""}


def _local(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S") if dt is not None else ""
