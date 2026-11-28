from datetime import datetime, timezone
from typing import Dict, Optional
from sqlalchemy.orm import Session
from db_models.consent import ConsentGrant
from db_models.user import User

CURRENT_POLICY_VERSION = "1.0"
KNOWN_SCOPES = ["behavior", "camera", "calendar", "llm", "team_aggregate"]


def lock_consent_owner(db: Session, user_id: str):
    """Serialize protected operations for a user without committing."""
    return (db.query(User).filter(User.id == user_id)
            .populate_existing().with_for_update().first())


def get_user_consent(db: Session, user_id: str) -> Dict[str, dict]:
    """
    Returns all 5 consent scopes for the user.
    A grant made under an older policy version than CURRENT_POLICY_VERSION
    evaluates to granted: False per CONTRACT_NOTES.md §2.
    """
    grants = db.query(ConsentGrant).filter(ConsentGrant.user_id == user_id).all()
    grant_map = {g.scope: g for g in grants}

    now_iso = datetime.now(timezone.utc).isoformat()
    result = {}
    for scope in KNOWN_SCOPES:
        if scope in grant_map:
            g = grant_map[scope]
            is_valid_version = (g.policy_version == CURRENT_POLICY_VERSION)
            ts = g.updated_at.isoformat() if g.updated_at else now_iso
            result[scope] = {
                "granted": bool(g.granted and is_valid_version),
                "version": g.policy_version,
                "timestamp": ts,
            }
        else:
            result[scope] = {
                "granted": False,
                "version": CURRENT_POLICY_VERSION,
                "timestamp": now_iso,
            }
    return result


def set_user_consent(
    db: Session,
    user_id: str,
    scope: str,
    granted: bool,
    policy_version: Optional[str] = None,
) -> dict:
    """Serialize consent updates, including creation of missing grants."""
    if scope not in KNOWN_SCOPES:
        raise ValueError(f"Unknown consent scope: '{scope}'. Allowed: {KNOWN_SCOPES}")
    ver = policy_version or CURRENT_POLICY_VERSION
    try:
        owner = lock_consent_owner(db, user_id)
        if owner is None:
            raise ValueError("User not found")
        grant = (db.query(ConsentGrant).filter(
            ConsentGrant.user_id == user_id,
            ConsentGrant.scope == scope,
        ).populate_existing().with_for_update().first())
        now = datetime.now(timezone.utc)
        if grant is None:
            grant = ConsentGrant(user_id=user_id, scope=scope,
                                 granted=granted, policy_version=ver, updated_at=now)
            db.add(grant)
        else:
            grant.granted = granted
            grant.policy_version = ver
            grant.updated_at = now
        db.flush()
        db.refresh(grant)
        result = {
            "granted": bool(grant.granted and grant.policy_version == CURRENT_POLICY_VERSION),
            "version": grant.policy_version,
            "timestamp": grant.updated_at.isoformat() if grant.updated_at else now.isoformat(),
        }
        if not result["granted"] and scope in ("behavior", "camera", "llm", "calendar"):
            from db_models.user_settings import UserSettings
            if scope != "behavior":
                settings = (db.query(UserSettings).filter_by(user_id=user_id)
                            .populate_existing().with_for_update().first())
                if settings is not None:
                    setattr(settings, f"{scope}_enabled", False)
            if scope in ("behavior", "camera"):
                from sessions.service import invalidate_user_live
                invalidate_user_live(user_id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def has_consent(db: Session, user_id: str, scope: str, *, lock: bool = False) -> bool:
    """Check current-policy consent; locking callers must first lock the owner."""
    if scope not in KNOWN_SCOPES:
        return False
    query = db.query(ConsentGrant).filter(
        ConsentGrant.user_id == user_id,
        ConsentGrant.scope == scope,
    )
    if lock:
        query = query.populate_existing().with_for_update()
    grant = query.first()
    return bool(grant is not None and grant.granted and grant.policy_version == CURRENT_POLICY_VERSION)
