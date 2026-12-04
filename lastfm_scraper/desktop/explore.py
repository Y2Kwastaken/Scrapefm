"""Search, the artist page and the year comparison (Qt-free), in local time.

Text comes ready to show (rows ``{"primary", "secondary", "value"}`` like ``stories``), with the
numbers behind it for tests. The artist page shows an artist even if it is hidden from the screens'
stats (it was opened on purpose); search and the comparison leave hidden artists and tracks out.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone, tzinfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from lastfm_scraper.api import services
from lastfm_scraper.daterange import DateRange
from lastfm_scraper.db import Album, Artist, Scrobble, Track, User
from lastfm_scraper.desktop import overview, plays
from lastfm_scraper.desktop.plays import DAY_S
from lastfm_scraper.ingest import name_key

SEARCH_ROWS = 6
PAGE_TRACKS = 10
PAGE_ALBUMS = 6
COMPARE_TOP = 5
NIGHT_HOURS = frozenset({20, 21, 22, 23, 0, 1, 2, 3})
ALL = DateRange(None, None)

AlbumArtist = aliased(Artist)


def _user(session: Session, username: str) -> User | None:
    return session.scalar(select(User).where(User.username_key == username.lower()))


def _plays_text(n: int) -> str:
    return f"{n:,} {'play' if n == 1 else 'plays'}"


# --------------------------------------------------------------------------- search

def search(session: Session, username: str, text: str, hidden=(), hidden_tracks=()) -> dict:
    """Artists, tracks and albums whose name contains ``text`` (ignoring case), most played first."""
    out = {"text": text, "artists": [], "tracks": [], "albums": []}
    user = _user(session, username)
    if user is None or not text.strip():
        return out
    h = plays.hidden_ids(session, hidden, hidden_tracks)
    q = text.strip()

    def top(query_and_sorts):
        stmt, sorts = query_and_sorts
        return session.execute(stmt.order_by(sorts["scrobbles"].desc(), sorts["name"].asc()).limit(SEARCH_ROWS)).all()

    for r in top(services.artists_query(user, ALL, q=q, hidden=h.artists, hidden_tracks=h.tracks)):
        out["artists"].append({"primary": r.name, "secondary": "artist", "value": _plays_text(r.scrobbles),
                               "artist": r.name, "plays": r.scrobbles})
    for r in top(services.tracks_query(user, ALL, q=q, hidden=h.artists, hidden_tracks=h.tracks)):
        out["tracks"].append({"primary": r.name, "secondary": r.artist or "", "value": _plays_text(r.scrobbles),
                              "artist": r.artist or "", "track": r.name, "plays": r.scrobbles})
    stmt, sorts = services.albums_query(user, ALL, q=q)
    if h.artists:
        stmt = stmt.where(Album.artist_id.not_in(h.artists))
    if h.tracks:
        stmt = stmt.where(Scrobble.track_id.not_in(h.tracks))
    for r in session.execute(stmt.order_by(sorts["scrobbles"].desc(), sorts["name"].asc()).limit(SEARCH_ROWS)):
        out["albums"].append({"primary": r.name, "secondary": r.artist or "", "value": _plays_text(r.scrobbles),
                              "artist": r.artist or "", "plays": r.scrobbles})
    return out


# --------------------------------------------------------------------------- the artist page

def artist_page(session: Session, username: str, name: str, *, tz: tzinfo, now: datetime | None = None) -> dict | None:
    """Everything about one artist in a profile's stored plays, or None if they were never played."""
    user = _user(session, username)
    if user is None:
        return None
    artist = session.execute(select(Artist.id, Artist.name).where(Artist.name_key == name_key(name))).first()
    if artist is None:
        return None
    now = now or datetime.now(timezone.utc)
    rows = session.execute(
        select(plays.epoch_seconds(Scrobble.played_at), Scrobble.track_id, Scrobble.album_id)
        .join(Track, Scrobble.track_id == Track.id)
        .where(Scrobble.user_id == user.id, Track.artist_id == artist.id)
        .order_by(Scrobble.played_at, Scrobble.id)).all()
    if not rows:
        return None
    to_local = plays.LocalTime(tz)
    days = Counter()
    tracks, albums, years = Counter(), Counter(), Counter()
    night = 0
    for ts, track, album in rows:
        local = to_local(ts)
        d = local // DAY_S
        days[d] += 1
        tracks[track] += 1
        if album:
            albums[album] += 1
        years[plays.day_date(d).year] += 1
        night += (local % DAY_S) // 3600 in NIGHT_HOURS
    n = len(rows)
    first, last = rows[0][0], rows[-1][0]

    # Rank among all the profile's artists (by plays), and the share of all plays.
    per_artist = (select(Track.artist_id, func.count(Scrobble.id).label("n")).join(Track, Scrobble.track_id == Track.id)
                  .where(Scrobble.user_id == user.id).group_by(Track.artist_id).subquery())
    rank = (session.scalar(select(func.count()).select_from(per_artist).where(per_artist.c.n > n)) or 0) + 1
    artists_total = session.scalar(select(func.count()).select_from(per_artist)) or 0
    total = session.scalar(select(func.count()).select_from(Scrobble).where(Scrobble.user_id == user.id)) or 0

    best_day, best_n = min(days.items(), key=lambda kv: (-kv[1], -kv[0]))
    best_year, best_year_n = min(years.items(), key=lambda kv: (-kv[1], kv[0]))
    day_points = sorted((plays.midnight(d, tz), c) for d, c in days.items())
    lo = datetime.fromtimestamp(first, tz)
    hi = max(datetime.fromtimestamp(last, tz), now.astimezone(tz))
    span_days = (hi - lo).days
    bucket = "month" if span_days > 120 else "week" if span_days > 30 else "day"
    timeline = overview._timeline(day_points, bucket, lo, hi, now)

    track_names = {r.id: r.name for r in session.execute(select(Track.id, Track.name).where(Track.id.in_(
        [t for t, _ in tracks.most_common(PAGE_TRACKS)])))}
    top_tracks = [{"primary": track_names.get(t, ""), "secondary": f"{round(100 * c / n)} % of their plays",
                   "value": _plays_text(c), "artist": artist.name, "track": track_names.get(t, ""), "plays": c}
                  for t, c in sorted(tracks.items(), key=lambda kv: (-kv[1], track_names.get(kv[0], "")))[:PAGE_TRACKS]]
    top_album_ids = [a for a, _ in sorted(albums.items(), key=lambda kv: (-kv[1], kv[0]))[:PAGE_ALBUMS]]
    album_rows = {r.id: r for r in session.execute(
        select(Album.id, Album.name, AlbumArtist.name.label("artist")).join(AlbumArtist, Album.artist_id == AlbumArtist.id)
        .where(Album.id.in_(top_album_ids)))}
    top_albums = [{"primary": album_rows[a].name, "secondary": album_rows[a].artist or "",
                   "value": _plays_text(albums[a]), "artist": artist.name, "plays": albums[a]}
                  for a in top_album_ids if a in album_rows]
    return {
        "name": artist.name, "plays": n, "rank": rank, "artists": artists_total,
        "share": 100.0 * n / total if total else 0.0,
        "first": first * 1000.0, "last": last * 1000.0,
        "activeDays": len(days), "tracks": len(tracks),
        "bestDay": plays.midnight(best_day, tz).timestamp() * 1000, "bestDayPlays": best_n,
        "bestYear": best_year, "bestYearPlays": best_year_n,
        "nightPct": round(100 * night / n),
        "bucket": bucket, "timeline": timeline,
        "topTracks": top_tracks, "topAlbums": top_albums,
        "candidates": overview._artist_images(session, user, ALL, artist.id),
    }


