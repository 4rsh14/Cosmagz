"""Welcome & farewell message management service for groups in Cosmagz.

Provides:
- Auto-cleanup / timeout timer for welcome messages (clean chat)
- Custom welcome & farewell text templates with placeholders ({name}, {mention}, {title}, {username}, {id}, {bot_name})
- Removal of previous welcome message when a new member joins (anti-spam)
- Interactive configuration cards with inline buttons for group admins and super admins
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)

from app.services.container import Container
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

# Tracks the last sent welcome message ID per chat to allow clean replacement
_last_welcome_messages: dict[int, int] = {}


def reset_welcome_state() -> None:
    """Clear in-memory state (useful for tests)."""
    _last_welcome_messages.clear()


async def get_welcome_config(container: Container, chat_id: int) -> dict[str, Any]:
    """Retrieve welcome settings for a group, falling back to defaults."""
    try:
        settings = await container.groups.get_group_settings(chat_id)
    except Exception:
        settings = {}

    w = settings.get("welcome") or {}
    default_enabled = getattr(container.bot_cfg.social, "greet_new_members", True)
    return {
        "enabled": bool(w.get("enabled", default_enabled)),
        "timer": int(w.get("timer", 60)),  # 60 seconds default auto-delete
        "clean_previous": bool(w.get("clean_previous", True)),
        "text": w.get("text"),
    }


async def set_welcome_config(
    container: Container, chat_id: int, updates: dict[str, Any]
) -> dict[str, Any]:
    """Update welcome settings for a group."""
    settings = await container.groups.get_group_settings(chat_id)
    current = dict(settings.get("welcome") or {})
    current.update(updates)
    settings["welcome"] = current
    await container.groups.update_group_settings(chat_id, settings, merge=False)
    return current


async def get_farewell_config(container: Container, chat_id: int) -> dict[str, Any]:
    """Retrieve farewell settings for a group, falling back to defaults."""
    try:
        settings = await container.groups.get_group_settings(chat_id)
    except Exception:
        settings = {}

    f = settings.get("farewell") or {}
    default_enabled = getattr(container.bot_cfg.social, "farewell_members", False)
    return {
        "enabled": bool(f.get("enabled", default_enabled)),
        "timer": int(f.get("timer", 30)),  # 30 seconds default auto-delete
        "text": f.get("text"),
    }


async def set_farewell_config(
    container: Container, chat_id: int, updates: dict[str, Any]
) -> dict[str, Any]:
    """Update farewell settings for a group."""
    settings = await container.groups.get_group_settings(chat_id)
    current = dict(settings.get("farewell") or {})
    current.update(updates)
    settings["farewell"] = current
    await container.groups.update_group_settings(chat_id, settings, merge=False)
    return current


def format_welcome_message(
    template: str | None,
    users: list[User],
    chat_title: str,
    bot_name: str,
) -> str:
    """Format the welcome greeting using custom template or default text."""
    mentions_list = []
    names_list = []
    usernames_list = []
    ids_list = []

    for u in users:
        safe_name = (u.first_name or "کاربر").replace("<", "&lt;").replace(">", "&gt;")
        mentions_list.append(f'<a href="tg://user?id={u.id}">{safe_name}</a>')
        names_list.append(safe_name)
        usernames_list.append(f"@{u.username}" if u.username else safe_name)
        ids_list.append(str(u.id))

    joined_mentions = " و ".join(mentions_list)
    joined_names = " و ".join(names_list)
    joined_usernames = " و ".join(usernames_list)
    joined_ids = ", ".join(ids_list)
    safe_title = (chat_title or "گروه").replace("<", "&lt;").replace(">", "&gt;")

    if template and template.strip():
        text = template
        text = text.replace("{mention}", joined_mentions)
        text = text.replace("{name}", joined_names)
        text = text.replace("{username}", joined_usernames)
        text = text.replace("{id}", joined_ids)
        text = text.replace("{title}", safe_title)
        text = text.replace("{bot_name}", bot_name)
        return text

    return (
        f"👋 خوش آمدید {joined_mentions}!\n\n"
        f"به گروه <b>{safe_title}</b> خوش آمدید.\n"
        f"من «{bot_name}» هستم؛ اگر جایی نامم را صدا بزنید پاسخ می‌دهم.\n"
        f"مثلاً بنویسید: «{bot_name}، نظرت چیه؟»\n"
        "راهنمای کامل: /help"
    )


def format_farewell_message(
    template: str | None,
    user: User,
    chat_title: str,
    bot_name: str,
) -> str:
    """Format farewell message using custom template or default text."""
    safe_name = (user.first_name or "کاربر").replace("<", "&lt;").replace(">", "&gt;")
    mention = f'<a href="tg://user?id={user.id}">{safe_name}</a>'
    username = f"@{user.username}" if user.username else safe_name
    safe_title = (chat_title or "گروه").replace("<", "&lt;").replace(">", "&gt;")

    if template and template.strip():
        text = template
        text = text.replace("{mention}", mention)
        text = text.replace("{name}", safe_name)
        text = text.replace("{username}", username)
        text = text.replace("{id}", str(user.id))
        text = text.replace("{title}", safe_title)
        text = text.replace("{bot_name}", bot_name)
        return text

    return f"😢 <b>{safe_name}</b> گروه <b>{safe_title}</b> را ترک کرد. امیدواریم دوباره ببینیمت!"


def schedule_message_deletion(
    bot: Bot,
    chat_id: int,
    message_id: int,
    delay_seconds: int,
    container: Container,
) -> None:
    """Schedule asynchronous deletion of a message after a delay."""
    if delay_seconds <= 0:
        return

    async def _do_delete() -> None:
        try:
            await asyncio.sleep(delay_seconds)
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except (TelegramAPIError, Exception) as exc:
            logger.debug(
                "failed to auto-delete message %s in chat %s: %s",
                message_id,
                chat_id,
                exc,
            )

    task = asyncio.create_task(_do_delete())
    container.background_tasks.add(task)
    task.add_done_callback(container.background_tasks.discard)


async def handle_new_chat_members(message: Message, container: Container) -> None:
    """Entry point for new_chat_members event in groups."""
    chat = message.chat
    if chat.type not in ("group", "supergroup"):
        return

    # Check whether the bot is enabled in this chat
    group = await container.groups.get_by_chat_id(chat.id)
    if group is not None and not group.bot_enabled:
        return

    config = await get_welcome_config(container, chat.id)
    if not config["enabled"]:
        return

    # Filter out bots
    real_users = [
        u for u in (message.new_chat_members or []) if not getattr(u, "is_bot", False)
    ]
    if not real_users:
        return

    # If clean_previous is enabled, delete previous welcome message in this chat
    if config["clean_previous"]:
        prev_msg_id = _last_welcome_messages.get(chat.id)
        if prev_msg_id is not None and message.bot is not None:
            try:
                await message.bot.delete_message(chat_id=chat.id, message_id=prev_msg_id)
            except Exception:
                pass

    bot_name = container.bot_cfg.identity.display_name_fa
    text = format_welcome_message(
        config.get("text"),
        real_users,
        chat.title or "گروه",
        bot_name,
    )

    try:
        sent = await message.answer(text, parse_mode="HTML")
        _last_welcome_messages[chat.id] = sent.message_id
        if config["timer"] > 0 and message.bot is not None:
            schedule_message_deletion(
                message.bot, chat.id, sent.message_id, config["timer"], container
            )
    except Exception as exc:
        logger.warning("failed to send welcome message: %s", exc)


async def handle_left_chat_member(message: Message, container: Container) -> None:
    """Entry point for left_chat_member event in groups."""
    chat = message.chat
    if chat.type not in ("group", "supergroup"):
        return

    group = await container.groups.get_by_chat_id(chat.id)
    if group is not None and not group.bot_enabled:
        return

    config = await get_farewell_config(container, chat.id)
    if not config["enabled"]:
        return

    member = message.left_chat_member
    if member is None or getattr(member, "is_bot", False):
        return

    bot_name = container.bot_cfg.identity.display_name_fa
    text = format_farewell_message(
        config.get("text"),
        member,
        chat.title or "گروه",
        bot_name,
    )

    try:
        sent = await message.answer(text, parse_mode="HTML")
        if config["timer"] > 0 and message.bot is not None:
            schedule_message_deletion(
                message.bot, chat.id, sent.message_id, config["timer"], container
            )
    except Exception as exc:
        logger.warning("failed to send farewell message: %s", exc)


def build_welcome_card(
    chat_id: int, chat_title: str, config: dict[str, Any]
) -> tuple[str, InlineKeyboardMarkup]:
    """Generate the status message and interactive keyboard for welcome settings."""
    enabled = config["enabled"]
    timer = config["timer"]
    custom_text = config.get("text")
    clean_prev = config.get("clean_previous", True)

    timer_str = f"{timer} ثانیه" if timer > 0 else "خاموش (حذف نمی‌شود)"
    status_emoji = "🟢 فعال" if enabled else "🔴 غیرفعال"
    text_desc = "سفارشی" if custom_text else "پیش‌فرض سیستم"

    lines = [
        f"⚙️ <b>تنظیمات پیام خوش‌آمدگویی گروه:</b> {chat_title}",
        "",
        f"• <b>وضعیت ارسال:</b> {status_emoji}",
        f"• <b>مهلت حذف خودکار:</b> ⏱️ {timer_str}",
        f"• <b>پاکسازی پیام قبلی:</b> {'✅ فعال' if clean_prev else '❌ غیرفعال'}",
        f"• <b>متن پیام:</b> 📝 {text_desc}",
        "",
    ]
    if custom_text:
        lines.extend([
            "<b>متن فعلی:</b>",
            f"<code>{custom_text}</code>",
            "",
        ])

    lines.extend([
        "💡 <b>متغیرهای قابل استفاده در متن:</b>",
        "• <code>{mention}</code> : نام و لینک کاربر",
        "• <code>{name}</code> : فقط نام کاربر",
        "• <code>{username}</code> : آیدی کاربری (@)",
        "• <code>{title}</code> : نام گروه",
        "• <code>{id}</code> : شناسه عددی کاربر",
        "• <code>{bot_name}</code> : نام ربات",
        "",
        "دستورات سریع متنی:",
        "• <code>/welcome on</code> یا <code>/welcome off</code>",
        "• <code>/welcome timer [ثانیه]</code> (مثلاً <code>/welcome timer 30</code>)",
        "• <code>/welcome set [متن جدید]</code>",
        "• <code>/welcome reset</code> (بازگشت به پیش‌فرض)",
        "• <code>/welcome test</code> (ارسال آزمایشی پیام)",
    ])

    toggle_btn = InlineKeyboardButton(
        text="🔴 غیرفعال‌سازی" if enabled else "🟢 فعال‌سازی",
        callback_data=f"wlc:toggle:{chat_id}",
    )
    t15 = InlineKeyboardButton(
        text="⏱️ ۱۵ث" + (" ✓" if timer == 15 else ""),
        callback_data=f"wlc:timer:{chat_id}:15",
    )
    t30 = InlineKeyboardButton(
        text="⏱️ ۳۰ث" + (" ✓" if timer == 30 else ""),
        callback_data=f"wlc:timer:{chat_id}:30",
    )
    t60 = InlineKeyboardButton(
        text="⏱️ ۱دقیقه" + (" ✓" if timer == 60 else ""),
        callback_data=f"wlc:timer:{chat_id}:60",
    )
    t0 = InlineKeyboardButton(
        text="♾️ هرگز" + (" ✓" if timer == 0 else ""),
        callback_data=f"wlc:timer:{chat_id}:0",
    )
    reset_btn = InlineKeyboardButton(
        text="🔄 بازنشانی به پیش‌فرض",
        callback_data=f"wlc:reset:{chat_id}",
    )
    test_btn = InlineKeyboardButton(
        text="👁️ ارسال آزمایشی",
        callback_data=f"wlc:test:{chat_id}",
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [toggle_btn],
            [t15, t30, t60, t0],
            [reset_btn, test_btn],
        ]
    )
    return "\n".join(lines), keyboard


def build_farewell_card(
    chat_id: int, chat_title: str, config: dict[str, Any]
) -> tuple[str, InlineKeyboardMarkup]:
    """Generate the status message and interactive keyboard for farewell settings."""
    enabled = config["enabled"]
    timer = config["timer"]
    custom_text = config.get("text")

    timer_str = f"{timer} ثانیه" if timer > 0 else "خاموش (حذف نمی‌شود)"
    status_emoji = "🟢 فعال" if enabled else "🔴 غیرفعال"
    text_desc = "سفارشی" if custom_text else "پیش‌فرض سیستم"

    lines = [
        f"⚙️ <b>تنظیمات پیام خداحافظی گروه:</b> {chat_title}",
        "",
        f"• <b>وضعیت ارسال:</b> {status_emoji}",
        f"• <b>مهلت حذف خودکار:</b> ⏱️ {timer_str}",
        f"• <b>متن پیام:</b> 📝 {text_desc}",
        "",
    ]
    if custom_text:
        lines.extend([
            "<b>متن فعلی:</b>",
            f"<code>{custom_text}</code>",
            "",
        ])

    lines.extend([
        "💡 <b>متغیرهای قابل استفاده:</b>",
        "• <code>{mention}</code>, <code>{name}</code>, <code>{username}</code>, <code>{title}</code>, <code>{bot_name}</code>",
        "",
        "دستورات سریع:",
        "• <code>/farewell on</code> یا <code>/farewell off</code>",
        "• <code>/farewell timer [ثانیه]</code>",
        "• <code>/farewell set [متن جدید]</code>",
        "• <code>/farewell reset</code>",
        "• <code>/farewell test</code>",
    ])

    toggle_btn = InlineKeyboardButton(
        text="🔴 غیرفعال‌سازی" if enabled else "🟢 فعال‌سازی",
        callback_data=f"frw:toggle:{chat_id}",
    )
    t15 = InlineKeyboardButton(
        text="⏱️ ۱۵ث" + (" ✓" if timer == 15 else ""),
        callback_data=f"frw:timer:{chat_id}:15",
    )
    t30 = InlineKeyboardButton(
        text="⏱️ ۳۰ث" + (" ✓" if timer == 30 else ""),
        callback_data=f"frw:timer:{chat_id}:30",
    )
    t60 = InlineKeyboardButton(
        text="⏱️ ۱دقیقه" + (" ✓" if timer == 60 else ""),
        callback_data=f"frw:timer:{chat_id}:60",
    )
    t0 = InlineKeyboardButton(
        text="♾️ هرگز" + (" ✓" if timer == 0 else ""),
        callback_data=f"frw:timer:{chat_id}:0",
    )
    reset_btn = InlineKeyboardButton(
        text="🔄 بازنشانی به پیش‌فرض",
        callback_data=f"frw:reset:{chat_id}",
    )
    test_btn = InlineKeyboardButton(
        text="👁️ ارسال آزمایشی",
        callback_data=f"frw:test:{chat_id}",
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [toggle_btn],
            [t15, t30, t60, t0],
            [reset_btn, test_btn],
        ]
    )
    return "\n".join(lines), keyboard


async def _user_can_manage_chat(
    bot: Bot, chat_id: int, user_id: int, container: Container
) -> bool:
    """Check if caller is super admin or group administrator."""
    if container.admin.is_super_admin(user_id):
        return True
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return getattr(member, "status", "") in ("administrator", "creator")
    except Exception:
        return False


async def handle_welcome_callback(callback: CallbackQuery, container: Container) -> None:
    """Handle wlc:* callback query actions."""
    if callback.from_user is None or callback.data is None or callback.bot is None:
        return
    parts = callback.data.split(":")
    if len(parts) < 3:
        await callback.answer("درخواست نامعتبر", show_alert=True)
        return
    action = parts[1]
    try:
        chat_id = int(parts[2])
    except ValueError:
        await callback.answer("شناسه چت نامعتبر", show_alert=True)
        return

    allowed = await _user_can_manage_chat(
        callback.bot, chat_id, callback.from_user.id, container
    )
    if not allowed:
        await callback.answer(
            "⛔ فقط مدیران این گروه اجازه تغییر تنظیمات را دارند.", show_alert=True
        )
        return

    config = await get_welcome_config(container, chat_id)
    chat_title = "گروه"
    try:
        chat = await callback.bot.get_chat(chat_id)
        if chat.title:
            chat_title = chat.title
    except Exception:
        pass

    if action == "toggle":
        new_val = not config["enabled"]
        await set_welcome_config(container, chat_id, {"enabled": new_val})
        config["enabled"] = new_val
        await callback.answer(
            f"پیام خوش‌آمدگویی {'فعال' if new_val else 'غیرفعال'} شد."
        )
    elif action == "timer" and len(parts) >= 4:
        try:
            new_timer = int(parts[3])
        except ValueError:
            new_timer = 60
        await set_welcome_config(container, chat_id, {"timer": new_timer})
        config["timer"] = new_timer
        t_str = f"{new_timer} ثانیه" if new_timer > 0 else "هرگز (بدون حذف)"
        await callback.answer(f"تایمر حذف خودکار روی {t_str} تنظیم شد.")
    elif action == "reset":
        await set_welcome_config(container, chat_id, {"text": None})
        config["text"] = None
        await callback.answer("متن پیام خوش‌آمدگویی به حالت پیش‌فرض بازگشت.")
    elif action == "test":
        bot_name = container.bot_cfg.identity.display_name_fa
        test_text = format_welcome_message(
            config.get("text"), [callback.from_user], chat_title, bot_name
        )
        try:
            sent = await callback.bot.send_message(
                chat_id=chat_id, text=test_text, parse_mode="HTML"
            )
            if config["timer"] > 0:
                schedule_message_deletion(
                    callback.bot,
                    chat_id,
                    sent.message_id,
                    config["timer"],
                    container,
                )
            await callback.answer(
                "✅ پیام خوش‌آمدگویی آزمایشی در گروه ارسال شد.", show_alert=True
            )
        except Exception as exc:
            await callback.answer(f"خطا در ارسال پیام تستی: {exc}", show_alert=True)
        return

    text, markup = build_welcome_card(chat_id, chat_title, config)
    try:
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except Exception:
        pass


async def handle_farewell_callback(callback: CallbackQuery, container: Container) -> None:
    """Handle frw:* callback query actions."""
    if callback.from_user is None or callback.data is None or callback.bot is None:
        return
    parts = callback.data.split(":")
    if len(parts) < 3:
        await callback.answer("درخواست نامعتبر", show_alert=True)
        return
    action = parts[1]
    try:
        chat_id = int(parts[2])
    except ValueError:
        await callback.answer("شناسه چت نامعتبر", show_alert=True)
        return

    allowed = await _user_can_manage_chat(
        callback.bot, chat_id, callback.from_user.id, container
    )
    if not allowed:
        await callback.answer(
            "⛔ فقط مدیران این گروه اجازه تغییر تنظیمات را دارند.", show_alert=True
        )
        return

    config = await get_farewell_config(container, chat_id)
    chat_title = "گروه"
    try:
        chat = await callback.bot.get_chat(chat_id)
        if chat.title:
            chat_title = chat.title
    except Exception:
        pass

    if action == "toggle":
        new_val = not config["enabled"]
        await set_farewell_config(container, chat_id, {"enabled": new_val})
        config["enabled"] = new_val
        await callback.answer(
            f"پیام خداحافظی {'فعال' if new_val else 'غیرفعال'} شد."
        )
    elif action == "timer" and len(parts) >= 4:
        try:
            new_timer = int(parts[3])
        except ValueError:
            new_timer = 30
        await set_farewell_config(container, chat_id, {"timer": new_timer})
        config["timer"] = new_timer
        t_str = f"{new_timer} ثانیه" if new_timer > 0 else "هرگز (بدون حذف)"
        await callback.answer(f"تایمر حذف خودکار روی {t_str} تنظیم شد.")
    elif action == "reset":
        await set_farewell_config(container, chat_id, {"text": None})
        config["text"] = None
        await callback.answer("متن پیام خداحافظی به حالت پیش‌فرض بازگشت.")
    elif action == "test":
        bot_name = container.bot_cfg.identity.display_name_fa
        test_text = format_farewell_message(
            config.get("text"), callback.from_user, chat_title, bot_name
        )
        try:
            sent = await callback.bot.send_message(
                chat_id=chat_id, text=test_text, parse_mode="HTML"
            )
            if config["timer"] > 0:
                schedule_message_deletion(
                    callback.bot,
                    chat_id,
                    sent.message_id,
                    config["timer"],
                    container,
                )
            await callback.answer(
                "✅ پیام خداحافظی آزمایشی در گروه ارسال شد.", show_alert=True
            )
        except Exception as exc:
            await callback.answer(f"خطا در ارسال پیام تستی: {exc}", show_alert=True)
        return

    text, markup = build_farewell_card(chat_id, chat_title, config)
    try:
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except Exception:
        pass
