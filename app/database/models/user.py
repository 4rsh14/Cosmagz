"""Persistent Telegram user record."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Optional

from sqlalchemy import BigInteger, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow
from app.database.types import UTCDateTime


class SubscriptionTier(StrEnum):
    FREE = "FREE"
    PRO = "PRO"
    PLUS = "PLUS"
    ULTRA = "ULTRA"


class UserStatus(StrEnum):
    ACTIVE = "ACTIVE"
    BANNED = "BANNED"      # blocked by a super admin; bot ignores them
    DISABLED = "DISABLED"  # temporarily suspended; friendly notice shown


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow
    )
    subscription_tier: Mapped[str] = mapped_column(
        String(16), default=SubscriptionTier.FREE.value
    )
    # When set, the tier is temporary; after this instant the user drops back
    # to FREE automatically (checked lazily on every incoming message).
    subscription_expires_at: Mapped[Optional[datetime]] = mapped_column(
        UTCDateTime(), nullable=True, default=None
    )
    status: Mapped[str] = mapped_column(String(16), default=UserStatus.ACTIVE.value)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<User id={self.id} tg={self.telegram_user_id} tier={self.subscription_tier}>"
