# study/upload.py
# Beta study: when a session ends, send one row of numbers to the study's Google Sheet.
#
# It only runs when PARTICIPANT_CODE and STUDY_URL are set in .env (the tester package
# sets them; a normal install has neither, so it never sends anything).
#
# What is sent: counts, times and ratings for the session, tagged with the participant
# code (e.g. "P07"). Never sent: the task text, window titles, keystroke logs, camera
# data, the user's name or email.
#
# Rows wait in study_outbox.jsonl next to this backend until the sheet accepts them,
# so a session ended offline is sent the next time FLOW starts.
#
# Beta fix (Dec 2026). Rows were only made when the tester pressed End in the app,
# and only sent then or at the next start, with no record of failures. Now:
#   - a background sync runs at start-up and every SYNC_MINUTES. It sends every
#     session that ended, and every session left open (the app was quit or the
#     laptop shut) once it has had no activity for ABANDON_MINUTES, marked
#     ended_by="not_ended". It also re-sends a row when it changed, e.g. when the
#     1-5 ratings come in after the end screen (the sheet script replaces the row).
#   - study_sent.json remembers what each session's row looked like when it was sent.
#   - every failure is written to the log (runtime\logs) with the sheet's reply.
#   - so the first start of a fixed copy also sends all the sessions already on that laptop.

import hashlib
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from typing import Optional

import requests
from sqlalchemy.orm import Session as DBSession

from config import settings
from db_models.breaks import Break
from db_models.intervention import Intervention
from db_models.rating import Rating
from db_models.session import Session
from history.service import session_summary
from insights.service import NUDGE_LINE_SCORE

# Next to the backend, except on a Mac, where the app bundle can be read-only and
# the launcher points FLOW_DATA_DIR at ~/Library/Application Support/FLOW.
_DATA = Path(os.environ.get("FLOW_DATA_DIR") or Path(__file__).resolve().parent.parent)
OUTBOX = _DATA / "study_outbox.jsonl"
SENT = _DATA / "study_sent.json"
TICK_MIN = 0.5            # the agent sends one tick every 30 s
SYNC_MINUTES = 5          # how often the background sync runs
ABANDON_MINUTES = 30      # an open session with no activity for this long was left, not live
_lock = threading.Lock()
_started = False


def _log(text: str) -> None:
    print(f"FLOW study upload: {text}", file=sys.stderr, flush=True)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _last_activity(s: Session) -> Optional[datetime]:
    """Server time of the last agent tick, else the session start."""
    for e in reversed(s.signal_log or []):
        at = e.get("at")
        if at:
            try:
                return _aware(datetime.fromisoformat(at))
            except ValueError:
                pass
    return _aware(s.start_time)


def enabled() -> bool:
    return bool(settings.participant_code and settings.study_url)


def _avg(values) -> Optional[float]:
    values = [v for v in values if v is not None]
    return round(mean(values), 2) if values else None


