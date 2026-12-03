"""Desktop app phase 3 (offscreen Qt): the Collection screen's form, run card, event filters and
the toolbar menu's Quit. Runs go through the fake site; the tray is a fake and manual login is
never launched."""

import os
import re
import socket
import subprocess
import sys
import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Q_ARG, QMetaObject  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from lastfm_scraper.collector import Collector  # noqa: E402
from lastfm_scraper.db import CollectionEvent, CollectionRun, User  # noqa: E402
from lastfm_scraper.desktop import bridge  # noqa: E402
from lastfm_scraper.desktop.app import load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection  # noqa: E402
from tests.test_desktop_app import backend, find, qapp, qt_messages, site, snap, spin  # noqa: E402,F401
from tests.test_desktop_tray import add_user, desktop, settings  # noqa: E402,F401

FORM = ("profileBox", "addProfileButton", "manualLoginButton", "mode_incremental", "mode_full", "step_profile",
        "step_tags", "budgetField", "continueBox")


@pytest.fixture
def window(qapp, qt_messages):
    """The window over a bare Collection (no worker): tests feed it snapshots."""
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
    collection = Collection()
    assert load_window(engine, collection)
    [root] = engine.rootObjects()
    yield collection, root
    root.grabWindow()                                   # render the final state too
    del root
    del engine
    assert warnings == [] and qt_messages == []


class Launches(list):
    """Manual-login launches (never the real one); set ``result`` to make them fail."""

    result = ""

    def __call__(self):
        self.append("launch")
        return self.result


@pytest.fixture
def launches(monkeypatch):
    calls = Launches()
    monkeypatch.setattr(bridge, "launch_manual_login", calls)
    return calls


def prop(root, name, key="enabled"):
    return find(root, name).property(key)


def click(root, name):
    QMetaObject.invokeMethod(find(root, name), "click")


def numbers(text):
    """Drop the locale's group separators: "2,000" -> "2000"."""
    return re.sub(r"(?<=\d)[^\d\s](?=\d{3}\b)", "", text)


# --------------------------------------------------------------------------- form per state

UNTIL = 4_102_444_800_000.0     # 2100: a cooldown that doesn't end during the test

STATES = {
    "idle": (snap(), dict(form=True, start=True, stop=False, resume=False)),
    "collecting (app)": (snap(state="collecting", owner="app", runStatus="running", canStart=False, canStop=True),
                         dict(form=False, start=False, stop=True, resume=False)),
    "collecting (other)": (snap(state="collecting", owner="other", otherPid=4242, runStatus="running",
                                canStart=False, resumableRunId=2), dict(form=False, start=False, stop=False,
                                                                       resume=False, banner="busyBanner")),
    "cooldown": (snap(state="cooldown", runStatus="paused", pauseKind="captcha", canStart=False, resumableRunId=3,
                      cooldownUntil=UNTIL), dict(form=True, start=False, stop=False, resume=False,
                                                 banner="cooldownBanner")),
    "paused": (snap(state="paused", runStatus="paused", pauseKind="budget", pauseReason="page budget of 40 reached",
                    canResume=True, resumableRunId=3), dict(form=True, start=True, stop=False, resume=True)),
    "error": (snap(state="error", runStatus="failed", runError="ParseError: no chartlist\ntraceback",
                   canResume=True, resumableRunId=3), dict(form=True, start=True, stop=False, resume=True)),
    "profile in use": (snap(state="paused", runStatus="stopped", profileInUse=True, canStart=False, canResume=False,
                            resumableRunId=3), dict(form=True, start=False, stop=False, resume=False,
                                                    banner="profileBanner")),
}


@pytest.mark.parametrize("state", list(STATES))
def test_form_follows_the_state(qapp, window, state):
    collection, root = window
    collection.setUsers(["alice", "bob"])
    s, expected = STATES[state]
    collection.applySnapshot(s)
    qapp.processEvents()
    for name in FORM:
        assert prop(root, name) is expected["form"], name
        assert prop(root, name, "opacity") == (1.0 if expected["form"] else 0.45), name
    for button in ("start", "stop", "resume"):
        enabled = prop(root, f"{button}Button")
        assert enabled is expected[button], button
        assert prop(root, f"{button}Button", "opacity") == (1.0 if enabled else 0.45)
    for banner in ("busyBanner", "cooldownBanner", "profileBanner"):
        assert prop(root, banner, "visible") is (expected.get("banner") == banner), banner
    assert find(root, "profileBox").property("currentText") == "alice"       # the shown run's profile
    if s["resumableRunId"]:
        assert prop(root, "resumeButton", "text") == f"Resume #{s['resumableRunId']}"


