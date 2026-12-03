"""Desktop Insights data (Qt-free): sessions, discovery, on repeat, punch card, calendar, streams,
album wall and the recap's rules, on hand-built plays with exact expected values. Local time is
Tokyo (+9, no DST), injected, so local days and hours differ from UTC."""

import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from lastfm_scraper.db import Album, Artist, Scrobble, Track, User
from lastfm_scraper.desktop import images, insights, overview, plays

TOKYO = ZoneInfo("Asia/Tokyo")
UTC = timezone.utc
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)          # Wed 2 Dec 21:00 in Tokyo
CDN = "https://lastfm-img.freetls.fastly.net/i/u"


def tokyo(y, mo, d, h=0, mi=0):
    """A Tokyo wall-clock time as an aware UTC datetime."""
    return datetime(y, mo, d, h, mi, tzinfo=TOKYO).astimezone(UTC)


def ms(day: date) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=TOKYO).timestamp() * 1000


class Library:
    """Builds a profile's plays directly in the database (exact times, no collector)."""

    def __init__(self, session_factory, username="alice", total=None):
        self.sf = session_factory
        with session_factory.begin() as s:
            user = User(username=username, username_key=username.lower(), total_scrobbles=total)
            s.add(user)
            s.flush()
            self.user_id = user.id
        self.ids: dict[tuple, int] = {}

    def _get(self, s, model, key, **values):
        if key not in self.ids:
            obj = model(**values)
            s.add(obj)
            s.flush()
            self.ids[key] = obj.id
        return self.ids[key]

    def play(self, artist, track, at, album=None, album_artist=None, n=1, every=timedelta(minutes=4),
             artist_image=None, cover=None):
        with self.sf.begin() as s:
            a = self._get(s, Artist, ("artist", artist), name=artist, name_key=artist.lower(), image_url=artist_image)
            t = self._get(s, Track, ("track", artist, track), artist_id=a, name=track, name_key=track.lower())
            al = None
            if album:
                owner = album_artist or artist
                aa = self._get(s, Artist, ("artist", owner), name=owner, name_key=owner.lower())
                al = self._get(s, Album, ("album", owner, album), artist_id=aa, name=album, name_key=album.lower(),
                               image_url=cover)
            for i in range(n):
                s.add(Scrobble(user_id=self.user_id, track_id=t, album_id=al, played_at=at + i * every, seq=0))
        return self

    def insights(self, range_key="all", now=NOW, **kw):
        with self.sf() as s:
            return insights.insights(s, "alice", range_key, tz=TOKYO, now=now, **kw)


@pytest.fixture
def lib(session_factory):
    return Library(session_factory)


# --------------------------------------------------------------------------- sessions

def test_session_gap_is_thirty_minutes_inclusive():
    m = 60
    ts = [0, 30 * m, 61 * m, 61 * m + 1, 200 * m]       # 30 min: same session; 31 min: a new one
    assert insights.sessions_of(ts) == [(0, 1), (2, 3), (4, 4)]
    assert insights.sessions_of([]) == [] and insights.sessions_of([5]) == [(0, 0)]


def test_sessions_cross_midnight_and_share_a_time_of_day_axis(lib):
    lib.play("A", "a1", tokyo(2026, 11, 30, 23, 40))
    lib.play("A", "a2", tokyo(2026, 11, 30, 23, 55))
    lib.play("A", "a3", tokyo(2026, 12, 1, 0, 25))         # exactly 30 min later: same session
    lib.play("A", "a4", tokyo(2026, 12, 1, 0, 50))         # session 1: 23:40 -> 00:50, 4 tracks
    lib.play("B", "b1", tokyo(2026, 12, 1, 1, 21))         # 31 min of silence: session 2, one track
    lib.play("C", "c1", tokyo(2026, 12, 1, 10, 0), n=3, every=timedelta(minutes=10))   # session 3: 20 min
    d = lib.insights("7d")
    s = d["sessions"]
    assert (s["count"], s["median"]) == (3, 3)
    assert [(r["tracks"], r["startMinute"], r["endMinute"]) for r in s["longest"]] == [
        (4, 23 * 60 + 40, 23 * 60 + 40 + 70), (3, 600, 620), (1, 81, 81)]
    first = s["longest"][0]
    assert first["hours"] == pytest.approx(70 / 60)
    assert first["start"] == tokyo(2026, 11, 30, 23, 40).timestamp() * 1000
    assert first["end"] == tokyo(2026, 12, 1, 0, 50).timestamp() * 1000
    assert (s["axisStart"], s["axisEnd"]) == (1, 25)     # 01:00 .. 01:00 the next day (past midnight)
    assert d["recap"]["sessions"] == 3 and d["recap"]["longestHours"] == pytest.approx(70 / 60)


