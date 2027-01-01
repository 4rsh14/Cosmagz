"""Short-term group context: recent-message window + reply-chain assembly."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.app_config import ContextConfig
from app.database.base import session_scope
from app.database.models import Message
from app.database.repositories.bundle import Repositories


@dataclass
class ContextBundle:
    """Assembled short-term context for one trigger."""

    messages: list[Message] = field(default_factory=list)
    reply_chain: list[Message] = field(default_factory=list)
    user_recent: list[Message] = field(default_factory=list)
    dropped_count: int = 0
    total_chars: int = 0
    topic_summary: str | None = None


class ShortTermContextService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], context_cfg: ContextConfig) -> None:
        self._sessionmaker = sessionmaker
        self._cfg = context_cfg

    async def record(
        self,
        *,
        chat_id: int,
        telegram_message_id: int,
        telegram_user_id: int | None = None,
        username: str | None = None,
        display_name: str | None = None,
        text: str | None = None,
        reply_to_message_id: int | None = None,
        message_type: str = "text",
        sent_at=None,
        meta: dict | None = None,
    ) -> bool:
        """Store one context message; returns False on duplicates."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            stored = await repos.messages.add(
                chat_id=chat_id,
                telegram_message_id=telegram_message_id,
                telegram_user_id=telegram_user_id,
                username=username,
                display_name=display_name,
                text=text,
                reply_to_message_id=reply_to_message_id,
                message_type=message_type,
                sent_at=sent_at,
                meta=meta,
            )
            return stored is not None

    async def delete_messages(
        self, chat_id: int, telegram_message_ids: list[int]
    ) -> int:
        """Delete messages from context store."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.messages.delete_by_telegram_ids(
                chat_id, telegram_message_ids
            )

    async def build_context(
        self,
        chat_id: int,
        trigger_reply_to: int | None,
        *,
        max_messages: int,
        char_budget: int | None = None,
        reply_chain_depth: int = 3,
        telegram_user_id: int | None = None,
        user_recent_limit: int | None = None,
    ) -> ContextBundle:
        """Recent window + reply-chain ancestors + user-specific messages.

        Deduplicates across all sources. Reply-chain members and the newest
        message are protected from trimming.
        """
        budget = char_budget if char_budget is not None else self._cfg.char_budget
        user_limit = user_recent_limit if user_recent_limit is not None else self._cfg.user_recent_messages

        async with self._sessionmaker() as session:
            repos = Repositories(session)
            window = await repos.messages.get_recent(chat_id, max_messages)

            chain: list[Message] = []
            if trigger_reply_to is not None:
                seen_ids: set[int] = set()
                cursor = trigger_reply_to
                for _ in range(reply_chain_depth):
                    if cursor in seen_ids or cursor == 0:
                        break
                    seen_ids.add(cursor)
                    fetched = await repos.messages.get_by_telegram_ids(chat_id, [cursor])
                    parent = fetched.get(cursor)
                    if parent is None:
                        break
                    if parent.id not in {m.id for m in window}:
                        chain.append(parent)
                    cursor = parent.reply_to_message_id or 0
            chain.reverse()

            user_recent: list[Message] = []
            if telegram_user_id is not None and user_limit > 0:
                user_msgs = await repos.messages.get_recent_by_user(
                    chat_id, telegram_user_id, user_limit
                )
                window_ids = {m.id for m in window}
                chain_ids = {m.id for m in chain}
                user_recent = [
                    m for m in user_msgs
                    if m.id not in window_ids and m.id not in chain_ids
                ]

        protected_ids = {m.id for m in chain}
        kept: list[Message] = []
        dropped = 0
        total_chars = 0
        for index, msg in reversed(list(enumerate(window))):
            text_len = len(msg.text or "")
            is_newest = index == len(window) - 1
            is_protected = is_newest or msg.id in protected_ids
            if is_protected:
                kept.append(msg)
                total_chars += text_len
                continue
            if total_chars + text_len <= budget:
                kept.append(msg)
                total_chars += text_len
            else:
                dropped += 1
        kept.reverse()

        topic_summary = None
        if dropped > 0:
            kept_ids = {m.id for m in kept}
            dropped_msgs = [m for m in window if m.id not in kept_ids]
            if dropped_msgs:
                snippets = []
                for m in dropped_msgs[-8:]:
                    sender = m.display_name or m.username or "کاربر"
                    txt = (m.text or "").strip().replace("\n", " ")
                    if len(txt) > 40:
                        txt = txt[:37] + "..."
                    if txt:
                        snippets.append(f"{sender}: {txt}")
                if snippets:
                    topic_summary = "خلاصه مباحث پیشین: " + " | ".join(snippets)

        return ContextBundle(
            messages=kept,
            reply_chain=chain,
            user_recent=user_recent,
            dropped_count=dropped,
            total_chars=total_chars,
            topic_summary=topic_summary,
        )

    async def prune_chat(self, chat_id: int, keep: int | None = None) -> int:
        keep = keep or 150
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.messages.prune_keep_latest(chat_id, keep)

    async def prune_all(self, keep: int | None = None) -> int:
        keep = keep or 150
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.messages.prune_all_chats(keep)
