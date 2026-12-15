# account/router.py
# GET /auth/me: who is signed in (contract section 1). The app calls it on
# start-up to decide which pages to show (admin or not, on a team or not).

from fastapi import APIRouter, Depends

from auth.dependencies import get_current_user
from db_models.user import User

router = APIRouter()


@router.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return {
        "user_id": user.id,
        "name": user.full_name,
        "email": user.email,
        "role": user.role,
        "team_id": user.team_id,
        "email_verified": True,      # FLOW doesn't send verification emails yet
        "settings_version": None,
    }
