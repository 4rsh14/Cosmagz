"""Group & channel activation service for Cosmagz.

Sends activation approval cards to the bot owner's DM when added to new chats,
and handles approval, rejection, and leaving actions.
"""

from __future__ import annotations

from typing import Any

from aiogram import Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from app.services.container import Container
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

logger = get_logger(__name__)

# Cache of chat_ids that have already received an activation request notification
_notified_chats: set[int] = set()


def reset_notified_chats() -> None:
    """Clear notified chats cache (useful for tests)."""
    _notified_chats.clear()


async def get_or_create_chat_link(
    bot: Bot,
    chat_id: int,
    username: str | None = None,
) -> str | None:
    """Retrieve public link or create/export an invite link for the chat."""
    if username:
        return f"https://t.me/{username}"

    # Try creating a dedicated invite link
    try:
        invite = await bot.create_chat_invite_link(chat_id, name="تایید مدیر کسمگز")
        return invite.invite_link
    except Exception:
        pass

    # Try exporting primary invite link
    try:
        return await bot.export_chat_invite_link(chat_id)
    except Exception:
        pass

    return None


async def send_group_activation_request(
    bot: Bot,
    *,
    admin_telegram_id: int,
    chat_id: int,
    chat_title: str | None,
    chat_type: str,
    chat_username: str | None = None,
    inviter: Any = None,
) -> bool:
    """Send an interactive activation request card to the super admin's PV."""
    if chat_id in _notified_chats:
        return False

    link = await get_or_create_chat_link(bot, chat_id, chat_username)
    link_text = link if link else "ندارد (ربات دسترسی ساخت لینک ندارد یا گروه خصوصی است)"

    type_labels = {
        "group": "گروه",
        "supergroup": "سوپرگروه",
        "channel": "کانال",
    }
    type_fa = type_labels.get(chat_type, chat_type)

    if inviter:
        inv_first = getattr(inviter, "first_name", "") or ""
        inv_last = getattr(inviter, "last_name", None)
        inv_name = format_display_name(inv_first, inv_last) or "کاربر"
        inv_user = f"@{inviter.username}" if getattr(inviter, "username", None) else "ندارد"
        inviter_info = f"{inv_name} ({inv_user}) | آیدی: <code>{inviter.id}</code>"
    else:
        inviter_info = "ثبت هنگام دریافت اولین پیام در گروه"

    text = (
        "🔔 <b>درخواست فعال‌سازی گروه / کانال جدید</b>\n\n"
        f"🏷 <b>نام:</b> {chat_title or 'بدون نام'}\n"
        f"🆔 <b>شناسه چت:</b> <code>{chat_id}</code>\n"
        f"📂 <b>نوع:</b> {type_fa}\n"
        f"👤 <b>اضافه‌کننده:</b> {inviter_info}\n"
        f"🔗 <b>لینک:</b> {link_text}\n\n"
        "⚠️ <i>ربات در این چت تا زمان تأیید شما در حالت غیرفعال (بی‌پاسخ) قرار دارد.</i>"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ تایید و فعال‌سازی",
                    callback_data=f"grp:approve:{chat_id}",
                ),
                InlineKeyboardButton(
                    text="❌ رد و خروج",
                    callback_data=f"grp:leave:{chat_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⛔️ فقط غیرفعال بماند",
                    callback_data=f"grp:reject:{chat_id}",
                ),
            ],
        ]
    )

    try:
        await bot.send_message(
            chat_id=admin_telegram_id,
            text=text,
            reply_markup=keyboard,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        _notified_chats.add(chat_id)
        logger.info(
            "sent group activation request to admin",
            extra={"chat_id": chat_id, "admin_id": admin_telegram_id},
        )
        return True
    except Exception as exc:
        logger.warning(
            "failed to send group activation request to admin: %s",
            exc,
            extra={"chat_id": chat_id},
        )
        return False


async def handle_group_activation_callback(
    callback: CallbackQuery,
    container: Container,
    *,
    action: str,
    chat_id: int,
) -> None:
    """Handle admin taps on group activation buttons."""
    bot = callback.bot
    if not bot:
        return

    orig_text = ""
    if callback.message:
        orig_text = (
            getattr(callback.message, "html_text", None)
            or callback.message.text
            or ""
        )

    if action == "approve":
        await container.groups.set_enabled(chat_id, True)
        await callback.answer("✅ گروه تایید و ربات در آن فعال شد.", show_alert=False)

        new_text = f"{orig_text}\n\n<b>وضعیت:</b> ✅ تایید شد و ربات در چت فعال گردید."
        new_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⛔️ غیرفعال‌سازی مجدد",
                        callback_data=f"grp:reject:{chat_id}",
                    ),
                    InlineKeyboardButton(
                        text="❌ خروج از چت",
                        callback_data=f"grp:leave:{chat_id}",
                    ),
                ]
            ]
        )
        if callback.message:
            try:
                await callback.message.edit_text(
                    new_text,
                    reply_markup=new_kb,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                pass

        # Send a greeting in the approved group
        try:
            name_fa = container.bot_cfg.identity.display_name_fa
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"👋 سلام! ربات «{name_fa}» توسط مدیر تایید شد و در این گروه فعال است.\n"
                    "برای گفتگو کافیست نامم را صدا بزنید یا دستور /help را ارسال کنید."
                ),
            )
        except Exception:
            pass

    elif action == "leave":
        await container.groups.set_enabled(chat_id, False)
        status_msg = "❌ درخواست رد شد و ربات از چت خارج گردید."
        try:
            await bot.leave_chat(chat_id)
        except Exception as exc:
            status_msg = f"❌ درخواست رد شد (خروج خودکار: {type(exc).__name__})."

        await callback.answer("رد شد و خارج گردید.")
        new_text = f"{orig_text}\n\n<b>وضعیت:</b> {status_msg}"
        if callback.message:
            try:
                await callback.message.edit_text(
                    new_text,
                    reply_markup=None,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                pass

    elif action == "reject":
        await container.groups.set_enabled(chat_id, False)
        await callback.answer("⛔️ ربات در این گروه غیرفعال ماند.")

        new_text = f"{orig_text}\n\n<b>وضعیت:</b> ⛔️ غیرفعال باقی ماند (بدون پاسخ)."
        new_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ تایید و فعال‌سازی",
                        callback_data=f"grp:approve:{chat_id}",
                    ),
                    InlineKeyboardButton(
                        text="❌ خروج از چت",
                        callback_data=f"grp:leave:{chat_id}",
                    ),
                ]
            ]
        )
        if callback.message:
            try:
                await callback.message.edit_text(
                    new_text,
                    reply_markup=new_kb,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
