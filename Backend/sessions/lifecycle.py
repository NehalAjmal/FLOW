from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session as DBSession

from db_models.session import Session


def utcnow():
    return datetime.now(timezone.utc)


def aware(dt):
    if dt is None:
        return None

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)

    return dt.astimezone(timezone.utc)


def elapsed_seconds(session, now=None):
    if session.start_time is None:
        return 0

    stop = aware(
        session.end_time
        or session.paused_at
        or now
        or utcnow()
    )

    elapsed = (
        stop - aware(session.start_time)
    ).total_seconds()

    return max(
        0,
        int(elapsed) - (session.paused_seconds or 0),
    )


def active_payload(session):
    paused = session.paused_at is not None

    return {
        "session_id": session.id,
        "started_at": (
            aware(session.start_time).isoformat()
            if session.start_time
            else None
        ),
        "planned_minutes": session.planned_duration_min,
        "demand": session.declared_difficulty,
        "task_text": session.task_description,
        "state": "paused" if paused else "steady",
        "paused": paused,
        "paused_at": (
            aware(session.paused_at).isoformat()
            if paused
            else None
        ),
        "paused_seconds": session.paused_seconds or 0,
        "elapsed_min": elapsed_seconds(session) // 60,
    }


def get_active_session(db: DBSession, user_id: str):
    return (
        db.query(Session)
        .filter(
            Session.user_id == user_id,
            Session.end_time.is_(None),
        )
        .order_by(
            Session.start_time.desc(),
            Session.id.desc(),
        )
        .first()
    )


def load_running_session(
    db: DBSession,
    session_id: str,
    user_id: str,
):
    session = (
        db.query(Session)
        .filter(Session.id == session_id)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if session is None:
        raise HTTPException(
            status_code=404,
            detail="Session not found",
        )

    if session.user_id != user_id:
        raise HTTPException(
            status_code=403,
            detail="Access denied",
        )

    if session.end_time is not None:
        raise HTTPException(
            status_code=409,
            detail="Session has already ended",
        )

    return session


def pause_session(
    db: DBSession,
    session_id: str,
    user_id: str,
):
    session = load_running_session(
        db, session_id, user_id
    )

    if session.paused_at is None:
        session.paused_at = utcnow()

    from sessions.service import drop_live_session

    db.flush()
    drop_live_session(session_id)

    db.commit()
    db.refresh(session)

    return active_payload(session)


def resume_session(
    db: DBSession,
    session_id: str,
    user_id: str,
):
    session = load_running_session(
        db, session_id, user_id
    )

    if session.paused_at is not None:
        duration = max(
            0,
            int(
                (
                    utcnow() - aware(session.paused_at)
                ).total_seconds()
            ),
        )

        session.paused_seconds = (
            (session.paused_seconds or 0) + duration
        )

        session.paused_at = None

    db.commit()
    db.refresh(session)

    return active_payload(session)


def extend_session(
    db: DBSession,
    session_id: str,
    user_id: str,
    minutes: int,
):
    if type(minutes) is not int or not 1 <= minutes <= 120:
        raise HTTPException(
            status_code=422,
            detail="Extension must be between 1 and 120 minutes",
        )

    session = load_running_session(
        db, session_id, user_id
    )

    session.planned_duration_min = (
        (session.planned_duration_min or 0) + minutes
    )

    db.commit()
    db.refresh(session)

    return active_payload(session)

def total_paused_seconds(session, now=None):
    """Completed pauses plus the elapsed portion of any current pause."""
    now = aware(now or utcnow())

    total = session.paused_seconds or 0

    if session.paused_at is not None:
        total += max(
            0,
            int(
                (now - aware(session.paused_at)).total_seconds()
            ),
        )

    return total


def ultradian_elapsed_seconds(session, last_break_end=None, now=None):
    """Elapsed cycle time excluding pauses since the last completed break."""
    now = aware(now or utcnow())

    if session.end_time is not None:
        now = min(now, aware(session.end_time))

    anchor = aware(last_break_end or session.start_time)

    if anchor is None:
        return 0

    wall_seconds = max(
        0,
        int((now - anchor).total_seconds()),
    )

    pause_offset = (
        session.ultradian_pause_offset or 0
        if last_break_end is not None
        else 0
    )

    cycle_paused_seconds = max(
        0,
        total_paused_seconds(session, now) - pause_offset,
    )

    return max(
        0,
        wall_seconds - cycle_paused_seconds,
    )

def current_ultradian_seconds(
    db: DBSession,
    session: Session,
    now=None,
    *,
    lock: bool = False,
):
    """
    Calculate the current ultradian cycle using persisted
    session, pause and break information.

    Active breaks freeze the cycle at their saved snapshot.
    Completed breaks reset the cycle.
    """
    from db_models.breaks import Break

    now = aware(now or utcnow())

    query = db.query(Break).filter(
        Break.session_id == session.id,
        Break.taken.is_(True),
    )

    active_query = query.filter(
        Break.ended_at.is_(None),
    )

    completed_query = query.filter(
        Break.ended_at.isnot(None),
    ).order_by(
        Break.ended_at.desc(),
    )

    if lock:
        active_query = (
            active_query.populate_existing()
            .with_for_update()
        )

        completed_query = (
            completed_query.populate_existing()
            .with_for_update()
        )

    active = active_query.first()

    if (
        active is not None
        and active.ultradian_elapsed_at_start is not None
    ):
        return max(
            0,
            active.ultradian_elapsed_at_start,
        )

    last_break = completed_query.first()

    last_break_end = (
        last_break.ended_at
        if last_break is not None
        else None
    )

    # Compatibility fallback for breaks created before
    # the snapshot migration.
    if active is not None and active.taken_at is not None:
        now = min(now, aware(active.taken_at))

    return ultradian_elapsed_seconds(
        session,
        last_break_end=last_break_end,
        now=now,
    )
