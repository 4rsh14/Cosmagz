"""Super-admin command handlers — thin wrappers over AdminService.

Authorization is enforced inside AdminService (defense in depth); these
handlers additionally avoid leaking anything when the caller is not admin.
"""

from __future__ import annotations

import html
from typing import Any

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.database.models import UserStatus
from app.exceptions import (
    CosmagzError,
    ForbiddenError,
    PlanNotFoundError,
    UserNotFoundError,
)
from app.services.container import Container
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

logger = get_logger(__name__)
router = Router(name="admin")




def _parse_user_id(args: str | None, message: Message | None = None) -> int | None:
    if args:
        token = args.strip().split()[0]
        cleaned = token.lstrip("@")
        try:
            return int(cleaned)
        except ValueError:
            pass
    if message and message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user.id
    return None


async def _reply_error(message: Message, exc: Exception) -> None:

    if isinstance(exc, ForbiddenError):
        await message.answer("⛔ این دستور فقط برای مدیر ارشد است.")
    elif isinstance(exc, UserNotFoundError):
        await message.answer(
            "کاربر پیدا نشد. مطمئن شو از «آیدی عددی» استفاده می‌کنی (نه یوزرنیم) "
            "و کاربر حداقل یک‌بار با ربات تعامل کرده است."
        )
    elif isinstance(exc, PlanNotFoundError):
        await message.answer(
            "چنین پلانی وجود ندارد. پلن‌های معتبر: FREE, PRO, PLUS, ULTRA"
        )
    else:
        await message.answer("عملیات ناموفق بود. جزئیات در لاگ ثبت شد.")


def _fmt_dt(value) -> str:
    from datetime import datetime

    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M UTC")
    return "-"


@router.message(Command("user"))
async def cmd_user(message: Message, command: CommandObject, container: Container) -> None:
    target = _parse_user_id(command.args, message)
    if target is None:
        await message.answer("استفاده: /user [آیدی عددی] یا ریپلای روی پیام کاربر", parse_mode=None)
        return
    try:
        info = await container.admin.get_user_info(message.from_user.id, target)
    except CosmagzError as exc:
        await _reply_error(message, exc)
        return
    username = f"@{info['username']}" if info["username"] else "-"
    await message.answer(
        "👤 اطلاعات کاربر\n"
        f"آیدی: {info['telegram_user_id']}\n"
        f"یوزرنیم: {username}\n"
        f"اشتراک: {info['subscription_tier']}\n"
        f"وضعیت: {info['status']}\n"
        f"عضویت: {_fmt_dt(info['created_at'])}\n"
        f"آخرین فعالیت: {_fmt_dt(info['last_seen_at'])}\n"
        f"امروز: {info['daily_requests']} درخواست | این ماه: {info['monthly_requests']} درخواست\n"
        f"توکن این ماه: {info['monthly_tokens']:,}\n"
        f"حافظه‌ها: {info['memory_count'] if info['memory_count'] is not None else '-'}"
    )


@router.message(Command("setplan"))
async def cmd_setplan(message: Message, command: CommandObject, container: Container) -> None:
    args = (command.args or "").split()
    target = None
    tier = None
    duration_code = None

    if len(args) >= 2 and args[0].isdigit():
        target = _parse_user_id(args[0])
        tier = args[1]
        duration_code = args[2] if len(args) > 2 else None
    elif len(args) >= 1 and message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user.id
        tier = args[0]
        duration_code = args[1] if len(args) > 1 else None
    elif len(args) >= 2:
        target = _parse_user_id(args[0], message)
        tier = args[1]
        duration_code = args[2] if len(args) > 2 else None

    if target is None or tier is None:
        await message.answer(
            "استفاده:\n"
            "/setplan [آیدی] [FREE|PRO|PLUS|ULTRA] [مدت]\n"
            "یا ریپلای روی کاربر: /setplan [FREE|PRO|PLUS|ULTRA] [مدت]\n"
            "مدت‌ها: 0=۱هفته، 1=۱ماه، 3=۳ماه، 6=۶ماه — بدون مدت = دائمی\n"
            "حذف اشتراک: /setplan [آیدی] 00",
            parse_mode=None,
        )
        return
    try:
        change = await container.admin.set_plan(
            message.from_user.id, target, tier, duration_code
        )
    except CosmagzError as exc:
        await _reply_error(message, exc)
        return
    expiry_text = (
        f"\n⏳ اعتبار تا: {change.expires_at.date().isoformat()}"
        if change.expires_at is not None
        else ""
    )
    if change.previous == change.new and change.expires_at is not None:
        await message.answer(
            f"اشتراک کاربر {target} روی {change.new} تمدید شد.{expiry_text}"
        )
    elif change.previous == change.new:
        await message.answer(f"اشتراک کاربر از قبل {change.new} بود.")
    else:
        await message.answer(
            f"✅ اشتراک کاربر {target} از {change.previous} به {change.new} تغییر کرد.{expiry_text}"
        )


@router.message(Command("resetquota"))
async def cmd_resetquota(message: Message, command: CommandObject, container: Container) -> None:
    target = _parse_user_id(command.args, message)
    if target is None:
        await message.answer("استفاده: /resetquota [آیدی عددی] یا ریپلای روی پیام کاربر", parse_mode=None)
        return
    try:
        changed = await container.admin.reset_quota(message.from_user.id, target)
    except CosmagzError as exc:
        await _reply_error(message, exc)
        return
    await message.answer(
        "✅ سهمیه‌ی امروز و این ماه صفر شد." if changed else "مصرفی برای بازنشانی وجود نداشت."
    )


