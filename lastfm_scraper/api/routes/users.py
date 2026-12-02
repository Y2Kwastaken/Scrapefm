"""Users and their profile history."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from lastfm_scraper.api.deps import RangeDep, SessionDep, UserDep
from lastfm_scraper.api.query import PageParams, page_params, paginate
from lastfm_scraper.api.schemas import NOT_FOUND, Page, ProfileSnapshotOut, UserDetail, UserSummary
from lastfm_scraper.api.services import _aware
from lastfm_scraper.collector.manager import _run_summary
from lastfm_scraper.db import (
    ChartSnapshot,
    CollectionRun,
    ListeningReport,
    LovedTrack,
    ProfileSnapshot,
    Scrobble,
    Track,
    User,
    UserTag,
)

router = APIRouter(prefix="/users", tags=["users"])
_404 = NOT_FOUND


@router.get("", response_model=Page[UserSummary], summary="List collected users")
def list_users(session: SessionDep, params: Annotated[PageParams, Depends(page_params)]):
    rows, env = paginate(session, select(User).order_by(User.username_key), params)
    return {"items": rows, **env}


@router.get("/{username}", response_model=UserDetail, summary="Profile, stored totals and latest run",
            responses=_404)
def get_user_detail(user: UserDep, session: SessionDep):
    uid = user.id

    def count(stmt):
        return session.scalar(stmt) or 0

    first, last = session.execute(select(func.min(Scrobble.played_at), func.max(Scrobble.played_at))
                                  .where(Scrobble.user_id == uid)).one()
    scrobbles = count(select(func.count(Scrobble.id)).where(Scrobble.user_id == uid))
    stored = {
        "scrobbles": scrobbles,
        "artists": count(select(func.count(func.distinct(Track.artist_id))).select_from(Scrobble)
                         .join(Track, Track.id == Scrobble.track_id).where(Scrobble.user_id == uid)),
        "albums": count(select(func.count(func.distinct(Scrobble.album_id))).where(Scrobble.user_id == uid)),
        "tracks": count(select(func.count(func.distinct(Scrobble.track_id))).where(Scrobble.user_id == uid)),
        "loved": count(select(func.count(LovedTrack.id)).where(LovedTrack.user_id == uid,
                                                               LovedTrack.removed_at.is_(None))),
        "chart_snapshots": count(select(func.count(ChartSnapshot.id)).where(ChartSnapshot.user_id == uid)),
        "reports": count(select(func.count(ListeningReport.id)).where(ListeningReport.user_id == uid)),
        "tags": count(select(func.count(UserTag.id)).where(UserTag.user_id == uid, UserTag.removed_at.is_(None))),
        "first_scrobble_at": _aware(first),
        "last_scrobble_at": _aware(last),
        "coverage_pct": round(100 * scrobbles / user.total_scrobbles, 2) if user.total_scrobbles else None,
    }
    run = session.scalars(select(CollectionRun).where(CollectionRun.user_id == uid)
                          .order_by(CollectionRun.id.desc())).first()
    return {**UserSummary.model_validate(user).model_dump(), "stored": stored,
            "latest_run": _run_summary(run) if run else None}


@router.get("/{username}/profile-history", response_model=Page[ProfileSnapshotOut],
            summary="Every captured profile snapshot (totals over time)", responses=_404)
def profile_history(user: UserDep, session: SessionDep, rng: RangeDep,
                    params: Annotated[PageParams, Depends(page_params)],
                    order: str = Query("desc", pattern="^(asc|desc)$", description="by capture time")):
    stmt = rng.apply(select(ProfileSnapshot).where(ProfileSnapshot.user_id == user.id), ProfileSnapshot.captured_at)
    col = ProfileSnapshot.captured_at
    rows, env = paginate(session, stmt.order_by(col.asc() if order == "asc" else col.desc()), params)
    return {"items": rows, **env}
