"""End-to-end pipeline integration tests (aiogram-free, fake provider)."""

import pytest

from app.database.models import Message, MessageType, User, UserStatus
from app.exceptions import QuotaExceededError, RateLimitExceededError
from app.bot.pipeline import run_chat_pipeline

from tests.helpers import make_incoming


async def collect_send(parts: list[str]):
    counter = {"n": 0}

    async def send(text: str):
        counter["n"] += 1

        class Sent:
            message_id = 5000 + counter["n"]

        parts.append(text)
        return Sent()

    return send


@pytest.mark.asyncio
async def test_happy_path_mention_response(container):
    # A prior group message for context.
    await container.short_term.record(
        chat_id=make_incoming().chat_id, telegram_message_id=99,
        telegram_user_id=777, username="alice", display_name="Alice",
        text="we are discussing databases", message_type="text",
    )
    incoming = make_incoming(text="کسمگز، نظرت درباره دیتابیس‌ها چیه؟", tg_message_id=100)
    parts: list[str] = []
    outcome = await run_chat_pipeline(
        container, incoming, await collect_send(parts)
    )

    assert outcome.responded is True
    assert outcome.reason == "ok"
    assert len(parts) == 1
    assert "کسمگز" in parts[0]

    # Prompt hygiene: system + cleaned current message, trigger word stripped.
    provider_calls = container.fake_provider.calls
    assert len(provider_calls) == 1
    messages, _options = provider_calls[0]
    system_text = messages[0].content
    assert "cosmagz" in system_text and "کسمگز" in system_text
    last_user = [m for m in messages if m.role == "user"][-1].content
    assert "نظرت درباره" in last_user
    assert not last_user.strip().startswith("کسمگز")

    # Context included the earlier discussion.
    joined = "\n".join(m.content for m in messages)
    assert "databases" in joined

    # Quota consumed exactly once (PRO plan default tier FREE monthly 50).
    user = await container.users.require_user(222222222)
    usage = await container.quota.usage_snapshot(user.id)
    assert usage["monthly"]["requests"] == 1

    # Bot reply stored as context with BOT type.
    bundle = await container.short_term.build_context(incoming.chat_id, None, max_messages=10)
    bot_rows = [m for m in bundle.messages if m.message_type == MessageType.BOT.value]
    assert bot_rows


@pytest.mark.asyncio
async def test_bare_invocation_greets_without_llm(container):
    incoming = make_incoming(text="کسمگز")
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded and outcome.reason == "bare_invocation"
    assert len(container.fake_provider.calls) == 0
    assert len(parts) == 1


@pytest.mark.asyncio
async def test_non_triggered_message_ignored(container):
    incoming = make_incoming(text="سلام بچه‌ها خوبید؟")
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded is False
    assert outcome.reason == "not_triggered"
    assert container.fake_provider.calls == []


@pytest.mark.asyncio
async def test_reply_to_bot_triggers(container):
    container.runtime.bot_id = 999000
    incoming = make_incoming(
        text="بیشتر توضیح بده لطفاً", tg_message_id=101,
        reply_to_message_id=90, is_reply_to_bot=True,
    )
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded is True


@pytest.mark.asyncio
async def test_disabled_group_is_ignored(container):
    from app.groups.service import GroupService

    await container.groups.ensure_group(-1001234567890, title="گروه تستی", chat_type="supergroup")
    await container.groups.set_enabled(-1001234567890, False)
    incoming = make_incoming(text="کسمگز سلام")
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded is False and outcome.reason == "group_disabled"


@pytest.mark.asyncio
async def test_banned_user_silently_ignored(container):
    async with container.sessionmaker() as session:
        session.add(User(telegram_user_id=222222222, status=UserStatus.BANNED.value))
        await session.commit()
    incoming = make_incoming(text="کسمگز سلام")
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.reason == "banned"
    assert container.fake_provider.calls == []


@pytest.mark.asyncio
async def test_disabled_user_gets_notice(container):
    async with container.sessionmaker() as session:
        session.add(User(telegram_user_id=222222222, status=UserStatus.DISABLED.value))
        await session.commit()
    incoming = make_incoming(text="کسمگز سلام")
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.reason == "disabled"
    assert any("غیرفعال" in p for p in parts)


@pytest.mark.asyncio
async def test_provider_failure_refunds_quota_and_raises_friendly(container):
    container.fake_provider.behavior = "fail"
    incoming = make_incoming(text="کسمگز تست خطا")
    with pytest.raises(Exception) as excinfo:
        await run_chat_pipeline(container, incoming, await collect_send([]))
    from app.exceptions import ProviderError, CosmagzError

    assert isinstance(excinfo.value, (ProviderError, CosmagzError))

    user = await container.users.require_user(222222222)
    usage = await container.quota.usage_snapshot(user.id)
    assert usage["monthly"]["requests"] == 0, "failed request must be refunded"


