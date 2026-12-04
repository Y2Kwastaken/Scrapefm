"""Desktop Insights screen (offscreen Qt): the worker computes only when it should, caches per
selection and shares the plays read with the Overview; the bridge follows the Overview's selection
and walks the image fallbacks; the QML renders every theme, short and long ranges and empty states
without warnings; the app downloads only the images it shows (fake opener, never the network)."""

import os
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Q_ARG, QMetaObject, QObject, Slot  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402

from lastfm_scraper.collector import CallableFetcher, Collector  # noqa: E402
from lastfm_scraper.desktop import images, insights, overview  # noqa: E402
from lastfm_scraper.desktop.app import load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection, Insights, Overview  # noqa: E402
from lastfm_scraper.desktop.worker import (  # noqa: E402
    BackendWorker,
    InsightsWorker,
    OverviewWorker,
    insights_result,
    start_backend,
    stop_backend,
)
from tests.fake_site import FakeSite, FakeUser, Play  # noqa: E402
from tests.test_desktop_app import THEMES, find, qapp, qt_messages, spin  # noqa: E402,F401
from tests.test_desktop_overview import H, NOW, TOKYO, Opener, Response, big, collected, listening, small  # noqa: E402,F401
from tests.test_desktop_overview_ui import Counter, png, png_file, profiles  # noqa: E402
from tests.test_desktop_tray import desktop, settings, site  # noqa: E402,F401

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def plays_text(n):
    return f"{n} play" + ("" if n == 1 else "s")


class FakeInsightsWorker(QObject):
    """Answers Insights.selectRequested at once from the database (GUI thread; tests only)."""

    def __init__(self, ins: Insights, session_factory, tz=TOKYO, now=NOW):
        super().__init__()
        self.ins, self.session_factory, self.tz, self.now = ins, session_factory, tz, now
        self.requests = []
        ins.selectRequested.connect(self.select)

    def data(self, profile, range_key):
        with self.session_factory() as s:
            return insights.insights(s, profile, range_key, tz=self.tz, now=self.now)

    @Slot(str, str)
    def select(self, profile, range_key):
        self.requests.append((profile, range_key))
        self.ins.applyResult(insights_result(self.data(profile, range_key), (profile, range_key)))


# --------------------------------------------------------------------------- worker

