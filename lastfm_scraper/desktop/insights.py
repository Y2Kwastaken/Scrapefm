"""Qt-free data for the desktop app's Insights screen.

One read of the range's plays with their local times (:mod:`plays`, shared with the Overview), then
one pass in Python for what SQL can't bucket in local time: the recap (stats, a headline and a
sentence chosen by fixed rules), the top-five artist streams, the weekday x hour punch card, the
calendar heatmap, discovery (artists whose first stored play falls in each bucket), sessions and
tracks on repeat. SQL does the whole-history first play per artist and the name lookups.

Everything is in the machine's timezone, like the Overview. Instants are epoch milliseconds (local
midnight for days and buckets), so the result goes to QML as is (plus cached image paths).
"""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Collection
from datetime import datetime, timedelta, tzinfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lastfm_scraper.api.services import AlbumArtist
from lastfm_scraper.db import Album, Artist, Scrobble, Track, User
from lastfm_scraper.desktop import images, overview, plays, stories
from lastfm_scraper.desktop.plays import DAY_S, LocalPlays, weekday

STREAM_TOP = 5              # artists in the streamgraph
WALL_TOP = 11               # albums on the wall
LONGEST_TOP = 3             # sessions drawn
REPEAT_TOP = 5              # rows in "On repeat"
REPEAT_MIN = 5              # plays of one track on one local day
SESSION_GAP_S = 30 * 60     # a session ends after this much silence (a longer gap starts a new one)
MONTH_GRID_DAYS = 45        # calendar: a month grid up to this many days, else a year view
YEAR_DAYS = 365             # the year view: the range's last 365 days ...
YEAR_WEEKS = 53             # ... in 53 Monday-first week columns

