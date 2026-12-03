"""Desktop app phase 7 (offscreen Qt): the "Scraping settings…" dialog, its QSettings overrides, how
they reach a run (and only the next one), the live cooldown, "End cooldown now", and the CLI that
ignores them. Runs go through the fake site; nothing paces or sleeps."""

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QMetaObject, QSettings  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from lastfm_scraper import cli  # noqa: E402
from lastfm_scraper.collector import CallableFetcher, Collector  # noqa: E402
from lastfm_scraper.collector import manager as manager_module  # noqa: E402
from lastfm_scraper.config import Settings  # noqa: E402
from lastfm_scraper.cooldown import record_captcha  # noqa: E402
from lastfm_scraper.db import CollectionRun  # noqa: E402
from lastfm_scraper.desktop import scraping  # noqa: E402
from lastfm_scraper.desktop import worker as worker_module  # noqa: E402
from lastfm_scraper.desktop.app import load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection, ScrapingSettings  # noqa: E402
from lastfm_scraper.desktop.worker import BackendWorker, start_backend, stop_backend  # noqa: E402
from tests.test_desktop_app import THEMES, find, qapp, qt_messages, site, snap, spin  # noqa: E402,F401
from tests.test_desktop_scraping import DEFAULTS  # noqa: E402
from tests.test_desktop_tray import desktop, settings  # noqa: E402,F401

BASE = {**DEFAULTS, "fetch_retry_backoff": "0"}     # the test settings (conftest) as the dialog shows them


def shown(**over):
    """The dialog's values: the test settings, with ``over`` changed."""
    return {**BASE, **{k: str(v) for k, v in over.items()}}


FASTER = shown(min_delay=5, max_delay=10, captcha_cooldown=1, fetch_retries=4, fetch_retry_backoff=5,
               unavailable_backoff=90, challenge_timeout=60, challenge_retries=3)
FASTER_SETTINGS = {"min_delay": 5.0, "max_delay": 10.0, "captcha_cooldown": 3600.0, "fetch_retries": 4,
                   "fetch_retry_backoff": 5.0, "unavailable_backoff": 90.0, "challenge_timeout": 60.0,
                   "challenge_retries": 3}


@pytest.fixture(autouse=True)
def app_store(qapp):
    """The app's own QSettings (the session's temp location, never ~/.config): no overrides before or
    after each test, so none leak into other tests' apps."""
    store = QSettings()
    assert not store.fileName().startswith(str(Path.home() / ".config"))
    store.remove(scraping.GROUP)
    yield store
    store.remove(scraping.GROUP)
    store.sync()


@pytest.fixture
def store(tmp_path):
    """A QSettings file of the test's own."""
    return QSettings(str(tmp_path / "app.conf"), QSettings.Format.IniFormat)


def click(root, name):
    QMetaObject.invokeMethod(find(root, name), "click")


def prop(root, name, key="visible"):
    return find(root, name).property(key)


def stored_runs(session_factory):
    with session_factory() as s:
        return s.scalar(select(func.count()).select_from(CollectionRun))


# --------------------------------------------------------------------------- QSettings

def test_overrides_round_trip_through_qsettings(qapp, store, settings):
    sc = ScrapingSettings(settings, store)
    assert sc.overrides == {} and sc.values == BASE and not sc.customized
    sent = []
    sc.overridesChanged.connect(sent.append)
    assert sc.save(shown(min_delay=20, max_delay=40, captcha_cooldown=1.5, fetch_retries=3))
    expected = {"min_delay": 20.0, "max_delay": 40.0, "captcha_cooldown": 5400.0, "fetch_retries": 3}
    assert sc.overrides == expected and sent == [expected] and sc.customized
    assert sc.values == {**BASE, "min_delay": "20", "max_delay": "40", "captcha_cooldown": "1.5",
                         "fetch_retries": "3"}
    text = open(store.fileName(), encoding="utf-8").read()
    assert "[scraping]" in text and "captcha_cooldown=5400" in text
    again = ScrapingSettings(settings, QSettings(store.fileName(), QSettings.Format.IniFormat))
    assert again.overrides == expected and isinstance(again.overrides["fetch_retries"], int)
    assert sc.save(shown(min_delay=20, max_delay=40)) and sc.overrides == {"min_delay": 20.0, "max_delay": 40.0}
    assert sc.save(BASE) and sc.overrides == {}              # back at the .env values: nothing stored


