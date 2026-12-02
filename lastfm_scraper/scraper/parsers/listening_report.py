"""Parser for /user/<name>/listening-report[/week|/month|/year].

Most charts on this page ship an HTML fallback table next to the Highcharts canvas;
those tables are the primary data source here.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lastfm_scraper.scraper.parsers.common import (
    ParseError,
    abs_url,
    from_epoch,
    make_soup,
    page_timezone,
    page_username,
    parse_int,
    query_params,
    text,
)


@dataclass
class ReportItem:
    rank: int
    name: str
    scrobbles: int | None = None
    artist: str | None = None
    url: str | None = None
    listener_bracket: str | None = None   # e.g. "Top 1%"


@dataclass
class ReportTopList:
    kind: str                       # "artists" | "albums" | "tracks"
    total: int | None = None        # distinct artists/albums/tracks in the period
    change_pct: float | None = None  # signed, vs. previous period
    items: list[ReportItem] = field(default_factory=list)


@dataclass
class QuickFact:
    title: str
    value: str | None
    detail: str | None = None
    change: float | None = None      # signed; % for most facts, absolute for some
    comparison: str | None = None
    url: str | None = None


@dataclass
class LeaderboardEntry:
    rank: int | None
    username: str
    value: str | None                # "356 scrobbles" / "8% new artists"
    top_artist: str | None = None    # verbatim, e.g. "The Beatles • Lossless" is a real scrobbled name
    top_artist_url: str | None = None


@dataclass
class Leaderboard:
    title: str
    user_rank: int | None = None
    out_of: int | None = None
    comparison: str | None = None
    entries: list[LeaderboardEntry] = field(default_factory=list)


@dataclass
class ListeningReport:
    username: str | None
    period: str | None                 # "week" | "month" | "year"
    title: str | None                  # "20 Nov 2026 - 26 Nov 2026"
    start: datetime | None             # UTC, from the report's own links
    end: datetime | None
    timezone: str | None
    scrobbles: int | None
    scrobbles_change_pct: float | None
    scrobble_history: list[dict] = field(default_factory=list)   # {label, scrobbles, comparison}
    top_artists: ReportTopList | None = None
    top_albums: ReportTopList | None = None
    top_tracks: ReportTopList | None = None
    music_ratio: dict[str, dict] = field(default_factory=dict)   # {"Tracks": {count, comparison}}
    fingerprint: list[dict] = field(default_factory=list)        # {category, user, global}
    top_tags: dict = field(default_factory=dict)                 # {"periods": [...], "tags": {tag: [..]}}
    decades: list[dict] = field(default_factory=list)            # {decade, scrobbles, top_album, artist}
    listening_clock: list[dict] = field(default_factory=list)    # {hour, scrobbles}
    quick_facts: list[QuickFact] = field(default_factory=list)
    leaderboards: list[Leaderboard] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- helpers

def _signed_change(badge: Tag | None) -> float | None:
    """'37%' + arrow--down -> -37.0."""
    if badge is None:
        return None
    raw = text(badge.select_one(".report-badge-text")) or text(badge)
    m = re.search(r"-?\d+(?:\.\d+)?", (raw or "").replace(",", ""))
    if not m:
        return None
    val = abs(float(m.group(0)))
    classes = " ".join(" ".join(el.get("class", [])) for el in [badge, *badge.find_all(True)])
    return -val if "--down" in classes else val


def _table(soup: BeautifulSoup, cls: str) -> tuple[list[str], list[list[str]]]:
    t = soup.select_one(f"table.{cls}")
    if t is None:
        return [], []
    heads = [text(th) or "" for th in t.select("thead th")]
    rows = [[text(td) or "" for td in tr.select("td, th")] for tr in t.select("tbody tr")]
    return heads, rows


def _music_url(artist: str, album: str | None = None, track: str | None = None) -> str:
    q = lambda s: quote_plus(s, safe="&,!()*'")  # noqa: E731 - mirrors Last.fm's lenient encoding
    path = f"/music/{q(artist)}"
    if album:
        path += f"/{q(album)}"
    elif track:
        path += f"/_/{q(track)}"
    return abs_url(path)  # type: ignore[return-value]


def _modal_name_artist(modal: Tag) -> tuple[str | None, str | None]:
    header = modal.select_one(".top-item-modal-header")
    if header is None:
        return None, None
    span = header.find("span")
    artist = text(span)
    name = "".join(s for s in header.find_all(string=True, recursive=False)).strip() or None
    return name, artist


def _modal_data(modal: Tag) -> dict[str, str]:
    out = {}
    for item in modal.select(".top-item-modal-data-item"):
        k = text(item.select_one(".top-item-modal-data-item-title"))
        v = text(item.select_one(".top-item-modal-data-item-value"))
        if k:
            out[k] = v
    return out


_KIND_SINGULAR = {"artists": "artist", "albums": "album", "tracks": "track"}


def _parse_top_list(col: Tag) -> ReportTopList | None:
    kind = (text(col.select_one(".top-item-overview__type")) or "").lower()
    if kind not in _KIND_SINGULAR:
        return None
    out = ReportTopList(
        kind=kind,
        total=parse_int(text(col.select_one(".top-item-overview__scrobbles"))),
        change_pct=_signed_change(col.select_one(".top-item-overview__change .report-badge")),
    )
    top = col.select_one(".listening-report-top-item")
    if top is not None:
        name = re.sub(r"^#\d+\s*", "", text(top.select_one(".heading-name")) or "")
        artist = text(top.select_one(".heading-subtitle"))
        if name:
            out.items.append(ReportItem(
                rank=1,
                name=name,
                artist=artist,
                scrobbles=parse_int(text(top.select_one(".listening-report-top-item-heading-value"))),
                url=_music_url(name) if kind == "artists" else (
                    _music_url(artist, album=name) if kind == "albums" and artist else
                    _music_url(artist, track=name) if artist else None),
            ))
    for li in col.select(".listening-report-secondary-top-item"):
        rank = parse_int(text(li.select_one(".listening-report-secondary-top-item-ordinal")))
        name = text(li.select_one(".listening-report-secondary-top-item-name"))
        if rank is None or not name:
            continue
        modal = li.select_one(".top-item-modal")
        artist = None
        data: dict[str, str] = {}
        link = None
        if modal is not None:
            _, artist = _modal_name_artist(modal)
            data = _modal_data(modal)
            link = modal.select_one('a[href^="/music/"]')
        out.items.append(ReportItem(
            rank=rank,
            name=name,
            artist=artist if kind != "artists" else None,
            scrobbles=parse_int(data.get("Scrobbles")) or parse_int(
                text(li.select_one(".listening-report-secondary-top-item-value"))),
            url=abs_url(link["href"]) if link else None,
            listener_bracket=data.get("Listener bracket"),
        ))
    return out


def _parse_leaderboard(box: Tag) -> Leaderboard:
    lb = Leaderboard(title=text(box.select_one(".report-box-title")) or "")
    rank_box = box.select_one(".community-entry__rank")
    if rank_box is not None:
        disp = rank_box.select_one(".header-metadata-display")
        lb.out_of = parse_int(text(disp.select_one(".user-count"))) if disp else None
        if disp is not None:
            own = "".join(disp.find_all(string=True, recursive=False))
            lb.user_rank = parse_int(own)
        lb.comparison = text(rank_box.select_one(".listening-report-highlight-comparison"))
    for entry in box.select(".scrollable-section .community-entry"):
        user = text(entry.select_one(".community-entry__username"))
        if not user:
            continue
        lb.entries.append(LeaderboardEntry(
            rank=parse_int(text(entry.select_one(".community-entry__ordinal"))),
            username=user,
            value=text(entry.select_one(".community-entry__scrobbles")),
            top_artist=text(entry.select_one(".community-entry__artist-name")),
            top_artist_url=abs_url(a["href"]) if (a := entry.select_one("a.community-entry__top-artist[href]")) else None,
        ))
    return lb


def _parse_quick_fact(box: Tag) -> QuickFact | None:
    title = text(box.select_one(".quick-fact-title"))
    if not title:
        return None
    row = box.select_one(".quick-fact-row")
    return QuickFact(
        title=title,
        value=text(box.select_one(".quick-fact-data-value")),
        detail=text(box.select_one(".quick-fact-data-detail")),
        change=_signed_change(box.select_one(".report-badge")),
        comparison=text(box.select_one(".quick-fact-comparison-text")),
        url=abs_url(row.get("href")) if row is not None and row.name == "a" else None,
    )


# --------------------------------------------------------------------------- entry point

def _bounds_from_title(title: str | None, period: str | None, tz) -> tuple[datetime | None, datetime | None]:
    """'20 Nov 2026 - 26 Nov 2026' / 'November 2026' / '2025' -> [start, end) in UTC.

    Matches the report links' convention: local midnight of the first day to local
    midnight after the last day."""
    if not title:
        return None, None
    title = " ".join(title.split())
    first = last = None
    try:
        if m := re.fullmatch(r"(\d{1,2} \w{3} \d{4})\s*-\s*(\d{1,2} \w{3} \d{4})", title):
            first = datetime.strptime(m.group(1), "%d %b %Y")
            last = datetime.strptime(m.group(2), "%d %b %Y") + timedelta(days=1)
        elif re.fullmatch(r"\d{4}", title):
            first = datetime(int(title), 1, 1)
            last = datetime(int(title) + 1, 1, 1)
        elif m := re.fullmatch(r"(\w+) (\d{4})", title):
            first = datetime.strptime(f"1 {m.group(1)} {m.group(2)}", "%d %B %Y")
            last = datetime(first.year + (first.month == 12), first.month % 12 + 1, 1)
    except ValueError:
        return None, None
    if first is None or last is None:
        return None, None
    zone = tz or timezone.utc
    return (first.replace(tzinfo=zone).astimezone(timezone.utc),
            last.replace(tzinfo=zone).astimezone(timezone.utc))


class ReportUnavailable(ParseError):
    """A real report page without a report: locked (monthly/yearly need Last.fm Pro) or no plays."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason   # "locked" | "empty"


