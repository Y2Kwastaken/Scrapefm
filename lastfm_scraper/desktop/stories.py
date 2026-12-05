"""Stories in a range's plays for the Insights screen (Qt-free): listening eras, obsessions and slow
burners, when your top artists hooked you, habits by year, and album depth.

Every story is a list of rows ``{"primary", "secondary", "value"}`` (plain text, ready to show) plus
the numbers behind them for tests. Local time throughout (``LocalPlays``). A story with too little
data to say anything is an empty list, and the screen hides its card.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from lastfm_scraper.db import Album, Artist, Track
from lastfm_scraper.desktop import plays
from lastfm_scraper.desktop.plays import DAY_S, LocalPlays, weekday

ERA_MIN_SHARE = 0.10        # a month belongs to its top artist's era at this share of its plays ...
ERA_MIN_MONTHS = 2          # ... and an era is at least this many months in a row
ERA_MAX = 8                 # the strongest eras (by plays), shown in time order
ERA_SLIP_TOP = 3            # an era survives one month where its artist slips to 2nd or 3rd ...
ERA_SLIP_SHARE = 0.05       # ... with at least this share, when it leads again the month after
FORGOTTEN_MIN_PLAYS = 100   # forgotten favorites: artists with this many plays ...
FORGOTTEN_DAYS = 365        # ... and none in this many days before the newest stored play
STORY_MIN_DAYS = 120        # eras and slow burners need a range at least this long
TRACK_MIN_PLAYS = 15        # obsessions and slow burners: tracks with at least this many plays
BURST_DAYS = 14             # an obsession: most plays inside this many days ...
BURST_SHARE = 0.7           # ... this share of them ...
AFTER_SHARE = 0.1           # ... and at most this share afterwards ...
SETTLE_DAYS = 30            # ... over at least this many days after the burst (a recent one may go on)
SLOW_MIN_MONTHS = 12        # a slow burner: played in at least this many months ...
SLOW_MAX_MONTH_SHARE = 0.25     # ... never more than this share in one month
HOOK_TOP = 8                # when they hooked you: the top artists' ...
HOOK_PLAYS = 50             # ... first run of this many plays ...
HOOK_WINDOW_DAYS = 30       # ... inside this many days
ALBUM_TOP = 6
ROWS = 5
NIGHT_HOURS = frozenset({20, 21, 22, 23, 0, 1, 2, 3})
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

AlbumArtist = aliased(Artist)


def stories(session: Session, lp: LocalPlays, range_key: str) -> dict:
    """Every story for ``lp`` (the range's plays); ``range_key`` "all" adds when artists hooked you and
    habits by year (they need the whole history)."""
    out = {"eras": [], "obsessions": [], "slowBurners": [], "hooks": [], "habits": [], "albumDepth": [],
           "forgotten": []}
    if not len(lp):
        return out
    days = lp.days
    span = days[-1] - days[0] + 1
    month_of_day: dict[int, int] = {}

    def month(d: int) -> int:
        m = month_of_day.get(d)
        if m is None:
            dt = plays.day_date(d)
            m = month_of_day[d] = dt.year * 12 + dt.month - 1
        return m

    months = [month(d) for d in days]
    names = _Names(session)
    track_artist: dict[int, int] = {}
    for t, a in zip(lp.track, lp.artist):
        track_artist.setdefault(t, a)
    if span >= STORY_MIN_DAYS:
        out["eras"] = _eras(lp, months, names)
    by_track: dict[int, list[int]] = defaultdict(list)
    for i, t in enumerate(lp.track):
        by_track[t].append(i)
    out["obsessions"] = _obsessions(lp, days, by_track, track_artist, names)
    if span >= STORY_MIN_DAYS:
        out["slowBurners"] = _slow_burners(months, by_track, track_artist, names)
    if range_key == "all":
        out["hooks"] = _hooks(lp, days, names)
        out["habits"] = _habits(lp, days)
        out["forgotten"] = _forgotten(lp, days, names)
    out["albumDepth"] = _album_depth(session, lp, names)
    return out


# --------------------------------------------------------------------------- the stories

def _eras(lp: LocalPlays, months: list[int], names: _Names) -> list[dict]:
    per_month: dict[int, Counter] = defaultdict(Counter)
    for m, a in zip(months, lp.artist):
        per_month[m][a] += 1
    leader: dict[int, int] = {}                 # month -> its top artist, at ERA_MIN_SHARE or more
    for m, counts in per_month.items():
        top, n = min(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if n >= ERA_MIN_SHARE * sum(counts.values()):
            leader[m] = top
    runs: list[dict] = []
    for m in range(min(per_month), max(per_month) + 1):
        counts = per_month.get(m, Counter())
        total = sum(counts.values())
        last = runs[-1] if runs and runs[-1]["end"] == m - 1 else None
        if last is not None and leader.get(m) == last["artist"]:
            pass                                # the era goes on
        elif last is not None and leader.get(m + 1) == last["artist"] and _slipped(counts, last["artist"]):
            pass                                # a dip to 2nd or 3rd, leading again next month
        elif m in leader:
            runs.append({"artist": leader[m], "start": m, "end": m, "plays": 0, "total": 0})
            last = runs[-1]
        else:
            continue
        last["end"], last["plays"], last["total"] = m, last["plays"] + counts[last["artist"]], last["total"] + total
    eras = [r for r in runs if r["end"] - r["start"] + 1 >= ERA_MIN_MONTHS]
    eras = sorted(sorted(eras, key=lambda r: -r["plays"])[:ERA_MAX], key=lambda r: r["start"])
    artist_names = names.artists([r["artist"] for r in eras])
    rows = []
    for r in eras:
        n_months = r["end"] - r["start"] + 1
        share = round(100 * r["plays"] / r["total"])
        rows.append({"primary": artist_names.get(r["artist"], ""),
                     "secondary": f"{_month_span(r['start'], r['end'])} · {n_months} months",
                     "value": f"{share}%", "artist": artist_names.get(r["artist"], ""),
                     "start": _month_text(r["start"]), "months": n_months, "share": share})
    return rows


def _obsessions(lp: LocalPlays, days: list[int], by_track: dict[int, list[int]], track_artist: dict[int, int],
                names: _Names) -> list[dict]:
    found = []
    for t, idx in by_track.items():
        n = len(idx)
        if n < TRACK_MIN_PLAYS:
            continue
        ds = [days[i] for i in idx]
        best, best_start, lo = 0, ds[0], 0
        for hi in range(n):                         # the busiest BURST_DAYS window (two pointers)
            while ds[hi] - ds[lo] >= BURST_DAYS:
                lo += 1
            if hi - lo + 1 > best:
                best, best_start = hi - lo + 1, ds[lo]
        after = sum(1 for d in ds if d >= best_start + BURST_DAYS)
        settled = best_start + BURST_DAYS + SETTLE_DAYS <= days[-1]
        if best >= BURST_SHARE * n and after <= AFTER_SHARE * n and settled:
            found.append((best, n, best_start, t))
    found.sort(key=lambda f: (-f[0], -f[2], f[3]))
    top = found[:ROWS]
    track_names = names.tracks([f[3] for f in top])
    artist_names = names.artists([track_artist[f[3]] for f in top])
    return [{"primary": track_names.get(t, ""),
             "secondary": f"{artist_names.get(track_artist[t], '')} · {_day_text(start)}",
             "value": f"{burst} in {BURST_DAYS} days", "plays": n, "burst": burst,
             "artist": artist_names.get(track_artist[t], ""), "track": track_names.get(t, "")}
            for burst, n, start, t in top]


def _slow_burners(months: list[int], by_track: dict[int, list[int]], track_artist: dict[int, int],
                  names: _Names) -> list[dict]:
    found = []
    for t, idx in by_track.items():
        n = len(idx)
        if n < TRACK_MIN_PLAYS:
            continue
        per_month = Counter(months[i] for i in idx)
        if len(per_month) >= SLOW_MIN_MONTHS and max(per_month.values()) <= SLOW_MAX_MONTH_SHARE * n:
            found.append((len(per_month), n, min(per_month), max(per_month), t))
    found.sort(key=lambda f: (-f[0], -f[1], f[4]))
    top = found[:ROWS]
    track_names = names.tracks([f[4] for f in top])
    artist_names = names.artists([track_artist[f[4]] for f in top])
    return [{"primary": track_names.get(t, ""),
             "secondary": f"{artist_names.get(track_artist[t], '')} · {_month_span(first, last)}",
             "value": f"{n_months} months", "plays": n, "months": n_months,
             "artist": artist_names.get(track_artist[t], ""), "track": track_names.get(t, "")}
            for n_months, n, first, last, t in top]


def _hooks(lp: LocalPlays, days: list[int], names: _Names) -> list[dict]:
    """When each top artist hooked you: the start of their first :data:`HOOK_PLAYS` plays inside
    :data:`HOOK_WINDOW_DAYS`, the album most of those plays came from, and how long they took.
    Their first-ever play may be long before (one song in 2020, the album that got you in 2023)."""
    counts = Counter(lp.artist)
    top = [a for a, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:HOOK_TOP]]
    wanted = set(top)
    idx: dict[int, list[int]] = defaultdict(list)
    for i, a in enumerate(lp.artist):
        if a in wanted:
            idx[a].append(i)
    window = HOOK_WINDOW_DAYS * DAY_S
    found = []
    for a in top:
        ii = idx[a]
        for j in range(HOOK_PLAYS - 1, len(ii)):
            lo, hi = ii[j - HOOK_PLAYS + 1], ii[j]
            if lp.ts[hi] - lp.ts[lo] <= window:
                block = ii[j - HOOK_PLAYS + 1:j + 1]
                albums = Counter(lp.album[k] for k in block if lp.album[k])
                album = min(albums.items(), key=lambda kv: (-kv[1], kv[0]))[0] if albums else None
                found.append((lp.ts[lo], a, days[lo], days[ii[0]], lp.ts[hi] - lp.ts[lo], album))
                break
    found.sort()
    artist_names = names.artists([f[1] for f in found])
    album_names = names.albums([f[5] for f in found if f[5]])
    rows = []
    for _, a, day, first_day, took, album in found:
        secondary = f"hooked {_day_text(day)}"
        if album in album_names:
            secondary += f" by {album_names[album]}"
        if day - first_day > HOOK_WINDOW_DAYS:
            dt = plays.day_date(first_day)
            secondary += f" · first heard {_month_text(dt.year * 12 + dt.month - 1)}"
        rows.append({"primary": artist_names.get(a, ""), "secondary": secondary,
                     "value": f"{HOOK_PLAYS} plays in {_duration_text(took)}", "seconds": took,
                     "hookedDay": _day_text(day), "firstDay": _day_text(first_day),
                     "album": album_names.get(album, ""), "artist": artist_names.get(a, "")})
    return rows


def _habits(lp: LocalPlays, days: list[int]) -> list[dict]:
    plays_by_year: Counter = Counter()
    active: dict[int, set[int]] = defaultdict(set)
    night: Counter = Counter()
    weekend: Counter = Counter()
    hours: dict[int, Counter] = defaultdict(Counter)
    year_of_day: dict[int, int] = {}
    for d, t in zip(days, lp.local):
        y = year_of_day.get(d)
        if y is None:
            y = year_of_day[d] = plays.day_date(d).year
        h = (t % DAY_S) // 3600
        plays_by_year[y] += 1
        active[y].add(d)
        night[y] += h in NIGHT_HOURS
        weekend[y] += weekday(d) >= 5
        hours[y][h] += 1
    if len(plays_by_year) < 2:
        return []
    rows = []
    for y in sorted(plays_by_year, reverse=True):
        n = plays_by_year[y]
        peak = min(hours[y].items(), key=lambda kv: (-kv[1], kv[0]))[0]
        per_day = n / len(active[y])
        night_pct, weekend_pct = round(100 * night[y] / n), round(100 * weekend[y] / n)
        rows.append({"primary": str(y),
                     "secondary": f"{per_day:.0f} a day · {night_pct}% at night · {weekend_pct}% weekends · "
                                  f"peak {peak:02d}:00",
                     "value": f"{n:,}", "year": y, "plays": n, "nightPct": night_pct,
                     "weekendPct": weekend_pct, "peakHour": peak})
    return rows


def _album_depth(session: Session, lp: LocalPlays, names: _Names) -> list[dict]:
    counts = Counter(a for a in lp.album if a)
    top = [a for a, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:ALBUM_TOP]]
    if not top:
        return []
    tracks: dict[int, Counter] = defaultdict(Counter)
    wanted = set(top)
    for al, t in zip(lp.album, lp.track):
        if al in wanted:
            tracks[al][t] += 1
    info = {r.id: r for r in session.execute(
        select(Album.id, Album.name, AlbumArtist.name.label("artist"))
        .join(AlbumArtist, Album.artist_id == AlbumArtist.id).where(Album.id.in_(top)))}
    best = {al: min(tracks[al].items(), key=lambda kv: (-kv[1], kv[0])) for al in top}
    track_names = names.tracks([t for t, _ in best.values()])
    rows = []
    for al in top:
        t, n_top = best[al]
        share = round(100 * n_top / counts[al])
        distinct = len(tracks[al])
        rows.append({"primary": info[al].name if al in info else "",
                     "secondary": f"{info[al].artist if al in info else ''} · favorite: "
                                  f"{track_names.get(t, '')} ({share}% of plays)",
                     "value": f"{distinct} {'song' if distinct == 1 else 'songs'} played",
                     "tracks": distinct, "topShare": share, "plays": counts[al],
                     "artist": info[al].artist if al in info else ""})
    return rows


def _forgotten(lp: LocalPlays, days: list[int], names: _Names) -> list[dict]:
    """Artists played a lot once but not for :data:`FORGOTTEN_DAYS` before the newest play."""
    counts: Counter = Counter()
    last: dict[int, int] = {}
    per_year: dict[int, Counter] = defaultdict(Counter)
    year_of_day: dict[int, int] = {}
    for a, d in zip(lp.artist, days):
        counts[a] += 1
        last[a] = d
        y = year_of_day.get(d)
        if y is None:
            y = year_of_day[d] = plays.day_date(d).year
        per_year[a][y] += 1
    cutoff = days[-1] - FORGOTTEN_DAYS
    found = sorted(((n, a) for a, n in counts.items() if n >= FORGOTTEN_MIN_PLAYS and last[a] <= cutoff),
                   key=lambda f: (-f[0], f[1]))[:ROWS]
    artist_names = names.artists([a for _, a in found])
    rows = []
    for n, a in found:
        peak = min(per_year[a].items(), key=lambda kv: (-kv[1], kv[0]))[0]
        rows.append({"primary": artist_names.get(a, ""),
                     "secondary": f"last played {_day_text(last[a])} · most in {peak}",
                     "value": f"{n:,} plays", "plays": n, "lastDay": _day_text(last[a]), "peakYear": peak,
                     "artist": artist_names.get(a, "")})
    return rows


# --------------------------------------------------------------------------- helpers

def _slipped(counts: Counter, artist: int) -> bool:
    """``artist`` is among the month's :data:`ERA_SLIP_TOP` with :data:`ERA_SLIP_SHARE` or more."""
    n = counts.get(artist, 0)
    total = sum(counts.values())
    if not total or n < ERA_SLIP_SHARE * total:
        return False
    return sum(1 for c in counts.values() if c > n) < ERA_SLIP_TOP


class _Names:
    def __init__(self, session: Session) -> None:
        self.session = session

    def artists(self, ids) -> dict[int, str]:
        return self._lookup(Artist, ids)

    def tracks(self, ids) -> dict[int, str]:
        return self._lookup(Track, ids)

    def albums(self, ids) -> dict[int, str]:
        return self._lookup(Album, ids)

    def _lookup(self, model, ids) -> dict[int, str]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return {}
        return dict(self.session.execute(select(model.id, model.name).where(model.id.in_(ids))).all())


def _month_text(m: int) -> str:
    return f"{MONTHS[m % 12]} {m // 12}"


def _month_span(start: int, end: int) -> str:
    if start == end:
        return _month_text(start)
    if start // 12 == end // 12:
        return f"{MONTHS[start % 12]} – {_month_text(end)}"
    return f"{_month_text(start)} – {_month_text(end)}"


def _day_text(d: int) -> str:
    dt: date = plays.day_date(d)
    return f"{MONTHS[dt.month - 1]} {dt.day}, {dt.year}"


def _duration_text(seconds: int) -> str:
    """Hours under two days ("10 hours"), whole days after ("3 days")."""
    hours = max(1, round(seconds / 3600))
    if hours < 48:
        return "1 hour" if hours == 1 else f"{hours} hours"
    return f"{round(seconds / DAY_S)} days"