def test_invalid_values_are_refused(qapp, store, settings):
    sc = ScrapingSettings(settings, store)
    failures, sent = [], []
    sc.failed.connect(failures.append)
    sc.overridesChanged.connect(sent.append)
    assert sc.check(shown(min_delay=40, max_delay=30)) == {
        "valid": False, "errors": ["Delay between pages: max must be at least the min"], "invalid": ["max_delay"],
        "warning": False}
    assert sc.check(shown(min_delay=10)) == {"valid": True, "errors": [], "invalid": [], "warning": True}
    assert not sc.save(shown(min_delay=40, max_delay=30, fetch_retries=11))
    assert failures == ["scraping settings not saved: Delay between pages: max must be at least the min; "
                        "Retries after a page error: 0–10"]
    assert sent == [] and sc.overrides == {} and store.childGroups() == []


def test_reset_clears_the_overrides(qapp, store, settings):
    sc = ScrapingSettings(settings, store)
    sent = []
    sc.overridesChanged.connect(sent.append)
    assert sc.save(FASTER)
    sc.reset()
    assert sc.overrides == {} and sc.values == BASE and sent == [FASTER_SETTINGS, {}]
    assert ScrapingSettings(settings, QSettings(store.fileName(), QSettings.Format.IniFormat)).overrides == {}


def test_hand_edited_values_are_ignored(qapp, store, settings):
    store.setValue("scraping/min_delay", "0.1")            # below the bound
    store.setValue("scraping/fetch_retries", "7")
    store.setValue("scraping/database_url", "sqlite:///elsewhere.db")
    assert ScrapingSettings(settings, store).overrides == {"fetch_retries": 7}


# --------------------------------------------------------------------------- runs

@pytest.fixture
def browsers(monkeypatch, site):
    """The worker's default fetcher, faked: records the settings each browser got and serves the fake
    site (no pacing, no sleeping). ``gate`` holds fetches while cleared."""
    rec = SimpleNamespace(made=[], gate=threading.Event(), fetching=threading.Event())
    rec.gate.set()

    class FakeBrowserFetcher:
        def __init__(self, settings=None):
            rec.made.append(settings)

        def fetch(self, url):
            rec.fetching.set()
            assert rec.gate.wait(10)
            return site.fetch(url)

        def close(self):
            pass

    monkeypatch.setattr(worker_module, "BrowserFetcher", FakeBrowserFetcher)
    return rec


@pytest.fixture
def collectors(monkeypatch):
    """The settings each run's Collector got."""
    seen = []

    class RecordingCollector(Collector):
        def __init__(self, session_factory, fetcher, settings=None, stop_event=None):
            if fetcher is not None:                         # not the one that only creates the run
                seen.append(settings)
            super().__init__(session_factory, fetcher, settings, stop_event)

    monkeypatch.setattr(manager_module, "Collector", RecordingCollector)
    return seen


@pytest.fixture
def app_backend(qapp, qt_messages, session_factory, settings, store, browsers):
    """A worker with the default (faked) browser fetcher, wired to a Collection and ScrapingSettings."""
    started = []

    def make():
        sc = ScrapingSettings(settings, store)
        collection = Collection()
        worker = BackendWorker(settings, session_factory, active_interval_ms=20, idle_interval_ms=20,
                               overrides=sc.overrides)
        collection.attach(worker)
        sc.attach(worker)
        thread = start_backend(worker)
        started.append((worker, thread))
        spin(qapp, lambda: collection.ready)
        return collection, sc, worker

    yield make
    browsers.gate.set()
    for worker, thread in started:
        if worker.manager is not None:
            assert worker.manager.wait(10)
        assert stop_backend(worker, thread)
    assert qt_messages == []


def assert_settings(got, expected):
    assert {k: getattr(got, k) for k in expected} == expected


def test_runs_started_or_resumed_in_the_app_use_the_overrides(qapp, app_backend, browsers, collectors, store,
                                                             settings):
    assert ScrapingSettings(settings, store).save(FASTER)
    collection, _, worker = app_backend()                   # reads the stored overrides
    collection.start("alice", "full", 2)                    # pauses at its budget
    spin(qapp, lambda: collection.runStatus == "paused" and collection.pauseKind == "budget")
    collection.resume(collection.runId, 0)
    spin(qapp, lambda: collection.runStatus == "completed")
    assert len(browsers.made) == len(collectors) == 2
    for got in browsers.made + collectors:                  # the browser's pacing, the collector's retries
        assert_settings(got, FASTER_SETTINGS)
    assert collectors[0].max_pages_per_run == 2 and collectors[1].max_pages_per_run is None
    assert worker.manager.settings is settings and settings.min_delay == 15.0     # .env values untouched


