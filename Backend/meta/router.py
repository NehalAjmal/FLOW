# meta/router.py
# GET /flags, POST /feedback, GET /changelog (contract section 8).

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from auth.dependencies import get_current_user
from db_models.base import get_db
from db_models.feedback import Feedback
from db_models.user import User

router = APIRouter()

# Feature flags the app reads. Empty means "use the app's defaults";
# add a key here to switch something off for everyone without a new app build.
FLAGS: dict = {}

# Newest first. Add an entry when something users can see changes.
CHANGELOG = [
    {"version": "2.0.0", "date": "2026-11-24",
     "items": ["Snooze, pause and break tracking",
               "Why-this-nudge explainer",
               "History, replay, day and month views",
               "Team page for admins, with invite links"]},
]


@router.get("/flags")
def flags(user: User = Depends(get_current_user)):
    return {"flags": FLAGS}


class FeedbackIn(BaseModel):
    kind: Literal["feedback", "bug", "feature"]
    message: str = Field(min_length=1, max_length=5000)
    diagnostics: Optional[dict] = None


@router.post("/feedback", status_code=204)
def feedback(body: FeedbackIn, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    if not body.message.strip():
        return Response(status_code=422)
    db.add(Feedback(user_id=user.id, kind=body.kind, message=body.message.strip(), diagnostics=body.diagnostics))
    db.commit()
    return Response(status_code=204)


@router.get("/changelog")
def changelog():
    return {"items": CHANGELOG}           # public: no login needed
