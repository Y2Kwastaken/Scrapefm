"""QML-facing objects, registered as the QML module ``LastfmScrape 1.0``.

They live on the GUI thread and never touch the database: the backend worker sends them plain
data through queued signals (see :meth:`Collection.attach`), and their slots only emit requests
that the worker handles on its own thread.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime

from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QProcess,
    Property,
    QSettings,
    QStandardPaths,
    Qt,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QImage
from PySide6.QtQml import QJSEngine, QmlElement, QmlSingleton, QmlUncreatable

from lastfm_scraper.collector.collector import ALL_STEPS, MODES
from lastfm_scraper.config import Settings, get_settings, is_valid_username
from lastfm_scraper.desktop import automation, insights, integration, scraping
from lastfm_scraper.desktop.overview import BUCKETS, valid_range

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
    backupRequested = Signal()                  # to BackendWorker.backup
    backupChanged = Signal()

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
        self._backup = {"state": "", "path": "", "error": ""}     # state: "" | running | done | failed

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
        self.backupRequested.connect(worker.backup)
        worker.backupFinished.connect(self.applyBackup)

    @Slot()
    def backup(self) -> None:
        """Copy the database to its backups folder (BackendWorker.backup); one at a time."""
        if self._backup["state"] != "running":
            self._backup = {"state": "running", "path": "", "error": ""}
            self.backupChanged.emit()
            self.backupRequested.emit()

    @Slot(str, str)
    def applyBackup(self, path: str, error: str) -> None:
        self._backup = {"state": "failed" if error else "done", "path": path, "error": error}
        self.backupChanged.emit()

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
    backupState = Property(str, lambda self: self._backup["state"], notify=backupChanged)
    backupPath = Property(str, lambda self: self._backup["path"], notify=backupChanged)
    backupError = Property(str, lambda self: self._backup["error"], notify=backupChanged)
    backupFolderUrl = Property(str, lambda self: QUrl.fromLocalFile(str(Path(self._backup["path"]).parent)).toString()
                               if self._backup["path"] else "", notify=backupChanged)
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
    pagesPerMin = _field(float, "pagesPerMin", 0.0, snapshotChanged)     # this session's pace; 0 = not known yet
    etaSeconds = _field(float, "etaSeconds", -1.0, snapshotChanged)      # until all scrobbles are stored; -1 = unknown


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


# --------------------------------------------------------------------------- Scraping settings

@QmlElement
@QmlSingleton
class ScrapingSettings(QObject):
    """The "Scraping settings…" dialog's data (``ScrapingSettings.fields``, ``.values``, ``check()``).

    The app's overrides live in QSettings (group ``scraping``), never in ``.env``; ``base`` is the
    ``.env`` / built-in settings. Saving sends the overrides to the worker (:meth:`attach`), which
    uses them for the next run started or resumed and for the cooldown at once. Like
    :class:`Collection`, the app sets :attr:`instance`."""

    instance: ScrapingSettings | None = None

    changed = Signal()
    overridesChanged = Signal(dict)     # to BackendWorker.setOverrides (queued)
    automationChanged = Signal(dict)    # to BackendWorker.setAutomation (queued)
    endCooldownRequested = Signal()     # to BackendWorker.endCooldown (queued), after the user confirmed
    failed = Signal(str)                # saving was refused or failed (the app shows it)

    def __init__(self, base: Settings | None = None, store: QSettings | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.base = base if base is not None else get_settings()
        self._store = store if store is not None else QSettings()
        self._fields = scraping.describe(self.base)
        self._overrides = self._load()
        self._automation = self._load_automation()

    @staticmethod
    def create(engine: QJSEngine) -> ScrapingSettings:
        if ScrapingSettings.instance is None:
            ScrapingSettings.instance = ScrapingSettings()
        QJSEngine.setObjectOwnership(ScrapingSettings.instance, QJSEngine.ObjectOwnership.CppOwnership)
        return ScrapingSettings.instance

    def attach(self, worker: QObject) -> None:
        """Wire to a BackendWorker (on another thread: queued)."""
        self.overridesChanged.connect(worker.setOverrides)
        self.automationChanged.connect(worker.setAutomation)
        self.endCooldownRequested.connect(worker.endCooldown)

    @property
    def overrides(self) -> dict:
        """The stored overrides, as typed ``Settings`` values."""
        return dict(self._overrides)

    @property
    def automation(self) -> dict:
        """Auto-resume and the sync interval (``automation.Prefs.as_dict``)."""
        return self._automation.as_dict()

    def _load_automation(self) -> automation.Prefs:
        st = self._store
        st.beginGroup(automation.GROUP)
        try:
            raw = {key: st.value(key) for key in st.childKeys()}
        finally:
            st.endGroup()
        return automation.parse_prefs(raw)

    def _apply_automation(self, prefs: automation.Prefs) -> bool:
        st = self._store
        st.remove(automation.GROUP)
        if prefs != automation.Prefs():
            for key, value in prefs.as_dict().items():
                st.setValue(f"{automation.GROUP}/{key}", value)
        st.sync()
        if st.status() != QSettings.Status.NoError:
            log.warning("could not save the automation settings to %s", st.fileName())
            self.failed.emit(f"could not save the automation settings to {st.fileName()}")
            return False
        if prefs != self._automation:
            self._automation = prefs
            self.changed.emit()
            self.automationChanged.emit(prefs.as_dict())
        return True

    def _load(self) -> dict:
        st = self._store
        st.beginGroup(scraping.GROUP)
        try:
            raw = {key: st.value(key) for key in st.childKeys()}
        finally:
            st.endGroup()
        return scraping.sanitize(raw, self.base)

    def _write(self, overrides: dict) -> None:
        st = self._store
        st.remove(scraping.GROUP)
        for key, value in overrides.items():
            st.setValue(f"{scraping.GROUP}/{key}", value)
        st.sync()
        if st.status() != QSettings.Status.NoError:
            raise OSError(f"could not write {st.fileName()}")

    def _apply(self, overrides: dict) -> bool:
        try:
            self._write(overrides)
        except OSError as exc:
            log.warning("could not save the scraping settings: %s", exc)
            self.failed.emit(f"could not save the scraping settings: {exc}")
            return False
        if overrides != self._overrides:
            self._overrides = overrides
            self.changed.emit()
            self.overridesChanged.emit(dict(overrides))
        return True

    # ------------------------------------------------------------------ from QML

    @Slot("QVariantMap", result="QVariantMap")
    def check(self, values: dict) -> dict:
        """``{valid, errors: [messages], invalid: [keys], warning}`` for the dialog's current texts."""
        v = scraping.validate(values)
        errors, invalid = list(v.errors.values()), list(v.errors)
        _, sync_error = automation.check_sync_hours(values.get("sync_hours", 0))
        if sync_error:
            errors.append(sync_error)
            invalid.append("sync_hours")
        return {"valid": not errors, "errors": errors, "invalid": invalid, "warning": v.warning}

    @Slot("QVariantMap", result=bool)
    def save(self, values: dict) -> bool:
        """Store the dialog's values (only those that differ from ``.env``); refused if any is invalid."""
        v = scraping.validate(values)
        _, sync_error = automation.check_sync_hours(values.get("sync_hours", 0))
        if not v.valid or sync_error:
            errors = [*v.errors.values(), *([sync_error] if sync_error else [])]
            self.failed.emit("scraping settings not saved: " + "; ".join(errors))
            return False
        ok = self._apply(scraping.overrides_for(v.values, self.base))
        prefs = automation.parse_prefs({k: values[k] for k in ("auto_resume", "sync_hours") if k in values})
        return self._apply_automation(prefs) and ok

    @Slot()
    def reset(self) -> None:
        """Back to the ``.env`` / built-in values: clears every override; auto-resume and sync off."""
        self._apply({})
        self._apply_automation(automation.Prefs())

    @Slot()
    def endCooldown(self) -> None:
        """Only after the user confirmed: the worker deletes the recorded CAPTCHA. Nothing resumes."""
        self.endCooldownRequested.emit()

    # ------------------------------------------------------------------ properties

    def _get_values(self) -> dict:
        return scraping.shown_values(scraping.effective(self.base, self._overrides))

    def _get_automation(self) -> dict:
        return {"auto_resume": self._automation.auto_resume, "sync_hours": str(self._automation.sync_hours)}

    fields = Property("QVariantMap", lambda self: self._fields, constant=True)   # key -> label, unit, hint, ...
    values = Property("QVariantMap", _get_values, notify=changed)       # key -> effective value as shown text
    automationValues = Property("QVariantMap", _get_automation, notify=changed)   # auto_resume, sync_hours (text)
    defaults = Property("QVariantMap", lambda self: scraping.shown_values(self.base), constant=True)
    customized = Property(bool, lambda self: bool(self._overrides), notify=changed)


