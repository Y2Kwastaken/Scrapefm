"""Plain dataclasses returned by the parsers (independent of the DB layer)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

from lastfm_scraper.scraper.parsers.common import Pagination


@dataclass
class ChartRow:
    """One row of a Last.fm 'chartlist' table (scrobbles, loved tracks, top charts)."""

    kind: str                          # "track" | "album" | "artist"
    name: str                          # track/album/artist name
    url: str | None = None
    artist: str | None = None          # for tracks/albums
    artist_url: str | None = None
    album: str | None = None           # for tracks, when the row shows cover art
    album_url: str | None = None
    image_url: str | None = None
    rank: int | None = None            # top charts
    count: int | None = None           # scrobble count in top charts
    loved: bool | None = None
    timestamp: datetime | None = None  # scrobble / loved time (UTC if the page timezone is known)
    timestamp_text: str | None = None  # raw tooltip text, kept for debugging
    timestamp_exact: bool = False      # True when taken from data-timestamp (seconds), else minute precision
    now_playing: bool = False
    scrobble_id: str | None = None     # data-edit-scrobble-id (only meaningful within one page)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChartPage:
    """A paginated chartlist page: library scrobbles, loved tracks, top artists/albums/tracks."""

    username: str | None
    rows: list[ChartRow]
    pagination: Pagination
    metadata: dict[str, str] = field(default_factory=dict)   # raw header stats
    total: int | None = None                                 # e.g. total scrobbles / loved tracks
    date_from: datetime | None = None
    date_to: datetime | None = None
    date_preset: str | None = None
    timezone: str | None = None
