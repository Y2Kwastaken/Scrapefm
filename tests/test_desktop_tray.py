"""Desktop app phase 2b (offscreen Qt): tray icon and menu, notifications, close to tray,
--hidden, single instance and safe quit. The tray is a fake: nothing reaches the real desktop."""

import gc
import socket
import threading
import time

import pytest

pytest.importorskip("PySide6")

import shiboken6  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QSettings, Signal  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QSystemTrayIcon  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from lastfm_scraper.collector import CallableFetcher, FetchError  # noqa: E402
from lastfm_scraper.db import CollectionRun  # noqa: E402
from lastfm_scraper.desktop import integration  # noqa: E402
from lastfm_scraper.desktop import worker as worker_module  # noqa: E402
from lastfm_scraper.desktop.app import (  # noqa: E402
    CLOSE_NOTICE,
    CLOSE_NOTICE_KEY,
    DesktopApp,
    InstanceServer,
    main,
    signal_running_instance,
)
from lastfm_scraper.desktop.bridge import Collection  # noqa: E402
from lastfm_scraper.desktop.tray import BADGES, RING, TrayController, render_icon, tray_state  # noqa: E402
from lastfm_scraper.desktop.worker import BackendWorker, start_backend, stop_backend  # noqa: E402
from lastfm_scraper.ingest import Ingestor  # noqa: E402
from tests.test_desktop_app import find, qapp, qt_messages, site, snap, spin  # noqa: E402,F401
from tests.test_desktop_integration import xdg  # noqa: E402,F401

Trigger = QSystemTrayIcon.ActivationReason.Trigger


@pytest.fixture
def settings(settings):
    """With login credentials, so "Collect now" is allowed (auto_login stays off)."""
    return settings.model_copy(update={"login_username": "scraper", "login_password": SecretStr("pw")})


class FakeTray(QObject):
    """Stands in for QSystemTrayIcon: records what the app shows."""

    activated = Signal(object)

    def __init__(self):
        super().__init__()
        self.icon = self.menu = None
        self.tooltip = ""
        self.visible = False
        self.messages: list[tuple[str, str]] = []

    def setIcon(self, icon):
        self.icon = icon

    def setToolTip(self, tip):
        self.tooltip = tip

    def setContextMenu(self, menu):
        self.menu = menu

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False

    def showMessage(self, title, body):
        self.messages.append((title, body))


def timed_spin(qapp, condition, timeout=10.0):
    """``spin`` that returns the longest single ``processEvents`` call (how long the GUI blocked)."""
    longest, deadline = 0.0, time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("condition not reached in time")
        t = time.monotonic()
        qapp.processEvents()
        longest = max(longest, time.monotonic() - t)
        time.sleep(0.005)
    return longest


def add_user(session_factory, *names):
    with session_factory() as s:
        for name in names:
            Ingestor(s).get_or_create_user(name)
        s.commit()


def run_status(session_factory, run_id):
    with session_factory() as s:
        return s.get(CollectionRun, run_id).status


# --------------------------------------------------------------------------- tray state (pure)

NOW = 1_800_000_000_000.0
ERROR = snap(state="error", runStatus="failed", runError="ParseError: no chartlist\ntraceback",
             canResume=True, resumableRunId=3)
COLLECTING = snap(state="collecting", owner="app", runStatus="running", currentStep="scrobbles",
                  pagesFetched=41, username="Y2K_Ends", canStart=False, canStop=True)


