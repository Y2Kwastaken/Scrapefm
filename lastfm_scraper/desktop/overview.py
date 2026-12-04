"""Qt-free data for the desktop app's Overview screen (tiles, hero, top 5s, timeline, clock).

Reuses the API's query builders (:mod:`lastfm_scraper.api.services`, no FastAPI import). Dates
are bucketed in the machine's local timezone: the app shows the listener's day as this desktop
sees it. :func:`overview` returns plain data; the backend thread sends it to QML.

Images are the stored ``artists.image_url`` / ``albums.image_url`` (see :mod:`images`): each row
carries its candidate URLs in fallback order (artist photo, then that artist's most-played album
cover; a track's most-played album cover; each at 300x300, then at its stored size); QML falls
back to a monogram when none loads.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Collection
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from lastfm_scraper.api import services
from lastfm_scraper.daterange import DateRange
from lastfm_scraper.db import Album, Artist, Scrobble, Track, User
from lastfm_scraper.desktop import images, plays

RANGES = ("all", "12m", "30d", "7d")           # All stored | Last 12 months | Last 30 days | Last 7 days
# ... and one calendar year: "y2023" (local Jan 1 to the next Jan 1).
FIRST_YEAR = 2002                               # Last.fm (Audioscrobbler) started scrobbling in 2002
RANGE_DAYS = {"12m": 365, "30d": 30, "7d": 7}
BUCKETS = ("day", "week", "month", "year")
TOP_N = 5
ALBUM_CANDIDATES = 10       # most-played albums looked at for a cover (some have none or the blank one)


def local_tz() -> tzinfo:
    """This machine's timezone with its DST rules: ``$TZ`` if it names a zone, else /etc/localtime,
    else the current fixed offset."""
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return ZoneInfo(name)
        except (ValueError, OSError, KeyError):     # ZoneInfoNotFoundError is a KeyError
            pass
    try:
        with open("/etc/localtime", "rb") as f:
            return ZoneInfo.from_file(f, key="localtime")
    except (OSError, ValueError):
        return datetime.now().astimezone().tzinfo or timezone.utc


def year_of(range_key: str) -> int | None:
    """The year of a ``y<YYYY>`` range key, else None."""
    if len(range_key) == 5 and range_key[0] == "y" and range_key[1:].isdigit():
        year = int(range_key[1:])
        if FIRST_YEAR <= year <= 9998:
            return year
    return None


def valid_range(range_key: str) -> bool:
    return range_key in RANGES or year_of(range_key) is not None


def date_range(range_key: str, tz: tzinfo, now: datetime | None = None) -> DateRange:
    """``all``: no bounds. ``7d``/``30d``/``12m``: the last 7/30/365 calendar days in ``tz``, today
    included (from local midnight N-1 days ago up to the next local midnight). ``y2023``: that
    calendar year in ``tz``."""
    if not valid_range(range_key):
        raise ValueError(f"range must be one of {RANGES} or y<year>")
    if range_key == "all":
        return DateRange(None, None)
    year = year_of(range_key)
    if year is not None:
        return DateRange(_midnight(date(year, 1, 1), tz), _midnight(date(year + 1, 1, 1), tz))
    today = (now or datetime.now(timezone.utc)).astimezone(tz).date()
    start = today - timedelta(days=RANGE_DAYS[range_key] - 1)
    end = today + timedelta(days=1)
    return DateRange(_midnight(start, tz), _midnight(end, tz))


def default_bucket(span: timedelta) -> str:
    """The timeline's bucket for a span: up to ~3 months by day, up to 2 years by week, else by month."""
    if span <= timedelta(days=92):
        return "day"
    if span <= timedelta(days=731):
        return "week"
    return "month"


