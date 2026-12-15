from typing import Optional
from datetime import datetime, timezone
from sqlalchemy.orm import Session as DBSession

from fastapi import HTTPException
import time

from sessions.lifecycle import (
    elapsed_seconds,
    ultradian_elapsed_seconds,
    current_ultradian_seconds,
)

from db_models.user import User
from db_models.session import Session
from db_models.biometric import BiometricReading
from llm.cache import get_intervention
from agent.categories import normalize_category

#  ML ENGINE IMPORTS
from engine.decision import DecisionEngine, compute_trough_pressure
from engine.deviation import DeviationEngine
from engine.ultradian import UltradianEngine
from engine.biometric import BiometricEngine
from engine.adaptive_threshold import AdaptiveThresholdEngine
from engine.explainer import build_explanation
from engine.threshold import get_threshold, update_threshold
from learning.engine import PatternLearner
from interventions.service import PROMPT_STATES, gate_for_user, record_intervention
from breaks_app import service as breaks_service
from db_models.breaks import Break


from sessions.schemas import CameraMetrics
from settings_app.service import feature_allowed
from consent.service import has_consent, lock_consent_owner

_live_sessions: dict = {}

# The agent sends a tick every 30s; the log covers ~5h before capping.
AGENT_TICK_MINUTES = 0.5
SIGNAL_LOG_CAP = 600

PASSIVE_CATEGORIES = {"entertainment"}

DEFAULT_TROUGH_MINUTE = 45

# No input at all (no key, no mouse, no window switch) or a video/music app in front:
# the engine alone scores that ~53 ("neutral"), so it never prompted. These turn it
# into the "passive" state, which prompts.
IDLE_TICK_SECONDS = 25      # a 30-second tick with >= 25 s of no input is an idle tick
IDLE_STATE_MIN = 1.0        # minutes of idle ticks before the state becomes "passive"
PASSIVE_PROMPT_MIN = 2.5    # prompt once "passive" lasts longer than this (3 min, so ~4 min of nothing)
PASSIVE_SCORE = 25.0        # focus score shown while passive
LOW_FOCUS_PROMPT_MIN = 5    # other low-focus states: longer than 5 min, unchanged
DEFAULT_ULTRADIAN_CYCLE = 90


# ── FALLBACK LOGIC (DO NOT REMOVE) ─────────────────────────

def classify_state(kpm, switches, idle, window, minutes):
    if normalize_category(window) in PASSIVE_CATEGORIES:
        return "passive"
    if minutes >= 90 and kpm < 10:
        return "fatigue"
    if switches <= 2 and kpm < 8:
        return "stuck"
    return "deep_work"


def compute_focus_score(kpm, switches, idle, minutes, state):
    if state == "passive":
        return max(0.0, 30.0 - (idle / 10))
    if state == "fatigue":
        return max(10.0, 60.0 - (minutes - 90) * 0.5)
    if state == "stuck":
        return 35.0
    return min(100.0, kpm * 1.2 + 20)


