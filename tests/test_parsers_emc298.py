"""Parsers against saved emc298 pages (real Last.fm markup)."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from lastfm_scraper.scraper.parsers import (
    ParseError,
    parse_library,
    parse_listening_report,
    parse_loved,
    parse_profile,
    parse_tags,
    parse_top_albums,
    parse_top_artists,
    parse_top_tracks,
)
from lastfm_scraper.scraper.parsers.listening_report import _bounds_from_title


def test_profile_header(fixture_html):
    p = parse_profile(fixture_html("emc298", "profile"))
    assert p.username == "emc298"
    assert p.scrobbling_since == date(2015, 9, 21)
    assert (p.scrobbles, p.artists) == (23850, 2937)
    assert p.status is None
    assert p.timezone == "America/Chicago"
    assert p.avatar_url and p.avatar_url.startswith("https://")


def test_profile_recent_tracks_have_exact_timestamps(fixture_html):
    p = parse_profile(fixture_html("emc298", "profile"))
    assert len(p.recent_tracks) == 10
    first = p.recent_tracks[0]
    assert first.timestamp_exact
    assert first.timestamp == datetime(2018, 6, 11, 18, 22, 8, tzinfo=timezone.utc)
    assert (first.artist, first.name, first.album) == ("Lykke Li", "sex money feelings die", "so sad so sexy")


def test_profile_parser_rejects_other_pages(fixture_html):
    with pytest.raises(ParseError):
        parse_profile(fixture_html("emc298", "tags"))


def test_library_page_matches_minute_precision_of_profile(fixture_html):
    lib = parse_library(fixture_html("emc298", "library"))
    assert lib.total == 23850 and lib.pagination.total_pages == 477 and len(lib.rows) == 50
    assert lib.rows[0].timestamp == datetime(2018, 6, 11, 18, 22, tzinfo=timezone.utc)
    assert not lib.rows[0].timestamp_exact


def test_library_pages_are_contiguous(fixture_html):
    p1 = parse_library(fixture_html("emc298", "library"))
    p2 = parse_library(fixture_html("emc298", "library_page2"))
    assert p2.pagination.current_page == 2
    assert p1.rows[-1].timestamp >= p2.rows[0].timestamp


def test_empty_date_range_is_not_an_error(fixture_html):
    url = "https://www.last.fm/user/emc298/library?from=2024-01-01&to=2024-12-31"
    page = parse_library(fixture_html("emc298", "library_date_range"), url)
    assert page.rows == [] and page.pagination.total_pages == 1


def test_empty_loved_and_tags(fixture_html):
    assert parse_loved(fixture_html("emc298", "loved")).rows == []
    tags = parse_tags(fixture_html("emc298", "tags"))
    assert tags.username == "emc298" and tags.tags == []


def test_chart_totals(fixture_html):
    assert parse_top_artists(fixture_html("emc298", "top_artists")).total == 2937
    albums = parse_top_albums(fixture_html("emc298", "top_albums"))
    assert albums.total == 5401 and albums.rows[0].rank == 1 and albums.rows[0].count == 253
    tracks = parse_top_tracks(fixture_html("emc298", "top_tracks"))
    assert tracks.total == 9590
    # A track's album can belong to another artist (compilations).
    assert tracks.rows[0].album_url.startswith("https://www.last.fm/music/Various+Artists/")


def test_empty_report_gets_bounds_from_title(fixture_html):
    r = parse_listening_report(fixture_html("emc298", "listening_report_year"))
    assert r.period == "year" and r.title == "2025"
    assert r.start == datetime(2025, 1, 1, 6, tzinfo=timezone.utc)
    assert r.end == datetime(2026, 1, 1, 6, tzinfo=timezone.utc)


def test_title_bounds_match_link_bounds(fixture_html):
    linked = parse_listening_report(fixture_html("Y2K_Ends", "listening_report_week"))
    derived = _bounds_from_title(linked.title, "week", ZoneInfo(linked.timezone))
    assert derived == (linked.start, linked.end)


def test_month_title_bounds():
    start, end = _bounds_from_title("February 2024", "month", ZoneInfo("UTC"))
    assert (start.day, start.month, end.month) == (1, 2, 3)


def test_tags_with_counts():
    html = """<html><head><link rel="canonical" href="https://www.last.fm/user/bob/tags"></head><body>
      <div class="col-main"><h1 class="content-top-header">Tags Added By bob</h1>
      <ul><li><a href="/user/bob/tags/post-punk">post-punk</a> <span>12</span></li>
          <li><a href="/user/bob/tags/city+pop">city pop</a> (3)</li>
          <li><a href="/user/bob/tags/post-punk">post-punk</a></li></ul></div></body></html>"""
    page = parse_tags(html)
    assert [(t.name, t.count) for t in page.tags] == [("post-punk", 12), ("city pop", 3)]
