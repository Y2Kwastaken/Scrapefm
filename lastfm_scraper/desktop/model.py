"""Qt-free state for the desktop app, polled by its backend thread every 1-5 s.

* :func:`snapshot` says who is collecting (this app, another process, nobody), which run to
  show, the tray state, and which controls are allowed (also: is the browser profile open
  elsewhere, e.g. in a manual login; see :func:`profile_lock_pid`).
* :func:`transitions` turns two consecutive snapshots into tray notifications, once per change,
  for runs started by any process.
* :func:`recent_runs`, :func:`users` and :func:`events_since` feed the Collection screen.

Queries stay small: the run table is tiny, events are read by primary key range, and scrobbles
are only counted per user through ``ix_scrobbles_user_played``.
"""

from __future__ import annotations

import os
import socket
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper.collector.collector import RESUMABLE
from lastfm_scraper.collector.lock import CollectorLock
from lastfm_scraper.collector.manager import CollectionManager, _run_summary
from lastfm_scraper.config import Settings
from lastfm_scraper.cooldown import cooldown_state
from lastfm_scraper.db import Artist, CollectionEvent, CollectionRun, Scrobble, Track, User

Owner = Literal["app", "other", "none"]
State = Literal["error", "cooldown", "collecting", "stopping", "paused", "idle"]

LEVELS = ("debug", "info", "warning", "error")
# AccessChallengeError kinds; a paused run's pause_reason is "<kind>: <message>".
CHALLENGE_KINDS = ("captcha", "cooldown", "blocked", "challenge", "rate_limited", "login")
# Access-challenge pauses without a notification of their own: one generic "blocked" note.
GENERIC_PAUSE_KINDS = ("blocked", "challenge", "rate_limited", "cooldown")


@dataclass(frozen=True)
class Snapshot:
    owner: Owner                    # who holds the collector lock: this app, another process, nobody
    other_pid: int | None           # the other process, when owner == "other"
    run: dict | None                # the active run, else the most recently changed one (manager status format)
    pause_kind: str | None          # for a paused run: a CHALLENGE_KINDS entry or "budget"
    state: State                    # tray state; priority error > cooldown > collecting/stopping > paused > idle
    cooldown: dict | None           # cooldown_state(), or None
    can_start: bool
    can_resume: bool
    can_stop: bool
    resumable_run_id: int | None    # the most recently changed paused/stopped/failed run
    stored_scrobbles: int | None    # scrobbles stored for the run's user
    account_configured: bool        # login credentials are set (the name itself is never exposed)
    needs_recovery: bool            # run marked running but nobody collects: manager.recover() fixes it
    profile_in_use: bool            # nobody collects, but a browser has the scraper's profile open


@dataclass(frozen=True)
class Notification:
    kind: str       # captcha | login | blocked | completed | failed | budget | cooldown_over | milestone
    title: str
    body: str


# --------------------------------------------------------------------------- snapshot

def snapshot(session_factory: sessionmaker[Session], settings: Settings,
             manager: CollectionManager | None = None) -> Snapshot:
    """The current state. ``manager`` is this app's own; without it every live run counts as
    another process's."""
    cooldown = cooldown_state(settings)
    other_pid = None
    if manager is not None and manager.is_running:
        owner: Owner = "app"
    else:
        other_pid = CollectorLock(settings.collector_lock_file).holder_pid()
        owner = "other" if other_pid is not None else "none"
    stopping = owner == "app" and manager.stop_requested

    with session_factory() as s:
        row = None
        active_id = manager.active_run_id if owner == "app" else None
        if active_id is not None:
            row = s.get(CollectionRun, active_id)
        if row is None:
            row = s.scalars(select(CollectionRun)
                            .order_by(CollectionRun.updated_at.desc(), CollectionRun.id.desc()).limit(1)).first()
        run = _run_summary(row) if row is not None else None
        stored = _stored_scrobbles(s, row.user_id) if row is not None else None
        resumable_run_id = s.scalar(select(CollectionRun.id).where(CollectionRun.status.in_(RESUMABLE))
                                    .order_by(CollectionRun.updated_at.desc(), CollectionRun.id.desc()).limit(1))

    status = run["status"] if run else None
    needs_recovery = owner == "none" and status == "running"
    if status == "failed":
        state: State = "error"
    elif cooldown is not None:
        state = "cooldown"
    elif stopping:
        state = "stopping"
    elif owner != "none":
        state = "collecting"
    elif status in ("paused", "stopped") or needs_recovery:
        state = "paused"
    else:
        state = "idle"
    profile_in_use = owner == "none" and profile_lock_pid(settings.profile_dir) is not None
    idle = owner == "none" and cooldown is None and not profile_in_use
    password = settings.login_password
    return Snapshot(
        owner=owner, other_pid=other_pid, run=run, pause_kind=pause_kind(run), state=state, cooldown=cooldown,
        can_start=idle, can_resume=idle and resumable_run_id is not None, can_stop=owner == "app" and not stopping,
        resumable_run_id=resumable_run_id, stored_scrobbles=stored,
        account_configured=bool(settings.login_username) and password is not None
        and bool(password.get_secret_value()),
        needs_recovery=needs_recovery, profile_in_use=profile_in_use,
    )


