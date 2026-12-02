"""A fake Last.fm that renders the real page markup from in-memory data.

Used as the "browser" in collector/API tests: it paginates, filters by date range,
shows empty states, and can be told to serve a CAPTCHA (raise AccessChallengeError)
on a given request — exactly what the collector sees from the real BrowserFetcher.
"""

from __future__ import annotations

import html as h
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from zoneinfo import ZoneInfo

from lastfm_scraper.collector import AccessChallengeError


@dataclass
class Play:
    artist: str
    track: str
    at: datetime                     # aware UTC
    album: str | None = None
    album_artist: str | None = None  # defaults to artist


@dataclass
class FakeUser:
    username: str
    tz: str = "America/Chicago"
    since: date = date(2016, 3, 1)
    plays: list[Play] = field(default_factory=list)        # any order
    loved: list[tuple[str, str, datetime]] = field(default_factory=list)   # artist, track, loved_at
    tags: list[tuple[str, int]] = field(default_factory=list)
    locked_reports: set[str] = field(default_factory=set)   # periods that need Last.fm Pro


def _music(*parts: str) -> str:
    return "/music/" + "/".join(quote_plus(p) for p in parts)


def _display(dt: datetime, tz: ZoneInfo) -> str:
    d = dt.astimezone(tz)
    hour = d.hour % 12 or 12
    return f"{d:%A} {d.day} {d:%b %Y}, {hour}:{d:%M}{'am' if d.hour < 12 else 'pm'}"


