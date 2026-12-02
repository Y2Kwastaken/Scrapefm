"""Import saved HTML pages (no network): ``<dir>/manifest.json`` + ``<dir>/<key>.html``.

The manifest format is what ``scripts/fetch_fixtures.py`` writes:
``{"username": ..., "pages": {"<key>": {"url": ..., "fetched_at": ...}}}``.
Each page is routed to the right parser by its URL and ingested like a live page.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper.ingest import Ingestor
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
from lastfm_scraper.scraper.parsers.common import query_params

log = logging.getLogger(__name__)

_CHARTS = {"artists": parse_top_artists, "albums": parse_top_albums, "tracks": parse_top_tracks}


@dataclass(frozen=True)
class PageKind:
    kind: str                 # profile | library | loved | chart | report | tags
    username: str
    chart_kind: str | None = None
    period: str | None = None


def classify(url: str) -> PageKind | None:
    path = urlparse(url).path.rstrip("/")
    m = re.match(r"^/user/([^/]+)(/.*)?$", path)
    if not m:
        return None
    user, rest = m.group(1), m.group(2) or ""
    if rest == "":
        return PageKind("profile", user)
    if rest == "/library":
        return PageKind("library", user)
    if rest == "/loved":
        return PageKind("loved", user)
    if rest == "/tags":
        return PageKind("tags", user)
    if cm := re.fullmatch(r"/library/(artists|albums|tracks)", rest):
        q = query_params(url)
        period = q.get("date_preset") or ("CUSTOM" if "from" in q else "LAST_7_DAYS")
        return PageKind("chart", user, chart_kind=cm.group(1), period=period)
    if rm := re.fullmatch(r"/listening-report(?:/(week|month|year))?", rest):
        return PageKind("report", user, period=rm.group(1) or "week")
    return None


def import_directory(session_factory: sessionmaker[Session], directory: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    stats: dict[str, int] = {}
    # Profile first, so the user row carries timezone/scrobbling_since before anything else.
    def profile_first(item: tuple[str, dict]) -> int:
        kind = classify(item[1]["url"])
        return 0 if kind is not None and kind.kind == "profile" else 1

    pages = sorted(manifest.get("pages", {}).items(), key=profile_first)
    with session_factory() as s:
        ing = Ingestor(s)
        for key, info in pages:
            file = directory / f"{key}.html"
            url = info.get("final_url") or info["url"]
            kind = classify(url)
            if not file.exists() or kind is None:
                log.warning("skipping %s (%s)", key, "missing file" if not file.exists() else f"unknown page {url}")
                stats["skipped"] = stats.get("skipped", 0) + 1
                continue
            html = file.read_text(encoding="utf-8")
            captured = datetime.fromisoformat(info["fetched_at"]) if info.get("fetched_at") else None
            try:
                _ingest(ing, kind, html, url, captured)
            except ParseError as exc:
                log.warning("skipping %s: %s", key, exc)
                stats["skipped"] = stats.get("skipped", 0) + 1
                continue
            stats[kind.kind] = stats.get(kind.kind, 0) + 1
        s.commit()
    return stats


def _ingest(ing: Ingestor, kind: PageKind, html: str, url: str, captured: datetime | None) -> None:
    user = ing.get_or_create_user(kind.username)
    if kind.kind == "profile":
        ing.ingest_profile(parse_profile(html), captured_at=captured)
    elif kind.kind == "library":
        ing.ingest_scrobbles(user, parse_library(html, url).rows)
    elif kind.kind == "loved":
        ing.ingest_loved(user, parse_loved(html, url).rows)   # a single page can't prove removals
    elif kind.kind == "tags":
        ing.ingest_tags(user, parse_tags(html).tags)
    elif kind.kind == "chart":
        page = _CHARTS[kind.chart_kind](html, url)
        snap = ing.begin_chart(user, kind.chart_kind, kind.period, captured_at=captured,
                               date_from=page.date_from, date_to=page.date_to)
        ing.add_chart_page(snap, page)
        ing.finish_chart(snap, complete=page.pagination.total_pages <= 1)
    elif kind.kind == "report":
        ing.ingest_report(user, parse_listening_report(html))
