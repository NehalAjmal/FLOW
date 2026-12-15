# session_control/service.py
# The session calls the Flutter app makes that the original /session router
# didn't have, in the shapes of frontend/CONTRACT_NOTES.md section 3:
#   GET  /session/active             the running session, so the timer survives an app restart
#   GET  /session/{id}/state         live status (the app polls this; it replaces the SSE stream)
#   POST /session/{id}/pause|resume  stop the timer and the prompts for a while
#   POST /session/{id}/extend        add minutes to the plan
#   POST /session/{id}/end           end it and return the summary
# Plus the "why this nudge?" explainer for an intervention.

from datetime import datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy.orm import Session as DBSession

from db_models.intervention import Intervention
from db_models.session import Session
from db_models.user import User
from engine.decision import DecisionEngine, compute_trough_pressure
from history.service import session_summary
from insights.service import NUDGE_LINE_SCORE, _aware, _iso, current_state
from interventions.service import get_settings

STALE_HOURS = 12            # an unfinished session older than this was abandoned
PENDING_MIN = 10            # an unanswered prompt older than this is no longer "pending"
PAUSE_HOLD = timedelta(hours=STALE_HOURS)   # how long a session pause holds prompts back at most
THRESHOLD = 1 - NUDGE_LINE_SCORE / 100      # 0.5: pressure at the nudge line (score 50)

SIGNAL_NAMES = ["deviation", "fatigue", "ultradian", "biometric"]


class NotFound(Exception):
    pass


def own(db: DBSession, session_id: str, user: User) -> Session:
    s = db.get(Session, session_id)
    if s is None or s.user_id != user.id:
        raise NotFound()               # someone else's session looks the same as a missing one
    return s


def active_session(db: DBSession, user: User, now: datetime) -> Optional[Session]:
    s = (db.query(Session).filter(Session.user_id == user.id, Session.end_time.is_(None))
         .order_by(Session.start_time.desc()).first())
    if s is None or s.start_time is None or now - _aware(s.start_time) > timedelta(hours=STALE_HOURS):
        return None
    return s


def paused_total(s: Session, now: datetime) -> int:
    """Seconds paused so far, including a pause that is still going on."""
    total = s.paused_seconds or 0
    if s.paused_at:
        total += int((now - _aware(s.paused_at)).total_seconds())
    return total


def pending_intervention(db: DBSession, s: Session, now: datetime) -> Optional[Intervention]:
    row = (db.query(Intervention)
           .filter(Intervention.session_id == s.id, Intervention.response.is_(None))
           .order_by(Intervention.shown_at.desc()).first())
    if row and now - _aware(row.shown_at) <= timedelta(minutes=PENDING_MIN):
        return row
    return None


def flow_state(db: DBSession, user: User, s: Session, now: datetime) -> str:
    """steady | approaching_break | break_due | paused (contract section 3)."""
    if s.paused_at:
        return "paused"
    return current_state(db, user, now) or "steady"


def active_json(db: DBSession, user: User, s: Session, now: datetime) -> dict:
    pending = pending_intervention(db, s, now)
    return {
        "session_id": s.id,
        "started_at": _iso(s.start_time),
        "planned_minutes": s.planned_duration_min,
        "demand": s.declared_difficulty or "moderate",
        "task_text": s.task_description or None,
        "state": flow_state(db, user, s, now),
        "pending_intervention": pending.id if pending else None,
        "paused": s.paused_at is not None,
        "paused_seconds": paused_total(s, now),
    }


# ── pause / resume / extend / end ────────────────────────

def pause(db: DBSession, user: User, s: Session, now: datetime) -> None:
    if s.paused_at or s.end_time:
        return
    settings = get_settings(db, user.id)      # first, so creating the row can't undo paused_at
    s.paused_at = now
    hold = now + PAUSE_HOLD
    if not settings.paused_until or _aware(settings.paused_until) < hold:
        settings.paused_until = hold          # gating then blocks prompts while paused
    db.commit()