class FakeSite:
    def __init__(self, *users: FakeUser, page_size: int = 5) -> None:
        self.users = {u.username.lower(): u for u in users}
        self.page_size = page_size
        self.requests: list[str] = []
        self.challenge_at: dict[int, str] = {}     # request number (1-based) -> kind
        self.broken_at: set[int] = set()            # request numbers that return garbage HTML
        self.empty_at: set[int] = set()             # request numbers served without rows (pagination kept)
        self.before: dict[int, Callable[[FakeSite], None]] = {}   # mutate the data before request n
        self.before_url: dict[str, Callable[[FakeSite], None]] = {}  # ... or before the first URL containing key
        self.timezone_footer = True
        self.hidden_rows: set[tuple[str, str]] = set()   # (artist, track) rows rendered without an artist link

    # ------------------------------------------------------------------ entry point

    def fetch(self, url: str) -> str:
        self.requests.append(url)
        n = len(self.requests)
        if n in self.before:
            self.before.pop(n)(self)
        for key in [k for k in self.before_url if k in url]:
            self.before_url.pop(key)(self)
        if n in self.challenge_at:
            raise AccessChallengeError(self.challenge_at.pop(n), "Human CAPTCHA served; stopping", url)
        if n in self.broken_at:
            self.broken_at.discard(n)
            return "<html><body>Something unexpected</body></html>"
        u = urlparse(url)
        parts = [unquote(p) for p in u.path.strip("/").split("/")]
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        user = self.users[parts[1].lower()]
        rest = parts[2:]
        page = int(q.get("page", 1))
        if not rest:
            return self.profile(user)
        if rest == ["library"]:
            return self.library(user, page, q.get("from"), q.get("to"))
        if rest == ["loved"]:
            return self.loved(user, page)
        if rest == ["tags"]:
            return self.tags_page(user)
        if rest[0] == "library" and len(rest) == 2:
            return self.chart(user, rest[1], page)
        if rest[0] == "listening-report":
            return self.report(user, rest[1])
        raise AssertionError(f"fake site: no route for {url}")

    # ------------------------------------------------------------------ helpers

    def _sorted(self, user: FakeUser) -> list[Play]:
        return sorted(user.plays, key=lambda p: p.at, reverse=True)

    def _wrap(self, user: FakeUser, path: str, body: str, title: str = "") -> str:
        return (f"<html><head><title>{h.escape(title)}</title>"
                f'<link rel="canonical" href="https://www.last.fm/user/{user.username}{path}"></head>'
                f'<body><div class="page-content"><div class="col-main">{body}</div></div>'
                + (f'<footer><p class="footer-timezone">Time zone: {user.tz}</p></footer>' if self.timezone_footer else "")
                + "</body></html>")

    def _pagination(self, page: int, pages: int) -> str:
        if pages <= 1:
            return ""
        items = "".join(
            f'<li class="pagination-page" {"aria-current=page" if i == page else ""}>'
            f'{"<span>" if i == page else f"<a href=?page={i}>"}{i}{"</span>" if i == page else "</a>"}</li>'
            for i in range(1, pages + 1))
        nxt = f'<li class="pagination-next"><a href="?page={page + 1}">Next</a></li>' if page < pages else ""
        prev = f'<li class="pagination-previous"><a href="?page={page - 1}">Prev</a></li>' if page > 1 else ""
        return f'<nav class="pagination"><ul>{prev}{items}{nxt}</ul></nav>'

    def _row(self, user: FakeUser, p: Play, *, epoch: bool = False, loved: bool = False) -> str:
        tz = ZoneInfo(user.tz)
        cover = ""
        if p.album:
            cover = (f'<a class="cover-art" href="{_music(p.album_artist or p.artist, p.album)}">'
                     f'<img alt="{h.escape(p.album)}" src="https://img.example/{quote_plus(p.album)}.jpg"></a>')
        ts_attr = f' data-timestamp="{int(p.at.timestamp())}"' if epoch else ""
        love = "loved" if loved else "unloved"
        return (f'<tr class="chartlist-row"{ts_attr}>'
                f'<td class="chartlist-image">{cover}</td>'
                f'<td class="chartlist-loved"><div data-toggle-button-current-state="{love}"></div></td>'
                + (f'<td class="chartlist-name"><span>{h.escape(p.track)}</span></td>'
                   if (p.artist, p.track) in self.hidden_rows else
                   f'<td class="chartlist-name"><a href="{_music(p.artist, "_", p.track)}" title="{h.escape(p.track)}">'
                   f'{h.escape(p.track)}</a></td>')
                + ("" if (p.artist, p.track) in self.hidden_rows else
                   f'<td class="chartlist-artist"><a href="{_music(p.artist)}" title="{h.escape(p.artist)}">'
                   f'{h.escape(p.artist)}</a></td>')
                + f'<td class="chartlist-timestamp"><span title="{_display(p.at, tz)}">ago</span></td></tr>')

    def _rows_page(self, items: list, page: int) -> tuple[list, int, int]:
        """Rows of ``page`` (an out-of-range page serves the last page, like most paginators)."""
        pages = max(1, -(-len(items) // self.page_size))
        page = min(page, pages)
        start = (page - 1) * self.page_size
        rows = items[start:start + self.page_size]
        if len(self.requests) in self.empty_at:
            rows = []
        return rows, pages, page

    # ------------------------------------------------------------------ pages

    def profile(self, user: FakeUser) -> str:
        plays = self._sorted(user)
        artists = len({p.artist.lower() for p in plays})
        recent = "".join(self._row(user, p, epoch=True) for p in plays[:10])
        body = (f'<header class="header--user"><h1 class="header-title"><a href="/user/{user.username}">'
                f'{user.username}</a></h1>'
                f'<div class="header-title-status-container"><span class="label user-status-None"></span></div>'
                f'<p class="header-title-secondary"><span class="header-title-display-name">{user.username}</span>'
                f'<span class="header-scrobble-since">• scrobbling since {user.since.day} {user.since:%b %Y}</span></p>'
                f'<ul class="header-metadata">'
                f'<li class="header-metadata-item"><h4 class="header-metadata-title">Scrobbles</h4>'
                f'<div class="header-metadata-display"><p><a>{len(plays):,}</a></p></div></li>'
                f'<li class="header-metadata-item"><h4 class="header-metadata-title">Artists</h4>'
                f'<div class="header-metadata-display"><p><a>{artists:,}</a></p></div></li></ul></header>'
                f'<section id="recent-tracks-section"><table class="chartlist">{recent}</table></section>')
        return self._wrap(user, "", body, f"{user.username}’s Music Profile")

    def library(self, user: FakeUser, page: int, raw_from: str | None, raw_to: str | None) -> str:
        tz = ZoneInfo(user.tz)
        plays = self._sorted(user)
        if raw_from or raw_to:
            lo = datetime.combine(date.fromisoformat(raw_from), datetime.min.time(), tz) if raw_from else None
            hi = (datetime.combine(date.fromisoformat(raw_to) + timedelta(days=1), datetime.min.time(), tz)
                  if raw_to else None)
            plays = [p for p in plays if (lo is None or p.at >= lo) and (hi is None or p.at < hi)]
        rows, pages, page = self._rows_page(plays, page)
        if not rows and pages == 1:
            body = f'<p class="no-data-message">{user.username} didn\'t scrobble anything during the selected date range.</p>'
        else:
            meta = ('<ul class="metadata-list"><li class="metadata-item"><h4 class="metadata-title">Scrobbles</h4>'
                    f'<p class="metadata-display">{len(plays):,}</p></li></ul>')
            body = meta + '<table class="chartlist">' + "".join(self._row(user, p) for p in rows) + "</table>"
            body += self._pagination(page, pages)
        return self._wrap(user, "/library", body, f"{user.username}’s Library")

    def loved(self, user: FakeUser, page: int) -> str:
        items = sorted(user.loved, key=lambda t: t[2], reverse=True)
        rows, pages, page = self._rows_page(items, page)
        if not rows and pages == 1:
            body = f'<h1 class="content-top-header">Loved Tracks</h1><p class="no-data-message">{user.username} hasn\'t loved any tracks yet.</p>'
        else:
            body = (f'<h1 class="content-top-header">Loved Tracks ({len(items)})</h1><table class="chartlist">'
                    + "".join(self._row(user, Play(a, t, at), loved=True) for a, t, at in rows)
                    + "</table>" + self._pagination(page, pages))
        return self._wrap(user, "/loved", body, f"{user.username}'s loved tracks")

    def chart(self, user: FakeUser, kind: str, page: int) -> str:
        if kind == "artists":
            counts = Counter(p.artist for p in user.plays)
            make = lambda name: (f'<td class="chartlist-name"><a href="{_music(name)}" title="{h.escape(name)}">'  # noqa: E731
                                 f'{h.escape(name)}</a></td>')
        elif kind == "albums":
            counts = Counter((p.album_artist or p.artist, p.album) for p in user.plays if p.album)
            make = lambda k: (f'<td class="chartlist-name"><a href="{_music(k[0], k[1])}" title="{h.escape(k[1])}">'  # noqa: E731
                              f'{h.escape(k[1])}</a></td><td class="chartlist-artist"><a href="{_music(k[0])}" '
                              f'title="{h.escape(k[0])}">{h.escape(k[0])}</a></td>')
        else:
            counts = Counter((p.artist, p.track) for p in user.plays)
            make = lambda k: (f'<td class="chartlist-name"><a href="{_music(k[0], "_", k[1])}" title="{h.escape(k[1])}">'  # noqa: E731
                              f'{h.escape(k[1])}</a></td><td class="chartlist-artist"><a href="{_music(k[0])}" '
                              f'title="{h.escape(k[0])}">{h.escape(k[0])}</a></td>')
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))
        rows, pages, page = self._rows_page(ranked, page)
        if not rows and pages == 1:
            body = f'<p class="no-data-message">{user.username} didn\'t scrobble anything during the selected date range.</p>'
        else:
            start = (page - 1) * self.page_size
            body = ('<ul><li class="metadata-item"><h4 class="metadata-title">'
                    f'{kind.title()} Scrobbled</h4><p class="metadata-display">{len(ranked)}</p></li></ul>'
                    '<table class="chartlist">' + "".join(
                        f'<tr class="chartlist-row"><td class="chartlist-index">{start + i + 1}</td>{make(k)}'
                        f'<td><span class="chartlist-count-bar-value">{n} scrobbles</span></td></tr>'
                        for i, (k, n) in enumerate(rows)) + "</table>" + self._pagination(page, pages))
        return self._wrap(user, f"/library/{kind}", body, f"{user.username}’s Library")

    def report(self, user: FakeUser, period: str) -> str:
        titles = {"week": "20 Nov 2026 - 26 Nov 2026", "month": "November 2026", "year": "2025"}
        if period in user.locked_reports:   # the markup Last.fm shows accounts without Pro
            body = ('<div class="listening-report-row__col listening-report-row--centered">'
                    '<div class="no-scrobbles-container"><h3 class="no-scrobbles-header">Report locked</h3>'
                    f'<p>With Last.fm Pro {user.username} could unlock their monthly and historic listening '
                    'reports.</p></div></div>')
            page = self._wrap(user, f"/listening-report/{period}", body)
            return page.replace("<body>", f'<body class="listening-report_{period}">', 1)
        body = (f'<div class="listening-report-row"><div class="report-box-container--overview">'
                f'<h2 class="report-headline-title">{titles[period]}</h2>'
                f'<div class="report-headline-total">{len(user.plays)}</div></div></div>')
        page = self._wrap(user, f"/listening-report/{period}", body)
        return page.replace("<body>", f'<body class="listening-report_{period}">', 1)

    def tags_page(self, user: FakeUser) -> str:
        head = f'<h1 class="content-top-header">Tags Added By {user.username}</h1>'
        if not user.tags:
            body = head + f"<p>{user.username} hasn't tagged anything yet.</p>"
        else:   # the real layout: a chartlist with the name and a "uses" count bar
            body = head + '<table class="chartlist">' + "".join(
                f'<tr class="chartlist-row"><td class="chartlist-index">{i}</td>'
                f'<td class="chartlist-name"><a href="/tag/{quote_plus(n)}" title="{h.escape(n)}">{h.escape(n)}</a></td>'
                f'<td class="chartlist-bar"><a href="/user/{user.username}/tags/{quote_plus(n)}">'
                f'<span class="chartlist-count-bar-slug" data-stat-value="{c}"></span>'
                f'<span class="chartlist-count-bar-value">{c} <span class="stat-name">uses</span></span></a></td></tr>'
                for i, (n, c) in enumerate(user.tags, 1)) + "</table>"
        return self._wrap(user, "/tags", body)


def make_user(username: str = "alice", n_plays: int = 23, start: datetime | None = None, **kwargs) -> FakeUser:
    """A user with plays spread over two calendar years, some repeats, and an album on a compilation."""
    # 23 plays 7h apart from Dec 28 noon (Chicago): 12 fall in 2025 and 11 in 2026 (local time).
    start = start or datetime(2025, 12, 28, 18, 0, tzinfo=timezone.utc)
    artists = ["Radiohead", "The Smiths", "Lykke Li", "Björk"]
    plays = []
    for i in range(n_plays):
        a = artists[i % len(artists)]
        album_artist = "Various Artists" if a == "Lykke Li" else None
        plays.append(Play(a, f"Song {i % 7}", start + timedelta(hours=7 * i),
                          album=f"{a} Album" if a != "Lykke Li" else "Indie Hits", album_artist=album_artist))
    return FakeUser(username, plays=plays, **kwargs)
