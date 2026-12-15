from consent.service import set_user_consent
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db_models
from db_models.base import Base
from db_models.session import Session
from db_models.user import User
from sessions import lifecycle, service


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(engine)
    database = sessionmaker(bind=engine)()

    database.add_all([
        User(
            id="u1",
            full_name="Test User",
            email="u1@example.com",
            password_hash="test",
        ),
        User(
            id="u2",
            full_name="Other User",
            email="u2@example.com",
            password_hash="test",
        ),
    ])

    database.commit()
    set_user_consent(database, "u1", "behavior", True)

    database.add(
        Session(
            id="s1",
            user_id="u1",
            start_time=NOW - timedelta(minutes=20),
            planned_duration_min=60,
            declared_difficulty="moderate",
            signal_log=[],
        )
    )

    database.commit()

    monkeypatch.setattr(service, "_live_sessions", {})
    monkeypatch.setattr(lifecycle, "utcnow", lambda: NOW)
    monkeypatch.setattr(service, "_utcnow", lambda: NOW)

    try:
        yield database
    finally:
        database.close()
        engine.dispose()


def test_active_session(db):
    session = lifecycle.get_active_session(db, "u1")
    assert session.id == "s1"
    assert lifecycle.get_active_session(db, "u2") is None


def test_pause_persists(db):
    result = lifecycle.pause_session(db, "s1", "u1")

    assert result["paused"] is True
    assert result["state"] == "paused"
    assert result["elapsed_min"] == 20

    db.expire_all()

    session = db.get(Session, "s1")
    assert lifecycle.aware(session.paused_at) == NOW


def test_repeated_pause_preserves_timestamp(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=5),
    )

    result = lifecycle.pause_session(db, "s1", "u1")

    assert result["paused_at"] == NOW.isoformat()
    assert result["elapsed_min"] == 20


def test_elapsed_time_freezes_while_paused(db):
    lifecycle.pause_session(db, "s1", "u1")
    session = db.get(Session, "s1")

    assert lifecycle.elapsed_seconds(
        session,
        now=NOW + timedelta(minutes=10),
    ) == 1200


def test_resume_excludes_pause_duration(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=10),
    )

    result = lifecycle.resume_session(db, "s1", "u1")

    assert result["paused"] is False
    assert result["paused_at"] is None
    assert result["paused_seconds"] == 600
    assert result["elapsed_min"] == 20


def test_repeated_resume_does_not_double_count(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=10),
    )

    lifecycle.resume_session(db, "s1", "u1")
    result = lifecycle.resume_session(db, "s1", "u1")

    assert result["paused_seconds"] == 600


def test_multiple_pauses(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=5),
    )
    lifecycle.resume_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=15),
    )
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=20),
    )
    result = lifecycle.resume_session(db, "s1", "u1")

    assert result["paused_seconds"] == 600
    assert result["elapsed_min"] == 30


def test_extend_session(db):
    result = lifecycle.extend_session(db, "s1", "u1", 15)

    assert result["planned_minutes"] == 75

    db.expire_all()
    assert db.get(Session, "s1").planned_duration_min == 75


@pytest.mark.parametrize("minutes", [0, -1, 121, True, 1.5])
def test_invalid_extension(db, minutes):
    with pytest.raises(HTTPException) as exc:
        lifecycle.extend_session(db, "s1", "u1", minutes)

    assert exc.value.status_code == 422
    assert db.get(Session, "s1").planned_duration_min == 60


@pytest.mark.parametrize("action", ["pause", "resume", "extend"])
def test_cross_user_access_denied(db, action):
    fn = getattr(lifecycle, f"{action}_session")
    args = ("s1", "u2", 15) if action == "extend" else ("s1", "u2")

    with pytest.raises(HTTPException) as exc:
        fn(db, *args)

    assert exc.value.status_code == 403


def test_unknown_session(db):
    with pytest.raises(HTTPException) as exc:
        lifecycle.pause_session(db, "missing", "u1")

    assert exc.value.status_code == 404


def test_ended_session_cannot_pause(db):
    session = db.get(Session, "s1")
    session.end_time = NOW
    db.commit()

    with pytest.raises(HTTPException) as exc:
        lifecycle.pause_session(db, "s1", "u1")

    assert exc.value.status_code == 409


