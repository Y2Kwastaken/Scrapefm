"""Shared query helpers: date bounds, sorting, pagination."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from fastapi import HTTPException, Query
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from lastfm_scraper.scraper.parsers.common import zone

MAX_PAGE_SIZE = 500


def user_tz(name: str | None) -> tzinfo:
    """The user's Last.fm timezone, UTC when unknown."""
    return zone(name) or timezone.utc


def parse_bound(value: str | None, *, end: bool, tz: tzinfo = timezone.utc, param: str = "from") -> datetime | None:
    """Parse a ``from``/``to`` query value into an aware UTC datetime.

    * ``2024-05-01``           – a calendar day in the user's timezone; ``to`` is inclusive
                                 (becomes the next local midnight, used as an exclusive bound)
    * ``2024-05-01T13:00:00``  – naive: user's timezone; with offset/Z: as given
    * ``1714521600``           – Unix epoch seconds
    """
    if value is None or value == "":
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"\d{9,11}", value):
            return datetime.fromtimestamp(int(value), tz=timezone.utc)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            d = date.fromisoformat(value) + (timedelta(days=1) if end else timedelta())
            return datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc)
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"invalid '{param}' value {value!r}: use YYYY-MM-DD, ISO 8601 or epoch seconds") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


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


def date_range(raw_from: str | None, raw_to: str | None, tz: tzinfo) -> DateRange:
    r = DateRange(parse_bound(raw_from, end=False, tz=tz, param="from"),
                  parse_bound(raw_to, end=True, tz=tz, param="to"))
    if r.start and r.end and r.start >= r.end:
        raise HTTPException(422, "'from' must be before 'to'")
    return r


def order_by(stmt: Select, sort: str, allowed: dict[str, Any]) -> Select:
    """``sort=-scrobbles,name`` -> ORDER BY scrobbles DESC, name ASC (only whitelisted keys)."""
    clauses = []
    for part in [p.strip() for p in sort.split(",") if p.strip()]:
        desc = part.startswith("-")
        key = part.lstrip("+-")
        if key not in allowed:
            raise HTTPException(422, f"cannot sort by {key!r}; choose from {sorted(allowed)}")
        col = allowed[key]
        clauses.append(col.desc() if desc else col.asc())
    return stmt.order_by(*clauses) if clauses else stmt


@dataclass
class PageParams:
    page: int
    page_size: int


def page_params(page: int = Query(1, ge=1, description="1-based page number"),
                page_size: int = Query(50, ge=1, le=MAX_PAGE_SIZE, description="items per page")) -> PageParams:
    return PageParams(page, page_size)


def paginate(session: Session, stmt: Select, params: PageParams, *, scalars: bool = True) -> tuple[list, dict]:
    """Run ``stmt`` for one page; returns (rows, envelope-without-items)."""
    total = session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    page_stmt = stmt.limit(params.page_size).offset((params.page - 1) * params.page_size)
    rows = list(session.scalars(page_stmt).unique()) if scalars else list(session.execute(page_stmt))
    return rows, {"page": params.page, "page_size": params.page_size, "total": total,
                  "pages": max(1, math.ceil(total / params.page_size))}
