"""The app's backend thread: owns the collection manager and the database, polls the model.

``BackendWorker`` is moved to a ``QThread`` (see :func:`start_backend`). Everything that touches
SQLite or the manager runs there; the GUI thread only receives plain dicts and lists through
queued signals and sends requests back through queued slots.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, tzinfo
from pathlib import Path

from PySide6.QtCore import QMetaObject, QObject, Qt, QThread, QTimer, QUrl, Signal, Slot
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper import cooldown
from lastfm_scraper.collector import BrowserFetcher, CollectionBusyError, CollectionManager, Fetcher
from lastfm_scraper.collector.collector import continuable_run
from lastfm_scraper.config import Settings
from lastfm_scraper.db import CollectionEvent, CollectionRun
from lastfm_scraper.desktop import (
    automation,
    backup,
    explore,
    images,
    insights,
    milestones,
    model,
    overview,
    plays,
    scraping,
)

log = logging.getLogger(__name__)

EVENT_BACKLOG = 50          # events sent on the first poll and after a filter change
DEFAULT_EVENT_FILTER = ("info", True)   # (min level, "" = all; only the shown run's events); see Collection
RECENT_RUNS = 20
DB_ERROR_AFTER = 3          # failed polls in a row before the database counts as unreachable
FORCE_CLOSE_TIMEOUT_S = 10  # force-quit: how long to wait for the browser to close
FORCE_RUN_END_S = 5         # force-quit: then how long the run gets to record that it stopped
PREFETCH_DELAY_MS = 20_000  # image prefetching starts this long after the first profile list ...
PREFETCH_TICK_MS = 1_500    # ... one profile range per tick ...
PREFETCH_MAX_PENDING = 40   # ... while the downloader has at most this many lists waiting
PREFETCH_REFRESH_S = 600    # a profile whose stored count changed is walked again at most this often
OVERVIEW_REFRESH_S = 30     # a profile whose stored count grows (a run is storing plays): recomputed at most this often
INSIGHTS_CACHE = 8          # Insights results kept per (profile, range, local date)


class BackendWorker(QObject):
    snapshotReady = Signal(dict)        # flat, QML-friendly view of model.Snapshot (see snapshot_dict)
    eventsAppended = Signal(list)       # new events that pass the event filter, oldest first
    eventsReset = Signal(list)          # the newest events that pass the filter (first poll, filter or run changed)
    runsReady = Signal(list)            # recent runs, newest first; only sent when they changed
    notificationsReady = Signal(list)   # model.transitions() as dicts; the tray shows them
    actionFinished = Signal(str)        # "" on success, else the error message of start/stop/resume
    usersReady = Signal(list)           # known profiles (usernames, sorted); only sent when they changed
    profilesReady = Signal(list)        # profile_row() per known profile (stored count, total); only sent when changed
    databaseError = Signal(str)         # the database can't be opened or polled; "" once it can again
    quitReady = Signal()                # after beginQuit/forceQuit: this app's run has ended (or was abandoned)
    hiddenChanged = Signal()            # the hidden artists or tracks changed: the screens compute again
    backupFinished = Signal(str, str)   # the backup's path, or "" and the error

    def __init__(self, settings: Settings, session_factory: sessionmaker[Session] | None = None,
                 fetcher_factory: Callable[[], Fetcher] | None = None,
                 active_interval_ms: int = 1000, idle_interval_ms: int = 5000,
                 parent: QObject | None = None, overrides: dict | None = None,
                 automation_prefs: dict | None = None) -> None:
        super().__init__(parent)
        self.settings = settings            # .env / built-in; the manager's own
        # The app's scraping settings (see desktop/scraping.py): passed to each run the app starts or
        # resumes, and the effective settings drive the snapshot (the cooldown applies at once).
        self.overrides: dict = {}
        self.effective = settings
        self._set_overrides(overrides or {})
        self.session_factory = session_factory
        # The browser gets the run's settings (pacing, cooldown and challenge waits live there).
        self.fetcher_factory = fetcher_factory or (lambda: BrowserFetcher(self.manager.run_settings))
        self._fetcher: Fetcher | None = None    # the active run's, so a force-quit can close the browser
        self.active_interval_ms = active_interval_ms
        self.idle_interval_ms = idle_interval_ms
        self.manager: CollectionManager | None = None
        self._engine = None
        self._timer: QTimer | None = None
        self._prev: model.Snapshot | None = None
        self._last_event_id = 0
        self._event_filter = DEFAULT_EVENT_FILTER
        self._event_key: tuple | None = None    # (min level, run id) the event list shows; None: reload
        self._totals: dict[str, int | None] = {}    # username -> the profile's scrobble total on Last.fm
        self._runs: list[dict] | None = None
        self._users: list[str] | None = None
        self._profiles: list[dict] | None = None
        self._failed_polls = 0
        self._quitting = False
        self._quit_sent = False
        # A selection's plays with their local times, shared by the Overview and Insights workers.
        self.plays = plays.PlaysCache()
        self.milestones = milestones.Watcher()          # round totals and new longest streaks
        self.hidden_artists: tuple[str, ...] = ()       # names the user hid from the screens' stats
        self.hidden_tracks: tuple[tuple[str, str], ...] = ()    # (artist, track) pairs, likewise
        # Auto-resume and scheduled sync (desktop/automation.py), both off unless the user turns them on.
        self.prefs = automation.parse_prefs(automation_prefs)
        self.meter = automation.RunMeter()
        self._auto_resumes: dict[int, int] = {}     # run id -> auto-resumes since the user last started one
        self._skip_auto_resume = False              # the cooldown was ended by hand: don't resume
        self._sync_attempts: dict[str, datetime] = {}
        self._user_rows: list[dict] = []            # model.users()
        self._today_key: tuple | None = None        # (username, stored, local date) of self._today
        self._today: tuple[int, str] = (-1, "")
        self._born = time.monotonic()

    # ------------------------------------------------------------------ lifecycle (worker thread)

    @Slot()
    def startup(self) -> None:
        """Connected to ``QThread.started``: open the database, create the manager, start polling."""
        try:
            if self.session_factory is None:
                self.session_factory = self._open_database()
            # The manager's startup recovery only marks runs stopped when nobody holds the collector lock.
            self.manager = CollectionManager(self.session_factory, self._make_fetcher, self.settings)
        except Exception as exc:  # noqa: BLE001 - shown in the window instead of a dead "Starting…"
            log.exception("could not open the database")
            message = f"could not open the database: {type(exc).__name__}: {exc}"
            self.actionFinished.emit(message)
            self.databaseError.emit(message)
            return
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self.poll()

    @Slot()
    def shutdown(self) -> None:
        """Stop polling and close the database; call on the worker thread before quitting it."""
        # Every timer on this thread, the Overview/Insights refresh timers included: one left running
        # would be killed from the main thread when its object is deleted ("Timers cannot be stopped
        # from another thread").
        for timer in self.findChildren(QTimer):
            timer.stop()
        if self.manager is not None and self.manager.is_running and not self.manager.stop_requested:
            self.manager.stop()     # quit without beginQuit (e.g. the session ends): at least ask it to stop
        if self._engine is not None:
            self._engine.dispose()

    @Slot()
    def beginQuit(self) -> None:
        """Safe quit: no new runs; this app's run stops after the current page; ``quitReady`` once it
        has ended (polled). A run in another process is left alone."""
        self._quitting = True
        if self.manager is None:            # the database never opened: nothing to stop or poll
            self._send_quit_ready()
            return
        if self.manager.is_running and not self.manager.stop_requested:
            try:
                self.manager.stop()
            except Exception:  # noqa: BLE001 - the stop flag is set before the event is written
                log.exception("could not record the stop request")
        self.poll()

    @Slot()
    def forceQuit(self) -> None:
        """The run didn't stop in time: close its browser (best effort, so Chrome doesn't outlive the
        app), give the run a moment to record that it stopped, then send ``quitReady`` regardless.
        The run stays resumable: if it is still marked running, the next start's recover() stops it."""
        self._quitting = True
        if self.manager is not None and self.manager.is_running:
            log.warning("run %s did not stop in time; closing its browser and quitting", self.manager.active_run_id)
            fetcher = self._fetcher
            if fetcher is not None:
                closer = threading.Thread(target=_close_quietly, args=(fetcher,), name="force-close", daemon=True)
                closer.start()
                closer.join(FORCE_CLOSE_TIMEOUT_S)
            self.manager.wait(FORCE_RUN_END_S)
        self._send_quit_ready()

    def _send_quit_ready(self) -> None:
        if not self._quit_sent:
            self._quit_sent = True
            self.quitReady.emit()

    def _make_fetcher(self) -> Fetcher:
        self._fetcher = self.fetcher_factory()
        return self._fetcher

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

    @Slot(str, str, int, list, bool)
    def start(self, username: str, mode: str, more_pages: int, steps: list, resume_unfinished: bool) -> None:
        """Start a run, or continue an unfinished one (see CollectionManager.start). ``steps`` [] means
        the default steps. ``more_pages`` > 0: pause after that many more pages, counted from the
        continued run's ``pages_fetched`` (the manager's budget counts a run's pages across resumes)."""
        if self._refuse_while_quitting():
            return
        self._auto_resumes.clear()      # the user is in charge again
        self._act(lambda: self._start(username, mode, more_pages, list(steps) or None, resume_unfinished))

    def _start(self, username: str, mode: str, more_pages: int, steps: list[str] | None,
               resume_unfinished: bool) -> None:
        if more_pages > 0 and resume_unfinished:
            with self.session_factory() as s:
                prior = continuable_run(s, username, mode, steps)
                prior = None if prior is None else (prior.id, prior.pages_fetched)
            if prior is not None:
                self.manager.resume(prior[0], max_pages=prior[1] + more_pages, overrides=self.overrides)
                return
            resume_unfinished = False   # nothing to continue: the budget was counted for a new run
        self.manager.start(username, mode, steps, resume_unfinished=resume_unfinished,
                           max_pages=more_pages if more_pages > 0 else None, overrides=self.overrides)

    @Slot(int, int)
    def resume(self, run_id: int, more_pages: int) -> None:
        """Resume a run; ``more_pages`` > 0: pause after that many more pages (the budget passed on is
        the run's ``pages_fetched + more_pages``); <= 0: no budget."""
        if self._refuse_while_quitting():
            return
        self._auto_resumes.clear()
        self._act(lambda: self._resume(run_id, more_pages))

    def _resume(self, run_id: int, more_pages: int) -> None:
        max_pages = None
        if more_pages > 0:
            with self.session_factory() as s:
                run = s.get(CollectionRun, run_id)
                if run is None:
                    raise LookupError(f"no run {run_id}")
                max_pages = run.pages_fetched + more_pages
        self.manager.resume(run_id, max_pages=max_pages, overrides=self.overrides)

    @Slot()
    def stop(self) -> None:
        """Stop the active run after the current page."""
        self._act(self.manager.stop)

    @Slot(dict)
    def setOverrides(self, overrides: dict) -> None:
        """New scraping settings from the app: for the next run started or resumed (a running run keeps
        its own); the cooldown shown, and whether Start is allowed, change at once. Never starts anything."""
        self._set_overrides(overrides)
        if self.manager is not None:
            self.poll()

    @Slot(dict)
    def setAutomation(self, prefs: dict) -> None:
        """Auto-resume and the sync interval, from the app (see desktop/automation.py)."""
        self.prefs = automation.parse_prefs(prefs)
        self._sync_attempts.clear()

    @Slot(list, list)
    def setHidden(self, artists: list, tracks: list) -> None:
        """The artists (names) and tracks ({"artist", "track"}) the user hid from the Overview and
        Insights, matched ignoring case. Stored plays are unchanged; only what the screens count."""
        names = tuple(str(n) for n in artists)
        pairs = tuple((str(t.get("artist", "")), str(t.get("track", ""))) for t in tracks)
        if (names, pairs) != (self.hidden_artists, self.hidden_tracks):
            self.hidden_artists, self.hidden_tracks = names, pairs
            self.plays.clear()
            self.hiddenChanged.emit()

    @Slot()
    def backup(self) -> None:
        """Copy the database to ``<its folder>/backups/`` (desktop/backup.py); never overwrites."""
        try:
            path = backup.backup(self.settings.database_url)
        except Exception as exc:  # noqa: BLE001 - shown in the window
            log.warning("backup failed", exc_info=True)
            self.backupFinished.emit("", f"{type(exc).__name__}: {exc}")
            return
        log.info("database backed up to %s", path)
        self.backupFinished.emit(str(path), "")

    def _milestones(self, session: Session, profiles: list[dict]) -> list[model.Notification]:
        try:
            found = self.milestones.check(session, profiles, overview.local_tz())
        except Exception:  # noqa: BLE001 - a note is never worth a failed poll
            log.warning("milestone check failed", exc_info=True)
            return []
        return [model.Notification("milestone", title, body) for title, body in found]

    def hidden(self) -> dict:
        """Keyword arguments for overview.overview() and insights.insights()."""
        return {"hidden": self.hidden_artists, "hidden_tracks": self.hidden_tracks}

    def _set_overrides(self, overrides: dict) -> None:
        self.overrides = scraping.sanitize(overrides, self.settings)
        self.effective = scraping.effective(self.settings, self.overrides)

    @Slot()
    def endCooldown(self) -> None:
        """The user confirmed "End cooldown now": forget the recorded CAPTCHA. Never starts anything
        (not even with auto-resume on)."""
        self._skip_auto_resume = True
        try:
            cooldown.clear_cooldown(self.settings)
        except OSError as exc:
            log.warning("could not end the cooldown: %s", exc)
            self.actionFinished.emit(f"could not end the cooldown: {exc}")
        if self.manager is not None:
            self.poll()

    @Slot(str, bool)
    def setEventFilter(self, min_level: str, current_run_only: bool) -> None:
        """Show events of ``min_level`` and above ("" = every level), of the shown run only or of all
        runs; reloads the list at once."""
        self._event_filter = (min_level, current_run_only)
        self._event_key = None
        if self.manager is not None:
            self.poll()

    def _refuse_while_quitting(self) -> bool:
        if self._quitting:
            self.actionFinished.emit("the app is quitting")
        return self._quitting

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
        except Exception as exc:  # noqa: BLE001 - e.g. the database is locked for a moment; try again next tick
            log.exception("polling the collection state failed")
            active = False
            self._failed_polls += 1
            if self._failed_polls == DB_ERROR_AFTER:
                self.databaseError.emit(f"the database can't be read: {type(exc).__name__}: {exc}")
        else:
            active = self._prev is not None and self._prev.owner != "none"
            if self._failed_polls >= DB_ERROR_AFTER:
                self.databaseError.emit("")
            self._failed_polls = 0
        if self._quitting and (self.manager is None or not self.manager.is_running):
            self._send_quit_ready()
        if self._timer is not None:
            self._timer.start(self.active_interval_ms if active or self._quitting else self.idle_interval_ms)

    def _poll(self) -> None:
        snap = model.snapshot(self.session_factory, self.effective, self.manager)
        if snap.needs_recovery and self.manager is not None and self.manager.recover():
            snap = model.snapshot(self.session_factory, self.effective, self.manager)
        min_level, current_only = self._event_filter
        key = (min_level or None, snap.run["id"] if current_only and snap.run else None)
        reset = key != self._event_key
        with self.session_factory() as s:
            after = None if reset else self._last_event_id
            events = model.events_since(s, after, run_id=key[1], min_level=key[0],
                                        limit=EVENT_BACKLOG if reset else 200)
            runs = [run_row(r) for r in model.recent_runs(s, RECENT_RUNS)]
            # Profiles only appear with a new run, and their totals change during one: look them up
            # when the runs change.
            if runs != self._runs:
                profiles = model.users(s)
                milestone_notes = self._milestones(s, profiles)
                self._totals = {u["username"]: u["total_scrobbles"] for u in profiles}
                self._user_rows = profiles
                users = [u["username"] for u in profiles]
                profile_rows = [profile_row(u) for u in profiles]
            else:
                users, profile_rows = self._users, self._profiles
                milestone_notes = []
        prev, self._prev = self._prev, snap
        total = self._totals.get(snap.run["username"]) if snap.run else None
        pace, summary = self.meter.update(snap, time.monotonic(), total)
        notes = automation.with_summary(model.transitions(prev, snap), summary,
                                        self._retries(summary) if summary else 0)
        if self._quitting:              # the app is closing: no "stopped" note for the run it stops
            notes = [n for n in notes if n.kind != "stopped"]
        notes = self._automate(prev, snap, notes) + milestone_notes
        if events:
            self._last_event_id = events[-1]["id"]
        elif reset:
            self._last_event_id = 0
        self._event_key = key
        self.snapshotReady.emit(snapshot_dict(snap, total, pace, self._today_for(snap)))
        if reset:
            self.eventsReset.emit([event_row(e) for e in events])
        elif events:
            self.eventsAppended.emit([event_row(e) for e in events])
        if runs != self._runs:
            self._runs = runs
            self.runsReady.emit(runs)
        if users != self._users:
            self._users = users
            self.usersReady.emit(users)
        if profile_rows != self._profiles:
            self._profiles = profile_rows
            self.profilesReady.emit(profile_rows)
        if notes:
            self.notificationsReady.emit([{"kind": n.kind, "title": n.title, "body": n.body} for n in notes])

    def _today_for(self, snap: model.Snapshot) -> tuple[int, str]:
        """Today's stored plays and the newest stored play of the shown run's profile; queried again
        only when its stored count or the local date changes."""
        if snap.run is None:
            return (-1, "")
        now = datetime.now().astimezone()
        key = (snap.run["username"], snap.stored_scrobbles, now.date())
        if key != self._today_key:
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
            with self.session_factory() as s:
                self._today = model.today(s, snap.run["username"], midnight)
            self._today_key = key
        return self._today

    def _retries(self, summary: automation.SessionSummary) -> int:
        with self.session_factory() as s:
            return s.scalar(select(func.count()).select_from(CollectionEvent).where(
                CollectionEvent.run_id == summary.run_id, CollectionEvent.kind.in_(automation.RETRY_KINDS),
                CollectionEvent.at >= summary.started_at)) or 0

    def _automate(self, prev: model.Snapshot | None, snap: model.Snapshot,
                  notes: list[model.Notification]) -> list[model.Notification]:
        """Auto-resume after a CAPTCHA cooldown and the scheduled sync, when the user turned them on."""
        if self._quitting or self.manager is None:
            return notes
        cooldown_ended = prev is not None and prev.cooldown is not None and snap.cooldown is None
        skip, self._skip_auto_resume = self._skip_auto_resume, self._skip_auto_resume and not cooldown_ended
        run_id = automation.auto_resume_run(prev, snap, self.prefs)
        if run_id is not None and not skip:
            done = self._auto_resumes.get(run_id, 0)
            if done >= automation.MAX_AUTO_RESUMES:
                return notes + [model.Notification(
                    "auto_resume_limit", f"Run #{run_id} not resumed",
                    f"Run #{run_id} hit {done} CAPTCHAs in a row; resume it yourself when you're ready.")]
            try:
                self.manager.resume(run_id, overrides=self.overrides)
            except Exception as exc:  # noqa: BLE001 - e.g. something else started collecting meanwhile
                log.warning("auto-resume of run %s failed: %s", run_id, exc)
                return notes
            self._auto_resumes[run_id] = done + 1
            log.info("auto-resumed run %s after its cooldown (%d of %d)", run_id, done + 1,
                     automation.MAX_AUTO_RESUMES)
            return [n for n in notes if n.kind != "cooldown_over"] + [model.Notification(
                "auto_resumed", f"Run #{run_id} resumed",
                f"Cooldown over: run #{run_id} resumed automatically ({done + 1} of "
                f"{automation.MAX_AUTO_RESUMES}).")]
        if time.monotonic() - self._born < automation.SYNC_GRACE_S:
            return notes
        now = datetime.now(UTC)
        user = automation.sync_due(snap, self.prefs, self._user_rows, now, self._sync_attempts)
        if user is not None:
            self._sync_attempts[user] = now
            try:
                self.manager.start(user, "incremental", None, resume_unfinished=True, overrides=self.overrides)
            except Exception as exc:  # noqa: BLE001
                log.warning("scheduled sync for %s failed to start: %s", user, exc)
            else:
                log.info("scheduled sync: started an incremental run for %s", user)
        return notes