def test_paused_signal_rejected_without_mutation(db):
    lifecycle.pause_session(db, "s1", "u1")

    with pytest.raises(HTTPException) as exc:
        service.ingest_signal(
            db=db,
            session_id="s1",
            keystroke_count=20,
            window_switches=3,
            idle_seconds=2,
            mouse_distance_px=0,
            active_window="development",
            timestamp=NOW.isoformat(),
        )

    assert exc.value.status_code == 409

    db.expire_all()

    session = db.get(Session, "s1")

    assert session.signal_log == []
    assert session.interventions_total == 0
    assert "s1" not in service._live_sessions


def test_active_session_survives_live_state_loss(db):
    lifecycle.pause_session(db, "s1", "u1")
    service._live_sessions.clear()

    factory = sessionmaker(bind=db.get_bind())

    with factory() as new_db:
        session = lifecycle.get_active_session(new_db, "u1")
        result = lifecycle.active_payload(session)

        assert result["session_id"] == "s1"
        assert result["paused"] is True
        assert result["elapsed_min"] == 20


def test_duplicate_active_session_rejected(db):
    with pytest.raises(HTTPException) as exc:
        service.start_session(
            db=db,
            user_id="u1",
            task_description="Another task",
            declared_difficulty="moderate",
            planned_duration_min=30,
        )

    assert exc.value.status_code == 409

    count = (
        db.query(Session)
        .filter(
            Session.user_id == "u1",
            Session.end_time.is_(None),
        )
        .count()
    )

    assert count == 1


def test_paused_session_prevents_duplicate_start(db):
    lifecycle.pause_session(db, "s1", "u1")

    with pytest.raises(HTTPException) as exc:
        service.start_session(
            db=db,
            user_id="u1",
            task_description="Another task",
            declared_difficulty="moderate",
            planned_duration_min=30,
        )

    assert exc.value.status_code == 409


def test_ultradian_excludes_completed_pause(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=10),
    )

    lifecycle.resume_session(db, "s1", "u1")

    session = db.get(Session, "s1")

    elapsed = lifecycle.ultradian_elapsed_seconds(
        session,
        now=NOW + timedelta(minutes=15),
    )

    assert elapsed == 25 * 60


def test_ultradian_freezes_during_current_pause(db):
    lifecycle.pause_session(db, "s1", "u1")

    session = db.get(Session, "s1")

    elapsed = lifecycle.ultradian_elapsed_seconds(
        session,
        now=NOW + timedelta(minutes=30),
    )

    assert elapsed == 20 * 60


def test_ultradian_resets_after_break(db):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db,
        session,
        None,
        NOW,
    )

    break_end = NOW + timedelta(minutes=10)

    breaks_service.end_break(
        db,
        row,
        10,
        break_end,
    )

    assert lifecycle.ultradian_elapsed_seconds(
        session,
        last_break_end=break_end,
        now=break_end,
    ) == 0

    assert lifecycle.ultradian_elapsed_seconds(
        session,
        last_break_end=break_end,
        now=break_end + timedelta(minutes=5),
    ) == 300


def test_pause_before_break_not_subtracted_twice(
    db, monkeypatch
):
    from breaks_app import service as breaks_service

    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=10),
    )

    lifecycle.resume_session(db, "s1", "u1")

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db,
        session,
        None,
        NOW + timedelta(minutes=20),
    )

    break_end = NOW + timedelta(minutes=30)

    breaks_service.end_break(
        db,
        row,
        10,
        break_end,
    )

    assert session.ultradian_pause_offset == 600

    assert lifecycle.ultradian_elapsed_seconds(
        session,
        last_break_end=break_end,
        now=break_end + timedelta(minutes=5),
    ) == 300


def test_pause_after_break_excluded(db, monkeypatch):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db, session, None, NOW
    )

    break_end = NOW + timedelta(minutes=10)

    breaks_service.end_break(
        db, row, 10, break_end
    )

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: break_end + timedelta(minutes=5),
    )

    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: break_end + timedelta(minutes=15),
    )

    lifecycle.resume_session(db, "s1", "u1")

    assert lifecycle.ultradian_elapsed_seconds(
        session,
        last_break_end=break_end,
        now=break_end + timedelta(minutes=20),
    ) == 600