@pytest.mark.parametrize("s, seen, db_error, expected", [
    ({}, False, "", ("idle", False, "Starting…")),
    (snap(), False, "", ("idle", False, "Idle")),
    (ERROR, False, "", ("error", False, "Run #3 failed: ParseError: no chartlist")),
    (ERROR, True, "", ("idle", False, "Idle")),                                # cleared once the window was shown
    ({**ERROR, "cooldownUntil": NOW + 60_000}, True, "", ("cooldown", False, "CAPTCHA cooldown · 1 m left")),
    (snap(state="cooldown", runStatus="paused", pauseKind="captcha", cooldownUntil=NOW + (4 * 60 + 12) * 60_000),
     False, "", ("cooldown", False, "CAPTCHA cooldown · 4 h 12 m left")),
    (COLLECTING, False, "", ("collecting", False, "Collecting Y2K_Ends · scrobbles · 41 pages")),
    ({**COLLECTING, "owner": "other", "otherPid": 4242, "currentStep": ""}, False, "",
     ("collecting", False, "Collecting Y2K_Ends · 41 pages")),
    ({**COLLECTING, "state": "stopping", "canStop": False}, False, "", ("collecting", True, "Stopping… run #3 · 41 pages")),
    (snap(state="paused", runStatus="paused", pauseKind="budget", pauseReason="page budget of 40 reached"), False, "",
     ("paused", False, "Run #3 paused: budget reached")),
    (snap(state="paused", runStatus="paused", pauseKind="blocked", pauseReason="blocked: Access denied."), False, "",
     ("paused", False, "Run #3 paused: Access denied")),
    (snap(state="paused", runStatus="stopped", pauseReason="stop requested"), False, "", ("paused", False, "Run #3 stopped")),
    (snap(state="paused", runStatus="running", needsRecovery=True), False, "", ("paused", False, "Run #3 interrupted")),
    (snap(), False, "locked", ("error", False, "Database unavailable: locked")),
    ({}, False, "locked", ("error", False, "Database unavailable: locked")),
    (snap(), True, "locked", ("idle", False, "Idle")),
])
def test_tray_state(s, seen, db_error, expected):
    assert tray_state(s, seen, NOW, db_error) == expected


def test_tray_state_clips_long_errors():
    st = tray_state({**ERROR, "runError": "FetchError: " + "x" * 200}, now_ms=NOW)
    assert st.badge == "error" and len(st.text) == 70 and st.text.endswith("…")


@pytest.mark.parametrize("badge, hollow", [(b, False) for b in (*BADGES, "idle")] + [("collecting", True)])
def test_icon_renders_at_every_size(qapp, badge, hollow):
    icon = render_icon(badge, hollow)
    assert not icon.isNull()
    assert sorted(s.width() for s in icon.availableSizes()) == [22, 32, 64]
    for size in (22, 32, 64):
        assert not icon.pixmap(size, size).isNull()
    image = icon.pixmap(64, 64).toImage()
    center = image.pixelColor(49, 49)                       # the badge's centre (17, 17 on the 22 grid)
    if badge == "idle":
        assert center.alpha() == 0
    elif hollow:
        assert center == QColor(RING)
    else:
        assert center == QColor(BADGES[badge])
    assert image.pixelColor(int(9 / 22 * 64), 32) == QColor("#FFFFFF")      # the tall bar


# --------------------------------------------------------------------------- tray menu

def menu_state(tray):
    return {"status": tray.status_action.text(), "collect": tray.collect_menu.isEnabled(),
            "resume": tray.resume_action.text() if tray.resume_action.isVisible() else None,
            "stop": (tray.stop_action.text(), tray.stop_action.isEnabled()) if tray.stop_action.isVisible() else None}