def test_a_change_mid_run_applies_to_the_next_run(qapp, app_backend, browsers, collectors):
    collection, sc, worker = app_backend()
    browsers.gate.clear()
    collection.start("alice", "full", 0)
    assert browsers.fetching.wait(5)
    spin(qapp, lambda: collection.state == "collecting")
    assert sc.save(shown(min_delay=20, max_delay=60, fetch_retries=5))
    spin(qapp, lambda: worker.overrides == {"min_delay": 20.0, "max_delay": 60.0, "fetch_retries": 5})
    assert worker.manager.run_settings.min_delay == 15.0
    browsers.gate.set()
    spin(qapp, lambda: collection.runStatus == "completed")
    assert_settings(browsers.made[0], {"min_delay": 15.0, "max_delay": 30.0})
    assert collectors[0].fetch_retries == 2                                       # the run kept its settings
    first = collection.runId
    collection.start("alice", "full", 0, [], False)
    spin(qapp, lambda: collection.runId != first and collection.runStatus == "completed")
    assert_settings(browsers.made[1], {"min_delay": 20.0, "max_delay": 60.0, "fetch_retries": 5})
    assert collectors[1].fetch_retries == 5


def test_a_shorter_cooldown_ends_it_at_once_without_starting_anything(qapp, desktop, settings, site,
                                                                     session_factory):
    made = []

    def factory():
        made.append("fetcher")
        return CallableFetcher(site.fetch)

    at = time.time() - 2 * 3600                             # a CAPTCHA two hours ago: 4 h left
    settings.captcha_state_file.write_text(json.dumps({"at": at, "url": "u"}), encoding="utf-8")
    d, _ = desktop(fetcher_factory=factory)
    spin(qapp, lambda: d.collection.state == "cooldown")
    assert not d.collection.canStart and d.tray.state().badge == "cooldown"
    assert prop(d.window, "cooldownBanner")
    assert d.scraping.save(shown(captcha_cooldown=1))
    spin(qapp, lambda: d.collection.state == "idle")
    assert d.collection.canStart and d.collection.cooldownUntil == 0 and d.tray.state().badge == "idle"
    spin(qapp, lambda: not prop(d.window, "cooldownBanner"))
    assert settings.captcha_state_file.exists()             # only shortened, not cleared
    assert d.scraping.save(shown(captcha_cooldown=3))      # longer again: back, from the same CAPTCHA
    spin(qapp, lambda: d.collection.state == "cooldown")
    assert d.collection.cooldownUntil == pytest.approx((at + 3 * 3600) * 1000, abs=1)
    assert d.scraping.save(shown(captcha_cooldown=0))      # 0 = no cooldown
    spin(qapp, lambda: d.collection.state == "idle")
    for _ in range(5):                                      # several polls: nothing starts on its own
        polls = d.worker._prev
        spin(qapp, lambda: d.worker._prev is not polls)
    assert made == [] and stored_runs(session_factory) == 0 and not d.worker.manager.is_running
    assert ("Cooldown over", "Cooldown over: you can collect again.") in d.tray.tray.messages


def test_end_cooldown_now_needs_confirmation(qapp, desktop, settings, session_factory):
    record_captcha(settings, "https://www.last.fm/user/alice")
    d, _ = desktop()
    root = d.window
    spin(qapp, lambda: d.collection.state == "cooldown")
    QMetaObject.invokeMethod(find(find(root, "cooldownBanner"), "bannerAction"), "click")   # "Settings…"
    spin(qapp, lambda: prop(root, "scrapingDialog", "opened"))
    assert prop(root, "cooldownActiveRow")
    click(root, "endCooldownButton")
    spin(qapp, lambda: prop(root, "endCooldownConfirm", "opened"))
    assert settings.captcha_state_file.exists()
    click(root, "endCooldownCancel")
    spin(qapp, lambda: not prop(root, "endCooldownConfirm"))
    for _ in range(3):
        polls = d.worker._prev
        spin(qapp, lambda: d.worker._prev is not polls)
    assert settings.captcha_state_file.exists() and d.collection.state == "cooldown"
    click(root, "endCooldownButton")
    spin(qapp, lambda: prop(root, "endCooldownConfirm", "opened"))
    click(root, "endCooldownOk")
    spin(qapp, lambda: not settings.captcha_state_file.exists())
    spin(qapp, lambda: d.collection.state == "idle" and d.collection.canStart)
    spin(qapp, lambda: not prop(root, "cooldownActiveRow"))
    assert prop(root, "scrapingDialog") and d.scraping.overrides == {}      # the dialog stays; nothing saved
    assert stored_runs(session_factory) == 0 and not d.worker.manager.is_running