def overview(session: Session, username: str, range_key: str, bucket: str = "", *, tz: tzinfo,
             now: datetime | None = None, plays_cache: plays.PlaysCache | None = None,
             hidden: Collection[str] = (), hidden_tracks: Collection[tuple[str, str]] = ()) -> dict | None:
    """Everything the Overview screen shows for one profile and range, or None for an unknown profile.
    Artists named in ``hidden`` and (artist, track) pairs in ``hidden_tracks`` (the user's "hidden
    from stats" lists) are left out of everything but the stored count.

    ``bucket`` "" picks :func:`default_bucket` for the range's span; :func:`rebucket` switches it
    later without a query (the plays are counted per local day once, then rolled up). Image
    candidates are usable Last.fm CDN URLs only (see :func:`images.variants`). ``plays_cache``
    shares the range's plays (local times) with the Insights screen."""
    if bucket not in ("", *BUCKETS):
        raise ValueError(f"bucket must be one of {BUCKETS}")
    user = session.scalar(select(User).where(User.username_key == username.lower()))
    if user is None:
        return None
    rng = date_range(range_key, tz, now)
    hidden_ids = plays.hidden_ids(session, hidden, hidden_tracks)
    summary = services.summary(session, user, rng, hidden_ids.artists, hidden_ids.tracks)
    stored = session.scalar(select(func.count()).select_from(Scrobble).where(Scrobble.user_id == user.id)) or 0

    artists = _top(session, services.artists_query(user, rng, hidden=hidden_ids.artists,
                                                   hidden_tracks=hidden_ids.tracks), TOP_N)
    tracks = _top(session, services.tracks_query(user, rng, hidden=hidden_ids.artists,
                                                 hidden_tracks=hidden_ids.tracks), TOP_N)
    top_plays = artists[0]["scrobbles"] if artists else 0
    artist_rows = [{"rank": i, "name": a["name"], "plays": a["scrobbles"],
                    "fraction": a["scrobbles"] / top_plays if top_plays else 0.0,
                    "candidates": _artist_images(session, user, rng, a["id"])}
                   for i, a in enumerate(artists, 1)]
    track_rows = [{"rank": i, "name": t["name"], "artist": t["artist"] or "", "plays": t["scrobbles"],
                   "candidates": _track_images(session, user, rng, t["id"])}
                  for i, t in enumerate(tracks, 1)]

    hero = None
    if artists:
        top = artists[0]
        best = _top(session, services.tracks_query(user, rng, artist=top["name"], hidden_tracks=hidden_ids.tracks), 1)
        hero = {"name": top["name"], "plays": top["scrobbles"],
                "share": 100.0 * top["scrobbles"] / summary["scrobbles"] if summary["scrobbles"] else 0.0,
                "track": best[0]["name"] if best else "", "trackPlays": best[0]["scrobbles"] if best else 0,
                "candidates": artist_rows[0]["candidates"]}

    lo, hi = _span(rng, summary, tz)
    local = plays.plays_for(session, user, rng, tz, stored, plays_cache, hidden_ids)
    days = local.local_days()           # same buckets as services.timeline(..., "day", tz)
    hours = local.hours()               # same as services.hours(..., tz)

    data = {
        "profile": user.username, "range": range_key, "bucket": "",
        "stored": stored, "total": user.total_scrobbles,
        "tiles": {"scrobbles": summary["scrobbles"], "artists": summary["artists"], "albums": summary["albums"],
                  "tracks": summary["tracks"], "dailyAverage": summary["daily_average"],
                  "coverage": 100.0 * stored / user.total_scrobbles if user.total_scrobbles else None},
        "hero": hero, "artists": artist_rows, "tracks": track_rows,
        "timeline": [], "hours": hours,
        "days": days, "span": (lo, hi),        # for rebucket()
        "now": now or datetime.now(timezone.utc),
        "milestones": milestones(session, local) if range_key == "all" else None,
        "onThisDay": on_this_day(session, user, tz, now or datetime.now(timezone.utc), hidden_ids)
        if range_key == "all" else [],
    }
    return rebucket(data, bucket)


