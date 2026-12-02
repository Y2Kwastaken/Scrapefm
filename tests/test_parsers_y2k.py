"""Parser tests against real pages saved from /user/Y2K_Ends (logged out, America/Chicago)."""

from datetime import datetime, timezone

import pytest

from lastfm_scraper.scraper.parsers import (
    ParseError,
    ReportUnavailable,
    parse_library,
    parse_listening_report,
    parse_loved,
)

USER = "Y2K_Ends"


# --------------------------------------------------------------------------- library / recent tracks

@pytest.fixture
def library(fixture_html):
    return parse_library(fixture_html(USER, "library"), url=f"https://www.last.fm/user/{USER}/library")


def test_library_header_and_pagination(library):
    assert library.username == USER
    assert library.timezone == "America/Chicago"
    assert library.total == 187_299
    assert library.metadata["Scrobbles per day (average)"] == "69"
    assert library.pagination.current_page == 1
    assert library.pagination.total_pages == 3746
    assert library.pagination.next_url == "?page=2"
    assert library.pagination.has_next


def test_library_rows(library):
    assert len(library.rows) == 50
    first = library.rows[0]
    assert first.kind == "track"
    assert (first.name, first.artist, first.album) == ("Wash", "Miki Matsubara", "Miki Matsubara Best Collection")
    assert first.url == "https://www.last.fm/music/Miki+Matsubara/_/Wash"
    assert first.artist_url == "https://www.last.fm/music/Miki+Matsubara"
    assert first.timestamp == datetime(2026, 12, 1, 21, 13, tzinfo=timezone.utc)
    assert first.loved is False
    assert first.image_url.startswith("https://lastfm-img")


def test_library_rows_are_complete_and_newest_first(library):
    assert all(r.name and r.artist and r.timestamp for r in library.rows)
    stamps = [r.timestamp for r in library.rows]
    assert stamps == sorted(stamps, reverse=True)


def test_library_unicode_names(library):
    names = {r.name for r in library.rows}
    assert "黄昏のBAY CITY" in names


# --------------------------------------------------------------------------- loved

@pytest.fixture
def loved(fixture_html):
    return parse_loved(fixture_html(USER, "loved"))


def test_loved(loved):
    assert loved.total == 14
    assert len(loved.rows) == 14
    assert not loved.pagination.has_next
    assert all(r.loved for r in loved.rows)
    first = loved.rows[0]
    assert (first.name, first.artist, first.album) == ("Life as a Fish", "N*E*R*D", "Nothing")
    assert first.timestamp == datetime(2025, 4, 15, 2, 6, tzinfo=timezone.utc)  # 9:06pm CDT


# --------------------------------------------------------------------------- listening report

@pytest.fixture
def report(fixture_html):
    return parse_listening_report(fixture_html(USER, "listening_report_week"))


def test_report_overview(report):
    assert report.username == USER
    assert report.period == "week"
    assert report.title == "20 Nov 2026 - 26 Nov 2026"
    assert report.start == datetime(2026, 11, 20, 6, tzinfo=timezone.utc)
    assert report.end == datetime(2026, 11, 27, 6, tzinfo=timezone.utc)
    assert report.scrobbles == 356
    assert report.scrobbles_change_pct == -37.0
    assert [d["label"] for d in report.scrobble_history] == ["Fri", "Sat", "Sun", "Mon", "Tue", "Wed", "Thu"]
    assert sum(d["scrobbles"] for d in report.scrobble_history) == 356


def test_report_top_lists(report):
    artists, albums, tracks = report.top_artists, report.top_albums, report.top_tracks
    assert (artists.total, artists.change_pct) == (90, -16.0)
    assert [i.rank for i in artists.items] == [1, 2, 3, 4, 5]
    assert (artists.items[0].name, artists.items[0].scrobbles) == ("Kevin Abstract", 51)
    assert artists.items[1].listener_bracket == "Top 1%"
    assert (albums.items[0].name, albums.items[0].artist, albums.items[0].scrobbles) == ("Blush", "Kevin Abstract", 54)
    assert (albums.items[1].name, albums.items[1].artist) == ("TA13OO", "Denzel Curry")
    assert (tracks.items[0].name, tracks.items[0].artist) == ("PRESTO!", "TERROR REID")
    assert tracks.items[4].artist == "G//Z/R"


def test_report_tables(report):
    assert report.music_ratio["Tracks"] == {"count": 239, "comparison": 331}
    assert {f["category"] for f in report.fingerprint} >= {"Consistency", "Discovery rate", "Replay rate"}
    assert report.top_tags["periods"][-1] == "26 Nov"
    assert report.top_tags["tags"]["hip-hop"][-1] == 73
    assert len(report.listening_clock) == 24
    assert sum(c["scrobbles"] for c in report.listening_clock) == report.scrobbles
    decades = {d["decade"]: d for d in report.decades}
    assert decades["2020s"]["scrobbles"] == 185
    assert (decades["1970s"]["top_album"], decades["1970s"]["artist"]) == ("Sunshower", "大貫妙子")


def test_report_quick_facts_and_leaderboards(report):
    facts = {f.title: f for f in report.quick_facts}
    assert facts["Listening time"].value == "22" and facts["Listening time"].change == -38.0
    assert facts["Scrobbles in most active day"].change == 17.0
    scrobble_lb, discovery_lb = report.leaderboards
    assert (scrobble_lb.user_rank, scrobble_lb.out_of) == (1, 8)
    assert scrobble_lb.entries[0].username == USER
    assert discovery_lb.user_rank == 4
    lossless = [e for e in discovery_lb.entries if e.top_artist and "Lossless" in e.top_artist]
    assert lossless and lossless[0].top_artist_url.endswith("Yung+Lean+%E2%80%A2+Lossless")


# --------------------------------------------------------------------------- wrong page type

def test_locked_report_is_recognised(fixture_html):
    # Monthly/yearly reports need Last.fm Pro; Y2K_Ends's page shows "Report locked" instead.
    with pytest.raises(ReportUnavailable) as exc:
        parse_listening_report(fixture_html(USER, "listening_report_month_locked"))
    assert exc.value.reason == "locked" and "Report locked" in str(exc.value)


def test_parsers_reject_wrong_pages(fixture_html):
    with pytest.raises(ParseError) as exc:
        parse_listening_report(fixture_html(USER, "library"))
    assert not isinstance(exc.value, ReportUnavailable)
    with pytest.raises(ParseError):
        parse_library("<html><body><h1>Client Challenge</h1></body></html>")
