from consent.service import set_user_consent
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, timezone, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

import db_models
from db_models.base import SessionLocal, engine
from db_models.user import User
from db_models.session import Session
from db_models.breaks import Break

from sessions import service, lifecycle
from breaks_app import service as breaks_service
from breaks_app.service import BreakError


USER_ID = str(uuid4())
EMAIL = f"concurrency-{USER_ID}@example.invalid"

passed = 0
failed = 0


def utcnow():
    return datetime.now(timezone.utc)


def check(name, condition):
    global passed, failed

    if condition:
        passed += 1
        print(f"[PASS] {name}")
    else:
        failed += 1
        print(f"[FAIL] {name}")


def create_test_user():
    with SessionLocal() as db:
        user = User(
            id=USER_ID,
            full_name="Temporary Concurrency Test",
            email=EMAIL,
            password_hash="disabled-test-account",
            role="solo",
        )

        db.add(user)
        db.commit()
        set_user_consent(db, USER_ID, "behavior", True)


def concurrent(operation_a, operation_b):
    barrier = Barrier(2)

    def worker(operation):
        with SessionLocal() as db:
            try:
                db.execute(
                    text(
                        "SET SESSION "
                        "innodb_lock_wait_timeout = 10"
                    )
                )

                barrier.wait(timeout=15)

                result = operation(db)

                db.commit()

                return ("ok", result)

            except HTTPException as exc:
                db.rollback()
                return ("http", exc.status_code)

            except BreakError as exc:
                db.rollback()
                return ("break_error", str(exc))

            except Exception as exc:
                db.rollback()
                return (
                    "error",
                    f"{type(exc).__name__}: {exc}",
                )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(worker, operation_a)
        second = pool.submit(worker, operation_b)

        results = [
            first.result(),
            second.result(),
        ]

    print("  Worker outcomes:", [
        result[0] for result in results
    ])

    for result in results:
        if result[0] != "ok":
            print(" ", result)

    return results


def start(db):
    row = service.start_session(
        db=db,
        user_id=USER_ID,
        task_description="Concurrency test",
        declared_difficulty="moderate",
        planned_duration_min=60,
    )

    return row.id


def create_session():
    with SessionLocal() as db:
        return start(db)


def end(session_id):
    def operation(db):
        return service.end_session(
            db,
            session_id,
            self_rated_quality=4,
        )

    return operation


def pause(session_id):
    return lambda db: lifecycle.pause_session(
        db, session_id, USER_ID
    )


def resume(session_id):
    return lambda db: lifecycle.resume_session(
        db, session_id, USER_ID
    )


def start_break(session_id):
    def operation(db):
        row = db.get(Session, session_id)

        result = breaks_service.start_break(
            db,
            row,
            None,
            utcnow(),
        )

        return result.id

    return operation


def signal(session_id):
    def operation(db):
        result = service.ingest_signal(
            db=db,
            session_id=session_id,
            keystroke_count=20,
            window_switches=3,
            idle_seconds=5,
            mouse_distance_px=0,
            active_window="development",
            timestamp=utcnow().isoformat(),
        )

        return result is not None

    return operation


def finish(session_id):
    with SessionLocal() as db:
        service.end_session(db, session_id)


def test_concurrent_start():
    print("\n1. Concurrent session creation")

    results = concurrent(start, start)

    with SessionLocal() as db:
        rows = db.query(Session).filter(
            Session.user_id == USER_ID,
            Session.end_time.is_(None),
        ).all()

        ids = [row.id for row in rows]

    check(
        "Exactly one active session",
        len(ids) == 1,
    )

    check(
        "One successful start and one HTTP 409",
        sum(r[0] == "ok" for r in results) == 1
        and ("http", 409) in results,
    )

    assert len(ids) == 1

    return ids[0]


def test_concurrent_pause(session_id):
    print("\n2. Concurrent pause")

    results = concurrent(
        pause(session_id),
        pause(session_id),
    )

    check(
        "Both pause requests succeed",
        all(r[0] == "ok" for r in results),
    )

    check(
        "Both responses preserve pause timestamp",
        all(r[0] == "ok" for r in results)
        and results[0][1]["paused_at"]
        == results[1][1]["paused_at"],
    )



