# sessions/router.py
# All /session/* endpoints.
# The /stuck endpoint (Gemini AI) was already here.
# This adds: start, signal, status, respond, end

import json
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session as DBSession
from pydantic import BaseModel, AliasChoices, Field
from typing import List

from db_models.base import get_db
from auth.dependencies import get_current_user
from db_models.user import User
from db_models.session import Session as SessionModel
from llm.client import get_gemini_client, get_model_name
from llm.prompts import stuck_prompt
from .schemas import CameraMetrics, ActivityCategoryRequest, StuckRequest, StuckResponse, StuckSuggestion
from . import service, lifecycle
from insights.service import learned_cycle

router = APIRouter()


# ── Schemas for new endpoints ──────────────────────────────────────────────────

class SessionStartRequest(BaseModel):
    task_description: str = Field(
        default="",
        validation_alias=AliasChoices(
            "task_description",
            "task_text",
            "task",
        ),
    )

    declared_difficulty: str = Field(
        validation_alias=AliasChoices(
            "declared_difficulty",
            "demand",
        ),
    )

    planned_duration_min: int = Field(
        validation_alias=AliasChoices(
            "planned_duration_min",
            "planned_minutes",
        ),
    )

    share_task_with_llm: bool = False
class SessionStartResponse(BaseModel):
    session_id: str
    message: str
    started_at: Optional[str] = None


class SignalRequest(ActivityCategoryRequest):
    session_id: str
    keystroke_count: int
    window_switches: int
    idle_seconds: int
    mouse_distance_px: int
    timestamp: str
    camera: Optional[CameraMetrics] = None


class InterventionResponse(BaseModel):
    session_id: str
    response: str   # accepted | dismissed | stuck


class SessionEndRequest(BaseModel):
    session_id: str
    self_rated_quality: Optional[int] = None  # 1-5