class OverviewWorker(QObject):
    """The Overview screen's queries, on the backend thread: a child of the :class:`BackendWorker`,
    so it moves to that thread with it, and uses its database once ``startup`` opened it.

    Queries when QML selects a profile or range (:meth:`select`), and again when the selected
    profile's stored scrobble count changes (``profilesReady``, sent only when the profile list
    changed), at most every ``refresh_s`` seconds. A bucket change re-buckets the last result
    without a query (same profile, range and day). An unchanged poll computes nothing."""

    resultReady = Signal(dict)          # overview_result(); also on errors ({"request", "error"})

    def __init__(self, backend: BackendWorker, cache: images.ImageCache | None = None, tz: tzinfo | None = None,
                 refresh_s: float = OVERVIEW_REFRESH_S) -> None:
        super().__init__(backend)
        self.backend = backend
        self.cache = cache
        self.tz = tz                    # None: the machine's timezone, read at each computation
        self.refresh_s = refresh_s
        self.computations = 0           # database queries run (re-bucketing doesn't count)
        self._selection: tuple[str, str, str] | None = None
        self._stored: int | None = None     # the selected profile's stored count in the last result
        self._base: dict | None = None      # the last overview.overview() result ...
        self._base_key: tuple | None = None     # ... for (profile, range, local date); None: query again
        self._last_at: float | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._compute)
        backend.profilesReady.connect(self.profilesChanged)    # same thread once moved: direct
        backend.hiddenChanged.connect(self.hiddenChanged)

    @Slot()
    def hiddenChanged(self) -> None:
        self._base_key = None           # query again, now
        if self._selection is not None:
            self._timer.start(0)

    @Slot(str, str, str)
    def select(self, profile: str, range_key: str, bucket: str) -> None:
        self._selection = (profile, range_key, bucket)
        self._timer.start(0)            # several selections queued at once: only the last is computed

    @Slot(list)
    def profilesChanged(self, profiles: list) -> None:
        if self._selection is None or self._stored is None:
            return
        name = self._selection[0].lower()
        stored = next((p["stored"] for p in profiles if p["username"].lower() == name), None)
        if stored is None or stored == self._stored:
            return
        self._base_key = None           # the next computation queries, even for a bucket change
        if not self._timer.isActive():
            wait = 0.0 if self._last_at is None else self._last_at + self.refresh_s - time.monotonic()
            self._timer.start(max(0, int(wait * 1000)))

    @Slot()
    def _compute(self) -> None:
        if self._selection is None or self.backend.session_factory is None:
            return
        profile, range_key, bucket = request = self._selection
        tz = self.tz or overview.local_tz()
        key = (profile, range_key, datetime.now(tz).date())
        if self._base is not None and key == self._base_key:
            self.resultReady.emit(overview_result(overview.rebucket(self._base, bucket), request, self.cache))
            return
        started = time.perf_counter()
        try:
            with self.backend.session_factory() as s:
                data = overview.overview(s, profile, range_key, bucket, tz=tz, plays_cache=self.backend.plays,
                                         **self.backend.hidden())
        except Exception as exc:  # noqa: BLE001 - shown on the page; the next selection tries again
            log.exception("overview query failed")
            self._base_key = None
            self.resultReady.emit({"request": list(request), "error": f"{type(exc).__name__}: {exc}"})
            return
        finally:
            self._last_at = time.monotonic()
        self.computations += 1
        log.debug("overview %s computed in %.0f ms", request, (time.perf_counter() - started) * 1000)
        if data is None:
            self._base_key = None
            self.resultReady.emit({"request": list(request), "error": f"no stored data for {profile}"})
            return
        self._stored = data["stored"]
        self._base, self._base_key = data, key
        self.resultReady.emit(overview_result(data, request, self.cache))


