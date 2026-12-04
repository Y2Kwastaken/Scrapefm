"""Search, the artist page and the year comparison: Qt-free on hand-built plays in Tokyo time, then
through the worker and bridge, and in the window (dialogs and the shared artist/track menu)."""

from datetime import timedelta

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QMetaObject, QObject, Signal, Slot  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402

from lastfm_scraper.desktop import explore  # noqa: E402
from lastfm_scraper.desktop.app import load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection, Explore, Overview  # noqa: E402
from lastfm_scraper.desktop.worker import BackendWorker, ExploreWorker, start_backend, stop_backend  # noqa: E402
from tests.test_desktop_app import find, qapp, qt_messages, spin  # noqa: E402,F401
from tests.test_desktop_insights import NOW, TOKYO, Library, tokyo  # noqa: E402
from tests.test_desktop_overview import collected  # noqa: E402,F401
from tests.test_desktop_tray import settings  # noqa: E402,F401


@pytest.fixture
def lib(session_factory):
    lib = Library(session_factory)
    lib.play("Lupe", "Paris", tokyo(2024, 3, 1, 22), album="Tetsuo", n=6)
    lib.play("Lupe", "Kick", tokyo(2024, 3, 2, 12), album="Food", n=2)
    lib.play("Lupe", "Paris", tokyo(2025, 6, 1, 12), album="Tetsuo", n=3)
    lib.play("Lucy", "Lullaby", tokyo(2025, 6, 2, 12), album="Lull", n=5)
    lib.play("Other", "Song", tokyo(2025, 6, 3, 12), n=20, every=timedelta(hours=1))
    return lib


def test_search_matches_names_most_played_first(lib):
    with lib.sf() as s:
        r = explore.search(s, "alice", "lu")
        assert [a["artist"] for a in r["artists"]] == ["Lupe", "Lucy"]
        assert [(t["track"], t["artist"]) for t in r["tracks"]] == [("Lullaby", "Lucy")]    # titles only
        assert [a["primary"] for a in r["albums"]] == ["Lull"]
        assert r["artists"][0]["value"] == "11 plays"
        hidden = explore.search(s, "alice", "lu", hidden=["lupe"], hidden_tracks=[("Lucy", "Lullaby")])
        assert hidden["artists"] == [] and hidden["tracks"] == [] and hidden["albums"] == []
        assert explore.search(s, "alice", "  ")["artists"] == [] and explore.search(s, "nobody", "lu")["artists"] == []


def test_the_artist_page(lib):
    with lib.sf() as s:
        a = explore.artist_page(s, "alice", "LUPE", tz=TOKYO, now=NOW)
        assert explore.artist_page(s, "alice", "Nobody", tz=TOKYO, now=NOW) is None
    assert (a["name"], a["plays"], a["rank"], a["artists"], a["tracks"]) == ("Lupe", 11, 2, 3, 2)
    assert round(a["share"], 1) == round(100 * 11 / 36, 1)
    assert a["first"] == tokyo(2024, 3, 1, 22).timestamp() * 1000
    assert (a["bestDay"], a["bestDayPlays"]) == (tokyo(2024, 3, 1).timestamp() * 1000, 6)
    assert (a["bestYear"], a["bestYearPlays"], a["activeDays"], a["nightPct"]) == (2024, 8, 3, 55)
    assert a["bucket"] == "month" and sum(p["count"] for p in a["timeline"]) == 11 and a["timeline"][-1]["partial"]
    assert [(t["track"], t["plays"]) for t in a["topTracks"]] == [("Paris", 9), ("Kick", 2)]
    assert a["topTracks"][0]["secondary"] == "82 % of their plays"
    assert [(r["primary"], r["plays"]) for r in a["topAlbums"]] == [("Tetsuo", 9), ("Food", 2)]


def test_comparing_two_years(lib):
    with lib.sf() as s:
        c = explore.compare_years(s, "alice", 2024, 2025, tz=TOKYO)
        hidden = explore.compare_years(s, "alice", 2024, 2025, tz=TOKYO, hidden=["Other"])
    assert (c["a"]["plays"], c["a"]["artists"], c["a"]["activeDays"], c["a"]["perDay"]) == (8, 1, 2, 4.0)
    assert (c["b"]["plays"], c["b"]["artists"]) == (28, 3)
    assert [r["artist"] for r in c["b"]["top"]] == ["Other", "Lucy", "Lupe"]
    assert [(r["artist"], r["value"]) for r in c["risers"]] == [("Other", "+20"), ("Lucy", "+5")]
    assert [(r["artist"], r["secondary"]) for r in c["fallers"]] == [("Lupe", "8 → 3")]
    assert hidden["b"]["plays"] == 8 and [r["artist"] for r in hidden["risers"]] == ["Lucy"]


