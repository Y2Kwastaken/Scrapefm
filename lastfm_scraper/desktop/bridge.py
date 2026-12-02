"""QML-facing objects, registered as the QML module ``LastfmScrape 1.0``.

They live on the GUI thread and never touch the database: the backend worker sends them plain
data through queued signals (see :meth:`Collection.attach`), and their slots only emit requests
that the worker handles on its own thread.
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, QObject, QProcess, Property, Qt, Signal, Slot
from PySide6.QtQml import QJSEngine, QmlElement, QmlSingleton, QmlUncreatable

from lastfm_scraper.collector.collector import ALL_STEPS, MODES
from lastfm_scraper.config import is_valid_username
from lastfm_scraper.desktop import integration

log = logging.getLogger(__name__)

QML_IMPORT_NAME = "LastfmScrape"
QML_IMPORT_MAJOR_VERSION = 1

EVENT_LEVELS = ("info", "warning", "")      # the event filter's choices: info+, warning+, all


def launch_manual_login() -> str:
    """Start ``lastfm-scrape manual-login`` (a Chromium window on the scraper's profile) as a detached
    process, so the app never waits for it. Returns "" or an error message."""
    ok, _pid = QProcess.startDetached(sys.executable, ["-m", "lastfm_scraper.cli", "manual-login"])
    if not ok:
        return "could not start the manual login"
    log.info("manual login started (PID %s)", _pid)
    return ""


def start_error(username: str, mode: str, more_pages: int, steps: list) -> str:
    """Why a start request is invalid ("" if it is fine)."""
    if not is_valid_username(username):
        return f"not a valid Last.fm profile name: {username!r}"
    if mode not in MODES:
        return f"mode must be one of {', '.join(MODES)}"
    if more_pages < 0:
        return "the page budget must be a positive number"
    unknown = [step for step in steps if step not in ALL_STEPS]
    if unknown:
        return f"unknown steps: {', '.join(map(str, unknown))}"
    return ""


class _ListModel(QAbstractListModel):
    """A list of dicts with fixed keys, one role per key."""

    KEYS: tuple[str, ...] = ()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008 - Qt's signature
        return 0 if parent.isValid() else len(self._rows)

    def roleNames(self) -> dict[int, QByteArray]:
        return {Qt.ItemDataRole.UserRole + i: QByteArray(k.encode()) for i, k in enumerate(self.KEYS)}

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        i = role - Qt.ItemDataRole.UserRole
        if not index.isValid() or not 0 <= index.row() < len(self._rows) or not 0 <= i < len(self.KEYS):
            return None
        return self._rows[index.row()].get(self.KEYS[i])

    def rows(self) -> list[dict]:
        return list(self._rows)


@QmlElement
@QmlUncreatable("RunsModel comes from Collection.runs")
class RunsModel(_ListModel):
    """Recent runs, newest first; replaced as a whole when they change."""

    KEYS = ("runId", "status", "username", "mode", "pages", "started", "updated")

    @Slot(list)
    def replace(self, rows: list) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()


@QmlElement
@QmlUncreatable("EventsModel comes from Collection.events")
class EventsModel(_ListModel):
    """The newest events, oldest first. Rows are only appended; the oldest drop off past ``limit``."""

    KEYS = ("eventId", "runId", "at", "level", "kind", "step", "message")

    def __init__(self, limit: int = 50, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.limit = limit

    @Slot(list)
    def append(self, rows: list) -> None:
        rows = list(rows)[-self.limit:]
        if not rows:
            return
        first = len(self._rows)
        self.beginInsertRows(QModelIndex(), first, first + len(rows) - 1)
        self._rows.extend(rows)
        self.endInsertRows()
        excess = len(self._rows) - self.limit
        if excess > 0:
            self.beginRemoveRows(QModelIndex(), 0, excess - 1)
            del self._rows[:excess]
            self.endRemoveRows()

    @Slot(list)
    def reset(self, rows: list) -> None:
        """Replace every row (the event filter changed)."""
        self.beginResetModel()
        self._rows = list(rows)[-self.limit:]
        self.endResetModel()


def _field(type_, key: str, default, notify: Signal) -> Property:
    return Property(type_, lambda self: self._snap.get(key, default), notify=notify)


@QmlElement
@QmlSingleton
class Collection(QObject):
    """Collection state for QML (``Collection.state``, ``Collection.runs``, ...).

    The app creates one instance and sets :attr:`instance` before loading QML; the QML engine gets
    that instance through :meth:`create` and never owns it."""

    instance: Collection | None = None

    snapshotChanged = Signal()
    lastErrorChanged = Signal()
    profilesChanged = Signal()
    eventFilterChanged = Signal()
    # Requests for the worker thread (queued); see BackendWorker.start/resume/stop/poll/setEventFilter.
    startRequested = Signal(str, str, int, list, bool)
    resumeRequested = Signal(int, int)
    stopRequested = Signal()
    refreshRequested = Signal()
    eventFilterRequested = Signal(str, bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._snap: dict = {}
        self._last_error = ""
        self._runs = RunsModel(self)
        self._events = EventsModel(parent=self)
        self._users: list[str] = []         # profiles in the database
        self._added: list[str] = []         # profiles added in the form; stored once a run starts
        self._event_level = "info"          # BackendWorker's DEFAULT_EVENT_FILTER
        self._event_current_run = True

    @staticmethod
    def create(engine: QJSEngine) -> Collection:
        if Collection.instance is None:
            Collection.instance = Collection()
        QJSEngine.setObjectOwnership(Collection.instance, QJSEngine.ObjectOwnership.CppOwnership)
        return Collection.instance

    def attach(self, worker: QObject) -> None:
        """Wire this object to a BackendWorker (which lives on another thread: queued both ways)."""
        worker.snapshotReady.connect(self.applySnapshot)
        worker.eventsAppended.connect(self._events.append)
        worker.eventsReset.connect(self._events.reset)
        worker.runsReady.connect(self._runs.replace)
        worker.usersReady.connect(self.setUsers)
        worker.actionFinished.connect(self.setLastError)
        self.startRequested.connect(worker.start)
        self.resumeRequested.connect(worker.resume)
        self.stopRequested.connect(worker.stop)
        self.refreshRequested.connect(worker.poll)
        self.eventFilterRequested.connect(worker.setEventFilter)

    # ------------------------------------------------------------------ from the worker

    @Slot(dict)
    def applySnapshot(self, snap: dict) -> None:
        if snap != self._snap:
            self._snap = dict(snap)
            self.snapshotChanged.emit()

    @Slot(str)
    def setLastError(self, message: str) -> None:
        if message != self._last_error:
            self._last_error = message
            self.lastErrorChanged.emit()

    @Slot(list)
    def setUsers(self, users: list) -> None:
        self._users = list(users)
        known = {u.lower() for u in self._users}
        self._added = [name for name in self._added if name.lower() not in known]
        self.profilesChanged.emit()

    # ------------------------------------------------------------------ to the worker

    @Slot(str, str, int, list, bool)
    def start(self, username: str, mode: str = "incremental", more_pages: int = 0, steps: list | None = None,
              resume_unfinished: bool = True) -> None:
        """Start a run, or continue an unfinished one of the same mode and steps (``resume_unfinished``).
        ``steps`` empty: the default steps. ``more_pages`` > 0: pause after that many more pages."""
        steps = list(steps or [])
        error = start_error(username, mode, more_pages, steps)
        if error:
            self.setLastError(error)
            return
        self.startRequested.emit(username, mode, more_pages, steps, resume_unfinished)

    @Slot(int, int)
    def resume(self, run_id: int, more_pages: int = 0) -> None:
        """Resume a run; ``more_pages`` > 0: pause after that many more pages."""
        if more_pages < 0:
            self.setLastError("the page budget must be a positive number")
            return
        self.resumeRequested.emit(run_id, more_pages)

    @Slot()
    def stop(self) -> None:
        self.stopRequested.emit()

    @Slot()
    def refresh(self) -> None:
        self.refreshRequested.emit()

    @Slot(str, str)
    def setEventFilter(self, min_level: str, run: str) -> None:
        """``min_level``: "info", "warning" or "" (every level); ``run``: "current" or "all"."""
        if min_level not in EVENT_LEVELS or run not in ("current", "all"):
            return
        current = run == "current"
        if (min_level, current) != (self._event_level, self._event_current_run):
            self._event_level, self._event_current_run = min_level, current
            self.eventFilterChanged.emit()
            self.eventFilterRequested.emit(min_level, current)

    # ------------------------------------------------------------------ form helpers (no worker)

    @Slot(str, result=bool)
    def isValidUsername(self, name: str) -> bool:
        return is_valid_username(name)

    @Slot(str, result=str)
    def addProfile(self, name: str) -> str:
        """Add a profile to the list (the database learns it when a run starts). Returns the name to
        select: the existing spelling if it is known already, "" if ``name`` is not valid."""
        name = name.strip()
        if not is_valid_username(name):
            return ""
        for known in self._users + self._added:
            if known.lower() == name.lower():
                return known
        self._added.append(name)
        self.profilesChanged.emit()
        return name

    @Slot()
    def manualLogin(self) -> None:
        """Open the manual login (detached), unless something collects: it uses the scraper's profile."""
        if self._snap.get("owner", "none") != "none":
            self.setLastError("manual login is unavailable while a collection runs")
            return
        self.setLastError(launch_manual_login())

    # ------------------------------------------------------------------ properties

    def _ready(self) -> bool:
        return bool(self._snap)

    def _get_last_error(self) -> str:
        return self._last_error

    def _get_runs(self) -> RunsModel:
        return self._runs

    def _get_events(self) -> EventsModel:
        return self._events

    def _get_profiles(self) -> list[str]:
        return sorted(self._users + self._added, key=str.lower)

    def _get_event_level(self) -> str:
        return self._event_level

    def _get_event_run(self) -> str:
        return "current" if self._event_current_run else "all"

    ready = Property(bool, _ready, notify=snapshotChanged)
    lastError = Property(str, _get_last_error, notify=lastErrorChanged)
    runs = Property(QObject, _get_runs, constant=True)
    events = Property(QObject, _get_events, constant=True)
    profiles = Property("QStringList", _get_profiles, notify=profilesChanged)   # known + added, sorted
    eventLevel = Property(str, _get_event_level, notify=eventFilterChanged)    # an EVENT_LEVELS entry
    eventRun = Property(str, _get_event_run, notify=eventFilterChanged)        # "current" | "all"

    state = _field(str, "state", "idle", snapshotChanged)              # error|cooldown|collecting|stopping|paused|idle
    owner = _field(str, "owner", "none", snapshotChanged)              # app|other|none
    otherPid = _field(int, "otherPid", 0, snapshotChanged)
    runId = _field(int, "runId", 0, snapshotChanged)
    runStatus = _field(str, "runStatus", "", snapshotChanged)
    username = _field(str, "username", "", snapshotChanged)
    mode = _field(str, "mode", "", snapshotChanged)
    currentStep = _field(str, "currentStep", "", snapshotChanged)
    stepIndex = _field(int, "stepIndex", 0, snapshotChanged)
    stepCount = _field(int, "stepCount", 0, snapshotChanged)
    pagesFetched = _field(int, "pagesFetched", 0, snapshotChanged)
    pauseReason = _field(str, "pauseReason", "", snapshotChanged)
    pauseKind = _field(str, "pauseKind", "", snapshotChanged)
    runError = _field(str, "runError", "", snapshotChanged)
    canStart = _field(bool, "canStart", False, snapshotChanged)
    canResume = _field(bool, "canResume", False, snapshotChanged)
    canStop = _field(bool, "canStop", False, snapshotChanged)
    resumableRunId = _field(int, "resumableRunId", 0, snapshotChanged)
    cooldownUntil = _field(float, "cooldownUntil", 0.0, snapshotChanged)   # epoch ms; 0 = no cooldown
    accountConfigured = _field(bool, "accountConfigured", False, snapshotChanged)
    storedScrobbles = _field(int, "storedScrobbles", -1, snapshotChanged)  # -1 = no run yet
    totalScrobbles = _field(int, "totalScrobbles", -1, snapshotChanged)    # the profile's total; -1 = unknown
    needsRecovery = _field(bool, "needsRecovery", False, snapshotChanged)
    profileInUse = _field(bool, "profileInUse", False, snapshotChanged)   # the browser profile is open elsewhere


@QmlElement
@QmlSingleton
class Autostart(QObject):
    """"Start at login", shared by the toolbar menu and the tray menu (``Autostart.enabled``).

    The state is whether the autostart entry exists (see :mod:`integration`), read again by
    :meth:`refresh` when a menu opens. Like :class:`Collection`, the app sets :attr:`instance`."""

    instance: Autostart | None = None

    enabledChanged = Signal()
    failed = Signal(str)            # writing or removing the entry failed (the app shows it)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._enabled = integration.autostart_enabled()

    @staticmethod
    def create(engine: QJSEngine) -> Autostart:
        if Autostart.instance is None:
            Autostart.instance = Autostart()
        QJSEngine.setObjectOwnership(Autostart.instance, QJSEngine.ObjectOwnership.CppOwnership)
        return Autostart.instance

    @Slot()
    def refresh(self) -> None:
        enabled = integration.autostart_enabled()
        if enabled != self._enabled:
            self._enabled = enabled
            self.enabledChanged.emit()

    @Slot(bool)
    def setEnabled(self, enabled: bool) -> None:
        try:
            integration.set_autostart(enabled)
        except OSError as exc:
            log.warning("could not change Start at login: %s", exc)
            self.failed.emit(f"could not {'turn on' if enabled else 'turn off'} Start at login: {exc}")
        self._enabled = integration.autostart_enabled()
        self.enabledChanged.emit()      # also when unchanged: a menu that toggled itself shows the state again

    def _get_enabled(self) -> bool:
        return self._enabled

    enabled = Property(bool, _get_enabled, notify=enabledChanged)