# ── HELPERS ────────────────────────────────────────────────

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """MySQL returns naive datetimes; treat stored values as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _new_engines() -> dict:
    """Fresh engine set per session — no state leaks across users/sessions."""
    return {
        "decision": DecisionEngine(),
        "deviation": DeviationEngine(),
        "ultradian": UltradianEngine(),
        "biometric": BiometricEngine(),
    }


def _learned_params(db: DBSession, user_id: str) -> dict:
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.pattern_model:
        return {}
    return user.pattern_model.get("parameters", {}) or {}


def _latest_hr_hrv(db: DBSession, session_id: str):
    session = db.get(Session, session_id)
    if not session:
        return None
    row = (db.query(BiometricReading)
           .filter(BiometricReading.session_id == session_id,
                   BiometricReading.user_id == session.user_id,
                   BiometricReading.source == "apple_watch")
           .order_by(BiometricReading.recorded_at.desc()).first())
    if row and row.heart_rate_bpm and row.hrv_sdnn:
        if (_utcnow() - _as_aware_utc(row.recorded_at)).total_seconds() <= 90:
            return float(row.heart_rate_bpm), float(row.hrv_sdnn)
    return None


def current_camera(db, session):
    live = _live_sessions.get(session.id, {})

    if (
        session.end_time is not None
        or session.paused_at is not None
        or not feature_allowed(
            db, session.user_id, "camera"
        )
    ):
        live.pop("camera", None)
        live.pop("camera_at", None)
        return {}

    at = live.get("camera_at")

    if at is None or (_utcnow() - at).total_seconds() > 60:
        return {}

    return live.get("camera", {})


# ── START SESSION ─────────────────────────────────────────

def start_session(
    db: DBSession,
    user_id: str,
    task_description: str,
    declared_difficulty: str,
    planned_duration_min: int,
):

    owner = lock_consent_owner(db, user_id)

    if owner is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    if not has_consent(db, user_id, "behavior", lock=True):
        raise HTTPException(status_code=403, detail="Behavioral consent required")

    existing = (
        db.query(Session)
        .filter(
            Session.user_id == user_id,
            Session.end_time.is_(None),
        )
        .with_for_update()
        .first()
    )

    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="An active session already exists",
        )

    session = Session(
        user_id=user_id,
        task_description=task_description,
        declared_difficulty=declared_difficulty,
        planned_duration_min=planned_duration_min,
        start_time=_utcnow(),
        signal_log=[],
    )

    db.add(session)
    db.flush()
    db.refresh(session)

    params = _learned_params(db, user_id)
    cycle_minutes = int(params.get("ultradian_cycle_minutes") or params.get("ultradian_period") or DEFAULT_ULTRADIAN_CYCLE)

    #  PER-SESSION ENGINES (ultradian clock starts now)
    engines = _new_engines()
    engines["adaptive_threshold"] = AdaptiveThresholdEngine(
        threshold=params.get("adaptive_threshold")
    )
    engines["ultradian"] = UltradianEngine(cycle_minutes=cycle_minutes)
    engines["ultradian"].start()

    _live_sessions[session.id] = {
        "state": "deep_work",
        "focus_score": 75.0,
        "minutes_in_state": 0,
        "session_start": _utcnow(),
        "intervention": None,
        "last_intervention_at": None,
        "engines": engines,
        "user_id": user_id,
        "trough_minute": int(params.get("trough_minute") or DEFAULT_TROUGH_MINUTE),
    }

    db.commit()
    return session


def verify_session_ownership(db: DBSession, session_id: str, user_id: str) -> Session:
    """
    Verify that the session exists and belongs to user_id.
    Prevents IDOR across all session endpoints.
    """
    from fastapi import HTTPException
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.user_id != user_id:
        raise HTTPException(status_code=403, detail="Forbidden: You do not own this session")
    return session

def _sync_ultradian_clock(
    db,
    session,
    live,
    now=None,
    *,
    lock=False,
):
    """
    Synchronize the in-memory ML engine with
    persistent session lifecycle data.
    """
    now = now or _utcnow()

    cycle_seconds = current_ultradian_seconds(
        db,
        session,
        now=now,
        lock=lock,
    )

    engine = live["engines"]["ultradian"]

    engine.start_time = time.time() - cycle_seconds

    return cycle_seconds

def _rehydrate_live(db: DBSession, session: Session) -> dict:
    """
    Rebuild an in-memory live entry from the DB row.
    Needed after a server restart (or uvicorn --reload) while a session runs —
    otherwise every agent tick fails and the session is orphaned.
    """
    params = _learned_params(db, session.user_id)
    cycle_minutes = int(params.get("ultradian_cycle_minutes") or params.get("ultradian_period") or DEFAULT_ULTRADIAN_CYCLE)

    engines = _new_engines()
    engines["adaptive_threshold"] = AdaptiveThresholdEngine(
        threshold=params.get("adaptive_threshold")
    )
    start = _as_aware_utc(session.start_time) or _utcnow()

    engines["ultradian"] = UltradianEngine(
    cycle_minutes=cycle_minutes
)
    live = {
        "state": "deep_work",
        "focus_score": 75.0,
        "minutes_in_state": 0,
        "session_start": start,
        "intervention": None,
        "last_intervention_at": None,
        "engines": engines,
        "user_id": session.user_id,
        "trough_minute": int(params.get("trough_minute") or DEFAULT_TROUGH_MINUTE),
        "rehydrated": True,
    }
    _sync_ultradian_clock(
        db,
        session,
        live,
        now=_utcnow(),
    )

    _live_sessions[session.id] = live

    return live


# ── INGEST SIGNAL (MAIN LOGIC) ─────────────────────────

def ingest_signal(
    db,
    session_id,
    keystroke_count,
    window_switches,
    idle_seconds,
    mouse_distance_px,
    active_window,
    timestamp,
    camera: Optional[CameraMetrics] = None,
):
    active_window = normalize_category(active_window)

    # Match the user -> session lock order used by end_session.
    owner_id = db.query(Session.user_id).filter(Session.id == session_id).scalar()
    if owner_id is None or lock_consent_owner(db, owner_id) is None:
        return None
    session = (
        db.query(Session)
        .filter(Session.id == session_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if not session:
        return None  # truly unknown session → router returns 404

    if session.end_time is not None:
        # Session already ended — ignore stale agent ticks (agent exits on 404)
        return None

    if not has_consent(db, session.user_id, "behavior", lock=True):
        raise HTTPException(status_code=403, detail="Behavioral consent required")

    if session.paused_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Session is paused",
        )
    live = _live_sessions.get(session_id)

    if not live:
        # Server restarted mid-session: rebuild state instead of erroring out
        live = _rehydrate_live(db, session)
        print(f" rehydrated live session {session_id[:8]} from DB")

    live["camera"] = camera.model_dump() if camera is not None and feature_allowed(db, session.user_id, "camera") else {}
    live["camera_at"] = _utcnow()
    fatigue = live["camera"].get("fatigue_score")

    # ── TIME CALCULATION ─────────────────────
    session_minutes = elapsed_seconds(
        session,
        now=_utcnow(),
    ) // 60

    kpm = keystroke_count * 2

    #  TROUGH CALCULATION — real elapsed minutes vs the user's learned trough
    current_minute = session_minutes
    trough_minute = live["trough_minute"]

    trough_pressure = 0.0
    decision = None

    try:
        # ── ML SIGNALS ─────────────────────────
        engines = live["engines"]
        deviation = engines["deviation"].compute(
            keystrokes=keystroke_count,
            switches=window_switches,
            idle_seconds=idle_seconds,
            declared_difficulty=session.declared_difficulty or "moderate",
        )
        _sync_ultradian_clock(
            db,
            session,
            live,
            now=_utcnow(),
            lock=True,
        )

        ultradian = engines["ultradian"].compute()


        # Use measured biometric data only; never substitute fatigue as a proxy.
        hr_hrv = _latest_hr_hrv(db, session_id)
        if hr_hrv and hr_hrv[1] is not None:
            biometric = engines["biometric"].compute(
                hr=hr_hrv[0],
                hrv=hr_hrv[1],
            )
        else:
            biometric = None

        #  TROUGH PRESSURE
        trough_pressure = compute_trough_pressure(current_minute, trough_minute)

        # ── DECISION ENGINE ────────────────────
        decision = engines["decision"].compute(
            fatigue=fatigue,
            deviation=deviation,
            ultradian=ultradian,
            biometric=biometric,
            trough_pressure=trough_pressure
        )

        new_state = decision["state"]
        focus_score = decision["focus_score"]
        new_score = (
            round(focus_score * 100, 2)
            if focus_score is not None
            else None
        )

        if new_score is None:
            raise ValueError("Cannot score session: no signals available")

    except Exception as e:
        print(" fallback:", e)

        decision = None

        new_state = classify_state(kpm, window_switches, idle_seconds, active_window, session_minutes)
        new_score = compute_focus_score(kpm, window_switches, idle_seconds, session_minutes, new_state)

        deviation = ultradian = biometric = None

    # ── NO INPUT / WATCHING ──────────────────
    idle_tick = keystroke_count == 0 and window_switches == 0 and idle_seconds >= IDLE_TICK_SECONDS
    live["idle_minutes"] = (live.get("idle_minutes", 0.0) + AGENT_TICK_MINUTES) if idle_tick else 0.0
    if normalize_category(active_window) in PASSIVE_CATEGORIES or live["idle_minutes"] >= IDLE_STATE_MIN:
        new_state = "passive"
        new_score = min(new_score, PASSIVE_SCORE)

    # ── STATE TRACKING ───────────────────────
    if new_state == live["state"]:
        live["minutes_in_state"] += AGENT_TICK_MINUTES
    else:
        live["minutes_in_state"] = 0
        live["intervention"] = None

    live.update({
        "state": new_state,
        "focus_score": new_score,
        "keystrokes_per_min": kpm,
        "window_switches": window_switches,
        "idle_seconds": idle_seconds,
        "app_category": active_window,
    })

    #  INTERVENTION: pick a candidate, then let gating decide
    threshold_engine = AdaptiveThresholdEngine(
        threshold=get_threshold(db, live["user_id"])
    )
    live["engines"]["adaptive_threshold"] = threshold_engine
    normalized_score = max(0.0, min(1.0, new_score / 100.0))
    candidate_kind, candidate = None, None
    prompt_after = PASSIVE_PROMPT_MIN if new_state == "passive" else LOW_FOCUS_PROMPT_MIN
    if (
        live["minutes_in_state"] > prompt_after
        and new_state in PROMPT_STATES
        and threshold_engine.should_intervene(normalized_score)
    ):
        candidate_kind = new_state
        candidate = get_intervention(new_state)

    # The predicted dip used to fire at minutes 40-45 of every session, even in the
    # middle of good work. Now only when focus is really slipping.
    elif (
        trough_pressure > 0.8
        and new_state != "deep_work"
        and threshold_engine.should_intervene(normalized_score)
    ):
        candidate_kind = "trough"
        candidate = {
            "title": "Upcoming focus dip",
            "message": "You're nearing a natural dip in focus. Consider taking a break.",
            "action_label": "Take Break"
        }

    live["gate_reason"] = None
    if candidate and not live["intervention"]:
        now = _utcnow()
        gate = gate_for_user(
            db,
            live["user_id"],
            now,
            commit=False,
        )
        if gate.allowed:

            explanation = build_explanation(
                decision=decision,
                state=new_state,
                focus_score=normalized_score,
                adaptive_threshold=(
                    threshold_engine.get_threshold()
                ),
                trough_pressure=trough_pressure,
                trigger=(
                    "predicted_trough"
                    if candidate_kind == "trough"
                    else "sustained_low_focus"
                ),
                minutes_in_state=live["minutes_in_state"],
            )

            row = record_intervention(
                db=db,
                session=session,
                kind=candidate_kind,
                payload=candidate,
                focus_score=new_score,
                now=now,
                explanation=explanation,
                commit=False
            )

            live["intervention"] = {
                **candidate,
                "id": row.id,
                "kind": candidate_kind,
            }
        else:
            live["gate_reason"] = gate.reason   # e.g. "quiet_hours"; handy when debugging

    # ── DB LOG ───────────────────────────────
    # FIX: list() creates a NEW object so SQLAlchemy detects the change.
    # Previously, append() mutated the tracked list in-place → ORM saw
    # old value == new value → no UPDATE was emitted after the first tick.
    log = list(session.signal_log or [])

    log.append({
        "ts": timestamp,
        "at": _utcnow().isoformat(),   # server time (UTC); breaks use it to find before/after ticks
        "keystrokes": keystroke_count,
        "switches": window_switches,
        "idle": idle_seconds,
        "window": active_window,  # legacy key; category only
        "app_category": active_window,
        "state": new_state,
        "score": round(new_score, 1),

        "fatigue": fatigue,
        "deviation": deviation,
        "ultradian": ultradian,
        "biometric": biometric
    })

    session.signal_log = log[-SIGNAL_LOG_CAP:]
    breaks_service.update_pending(db, session)   # restoration + resumption lag, once there's data
    db.commit()

    return live

def invalidate_user_live(user_id: str) -> None:
    """Discard local derived state, including camera and intervention caches."""
    for sid, live in list(_live_sessions.items()):
        if live.get("user_id") == user_id:
            _live_sessions.pop(sid, None)


def drop_live_session(session_id: str) -> None:
    """Forget server-side session state; hardware belongs to the client."""
    _live_sessions.pop(session_id, None)


def reset_ultradian(session_id: str) -> None:
    """A break just ended: the ultradian clock starts again from now."""
    live = _live_sessions.get(session_id)
    if live:
        live["engines"]["ultradian"].reset_after_break()


def clear_live_intervention(session_id: str) -> None:
    """Take the answered prompt off the live screen state."""
    live = _live_sessions.get(session_id)
    if live:
        live["intervention"] = None


def handle_intervention_response(
    db: DBSession,
    session_id: str,
    response: str,
):
    """
    Handle responses from the existing session-based endpoint.

    Threshold persistence is delegated to engine.threshold.
    """

    live = _live_sessions.get(session_id)

    if not live or not live.get("intervention"):
        return {
            "status": "ok",
            "response": response,
        }

    if response not in {"accepted", "dismissed"}:
        return {
            "status": "ok",
            "response": response,
        }

    # Persistent prompts must be answered through the
    # intervention-ID endpoint, not this legacy handler.
    if live["intervention"].get("id"):
        return {
            "status": "error",
            "message": "Use the intervention response endpoint",
        }

    new_threshold = update_threshold(
        db=db,
        user_id=live["user_id"],
        response=response,
    )

    live["engines"]["adaptive_threshold"] = (
        AdaptiveThresholdEngine(threshold=new_threshold)
    )

    clear_live_intervention(session_id)

    return {
        "status": "ok",
        "response": response,
        "adaptive_threshold": new_threshold,
    }

# ── GET STATUS ─────────────────────────
def _status_ultradian_pressure(
    db,
    session,
    live=None,
):
    """
    Calculate status pressure from persistent clock data
    without mutating the live ML engine.
    """
    cycle_seconds = current_ultradian_seconds(
        db,
        session,
        now=_utcnow(),
    )

    engines = (live or {}).get("engines") or {}
    engine = engines.get("ultradian")

    if engine is not None:
        cycle_duration = engine.cycle_seconds

    else:
        params = _learned_params(
            db,
            session.user_id,
        )

        cycle_minutes = int(
            params.get("ultradian_cycle_minutes")
            or params.get("ultradian_period")
            or DEFAULT_ULTRADIAN_CYCLE
        )

        cycle_duration = cycle_minutes * 60

    if cycle_duration <= 0:
        cycle_duration = DEFAULT_ULTRADIAN_CYCLE * 60

    return round(
        min(
            1.0,
            max(0.0, cycle_seconds / cycle_duration),
        ),
        3,
    )

def get_session_status(db: DBSession, session_id: str):
    """
    Returns live status for a session.
    Returns None when the session doesn't exist (router → 404).
    """
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session:
        return None

    if session.end_time is not None:
        return None

    if session.paused_at is not None:
        log = session.signal_log or []
        latest = log[-1] if log else {}

        return {
            "state": "paused",
            "paused": True,
            "paused_at": _as_aware_utc(
                session.paused_at
            ).isoformat(),
            "paused_seconds": session.paused_seconds or 0,
            "focus_score": latest.get("score"),
            "signals": {
                "behavioral": None,
                "ultradian": _status_ultradian_pressure(
                    db,
                    session,
                ),
                "biometric": None,
                "ear": None,
            },
            "heart_rate_bpm": None,
            "intervention": None,
            "adaptive_threshold": get_threshold(
                db,
                session.user_id,
            ),
            "minutes_to_trough": None,
        }

    live = _live_sessions.get(session_id)
    fatigue = current_camera(db, session)

    def _minutes_to_trough() -> Optional[int]:
        """Minutes until the session's learned trough, or None when unknown."""
        if not live:
            return None
        elapsed = elapsed_seconds(
            session,
            now=_utcnow(),
        ) // 60
        return max(0, live["trough_minute"] - elapsed)

    if not live:
        # Session exists but has no in-memory state (e.g. started before a restart):
        # report DB-derived basics instead of inventing a fake healthy session.
        log = session.signal_log or []
        return {
            "state": log[-1].get("state") if log else None,
            "focus_score": round(log[-1]["score"], 1) if log and log[-1].get("score") is not None else None,
            "signals": {
                "behavioral": None,
                "ultradian": _status_ultradian_pressure(
                    db,
                    session,
                ),
                "biometric": fatigue.get("fatigue_score"),
                "ear": min(1.0, fatigue["ear"] * 3) if fatigue.get("ear") is not None else None,
            },
            "intervention": None,
            "adaptive_threshold": get_threshold(
                db,
                session.user_id,
            ),
            "minutes_to_trough": None,
        }

    engines = live.get("engines") or {}

    return {
        "state": live.get("state", "deep_work"),
        "focus_score": round(live["focus_score"], 1) if live.get("focus_score") is not None else None,
        "signals": {
            "behavioral": min(1.0, live.get("keystrokes_per_min", 0) / 40),
            "ultradian": _status_ultradian_pressure(
                db,
                session,
                live,
            ),
            "biometric": fatigue.get("fatigue_score"),
            "ear": min(1.0, fatigue["ear"] * 3) if fatigue.get("ear") is not None else None,
        },
        "heart_rate_bpm": fatigue.get("heart_rate_bpm"),
        "intervention": live.get("intervention"),
        "adaptive_threshold": get_threshold(
            db,
            session.user_id,
        ),
        "minutes_to_trough": _minutes_to_trough(),
    }

