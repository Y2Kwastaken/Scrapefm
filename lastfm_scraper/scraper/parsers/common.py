"""Shared helpers for Last.fm HTML parsing: text/number cleanup, URL decoding,
timestamps, pagination and header metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from urllib.parse import parse_qs, unquote_plus, urljoin, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.last.fm"

_WS = re.compile(r"\s+")
_INT = re.compile(r"-?\d[\d,.\s]*")


class ParseError(ValueError):
    """The HTML doesn't look like the page type the parser expects."""


def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def text(el: Tag | None) -> str | None:
    if el is None:
        return None
    t = _WS.sub(" ", el.get_text(" ", strip=True)).strip()
    return t or None


def parse_int(value: str | None) -> int | None:
    """'187,299' -> 187299, '51 scrobbles' -> 51, '' -> None."""
    if not value:
        return None
    m = _INT.search(value)
    if not m:
        return None
    digits = re.sub(r"[,.\s]", "", m.group(0))
    try:
        return int(digits)
    except ValueError:
        return None


def abs_url(href: str | None, base: str = BASE_URL) -> str | None:
    return urljoin(base, href) if href else None


def query_params(href: str | None) -> dict[str, str]:
    if not href:
        return {}
    return {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}


@dataclass(frozen=True)
class MusicPath:
    """Decoded /music/... URL: artist, optional album, optional track."""

    artist: str
    album: str | None = None
    track: str | None = None


def parse_music_url(href: str | None) -> MusicPath | None:
    """Decode '/music/Artist', '/music/Artist/Album', '/music/Artist/_/Track'
    (also the '/user/<u>/library/music/...' variants). Last.fm encodes spaces as '+'."""
    if not href:
        return None
    path = urlparse(href).path
    m = re.search(r"/music/(.+)$", path)
    if not m:
        return None
    parts = [unquote_plus(p) for p in m.group(1).split("/") if p]
    if not parts:
        return None
    artist = parts[0]
    if len(parts) >= 3 and parts[1] == "_":
        return MusicPath(artist=artist, track=parts[2])
    if len(parts) >= 2 and parts[1] != "_":
        return MusicPath(artist=artist, album=parts[1])
    return MusicPath(artist=artist)


# --------------------------------------------------------------------------- time

_TZ_FOOTER = re.compile(r"Time zone:\s*([A-Za-z_]+(?:/[A-Za-z0-9_+\-]+)*)")
_TS_FORMATS = ("%A %d %b %Y, %I:%M%p", "%d %b %Y, %I:%M%p", "%A %d %B %Y, %I:%M%p", "%d %b %Y")


def zone(name: str | None) -> tzinfo | None:
    """ZoneInfo for an IANA name; None when missing or unknown."""
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def page_timezone(soup: BeautifulSoup) -> tzinfo | None:
    """Timezone timestamps are rendered in (footer: 'Time zone: America/Chicago')."""
    el = soup.select_one(".footer-timezone")
    m = _TZ_FOOTER.search(text(el) or "") if el else None
    return zone(m.group(1)) if m else None


def parse_display_time(value: str | None, tz: tzinfo | None) -> datetime | None:
    """'Tuesday 1 Dec 2026, 3:13pm' rendered in ``tz`` -> aware UTC datetime.

    Returns a naive datetime when ``tz`` is unknown.
    """
    if not value:
        return None
    value = _WS.sub(" ", value).strip()
    for fmt in _TS_FORMATS:
        try:
            dt = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if tz is None:
            return dt
        return dt.replace(tzinfo=tz).astimezone(timezone.utc)
    return None


def from_epoch(value: str | int | None) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc) if value not in (None, "") else None
    except (TypeError, ValueError, OverflowError):
        return None


# --------------------------------------------------------------------------- page furniture

@dataclass
class Pagination:
    current_page: int = 1
    total_pages: int = 1
    next_url: str | None = None
    prev_url: str | None = None

    @property
    def has_next(self) -> bool:
        return self.current_page < self.total_pages


def parse_pagination(soup: BeautifulSoup) -> Pagination:
    nav = soup.select_one("nav.pagination")
    if nav is None:
        return Pagination()
    current = parse_int(text(nav.select_one('[aria-current="page"]'))) or 1
    pages = [parse_int(text(li)) for li in nav.select("li.pagination-page")]
    total = max([p for p in pages if p] + [current])
    nxt = nav.select_one(".pagination-next a[href]")
    prev = nav.select_one(".pagination-previous a[href]")
    return Pagination(
        current_page=current,
        total_pages=total,
        next_url=nxt["href"] if nxt else None,
        prev_url=prev["href"] if prev else None,
    )


def header_metadata(soup: BeautifulSoup, scope: Tag | None = None) -> dict[str, str]:
    """Header stat blocks, e.g. {'Scrobbles': '187,299', 'Artists': '2,345'}."""
    root = scope or soup
    out: dict[str, str] = {}
    for item in root.select(".header-metadata-item, .metadata-item"):
        title = text(item.select_one(".header-metadata-title, .metadata-title, h4"))
        value = text(item.select_one(".header-metadata-display, .metadata-display"))
        if title and value is not None:
            out.setdefault(title, value)
    return out


def page_username(soup: BeautifulSoup) -> str | None:
    """Owner of a /user/<name>/... page, from the canonical URL or header."""
    canon = soup.select_one('link[rel="canonical"]')
    href = canon.get("href") if canon else None
    m = re.search(r"/user/([^/?#]+)", href or "")
    if m:
        return unquote_plus(m.group(1))
    h = soup.select_one(".header--user .header-title a, .header-title-display-name, h1.header-title")
    return text(h)