class InsightsWorker(QObject):
    """The Insights screen's queries, on the backend thread (a child of the :class:`BackendWorker`,
    like :class:`OverviewWorker`, whose rules it follows): computed when QML selects a profile and
    range, and again when the selected profile's stored count changes (at most every ``refresh_s``
    seconds), never on a poll. Results are kept per (profile, range, local date) while the profile's
    stored count stays the same, so switching back to a range answers without a query. The plays
    read is shared with the Overview (``backend.plays``)."""

    resultReady = Signal(dict)          # insights_result(); also on errors ({"request", "error"})

    def __init__(self, backend: BackendWorker, cache: images.ImageCache | None = None, tz: tzinfo | None = None,
                 refresh_s: float = OVERVIEW_REFRESH_S) -> None:
        super().__init__(backend)
        self.backend = backend
        self.cache = cache
        self.tz = tz                    # None: the machine's timezone, read at each computation
        self.refresh_s = refresh_s
        self.computations = 0           # database queries run (cached answers don't count)
        self._selection: tuple[str, str] | None = None
        self._stored: dict[str, int] = {}       # lower-cased profile -> stored count (profilesReady)
        self._results: dict[tuple, tuple[int, dict]] = {}   # (profile, range, date) -> (stored, data)
        self._last_stored: int | None = None    # the selected profile's stored count in the last result
        self._last_at: float | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._compute)
        backend.profilesReady.connect(self.profilesChanged)    # same thread once moved: direct
        backend.hiddenChanged.connect(self.hiddenChanged)

    @Slot()
    def hiddenChanged(self) -> None:
        self._results.clear()
        if self._selection is not None:
            self._timer.start(0)

    @Slot(str, str)
    def select(self, profile: str, range_key: str) -> None:
        self._selection = (profile, range_key)
        self._timer.start(0)            # several selections queued at once: only the last is computed

    @Slot(list)
    def profilesChanged(self, profiles: list) -> None:
        self._stored = {p["username"].lower(): p["stored"] for p in profiles}
        if self._selection is None or self._last_stored is None:
            return
        stored = self._stored.get(self._selection[0].lower())
        if stored is None or stored == self._last_stored:
            return
        if not self._timer.isActive():
            wait = 0.0 if self._last_at is None else self._last_at + self.refresh_s - time.monotonic()
            self._timer.start(max(0, int(wait * 1000)))

    @Slot()
    def _compute(self) -> None:
        if self._selection is None or self.backend.session_factory is None:
            return
        profile, range_key = request = self._selection
        tz = self.tz or overview.local_tz()
        key = (profile.lower(), range_key, datetime.now(tz).date())
        known = self._stored.get(profile.lower())
        hit = self._results.get(key)
        if hit is not None and (known is None or hit[0] == known):
            self._last_stored = hit[0]
            self.resultReady.emit(insights_result(hit[1], request, self.cache))
            return
        started = time.perf_counter()
        try:
            with self.backend.session_factory() as s:
                data = insights.insights(s, profile, range_key, tz=tz, plays_cache=self.backend.plays,
                                         **self.backend.hidden())
        except Exception as exc:  # noqa: BLE001 - shown on the page; the next selection tries again
            log.exception("insights query failed")
            self.resultReady.emit({"request": list(request), "error": f"{type(exc).__name__}: {exc}"})
            return
        finally:
            self._last_at = time.monotonic()
        self.computations += 1
        log.debug("insights %s computed in %.0f ms", request, (time.perf_counter() - started) * 1000)
        if data is None:
            self.resultReady.emit({"request": list(request), "error": f"no stored data for {profile}"})
            return
        self._last_stored = data["stored"]
        self._results[key] = (data["stored"], data)
        while len(self._results) > INSIGHTS_CACHE:
            del self._results[next(iter(self._results))]
        self.resultReady.emit(insights_result(data, request, self.cache))