def test_automation_prefs_round_trip_and_validate(qapp, store, settings):
    sc = ScrapingSettings(settings, store)
    assert sc.automation == {"auto_resume": False, "sync_hours": 0}
    assert sc.automationValues == {"auto_resume": False, "sync_hours": "0"}
    sent = []
    sc.automationChanged.connect(sent.append)
    assert sc.check({**BASE, "sync_hours": "1.5"})["invalid"] == ["sync_hours"]
    assert not sc.save({**BASE, "sync_hours": "-1"}) and sent == []
    assert sc.save({**BASE, "auto_resume": True, "sync_hours": "12"})
    assert sent == [{"auto_resume": True, "sync_hours": 12}] and sc.overrides == {}
    again = ScrapingSettings(settings, QSettings(store.fileName(), QSettings.Format.IniFormat))
    assert again.automation == {"auto_resume": True, "sync_hours": 12}
    sc.reset()
    assert sc.automation == {"auto_resume": False, "sync_hours": 0} and "[automation]" not in open(
        store.fileName(), encoding="utf-8").read()


# --------------------------------------------------------------------------- the dialog

def test_dialog_validates_saves_and_resets(qapp, desktop):
    d, _ = desktop()
    root = d.window
    click(root, "scrapingItem")
    spin(qapp, lambda: prop(root, "scrapingDialog", "opened"))
    assert prop(root, "field_min_delay", "text") == "15" and prop(root, "field_captcha_cooldown", "text") == "6"
    assert not prop(root, "advancedSection") and not prop(root, "scrapingWarning") and not prop(root, "scrapingErrors")
    assert not prop(root, "scrapingRunNote") and not prop(root, "cooldownActiveRow")
    assert prop(root, "hint_delays", "text").startswith("default 15–30 s. ")
    # Layout: nothing truncated or overlapping, and a visible backdrop behind the dialog.
    assert not prop(root, "delaysLabel", "truncated")
    assert prop(root, "delaysLabel", "contentWidth") <= prop(root, "delaysLabel", "width")
    for key in ("fetch_retry_backoff", "unavailable_backoff"):
        unit, hint = find(root, "unit_" + key), find(root, "hint_" + key)
        assert unit.property("contentWidth") <= unit.property("width")
        assert unit.property("x") + unit.property("width") <= hint.property("x")
    assert QColor(prop(root, "modalScrim", "color")).alphaF() >= 0.3
    find(root, "field_max_delay").setProperty("text", "10")
    qapp.processEvents()
    assert not prop(root, "scrapingSave", "enabled") and prop(root, "scrapingErrors")
    assert prop(root, "scrapingErrors", "text") == "Delay between pages: max must be at least the min"
    assert prop(root, "field_max_delay", "color") != prop(root, "field_min_delay", "color")    # in the error colour
    assert prop(root, "scrapingWarning")                                          # 10 s is faster than 30 s
    find(root, "field_min_delay").setProperty("text", "20")
    find(root, "field_max_delay").setProperty("text", "40")
    qapp.processEvents()
    assert prop(root, "scrapingSave", "enabled") and not prop(root, "scrapingWarning")
    click(root, "advancedToggle")
    find(root, "field_challenge_retries").setProperty("text", "x")
    qapp.processEvents()
    assert prop(root, "advancedSection") and not prop(root, "scrapingSave", "enabled")
    assert prop(root, "scrapingErrors", "text") == "Challenge retries: enter a number"
    find(root, "field_challenge_retries").setProperty("text", "4")
    qapp.processEvents()
    click(root, "scrapingSave")
    spin(qapp, lambda: not prop(root, "scrapingDialog"))
    assert d.scraping.overrides == {"min_delay": 20.0, "max_delay": 40.0, "challenge_retries": 4}
    spin(qapp, lambda: d.worker.overrides == d.scraping.overrides)

    click(root, "scrapingItem")                             # opens with the saved values, Advanced closed
    spin(qapp, lambda: prop(root, "scrapingDialog", "opened"))
    assert prop(root, "field_min_delay", "text") == "20" and prop(root, "field_challenge_retries", "text") == "4"
    assert not prop(root, "advancedSection")
    find(root, "field_min_delay").setProperty("text", "25")
    click(root, "scrapingCancel")                           # Cancel keeps what was saved
    spin(qapp, lambda: not prop(root, "scrapingDialog"))
    assert d.scraping.overrides["min_delay"] == 20.0

    click(root, "scrapingItem")
    spin(qapp, lambda: prop(root, "scrapingDialog", "opened"))
    click(root, "scrapingReset")
    qapp.processEvents()
    assert d.scraping.overrides == {} and prop(root, "scrapingDialog")
    assert prop(root, "field_min_delay", "text") == "15" and prop(root, "field_challenge_retries", "text") == "2"
    spin(qapp, lambda: d.worker.overrides == {})
    assert scraping.GROUP not in QSettings().childGroups()