def test_concurrent_resume(session_id):
    print("\n3. Concurrent resume")

    with SessionLocal() as db:
        row = db.get(Session, session_id)

        # Match MySQL DATETIME precision explicitly.
        now = utcnow().replace(microsecond=0)

        row.start_time = now - timedelta(minutes=10)
        row.paused_at = now - timedelta(seconds=120)
        row.paused_seconds = 0

        db.commit()
        db.refresh(row)

        stored_pause = lifecycle.aware(row.paused_at)

        print("  Initial paused_at:", row.paused_at)
        print("  Initial paused_seconds:", row.paused_seconds)

    # Establish duration bounds using the persisted timestamp.
    before_resume = utcnow()

    results = concurrent(
        resume(session_id),
        resume(session_id),
    )

    after_resume = utcnow()

    minimum_duration = max(
        0,
        int((before_resume - stored_pause).total_seconds()),
    )

    maximum_duration = max(
        0,
        int((after_resume - stored_pause).total_seconds()),
    )

    print("  Resume response A:", results[0])
    print("  Resume response B:", results[1])

    with SessionLocal() as db:
        row = db.get(Session, session_id)

        print("  Final paused_at:", row.paused_at)
        print("  Final paused_seconds:", row.paused_seconds)

        print(
            "  Expected duration range:",
            minimum_duration,
            "to",
            maximum_duration,
        )

        check(
            "Session resumed",
            row.paused_at is None,
        )

        check(
            "Pause duration counted once",
            minimum_duration
            <= row.paused_seconds
            <= maximum_duration
            and maximum_duration < 140,
        )

        check(
            "Both resume requests succeed",
            all(r[0] == "ok" for r in results),
        )

        check(
            "Both responses match persisted pause duration",
            all(
                r[0] == "ok"
                and r[1]["paused_seconds"] == row.paused_seconds
                and r[1]["paused_at"] is None
                for r in results
            ),
        )


def test_concurrent_end(session_id):
    print("\n4. Concurrent session ending")

    # Seed nonempty learning data so duplicate
    # training cannot pass unnoticed.
    with SessionLocal() as db:
        row = db.get(Session, session_id)

        now = utcnow()

        row.signal_log = [
            {
                "ts": (
                    now + timedelta(seconds=i * 30)
                ).isoformat(),
                "keystrokes": 20,
                "switches": 3,
                "idle": 5,
                "score": 80,
                "fatigue": 0.2,
                "deviation": 0.1,
            }
            for i in range(4)
        ]

        user = db.get(User, USER_ID)
        user.pattern_model = None

        db.commit()

    results = concurrent(
        end(session_id),
        end(session_id),
    )

    with SessionLocal() as db:
        user = db.get(User, USER_ID)
        row = db.get(Session, session_id)

        params = (user.pattern_model or {}).get(
            "parameters", {}
        )

        lengths = params.get(
            "_session_lengths", []
        )

        print("  Learned session lengths:", lengths)

        check(
            "Session ended",
            row.end_time is not None,
        )

        check(
            "Personalized learning executed once",
            len(lengths) == 1,
        )

    check(
        "Repeated end responses are identical",
        all(r[0] == "ok" for r in results)
        and results[0][1] == results[1][1],
    )


def test_pause_vs_signal():
    print("\n5. Pause versus signal ingestion")

    session_id = create_session()

    results = concurrent(
        pause(session_id),
        signal(session_id),
    )

    check(
        "Pause succeeds",
        results[0][0] == "ok",
    )

    check(
        "Signal either precedes pause or is rejected",
        results[1] in [
            ("ok", True),
            ("http", 409),
        ],
    )

    with SessionLocal() as db:
        row = db.get(Session, session_id)
        before = len(row.signal_log or [])

        try:
            signal(session_id)(db)
            rejected = False
        except HTTPException as exc:
            rejected = exc.status_code == 409
        finally:
            db.rollback()

        db.refresh(row)

        check(
            "No signal persisted after pause",
            rejected
            and len(row.signal_log or []) == before,
        )

    finish(session_id)


def test_end_vs_signal():
    print("\n6. End versus signal ingestion")

    session_id = create_session()

    results = concurrent(
        end(session_id),
        signal(session_id),
    )

    check(
        "End succeeds",
        results[0][0] == "ok",
    )

    check(
        "Signal completes before end or is ignored",
        results[1] in [
            ("ok", True),
            ("ok", False),
        ],
    )

    with SessionLocal() as db:
        row = db.get(Session, session_id)
        before = len(row.signal_log or [])

        accepted = signal(session_id)(db)

        db.rollback()
        db.refresh(row)

        check(
            "No signal persisted after end",
            accepted is False
            and len(row.signal_log or []) == before,
        )


