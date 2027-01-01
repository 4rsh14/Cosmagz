"""Callback query handlers for inline keyboard interactions."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.services.container import Container
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)
router = Router(name="callbacks")


@router.callback_query(F.data.startswith("mem:del:"))
async def on_memory_delete(callback: CallbackQuery, container: Container) -> None:
    try:
        memory_id = int(callback.data.split(":")[-1])
    except ValueError:
        await callback.answer("شناسه نامعتبر", show_alert=True)
        return
    user_id = callback.from_user.id
    try:
        deleted = await container.memory.forget_memory(user_id, memory_id)
    except Exception:
        await callback.answer("حذف ناموفق بود", show_alert=True)
        return
    if deleted:
        await callback.answer("حذف شد")
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    else:
        await callback.answer("یافت نشد", show_alert=True)


@router.callback_query(F.data.startswith("grp:"))
async def on_group_action(callback: CallbackQuery, container: Container) -> None:
    if callback.from_user is None or not container.admin.is_super_admin(callback.from_user.id):
        await callback.answer("⛔️ دسترسی غیرمجاز: فقط سازنده ربات مجاز به مدیریت گروه‌ها است.", show_alert=True)
        return

    parts = callback.data.split(":")
    if len(parts) < 3:
        await callback.answer("درخواست نامعتبر", show_alert=True)
        return

    action, raw_chat_id = parts[1], parts[2]
    try:
        chat_id = int(raw_chat_id)
    except ValueError:
        await callback.answer("شناسه چت نامعتبر", show_alert=True)
        return

    from app.services.group_activation import handle_group_activation_callback
    await handle_group_activation_callback(callback, container, action=action, chat_id=chat_id)


@router.callback_query(F.data.startswith("wlc:"))
async def on_welcome_callback(callback: CallbackQuery, container: Container) -> None:
    from app.services.welcome import handle_welcome_callback
    await handle_welcome_callback(callback, container)


@router.callback_query(F.data.startswith("frw:"))
async def on_farewell_callback(callback: CallbackQuery, container: Container) -> None:
    from app.services.welcome import handle_farewell_callback
    await handle_farewell_callback(callback, container)

