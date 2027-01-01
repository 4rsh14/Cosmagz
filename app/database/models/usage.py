"""Per-user usage counters backing quota enforcement.

Two row granularities per user:
  period_type='daily'   period_key='YYYY-MM-DD'
  period_type='monthly' period_key='YYYY-MM'

Quota consumption uses ONE atomic conditional UPDATE per counter, so concurrent
requests from the same user can never push a counter past its limit — no
application-level locking required, portable across SQLite and PostgreSQL.
"""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class UsageRecord(Base):
    __tablename__ = "usage_records"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "period_type", "period_key", name="uq_usage_user_period"
        ),
        Index("ix_usage_user_period", "user_id", "period_type", "period_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    period_type: Mapped[str] = mapped_column(String(16))  # daily | monthly
    period_key: Mapped[str] = mapped_column(String(16))
    requests: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<UsageRecord id={self.id} user={self.user_id} "
            f"period={self.period_type}:{self.period_key} reqs={self.requests}>"
        )
