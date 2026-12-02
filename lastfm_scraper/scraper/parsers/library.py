"""Parsers for chartlist-based pages under /user/<name>:

* ``/library``                      – scrobble history (recent tracks), paginated, date filters
* ``/loved``                        – loved tracks
* ``/library/artists|albums|tracks`` – top charts (same markup, rank + count columns)
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo

from lastfm_scraper.scraper.parsers.chartlist import parse_chart_rows
from lastfm_scraper.scraper.parsers.common import (
    ParseError,
    from_epoch,
    header_metadata,
    make_soup,
    page_timezone,
    page_username,
    parse_int,
    parse_pagination,
    query_params,
    text,
)
from lastfm_scraper.scraper.parsers.types import ChartPage

# Header stat that holds the page total, by page kind.
_TOTAL_KEYS = {
    "scrobbles": ("Scrobbles",),
    "loved": ("Loved tracks", "Loved Tracks", "Loved"),
    "artists": ("Artists Scrobbled", "Artists"),
    "albums": ("Albums Scrobbled", "Albums"),
    "tracks": ("Tracks Scrobbled", "Tracks"),
}


def _parse_chart_page(html: str, kind: str, url: str | None, tz: tzinfo | None) -> ChartPage:
    soup = make_soup(html)
    if soup.select_one("tr.chartlist-row") is None and soup.select_one(".chartlist") is None:
        if soup.select_one(".no-data-message, .library-no-data, .empty-state") is None:
            raise ParseError(f"No chartlist found; not a {kind} page?")
    page_tz = page_timezone(soup) or tz
    content = soup.select_one(".page-content") or soup
    meta = header_metadata(soup, scope=content)
    total = next((parse_int(meta[k]) for k in _TOTAL_KEYS[kind] if k in meta), None)
    if total is None:
        # e.g. <h1 class="content-top-header">Loved Tracks (14)</h1>
        m = re.search(r"\(([\d,.]+)\)\s*$", text(soup.select_one("h1.content-top-header")) or "")
        total = parse_int(m.group(1)) if m else None

    params = query_params(url)
    return ChartPage(
        username=page_username(soup),
        rows=parse_chart_rows(soup, page_tz, scope=soup.select_one("#mantle_skin, main") or soup),
        pagination=parse_pagination(soup),
        metadata=meta,
        total=total,
        date_from=_bound(params.get("from"), page_tz),
        date_to=_bound(params.get("to"), page_tz, end=True),
        date_preset=params.get("date_preset"),
        timezone=getattr(page_tz, "key", None),
    )


def _bound(value: str | None, tz: tzinfo | None, end: bool = False) -> datetime | None:
    """?from=/?to= as epoch seconds or YYYY-MM-DD (a local calendar day; ``to`` is inclusive,
    so its bound is the next local midnight)."""
    if not value:
        return None
    if value.isdigit():
        return from_epoch(value)
    try:
        d = date.fromisoformat(value) + (timedelta(days=1) if end else timedelta())
    except ValueError:
        return None
    local = datetime(d.year, d.month, d.day, tzinfo=tz or timezone.utc)
    return local.astimezone(timezone.utc)


def parse_library(html: str, url: str | None = None, tz: tzinfo | None = None) -> ChartPage:
    """Scrobble history (``/library``). ``rows`` are scrobbles, newest first."""
    return _parse_chart_page(html, "scrobbles", url, tz)


# The first page of the scrobble history *is* the recent-tracks list.


def parse_loved(html: str, url: str | None = None, tz: tzinfo | None = None) -> ChartPage:
    """Loved tracks (``/loved``). ``timestamp`` is when the track was loved."""
    return _parse_chart_page(html, "loved", url, tz)


def parse_top_artists(html: str, url: str | None = None, tz: tzinfo | None = None) -> ChartPage:
    return _parse_chart_page(html, "artists", url, tz)


def parse_top_albums(html: str, url: str | None = None, tz: tzinfo | None = None) -> ChartPage:
    return _parse_chart_page(html, "albums", url, tz)


def parse_top_tracks(html: str, url: str | None = None, tz: tzinfo | None = None) -> ChartPage:
    return _parse_chart_page(html, "tracks", url, tz)