# --------------------------------------------------------------------------- comparing two years

def compare_years(session: Session, username: str, year_a: int, year_b: int, *, tz: tzinfo,
                  hidden=(), hidden_tracks=()) -> dict | None:
    """Two calendar years side by side (local time), and the artists that rose and fell between them."""
    user = _user(session, username)
    if user is None:
        return None
    h = plays.hidden_ids(session, hidden, hidden_tracks)
    loaded = {y: plays.load(session, user, overview.date_range(f"y{y}", tz), tz, h) for y in (year_a, year_b)}
    counts = {y: Counter(lp.artist) for y, lp in loaded.items()}
    ca, cb = counts[year_a], counts[year_b]
    change = {a: cb.get(a, 0) - ca.get(a, 0) for a in set(ca) | set(cb)}
    risers = sorted((a for a in change if change[a] > 0), key=lambda a: (-change[a], a))[:COMPARE_TOP]
    fallers = sorted((a for a in change if change[a] < 0), key=lambda a: (change[a], a))[:COMPARE_TOP]
    tops = {y: [a for a, _ in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[:COMPARE_TOP]] for y, c in counts.items()}
    wanted = set(risers) | set(fallers) | {a for t in tops.values() for a in t}
    names = dict(session.execute(select(Artist.id, Artist.name).where(Artist.id.in_(wanted))).all()) if wanted else {}

    def side(y: int) -> dict:
        lp = loaded[y]
        n = len(lp)
        days = lp.days
        hours = [(t % DAY_S) // 3600 for t in lp.local]
        active = len(set(days))
        return {
            "year": y, "plays": n, "artists": len(counts[y]), "tracks": len(set(lp.track)),
            "activeDays": active, "perDay": round(n / active, 1) if active else 0.0,
            "nightPct": round(100 * sum(h in NIGHT_HOURS for h in hours) / n) if n else 0,
            "top": [{"primary": names.get(a, ""), "secondary": f"{round(100 * counts[y][a] / n)} % of the year",
                     "value": _plays_text(counts[y][a]), "artist": names.get(a, ""), "plays": counts[y][a]}
                    for a in tops[y]],
        }

    def moved(a: int) -> dict:
        before, after = ca.get(a, 0), cb.get(a, 0)
        return {"primary": names.get(a, ""), "secondary": f"{before:,} → {after:,}",
                "value": f"{change[a]:+,}", "artist": names.get(a, ""), "change": change[a]}

    return {"a": side(year_a), "b": side(year_b), "risers": [moved(a) for a in risers],
            "fallers": [moved(a) for a in fallers]}