def profile_lock_pid(profile_dir: Path) -> int | None:
    """The PID of the Chrome/Chromium that has ``profile_dir`` open, or None.

    Chrome keeps a ``SingletonLock`` symlink in the profile, pointing to "<hostname>-<pid>", while
    it runs (a crash can leave it behind). The profile is in use when that PID is alive on this
    host. One readlink, plus a signal-0 probe when the link names this host."""
    try:
        target = os.readlink(Path(profile_dir) / "SingletonLock")
    except OSError:
        return None
    host, _, pid = target.rpartition("-")
    if host != socket.gethostname() or not pid.isdigit() or int(pid) <= 0:
        return None
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass                        # alive, another user's process
    except OSError:
        return None
    if _is_zombie(int(pid)):
        return None                 # exited, not yet reaped by its parent: it holds nothing
    return int(pid)


def _is_zombie(pid: int) -> bool:
    """True if ``pid`` has exited and only waits to be reaped (state Z in /proc). A signal-0
    probe still succeeds for such a process, so a closed Chrome would look alive."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
            return f.read().rpartition(")")[2].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def pause_kind(run: dict | None) -> str | None:
    """Why a paused run paused, from what the collector writes into ``pause_reason``:
    "<challenge kind>: <message>" or "page budget of N reached"."""
    if run is None or run["status"] != "paused" or not run["pause_reason"]:
        return None
    reason = run["pause_reason"]
    head = reason.split(":", 1)[0]
    if head in CHALLENGE_KINDS:
        return head
    if reason.startswith("page budget"):
        return "budget"
    return None


def today(session: Session, username: str, since: datetime) -> tuple[int, str]:
    """Plays stored for ``username`` since ``since`` (local midnight) and the newest stored play as
    "Track – Artist" ("" without plays). Two index lookups on ``ix_scrobbles_user_played``."""
    user_id = session.scalar(select(User.id).where(User.username_key == username.lower()))
    if user_id is None:
        return 0, ""
    n = session.scalar(select(func.count()).select_from(Scrobble)
                       .where(Scrobble.user_id == user_id, Scrobble.played_at >= since)) or 0
    last = session.execute(select(Track.name, Artist.name).select_from(Scrobble)
                           .join(Track, Scrobble.track_id == Track.id)
                           .join(Artist, Track.artist_id == Artist.id).where(Scrobble.user_id == user_id)
                           .order_by(Scrobble.played_at.desc(), Scrobble.id.desc()).limit(1)).first()
    return n, f"{last[0]} – {last[1]}" if last else ""


def _stored_scrobbles(s: Session, user_id: int) -> int:
    return s.scalar(select(func.count()).select_from(Scrobble).where(Scrobble.user_id == user_id)) or 0


# --------------------------------------------------------------------------- notifications

def transitions(prev: Snapshot | None, cur: Snapshot) -> list[Notification]:
    """Notifications for what changed between two consecutive snapshots (none for the first).

    A run notifies when it is shown in a halted state (paused, failed, completed) that the previous
    snapshot didn't show: another run, another status, or the same status reached again (a resumed
    run that paused again has a newer ``updated_at``)."""
    if prev is None:
        return []
    out: list[Notification] = []
    run = cur.run
    if run is not None and run["status"] in ("paused", "failed", "completed") and _key(prev.run) != _key(run):
        note = _run_notification(run, cur)
        if note is not None:
            out.append(note)
    if prev.cooldown is not None and cur.cooldown is None:
        if cur.resumable_run_id is not None:
            body = f"Cooldown over: you can resume run #{cur.resumable_run_id}."
        else:
            body = "Cooldown over: you can collect again."
        out.append(Notification("cooldown_over", "Cooldown over", body))
    return out


def _key(run: dict | None) -> tuple | None:
    return None if run is None else (run["id"], run["status"], run["updated_at"])


def _run_notification(run: dict, cur: Snapshot) -> Notification | None:
    n, status = run["id"], run["status"]
    pages = _count(run["pages_fetched"], "page")
    if status == "completed":
        # New scrobbles come from the scrobbles step and from the recent plays on the profile page.
        stats = run.get("stats") or {}
        counts = [stats[step]["inserted"] for step in ("profile", "scrobbles") if "inserted" in stats.get(step, {})]
        extra = f", +{sum(counts)} scrobbles" if counts else ""
        return Notification("completed", f"Run #{n} finished", f"Run #{n} finished: {pages}{extra}.")
    if status == "failed":
        line = ((run.get("error") or "").strip().splitlines() or [""])[0].strip()[:200]
        if not line:
            body = "Resumable."
        elif line.endswith((".", "!", "?")):
            body = f"{line} Resumable."
        else:
            body = f"{line}. Resumable."
        return Notification("failed", f"Run #{n} failed", body)
    kind = pause_kind(run)
    if kind == "captcha":
        until = cur.cooldown["until"].astimezone().strftime("%H:%M") if cur.cooldown else None
        body = f"CAPTCHA: run #{n} paused." + (f" Cooldown until {until}." if until else "")
        return Notification("captcha", "CAPTCHA", body)
    if kind == "login":
        return Notification("login", "Login needed", f"Login needed: run #{n} paused. Use Manual login.")
    if kind == "budget":
        return Notification("budget", f"Run #{n} paused", f"Run #{n} paused after {pages} (budget).")
    if kind in GENERIC_PAUSE_KINDS:
        reason = run["pause_reason"].removeprefix(f"{kind}: ")   # "<kind>: <message>" -> "<message>"
        reason = (reason.strip().splitlines() or [""])[0].strip()[:200].rstrip(".")
        return Notification("blocked", f"Run #{n} paused", f"Run #{n} paused: {reason}. Resume later.")
    return None


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# --------------------------------------------------------------------------- lists

def recent_runs(session: Session, limit: int = 20) -> list[dict]:
    """Newest runs first, in the manager's status format."""
    rows = session.scalars(select(CollectionRun).order_by(CollectionRun.id.desc()).limit(limit))
    return [_run_summary(r) for r in rows]


