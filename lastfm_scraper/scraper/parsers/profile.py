"""Parser for the profile overview page, ``/user/<name>``.

The header carries the account facts (display name, avatar, "scrobbling since", totals);
the body has the 10 most recent scrobbles with exact epoch timestamps. The top
artists/albums/tracks sections are lazy-loaded partials, so charts come from the
``/library/...`` pages instead.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from lastfm_scraper.scraper.parsers.chartlist import parse_chart_rows
from lastfm_scraper.scraper.parsers.common import (
    ParseError,
    abs_url,
    header_metadata,
    make_soup,
    page_timezone,
    page_username,
    parse_int,
    text,
)
from lastfm_scraper.scraper.parsers.types import ChartRow

_SINCE = re.compile(r"scrobbling since\s+(\d{1,2} \w{3} \d{4})", re.I)


@dataclass
class UserProfile:
    username: str
    display_name: str | None = None
    url: str | None = None
    avatar_url: str | None = None
    scrobbling_since: date | None = None
    status: str | None = None              # "subscriber", "staff", ... (None for regular accounts)
    scrobbles: int | None = None
    artists: int | None = None
    loved_tracks: int | None = None
    timezone: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    recent_tracks: list[ChartRow] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def parse_profile(html: str) -> UserProfile:
    soup = make_soup(html)
    header = soup.select_one(".header--user, header.header") or soup
    title_link = header.select_one("h1.header-title a[href^='/user/']") or soup.select_one(
        "h1.header-title a[href^='/user/']")
    username = page_username(soup) or text(title_link)
    if not username or soup.select_one(".header-metadata") is None:
        raise ParseError("Not a user profile page")

    since_text = text(soup.select_one(".header-scrobble-since")) or ""
    since = None
    if m := _SINCE.search(since_text):
        try:
            since = datetime.strptime(m.group(1), "%d %b %Y").date()
        except ValueError:
            since = None

    status = None
    label = soup.select_one(".header-title-status-container .label")
    for cls in (label.get("class", []) if label is not None else []):
        if cls.startswith("user-status-"):
            value = cls.removeprefix("user-status-")
            status = None if value in ("", "None", "none") else value.lower()

    meta = header_metadata(soup, scope=soup.select_one(".header-metadata"))
    avatar = soup.select_one(".header-avatar img, .header-avatar-inner-wrap img")
    display = (text(soup.select_one(".header-title-display-name")) or "").strip() or None
    tz = page_timezone(soup)
    recent_root = soup.select_one("#recent-tracks-section")
    return UserProfile(
        username=username,
        display_name=display,
        url=abs_url(f"/user/{username}"),
        avatar_url=avatar.get("src") if avatar is not None else None,
        scrobbling_since=since,
        status=status,
        scrobbles=parse_int(meta.get("Scrobbles")),
        artists=parse_int(meta.get("Artists")),
        loved_tracks=parse_int(meta.get("Loved Tracks") or meta.get("Loved tracks")),
        timezone=getattr(tz, "key", None),
        metadata=meta,
        recent_tracks=parse_chart_rows(soup, tz, scope=recent_root) if recent_root is not None else [],
    )
