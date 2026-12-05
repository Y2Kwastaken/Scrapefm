"""Qt-free: a profile's plays in a date range, read once with their local times.

The Overview (timeline, listening clock) and the Insights screen (sessions, punch card, calendar,
streams, discovery, on repeat) all need every play in the range bucketed in the machine's timezone.
:func:`load` reads them in one query, ordered by time, as compact integer arrays, and converts
each instant to local wall-clock seconds with a memoized UTC offset (one ``utcoffset`` call per
15-minute block: zone transitions fall on quarter hours). :class:`PlaysCache` keeps the last
few loads, so the two screens share one read for the same selection.
"""

from __future__ import annotations

from array import array
from collections import Counter, OrderedDict
from datetime import date, datetime, timezone, tzinfo
from typing import NamedTuple

from sqlalchemy import Integer, cast, func, select, tuple_
from sqlalchemy.orm import Session

from lastfm_scraper.daterange import DateRange
from lastfm_scraper.db import Artist, Scrobble, Track, User
from lastfm_scraper.ingest import name_key

DAY_S = 86_400
EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
OFFSET_BLOCK_S = 900        # UTC offsets change on quarter hours


def epoch_seconds(column):
    """A stored (naive UTC) datetime column as integer epoch seconds, computed by SQLite."""
    return cast(func.strftime("%s", column), Integer)


class LocalTime:
    """UTC epoch seconds -> local wall-clock seconds ("as if UTC") in ``tz``, memoized per block."""

    def __init__(self, tz: tzinfo) -> None:
        self.tz = tz
        self._offsets: dict[int, int] = {}

    def __call__(self, ts: int) -> int:
        block = ts // OFFSET_BLOCK_S
        off = self._offsets.get(block)
        if off is None:
            at = datetime.fromtimestamp(block * OFFSET_BLOCK_S, timezone.utc).astimezone(self.tz)
            off = self._offsets[block] = int(at.utcoffset().total_seconds())
        return ts + off


def day_date(day: int) -> date:
    """A local day number (days since 1970-01-01) as a date."""
    return date.fromordinal(day + EPOCH_ORDINAL)


def day_number(d: date) -> int:
    return d.toordinal() - EPOCH_ORDINAL


def midnight(day: int, tz: tzinfo) -> datetime:
    """Local midnight of a local day number, as an aware datetime in ``tz``."""
    d = day_date(day)
    return datetime(d.year, d.month, d.day, tzinfo=tz)


def weekday(day: int) -> int:
    """Monday = 0 (1970-01-01 was a Thursday)."""
    return (day + 3) % 7


