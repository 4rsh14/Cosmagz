"""Target user resolution helper for Telegram moderation and administrative tools."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, or_, select

from app.database.base import session_scope
from app.database.models import Message, User
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


async def resolve_target_user(
    chat_id: int,
    query: str | int | None = None,
    reply_to_user_id: int | None = None,
    sessionmaker: Any = None,
    bot_id: int | None = None,
) -> int | None:
    """Resolve a target Telegram user ID from reply metadata, numeric ID, username, or display name.

    1. If reply_to_user_id is valid and not pointing to the bot when a specific query is given, prioritize it.
    2. If query is numeric, validate and return it.
    3. If query is a username or display name, search recent chat messages and user database.
    4. Fallback to reply_to_user_id if available.
    """
    clean_query = str(query).strip() if query is not None else ""

    # Check numeric query
    if clean_query:
        # Check if numeric (or signed integer)
        if re.fullmatch(r"^-?\d+$", clean_query):
            try:
                num = int(clean_query)
                if num > 0:
                    return num
            except (ValueError, TypeError):
                pass

    # If reply_to_user_id is provided and valid
    if reply_to_user_id is not None:
        try:
            r_uid = int(reply_to_user_id)
            if r_uid > 0:
                # If reply is to bot itself, but query specified someone else, fall through to resolve query
                if bot_id is not None and r_uid == bot_id and clean_query:
                    pass
                else:
                    return r_uid
        except (ValueError, TypeError):
            pass

    if not clean_query or sessionmaker is None:
        return reply_to_user_id if reply_to_user_id and int(reply_to_user_id) > 0 else None

    # Strip leading @ or common prefixes
    lookup_name = clean_query.lstrip("@").strip().lower()
    if not lookup_name:
        return reply_to_user_id if reply_to_user_id and int(reply_to_user_id) > 0 else None

    try:
        async with session_scope(sessionmaker) as session:
            # 1. Search recent chat messages in this group
            stmt_msgs = (
                select(Message.telegram_user_id, Message.username, Message.display_name)
                .where(
                    Message.chat_id == chat_id,
                    Message.telegram_user_id.is_not(None),
                )
                .order_by(Message.id.desc())
                .limit(150)
            )
            result = await session.execute(stmt_msgs)
            rows = result.all()

            # a. Exact match on username
            for uid, uname, dname in rows:
                if uname and uname.lower() == lookup_name:
                    return int(uid)

            # b. Exact match on display name
            for uid, uname, dname in rows:
                if dname and dname.strip().lower() == lookup_name:
                    return int(uid)

            # c. Prefix or fuzzy substring match on display name
            for uid, uname, dname in rows:
                if dname:
                    dn_lower = dname.strip().lower()
                    if dn_lower.startswith(lookup_name) or lookup_name in dn_lower:
                        return int(uid)

            # 2. Search users table
            stmt_users = (
                select(User.telegram_user_id)
                .where(
                    or_(
                        func.lower(User.username) == lookup_name,
                        func.lower(User.first_name) == lookup_name,
                        func.lower(func.coalesce(User.first_name, "") + " " + func.coalesce(User.last_name, "")).like(f"%{lookup_name}%"),
                    )
                )
                .limit(1)
            )
            user_res = await session.execute(stmt_users)
            user_uid = user_res.scalar_one_or_none()
            if user_uid:
                return int(user_uid)

    except Exception as exc:
        logger.warning("Error resolving target user from query: %s", exc)

    return reply_to_user_id if reply_to_user_id and int(reply_to_user_id) > 0 else None
