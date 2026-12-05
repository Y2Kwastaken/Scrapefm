"""Desktop Overview screen (offscreen Qt): the worker computes only when it should, the bridge swaps
images in and walks the fallback order, the QML renders in every theme and bucket without
warnings, and the app downloads only the images it shows (through a fake opener, never the network)."""

import os
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Q_ARG, QBuffer, QByteArray, QIODevice, QMetaObject, QObject, Qt, Slot  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402

from lastfm_scraper.collector import CallableFetcher, Collector  # noqa: E402
from lastfm_scraper.desktop import images, overview  # noqa: E402
from lastfm_scraper.desktop.app import load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection, Overview, qt_is_image  # noqa: E402
from lastfm_scraper.desktop.worker import (  # noqa: E402
    BackendWorker,
    OverviewWorker,
    overview_result,
    start_backend,
    stop_backend,
)
from tests.fake_site import FakeSite, FakeUser, Play  # noqa: E402
from tests.test_desktop_app import THEMES, find, qapp, qt_messages, spin  # noqa: E402,F401
from tests.test_desktop_overview import (  # noqa: E402,F401
    H, NOW, TOKYO, Opener, Response, big, collected, listening, small,
)
from tests.test_desktop_tray import desktop, settings, site  # noqa: E402,F401