class ExploreWorker(QObject):
    """Search, the artist page and the year comparison, on the backend thread (a child of the
    :class:`BackendWorker`, like the screens' workers). Each request is answered once, with its
    request echoed so the bridge can drop answers it no longer waits for."""

    resultReady = Signal(str, dict)     # kind: "search" | "artist" | "compare"; {"request", ...} or {"request", "error"}

    def __init__(self, backend: BackendWorker, cache: images.ImageCache | None = None, tz: tzinfo | None = None,
                 now: Callable[[], datetime] | None = None) -> None:
        super().__init__(backend)
        self.backend = backend
        self.cache = cache
        self.tz = tz
        self.now = now
        self.computations = 0

    @Slot(str, str)
    def search(self, profile: str, text: str) -> None:
        self._answer("search", [profile, text],
                     lambda s, tz: explore.search(s, profile, text, **self.backend.hidden()))

    @Slot(str, str)
    def artist(self, profile: str, name: str) -> None:
        def run(s, tz):
            data = explore.artist_page(s, profile, name, tz=tz, now=self.now() if self.now else None)
            if data is None:
                return {"error": f"no stored plays by {name}"}
            first = data["candidates"][:1]
            path = self.cache.lookup(first[0]) if self.cache is not None and first else None
            return dict(data, image=QUrl.fromLocalFile(str(path)).toString() if path else "")
        self._answer("artist", [profile, name], run)

    @Slot(str, int, int)
    def compare(self, profile: str, year_a: int, year_b: int) -> None:
        self._answer("compare", [profile, year_a, year_b],
                     lambda s, tz: explore.compare_years(s, profile, year_a, year_b, tz=tz, **self.backend.hidden())
                     or {"error": f"no stored data for {profile}"})

    def _answer(self, kind: str, request: list, run) -> None:
        if self.backend.session_factory is None:
            self.resultReady.emit(kind, {"request": request, "error": "the database isn't open yet"})
            return
        try:
            with self.backend.session_factory() as s:
                data = run(s, self.tz or overview.local_tz())
        except Exception as exc:  # noqa: BLE001 - shown in the dialog; the next request tries again
            log.exception("%s failed", kind)
            data = {"error": f"{type(exc).__name__}: {exc}"}
        self.computations += 1
        self.resultReady.emit(kind, dict(data, request=request))