def on_this_day(session: Session, user: User, tz: tzinfo, now: datetime,
                hidden: plays.Hidden = plays.NOTHING_HIDDEN) -> list[dict]:
    """Today's local date in each earlier year with plays, newest first: the day's plays and its most
    played track (ties: the earliest played). 29 February only in leap years."""
    today = now.astimezone(tz).date()
    first = session.scalar(select(func.min(Scrobble.played_at)).where(Scrobble.user_id == user.id))
    if first is None:
        return []
    first_year = services._aware(first).astimezone(tz).year
    bounds = []
    for year in range(today.year - 1, first_year - 1, -1):
        try:
            day = today.replace(year=year)
        except ValueError:                  # 29 February
            continue
        start = _midnight(day, tz)
        bounds.append((year, start, _midnight(day + timedelta(days=1), tz)))
    if not bounds:
        return []
    window = or_(*[and_(Scrobble.played_at >= a, Scrobble.played_at < b) for _, a, b in bounds])
    stmt = (select(Scrobble.played_at, Scrobble.track_id).join(Track, Scrobble.track_id == Track.id)
            .where(Scrobble.user_id == user.id, window).order_by(Scrobble.played_at, Scrobble.id))
    if hidden.artists:
        stmt = stmt.where(Track.artist_id.not_in(hidden.artists))
    if hidden.tracks:
        stmt = stmt.where(Scrobble.track_id.not_in(hidden.tracks))
    per_year: dict[int, Counter] = {}
    for played_at, track in session.execute(stmt):
        year = services._aware(played_at).astimezone(tz).year
        per_year.setdefault(year, Counter())[track] += 1        # Counter keeps first-seen order on ties
    if not per_year:
        return []
    top = {y: c.most_common(1)[0][0] for y, c in per_year.items()}
    names = {r.id: r for r in session.execute(
        select(Track.id, Track.name, Artist.name.label("artist")).join(Artist, Track.artist_id == Artist.id)
        .where(Track.id.in_(set(top.values()))))}
    rows = []
    for year in sorted(per_year, reverse=True):
        n, t, ago = sum(per_year[year].values()), names[top[year]], today.year - year
        rows.append({"primary": f"{year} · {ago} {'year' if ago == 1 else 'years'} ago",
                     "secondary": f"most played: {t.name} – {t.artist}",
                     "value": f"{n:,} {'play' if n == 1 else 'plays'}",
                     "year": year, "plays": n, "track": t.name, "artist": t.artist})
    return rows


def milestones(session: Session, local: plays.LocalPlays) -> dict | None:
    """All-time highlights from the stored plays (local time): the first play, the busiest year and
    day, the longest run of consecutive days with plays, and the artist played in the most
    calendar years (ties: more plays, then the lower id). None without plays."""
    if not len(local):
        return None
    day_counts = local.day_counts()
    year_of_day = {d: plays.day_date(d).year for d in day_counts}
    years: Counter = Counter()
    for d, n in day_counts.items():
        years[year_of_day[d]] += n
    busiest_year = max(years, key=lambda y: (years[y], -y))
    busiest_day = max(day_counts, key=lambda d: (day_counts[d], -d))
    streak = best = 1
    best_end = prev = None
    for d in sorted(day_counts):
        streak = streak + 1 if prev is not None and d == prev + 1 else 1
        if best_end is None or streak > best:
            best, best_end = streak, d
        prev = d
    artist_years: dict[int, set[int]] = {}
    artist_plays: Counter = Counter(local.artist)
    for artist, d in zip(local.artist, local.days):
        artist_years.setdefault(artist, set()).add(year_of_day[d])
    loyal = max(artist_years, key=lambda a: (len(artist_years[a]), artist_plays[a], -a))
    name = session.scalar(select(Artist.name).where(Artist.id == loyal)) or ""
    tz = local.tz
    return {"first": datetime.fromtimestamp(local.ts[0], tz), "busiestYear": busiest_year,
            "busiestYearPlays": years[busiest_year], "busiestDay": plays.midnight(busiest_day, tz),
            "busiestDayPlays": day_counts[busiest_day], "streakDays": best,
            "streakEnd": plays.midnight(best_end, tz), "loyalArtist": name,
            "loyalArtistYears": len(artist_years[loyal]), "years": len(years)}


def rebucket(data: dict, bucket: str = "") -> dict:
    """``data`` with its timeline in ``bucket`` ("": by the span, see :func:`default_bucket`)."""
    if bucket not in ("", *BUCKETS):
        raise ValueError(f"bucket must be one of {BUCKETS}")
    lo, hi = data["span"]
    chosen = bucket or (default_bucket(hi - lo) if lo is not None else "day")
    return dict(data, bucket=chosen, timeline=_timeline(data["days"], chosen, lo, hi, data.get("now")))


