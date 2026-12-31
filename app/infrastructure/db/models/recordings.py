"""Recordings a user keeps: their transcript by speaker and the summary written from it."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base, TimestampMixin
from app.infrastructure.db.models.common import _JSONB


class Recording(Base, TimestampMixin):
    """One recording: uploading → queued → processing → done | failed.

    ``turns`` holds the conversation (start, end, speaker number, text) and is what the user
    corrects; ``names`` maps a speaker number to the name the user gave. The audio lives on
    disk as ``audio_file`` until it is deleted for age; the transcript stays.
    """

    __tablename__ = "recordings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="uploading", nullable=False)
    audio_file: Mapped[str | None] = mapped_column(String(64), nullable=True)
    speakers_wanted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    step: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    separated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    turns: Mapped[list[dict[str, Any]]] = mapped_column(_JSONB, default=list, nullable=False)
    names: Mapped[dict[str, str]] = mapped_column(_JSONB, default=dict, nullable=False)
    summary: Mapped[dict[str, Any] | None] = mapped_column(_JSONB, nullable=True)
    summary_stale: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (
        Index("ix_recordings_user_created", "user_id", "created_at"),
        Index("ix_recordings_status", "status"),
        CheckConstraint(
            "status IN ('uploading', 'queued', 'processing', 'done', 'failed')",
            name="ck_recordings_status",
        ),
    )
