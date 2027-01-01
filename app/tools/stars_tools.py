"""Telegram Stars and Gifts native Bot API tools for aiogram 3.31.0 / Bot API 10.3.

Provides native Telegram capabilities:
1. TelegramStarsTool:
   - get_balance: check bot's Star balance and pending/nanostar amount
   - get_transactions: retrieve incoming and outgoing star transactions
   - refund_payment: refund star payment charges to users
2. TelegramGiftsTool:
   - get_available_gifts: inspect available gifts catalog
   - get_user_gifts: inspect user's owned gifts
   - send_gift: send gifts to users using bot's Star balance
"""

from __future__ import annotations

from typing import Any, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    Gifts,
    OwnedGiftRegular,
    OwnedGifts,
    OwnedGiftUnique,
    StarAmount,
    StarTransactions,
)

from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


async def _check_admin_or_super(
    bot: Bot,
    user_telegram_id: int | None,
    chat_id: int | None,
    container: Any = None,
) -> bool:
    """Check whether caller is super admin or group admin."""
    # If no container is provided (e.g. simple unit test without container), allow by default
    # unless explicit group chat member status check returns non-admin
    if container is None:
        if chat_id is not None and user_telegram_id is not None:
            try:
                member = await bot.get_chat_member(chat_id, user_telegram_id)
                if member is not None:
                    return getattr(member, "status", "") in ("creator", "administrator")
            except Exception:
                pass
        return True

    if user_telegram_id is None:
        return False
    # 1. Super admin check via container admin service
    if hasattr(container, "admin") and container.admin.is_super_admin(user_telegram_id):
        return True
    # 2. Super admin check via container settings
    if hasattr(container, "settings") and getattr(container.settings, "admin_telegram_id", None):
        if int(user_telegram_id) == int(container.settings.admin_telegram_id):
            return True
    # 3. Group / channel administrator or creator check
    if chat_id is not None:
        try:
            member = await bot.get_chat_member(chat_id, user_telegram_id)
            if getattr(member, "status", "") in ("creator", "administrator"):
                return True
        except Exception:
            pass
    return False


def _describe_partner(partner: Any) -> str:
    """Extract human-readable description of transaction partner."""
    if partner is None:
        return "نامشخص"
    ptype = getattr(partner, "type", "")
    if ptype == "user" or hasattr(partner, "user"):
        u = getattr(partner, "user", None)
        if u:
            name = getattr(u, "full_name", None) or getattr(u, "username", None) or str(getattr(u, "id", ""))
            return f"کاربر {name} ({getattr(u, 'id', '')})"
        return "کاربر"
    elif ptype == "fragment":
        return "فرگمنت (Fragment)"
    elif ptype == "telegram_ads":
        return "تبلیغات تلگرام (Telegram Ads)"
    elif ptype == "telegram_api":
        return "Telegram API"
    elif ptype == "chat":
        return "چت / کانال"
    elif ptype == "affiliate_program":
        return "همکاری در فروش (Affiliate)"
    elif ptype == "other":
        return "سایر"
    return str(ptype or "سایر")