def test_break_ends_during_pause(db, monkeypatch):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db, session, None, NOW
    )

    lifecycle.pause_session(db, "s1", "u1")

    break_end = NOW + timedelta(minutes=10)

    breaks_service.end_break(
        db, row, 10, break_end
    )

    assert session.ultradian_pause_offset == 600

    assert lifecycle.ultradian_elapsed_seconds(
        session,
        last_break_end=break_end,
        now=break_end + timedelta(minutes=5),
    ) == 0

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: break_end + timedelta(minutes=5),
    )

    lifecycle.resume_session(db, "s1", "u1")

    assert lifecycle.ultradian_elapsed_seconds(
        session,
        last_break_end=break_end,
        now=break_end + timedelta(minutes=10),
    ) == 300


def test_ultradian_rehydrates_after_pause(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    resume_time = NOW + timedelta(minutes=10)

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: resume_time,
    )

    lifecycle.resume_session(db, "s1", "u1")

    monkeypatch.setattr(
        service,
        "_utcnow",
        lambda: resume_time,
    )

    service._live_sessions.clear()

    session = db.get(Session, "s1")

    live = service._rehydrate_live(db, session)

    engine = live["engines"]["ultradian"]

    assert engine.get_elapsed_minutes() == pytest.approx(
        20,
        abs=0.05,
    )

    assert engine.compute() == pytest.approx(
        20 / 90,
        abs=0.001,
    )


def test_end_paused_session(db, monkeypatch):
    lifecycle.pause_session(db, "s1", "u1")

    end_time = NOW + timedelta(minutes=10)

    monkeypatch.setattr(
        service, "_utcnow", lambda: end_time
    )

    result = service.end_session(db, "s1")
    session = db.get(Session, "s1")

    assert result["actual_duration_min"] == 20
    assert session.paused_seconds == 600
    assert session.paused_at is None
    assert lifecycle.aware(session.end_time) == end_time
    assert lifecycle.get_active_session(db, "u1") is None


def test_end_session_during_break(db, monkeypatch):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db, session, None, NOW
    )

    end_time = NOW + timedelta(minutes=5)

    monkeypatch.setattr(
        service, "_utcnow", lambda: end_time
    )

    service.end_session(db, "s1")

    db.refresh(row)
    db.refresh(session)

    assert lifecycle.aware(row.ended_at) == end_time
    assert row.duration_actual_min == 5
    assert lifecycle.aware(session.end_time) == end_time
    assert breaks_service.active_break(db, "s1") is None


def test_end_session_is_idempotent(db, monkeypatch):
    calls = []

    original_update = service.PatternLearner.update

    def counted_update(self, previous_model, learning_data):
        calls.append(1)

        return original_update(
            self,
            previous_model,
            learning_data,
        )

    monkeypatch.setattr(
        service.PatternLearner,
        "update",
        counted_update,
    )

    first = service.end_session(
        db, "s1", self_rated_quality=4
    )

    monkeypatch.setattr(
        service,
        "_utcnow",
        lambda: NOW + timedelta(minutes=15),
    )

    second = service.end_session(
        db, "s1", self_rated_quality=1
    )

    session = db.get(Session, "s1")

    assert len(calls) == 1
    assert first == second
    assert session.self_rated_quality == 4
    assert lifecycle.aware(session.end_time) == NOW


def test_learning_failure_rolls_back_session_end(
    db, monkeypatch
):
    def failing_update(*args, **kwargs):
        raise RuntimeError("Simulated learning failure")

    monkeypatch.setattr(
        service.PatternLearner,
        "update",
        failing_update,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated learning failure",
    ):
        service.end_session(db, "s1")

    db.expire_all()

    session = db.get(Session, "s1")

    assert session.end_time is None
    assert session.actual_duration_min is None
    assert session.learned_updates is None