# --------------------------------------------------------------------------- Overview

def qt_is_image(data: bytes) -> bool:
    """The image cache's check that a download is a picture Qt can show (thread-safe: QImage only)."""
    return not QImage.fromData(data).isNull()


class _ImageRowsModel(_ListModel):
    """Rows with an ``image`` (a file URL, "" until one is cached) and, outside the roles, their
    image ``candidates`` in fallback order: the first is the one being tried."""

    @Slot(list)
    def replace(self, rows: list) -> None:
        self.beginResetModel()
        self._rows = [dict(r, candidates=list(r.get("candidates") or []), image=r.get("image") or "") for r in rows]
        self.endResetModel()

    def wanted(self) -> list[str]:
        """The URL each row without an image is waiting for."""
        return [r["candidates"][0] for r in self._rows if not r["image"] and r["candidates"]]

    def set_image(self, url: str, file_url: str) -> list[int]:
        """Show ``file_url`` in the rows trying ``url``; the rows changed."""
        role = Qt.ItemDataRole.UserRole + self.KEYS.index("image")
        changed = []
        for i, r in enumerate(self._rows):
            if r["candidates"][:1] == [url] and r["image"] != file_url:
                r["image"] = file_url
                changed.append(i)
                self.dataChanged.emit(self.index(i), self.index(i), [role])
        return changed

    def drop(self, url: str) -> list[str]:
        """``url`` failed: the rows trying it move on to their next candidate (returned)."""
        nxt = []
        for r in self._rows:
            if not r["image"] and r["candidates"][:1] == [url]:
                r["candidates"].pop(0)
                if r["candidates"]:
                    nxt.append(r["candidates"][0])
        return nxt


