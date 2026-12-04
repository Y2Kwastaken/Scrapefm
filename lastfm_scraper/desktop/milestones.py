"""Listening milestones for tray notifications (Qt-free): a profile's Last.fm total passing a round
number, and a new longest run of days with plays. Never for what was already true when the app
started, and never for old plays a backfill stores (the total is Last.fm's own count, and a
streak is only checked when the newest stored play moves)."""

from __future__ import annotations

from datetime import tzinfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from lastfm_scraper.db import Scrobble, User
from lastfm_scraper.desktop import plays

TOTAL_STEP = 10_000         # a note at every multiple of this many scrobbles
STREAK_MIN = 7              # no note for a "longest streak" shorter than this


def total_crossed(before: int | None, after: int | None, step: int = TOTAL_STEP) -> int | None:
    """The highest multiple of ``step`` passed going from ``before`` to ``after``, if any (None when
    either is unknown)."""
    if before is None or after is None or before < 0 or after <= before:
        return None
    crossed = after // step * step
    return crossed if crossed > before and crossed > 0 else None


def streaks(days: list[int]) -> tuple[int, int]:
    """(the run ending on the last day, the longest run) of consecutive day numbers in sorted ``days``."""
    if not days:
        return 0, 0
    longest = run = 1
    for prev, cur in zip(days, days[1:]):
        if cur == prev:
            continue
        run = run + 1 if cur == prev + 1 else 1
        longest = max(longest, run)
    return run, longest


def played_days(session: Session, username: str, tz: tzinfo) -> list[int]:
    """The profile's local day numbers with plays, sorted, without repeats."""
    user_id = session.scalar(select(User.id).where(User.username_key == username.lower()))
    if user_id is None:
        return []
    to_local = plays.LocalTime(tz)
    rows = session.execute(select(plays.epoch_seconds(Scrobble.played_at)).where(Scrobble.user_id == user_id)
                           .execution_options(yield_per=20_000))
    return sorted({to_local(ts) // plays.DAY_S for (ts,) in rows})


class Watcher:
    """Remembers each profile's total and longest streak, and says what's new."""

    def __init__(self, step: int = TOTAL_STEP, streak_min: int = STREAK_MIN) -> None:
        self.step = step
        self.streak_min = streak_min
        self._totals: dict[str, int | None] = {}
        self._newest: dict[str, object] = {}
        self._longest: dict[str, int] = {}

    def check(self, session: Session, profiles: list[dict], tz: tzinfo) -> list[tuple[str, str]]:
        """(title, body) for each new milestone among ``model.users`` rows."""
        notes = []
        for p in profiles:
            name, total, newest = p["username"], p["total_scrobbles"], p.get("last_played_at")
            if name in self._totals:
                crossed = total_crossed(self._totals[name], total, self.step)
                if crossed is not None:
                    notes.append((f"{crossed:,} scrobbles", f"{name} passed {crossed:,} scrobbles on Last.fm."))
            self._totals[name] = total
            if newest is not None and self._newest.get(name) != newest:
                first_look = name not in self._newest
                self._newest[name] = newest
                current, longest = streaks(played_days(session, name, tz))
                before = self._longest.get(name)
                self._longest[name] = longest
                if (not first_look and before is not None and longest > before and current == longest
                        and longest >= self.streak_min):
                    notes.append((f"New longest streak: {longest} days",
                                  f"{name} has played music {longest} days in a row, the longest yet."))
        return notes