_STATUS_LABELS = {
    "ban": ("مسدود", UserStatus.BANNED.value),
    "unban": ("فعال", UserStatus.ACTIVE.value),
    "disable": ("غیرفعال", UserStatus.DISABLED.value),
    "enable": ("فعال", UserStatus.ACTIVE.value),
}


async def _status_command(
    message: Message, action: str, container: Container, args: str | None
) -> None:
    target = _parse_user_id(args, message)
    if target is None:
        await message.answer(f"استفاده: /{action} [آیدی عددی] یا ریپلای روی پیام کاربر", parse_mode=None)
        return
    service_method = {
        "ban": container.admin.ban,
        "unban": container.admin.unban,
        "disable": container.admin.disable,
        "enable": container.admin.enable,
    }[action]
    try:
        previous_status = await service_method(message.from_user.id, target)
    except CosmagzError as exc:
        await _reply_error(message, exc)
        return
    label, new_value = _STATUS_LABELS[action]
    if previous_status == new_value:
        await message.answer(f"وضعیت کاربر از قبل «{label}» بود.")
    else:
        await message.answer(f"✅ وضعیت کاربر {target} به «{label}» تغییر کرد.")


@router.message(Command("ban"))
async def cmd_ban(message: Message, command: CommandObject, container: Container) -> None:
    await _status_command(message, "ban", container, command.args)


@router.message(Command("unban"))
async def cmd_unban(message: Message, command: CommandObject, container: Container) -> None:
    await _status_command(message, "unban", container, command.args)


@router.message(Command("disable"))
async def cmd_disable(message: Message, command: CommandObject, container: Container) -> None:
    await _status_command(message, "disable", container, command.args)


@router.message(Command("enable"))
async def cmd_enable(message: Message, command: CommandObject, container: Container) -> None:
    await _status_command(message, "enable", container, command.args)


@router.message(Command("resetmemory"))
async def cmd_resetmemory(message: Message, command: CommandObject, container: Container) -> None:
    target = _parse_user_id(command.args, message)
    if target is None:
        await message.answer("استفاده: /resetmemory [آیدی عددی] یا ریپلای روی پیام کاربر", parse_mode=None)
        return
    try:
        deleted = await container.admin.reset_memory(message.from_user.id, target)
    except CosmagzError as exc:
        await _reply_error(message, exc)
        return
    await message.answer(f"✅ {deleted} حافظه برای کاربر {target} حذف شد.")


@router.message(Command("audit"))
async def cmd_audit(message: Message, command: CommandObject, container: Container) -> None:
    limit_token = (command.args or "").split()[0] if command.args else ""
    try:
        limit = max(1, min(int(limit_token or "10"), 50))
    except ValueError:
        limit = 10
    try:
        entries = await container.admin.audit_recent(message.from_user.id, limit=limit)
    except CosmagzError as exc:
        await _reply_error(message, exc)
        return
    if not entries:
        await message.answer("تاکنون عملیات مدیریتی ثبت نشده است.")
        return
    lines = []
    for entry in entries[:limit]:
        ts = entry.created_at.strftime("%m-%d %H:%M") if entry.created_at else "-"
        row = f"{ts} | {entry.action} | ادمین {entry.admin_telegram_id}"
        if entry.target_user_id:
            row += f" → کاربر {entry.target_user_id}"
        if entry.previous_value or entry.new_value:
            row += f" | {entry.previous_value or '-'} ← {entry.new_value or '-'}"
        lines.append(row)
    await message.answer("🧾 آخرین عملیات مدیریتی:\n" + "\n".join(lines))


# --- group memory management -------------------------------------------------


async def _caller_can_manage_group(message: Message, container: Container) -> bool:
    """Super admins anywhere + administrators of the current group."""
    if message.from_user is not None and container.admin.is_super_admin(message.from_user.id):
        return True
    if message.chat.type == "private" or message.from_user is None:
        return False
    member = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
    return getattr(member, "status", "") in ("administrator", "creator")



@router.message(Command("groupnote"))
async def cmd_groupnote(message: Message, command: CommandObject, container: Container) -> None:
    note = (command.args or "").strip()
    if not note:
        await message.answer(
            "استفاده: /groupnote [متنی که باید درباره‌ی این گروه به خاطر بسپارم]",
            parse_mode=None,
        )
        return
    try:
        allowed = await _caller_can_manage_group(message, container)
    except Exception:  # noqa: BLE001 — Telegram API failure shouldn't crash
        logger.exception("get_chat_member failed")
        allowed = False
    if not allowed:
        await message.answer("فقط مدیران گروه می‌توانند نکته ثبت کنند.")
        return
    await container.memory.remember_group_fact(message.chat.id, note[:500], source="admin")
    await message.answer("✅ نکته برای این گروه ذخیره شد.")


@router.message(Command("groupnotes"))
async def cmd_groupnotes(message: Message, container: Container) -> None:
    memories = await container.memory.list_group_memories(message.chat.id)
    if not memories:
        await message.answer("برای این گروه هنوز نکته‌ای ثبت نشده است.")
        return
    body = "\n".join(f"{m.id}. {m.content[:120]}" for m in memories[:15])
    await message.answer(f"📌 نکته‌های این گروه:\n{body}")


@router.message(Command("groupclear"))
async def cmd_groupclear(message: Message, container: Container) -> None:
    try:
        allowed = await _caller_can_manage_group(message, container)
    except Exception:  # noqa: BLE001
        allowed = False
    if not allowed:
        await message.answer("فقط مدیران گروه می‌توانند نکته‌ها را پاک کنند.")
        return
    deleted = await container.memory.clear_group_memories(message.chat.id)
    await message.answer(f"✅ {deleted} نکته‌ی گروه حذف شد.")