def test_end_vs_break():
    print("\n7. End versus break creation")

    session_id = create_session()

    results = concurrent(
        end(session_id),
        start_break(session_id),
    )

    check(
        "Session ending succeeds",
        results[0][0] == "ok",
    )

    check(
        "Break succeeds first or is rejected",
        results[1][0] == "ok"
        or results[1] == (
            "break_error",
            "session has ended",
        ),
    )

    with SessionLocal() as db:
        row = db.get(Session, session_id)

        running = breaks_service.active_break(
            db, session_id
        )

        check(
            "No orphaned active break",
            row.end_time is not None
            and running is None,
        )


def test_concurrent_breaks():
    print("\n8. Concurrent break creation")

    session_id = create_session()

    results = concurrent(
        start_break(session_id),
        start_break(session_id),
    )

    with SessionLocal() as db:
        count = db.query(Break).filter(
            Break.session_id == session_id,
            Break.taken.is_(True),
            Break.ended_at.is_(None),
        ).count()

        check(
            "Exactly one active break",
            count == 1,
        )

    check(
        "Duplicate break rejected",
        sum(r[0] == "ok" for r in results) == 1
        and (
            "break_error",
            "a break is already running",
        ) in results,
    )

    finish(session_id)


def test_revoke_vs_signal():
    print("\n9. Consent revocation versus signal ingestion")
    sid = create_session()
    results = concurrent(
        lambda db: set_user_consent(db, USER_ID, "behavior", False),
        signal(sid),
    )
    check("Revocation succeeds", results[0][0] == "ok")
    check("Signal precedes revocation or is rejected",
          results[1] == ("ok", True) or results[1] == ("http", 403))
    with SessionLocal() as db:
        before = len(db.get(Session, sid).signal_log or [])
        denied = False
        try:
            signal(sid)(db)
        except HTTPException as exc:
            denied = exc.status_code == 403
        finally:
            db.rollback()
        check("Subsequent signal rejected", denied)
        check("No additional signal persisted", len(db.get(Session, sid).signal_log or []) == before)
    finish(sid)


def cleanup():
    print("\nCleaning temporary test records...")

    with SessionLocal() as db:
        ids = [
            row.id
            for row in db.query(Session.id).filter(
                Session.user_id == USER_ID
            ).all()
        ]

        # Delete only records belonging to this
        # temporary test user.
        db.execute(
            text(
                "DELETE FROM ratings "
                "WHERE user_id = :uid"
            ),
            {"uid": USER_ID},
        )

        for session_id in ids:
            db.execute(
                text(
                    "DELETE FROM breaks "
                    "WHERE session_id = :sid"
                ),
                {"sid": session_id},
            )

        db.execute(
            text(
                "DELETE FROM interventions "
                "WHERE user_id = :uid"
            ),
            {"uid": USER_ID},
        )

        db.execute(
            text(
                "DELETE FROM user_settings "
                "WHERE user_id = :uid"
            ),
            {"uid": USER_ID},
        )

        user = db.get(User, USER_ID)

        if user is not None:
            db.delete(user)

        db.commit()

        for session_id in ids:
            service.drop_live_session(session_id)

    print("Cleanup completed.")


def main():
    if engine.dialect.name != "mysql":
        raise RuntimeError(
            "This test requires MySQL."
        )

    if engine.url.database != "flow_db":
        raise RuntimeError(
            "Unexpected database. Aborting."
        )

    print("Database:", engine.url.database)
    print("Temporary user:", USER_ID)

    try:
        create_test_user()

        session_id = test_concurrent_start()

        test_concurrent_pause(session_id)
        test_concurrent_resume(session_id)
        test_concurrent_end(session_id)

        test_pause_vs_signal()
        test_end_vs_signal()
        test_end_vs_break()
        test_concurrent_breaks()
        test_revoke_vs_signal()

    finally:
        cleanup()

    print("\n" + "=" * 50)
    print(f"TOTAL: {passed} passed, {failed} failed")
    print("=" * 50)

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