MENU = [
    (snap(), {"status": "Idle", "collect": True, "resume": None, "stop": None}),
    (snap(accountConfigured=False), {"status": "Idle", "collect": False, "resume": None, "stop": None}),
    (snap(state="paused", runStatus="paused", pauseKind="budget", canResume=True, resumableRunId=3),
     {"status": "Run #3 paused: budget reached", "collect": True, "resume": "Resume run #3", "stop": None}),
    (COLLECTING, {"status": "Collecting Y2K_Ends · scrobbles · 41 pages", "collect": False, "resume": None,
                  "stop": ("Stop after current page", True)}),
    ({**COLLECTING, "state": "stopping", "canStop": False},
     {"status": "Stopping… run #3 · 41 pages", "collect": False, "resume": None, "stop": ("Stopping…", False)}),
    ({**COLLECTING, "owner": "other", "otherPid": 4242, "canStop": False, "resumableRunId": 2},
     {"status": "Collecting Y2K_Ends · scrobbles · 41 pages", "collect": False, "resume": None,
      "stop": ("Collecting in PID 4242", False)}),
    (snap(state="cooldown", runStatus="paused", pauseKind="captcha", canStart=False, resumableRunId=3,
          cooldownUntil=time.time() * 1000 + 3 * 3600_000), {"status": "CAPTCHA cooldown · 3 h 0 m left",
                                                              "collect": False, "resume": None, "stop": None}),
    (ERROR, {"status": "Run #3 failed: ParseError: no chartlist", "collect": True, "resume": "Resume run #3",
             "stop": None}),
]


def test_menu_follows_the_snapshot(qapp):
    tray = TrayController(Collection(), FakeTray())
    labels = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
    assert labels == ["Starting…", "Show window", "Collect now", "Resume run #0", "Stop after current page",
                      "Start at login", "Quit"]
    assert not tray.status_action.isEnabled()
    tray.setUsers(["alice", "Y2K_Ends"])
    assert [a.text() for a in tray.collect_menu.actions()] == ["alice", "Y2K_Ends"]
    for s, expected in MENU:
        if s.get("state") == "cooldown":        # 3 h from now, not from import time (the label rounds minutes)
            s = {**s, "cooldownUntil": time.time() * 1000 + 3 * 3600_000}
        tray.applySnapshot(s)
        assert menu_state(tray) == expected, s
        assert tray.tray.tooltip == f"Last.fm Scrape · {expected['status']}"
    tray.setUsers([])
    tray.applySnapshot(snap())
    assert not tray.collect_menu.isEnabled()                 # nothing to collect yet
    tray.setUsers(["alice"])
    tray.set_quitting()
    assert menu_state(tray)["collect"] is False


def test_error_badge_clears_once_the_window_was_shown(qapp):
    tray = TrayController(Collection(), FakeTray())
    tray.applySnapshot(ERROR)
    assert tray.state().badge == "error"
    tray.set_window_visible(True)
    tray.set_window_visible(False)
    assert tray.state() == ("idle", False, "Idle")
    tray.applySnapshot(ERROR)                                # the same error: stays cleared
    assert tray.state().badge == "idle"
    tray.applySnapshot(COLLECTING)                           # resumed ... and failed again: a new error
    tray.applySnapshot(ERROR)
    assert tray.state().badge == "error"
    tray.applySnapshot({**COLLECTING, "state": "stopping"})
    assert tray.state()[:2] == ("collecting", True) and tray._shown == ("collecting", True)


def test_click_toggles_and_menu_actions_emit(qapp):
    tray = TrayController(Collection(), FakeTray())
    got = []
    tray.toggleWindowRequested.connect(lambda: got.append("toggle"))
    tray.showWindowRequested.connect(lambda: got.append("show"))
    tray.quitRequested.connect(lambda: got.append("quit"))
    tray.tray.activated.emit(Trigger)
    tray.tray.activated.emit(QSystemTrayIcon.ActivationReason.Context)
    tray.show_action.trigger()
    tray.quit_action.trigger()
    assert got == ["toggle", "show", "quit"]


# --------------------------------------------------------------------------- the app

