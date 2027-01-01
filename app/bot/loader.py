"""Dispatcher/bot assembly."""

from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
)

from app.bot.handlers import admin as admin_handlers
from app.bot.handlers import callbacks as callback_handlers
from app.bot.handlers import moderation as moderation_handlers
from app.bot.handlers import public as public_handlers
from app.bot.middleware import ContextRecorderMiddleware
from app.services.container import Container

PRIVATE_COMMANDS = [
    BotCommand(command="start", description="معرفی و شروع"),
    BotCommand(command="help", description="راهنما"),
    BotCommand(command="ask", description="پرسیدن مستقیم سؤال از کسمگز"),
    BotCommand(command="stats", description="وضعیت مصرف من"),
    BotCommand(command="memory", description="حافظه‌ی بلندمدت من"),
    BotCommand(command="tasks", description="کارهای زمان‌بندی‌شده من"),
    BotCommand(command="forget", description="حذف یک خاطره"),
    BotCommand(command="forget_me", description="پاک کردن کامل حافظه‌ی من"),
]

GROUP_COMMANDS = [
    BotCommand(command="ask", description="پرسیدن سؤال از کسمگز"),
    BotCommand(command="stats", description="وضعیت مصرف من"),
    BotCommand(command="help", description="راهنما"),
    BotCommand(command="tasks", description="کارهای زمان‌بندی‌شده من"),
    BotCommand(command="personality", description="[مدیر گروه] تنظیم شخصیت و لحن"),
    BotCommand(command="kick", description="[مدیر گروه] اخراج (ریپلای)"),
    BotCommand(command="mute", description="[مدیر گروه] بی‌صدا کردن (ریپلای)"),
    BotCommand(command="unmute", description="[مدیر گروه] رفع بی‌صدا"),
    BotCommand(command="gban", description="[مدیر گروه] مسدودسازی از گروه"),
    BotCommand(command="gunban", description="[مدیر گروه] رفع مسدودی"),
    BotCommand(command="pin", description="[مدیر گروه] سنجاق پیام (ریپلای)"),
]

ADMIN_ONLY_COMMANDS = [
    BotCommand(command="user", description="[مدیر] بررسی کاربر"),
    BotCommand(command="info", description="[مدیر] اطلاعات کاربر یا گروه (ریپلای)"),
    BotCommand(command="setplan", description="[مدیر] تغییر اشتراک کاربر"),
    BotCommand(command="resetquota", description="[مدیر] صفر کردن سهمیه"),
    BotCommand(command="resetmemory", description="[مدیر] پاک کردن حافظه‌ی کاربر"),
    BotCommand(command="ban", description="[مدیر] مسدود کردن کاربر"),
    BotCommand(command="unban", description="[مدیر] رفع مسدودی"),
    BotCommand(command="disable", description="[مدیر] غیرفعال کردن حساب"),
    BotCommand(command="enable", description="[مدیر] فعال کردن حساب"),
    BotCommand(command="audit", description="[مدیر] گزارش عملیات مدیریتی"),
    BotCommand(command="errors", description="[مدیر] آخرین خطاهای ثبت‌شده"),
    BotCommand(command="error", description="[مدیر] بررسی خطای سیستمی با کد"),
    BotCommand(command="groupnote", description="[گروه] ثبت نکته/قانون برای گروه"),
    BotCommand(command="groupnotes", description="[گروه] لیست نکات گروه"),
    BotCommand(command="groupclear", description="[گروه] پاک‌سازی نکات گروه"),
]


def build_dispatcher(container: Container) -> Dispatcher:
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher["container"] = container

    dispatcher.message.outer_middleware(ContextRecorderMiddleware())
    dispatcher.guest_message.outer_middleware(ContextRecorderMiddleware())
    dispatcher.business_message.outer_middleware(ContextRecorderMiddleware())

    dispatcher.include_router(callback_handlers.router)
    dispatcher.include_router(moderation_handlers.router)
    dispatcher.include_router(public_handlers.router)
    dispatcher.include_router(admin_handlers.router)
    return dispatcher


def register_error_handler(dispatcher: Dispatcher) -> None:
    from app.bot.handlers.errors import on_error

    dispatcher.errors.register(on_error)


async def setup_bot_commands(bot: Bot, container: Container) -> None:
    await bot.set_my_commands(PRIVATE_COMMANDS, scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands(GROUP_COMMANDS, scope=BotCommandScopeAllGroupChats())
    admin_id = container.settings.admin_telegram_id
    if admin_id is not None:
        try:
            await bot.set_my_commands(
                [*PRIVATE_COMMANDS, *ADMIN_ONLY_COMMANDS],
                scope=BotCommandScopeChat(chat_id=int(admin_id)),
            )
        except Exception:
            pass

    name_fa = container.bot_cfg.identity.display_name_fa
    name_en = container.bot_cfg.identity.name_en
    try:
        await bot.set_my_description(
            f"🤖 {name_fa} ({name_en}) — هوش مصنوعی برای گروه‌های تلگرام.\n"
            "من را به گروه اضافه کن و نامم را صدا بزن!\n\n"
            "دستورها: /help"
        )
        await bot.set_my_short_description(
            f"{name_fa} — هوش مصنوعی برای گروه‌های تلگرام"
        )
    except Exception:
        pass


def build_bot(container: Container) -> Bot:
    session = None
    proxy = container.settings.telegram_proxy_url
    if proxy:
        from aiogram.client.session.aiohttp import AiohttpSession

        session = AiohttpSession(proxy=proxy)
    return Bot(
        token=container.settings.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )