"""Application container — builds and wires every service once."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.ai.prompts import PromptBuilder
from app.ai.service import AIService
from app.ai.router import ModelRouter
from app.admin.service import AdminService
from app.tools.base import ToolRegistry
from app.tools.calculator import CalculatorTool
from app.tools.content_extractor import ContentExtractor
from app.tools.lightpanda_browser import LightpandaBrowser
from app.tools.prices import CryptoPriceTool, IranPriceTool
from app.tools.search import DuckDuckGoBackend, SearchBackend, SearXNGBackend, TavilyBackend, WebSearchTool
from app.tools.weather import WeatherTool
from app.tools.web_fetch import WebFetchTool
from app.tools.wiki import WikiTool
from app.config.app_config import (
    BotAppConfig,
    PlansConfig,
    load_bot_app_config,
    load_plans_config,
)
from app.config.settings import Settings
from app.database.base import make_async_engine, make_sessionmaker
from app.groups.service import GroupService
from app.memory.service import MemoryService
from app.memory.short_term import ShortTermContextService
from app.services.metrics import MetricsService
from app.subscriptions.plans import PlanService
from app.subscriptions.quota import QuotaService
from app.subscriptions.ratelimit import RateLimiter
from app.bot.triggers import TriggerDetector
from app.users.service import UserService
from app.utils.cache import CacheRegistry, make_cache_registry
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)



@dataclass
class RuntimeState:
    """Values only known after connecting to Telegram."""

    bot_username: str | None = None
    bot_id: int | None = None
    bot: Any = None


@dataclass
class Container:
    settings: Settings
    bot_cfg: BotAppConfig
    plans_cfg: PlansConfig
    engine: AsyncEngine | None
    sessionmaker: async_sessionmaker
    caches: CacheRegistry

    plans: PlanService
    quota: QuotaService
    rate_limiter: RateLimiter
    users: UserService
    groups: GroupService
    memory: MemoryService
    short_term: ShortTermContextService
    ai: AIService
    admin: AdminService
    metrics: MetricsService
    prompts: PromptBuilder
    triggers: TriggerDetector

    tools: ToolRegistry = field(default_factory=ToolRegistry)
    concurrency: Any = None
    media_downloader: Any = None
    runtime: RuntimeState = field(default_factory=RuntimeState)
    background_tasks: set = field(default_factory=set)
    notifier: Any = None
    error_tracker: Any = None
    bot_guard: Any = None
    business: Any = None
    scheduler: Any = None
    _prune_task: asyncio.Task | None = None

    def __post_init__(self) -> None:
        if self.concurrency is None:
            from app.services.concurrency import ConcurrencyManager
            self.concurrency = ConcurrencyManager()
        if self.media_downloader is None:
            from app.services.media_downloader import MediaDownloader
            proxy = getattr(self.settings, "telegram_proxy_url", None) or getattr(self.settings, "llm_proxy_url", None)
            self.media_downloader = MediaDownloader(proxy_url=proxy)

    def runtime_bot_getter(self):
        return self.runtime.bot

    @classmethod
    def build(cls, settings: Settings, *, engine: AsyncEngine | None = None) -> "Container":
        bot_cfg = load_bot_app_config(settings)
        plans_cfg = load_plans_config(settings)

        data_dir = Path("data")
        if settings.database_url.startswith("sqlite") and ":memory:" not in settings.database_url:
            try:
                data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                # Restricted filesystems (e.g. OneDrive placeholders): SQLite
                # will raise a clear error if the directory truly can't exist.
                logging.getLogger(__name__).warning("could not create data dir: %s", exc)

        if engine is None:
            engine = make_async_engine(
                settings.database_url,
                pool_size=settings.db_pool_size,
                max_overflow=settings.db_max_overflow,
                pool_timeout=settings.db_pool_timeout,
                pool_recycle=settings.db_pool_recycle,
                pool_pre_ping=settings.db_pool_pre_ping,
                statement_cache_size=settings.db_statement_cache_size,
                ssl_mode=settings.db_ssl_mode,
                ssl_rootcert=settings.db_ssl_rootcert,
            )
        sessionmaker = make_sessionmaker(engine)
        caches = make_cache_registry(default_ttl=30.0)

        plan_service = PlanService(plans_cfg)
        quota = QuotaService(sessionmaker)
        rate_limiter = RateLimiter()
        users = UserService(sessionmaker, caches)
        groups = GroupService(
            sessionmaker,
            caches,
            require_admin_approval=bot_cfg.groups.require_admin_approval,
        )
        memory = MemoryService(sessionmaker, bot_cfg.memory)
        short_term = ShortTermContextService(sessionmaker, bot_cfg.context)

        prompts = PromptBuilder(bot_cfg.identity, bot_cfg.personality)
        router = ModelRouter(bot_cfg, plans_cfg, settings)

        from app.services.admin_notifier import AdminNotifier
        from app.services.error_tracker import ErrorTracker

        notifier = AdminNotifier(
            settings.telegram_bot_token,
            settings.admin_telegram_id,
            settings.telegram_proxy_url,
            enabled=settings.admin_error_notifications,
        )
        error_tracker = ErrorTracker(
            log_dir=settings.log_dir,
            notifier=notifier,
        )
        tool_proxy = settings.llm_proxy_url or settings.telegram_proxy_url

        # Search backends factory
        search_backends: dict[str, SearchBackend] = {
            "duckduckgo": DuckDuckGoBackend(proxy_url=tool_proxy),
        }
        if settings.searxng_base_url:
            search_backends["searxng"] = SearXNGBackend(
                base_url=settings.searxng_base_url,
                categories=settings.searxng_categories,
                proxy_url=tool_proxy,
            )
        if settings.tavily_api_key:
            search_backends["tavily"] = TavilyBackend(
                api_key=settings.tavily_api_key,
                proxy_url=tool_proxy,
            )
        if settings.tinyfish_api_key:
            from app.tools.search import TinyFishBackend
            search_backends["tinyfish"] = TinyFishBackend(
                api_key=settings.tinyfish_api_key,
                proxy_url=tool_proxy,
            )

        primary_search = search_backends.get(settings.search_backend_primary) or search_backends.get("tinyfish") or search_backends["duckduckgo"]
        fallback_searches: list[SearchBackend] = []
        if settings.search_backend_fallback and settings.search_backend_fallback != "none":
            fb = search_backends.get(settings.search_backend_fallback)
            if fb and fb != primary_search:
                fallback_searches.append(fb)

        search_cache = caches.get_cache("web_search", ttl_seconds=settings.search_ttl_seconds)
        web_search_tool = WebSearchTool(
            primary_backend=primary_search,
            fallback_backends=fallback_searches,
            cache=search_cache,
            rate_limit_per_minute=settings.search_rate_limit_per_minute,
            max_results=settings.search_max_results,
            proxy_url=tool_proxy,
        )

        # Lightpanda browser & Content Extractor
        browser_runner = None
        if settings.lightpanda_enabled:
            browser_runner = LightpandaBrowser(
                cli_path=settings.lightpanda_cli_path,
                cdp_url=settings.lightpanda_cdp_url,
                timeout_seconds=settings.lightpanda_timeout_seconds,
                use_wsl_on_windows=settings.lightpanda_use_wsl_on_windows,
            )
        extractor = ContentExtractor(max_chars=settings.web_fetch_max_chars)
        fetch_cache = caches.get_cache("web_fetch", ttl_seconds=settings.web_fetch_ttl_seconds)
        web_fetch_tool = WebFetchTool(
            timeout_seconds=settings.web_fetch_timeout_seconds,
            max_chars=settings.web_fetch_max_chars,
            proxy_url=tool_proxy,
            cache=fetch_cache,
            extractor=extractor,
            browser=browser_runner,
            tinyfish_api_key=settings.tinyfish_api_key,
        )

        tool_registry = ToolRegistry()
        tool_registry.register(web_search_tool)
        tool_registry.register(IranPriceTool(proxy_url=tool_proxy))
        tool_registry.register(CryptoPriceTool(proxy_url=tool_proxy))
        tool_registry.register(WeatherTool(proxy_url=tool_proxy))
        tool_registry.register(WikiTool(proxy_url=tool_proxy))
        tool_registry.register(CalculatorTool())
        tool_registry.register(web_fetch_tool)

        admin = AdminService(
            sessionmaker=sessionmaker,
            caches=caches,
            settings=settings,
            quota_service=quota,
            memory_service=memory,
        )
        metrics = MetricsService(sessionmaker)
        triggers = TriggerDetector(bot_cfg.identity, bot_cfg.triggers)

        from app.bot.bot_guard import BotToBotGuard
        from app.services.business import BusinessService
        from app.services.concurrency import ConcurrencyManager
        from app.services.media_downloader import MediaDownloader

        bot_guard = BotToBotGuard()
        business = BusinessService()
        concurrency = ConcurrencyManager()
        media_downloader = MediaDownloader(proxy_url=tool_proxy)

        container_instance = cls(
            settings=settings,
            bot_cfg=bot_cfg,
            plans_cfg=plans_cfg,
            engine=engine,
            sessionmaker=sessionmaker,
            caches=caches,
            plans=plan_service,
            quota=quota,
            rate_limiter=rate_limiter,
            users=users,
            groups=groups,
            memory=memory,
            short_term=short_term,
            ai=None,  # type: ignore
            admin=admin,
            metrics=metrics,
            prompts=prompts,
            triggers=triggers,
            tools=tool_registry,
            concurrency=concurrency,
            media_downloader=media_downloader,
            notifier=notifier,
            error_tracker=error_tracker,
            bot_guard=bot_guard,
            business=business,
        )

        from app.tools.admin_tools import (
            DeleteMessageTool,
            GetBotStatsTool,
            GroupSettingsTool,
            ListActiveChatsTool,
            ModerationTool,
            PurgeMessagesTool,
            SuperAdminTool,
        )
        from app.tools.admin_bash import AdminBashExecuteTool
        from app.tools.host_status import CheckHostStatusTool
        from app.tools.suggestions import RecordSuggestionTool
        from app.tools.telegram_tools import (
            ChatBoostsTool,
            ChatInfoTool,
            CopyOrForwardMessageTool,
            ForumTopicTool,
            InspectChatMembersTool,
            ManageChatTool,
            MessageReactionTool,
            ReadChatHistoryTool,
            SendChecklistTool,
            SendPhotoTool,
            SendPollTool,
            UserProfilePhotosTool,
        )
        from app.tools.user_memory import ManageUserMemoryTool, SaveUserMemoryTool
        from app.tools.voice import TranscribeVoiceTool
        from app.tools.tts_tool import SendVoiceResponseTool
        from app.tools.image_gen import GenerateImageTool
        from app.tools.channel_tools import ChannelManagementTool
        from app.tools.discipline import DisciplineUserTool
        from app.tools.stars_tools import TelegramGiftsTool, TelegramStarsTool
        from app.services.tts import TTSService

        tts_service = TTSService()

        tool_registry.register(DeleteMessageTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(ModerationTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(SuperAdminTool(container_instance))
        tool_registry.register(GroupSettingsTool(container_instance))
        tool_registry.register(ChannelManagementTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(PurgeMessagesTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(GetBotStatsTool(container_instance))
        tool_registry.register(ListActiveChatsTool(container_instance))
        tool_registry.register(TranscribeVoiceTool(container_instance.runtime_bot_getter, settings=settings, proxy_url=tool_proxy))
        tool_registry.register(AdminBashExecuteTool(container_instance, admin_telegram_id=settings.admin_telegram_id))
        tool_registry.register(CheckHostStatusTool(proxy_url=tool_proxy))
        tool_registry.register(RecordSuggestionTool(container=container_instance))
        tool_registry.register(SaveUserMemoryTool(container_instance))
        tool_registry.register(ManageUserMemoryTool(container_instance))
        tool_registry.register(ChatInfoTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(ManageChatTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(InspectChatMembersTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(MessageReactionTool(container_instance.runtime_bot_getter))
        tool_registry.register(SendPollTool(container_instance.runtime_bot_getter))
        tool_registry.register(ForumTopicTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(UserProfilePhotosTool(container_instance.runtime_bot_getter))
        tool_registry.register(SendPhotoTool(container_instance.runtime_bot_getter))
        tool_registry.register(CopyOrForwardMessageTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(ReadChatHistoryTool(sessionmaker, container_instance))
        tool_registry.register(SendVoiceResponseTool(container_instance.runtime_bot_getter, tts_service))
        tool_registry.register(GenerateImageTool(container_instance.runtime_bot_getter, proxy_url=tool_proxy, settings=settings))
        tool_registry.register(DisciplineUserTool(container_instance))
        tool_registry.register(TelegramStarsTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(TelegramGiftsTool(container_instance.runtime_bot_getter, container_instance))
        tool_registry.register(SendChecklistTool(container_instance.runtime_bot_getter))
        tool_registry.register(ChatBoostsTool(container_instance.runtime_bot_getter, container_instance))

        from app.scheduler.service import SchedulerService
        from app.tools.scheduled_tasks import ManageScheduledTasksTool

        scheduler = SchedulerService(sessionmaker, container_instance)
        container_instance.scheduler = scheduler
        tool_registry.register(ManageScheduledTasksTool(scheduler))

        ai = AIService(
            router,
            prompts,
            settings,
            bot_cfg,
            sessionmaker=sessionmaker,
            notifier=notifier,
            tools=tool_registry,
        )
        container_instance.ai = ai
        return container_instance

    def start_retention_loop(self) -> None:
        if self._prune_task is not None and not self._prune_task.done():
            return

        from app.services.retention import RetentionService

        retention = RetentionService(
            self.sessionmaker,
            keep_recent_messages=self.bot_cfg.retention.keep_recent_messages,
            request_log_retention_days=self.settings.request_log_retention_days,
            scheduled_task_retention_days=self.settings.scheduled_task_retention_days,
            batch_size=self.settings.retention_batch_size,
        )

        async def _loop() -> None:
            interval = max(30, self.bot_cfg.retention.prune_interval_seconds)
            while True:
                try:
                    await asyncio.sleep(interval)
                    pruned = await retention.run_once()
                    if any(pruned.values()):
                        logger.info("retention pruned", extra={"rows": pruned})
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 — retention must never crash the bot
                    logger.exception("retention loop failure")

        self._prune_task = asyncio.create_task(_loop())

    def start_scheduler_loop(self) -> None:
        """Start background loop for periodic scheduled tasks."""
        if self.scheduler is not None:
            self.scheduler.start_scheduler_loop()

    async def stop_background(self, *, drain_timeout: float = 5.0) -> None:
        if self.scheduler is not None:
            await self.scheduler.stop()
        if self._prune_task is not None:
            self._prune_task.cancel()
            try:
                await self._prune_task
            except asyncio.CancelledError:
                pass
            self._prune_task = None
        if self.background_tasks:
            # Let short-lived tasks (e.g. memory extraction) finish gracefully,
            # then cancel whatever is stuck.
            try:
                async with asyncio.timeout(drain_timeout):
                    await asyncio.gather(*list(self.background_tasks), return_exceptions=True)
            except TimeoutError:
                for task in list(self.background_tasks):
                    task.cancel()
                await asyncio.gather(*list(self.background_tasks), return_exceptions=True)
        self.background_tasks.clear()


    async def aclose(self) -> None:
        await self.stop_background()
        await self.tools.close_all()
        await self.ai.close()
        if self.engine is not None:
            await self.engine.dispose()