@pytest.fixture
def desktop(qapp, qt_messages, session_factory, settings, site):
    """``make(...)`` starts a DesktopApp over the fake site with a fake tray; quit safely afterwards."""
    QSettings().remove(CLOSE_NOTICE_KEY)
    made = []

    def make(fetch=None, *, hidden=False, tray=True, force_quit_ms=5000, fetcher_factory=None):
        exits = []
        d = DesktopApp(qapp, settings, hidden=hidden, tray_available=tray, tray_factory=FakeTray,
                       session_factory=session_factory,
                       fetcher_factory=fetcher_factory or (lambda: CallableFetcher(fetch or site.fetch)),
                       force_quit_ms=force_quit_ms, exit=exits.append, active_interval_ms=20, idle_interval_ms=20)
        assert d.start()
        made.append(d)
        spin(qapp, lambda: d.collection.ready)
        return d, exits

    yield make
    for d in made:
        d.request_quit()
        spin(qapp, lambda: d.finished)
        if d.worker.manager is not None:
            assert d.worker.manager.wait(10)
        assert d.thread.isFinished()
        # Delete the Qt side here, on the GUI thread. Left to Python, a reference cycle (e.g. a failed
        # test's traceback) could be collected on a later test's worker thread and crash Qt.
        for obj in (d.engine, d.tray and d.tray.menu, d.tray, d):
            if obj is not None:
                obj.deleteLater()
    deleted = [obj for d in made for obj in (d.engine, d.tray and d.tray.menu, d.tray, d) if obj is not None]
    made.clear()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not any(shiboken6.isValid(obj) for obj in deleted)
    del deleted
    gc.collect()
    # The offscreen platform can't raise windows (show_window calls raise()); anything else fails.
    assert [m for m in qt_messages if not m.endswith("This plugin does not support raise()")] == []


def test_close_hides_to_the_tray_with_a_notice_the_first_time(qapp, desktop):
    d, exits = desktop()
    assert d.window.isVisible() and d.tray.tray.visible
    d.window.close()
    qapp.processEvents()
    assert not d.window.isVisible() and not d.quitting
    assert d.tray.tray.messages == [("Last.fm Scrape", CLOSE_NOTICE)]
    d.show_window()
    assert d.window.isVisible()
    d.window.close()
    qapp.processEvents()
    assert not d.window.isVisible()
    assert len(d.tray.tray.messages) == 1 and QSettings().value(CLOSE_NOTICE_KEY, type=bool)
    d.tray.tray.activated.emit(Trigger)                      # click: show, click again: hide
    assert d.window.isVisible()
    d.tray.tray.activated.emit(Trigger)
    assert not d.window.isVisible() and exits == []


def test_close_without_a_tray_quits(qapp, desktop, caplog):
    d, exits = desktop(tray=False)
    assert d.tray is None and d.window.isVisible()
    with caplog.at_level("INFO", logger="lastfm_scraper.desktop.app"):
        d.notify([{"kind": "completed", "title": "Run #1 finished", "body": "Run #1 finished: 3 pages."}])
    assert "Run #1 finished: 3 pages." in caplog.text
    d.window.close()
    spin(qapp, lambda: exits == [0])
    assert d.finished and d.thread.isFinished()


@pytest.mark.parametrize("tray, visible", [(True, False), (False, True)])
def test_hidden_start(qapp, desktop, tray, visible):
    d, _ = desktop(hidden=True, tray=tray)
    qapp.processEvents()
    assert d.window.isVisible() is visible
    if tray:
        assert d.tray.tray.visible and d.tray.tray.icon is not None
        d.tray.applySnapshot(ERROR)
        assert d.tray.state().badge == "error"               # nobody saw it yet
        d.show_window()
        assert d.tray.state().badge == "idle"


def test_notifications_reach_the_tray(qapp, desktop):
    d, _ = desktop()
    d.collection.start("alice", "full", 0)
    spin(qapp, lambda: any(title == "Run #1 finished" for title, _ in d.tray.tray.messages))
    spin(qapp, lambda: d.tray.state().text == "Idle")


