from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from lastfm_scraper.scraper.parsers.common import (
    make_soup,
    parse_display_time,
    parse_int,
    parse_music_url,
    parse_pagination,
)


def test_parse_int():
    assert parse_int("187,299") == 187299
    assert parse_int("51 scrobbles") == 51
    assert parse_int("") is None
    assert parse_int("no digits") is None


def test_parse_music_url_variants():
    assert parse_music_url("/music/Miki+Matsubara").artist == "Miki Matsubara"
    album = parse_music_url("/music/Junko+Yagami/%E9%BB%84%E6%98%8F%E3%81%AEBay+City")
    assert (album.artist, album.album, album.track) == ("Junko Yagami", "黄昏のBay City", None)
    track = parse_music_url("/user/x/library/music/N*E*R*D/_/Life+as+a+Fish")
    assert (track.artist, track.album, track.track) == ("N*E*R*D", None, "Life as a Fish")
    assert parse_music_url("/music/G%2F%2FZ%2FR/_/Geezer").artist == "G//Z/R"
    assert parse_music_url("/user/someone") is None


def test_display_time_is_converted_with_dst():
    chicago = ZoneInfo("America/Chicago")
    # CST (UTC-6) in December, CDT (UTC-5) in April
    assert parse_display_time("Tuesday 1 Dec 2026, 3:13pm", chicago) == datetime(2026, 12, 1, 21, 13, tzinfo=timezone.utc)
    assert parse_display_time("Monday 14 Apr 2025, 9:06pm", chicago) == datetime(2025, 4, 15, 2, 6, tzinfo=timezone.utc)
    assert parse_display_time("Monday 14 Apr 2025, 12:06am", None) == datetime(2025, 4, 14, 0, 6)
    assert parse_display_time("8 minutes ago", chicago) is None


def test_pagination_without_nav_is_single_page():
    p = parse_pagination(make_soup("<html><body></body></html>"))
    assert (p.current_page, p.total_pages, p.has_next) == (1, 1, False)