def _close_quietly(fetcher: Fetcher) -> None:
    try:
        fetcher.close()
    except Exception:  # noqa: BLE001 - best effort; the process is about to exit
        log.warning("could not close the fetcher", exc_info=True)


class ImagePrefetcher(QObject):
    """Warms the image cache for every screen a profile can show, on the backend thread: a child of
    the :class:`BackendWorker`, like the Overview and Insights workers.

    For each profile with plays and each range (the rolling ones, then each year with plays, newest
    first) it computes what the Overview and Insights would show, one range per tick, and hands each
    row's image candidates to ``prefetch`` (the downloader's background queue, which only works
    while no screen waits). Again for a profile whose stored count changed, at most every
    ``refresh_s`` seconds: a collection stores a page every few seconds, and walking every range
    after each would keep the backend thread computing (and holding the GIL) the whole time. Waits
    while ``pending()`` reports a long queue, and starts ``delay_ms`` after the first profile list."""

    def __init__(self, backend: BackendWorker, tz: tzinfo | None = None, *, delay_ms: int = PREFETCH_DELAY_MS,
                 tick_ms: int = PREFETCH_TICK_MS, refresh_s: float = PREFETCH_REFRESH_S) -> None:
        super().__init__(backend)
        self.backend = backend
        self.tz = tz
        self.refresh_s = refresh_s
        self._walked: dict[str, tuple[int, float]] = {}    # profile -> (stored count, when) of its last walk
        self.delay_ms, self.tick_ms = delay_ms, tick_ms
        self.prefetch: Callable[[list[str]], None] = lambda candidates: None   # the app sets the downloader's
        self.pending: Callable[[], int] = lambda: 0
        self.computed: list[tuple[str, str]] = []          # (profile, range) in order (tests)
        self._todo: list[tuple[str, int, str]] = []        # (profile, stored, range)
        self._done: set[tuple[str, int, str]] = set()
        self._started = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        backend.profilesReady.connect(self.profilesChanged)    # same thread once moved: direct

    @Slot(list)
    def profilesChanged(self, profiles: list) -> None:
        todo = []
        now = time.monotonic()
        for p in profiles:
            if p["stored"] <= 0:
                continue
            stored = p["stored"]
            walked = self._walked.get(p["username"])
            if walked is not None and walked[0] != stored and now - walked[1] < self.refresh_s:
                stored = walked[0]          # changed again too soon: keep the last walk's ranges
            else:
                self._walked[p["username"]] = (stored, now if walked is None or walked[0] != stored else walked[1])
            for range_key in (*overview.RANGES, *(f"y{y}" for y in p.get("years", []))):
                key = (p["username"], stored, range_key)
                if key not in self._done:
                    todo.append(key)
        self._todo = todo
        if todo and not self._timer.isActive():
            self._timer.start(self.tick_ms if self._started else self.delay_ms)
        self._started = True

    @Slot()
    def _tick(self) -> None:
        if not self._todo or self.backend.session_factory is None:
            return
        if self.pending() > PREFETCH_MAX_PENDING:
            self._timer.start(self.tick_ms)              # the downloader is busy: later
            return
        key = self._todo.pop(0)
        self._done.add(key)
        profile, _stored, range_key = key
        try:
            for candidates in self._candidates(profile, range_key):
                self.prefetch(candidates)
        except Exception:  # noqa: BLE001 - e.g. the database is busy: skip this range
            log.warning("image prefetch for %s %s failed", profile, range_key, exc_info=True)
        self.computed.append((profile, range_key))
        if self._todo:
            self._timer.start(self.tick_ms)

    def _candidates(self, profile: str, range_key: str) -> list[list[str]]:
        tz = self.tz or overview.local_tz()
        shared = plays.PlaysCache(size=1)       # one load for both screens; not the screens' own cache
        with self.backend.session_factory() as s:
            hidden = self.backend.hidden()
            ov = overview.overview(s, profile, range_key, tz=tz, plays_cache=shared, **hidden)
            ins = insights.insights(s, profile, range_key, tz=tz, plays_cache=shared, **hidden)
        rows = []
        if ov is not None:
            rows += [r["candidates"] for r in ov["artists"] + ov["tracks"]]
        if ins is not None:
            rows += [r["candidates"] for r in ins["albums"] + ins["repeats"]]
        return [list(c) for c in rows if c]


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