def test_banners_and_run_card_texts(qapp, window):
    collection, root = window
    assert prop(root, "noRunsLabel", "visible") is True and prop(root, "statusCard", "visible") is True
    collection.applySnapshot(snap(state="collecting", owner="other", otherPid=4242, runStatus="running",
                                  currentStep="scrobbles", stepIndex=1, canStart=False))
    qapp.processEvents()
    assert prop(root, "busyBanner", "text") == ("Collecting in another process (PID 4242): run #3. Start, Stop and "
                                                "Resume are disabled here; progress still updates.")
    assert prop(root, "runMeta", "text") == "alice · full · in PID 4242 (CLI)"
    assert prop(root, "progressLabel", "text") == "Step 2/6 scrobbles · 40 pages this run"
    assert prop(root, "paceLabel", "visible") is False                     # not measured yet
    collection.applySnapshot(snap(state="collecting", owner="app", runStatus="running", pagesPerMin=12.44,
                                  etaSeconds=7800.0))
    qapp.processEvents()
    assert prop(root, "paceLabel", "visible") is True
    assert prop(root, "paceLabel", "text") == "12 pages/min · about 2 h 10 min left"
    collection.applySnapshot(snap(state="collecting", owner="app", runStatus="running", pagesPerMin=4.25,
                                  etaSeconds=-1.0))
    qapp.processEvents()
    assert prop(root, "paceLabel", "text") == "4.3 pages/min"
    collection.applySnapshot(snap(state="cooldown", runStatus="paused", pauseKind="captcha",
                                  pauseReason="captcha: Human CAPTCHA served", canStart=False, cooldownUntil=UNTIL))
    qapp.processEvents()
    text = prop(root, "cooldownBanner", "text")
    assert re.fullmatch(r"CAPTCHA cooldown \d+:\d\d:\d\d left \(until \d\d:\d\d\)\. Start and Resume are disabled "
                        r"until then; nothing resumes automatically\.", text), text
    assert prop(root, "runMeta", "text") == "alice · full · paused: CAPTCHA"
    assert prop(root, "progressLabel", "text").endswith(" · resumable")
    for s, meta in [(snap(state="paused", runStatus="paused", pauseKind="budget",
                          pauseReason="page budget of 40 reached"), "alice · full · page budget of 40 reached"),
                    (snap(state="error", runStatus="failed", runError="ParseError: no chartlist\ntraceback"),
                     "alice · full · failed: ParseError: no chartlist"),
                    (snap(state="collecting", owner="app", runStatus="running"), "alice · full · in this app")]:
        collection.applySnapshot(s)
        qapp.processEvents()
        assert prop(root, "runMeta", "text") == meta
    collection.setLastError("no run 999")
    qapp.processEvents()
    assert prop(root, "errorBanner", "visible") is True and prop(root, "errorBanner", "text") == "no run 999"


def test_stored_of_total(qapp, window):
    collection, root = window
    collection.applySnapshot(snap(storedScrobbles=2000, totalScrobbles=187299))
    qapp.processEvents()
    assert numbers(prop(root, "storedLabel", "text")) == "Stored 2000 / 187299 scrobbles"
    assert prop(root, "storedBar", "visible") is True and prop(root, "storedPercent", "text") == "1.0 %"
    collection.applySnapshot(snap(storedScrobbles=23, totalScrobbles=23))
    qapp.processEvents()
    assert prop(root, "storedPercent", "text") == "100 %"
    collection.applySnapshot(snap(storedScrobbles=2000, totalScrobbles=-1))       # total unknown
    qapp.processEvents()
    assert numbers(prop(root, "storedLabel", "text")) == "Stored 2000 scrobbles"
    assert prop(root, "storedBar", "visible") is False and prop(root, "storedPercent", "visible") is False


def test_start_needs_a_profile_and_a_valid_budget(qapp, window):
    collection, root = window
    collection.applySnapshot(snap(username="", runId=0, canResume=True, resumableRunId=2))
    qapp.processEvents()
    assert not prop(root, "startButton") and prop(root, "resumeButton")         # nothing to collect yet
    collection.setUsers(["alice"])
    qapp.processEvents()
    assert prop(root, "startButton") and find(root, "profileBox").property("currentText") == "alice"
    field = find(root, "budgetField")
    for text, ok in (("12", True), ("abc", False), ("0", False), ("-3", False), ("1.5", False), ("", True)):
        field.setProperty("text", text)
        qapp.processEvents()
        assert prop(root, "startButton") is ok and prop(root, "resumeButton") is ok, text


