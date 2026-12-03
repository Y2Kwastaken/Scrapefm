"""Desktop app shell (offscreen Qt): backend worker, bridge, QML smoke test, CLI fallback."""

import os
import sys
import threading
import time
from datetime import timedelta

import pytest

pytest.importorskip("PySide6")

import shiboken6  # noqa: E402
from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QSettings, Qt, Slot, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickWindow  # noqa: E402

from lastfm_scraper.collector import CallableFetcher  # noqa: E402
from lastfm_scraper.collector.lock import CollectorLock  # noqa: E402
from lastfm_scraper.cooldown import record_captcha  # noqa: E402
from lastfm_scraper.desktop.app import create_application, load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection  # noqa: E402
from lastfm_scraper.desktop.worker import (  # noqa: E402
    BackendWorker, InsightsWorker, OverviewWorker, start_backend, stop_backend)
from tests.fake_site import FakeSite, make_user  # noqa: E402

THEMES = {"Graphite": "#222226", "Midnight": "#0f1420", "OLED Black": "#000000", "Rosewood": "#1c1716",
          "Violet": "#17141f", "Light": "#fafafb"}


@pytest.fixture(scope="session")
def qapp(tmp_path_factory):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # Theme choice (QSettings) goes to a temp dir, never to ~/.config.
    QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope,
                      str(tmp_path_factory.mktemp("qsettings")))
    # So does "Start at login" (and the launcher entry), unless a test sets its own dirs.
    saved = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME")}
    os.environ["XDG_CONFIG_HOME"] = str(tmp_path_factory.mktemp("xdg-config"))
    os.environ["XDG_DATA_HOME"] = str(tmp_path_factory.mktemp("xdg-data"))
    yield create_application([sys.argv[0]])
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture
def qt_messages(qapp):
    """Qt's warnings (QML errors included) while the test runs."""
    messages: list[str] = []

    def handler(mode, context, message):
        # Qt's animation driver sometimes logs this harmless race when a window goes away.
        if message.endswith("stopAnimationDriver: driver is not running"):
            return
        if mode.name != "QtDebugMsg" and mode.name != "QtInfoMsg":
            messages.append(f"{mode.name} [{context.category}] {message}")

    previous = qInstallMessageHandler(handler)
    yield messages
    qInstallMessageHandler(previous)