@router.message(Command("info"))
async def cmd_info(message: Message, container: Container) -> None:
    is_admin = message.from_user is not None and container.admin.is_super_admin(message.from_user.id)
    is_group_admin = False
    if not is_admin and message.chat.type != "private":
        try:
            is_group_admin = await _caller_can_manage_group(message, container)
        except Exception:  # noqa: BLE001
            pass
    if not is_admin and not is_group_admin:
        await message.answer("⛔ این دستور فقط برای مدیران است.")
        return

    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None:
        target_tg_id = replied.from_user.id
        try:
            info = await container.admin.get_user_info(
                message.from_user.id if is_admin else 0,
                target_tg_id,
            )
        except ForbiddenError:
            if is_group_admin:
                user = await container.users.get_by_telegram_id(target_tg_id)
                if user is None:
                    await message.answer("کاربر در پایگاه داده یافت نشد.")
                    return
                info = {
                    "telegram_user_id": user.telegram_user_id,
                    "username": user.username,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "subscription_tier": user.subscription_tier,
                    "status": user.status,
                    "created_at": user.created_at,
                    "last_seen_at": user.last_seen_at,
                    "daily_requests": 0,
                    "monthly_requests": 0,
                    "monthly_tokens": 0,
                    "memory_count": None,
                }
            else:
                await message.answer("⛔ دسترسی کافی ندارید.")
                return
        username = f"@{info['username']}" if info["username"] else "-"
        display = format_display_name(info.get("first_name"), info.get("last_name"), fallback="-")
        user_obj = await container.users.get_by_telegram_id(target_tg_id)

        expiry_line = ""
        if user_obj is not None and user_obj.subscription_expires_at is not None:
            from datetime import datetime, timezone
            exp = user_obj.subscription_expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            days_left = (exp - datetime.now(timezone.utc)).days
            expiry_line = f"\n⏳ اعتبار: {max(days_left, 0)} روز دیگر" if days_left >= 0 else "\n⚠️ منقضی شده"
        await message.answer(
            f"👤 اطلاعات کاربر\n"
            f"آیدی: {info['telegram_user_id']}\n"
            f"نام: {display}\n"
            f"یوزرنیم: {username}\n"
            f"اشتراک: {info['subscription_tier']}{expiry_line}\n"
            f"وضعیت: {info['status']}\n"
            f"عضویت: {_fmt_dt(info['created_at'])}\n"
            f"آخرین فعالیت: {_fmt_dt(info['last_seen_at'])}\n"
            f"چت فعلی: {message.chat.id}"
        )
    else:
        chat_id = message.chat.id
        group = await container.groups.get_by_chat_id(chat_id)
        if group is None:
            await message.answer("گروه در پایگاه داده یافت نشد.")
            return
        memories = await container.memory.list_group_memories(chat_id)
        mem_count = len(memories)
        ctx_limit = container.groups.effective_context_limit(
            group, container.bot_cfg.context.default_limit
        )
        await message.answer(
            f"📋 اطلاعات گروه\n"
            f"آیدی چت: {group.telegram_chat_id}\n"
            f"نام: {group.title or '-'}\n"
            f"نوع: {group.type}\n"
            f"ربات فعال: {'بله' if group.bot_enabled else 'خیر'}\n"
            f"محدودیت کانتکست: {ctx_limit}\n"
            f"نکته‌های ذخیره: {mem_count}\n"
            f"ثبت: {_fmt_dt(group.created_at)}\n"
            f"بروزرسانی: {_fmt_dt(group.updated_at)}"
        )