# --------------------------------------------------------------------------- discovery

def test_discovery_counts_artists_new_to_the_whole_history(lib):
    lib.play("Old", "o", tokyo(2026, 10, 1, 12))            # first play before the 30-day range
    lib.play("Old", "o", tokyo(2026, 11, 20, 12))
    lib.play("Old", "o", tokyo(2026, 11, 21, 12))
    lib.play("New", "n", tokyo(2026, 11, 20, 13), n=2)
    lib.play("Newer", "x", tokyo(2026, 11, 21, 0, 5))       # Tokyo 21 Nov (UTC: 20 Nov)
    lib.play("Newer", "x", tokyo(2026, 11, 22, 9))
    d = lib.insights("30d")
    disc = d["discovery"]
    by_day = {p["t"]: (p["artists"], p["new"]) for p in disc["points"]}
    assert len(disc["points"]) == 30 and d["bucket"] == "day"
    assert by_day[ms(date(2026, 11, 20))] == (2, 1)        # Old + New; only New is new
    assert by_day[ms(date(2026, 11, 21))] == (2, 1)        # Old + Newer
    assert by_day[ms(date(2026, 11, 22))] == (1, 0)        # Newer again: not new any more
    assert sum(p["new"] for p in disc["points"]) == disc["newTotal"] == 2
    assert all(p["new"] <= p["artists"] for p in disc["points"])
    assert disc["peak"] == {"t": ms(date(2026, 11, 20)), "artists": 2, "new": 1}      # earliest of the tie

    whole = lib.insights("all")["discovery"]             # all stored: Old is new on 1 Oct
    assert whole["newTotal"] == 3
    assert {p["t"]: p["new"] for p in whole["points"] if p["new"]} == {
        ms(date(2026, 10, 1)): 1, ms(date(2026, 11, 20)): 1, ms(date(2026, 11, 21)): 1}


# --------------------------------------------------------------------------- on repeat

def test_on_repeat_threshold_and_local_days(lib):
    # 5 plays on Tokyo's 1 Dec, which spans two UTC days: 00:00 and 01:00 Tokyo are still 30 Nov in UTC.
    for h in (0, 1, 12, 20, 23):
        lib.play("A", "Five", tokyo(2026, 12, 1, h, 30))
    lib.play("A", "Five", tokyo(2026, 12, 2, 0, 0))         # next local day
    lib.play("B", "Four", tokyo(2026, 11, 30, 10), n=4)     # below the threshold
    lib.play("C", "Twice", tokyo(2026, 11, 27, 10), n=6)    # two days on repeat: listed once, with its best
    lib.play("C", "Twice", tokyo(2026, 11, 28, 10), n=7)
    lib.play("D", "Tied", tokyo(2026, 11, 29, 10), n=5)     # same count as Five: the later day first
    rows = lib.insights("7d")["repeats"]
    assert [(r["name"], r["artist"], r["plays"], r["day"]) for r in rows] == [
        ("Twice", "C", 7, ms(date(2026, 11, 28))),
        ("Five", "A", 5, ms(date(2026, 12, 1))),
        ("Tied", "D", 5, ms(date(2026, 11, 29)))]
    assert [r["rank"] for r in rows] == [1, 2, 3] and all(r["candidates"] == [] for r in rows)


