"""Insights stories (Qt-free) on hand-built plays in Tokyo time, plus the timeline's unfinished
period, today's plays for the tray, and the tray tooltip."""

from datetime import timedelta

import pytest

from lastfm_scraper.desktop import model, overview
from lastfm_scraper.desktop.tray import tooltip_text
from tests.test_desktop_insights import NOW, TOKYO, Library, tokyo


@pytest.fixture
def lib(session_factory):
    return Library(session_factory)


def story(lib, key, range_key="all"):
    return lib.insights(range_key)["stories"][key]


def filler(lib, y, mo, n=11):
    """A month with ``n`` artists, one play each: no artist reaches 10%."""
    for i in range(n):
        lib.play(f"F{y}{mo}{i}", "f", tokyo(y, mo, 1 + i, 12))


def test_eras_are_runs_of_months_led_by_one_artist(lib):
    for mo in (1, 2, 3):
        lib.play("Alpha", "a", tokyo(2025, mo, 2, 12), n=10, every=timedelta(hours=1))
        lib.play("Other", "o", tokyo(2025, mo, 20, 12), n=5)
    filler(lib, 2025, 4)
    lib.play("Beta", "b", tokyo(2025, 5, 3, 12), n=4)          # one month only: no era
    filler(lib, 2025, 6)
    for mo in (7, 8):
        lib.play("Gamma", "g", tokyo(2025, mo, 5, 12), n=8)
    rows = story(lib, "eras")
    assert [(r["artist"], r["start"], r["months"], r["share"]) for r in rows] == [
        ("Alpha", "Jan 2025", 3, 67), ("Gamma", "Jul 2025", 2, 100)]
    assert rows[0]["secondary"] == "Jan – Mar 2025 · 3 months" and rows[0]["value"] == "67%"
    assert story(lib, "eras", "30d") == []                     # too short a range


def test_obsessions_need_a_burst_that_has_settled(lib):
    lib.play("Dee", "Burst", tokyo(2025, 8, 1, 12), n=20, every=timedelta(hours=11))   # ~9 days
    lib.play("Dee", "Burst", tokyo(2025, 10, 1, 12))                                     # 1 of 21 after
    lib.play("Rae", "Recent", tokyo(2026, 11, 20, 12), n=20, every=timedelta(hours=11))
    lib.play("Steady", "s", tokyo(2026, 11, 30, 12))                                     # the range's last day
    lib.play("Spread", "Even", tokyo(2025, 1, 1, 12), n=20, every=timedelta(days=20))   # never a burst
    rows = story(lib, "obsessions")
    assert [(r["primary"], r["burst"], r["plays"]) for r in rows] == [("Burst", 20, 21)]
    assert rows[0]["secondary"] == "Dee · Aug 1, 2025" and rows[0]["value"] == "20 in 14 days"


def test_slow_burners_spread_over_a_year(lib):
    for m in range(14):                                       # 2 plays a month for 14 months
        y, mo = 2024 + m // 12, m % 12 + 1
        lib.play("Slow", "Burner", tokyo(y, mo, 10, 12), n=2)
    lib.play("Fast", "Fad", tokyo(2024, 3, 1, 12), n=15)       # one month: not slow
    rows = story(lib, "slowBurners")
    assert [(r["primary"], r["months"], r["plays"]) for r in rows] == [("Burner", 14, 28)]
    assert rows[0]["secondary"] == "Slow · Jan 2024 – Feb 2025" and rows[0]["value"] == "14 months"


def test_hooks_and_habits_need_all_stored(lib):
    lib.play("Quick", "q", tokyo(2025, 3, 1, 10), n=50, every=timedelta(hours=1))       # 50 plays in 2 days
    lib.play("Slowly", "s", tokyo(2024, 1, 1, 21), n=50, every=timedelta(days=2))       # never 50 in a month
    lib.play("Few", "f", tokyo(2025, 6, 7, 22), n=10)                                    # never 50
    lib.play("Late", "single", tokyo(2023, 1, 5, 12))                                    # one song, then ...
    lib.play("Late", "a", tokyo(2023, 6, 10, 12), album="Big", n=30, every=timedelta(minutes=10))
    lib.play("Late", "b", tokyo(2023, 6, 10, 17), album="Small", n=20, every=timedelta(minutes=10))
    rows = story(lib, "hooks")                                                           # in time order
    assert [(r["primary"], r["value"]) for r in rows] == [("Late", "50 plays in 8 hours"),
                                                          ("Quick", "50 plays in 2 days")]
    assert rows[0]["secondary"] == "hooked Jun 10, 2023 by Big · first heard Jan 2023"
    assert rows[1]["secondary"] == "hooked Mar 1, 2025"                                  # no album, first heard then
    habits = story(lib, "habits")
    assert [h["year"] for h in habits] == [2025, 2024, 2023]
    h24 = habits[1]
    assert (h24["plays"], h24["nightPct"], h24["peakHour"]) == (50, 100, 21)
    assert story(lib, "hooks", "y2025") == [] and story(lib, "habits", "y2025") == []


