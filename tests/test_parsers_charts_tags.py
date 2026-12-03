"""Tags and larger charts against saved real pages (populated tags, chart page 2, last pages)."""

from datetime import datetime, timezone

from sqlalchemy import select

from lastfm_scraper.collector import CallableFetcher, Collector
from lastfm_scraper.db import ChartEntry, ChartSnapshot, UserTag
from lastfm_scraper.ingest import Ingestor
from lastfm_scraper.scraper.parsers import parse_library, parse_tags, parse_top_artists, parse_top_tracks
from tests.conftest import load


# --------------------------------------------------------------------------- tags

def test_populated_tags_page():
    page = parse_tags(load("Y2K_Ends", "tags"))
    assert page.username == "Y2K_Ends"
    assert [(t.name, t.count) for t in page.tags] == [("jpop", 2)]
    assert page.tags[0].url == "https://www.last.fm/user/Y2K_Ends/tags/jpop"


def test_tags_ingest_from_real_page(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        user = ing.get_or_create_user("Y2K_Ends")
        result = ing.ingest_tags(user, parse_tags(load("Y2K_Ends", "tags")).tags)
        assert result.inserted == 1
        ut = s.scalar(select(UserTag))
        assert (ut.tag.name, ut.count) == ("jpop", 2)


# --------------------------------------------------------------------------- charts

def test_chart_second_page_ranks():
    page = parse_top_artists(load("emc298", "top_artists_page2"))
    assert (page.pagination.current_page, page.pagination.total_pages, page.total) == (2, 59, 2937)
    assert [r.rank for r in page.rows] == list(range(51, 101))
    assert page.pagination.next_url == "?date_preset=ALL&page=3"
    counts = [r.count for r in page.rows]
    assert counts == sorted(counts, reverse=True)


def test_chart_partial_last_page():
    page = parse_top_tracks(load("emc298", "top_tracks_last_page"))
    assert (page.pagination.current_page, page.pagination.total_pages) == (192, 192)
    assert not page.pagination.has_next and page.pagination.next_url is None
    assert len(page.rows) == 40 and page.rows[-1].rank == 9590 == page.total
    assert all(r.artist and r.url for r in page.rows)


def test_recent_period_charts_of_active_user():
    artists = parse_top_artists(load("Y2K_Ends", "top_artists_last30"))
    assert (len(artists.rows), artists.pagination.total_pages, artists.total) == (50, 5, 218)
    assert artists.rows[0].rank == 1 and artists.rows[0].count >= artists.rows[-1].count
    tracks = parse_top_tracks(load("Y2K_Ends", "top_tracks_last30"))
    assert (tracks.total, tracks.pagination.total_pages) == (747, 15)
    assert all(r.kind == "track" and r.artist for r in tracks.rows)


def test_two_page_chart_through_the_collector(session_factory, settings):
    pages = {1: load("emc298", "top_artists"), 2: load("emc298", "top_artists_page2")}

    def fetch(url):
        if "/library/artists" not in url:
            raise AssertionError(url)
        return pages[2 if "page=2" in url else 1]

    cfg = settings.model_copy(update={"chart_kinds": ["artists"], "chart_periods": ["ALL"], "chart_max_pages": 2})
    c = Collector(session_factory, CallableFetcher(fetch), cfg)
    run_id = c.create_run("emc298", "full", ["charts"])
    assert c.run(run_id) == "completed"
    with session_factory() as s:
        snap = s.scalar(select(ChartSnapshot))
        assert (snap.pages_collected, snap.total_pages, snap.total_items, snap.complete) == (2, 59, 2937, False)
        ranks = list(s.scalars(select(ChartEntry.rank).where(ChartEntry.snapshot_id == snap.id)
                               .order_by(ChartEntry.rank)))
        assert ranks == list(range(1, 101))


# --------------------------------------------------------------------------- library windows & pagination

def test_year_window_reports_its_own_total_and_bounds():
    url = "https://www.last.fm/user/emc298/library?from=2018-01-01&to=2018-12-31"
    page = parse_library(load("emc298", "library_year_2018"), url)
    assert page.total == 3234 and page.pagination.total_pages == 65   # 65 * 50 >= 3234 > 64 * 50
    assert page.pagination.next_url == "?from=2018-01-01&to=2018-12-31&page=2"
    # calendar days in the page's timezone (America/Chicago), 'to' inclusive
    assert page.date_from == datetime(2018, 1, 1, 6, tzinfo=timezone.utc)
    assert page.date_to == datetime(2019, 1, 1, 6, tzinfo=timezone.utc)


def test_middle_and_last_library_pages():
    mid = parse_library(load("emc298", "library_page200"))
    assert (mid.pagination.current_page, mid.pagination.total_pages) == (200, 477)
    assert (mid.pagination.prev_url, mid.pagination.next_url) == ("?page=199", "?page=201")
    last = parse_library(load("emc298", "library_last_page"))
    assert last.pagination.current_page == last.pagination.total_pages == 477
    assert len(last.rows) == 50 and 477 * 50 == last.total               # exactly full
    assert last.rows[-1].timestamp.date().isoformat() >= "2015-09-21"   # not before "scrobbling since"
    times = [r.timestamp for r in mid.rows + last.rows]
    assert times == sorted(times, reverse=True)


# --------------------------------------------------------------------------- committed fixtures stay anonymous

def test_fixtures_carry_no_session_secrets():
    import re

    from tests.conftest import FIXTURES

    for f in FIXTURES.rglob("*.html"):
        html = f.read_text(encoding="utf-8")
        tokens = set(re.findall(r'name="csrfmiddlewaretoken"\s+value="([^"]*)"', html))
        assert tokens <= {"FIXTURE_CSRF"}, f"{f.name}: unsanitized CSRF token (run scripts/sanitize_fixtures.py)"
        assert "sessionid" not in html, f.name
        assert not re.search(r"AIza[0-9A-Za-z_-]{20,}", html), f"{f.name}: Google API key (run scripts/sanitize_fixtures.py)"
