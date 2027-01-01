"""Group lifecycle service."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.models import Group
from app.database.repositories.bundle import Repositories
from app.exceptions import GroupNotFoundError
from app.utils.cache import CacheRegistry


class GroupService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        caches: CacheRegistry,
        require_admin_approval: bool = False,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._cache = caches.get_cache("groups")
        self._require_approval = require_admin_approval

    @property
    def require_approval(self) -> bool:
        return self._require_approval

    @require_approval.setter
    def require_approval(self, value: bool) -> None:
        self._require_approval = bool(value)

    def set_require_approval(self, enabled: bool) -> None:
        self._require_approval = bool(enabled)

    async def enable_all(self) -> int:
        """Enable all disabled groups in the database and clear cache."""
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            count = await repos.groups.enable_all()
            await session.commit()
        self._cache.clear()
        return count

    async def ensure_group(
        self,
        telegram_chat_id: int,
        *,
        title: str | None = None,
        chat_type: str = "group",
        default_bot_enabled: bool | None = None,
    ) -> tuple[Group, bool]:
        """Get-or-create; refreshes the title when it changes."""
        cached = self._cache.get(telegram_chat_id)
        if cached is not None and (not title or cached.title == title):
            return cached, False

        if default_bot_enabled is None:
            default_bot_enabled = not self._require_approval

        async with self._sessionmaker() as session:
            repos = Repositories(session)
            group, created = await repos.groups.upsert(
                telegram_chat_id,
                title=title,
                type=chat_type,
                default_bot_enabled=default_bot_enabled,
            )
            await session.commit()
        self._cache.set(telegram_chat_id, group)
        return group, created

    async def get_by_chat_id(self, telegram_chat_id: int) -> Group | None:
        cached = self._cache.get(telegram_chat_id)
        if cached is not None:
            return cached
        async with self._sessionmaker() as session:
            group = await Repositories(session).groups.get_by_chat_id(telegram_chat_id)
        if group is not None:
            self._cache.set(telegram_chat_id, group)
        return group

    @staticmethod
    def effective_context_limit(group: Group | None, global_default: int) -> int:
        if group is not None and group.context_limit and group.context_limit > 0:
            return int(group.context_limit)
        return global_default

    async def set_enabled(self, telegram_chat_id: int, enabled: bool) -> None:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            group = await repos.groups.get_by_chat_id(telegram_chat_id)
            if group is None:
                raise GroupNotFoundError(f"unknown chat {telegram_chat_id}")
            await repos.groups.set_enabled(group.id, enabled)
            await session.commit()
        self._cache.invalidate(telegram_chat_id)

    async def set_context_limit(self, telegram_chat_id: int, limit: int | None) -> None:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            group = await repos.groups.get_by_chat_id(telegram_chat_id)
            if group is None:
                raise GroupNotFoundError(f"unknown chat {telegram_chat_id}")
            await repos.groups.set_context_limit(group.id, limit)
            await session.commit()
        self._cache.invalidate(telegram_chat_id)

    async def get_group_settings(self, telegram_chat_id: int) -> dict:
        group = await self.get_by_chat_id(telegram_chat_id)
        if group is None:
            raise GroupNotFoundError(f"unknown chat {telegram_chat_id}")
        return dict(group.settings or {})

    async def update_group_settings(
        self, telegram_chat_id: int, new_settings: dict, *, merge: bool = True
    ) -> dict:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            group = await repos.groups.get_by_chat_id(telegram_chat_id)
            if group is None:
                raise GroupNotFoundError(f"unknown chat {telegram_chat_id}")
            current_settings = dict(group.settings or {})
            if merge:
                current_settings.update(new_settings)
                updated = current_settings
            else:
                updated = dict(new_settings)
            await repos.groups.update_settings(group.id, updated)
            await session.commit()
        self._cache.invalidate(telegram_chat_id)
        return updated

    async def get_group_personality(
        self, telegram_chat_id: int, global_default=None
    ):
        settings = await self.get_group_settings(telegram_chat_id)
        raw_personality = settings.get("personality", {})
        if global_default is None:
            return raw_personality
        default_dict = global_default.model_dump() if hasattr(global_default, "model_dump") else dict(global_default)
        default_dict.update({k: v for k, v in raw_personality.items() if v is not None})
        from app.config.app_config import PersonalityConfig
        return PersonalityConfig(**default_dict)

    async def set_group_personality(
        self, telegram_chat_id: int, personality_data: dict
    ) -> dict:
        from app.config.app_config import PersonalityConfig
        if isinstance(personality_data, PersonalityConfig):
            data = personality_data.model_dump()
        else:
            data = dict(personality_data)
        settings = await self.get_group_settings(telegram_chat_id)
        current_p = dict(settings.get("personality", {}))
        current_p.update(data)
        settings["personality"] = current_p
        await self.update_group_settings(telegram_chat_id, settings, merge=False)
        return current_p

    async def list_chats(
        self, limit: int = 20, offset: int = 0, chat_type: str = "all"
    ) -> list[Group]:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            return await repos.groups.list_chats(
                limit=limit, offset=offset, chat_type=chat_type
            )