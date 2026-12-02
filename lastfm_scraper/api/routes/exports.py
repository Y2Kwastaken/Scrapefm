"""Streaming JSON exports: one dataset, or everything as one document."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Literal

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from lastfm_scraper.api import services as svc
from lastfm_scraper.api.deps import RangeDep, UserDep
from lastfm_scraper.api.query import DateRange, order_by
from lastfm_scraper.api.schemas import NOT_FOUND
from lastfm_scraper.db import ChartEntry, ChartSnapshot, ListeningReport, LovedTrack, ProfileSnapshot, Scrobble, User, utcnow
from lastfm_scraper.ingest import jsonable

router = APIRouter(prefix="/users/{username}/export", tags=["export"], responses=NOT_FOUND)

Dataset = Literal["scrobbles", "loved", "artists", "albums", "tracks", "charts", "reports", "tags", "profile-history"]
_CHUNK = 1000


def _scrobbles(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
    stmt = svc.scrobbles_query(user, rng).order_by(Scrobble.played_at.asc(), Scrobble.id.asc())
    # Only many-to-one eager joins here, so rows are already unique (and unique() forbids yield_per).
    for sc in s.scalars(stmt.execution_options(yield_per=_CHUNK)):
        yield {"played_at": sc.played_at, "played_at_exact": sc.played_at_exact, "artist": sc.track.artist.name,
               "track": sc.track.name, "album": sc.album.name if sc.album else None,
               "album_artist": sc.album.artist.name if sc.album else None, "track_url": sc.track.url}


def _loved(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
    stmt = svc.loved_query(user, rng, include_removed=True).order_by(LovedTrack.loved_at.asc())
    for lt in s.scalars(stmt).unique():
        yield {"loved_at": lt.loved_at, "artist": lt.track.artist.name, "track": lt.track.name,
               "album": lt.album.name if lt.album else None, "first_seen_at": lt.first_seen_at,
               "last_seen_at": lt.last_seen_at, "removed_at": lt.removed_at}


def _aggregate(builder: Callable) -> Callable:
    def gen(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
        stmt, sorts = builder(user, rng)
        for row in s.execute(order_by(stmt, "-scrobbles,name", sorts)):
            yield svc.aggregate_row(row)
    return gen


def _charts(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
    snaps = s.scalars(svc.charts_query(user, rng).order_by(ChartSnapshot.captured_at, ChartSnapshot.id))
    for snap in snaps:
        for e in s.scalars(select(ChartEntry).where(ChartEntry.snapshot_id == snap.id).order_by(ChartEntry.rank)):
            yield {"snapshot_id": snap.id, "kind": snap.kind, "period": snap.period, "captured_at": snap.captured_at,
                   "rank": e.rank, "scrobbles": e.scrobbles, "artist": e.artist.name,
                   "album": e.album.name if e.album else None, "track": e.track.name if e.track else None}


def _reports(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
    for r in s.scalars(svc.reports_query(user, rng).order_by(ListeningReport.start)):
        yield {"id": r.id, "period": r.period, "start": r.start, "end": r.end, "title": r.title,
               "scrobbles": r.scrobbles, "scrobbles_change_pct": r.scrobbles_change_pct,
               "captured_at": r.captured_at, "data": r.data}


def _tags(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
    for t in s.scalars(svc.tags_query(user, include_removed=True)):
        yield svc.tag_row(t)


def _profile_history(s: Session, user: User, rng: DateRange) -> Iterator[dict]:
    stmt = rng.apply(select(ProfileSnapshot).where(ProfileSnapshot.user_id == user.id), ProfileSnapshot.captured_at)
    for p in s.scalars(stmt.order_by(ProfileSnapshot.captured_at)):
        yield {"captured_at": p.captured_at, "scrobbles": p.scrobbles, "artists": p.artists,
               "loved_tracks": p.loved_tracks, "display_name": p.display_name, "avatar_url": p.avatar_url}


DATASETS: dict[str, Callable[[Session, User, DateRange], Iterator[dict]]] = {
    "scrobbles": _scrobbles,
    "loved": _loved,
    "artists": _aggregate(lambda u, r: svc.artists_query(u, r)),
    "albums": _aggregate(lambda u, r: svc.albums_query(u, r)),
    "tracks": _aggregate(lambda u, r: svc.tracks_query(u, r)),
    "charts": _charts,
    "reports": _reports,
    "tags": _tags,
    "profile-history": _profile_history,
}


def _dumps(obj) -> str:
    return json.dumps(jsonable(obj), ensure_ascii=False)


def _stream(request: Request, user_id: int, body: Callable[[Session, User], Iterator[str]]) -> Iterator[bytes]:
    """Run ``body`` with a session of its own: the response outlives the request's session."""
    with request.app.state.session_factory() as s:
        user = s.get(User, user_id)
        buf: list[str] = []
        for chunk in body(s, user):
            buf.append(chunk)
            if len(buf) >= 200:
                yield "".join(buf).encode()
                buf.clear()
        if buf:
            yield "".join(buf).encode()


@router.get("/{dataset}", summary="Export one dataset as JSON, streamed")
def export_dataset(request: Request, user: UserDep, rng: RangeDep,
                   dataset: Dataset = Path(..., description="what to export"),
                   format: Literal["json"] = Query("json", description="json (the only format)")):
    gen = DATASETS[dataset]
    meta = {"username": user.username, "dataset": dataset, "exported_at": utcnow(),
            "from": rng.start, "to": rng.end}

    def body(s: Session, u: User) -> Iterator[str]:
        yield _dumps(meta)[:-1] + ', "items": ['
        for i, row in enumerate(gen(s, u, rng)):
            yield ("," if i else "") + _dumps(row)
        yield "]}\n"

    return StreamingResponse(_stream(request, user.id, body), media_type="application/json",
                             headers={"Content-Disposition": f'attachment; filename="{user.username}-{dataset}.json"'})


@router.get("", summary="Export everything stored for the user as one JSON document, streamed")
def export_all(request: Request, user: UserDep):
    rng = DateRange(None, None)

    def body(s: Session, u: User) -> Iterator[str]:
        from lastfm_scraper.api.schemas import UserSummary

        yield '{"exported_at": ' + _dumps(utcnow()) + ', "user": ' + _dumps(UserSummary.model_validate(u).model_dump())
        for name, gen in DATASETS.items():
            yield f', "{name}": ['
            for i, row in enumerate(gen(s, u, rng)):
                yield ("," if i else "") + _dumps(row)
            yield "]"
        yield "}\n"

    return StreamingResponse(_stream(request, user.id, body), media_type="application/json",
                             headers={"Content-Disposition": f'attachment; filename="{user.username}-export.json"'})