def _prepare_learning_data(signal_log):
    """
    Convert DB signal_log → PatternLearner format.
    Keys must match what learning/engine.py reads:
    keystroke_count / window_switches / idle_seconds.
    """

    data = []

    for entry in signal_log:
        data.append({
            "timestamp": entry.get("ts"),

            "input": {
                "keystroke_count": entry.get("keystrokes", 0),
                "window_switches": entry.get("switches", 0),
                "idle_seconds": entry.get("idle", 0),
            },

            "output": {
                "fatigue": entry.get("fatigue"),
                "deviation": entry.get("deviation", 0.0)
            }
        })

    return data

# ── END SESSION ─────────────────────────


# ── END SESSION ─────────────────────────

def _ended_session_payload(db, session, patterns):
    """Build a response without changing persistent session data."""

    log = session.signal_log or []

    break_summary = breaks_service.summary(
        db,
        session.id,
    )

    return {
        "session_id": session.id,
        "focus_score": session.focus_score,
        "actual_duration_min": session.actual_duration_min,
        "events": log[:20],
        "patterns": patterns or {},
        "started_at": (
            _as_aware_utc(session.start_time).isoformat()
            if session.start_time
            else None
        ),
        "ended_at": (
            _as_aware_utc(session.end_time).isoformat()
            if session.end_time
            else None
        ),
        "focus_minutes": session.actual_duration_min,
        "planned_minutes": session.planned_duration_min,
        "demand": session.declared_difficulty,
        "task_text": session.task_description,
        "paused_seconds": session.paused_seconds or 0,
        "breaks_suggested": break_summary["suggested"],
        "breaks_taken": break_summary["taken"],
        "replay_ready": bool(log),
        "learned_updates": session.learned_updates,
    }