# Headline rules, checked in this order (shares are of the range's plays, local time).
NIGHT_HOURS = frozenset({20, 21, 22, 23, 0, 1, 2, 3})     # 20:00-04:00
MORNING_HOURS = frozenset(range(5, 12))                    # 05:00-12:00
NIGHT_PCT = 50
MORNING_PCT = 40
ARTIST_PCT = 15
PERIODS = {"7d": "week", "30d": "month", "12m": "year", "all": "stretch"}
FALLBACK = {"7d": "Your week in music", "30d": "Your month in music", "12m": "Your year in music",
            "all": "Your music so far"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
NAME_CHUNK = 500            # ids per IN (...) lookup


# What the screen shows before the first result (same keys as :func:`insights`' parts).
EMPTY = {
    "bucket": "day",
    "recap": {"scrobbles": 0, "artists": 0, "tracks": 0, "sessions": 0, "longestHours": 0.0, "onePlayArtists": 0,
              "nightPlays": 0, "morningPlays": 0, "topArtist": "", "topArtistPlays": 0, "busiestDay": -1,
              "busiestHour": -1, "busiestPlays": 0, "spanStart": 0.0, "spanEnd": 0.0, "rule": "", "headline": "",
              "sentence": ""},
    "streams": {"artists": [], "points": []},
    "punch": [0] * (7 * 24),
    "calendar": {"mode": "month", "cells": [], "edges": [2, 3, 4, 5], "max": 0},
    "discovery": {"points": [], "newTotal": 0, "peak": None},
    "sessions": {"count": 0, "median": 0, "longest": [], "axisStart": 0, "axisEnd": 24},
    "stories": {"eras": [], "obsessions": [], "slowBurners": [], "hooks": [], "habits": [], "albumDepth": [],
                "forgotten": []},
}

# --------------------------------------------------------------------------- small pure helpers

def percent(part: int, whole: int) -> int:
    """``part`` of ``whole`` in whole percent, rounded half up (exact integer arithmetic)."""
    return (200 * part + whole) // (2 * whole) if whole else 0


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def busiest_text(busiest: tuple[int, int, int] | None) -> str:
    if busiest is None:
        return ""
    wd, hour, _count = busiest
    return f"the busiest hour is {WEEKDAYS[wd]} {hour:02d}:00"


def headline(range_key: str, *, total: int, night: int, morning: int, artists: int, top_name: str = "",
             top_plays: int = 0, busiest: tuple[int, int, int] | None = None) -> dict:
    """The recap's rule, headline and sentence. Rules, first match wins:

    1. no plays: "Nothing played in this range";
    2. night (20:00-04:00) >= 50 % of plays: "A <period> of late nights";
    3. morning (05:00-12:00) >= 40 %: "Early starts";
    4. the top artist >= 15 %: "The <artist> <period>" (no second "The" for "The ..." names);
    5. otherwise "Your <period> in music" (all stored: "Your music so far").

    The sentence gives the figures behind the rule and the busiest weekday hour."""
    if total <= 0:
        return {"rule": "empty", "headline": "Nothing played in this range",
                "sentence": "No scrobbles are stored for these dates."}
    period = PERIODS.get(range_key, "year")
    when = busiest_text(busiest)
    if night * 100 >= NIGHT_PCT * total:
        return {"rule": "night", "headline": f"A {period} of late nights",
                "sentence": f"{percent(night, total)} % of plays happen between 20:00 and 04:00; {when}."}
    if morning * 100 >= MORNING_PCT * total:
        return {"rule": "morning", "headline": "Early starts",
                "sentence": f"{percent(morning, total)} % of plays happen between 05:00 and 12:00; {when}."}
    if top_name and top_plays * 100 >= ARTIST_PCT * total:
        name = top_name if top_name.lower().startswith("the ") else f"The {top_name}"
        return {"rule": "artist", "headline": f"{name} {period}",
                "sentence": f"{top_name} accounts for {percent(top_plays, total)} % of plays "
                            f"({top_plays:,} of {total:,}); {when}."}
    year = overview.year_of(range_key)
    return {"rule": "general", "headline": f"Your {year} in music" if year else FALLBACK[range_key],
            "sentence": f"{plural(total, 'play')} from {plural(artists, 'artist')}; {when}."}


def _nice(v: int) -> int:
    """Round a count to a readable bin edge (half up): exact to 10, then 5s, 10s, 50s, 100s."""
    for limit, step in ((10, 1), (50, 5), (200, 10), (1000, 50)):
        if v <= limit:
            return max(1, (v + step // 2) // step * step)
    return (v + 50) // 100 * 100


def calendar_bins(counts) -> list[int]:
    """Four ascending lower edges for ramp steps 2-5 (step 1 starts at 1 play; 0 = empty cell).

    Up to 5 plays a day: one step per count. Otherwise the 20/40/60/80th percentiles of the days with
    plays (nearest rank), rounded by :func:`_nice`, each at least one above the previous (and >= 2),
    and capped so the busiest day always reaches step 5 (edge i <= max - 3 + i)."""
    pos = sorted(c for c in counts if c > 0)
    if not pos or pos[-1] <= 5:
        return [2, 3, 4, 5]
    top = pos[-1]
    edges: list[int] = []
    for i, q in enumerate((0.2, 0.4, 0.6, 0.8)):
        v = max(_nice(pos[min(len(pos) - 1, int(q * len(pos)))]), edges[-1] + 1 if edges else 2)
        edges.append(min(v, top - 3 + i))
    return edges


def level(count: int, edges: list[int]) -> int:
    """0 for no plays, else the ramp step 1-5."""
    return 0 if count <= 0 else 1 + sum(count >= e for e in edges)


def sessions_of(ts, gap: int = SESSION_GAP_S) -> list[tuple[int, int]]:
    """``(first index, last index)`` per session of sorted epoch seconds: a gap longer than ``gap``
    seconds starts a new one (exactly ``gap`` stays in the session)."""
    out = []
    start = 0
    for i in range(1, len(ts)):
        if ts[i] - ts[i - 1] > gap:
            out.append((start, i - 1))
            start = i
    if len(ts):
        out.append((start, len(ts) - 1))
    return out


# --------------------------------------------------------------------------- the screen's data

def insights(session: Session, username: str, range_key: str, *, tz: tzinfo, now: datetime | None = None,
             plays_cache: plays.PlaysCache | None = None, hidden: Collection[str] = (),
             hidden_tracks: Collection[tuple[str, str]] = ()) -> dict | None:
    """Everything the Insights screen shows for one profile and range, or None for an unknown profile.
    Artists in ``hidden`` and tracks in ``hidden_tracks`` are left out (see :func:`overview.overview`)."""
    user = session.scalar(select(User).where(User.username_key == username.lower()))
    if user is None:
        return None
    rng = overview.date_range(range_key, tz, now)
    stored = session.scalar(select(func.count()).select_from(Scrobble).where(Scrobble.user_id == user.id)) or 0
    lp = plays.plays_for(session, user, rng, tz, stored, plays_cache, plays.hidden_ids(session, hidden, hidden_tracks))
    n = len(lp)

    if rng.start is not None:
        lo, hi = rng.start.astimezone(tz), (rng.end - timedelta(microseconds=1)).astimezone(tz)
    elif n:
        lo, hi = datetime.fromtimestamp(lp.ts[0], tz), datetime.fromtimestamp(lp.ts[-1], tz)
    else:
        lo = hi = None
    bucket = overview.default_bucket(hi - lo) if lo is not None else "day"
    lo_day = plays.day_number(lo.date()) if lo is not None else 0
    hi_day = plays.day_number(hi.date()) if hi is not None else -1

    # Buckets (local midnights), and each day's bucket.
    bucket_ts: list[float] = []
    if lo is not None:
        cur, last = overview.bucket_start(lo, bucket), overview.bucket_start(hi, bucket)
        while cur <= last:
            bucket_ts.append(cur.timestamp())
            cur = overview.next_bucket(cur, bucket)
    day_bucket: dict[int, float] = {}

    def bucket_of(day: int) -> float:
        b = day_bucket.get(day)
        if b is None:
            b = day_bucket[day] = overview.bucket_start(plays.midnight(day, tz), bucket).timestamp()
        return b

    days = lp.days
    bks = [bucket_of(d) for d in days]
    artist_counts = Counter(lp.artist)
    punch = Counter(weekday(d) * 24 + (t % DAY_S) // 3600 for d, t in zip(days, lp.local))
    punch_list = [punch.get(i, 0) for i in range(7 * 24)]
    by_hour = [sum(punch_list[wd * 24 + h] for wd in range(7)) for h in range(24)]
    busiest = None
    if n:
        top_cell = max(range(7 * 24), key=lambda i: (punch_list[i], -i))
        busiest = (top_cell // 24, top_cell % 24, punch_list[top_cell])

    top_artists = _ranked(session, artist_counts, Artist, STREAM_TOP)
    artist_names = _names(session, Artist, top_artists)
    sess = sessions_of(lp.ts)
    longest_s = max((lp.ts[b] - lp.ts[a] for a, b in sess), default=0)
    top_name = artist_names.get(top_artists[0], "") if top_artists else ""
    top_plays = artist_counts[top_artists[0]] if top_artists else 0
    recap = {
        "scrobbles": n, "artists": len(artist_counts), "tracks": len(set(lp.track)), "sessions": len(sess),
        "longestHours": longest_s / 3600, "onePlayArtists": sum(1 for c in artist_counts.values() if c == 1),
        "nightPlays": sum(by_hour[h] for h in NIGHT_HOURS), "morningPlays": sum(by_hour[h] for h in MORNING_HOURS),
        "topArtist": top_name, "topArtistPlays": top_plays,
        "busiestDay": busiest[0] if busiest else -1, "busiestHour": busiest[1] if busiest else -1,
        "busiestPlays": busiest[2] if busiest else 0,
        "spanStart": _ms(plays.midnight(lo_day, tz)) if lo is not None else 0.0,
        "spanEnd": _ms(plays.midnight(hi_day, tz)) if lo is not None else 0.0,
    }
    recap.update(headline(range_key, total=n, night=recap["nightPlays"], morning=recap["morningPlays"],
                          artists=recap["artists"], top_name=top_name, top_plays=top_plays, busiest=busiest))

    return {
        "profile": user.username, "range": range_key, "stored": stored, "total": user.total_scrobbles,
        "bucket": bucket, "recap": recap,
        "streams": _streams(lp, bks, bucket_ts, top_artists, artist_names, artist_counts),
        "punch": punch_list,
        "calendar": _calendar(lp.day_counts(), lo_day, hi_day, tz),
        "discovery": _discovery(session, user, lp, bks, bucket_ts, artist_counts, rng, bucket_of),
        "sessions": _sessions(lp, sess),
        "albums": _albums(session, lp),
        "repeats": _repeats(session, user, rng, lp, tz),
        "stories": stories.stories(session, lp, range_key),
    }


# --------------------------------------------------------------------------- parts

def _ms(dt: datetime) -> float:
    return dt.timestamp() * 1000


def _chunks(ids: list[int]):
    for i in range(0, len(ids), NAME_CHUNK):
        yield ids[i:i + NAME_CHUNK]


def _names(session: Session, model, ids: list[int], column=None) -> dict[int, str]:
    column = column if column is not None else model.name
    out: dict[int, str] = {}
    for chunk in _chunks(list(ids)):
        out.update(session.execute(select(model.id, column).where(model.id.in_(chunk))).all())
    return out


def _ranked(session: Session, counts: Counter, model, k: int) -> list[int]:
    """The ``k`` ids with the most plays, ties by ``name_key`` then id (the API's order)."""
    ordered = counts.most_common()
    if not ordered:
        return []
    cutoff = ordered[min(k, len(ordered)) - 1][1]
    candidates = [i for i, c in ordered if c >= cutoff]
    keys = _names(session, model, candidates, model.name_key)
    candidates.sort(key=lambda i: (-counts[i], keys.get(i, ""), i))
    return candidates[:k]


def _streams(lp: LocalPlays, bks: list[float], bucket_ts: list[float], top: list[int], names: dict[int, str],
             artist_counts: Counter) -> dict:
    index = {a: k for k, a in enumerate(top)}
    counts = Counter((b, index[a]) for b, a in zip(bks, lp.artist) if a in index)
    return {
        "artists": [{"name": names.get(a, ""), "plays": artist_counts[a]} for a in top],
        "points": [{"t": b * 1000, "counts": [counts.get((b, k), 0) for k in range(len(top))]} for b in bucket_ts],
    }


def _calendar(day_counts: Counter, lo_day: int, hi_day: int, tz: tzinfo) -> dict:
    """A month grid (Monday-first rows of 7) for spans up to :data:`MONTH_GRID_DAYS`, else a year view:
    the range's last 365 days in 53 week columns (cells column by column, Monday first); a range of
    up to 366 days (a calendar year) is shown whole, in 53 or 54 columns. Cells outside the range
    have ``inRange`` false."""
    if hi_day < lo_day:
        return {"mode": "month", "cells": [], "edges": calendar_bins([]), "max": 0}
    if hi_day - lo_day + 1 <= MONTH_GRID_DAYS:
        mode, first_in = "month", lo_day
        grid_start = lo_day - weekday(lo_day)
        grid_end = hi_day + 6 - weekday(hi_day)
    else:
        span = hi_day - lo_day + 1
        view = span if span <= 366 else YEAR_DAYS
        mode, first_in = "year", max(lo_day, hi_day - view + 1)
        year_start = hi_day - view + 1
        grid_start = year_start - weekday(year_start)
        grid_end = max(grid_start + 7 * YEAR_WEEKS - 1, hi_day + 6 - weekday(hi_day))
    shown = [day_counts.get(d, 0) for d in range(first_in, hi_day + 1)]
    edges = calendar_bins(shown)
    cells = []
    for d in range(grid_start, grid_end + 1):
        inside = first_in <= d <= hi_day
        count = day_counts.get(d, 0) if inside else 0
        cells.append({"t": _ms(plays.midnight(d, tz)), "day": plays.day_date(d).day, "count": count,
                      "level": level(count, edges) if inside else 0, "inRange": inside})
    return {"mode": mode, "cells": cells, "edges": edges, "max": max(shown, default=0)}


def _discovery(session: Session, user: User, lp: LocalPlays, bks: list[float], bucket_ts: list[float],
               artist_counts: Counter, rng, bucket_of) -> dict:
    """Per bucket: distinct artists played, and artists whose first play in the whole stored history
    (not just the range) falls in it."""
    distinct = Counter(b for b, _ in set(zip(bks, lp.artist)))
    first = (select(Track.artist_id, plays.epoch_seconds(func.min(Scrobble.played_at)))
             .join(Track, Scrobble.track_id == Track.id).where(Scrobble.user_id == user.id)
             .group_by(Track.artist_id))
    start = rng.start.timestamp() if rng.start is not None else None
    to_local = plays.LocalTime(lp.tz)
    new: Counter = Counter()
    for artist, ts in session.execute(first):
        if artist in artist_counts and (start is None or ts >= start):
            new[bucket_of(to_local(ts) // DAY_S)] += 1
    points = [{"t": b * 1000, "artists": distinct.get(b, 0), "new": new.get(b, 0)} for b in bucket_ts]
    peak = max(points, key=lambda p: (p["new"], -p["t"]), default=None)
    return {"points": points, "newTotal": sum(new.values()),
            "peak": peak if peak is not None and peak["new"] > 0 else None}


def _sessions(lp: LocalPlays, sess: list[tuple[int, int]]) -> dict:
    """Count, median tracks and the longest sessions on a shared local time-of-day axis (hours; past
    24 when a session runs over midnight)."""
    if not sess:
        return {"count": 0, "median": 0, "longest": [], "axisStart": 0, "axisEnd": 24}
    ts, local = lp.ts, lp.local
    longest = sorted(sess, key=lambda s: (-(ts[s[1]] - ts[s[0]]), -(s[1] - s[0]), ts[s[0]]))[:LONGEST_TOP]
    rows = []
    for a, b in longest:
        seconds = ts[b] - ts[a]
        start_min = (local[a] % DAY_S) // 60
        rows.append({"start": ts[a] * 1000.0, "end": ts[b] * 1000.0, "tracks": b - a + 1, "hours": seconds / 3600,
                     "startMinute": start_min, "endMinute": start_min + seconds // 60})
    axis_start = min(r["startMinute"] for r in rows) // 60
    axis_end = max(max(-(-r["endMinute"] // 60) for r in rows), axis_start + 1)
    return {"count": len(sess), "median": statistics.median(b - a + 1 for a, b in sess), "longest": rows,
            "axisStart": axis_start, "axisEnd": axis_end}


def _albums(session: Session, lp: LocalPlays) -> list[dict]:
    counts = Counter(a for a in lp.album if a)
    top = _ranked(session, counts, Album, WALL_TOP)
    if not top:
        return []
    rows = {r.id: r for r in session.execute(
        select(Album.id, Album.name, Album.image_url, AlbumArtist.name.label("artist"))
        .join(AlbumArtist, Album.artist_id == AlbumArtist.id).where(Album.id.in_(top)))}
    return [{"rank": i, "name": rows[a].name, "artist": rows[a].artist or "", "plays": counts[a],
             "candidates": images.variants(rows[a].image_url)} for i, a in enumerate(top, 1)]


def _repeats(session: Session, user: User, rng, lp: LocalPlays, tz: tzinfo) -> list[dict]:
    """Tracks played :data:`REPEAT_MIN`+ times on one local day; each track once (its biggest day,
    the latest on a tie), most plays first, then the latest day."""
    best: dict[int, tuple[int, int]] = {}
    for (track, day), c in Counter(zip(lp.track, lp.days)).items():
        if c >= REPEAT_MIN and (c, day) > best.get(track, (0, 0)):
            best[track] = (c, day)
    top = sorted(best, key=lambda t: (-best[t][0], -best[t][1], t))[:REPEAT_TOP]
    if not top:
        return []
    names = {r.id: r for r in session.execute(
        select(Track.id, Track.name, Artist.name.label("artist")).join(Artist, Track.artist_id == Artist.id)
        .where(Track.id.in_(top)))}
    return [{"rank": i, "name": names[t].name, "artist": names[t].artist, "plays": best[t][0],
             "day": _ms(plays.midnight(best[t][1], tz)),
             "candidates": overview._track_images(session, user, rng, t)} for i, t in enumerate(top, 1)]