@QmlElement
@QmlUncreatable("TopArtistsModel comes from Overview.artists")
class TopArtistsModel(_ImageRowsModel):
    KEYS = ("rank", "name", "plays", "fraction", "image")


@QmlElement
@QmlUncreatable("TopTracksModel comes from Overview.tracks")
class TopTracksModel(_ImageRowsModel):
    KEYS = ("rank", "name", "artist", "plays", "image")


def _result(type_, key: str, default, notify: Signal) -> Property:
    return Property(type_, lambda self: self._data.get(key, default), notify=notify)


HIDDEN_KEY = "stats/hiddenArtists"      # QSettings: JSON list of artist names
HIDDEN_TRACKS_KEY = "stats/hiddenTracks"    # QSettings: JSON list of {"artist", "track"}


def load_hidden(store: QSettings) -> list[str]:
    """The stored hidden artists; anything unreadable counts as none."""
    try:
        names = json.loads(str(store.value(HIDDEN_KEY, "[]") or "[]"))
    except ValueError:
        return []
    return [n for n in names if isinstance(n, str) and n.strip()] if isinstance(names, list) else []


def load_hidden_tracks(store: QSettings) -> list[dict]:
    """The stored hidden tracks as {"artist", "track"}; anything unreadable is skipped."""
    try:
        rows = json.loads(str(store.value(HIDDEN_TRACKS_KEY, "[]") or "[]"))
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    return [{"artist": r["artist"], "track": r["track"]} for r in rows
            if isinstance(r, dict) and isinstance(r.get("artist"), str) and isinstance(r.get("track"), str)
            and r["artist"].strip() and r["track"].strip()]


def _track_key(artist: str, track: str) -> tuple[str, str]:
    return " ".join(artist.split()).casefold(), " ".join(track.split()).casefold()