def test_invalid_start_requests_are_rejected(qapp):
    collection = Collection()
    sent = []
    collection.startRequested.connect(lambda *args: sent.append(args))
    collection.resumeRequested.connect(lambda *args: sent.append(args))
    for args, error in [(("bad name!", "full", 0), "not a valid Last.fm profile name: 'bad name!'"),
                        (("", "full", 0), "not a valid Last.fm profile name: ''"),
                        (("alice", "sideways", 0), "mode must be one of full, incremental"),
                        (("alice", "full", -1), "the page budget must be a positive number"),
                        (("alice", "full", 0, ["profile", "bogus"]), "unknown steps: bogus")]:
        collection.start(*args)
        assert collection.lastError == error
    collection.resume(3, -2)
    assert collection.lastError == "the page budget must be a positive number"
    assert sent == []
    collection.start("alice", "full", 5, ["scrobbles"], False)
    assert sent == [("alice", "full", 5, ["scrobbles"], False)]


# --------------------------------------------------------------------------- add profile, manual login

def test_add_profile_validates_and_keeps_it_local(qapp):
    collection = Collection()
    collection.setUsers(["alice", "Y2K_Ends"])
    assert collection.isValidUsername("new_user-2") and not collection.isValidUsername("bad name")
    assert not collection.isValidUsername("x" * 65)
    assert collection.addProfile("bad name") == "" and collection.addProfile("") == ""
    assert collection.addProfile(" carol ") == "carol"
    assert collection.addProfile("y2k_ends") == "Y2K_Ends"                    # known already: that spelling
    assert collection.profiles == ["alice", "carol", "Y2K_Ends"]
    collection.setUsers(["alice", "Carol", "Y2K_Ends"])                        # stored by a run
    assert collection.profiles == ["alice", "Carol", "Y2K_Ends"]


def test_add_profile_dialog(qapp, window):
    collection, root = window
    collection.setUsers(["alice"])
    collection.applySnapshot(snap())
    click(root, "addProfileButton")
    spin(qapp, lambda: prop(root, "addProfileDialog", "opened"))
    field = find(root, "profileNameField")
    field.setProperty("text", "bad name")
    qapp.processEvents()
    assert not prop(root, "addProfileOk") and prop(root, "profileNameHint", "text") == "1–64 letters, digits, _ or -."
    field.setProperty("text", "carol")
    qapp.processEvents()
    assert prop(root, "addProfileOk")
    click(root, "addProfileOk")
    spin(qapp, lambda: not prop(root, "addProfileDialog", "visible"))
    assert collection.profiles == ["alice", "carol"]
    assert find(root, "profileBox").property("currentText") == "carol"


def test_manual_login_button(qapp, window, launches):
    collection, root = window
    collection.applySnapshot(snap())
    qapp.processEvents()
    click(root, "manualLoginButton")
    assert launches == ["launch"] and collection.lastError == ""
    launches.result = "could not start the manual login"
    click(root, "manualLoginButton")
    assert collection.lastError == "could not start the manual login"
    collection.applySnapshot(snap(state="collecting", owner="other", otherPid=4242, runStatus="running"))
    qapp.processEvents()
    assert not prop(root, "manualLoginButton")
    collection.manualLogin()                                                  # refused even when called directly
    assert launches == ["launch", "launch"]
    assert collection.lastError == "manual login is unavailable while a collection runs"