def test_collect_now_and_resume_start_runs_through_the_worker(qapp, desktop, session_factory, site):
    add_user(session_factory, "alice", "bob")
    site.challenge_at[2] = "blocked"
    d, _ = desktop()
    tray = d.tray
    spin(qapp, lambda: [a.text() for a in tray.collect_menu.actions()] == ["alice", "bob"])
    assert tray.collect_menu.isEnabled() and not tray.resume_action.isVisible()
    tray.collect_menu.actions()[0].trigger()
    spin(qapp, lambda: d.collection.runStatus == "paused")
    assert (d.collection.username, d.collection.mode, d.collection.lastError) == ("alice", "incremental", "")
    spin(qapp, lambda: tray.resume_action.isVisible())
    run_id = d.collection.runId
    assert tray.resume_action.text() == f"Resume run #{run_id}"
    spin(qapp, lambda: tray.tray.messages)                    # sent right after the snapshot
    title, body = tray.tray.messages[-1]                  # with this session's summary
    assert title == f"Run #{run_id} paused"
    assert body.startswith(f"Run #{run_id} paused: Human CAPTCHA served; stopping. Resume later. This session: 1 page, ")
    tray.resume_action.trigger()
    spin(qapp, lambda: d.collection.runStatus == "completed" and d.collection.state == "idle")
    assert d.collection.runId == run_id and tray.state().text == "Idle"


# --------------------------------------------------------------------------- Start at login

def test_start_at_login_is_off_by_default_and_both_menus_agree(qapp, xdg, desktop, monkeypatch):
    d, _ = desktop()
    item, action, path = find(d.window, "autostartItem"), d.tray.autostart_action, integration.autostart_path()
    labels = [a.text() for a in d.tray.menu.actions() if not a.isSeparator()]
    assert labels[-2:] == ["Start at login", "Quit"] and action.isCheckable()

    def shown():
        qapp.processEvents()
        return path.is_file(), item.property("checked"), action.isChecked()

    assert shown() == (False, False, False)                         # off by default
    action.trigger()                                                # the tray turns it on
    assert shown() == (True, True, True)
    assert integration.desktop_entry(autostart=True) == path.read_text()
    QMetaObject.invokeMethod(item, "click")                         # the window's menu turns it off
    assert shown() == (False, False, False)
    QMetaObject.invokeMethod(item, "click")
    assert shown() == (True, True, True)
    action.trigger()
    assert shown() == (False, False, False)

    integration.set_autostart(True)                                 # changed elsewhere: menus re-read it
    d.tray.menu.aboutToShow.emit()
    assert shown() == (True, True, True)
    path.unlink()
    menu = find(d.window, "mainMenu")
    QMetaObject.invokeMethod(menu, "open")
    assert shown() == (False, False, False)
    QMetaObject.invokeMethod(menu, "close")

    blocker = xdg["XDG_CONFIG_HOME"] / "not-a-dir"                  # can't be written: shown, and stays off
    blocker.write_text("")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(blocker))
    action.trigger()
    assert shown() == (False, False, False)
    assert d.collection.lastError.startswith("could not turn on Start at login: ")
    assert find(d.window, "errorBanner").property("visible") is True


# --------------------------------------------------------------------------- single instance

def test_second_launch_shows_the_first_window(qapp, desktop, tmp_path):
    name = str(tmp_path / "instance")
    d, _ = desktop(hidden=True)
    server = InstanceServer()
    assert server.listen(name)
    received = []
    server.messageReceived.connect(received.append)
    server.messageReceived.connect(d.on_instance_message)
    assert not d.window.isVisible()

    assert main(["--hidden"], instance_name=name) == 0       # autostart while running: nothing to do
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.005)
    assert received == [] and not d.window.isVisible()

    assert main([], instance_name=name) == 0
    spin(qapp, lambda: d.window.isVisible())
    assert received == ["show"]
    server.close()


def test_stale_instance_socket_is_recovered(qapp, tmp_path):
    name = str(tmp_path / "instance")
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(name)                                          # a crashed instance's socket file
    stale.close()
    assert not signal_running_instance(name, "show")
    server = InstanceServer()
    assert server.listen(name)
    received = []
    server.messageReceived.connect(received.append)
    assert signal_running_instance(name, "show")
    spin(qapp, lambda: received == ["show"])
    server.close()


# --------------------------------------------------------------------------- safe quit

