"""Name normalization and get-or-create helpers for the shared music catalog."""

from __future__ import annotations

import dataclasses
import unicodedata
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from lastfm_scraper.db import Album, Artist, Tag, Track
from lastfm_scraper.scraper.parsers.common import abs_url, parse_music_url
from lastfm_scraper.scraper.parsers.types import ChartRow


def name_key(name: str) -> str:
    """Case/width/whitespace-insensitive identity key: 'The  Beatles' == 'the beatles'."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def to_utc(dt: datetime | None) -> datetime | None:
    """Aware UTC datetime. Naive values (page timezone unknown) are assumed to be UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def to_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def jsonable(value: Any) -> Any:
    """Dataclasses/datetimes -> JSON-safe structures (for JSON columns and exports)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return jsonable(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


class Catalog:
    """Get-or-create for artists/albums/tracks/tags with a per-session identity cache."""

    def __init__(self, session: Session) -> None:
        self.s = session
        self._artists: dict[str, Artist] = {}
        self._albums: dict[tuple[int, str], Album] = {}
        self._tracks: dict[tuple[int, str], Track] = {}
        self._tags: dict[str, Tag] = {}

    def artist(self, name: str, url: str | None = None, image_url: str | None = None) -> Artist:
        key = name_key(name)
        obj = self._artists.get(key)
        if obj is None:
            obj = self.s.scalar(select(Artist).where(Artist.name_key == key))
            if obj is None:
                obj = Artist(name=name, name_key=key, url=url or abs_url(f"/music/{_q(name)}"))
                self.s.add(obj)
                self.s.flush()
            self._artists[key] = obj
        if image_url and not obj.image_url:
            obj.image_url = image_url
        if url and not obj.url:
            obj.url = url
        return obj

    def album(self, artist: Artist, name: str, url: str | None = None, image_url: str | None = None) -> Album:
        key = (artist.id, name_key(name))
        obj = self._albums.get(key)
        if obj is None:
            obj = self.s.scalar(select(Album).where(Album.artist_id == artist.id, Album.name_key == key[1]))
            if obj is None:
                obj = Album(artist_id=artist.id, name=name, name_key=key[1], url=url)
                self.s.add(obj)
                self.s.flush()
            self._albums[key] = obj
        if image_url and not obj.image_url:
            obj.image_url = image_url
        if url and not obj.url:
            obj.url = url
        return obj

    def track(self, artist: Artist, name: str, url: str | None = None) -> Track:
        key = (artist.id, name_key(name))
        obj = self._tracks.get(key)
        if obj is None:
            obj = self.s.scalar(select(Track).where(Track.artist_id == artist.id, Track.name_key == key[1]))
            if obj is None:
                obj = Track(artist_id=artist.id, name=name, name_key=key[1], url=url)
                self.s.add(obj)
                self.s.flush()
            self._tracks[key] = obj
        if url and not obj.url:
            obj.url = url
        return obj

    def tag(self, name: str, url: str | None = None) -> Tag:
        key = name_key(name)
        obj = self._tags.get(key)
        if obj is None:
            obj = self.s.scalar(select(Tag).where(Tag.name_key == key))
            if obj is None:
                obj = Tag(name=name, name_key=key, url=url)
                self.s.add(obj)
                self.s.flush()
            self._tags[key] = obj
        return obj

    # -- chart rows ---------------------------------------------------------

    def row_artist(self, row: ChartRow) -> Artist | None:
        if row.kind == "artist":
            return self.artist(row.name, row.url, row.image_url)
        name = row.artist or (p.artist if (p := parse_music_url(row.url)) else None)
        return self.artist(name, row.artist_url) if name else None

    def row_track(self, row: ChartRow) -> Track | None:
        artist = self.row_artist(row)
        if artist is None or row.kind != "track":
            return None
        return self.track(artist, row.name, row.url)

    def row_album(self, row: ChartRow) -> Album | None:
        """The album of an album row, or the album shown next to a track row.

        The album's artist is taken from the album URL: compilations live under
        "Various Artists" even when the track's artist is someone else."""
        if row.kind == "album":
            artist = self.row_artist(row)
            return self.album(artist, row.name, row.url, row.image_url) if artist else None
        if row.kind == "track" and row.album_url:
            path = parse_music_url(row.album_url)
            if path and path.album:
                artist = self.artist(path.artist)
                return self.album(artist, row.album or path.album, row.album_url, row.image_url)
        return None


def _q(name: str) -> str:
    from urllib.parse import quote_plus

    return quote_plus(name)