def test_on_repeat_keeps_the_top_five(lib):
    for i in range(7):
        lib.play("A", f"T{i}", tokyo(2026, 11, 30, i + 1), n=5 + i, every=timedelta(minutes=1))
    rows = lib.insights("7d")["repeats"]
    assert [(r["name"], r["plays"]) for r in rows] == [("T6", 11), ("T5", 10), ("T4", 9), ("T3", 8), ("T2", 7)]


# --------------------------------------------------------------------------- punch card and calendar

def test_punch_card_and_month_grid_are_in_local_time(lib):
    lib.play("A", "a", datetime(2026, 12, 1, 13, 0, tzinfo=UTC), n=3)     # Tue 1 Dec 22:00 Tokyo
    lib.play("B", "b", datetime(2026, 11, 29, 1, 0, tzinfo=UTC), n=2)     # Sun 29 Nov 10:00 Tokyo
    lib.play("B", "b", datetime(2026, 11, 25, 15, 30, tzinfo=UTC))        # Thu 26 Nov 00:30 Tokyo (UTC: Wed)
    d = lib.insights("7d")
    punch = d["punch"]
    assert len(punch) == 168 and sum(punch) == 6
    assert {i: c for i, c in enumerate(punch) if c} == {1 * 24 + 22: 3, 6 * 24 + 10: 2, 3 * 24 + 0: 1}
    cal = d["calendar"]
    assert cal["mode"] == "month" and cal["edges"] == [2, 3, 4, 5] and cal["max"] == 3
    # Monday 23 Nov .. Sunday 6 Dec; the range is 26 Nov .. 2 Dec.
    assert len(cal["cells"]) == 14 and cal["cells"][0]["t"] == ms(date(2026, 11, 23))
    assert [c["day"] for c in cal["cells"][:7]] == [23, 24, 25, 26, 27, 28, 29]
    inside = {c["day"]: (c["count"], c["level"]) for c in cal["cells"] if c["inRange"]}
    assert list(inside) == [26, 27, 28, 29, 30, 1, 2]
    assert inside[26] == (1, 1) and inside[29] == (2, 2) and inside[1] == (3, 3) and inside[2] == (0, 0)
    assert not any(c["inRange"] for c in cal["cells"][:3] + cal["cells"][-4:])


def test_year_view_covers_the_last_365_days_in_53_weeks(lib):
    lib.play("A", "a", tokyo(2025, 12, 3, 9))               # the range's first day (12m: 3 Dec 2025 .. 2 Dec 2026)
    lib.play("A", "a", tokyo(2026, 12, 2, 9), n=2)
    lib.play("A", "a", tokyo(2024, 6, 1, 9), n=4)           # outside the range
    cal = lib.insights("12m")["calendar"]
    assert cal["mode"] == "year" and len(cal["cells"]) == 53 * 7
    cells = cal["cells"]
    first = next(i for i, c in enumerate(cells) if c["inRange"])
    last = max(i for i, c in enumerate(cells) if c["inRange"])
    assert cells[first]["t"] == ms(date(2025, 12, 3)) and cells[last]["t"] == ms(date(2026, 12, 2))
    assert first == date(2025, 12, 3).weekday()            # column 0 starts on that week's Monday
    assert sum(c["inRange"] for c in cells) == 365
    assert [c["count"] for c in (cells[first], cells[last])] == [1, 2]

    every = lib.insights("all")["calendar"]                # all stored: the last 365 days up to the last play
    assert every["mode"] == "year" and sum(c["count"] for c in every["cells"]) == 3


