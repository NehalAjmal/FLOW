# The session calls the Flutter app makes: active, state, pause/resume, extend, end,
# the "why this nudge?" explainer, /auth/me, /flags, /feedback, /changelog, error shape.
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import db_models  # noqa: registers every table
from db_models.base import Base, get_db
from db_models.feedback import Feedback
from db_models.intervention import Intervention
from db_models.session import Session
from db_models.user import User
from auth.dependencies import get_current_user
from interventions import service as intervention_service
from interventions.router import router as intervention_router
from session_control import router as control_router_module
from session_control import service
from meta.router import router as meta_router
from account.router import router as account_router
import errors

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(User(id="u1", full_name="Me", email="me@example.com", password_hash="x", role="solo"))
    db.add(User(id="u2", full_name="Other", email="o@example.com", password_hash="x"))
    db.commit()
    yield db
    db.close()


@pytest.fixture
def ended(monkeypatch):
    """Stand-in for sessions.service.end_session (it loads the camera code)."""
    calls = []

    def fake_end(db, session_id, self_rated_quality=None):
        s = db.get(Session, session_id)
        s.end_time = datetime.now(timezone.utc)
        db.commit()
        calls.append(session_id)
    stub = types.ModuleType("sessions.service")
    stub.end_session = fake_end
    monkeypatch.setitem(sys.modules, "sessions.service", stub)
    import sessions
    monkeypatch.setattr(sessions, "service", stub, raising=False)
    return calls