def spin(qapp, condition, timeout=10.0):
    """Process Qt events until ``condition()`` holds; fail after ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("condition not reached in time")
        qapp.processEvents()
        time.sleep(0.005)


@pytest.fixture
def site():
    user = make_user("alice", n_plays=23)
    user.loved = [(p.artist, p.track, p.at + timedelta(minutes=1)) for p in user.plays[:7]]
    return FakeSite(user, page_size=5)


class Recorder(QObject):
    def __init__(self):
        super().__init__()
        self.notes: list[dict] = []

    @Slot(list)
    def record(self, notes):
        self.notes.extend(notes)


@pytest.fixture
def backend(qapp, qt_messages, session_factory, settings, site):
    """``make(fetch)`` starts a worker thread over the fake site; all are stopped (cleanly) afterwards."""
    started = []

    def make(fetch=None):
        collection = Collection()
        worker = BackendWorker(settings, session_factory, lambda: CallableFetcher(fetch or site.fetch),
                               active_interval_ms=20, idle_interval_ms=20)
        recorder = Recorder()
        worker.notificationsReady.connect(recorder.record)
        collection.attach(worker)
        thread = start_backend(worker)
        started.append((worker, thread))
        spin(qapp, lambda: collection.ready)
        return collection, worker, recorder

    yield make
    for worker, thread in started:
        if worker.manager is not None:
            assert worker.manager.wait(10)
        assert stop_backend(worker, thread)
        assert thread.isFinished()
    assert qt_messages == []


def blocking(site):
    """A fetch that waits for ``gate`` after signalling ``fetching``."""
    gate, fetching = threading.Event(), threading.Event()

    def fetch(url):
        fetching.set()
        gate.wait(10)
        return site.fetch(url)

    return fetch, gate, fetching


# --------------------------------------------------------------------------- worker

def test_start_slot_completes_a_run(qapp, backend):
    collection, worker, recorder = backend()
    assert (collection.state, collection.runId, collection.canStart) == ("idle", 0, True)
    collection.start("alice", "full", 0)
    spin(qapp, lambda: collection.runStatus == "completed" and collection.state == "idle")
    assert collection.runId > 0 and collection.owner == "none" and collection.lastError == ""
    assert collection.storedScrobbles == 23 and collection.pagesFetched > 0
    # Runs and events arrive in their own signals, right after the snapshot of the same poll.
    spin(qapp, lambda: [r["status"] for r in collection.runs.rows()] == ["completed"])
    spin(qapp, lambda: collection.events.rows()[-1]["kind"] == "run_completed")
    spin(qapp, lambda: [n["kind"] for n in recorder.notes] == ["completed"])


def test_collecting_in_the_app_then_stop(qapp, backend, site):
    fetch, gate, fetching = blocking(site)
    collection, worker, _ = backend(fetch)
    try:
        collection.start("alice", "full", 0)
        assert fetching.wait(5)
        spin(qapp, lambda: collection.state == "collecting" and collection.runStatus == "running")
        assert collection.owner == "app" and collection.canStop and not collection.canStart
        collection.stop()
        spin(qapp, lambda: collection.state == "stopping")
    finally:
        gate.set()
    spin(qapp, lambda: collection.runStatus == "stopped" and collection.state == "paused")
    assert collection.canResume and collection.resumableRunId == collection.runId
    run_id = collection.runId
    collection.resume(run_id, 0)
    spin(qapp, lambda: collection.runStatus == "completed")
    assert collection.runId == run_id


def test_action_errors_show_as_last_error(qapp, backend):
    collection, _, _ = backend()
    collection.resume(999, 0)
    spin(qapp, lambda: collection.lastError == "no run 999")
    collection.start("alice", "full", 0)
    spin(qapp, lambda: collection.lastError == "" and collection.runStatus == "completed")


def test_another_process_collecting(qapp, backend, settings):
    collection, _, _ = backend()
    other = CollectorLock(settings.collector_lock_file)
    assert other.acquire()
    try:
        spin(qapp, lambda: collection.owner == "other")
        assert collection.otherPid == os.getpid() and collection.state == "collecting"
        assert not (collection.canStart or collection.canResume or collection.canStop)
    finally:
        other.release()
    spin(qapp, lambda: collection.owner == "none" and collection.canStart)


def test_cooldown(qapp, backend, settings):
    collection, _, _ = backend()
    record_captcha(settings, "https://www.last.fm/user/alice")
    spin(qapp, lambda: collection.state == "cooldown")
    assert collection.cooldownUntil > time.time() * 1000 + 5 * 3600 * 1000
    assert not collection.canStart


def test_clean_thread_shutdown(qapp, qt_messages, session_factory, settings):
    worker = BackendWorker(settings, session_factory, lambda: CallableFetcher(lambda url: ""))
    collection = Collection()
    collection.attach(worker)
    overview, insights = OverviewWorker(worker), InsightsWorker(worker)     # children: move with it
    thread = start_backend(worker)
    spin(qapp, lambda: collection.ready)
    for child in (overview, insights):          # a refresh pending at quit (its timer runs on the thread)
        QMetaObject.invokeMethod(child._timer, "start", Qt.ConnectionType.BlockingQueuedConnection,
                                 Q_ARG(int, 60_000))
        assert child._timer.isActive()
    assert stop_backend(worker, thread)
    assert thread.isFinished() and not worker._timer.isActive()
    assert not overview._timer.isActive() and not insights._timer.isActive()
    del overview, insights
    shiboken6.delete(worker)                    # deleted from the main thread, like at exit
    for _ in range(10):
        qapp.processEvents()
    assert qt_messages == []


# --------------------------------------------------------------------------- QML smoke test

def test_window_icon_is_the_app_icon(qapp):
    icon = qapp.windowIcon()
    assert not icon.isNull()
    image = icon.pixmap(128, 128).toImage()
    assert image.pixelColor(64, 64) == QColor("#1C71D8")                # the tile, between two bars
    assert image.pixelColor(int(8 + 9 * 112 / 22), 64) == QColor("#FFFFFF")   # the tall bar
    assert image.pixelColor(2, 2).alpha() == 0                          # rounded corner
    engine = QQmlApplicationEngine()
    assert load_window(engine, Collection(), visible=False)
    [root] = engine.rootObjects()
    assert root.icon().cacheKey() == icon.cacheKey()                    # the window shows it
    del root, engine


def find(root, name):
    """An object by objectName, also among Repeater/ListView delegates (no QObject parent)."""
    stack, seen = [root], set()
    while stack:
        obj = stack.pop()
        key = shiboken6.getCppPointer(obj)[0]
        if key in seen:
            continue
        seen.add(key)
        if obj.objectName() == name:
            return obj
        stack.extend(obj.children())
        if isinstance(obj, QQuickItem):
            stack.extend(obj.childItems())
        if isinstance(obj, QQuickWindow):
            stack.append(obj.contentItem())
    raise AssertionError(f"no object named {name!r}")


def snap(**over):
    base = {"state": "idle", "owner": "none", "otherPid": 0, "runId": 3, "runStatus": "completed",
            "username": "alice", "mode": "full", "currentStep": "", "stepIndex": 0, "stepCount": 6,
            "pagesFetched": 40, "pauseReason": "", "pauseKind": "", "runError": "", "canStart": True,
            "canResume": False, "canStop": False, "resumableRunId": 0, "cooldownUntil": 0.0,
            "accountConfigured": True, "storedScrobbles": 2000, "needsRecovery": False, "profileInUse": False}
    return {**base, **over}


STATES = [
    (snap(), "Idle"),
    (snap(state="collecting", owner="app", runStatus="running", currentStep="scrobbles", stepIndex=1,
          canStart=False, canStop=True), "Collecting · run #3"),
    (snap(state="collecting", owner="other", otherPid=4242, runStatus="running", canStart=False),
     "Collecting in PID 4242 · run #3"),
    (snap(state="paused", runStatus="paused", pauseKind="budget", pauseReason="page budget of 40 reached",
          canResume=True, resumableRunId=3), "Paused · run #3 resumable"),
    (snap(state="error", runStatus="failed", runError="ParseError: no chartlist\ntraceback", canResume=True,
          resumableRunId=3), "Error · run #3 failed"),
]


def test_qml_loads_without_warnings_in_every_theme_page_and_state(qapp, qt_messages):
    engine = QQmlApplicationEngine()
    engine_warnings = []
    engine.warnings.connect(lambda ws: engine_warnings.extend(w.toString() for w in ws))
    collection = Collection()
    collection.events.append([{"eventId": i, "runId": 3, "at": "2026-12-01 10:00:0%d" % i, "level": level,
                               "kind": "info", "step": "", "message": f"event {i}"}
                              for i, level in enumerate(("debug", "info", "warning", "error"))])
    collection.runs.replace([{"runId": 3, "status": s, "username": "alice", "mode": "full", "pages": 40,
                              "started": "2026-12-01 10:00:00", "updated": "2026-12-01 10:05:00"}
                             for s in ("completed", "paused", "failed", "running", "stopped")])
    assert load_window(engine, collection)
    [root] = engine.rootObjects()
    label = find(root, "stateLabel")
    assert label.property("text") == "Starting…"

    for name, bg in THEMES.items():
        QMetaObject.invokeMethod(find(root, f"theme_{name}"), "click")
        qapp.processEvents()
        assert root.property("color") == QColor(bg), name
        for page_index, page in enumerate(("Collection", "Overview", "Insights")):
            QMetaObject.invokeMethod(find(root, f"page_{page}"), "click")
            qapp.processEvents()
            assert find(root, "pages").property("currentIndex") == page_index
            root.grabWindow()                       # render, so delegates and shaders run too
    # "Match system": Light while the desktop is light, else Graphite (offscreen: no preference).
    QMetaObject.invokeMethod(find(root, "theme_System"), "click")
    qapp.processEvents()
    light = qapp.styleHints().colorScheme() == Qt.ColorScheme.Light
    assert root.property("color") == QColor(THEMES["Light" if light else "Graphite"])
    assert find(root, "theme_System").property("checked") is True
    assert find(root, "theme_Graphite").property("checked") is False
    QMetaObject.invokeMethod(find(root, "theme_Light"), "click")          # the last pick stays Light
    QMetaObject.invokeMethod(find(root, "page_Collection"), "click")

    for state, text in STATES:
        collection.applySnapshot(state)
        qapp.processEvents()
        assert label.property("text") == text
        root.grabWindow()
    assert find(root, "busyBanner").property("visible") is False

    collection.applySnapshot(snap(state="collecting", owner="other", otherPid=4242, runStatus="running"))
    qapp.processEvents()
    assert find(root, "busyBanner").property("visible") is True
    assert find(root, "runMeta").property("text") == "alice · full · in PID 4242 (CLI)"

    until = time.time() * 1000 + (3600 + 2 * 60 + 3) * 1000
    collection.applySnapshot(snap(state="cooldown", runStatus="paused", pauseKind="captcha", cooldownUntil=until))
    spin(qapp, lambda: label.property("text").startswith("Cooldown 1:02:0"))
    assert find(root, "cooldownBanner").property("visible") is True
    collection.setLastError("run 3 is completed; only paused, stopped, failed runs can be resumed")
    qapp.processEvents()
    assert find(root, "errorBanner").property("visible") is True
    root.grabWindow()

    del root, label
    del engine                                                  # destroys it; Settings writes on the way out
    spin(qapp, lambda: QSettings().value("appearance/theme") == "Light")   # the last pick, kept for next time
    assert engine_warnings == [] and qt_messages == []
