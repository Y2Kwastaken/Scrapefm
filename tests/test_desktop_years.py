"""Calendar-year ranges ("y2023") and the all-time milestones (Qt-free), on hand-built plays in
Tokyo time (+9), so local years and days differ from UTC."""

from datetime import datetime, timedelta

import pytest

from lastfm_scraper.desktop import insights, model, overview
from lastfm_scraper.desktop.worker import _milestones, _years, profile_row
from tests.test_desktop_insights import NOW, TOKYO, UTC, Library, tokyo


@pytest.fixture
def lib(session_factory):
    return Library(session_factory)


def ov(lib, range_key):
    with lib.sf() as s:
        return overview.overview(s, "alice", range_key, tz=TOKYO, now=NOW)


def test_year_keys_and_their_local_bounds():
    assert overview.year_of("y2023") == 2023 and overview.valid_range("y2023")
    for bad in ("y1999", "y20230", "2023", "yabcd", "y", "12m "):
        assert overview.year_of(bad) is None and not overview.valid_range(bad)
    rng = overview.date_range("y2024", TOKYO)
    assert rng.start == tokyo(2024, 1, 1) and rng.end == tokyo(2025, 1, 1)
    with pytest.raises(ValueError):
        overview.date_range("y1999", TOKYO)


def test_a_year_range_counts_local_new_year(lib):
    lib.play("A", "a", tokyo(2023, 12, 31, 23, 50))          # 2023 in Tokyo, 14:50 UTC
    lib.play("A", "a", tokyo(2024, 1, 1, 0, 10), n=2)        # 2024 in Tokyo, still 2023 in UTC
    lib.play("B", "b", tokyo(2024, 6, 1, 12))
    assert ov(lib, "y2023")["tiles"]["scrobbles"] == 1
    assert ov(lib, "y2024")["tiles"]["scrobbles"] == 3
    d = lib.insights("y2024")
    assert d["recap"]["headline"] == "A year of late nights"       # 2 of 3 plays after 20:00: a "year"
    assert d["bucket"] == "week"


def test_year_headline_fallback_and_whole_year_calendar(lib):
    for i, name in enumerate("ABCDEFGHIJ"):
        lib.play(name, "t", tokyo(2024, 3, 1 + i, 12))        # ten artists, 10 % each: no rule fires
    d = lib.insights("y2024")
    assert (d["recap"]["rule"], d["recap"]["headline"]) == ("general", "Your 2024 in music")
    cal = d["calendar"]
    inside = [c for c in cal["cells"] if c["inRange"]]
    assert cal["mode"] == "year" and len(inside) == 366                   # leap year, Jan 1 included
    assert inside[0]["t"] == tokyo(2024, 1, 1).timestamp() * 1000
    assert len(cal["cells"]) % 7 == 0 and len(cal["cells"]) >= 371
    assert sum(c["count"] for c in inside) == 10
    rolling = lib.insights("12m")["calendar"]                              # unchanged: the last 365 days
    assert sum(c["inRange"] for c in rolling["cells"]) == 365 and len(rolling["cells"]) == 371


def test_a_leap_year_starting_on_sunday_gets_54_columns(lib):
    lib.play("A", "a", tokyo(2040, 1, 1, 12))                  # 1 Jan 2040 is a Sunday
    cal = lib.insights("y2040", now=datetime(2040, 6, 1, tzinfo=UTC))["calendar"]
    assert sum(c["inRange"] for c in cal["cells"]) == 366 and len(cal["cells"]) == 54 * 7


def test_milestones_for_all_stored_only(lib):
    lib.play("Old", "o", tokyo(2021, 5, 1, 9))
    lib.play("Old", "o", tokyo(2023, 5, 1, 9))
    for day in range(10):                                      # 2 Mar - 11 Mar 2022: a 10-day streak
        lib.play("Busy", "b", tokyo(2022, 3, 2 + day, 20))
    lib.play("Busy", "b", tokyo(2022, 3, 20, 20), n=6)         # the busiest day
    lib.play("Busy", "b", tokyo(2022, 12, 31, 23, 58))         # ... a 2022 play that is 2022 only in Tokyo
    m = ov(lib, "all")["milestones"]
    assert m["first"] == tokyo(2021, 5, 1, 9)
    assert (m["busiestYear"], m["busiestYearPlays"]) == (2022, 17)
    assert (m["busiestDay"], m["busiestDayPlays"]) == (tokyo(2022, 3, 20), 6)
    assert (m["streakDays"], m["streakEnd"]) == (10, tokyo(2022, 3, 11))
    assert (m["loyalArtist"], m["loyalArtistYears"], m["years"]) == ("Old", 2, 3)     # 2021 and 2023; Busy only 2022
    assert ov(lib, "12m")["milestones"] is None
    flat = _milestones(m)
    assert flat["first"] == tokyo(2021, 5, 1, 9).timestamp() * 1000 and flat["busiestYear"] == 2022
    assert _milestones(None) == {}


def test_loyal_artist_ties_go_to_more_plays(lib):
    lib.play("Few", "f", tokyo(2021, 1, 5))
    lib.play("Few", "f", tokyo(2022, 1, 5))
    lib.play("Many", "m", tokyo(2021, 2, 5), n=3)
    lib.play("Many", "m", tokyo(2022, 2, 5))
    assert ov(lib, "all")["milestones"]["loyalArtist"] == "Many"


def test_no_plays_no_milestones(lib):
    assert ov(lib, "all")["milestones"] is None


def test_profile_years_newest_first(lib, session_factory):
    lib.play("A", "a", datetime(2019, 7, 15, 12, tzinfo=UTC))
    lib.play("A", "a", datetime(2022, 3, 1, 12, tzinfo=UTC))
    with session_factory() as s:
        [row] = model.users(s)
    assert profile_row(row)["years"] == [2022, 2021, 2020, 2019]
    assert _years(None, None) == []
    mid = datetime(2024, 6, 1, 12)                              # naive = UTC (SQLite)
    assert _years(mid, mid + timedelta(days=1)) == [2024]
