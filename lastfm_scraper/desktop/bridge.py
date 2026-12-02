"""QML-facing objects, registered as the QML module ``LastfmScrape 1.0``.

They live on the GUI thread and never touch the database: the backend worker sends them plain
data through queued signals (see :meth:`Collection.attach`), and their slots only emit requests
that the worker handles on its own thread.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, QObject, Property, Qt, Signal, Slot
from PySide6.QtQml import QJSEngine, QmlElement, QmlSingleton, QmlUncreatable

QML_IMPORT_NAME = "LastfmScrape"
QML_IMPORT_MAJOR_VERSION = 1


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
    # Requests for the worker thread (queued); see BackendWorker.start/resume/stop/poll.
    startRequested = Signal(str, str, int)
    resumeRequested = Signal(int, int)
    stopRequested = Signal()
    refreshRequested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._snap: dict = {}
        self._last_error = ""
        self._runs = RunsModel(self)
        self._events = EventsModel(parent=self)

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
        worker.runsReady.connect(self._runs.replace)
        worker.actionFinished.connect(self.setLastError)
        self.startRequested.connect(worker.start)
        self.resumeRequested.connect(worker.resume)
        self.stopRequested.connect(worker.stop)
        self.refreshRequested.connect(worker.poll)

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

    # ------------------------------------------------------------------ to the worker

    @Slot(str, str, int)
    def start(self, username: str, mode: str = "incremental", max_pages: int = 0) -> None:
        self.startRequested.emit(username, mode, max_pages)

    @Slot(int, int)
    def resume(self, run_id: int, max_pages: int = 0) -> None:
        self.resumeRequested.emit(run_id, max_pages)

    @Slot()
    def stop(self) -> None:
        self.stopRequested.emit()

    @Slot()
    def refresh(self) -> None:
        self.refreshRequested.emit()

    # ------------------------------------------------------------------ properties

    def _ready(self) -> bool:
        return bool(self._snap)

    def _get_last_error(self) -> str:
        return self._last_error

    def _get_runs(self) -> RunsModel:
        return self._runs

    def _get_events(self) -> EventsModel:
        return self._events

    ready = Property(bool, _ready, notify=snapshotChanged)
    lastError = Property(str, _get_last_error, notify=lastErrorChanged)
    runs = Property(QObject, _get_runs, constant=True)
    events = Property(QObject, _get_events, constant=True)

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
    needsRecovery = _field(bool, "needsRecovery", False, snapshotChanged)
