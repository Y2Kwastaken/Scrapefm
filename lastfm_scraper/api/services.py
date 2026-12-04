"""Query builders shared by the JSON endpoints, the exports and the desktop app (no FastAPI import here)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from datetime import datetime, timedelta, timezone, tzinfo

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session, aliased

from lastfm_scraper.daterange import DateRange, user_tz
from lastfm_scraper.db import (
    Album,
    Artist,
    ChartSnapshot,
    ListeningReport,
    LovedTrack,
    Scrobble,
    Tag,
    Track,
    User,
    UserTag,
)
from lastfm_scraper.ingest import name_key

AlbumArtist = aliased(Artist, name="album_artist")


def _like(q: str) -> str:
    return "%" + name_key(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# --------------------------------------------------------------------------- scrobbles

SCROBBLE_SORTS = {
    "played_at": Scrobble.played_at,
    "artist": Artist.name_key,
    "track": Track.name_key,
    "id": Scrobble.id,
}


def scrobbles_query(user: User, rng: DateRange, *, artist: str | None = None, album: str | None = None,
                    track: str | None = None, q: str | None = None) -> Select:
    stmt = (select(Scrobble).join(Track, Scrobble.track_id == Track.id).join(Artist, Track.artist_id == Artist.id)
            .where(Scrobble.user_id == user.id))
    stmt = rng.apply(stmt, Scrobble.played_at)
    if artist:
        stmt = stmt.where(Artist.name_key == name_key(artist))
    if track:
        stmt = stmt.where(Track.name_key == name_key(track))
    if album:
        stmt = stmt.join(Album, Scrobble.album_id == Album.id).where(Album.name_key == name_key(album))
    if q:
        pattern = _like(q)
        album_match = select(Album.id).where(Album.id == Scrobble.album_id, Album.name_key.like(pattern, escape="\\"))
        stmt = stmt.where(or_(Artist.name_key.like(pattern, escape="\\"), Track.name_key.like(pattern, escape="\\"),
                              album_match.exists()))
    return stmt


# --------------------------------------------------------------------------- aggregates

def _agg_columns():
    return (func.count(Scrobble.id).label("scrobbles"), func.min(Scrobble.played_at).label("first_played"),
            func.max(Scrobble.played_at).label("last_played"))


def artists_query(user: User, rng: DateRange, q: str | None = None, min_scrobbles: int = 1,
                  hidden: Collection[int] = (), hidden_tracks: Collection[int] = ()) -> tuple[Select, dict]:
    n, first, last = _agg_columns()
    stmt = (select(Artist.id, Artist.name, Artist.url, n, first, last)
            .select_from(Scrobble).join(Track, Scrobble.track_id == Track.id)
            .join(Artist, Track.artist_id == Artist.id)
            .where(Scrobble.user_id == user.id).group_by(Artist.id, Artist.name, Artist.url))
    stmt = rng.apply(stmt, Scrobble.played_at)
    if hidden:
        stmt = stmt.where(Artist.id.not_in(hidden))
    if hidden_tracks:
        stmt = stmt.where(Scrobble.track_id.not_in(hidden_tracks))
    if q:
        stmt = stmt.where(Artist.name_key.like(_like(q), escape="\\"))
    if min_scrobbles > 1:
        stmt = stmt.having(n >= min_scrobbles)
    sorts = {"scrobbles": n, "name": Artist.name_key, "first_played": first, "last_played": last}
    return stmt, sorts


def albums_query(user: User, rng: DateRange, q: str | None = None, artist: str | None = None,
                 min_scrobbles: int = 1) -> tuple[Select, dict]:
    n, first, last = _agg_columns()
    stmt = (select(Album.id, Album.name, Album.url, AlbumArtist.name.label("artist"), n, first, last)
            .select_from(Scrobble).join(Album, Scrobble.album_id == Album.id)
            .join(AlbumArtist, Album.artist_id == AlbumArtist.id)
            .where(Scrobble.user_id == user.id).group_by(Album.id, Album.name, Album.url, AlbumArtist.name))
    stmt = rng.apply(stmt, Scrobble.played_at)
    if q:
        stmt = stmt.where(Album.name_key.like(_like(q), escape="\\"))
    if artist:
        stmt = stmt.where(AlbumArtist.name_key == name_key(artist))
    if min_scrobbles > 1:
        stmt = stmt.having(n >= min_scrobbles)
    sorts = {"scrobbles": n, "name": Album.name_key, "artist": AlbumArtist.name_key,
             "first_played": first, "last_played": last}
    return stmt, sorts


def tracks_query(user: User, rng: DateRange, q: str | None = None, artist: str | None = None,
                 min_scrobbles: int = 1, hidden: Collection[int] = (),
                 hidden_tracks: Collection[int] = ()) -> tuple[Select, dict]:
    n, first, last = _agg_columns()
    stmt = (select(Track.id, Track.name, Track.url, Artist.name.label("artist"), n, first, last)
            .select_from(Scrobble).join(Track, Scrobble.track_id == Track.id)
            .join(Artist, Track.artist_id == Artist.id)
            .where(Scrobble.user_id == user.id).group_by(Track.id, Track.name, Track.url, Artist.name))
    stmt = rng.apply(stmt, Scrobble.played_at)
    if hidden:
        stmt = stmt.where(Track.artist_id.not_in(hidden))
    if hidden_tracks:
        stmt = stmt.where(Scrobble.track_id.not_in(hidden_tracks))
    if q:
        stmt = stmt.where(Track.name_key.like(_like(q), escape="\\"))
    if artist:
        stmt = stmt.where(Artist.name_key == name_key(artist))
    if min_scrobbles > 1:
        stmt = stmt.having(n >= min_scrobbles)
    sorts = {"scrobbles": n, "name": Track.name_key, "artist": Artist.name_key,
             "first_played": first, "last_played": last}
    return stmt, sorts


def aggregate_row(row) -> dict:
    m = row._mapping
    return {"id": m["id"], "name": m["name"], "url": m["url"], "artist": m.get("artist"),
            "scrobbles": m["scrobbles"], "first_played": _aware(m["first_played"]),
            "last_played": _aware(m["last_played"])}


def _aware(dt: datetime | str | None) -> datetime | None:
    """Aggregates over a UTCDateTime column may come back naive (or as text on SQLite)."""
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


# --------------------------------------------------------------------------- other datasets

def loved_query(user: User, rng: DateRange, include_removed: bool = False, artist: str | None = None,
                q: str | None = None) -> Select:
    stmt = (select(LovedTrack).join(Track, LovedTrack.track_id == Track.id)
            .join(Artist, Track.artist_id == Artist.id).where(LovedTrack.user_id == user.id))
    stmt = rng.apply(stmt, LovedTrack.loved_at)
    if not include_removed:
        stmt = stmt.where(LovedTrack.removed_at.is_(None))
    if artist:
        stmt = stmt.where(Artist.name_key == name_key(artist))
    if q:
        pattern = _like(q)
        stmt = stmt.where(or_(Artist.name_key.like(pattern, escape="\\"), Track.name_key.like(pattern, escape="\\")))
    return stmt


LOVED_SORTS = {"loved_at": LovedTrack.loved_at, "artist": Artist.name_key, "track": Track.name_key}


def charts_query(user: User, rng: DateRange, kind: str | None = None, period: str | None = None) -> Select:
    stmt = select(ChartSnapshot).where(ChartSnapshot.user_id == user.id)
    stmt = rng.apply(stmt, ChartSnapshot.captured_at)
    if kind:
        stmt = stmt.where(ChartSnapshot.kind == kind)
    if period:
        stmt = stmt.where(ChartSnapshot.period == period.upper())
    return stmt


def reports_query(user: User, rng: DateRange, period: str | None = None) -> Select:
    stmt = select(ListeningReport).where(ListeningReport.user_id == user.id)
    stmt = rng.apply(stmt, ListeningReport.start)
    if period:
        stmt = stmt.where(ListeningReport.period == period)
    return stmt


def tags_query(user: User, include_removed: bool = False) -> Select:
    stmt = (select(UserTag).join(Tag, UserTag.tag_id == Tag.id).where(UserTag.user_id == user.id)
            .order_by(UserTag.count.desc().nulls_last(), Tag.name_key))
    if not include_removed:
        stmt = stmt.where(UserTag.removed_at.is_(None))
    return stmt


def tag_row(t: UserTag) -> dict:
    return {"name": t.tag.name, "url": t.tag.url, "count": t.count, "first_seen_at": t.first_seen_at,
            "last_seen_at": t.last_seen_at, "removed_at": t.removed_at}


# --------------------------------------------------------------------------- stats

def summary(session: Session, user: User, rng: DateRange, hidden: Collection[int] = (),
            hidden_tracks: Collection[int] = ()) -> dict:
    """Counts for the range; ``hidden`` artist ids and ``hidden_tracks`` track ids are left out (the
    desktop app's choice; the API never passes any)."""
    base = select(Scrobble).where(Scrobble.user_id == user.id)
    if hidden:
        base = base.where(Scrobble.track_id.not_in(select(Track.id).where(Track.artist_id.in_(hidden))))
    if hidden_tracks:
        base = base.where(Scrobble.track_id.not_in(hidden_tracks))
    base = rng.apply(base, Scrobble.played_at).subquery()
    row = session.execute(select(
        func.count(base.c.id), func.min(base.c.played_at), func.max(base.c.played_at),
        func.count(func.distinct(base.c.track_id)), func.count(func.distinct(base.c.album_id)),
    )).one()
    artists = session.scalar(select(func.count(func.distinct(Track.artist_id)))
                             .select_from(base).join(Track, Track.id == base.c.track_id)) or 0
    n, first, last, tracks, albums = row
    first, last = _aware(first), _aware(last)
    start = rng.start or first
    end = rng.end or (last + timedelta(minutes=1) if last else None)
    days = max(1, (end - start).days) if start and end else None
    return {"scrobbles": n, "artists": artists, "albums": albums, "tracks": tracks, "first_played": first,
            "last_played": last, "days": days, "daily_average": round(n / days, 2) if days else None}


def _bucket(dt: datetime, bucket: str) -> tuple[str, datetime]:
    if bucket == "day":
        start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return start.strftime("%Y-%m-%d"), start
    if bucket == "week":
        start = (dt - timedelta(days=dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        iso = start.isocalendar()
        return f"{iso.year}-W{iso.week:02d}", start
    if bucket == "month":
        start = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start.strftime("%Y-%m"), start
    start = dt.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.strftime("%Y"), start


def timeline(session: Session, user: User, rng: DateRange, bucket: str, tz: tzinfo | None = None) -> dict:
    """Scrobbles per day/week/month/year, bucketed in ``tz`` (default: the user's own timezone)."""
    tz = tz or user_tz(user.timezone)
    counts: Counter[str] = Counter()
    starts: dict[str, datetime] = {}
    stmt = rng.apply(select(Scrobble.played_at).where(Scrobble.user_id == user.id), Scrobble.played_at)
    for (played,) in session.execute(stmt.execution_options(yield_per=5000)):
        label, start = _bucket(played.astimezone(tz), bucket)
        counts[label] += 1
        starts.setdefault(label, start)
    points = [{"period": k, "start": starts[k], "scrobbles": counts[k]} for k in sorted(counts)]
    return {"bucket": bucket, "timezone": getattr(tz, "key", "UTC"), "points": points}


def hours(session: Session, user: User, rng: DateRange, tz: tzinfo | None = None) -> list[dict]:
    """Scrobbles per hour of the day in ``tz`` (default: the user's own timezone)."""
    tz = tz or user_tz(user.timezone)
    counts = [0] * 24
    stmt = rng.apply(select(Scrobble.played_at).where(Scrobble.user_id == user.id), Scrobble.played_at)
    for (played,) in session.execute(stmt.execution_options(yield_per=5000)):
        counts[played.astimezone(tz).hour] += 1
    return [{"hour": h, "scrobbles": c} for h, c in enumerate(counts)]