@QmlElement
@QmlSingleton
class Overview(QObject):
    """The Overview screen for QML (``Overview.scrobbles``, ``Overview.timeline``, ...).

    Selection (profile, range, bucket) lives here; the first query waits until the page is shown
    (:meth:`setShown`), and so do image downloads. Results come from ``OverviewWorker`` (queued);
    a result for an older selection is dropped. Images: ``request_image`` hands URLs to the
    downloader, whose answers come back through :attr:`imageFinished` (queued)."""

    instance: Overview | None = None

    profilesChanged = Signal()
    selectionChanged = Signal()
    resultChanged = Signal()
    heroImageChanged = Signal()
    selectRequested = Signal(str, str, str)     # profile, range, bucket ("" = by span); to OverviewWorker.select
    imageFinished = Signal(str, str)            # url, file URL ("" = failed); from the download thread
    hiddenChanged = Signal()
    hiddenRequested = Signal(list, list)        # hidden artists, tracks; to BackendWorker.setHidden

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._hidden: list[str] = []        # artists hidden from both screens' stats (HIDDEN_KEY)
        self._hidden_tracks: list[dict] = []    # {"artist", "track"} (HIDDEN_TRACKS_KEY)
        self._store: QSettings | None = None
        self._profiles: list[dict] = []
        self._profile = ""
        self._range = "all"
        self._bucket = ""                   # requested: "" = the worker picks by span
        self._requested: tuple | None = None
        self._loading = False
        self._shown = False
        self._data: dict = {}
        self._artists = TopArtistsModel(self)
        self._tracks = TopTracksModel(self)
        self.request_image = lambda url: None   # the app sets the downloader's request
        self.imageFinished.connect(self._image_finished, Qt.ConnectionType.QueuedConnection)

    @staticmethod
    def create(engine: QJSEngine) -> Overview:
        if Overview.instance is None:
            Overview.instance = Overview()
        QJSEngine.setObjectOwnership(Overview.instance, QJSEngine.ObjectOwnership.CppOwnership)
        return Overview.instance

    def attach(self, worker: QObject, backend: QObject, store: QSettings | None = None) -> None:
        """Wire to an OverviewWorker and its BackendWorker (both on the backend thread: queued).
        ``store`` keeps the hidden artists (the app's QSettings; None: kept in memory only)."""
        backend.profilesReady.connect(self.setProfiles)
        worker.resultReady.connect(self.applyResult)
        self.selectRequested.connect(worker.select)
        self.hiddenRequested.connect(backend.setHidden)
        self._store = store
        if store is not None:
            self._hidden = load_hidden(store)
            self._hidden_tracks = load_hidden_tracks(store)
            self.hiddenChanged.emit()
        if self._hidden or self._hidden_tracks:
            self.hiddenRequested.emit(list(self._hidden), [dict(t) for t in self._hidden_tracks])

    # ------------------------------------------------------------------ hidden artists (from QML)

    @Slot(str, result=bool)
    def hideArtist(self, name: str) -> bool:
        """Hide an artist from the Overview and Insights. False for a blank or already hidden name."""
        name = " ".join(name.split())
        if not name or name.casefold() in {n.casefold() for n in self._hidden}:
            return False
        self._set_hidden(sorted([*self._hidden, name], key=str.casefold), self._hidden_tracks)
        return True

    @Slot(str)
    def unhideArtist(self, name: str) -> None:
        self._set_hidden([n for n in self._hidden if n.casefold() != name.casefold()], self._hidden_tracks)

    @Slot(str, str, result=bool)
    def hideTrack(self, artist: str, track: str) -> bool:
        """Hide one track (by its artist and title). False for a blank or already hidden one."""
        artist, track = " ".join(artist.split()), " ".join(track.split())
        if not artist or not track or _track_key(artist, track) in {_track_key(**t) for t in self._hidden_tracks}:
            return False
        tracks = sorted([*self._hidden_tracks, {"artist": artist, "track": track}],
                        key=lambda t: (t["track"].casefold(), t["artist"].casefold()))
        self._set_hidden(self._hidden, tracks)
        return True

    @Slot(str, str)
    def unhideTrack(self, artist: str, track: str) -> None:
        key = _track_key(artist, track)
        self._set_hidden(self._hidden, [t for t in self._hidden_tracks if _track_key(**t) != key])

    def _set_hidden(self, names: list[str], tracks: list[dict] | None = None) -> None:
        tracks = self._hidden_tracks if tracks is None else tracks
        if names == self._hidden and tracks == self._hidden_tracks:
            return
        self._hidden, self._hidden_tracks = names, tracks
        if self._store is not None:
            self._store.setValue(HIDDEN_KEY, json.dumps(names))
            self._store.setValue(HIDDEN_TRACKS_KEY, json.dumps(tracks))
            self._store.sync()
        self.hiddenChanged.emit()
        self.hiddenRequested.emit(list(names), [dict(t) for t in tracks])
        if self._requested is not None:     # the worker computes the shown selection again
            self._loading = True
            self.resultChanged.emit()

    def deliver_image(self, url: str, path: Path | None) -> None:
        """The downloader's result callback (any thread)."""
        self.imageFinished.emit(url, QUrl.fromLocalFile(str(path)).toString() if path else "")

    # ------------------------------------------------------------------ from the worker

    @Slot(list)
    def setProfiles(self, profiles: list) -> None:
        self._profiles = [dict(p) for p in profiles]
        names = [p["username"] for p in self._profiles]
        if self._profile not in names:
            # The most recently collected profile (the one a run just updated), else the first.
            ranked = sorted(self._profiles, key=lambda p: (-(p.get("lastCollected") or 0), p["username"].lower()))
            self._profile = ranked[0]["username"] if ranked else ""
            self._bucket = ""
            self.selectionChanged.emit()
        self.profilesChanged.emit()
        self._request()

    @Slot(dict)
    def applyResult(self, result: dict) -> None:
        if tuple(result.get("request") or ()) != self._requested:
            return                          # an older selection's
        self._loading = False
        self._data = dict(result)
        self._artists.replace(result.get("artists") or [])
        self._tracks.replace(result.get("tracks") or [])
        self.resultChanged.emit()
        self.heroImageChanged.emit()
        self.selectionChanged.emit()        # the bucket may have been picked by span
        self._request_images()

    @Slot(str, str)
    def _image_finished(self, url: str, file_url: str) -> None:
        if file_url:
            if 0 in self._artists.set_image(url, file_url):
                self.heroImageChanged.emit()
            self._tracks.set_image(url, file_url)
        elif self._shown:
            for nxt in dict.fromkeys(self._artists.drop(url) + self._tracks.drop(url)):
                self.request_image(nxt)

    # ------------------------------------------------------------------ from QML

    @Slot(str)
    def setProfile(self, name: str) -> None:
        if name != self._profile and name in [p["username"] for p in self._profiles]:
            self._profile, self._bucket = name, ""
            self.selectionChanged.emit()
            self.profilesChanged.emit()     # "Data as of" follows the profile
            self._request()

    @Slot(str)
    def setRange(self, key: str) -> None:
        if valid_range(key) and key != self._range:
            self._range, self._bucket = key, ""
            self.selectionChanged.emit()
            self._request()

    @Slot(str)
    def setBucket(self, bucket: str) -> None:
        if bucket in BUCKETS and bucket != self._get_bucket():
            self._bucket = bucket
            self.selectionChanged.emit()
            self._request()

    @Slot(bool)
    def setShown(self, shown: bool) -> None:
        """The page is on screen: query (the first time) and fetch the images it shows."""
        if shown != self._shown:
            self._shown = shown
            self._request_images()          # shown again: what the last result still waits for
            self._request()

    def _request(self) -> None:
        if not self._shown or not self._profile:
            return
        key = (self._profile, self._range, self._bucket)
        if key == self._requested:
            return
        self._requested = key
        self._loading = True
        self.resultChanged.emit()
        self.selectRequested.emit(*key)

    def _request_images(self) -> None:
        if self._shown and self._data:
            for url in dict.fromkeys(self._artists.wanted() + self._tracks.wanted()):
                self.request_image(url)

    # ------------------------------------------------------------------ properties

    def _profile_meta(self) -> dict:
        return next((p for p in self._profiles if p["username"] == self._profile), {})

    def _get_profiles(self) -> list[str]:
        return [p["username"] for p in self._profiles]

    def _get_profile(self) -> str:
        return self._profile

    def _get_range(self) -> str:
        return self._range

    def _get_bucket(self) -> str:
        """The bucket shown: the requested one, or the one the worker picked by span."""
        return self._bucket or self._data.get("bucket") or "day"

    def _get_ready(self) -> bool:
        return bool(self._data) and not self._data.get("error")

    def _get_loading(self) -> bool:
        return self._loading

    def _get_hero_image(self) -> str:
        rows = self._artists._rows
        return rows[0]["image"] if rows else ""

    def _get_artists(self) -> TopArtistsModel:
        return self._artists

    def _get_tracks(self) -> TopTracksModel:
        return self._tracks

    profiles = Property("QStringList", _get_profiles, notify=profilesChanged)
    asOf = Property(float, lambda self: float(self._profile_meta().get("lastCollected") or 0.0),
                    notify=profilesChanged)    # epoch ms of the profile's last collection; 0 = never
    stored = Property(int, lambda self: int(self._profile_meta().get("stored", 0)), notify=profilesChanged)
    total = Property(int, lambda self: int(self._profile_meta().get("total", -1)), notify=profilesChanged)
    years = Property("QVariantList", lambda self: list(self._profile_meta().get("years", [])),
                     notify=profilesChanged)   # the profile's years with plays, newest first (year ranges)
    hiddenArtists = Property("QStringList", lambda self: list(self._hidden), notify=hiddenChanged)
    hiddenTracks = Property("QVariantList", lambda self: [dict(t) for t in self._hidden_tracks],
                            notify=hiddenChanged)        # [{artist, track}]
    profile = Property(str, _get_profile, notify=selectionChanged)
    range = Property(str, _get_range, notify=selectionChanged)     # a RANGES entry or "y<year>"
    bucket = Property(str, _get_bucket, notify=selectionChanged)   # a BUCKETS entry
    ready = Property(bool, _get_ready, notify=resultChanged)
    loading = Property(bool, _get_loading, notify=resultChanged)
    heroImage = Property(str, _get_hero_image, notify=heroImageChanged)
    artists = Property(QObject, _get_artists, constant=True)
    tracks = Property(QObject, _get_tracks, constant=True)

    error = _result(str, "error", "", resultChanged)
    scrobbles = _result(int, "scrobbles", 0, resultChanged)
    artistCount = _result(int, "artistCount", 0, resultChanged)
    albumCount = _result(int, "albumCount", 0, resultChanged)
    trackCount = _result(int, "trackCount", 0, resultChanged)
    dailyAverage = _result(float, "dailyAverage", -1.0, resultChanged)   # -1 = no plays
    coverage = _result(float, "coverage", -1.0, resultChanged)           # % of the profile's Last.fm total; -1 = unknown
    heroName = _result(str, "heroName", "", resultChanged)               # "" = no plays in the range
    heroPlays = _result(int, "heroPlays", 0, resultChanged)
    heroShare = _result(float, "heroShare", 0.0, resultChanged)          # percent of the range's scrobbles
    heroTrack = _result(str, "heroTrack", "", resultChanged)
    heroTrackPlays = _result(int, "heroTrackPlays", 0, resultChanged)
    timeline = _result("QVariantList", "timeline", [], resultChanged)    # [{t: epoch ms of the bucket start, count}]
    hours = _result("QVariantList", "hours", [], resultChanged)          # 24 counts, local time
    onThisDay = _result("QVariantList", "onThisDay", [], resultChanged)   # [{primary, secondary, value, year, ...}]
    milestones = _result("QVariantMap", "milestones", {}, resultChanged)  # all-time highlights ("all" range); {} = none


