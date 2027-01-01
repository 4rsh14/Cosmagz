"""Group moderation: /kick /mute /unmute /gban /gunban /pin + member greetings.

All actions require the CALLER to be a group administrator/creator and the
BOT to have restriction rights. Commands act on the REPLIED-TO user only
(no username resolution) to keep authorization unambiguous.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import ChatMemberUpdated, Message

from app.services.container import Container
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

logger = get_logger(__name__)
router = Router(name="moderation")


_PERMANENT_MUTE = timedelta(days=365)
_DURATION_RE = re.compile(r"^(\d+)\s*([mhd])?$", re.IGNORECASE)
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}
_ADMIN_STATUSES = {"administrator", "creator"}


def _is_reply(message: Message) -> Message | None:
    return message.reply_to_message if message.reply_to_message else None


async def _caller_is_group_admin(message: Message) -> bool:
    if message.from_user is None:
        return False
    try:
        member = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
    except Exception:
        return False
    return getattr(member, "status", "") in _ADMIN_STATUSES


async def _bot_can_restrict(message: Message) -> bool:
    try:
        me = await message.bot.get_chat_member(message.chat.id, message.bot.id)
    except Exception:
        return False
    if getattr(me, "status", "") == "creator":
        return True
    return bool(getattr(me, "can_restrict_members", False))


def _parse_duration(arg: str | None) -> timedelta:
    """'30' or '30m' -> 30 minutes; '2h'; '1d'; None/invalid -> permanent."""
    if not arg:
        return _PERMANENT_MUTE
    match = _DURATION_RE.match(arg.strip())
    if not match:
        return _PERMANENT_MUTE
    amount = int(match.group(1))
    unit = (match.group(2) or "m").lower()
    return timedelta(seconds=amount * _UNIT_SECONDS[unit])


def _target_name(message: Message) -> str:
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if target is None:
        return "کاربر"
    name = format_display_name(target.first_name, target.last_name)
    return f"@{target.username}" if target.username else (name or "کاربر")



@router.message(Command("personality"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_personality(message: Message, command: CommandObject, container: Container) -> None:
    if not await _caller_is_group_admin(message) and not (
        message.from_user and container.admin.is_super_admin(message.from_user.id)
    ):
        await message.answer("⛔ فقط مدیران گروه یا مدیر ارشد می‌توانند شخصیت ربات را در این گروه تغییر دهند.")
        return

    args = (command.args or "").strip()
    if not args:
        # Show current group personality
        p = await container.groups.get_group_personality(message.chat.id, global_default=container.bot_cfg.personality)
        await message.answer(
            f"🎭 تنظیمات شخصیت کسمگز در این گروه:\n"
            f"• لحن (tone): {p.tone}\n"
            f"• ایموجی (emoji_usage): {p.emoji_usage}\n"
            f"• شوخ‌طبعی (humor): {p.humor}\n"
            f"• رسمیت (formality): {p.formality}\n"
            f"• طول پاسخ (response_length): {p.response_length}\n"
            f"• دستورات اختصاصی: {p.custom_style_instructions or 'ندارد'}\n\n"
            "برای تغییر می‌توانید مستقیماً به کسمگز بگویید (مثلاً: «کسمگز از این به بعد خفن و نردی صحبت کن و بدون ایموجی جواب بده»)\n"
            "یا از دستور استفاده کنید:\n"
            "/personality tone=nerd emoji=none humor=high\n"
            "یا: /personality prompt=متن دستور اختصاصی"
        )
        return

    # Parse key=value or free text
    updates: dict = {}
    valid_tones = ["friendly", "neutral", "formal", "rude", "nerd", "funny", "sarcastic", "serious"]
    valid_emojis = ["default", "none", "low", "high", "abundant"]
    valid_humor = ["none", "low", "medium", "high"]

    parts = args.split()
    custom_prompt_parts = []
    for part in parts:
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.lower().strip()
            v = v.lower().strip()
            if k in ("tone", "لحن") and v in valid_tones:
                updates["tone"] = v
            elif k in ("emoji", "emoji_usage", "ایموجی") and v in valid_emojis:
                updates["emoji_usage"] = v
            elif k in ("humor", "شوخی") and v in valid_humor:
                updates["humor"] = v
            elif k in ("length", "طول") and v in ("concise", "balanced", "detailed"):
                updates["response_length"] = v
            elif k in ("prompt", "style", "دستور"):
                custom_prompt_parts.append(part.split("=", 1)[1])
        else:
            if part.lower() in valid_tones:
                updates["tone"] = part.lower()
            elif part.lower() in valid_emojis:
                updates["emoji_usage"] = part.lower()
            else:
                custom_prompt_parts.append(part)

    if custom_prompt_parts:
        updates["custom_style_instructions"] = " ".join(custom_prompt_parts)

    if not updates:
        await message.answer("فرمت نامعتبر است. نمونه: /personality tone=nerd emoji=none")
        return

    updated = await container.groups.set_group_personality(message.chat.id, updates)
    await message.answer(f"✅ شخصیت و لحن کسمگز برای این گروه به‌روزرسانی شد:\n{updated}")


@router.message(Command("kick"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_kick(message: Message) -> None:
    await _restrict_action(message, kick=True)


@router.message(Command("mute"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_mute(message: Message, command: CommandObject) -> None:
    await _restrict_action(message, mute_duration=_parse_duration(command.args))


@router.message(Command("unmute"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_unmute(message: Message) -> None:
    await _restrict_action(message, unmute=True)


@router.message(Command("gban"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_group_ban(message: Message) -> None:
    """Ban from THIS group (/ban without prefix stays super-admin bot-wide)."""
    await _restrict_action(message, ban=True)


@router.message(Command("gunban"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_group_unban(message: Message) -> None:
    await _restrict_action(message, unban=True)


@router.message(Command("pin"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_pin(message: Message) -> None:
    if not await _caller_is_group_admin(message):
        return
    replied = _is_reply(message)
    if replied is None:
        await message.answer("روی پیامی که می‌خواهی سنجاق شود ریپلای بزن.")
        return
    try:
        await replied.pin(disable_notification=False)
        await message.answer("📌 پیام سنجاق شد.")
    except Exception as exc:
        logger.warning("pin failed", extra={"error": str(exc)[:200]})
        await message.answer("سنجاق نشد — احتمالاً دسترسی «Pin messages» به من نداده‌ای.")


async def _restrict_action(
    message: Message,
    *,
    kick: bool = False,
    mute_duration: timedelta | None = None,
    unmute: bool = False,
    ban: bool = False,
    unban: bool = False,
) -> None:
    if not await _caller_is_group_admin(message):
        return  # silently ignore non-admins
    replied = _is_reply(message)
    if replied is None or replied.from_user is None:
        await message.answer("برای اجرای این دستور روی پیام کاربر ریپلای بزن.")
        return
    if replied.from_user.id == message.from_user.id:
        await message.answer("نمی‌توانی این کار را روی خودت انجام دهی.")
        return
    if getattr(replied.from_user, "is_bot", False):
        await message.answer("نمی‌توان این دستور را روی ربات‌ها اجرا کرد.")
        return
    if not await _bot_can_restrict(message):
        await message.answer("من دسترسی «Restrict members» در این گروه ندارم.")
        return

    target_id = replied.from_user.id
    name = _target_name(message)
    try:
        if kick:
            until = int((datetime.now(timezone.utc) + timedelta(minutes=1)).timestamp())
            await message.chat.ban(user_id=target_id, until_date=until)
            await message.chat.unban(user_id=target_id, only_if_banned=True)
            await message.answer(f"👢 {name} از گروه خارج شد.")
        elif mute_duration is not None:
            until = int((datetime.now(timezone.utc) + mute_duration).timestamp())
            await message.chat.restrict(
                user_id=target_id,
                can_send_messages=False,
                can_send_audios=False,
                can_send_documents=False,
                can_send_photos=False,
                can_send_videos=False,
                can_send_video_notes=False,
                can_send_voice_notes=False,
                can_send_polls=False,
                can_add_web_page_previews=False,
                until_date=until,
            )
            if mute_duration >= _PERMANENT_MUTE:
                await message.answer(f"🔇 {name} برای همیشه بی‌صدا شد.")
            else:
                minutes = int(mute_duration.total_seconds() // 60)
                await message.answer(f"🔇 {name} به مدت {minutes} دقیقه بی‌صدا شد.")
        elif unmute:
            await message.chat.unban(user_id=target_id, only_if_banned=True)
            await message.answer(f"🔊 محدودیت {name} برداشته شد.")
        elif ban:
            far = int((datetime.now(timezone.utc) + timedelta(days=1095)).timestamp())
            await message.chat.ban(user_id=target_id, until_date=far)
            await message.answer(f"⛔ {name} از گروه مسدود شد.")
        elif unban:
            await message.chat.unban(user_id=target_id, only_if_banned=True)
            await message.answer(f"✅ {name} رفع مسدودی شد.")
    except Exception as exc:
        logger.warning("moderation action failed", extra={"error": str(exc)[:200]})
        await message.answer("اجرای دستور ناموفق بود — جزئیات در لاگ ثبت شد.")


# ----------------------------------------------------------- greetings/farewell


@router.message(F.new_chat_members)
async def on_new_members(message: Message, container: Container) -> None:
    from app.services.welcome import handle_new_chat_members
    await handle_new_chat_members(message, container)


@router.message(F.left_chat_member)
async def on_left_member(message: Message, container: Container) -> None:
    from app.services.welcome import handle_left_chat_member
    await handle_left_chat_member(message, container)


@router.my_chat_member()
async def on_my_chat_member(event: ChatMemberUpdated, container: Container) -> None:
    """Detect when the bot is added to or removed from a group, supergroup, or channel."""
    chat = event.chat
    if chat.type not in ("group", "supergroup", "channel"):
        return

    new_status = event.new_chat_member.status
    old_status = event.old_chat_member.status

    # Bot joined or was promoted
    if new_status in ("member", "administrator"):
        admin_id = container.settings.admin_telegram_id
        is_added_by_admin = (
            admin_id is not None
            and event.from_user is not None
            and int(event.from_user.id) == int(admin_id)
        )

        default_enabled = True if is_added_by_admin else (not container.groups.require_approval)
        group, created = await container.groups.ensure_group(
            chat.id,
            title=chat.title,
            chat_type=chat.type,
            default_bot_enabled=default_enabled,
        )

        from app.services.group_activation import send_group_activation_request
        if not group.bot_enabled and admin_id:
            await send_group_activation_request(
                event.bot,
                admin_telegram_id=int(admin_id),
                chat_id=chat.id,
                chat_title=chat.title,
                chat_type=chat.type,
                chat_username=chat.username,
                inviter=event.from_user,
            )
        elif is_added_by_admin and admin_id:
            try:
                await event.bot.send_message(
                    chat_id=int(admin_id),
                    text=f"✅ ربات توسط شما به {chat.title or 'چت'} ({chat.id}) اضافه شد و به صورت خودکار فعال گردید.",
                )
            except Exception:
                pass

    # Bot was kicked or removed
    elif new_status in ("left", "kicked"):
        await container.groups.set_enabled(chat.id, False)
        logger.info("Bot was removed from %s (%s)", chat.id, chat.title)
