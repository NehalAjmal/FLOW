# Beta study upload: one row per ended session, only numbers, kept until the sheet accepts it.
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db_models  # noqa: registers every table
from db_models.base import Base
from db_models.breaks import Break
from db_models.intervention import Intervention
from db_models.rating import Rating
from db_models.session import Session
from db_models.user import User
from study import upload

NOW = datetime.now(timezone.utc).replace(microsecond=0)
REAL_POST = upload._post


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(User(id="u1", full_name="Asha Rao", email="asha@example.com", password_hash="x"))
    log = [{"score": 70.0, "window": "Secret plan.docx", "keystrokes": 40, "fatigue": None},
           {"score": 45.0, "window": "Secret plan.docx", "keystrokes": 0, "fatigue": None},
           {"score": 40.0, "window": "Netflix", "keystrokes": 0, "fatigue": None}]
    db.add(Session(id="s1", user_id="u1", start_time=NOW - timedelta(minutes=30), end_time=NOW,
                   planned_duration_min=25, declared_difficulty="heavy",
                   task_description="Write my private essay", signal_log=log, paused_seconds=120))
    db.add(Intervention(id="i1", user_id="u1", session_id="s1", kind="distracted",
                        shown_at=NOW - timedelta(minutes=10), response="accepted"))
    db.add(Intervention(id="i2", user_id="u1", session_id="s1", kind="fatigue",
                        shown_at=NOW - timedelta(minutes=5), report_reason="wrong_time"))
    db.add(Break(id="b1", session_id="s1", taken=True, taken_at=NOW - timedelta(minutes=9),
                 ended_at=NOW - timedelta(minutes=4), duration_actual_min=5, intervention_id="i1",
                 restoration_score=0.6, resumption_lag_sec=40))
    db.add(Rating(id="r1", user_id="u1", session_id="s1", kind="focus", value=4, created_at=NOW))
    db.commit()
    yield db
    db.close()


@pytest.fixture
def study(monkeypatch, tmp_path):
    monkeypatch.setattr(upload.settings, "participant_code", "P07")
    monkeypatch.setattr(upload.settings, "study_url", "https://script.example/exec")
    monkeypatch.setattr(upload.settings, "study_token", "t0k")
    monkeypatch.setattr(upload, "OUTBOX", tmp_path / "outbox.jsonl")
    monkeypatch.setattr(upload, "SENT", tmp_path / "sent.json")
    sent = []
    monkeypatch.setattr(upload, "_post", lambda row: sent.append(row) or True)
    return sent


def test_record_has_numbers_not_personal_text(db, study):
    row = upload.session_record(db, db.get(Session, "s1"))
    text = str(row)
    for private in ("Secret plan", "Netflix", "private essay", "Asha", "asha@example.com"):
        assert private not in text
    assert row["participant"] == "P07" and row["demand"] == "heavy"
    assert row["prompts_shown"] == 2 and row["prompts_accepted"] == 1 and row["prompts_unanswered"] == 1
    assert row["prompts_reported_wrong"] == 1 and row["prompt_kinds"] == "distracted,fatigue"
    assert row["breaks_taken"] == 1 and row["mean_break_minutes"] == 5
    assert row["mean_restoration"] == 0.6 and row["mean_resumption_lag_sec"] == 40
    assert row["minutes_below_nudge_line"] == 1.0 and row["min_focus_score"] == 40.0
    assert row["paused_minutes"] == 2.0 and row["rating_focus"] == 4 and row["rating_fatigue"] is None


def test_queue_sends_and_empties_outbox(db, study):
    upload.queue_session(db, db.get(Session, "s1"), background=False)
    assert len(study) == 1 and not upload.OUTBOX.exists()


def test_offline_row_waits_then_sends(db, study, monkeypatch):
    monkeypatch.setattr(upload, "_post", lambda row: False)      # no internet
    upload.queue_session(db, db.get(Session, "s1"), background=False)
    assert upload.OUTBOX.exists()
    sent = []
    monkeypatch.setattr(upload, "_post", lambda row: sent.append(row) or True)
    assert upload.flush() == 1 and sent[0]["session_id"] == "s1" and not upload.OUTBOX.exists()


def test_nothing_happens_without_participant_code(db, study, monkeypatch):
    monkeypatch.setattr(upload.settings, "participant_code", "")
    upload.queue_session(db, db.get(Session, "s1"), background=False)
    assert study == [] and not upload.OUTBOX.exists()


def test_app_end_route_queues_row_and_returns_summary(db, study, monkeypatch):
    """POST /session/{id}/end (the app's route) sends the study row and the end-screen summary."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from auth.dependencies import get_current_user
    from db_models.base import get_db
    from sessions import router as sessions_router, service as sessions_service

    s = db.get(Session, "s1")
    s.end_time = None
    db.commit()

    def fake_end(db, session_id, self_rated_quality=None):
        row = db.get(Session, session_id)
        row.end_time = datetime.now(timezone.utc)
        db.commit()
        return {"session_id": session_id, "focus_score": 55}
    monkeypatch.setattr(sessions_service, "end_session", fake_end)
    monkeypatch.setattr(upload, "queue_session", lambda db, row, background=True: study.append(row.id))
    app = FastAPI()
    app.include_router(sessions_router.router, prefix="/session")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: db.get(User, "u1")
    j = TestClient(app).post("/session/s1/end").json()
    assert j["focus_score"] == 55 and j["replay_ready"] is True          # team's fields kept
    assert j["summary"]["session_id"] == "s1" and j["summary"]["breaks_taken"] == 1
    assert study == ["s1"]


# ── Beta fix (Dec 2026): rows from sessions that were never ended, re-sends, logging ──

def test_sync_sends_ended_session_once(db, study):
    assert upload.sync(db) == 1
    assert upload.flush() == 1 and study[0]["ended_by"] == "app"
    assert upload.sync(db) == 0                      # nothing changed, nothing re-sent


def test_sync_resends_when_ratings_arrive_later(db, study):
    upload.sync(db); upload.flush()
    db.add(Rating(id="r2", user_id="u1", session_id="s1", kind="fatigue", value=2, created_at=NOW))
    db.commit()
    assert upload.sync(db) == 1 and upload.flush() == 1
    assert study[-1]["rating_fatigue"] == 2


def test_session_left_open_is_sent_after_it_goes_quiet(db, study):
    s = db.get(Session, "s1")
    s.end_time = None
    s.signal_log = [{"score": 60.0, "at": (NOW - timedelta(minutes=10)).isoformat()}]
    db.commit()
    assert upload.sync(db, now=NOW) == 0              # still live 10 min after its last tick
    assert upload.sync(db, now=NOW + timedelta(minutes=25)) == 1
    upload.flush()
    row = study[0]
    assert row["ended_by"] == "not_ended"
    assert row["ended_at"] == (NOW - timedelta(minutes=10)).isoformat()


def test_queue_after_sync_does_not_duplicate(db, study):
    upload.queue_session(db, db.get(Session, "s1"), background=False)
    assert upload.sync(db) == 0 and len(study) == 1


def test_rejected_row_is_kept_and_logged(db, study, monkeypatch, capsys):
    import requests

    class Reply:
        status_code, text = 200, "denied"           # wrong STUDY_TOKEN
    monkeypatch.setattr(requests, "post", lambda *a, **k: Reply())
    monkeypatch.setattr(upload, "_post", REAL_POST)
    upload.queue_session(db, db.get(Session, "s1"), background=False)
    assert upload.OUTBOX.exists()                     # kept for the next try
    assert "denied" in capsys.readouterr().err        # and the reason is in the log