def end_session(
    db: DBSession,
    session_id: str,
    self_rated_quality: Optional[int] = None,
):
    # Read the owner ID without modifying the session.
    owner_id = (
        db.query(Session.user_id)
        .filter(Session.id == session_id)
        .scalar()
    )

    if owner_id is None:
        return {"error": "not found"}

    try:
        # Lock user first, matching start_session's lock order.
        user = (
            db.query(User)
            .filter(User.id == owner_id)
            .populate_existing()
            .with_for_update()
            .first()
        )

        session = (
            db.query(Session)
            .filter(Session.id == session_id)
            .populate_existing()
            .with_for_update()
            .first()
        )

        if session is None:
            db.rollback()
            return {"error": "not found"}

        previous_model = (
            user.pattern_model or {}
            if user is not None
            else {}
        )

        # Idempotency: never end or train the same session twice.
        if session.end_time is not None:
            result = _ended_session_payload(
                db,
                session,
                previous_model,
            )

            db.commit()
            _live_sessions.pop(session_id, None)

            return result

        now = _utcnow()

        # Close an active break BEFORE marking the session ended.
        running = breaks_service.active_break(
            db,
            session_id,
            lock=True,
        )

        if running is not None:
            breaks_service.end_break(
                db,
                running,
                None,
                now,
                commit=False,
            )

        # Finalize any ongoing pause.
        if session.paused_at is not None:
            pause_duration = max(
                0,
                int(
                    (
                        now - _as_aware_utc(session.paused_at)
                    ).total_seconds()
                ),
            )

            session.paused_seconds = (
                (session.paused_seconds or 0)
                + pause_duration
            )

            session.paused_at = None

        session.end_time = now
        session.self_rated_quality = self_rated_quality

        log = session.signal_log or []

        scores = [
            entry.get("score", 75)
            for entry in log
        ]

        session.focus_score = (
            int(sum(scores) / len(scores))
            if scores
            else 75
        )

        if session.actual_duration_min is None and session.start_time:
            session.actual_duration_min = (
                elapsed_seconds(session) // 60
            )

        # Learn once, within the same transaction as session ending.
        learning_data = _prepare_learning_data(log)

        learner = PatternLearner()

        patterns = learner.update(
            previous_model,
            learning_data,
        )

        if user is not None:
            user.pattern_model = patterns

        params = patterns.get("parameters", {}) or {}

        session.learned_updates = {
            "ultradian_cycle_minutes": params.get(
                "ultradian_cycle_minutes"
            ),
            "trough_minute": params.get("trough_minute"),
            "sessions_in_model": len(
                params.get("_session_lengths") or []
            ),
            "trough_samples": len(
                params.get("_trough_history") or []
            ),
        }

        db.flush()
        db.refresh(session)

        result = _ended_session_payload(
            db,
            session,
            patterns,
        )
        # One commit for session, break and personalized learning.
        db.commit()

    except Exception:
        db.rollback()
        raise

    # Clear live state only after successful persistence.
    _live_sessions.pop(session_id, None)

    return result
