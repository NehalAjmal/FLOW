# db_models/feedback.py
# One message sent from the app's Feedback screen (POST /feedback).
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, Text, DateTime, ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column

from db_models.base import Base


class Feedback(Base):
    __tablename__ = "feedback"

    id:          Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id:     Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    kind:        Mapped[str] = mapped_column(String(10), nullable=False)        # feedback | bug | feature
    message:     Mapped[str] = mapped_column(Text, nullable=False)
    diagnostics: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at:  Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                  default=lambda: datetime.now(timezone.utc))
