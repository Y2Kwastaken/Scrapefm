"""Turn parser output into database rows.

Every method is idempotent: re-ingesting the same page changes nothing except
"last seen" bookkeeping, so a collection can be interrupted and resumed anywhere.
The caller owns the transaction (``session.commit()``).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lastfm_scraper.db import (
    ChartEntry,
    ChartSnapshot,
    ListeningReport,
    LovedTrack,
    ProfileSnapshot,
    Scrobble,
    User,
    UserTag,
    utcnow,
)
from lastfm_scraper.ingest.normalize import Catalog, jsonable, to_minute, to_utc
from lastfm_scraper.scraper.parsers import ChartPage, ChartRow, UserProfile
from lastfm_scraper.scraper.parsers import ListeningReport as ParsedReport
from lastfm_scraper.scraper.parsers.tags import UserTag as ParsedTag

log = logging.getLogger(__name__)


@dataclass
class IngestResult:
    inserted: int = 0
    existing: int = 0
    skipped: int = 0
    oldest: datetime | None = None      # oldest timestamp seen in the batch
    newest: datetime | None = None
    ids: set[int] = field(default_factory=set)
    rows: int = 0                        # timestamped track rows on the page (what the site's total counts)
    # Plays per (track_id, minute) at the page's oldest minute: they may continue on the next page.
    tail: dict[tuple[int, datetime], int] = field(default_factory=dict)


class Ingestor:
    def __init__(self, session: Session) -> None:
        self.s = session
        self.catalog = Catalog(session)

    # ------------------------------------------------------------------ users

    def get_or_create_user(self, username: str) -> User:
        key = username.lower()
        user = self.s.scalar(select(User).where(User.username_key == key))
        if user is None:
            user = User(username=username, username_key=key)
            self.s.add(user)
            self.s.flush()
        return user

    def ingest_profile(self, profile: UserProfile, run_id: int | None = None,
                       captured_at: datetime | None = None) -> tuple[User, IngestResult]:
        """Update the user, add a profile snapshot, and store the recent scrobbles shown on it."""
        user = self.get_or_create_user(profile.username)
        now = to_utc(captured_at) or utcnow()
        user.username = profile.username
        for attr, value in (("display_name", profile.display_name), ("url", profile.url),
                            ("avatar_url", profile.avatar_url), ("scrobbling_since", profile.scrobbling_since),
                            ("status", profile.status), ("timezone", profile.timezone),
                            ("total_scrobbles", profile.scrobbles), ("total_artists", profile.artists),
                            ("total_loved", profile.loved_tracks)):
            if value is not None or attr == "status":
                setattr(user, attr, value)
        user.last_profile_at = now
        self.s.add(ProfileSnapshot(
            user_id=user.id, run_id=run_id, captured_at=now, scrobbles=profile.scrobbles,
            artists=profile.artists, loved_tracks=profile.loved_tracks, display_name=profile.display_name,
            avatar_url=profile.avatar_url, metadata_json=profile.metadata or None,
        ))
        result = self.ingest_scrobbles(user, profile.recent_tracks, run_id=run_id)
        return user, result

    # ------------------------------------------------------------------ scrobbles

    def ingest_scrobbles(self, user: User, rows: Iterable[ChartRow], run_id: int | None = None,
                         carry: dict[tuple[int, datetime], int] | None = None) -> IngestResult:
        """Insert new scrobbles from one page (newest first), skipping ones already stored.

        Identity is (track, minute, seq). n identical (track, minute) rows are n genuine plays;
        if the database already has m of them, n - m are inserted. So a row seen again
        because the list shifted (a new play pushed it onto the next page) is not a new play.

        ``carry`` (the previous page's ``result.tail``) handles the opposite case: repeats of
        one minute split by a page boundary. Their counts are added to this page's, so a
        1 + 1 split stores 2 plays. Pass it only when the list did not shift between the two
        pages (the caller checks the page totals); otherwise the conservative rule applies.
        """
        result = IngestResult()
        groups: Counter[tuple[int, datetime]] = Counter()
        meta: dict[tuple[int, datetime], tuple[int | None, datetime | None]] = {}
        for row in rows:
            if row.now_playing or row.timestamp is None or row.kind != "track":
                result.skipped += 1
                continue
            track = self.catalog.row_track(row)
            if track is None:
                result.skipped += 1
                continue
            album = self.catalog.row_album(row)
            ts = to_utc(row.timestamp)
            key = (track.id, to_minute(ts))
            groups[key] += 1
            exact = ts if row.timestamp_exact else None
            prev = meta.get(key)
            meta[key] = (album.id if album else (prev[0] if prev else None), exact or (prev[1] if prev else None))
            result.oldest = min(result.oldest, ts) if result.oldest else ts
            result.newest = max(result.newest, ts) if result.newest else ts
            result.rows += 1
        if not groups:
            return result
        for key, n in (carry or {}).items():
            if key in groups:
                groups[key] += n
        boundary = min(k[1] for k in groups)
        result.tail = {k: n for k, n in groups.items() if k[1] == boundary}

        minutes = {k[1] for k in groups}
        existing: dict[tuple[int, datetime], list[Scrobble]] = {}
        for sc in self.s.scalars(select(Scrobble).where(Scrobble.user_id == user.id,
                                                        Scrobble.played_at.in_(minutes))):
            existing.setdefault((sc.track_id, sc.played_at), []).append(sc)

        for key, n in groups.items():
            have = existing.get(key, [])
            album_id, exact = meta[key]
            for sc in have:
                if exact is not None and sc.played_at_exact is None and sc.seq == 0:
                    sc.played_at_exact = exact
                if album_id is not None and sc.album_id is None:
                    sc.album_id = album_id
            result.existing += min(n, len(have))
            next_seq = max((sc.seq for sc in have), default=-1) + 1
            for i in range(n - len(have)):
                sc = Scrobble(user_id=user.id, track_id=key[0], album_id=album_id, played_at=key[1],
                              played_at_exact=exact if not have and i == 0 else None,
                              seq=next_seq + i, run_id=run_id)
                self.s.add(sc)
                result.inserted += 1
        self.s.flush()
        return result

    def scrobble_count(self, user: User) -> int:
        return self.s.scalar(select(func.count(Scrobble.id)).where(Scrobble.user_id == user.id)) or 0

    # ------------------------------------------------------------------ loved tracks

    def ingest_loved(self, user: User, rows: Iterable[ChartRow]) -> IngestResult:
        """Upsert love events from one page; ``result.ids`` are the LovedTrack ids seen."""
        result = IngestResult()
        now = utcnow()
        for row in rows:
            track = self.catalog.row_track(row)
            if track is None or row.timestamp is None:
                result.skipped += 1
                continue
            album = self.catalog.row_album(row)
            loved_at = to_minute(to_utc(row.timestamp))
            obj = self.s.scalar(select(LovedTrack).where(LovedTrack.user_id == user.id,
                                                         LovedTrack.track_id == track.id,
                                                         LovedTrack.loved_at == loved_at))
            if obj is None:
                obj = LovedTrack(user_id=user.id, track_id=track.id, album_id=album.id if album else None,
                                 loved_at=loved_at, first_seen_at=now, last_seen_at=now)
                self.s.add(obj)
                self.s.flush()
                result.inserted += 1
            else:
                obj.last_seen_at = now
                obj.removed_at = None      # visible again: an earlier "removed" mark was premature
                result.existing += 1
            result.ids.add(obj.id)
        self.s.flush()
        return result

    def finalize_loved(self, user: User, seen_ids: set[int]) -> int:
        """After a *complete* scan: mark loves that are no longer listed as removed."""
        now = utcnow()
        removed = 0
        for obj in self.s.scalars(select(LovedTrack).where(LovedTrack.user_id == user.id,
                                                           LovedTrack.removed_at.is_(None))):
            if obj.id not in seen_ids:
                obj.removed_at = now
                removed += 1
        user.total_loved = len(seen_ids)
        self.s.flush()
        return removed

    # ------------------------------------------------------------------ charts

    def begin_chart(self, user: User, kind: str, period: str, run_id: int | None = None,
                    date_from: datetime | None = None, date_to: datetime | None = None,
                    captured_at: datetime | None = None) -> ChartSnapshot:
        snap = ChartSnapshot(user_id=user.id, run_id=run_id, kind=kind, period=period,
                             date_from=to_utc(date_from), date_to=to_utc(date_to),
                             captured_at=to_utc(captured_at) or utcnow())
        self.s.add(snap)
        self.s.flush()
        return snap

    def add_chart_page(self, snap: ChartSnapshot, page: ChartPage) -> IngestResult:
        result = IngestResult()
        taken = set(self.s.scalars(select(ChartEntry.rank).where(ChartEntry.snapshot_id == snap.id)))
        for i, row in enumerate(page.rows):
            rank = row.rank or ((page.pagination.current_page - 1) * 50 + i + 1)
            if rank in taken:
                result.existing += 1
                continue
            artist = self.catalog.row_artist(row)
            if artist is None:
                result.skipped += 1
                continue
            album = self.catalog.row_album(row) if snap.kind in ("albums", "tracks") else None
            track = self.catalog.row_track(row) if snap.kind == "tracks" else None
            self.s.add(ChartEntry(snapshot_id=snap.id, rank=rank, scrobbles=row.count, artist_id=artist.id,
                                  album_id=album.id if album else None, track_id=track.id if track else None))
            taken.add(rank)
            result.inserted += 1
        snap.pages_collected = max(snap.pages_collected or 0, page.pagination.current_page)
        snap.total_pages = page.pagination.total_pages
        if page.total is not None:
            snap.total_items = page.total
        self.s.flush()
        return result

    def finish_chart(self, snap: ChartSnapshot, complete: bool) -> None:
        snap.complete = complete
        self.s.flush()

    # ------------------------------------------------------------------ reports

    def ingest_report(self, user: User, report: ParsedReport) -> ListeningReport | None:
        if report.start is None or report.period is None:
            log.warning("Listening report without period bounds (%s); not stored", report.title)
            return None
        start = to_utc(report.start)
        obj = self.s.scalar(select(ListeningReport).where(ListeningReport.user_id == user.id,
                                                          ListeningReport.period == report.period,
                                                          ListeningReport.start == start))
        now = utcnow()
        if obj is None:
            obj = ListeningReport(user_id=user.id, period=report.period, start=start, first_captured_at=now)
            self.s.add(obj)
        obj.end = to_utc(report.end)
        obj.title = report.title
        obj.scrobbles = report.scrobbles
        obj.scrobbles_change_pct = report.scrobbles_change_pct
        obj.data = jsonable(report)
        obj.captured_at = now
        self.s.flush()
        return obj

    # ------------------------------------------------------------------ tags

    def ingest_tags(self, user: User, tags: Iterable[ParsedTag]) -> IngestResult:
        result = IngestResult()
        now = utcnow()
        for t in tags:
            tag = self.catalog.tag(t.name, t.url)
            obj = self.s.scalar(select(UserTag).where(UserTag.user_id == user.id, UserTag.tag_id == tag.id))
            if obj is None:
                obj = UserTag(user_id=user.id, tag_id=tag.id, count=t.count, first_seen_at=now, last_seen_at=now)
                self.s.add(obj)
                self.s.flush()
                result.inserted += 1
            else:
                obj.count = t.count if t.count is not None else obj.count
                obj.last_seen_at = now
                obj.removed_at = None
                result.existing += 1
            result.ids.add(obj.id)
        self.s.flush()
        return result

    def finalize_tags(self, user: User, seen_ids: set[int]) -> int:
        now = utcnow()
        removed = 0
        for obj in self.s.scalars(select(UserTag).where(UserTag.user_id == user.id, UserTag.removed_at.is_(None))):
            if obj.id not in seen_ids:
                obj.removed_at = now
                removed += 1
        self.s.flush()
        return removed