def parse_listening_report(html: str) -> ListeningReport:
    soup = make_soup(html)
    if soup.select_one(".listening-report-row") is None:
        placeholder = soup.select_one(".listening-report-row--centered .no-scrobbles-container")
        if placeholder is not None:
            notice = " ".join(placeholder.get_text(" ", strip=True).split())
            raise ReportUnavailable("locked" if "locked" in notice.lower() else "empty", notice[:200])
        raise ParseError("Not a listening report page")

    body_cls = " ".join(soup.body.get("class", [])) if soup.body else ""
    m = re.search(r"listening-report_(week|month|year)", body_cls)
    period = m.group(1) if m else None

    # Exact period bounds: every "View full chart" link carries ?from=<epoch>&to=<epoch>.
    start = end = None
    for a in soup.select('a[href*="from="][href*="to="]'):
        q = query_params(a["href"])
        if q.get("from", "").isdigit() and q.get("to", "").isdigit():
            start, end = from_epoch(q["from"]), from_epoch(q["to"])
            break

    tz = page_timezone(soup)
    if start is None:
        # Empty reports have no chart links: derive the bounds from the headline instead.
        start, end = _bounds_from_title(text(soup.select_one(".report-headline-title")), period, tz)
    overview = soup.select_one(".report-box-container--overview") or soup
    report = ListeningReport(
        username=page_username(soup),
        period=period,
        title=text(soup.select_one(".report-headline-title")),
        start=start,
        end=end,
        timezone=getattr(tz, "key", None),
        scrobbles=parse_int(text(overview.select_one(".report-headline-total.hidden-xs"))
                            or text(overview.select_one(".report-headline-total"))),
        scrobbles_change_pct=_signed_change(overview.select_one(".report-headline-meta .report-badge")),
    )

    _, rows = _table(soup, "js-scrobble-stats-history-data")
    report.scrobble_history = [
        {"label": r[0], "scrobbles": parse_int(r[1]), "comparison": parse_int(r[2]) if len(r) > 2 else None}
        for r in rows if r
    ]

    for col in soup.select(".listening-report-row__col--top-items"):
        top = _parse_top_list(col)
        if top is not None:
            setattr(report, f"top_{top.kind}", top)

    ratio = soup.select_one(".report-box-container--music-ratio")
    if ratio is not None:
        for item in ratio.select(".music-ratio--details .item"):
            label = "".join(item.find_all(string=True, recursive=False)).strip()
            if label:
                report.music_ratio[label] = {
                    "count": parse_int(text(item.select_one(".count"))),
                    "comparison": parse_int(text(item.select_one(".comparison"))),
                }

    _, rows = _table(soup, "js-fingerprint-data")
    report.fingerprint = [
        {"category": r[0], "user": parse_int(r[2]), "global": parse_int(r[3])} for r in rows if len(r) >= 4
    ]

    heads, rows = _table(soup, "js-top-tags-over-time-table")
    if heads:
        report.top_tags = {
            "periods": heads[1:],
            "tags": {r[0]: [parse_int(v) or 0 for v in r[1:]] for r in rows if r},
        }

    heads, rows = _table(soup, "js-music-decade-data")
    report.decades = [
        {"decade": r[0], "scrobbles": parse_int(r[1]), "top_album": r[2] or None} for r in rows if len(r) >= 3
    ]
    decade_box = soup.select_one(".report-box-container--music-by-decade")
    if decade_box is not None:
        by_decade = {d["decade"]: d for d in report.decades}
        for modal in decade_box.select(".top-item-modal"):
            label = text(modal.select_one(".top-item-modal-label")) or ""
            decade = label.split("•")[-1].strip()
            if decade in by_decade:
                name, artist = _modal_name_artist(modal)
                link = modal.select_one('a[href^="/music/"]')
                by_decade[decade].update(top_album=name or by_decade[decade]["top_album"], artist=artist,
                                         url=abs_url(link["href"]) if link else None)

    _, rows = _table(soup, "js-listening-clock-data")
    report.listening_clock = [{"hour": parse_int(r[0]), "scrobbles": parse_int(r[1])} for r in rows if len(r) >= 2]

    report.quick_facts = [qf for box in soup.select(".report-box-container--quick-fact")
                          if (qf := _parse_quick_fact(box)) is not None]
    report.leaderboards = [_parse_leaderboard(box) for box in soup.select(
        ".report-box-container--scrobble-leaderboard, .report-box-container--discovery-leaderboard")]
    return report
