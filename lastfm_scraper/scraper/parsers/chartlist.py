"""Parser for Last.fm 'chartlist' tables.

The same ``tr.chartlist-row`` markup is used by library scrobbles, loved tracks and
the top artists/albums/tracks charts; columns vary by page, so every field is optional.
"""

from __future__ import annotations

import re
from datetime import tzinfo

from bs4 import BeautifulSoup, Tag

from lastfm_scraper.scraper.parsers.common import (
    abs_url,
    from_epoch,
    parse_display_time,
    parse_int,
    parse_music_url,
    text,
)
from lastfm_scraper.scraper.parsers.types import ChartRow


def _kind_for(path) -> str:
    if path is None:
        return "track"
    if path.track:
        return "track"
    if path.album:
        return "album"
    return "artist"


def parse_chart_row(row: Tag, tz: tzinfo | None) -> ChartRow | None:
    name_link = row.select_one("td.chartlist-name a[href]")
    if name_link is None:
        return None
    name = name_link.get("title") or text(name_link)
    if not name:
        return None
    href = name_link["href"]
    path = parse_music_url(href)
    kind = _kind_for(path)

    out = ChartRow(kind=kind, name=name, url=abs_url(href))

    artist_link = row.select_one("td.chartlist-artist a[href]")
    if artist_link is not None:
        out.artist = artist_link.get("title") or text(artist_link)
        out.artist_url = abs_url(artist_link["href"])
    elif path is not None and kind != "artist":
        out.artist = path.artist
        seg = re.search(r"/music/[^/?#]+", href)
        out.artist_url = abs_url(seg.group(0)) if seg else None

    cover = row.select_one("td.chartlist-image a[href]")
    img = row.select_one("td.chartlist-image img")
    if img is not None and img.get("src"):
        out.image_url = img["src"]
    if kind == "track" and cover is not None:
        album_path = parse_music_url(cover["href"])
        if album_path and album_path.album:
            out.album = (img.get("alt") if img is not None else None) or album_path.album
            out.album_url = abs_url(cover["href"])

    out.rank = parse_int(text(row.select_one("td.chartlist-index")))
    count = row.select_one(".chartlist-count-bar-value")
    if count is not None:
        out.count = parse_int(text(count))

    love = row.select_one("td.chartlist-loved [data-toggle-button-current-state]")
    if love is not None:
        out.loved = love["data-toggle-button-current-state"] == "loved"

    out.scrobble_id = row.get("data-edit-scrobble-id")
    classes = row.get("class", [])
    ts_cell = row.select_one("td.chartlist-timestamp")
    out.now_playing = "chartlist-row--now-scrobbling" in classes or (
        ts_cell is not None and "scrobbling now" in (text(ts_cell) or "").lower()
    )
    if ts_cell is not None and not out.now_playing:
        span = ts_cell.select_one("span[title]")
        out.timestamp_text = span["title"] if span else text(ts_cell)
        out.timestamp = parse_display_time(out.timestamp_text, tz)
    # Some lists (the profile's recent tracks) carry the exact epoch: prefer it.
    exact = from_epoch(row.get("data-timestamp")) if not out.now_playing else None
    if exact is not None:
        out.timestamp = exact
        out.timestamp_exact = True
    return out


def parse_chart_rows(soup: BeautifulSoup, tz: tzinfo | None, scope: Tag | None = None) -> list[ChartRow]:
    root = scope or soup
    rows = []
    for tr in root.select("tr.chartlist-row"):
        parsed = parse_chart_row(tr, tz)
        if parsed is not None:
            rows.append(parsed)
    return rows
