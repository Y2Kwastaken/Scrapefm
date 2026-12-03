"""Pydantic response/request models."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from lastfm_scraper.config import USERNAME_MAX_LENGTH, USERNAME_PATTERN

T = TypeVar("T")


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorOut(BaseModel):
    """Every error response: a message, or for 422 a list of field errors."""

    detail: str | list[dict[str, Any]]


NOT_FOUND: dict = {404: {"model": ErrorOut, "description": "unknown user, or no such resource for this user"}}
FORBIDDEN: dict = {403: {"model": ErrorOut, "description": "not allowed from this client/origin (no token configured)"}}
CONFLICT: dict = {409: {"model": ErrorOut, "description": "collector busy, idle, or run not resumable"}}
COMMON: dict = {
    400: {"model": ErrorOut, "description": "Host header not allowed (LASTFM_API_ALLOWED_HOSTS)"},
    401: {"model": ErrorOut, "description": "missing or invalid bearer token (when LASTFM_API_TOKEN is set)"},
    500: {"model": ErrorOut, "description": "unexpected server error (details are logged, not returned)"},
}


class Page(BaseModel, Generic[T]):
    items: list[T]
    page: int
    page_size: int
    total: int
    pages: int


# --------------------------------------------------------------------------- catalog

class ArtistRef(ORM):
    id: int
    name: str
    url: str | None = None


class AlbumRef(ORM):
    id: int
    name: str
    url: str | None = None
    artist: ArtistRef


class TrackRef(ORM):
    id: int
    name: str
    url: str | None = None
    artist: ArtistRef


# --------------------------------------------------------------------------- users

class UserSummary(ORM):
    username: str
    display_name: str | None = None
    url: str | None = None
    avatar_url: str | None = None
    scrobbling_since: date | None = None
    status: str | None = None
    timezone: str | None = None
    total_scrobbles: int | None = Field(None, description="as reported by Last.fm at the last profile capture")
    total_artists: int | None = None
    total_loved: int | None = None
    last_profile_at: datetime | None = None
    last_collected_at: datetime | None = None


class StoredCounts(BaseModel):
    scrobbles: int
    artists: int
    albums: int
    tracks: int
    loved: int
    chart_snapshots: int
    reports: int
    tags: int
    first_scrobble_at: datetime | None
    last_scrobble_at: datetime | None
    coverage_pct: float | None = Field(None, description="stored scrobbles / Last.fm total")


class UserDetail(UserSummary):
    stored: StoredCounts
    latest_run: dict | None = None


class ProfileSnapshotOut(ORM):
    id: int
    captured_at: datetime
    scrobbles: int | None
    artists: int | None
    loved_tracks: int | None
    display_name: str | None
    avatar_url: str | None
    run_id: int | None


# --------------------------------------------------------------------------- listening data

class ScrobbleOut(ORM):
    id: int
    played_at: datetime
    played_at_exact: datetime | None = None
    track: TrackRef
    album: AlbumRef | None = None


class AggregateOut(BaseModel):
    id: int
    name: str
    url: str | None = None
    artist: str | None = None
    album: str | None = None
    scrobbles: int
    first_played: datetime | None = None
    last_played: datetime | None = None


class ArtistDetail(BaseModel):
    artist: ArtistRef
    scrobbles: int
    first_played: datetime | None
    last_played: datetime | None
    top_tracks: list[AggregateOut]
    top_albums: list[AggregateOut]


class LovedOut(ORM):
    id: int
    loved_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime
    removed_at: datetime | None
    track: TrackRef
    album: AlbumRef | None = None


class ChartEntryOut(ORM):
    rank: int
    scrobbles: int | None
    artist: ArtistRef
    album: AlbumRef | None = None
    track: TrackRef | None = None


class ChartSnapshotOut(ORM):
    id: int
    kind: str
    period: str
    captured_at: datetime
    total_items: int | None
    total_pages: int | None
    pages_collected: int
    complete: bool
    run_id: int | None


class ChartSnapshotDetail(ChartSnapshotOut):
    entries: list[ChartEntryOut]


class ReportOut(ORM):
    id: int
    period: str
    start: datetime
    end: datetime | None
    title: str | None
    scrobbles: int | None
    scrobbles_change_pct: float | None
    first_captured_at: datetime
    captured_at: datetime


class ReportDetail(ReportOut):
    data: dict[str, Any]


class TagOut(BaseModel):
    name: str
    url: str | None
    count: int | None
    first_seen_at: datetime
    last_seen_at: datetime
    removed_at: datetime | None


class SummaryOut(BaseModel):
    scrobbles: int
    artists: int
    albums: int
    tracks: int
    first_played: datetime | None
    last_played: datetime | None
    days: int | None
    daily_average: float | None


class TimelinePoint(BaseModel):
    period: str
    start: datetime
    scrobbles: int


class Timeline(BaseModel):
    bucket: str
    timezone: str
    points: list[TimelinePoint]


class HourPoint(BaseModel):
    hour: int
    scrobbles: int


# --------------------------------------------------------------------------- collection

class StartRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=USERNAME_MAX_LENGTH, pattern=USERNAME_PATTERN)
    mode: Literal["full", "incremental"] = "incremental"
    steps: list[Literal["profile", "scrobbles", "loved", "charts", "reports", "tags"]] | None = None
    resume_unfinished: bool = Field(True, description="continue a paused/stopped/failed run of the same mode")


class StartResponse(BaseModel):
    run_id: int
    resumed: bool


class RunOut(ORM):
    id: int
    mode: str
    status: str
    steps: list[str]
    current_step: str | None
    pages_fetched: int
    pause_reason: str | None
    error: str | None
    stats: dict
    checkpoint: dict
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime
    username: str | None = None


class EventOut(ORM):
    id: int
    run_id: int | None
    at: datetime
    level: str
    kind: str
    step: str | None
    url: str | None
    message: str
    data: dict | None


class CollectionStatus(BaseModel):
    running: bool                           # a collection runs, in this process or another one
    in_this_process: bool = False           # ... in this one (only such a run can be stopped here)
    other_pid: int | None = None            # ... in another process (e.g. a CLI collect or the app)
    stop_requested: bool
    run: dict | None
    last_event: dict | None
    captcha_cooldown: dict | None = None