def snapshot_dict(snap: model.Snapshot, total_scrobbles: int | None = None,
                  pace: automation.Pace | None = None, today: tuple[int, str] = (-1, "")) -> dict:
    """The snapshot as QML-friendly scalars: 0 / "" / -1 stand for "none". ``total_scrobbles``: the
    shown run's profile total on Last.fm (``model.users``), if known; ``pace``: the RunMeter's."""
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
        "totalScrobbles": -1 if total_scrobbles is None else total_scrobbles,
        "needsRecovery": snap.needs_recovery, "profileInUse": snap.profile_in_use,
        "pagesPerMin": pace.pages_per_min or 0.0 if pace else 0.0,
        "etaSeconds": -1.0 if pace is None or pace.eta_s is None else pace.eta_s,
        "todayPlays": today[0], "lastPlayed": today[1],        # -1: no profile shown
    }


def profile_row(user: dict) -> dict:
    """A ``model.users`` entry for QML: -1 = unknown total, 0 = never collected."""
    collected = user["last_collected_at"]
    return {"username": user["username"], "stored": user["stored_scrobbles"],
            "total": -1 if user["total_scrobbles"] is None else user["total_scrobbles"],
            "lastCollected": collected.timestamp() * 1000 if collected else 0.0,
            "years": _years(user.get("first_played_at"), user.get("last_played_at"))}


