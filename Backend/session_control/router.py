# session_control/router.py
# Mounted at /session next to the original sessions router (see main.py).
# The paths here don't overlap with it: it has /start, /signal, /status,
# /respond, /end, /pre-check, /recent and /{id}/stuck.

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from auth.dependencies import get_current_user
from db_models.base import get_db
from db_models.user import User
from . import service

router = APIRouter()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _own(db, session_id, user):
    try:
        return service.own(db, session_id, user)
    except service.NotFound:
        raise HTTPException(status_code=404, detail="Session not found")


@router.get("/active")
def active(db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    """The running session, or 404 when there isn't one (the app expects the 404)."""
    now = _now()
    s = service.active_session(db, user, now)
    if s is None:
        raise HTTPException(status_code=404, detail="No active session")
    return service.active_json(db, user, s, now)


@router.get("/{session_id}/state")
def state(session_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    return service.live_state(db, user, _own(db, session_id, user), _now())


@router.post("/{session_id}/pause")
def pause(session_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    s = _own(db, session_id, user)
    if s.end_time:
        raise HTTPException(status_code=409, detail="Session already ended")
    now = _now()
    service.pause(db, user, s, now)
    return service.active_json(db, user, s, now)


@router.post("/{session_id}/resume")
def resume(session_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    s = _own(db, session_id, user)
    now = _now()
    service.resume(db, user, s, now)
    return service.active_json(db, user, s, now)


class ExtendIn(BaseModel):
    minutes: int = Field(ge=1, le=240)


@router.post("/{session_id}/extend")
def extend(session_id: str, body: ExtendIn, db: DBSession = Depends(get_db),
           user: User = Depends(get_current_user)):
    s = _own(db, session_id, user)
    if s.end_time:
        raise HTTPException(status_code=409, detail="Session already ended")
    service.extend(db, s, body.minutes)
    return service.active_json(db, user, s, _now())


@router.post("/{session_id}/end")
def end(session_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    s = _own(db, session_id, user)
    if s.end_time:
        raise HTTPException(status_code=409, detail="Session already ended")
    return service.finish(db, user, s, _now())