@pytest.mark.parametrize("counts, edges", [
    ([], [2, 3, 4, 5]),
    ([0, 0], [2, 3, 4, 5]),
    ([1, 5, 3], [2, 3, 4, 5]),
    (list(range(1, 101)), [20, 40, 60, 80]),             # percentiles 21, 41, 61, 81, rounded
    ([1] * 50 + [200], [2, 3, 4, 5]),                     # quantiles collapse: one step apart
    ([7, 8, 9, 12, 14, 30, 33, 47, 120, 380], [9, 15, 35, 120]),
    ([3, 6], [3, 4, 5, 6]),                               # capped: the busiest day reaches the top step
    ([6, 6, 6, 6, 6], [3, 4, 5, 6]),
])
def test_calendar_bins_follow_the_data(counts, edges):
    assert insights.calendar_bins(counts) == edges


def test_calendar_levels():
    edges = [20, 40, 60, 80]
    assert [insights.level(c, edges) for c in (0, 1, 19, 20, 39, 40, 79, 80, 5000)] == [0, 1, 1, 2, 2, 3, 4, 5, 5]


# --------------------------------------------------------------------------- streams

@pytest.fixture
def spread(lib):
    """Plays from June 2024 to December 2026 (Tokyo), six artists."""
    lib.play("Zed", "z", tokyo(2024, 6, 1, 9), n=10)
    for i, (name, n) in enumerate([("Alpha", 6), ("Beta", 5), ("Gamma", 5), ("Delta", 3), ("Echo", 1)]):
        lib.play(name, "t", tokyo(2026, 11, 27, 20) + timedelta(days=i), n=n)
    return lib


@pytest.mark.parametrize("range_key, bucket, points", [
    ("7d", "day", 7), ("30d", "day", 30), ("12m", "week", 53), ("all", "month", 31)])
def test_stream_buckets_follow_the_overview_rule(spread, range_key, bucket, points):
    d = spread.insights(range_key)
    ov = overview.overview(spread.sf(), "alice", range_key, tz=TOKYO, now=NOW)
    assert d["bucket"] == bucket == ov["bucket"]
    assert [p["t"] for p in d["streams"]["points"]] == [p["t"] for p in ov["timeline"]]
    assert len(d["streams"]["points"]) == len(d["discovery"]["points"]) == points


def test_streams_are_the_top_five_artists_per_bucket(spread):
    d = spread.insights("7d")
    s = d["streams"]
    assert s["artists"] == [{"name": "Alpha", "plays": 6}, {"name": "Beta", "plays": 5}, {"name": "Gamma", "plays": 5},
                            {"name": "Delta", "plays": 3}, {"name": "Echo", "plays": 1}]   # ties by name
    counts = {p["t"]: p["counts"] for p in s["points"] if any(p["counts"])}
    assert counts == {ms(date(2026, 11, 27)): [6, 0, 0, 0, 0], ms(date(2026, 11, 28)): [0, 5, 0, 0, 0],
                      ms(date(2026, 11, 29)): [0, 0, 5, 0, 0], ms(date(2026, 11, 30)): [0, 0, 0, 3, 0],
                      ms(date(2026, 12, 1)): [0, 0, 0, 0, 1]}
    everything = spread.insights("all")["streams"]
    assert [a["name"] for a in everything["artists"]] == ["Zed", "Alpha", "Beta", "Gamma", "Delta"]   # Echo is 6th
    assert sum(sum(p["counts"]) for p in everything["points"]) == 10 + 6 + 5 + 5 + 3


# --------------------------------------------------------------------------- album wall

def test_album_wall_is_the_top_eleven_albums_with_their_covers(lib):
    for i in range(12):
        cover = f"{CDN}/64s/{i:032x}.jpg" if i % 2 == 0 else None
        lib.play(f"Artist {i}", f"Song {i}", tokyo(2026, 11, 28, 1, i * 5), album=f"Album {i:02d}",
                 album_artist="Various Artists" if i == 3 else None, n=20 - i if i != 5 else 19, cover=cover)
    wall = lib.insights("7d")["albums"]
    assert len(wall) == insights.WALL_TOP == 11
    assert [(a["rank"], a["name"], a["plays"]) for a in wall[:4]] == [
        (1, "Album 00", 20), (2, "Album 01", 19), (3, "Album 05", 19), (4, "Album 02", 18)]   # tie: by name
    assert next(a for a in wall if a["name"] == "Album 03")["artist"] == "Various Artists"   # the album's artist
    assert wall[0]["candidates"] == images.variants(f"{CDN}/64s/{0:032x}.jpg")
    assert wall[1]["candidates"] == []
    assert "Album 11" not in [a["name"] for a in wall]