def test_album_depth(lib):
    lib.play("Band", "One", tokyo(2026, 11, 1, 12), album="LP", n=6)
    lib.play("Band", "Two", tokyo(2026, 11, 2, 12), album="LP", n=3)
    lib.play("Band", "Three", tokyo(2026, 11, 3, 12), album="LP")
    [row] = story(lib, "albumDepth")
    assert (row["primary"], row["tracks"], row["topShare"], row["plays"]) == ("LP", 3, 60, 10)
    assert row["secondary"] == "Band · favorite: One (60% of plays)" and row["value"] == "3 songs played"


def test_no_plays_no_stories(lib):
    assert all(v == [] for v in lib.insights("all")["stories"].values())


# --------------------------------------------------------------------------- timeline, today, tooltip

def test_the_unfinished_period_is_marked(lib):
    lib.play("A", "a", tokyo(2026, 10, 5, 12))
    lib.play("A", "a", tokyo(2026, 12, 1, 12))
    with lib.sf() as s:
        tl = overview.overview(s, "alice", "all", "month", tz=TOKYO, now=NOW)["timeline"]
        assert [p["partial"] for p in tl] == [False, False, True]          # December isn't over
        year = overview.overview(s, "alice", "y2026", "month", tz=TOKYO, now=NOW)["timeline"]
    assert len(year) == 12 and [p["partial"] for p in year].index(True) == 11


def test_today_and_the_newest_play(lib, session_factory):
    lib.play("Yesterday", "y", tokyo(2026, 12, 1, 23, 50))
    lib.play("Now", "Song", tokyo(2026, 12, 2, 9), n=3)
    midnight = tokyo(2026, 12, 2)
    with session_factory() as s:
        assert model.today(s, "ALICE", midnight) == (3, "Song – Now")
        assert model.today(s, "nobody", midnight) == (0, "")
        assert model.today(s, "alice", midnight + timedelta(days=1)) == (0, "Song – Now")


def test_tray_tooltip():
    assert tooltip_text("Idle", {}) == "Last.fm Scrape · Idle"
    assert tooltip_text("Idle", {"todayPlays": 1, "lastPlayed": ""}) == "Last.fm Scrape · Idle\nToday: 1 play"
    assert tooltip_text("Collecting", {"todayPlays": 1234, "lastPlayed": "Song – Band"}) == (
        "Last.fm Scrape · Collecting\nToday: 1,234 plays · last: Song – Band")


def test_an_era_survives_one_month_in_second_place(lib):
    for mo in (1, 2, 4, 5):
        lib.play("Alpha", "a", tokyo(2025, mo, 2, 12), n=10)
    lib.play("Alpha", "a", tokyo(2025, 3, 2, 12), n=4)         # March: 2nd behind Beta ...
    lib.play("Beta", "b", tokyo(2025, 3, 9, 12), n=6)          # ... and leads again in April
    lib.play("Alpha", "a", tokyo(2025, 7, 2, 12), n=3)          # July: 2nd, but June had no Alpha
    lib.play("Gamma", "g", tokyo(2025, 7, 9, 12), n=6)
    filler(lib, 2025, 6)
    [era] = story(lib, "eras")
    assert (era["artist"], era["months"], era["share"]) == ("Alpha", 5, 88)    # Jan - May, 44 of 50
    assert era["secondary"] == "Jan – May 2025 · 5 months"


def test_forgotten_favorites(lib):
    lib.play("Old Love", "o", tokyo(2023, 4, 1, 12), n=120, every=timedelta(hours=2))
    lib.play("Small", "s", tokyo(2023, 4, 1, 12), n=20)                 # too few plays
    lib.play("Current", "c", tokyo(2024, 1, 1, 12), n=150, every=timedelta(days=5))     # into 2026
    lib.play("Now", "n", tokyo(2026, 11, 30, 12))
    [row] = story(lib, "forgotten")
    assert (row["artist"], row["plays"], row["peakYear"]) == ("Old Love", 120, 2023)
    assert row["secondary"] == "last played Apr 11, 2023 · most in 2023" and row["value"] == "120 plays"
    assert story(lib, "forgotten", "y2023") == []                      # all stored only


def test_on_this_day_in_earlier_years(lib):
    lib.play("Old", "Song", tokyo(2024, 12, 2, 0, 5), n=2)        # 2 Dec in Tokyo (1 Dec in UTC)
    lib.play("Old", "Other", tokyo(2024, 12, 2, 23, 0))
    lib.play("Old", "Late", tokyo(2024, 12, 3, 0, 1))             # 3 Dec: not today
    lib.play("Older", "Hit", tokyo(2022, 12, 2, 12))
    lib.play("Now", "Today", tokyo(2026, 12, 2, 9))               # this year: not listed
    with lib.sf() as s:
        rows = overview.overview(s, "alice", "all", tz=TOKYO, now=NOW)["onThisDay"]
        assert overview.overview(s, "alice", "12m", tz=TOKYO, now=NOW)["onThisDay"] == []
        hidden = overview.overview(s, "alice", "all", tz=TOKYO, now=NOW, hidden=["older"])["onThisDay"]
    assert [(r["year"], r["plays"], r["track"]) for r in rows] == [(2024, 3, "Song"), (2022, 1, "Hit")]
    assert rows[0]["primary"] == "2024 · 2 years ago" and rows[0]["secondary"] == "most played: Song – Old"
    assert rows[1]["value"] == "1 play" and [r["year"] for r in hidden] == [2024]
