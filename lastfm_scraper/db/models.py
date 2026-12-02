"""SQLAlchemy models.

Catalog (shared across users): Artist -> Album / Track, identified by a case- and
whitespace-insensitive ``name_key``. An album belongs to the artist in its URL, which
can differ from the track's artist ("Various Artists" compilations).

History is append-only where the site's data is:
* ``Scrobble`` rows are never updated or deleted by ingestion.
* ``ProfileSnapshot`` / ``ChartSnapshot`` keep every capture.
* ``LovedTrack`` / ``UserTag`` keep removed entries (``removed_at``) instead of deleting.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from lastfm_scraper.db.base import Base, utcnow

NAME = String(512)
URL = String(1024)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- users

class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    username_key: Mapped[str] = mapped_column(String(64), unique=True)   # lower-cased
    display_name: Mapped[str | None] = mapped_column(String(256))
    url: Mapped[str | None] = mapped_column(URL)
    avatar_url: Mapped[str | None] = mapped_column(URL)
    scrobbling_since: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(32))
    timezone: Mapped[str | None] = mapped_column(String(64))
    total_scrobbles: Mapped[int | None] = mapped_column(Integer)
    total_artists: Mapped[int | None] = mapped_column(Integer)
    total_loved: Mapped[int | None] = mapped_column(Integer)
    last_profile_at: Mapped[datetime | None] = mapped_column()
    last_collected_at: Mapped[datetime | None] = mapped_column()
    # Every play up to this instant is stored (set when a scrobbles step completes). Incremental
    # runs read down to here, not to the newest stored play, which may come from an unfinished run.
    scrobbles_synced_through: Mapped[datetime | None] = mapped_column()

    snapshots: Mapped[list[ProfileSnapshot]] = relationship(back_populates="user", cascade="all, delete-orphan",
                                                            order_by="ProfileSnapshot.captured_at")
    scrobbles: Mapped[list[Scrobble]] = relationship(back_populates="user", cascade="all, delete-orphan",
                                                     lazy="raise", passive_deletes=True)
    loved: Mapped[list[LovedTrack]] = relationship(back_populates="user", cascade="all, delete-orphan",
                                                   lazy="raise", passive_deletes=True)
    runs: Mapped[list[CollectionRun]] = relationship(back_populates="user", cascade="all, delete-orphan",
                                                     lazy="raise", passive_deletes=True)


class ProfileSnapshot(Base):
    __tablename__ = "profile_snapshots"
    __table_args__ = (Index("ix_profile_snapshots_user_captured", "user_id", "captured_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("collection_runs.id", ondelete="SET NULL"))
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    scrobbles: Mapped[int | None] = mapped_column(Integer)
    artists: Mapped[int | None] = mapped_column(Integer)
    loved_tracks: Mapped[int | None] = mapped_column(Integer)
    display_name: Mapped[str | None] = mapped_column(String(256))
    avatar_url: Mapped[str | None] = mapped_column(URL)
    metadata_json: Mapped[dict | None] = mapped_column("metadata")

    user: Mapped[User] = relationship(back_populates="snapshots")


# --------------------------------------------------------------------------- catalog

class Artist(TimestampMixin, Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(NAME)
    name_key: Mapped[str] = mapped_column(NAME, unique=True)
    url: Mapped[str | None] = mapped_column(URL)
    image_url: Mapped[str | None] = mapped_column(URL)

    albums: Mapped[list[Album]] = relationship(back_populates="artist", lazy="raise", passive_deletes=True)
    tracks: Mapped[list[Track]] = relationship(back_populates="artist", lazy="raise", passive_deletes=True)


class Album(TimestampMixin, Base):
    __tablename__ = "albums"
    __table_args__ = (UniqueConstraint("artist_id", "name_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(NAME)
    name_key: Mapped[str] = mapped_column(NAME)
    url: Mapped[str | None] = mapped_column(URL)
    image_url: Mapped[str | None] = mapped_column(URL)

    artist: Mapped[Artist] = relationship(back_populates="albums", lazy="joined")


class Track(TimestampMixin, Base):
    __tablename__ = "tracks"
    __table_args__ = (UniqueConstraint("artist_id", "name_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(NAME)
    name_key: Mapped[str] = mapped_column(NAME)
    url: Mapped[str | None] = mapped_column(URL)

    artist: Mapped[Artist] = relationship(back_populates="tracks", lazy="joined")


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(256))
    name_key: Mapped[str] = mapped_column(String(256), unique=True)
    url: Mapped[str | None] = mapped_column(URL)


# --------------------------------------------------------------------------- listening data

class Scrobble(Base):
    """One play. ``played_at`` is truncated to the minute (the library's precision) so the
    same play seen on the profile (exact seconds) and in the library (minutes) is one row;
    the exact time is kept in ``played_at_exact`` when known. ``seq`` distinguishes
    genuine repeats of the same track within the same minute."""

    __tablename__ = "scrobbles"
    __table_args__ = (
        UniqueConstraint("user_id", "track_id", "played_at", "seq"),
        Index("ix_scrobbles_user_played", "user_id", "played_at"),
        CheckConstraint("seq >= 0", name="seq_nonnegative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="RESTRICT"), index=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id", ondelete="SET NULL"), index=True)
    played_at: Mapped[datetime] = mapped_column()
    played_at_exact: Mapped[datetime | None] = mapped_column()
    seq: Mapped[int] = mapped_column(Integer, default=0)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("collection_runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    user: Mapped[User] = relationship(back_populates="scrobbles")
    track: Mapped[Track] = relationship(lazy="joined")
    album: Mapped[Album | None] = relationship(lazy="joined")


class LovedTrack(Base):
    """A love event. Unloving sets ``removed_at``; loving again later adds a new row."""

    __tablename__ = "loved_tracks"
    __table_args__ = (UniqueConstraint("user_id", "track_id", "loved_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="RESTRICT"), index=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id", ondelete="SET NULL"))
    loved_at: Mapped[datetime] = mapped_column()
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column()

    user: Mapped[User] = relationship(back_populates="loved")
    track: Mapped[Track] = relationship(lazy="joined")
    album: Mapped[Album | None] = relationship(lazy="joined")


class UserTag(Base):
    __tablename__ = "user_tags"
    __table_args__ = (UniqueConstraint("user_id", "tag_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"))
    count: Mapped[int | None] = mapped_column(Integer)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column()

    tag: Mapped[Tag] = relationship(lazy="joined")


class ChartSnapshot(Base):
    """A top artists/albums/tracks chart as shown at ``captured_at`` for a period."""

    __tablename__ = "chart_snapshots"
    __table_args__ = (
        Index("ix_chart_snapshots_lookup", "user_id", "kind", "period", "captured_at"),
        CheckConstraint("kind IN ('artists', 'albums', 'tracks')", name="kind_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("collection_runs.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16))             # artists | albums | tracks
    period: Mapped[str] = mapped_column(String(32))           # LAST_7_DAYS ... ALL, or CUSTOM
    date_from: Mapped[datetime | None] = mapped_column()
    date_to: Mapped[datetime | None] = mapped_column()
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    total_items: Mapped[int | None] = mapped_column(Integer)
    total_pages: Mapped[int | None] = mapped_column(Integer)
    pages_collected: Mapped[int] = mapped_column(Integer, default=0)
    complete: Mapped[bool] = mapped_column(Boolean, default=False)

    entries: Mapped[list[ChartEntry]] = relationship(back_populates="snapshot", cascade="all, delete-orphan",
                                                     order_by="ChartEntry.rank")


class ChartEntry(Base):
    __tablename__ = "chart_entries"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "rank"),
        CheckConstraint("rank >= 1", name="rank_positive"),
        CheckConstraint("scrobbles IS NULL OR scrobbles >= 0", name="scrobbles_nonnegative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("chart_snapshots.id", ondelete="CASCADE"))
    rank: Mapped[int] = mapped_column(Integer)
    scrobbles: Mapped[int | None] = mapped_column(Integer)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="RESTRICT"), index=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("albums.id", ondelete="RESTRICT"))
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id", ondelete="RESTRICT"))

    snapshot: Mapped[ChartSnapshot] = relationship(back_populates="entries")
    artist: Mapped[Artist] = relationship(lazy="joined")
    album: Mapped[Album | None] = relationship(lazy="joined")
    track: Mapped[Track | None] = relationship(lazy="joined")


class ListeningReport(Base):
    """Weekly/monthly/yearly listening report. Re-captures of the same period update in place."""

    __tablename__ = "listening_reports"
    __table_args__ = (
        UniqueConstraint("user_id", "period", "start"),
        CheckConstraint("period IN ('week', 'month', 'year')", name="period_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    period: Mapped[str] = mapped_column(String(16))           # week | month | year
    start: Mapped[datetime] = mapped_column()
    end: Mapped[datetime | None] = mapped_column()
    title: Mapped[str | None] = mapped_column(String(128))
    scrobbles: Mapped[int | None] = mapped_column(Integer)
    scrobbles_change_pct: Mapped[float | None] = mapped_column(Float)
    data: Mapped[dict] = mapped_column()
    first_captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)


# --------------------------------------------------------------------------- collection bookkeeping

class CollectionRun(Base):
    """One full or incremental collection. ``checkpoint`` lets a paused/stopped run resume."""

    __tablename__ = "collection_runs"
    __table_args__ = (
        Index("ix_collection_runs_user_status", "user_id", "status"),
        CheckConstraint("status IN ('pending', 'running', 'paused', 'stopped', 'completed', 'failed')",
                        name="status_valid"),
        CheckConstraint("mode IN ('full', 'incremental')", name="mode_valid"),
        CheckConstraint("pages_fetched >= 0", name="pages_nonnegative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String(16))             # full | incremental
    status: Mapped[str] = mapped_column(String(16), default="pending")
    steps: Mapped[list] = mapped_column()
    current_step: Mapped[str | None] = mapped_column(String(32))
    checkpoint: Mapped[dict] = mapped_column(default=dict)
    stats: Mapped[dict] = mapped_column(default=dict)
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0)
    pause_reason: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column()
    finished_at: Mapped[datetime | None] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="runs", lazy="joined")
    events: Mapped[list[CollectionEvent]] = relationship(back_populates="run", cascade="all, delete-orphan",
                                                         lazy="raise", passive_deletes=True)


class CollectionEvent(Base):
    __tablename__ = "collection_events"
    __table_args__ = (
        Index("ix_collection_events_run_at", "run_id", "at"),
        CheckConstraint("level IN ('debug', 'info', 'warning', 'error')", name="level_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("collection_runs.id", ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(default=utcnow)
    level: Mapped[str] = mapped_column(String(8), default="info")   # debug | info | warning | error
    kind: Mapped[str] = mapped_column(String(32), index=True)       # page | step | captcha | blocked | ...
    step: Mapped[str | None] = mapped_column(String(32))
    url: Mapped[str | None] = mapped_column(URL)
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column()

    run: Mapped[CollectionRun | None] = relationship(back_populates="events")