def session_record(db: DBSession, s: Session) -> dict:
    """One row for the sheet. Only numbers and categories, nothing the person typed."""
    summary = session_summary(db, s)
    prompts = db.query(Intervention).filter(Intervention.session_id == s.id).all()
    breaks = db.query(Break).filter(Break.session_id == s.id).all()
    ratings = db.query(Rating).filter(Rating.session_id == s.id).all()
    scores = [e["score"] for e in (s.signal_log or []) if e.get("score") is not None]
    if s.end_time is None:                       # left open: count it up to the last activity
        last = _last_activity(s)
        summary = session_summary(db, s, until=last)
        summary["ended_at"] = last.isoformat() if last else None

    def responses(value):
        return sum(1 for p in prompts if (p.response or "unanswered") == value)

    def rating(kind):
        return _avg(r.value for r in ratings if r.kind == kind)

    return {
        "participant": settings.participant_code,
        "session_id": s.id,                      # a random id, links rows of the same session
        "ended_by": "app" if s.end_time is not None else "not_ended",
        "started_at": summary["started_at"],
        "ended_at": summary["ended_at"],
        "demand": s.declared_difficulty,
        "planned_minutes": s.planned_duration_min,
        "focus_minutes": summary["focus_minutes"],
        "paused_minutes": round((s.paused_seconds or 0) / 60, 1),
        "mean_focus_score": _avg(scores),
        "min_focus_score": min(scores) if scores else None,
        "minutes_below_nudge_line": round(sum(TICK_MIN for x in scores if x < NUDGE_LINE_SCORE), 1),
        "camera_used": any(e.get("fatigue") is not None for e in (s.signal_log or [])),
        "prompts_shown": len(prompts),
        "prompts_accepted": responses("accepted"),
        "prompts_dismissed": responses("dismissed"),
        "prompts_snoozed": responses("snoozed"),
        "prompts_overridden": responses("overridden"),
        "prompts_unanswered": responses("unanswered"),
        "prompts_reported_wrong": sum(1 for p in prompts if p.report_reason),
        "prompt_kinds": ",".join(sorted({p.kind for p in prompts})),
        "breaks_suggested": summary["breaks_suggested"],
        "breaks_taken": summary["breaks_taken"],
        "mean_break_minutes": _avg(b.duration_actual_min for b in breaks if b.taken),
        "mean_restoration": _avg(b.restoration_score for b in breaks),
        "mean_resumption_lag_sec": _avg(b.resumption_lag_sec for b in breaks),
        "rating_focus": rating("focus"),
        "rating_fatigue": rating("fatigue"),
        "rating_post_break_focus": rating("post_break_focus"),
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _post(row: dict) -> bool:
    try:
        r = requests.post(settings.study_url, json={"token": settings.study_token, "row": row}, timeout=30)
    except requests.RequestException as e:
        _log(f"could not reach the sheet ({type(e).__name__}: {e})")
        return False
    if r.status_code == 200 and r.text.strip() == "ok":
        return True
    # "denied" = STUDY_TOKEN doesn't match TOKEN in the script. An HTML page = the URL
    # is not the /exec web app URL, or the deployment isn't "Who has access: Anyone".
    _log(f"sheet did not accept session {row.get('session_id', '?')[:8]}: "
         f"HTTP {r.status_code}, reply {r.text[:200]!r}")
    return False


def flush() -> int:
    """Send everything waiting in the outbox; keep what failed. Returns how many were sent."""
    if not enabled():
        return 0
    with _lock:
        if not OUTBOX.exists():
            return 0
        rows = [json.loads(line) for line in OUTBOX.read_text(encoding="utf-8").splitlines() if line.strip()]
        left = [row for row in rows if not _post(row)]
        if left:
            OUTBOX.write_text("".join(json.dumps(r) + "\n" for r in left), encoding="utf-8")
        else:
            OUTBOX.unlink()
        return len(rows) - len(left)


def _fingerprint(row: dict) -> str:
    same = {k: v for k, v in row.items() if k != "sent_at"}
    return hashlib.sha1(json.dumps(same, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _read_sent() -> dict:
    try:
        return json.loads(SENT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _queue_row(row: dict) -> bool:
    """Put a row in the outbox unless the same row was queued before. True if queued."""
    with _lock:
        sent = _read_sent()
        mark = _fingerprint(row)
        if sent.get(row["session_id"]) == mark:
            return False
        with OUTBOX.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        sent[row["session_id"]] = mark
        SENT.write_text(json.dumps(sent), encoding="utf-8")
        return True


def queue_session(db: DBSession, s: Session, background: bool = True) -> None:
    """Called when a session ends: save its row to the outbox, then try to send."""
    if not enabled():
        return
    try:
        _queue_row(session_record(db, s))
    except Exception as e:                      # never break the end screen over the study
        _log(f"could not make the row for session {s.id[:8]}: {e!r}")
        return
    if background:
        threading.Thread(target=flush, daemon=True).start()   # don't make the app wait for the network
    else:
        flush()


def sync(db: DBSession, now: Optional[datetime] = None) -> int:
    """Queue a row for every session that ended or was left open, if it is new or
    changed since it was last sent. Returns how many rows were queued."""
    if not enabled():
        return 0
    now = now or datetime.now(timezone.utc)
    queued = 0
    for s in db.query(Session).all():
        if s.end_time is None:
            last = _last_activity(s)
            if last is None or (now - last).total_seconds() < ABANDON_MINUTES * 60:
                continue                        # still running
        try:
            queued += _queue_row(session_record(db, s))
        except Exception as e:
            _log(f"could not make the row for session {s.id[:8]}: {e!r}")
    return queued


def _loop() -> None:
    from db_models.base import SessionLocal
    while True:
        try:
            db = SessionLocal()
            try:
                n = sync(db)
            finally:
                db.close()
            sent = flush()
            if n or sent:
                _log(f"queued {n} row(s), sent {sent}")
        except Exception as e:
            _log(f"sync failed: {e!r}")
        time.sleep(SYNC_MINUTES * 60)


def flush_in_background() -> None:
    """At start-up: start the background sync (no-op unless PARTICIPANT_CODE and STUDY_URL are set)."""
    global _started
    if enabled() and not _started:
        _started = True
        _log(f"on, participant {settings.participant_code}")
        threading.Thread(target=_loop, daemon=True).start()
    elif not enabled() and (settings.participant_code or settings.study_url):
        _log("off: PARTICIPANT_CODE and STUDY_URL must both be set in .env")
