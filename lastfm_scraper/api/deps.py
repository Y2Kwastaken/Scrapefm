"""FastAPI dependencies."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Path, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from lastfm_scraper.api.query import DateRange, date_range, user_tz
from lastfm_scraper.collector import CollectionManager
from lastfm_scraper.db import User


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_manager(request: Request) -> CollectionManager:
    manager = request.app.state.manager
    if manager is None:
        raise HTTPException(503, "collection is disabled in this server")
    return manager


SessionDep = Annotated[Session, Depends(get_session)]


def get_user(session: SessionDep, username: str = Path(..., description="Last.fm username")) -> User:
    user = session.scalar(select(User).where(User.username_key == username.lower()))
    if user is None:
        raise HTTPException(404, f"unknown user {username!r} (not collected yet)")
    return user


UserDep = Annotated[User, Depends(get_user)]


def get_range(user: UserDep,
              from_: str | None = Query(None, alias="from",
                                        description="start: YYYY-MM-DD (user's timezone), ISO 8601 or epoch"),
              to: str | None = Query(None, description="end (inclusive day, or exclusive instant)")) -> DateRange:
    return date_range(from_, to, user_tz(user.timezone))


RangeDep = Annotated[DateRange, Depends(get_range)]