class LocalPlays:
    """The plays of one profile in one range, oldest first (ties by row id), as parallel arrays:
    ``ts`` UTC epoch seconds, ``local`` local wall-clock seconds, ``artist`` / ``track`` ids and
    ``album`` id (0 = none)."""

    __slots__ = ("ts", "local", "artist", "track", "album", "tz", "_days")

    def __init__(self, tz: tzinfo) -> None:
        self.tz = tz
        self.ts, self.local = array("q"), array("q")
        self.artist, self.track, self.album = array("q"), array("q"), array("q")
        self._days: list[int] | None = None

    def __len__(self) -> int:
        return len(self.ts)

    @property
    def days(self) -> list[int]:
        """Each play's local day number."""
        if self._days is None:
            self._days = [t // DAY_S for t in self.local]
        return self._days

    def day_counts(self) -> Counter:
        return Counter(self.days)

    def hours(self) -> list[int]:
        """Plays per local hour of the day."""
        counts = Counter((t % DAY_S) // 3600 for t in self.local)
        return [counts.get(h, 0) for h in range(24)]

    def local_days(self) -> list[tuple[datetime, int]]:
        """``(local midnight, plays)`` per day with plays, in day order."""
        return [(midnight(d, self.tz), n) for d, n in sorted(self.day_counts().items())]


class Hidden(NamedTuple):
    """Artist and track ids the user hid from the screens' stats (hashable: a cache key)."""
    artists: frozenset[int] = frozenset()
    tracks: frozenset[int] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.artists or self.tracks)


NOTHING_HIDDEN = Hidden()


def hidden_ids(session: Session, artists=(), tracks=()) -> Hidden:
    """The ids of the stored artists named in ``artists`` and of the tracks in ``tracks`` ((artist,
    track) name pairs): the user's "hidden from stats" lists, matched like Last.fm matches names
    (:func:`name_key`: case and spacing ignored)."""
    keys = {name_key(n) for n in artists if n and n.strip()}
    pairs = {(name_key(a), name_key(t)) for a, t in tracks if a and t and a.strip() and t.strip()}
    artist_ids = (frozenset(session.scalars(select(Artist.id).where(Artist.name_key.in_(keys))))
                  if keys else frozenset())
    track_ids: frozenset[int] = frozenset()
    if pairs:
        track_ids = frozenset(session.scalars(
            select(Track.id).join(Artist, Track.artist_id == Artist.id)
            .where(tuple_(Artist.name_key, Track.name_key).in_(sorted(pairs)))))
    return Hidden(artist_ids, track_ids)


def load(session: Session, user: User, rng: DateRange, tz: tzinfo, hidden: Hidden = NOTHING_HIDDEN) -> LocalPlays:
    """The range's plays in local time; ``hidden`` artists and tracks are left out."""
    stmt = (select(epoch_seconds(Scrobble.played_at), Track.artist_id, Scrobble.track_id, Scrobble.album_id)
            .join(Track, Scrobble.track_id == Track.id)
            .where(Scrobble.user_id == user.id)
            .order_by(Scrobble.played_at, Scrobble.id))
    if hidden.artists:
        stmt = stmt.where(Track.artist_id.not_in(hidden.artists))
    if hidden.tracks:
        stmt = stmt.where(Scrobble.track_id.not_in(hidden.tracks))
    stmt = rng.apply(stmt, Scrobble.played_at)
    out = LocalPlays(tz)
    to_local = LocalTime(tz)
    ts_a, local_a, artist_a, track_a, album_a = out.ts, out.local, out.artist, out.track, out.album
    for ts, artist, track, album in session.execute(stmt.execution_options(yield_per=10_000)):
        ts_a.append(ts)
        local_a.append(to_local(ts))
        artist_a.append(artist)
        track_a.append(track)
        album_a.append(album or 0)
    return out


def _tz_key(tz: tzinfo) -> str:
    return f"{type(tz).__name__}:{getattr(tz, 'key', None) or tz}"


class PlaysCache:
    """The last ``size`` loads, keyed by profile, range bounds, stored count, timezone and hidden
    artists. Used from
    one thread (the app's backend thread)."""

    def __init__(self, size: int = 2) -> None:
        self.size = size
        self.loads = 0                  # database reads (tests)
        self._items: OrderedDict[tuple, LocalPlays] = OrderedDict()

    def get(self, session: Session, user: User, rng: DateRange, tz: tzinfo, stored: int,
            hidden: Hidden = NOTHING_HIDDEN) -> LocalPlays:
        key = (user.id, rng.start, rng.end, stored, _tz_key(tz), hidden)
        if key in self._items:
            self._items.move_to_end(key)
            return self._items[key]
        plays = load(session, user, rng, tz, hidden)
        self.loads += 1
        self._items[key] = plays
        while len(self._items) > self.size:
            self._items.popitem(last=False)
        return plays

    def clear(self) -> None:
        self._items.clear()


def plays_for(session: Session, user: User, rng: DateRange, tz: tzinfo, stored: int,
              cache: PlaysCache | None = None, hidden: Hidden = NOTHING_HIDDEN) -> LocalPlays:
    if cache is not None:
        return cache.get(session, user, rng, tz, stored, hidden)
    return load(session, user, rng, tz, hidden)