# --------------------------------------------------------------------------- helpers

def _midnight(day, tz: tzinfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(timezone.utc)


def _top(session: Session, query_and_sorts, n: int) -> list[dict]:
    stmt, sorts = query_and_sorts
    rows = session.execute(stmt.order_by(sorts["scrobbles"].desc(), sorts["name"].asc()).limit(n))
    return [services.aggregate_row(r) for r in rows]


def _first_usable(urls) -> list[str]:
    """The candidates of the first usable URL (see :func:`images.variants`), or []."""
    for url in urls:
        if found := images.variants(url):
            return found
    return []


def _album_cover(session: Session, user: User, rng: DateRange, condition) -> list[str]:
    """The cover of the most-played album (with a usable image) among the user's scrobbles matching ``condition``."""
    n = func.count(Scrobble.id)
    stmt = (select(Album.image_url, n).select_from(Scrobble).join(Album, Scrobble.album_id == Album.id)
            .where(Scrobble.user_id == user.id, condition, Album.image_url.is_not(None))
            .group_by(Album.id, Album.image_url).order_by(n.desc(), Album.id).limit(ALBUM_CANDIDATES))
    return _first_usable(url for url, _ in session.execute(rng.apply(stmt, Scrobble.played_at)))


def _artist_images(session: Session, user: User, rng: DateRange, artist_id: int) -> list[str]:
    """Artist photo, then the artist's most-played album cover (by the scrobbled track's artist)."""
    photo = _first_usable([session.scalar(select(Artist.image_url).where(Artist.id == artist_id))])
    tracks = select(Track.id).where(Track.artist_id == artist_id)
    cover = _album_cover(session, user, rng, Scrobble.track_id.in_(tracks))
    return list(dict.fromkeys(photo + cover))


def _track_images(session: Session, user: User, rng: DateRange, track_id: int) -> list[str]:
    return _album_cover(session, user, rng, Scrobble.track_id == track_id)


def _span(rng: DateRange, summary: dict, tz: tzinfo) -> tuple[datetime | None, datetime | None]:
    """The timeline's first and last instant: the range's days, or the stored plays for "all"."""
    if rng.start is not None:
        return rng.start.astimezone(tz), (rng.end - timedelta(microseconds=1)).astimezone(tz)
    if summary["first_played"] is None:
        return None, None
    return summary["first_played"].astimezone(tz), summary["last_played"].astimezone(tz)


def bucket_start(dt: datetime, bucket: str) -> datetime:
    """The start of ``dt``'s bucket, in ``dt``'s timezone (weeks start on Monday, like the API's)."""
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if bucket == "day":
        return day
    if bucket == "week":
        return day - timedelta(days=day.weekday())
    if bucket == "month":
        return day.replace(day=1)
    return day.replace(month=1, day=1)


def next_bucket(start: datetime, bucket: str) -> datetime:
    if bucket == "day":
        return start + timedelta(days=1)            # wall-clock arithmetic: stays at local midnight over DST
    if bucket == "week":
        return start + timedelta(days=7)
    if bucket == "month":
        return start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    return start.replace(year=start.year + 1)


def _timeline(days: list[tuple[datetime, int]], bucket: str, lo: datetime | None,
              hi: datetime | None, now: datetime | None = None) -> list[dict]:
    """Every bucket from ``lo`` to ``hi`` (empty ones as 0), rolled up from per-day counts (local
    midnights): ``{"t": epoch ms of the bucket's start, "count", "partial"}``; ``partial``: the
    bucket hasn't ended at ``now`` (its count is "so far")."""
    if lo is None:
        return []
    counts: dict[float, int] = {}
    for start, n in days:
        key = bucket_start(start, bucket).timestamp()
        counts[key] = counts.get(key, 0) + n
    out = []
    cur, last = bucket_start(lo, bucket), bucket_start(hi, bucket)
    while cur <= last:
        ts = cur.timestamp()
        out.append({"t": ts * 1000, "count": counts.get(ts, 0),
                    "partial": now is not None and next_bucket(cur, bucket) > now})
        cur = next_bucket(cur, bucket)
    return out