def resume(db: DBSession, user: User, s: Session, now: datetime) -> None:
    if not s.paused_at:
        return
    started = _aware(s.paused_at)
    s.paused_seconds = (s.paused_seconds or 0) + int((now - started).total_seconds())
    s.paused_at = None
    settings = get_settings(db, user.id)
    # Only lift the prompt hold this pause set, not a longer one the user set in Settings.
    if settings.paused_until and abs(_aware(settings.paused_until) - (started + PAUSE_HOLD)) < timedelta(seconds=2):
        settings.paused_until = None
    db.commit()


def extend(db: DBSession, s: Session, minutes: int) -> None:
    s.planned_duration_min = (s.planned_duration_min or 0) + minutes
    db.commit()


def finish(db: DBSession, user: User, s: Session, now: datetime) -> dict:
    resume(db, user, s, now)                  # a paused session ends un-paused
    from sessions import service as sessions_service   # lazy: it loads the camera code
    sessions_service.end_session(db=db, session_id=s.id)
    db.refresh(s)
    from study import upload as study      # beta study: no-op unless PARTICIPANT_CODE is set
    study.queue_session(db, s)
    return {"summary": session_summary(db, s), "replay_ready": True}


# ── live state ───────────────────────────────────────────

def _last_tick(s: Session) -> Optional[dict]:
    for e in reversed(s.signal_log or []):
        if e.get("score") is not None:
            return e
    return None


def pressure_parts(tick: Optional[dict]) -> dict:
    """Each available signal as pressure (1 = pushing hardest toward a break), with the
    decision engine's own weights renormalised over the available signals.
    The engine works in focus terms (1 = good); pressure is 1 minus that, so the
    weighted pressures add up to 1 - focus score, i.e. combined_score."""
    if not tick:
        return {}
    out = DecisionEngine().compute(**{k: tick.get(k) for k in SIGNAL_NAMES})
    return {n: {"value": 1 - c["value"], "weight": c["weight"]}
            for n, c in (out.get("contributions") or {}).items()}


def signals_from_tick(tick: Optional[dict]) -> List[dict]:
    parts = pressure_parts(tick)
    if not parts:
        return []
    return [{"name": n, "value": round(parts[n]["value"], 3) if n in parts else None,
             "weight": round(parts[n]["weight"], 3) if n in parts else 0.0}
            for n in SIGNAL_NAMES]


