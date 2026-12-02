"""Consistency checks over stored data (``lastfm-scrape audit``).

Constraints catch most bad writes; these checks cover what the scrobble identity and
de-duplication rely on but a constraint can't express: minute-aligned times, repeat
numbering, the sync watermark, name normalization and track/artist agreement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from lastfm_scraper.db.models import Album, Artist, ChartEntry, Scrobble, Tag, Track, User
from lastfm_scraper.ingest.normalize import name_key

@dataclass
class Finding:
    check: str
    severity: str            # "error" (data is wrong) | "warning" (suspicious) | "ok"
    count: int = 0
    detail: str = ""
    sample: list = field(default_factory=list)


def _count(s: Session, stmt) -> int:
    return s.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def run_audit(engine: Engine, session: Session, sample: int = 5) -> list[Finding]:
    out: list[Finding] = []

    def check(name: str, severity: str, stmt, detail: str) -> None:
        n = _count(session, stmt)
        rows = [tuple(r) for r in session.execute(stmt.limit(sample))] if n else []
        out.append(Finding(name, severity if n else "ok", n, detail if n else "", rows))

    # --- engine-level integrity ----------------------------------------------------
    with engine.connect() as conn:
        fk = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
        out.append(Finding("foreign_keys", "error" if fk else "ok", len(fk),
                           "rows referencing missing parents" if fk else "", [tuple(r) for r in fk[:sample]]))
        integrity = [r[0] for r in conn.execute(text("PRAGMA integrity_check")).fetchall()]
        bad = [r for r in integrity if r != "ok"]
        out.append(Finding("sqlite_integrity", "error" if bad else "ok", len(bad), "; ".join(bad[:sample])))

    # --- scrobbles -------------------------------------------------------------
    # strftime: SQLite stores datetimes as text (the app targets SQLite).
    check("scrobble_minute_precision", "error",
          select(Scrobble.id, Scrobble.played_at).where(func.strftime("%S", Scrobble.played_at) != "00"),
          "played_at must be truncated to the minute (identity key)")
    check("scrobble_exact_time_mismatch", "error",
          select(Scrobble.id, Scrobble.played_at, Scrobble.played_at_exact).where(
              Scrobble.played_at_exact.isnot(None),
              func.strftime("%Y-%m-%d %H:%M", Scrobble.played_at_exact)
              != func.strftime("%Y-%m-%d %H:%M", Scrobble.played_at)),
          "played_at_exact must fall inside its played_at minute")
    groups = (select(Scrobble.user_id, Scrobble.track_id, Scrobble.played_at,
                     func.count().label("n"), func.max(Scrobble.seq).label("max_seq"))
              .group_by(Scrobble.user_id, Scrobble.track_id, Scrobble.played_at).subquery())
    check("scrobble_seq_gaps", "warning",
          select(groups.c.user_id, groups.c.track_id, groups.c.played_at, groups.c.n, groups.c.max_seq)
          .where(groups.c.max_seq != groups.c.n - 1),
          "repeat numbering (seq) should be 0..n-1 within a (track, minute)")
    newest = (select(Scrobble.user_id, func.max(Scrobble.played_at).label("newest"))
              .group_by(Scrobble.user_id).subquery())
    check("sync_watermark_ahead_of_data", "error",
          select(User.username, User.scrobbles_synced_through, newest.c.newest)
          .join(newest, newest.c.user_id == User.id, isouter=True)
          .where(User.scrobbles_synced_through.isnot(None),
                 (newest.c.newest.is_(None)) | (User.scrobbles_synced_through > newest.c.newest)),
          "the sync watermark claims plays that aren't stored")

    # --- catalog relationships ------------------------------------------------------
    check("chart_track_artist_mismatch", "error",
          select(ChartEntry.id, ChartEntry.artist_id, Track.artist_id)
          .join(Track, ChartEntry.track_id == Track.id).where(Track.artist_id != ChartEntry.artist_id),
          "a chart entry's artist must be its track's artist")
    for model, label in ((Artist, "artists"), (Album, "albums"), (Track, "tracks"), (Tag, "tags")):
        drift = [(o.id, o.name) for o in session.scalars(select(model)) if o.name_key != name_key(o.name)]
        out.append(Finding(f"{label}_name_key", "error" if drift else "ok", len(drift),
                           "name_key doesn't match the normalized name" if drift else "", drift[:sample]))
    return out


def has_errors(findings: list[Finding]) -> bool:
    return any(f.severity == "error" for f in findings)