@router.message(Command("error"))
async def on_admin_error_lookup(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        return

    error_id = (command.args or "").strip()
    if not error_id:
        await message.answer("فرمت دستور: /error [کد خطا]\nمثال: /error ERR-12345678", parse_mode=None)
        return

    tracker = getattr(container, "error_tracker", None)
    if tracker is None:
        await message.answer("سیستم ردیابی خطا در کانتینر فعال نیست.")
        return

    data = tracker.get_error(error_id)
    if not data:
        await message.answer(f"خطایی با شناسه `{error_id}` پیدا نشد.")
        return

    tb = data.get("traceback") or "No traceback available"
    if len(tb) > 2500:
        tb = tb[-2500:]

    user_label = f"{data.get('display_name') or 'نامشخص'} (@{data.get('username') or 'ندارد'}) `[{data.get('user_id') or '؟'}]`"
    chat_label = f"{data.get('chat_title') or 'خصوصی'} `[{data.get('chat_id') or '؟'}]`"
    user_text = data.get("user_text") or "-"
    if len(user_text) > 200:
        user_text = user_text[:200] + "..."

    resp = (
        f"🔍 **گزارش خطای {data['error_id']}**\n"
        f"⏱ زمان: {data.get('timestamp')}\n"
        f"❌ نوع: `{data.get('exception_type')}`\n"
        f"⚠️ پیام: {data.get('exception_message')}\n"
        f"📍 مبدأ: `{data.get('origin')}`\n"
        f"👤 کاربر: {user_label}\n"
        f"💬 چت: {chat_label}\n"
        f"📝 پیام کاربر: «{user_text}»\n\n"
        f"📄 **استک تریس:**\n```\n{tb}\n```"
    )
    await message.answer(resp, parse_mode="Markdown")


@router.message(Command("errors"))
async def on_admin_recent_errors(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        return

    limit = 5
    if command.args:
        try:
            limit = max(1, min(20, int(command.args.strip())))
        except ValueError:
            pass

    tracker = getattr(container, "error_tracker", None)
    if tracker is None:
        await message.answer("سیستم ردیابی خطا در کانتینر فعال نیست.")
        return

    recent = tracker.list_recent_errors(limit=limit)
    if not recent:
        await message.answer("هیچ خطای ثبت‌شده‌ای در سیستم یافت نشد.")
        return

    lines = [f"📋 **آخرین {len(recent)} خطای ثبت‌شده:**\n"]
    for err in recent:
        ts = str(err.get("timestamp", ""))[:19].replace("T", " ")
        user_str = f"{err.get('display_name') or 'کاربر'} [{err.get('user_id') or '؟'}]"
        lines.append(
            f"• `{err.get('error_id')}` | {ts}\n"
            f"  خطا: `{err.get('exception_type')}`: {str(err.get('exception_message', ''))[:80]}\n"
            f"  کاربر: {user_str}\n"
        )
    lines.append("\nبرای مشاهده جزئیات کامل هر خطا: /error [کد خطا]")
    await message.answer("\n".join(lines), parse_mode="Markdown")


def _update_config_file_group_approval(config_path: Any, enabled: bool) -> None:
    try:
        from pathlib import Path
        import re
        path = Path(config_path)
        if not path.exists():
            return
        content = path.read_text(encoding="utf-8")
        val_str = "true" if enabled else "false"
        new_content = re.sub(
            r"(require_admin_approval:\s*)(true|false)",
            rf"\g<1>{val_str}",
            content,
            flags=re.IGNORECASE,
        )
        path.write_text(new_content, encoding="utf-8")
    except Exception as exc:
        logger.warning("failed to persist group approval config: %s", exc)


@router.message(Command("groupapproval", "approval", "setapproval"))
async def cmd_group_approval(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        await message.answer("این دستور فقط برای مدیر ارشد در دسترس است.")
        return

    arg = (command.args or "").strip().lower()
    current_status = container.groups.require_approval

    if not arg:
        status_text = "🔒 روشن (تایید دستی توسط ادمین الزامی است)" if current_status else "🔓 خاموش (ورود آزاد و فعال‌سازی خودکار در تمام گروه‌ها)"
        await message.answer(
            f"⚙️ <b>وضعیت سیستم تایید گروه‌های جدید:</b>\n"
            f"هم‌اکنون: {status_text}\n\n"
            f"<b>راهنمای تغییر:</b>\n"
            f"• <code>/groupapproval on</code> (یا <code>روشن</code>) — فعال‌سازی تایید دستی\n"
            f"• <code>/groupapproval off</code> (یا <code>خاموش</code>) — خاموش کردن (ورود آزاد و بدون نیاز به تایید)\n"
            f"• <code>/groupenable all</code> — فعال‌سازی یکباره تمام گروه‌هایی که تا الان غیرفعال مانده‌اند",
            parse_mode="HTML",
        )
        return

    if arg in ("on", "enable", "1", "true", "روشن", "فعال"):
        container.groups.set_require_approval(True)
        container.bot_cfg.groups.require_admin_approval = True
        _update_config_file_group_approval(container.settings.bot_config_file, True)
        await message.answer(
            "🔒 <b>تایید دستی گروه‌های جدید فعال شد.</b>\n"
            "از این پس هرگاه ربات به گروه جدیدی اضافه شود، تا زمان تایید شما در پیوی در حالت غیرفعال باقی می‌ماند.",
            parse_mode="HTML",
        )
    elif arg in ("off", "disable", "0", "false", "خاموش", "غیرفعال"):
        container.groups.set_require_approval(False)
        container.bot_cfg.groups.require_admin_approval = False
        _update_config_file_group_approval(container.settings.bot_config_file, False)
        await message.answer(
            "🔓 <b>تایید دستی گروه‌های جدید خاموش شد.</b>\n"
            "از این پس ربات در تمامی گروه‌های جدید به صورت خودکار فعال شده و بدون نیاز به تایید شما فوراً پاسخ می‌دهد.",
            parse_mode="HTML",
        )
    else:
        await message.answer(
            "گزینه نامعتبر است. از <code>/groupapproval on</code> یا <code>/groupapproval off</code> استفاده کنید.",
            parse_mode="HTML",
        )


@router.message(Command("groupenable"))
async def cmd_groupenable(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        await message.answer("این دستور فقط برای مدیر ارشد در دسترس است.")
        return
    arg = (command.args or "").strip()
    if arg.lower() in ("all", "همه"):
        count = await container.groups.enable_all()
        await message.answer(f"✅ تمام گروه‌های غیرفعال ({count} گروه) با موفقیت فعال شدند.")
        return
    target_id = int(arg) if (arg.startswith("-") and arg[1:].isdigit()) or arg.isdigit() else (message.chat.id if message.chat.type != "private" else None)
    if target_id is None:
        await message.answer("استفاده: /groupenable [شناسه عددی گروه یا all]")
        return
    await container.groups.set_enabled(target_id, True)
    await message.answer(f"✅ ربات در چت {target_id} فعال شد.")


@router.message(Command("groupdisable"))
async def cmd_groupdisable(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        await message.answer("این دستور فقط برای مدیر ارشد در دسترس است.")
        return
    arg = (command.args or "").strip()
    target_id = int(arg) if (arg.startswith("-") and arg[1:].isdigit()) or arg.isdigit() else (message.chat.id if message.chat.type != "private" else None)
    if target_id is None:
        await message.answer("استفاده: /groupdisable [شناسه عددی گروه]")
        return
    await container.groups.set_enabled(target_id, False)
    await message.answer(f"⛔️ ربات در چت {target_id} غیرفعال شد.")


@router.message(Command("groupleave"))
async def cmd_groupleave(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        await message.answer("این دستور فقط برای مدیر ارشد در دسترس است.")
        return
    arg = (command.args or "").strip()
    target_id = int(arg) if (arg.startswith("-") and arg[1:].isdigit()) or arg.isdigit() else (message.chat.id if message.chat.type != "private" else None)
    if target_id is None:
        await message.answer("استفاده: /groupleave [شناسه عددی گروه]")
        return
    await container.groups.set_enabled(target_id, False)
    try:
        await message.bot.leave_chat(target_id)
        await message.answer(f"✅ از چت {target_id} خارج شدم.")
    except Exception as exc:
        await message.answer(f"⚠️ چت غیرفعال شد اما خروج تلگرام ناموفق بود: {exc}")


# -------------------------------------------------------------------------
# Welcome & Farewell management
# -------------------------------------------------------------------------

@router.message(Command("welcome"))
async def cmd_welcome(message: Message, command: CommandObject, container: Container) -> None:
    from app.services.welcome import (
        build_welcome_card,
        format_welcome_message,
        get_welcome_config,
        schedule_message_deletion,
        set_welcome_config,
    )

    if message.from_user is None:
        return

    args = (command.args or "").strip()
    target_chat_id = message.chat.id
    if message.chat.type == "private":
        parts = args.split(maxsplit=1)
        if parts and ((parts[0].startswith("-") and parts[0][1:].isdigit()) or parts[0].isdigit()):
            target_chat_id = int(parts[0])
            args = parts[1] if len(parts) > 1 else ""
        else:
            await message.answer(
                "💡 برای مدیریت پیام خوش‌آمدگویی، این دستور را در گروه ارسال کنید یا شناسه گروه را وارد نمایید:\n"
                "<code>/welcome [شناسه گروه]</code>",
                parse_mode="HTML",
            )
            return

    is_super = container.admin.is_super_admin(message.from_user.id)
    if not is_super:
        try:
            member = await message.bot.get_chat_member(target_chat_id, message.from_user.id)
            if getattr(member, "status", "") not in ("administrator", "creator"):
                await message.answer("⛔ فقط مدیران این گروه می‌توانند تنظیمات خوش‌آمدگویی را تغییر دهند.")
                return
        except Exception:
            await message.answer("⛔ خطا در بررسی دسترسی مدیر گروه.")
            return

    chat_title = message.chat.title or "گروه"
    if target_chat_id != message.chat.id:
        try:
            target_chat = await message.bot.get_chat(target_chat_id)
            chat_title = target_chat.title or "گروه"
        except Exception:
            pass

    if args in ("on", "enable", "روشن", "فعال"):
        await set_welcome_config(container, target_chat_id, {"enabled": True})
        await message.answer(f"✅ پیام خوش‌آمدگویی برای گروه «{chat_title}» فعال شد.")
        return

    if args in ("off", "disable", "خاموش", "غیرفعال"):
        await set_welcome_config(container, target_chat_id, {"enabled": False})
        await message.answer(f"⛔ پیام خوش‌آمدگویی برای گروه «{chat_title}» غیرفعال شد.")
        return

    if args.startswith("timer ") or args.startswith("مهلت ") or args.startswith("زمان "):
        raw_val = args.split(maxsplit=1)[1].strip()
        if raw_val.isdigit():
            sec = int(raw_val)
            await set_welcome_config(container, target_chat_id, {"timer": sec})
            t_str = f"{sec} ثانیه" if sec > 0 else "خاموش (حذف نمی‌شود)"
            await message.answer(f"⏱️ مهلت حذف خودکار پیام خوش‌آمدگویی روی {t_str} تنظیم شد.")
            return

    if args.startswith("set ") or args.startswith("متن "):
        new_text = args.split(maxsplit=1)[1].strip()
        if not new_text:
            await message.answer("لطفاً متن جدید را وارد کنید.")
            return
        await set_welcome_config(container, target_chat_id, {"text": new_text})
        await message.answer(
            f"📝 متن خوش‌آمدگویی با موفقیت ذخیره شد:\n\n<code>{new_text}</code>\n\nبرای آزمایش: <code>/welcome test</code>",
            parse_mode="HTML",
        )
        return

    if args in ("reset", "ریست"):
        await set_welcome_config(container, target_chat_id, {"text": None})
        await message.answer("🔄 متن خوش‌آمدگویی به حالت پیش‌فرض بازنشانی شد.")
        return

    if args in ("test", "تست"):
        config = await get_welcome_config(container, target_chat_id)
        test_text = format_welcome_message(
            config.get("text"), [message.from_user], chat_title, container.bot_cfg.identity.display_name_fa
        )
        sent = await message.answer(test_text, parse_mode="HTML")
        if config["timer"] > 0:
            schedule_message_deletion(message.bot, target_chat_id, sent.message_id, config["timer"], container)
        return

    config = await get_welcome_config(container, target_chat_id)
    text, markup = build_welcome_card(target_chat_id, chat_title, config)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.message(Command("farewell"))
async def cmd_farewell(message: Message, command: CommandObject, container: Container) -> None:
    from app.services.welcome import (
        build_farewell_card,
        format_farewell_message,
        get_farewell_config,
        schedule_message_deletion,
        set_farewell_config,
    )

    if message.from_user is None:
        return

    args = (command.args or "").strip()
    target_chat_id = message.chat.id
    if message.chat.type == "private":
        parts = args.split(maxsplit=1)
        if parts and ((parts[0].startswith("-") and parts[0][1:].isdigit()) or parts[0].isdigit()):
            target_chat_id = int(parts[0])
            args = parts[1] if len(parts) > 1 else ""
        else:
            await message.answer(
                "💡 برای مدیریت پیام خداحافظی، این دستور را در گروه ارسال کنید یا شناسه گروه را وارد نمایید:\n"
                "<code>/farewell [شناسه گروه]</code>",
                parse_mode="HTML",
            )
            return

    is_super = container.admin.is_super_admin(message.from_user.id)
    if not is_super:
        try:
            member = await message.bot.get_chat_member(target_chat_id, message.from_user.id)
            if getattr(member, "status", "") not in ("administrator", "creator"):
                await message.answer("⛔ فقط مدیران این گروه می‌توانند تنظیمات را تغییر دهند.")
                return
        except Exception:
            await message.answer("⛔ خطا در بررسی دسترسی مدیر گروه.")
            return

    chat_title = message.chat.title or "گروه"
    if target_chat_id != message.chat.id:
        try:
            target_chat = await message.bot.get_chat(target_chat_id)
            chat_title = target_chat.title or "گروه"
        except Exception:
            pass

    if args in ("on", "enable", "روشن", "فعال"):
        await set_farewell_config(container, target_chat_id, {"enabled": True})
        await message.answer(f"✅ پیام خداحافظی برای گروه «{chat_title}» فعال شد.")
        return

    if args in ("off", "disable", "خاموش", "غیرفعال"):
        await set_farewell_config(container, target_chat_id, {"enabled": False})
        await message.answer(f"⛔ پیام خداحافظی برای گروه «{chat_title}» غیرفعال شد.")
        return

    if args.startswith("timer ") or args.startswith("مهلت ") or args.startswith("زمان "):
        raw_val = args.split(maxsplit=1)[1].strip()
        if raw_val.isdigit():
            sec = int(raw_val)
            await set_farewell_config(container, target_chat_id, {"timer": sec})
            t_str = f"{sec} ثانیه" if sec > 0 else "خاموش (حذف نمی‌شود)"
            await message.answer(f"⏱️ مهلت حذف خودکار پیام خداحافظی روی {t_str} تنظیم شد.")
            return

    if args.startswith("set ") or args.startswith("متن "):
        new_text = args.split(maxsplit=1)[1].strip()
        if not new_text:
            await message.answer("لطفاً متن جدید را وارد کنید.")
            return
        await set_farewell_config(container, target_chat_id, {"text": new_text})
        await message.answer(
            f"📝 متن خداحافظی ذخیره شد:\n\n<code>{new_text}</code>\n\nبرای آزمایش: <code>/farewell test</code>",
            parse_mode="HTML",
        )
        return

    if args in ("reset", "ریست"):
        await set_farewell_config(container, target_chat_id, {"text": None})
        await message.answer("🔄 متن خداحافظی به حالت پیش‌فرض بازنشانی شد.")
        return

    if args in ("test", "تست"):
        config = await get_farewell_config(container, target_chat_id)
        test_text = format_farewell_message(
            config.get("text"), message.from_user, chat_title, container.bot_cfg.identity.display_name_fa
        )
        sent = await message.answer(test_text, parse_mode="HTML")
        if config["timer"] > 0:
            schedule_message_deletion(message.bot, target_chat_id, sent.message_id, config["timer"], container)
        return

    config = await get_farewell_config(container, target_chat_id)
    text, markup = build_farewell_card(target_chat_id, chat_title, config)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


# -------------------------------------------------------------------------
# Channel Management commands
# -------------------------------------------------------------------------

def _parse_chat_target(raw: str) -> int | str | None:
    raw = raw.strip()
    if not raw:
        return None
    if raw.startswith("@"):
        return raw
    if (raw.startswith("-") and raw[1:].isdigit()) or raw.isdigit():
        return int(raw)
    return raw


@router.message(Command("channelinfo", "channel"))
async def cmd_channel_info(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        return
    arg = (command.args or "").strip()
    target = _parse_chat_target(arg) if arg else (message.chat.id if message.chat.type in ("channel", "supergroup") else None)
    if not target:
        await message.answer("استفاده: /channelinfo [@channel_id یا شناسه عددی]")
        return

    is_super = container.admin.is_super_admin(message.from_user.id)
    if not is_super:
        try:
            member = await message.bot.get_chat_member(target, message.from_user.id)
            if getattr(member, "status", "") not in ("creator", "administrator"):
                await message.answer("⛔ فقط مدیران این کانال/گروه مجاز به مشاهده اطلاعات هستند.")
                return
        except Exception:
            await message.answer("⛔ دسترسی کافی به این کانال ندارید یا ربات عضو آن نیست.")
            return

    try:
        chat = await message.bot.get_chat(target)
        count = await message.bot.get_chat_member_count(target)
        me = await message.bot.get_chat_member(target, message.bot.id)
    except Exception as exc:
        await message.answer(f"خطا در دریافت اطلاعات کانال: {exc}")
        return

    from app.services.group_activation import get_or_create_chat_link
    link = await get_or_create_chat_link(message.bot, chat.id, chat.username)

    status_name = "سازنده" if me.status == "creator" else ("مدیر" if me.status == "administrator" else "عضو عادی")
    can_post = getattr(me, "can_post_messages", False) or me.status == "creator"
    can_edit = getattr(me, "can_edit_messages", False) or me.status == "creator"
    can_delete = getattr(me, "can_delete_messages", False) or me.status == "creator"
    can_pin = getattr(me, "can_pin_messages", False) or me.status == "creator"

    lines = [
        f"📢 <b>اطلاعات کانال / چت:</b> {chat.title or 'بدون نام'}",
        "",
        f"• <b>شناسه عددی:</b> <code>{chat.id}</code>",
        f"• <b>نام کاربری:</b> @{chat.username}" if chat.username else "• <b>نام کاربری:</b> ندارد (خصوصی)",
        f"• <b>تعداد اعضا/مشترکین:</b> 👥 {count:,}",
        f"• <b>نوع:</b> {chat.type}",
        f"• <b>بیوگرافی/توضیحات:</b> {chat.description or 'ثبت نشده'}",
        f"• <b>لینک دعوت:</b> {link or 'ناموجود'}",
        "",
        "🤖 <b>وضعیت ربات در این کانال:</b>",
        f"• نقش: {status_name}",
        f"• ارسال پست: {'✅' if can_post else '❌'}",
        f"• ویرایش پست: {'✅' if can_edit else '❌'}",
        f"• حذف پست: {'✅' if can_delete else '❌'}",
        f"• سنجاق پیام: {'✅' if can_pin else '❌'}",
    ]
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("post", "channelpost"))
async def cmd_channel_post(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        return

    args = (command.args or "").strip()
    replied = message.reply_to_message

    target = None
    post_text = None

    if replied is not None:
        if not args:
            await message.answer("استفاده: ریپلای روی پیام با <code>/post @channel_id</code>", parse_mode="HTML")
            return
        target = _parse_chat_target(args.split()[0])
    else:
        parts = args.split(maxsplit=1)
        if len(parts) < 2:
            await message.answer(
                "استفاده:\n"
                "• <code>/post @channel_id [متن پست]</code>\n"
                "• یا ریپلای روی یک پیام/عکس با <code>/post @channel_id</code>",
                parse_mode="HTML",
            )
            return
        target = _parse_chat_target(parts[0])
        post_text = parts[1]

    if not target:
        await message.answer("شناسه کانال نامعتبر است.")
        return

    is_super = container.admin.is_super_admin(message.from_user.id)
    if not is_super:
        try:
            member = await message.bot.get_chat_member(target, message.from_user.id)
            if getattr(member, "status", "") not in ("creator", "administrator"):
                await message.answer("⛔ فقط مدیران کانال اجازه ارسال پست دارند.")
                return
        except Exception:
            await message.answer("⛔ دسترسی کافی به این کانال ندارید.")
            return

    try:
        if replied is not None:
            sent = await message.bot.copy_message(
                chat_id=target,
                from_chat_id=message.chat.id,
                message_id=replied.message_id,
            )
            msg_id = sent.message_id
        else:
            sent = await message.bot.send_message(
                chat_id=target,
                text=post_text,
                parse_mode="HTML",
            )
            msg_id = sent.message_id

        channel_str = f"@{target.lstrip('@')}" if isinstance(target, str) and target.startswith("@") else str(target)
        await message.answer(
            f"✅ <b>پست با موفقیت در کانال منتشر شد!</b>\n"
            f"• مقصد: {channel_str}\n"
            f"• شناسه پیام: <code>{msg_id}</code>",
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.answer(f"❌ خطا در ارسال پست به کانال: {exc}")


@router.message(Command("channellink"))
async def cmd_channel_link(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        return
    arg = (command.args or "").strip()
    target = _parse_chat_target(arg) if arg else (message.chat.id if message.chat.type in ("channel", "supergroup") else None)
    if not target:
        await message.answer("استفاده: /channellink [@channel_id یا شناسه عددی]")
        return

    is_super = container.admin.is_super_admin(message.from_user.id)
    if not is_super:
        try:
            member = await message.bot.get_chat_member(target, message.from_user.id)
            if getattr(member, "status", "") not in ("creator", "administrator"):
                await message.answer("⛔ دسترسی غیرمجاز.")
                return
        except Exception:
            await message.answer("⛔ دسترسی غیرمجاز یا ربات عضو کانال نیست.")
            return

    from app.services.group_activation import get_or_create_chat_link
    target_id = target if isinstance(target, int) else 0
    username = target.lstrip("@") if isinstance(target, str) else None
    link = await get_or_create_chat_link(message.bot, target_id, username=username)
    if link:
        await message.answer(f"🔗 <b>لینک کانال / چت:</b>\n{link}", parse_mode="HTML")
    else:
        await message.answer("⚠️ امکان دریافت یا ساخت لینک دعوت وجود ندارد (بررسی دسترسی‌های ربات).")


@router.message(Command("channelpin"))
async def cmd_channel_pin(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        return
    args = (command.args or "").strip()
    replied = message.reply_to_message

    target = None
    msg_id = None

    if replied is not None:
        target = _parse_chat_target(args) if args else message.chat.id
        msg_id = replied.message_id
    else:
        parts = args.split()
        if len(parts) >= 2 and parts[1].isdigit():
            target = _parse_chat_target(parts[0])
            msg_id = int(parts[1])
        else:
            await message.answer("استفاده: /channelpin [@channel_id] [شناسه پیام]")
            return

    is_super = container.admin.is_super_admin(message.from_user.id)
    if not is_super:
        try:
            member = await message.bot.get_chat_member(target, message.from_user.id)
            if getattr(member, "status", "") not in ("creator", "administrator"):
                await message.answer("⛔ دسترسی غیرمجاز.")
                return
        except Exception:
            await message.answer("⛔ دسترسی غیرمجاز.")
            return

    try:
        await message.bot.pin_chat_message(chat_id=target, message_id=msg_id)
        await message.answer("📌 پیام در کانال سنجاق شد.")
    except Exception as exc:
        await message.answer(f"❌ خطا در پین کردن پیام: {exc}")


@router.message(Command("stars", "starbalance"))
async def cmd_stars(message: Message, command: CommandObject, container: Container) -> None:
    """Display bot Star balance and recent star transactions."""
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        await message.answer("⛔ این دستور فقط برای مدیر ارشد است.")
        return

    bot = message.bot or (container.runtime_bot_getter() if hasattr(container, "runtime_bot_getter") else None)
    if bot is None:
        await message.answer("❌ نمونه ربات در دسترس نیست.")
        return

    try:
        balance = await bot.get_my_star_balance()
        tx_data = await bot.get_star_transactions(limit=5)
    except Exception as exc:
        logger.exception("Failed to fetch Telegram Stars info")
        await message.answer(f"❌ خطا در دریافت اطلاعات ستاره‌ها از تلگرام: {html.escape(str(exc))}", parse_mode="HTML")
        return

    stars = balance.amount
    nanostars = balance.nanostar_amount
    pending_str = f"\n• <b>نانوستاره / در انتظار:</b> {nanostars:,}" if nanostars else ""

    text_parts = [
        "⭐ <b>وضعیت و موجودی ستاره‌های ربات (Telegram Stars)</b>\n",
        f"• <b>موجودی کل:</b> <code>{stars:,}</code> ستاره{pending_str}\n",
    ]

    transactions = tx_data.transactions if tx_data else []
    if not transactions:
        text_parts.append("📋 <i>هیچ تراکنشی ثبت نشده است.</i>")
    else:
        text_parts.append("📊 <b>آخرین تراکنش‌ها (۵ مورد اخیر):</b>")
        for i, tx in enumerate(transactions, 1):
            direction = "📥 دریافتی" if tx.source is not None else ("📤 پرداختی / استرداد" if tx.receiver is not None else "🔄")
            partner = tx.source or tx.receiver
            partner_desc = "نامشخص"
            if partner:
                ptype = getattr(partner, "type", "")
                if ptype == "user" and hasattr(partner, "user"):
                    u = partner.user
                    name = u.full_name or u.username or str(u.id)
                    partner_desc = f"کاربر {html.escape(name)} (<code>{u.id}</code>)"
                elif ptype == "fragment":
                    partner_desc = "فرگمنت (Fragment)"
                elif ptype == "telegram_ads":
                    partner_desc = "تبلیغات تلگرام"
                elif ptype == "telegram_api":
                    partner_desc = "Telegram API"
                elif ptype == "chat":
                    partner_desc = "چت / کانال"
                elif ptype == "affiliate_program":
                    partner_desc = "همکاری در فروش"
                else:
                    partner_desc = html.escape(str(ptype or "سایر"))

            date_str = tx.date.strftime("%Y-%m-%d %H:%M UTC") if hasattr(tx.date, "strftime") else str(tx.date)
            payload = getattr(partner, "invoice_payload", None) if partner else None
            payload_str = f" | شناسه: <code>{html.escape(str(payload))}</code>" if payload else ""
            text_parts.append(
                f"{i}. {direction} <b>{tx.amount:,}</b> ستاره | {date_str}\n"
                f"   طرف: {partner_desc}{payload_str}"
            )

    await message.answer("\n".join(text_parts), parse_mode="HTML")


@router.message(Command("gifts"))
async def cmd_gifts(message: Message, command: CommandObject, container: Container) -> None:
    """Display catalog of available Telegram gifts."""
    if message.from_user is None or not container.admin.is_super_admin(message.from_user.id):
        await message.answer("⛔ این دستور فقط برای مدیر ارشد است.")
        return

    bot = message.bot or (container.runtime_bot_getter() if hasattr(container, "runtime_bot_getter") else None)
    if bot is None:
        await message.answer("❌ نمونه ربات در دسترس نیست.")
        return

    try:
        catalog = await bot.get_available_gifts()
    except Exception as exc:
        logger.exception("Failed to fetch available gifts")
        await message.answer(f"❌ خطا در دریافت کاتالوگ هدایا از تلگرام: {html.escape(str(exc))}", parse_mode="HTML")
        return

    gifts_list = catalog.gifts if catalog else []
    if not gifts_list:
        await message.answer("🎁 در حال حاضر هیچ هدیه‌ای در کاتالوگ تلگرام موجود نیست.")
        return

    lines = [
        f"🎁 <b>کاتالوگ هدایای تلگرام</b> (مجموع: {len(gifts_list)} نوع هدیه)\n"
    ]
    for i, g in enumerate(gifts_list[:25], 1):
        emoji = getattr(getattr(g, "sticker", None), "emoji", "") or "🎁"
        set_name = getattr(getattr(g, "sticker", None), "set_name", "")
        name_info = f" ({html.escape(set_name)})" if set_name else ""
        if g.remaining_count is not None and g.total_count is not None:
            supply = f"{g.remaining_count:,} از {g.total_count:,}"
        elif g.remaining_count is not None:
            supply = f"{g.remaining_count:,} باقی‌مانده"
        else:
            supply = "نامحدود"

        upgrade_str = f" | ارتقا: {g.upgrade_star_count:,} ⭐" if g.upgrade_star_count else ""
        lines.append(
            f"{i}. {emoji}{name_info} <b>شناسه:</b> <code>{html.escape(g.id)}</code>\n"
            f"   💰 <b>قیمت:</b> {g.star_count:,} ستاره | <b>موجودی:</b> {supply}{upgrade_str}"
        )

    if len(gifts_list) > 25:
        lines.append(f"\n<i>... و {len(gifts_list) - 25} هدیه دیگر</i>")

    await message.answer("\n".join(lines), parse_mode="HTML")
