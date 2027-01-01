"""Long-term memories with USER / GROUP / GLOBAL scopes.

Memories are fully independent from short-term ``messages``; pruning old
context never touches this table.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Optional

from sqlalchemy import BigInteger, Boolean, Float, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow
from app.database.types import UTCDateTime


class MemoryScope(StrEnum):
    USER = "USER"      # owner_id = telegram_user_id
    GROUP = "GROUP"    # owner_id = telegram_chat_id
    GLOBAL = "GLOBAL"  # owner_id = NULL


class MemorySource(StrEnum):
    AUTO = "auto"      # rule/LLM extraction
    USER = "user"      # explicit user action (/remember-like flows)
    ADMIN = "admin"    # set by a super admin
    SYSTEM = "system"  # system-generated (e.g. group topic)


class Memory(Base):
    __tablename__ = "memories"
    __table_args__ = (
        Index("ix_memories_scope_owner_active", "scope", "owner_id", "active"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(16))
    owner_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    content: Mapped[str] = mapped_column(Text)
    memory_key: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    importance: Mapped[float] = mapped_column(Float, default=0.5)
    source: Mapped[str] = mapped_column(String(24), default=MemorySource.AUTO.value)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Memory scope={self.scope} owner={self.owner_id} imp={self.importance:.2f}>"