@pytest.mark.asyncio
async def test_rate_limit_blocks_spam(settings, db, bot_cfg, plans_cfg, container):
    from app.subscriptions.ratelimit import RateLimiter

    limiter = RateLimiter()
    plan = plans_cfg.get_plan("FREE")
    tight_plan = plan.model_copy(deep=True)
    tight_plan.rate_limit.per_second = 2
    tight_plan.rate_limit.per_minute = 3

    raised = 0
    for i in range(5):
        try:
            limiter.acquire(4242, tight_plan.rate_limit)
        except RateLimitExceededError:
            raised += 1
    assert raised >= 2


@pytest.mark.asyncio
async def test_quota_exceeded_friendly_error(container):
    # Ensure the user record exists, then push the monthly counter to the
    # FREE cap (50) using a filler plan whose own daily limit is unlimited.
    await container.users.ensure_user(222222222, username="testuser", first_name="کاربر تست")
    from tests.test_quota import plan as mkplan

    user = await container.users.require_user(222222222)
    filler = mkplan(monthly=50, daily=None)
    for _ in range(50):
        await container.quota.reserve(user, filler)

    incoming = make_incoming(text="کسمگز یک سؤال دیگر")
    with pytest.raises(QuotaExceededError):
        await run_chat_pipeline(container, incoming, await collect_send([]))


@pytest.mark.asyncio
async def test_extraction_runs_after_answer(container):
    incoming = make_incoming(text="کسمگز، من عاشق پایتونم")
    await run_chat_pipeline(container, incoming, await collect_send([]))
    await container.stop_background()  # drain fire-and-forget extraction task
    memories = await container.memory.list_user_memories(222222222)
    assert any("پایتون" in m.content or "Python" in m.content for m in memories)


@pytest.mark.asyncio
async def test_private_chat_auto_triggers(container):
    incoming = make_incoming(chat_id=12345, chat_type="private", chat_title=None,
                             text="چطور حال می‌کنی؟", tg_message_id=300)
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded is True


@pytest.mark.asyncio
async def test_pipeline_rescues_answer_trapped_in_thinking(container):
    incoming = make_incoming(text="کسمگز دلار چنده")
    container.fake_provider.reply = "<think>قیمت دلار ۲۶۷ هزار تومان است</think>"
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded is True
    assert outcome.reason == "ok"
    assert len(parts) == 1
    assert "قیمت دلار ۲۶۷ هزار تومان است" in parts[0]


@pytest.mark.asyncio
async def test_dynamic_quota_deduction_for_heavy_requests(container):
    from app.ai.providers.base import ToolCall

    # 1. Normal conversational question -> costs 1 quota
    incoming_normal = make_incoming(sender_tg_id=888111, text="کسمگز سلام، روزت بخیر")
    parts: list[str] = []
    await run_chat_pipeline(container, incoming_normal, await collect_send(parts))
    user = await container.users.require_user(888111)
    usage = await container.quota.usage_snapshot(user.id)
    assert usage["daily"]["requests"] == 1

    # 2. Heavy question with tool execution -> costs 2 quota units (1 base + 1 extra)
    incoming_heavy = make_incoming(sender_tg_id=888111, text="کسمگز در وب سرچ کن اخبار روز چیه")
    container.fake_provider.tool_calls = [
        ToolCall(id="call_1", name="web_search", arguments={"query": "اخبار"})
    ]
    await run_chat_pipeline(container, incoming_heavy, await collect_send(parts))
    usage = await container.quota.usage_snapshot(user.id)
    # 1 previous + 2 for heavy request = 3 total
    assert usage["daily"]["requests"] == 3


@pytest.mark.asyncio
async def test_pipeline_extracts_model_chosen_reaction(container):
    incoming = make_incoming(text="کسمگز یه تبریک خفن بگو")
    container.fake_provider.reply = "تبریک میگم دوست عزیز، موفق باشی!\n<reaction>🎉</reaction>"
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))
    assert outcome.responded is True
    assert outcome.reason == "ok"
    assert len(parts) == 1
    # <reaction> tag must be cleanly removed from the message delivered to Telegram
    assert "<reaction>" not in parts[0]
    assert "</reaction>" not in parts[0]
    assert "تبریک میگم دوست عزیز" in parts[0]
    # outcome.reaction_emoji must contain the model's chosen emoji
    assert outcome.reaction_emoji == "🎉"