def test_the_worker_answers_and_old_answers_are_dropped(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    ew = ExploreWorker(worker, None, tz=TOKYO, now=lambda: NOW)
    view, ex = Overview(), Explore()
    view.attach(_NullWorker(), worker)
    ex.attach(ew, view)
    opened = []
    ex.artistOpened.connect(lambda: opened.append(1))
    thread = start_backend(worker)
    try:
        spin(qapp, lambda: view.profiles == ["alice"])
        ex.search("radio")
        assert ex.searching
        spin(qapp, lambda: not ex.searching)
        assert [a["artist"] for a in ex.results["artists"]] == ["Radiohead"]
        ex.openArtist("radiohead")
        assert opened and ex.artistLoading and ex.artist == {}
        spin(qapp, lambda: not ex.artistLoading)
        assert ex.artist["name"] == "Radiohead" and ex.artist["plays"] == 6
        ex.openArtist("Nobody")
        spin(qapp, lambda: not ex.artistLoading)
        assert ex.artist["error"] == "no stored plays by Nobody"
        ex.compareYears(2024, 2026)
        spin(qapp, lambda: not ex.comparing)
        assert (ex.comparison["a"]["plays"], ex.comparison["b"]["plays"]) == (10, 15)
        ex.applyResult("search", {"request": ["alice", "old"], "artists": []})       # not waited for: dropped
        assert ex.results["artists"]
    finally:
        assert stop_backend(worker, thread)
    assert qt_messages == []


def test_the_dialogs_and_the_shared_menu(qapp, qt_messages):
    engine = QQmlApplicationEngine()
    view, ex = Overview(), Explore()
    asked = []
    ex.searchRequested.connect(lambda p, t: asked.append(("search", t)))
    ex.artistRequested.connect(lambda p, n: asked.append(("artist", n)))
    view._profile = "alice"
    assert load_window(engine, Collection(), overview=view, explore=ex)
    [root] = engine.rootObjects()

    QMetaObject.invokeMethod(find(root, "searchItem"), "click")
    spin(qapp, lambda: find(root, "searchDialog").property("opened"))
    find(root, "searchField").setProperty("text", "lu")
    QMetaObject.invokeMethod(find(root, "searchField"), "accepted")
    spin(qapp, lambda: ("search", "lu") in asked)
    ex.applyResult("search", {"request": ["alice", "lu"], "text": "lu", "tracks": [],  "albums": [],
                              "artists": [{"primary": "Lupe", "secondary": "artist", "value": "11 plays",
                                           "artist": "Lupe"}]})
    spin(qapp, lambda: find(root, "search_artistsRow0") is not None)
    assert find(root, "search_artistsValue0").property("text") == "11 plays"

    ex.openArtist("Lupe")                                   # what a click on the row does
    spin(qapp, lambda: find(root, "artistDialog").property("opened"))
    assert not find(root, "searchDialog").property("visible") and asked[-1] == ("artist", "Lupe")
    ex.applyResult("artist", {"request": ["alice", "Lupe"], "name": "Lupe", "plays": 11, "rank": 2, "artists": 3,
                              "share": 30.6, "first": 0, "last": 0, "activeDays": 3, "tracks": 2, "bestDay": 0,
                              "bestDayPlays": 6, "bestYear": 2024, "bestYearPlays": 8, "nightPct": 55,
                              "bucket": "month", "timeline": [{"t": 0, "count": 11, "partial": False}],
                              "topTracks": [{"primary": "Paris", "secondary": "", "value": "9 plays",
                                             "artist": "Lupe", "track": "Paris"}], "topAlbums": [],
                              "candidates": [], "image": ""})
    spin(qapp, lambda: find(root, "artistName").property("text") == "Lupe")
    assert find(root, "artistSummary").property("text").startswith("#2 of 3 artists · 11 plays")
    QMetaObject.invokeMethod(find(root, "artistHide"), "click")
    spin(qapp, lambda: view.hiddenArtists == ["Lupe"])
    assert find(root, "artistHide").property("enabled") is False

    ex.showMenu("Lupe", "Paris")                            # what a right-click does
    spin(qapp, lambda: find(root, "nameMenu").property("opened"))
    assert find(root, "nameMenuHideTrack").property("visible") is True
    QMetaObject.invokeMethod(find(root, "nameMenuHideTrack"), "click")
    spin(qapp, lambda: view.hiddenTracks == [{"artist": "Lupe", "track": "Paris"}])
    root.grabWindow()
    engine.deleteLater()
    assert qt_messages == []


class _NullWorker(QObject):
    """attach() needs resultReady and select; the Overview's own queries aren't tested here."""

    resultReady = Signal(dict)

    @Slot(str, str, str)
    def select(self, *a):
        pass