def test_learning_failure_rolls_back_break_end(
    db, monkeypatch
):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db, session, None, NOW
    )

    def failing_update(*args, **kwargs):
        raise RuntimeError("Simulated learning failure")

    monkeypatch.setattr(
        service.PatternLearner,
        "update",
        failing_update,
    )

    with pytest.raises(RuntimeError):
        service.end_session(db, "s1")

    db.expire_all()

    assert row.ended_at is None
    assert session.end_time is None


def test_pause_clears_stale_camera_state(db):
    service._live_sessions["s1"] = {
        "camera": {
            "fatigue_score": 0.8,
            "ear": 0.15,
        },
        "camera_at": NOW,
        "intervention": {
            "title": "Take a break",
        },
    }

    lifecycle.pause_session(db, "s1", "u1")

    assert "s1" not in service._live_sessions

    lifecycle.resume_session(db, "s1", "u1")

    session = db.get(Session, "s1")

    assert service.current_camera(db, session) == {}


def test_active_break_freezes_ultradian_clock(db):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db, session, None, NOW
    )

    assert row.ultradian_elapsed_at_start == 1200

    assert lifecycle.current_ultradian_seconds(
        db,
        session,
        now=NOW + timedelta(minutes=15),
    ) == 1200


def test_break_clock_survives_live_state_loss(db):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    breaks_service.start_break(
        db, session, None, NOW
    )

    service.drop_live_session("s1")

    db.expire_all()

    session = db.get(Session, "s1")

    assert lifecycle.current_ultradian_seconds(
        db,
        session,
        now=NOW + timedelta(minutes=10),
    ) == 1200


def test_break_clock_freezes_during_overlapping_pause(
    db, monkeypatch
):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    breaks_service.start_break(
        db, session, None, NOW
    )

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=2),
    )

    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        lifecycle,
        "utcnow",
        lambda: NOW + timedelta(minutes=7),
    )

    lifecycle.resume_session(db, "s1", "u1")

    session = db.get(Session, "s1")

    assert session.paused_seconds == 300

    assert lifecycle.current_ultradian_seconds(
        db,
        session,
        now=NOW + timedelta(minutes=10),
    ) == 1200


def test_completed_break_resets_persistent_clock(db):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db, session, None, NOW
    )

    ended_at = NOW + timedelta(minutes=10)

    breaks_service.end_break(
        db, row, None, ended_at
    )

    assert lifecycle.current_ultradian_seconds(
        db,
        session,
        now=ended_at,
    ) == 0

    assert lifecycle.current_ultradian_seconds(
        db,
        session,
        now=ended_at + timedelta(minutes=5),
    ) == 300


def test_status_clock_recovers_after_restart(
    db, monkeypatch
):
    monkeypatch.setattr(
        service,
        "feature_allowed",
        lambda *args: False,
    )

    service.drop_live_session("s1")

    status = service.get_session_status(db, "s1")

    assert status["signals"]["ultradian"] == round(
        20 / 90, 3
    )


def test_paused_status_uses_frozen_clock(
    db, monkeypatch
):
    lifecycle.pause_session(db, "s1", "u1")

    monkeypatch.setattr(
        service,
        "_utcnow",
        lambda: NOW + timedelta(minutes=15),
    )

    status = service.get_session_status(db, "s1")

    assert status["state"] == "paused"

    assert status["signals"]["ultradian"] == round(
        20 / 90, 3
    )

def test_end_summary_without_breaks(db):
    result = service.end_session(db, "s1")

    assert result["breaks_suggested"] == 0
    assert result["breaks_taken"] == 0

    assert result["session_id"] == "s1"
    assert result["focus_minutes"] == 20
    assert result["planned_minutes"] == 60
    assert result["demand"] == "moderate"