def test_manual_login_runs_the_cli_command_detached(monkeypatch):
    calls = []

    class FakeProcess:
        @staticmethod
        def startDetached(program, args):
            calls.append((program, args))
            return True, 4242

    monkeypatch.setattr(bridge, "QProcess", FakeProcess)
    assert bridge.launch_manual_login() == ""
    assert calls == [(sys.executable, ["-m", "lastfm_scraper.cli", "manual-login"])]
    # The command exists (its help only; nothing is launched).
    out = subprocess.run([sys.executable, "-m", "lastfm_scraper.cli", "manual-login", "-h"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "manual-login" in out.stdout


def test_profile_in_use_disables_form_buttons_and_tray(qapp, desktop, session_factory, settings):
    """A manual login (any Chromium) on the scraper's profile: Start, Resume and the tray's Collect now /
    Resume are off, with a neutral banner, until that browser closes."""
    add_user(session_factory, "alice")
    run_id = Collector(session_factory, None, settings).create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "stopped"
        s.commit()
    d, _ = desktop()
    root, tray = d.window, d.tray
    spin(qapp, lambda: prop(root, "startButton") and prop(root, "resumeButton") and tray.collect_menu.isEnabled())
    assert tray.resume_action.isVisible() and not prop(root, "profileBanner", "visible")

    settings.profile_dir.mkdir(parents=True)
    lock = settings.profile_dir / "SingletonLock"
    lock.symlink_to(f"{socket.gethostname()}-{os.getpid()}")
    spin(qapp, lambda: d.collection.profileInUse)
    qapp.processEvents()
    assert not prop(root, "startButton") and not prop(root, "resumeButton") and not prop(root, "stopButton")
    assert prop(root, "manualLoginButton") and prop(root, "profileBox")        # the form itself stays usable
    assert prop(root, "profileBanner", "visible") and prop(root, "profileBanner", "text") == (
        "The scraper's browser profile is open (manual login?). Close that window to collect.")
    assert not tray.collect_menu.isEnabled() and not tray.resume_action.isVisible()
    assert d.collection.state == "paused" and d.collection.resumableRunId == run_id

    lock.unlink()                                                             # the window was closed
    spin(qapp, lambda: not d.collection.profileInUse)
    qapp.processEvents()
    assert prop(root, "startButton") and prop(root, "resumeButton") and not prop(root, "profileBanner", "visible")
    assert tray.collect_menu.isEnabled() and tray.resume_action.isVisible()


# --------------------------------------------------------------------------- start / resume end to end

class Spy:
    """Records the manager's start/resume calls (made on the worker thread) and passes them on."""

    def __init__(self, monkeypatch, manager):
        self.calls = []
        for name in ("start", "resume"):
            original = getattr(manager, name)
            monkeypatch.setattr(manager, name, self._wrap(name, original))

    def _wrap(self, name, original):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return original(*args, **kwargs)
        return call


def test_start_and_resume_through_the_form(qapp, desktop, monkeypatch, session_factory):
    add_user(session_factory, "alice")
    d, _ = desktop()
    root, collection = d.window, d.collection
    spy = Spy(monkeypatch, d.worker.manager)
    spin(qapp, lambda: find(root, "profileBox").property("currentText") == "alice")
    field = find(root, "budgetField")

    def run(button, budget, expected_call, pages, status="paused"):
        field.setProperty("text", budget)
        spin(qapp, lambda: prop(root, button))
        click(root, button)
        spin(qapp, lambda: len(spy.calls) == run.n + 1)
        assert spy.calls[-1] == expected_call
        run.n += 1
        spin(qapp, lambda: collection.runStatus == status and pages in (None, collection.pagesFetched)
             and collection.state != "collecting")
        assert collection.lastError == ""
        return collection.runId
    run.n = 0

    # A new full run of two steps with a budget of 2 pages.
    click(root, "mode_full")
    for step in ("profile", "scrobbles"):
        find(root, f"step_{step}").setProperty("checked", True)
    steps = ["profile", "scrobbles"]
    run_id = run("startButton", "2", ("start", ("alice", "full", steps),
                                      {"resume_unfinished": False, "max_pages": 2, "overrides": {}}), 2)
    # Start again, continuing it: 1 more page counts from its 2.
    assert run("startButton", "1", ("resume", (run_id,), {"max_pages": 3, "overrides": {}}), 3) == run_id
    # Resume #N: 2 more pages.
    assert prop(root, "resumeButton", "text") == f"Resume #{run_id}"
    assert run("resumeButton", "2", ("resume", (run_id,), {"max_pages": 5, "overrides": {}}), 5) == run_id
    # Without "Continue unfinished run" and without a budget: a new run that completes.
    find(root, "continueBox").setProperty("checked", False)
    new_id = run("startButton", "", ("start", ("alice", "full", steps), {"resume_unfinished": False,
                                                                        "max_pages": None, "overrides": {}}),
                 None, "completed")
    assert new_id != run_id
    # No steps checked: the default steps (None), which continue the unfinished run of any steps.
    find(root, "continueBox").setProperty("checked", True)
    for step in steps:
        find(root, f"step_{step}").setProperty("checked", False)
    pages_before = 5
    field.setProperty("text", "")
    click(root, "startButton")
    spin(qapp, lambda: len(spy.calls) == run.n + 1)
    assert spy.calls[-1] == ("start", ("alice", "full", None),
                             {"resume_unfinished": True, "max_pages": None, "overrides": {}})
    spin(qapp, lambda: collection.runId == run_id and collection.runStatus == "completed")
    assert collection.pagesFetched > pages_before
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).steps == steps


def test_start_rejects_bad_input_before_the_worker(qapp, desktop, monkeypatch):
    d, _ = desktop()
    spy = Spy(monkeypatch, d.worker.manager)
    d.collection.start("no spaces allowed", "full", 0)
    d.collection.start("alice", "full", -5)
    d.collection.refresh()
    spin(qapp, lambda: d.collection.lastError == "the page budget must be a positive number")
    assert spy.calls == []


def test_added_profile_is_stored_only_when_a_run_starts(qapp, desktop, session_factory):
    d, _ = desktop()
    assert d.collection.addProfile("alice") == "alice"
    d.collection.refresh()
    for _ in range(20):
        qapp.processEvents()
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0
    d.collection.start("alice", "full", 0)
    spin(qapp, lambda: d.collection.runStatus == "completed")
    spin(qapp, lambda: d.collection.profiles == ["alice"] and d.collection._users == ["alice"])
    # Stored X / Y: the profile step stored the site's total.
    assert (d.collection.storedScrobbles, d.collection.totalScrobbles) == (23, 23)


# --------------------------------------------------------------------------- event filters

def add_event(session_factory, run_id, level, message):
    with session_factory() as s:
        s.add(CollectionEvent(run_id=run_id, kind="info", level=level, message=message))
        s.commit()


def messages(collection):
    return [(r["runId"], r["message"]) for r in collection.events.rows()]


def test_event_filters_reload_and_appends_respect_them(qapp, backend, session_factory, settings):
    creator = Collector(session_factory, None, settings)
    one, two = creator.create_run("alice", "full"), creator.create_run("alice", "incremental")
    for run_id, level, message in [(one, "warning", "w1"), (two, "info", "i2"), (two, "error", "e2"),
                                   (two, "debug", "d2")]:
        add_event(session_factory, run_id, level, message)
    created = f"incremental run for alice: {settings.collect_steps}"
    collection, _, _ = backend()
    # Default: info and above, of the shown run (the newest).
    spin(qapp, lambda: messages(collection) == [(two, created), (two, "i2"), (two, "e2")])
    assert (collection.eventLevel, collection.eventRun) == ("info", "current")

    collection.setEventFilter("warning", "all")
    spin(qapp, lambda: messages(collection) == [(one, "w1"), (two, "e2")])
    for run_id, level, message in [(one, "info", "i1b"), (two, "warning", "w2b"), (one, "debug", "d1b")]:
        add_event(session_factory, run_id, level, message)
    spin(qapp, lambda: messages(collection) == [(one, "w1"), (two, "e2"), (two, "w2b")])

    collection.setEventFilter("", "current")
    spin(qapp, lambda: messages(collection) == [(two, created), (two, "i2"), (two, "e2"), (two, "d2"), (two, "w2b")])
    add_event(session_factory, one, "error", "e1c")                          # another run: not shown
    add_event(session_factory, two, "debug", "d2c")
    spin(qapp, lambda: messages(collection)[-1] == (two, "d2c"))
    assert (one, "e1c") not in messages(collection)

    three = creator.create_run("alice", "full", ["profile"])                 # the shown run changes: reload
    spin(qapp, lambda: messages(collection) == [(three, "full run for alice: ['profile']")])
    collection.setEventFilter("bogus", "all")                                # ignored
    assert (collection.eventLevel, collection.eventRun) == ("", "current")


def test_filter_combos_call_the_bridge(qapp, window):
    collection, root = window
    requested = []
    collection.eventFilterRequested.connect(lambda *args: requested.append(args))
    collection.applySnapshot(snap(runId=7))
    qapp.processEvents()
    assert find(root, "runFilter").property("displayText") == "current #7"
    QMetaObject.invokeMethod(find(root, "levelFilter"), "activated", Q_ARG(int, 1))
    QMetaObject.invokeMethod(find(root, "runFilter"), "activated", Q_ARG(int, 1))
    assert requested == [("warning", True), ("warning", False)]
    assert find(root, "levelFilter").property("currentText") == "warning+"
    assert find(root, "runFilter").property("displayText") == "all"
    QMetaObject.invokeMethod(find(root, "levelFilter"), "activated", Q_ARG(int, 2))
    assert requested[-1] == ("", False)


# --------------------------------------------------------------------------- Quit in the toolbar menu

def test_quit_from_the_toolbar_menu_stops_the_run_first(qapp, desktop, site):
    gate = threading.Event()

    def fetch(url):
        gate.wait(10)
        return site.fetch(url)

    d, exits = desktop(fetch)
    try:
        d.collection.start("alice", "full", 0)
        spin(qapp, lambda: d.collection.state == "collecting")
        run_id = d.collection.runId
        click(d.window, "quitItem")
        spin(qapp, lambda: d.collection.state == "stopping")
        assert d.quitting and exits == []
    finally:
        gate.set()
    spin(qapp, lambda: exits == [0])
    with d.worker.session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "stopped"
