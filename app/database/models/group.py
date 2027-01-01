"""Persistent Telegram group (chat) record."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow
from app.database.types import UTCDateTime


class Group(Base):
    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    type: Mapped[str] = mapped_column(String(32), default="group")  # group|supergroup|private
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Group-specific context window override (falls back to global config).
    context_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)
    bot_enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Group id={self.id} chat={self.telegram_chat_id} enabled={self.bot_enabled}>"