@pytest.fixture
def client(db):
    app = FastAPI()
    errors.install(app)
    app.include_router(control_router_module.router, prefix="/session")
    app.include_router(intervention_router, prefix="/intervention")
    app.include_router(meta_router)
    app.include_router(account_router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: db.get(User, "u1")

    @app.get("/boom")
    def boom():
        raise HTTPException(status_code=403, detail="llm_consent_required")
    return TestClient(app)


def tick(at, score, **signals):
    return {"at": at.isoformat(), "score": score, "state": "neutral",
            "deviation": signals.get("deviation"), "fatigue": signals.get("fatigue"),
            "ultradian": signals.get("ultradian"), "biometric": signals.get("biometric")}


def add_session(db, sid="s1", user="u1", minutes_ago=20, log=None, ended=False):
    s = Session(id=sid, user_id=user, start_time=NOW - timedelta(minutes=minutes_ago),
                end_time=NOW if ended else None, planned_duration_min=50,
                declared_difficulty="heavy", task_description="Write intro", signal_log=log or [])
    db.add(s)
    db.commit()
    return s


# ── /session/active ──────────────────────────────────────

def test_active_404_when_none(client, db):
    assert client.get("/session/active").status_code == 404
    add_session(db, "old", minutes_ago=60 * 13)                  # abandoned, not active
    assert client.get("/session/active").status_code == 404


def test_active(client, db):
    add_session(db)
    db.add(Intervention(id="i1", user_id="u1", session_id="s1", kind="fatigue", shown_at=NOW - timedelta(minutes=1)))
    db.commit()
    j = client.get("/session/active").json()
    assert j["session_id"] == "s1" and j["planned_minutes"] == 50 and j["demand"] == "heavy"
    assert j["task_text"] == "Write intro" and j["pending_intervention"] == "i1"
    assert j["state"] == "steady" and j["paused"] is False and j["paused_seconds"] == 0
    assert j["started_at"].startswith((NOW - timedelta(minutes=20)).isoformat()[:16])


def test_other_users_session_is_404(client, db):
    add_session(db, "theirs", user="u2")
    for method, path in [("get", "/session/theirs/state"), ("post", "/session/theirs/pause"),
                         ("post", "/session/theirs/resume"), ("post", "/session/theirs/end")]:
        assert getattr(client, method)(path).status_code == 404, path


# ── pause / resume / extend / end ────────────────────────

def test_pause_and_resume(client, db):
    s = add_session(db)
    j = client.post("/session/s1/pause").json()
    assert j["paused"] is True and j["state"] == "paused"
    assert intervention_service.get_settings(db, "u1").paused_until is not None   # prompts held

    s.paused_at = datetime.now(timezone.utc) - timedelta(minutes=3)   # pretend the pause lasted 3 minutes
    intervention_service.get_settings(db, "u1").paused_until = s.paused_at + service.PAUSE_HOLD
    db.commit()
    j = client.post("/session/s1/resume").json()
    assert j["paused"] is False and 179 <= j["paused_seconds"] <= 185
    assert intervention_service.get_settings(db, "u1").paused_until is None


def test_resume_keeps_users_own_longer_pause(client, db):
    add_session(db)
    client.post("/session/s1/pause")
    own = NOW + timedelta(days=1)
    intervention_service.get_settings(db, "u1").paused_until = own
    db.commit()
    client.post("/session/s1/resume")
    assert intervention_service.get_settings(db, "u1").paused_until is not None


def test_extend(client, db):
    add_session(db)
    assert client.post("/session/s1/extend", json={"minutes": 15}).json()["planned_minutes"] == 65
    assert client.post("/session/s1/extend", json={"minutes": 0}).status_code == 422


def test_end(client, db, ended):
    add_session(db)
    r = client.post("/session/s1/end")
    assert r.status_code == 200 and ended == ["s1"]
    j = r.json()
    assert j["replay_ready"] is True
    assert j["summary"]["session_id"] == "s1" and j["summary"]["focus_minutes"] >= 19
    assert client.post("/session/s1/end").status_code == 409


# ── live state ───────────────────────────────────────────

def test_state(client, db):
    log = [tick(NOW - timedelta(minutes=1), 40.0, deviation=0.5, ultradian=0.2)]
    add_session(db, log=log)
    db.add(Intervention(id="i1", user_id="u1", session_id="s1", kind="distracted", shown_at=NOW))
    db.commit()
    j = client.get("/session/s1/state").json()
    assert 19 <= j["elapsed_min"] <= 20
    assert j["combined_score"] == 0.6 and j["threshold"] == 0.5     # past the nudge line
    names = {x["name"]: x for x in j["signals"]}
    assert names["fatigue"]["value"] is None and names["fatigue"]["weight"] == 0.0   # camera off
    assert names["deviation"]["weight"] == round(0.4 / 0.6, 3)      # the engine's weights, renormalised
    assert names["deviation"]["value"] == 0.5                       # as pressure: 1 = pushing toward a break
    assert j["intervention_id"] == "i1" and j["delivery_mode"] == "advisory"
    assert j["ended"] is False


def test_state_after_end(client, db):
    add_session(db, ended=True)
    j = client.get("/session/s1/state").json()
    assert j["ended"] is True and j["intervention_id"] is None


def test_state_no_ticks_yet(client, db):
    add_session(db)
    j = client.get("/session/s1/state").json()
    assert j["combined_score"] is None and j["signals"] == []


# ── explain ──────────────────────────────────────────────

def test_explain(client, db):
    """The engine's stored snapshot, plus the fields the app's "Why?" sheet reads."""
    from engine.decision import DecisionEngine
    from engine.explainer import build_explanation
    add_session(db)
    decision = DecisionEngine().compute(deviation=0.8, fatigue=None, ultradian=0.3, biometric=None)
    snap = build_explanation(decision=decision, state="distracted", focus_score=0.35,
                             adaptive_threshold=0.5, trough_pressure=0.0,
                             trigger="sustained_low_focus", minutes_in_state=3)
    db.add(Intervention(id="i1", user_id="u1", session_id="s1", kind="distracted",
                        shown_at=NOW, explanation=snap))
    db.commit()
    j = client.get("/intervention/i1/explain?detail=full").json()
    assert j["intervention_id"] == "i1" and j["decision_source"] == "weighted_fusion"   # team's fields kept
    assert j["detail"] == "full" and j["combined_score"] == 0.65 and j["threshold"] == 0.5
    parts = {c["name"]: c for c in j["contributions"]}
    assert set(parts) == {"deviation", "ultradian"}
    assert parts["deviation"]["value"] == 0.8                         # pressure = 1 - focus value
    assert parts["deviation"]["contribution"] > parts["ultradian"]["contribution"]
    assert j["primary_driver"].startswith("how your activity compares") and j["headline"]
    short = client.get("/intervention/i1/explain").json()
    assert short["detail"] == "short" and len(short["contributions"]) <= 2


def test_intervention_has_short_reason(client, db):
    add_session(db)
    db.add(Intervention(id="i1", user_id="u1", session_id="s1", kind="trough", shown_at=NOW))
    db.commit()
    assert "dips" in client.get("/intervention/i1").json()["short_reason"]


# ── meta, /auth/me, error shape ──────────────────────────

def test_meta(client, db):
    assert client.get("/flags").json() == {"flags": {}}
    assert client.post("/feedback", json={"kind": "bug", "message": "It broke"}).status_code == 204
    assert db.query(Feedback).one().message == "It broke"
    assert client.post("/feedback", json={"kind": "bug", "message": ""}).status_code == 422
    assert client.post("/feedback", json={"kind": "rant", "message": "x"}).status_code == 422
    assert client.get("/changelog").json()["items"][0]["version"] == "2.0.0"


def test_me(client):
    j = client.get("/auth/me").json()
    assert j == {"user_id": "u1", "name": "Me", "email": "me@example.com", "role": "solo",
                 "team_id": None, "email_verified": True, "settings_version": None}


def test_error_shape(client):
    r = client.get("/boom")
    assert r.json() == {"error": {"code": "llm_consent_required", "message": "llm_consent_required"},
                        "detail": "llm_consent_required"}
    r = client.get("/session/nope/state")
    assert r.json()["error"]["code"] == "not_found" and r.json()["detail"] == "Session not found"


def test_error_codes_for_login():
    assert errors.code_for(401, "Invalid email or password", "/api/v1/auth/login") == "invalid_credentials"
    assert errors.code_for(401, "Bad code", "/auth/mfa/verify") == "mfa_invalid"
    assert errors.code_for(429, "Too many attempts. Try later.", "/auth/login") == "rate_limited"


def test_migrations_run_all_on_old_tables():
    """An old database (tables without the new columns) gets everything added, twice is harmless."""
    from sqlalchemy import inspect, text
    from migrations import run_all
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE sessions (id VARCHAR(36) PRIMARY KEY, user_id VARCHAR(36))"))
    run_all.run(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("sessions")}
    assert {"paused_at", "paused_seconds"} <= cols
    assert "feedback" in inspect(engine).get_table_names()
    assert run_all.run(engine) == {}


# ── settings row race, agent WebSocket ───────────────────

def test_get_settings_when_another_request_made_the_row(db, monkeypatch):
    """The app asks for /pause and /settings at once; both may try to create the row."""
    from db_models.user_settings import UserSettings
    db.add(UserSettings(user_id="u1", timezone="Asia/Kolkata"))
    db.commit()
    db.expunge_all()
    real_get, calls = db.get, []

    def get_missing_first(cls, key, **kw):       # this request didn't see the row yet
        calls.append(key)
        return None if len(calls) == 1 else real_get(cls, key, **kw)
    monkeypatch.setattr(db, "get", get_missing_first)
    assert intervention_service.get_settings(db, "u1").timezone == "Asia/Kolkata"
