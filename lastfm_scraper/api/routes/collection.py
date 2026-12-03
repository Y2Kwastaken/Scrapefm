"""Collection control (start / stop / resume), status, runs and the event log."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy import select

from lastfm_scraper.api.deps import SessionDep, get_manager
from lastfm_scraper.api.query import PageParams, page_params, paginate
from lastfm_scraper.api.security import require_control
from lastfm_scraper.api.schemas import CONFLICT, FORBIDDEN, NOT_FOUND, CollectionStatus, EventOut, Page, RunOut, StartRequest, StartResponse
from lastfm_scraper.collector import CollectionBusyError, CollectionManager
from lastfm_scraper.cooldown import cooldown_state
from lastfm_scraper.db import CollectionEvent, CollectionRun, User

router = APIRouter(prefix="/collection", tags=["collection"])
ManagerDep = Annotated[CollectionManager, Depends(get_manager)]
PageDep = Annotated[PageParams, Depends(page_params)]


def _run_out(run: CollectionRun) -> dict:
    return {**RunOut.model_validate(run).model_dump(), "username": run.user.username if run.user else None}


@router.get("/status", response_model=CollectionStatus, summary="What the collector is doing now")
def status(request: Request, manager: ManagerDep):
    return {**manager.status(), "captcha_cooldown": cooldown_state(request.app.state.settings)}


@router.post("/start", dependencies=[Depends(require_control)], responses={**FORBIDDEN, **CONFLICT}, response_model=StartResponse, status_code=202,
             summary="Start (or continue) a full or incremental collection in the background")
def start(body: StartRequest, manager: ManagerDep):
    try:
        run_id, resumed = manager.start(body.username, body.mode, body.steps, body.resume_unfinished)
    except CollectionBusyError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"run_id": run_id, "resumed": resumed}


@router.post("/stop", dependencies=[Depends(require_control)], responses={**FORBIDDEN, **CONFLICT}, summary="Stop the active run after the current page (state is kept)")
def stop(manager: ManagerDep, wait: float = Query(0, ge=0, le=120, description="seconds to wait for it to stop")):
    run_id = manager.stop(wait=wait or None)
    if run_id is None:
        other = manager.status()["other_pid"]
        if other is not None:
            raise HTTPException(409, f"the collection runs in another process (PID {other}); stop it there")
        raise HTTPException(409, "no collection is running")
    return {"run_id": run_id, "running": manager.is_running}


@router.post("/runs/{run_id}/resume", dependencies=[Depends(require_control)],
             responses={**FORBIDDEN, **CONFLICT, **NOT_FOUND}, response_model=StartResponse, status_code=202,
             summary="Resume a paused, stopped or failed run from its checkpoint")
def resume(manager: ManagerDep, run_id: int = Path(..., description="run to resume")):
    try:
        manager.resume(run_id)
    except CollectionBusyError as exc:
        raise HTTPException(409, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"run_id": run_id, "resumed": True}


@router.get("/runs", response_model=Page[RunOut], summary="Collection runs, newest first")
def list_runs(session: SessionDep, params: PageDep,
              username: str | None = Query(None, description="only runs for this user"),
              status: str | None = Query(None, description="pending | running | paused | stopped | completed | failed")):
    stmt = select(CollectionRun).order_by(CollectionRun.id.desc())
    if username:
        stmt = stmt.join(User).where(User.username_key == username.lower())
    if status:
        stmt = stmt.where(CollectionRun.status == status)
    rows, env = paginate(session, stmt, params)
    return {"items": [_run_out(r) for r in rows], **env}


@router.get("/runs/{run_id}", response_model=RunOut, summary="One run with its checkpoint and stats",
            responses=NOT_FOUND)
def get_run(session: SessionDep, run_id: int = Path(..., description="run id")):
    run = session.get(CollectionRun, run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return _run_out(run)


def _events(session, params, run_id=None, kind=None, level=None, order="desc"):
    stmt = select(CollectionEvent)
    if run_id is not None:
        stmt = stmt.where(CollectionEvent.run_id == run_id)
    if kind:
        stmt = stmt.where(CollectionEvent.kind.in_(kind.split(",")))
    if level:
        stmt = stmt.where(CollectionEvent.level.in_(level.split(",")))
    col = CollectionEvent.id
    rows, env = paginate(session, stmt.order_by(col.asc() if order == "asc" else col.desc()), params)
    return {"items": rows, **env}


@router.get("/runs/{run_id}/events", response_model=Page[EventOut], summary="Detailed log of one run",
            responses=NOT_FOUND)
def run_events(session: SessionDep, params: PageDep, run_id: int = Path(..., description="run id"),
               kind: str | None = Query(None, description="comma-separated, e.g. page,captcha"),
               level: str | None = Query(None, description="comma-separated: debug,info,warning,error"),
               order: str = Query("desc", pattern="^(asc|desc)$", description="by time")):
    if session.get(CollectionRun, run_id) is None:
        raise HTTPException(404, "run not found")
    return _events(session, params, run_id, kind, level, order)


@router.get("/events", response_model=Page[EventOut], summary="Event log across runs (e.g. kind=captcha)")
def all_events(session: SessionDep, params: PageDep,
               kind: str | None = Query(None, description="comma-separated, e.g. captcha,blocked"),
               level: str | None = Query(None, description="comma-separated: debug,info,warning,error"),
               order: str = Query("desc", pattern="^(asc|desc)$", description="by time")):
    return _events(session, params, None, kind, level, order)