# --------------------------------------------------------------------------- Insights

@QmlElement
@QmlUncreatable("AlbumWallModel comes from Insights.albums")
class AlbumWallModel(_ImageRowsModel):
    KEYS = ("rank", "name", "artist", "plays", "image")


@QmlElement
@QmlUncreatable("RepeatsModel comes from Insights.repeats")
class RepeatsModel(_ImageRowsModel):
    KEYS = ("rank", "name", "artist", "plays", "day", "image")


def _section(key: str, notify: Signal, type_: str = "QVariantMap") -> Property:
    return Property(type_, lambda self: self._data.get(key, insights.EMPTY[key]), notify=notify)


@QmlElement
@QmlSingleton
class Insights(QObject):
    """The Insights screen for QML (``Insights.recap``, ``Insights.streams``, ...).

    The profile and range are the Overview's (:meth:`follow`): one selection for both screens, so
    switching tabs keeps it. Like :class:`Overview`, the first query waits until the page is shown
    (:meth:`setShown`), results come from ``InsightsWorker`` (queued; an older selection's are
    dropped), and images go through ``request_image`` with answers on :attr:`imageFinished`."""

    instance: Insights | None = None

    resultChanged = Signal()
    selectRequested = Signal(str, str)          # profile, range; to InsightsWorker.select
    imageFinished = Signal(str, str)            # url, file URL ("" = failed); from the download thread

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._overview: Overview | None = None
        self._requested: tuple | None = None
        self._loading = False
        self._shown = False
        self._data: dict = {}
        self._albums = AlbumWallModel(self)
        self._repeats = RepeatsModel(self)
        self.request_image = lambda url: None   # the app sets the downloader's request
        self.imageFinished.connect(self._image_finished, Qt.ConnectionType.QueuedConnection)

    @staticmethod
    def create(engine: QJSEngine) -> Insights:
        if Insights.instance is None:
            Insights.instance = Insights()
        QJSEngine.setObjectOwnership(Insights.instance, QJSEngine.ObjectOwnership.CppOwnership)
        return Insights.instance

    def follow(self, overview: Overview) -> None:
        """Use ``overview``'s profile and range selection."""
        if self._overview is overview:
            return
        if self._overview is not None:
            self._overview.selectionChanged.disconnect(self._request)
        self._overview = overview
        overview.selectionChanged.connect(self._request)
        self._request()

    def attach(self, worker: QObject, overview: Overview) -> None:
        """Wire to an InsightsWorker (on the backend thread: queued) and follow ``overview``."""
        worker.resultReady.connect(self.applyResult)
        self.selectRequested.connect(worker.select)
        self.follow(overview)

    def deliver_image(self, url: str, path: Path | None) -> None:
        """The downloader's result callback (any thread)."""
        self.imageFinished.emit(url, QUrl.fromLocalFile(str(path)).toString() if path else "")

    # ------------------------------------------------------------------ from the worker

    @Slot(dict)
    def applyResult(self, result: dict) -> None:
        if tuple(result.get("request") or ()) != self._requested:
            return                          # an older selection's
        self._loading = False
        self._data = dict(result)
        self._albums.replace(result.get("albums") or [])
        self._repeats.replace(result.get("repeats") or [])
        self.resultChanged.emit()
        self._request_images()

    @Slot(str, str)
    def _image_finished(self, url: str, file_url: str) -> None:
        if file_url:
            self._albums.set_image(url, file_url)
            self._repeats.set_image(url, file_url)
        elif self._shown:
            for nxt in dict.fromkeys(self._albums.drop(url) + self._repeats.drop(url)):
                self.request_image(nxt)

    # ------------------------------------------------------------------ from QML

    @Slot(bool)
    def setShown(self, shown: bool) -> None:
        """The page is on screen: query (the first time for a selection) and fetch its images."""
        if shown != self._shown:
            self._shown = shown
            self._request_images()
            self._request()

    @Slot(result=str)
    def picturePath(self) -> str:
        """Where "Save as picture" writes: ``<Pictures>/Last.fm Scrape/<profile>-<range>-<time>.png``
        (the folder is created; "" if it can't be)."""
        ov = self._overview
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation) or str(Path.home())
        folder = Path(base) / "Last.fm Scrape"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("can't create %s", folder, exc_info=True)
            return ""
        name = f"{ov.profile if ov else 'insights'}-{ov.range if ov else ''}-{datetime.now():%Y%m%d-%H%M%S}.png"
        return str(folder / "".join(c if c.isalnum() or c in "-_." else "_" for c in name))

    @Slot(str, result=str)
    def fileUrl(self, path: str) -> str:
        return QUrl.fromLocalFile(path).toString()

    @Slot()
    def _request(self) -> None:
        ov = self._overview
        if not self._shown or ov is None or not ov.profile:
            return
        key = (ov.profile, ov.range)
        if key == self._requested:
            return
        self._requested = key
        self._loading = True
        self.resultChanged.emit()
        self.selectRequested.emit(*key)

    def _request_images(self) -> None:
        if self._shown and self._data:
            for url in dict.fromkeys(self._albums.wanted() + self._repeats.wanted()):
                self.request_image(url)

    # ------------------------------------------------------------------ properties

    ready = Property(bool, lambda self: bool(self._data) and not self._data.get("error"), notify=resultChanged)
    loading = Property(bool, lambda self: self._loading, notify=resultChanged)
    error = _result(str, "error", "", resultChanged)
    bucket = _result(str, "bucket", "day", resultChanged)          # the streams' and discovery's bucket
    albums = Property(QObject, lambda self: self._albums, constant=True)
    repeats = Property(QObject, lambda self: self._repeats, constant=True)
    recap = _section("recap", resultChanged)            # stats, headline, sentence, span (epoch ms)
    streams = _section("streams", resultChanged)        # {artists: [{name, plays}], points: [{t, counts}]}
    punch = _section("punch", resultChanged, "QVariantList")   # 168 counts, Monday 00:00 first, local time
    calendar = _section("calendar", resultChanged)      # {mode: month|year, cells, edges, max}
    discovery = _section("discovery", resultChanged)    # {points: [{t, artists, new}], newTotal, peak}
    sessions = _section("sessions", resultChanged)      # {count, median, longest, axisStart, axisEnd}
    stories = _section("stories", resultChanged)        # stories.stories(): eras, obsessions, ... as rows


