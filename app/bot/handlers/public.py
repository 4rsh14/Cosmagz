"""Public user-facing handlers: /start /help /ask /stats /memory /forget."""

from __future__ import annotations

import asyncio
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    BusinessConnection,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageGenerationStopped,
)

from app.bot.delivery import (
    BusinessDelivery,
    GuestDelivery,
    ThinkingDelivery,
    cancel_active_generation,
    get_generation_registration,
    unregister_generation_task,
)
from app.bot.pipeline import Incoming, run_chat_pipeline
from app.exceptions import ForbiddenError, QuotaExceededError, UserNotFoundError
from app.services.container import Container
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

import html
from aiogram.enums import ParseMode

logger = get_logger(__name__)
router = Router(name="public")


_EFFECT_CONFETTI = "5046509860389126442"


@router.message(CommandStart())
async def cmd_start(message: Message, container: Container) -> None:
    name_fa = container.bot_cfg.identity.display_name_fa
    name_en = container.bot_cfg.identity.name_en
    username = container.runtime.bot_username or name_en
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="➕ افزودن به گروه",
                url=f"https://t.me/{username}?startgroup=",
            ),
        ],
        [
            InlineKeyboardButton(
                text="📢 افزودن به کانال",
                url=f"https://t.me/{username}?startchannel=",
            ),
        ],
    ])
    greeting = (
        f"سلام! من «{name_fa}» ({name_en}) هستم؛ دستیار هوشمند تلگرام.\n"
        "سازنده: عرشیا (github.com/4rsh14)\n\n"
        "در گروه کافیست من را صدا بزنی:\n"
        f"• «{name_fa}، نظرت درباره‌ی این چیه؟»\n"
        "• یا با @ نام کاربری من صدام کن\n"
        "• یا روی پیام من ریپلای بزن\n"
        "• یا از دستور /ask استفاده کن\n\n"
        "من قابلیت بررسی خودکار قیمت دلار، طلا، ارز دیجیتال، آب‌وهوا، سرچ وب، ویکی‌پدیا و محاسبات ریاضی را به صورت مستقیم در گفتگو دارم!\n\n"
        "برای دیدن تعرفه پلن‌ها و لینک دونیت /plans و برای دیدن همه دستورها /help را بفرست."
    )
    try:
        await message.answer(
            greeting,
            reply_markup=keyboard,
            message_effect_id=_EFFECT_CONFETTI,
        )
    except Exception:
        await message.answer(
            greeting,
            reply_markup=keyboard,
        )