def test_end_summary_counts_persisted_breaks(db):
    from db_models.intervention import Intervention
    from breaks_app import service as breaks_service

    db.add_all([
        Intervention(
            id="prompt-trough",
            user_id="u1",
            session_id="s1",
            kind="trough",
            shown_at=NOW - timedelta(minutes=10),
        ),
        Intervention(
            id="prompt-fatigue",
            user_id="u1",
            session_id="s1",
            kind="fatigue",
            shown_at=NOW - timedelta(minutes=5),
        ),
        Intervention(
            id="prompt-stuck",
            user_id="u1",
            session_id="s1",
            kind="stuck",
            shown_at=NOW - timedelta(minutes=2),
        ),
    ])

    db.commit()

    session = db.get(Session, "s1")

    row = breaks_service.start_break(
        db,
        session,
        "prompt-trough",
        NOW - timedelta(minutes=8),
    )

    breaks_service.end_break(
        db,
        row,
        3,
        NOW - timedelta(minutes=5),
    )

    # A manually initiated break.
    breaks_service.start_break(
        db,
        session,
        None,
        NOW - timedelta(minutes=1),
    )

    result = service.end_session(db, "s1")

    # Only trough and fatigue count as break suggestions.
    assert result["breaks_suggested"] == 2

    # Both prompted and manual breaks count as taken.
    assert result["breaks_taken"] == 2


def test_repeated_end_preserves_break_counts(db):
    from breaks_app import service as breaks_service

    session = db.get(Session, "s1")

    breaks_service.start_break(
        db,
        session,
        None,
        NOW - timedelta(minutes=5),
    )

    first = service.end_session(db, "s1")
    second = service.end_session(db, "s1")

    assert first["breaks_suggested"] == 0
    assert first["breaks_taken"] == 1

    assert second["breaks_suggested"] == 0
    assert second["breaks_taken"] == 1

    assert first == second

@pytest.mark.parametrize("prefix", ["", "/api/v1"])
def test_http_session_lifecycle(db, monkeypatch, prefix):
    from fastapi.testclient import TestClient
    from main import app
    from db_models.base import get_db
    from auth.dependencies import get_current_user

    owner = db.get(User, "u1")

    def override_db():
        yield db

    def override_user():
        return owner

    monkeypatch.setitem(
        app.dependency_overrides,
        get_db,
        override_db,
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        override_user,
    )

    with TestClient(app) as client:
        base = f"{prefix}/session"

        # Recover existing session.
        response = client.get(f"{base}/active")
        assert response.status_code == 200
        assert response.json()["session_id"] == "s1"

        # Reject duplicate session creation.
        response = client.post(
            f"{base}/start",
            json={
                "task_text": "Duplicate session",
                "demand": "moderate",
                "planned_minutes": 60,
            },
        )
        assert response.status_code == 409

        # Pause.
        response = client.post(
            f"{base}/s1/pause",
            json={"reason": "test"},
        )
        assert response.status_code == 200
        assert response.json()["paused"] is True

        # Recover paused state.
        response = client.get(f"{base}/active")
        assert response.status_code == 200
        assert response.json()["paused"] is True
        assert response.json()["paused_at"] is not None

        # Verify paused status.
        response = client.get(
            f"{base}/status",
            params={"session_id": "s1"},
        )
        assert response.status_code == 200
        assert response.json()["state"] == "paused"

        # Reject behavioral signals while paused.
        response = client.post(
            f"{base}/signal",
            json={
                "session_id": "s1",
                "keystroke_count": 20,
                "window_switches": 3,
                "idle_seconds": 5,
                "mouse_distance_px": 0,
                "app_category": "development",
                "timestamp": NOW.isoformat(),
            },
        )
        assert response.status_code == 409

        # Resume after five minutes.
        resume_time = NOW + timedelta(minutes=5)

        monkeypatch.setattr(
            lifecycle,
            "utcnow",
            lambda: resume_time,
        )

        monkeypatch.setattr(
            service,
            "_utcnow",
            lambda: resume_time,
        )

        response = client.post(f"{base}/s1/resume")
        assert response.status_code == 200
        assert response.json()["paused"] is False
        assert response.json()["paused_seconds"] == 300

        # Extend the planned duration.
        response = client.post(
            f"{base}/s1/extend",
            json={"minutes": 15},
        )
        assert response.status_code == 200
        assert response.json()["planned_minutes"] == 75

        # Reject invalid extensions.
        response = client.post(
            f"{base}/s1/extend",
            json={"minutes": 0},
        )
        assert response.status_code == 422

        # End through the Flutter-compatible endpoint.
        response = client.post(f"{base}/s1/end")
        assert response.status_code == 200

        first = response.json()

        assert first["session_id"] == "s1"
        assert first["planned_minutes"] == 75
        assert first["focus_minutes"] == 20
        assert first["breaks_suggested"] == 0
        assert first["breaks_taken"] == 0
        assert first["ended_at"] is not None

        # Repeated ending must be idempotent.
        response = client.post(f"{base}/s1/end")
        assert response.status_code == 200
        assert response.json() == first

        # No active session remains.
        response = client.get(f"{base}/active")
        assert response.status_code == 200
        assert response.json()["session_id"] is None


