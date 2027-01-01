"""Short-term conversation messages (per chat) — NOT long-term memory."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Optional

from sqlalchemy import BigInteger, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow
from app.database.types import UTCDateTime


class MessageType(StrEnum):
    TEXT = "text"
    COMMAND = "command"
    BOT = "bot"          # authored by the bot itself
    SYSTEM = "system"    # service/pinned/etc.
    OTHER = "other"      # photos, stickers, voice, ...


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint(
            "chat_id", "telegram_message_id", name="uq_messages_chat_tg_message"
        ),
        Index("ix_messages_chat_id_id", "chat_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    telegram_message_id: Mapped[int] = mapped_column(Integer)
    telegram_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    reply_to_message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    message_type: Mapped[str] = mapped_column(String(24), default=MessageType.TEXT.value)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Message chat={self.chat_id} tg_id={self.telegram_message_id}>"