@router.message(Command("plans", "donate"))
async def cmd_plans(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else 0
    text = (
        "💎 تعرفه پلن‌های اشتراک کسمگز و لینک دونیت:\n\n"
        "🔹 پلن Pro:\n"
        "• ۱ هفته: ۵۰,۰۰۰ تومان\n"
        "• ۱ ماه: ۱۵۰,۰۰۰ تومان\n"
        "• ۳ ماه: ۳۷۵,۰۰۰ تومان\n"
        "• ۶ ماه: ۶۷۵,۰۰۰ تومان\n\n"
        "🔹 پلن Plus:\n"
        "• ۱ هفته: ۱۳۰,۰۰۰ تومان\n"
        "• ۱ ماه: ۳۹۰,۰۰۰ تومان\n"
        "• ۳ ماه: ۹۷۵,۰۰۰ تومان\n"
        "• ۶ ماه: ۱,۷۵۵,۰۰۰ تومان\n\n"
        "🔹 پلن Ultra (نامحدود):\n"
        "• ۱ هفته: ۲۵۰,۰۰۰ تومان\n"
        "• ۱ ماه: ۷۵۰,۰۰۰ تومان\n"
        "• ۳ ماه: ۱,۸۷۵,۰۰۰ تومان\n"
        "• ۶ ماه: ۳,۳۷۵,۰۰۰ تومان\n\n"
        "💳 لینک دونیت و ارتقا:\n"
        "🔗 https://daramet.com/qvkem\n\n"
        "📌 نکته بسیار مهم: حتماً موقع پرداخت، آیدی تلگرام خودت رو در بخش توضیحات بنویس تا اشتراکت فعال بشه.\n"
        f"شناسه تلگرام شما: {user_id}"
    )
    await message.answer(text, parse_mode=None)


@router.message(Command("help"))
async def cmd_help(message: Message, container: Container) -> None:
    name_fa = container.bot_cfg.identity.display_name_fa
    lines = [
        f"«{name_fa}» — دستورها و راهنما:",
        "",
        "صدا زدن در گروه:",
        f"• بنویس: {name_fa}، نظرت چیه؟",
        "• ریپلای به پیام‌های من",
        "• منشن کردن با @",
        "• دستور /ask سؤال شما",
        "",
        "دستورهای عمومی:",
        "/start — شروع و معرفی",
        "/help — همین راهنما",
        "/plans یا /donate — تعرفه پلن‌ها و لینک دونیت/ارتقا",
        "/draw [متن] — تولید تصویر با هوش مصنوعی (Flux)",
        "/voice [متن] — تبدیل متن به پیام صوتی (Edge-TTS)",
        "/stats — وضعیت مصرف شخصی",
        "/memory — نمایش حافظه‌ی بلندمدت من درباره‌ی تو",
        "/forget [شماره|all] — حذف یک خاطره یا همه",
        "/forget_me — پاک کردن کامل حافظه‌ی من",
        "",
        "قابلیت‌های ویژه:",
        "• ارسال فایل و اسناد: فایل‌های کد، لاگ و PDF بفرستید تا بررسی کنم",
        "• پیام صوتی: ویس بفرستید یا بگویید «با ویس بگو» تا ویس بدهم",
        "",
        "حافظه‌ی خصوصی تو مخصوص خودت است و فقط با دستورهای بالا مدیریت می‌شود.",
        "",
        "مدیریت گروه (فقط مدیران گروه؛ با ریپلای روی پیام کاربر):",
        "/kick — اخراج کاربر (می‌تواند برگردد)",
        "/mute [مدت] — بی‌صدا کردن؛ مثال: /mute 30m یا /mute 2h یا /mute 1d",
        "/unmute — رفع بی‌صدا",
        "/gban — مسدودسازی کاربر از گروه",
        "/gunban — رفع مسدودی",
        "/pin — سنجاق پیام",
        "/welcome — مدیریت و مهلت حذف پیام خوش‌آمدگویی",
        "/farewell — مدیریت پیام خداحافظی گروه",
        "/channelinfo [@channel] — اطلاعات کامل کانال و دسترسی‌های ربات",
        "/post [@channel] [متن] — انتشار مستقیم پست یا ریپلای در کانال",
        "/channellink [@channel] — دریافت لینک دعوت کانال",
        "/channelpin [@channel] [آیدی پیام] — سنجاق پیام در کانال",
    ]
    if message.from_user is not None and container.admin.is_super_admin(message.from_user.id):
        lines += [
            "",
            "دستورهای مدیر ارشد:",
            "/user [آیدی] — بررسی کاربر",
            "/setplan [آیدی] [FREE|PRO|PLUS|ULTRA] [مدت] — تغییر اشتراک",
            "     مدت: 0=۱هفته 1=۱ماه 3=۳ماه 6=۶ماه — حذف اشتراک: /setplan [آیدی] 00",
            "/resetquota [آیدی] — صفر کردن سهمیه",
            "/ban | /unban | /disable | /enable [آیدی]",
            "/resetmemory [آیدی] — پاک کردن حافظه‌ی کاربر",
            "/groupnote [متن] — ثبت نکته برای این گروه",
            "/groupenable [آیدی] — تایید و فعال‌سازی دستی گروه",
            "/groupdisable [آیدی] — غیرفعال‌سازی ربات در گروه",
            "/groupleave [آیدی] — خروج ربات از گروه",
            "/audit — گزارش آخرین عملیات مدیریتی",
            "/stats — آمار کامل سیستم (مدیر)",
            "/errors [تعداد] — آخرین خطاهای ثبت‌شده",
            "/error [کد] — بررسی جزئیات یک خطا",
        ]
    await message.answer("\n".join(lines), parse_mode=None)



@router.message(Command("ask"))
async def cmd_ask(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    question = (command.args or "").strip()
    if not question:
        await message.answer("سؤالت را بعد از دستور بنویس. مثال:\n/ask تفاوت TCP و UDP چیه؟")
        return
    incoming = await _to_incoming(container, message, text=f"/ask {question}")
    if incoming is None:
        return

    async with container.concurrency.try_acquire(message.chat.id, user_id=message.from_user.id) as acquired:
        if not acquired:
            await message.reply(
                "⏳ درخواست قبلی شما در این چت در حال پردازش است؛ لطفاً تا پایان آن صبور باشید."
            )
            return
        delivery = ThinkingDelivery(message)
        await delivery.start()
        try:
            outcome = await run_chat_pipeline(
                container,
                incoming,
                delivery.send,
                force_trigger=True,
                command="ask",
                on_status_update=delivery.update_status,
            )
            await delivery.finalize(outcome.responded, outcome.reaction_emoji)
        except (Exception, asyncio.CancelledError):
            await delivery.abort()
            raise


@router.message(Command("voice", "tts"))
async def cmd_voice(message: Message, command: CommandObject, container: Container) -> None:
    text = (command.args or "").strip()
    if not text and message.reply_to_message and (message.reply_to_message.text or message.reply_to_message.caption):
        text = message.reply_to_message.text or message.reply_to_message.caption

    if not text:
        await message.answer("متنی که می‌خواهی به صدا تبدیل شود را بعد از دستور بنویس یا روی یک پیام ریپلای کن.\nمثال: `/voice سلام کسمگز`", parse_mode=None)
        return

    from aiogram.types import BufferedInputFile
    from app.services.tts import TTSService
    tts = TTSService()
    audio = await tts.synthesize(text)
    if not audio:
        await message.answer("⚠️ خطا در تبدیل متن به صدا.")
        return

    try:
        await message.answer_voice(
            BufferedInputFile(audio, filename="voice.mp3"),
            caption="🎙 صدای تولیدشده با کسمگز",
            reply_to_message_id=message.message_id,
        )
    except TelegramBadRequest as exc:
        if "message to be replied not found" in str(exc).lower():
            await message.answer_voice(
                BufferedInputFile(audio, filename="voice.mp3"),
                caption="🎙 صدای تولیدشده با کسمگز",
            )
        else:
            raise


@router.message(Command("draw", "imagine"))
async def cmd_draw(message: Message, command: CommandObject, container: Container) -> None:
    prompt = (command.args or "").strip()
    if not prompt and message.reply_to_message and (message.reply_to_message.text or message.reply_to_message.caption):
        prompt = message.reply_to_message.text or message.reply_to_message.caption

    if not prompt:
        await message.answer("توصیف تصویری که می‌خواهی کشیده شود را بعد از دستور بنویس.\nمثال: `/draw گربه فضانورد در مریخ با کیفیت عالی`", parse_mode=None)
        return

    user_id = message.from_user.id if message.from_user else None
    async with container.concurrency.try_acquire(message.chat.id, user_id=user_id) as acquired:
        if not acquired:
            await message.reply(
                "🎨 تصویرسازی قبلی شما هنوز در حال انجام است؛ لطفاً تا پایان آن صبور باشید."
            )
            return

        from aiogram.types import BufferedInputFile
        from app.tools.image_gen import generate_image_bytes

        delivery = ThinkingDelivery(message, thinking_text="🎨 در حال تصویرسازی با مدل هوش مصنوعی...")
        delivery.set_action("upload_photo")
        await delivery.start()

        try:
            tool_proxy = container.settings.llm_proxy_url or container.settings.telegram_proxy_url
            image_bytes, engine_name = await generate_image_bytes(
                prompt=prompt,
                aspect_ratio="square",
                settings=container.settings,
                proxy_url=tool_proxy,
                timeout_seconds=60.0,
            )

            photo = BufferedInputFile(image_bytes, filename="draw.jpg")
            caption = f"🎨 «{prompt[:200]}»\n✨ موتور: {engine_name}"
            try:
                await message.answer_photo(
                    photo=photo,
                    caption=caption,
                    reply_to_message_id=message.message_id,
                )
            except TelegramBadRequest as exc:
                if "message to be replied not found" in str(exc).lower():
                    await message.answer_photo(
                        photo=photo,
                        caption=caption,
                    )
                else:
                    raise
            await delivery.finalize(responded=True)
        except Exception as exc:
            await delivery.abort()
            logger.warning("cmd_draw failed: %s", exc)
            await message.reply(f"⚠️ خطا در تولید تصویر: {type(exc).__name__}")


async def _send_chat_action_loop(
    bot: Any, chat_id: int, action: str, stop_event: asyncio.Event
) -> None:
    """Continuously send chat actions while long background operations are in progress."""
    while not stop_event.is_set():
        if bot:
            try:
                await bot.send_chat_action(chat_id=chat_id, action=action)
            except Exception:
                pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4.0)
        except (asyncio.TimeoutError, TimeoutError):
            pass


@router.message(Command("yoink", "dl", "download"))
async def cmd_yoink(message: Message, command: CommandObject, container: Container) -> None:
    """Media downloader handler with role-based quality filtering and 5-hour quota gating."""
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return

    # 1. Extract URL from arguments or replied message
    url = (command.args or "").strip()
    if not url and message.reply_to_message:
        reply_text = message.reply_to_message.text or message.reply_to_message.caption or ""
        urls = container.media_downloader.extract_urls(reply_text)
        if urls:
            url = urls[0]

    if not url:
        urls = container.media_downloader.extract_urls(url)
        if urls:
            url = urls[0]

    if not url or not url.startswith("http"):
        await message.reply(
            "📥 لطفاً لینک رسانه (یوتیوب، اینستاگرام، تیک‌تاک، توییتر، ساندکلاد و ...) را همراه دستور ارسال کن.\n"
            "مثال: `/yoink https://...`\n"
            "یا روی پیامی که حاوی لینک است ریپلای کن و بنویس `/yoink`.",
            parse_mode=None,
        )
        return

    user_id = message.from_user.id
    async with container.concurrency.try_acquire(message.chat.id, user_id=user_id) as acquired:
        if not acquired:
            await message.reply(
                "⏳ درخواست قبلی شما در حال پردازش است؛ لطفاً تا پایان آن صبور باشید."
            )
            return

        user, _ = await container.users.ensure_user(
            user_id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
            last_name=message.from_user.last_name,
        )
        plan = container.plans.resolve(user.subscription_tier)

        # Step 1: Quota check & reservation (5-hour window enforcement)
        try:
            container.rate_limiter.acquire(user.telegram_user_id, plan.rate_limit)
            reservation = await container.quota.reserve(user, plan)
        except QuotaExceededError as q_err:
            await message.reply(q_err.user_message)
            return

        # Step 2: Initial status message and continuous chat action loop
        status_msg = await message.reply("⏳ در حال بررسی و آماده‌سازی دانلود با بالاترین کیفیت مجاز...")
        stop_action = asyncio.Event()
        action_task = asyncio.create_task(
            _send_chat_action_loop(message.bot, message.chat.id, "upload_video", stop_action)
        )

        dl_result = None
        try:
            # Step 3: Subprocess download with role-based quality caps
            dl_result = await container.media_downloader.download(
                url=url,
                user_tier=user.subscription_tier,
                timeout_seconds=180.0,
            )

            # Build caption with friendly quality upsell note if applicable
            profile = container.media_downloader.get_profile(user.subscription_tier)
            caption_lines = [
                f"🎬 **{dl_result.title}**" if not dl_result.is_audio else f"🎵 **{dl_result.title}**",
            ]
            if dl_result.duration:
                mins = dl_result.duration // 60
                secs = dl_result.duration % 60
                caption_lines.append(f"⏱ زمان: {mins}:{secs:02d}")

            if dl_result.height:
                caption_lines.append(f"✨ کیفیت دانلود: {dl_result.height}p ({profile.tier})")
            elif dl_result.is_audio:
                caption_lines.append(f"✨ کیفیت صوت: {profile.max_audio_abr}kbps ({profile.tier})")

            # Step 5: Upsell note if higher quality is available for FREE or PRO
            if dl_result.has_higher_quality:
                caption_lines.append(
                    f"\n💡 این ویدیو با کیفیت بالاتر ({dl_result.higher_quality_text}) نیز موجود است. "
                    "برای دانلود با کیفیت Full HD (1080p) بدون محدودیت، می‌توانید اشتراک خود را ارتقا دهید:\n"
                    "🔗 /plans"
                )

            caption = "\n".join(caption_lines)

            # Step 4: Send file to user
            input_file = FSInputFile(str(dl_result.file_path), filename=dl_result.file_path.name)
            if dl_result.is_audio:
                await message.answer_audio(
                    audio=input_file,
                    caption=caption,
                    duration=dl_result.duration,
                    title=dl_result.title,
                    reply_to_message_id=message.message_id,
                )
            else:
                try:
                    await message.answer_video(
                        video=input_file,
                        caption=caption,
                        duration=dl_result.duration,
                        width=dl_result.width,
                        height=dl_result.height,
                        reply_to_message_id=message.message_id,
                        supports_streaming=True,
                    )
                except TelegramBadRequest as t_err:
                    if "message to be replied not found" in str(t_err).lower():
                        await message.answer_video(
                            video=input_file,
                            caption=caption,
                            duration=dl_result.duration,
                            width=dl_result.width,
                            height=dl_result.height,
                            supports_streaming=True,
                        )
                    else:
                        await message.answer_document(
                            document=input_file,
                            caption=caption,
                            reply_to_message_id=message.message_id,
                        )

            try:
                await status_msg.delete()
            except Exception:
                pass

        except Exception as exc:
            # Quota refund on failure
            await container.quota.refund(reservation)
            logger.warning("cmd_yoink failed for %s: %s", url, exc)
            try:
                await status_msg.edit_text(f"⚠️ خطا در دانلود مدیا: {exc}")
            except Exception:
                await message.reply(f"⚠️ خطا در دانلود مدیا: {exc}")
        finally:
            # Clean up action task and disk files in finally block
            stop_action.set()
            try:
                await asyncio.wait_for(action_task, timeout=2.0)
            except Exception:
                pass

            if dl_result is not None:
                dl_result.cleanup()


@router.message(Command("stats"))
async def cmd_stats(message: Message, container: Container) -> None:
    from app.database.models import User as UserModel

    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return

    if container.admin.is_super_admin(message.from_user.id):
        snapshot = await container.metrics.full_snapshot()

        by_plan = ", ".join(f"{k}: {v}" for k, v in sorted(snapshot["usage_by_plan"].items())) or "-"
        memories = ", ".join(f"{k}: {v}" for k, v in sorted(snapshot.get("memories_by_scope", {}).items())) or "-"

        top_users_lines = []
        for u in snapshot["top_active_users"][:5]:
            name = u.get("display_name") or f"کاربر {u.get('user_id')}"
            uname = f" (@{u['username']})" if u.get("username") else ""
            tg_id = f" [{u['telegram_user_id']}]" if u.get("telegram_user_id") else ""
            req = u.get("requests", 0)
            succ = u.get("successful")
            succ_str = f" ({succ} موفق)" if succ is not None and succ != req else ""
            top_users_lines.append(f"  • {name}{uname}{tg_id}: {req} درخواست{succ_str}")
        top_users = "\n".join(top_users_lines) or "  -"

        top_groups_lines = []
        for g in snapshot["top_active_groups"][:5]:
            title = g.get("title") or "گروه بدون نام"
            req_cnt = g.get("requests", g.get("messages", 0))
            succ = g.get("successful")
            succ_str = f" ({succ} موفق)" if succ is not None and succ != req_cnt else ""
            top_groups_lines.append(f"  • {title} [{g['chat_id']}]: {req_cnt} درخواست{succ_str}")
        top_groups = "\n".join(top_groups_lines) or "  -"

        tin = snapshot.get("tokens_in", 0)
        tout = snapshot.get("tokens_out", 0)
        tokens_detail = f" (ورودی: {tin:,} | خروجی: {tout:,})" if tin or tout else ""

        await message.answer(
            "📊 آمار سیستم (کسمگز)\n"
            f"کاربران AI: {snapshot.get('ai_users_total', 0)} (فعال ۷ روز: {snapshot.get('ai_users_7d', 0)} | فعال ۲۴ ساعت: {snapshot.get('ai_users_24h', 0)})\n"
            f"کل افراد ثبت‌شده: {snapshot['total_users']} (حاضر در گروه‌ها ۷ روز: {snapshot['active_users_7d']})\n"
            f"گروه‌ها: {snapshot['total_groups']}\n"
            f"پیام‌های پردازش‌شده: {snapshot['messages_processed']}\n"
            f"درخواست‌های AI: {snapshot['ai_requests']} "
            f"(موفق: {snapshot['successful_requests']}، ناموفق: {snapshot['failed_requests']})\n"
            f"توکن کل: {snapshot['total_tokens']:,}{tokens_detail}\n"
            f"اشتراک‌ها → {by_plan}\n"
            f"حافظه‌ها → {memories}\n"
            "فعال‌ترین کاربران:\n" + top_users + "\n"
            "فعال‌ترین گروه‌ها:\n" + top_groups,
            parse_mode=None,
        )
        return

    user = await container.users.require_user(message.from_user.id)
    plan = container.plans.resolve(user.subscription_tier)
    usage = await container.quota.usage_snapshot(
        user.id, burst_window_hours=plan.burst_window_hours
    )

    def _fmt(used: int, limit: int | None) -> str:
        return f"{used} از {limit}" if limit is not None else f"{used} (∞)"

    memory_count = await container.memory.count_user(user.telegram_user_id)

    expiry_line = ""
    expires_at = user.subscription_expires_at
    if expires_at is not None:
        from datetime import datetime, timezone

        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        days_left = (expires_at - datetime.now(timezone.utc)).days
        expiry_line = (
            f"⏳ اعتبار اشتراک: {max(days_left, 0)} روز دیگر\n"
            if days_left >= 0
            else "⚠️ اشتراک شما منقضی شده است.\n"
        )

    await message.answer(
        "📊 وضعیت شما\n"
        f"اشتراک: {plan.display_name or plan.tier}\n"
        f"{expiry_line}"
        f"پنجره {plan.burst_window_hours} ساعته: "
        f"{_fmt(usage['burst']['requests'], plan.burst_message_limit)}\n"
        f"این هفته: {_fmt(usage['weekly']['requests'], plan.weekly_message_limit)}\n"
        f"امروز: {usage['daily']['requests']} درخواست\n"
        f"توکن مصرفی این ماه: {usage['monthly']['tokens_in'] + usage['monthly']['tokens_out']:,}\n"
        f"حافظه‌های ذخیره‌شده: {memory_count}"
    )


@router.message(Command("memory"))
async def cmd_memory(message: Message, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    memories = await container.memory.list_user_memories(message.from_user.id)
    if not memories:
        await message.answer("هنوز حافظه‌ای از تو ذخیره نکرده‌ام.")
        return
    shown = memories[:15]
    body = "\n".join(
        f"{m.id}. ({'★' * max(1, round(m.importance * 3))}) {m.content[:120]}" for m in shown
    )
    extra = "" if len(memories) <= 15 else f"\n… و {len(memories) - 15} مورد دیگر"
    await message.answer(
        f"🧠 حافظه‌ی من درباره‌ی تو:\n{body}{extra}\n\n"
        "برای حذف: /forget [شماره] یا /forget all — پاک‌سازی کامل: /forget_me",
        parse_mode=None,
    )


@router.message(Command("forget"))
async def cmd_forget(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.", parse_mode=None)
        return
    args = (command.args or "").strip().split()
    if not args or not args[0]:
        await message.answer("استفاده: /forget [شماره] یا /forget all", parse_mode=None)
        return
    target = args[0].lower()
    if target == "all":
        deleted = await container.memory.forget_all(message.from_user.id)
        await message.answer(f"✅ {deleted} حافظه حذف شد.")
        return
    try:
        memory_id = int(target)
    except ValueError:
        await message.answer("شماره معتبر نیست. مثال: /forget 7")
        return
    try:
        deleted = await container.memory.forget_memory(message.from_user.id, memory_id)
    except ForbiddenError:
        await message.answer("این حافظه متعلق به شما نیست.")
        return
    await message.answer("✅ حذف شد." if deleted else "چنین حافظه‌ای پیدا نشد.")


@router.message(Command("forget_me"))
async def cmd_forget_me(message: Message, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    deleted = await container.memory.forget_all(message.from_user.id)
    await message.answer(
        f"✅ تمام حافظه‌ی من درباره‌ی تو پاک شد ({deleted} مورد)."
    )


@router.message(Command("tasks", "crons", "cron"))
async def cmd_tasks(message: Message, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    if container.scheduler is None:
        await message.answer("سرویس زمان‌بندی در حال حاضر در دسترس نیست.")
        return

    from app.scheduler.service import format_interval_text, format_iran_datetime

    tasks = await container.scheduler.list_tasks(message.from_user.id, chat_id=message.chat.id)
    if not tasks:
        await message.answer(
            "⏰ <b>کارهای زمان‌بندی‌شده</b>\n\n"
            "در حال حاضر هیچ فعالیت دوره‌ای یا زمان‌بندی‌شده‌ای برای شما در این چت ثبت نشده است.\n\n"
            "💡 برای ثبت یک کار زمان‌بندی‌شده، می‌توانید به کسمگز بگویید:\n"
            "• <i>«کسمگز هر ۶ ساعت اخبار جهان رو بفرست»</i>\n"
            "• <i>«کسمگز هر ۲ ساعت قیمت تتر و بیت‌کوین رو بگو»</i>\n"
            "• <i>«کسمگز هر روز وضعیت آب و هوا رو بفرست»</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = [f"⏰ <b>فعالیت‌های زمان‌بندی‌شده شما در این چت ({len(tasks)} مورد):</b>\n"]
    for t in tasks:
        status_fa = {
            "active": "🟢 فعال",
            "paused": "⏸ متوقف",
            "completed": "✅ پایان‌یافته",
            "cancelled": "🔴 لغوشده",
        }.get(t.status, t.status)
        int_str = format_interval_text(t.interval_minutes, t.cron_expression)
        next_str = format_iran_datetime(t.next_run_at) if t.status == "active" else "—"
        prompt_snippet = html.escape((t.prompt or "")[:60]) + ("..." if len(t.prompt or "") > 60 else "")
        runs_info = f"حداکثر {t.max_runs} بار" if t.max_runs else "نامحدود"
        ctx_label = "فعال 🔄 (پاسخ قبل در کانتکست)" if t.include_last_response else "غیرفعال ⚪"

        lines.append(
            f"🔹 <b>#{t.id} {html.escape(t.title)}</b>\n"
            f"   وضعیت: {status_fa} | بازه: {int_str}\n"
            f"   حافظه دوره‌ی قبل: {ctx_label} | دفعات اجرا: {t.run_count} ({runs_info})\n"
            f"   اجرای بعدی: <code>{next_str}</code>\n"
            f"   دستور: <i>{prompt_snippet}</i>\n"
            f"   تغییر حافظه: <code>/taskcontext {t.id}</code> | لغو: <code>/deltask {t.id}</code> | تست: <code>/runtask {t.id}</code>\n"
        )

    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


@router.message(Command("deltask", "cancel_task"))
async def cmd_deltask(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    if container.scheduler is None:
        await message.answer("سرویس زمان‌بندی در حال حاضر در دسترس نیست.")
        return

    arg = (command.args or "").strip()
    if not arg or not arg.isdigit():
        await message.answer(
            "لطفاً شناسه تسک را وارد کنید:\n"
            "مثال: <code>/deltask 1</code>\n\n"
            "برای مشاهده شناسه‌ها دستور /tasks را بزنید.",
            parse_mode=ParseMode.HTML,
        )
        return

    task_id = int(arg)
    deleted = await container.scheduler.delete_task(task_id, telegram_user_id=message.from_user.id)
    if deleted:
        await message.answer(f"✅ فعالیت زمان‌بندی‌شده #{task_id} با موفقیت لغو و حذف شد.")
    else:
        await message.answer(f"❌ فعالیتی با شناسه #{task_id} متعلق به شما یافت نشد.")


@router.message(Command("runtask"))
async def cmd_runtask(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    if container.scheduler is None:
        await message.answer("سرویس زمان‌بندی در حال حاضر در دسترس نیست.")
        return

    arg = (command.args or "").strip()
    if not arg or not arg.isdigit():
        await message.answer(
            "لطفاً شناسه تسک را وارد کنید:\n"
            "مثال: <code>/runtask 1</code>\n\n"
            "برای مشاهده شناسه‌ها دستور /tasks را بزنید.",
            parse_mode=ParseMode.HTML,
        )
        return

    task_id = int(arg)
    task = await container.scheduler.get_task(task_id)
    is_admin = bool(
        container.settings.admin_telegram_id
        and message.from_user.id == container.settings.admin_telegram_id
    )
    if task is None or (task.telegram_user_id != message.from_user.id and not is_admin):
        await message.answer(f"❌ فعالیتی با شناسه #{task_id} متعلق به شما یافت نشد.")
        return

    status_msg = await message.answer(f"⏳ در حال اجرای فوری تسک #{task_id} ({task.title})...")
    ok = await container.scheduler.execute_task(task)
    if ok:
        try:
            await status_msg.delete()
        except Exception:
            pass
    else:
        await status_msg.edit_text(f"❌ اجرای تسک #{task_id} با خطا مواجه شد. لطفاً سهمیه یا وضعیت ربات را بررسی کنید.")


@router.message(Command("taskcontext", "taskctx"))
async def cmd_task_context(message: Message, command: CommandObject, container: Container) -> None:
    if message.from_user is None:
        await message.answer("این دستور برای حساب‌های ناشناس در دسترس نیست.")
        return
    if container.scheduler is None:
        await message.answer("سرویس زمان‌بندی در حال حاضر در دسترس نیست.")
        return

    arg = (command.args or "").strip()
    if not arg or not arg.isdigit():
        await message.answer(
            "لطفاً شناسه تسک را وارد کنید:\n"
            "مثال: <code>/taskcontext 1</code>\n\n"
            "با این دستور، ذخیره و ارسال پاسخ دوره قبلی در کانتکست دفعات بعدی فعال یا غیرفعال می‌شود تا ربات از تکرار اخبار جلوگیری کرده و فقط تحولات جدید را بگوید.",
            parse_mode=ParseMode.HTML,
        )
        return

    task_id = int(arg)
    task = await container.scheduler.toggle_task_context(task_id, telegram_user_id=message.from_user.id)
    if task is not None:
        if task.include_last_response:
            await message.answer(
                f"✅ حافظه دوره قبل برای تسک #{task_id} <b>فعال شد 🔄</b>.\n"
                f"از این پس در هر بار اجرا، پاسخ دوره قبلی به مدل داده می‌شود تا اخبار تازه و تغییرات جدید نسبت به قبل گزارش شود.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer(
                f"⚪️ حافظه دوره قبل برای تسک #{task_id} <b>غیرفعال شد</b>.\n"
                f"پاسخ‌های قبلی دیگر در کانتکست مدل قرار نخواهند گرفت.",
                parse_mode=ParseMode.HTML,
            )
    else:
        await message.answer(f"❌ فعالیتی با شناسه #{task_id} متعلق به شما یافت نشد.")



import base64
import io

from app.utils.media_vision import describe_media_content, extract_media_vision


async def _to_incoming(container: Container, message: Message, *, text: str | None = None) -> Incoming | None:
    """Adapt an aiogram Message into the pipeline's Incoming model."""
    from_user = message.from_user or getattr(message, "guest_bot_caller_user", None)
    if from_user is None:
        return None
    display_name = format_display_name(from_user.first_name, from_user.last_name)
    is_reply_to_bot = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and container.runtime.bot_id is not None
        and message.reply_to_message.from_user.id == container.runtime.bot_id
    )

    raw_text = text if text is not None else (message.text or message.caption or "")
    if not raw_text:
        raw_text = describe_media_content(message) or ""

    image_b64, image_mime = await extract_media_vision(message)

    replied = message.reply_to_message
    replied_user = replied.from_user if replied else None
    replied_display = (
        format_display_name(replied_user.first_name, replied_user.last_name)
        if replied_user else None
    )

    reply_to_text = None
    if replied:
        reply_to_text = replied.text or replied.caption
        if not reply_to_text:
            reply_to_text = describe_media_content(replied)

    chat = message.chat or getattr(message, "guest_bot_caller_chat", None)
    chat_id = chat.id if chat else 0
    chat_type = chat.type if chat else "group"
    chat_title = chat.title if chat else None

    return Incoming(
        chat_id=chat_id,
        chat_type=chat_type,
        chat_title=chat_title,
        tg_message_id=message.message_id,
        sender_tg_id=from_user.id,
        username=from_user.username,
        display_name=display_name,
        text=raw_text,
        reply_to_message_id=(
            replied.message_id if replied else None
        ),
        is_reply_to_bot=is_reply_to_bot,
        message_thread_id=getattr(message, "message_thread_id", None),
        image_base64=image_b64,
        image_mime_type=image_mime,
        reply_to_user_id=replied_user.id if replied_user else None,
        reply_to_username=replied_user.username if replied_user else None,
        reply_to_display_name=replied_display,
        reply_to_text=reply_to_text,
        reply_to_is_bot=getattr(replied_user, "is_bot", False) if replied_user else False,
    )


# Catch-all for non-command messages (text, photos, stickers, GIFs, videos, video notes) — the trigger pipeline.
@router.message((F.text | F.photo | F.animation | F.sticker | F.video | F.video_note) & (~F.text | ~F.text.startswith("/")))
async def on_group_text(message: Message, container: Container) -> None:
    incoming = await _to_incoming(container, message)
    if incoming is None:
        return
    decision = container.triggers.evaluate(
        text=incoming.text,
        is_reply_to_bot=incoming.is_reply_to_bot,
        chat_type=incoming.chat_type,
    )
    # In private chat, any message or media triggers; in group, media with caption trigger or reply to bot or mention triggers
    if not decision.triggered and not (incoming.chat_type == "private" and (incoming.image_base64 or incoming.text)):
        return

    async with container.concurrency.try_acquire(message.chat.id, user_id=incoming.sender_tg_id) as acquired:
        if not acquired:
            if incoming.chat_type == "private" or incoming.is_reply_to_bot:
                await message.reply(
                    "⏳ درخواست قبلی شما در این چت در حال پردازش است؛ لطفاً تا پایان آن صبور باشید."
                )
            return

        delivery = ThinkingDelivery(message)
        await delivery.start()
        try:
            outcome = await run_chat_pipeline(
                container, incoming, delivery.send, on_status_update=delivery.update_status
            )
            await delivery.finalize(outcome.responded, outcome.reaction_emoji)
        except (Exception, asyncio.CancelledError):
            await delivery.abort()
            raise


@router.message(F.voice | F.audio)
async def on_voice_or_audio(message: Message, container: Container) -> None:
    if message.from_user is None:
        return
    voice_obj = message.voice or message.audio
    if voice_obj is None:
        return

    is_reply_to_bot = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and container.runtime.bot_id is not None
        and message.reply_to_message.from_user.id == container.runtime.bot_id
    )
    caption = (message.caption or "").strip()
    decision = container.triggers.evaluate(
        text=caption,
        is_reply_to_bot=is_reply_to_bot,
        chat_type=message.chat.type,
    )
    if message.chat.type != "private" and not decision.triggered and not is_reply_to_bot:
        return

    async with container.concurrency.try_acquire(message.chat.id, user_id=message.from_user.id) as acquired:
        if not acquired:
            if message.chat.type == "private" or is_reply_to_bot:
                await message.reply(
                    "⏳ درخواست صوتی قبلی شما هنوز در حال پردازش است؛ لطفاً تا پایان آن صبور باشید."
                )
            return

        delivery = ThinkingDelivery(message)
        await delivery.start()
        await delivery.update_status("در حال دریافت و پردازش صوت...")

        stt_tool = container.tools.get("transcribe_voice")
        if stt_tool is None:
            await delivery.send("سرویس تبدیل صوت به متن فعال نیست.")
            await delivery.finalize(False)
            return

        is_music = bool(message.audio)
        res = await stt_tool.execute(
            arguments={
                "file_id": voice_obj.file_id,
                "language": "fa",
                "is_music": is_music,
                "prompt": caption or None,
            },
            user_telegram_id=message.from_user.id,
            chat_id=message.chat.id,
        )
        if not res.success:
            await delivery.send(f"⚠️ {res.content}")
            await delivery.finalize(False)
            return

        transcript = res.content
        user_name = format_display_name(message.from_user.first_name, message.from_user.last_name)
        if message.voice:
            header = f"[پیام صوتی {user_name}]:\n{transcript}"
        else:
            audio = message.audio
            performer = (audio.performer or "").strip() if audio else ""
            title = (audio.title or audio.file_name or "صوت").strip() if audio else "صوت"
            meta = f"{performer} - {title}" if performer and title else (title or performer)
            dur = f" ({audio.duration // 60}:{audio.duration % 60:02d})" if (audio and audio.duration) else ""
            header = f"[فایل صوتی/موسیقی «{meta}»{dur} از طرف {user_name}]:\n{transcript}"

        prompt_text = f"{header}\n\n[توضیح/کپشن کاربر]: {caption}" if caption else header
        incoming = await _to_incoming(container, message, text=prompt_text)
        if incoming is None:
            await delivery.abort()
            return

        try:
            outcome = await run_chat_pipeline(
                container,
                incoming,
                delivery.send,
                force_trigger=True,
                on_status_update=delivery.update_status,
            )
            await delivery.finalize(outcome.responded, outcome.reaction_emoji)
        except (Exception, asyncio.CancelledError):
            await delivery.abort()
            raise


@router.message(F.document)
async def on_document(message: Message, container: Container) -> None:
    if message.from_user is None or message.document is None:
        return
    doc = message.document
    caption = (message.caption or "").strip()

    is_reply_to_bot = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and container.runtime.bot_id is not None
        and message.reply_to_message.from_user.id == container.runtime.bot_id
    )
    decision = container.triggers.evaluate(
        text=caption,
        is_reply_to_bot=is_reply_to_bot,
        chat_type=message.chat.type,
    )
    if message.chat.type != "private" and not decision.triggered and not is_reply_to_bot:
        return

    # Check file size (max 20MB limit from Telegram Bot API)
    if (doc.file_size or 0) > 20 * 1024 * 1024:
        await message.answer("⚠️ حجم فایل بیش از حد مجاز (حداکثر ۲۰ مگابایت) است.")
        return

    # Check if document is an audio file (e.g. uncompressed audio or music document)
    fn = (doc.file_name or "").lower()
    mime = (doc.mime_type or "").lower()
    is_audio_doc = mime.startswith("audio/") or any(
        fn.endswith(ext) for ext in (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac", ".oga")
    )

    if is_audio_doc:
        delivery = ThinkingDelivery(message)
        await delivery.start()
        await delivery.update_status("در حال پردازش فایل صوتی پیوست...")

        stt_tool = container.tools.get("transcribe_voice")
        if stt_tool is None:
            await delivery.send("سرویس تبدیل صوت به متن فعال نیست.")
            await delivery.finalize(False)
            return

        res = await stt_tool.execute(
            arguments={
                "file_id": doc.file_id,
                "language": "fa",
                "is_music": True,
                "prompt": caption or None,
            },
            user_telegram_id=message.from_user.id,
            chat_id=message.chat.id,
        )
        if not res.success:
            await delivery.send(f"⚠️ {res.content}")
            await delivery.finalize(False)
            return

        transcript = res.content
        user_name = format_display_name(message.from_user.first_name, message.from_user.last_name)
        header = f"[فایل صوتی «{doc.file_name or 'صوت'}» از طرف {user_name}]:\n{transcript}"
        prompt_text = f"{header}\n\n[توضیح/کپشن کاربر]: {caption}" if caption else header

        incoming = await _to_incoming(container, message, text=prompt_text)
        if incoming is None:
            await delivery.abort()
            return

        try:
            outcome = await run_chat_pipeline(
                container,
                incoming,
                delivery.send,
                force_trigger=True,
                on_status_update=delivery.update_status,
            )
            await delivery.finalize(outcome.responded, outcome.reaction_emoji)
        except (Exception, asyncio.CancelledError):
            await delivery.abort()
            raise
        return

    from app.utils.documents import extract_text_from_document, is_supported_document
    if not is_supported_document(doc.file_name, doc.mime_type):
        await message.answer(
            "⚠️ فرمت این فایل پشتیبانی نمی‌شود. لطفاً فایل‌های متنی، اسکریپت و کدهای برنامه‌نویسی یا PDF ارسال کنید."
        )
        return

    delivery = ThinkingDelivery(message)
    await delivery.start()

    try:
        import io
        file_io = io.BytesIO()
        await message.bot.download(doc, destination=file_io)
        file_bytes = file_io.getvalue()

        extracted = extract_text_from_document(
            file_bytes,
            file_name=doc.file_name,
            mime_type=doc.mime_type,
            max_chars=6000,
        )

        doc_header = f"📎 [فایل پیوست: {doc.file_name or 'document'}]\n```\n{extracted}\n```"
        prompt_text = f"{doc_header}\n\n{caption}" if caption else f"{doc_header}\n\nلطفاً این فایل را بررسی، تحلیل یا خلاصه کن."

        incoming = await _to_incoming(container, message, text=prompt_text)
        if incoming is None:
            await delivery.abort()
            return

        outcome = await run_chat_pipeline(
            container,
            incoming,
            delivery.send,
            force_trigger=True,
            on_status_update=delivery.update_status,
        )
        await delivery.finalize(outcome.responded, outcome.reaction_emoji)
    except (Exception, asyncio.CancelledError) as exc:
        logger.warning("document processing error: %s", exc)
        await delivery.abort()
        raise


@router.guest_message()
async def on_guest_message(message: Message, container: Container) -> None:
    incoming = await _to_incoming(container, message)
    if incoming is None:
        return
    delivery = GuestDelivery(message)
    await delivery.start()
    try:
        outcome = await run_chat_pipeline(
            container,
            incoming,
            delivery.send,
            force_trigger=True,
        )
        await delivery.finalize(outcome.responded, outcome.reaction_emoji)
    except Exception:
        await delivery.abort()
        raise


@router.business_connection()
async def on_business_connection(conn: BusinessConnection, container: Container) -> None:
    if hasattr(container, "business") and container.business is not None:
        container.business.update_connection(conn)


@router.business_message()
async def on_business_message(message: Message, container: Container) -> None:
    biz_conn_id = getattr(message, "business_connection_id", None)
    if not biz_conn_id:
        return

    # Check permission to reply
    if hasattr(container, "business") and container.business is not None:
        if not container.business.can_reply(biz_conn_id):
            logger.info("business reply not permitted for connection", extra={"conn_id": biz_conn_id})
            return

    incoming = await _to_incoming(container, message)
    if incoming is None:
        return

    delivery = BusinessDelivery(message, business_connection_id=biz_conn_id)
    await delivery.start()
    try:
        outcome = await run_chat_pipeline(
            container,
            incoming,
            delivery.send,
            force_trigger=True,
        )
        await delivery.finalize(outcome.responded, outcome.reaction_emoji)
    except Exception:
        await delivery.abort()
        raise


@router.stopped_message_generation()
async def on_stopped_message_generation(event: MessageGenerationStopped, container: Container) -> None:
    logger.info(
        "user stopped message generation",
        extra={"chat_id": event.chat.id, "draft_id": event.draft_id},
    )
    cancel_active_generation(event.chat.id, event.draft_id)


@router.callback_query(F.data.startswith("cancel_gen:"))
async def on_cancel_generation_button(callback: CallbackQuery, container: Container) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return
    try:
        chat_id = int(parts[1])
        msg_id = int(parts[2])
    except ValueError:
        await callback.answer()
        return

    caller_id = callback.from_user.id if callback.from_user else 0
    is_super = container.admin.is_super_admin(caller_id)

    reg = get_generation_registration(chat_id, msg_id)
    if reg is not None:
        author_id, task, *extra = reg
        delivery = extra[0] if extra else None
        if caller_id and caller_id != author_id and not is_super:
            await callback.answer("تنها نویسنده پیام یا مدیر می‌تواند این درخواست را لغو کند.", show_alert=True)
            return
        if delivery and hasattr(delivery, "mark_cancelled"):
            delivery.mark_cancelled()
        if not task.done():
            task.cancel()
            unregister_generation_task(chat_id, msg_id)
            await callback.answer("درخواست لغو شد.")
            try:
                if callback.message and isinstance(callback.message, Message):
                    await callback.message.edit_text("❌ درخواست لغو شد.", reply_markup=None)
            except Exception:
                pass
            return

    await callback.answer("این درخواست قبلاً پایان یافته یا منقضی شده است.")