# --------------------------------------------------------------------------- recap

@pytest.mark.parametrize("night, morning, top, expected", [
    (10, 0, 0, ("night", "A month of late nights")),               # exactly 50 %
    (9, 8, 0, ("morning", "Early starts")),                         # 9 = 45 % night; 8 = 40 % morning
    (9, 7, 3, ("artist", "The Hives month")),                       # 3 = 15 %
    (9, 7, 2, ("general", "Your month in music")),
])
def test_headline_rules(night, morning, top, expected):
    out = insights.headline("30d", total=20, night=night, morning=morning, artists=4, top_name="Hives",
                            top_plays=top, busiest=(1, 21, 5))
    assert (out["rule"], out["headline"]) == expected


def test_headline_wording():
    def h(range_key="all", **kw):
        args = dict(total=100, night=0, morning=0, artists=7, top_name="", top_plays=0, busiest=(6, 9, 3))
        return insights.headline(range_key, **dict(args, **kw))

    assert h("7d", night=50)["headline"] == "A week of late nights"
    assert h("12m", night=50)["headline"] == "A year of late nights"
    assert h(night=50)["headline"] == "A stretch of late nights"
    assert h("12m", top_name="The Smiths", top_plays=15)["headline"] == "The Smiths year"   # no "The The"
    assert h("7d", top_name="Björk", top_plays=15)["headline"] == "The Björk week"
    assert [h(k)["headline"] for k in ("7d", "30d", "12m", "all")] == [
        "Your week in music", "Your month in music", "Your year in music", "Your music so far"]
    assert h()["sentence"] == "100 plays from 7 artists; the busiest hour is Sunday 09:00."
    assert h(total=1, artists=1)["sentence"] == "1 play from 1 artist; the busiest hour is Sunday 09:00."
    assert h(total=0) == {"rule": "empty", "headline": "Nothing played in this range",
                          "sentence": "No scrobbles are stored for these dates."}
    assert insights.percent(1, 8) == 13 and insights.percent(1, 3) == 33 and insights.percent(0, 0) == 0


def test_recap_sentence_and_stats_come_from_the_data(lib):
    # 20 plays in the last 30 days (Tokyo): 11 between 20:00 and 04:00, 4 of them Tuesday 22:00.
    lib.play("Radiohead", "Creep", tokyo(2026, 12, 1, 22, 0), n=4, every=timedelta(minutes=3))   # Tue
    lib.play("Radiohead", "Nude", tokyo(2026, 11, 26, 23, 0), n=3)                              # Thu 23:00
    lib.play("Björk", "Jóga", tokyo(2026, 11, 20, 2, 0), n=2)                                   # Fri 02:00
    lib.play("Björk", "Hyper", tokyo(2026, 11, 14, 20, 30), n=2)                                # Sat 20:30
    lib.play("Low", "Words", tokyo(2026, 11, 10, 12, 0), n=6, every=timedelta(hours=1))         # Tue 12-17
    lib.play("Mogwai", "Hunted", tokyo(2026, 11, 8, 9, 0))                                      # morning
    lib.play("Slint", "Nosferatu", tokyo(2026, 11, 7, 17, 0))
    lib.play("Slint", "Nosferatu", tokyo(2026, 10, 1, 17, 0))                                   # outside
    lib.play("Can", "Vitamin C", tokyo(2026, 11, 9, 15, 0))
    r = lib.insights("30d")["recap"]
    assert (r["scrobbles"], r["artists"], r["tracks"], r["onePlayArtists"]) == (20, 6, 8, 3)
    assert (r["nightPlays"], r["morningPlays"]) == (11, 1)
    assert (r["busiestDay"], r["busiestHour"], r["busiestPlays"]) == (1, 22, 4)
    assert (r["rule"], r["headline"]) == ("night", "A month of late nights")
    assert r["sentence"] == "55 % of plays happen between 20:00 and 04:00; the busiest hour is Tuesday 22:00."
    assert (r["spanStart"], r["spanEnd"]) == (ms(date(2026, 11, 3)), ms(date(2026, 12, 2)))
    assert r["topArtist"] == "Radiohead" and r["topArtistPlays"] == 7