def live_state(db: DBSession, user: User, s: Session, now: datetime) -> dict:
    """GET /session/{id}/state: the contract's SessionStatus, plus what the app needs
    to raise its events (intervention, break_due, session_ended) when it polls."""
    tick = _last_tick(s)
    end = _aware(s.end_time) if s.end_time else now
    elapsed = (end - _aware(s.start_time)).total_seconds() - paused_total(s, end)
    pending = pending_intervention(db, s, now) if not s.end_time else None
    settings = get_settings(db, user.id)
    return {
        "session_id": s.id,
        "elapsed_min": max(0, int(elapsed // 60)),
        # pressure: 0 = fully focused, THRESHOLD (0.5) = the nudge line (score 50)
        "combined_score": round(1 - tick["score"] / 100, 3) if tick else None,
        "threshold": THRESHOLD,
        "signals": signals_from_tick(tick),
        "state": "ended" if s.end_time else flow_state(db, user, s, now),
        "intervention_id": pending.id if pending else None,
        "delivery_mode": settings.delivery_mode or "advisory",
        "suggested_break_sec": settings.break_length_sec or 300,
        "ended": s.end_time is not None,
    }


# ── "why this nudge?" ────────────────────────────────────

LABELS = {"trough": "your usual focus dip",
          "deviation": "how your activity compares with usual for this kind of work",
          "fatigue": "signs of tiredness from the camera",
          "ultradian": "how far into your focus cycle you are",
          "biometric": "heart-rate readiness"}
SHORT_REASON = {"trough": "You're near the point where your focus usually dips.",
                "fatigue": "Signs of tiredness have been building for a few minutes.",
                "distracted": "Your activity has looked scattered for a few minutes.",
                "passive": "You've been mostly idle for a few minutes.",
                "stuck": "You've been on the same thing without progress for a while."}


def short_reason(kind: str) -> str:
    return SHORT_REASON.get(kind, "Your focus pattern changed.")


def _tick_at(s: Session, at: datetime) -> Optional[dict]:
    """The last scored tick at or before `at` (the moment the prompt was shown)."""
    best = None
    for e in s.signal_log or []:
        if e.get("score") is None or not e.get("at"):
            continue
        if _aware(datetime.fromisoformat(e["at"])) <= at + timedelta(seconds=1):
            best = e
    return best or _last_tick(s)


def explain(db: DBSession, user: User, row: Intervention, detail: str) -> dict:
    s = db.get(Session, row.session_id)
    shown = _aware(row.shown_at)
    tick = _tick_at(s, shown) if s else None

    contributions = []
    score = None
    if tick:
        # contribution = value x weight / sum of available weights (contract section 4),
        # in pressure terms so the parts explain combined_score = 1 - focus score.
        for name, c in pressure_parts(tick).items():
            contributions.append({"name": name, "value": round(c["value"], 3), "weight": round(c["weight"], 3),
                                  "contribution": round(c["value"] * c["weight"], 3)})
        params = ((user.pattern_model or {}).get("parameters") or {})
        if params.get("trough_minute") and s and s.start_time:
            minute = int((shown - _aware(s.start_time)).total_seconds() // 60)
            tp = compute_trough_pressure(minute, int(params["trough_minute"]))
            if tp:
                contributions.append({"name": "trough", "value": round(tp, 3), "weight": 0.2,
                                      "contribution": round(0.2 * tp, 3)})
        score = tick["score"] / 100

    # The biggest part of the pressure is the main reason (a trough prompt is about the dip).
    primary = max(contributions, key=lambda c: c["contribution"], default=None)
    primary_name = "trough" if row.kind == "trough" else (primary["name"] if primary else None)

    if detail == "short":
        contributions = sorted(contributions, key=lambda c: abs(c["contribution"]), reverse=True)[:2]

    headline = short_reason(row.kind)
    if score is not None:
        headline += f" Your focus score was {round(score * 100)}; prompts start at {round(NUDGE_LINE_SCORE)}."
    return {
        "intervention_id": row.id,
        "detail": detail,
        "headline": headline,
        "primary_driver": LABELS.get(primary_name, ""),
        "contributions": contributions,
        "combined_score": round(1 - score, 3) if score is not None else None,
        "threshold": THRESHOLD,
    }


def app_explanation(kind: str, snap: dict, detail: str) -> dict:
    """The app's "Why?" fields, built from the explanation snapshot the engine stored
    when the prompt was shown (engine/explainer.py). Pressure terms: 1 = pushing
    hardest toward a break, so combined_score = 1 - focus score."""
    parts = []
    for name, sig in (snap.get("signals") or {}).items():
        if not sig.get("available") or sig.get("weight") is None or sig.get("focus_value") is None:
            continue
        value = 1 - float(sig["focus_value"])
        weight = float(sig["weight"])
        parts.append({"name": name, "value": round(value, 3), "weight": round(weight, 3),
                      "contribution": round(value * weight, 3)})
    trough = float(snap.get("trough_pressure") or 0)
    if trough > 0:
        parts.append({"name": "trough", "value": round(trough, 3), "weight": 0.2,
                      "contribution": round(0.2 * trough, 3)})
    primary = max(parts, key=lambda c: c["contribution"], default=None)
    primary_name = "trough" if kind == "trough" else (primary["name"] if primary else None)
    if detail == "short":
        parts = sorted(parts, key=lambda c: c["contribution"], reverse=True)[:2]
    focus = snap.get("focus_score")
    threshold = snap.get("adaptive_threshold")
    return {
        "detail": detail,
        "headline": snap.get("reason") or short_reason(kind),
        "primary_driver": LABELS.get(primary_name, ""),
        "contributions": parts,
        "combined_score": round(1 - float(focus), 3) if focus is not None else None,
        "threshold": round(1 - float(threshold), 3) if threshold is not None else THRESHOLD,
    }