def test_quit_while_collecting_stops_after_the_page(qapp, desktop, site):
    fetching = threading.Event()
    d = None

    def fetch(url):
        fetching.set()
        deadline = time.monotonic() + 10
        while not d.worker.manager.stop_requested and time.monotonic() < deadline:
            time.sleep(0.01)                                  # the page loads until a stop is asked for
        return site.fetch(url)

    d, exits = desktop(fetch)
    d.collection.start("alice", "full", 0)
    assert fetching.wait(5)
    spin(qapp, lambda: d.tray.state().badge == "collecting")
    run_id = d.collection.runId
    d.request_quit()
    d.request_quit()                                          # a second Quit changes nothing
    longest = timed_spin(qapp, lambda: exits == [0])
    assert longest < 0.25, f"the GUI blocked for {longest:.2f} s"
    assert run_status(d.worker.session_factory, run_id) == "stopped"
    assert d.tray.tray.messages == []                         # a stop on request is not news
    assert not d.tray.tray.visible and d.thread.isFinished() and not d.worker.manager.is_running


def test_quit_shows_stopping_until_the_run_ends(qapp, desktop, site):
    gate = threading.Event()

    def fetch(url):
        gate.wait(10)
        return site.fetch(url)

    d, exits = desktop(fetch)
    try:
        d.collection.start("alice", "full", 0)
        spin(qapp, lambda: d.collection.state == "collecting")
        d.request_quit()
        spin(qapp, lambda: d.tray.state()[:2] == ("collecting", True))
        assert d.tray.status_action.text().startswith("Stopping…")
        assert not d.tray.collect_menu.isEnabled() and not d.tray.resume_action.isVisible()
        assert exits == []
    finally:
        gate.set()
    spin(qapp, lambda: exits == [0])


class StuckFetcher:
    """A page load that never returns; ``close`` is recorded (and may make the load fail, like
    quitting Chrome under a pending page load)."""

    def __init__(self, fail_on_close):
        self.fail_on_close = fail_on_close
        self.closed = threading.Event()
        self.release = threading.Event()

    def fetch(self, url):
        while not self.release.wait(0.01):
            if self.closed.is_set() and self.fail_on_close:
                raise FetchError("browser closed")
        raise FetchError("released")

    def close(self):
        self.closed.set()


@pytest.mark.parametrize("fail_on_close", [True, False])
def test_force_quit_when_the_run_does_not_stop(qapp, desktop, monkeypatch, fail_on_close):
    monkeypatch.setattr(worker_module, "FORCE_RUN_END_S", 0.3)
    fetcher = StuckFetcher(fail_on_close)
    d, exits = desktop(force_quit_ms=300, fetcher_factory=lambda: fetcher)
    try:
        d.collection.start("alice", "full", 0)
        spin(qapp, lambda: d.collection.state == "collecting")
        run_id = d.collection.runId
        t = time.monotonic()
        d.request_quit()
        longest = timed_spin(qapp, lambda: exits == [0])
        assert time.monotonic() - t >= 0.3
        assert longest < 0.25, f"the GUI blocked for {longest:.2f} s"
        assert fetcher.closed.is_set()                        # the browser was closed on the way out
        status = run_status(d.worker.session_factory, run_id)
        # Chrome closed under the page load: the run records its stop. Otherwise it stays "running"
        # until the next start's recover() (here: until the test releases it).
        assert status == ("stopped" if fail_on_close else "running")
    finally:
        fetcher.release.set()
    assert d.worker.manager.wait(10)


def test_worker_reports_an_unreachable_database(qapp, qt_messages, settings, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    bad = settings.model_copy(update={"database_url": f"sqlite:///{blocker}/x.db"})
    worker = BackendWorker(bad, fetcher_factory=lambda: CallableFetcher(lambda url: ""))
    errors = []
    worker.databaseError.connect(errors.append)
    thread = start_backend(worker)
    spin(qapp, lambda: errors)
    assert errors[0].startswith("could not open the database")
    assert stop_backend(worker, thread)
    assert qt_messages == []