def test_dialog_in_every_theme_with_warning_and_advanced(qapp, qt_messages, store):
    """QML smoke: the dialog open over the Collection screen, during a cooldown and a run, with the
    warning line, an error and the Advanced section, in all six themes; QML warnings fail."""
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
    collection = Collection()
    base = Settings(_env_file=None, min_delay=20.0)
    sc = ScrapingSettings(base, store)
    assert load_window(engine, collection, scraping=sc)
    [root] = engine.rootObjects()
    collection.applySnapshot(snap(state="cooldown", owner="app", runStatus="running", canStart=False,
                                  cooldownUntil=time.time() * 1000 + 4 * 3600e3))
    click(root, "scrapingItem")
    spin(qapp, lambda: prop(root, "scrapingDialog", "opened"))
    assert prop(root, "hint_delays", "text").startswith("default 15–30 s (.env: 20–30 s). ")
    assert prop(root, "scrapingRunNote", "text") == ("Run #3 is collecting and keeps its settings: changes apply "
                                                     "to the next run started or resumed. A new cooldown length "
                                                     "applies at once.")
    find(root, "field_min_delay").setProperty("text", "5")
    find(root, "field_captcha_cooldown").setProperty("text", "30")
    click(root, "advancedToggle")
    qapp.processEvents()
    for name in ("scrapingWarning", "scrapingErrors", "advancedSection", "cooldownActiveRow", "endCooldownButton",
                 "field_challenge_timeout"):
        assert prop(root, name), name
    assert prop(root, "scrapingWarning", "text") == scraping.WARNING
    assert prop(root, "scrapingErrors", "text") == "CAPTCHA cooldown: 0–24 h"
    assert not prop(root, "scrapingSave", "enabled")
    for name, bg in THEMES.items():
        QMetaObject.invokeMethod(find(root, f"theme_{name}"), "click")
        qapp.processEvents()
        assert root.property("color") == QColor(bg), name
        root.grabWindow()
    collection.applySnapshot(snap(state="collecting", owner="other", otherPid=4242, runStatus="running"))
    qapp.processEvents()
    assert prop(root, "scrapingRunNote", "text") == ("Run #3 is collecting in another process (PID 4242), "
                                                     "which uses .env.")
    root.grabWindow()
    del root
    del engine
    assert warnings == [] and qt_messages == []


# --------------------------------------------------------------------------- the CLI

def test_the_cli_ignores_the_app_overrides(qapp, tmp_path, monkeypatch, site, settings):
    app_settings = ScrapingSettings(settings)               # the app's own QSettings
    assert app_settings.save(FASTER) and QSettings().value("scraping/min_delay") is not None
    cli_settings = settings.model_copy(update={"database_url": f"sqlite:///{tmp_path / 'cli.db'}"})
    monkeypatch.setattr(cli, "get_settings", lambda: cli_settings)
    made = []

    class FakeBrowserFetcher:
        def __init__(self, s=None):
            made.append(s)

        def fetch(self, url):
            return site.fetch(url)

        def close(self):
            pass

    import lastfm_scraper.collector as collector_package
    monkeypatch.setattr(collector_package, "BrowserFetcher", FakeBrowserFetcher)
    assert cli.main(["collect", "alice", "--mode", "full"]) == 0
    [got] = made
    assert got is cli_settings
    assert_settings(got, {"min_delay": 15.0, "max_delay": 30.0, "captcha_cooldown": 21600.0, "fetch_retries": 2})
