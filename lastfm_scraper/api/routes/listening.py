"""Scrobbles, library aggregates, loved tracks, charts, reports, tags and stats."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy import select

from lastfm_scraper.api import services as svc
from lastfm_scraper.api.deps import RangeDep, SessionDep, UserDep
from lastfm_scraper.api.query import PageParams, order_by, page_params, paginate
from lastfm_scraper.api.schemas import NOT_FOUND
from lastfm_scraper.api.schemas import (
    AggregateOut,
    ArtistDetail,
    ChartSnapshotDetail,
    ChartSnapshotOut,
    HourPoint,
    LovedOut,
    Page,
    ReportDetail,
    ReportOut,
    ScrobbleOut,
    SummaryOut,
    TagOut,
    Timeline,
)
from lastfm_scraper.db import Artist, ChartSnapshot, ListeningReport
from lastfm_scraper.ingest import name_key

router = APIRouter(prefix="/users/{username}", responses=NOT_FOUND)
PageDep = Annotated[PageParams, Depends(page_params)]
Search = Query(None, description="case-insensitive substring match")
ChartKind = Literal["artists", "albums", "tracks"]
ArtistFilter = Query(None, description="exact artist name (case-insensitive)")
MinScrobbles = Query(1, ge=1, description="only items with at least this many scrobbles in the range")
IncludeRemoved = Query(False, description="also return entries no longer on the profile (kept as history)")


# --------------------------------------------------------------------------- scrobbles

@router.get("/scrobbles", response_model=Page[ScrobbleOut], tags=["scrobbles"],
            summary="Scrobble history with filters, date range, sorting and pagination")
def list_scrobbles(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep,
                   artist: str | None = Query(None, description="exact artist name (case-insensitive)"),
                   album: str | None = Query(None, description="exact album name (case-insensitive)"),
                   track: str | None = Query(None, description="exact track name (case-insensitive)"),
                   q: str | None = Search,
                   sort: str = Query("-played_at", description=f"fields: {', '.join(svc.SCROBBLE_SORTS)}; '-' = desc")):
    stmt = svc.scrobbles_query(user, rng, artist=artist, album=album, track=track, q=q)
    stmt = order_by(stmt, sort + ",-id", svc.SCROBBLE_SORTS)
    rows, env = paginate(session, stmt, params)
    return {"items": rows, **env}


@router.get("/scrobbles/recent", response_model=list[ScrobbleOut], tags=["scrobbles"])
def recent_scrobbles(user: UserDep, session: SessionDep, limit: int = Query(20, ge=1, le=200, description="number of scrobbles")):
    from lastfm_scraper.api.query import DateRange

    stmt = svc.scrobbles_query(user, DateRange(None, None)).order_by(svc.SCROBBLE_SORTS["played_at"].desc(),
                                                                     svc.SCROBBLE_SORTS["id"].desc())
    return list(session.scalars(stmt.limit(limit)).unique())


# --------------------------------------------------------------------------- library aggregates

def _aggregate(session, built, params, sort):
    stmt, sorts = built
    stmt = order_by(stmt, sort, sorts)
    rows, env = paginate(session, stmt, params, scalars=False)
    return {"items": [svc.aggregate_row(r) for r in rows], **env}


AGG_SORT = Query("-scrobbles", description="scrobbles | name | first_played | last_played (| artist); '-' = desc")


@router.get("/artists", response_model=Page[AggregateOut], tags=["library"],
            summary="Artists by scrobble count, computed from stored scrobbles")
def list_artists(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep, q: str | None = Search,
                 min_scrobbles: int = MinScrobbles, sort: str = AGG_SORT):
    return _aggregate(session, svc.artists_query(user, rng, q, min_scrobbles), params, sort + ",name")


@router.get("/albums", response_model=Page[AggregateOut], tags=["library"])
def list_albums(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep, q: str | None = Search,
                artist: str | None = ArtistFilter, min_scrobbles: int = MinScrobbles, sort: str = AGG_SORT):
    return _aggregate(session, svc.albums_query(user, rng, q, artist, min_scrobbles), params, sort + ",name")


@router.get("/tracks", response_model=Page[AggregateOut], tags=["library"])
def list_tracks(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep, q: str | None = Search,
                artist: str | None = ArtistFilter, min_scrobbles: int = MinScrobbles, sort: str = AGG_SORT):
    return _aggregate(session, svc.tracks_query(user, rng, q, artist, min_scrobbles), params, sort + ",name")


@router.get("/artists/{artist_name}", response_model=ArtistDetail, tags=["library"])
def artist_detail(user: UserDep, session: SessionDep, rng: RangeDep,
                  artist_name: str = Path(..., description="artist name (case-insensitive)"),
                  top: int = Query(10, ge=1, le=100, description="how many top tracks/albums to include")):
    artist = session.scalar(select(Artist).where(Artist.name_key == name_key(artist_name)))
    if artist is None:
        raise HTTPException(404, f"unknown artist {artist_name!r}")
    stmt, _ = svc.artists_query(user, rng)
    row = session.execute(stmt.where(Artist.id == artist.id)).first()
    if row is None:
        raise HTTPException(404, f"{user.username} has no scrobbles of {artist.name} in this range")
    agg = svc.aggregate_row(row)
    tracks, tsorts = svc.tracks_query(user, rng, artist=artist.name)
    albums, asorts = svc.albums_query(user, rng, artist=artist.name)
    return {
        "artist": artist, "scrobbles": agg["scrobbles"], "first_played": agg["first_played"],
        "last_played": agg["last_played"],
        "top_tracks": [svc.aggregate_row(r) for r in session.execute(order_by(tracks, "-scrobbles,name", tsorts).limit(top))],
        "top_albums": [svc.aggregate_row(r) for r in session.execute(order_by(albums, "-scrobbles,name", asorts).limit(top))],
    }


# --------------------------------------------------------------------------- loved

@router.get("/loved", response_model=Page[LovedOut], tags=["loved"],
            summary="Loved tracks (removed ones kept as history with include_removed)")
def list_loved(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep,
               include_removed: bool = IncludeRemoved, artist: str | None = ArtistFilter, q: str | None = Search,
               sort: str = Query("-loved_at", description="loved_at | artist | track")):
    stmt = order_by(svc.loved_query(user, rng, include_removed, artist, q), sort, svc.LOVED_SORTS)
    rows, env = paginate(session, stmt, params)
    return {"items": rows, **env}


# --------------------------------------------------------------------------- charts

@router.get("/charts", response_model=Page[ChartSnapshotOut], tags=["charts"],
            summary="Captured chart snapshots (filter by kind, period, capture date)")
def list_charts(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep,
                kind: ChartKind | None = Query(None, description="chart type"),
                period: str | None = Query(None, description="e.g. LAST_7_DAYS, LAST_30_DAYS, LAST_365_DAYS, ALL")):
    stmt = svc.charts_query(user, rng, kind, period).order_by(ChartSnapshot.captured_at.desc(), ChartSnapshot.id.desc())
    rows, env = paginate(session, stmt, params)
    return {"items": rows, **env}


@router.get("/charts/latest", response_model=ChartSnapshotDetail, tags=["charts"])
def latest_chart(user: UserDep, session: SessionDep, kind: ChartKind = Query("artists", description="chart type"),
                 period: str = Query("ALL", description="e.g. LAST_7_DAYS, LAST_30_DAYS, LAST_365_DAYS, ALL")):
    from lastfm_scraper.api.query import DateRange

    snap = session.scalars(svc.charts_query(user, DateRange(None, None), kind, period)
                           .order_by(ChartSnapshot.captured_at.desc(), ChartSnapshot.id.desc())).first()
    if snap is None:
        raise HTTPException(404, f"no {kind}/{period} chart captured for {user.username}")
    return snap


@router.get("/charts/{snapshot_id}", response_model=ChartSnapshotDetail, tags=["charts"])
def get_chart(user: UserDep, session: SessionDep, snapshot_id: int = Path(..., description="chart snapshot id")):
    snap = session.get(ChartSnapshot, snapshot_id)
    if snap is None or snap.user_id != user.id:
        raise HTTPException(404, "chart snapshot not found")
    return snap


# --------------------------------------------------------------------------- reports

@router.get("/reports", response_model=Page[ReportOut], tags=["reports"],
            summary="Listening reports; from/to filter on the report period start")
def list_reports(user: UserDep, session: SessionDep, rng: RangeDep, params: PageDep,
                 period: Literal["week", "month", "year"] | None = Query(None, description="report period")):
    stmt = svc.reports_query(user, rng, period).order_by(ListeningReport.start.desc(), ListeningReport.period)
    rows, env = paginate(session, stmt, params)
    return {"items": rows, **env}


@router.get("/reports/{report_id}", response_model=ReportDetail, tags=["reports"])
def get_report(user: UserDep, session: SessionDep, report_id: int = Path(..., description="report id")):
    rep = session.get(ListeningReport, report_id)
    if rep is None or rep.user_id != user.id:
        raise HTTPException(404, "report not found")
    return rep


# --------------------------------------------------------------------------- tags

@router.get("/tags", response_model=Page[TagOut], tags=["tags"])
def list_tags(user: UserDep, session: SessionDep, params: PageDep, include_removed: bool = IncludeRemoved):
    rows, env = paginate(session, svc.tags_query(user, include_removed), params)
    return {"items": [svc.tag_row(t) for t in rows], **env}


# --------------------------------------------------------------------------- stats

@router.get("/stats/summary", response_model=SummaryOut, tags=["stats"])
def stats_summary(user: UserDep, session: SessionDep, rng: RangeDep):
    return svc.summary(session, user, rng)


@router.get("/stats/timeline", response_model=Timeline, tags=["stats"],
            summary="Scrobbles per day/week/month/year in the user's timezone")
def stats_timeline(user: UserDep, session: SessionDep, rng: RangeDep,
                   bucket: Literal["day", "week", "month", "year"] = Query("month", description="bucket size")):
    return svc.timeline(session, user, rng, bucket)


@router.get("/stats/hours", response_model=list[HourPoint], tags=["stats"],
            summary="Listening clock: scrobbles per hour of day (user's timezone)")
def stats_hours(user: UserDep, session: SessionDep, rng: RangeDep):
    return svc.hours(session, user, rng)