def png(color="#C04020", size=8) -> bytes:
    image = QImage(size, size, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    return bytes(data.data())


def png_file(tmp_path, name="cover.png"):
    path = tmp_path / name
    path.write_bytes(png())
    return path


class Counter(QObject):
    def __init__(self):
        super().__init__()
        self.n = 0

    @Slot(dict)
    def tick(self, _):
        self.n += 1


class FakeWorker(QObject):
    """Answers Overview.selectRequested at once from the database (on the GUI thread; tests only).
    ``tz``: the QML formats dates in the machine's zone, so window tests bucket in it too."""

    def __init__(self, ov: Overview, session_factory, tz=TOKYO):
        super().__init__()
        self.ov, self.session_factory, self.tz = ov, session_factory, tz
        self.requests = []
        ov.selectRequested.connect(self.select)

    @Slot(str, str, str)
    def select(self, profile, range_key, bucket):
        self.requests.append((profile, range_key, bucket))
        with self.session_factory() as s:
            data = overview.overview(s, profile, range_key, bucket, tz=self.tz, now=NOW)
        self.ov.applyResult(overview_result(data, (profile, range_key, bucket)))


def profiles(stored=25, total=100):
    return [{"username": "alice", "stored": stored, "total": total,
             "lastCollected": datetime(2026, 12, 2, 3, 49, tzinfo=timezone.utc).timestamp() * 1000}]


# --------------------------------------------------------------------------- worker: when it computes

def test_overview_computes_on_selection_and_after_a_run_never_on_a_poll(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    ow = OverviewWorker(worker, None, tz=TOKYO, refresh_s=0)
    ov = Overview()
    ov.attach(ow, worker)
    polls = Counter()
    worker.snapshotReady.connect(polls.tick)
    thread = start_backend(worker)
    try:
        spin(qapp, lambda: ov.profiles == ["alice"])
        assert ov.profile == "alice" and (ov.stored, ov.total) == (25, 100)
        spin(qapp, lambda: polls.n >= 5)
        assert ow.computations == 0 and not ov.ready         # nothing until the page is shown
        ov.setShown(True)
        spin(qapp, lambda: ov.ready)
        assert (ov.scrobbles, ov.heroName, ov.bucket, ov.coverage) == (25, "Lykke Li", "month", 25.0)
        assert ow.computations == 1

        seen = polls.n
        spin(qapp, lambda: polls.n >= seen + 15)            # unchanged polls
        assert ow.computations == 1

        ov.setBucket("year")                                # re-bucketed without a query
        spin(qapp, lambda: len(ov.timeline) == 3)
        assert ov.bucket == "year" and ow.computations == 1
        ov.setRange("7d")                                   # a new range queries; the bucket goes back to auto
        spin(qapp, lambda: ov.ready and ov.range == "7d" and not ov.loading)
        assert (ov.bucket, ow.computations) == ("day", 2)
        ov.setRange("all")
        ov.setBucket("year")
        spin(qapp, lambda: ov.ready and not ov.loading and ov.bucket == "year" and ov.scrobbles == 25)

        # A run stores two more plays: the profile list changes, the Overview follows once.
        more = listening() + [Play("Radiohead", "Creep", datetime(2026, 12, 2, 1, i, tzinfo=timezone.utc), "Pablo Honey")
                              for i in range(2)]
        site = FakeSite(FakeUser("alice", plays=more), page_size=10)
        c = Collector(collected, CallableFetcher(site.fetch), settings)
        before = ow.computations
        assert c.run(c.create_run("alice", "incremental")) == "completed"
        spin(qapp, lambda: ov.scrobbles == 27)
        assert ov.bucket == "year" and ow.computations == before + 1
        seen = polls.n
        spin(qapp, lambda: polls.n >= seen + 15)
        assert ow.computations == before + 1
    finally:
        assert stop_backend(worker, thread)
    assert qt_messages == []


def test_refresh_after_a_run_is_throttled(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    ow = OverviewWorker(worker, None, tz=TOKYO, refresh_s=3600)
    ov = Overview()
    ov.attach(ow, worker)
    thread = start_backend(worker)
    try:
        ov.setShown(True)
        spin(qapp, lambda: ov.ready)
        site = FakeSite(FakeUser("alice", plays=listening() + [
            Play("Björk", "Jóga", datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc), "Homogenic")]), page_size=10)
        c = Collector(collected, CallableFetcher(site.fetch), settings)
        assert c.run(c.create_run("alice", "incremental")) == "completed"
        spin(qapp, lambda: ov.stored == 26)                 # the profile list followed ...
        assert ow._timer.isActive() and ow.computations == 1    # ... the Overview waits for its interval
        ov.setRange("30d")                                  # a selection still answers at once, with fresh data
        spin(qapp, lambda: ov.range == "30d" and ov.ready and not ov.loading)
        assert ov.scrobbles == 14 and ow.computations == 2
    finally:
        assert stop_backend(worker, thread)
    assert qt_messages == []


def test_errors_and_unknown_profiles_reach_the_page(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    ow = OverviewWorker(worker, None, tz=TOKYO)
    results = []
    ow.resultReady.connect(lambda r: results.append(r), Qt.ConnectionType.QueuedConnection)
    thread = start_backend(worker)
    try:
        QMetaObject.invokeMethod(ow, "select", Qt.ConnectionType.QueuedConnection,
                                 Q_ARG(str, "nobody"), Q_ARG(str, "all"), Q_ARG(str, ""))
        spin(qapp, lambda: len(results) == 1)
        assert results[0] == {"request": ["nobody", "all", ""], "error": "no stored data for nobody"}
        QMetaObject.invokeMethod(ow, "select", Qt.ConnectionType.QueuedConnection,
                                 Q_ARG(str, "alice"), Q_ARG(str, "forever"), Q_ARG(str, ""))
        spin(qapp, lambda: len(results) == 2)
        assert results[1]["error"].startswith("ValueError: range must be one of")
    finally:
        assert stop_backend(worker, thread)
    ov = Overview()
    ov.setProfiles(profiles())
    ov.setShown(True)
    ov.applyResult({"request": ["alice", "all", ""], "error": "OperationalError: locked"})
    assert ov.error == "OperationalError: locked" and not ov.ready and not ov.loading
    assert [m for m in qt_messages if "overview query failed" not in m] == []


# --------------------------------------------------------------------------- bridge: images

def test_images_are_requested_when_shown_and_walk_the_fallback_order(qapp, collected, tmp_path):
    ov = Overview()
    asked = []
    ov.request_image = asked.append
    worker = FakeWorker(ov, collected)                      # noqa: F841 - kept alive for its connection
    hero_changes = []
    ov.heroImageChanged.connect(lambda: hero_changes.append(ov.heroImage))
    ov.setProfiles(profiles())
    assert not ov.ready and asked == []                     # not shown: no query, no download
    ov.setShown(True)
    assert ov.ready and ov.heroName == "Lykke Li"
    # First candidates, each once: artists (Lykke Li, Radiohead, Björk; The Smiths has none), then tracks.
    assert asked == [big(H["e"]), big(H["a"]), big(H["c"]), big(H["b"])]
    radiohead = lambda: next(r for r in ov.artists.rows() if r["name"] == "Radiohead")  # noqa: E731
    creep = lambda: next(r for r in ov.tracks.rows() if r["name"] == "Creep")  # noqa: E731

    ov.deliver_image(big(H["a"]), None)                     # Radiohead's photo failed: its stored size next
    spin(qapp, lambda: len(asked) == 5)
    assert asked[-1] == small(H["a"], "avatar70s") and radiohead()["image"] == ""
    ov.deliver_image(small(H["a"], "avatar70s"), None)      # ... then the album cover
    spin(qapp, lambda: len(asked) == 6)
    assert asked[-1] == big(H["b"]) and radiohead()["image"] == ""
    cover = png_file(tmp_path)
    ov.deliver_image(big(H["b"]), cover)                    # one file for the artist row and the track row
    spin(qapp, lambda: creep()["image"] != "")
    assert radiohead()["image"] == creep()["image"] == cover.as_uri()
    assert ov.heroImage == "" and hero_changes[-1:] != [cover.as_uri()]
    ov.deliver_image(big(H["e"]), cover)
    spin(qapp, lambda: ov.heroImage == cover.as_uri())
    assert hero_changes[-1] == cover.as_uri()
    ov.deliver_image(big(H["c"]), None)                     # Björk and Jóga both move on, asked once
    spin(qapp, lambda: len(asked) == 7)
    assert asked[-1] == small(H["c"])
    ov.deliver_image(small(H["c"]), None)                   # no next candidate: the monogram stays
    qapp.processEvents()
    assert len(asked) == 7 and next(r for r in ov.tracks.rows() if r["name"] == "Jóga")["image"] == ""
    ov.deliver_image("https://elsewhere/old.jpg", cover)    # an older result's image: nothing to update
    qapp.processEvents()


def test_stale_results_are_dropped_and_cached_images_show_at_once(qapp, collected, tmp_path):
    ov = Overview()
    ov.setProfiles(profiles())
    ov.setShown(True)                                       # requested (alice, all, "") with no worker
    with collected() as s:
        old = overview.overview(s, "alice", "7d", tz=TOKYO, now=NOW)
        cur = overview.overview(s, "alice", "all", tz=TOKYO, now=NOW)
    assert ov.loading
    ov.applyResult(overview_result(old, ("alice", "7d", "")))
    assert not ov.ready and ov.loading
    cache = images.ImageCache(tmp_path / "images", opener=Opener())
    cache.fetch(big(H["e"]))                                # Lykke Li's cover is on disk already
    ov.applyResult(overview_result(cur, ("alice", "all", ""), cache))
    assert ov.ready and not ov.loading and ov.scrobbles == 25
    assert ov.heroImage == cache.lookup(big(H["e"])).as_uri()


def test_default_profile_is_the_most_recently_collected(qapp):
    ov = Overview()
    ov.setProfiles([{"username": "bob", "stored": 1, "total": -1, "lastCollected": 1000.0},
                    {"username": "alice", "stored": 2, "total": 5, "lastCollected": 2000.0},
                    {"username": "zed", "stored": 0, "total": -1, "lastCollected": 0.0}])
    assert ov.profile == "alice" and ov.profiles == ["bob", "alice", "zed"]
    ov.setProfile("bob")
    ov.setProfile("nobody")
    assert ov.profile == "bob" and ov.total == -1 and ov.asOf == 1000.0
    ov.setRange("5y")
    ov.setBucket("decade")
    assert (ov.range, ov.bucket) == ("all", "day")


def test_qt_image_check():
    assert qt_is_image(png())
    assert not qt_is_image(b"<html>not an image</html>")
    assert not qt_is_image(b"\xff\xd8\xff\xe0 truncated jpeg")


# --------------------------------------------------------------------------- QML

@pytest.fixture
def overview_window(qapp, qt_messages, collected):
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
    ov = Overview()
    worker = FakeWorker(ov, collected, overview.local_tz())
    assert load_window(engine, Collection(), overview=ov)
    [root] = engine.rootObjects()
    yield ov, worker, root
    root.grabWindow()
    del root
    del engine
    assert warnings == [] and qt_messages == []


def test_overview_renders_every_theme_and_bucket_with_fallbacks(qapp, overview_window, tmp_path):
    ov, worker, root = overview_window
    QMetaObject.invokeMethod(find(root, "page_Overview"), "click")
    qapp.processEvents()
    assert find(root, "overviewEmpty").property("visible") is True     # no profiles yet
    ov.setProfiles(profiles())
    spin(qapp, lambda: ov.ready)
    assert worker.requests == [("alice", "all", "")]
    assert find(root, "overviewEmpty").property("visible") is False
    as_of = datetime(2026, 12, 2, 3, 49, tzinfo=timezone.utc).astimezone()
    text = find(root, "overviewAsOf").property("text")
    assert text.startswith(f"Data as of {as_of:%b} {as_of.day}, ") and text.endswith(" · sample: 25 of 100 scrobbles")
    assert find(find(root, "tileScrobbles"), "tileValue").property("text") == "25"
    assert find(find(root, "tileCoverage"), "tileValue").property("text") == "25.0%"
    assert find(root, "heroName").property("text") == "Lykke Li"
    assert find(root, "heroPlays").property("text") == "12 plays · 48.0% of scrobbles"
    assert find(root, "heroTrack").property("text") == "Most played: Little Bit · 10 plays"
    hero_art = find(root, "heroArtwork")
    assert hero_art.property("loaded") is False and find(hero_art, "monogram").property("visible") is True

    chart, clock = find(root, "timelineChart"), find(root, "listeningClock")
    for name in THEMES:
        QMetaObject.invokeMethod(find(root, f"theme_{name}"), "click")
        for bucket in overview.BUCKETS:
            QMetaObject.invokeMethod(find(root, f"bucket_{bucket}"), "click")
            spin(qapp, lambda: ov.bucket == bucket and chart.property("bucket") == bucket)
            chart.setProperty("hoverIndex", chart.property("n") - 1)
            clock.setProperty("hoverHour", 22)
            root.grabWindow()
            chart.setProperty("hoverIndex", -1)
            clock.setProperty("hoverHour", -1)
    assert [r[2] for r in worker.requests[1:5]] == ["day", "week", "month", "year"]
    assert find(root, "peakLabel").property("text") == "Peak 15 · 2026"
    local = overview.local_tz()
    little_bit = datetime(2024, 6, 1, 8, 0, tzinfo=timezone.utc).astimezone(local).hour      # 10 plays
    smiths = datetime(2026, 11, 10, 20, 0, tzinfo=timezone.utc).astimezone(local).hour       # 4 plays
    assert find(root, "clockHour").property("text") == f"{little_bit:02d}:00"
    assert find(root, "clockCount").property("text") == "peak · 10 plays"

    QMetaObject.invokeMethod(find(root, "bucket_month"), "click")
    spin(qapp, lambda: ov.bucket == "month")
    chart.setProperty("hoverIndex", next(i for i, p in enumerate(ov.timeline) if p["count"] == 10))
    assert find(root, "tooltipCount").property("text") == "10 scrobbles"
    clock.setProperty("hoverHour", smiths)
    assert (find(root, "clockHour").property("text"), find(root, "clockCount").property("text")) == (
        f"{smiths:02d}:00", "4 plays")
    root.grabWindow()

    # Ranges: an empty one renders too (no hero, empty lists, a flat timeline).
    ov.setRange("7d")
    spin(qapp, lambda: ov.range == "7d" and ov.ready)
    assert find(root, "heroName").property("text") == "Radiohead"
    root.grabWindow()

    # An image arrives: the artwork swaps the monogram for it.
    ov.setRange("all")
    spin(qapp, lambda: ov.heroName == "Lykke Li")
    ov.deliver_image(big(H["e"]), png_file(tmp_path))
    spin(qapp, lambda: hero_art.property("loaded") is True)
    assert find(hero_art, "monogram").property("visible") is False
    root.grabWindow()


def test_overview_with_no_plays_in_range(qapp, overview_window):
    ov, worker, root = overview_window
    ov.setProfiles(profiles())
    QMetaObject.invokeMethod(find(root, "page_Overview"), "click")
    spin(qapp, lambda: ov.ready)
    with worker.session_factory() as s:
        empty = overview.overview(s, "alice", "7d", tz=TOKYO, now=NOW + timedelta(days=90))
    ov.setRange("7d")
    ov.applyResult(overview_result(empty, ("alice", "7d", "")))
    qapp.processEvents()
    assert ov.heroName == "" and find(root, "heroName").property("visible") is False
    assert find(find(root, "tileDaily"), "tileValue").property("text") == "0.0"
    assert find(root, "clockHour").property("text") == "–"
    assert find(root, "peakDot").property("visible") is False
    root.grabWindow()


RHI_SMOKE = textwrap.dedent("""
    import os, sys
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_QUICK_BACKEND"] = "rhi"
    from PySide6.QtCore import QMetaObject, QSettings, qInstallMessageHandler
    from PySide6.QtQuick import QSGRendererInterface
    messages = []
    qInstallMessageHandler(lambda mode, ctx, msg: messages.append(msg)
                           if mode.name not in ("QtDebugMsg", "QtInfoMsg") else None)
    QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, sys.argv[1])
    from PySide6.QtQml import QQmlApplicationEngine
    from lastfm_scraper.desktop.app import create_application, load_window
    from lastfm_scraper.desktop.bridge import Collection, Overview
    from tests.test_desktop_app import find
    app = create_application([sys.argv[0]])
    ov = Overview()
    ov.setProfiles([{"username": "alice", "stored": 3, "total": 10, "lastCollected": 1.7e12}])
    engine = QQmlApplicationEngine()
    assert load_window(engine, Collection(), overview=ov)
    root = engine.rootObjects()[0]
    root.grabWindow()
    if root.rendererInterface().graphicsApi() != QSGRendererInterface.GraphicsApi.OpenGL:
        sys.exit(77)
    QMetaObject.invokeMethod(find(root, "page_Overview"), "click")
    image = sys.argv[2]
    rows = [{"rank": 1, "name": "Ana", "plays": 2, "fraction": 1.0, "candidates": ["u"], "image": image}]
    tracks = [{"rank": 1, "name": "Song", "artist": "Ana", "plays": 2, "candidates": [], "image": ""}]
    ov.applyResult({"request": ["alice", "all", ""], "bucket": "day", "scrobbles": 3, "heroName": "Ana",
                    "heroPlays": 2, "heroShare": 66.7, "heroTrack": "Song", "heroTrackPlays": 2,
                    "artists": rows, "tracks": tracks, "hours": [1] * 24,
                    "timeline": [{"t": 1.7e12 + i * 864e5, "count": i % 3} for i in range(9)]})
    for theme in ("Graphite", "Light"):
        QMetaObject.invokeMethod(find(root, "theme_" + theme), "click")
        find(root, "timelineChart").setProperty("hoverIndex", 4)
        for _ in range(5):
            app.processEvents()
        root.grabWindow()
    del root, engine
    print("\\n".join(messages))
    sys.exit(1 if messages else 0)
""")


def test_overview_effects_render_without_warnings_on_opengl(tmp_path):
    """The shader paths (blur, masks, shadows) only run on a GPU renderer: once offscreen on OpenGL."""
    cover = png_file(tmp_path)
    result = subprocess.run([sys.executable, "-c", RHI_SMOKE, str(tmp_path / "qsettings"), cover.as_uri()],
                            capture_output=True, text=True, timeout=120,
                            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if result.returncode == 77:
        pytest.skip("no OpenGL for offscreen Qt Quick here")
    assert result.returncode == 0, result.stdout + result.stderr


# --------------------------------------------------------------------------- the app

def test_app_downloads_only_the_images_it_shows(qapp, desktop, collected, monkeypatch):
    opener = Opener(default=lambda: Response(body=png(), ctype="image/png"))
    monkeypatch.setattr(images, "default_opener", lambda: opener)
    d, _ = desktop()
    spin(qapp, lambda: d.overview.profiles == ["alice"])
    assert d.overview_worker.computations == 0 and opener.calls == []
    QMetaObject.invokeMethod(find(d.window, "page_Overview"), "click")
    spin(qapp, lambda: d.overview.ready, timeout=20)
    spin(qapp, lambda: d.overview.heroImage != "", timeout=20)       # the first download (Lykke Li's cover)
    assert opener.urls()[0] == big(H["e"])
    path = d.image_cache.lookup(big(H["e"]))
    assert d.overview.heroImage == path.as_uri() and path.read_bytes() == png()
    assert all(images.allowed(url) for url in opener.urls())


def test_year_ranges_and_all_time_milestones(qapp, overview_window):
    ov, worker, root = overview_window
    ov.setProfiles([dict(profiles()[0], years=[2026, 2025])])
    QMetaObject.invokeMethod(find(root, "page_Overview"), "click")
    spin(qapp, lambda: ov.ready)
    row = find(root, "milestonesRow")
    assert row.property("visible") is True                          # "All stored"
    spin(qapp, lambda: row.property("height") >= 80)                # laid out, not collapsed
    for name in ("milestoneFirst", "milestoneLoyal"):
        tile = find(root, name)
        assert tile.property("height") >= 80
        detail = find(tile, "tileDetail")
        assert detail.property("y") + detail.property("height") <= tile.property("height")   # text inside
    timeline = find(root, "timelineCard")
    assert row.mapToItem(timeline.parentItem(), 0, row.property("height")).y() <= timeline.property("y")
    assert find(find(root, "milestoneYear"), "tileValue").property("text") == "2026"
    assert find(find(root, "milestoneLoyal"), "tileDetail").property("text").startswith("played in ")
    chart = find(root, "timelineChart")
    assert chart.property("clickable") is True                       # outside a year range
    assert datetime.fromtimestamp(ov.timeline[0]["t"] / 1000).year == 2024
    QMetaObject.invokeMethod(chart, "pointClicked", Q_ARG(int, 0))   # 2024: not one of the profile's years
    for _ in range(10):
        qapp.processEvents()
    assert ov.range == "all"
    last = len(ov.timeline) - 1
    assert datetime.fromtimestamp(ov.timeline[last]["t"] / 1000).year == 2026
    QMetaObject.invokeMethod(chart, "pointClicked", Q_ARG(int, last))   # opens the point's year
    spin(qapp, lambda: ov.range == "y2026")
    assert chart.property("clickable") is False                      # a year range: no deeper level
    spin(qapp, lambda: not ov.loading and ov.timeline != [])
    n = len(ov.timeline)
    assert chart.property("firstPartial") < n                        # the year isn't over (NOW: 2 Dec)
    assert chart.property("dashedLine") != "M 0 0"
    ov.setRange("all")
    spin(qapp, lambda: ov.range == "all" and not ov.loading)
    combo = find(root, "overviewRange")
    assert combo.property("count") == 6                              # four rolling ranges + two years
    assert [combo.textAt(i) for i in (4, 5)] == ["2026", "2025"]
    QMetaObject.invokeMethod(combo, "activated", Q_ARG(int, 5))
    spin(qapp, lambda: worker.requests[-1] == ("alice", "y2025", "") and not ov.loading)
    assert ov.range == "y2025" and combo.property("currentIndex") == 5
    assert row.property("visible") is False                          # milestones are all-time only
    assert find(root, "heroBanner").property("rangeLabel") == "2025"
    ov.setRange("y1999")                                             # not a year Last.fm could have
    assert ov.range == "y2025"
    root.grabWindow()


def test_prefetcher_walks_every_range_once_per_stored_count(qapp, collected, settings):
    from lastfm_scraper.desktop.worker import ImagePrefetcher

    worker = BackendWorker(settings, collected)
    pre = ImagePrefetcher(worker, TOKYO, delay_ms=0, tick_ms=0, refresh_s=0)
    lists, busy = [], [100]
    pre.prefetch = lists.append
    pre.pending = lambda: busy[0]
    rows = [dict(profiles()[0], years=[2026])]
    worker.profilesReady.emit(rows)
    for _ in range(20):
        qapp.processEvents()
    assert pre.computed == []                                       # the downloader is busy: wait
    busy[0] = 0
    spin(qapp, lambda: len(pre.computed) == 5)
    assert pre.computed == [("alice", r) for r in ("all", "12m", "30d", "7d", "y2026")]
    with collected() as s:
        expected = overview.overview(s, "alice", "all", tz=TOKYO)
    first = [r["candidates"] for r in expected["artists"] + expected["tracks"] if r["candidates"]]
    assert lists[:len(first)] == first and all(lists)
    worker.profilesReady.emit(rows)                                 # same stored count: nothing again
    for _ in range(20):
        qapp.processEvents()
    assert len(pre.computed) == 5
    worker.profilesReady.emit([dict(rows[0], stored=26)])           # a run stored more: again
    spin(qapp, lambda: len(pre.computed) == 10)
    worker.profilesReady.emit([dict(rows[0], stored=0)])            # no plays: nothing
    for _ in range(20):
        qapp.processEvents()
    assert len(pre.computed) == 10

    pre.refresh_s = 600                                             # a collection storing page after page:
    for stored in (27, 28, 29):                                     # not walked again so soon
        worker.profilesReady.emit([dict(rows[0], stored=stored)])
        for _ in range(20):
            qapp.processEvents()
    assert len(pre.computed) == 10
    pre._walked["alice"] = (26, time.monotonic() - 601)             # ten minutes later: once more
    worker.profilesReady.emit([dict(rows[0], stored=30)])
    spin(qapp, lambda: len(pre.computed) == 15)