def test_insights_compute_when_shown_are_cached_and_share_the_plays_read(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    ow = OverviewWorker(worker, None, tz=TOKYO, refresh_s=0)
    iw = InsightsWorker(worker, None, tz=TOKYO, refresh_s=0)
    ov, ins = Overview(), Insights()
    ov.attach(ow, worker)
    ins.attach(iw, ov)
    polls = Counter()
    worker.snapshotReady.connect(polls.tick)
    thread = start_backend(worker)
    try:
        spin(qapp, lambda: ov.profiles == ["alice"])
        spin(qapp, lambda: polls.n >= 5)
        assert iw.computations == 0 and not ins.ready and worker.plays.loads == 0     # not shown yet
        ins.setShown(True)
        spin(qapp, lambda: ins.ready)
        assert ins.recap["scrobbles"] == 25 and iw.computations == 1 and worker.plays.loads == 1
        ov.setShown(True)                                   # same selection: the Overview reuses the read
        spin(qapp, lambda: ov.ready)
        assert ov.scrobbles == 25 and worker.plays.loads == 1

        seen = polls.n
        spin(qapp, lambda: polls.n >= seen + 15)            # unchanged polls compute nothing
        assert (iw.computations, ow.computations) == (1, 1)

        ov.setRange("7d")                                   # the shared selection: both follow
        spin(qapp, lambda: ins.ready and not ins.loading and iw.computations == 2)
        spin(qapp, lambda: ov.ready and not ov.loading and ov.range == "7d" and ow.computations == 2)
        assert ins.recap["scrobbles"] == ov.scrobbles and worker.plays.loads == 2
        ov.setRange("all")                                  # back to a cached selection: no query
        spin(qapp, lambda: not ins.loading and ins.recap["scrobbles"] == 25)
        assert iw.computations == 2

        more = listening() + [Play("Radiohead", "Creep", datetime(2026, 12, 2, 1, i, tzinfo=timezone.utc), "Pablo Honey")
                              for i in range(2)]
        c = Collector(collected, CallableFetcher(FakeSite(FakeUser("alice", plays=more), page_size=10).fetch), settings)
        assert c.run(c.create_run("alice", "incremental")) == "completed"
        spin(qapp, lambda: ins.recap["scrobbles"] == 27)    # a run stored plays: recomputed once
        assert iw.computations == 3
        seen = polls.n
        spin(qapp, lambda: polls.n >= seen + 15)
        assert iw.computations == 3
    finally:
        assert stop_backend(worker, thread)
    assert qt_messages == []


def test_insights_errors_reach_the_page(qapp, qt_messages, collected, settings):
    worker = BackendWorker(settings, collected, active_interval_ms=20, idle_interval_ms=20)
    iw = InsightsWorker(worker, None, tz=TOKYO)
    ov, ins = Overview(), Insights()
    ins.attach(iw, ov)
    thread = start_backend(worker)
    try:
        ov.setProfiles([dict(profiles()[0], username="nobody")])
        ins.setShown(True)
        spin(qapp, lambda: ins.error != "")
        assert ins.error == "no stored data for nobody" and not ins.ready and not ins.loading
    finally:
        assert stop_backend(worker, thread)
    assert qt_messages == []


# --------------------------------------------------------------------------- bridge

def test_insights_follow_the_overview_selection_and_drop_stale_results(qapp, collected):
    ov, ins = Overview(), Insights()
    asked = []
    ins.selectRequested.connect(lambda p, r: asked.append((p, r)))
    ins.follow(ov)
    ov.setProfiles(profiles())
    assert asked == []                                      # not shown
    ins.setShown(True)
    assert asked == [("alice", "all")] and ins.loading
    ov.setRange("7d")
    ov.setBucket("week")                                    # the Overview's bucket doesn't concern Insights
    assert asked == [("alice", "all"), ("alice", "7d")]
    with collected() as s:
        old = insights.insights(s, "alice", "all", tz=TOKYO, now=NOW)
        cur = insights.insights(s, "alice", "7d", tz=TOKYO, now=NOW)
    ins.applyResult(insights_result(old, ("alice", "all")))
    assert not ins.ready and ins.loading
    ins.applyResult(insights_result(cur, ("alice", "7d")))
    assert ins.ready and not ins.loading and ins.recap["scrobbles"] == 9 and ins.bucket == "day"
    assert insights.EMPTY["recap"]["headline"] == "" and Insights().recap == insights.EMPTY["recap"]


def test_insights_images_are_requested_when_shown_and_walk_the_fallbacks(qapp, collected, tmp_path):
    ov, ins = Overview(), Insights()
    asked = []
    ins.request_image = asked.append
    worker = FakeInsightsWorker(ins, collected)          # noqa: F841 - kept alive for its connection
    ins.follow(ov)
    ov.setProfiles(profiles())
    assert asked == []
    ins.setShown(True)
    assert ins.ready
    walls = [(r["name"], r["candidates"]) for r in ins.albums.rows()]
    assert walls == [("Youth Novels", []), ("Pablo Honey", [big(H["b"]), small(H["b"])]), ("Hatful of Hollow", []),
                     ("Homogenic", [big(H["c"]), small(H["c"])]), ("Indie Hits", [big(H["e"]), small(H["e"])])]
    assert [(r["name"], r["plays"]) for r in ins.repeats.rows()] == [("Little Bit", 10), ("Creep", 6)]
    assert asked == [big(H["b"]), big(H["c"]), big(H["e"])]   # each once (Creep's cover is Pablo Honey's)

    ins.deliver_image(big(H["c"]), None)                    # Homogenic: the stored size next
    spin(qapp, lambda: len(asked) == 4)
    assert asked[-1] == small(H["c"])
    cover = png_file(tmp_path)
    ins.deliver_image(big(H["b"]), cover)                   # one file for the album tile and the repeat row
    spin(qapp, lambda: ins.repeats.rows()[1]["image"] != "")
    assert ins.albums.rows()[1]["image"] == ins.repeats.rows()[1]["image"] == cover.as_uri()
    ins.setShown(False)
    ins.deliver_image(small(H["c"]), None)                  # hidden: no further requests
    qapp.processEvents()
    assert len(asked) == 4


# --------------------------------------------------------------------------- QML

@pytest.fixture
def insights_window(qapp, qt_messages, collected):
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
    ov, ins = Overview(), Insights()
    worker = FakeInsightsWorker(ins, collected, overview.local_tz())   # the QML formats in the machine's zone
    assert load_window(engine, Collection(), overview=ov, insights=ins)
    [root] = engine.rootObjects()
    yield ov, ins, worker, root
    root.grabWindow()
    del root
    del engine
    assert warnings == [] and qt_messages == []


def hover(root, name, prop, value):
    item = find(root, name)
    item.setProperty(prop, value)
    return item


def test_insights_render_every_theme_and_range_with_fallbacks(qapp, insights_window, tmp_path):
    ov, ins, worker, root = insights_window
    QMetaObject.invokeMethod(find(root, "page_Insights"), "click")
    qapp.processEvents()
    assert find(root, "insightsEmpty").property("visible") is True        # no profiles yet
    ov.setProfiles(profiles())
    spin(qapp, lambda: ins.ready)
    assert worker.requests == [("alice", "all")]
    assert find(root, "insightsEmpty").property("visible") is False
    data = worker.data("alice", "all")
    recap = data["recap"]
    assert find(root, "recapHeadline").property("text") == recap["headline"] != ""
    assert find(root, "recapSentence").property("text") == recap["sentence"]
    line = find(root, "recapLine").property("text")
    assert line.startswith("alice · ") and line.endswith(" (stored sample)")        # 25 of 100 stored
    assert find(find(root, "recap_scrobbles"), "statValue").property("text") == "25"
    assert find(find(root, "recap_onePlay"), "statValue").property("text") == str(recap["onePlayArtists"])
    assert find(root, "calendarHeatmap").property("month") is False                  # 2024..2026: year view
    # The year view spans the page under the weekly rhythm, so its cells are readable.
    spin(qapp, lambda: find(root, "calendarHeatmap").property("cell") >= 12, timeout=3)
    assert find(root, "calendarCard").property("y") > find(root, "punchCardCard").property("y")

    # Hover texts come from the data.
    wd, hour, count = recap["busiestDay"], recap["busiestHour"], recap["busiestPlays"]
    hover(root, "punchCard", "hoverCell", wd * 24 + hour)
    assert find(root, "punchTooltipText").property("text") == f"{DAYS[wd]} {hour:02d}:00 · {plays_text(count)}"
    streams = data["streams"]
    i = max(range(len(streams["points"])), key=lambda j: sum(streams["points"][j]["counts"]))
    hover(root, "streamGraph", "hoverIndex", i)
    assert find(root, "streamTooltipTotal").property("text") == (
        "Top four: " + plays_text(sum(streams["points"][i]["counts"])))       # alice has four artists
    for name, prop in (("punchCard", "hoverCell"), ("streamGraph", "hoverIndex")):
        find(root, name).setProperty(prop, -1)

    # Stories: a card per story with rows; one without data is hidden.
    stories = data["stories"]
    assert find(root, "albumDepthCard").property("visible") is bool(stories["albumDepth"]) is True
    assert find(root, "albumDepthValue0").property("text") == stories["albumDepth"][0]["value"]
    for key, card in (("eras", "erasCard"), ("hooks", "hooksCard"), ("habits", "habitsCard")):
        assert find(root, card).property("visible") is bool(stories[key])
    shown = [find(root, c) for c in ("erasCard", "obsessionsCard", "slowBurnersCard", "albumDepthCard",
                                       "hooksCard", "forgottenCard") if find(root, c).property("visible")]
    for left, right in zip(shown[::2], shown[1::2]):                  # the grid's rows end level
        assert left.property("y") == right.property("y") and left.property("height") == right.property("height")

    # Missing images: hue fallbacks and monograms.
    art = find(root, "albumArt2")                           # Pablo Honey, not downloaded
    assert art.property("loaded") is False and find(art, "monogram").property("visible") is True
    assert find(root, "repeatArt1").property("loaded") is False

    for range_key in ("all", "7d"):
        ov.setRange(range_key)
        spin(qapp, lambda: ins.ready and not ins.loading)
        for theme in THEMES:
            QMetaObject.invokeMethod(find(root, f"theme_{theme}"), "click")
            hover(root, "streamGraph", "hoverIndex", 0)
            hover(root, "punchCard", "hoverCell", 22)
            hover(root, "calendarHeatmap", "hoverCell", 3)
            hover(root, "discoveryBars", "hoverIndex", 0)
            root.grabWindow()
            for name, prop in (("streamGraph", "hoverIndex"), ("punchCard", "hoverCell"),
                               ("calendarHeatmap", "hoverCell"), ("discoveryBars", "hoverIndex")):
                find(root, name).setProperty(prop, -1)

    # Last 7 days: a month grid with day numbers; the calendar tooltip and the session note.
    cal = find(root, "calendarHeatmap")
    assert cal.property("month") is True
    assert find(root, "calendarCard").property("y") == find(root, "punchCardCard").property("y")   # side by side
    week = worker.data("alice", "7d")
    cells = week["calendar"]["cells"]
    busy = max(range(len(cells)), key=lambda j: cells[j]["count"])
    cal.setProperty("hoverCell", busy)
    assert find(root, "calendarTooltipCount").property("text") == plays_text(cells[busy]["count"])
    assert find(root, "calendarMore").property("text") == f"More ({week['calendar']['edges'][3]}+)"
    root.grabWindow()

    # An image arrives: the tile shows it.
    ov.setRange("all")
    spin(qapp, lambda: ins.ready and not ins.loading and ins.recap["scrobbles"] == 25)
    ins.deliver_image(big(H["b"]), png_file(tmp_path))
    art = find(root, "albumArt2")
    spin(qapp, lambda: art.property("loaded") is True)
    assert find(art, "monogram").property("visible") is False
    root.grabWindow()


def test_insights_empty_states(qapp, insights_window):
    ov, ins, worker, root = insights_window
    ov.setProfiles(profiles())
    QMetaObject.invokeMethod(find(root, "page_Insights"), "click")
    spin(qapp, lambda: ins.ready)
    worker.now = NOW + timedelta(days=90)                   # nothing in the last 7 days
    ov.setRange("7d")
    spin(qapp, lambda: ins.ready and not ins.loading)
    assert find(root, "recapHeadline").property("text") == "Nothing played in this range"
    for name in ("streamEmpty", "discoveryEmpty", "sessionsEmpty", "repeatsEmpty", "albumWallEmpty"):
        assert find(root, name).property("visible") is True, name
    assert find(find(root, "recap_longest"), "statValue").property("text") == "–"
    for theme in ("Graphite", "Light"):
        QMetaObject.invokeMethod(find(root, f"theme_{theme}"), "click")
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
    from lastfm_scraper.desktop.bridge import Collection, Insights, Overview
    from tests.test_desktop_app import find
    app = create_application([sys.argv[0]])
    ov, ins = Overview(), Insights()
    ov.setProfiles([{"username": "alice", "stored": 3, "total": 10, "lastCollected": 1.7e12}])
    engine = QQmlApplicationEngine()
    assert load_window(engine, Collection(), overview=ov, insights=ins)
    root = engine.rootObjects()[0]
    root.grabWindow()
    if root.rendererInterface().graphicsApi() != QSGRendererInterface.GraphicsApi.OpenGL:
        sys.exit(77)
    QMetaObject.invokeMethod(find(root, "page_Insights"), "click")
    image = sys.argv[2]
    day = 864e5
    t0 = 1.7e12
    albums = [{"rank": i, "name": "Album %d" % i, "artist": "Ana", "plays": 9 - i, "candidates": ["u"],
               "image": image if i % 2 else ""} for i in range(1, 9)]
    repeats = [{"rank": 1, "name": "Song", "artist": "Ana", "plays": 14, "day": t0, "candidates": [], "image": image}]
    ins.applyResult({
        "request": ["alice", "all"], "bucket": "day", "albums": albums, "repeats": repeats,
        "recap": {"scrobbles": 3, "artists": 2, "tracks": 2, "sessions": 1, "longestHours": 1.5, "onePlayArtists": 1,
                  "headline": "A month of late nights", "sentence": "67 % of plays happen between 20:00 and 04:00.",
                  "spanStart": t0, "spanEnd": t0 + 8 * day},
        "streams": {"artists": [{"name": "Ana", "plays": 2}, {"name": "Bo", "plays": 1}],
                    "points": [{"t": t0 + i * day, "counts": [i % 3, i % 2]} for i in range(9)]},
        "punch": [i % 5 for i in range(168)],
        "calendar": {"mode": "month", "edges": [2, 3, 4, 5], "max": 4,
                     "cells": [{"t": t0 + i * day, "day": i + 1, "count": i % 5, "level": i % 5, "inRange": True}
                               for i in range(14)]},
        "discovery": {"points": [{"t": t0 + i * day, "artists": 3, "new": i % 2} for i in range(9)], "newTotal": 4,
                      "peak": {"t": t0 + day, "artists": 3, "new": 1}},
        "sessions": {"count": 1, "median": 2, "axisStart": 22, "axisEnd": 25,
                     "longest": [{"start": t0, "end": t0 + 5400e3, "tracks": 2, "hours": 1.5,
                                  "startMinute": 1350, "endMinute": 1440}]}})
    for theme in ("Graphite", "Light"):
        QMetaObject.invokeMethod(find(root, "theme_" + theme), "click")
        find(root, "streamGraph").setProperty("hoverIndex", 4)
        for _ in range(5):
            app.processEvents()
        root.grabWindow()
    del root, engine
    print("\\n".join(messages))
    sys.exit(1 if messages else 0)
""")


def test_insights_effects_render_without_warnings_on_opengl(tmp_path):
    """Shadows, masks and the dots' glow only run on a GPU renderer: once offscreen on OpenGL."""
    cover = png_file(tmp_path)
    result = subprocess.run([sys.executable, "-c", RHI_SMOKE, str(tmp_path / "qsettings"), cover.as_uri()],
                            capture_output=True, text=True, timeout=120,
                            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if result.returncode == 77:
        pytest.skip("no OpenGL for offscreen Qt Quick here")
    assert result.returncode == 0, result.stdout + result.stderr


# --------------------------------------------------------------------------- the app

def test_app_insights_keep_the_selection_and_download_only_shown_images(qapp, desktop, collected, monkeypatch):
    opener = Opener(default=lambda: Response(body=png(), ctype="image/png"))
    monkeypatch.setattr(images, "default_opener", lambda: opener)
    d, _ = desktop()
    spin(qapp, lambda: d.overview.profiles == ["alice"])
    assert d.insights_worker.computations == 0 and opener.calls == []
    QMetaObject.invokeMethod(find(d.window, "page_Insights"), "click")
    spin(qapp, lambda: d.insights.ready, timeout=20)
    assert d.overview_worker.computations == 0                      # the Overview isn't on screen
    spin(qapp, lambda: d.insights.albums.rows()[1]["image"] != "", timeout=20)     # Pablo Honey's cover
    assert opener.urls()[0] == big(H["b"]) and all(images.allowed(url) for url in opener.urls())

    combo = find(d.window, "insightsRange")                         # the filter on the Insights page
    combo.setProperty("currentIndex", 3)
    QMetaObject.invokeMethod(combo, "activated", Q_ARG(int, 3))
    spin(qapp, lambda: d.insights.ready and not d.insights.loading and d.insights_worker.computations == 2,
         timeout=20)
    QMetaObject.invokeMethod(find(d.window, "page_Overview"), "click")
    spin(qapp, lambda: d.overview.ready and not d.overview.loading, timeout=20)
    assert d.overview.range == "7d" and find(d.window, "overviewRange").property("currentIndex") == 3
    assert d.overview.scrobbles == d.insights.recap["scrobbles"]   # the same selection on both screens
    assert d.overview_worker.computations == 1 and d.worker.plays.loads == 2   # one read per selection


def test_save_as_picture(qapp, insights_window, tmp_path, monkeypatch):
    from lastfm_scraper.desktop import bridge

    class Paths:                                   # Pictures under tmp_path, never the real one
        StandardLocation = bridge.QStandardPaths.StandardLocation

        @staticmethod
        def writableLocation(_):
            return str(tmp_path / "Pictures")

    monkeypatch.setattr(bridge, "QStandardPaths", Paths)
    ov, ins, worker, root = insights_window
    QMetaObject.invokeMethod(find(root, "page_Insights"), "click")
    ov.setProfiles(profiles())
    spin(qapp, lambda: ins.ready)
    QMetaObject.invokeMethod(find(root, "savePicture"), "click")
    spin(qapp, lambda: find(root, "pictureSaved").property("text").startswith("Saved to "))
    [png_path] = (tmp_path / "Pictures" / "Last.fm Scrape").iterdir()
    assert png_path.name.startswith("alice-all-") and png_path.suffix == ".png"
    from PySide6.QtGui import QImage
    image = QImage(str(png_path))
    assert not image.isNull() and image.height() > image.width()     # the whole page, not the window