@QmlElement
@QmlSingleton
class Explore(QObject):
    """Search, the artist page and the year comparison for QML, for the Overview's profile.

    Requests go to ``ExploreWorker`` (queued); an answer for anything but the latest request of its
    kind is dropped. ``openArtist`` asks the window to show the artist page (:attr:`artistOpened`);
    ``showMenu`` asks it for the artist/track menu (:attr:`menuRequested`), so every list shares one."""

    instance: Explore | None = None

    searchChanged = Signal()
    artistChanged = Signal()
    compareChanged = Signal()
    artistOpened = Signal()
    menuRequested = Signal(str, str)            # artist, track ("" = an artist row)
    searchRequested = Signal(str, str)          # profile, text; to ExploreWorker.search
    artistRequested = Signal(str, str)          # profile, name; to ExploreWorker.artist
    compareRequested = Signal(str, int, int)    # profile, year, year; to ExploreWorker.compare
    imageFinished = Signal(str, str)            # url, file URL ("" = failed); from the download thread

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._overview: Overview | None = None
        self._pending: dict[str, list | None] = {"search": None, "artist": None, "compare": None}
        self._data: dict[str, dict] = {"search": {}, "artist": {}, "compare": {}}
        self._candidates: list[str] = []        # the artist image's untried candidates
        self._artist_image = ""
        self.request_image = lambda url: None   # the app sets the downloader's request
        self.imageFinished.connect(self._image_finished, Qt.ConnectionType.QueuedConnection)

    @staticmethod
    def create(engine: QJSEngine) -> Explore:
        if Explore.instance is None:
            Explore.instance = Explore()
        QJSEngine.setObjectOwnership(Explore.instance, QJSEngine.ObjectOwnership.CppOwnership)
        return Explore.instance

    def follow(self, overview: Overview) -> None:
        self._overview = overview

    def attach(self, worker: QObject, overview: Overview) -> None:
        """Wire to an ExploreWorker (on the backend thread: queued) and use ``overview``'s profile."""
        worker.resultReady.connect(self.applyResult)
        self.searchRequested.connect(worker.search)
        self.artistRequested.connect(worker.artist)
        self.compareRequested.connect(worker.compare)
        self.follow(overview)

    def deliver_image(self, url: str, path: Path | None) -> None:
        """The downloader's result callback (any thread)."""
        self.imageFinished.emit(url, QUrl.fromLocalFile(str(path)).toString() if path else "")

    def _profile(self) -> str:
        return self._overview.profile if self._overview is not None else ""

    # ------------------------------------------------------------------ from QML

    @Slot(str)
    def search(self, text: str) -> None:
        text = text.strip()
        if not text or not self._profile():
            self._pending["search"] = None
            self._data["search"] = {}
            self.searchChanged.emit()
            return
        self._pending["search"] = [self._profile(), text]
        self.searchChanged.emit()
        self.searchRequested.emit(self._profile(), text)

    @Slot(str)
    def openArtist(self, name: str) -> None:
        if not name or not self._profile():
            return
        self._pending["artist"] = [self._profile(), name]
        self._data["artist"] = {}
        self._candidates, self._artist_image = [], ""
        self.artistChanged.emit()
        self.artistOpened.emit()
        self.artistRequested.emit(self._profile(), name)

    @Slot(int, int)
    def compareYears(self, year_a: int, year_b: int) -> None:
        if not self._profile():
            return
        self._pending["compare"] = [self._profile(), year_a, year_b]
        self.compareChanged.emit()
        self.compareRequested.emit(self._profile(), year_a, year_b)

    @Slot(str, str)
    def showMenu(self, artist: str, track: str) -> None:
        if artist:
            self.menuRequested.emit(artist, track)

    # ------------------------------------------------------------------ from the worker

    @Slot(str, dict)
    def applyResult(self, kind: str, result: dict) -> None:
        if kind not in self._pending or list(result.get("request") or []) != self._pending[kind]:
            return                              # an older request's
        self._pending[kind] = None
        self._data[kind] = dict(result)
        if kind == "artist":
            self._artist_image = result.get("image", "")
            self._candidates = [] if self._artist_image else list(result.get("candidates") or [])
            self._next_image()
        {"search": self.searchChanged, "artist": self.artistChanged, "compare": self.compareChanged}[kind].emit()

    def _next_image(self) -> None:
        if self._candidates:
            self.request_image(self._candidates[0])

    @Slot(str, str)
    def _image_finished(self, url: str, file_url: str) -> None:
        if not self._candidates or url != self._candidates[0]:
            return
        if file_url:
            self._candidates, self._artist_image = [], file_url
            self.artistChanged.emit()
        else:
            self._candidates.pop(0)
            self._next_image()

    # ------------------------------------------------------------------ properties

    searching = Property(bool, lambda self: self._pending["search"] is not None, notify=searchChanged)
    results = Property("QVariantMap", lambda self: self._data["search"], notify=searchChanged)
    artistLoading = Property(bool, lambda self: self._pending["artist"] is not None, notify=artistChanged)
    artist = Property("QVariantMap", lambda self: self._data["artist"], notify=artistChanged)
    artistImage = Property(str, lambda self: self._artist_image, notify=artistChanged)
    comparing = Property(bool, lambda self: self._pending["compare"] is not None, notify=compareChanged)
    comparison = Property("QVariantMap", lambda self: self._data["compare"], notify=compareChanged)