class SessionExtendRequest(BaseModel):
    minutes: int = Field(strict=True, ge=1, le=120)


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post("/start", response_model=SessionStartResponse)
def start_session(
    payload: SessionStartRequest,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    User clicks 'Begin Focus'. Creates a session record and starts tracking.
    """
    session = service.start_session(
        db=db,
        user_id=current_user.id,
        task_description=payload.task_description,
        declared_difficulty=payload.declared_difficulty,
        planned_duration_min=payload.planned_duration_min,
    )
    return SessionStartResponse(
        session_id=session.id,
        message="Session started. Agent should begin sending signals.",
        started_at=(
            lifecycle.aware(session.start_time).isoformat()
            if session.start_time
            else None
        ),
    )

@router.post("/signal")
def receive_signal(
    payload: SignalRequest,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Python agent calls this every 30 seconds with behavioral data.
    Requires authentication and session ownership verification.
    """
    service.verify_session_ownership(db, payload.session_id, current_user.id)

    live = service.ingest_signal(
        db=db,
        session_id=payload.session_id,
        keystroke_count=payload.keystroke_count,
        window_switches=payload.window_switches,
        idle_seconds=payload.idle_seconds,
        mouse_distance_px=payload.mouse_distance_px,
        active_window=payload.app_category,
        timestamp=payload.timestamp,
        camera=payload.camera,
    )
    if live is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return {
        "status": "ok",
        "state": live["state"],
        "focus_score": round(live["focus_score"], 1),
        "intervention": live["intervention"],
        "should_intervene": live["intervention"] is not None,
    }


@router.get("/status")
def get_status(
    session_id: str,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Flutter polls this every 8 seconds during an active session.
    Requires session ownership verification to prevent IDOR.
    """
    service.verify_session_ownership(db, session_id, current_user.id)

    status = service.get_session_status(db=db, session_id=session_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return status


@router.post("/respond")
def respond_to_intervention(
    payload: InterventionResponse,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    User clicks accept/dismiss/stuck on an intervention card.
    Requires session ownership verification.
    """
    service.verify_session_ownership(db, payload.session_id, current_user.id)

    result = service.handle_intervention_response(
        db=db,
        session_id=payload.session_id,
        response=payload.response,
    )
    return result


@router.post("/end")
def end_session(
    payload: SessionEndRequest,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    User ends the session. Returns replay and stats for session-end screen.
    Requires session ownership verification.
    """
    service.verify_session_ownership(db, payload.session_id, current_user.id)

    result = service.end_session(
        db=db,
        session_id=payload.session_id,
        self_rated_quality=payload.self_rated_quality,
    )
    # The app's end screen reads {summary, replay_ready}; the beta study gets one row
    # per ended session (no-op unless PARTICIPANT_CODE is set in .env).
    from history.service import session_summary
    from study import upload as study
    row = db.get(SessionModel, payload.session_id)
    if row is not None and isinstance(result, dict) and "error" not in result:
        db.refresh(row)
        if row.end_time is not None:
            study.queue_session(db, row)
        result = {**result, "summary": session_summary(db, row), "replay_ready": True}
    return result

@router.post("/{session_id}/end")
def end_session_by_id(
    session_id: str,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return end_session(
        payload=SessionEndRequest(
            session_id=session_id,
            self_rated_quality=None,
        ),
        db=db,
        current_user=current_user,
    )


@router.get("/pre-check")
def pre_check(
    current_user: User = Depends(get_current_user),
):
    """
    Called when session start screen loads.
    Returns smart recommendations based on user's pattern model.
    """
    pattern = current_user.pattern_model or {}
    params  = pattern.get("parameters", {})

    # Pull peak hours from learned pattern model
    focus_profile = params.get("fatigue_focus_profile", {})
    if focus_profile:
        best_hour = max(focus_profile, key=lambda h: focus_profile[h])
        recommendation = f"Your data suggests {best_hour}:00 is your peak focus hour today."
    else:
        recommendation = "Complete a few sessions so FLOW can learn your peak hours."

    return {
        "recommendation": recommendation,
        # Your learned cycle once the learner really has one (3+ sessions), else a plain 50-minute suggestion.
        "suggested_duration_min": int((learned_cycle(current_user) or {}).get("value") or 50),
        "warnings": [],   # calendar warnings added here once calendar_google is connected
    }


@router.get("/recent")
def get_recent_intentions(
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """
    The user's last few declared intentions (distinct task descriptions from
    past sessions, most recent first). Empty list for brand-new accounts.
    """
    sessions = (
        db.query(SessionModel)
        .filter(
            SessionModel.user_id == current_user.id,
            SessionModel.task_description != None,
            SessionModel.task_description != "",
        )
        .order_by(SessionModel.start_time.desc())
        .limit(20)
        .all()
    )

    seen = set()
    recent = []
    for s in sessions:
        task = s.task_description.strip()
        if task.lower() in seen:
            continue
        seen.add(task.lower())
        recent.append({
            "task": task,
            "started_at": s.start_time.isoformat() if s.start_time else None,
        })
        if len(recent) >= 5:
            break

    return {"recent": recent}


# ── Stuck endpoint (Gemini AI) — was already here ─────────────────────────────

@router.post("/stuck", response_model=StuckResponse)
async def get_stuck_suggestions(
    payload: StuckRequest,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """
    Called when user clicks 'I'm stuck — help me break this down'.
    Makes a live Gemini API call with full session context.
    Requires user auth and active 'llm' consent grant.
    """
    from consent.service import lock_consent_owner, has_consent
    from db_models.user_settings import UserSettings
    lock_consent_owner(db, current_user.id)
    settings = (db.query(UserSettings).filter_by(user_id=current_user.id)
                .populate_existing().with_for_update().first())
    if not has_consent(db, current_user.id, "llm", lock=True) or (settings is not None and not settings.llm_enabled):    # consent AND the Settings switch
        raise HTTPException(
            status_code=403,
            detail="llm_consent_required",
        )

    service.verify_session_ownership(db, payload.session_id, current_user.id)
    row = (db.query(SessionModel).filter_by(id=payload.session_id)
           .populate_existing().with_for_update().first())
    if row is None or row.end_time is not None or row.paused_at is not None:
        raise HTTPException(status_code=409, detail="Session is not running")

    prompt = stuck_prompt(
        task_declared="Current focus task",
        difficulty=payload.difficulty,
        stuck_duration_minutes=payload.stuck_duration_minutes,
        active_window=payload.app_category,
        session_duration_minutes=payload.session_duration_minutes
    )

    try:
        client = get_gemini_client()
        response = await client.aio.models.generate_content(
            model=get_model_name(),
            contents=prompt
        )
        raw_text = response.text.strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.split("```")[1]
            if raw_text.startswith("json"):
                raw_text = raw_text[4:]
            raw_text = raw_text.strip()

        data = json.loads(raw_text)
        return StuckResponse(
            suggestions=[StuckSuggestion(**s) for s in data["suggestions"]],
            encouragement=data["encouragement"],
            session_id=payload.session_id
        )

    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="AI response could not be parsed.")
    except Exception as e:
        raise HTTPException(status_code=503, detail="AI service temporarily unavailable")


# ── Persistent session lifecycle ────────────────────────

@router.get("/active")
def get_active_session(
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    session = lifecycle.get_active_session(
        db=db,
        user_id=current_user.id,
    )

    if session is None:
        return {"session_id": None}

    return lifecycle.active_payload(session)


@router.post("/{session_id}/pause")
def pause_session(
    session_id: str,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return lifecycle.pause_session(
        db=db,
        session_id=session_id,
        user_id=current_user.id,
    )


@router.post("/{session_id}/resume")
def resume_session(
    session_id: str,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return lifecycle.resume_session(
        db=db,
        session_id=session_id,
        user_id=current_user.id,
    )


@router.post("/{session_id}/extend")
def extend_session(
    session_id: str,
    payload: SessionExtendRequest,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return lifecycle.extend_session(
        db=db,
        session_id=session_id,
        user_id=current_user.id,
        minutes=payload.minutes,
    )


@router.post("/{session_id}/stuck", response_model=StuckResponse)
async def get_stuck_by_id(
    session_id: str,
    payload: Optional[StuckRequest] = None,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    service.verify_session_ownership(db, session_id, current_user.id)
    if payload is not None and payload.session_id != session_id:
        raise HTTPException(status_code=400, detail="Session ID mismatch")
    if payload is None:
        row = db.get(SessionModel, session_id)
        payload = StuckRequest(
            session_id=session_id,
            task_declared="Current focus task",
            difficulty=row.declared_difficulty or "moderate",
            stuck_duration_minutes=0,
            session_duration_minutes=lifecycle.elapsed_seconds(row) // 60,
        )
    return await get_stuck_suggestions(payload, current_user, db)
