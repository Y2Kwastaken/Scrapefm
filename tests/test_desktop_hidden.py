"""Artists hidden from the Overview and Insights ("Hidden artists…"): left out of every count, the
stored plays and the API untouched; kept in QSettings; a change recomputes both screens."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QMetaObject, QObject, QSettings, Signal, Slot  # noqa: E402

from lastfm_scraper.api import services  # noqa: E402
from lastfm_scraper.daterange import DateRange  # noqa: E402
from lastfm_scraper.db import User  # noqa: E402
from lastfm_scraper.desktop import overview, plays  # noqa: E402
from lastfm_scraper.desktop.bridge import (  # noqa: E402
    HIDDEN_KEY,
    HIDDEN_TRACKS_KEY,
    Insights,
    Overview,
    load_hidden,
    load_hidden_tracks,
)
from lastfm_scraper.desktop.worker import (  # noqa: E402
    BackendWorker,
    InsightsWorker,
    OverviewWorker,
    start_backend,
    stop_backend,
)
from tests.test_desktop_app import find, qapp, qt_messages, spin  # noqa: E402,F401
from tests.test_desktop_insights import NOW, TOKYO, Library, tokyo  # noqa: E402
from tests.test_desktop_overview import collected  # noqa: E402,F401
from tests.test_desktop_tray import settings  # noqa: E402,F401


@pytest.fixture
def lib(session_factory):
    lib = Library(session_factory)
    lib.play("Band", "Song", tokyo(2026, 11, 1, 12), album="LP", n=5)
    lib.play("None", "Missed Scrobble", tokyo(2026, 11, 2, 12), n=8)
    lib.play("Other", "Tune", tokyo(2026, 11, 3, 23), n=2)
    return lib


def ov(lib, hidden=(), hidden_tracks=()):
    with lib.sf() as s:
        return overview.overview(s, "alice", "all", tz=TOKYO, now=NOW, hidden=hidden, hidden_tracks=hidden_tracks)


def test_hidden_artists_leave_every_count(lib):
    shown, hidden = ov(lib), ov(lib, ["  none "])       # matched like Last.fm: case and spaces ignored
    assert shown["hero"]["name"] == "None" and shown["tiles"]["scrobbles"] == 15
    assert hidden["hero"]["name"] == "Band" and [a["name"] for a in hidden["artists"]] == ["Band", "Other"]
    assert [t["name"] for t in hidden["tracks"]] == ["Song", "Tune"]
    t = hidden["tiles"]
    assert (t["scrobbles"], t["artists"], t["tracks"], t["albums"]) == (7, 2, 2, 1)
    assert hidden["stored"] == 15 and sum(p["count"] for p in hidden["timeline"]) == 7
    assert sum(hidden["hours"]) == 7
    ins = lib.insights(hidden=["NONE"])
    assert ins["recap"]["scrobbles"] == 7
    assert all(r["name"] != "Missed Scrobble" for r in ins["repeats"])
    assert lib.insights(hidden=["Nobody"])["recap"]["scrobbles"] == 15     # an unknown name hides nothing


def test_hidden_tracks_leave_every_count(lib):
    lib.play("Band", "Skit", tokyo(2026, 11, 4, 12), n=9)
    shown, hidden = ov(lib), ov(lib, hidden_tracks=[(" band", "SKIT ")])
    assert shown["tracks"][0]["name"] == "Skit" and shown["hero"]["track"] == "Skit"
    assert [t["name"] for t in hidden["tracks"]] == ["Missed Scrobble", "Song", "Tune"]
    assert hidden["hero"]["name"] == "None" and hidden["artists"][1] == {**hidden["artists"][1], "plays": 5}
    assert hidden["tiles"]["scrobbles"] == 15 and hidden["tiles"]["tracks"] == 3
    assert lib.insights(hidden_tracks=[("Band", "Skit")])["recap"]["scrobbles"] == 15
    assert lib.insights(hidden_tracks=[("Other", "Skit")])["recap"]["scrobbles"] == 24    # another artist's
    with lib.sf() as s:
        assert len(plays.hidden_ids(s, (), [("band", "skit"), ("", "x")]).tracks) == 1


def test_the_api_never_hides(lib):
    with lib.sf() as s:
        user = s.query(User).one()
        assert services.summary(s, user, DateRange(None, None))["scrobbles"] == 15


def test_the_plays_cache_keys_on_the_hidden_set(lib):
    cache = plays.PlaysCache()
    with lib.sf() as s:
        user = s.query(User).one()
        rng, ids = DateRange(None, None), plays.hidden_ids(s, ["None"])
        assert len(ids.artists) == 1 and not ids.tracks and not plays.hidden_ids(s, ["", " "])
        assert len(cache.get(s, user, rng, TOKYO, 15)) == 15
        assert len(cache.get(s, user, rng, TOKYO, 15, ids)) == 7 and cache.loads == 2
        assert len(cache.get(s, user, rng, TOKYO, 15)) == 15 and cache.loads == 2


def test_the_list_is_kept_in_settings(qapp, tmp_path):
    store = QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat)

    class FakeBackend(QObject):          # only what attach() connects to
        profilesReady = Signal(list)

        def __init__(self):
            super().__init__()
            self.got = []

        @Slot(list, list)
        def setHidden(self, names, tracks):
            self.got.append((names, tracks))

    class FakeWorker(QObject):
        resultReady = Signal(dict)

        @Slot(str, str, str)
        def select(self, *a):
            pass

    backend, worker = FakeBackend(), FakeWorker()
    view = Overview()
    view.attach(worker, backend, store=store)
    assert view.hiddenArtists == [] and backend.got == []
    assert view.hideArtist(" Missed  Scrobble ") and view.hideArtist("None") and view.hideArtist("abba")
    assert not view.hideArtist("NONE") and not view.hideArtist("   ")
    assert view.hiddenArtists == ["abba", "Missed Scrobble", "None"]
    view.unhideArtist("ABBA")
    assert backend.got[-1] == (["Missed Scrobble", "None"], [])
    assert load_hidden(store) == ["Missed Scrobble", "None"]

    again, backend2 = Overview(), FakeBackend()
    again.attach(FakeWorker(), backend2, store=store)                   # the next start
    assert again.hiddenArtists == ["Missed Scrobble", "None"] and backend2.got == [(["Missed Scrobble", "None"], [])]
    assert view.hideTrack("Band", " Skit ") and not view.hideTrack("BAND", "skit") and not view.hideTrack("", "x")
    assert view.hiddenTracks == [{"artist": "Band", "track": "Skit"}]
    assert backend.got[-1] == (["Missed Scrobble", "None"], [{"artist": "Band", "track": "Skit"}])
    assert load_hidden_tracks(store) == [{"artist": "Band", "track": "Skit"}]
    view.unhideTrack("band", "skit")
    assert view.hiddenTracks == [] and load_hidden_tracks(store) == []
    store.setValue(HIDDEN_TRACKS_KEY, '[{"artist": "A"}, 3, {"artist": "A", "track": "T"}]')
    assert load_hidden_tracks(store) == [{"artist": "A", "track": "T"}]
    for junk in ("not json", "{}", '[1, "", "ok"]'):
        store.setValue(HIDDEN_KEY, junk)
        assert load_hidden(store) == ([] if junk != '[1, "", "ok"]' else ["ok"])


def test_hiding_recomputes_both_screens(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    ow = OverviewWorker(worker, None, tz=TOKYO, refresh_s=0)
    iw = InsightsWorker(worker, None, tz=TOKYO, refresh_s=0)
    view, ins = Overview(), Insights()
    view.attach(ow, worker)
    ins.attach(iw, view)
    thread = start_backend(worker)
    try:
        spin(qapp, lambda: view.profiles == ["alice"])
        view.setShown(True)
        ins.setShown(True)
        spin(qapp, lambda: view.ready and ins.ready and not view.loading and not ins.loading)
        assert view.scrobbles == 25 and ins.recap["scrobbles"] == 25
        assert view.hideArtist("lykke li")                  # 12 plays
        spin(qapp, lambda: view.scrobbles == 13 and ins.recap["scrobbles"] == 13 and not view.loading)
        view.unhideArtist("lykke li")
        spin(qapp, lambda: view.scrobbles == 25 and ins.recap["scrobbles"] == 25)
    finally:
        assert stop_backend(worker, thread)
    assert qt_messages == []


def test_the_dialog_hides_and_shows_again(qapp, qt_messages):
    from PySide6.QtQml import QQmlApplicationEngine

    from lastfm_scraper.desktop.app import load_window
    from lastfm_scraper.desktop.bridge import Collection

    engine = QQmlApplicationEngine()
    view = Overview()                                   # not attached: kept in memory only
    assert load_window(engine, Collection(), overview=view)
    [root] = engine.rootObjects()
    QMetaObject.invokeMethod(find(root, "hiddenItem"), "click")
    spin(qapp, lambda: find(root, "hiddenDialog").property("opened"))
    assert find(root, "hiddenEmpty").property("visible") is True
    field = find(root, "hiddenNameField")
    assert find(root, "hiddenAddButton").property("enabled") is False
    field.setProperty("text", "None")
    QMetaObject.invokeMethod(find(root, "hiddenAddButton"), "click")
    spin(qapp, lambda: find(root, "hiddenRow0") is not None)
    assert view.hiddenArtists == ["None"] and field.property("text") == ""
    assert find(root, "hiddenEmpty").property("visible") is False
    QMetaObject.invokeMethod(find(root, "hiddenShow0"), "click")
    spin(qapp, lambda: view.hiddenArtists == [])
    root.grabWindow()
    engine.deleteLater()
    assert qt_messages == []
