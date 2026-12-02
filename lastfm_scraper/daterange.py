"""Date bounds for queries, shared by the API and the desktop app (no FastAPI import here)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo

from sqlalchemy import Select

from lastfm_scraper.scraper.parsers.common import zone


def user_tz(name: str | None) -> tzinfo:
    """The user's Last.fm timezone, UTC when unknown."""
    return zone(name) or timezone.utc


@dataclass
class DateRange:
    start: datetime | None
    end: datetime | None   # exclusive

    def apply(self, stmt: Select, column) -> Select:
        if self.start is not None:
            stmt = stmt.where(column >= self.start)
        if self.end is not None:
            stmt = stmt.where(column < self.end)
        return stmt