def _years(first: datetime | None, last: datetime | None) -> list[int]:
    """The calendar years with stored plays, newest first (local years; a play near New Year can make
    the first or last year one with few or no plays)."""
    if first is None or last is None:
        return []
    lo = first.replace(tzinfo=first.tzinfo or UTC).astimezone()
    hi = last.replace(tzinfo=last.tzinfo or UTC).astimezone()
    return list(range(hi.year, lo.year - 1, -1))


def overview_result(data: dict, request: tuple, cache: images.ImageCache | None = None) -> dict:
    """``overview.overview()`` as flat QML-friendly values (-1 = unknown). A row whose first image
    candidate is cached already gets it as ``image`` (a file URL), so it shows without a fallback flash."""
    tiles, hero = data["tiles"], data["hero"] or {}

    return {
        "request": list(request), "profile": data["profile"], "range": data["range"], "bucket": data["bucket"],
        "scrobbles": tiles["scrobbles"], "artistCount": tiles["artists"], "albumCount": tiles["albums"],
        "trackCount": tiles["tracks"],
        "dailyAverage": -1.0 if tiles["dailyAverage"] is None else float(tiles["dailyAverage"]),
        "coverage": -1.0 if tiles["coverage"] is None else float(tiles["coverage"]),
        "heroName": hero.get("name", ""), "heroPlays": hero.get("plays", 0), "heroShare": float(hero.get("share", 0.0)),
        "heroTrack": hero.get("track", ""), "heroTrackPlays": hero.get("trackPlays", 0),
        "artists": _with_images(data["artists"], cache), "tracks": _with_images(data["tracks"], cache),
        "timeline": data["timeline"], "hours": data["hours"],
        "milestones": _milestones(data.get("milestones")),
        "onThisDay": data.get("onThisDay") or [],
    }