def users(session: Session) -> list[dict]:
    """Collected profiles with their stored scrobble count (and the site's total for coverage), and
    their first and last stored play (min/max on ``ix_scrobbles_user_played``)."""
    stored = (select(func.count()).select_from(Scrobble).where(Scrobble.user_id == User.id)
              .correlate(User).scalar_subquery())
    first = (select(func.min(Scrobble.played_at)).where(Scrobble.user_id == User.id)
             .correlate(User).scalar_subquery())
    last = (select(func.max(Scrobble.played_at)).where(Scrobble.user_id == User.id)
            .correlate(User).scalar_subquery())
    rows = session.execute(select(User.username, User.total_scrobbles, User.last_collected_at,
                                  stored.label("stored_scrobbles"), first.label("first_played_at"),
                                  last.label("last_played_at")).order_by(User.username_key))
    return [dict(r._mapping) for r in rows]


def events_since(session: Session, after_id: int | None, run_id: int | None = None,
                 min_level: str | None = None, limit: int = 200) -> list[dict]:
    """Events with an id above ``after_id``, oldest first (``after_id=None``: the newest ``limit``).
    ``min_level`` keeps that level and above (debug < info < warning < error)."""
    stmt = select(CollectionEvent)
    if run_id is not None:
        stmt = stmt.where(CollectionEvent.run_id == run_id)
    if min_level is not None:
        if min_level not in LEVELS:
            raise ValueError(f"min_level must be one of {LEVELS}")
        stmt = stmt.where(CollectionEvent.level.in_(LEVELS[LEVELS.index(min_level):]))
    if after_id is None:
        rows = list(session.scalars(stmt.order_by(CollectionEvent.id.desc()).limit(limit)))[::-1]
    else:
        rows = session.scalars(stmt.where(CollectionEvent.id > after_id).order_by(CollectionEvent.id.asc())
                               .limit(limit))
    return [{"id": e.id, "run_id": e.run_id, "at": e.at, "level": e.level, "kind": e.kind, "step": e.step,
             "url": e.url, "message": e.message, "data": e.data} for e in rows]