def test_http_lifecycle_cross_user_denied(db, monkeypatch):
    from fastapi.testclient import TestClient
    from main import app
    from db_models.base import get_db
    from auth.dependencies import get_current_user

    other_user = db.get(User, "u2")

    def override_db():
        yield db

    def override_user():
        return other_user

    monkeypatch.setitem(
        app.dependency_overrides,
        get_db,
        override_db,
    )

    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        override_user,
    )

    with TestClient(app) as client:
        base = "/api/v1/session"

        response = client.get(f"{base}/active")
        assert response.status_code == 200
        assert response.json()["session_id"] is None

        assert client.post(
            f"{base}/s1/pause"
        ).status_code == 403

        assert client.post(
            f"{base}/s1/resume"
        ).status_code == 403

        assert client.post(
            f"{base}/s1/extend",
            json={"minutes": 15},
        ).status_code == 403

        assert client.post(
            f"{base}/s1/end"
        ).status_code == 403

        assert client.get(
            f"{base}/status",
            params={"session_id": "s1"},
        ).status_code == 403

    db.expire_all()

    session = db.get(Session, "s1")

    assert session.end_time is None
    assert session.paused_at is None
    assert session.planned_duration_min == 60


@pytest.mark.parametrize("grant", [None, False, "old"])
def test_behavior_consent_required_for_start(db, grant):
    if grant is not None:
        set_user_consent(db, "u2", "behavior", bool(grant),
                         policy_version="0.9" if grant == "old" else None)
    with pytest.raises(HTTPException) as exc:
        service.start_session(db, "u2", "test", "moderate", 60)
    assert exc.value.status_code == 403
    assert db.query(Session).filter_by(user_id="u2").count() == 0


@pytest.mark.parametrize("grant", [None, False, "old"])
def test_behavior_consent_required_for_signal(db, monkeypatch, grant):
    from db_models.consent import ConsentGrant
    from db_models.intervention import Intervention
    db.query(ConsentGrant).filter_by(user_id="u1", scope="behavior").delete()
    db.commit()
    if grant is not None:
        set_user_consent(db, "u1", "behavior", bool(grant),
                         policy_version="0.9" if grant == "old" else None)
    def unexpected(*args, **kwargs):
        pytest.fail("Unauthorized signal reached ML processing")
    monkeypatch.setattr(service, "_rehydrate_live", unexpected)
    with pytest.raises(HTTPException) as exc:
        service.ingest_signal(db, "s1", 20, 3, 5, 0, "development", NOW.isoformat())
    assert exc.value.status_code == 403
    assert db.get(Session, "s1").signal_log == []
    assert db.query(Intervention).count() == 0
    assert "s1" not in service._live_sessions


def test_behavior_revocation_rejects_next_signal(db):
    args = (db, "s1", 20, 3, 5, 0, "development", NOW.isoformat())
    assert service.ingest_signal(*args) is not None
    before = list(db.get(Session, "s1").signal_log)
    set_user_consent(db, "u1", "behavior", False)
    with pytest.raises(HTTPException) as exc:
        service.ingest_signal(*args)
    assert exc.value.status_code == 403
    assert db.get(Session, "s1").signal_log == before
    assert service.end_session(db, "s1")["ended_at"] is not None


def test_revocation_discards_live_state(db):
    service.ingest_signal(db, "s1", 20, 3, 5, 0, "development", NOW.isoformat())
    assert "s1" in service._live_sessions
    set_user_consent(db, "u1", "behavior", False)
    assert "s1" not in service._live_sessions