def test_unknown_profile_and_an_empty_range(lib):
    lib.play("A", "a", tokyo(2024, 1, 1, 12))
    with lib.sf() as s:
        assert insights.insights(s, "nobody", "all", tz=TOKYO, now=NOW) is None
    d = lib.insights("7d")
    assert d["recap"]["rule"] == "empty" and d["recap"]["scrobbles"] == 0
    assert d["albums"] == [] and d["repeats"] == [] and d["streams"]["artists"] == []
    assert d["sessions"]["count"] == 0 and d["discovery"]["peak"] is None and sum(d["punch"]) == 0
    assert [c["count"] for c in d["calendar"]["cells"] if c["inRange"]] == [0] * 7
    for key, empty in insights.EMPTY.items():           # the bridge's defaults have the same shape
        assert type(d[key]) is type(empty), key
        if isinstance(empty, dict):
            assert set(d[key]) == set(empty), key


def test_empty_profile(session_factory):
    Library(session_factory)
    with session_factory() as s:
        d = insights.insights(s, "alice", "all", tz=TOKYO, now=NOW)
    assert d["recap"]["rule"] == "empty" and d["streams"]["points"] == [] and d["calendar"]["cells"] == []


# --------------------------------------------------------------------------- shared plays read

def test_overview_and_insights_share_one_plays_read(spread):
    cache = plays.PlaysCache()
    with spread.sf() as s:
        first = insights.insights(s, "alice", "all", tz=TOKYO, now=NOW, plays_cache=cache)
        ov = overview.overview(s, "alice", "all", tz=TOKYO, now=NOW, plays_cache=cache)
        assert cache.loads == 1
        assert ov == overview.overview(s, "alice", "all", tz=TOKYO, now=NOW)        # same as reading again
        overview.overview(s, "alice", "7d", tz=TOKYO, now=NOW, plays_cache=cache)
        assert cache.loads == 2
        assert insights.insights(s, "alice", "all", tz=TOKYO, now=NOW, plays_cache=cache) == first
        assert cache.loads == 2
    spread.play("Zed", "z", tokyo(2026, 12, 2, 9))           # a new play: the stored count changes
    with spread.sf() as s:
        insights.insights(s, "alice", "all", tz=TOKYO, now=NOW, plays_cache=cache)
    assert cache.loads == 3


@pytest.mark.parametrize("zone", ["America/Chicago", "America/St_Johns", "Australia/Lord_Howe", "Asia/Kolkata"])
def test_local_time_matches_astimezone_around_transitions(zone):
    tz = ZoneInfo(zone)
    to_local = plays.LocalTime(tz)
    start = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp())
    for ts in range(start, start + 366 * 86400, 7 * 60 + 13):      # every ~7 minutes for a year
        expected = datetime.fromtimestamp(ts, tz).replace(tzinfo=UTC).timestamp()
        assert to_local(ts) == expected, datetime.fromtimestamp(ts, UTC)


def test_insights_import_neither_qt_nor_fastapi():
    code = ("import sys, lastfm_scraper.desktop.insights, lastfm_scraper.desktop.plays;"
            "bad = [m for m in sys.modules if m.split('.')[0] in ('PySide6', 'fastapi', 'starlette')];"
            "sys.exit(bool(bad))")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