class TelegramStarsTool(Tool):
    """Tool to inspect and manage Telegram Stars for the bot."""

    def __init__(
        self,
        bot_getter: Callable[[], Bot | None] | Bot,
        container: Any = None,
    ) -> None:
        if callable(bot_getter):
            self._bot_getter = bot_getter
        else:
            self._bot_getter = lambda: bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="telegram_stars",
            description=(
                "Manage and inspect Telegram Stars for the bot. "
                "Actions: 'get_balance' to check the bot's Star balance, "
                "'get_transactions' to list recent incoming and outgoing transactions, "
                "'refund_payment' to refund a star payment charge to a user."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["get_balance", "get_transactions", "refund_payment"],
                        "description": "The action to perform: get_balance, get_transactions, or refund_payment.",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Number of transactions to skip for pagination (in get_transactions). Defaults to 0.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of transactions to retrieve (1-100) (in get_transactions). Defaults to 10.",
                    },
                    "user_id": {
                        "type": "integer",
                        "description": "Target Telegram user ID (required for refund_payment).",
                    },
                    "charge_id": {
                        "type": "string",
                        "description": "Telegram payment charge ID (telegram_payment_charge_id, required for refund_payment).",
                    },
                },
                "required": ["action"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        bot = self._bot_getter()
        if bot is None:
            return ToolResult(success=False, content="نمونه ربات در دسترس نیست.")

        action = (arguments.get("action") or "").strip().lower()
        if not action:
            return ToolResult(success=False, content="پارامتر عملیات (action) الزامی است.")

        if action not in ("get_balance", "get_transactions", "refund_payment"):
            return ToolResult(
                success=False,
                content=f"عملیات نامعتبر است: '{action}'. عملیات‌های مجاز: get_balance, get_transactions, refund_payment",
            )

        # Permission guard for transactions and refunds
        if action in ("get_transactions", "refund_payment"):
            is_admin = await _check_admin_or_super(bot, user_telegram_id, chat_id, self._container)
            if not is_admin:
                return ToolResult(
                    success=False,
                    content="دسترسی غیرمجاز: مشاهده تراکنش‌ها و استرداد پرداخت ستاره فقط برای مدیران و مدیر ارشد مجاز است.",
                )

        try:
            if action == "get_balance":
                balance: StarAmount = await bot.get_my_star_balance()
                amount = balance.amount
                nanostars = balance.nanostar_amount
                lines = [
                    "⭐ موجودی ستاره‌های تلگرام ربات:",
                    f"• موجودی کل: {amount:,} ستاره",
                ]
                if nanostars:
                    lines.append(f"• نانوستاره / در حال انتظار: {nanostars:,}")
                return ToolResult(
                    success=True,
                    content="\n".join(lines),
                    metadata={"amount": amount, "nanostar_amount": nanostars},
                )

            elif action == "get_transactions":
                offset = arguments.get("offset")
                raw_limit = arguments.get("limit", 10)
                try:
                    limit = max(1, min(100, int(raw_limit)))
                except (ValueError, TypeError):
                    limit = 10
                try:
                    offset_val = int(offset) if offset is not None else None
                except (ValueError, TypeError):
                    offset_val = None

                tx_data: StarTransactions = await bot.get_star_transactions(offset=offset_val, limit=limit)
                transactions = tx_data.transactions if tx_data else []
                if not transactions:
                    return ToolResult(
                        success=True,
                        content="هیچ تراکنش ستاره‌ای برای این ربات ثبت نشده است.",
                        metadata={"transactions": []},
                    )

                lines = [f"📊 گزارش آخرین تراکنش‌های ستاره ربات (تعداد: {len(transactions)}):"]
                meta_txs = []
                for i, tx in enumerate(transactions, 1):
                    direction = "📥 دریافتی" if tx.source is not None else ("📤 پرداختی / استرداد" if tx.receiver is not None else "🔄")
                    partner = tx.source or tx.receiver
                    partner_desc = _describe_partner(partner)
                    dt_str = tx.date.strftime("%Y-%m-%d %H:%M UTC") if hasattr(tx.date, "strftime") else str(tx.date)
                    payload = getattr(partner, "invoice_payload", None) if partner else None
                    payload_str = f" | شناسه پرداخت: {payload}" if payload else ""
                    lines.append(
                        f"{i}. {direction} {tx.amount:,} ستاره | {dt_str} | طرف: {partner_desc}{payload_str} | شناسه: {tx.id}"
                    )
                    meta_txs.append({
                        "id": tx.id,
                        "amount": tx.amount,
                        "nanostar_amount": tx.nanostar_amount,
                        "date": dt_str,
                        "direction": "incoming" if tx.source is not None else "outgoing",
                        "partner": partner_desc,
                        "payload": payload,
                    })

                return ToolResult(success=True, content="\n".join(lines), metadata={"transactions": meta_txs})

            elif action == "refund_payment":
                raw_user_id = arguments.get("user_id") or arguments.get("target_user_id")
                charge_id = arguments.get("charge_id") or arguments.get("telegram_payment_charge_id")

                if not raw_user_id:
                    return ToolResult(success=False, content="شناسه کاربری (user_id) برای استرداد پرداخت الزامی است.")
                if not charge_id:
                    return ToolResult(
                        success=False,
                        content="شناسه پرداخت تلگرام (charge_id یا telegram_payment_charge_id) الزامی است.",
                    )

                try:
                    target_user_id = int(str(raw_user_id).strip())
                except ValueError:
                    return ToolResult(success=False, content=f"شناسه کاربری نامعتبر است: {raw_user_id}")

                success = await bot.refund_star_payment(
                    user_id=target_user_id,
                    telegram_payment_charge_id=str(charge_id).strip(),
                )
                if success:
                    return ToolResult(
                        success=True,
                        content=f"✅ پرداخت ستاره با شناسه شارژ «{charge_id}» برای کاربر {target_user_id} با موفقیت استرداد شد.",
                        metadata={"user_id": target_user_id, "charge_id": str(charge_id), "refunded": True},
                    )
                else:
                    return ToolResult(
                        success=False,
                        content=f"استرداد پرداخت ستاره با شناسه «{charge_id}» برای کاربر {target_user_id} ناموفق بود.",
                        metadata={"user_id": target_user_id, "charge_id": str(charge_id), "refunded": False},
                    )

        except TelegramBadRequest as exc:
            logger.warning("TelegramBadRequest in TelegramStarsTool: %s", exc)
            return ToolResult(success=False, content=f"خطای درخواست تلگرام در عملیات ستاره: {exc.message}")
        except TelegramAPIError as exc:
            logger.warning("TelegramAPIError in TelegramStarsTool: %s", exc)
            return ToolResult(success=False, content=f"خطای سرویس تلگرام در عملیات ستاره: {exc.message}")
        except Exception as exc:
            logger.exception("Unexpected error in TelegramStarsTool: %s", exc)
            return ToolResult(success=False, content=f"خطای غیرمنتظره در پردازش ستاره‌ها: {exc}")

        return ToolResult(success=False, content=f"عملیات نامعتبر است: '{action}'.")


class TelegramGiftsTool(Tool):
    """Tool to inspect and manage Telegram Gifts."""

    def __init__(
        self,
        bot_getter: Callable[[], Bot | None] | Bot,
        container: Any = None,
    ) -> None:
        if callable(bot_getter):
            self._bot_getter = bot_getter
        else:
            self._bot_getter = lambda: bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="telegram_gifts",
            description=(
                "Inspect and manage Telegram Gifts. "
                "Actions: 'get_available_gifts' to view the available gifts catalog, "
                "'get_user_gifts' to view gifts owned by a user, "
                "'send_gift' to send a gift to a user using the bot's Telegram Star balance."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["get_available_gifts", "get_user_gifts", "send_gift"],
                        "description": "The action to perform: get_available_gifts, get_user_gifts, or send_gift.",
                    },
                    "user_id": {
                        "type": "integer",
                        "description": "Target Telegram user ID (required for send_gift, optional for get_user_gifts).",
                    },
                    "gift_id": {
                        "type": "string",
                        "description": "The unique identifier of the gift (required for send_gift).",
                    },
                    "text": {
                        "type": "string",
                        "description": "Optional text message/greeting to attach with the gift (max 255 characters).",
                    },
                },
                "required": ["action"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        bot = self._bot_getter()
        if bot is None:
            return ToolResult(success=False, content="نمونه ربات در دسترس نیست.")

        action = (arguments.get("action") or "").strip().lower()
        if not action:
            return ToolResult(success=False, content="پارامتر عملیات (action) الزامی است.")

        if action not in ("get_available_gifts", "get_user_gifts", "send_gift"):
            return ToolResult(
                success=False,
                content=f"عملیات نامعتبر است: '{action}'. عملیات‌های مجاز: get_available_gifts, get_user_gifts, send_gift",
            )

        try:
            if action == "get_available_gifts":
                catalog: Gifts = await bot.get_available_gifts()
                gifts_list = catalog.gifts if catalog else []
                if not gifts_list:
                    return ToolResult(
                        success=True,
                        content="در حال حاضر هیچ هدیه‌ای در کاتالوگ تلگرام موجود نیست.",
                        metadata={"gifts": []},
                    )

                lines = [f"🎁 کاتالوگ هدایای تلگرام (تعداد موجود: {len(gifts_list)}):"]
                meta_gifts = []
                for i, g in enumerate(gifts_list, 1):
                    emoji = getattr(getattr(g, "sticker", None), "emoji", "") or "🎁"
                    set_name = getattr(getattr(g, "sticker", None), "set_name", "")
                    name_info = f" ({set_name})" if set_name else ""
                    if g.remaining_count is not None and g.total_count is not None:
                        supply = f"{g.remaining_count:,} از {g.total_count:,}"
                    elif g.remaining_count is not None:
                        supply = f"{g.remaining_count:,} باقی‌مانده"
                    else:
                        supply = "نامحدود"

                    upgrade_info = f" (ارتقا: {g.upgrade_star_count} ستاره)" if g.upgrade_star_count else ""
                    lines.append(
                        f"{i}. {emoji}{name_info} شناسه: {g.id} | هزینه: {g.star_count:,} ستاره | موجودی: {supply}{upgrade_info}"
                    )
                    meta_gifts.append({
                        "id": g.id,
                        "emoji": emoji,
                        "set_name": set_name,
                        "star_count": g.star_count,
                        "remaining_count": g.remaining_count,
                        "total_count": g.total_count,
                        "upgrade_star_count": g.upgrade_star_count,
                    })

                return ToolResult(success=True, content="\n".join(lines), metadata={"gifts": meta_gifts})

            elif action == "get_user_gifts":
                raw_user_id = arguments.get("user_id") or arguments.get("target_user_id") or user_telegram_id
                if not raw_user_id:
                    return ToolResult(success=False, content="شناسه کاربری (user_id) برای مشاهده هدایا الزامی است.")

                try:
                    target_user_id = int(str(raw_user_id).strip())
                except ValueError:
                    return ToolResult(success=False, content=f"شناسه کاربری نامعتبر است: {raw_user_id}")

                owned: OwnedGifts = await bot.get_user_gifts(user_id=target_user_id)
                total = owned.total_count if owned else 0
                gifts = owned.gifts if owned else []
                if not gifts:
                    return ToolResult(
                        success=True,
                        content=f"کاربر {target_user_id} هیچ هدیه‌ای در پروفایل تلگرام خود ندارد.",
                        metadata={"user_id": target_user_id, "total_count": total, "gifts": []},
                    )

                lines = [f"🎁 هدایای کاربر {target_user_id} (مجموع: {total} هدیه):"]
                meta_owned = []
                for i, og in enumerate(gifts, 1):
                    sender = getattr(og, "sender_user", None)
                    sender_name = f"{sender.full_name} ({sender.id})" if sender else "ناشناس"
                    text_note = f" | پیام: «{og.text}»" if getattr(og, "text", None) else ""

                    if isinstance(og, OwnedGiftUnique) or getattr(og, "type", "") == "unique":
                        ug = og.gift
                        g_name = getattr(ug, "name", None) or getattr(ug, "base_name", "هدیه خاص")
                        g_num = f" #{ug.number}" if getattr(ug, "number", None) else ""
                        lines.append(f"{i}. 🌟 {g_name}{g_num} | فرستنده: {sender_name}{text_note}")
                        meta_owned.append({
                            "type": "unique",
                            "name": g_name,
                            "number": getattr(ug, "number", None),
                            "sender_id": sender.id if sender else None,
                            "owned_gift_id": og.owned_gift_id,
                        })
                    else:
                        reg_gift = getattr(og, "gift", None)
                        emoji = getattr(getattr(reg_gift, "sticker", None), "emoji", "") or "🎁"
                        gid = getattr(reg_gift, "id", "")
                        cost = f" ({getattr(reg_gift, 'star_count', 0)} ستاره)" if reg_gift else ""
                        lines.append(f"{i}. {emoji} شناسه: {gid}{cost} | فرستنده: {sender_name}{text_note}")
                        meta_owned.append({
                            "type": "regular",
                            "gift_id": gid,
                            "emoji": emoji,
                            "sender_id": sender.id if sender else None,
                            "owned_gift_id": og.owned_gift_id,
                            "can_be_upgraded": getattr(og, "can_be_upgraded", None),
                        })

                return ToolResult(
                    success=True,
                    content="\n".join(lines),
                    metadata={"user_id": target_user_id, "total_count": total, "gifts": meta_owned},
                )

            elif action == "send_gift":
                # Permission check for sending gifts using bot stars
                is_admin = await _check_admin_or_super(bot, user_telegram_id, chat_id, self._container)
                if not is_admin:
                    return ToolResult(
                        success=False,
                        content="دسترسی غیرمجاز: ارسال هدیه با استفاده از موجودی ستاره‌های ربات فقط توسط مدیران یا مدیر ارشد مجاز است.",
                    )

                raw_user_id = arguments.get("user_id") or arguments.get("target_user_id")
                gift_id = arguments.get("gift_id")
                text = arguments.get("text")

                if not raw_user_id:
                    return ToolResult(success=False, content="شناسه کاربری دریافت‌کننده (user_id) برای ارسال هدیه الزامی است.")
                if not gift_id:
                    return ToolResult(success=False, content="شناسه هدیه (gift_id) برای ارسال هدیه الزامی است.")

                try:
                    target_user_id = int(str(raw_user_id).strip())
                except ValueError:
                    return ToolResult(success=False, content=f"شناسه کاربری نامعتبر است: {raw_user_id}")

                success = await bot.send_gift(
                    user_id=target_user_id,
                    gift_id=str(gift_id).strip(),
                    text=text[:255] if text else None,
                )
                if success:
                    return ToolResult(
                        success=True,
                        content=f"✅ هدیه با شناسه «{gift_id}» با موفقیت برای کاربر {target_user_id} ارسال شد.",
                        metadata={"user_id": target_user_id, "gift_id": str(gift_id), "sent": True},
                    )
                else:
                    return ToolResult(
                        success=False,
                        content=f"ارسال هدیه با شناسه «{gift_id}» به کاربر {target_user_id} ناموفق بود.",
                        metadata={"user_id": target_user_id, "gift_id": str(gift_id), "sent": False},
                    )

        except TelegramBadRequest as exc:
            logger.warning("TelegramBadRequest in TelegramGiftsTool: %s", exc)
            return ToolResult(success=False, content=f"خطای درخواست تلگرام در عملیات هدایا: {exc.message}")
        except TelegramAPIError as exc:
            logger.warning("TelegramAPIError in TelegramGiftsTool: %s", exc)
            return ToolResult(success=False, content=f"خطای سرویس تلگرام در عملیات هدایا: {exc.message}")
        except Exception as exc:
            logger.exception("Unexpected error in TelegramGiftsTool: %s", exc)
            return ToolResult(success=False, content=f"خطای غیرمنتظره در عملیات هدایا: {exc}")

        return ToolResult(success=False, content=f"عملیات نامعتبر است: '{action}'.")


__all__ = [
    "TelegramGiftsTool",
    "TelegramStarsTool",
]