def _milestones(m: dict | None) -> dict:
    """``overview.milestones()`` for QML (dates as epoch ms); {} when there are none."""
    if not m:
        return {}
    return dict(m, first=m["first"].timestamp() * 1000, busiestDay=m["busiestDay"].timestamp() * 1000,
                streakEnd=m["streakEnd"].timestamp() * 1000)



def _with_images(items: list[dict], cache: images.ImageCache | None) -> list[dict]:
    """Rows with ``image``: the file URL of their first candidate if it is cached already, else ""."""
    out = []
    for item in items:
        first = item["candidates"][:1]
        path = cache.lookup(first[0]) if cache is not None and first else None
        out.append(dict(item, image=QUrl.fromLocalFile(str(path)).toString() if path else ""))
    return out


def insights_result(data: dict, request: tuple, cache: images.ImageCache | None = None) -> dict:
    """``insights.insights()`` for QML: the same plain values, with cached images on the album wall
    and on-repeat rows."""
    out = {k: v for k, v in data.items() if k not in ("albums", "repeats", "total")}
    return dict(out, request=list(request), total=-1 if data["total"] is None else data["total"],
                albums=_with_images(data["albums"], cache), repeats=_with_images(data["repeats"], cache))


def run_row(run: dict) -> dict:
    return {"runId": run["id"], "status": run["status"], "username": run["username"], "mode": run["mode"],
            "pages": run["pages_fetched"], "started": _local(run["started_at"] or run["created_at"]),
            "updated": _local(run["updated_at"])}


def event_row(ev: dict) -> dict:
    return {"eventId": ev["id"], "runId": ev["run_id"] or 0, "at": _local(ev["at"]), "level": ev["level"],
            "kind": ev["kind"], "step": ev["step"] or "", "message": ev["message"] or ""}


def _local(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S") if dt is not None else ""
