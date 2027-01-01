"""Short-term context tests: window, trimming, reply chain, retention."""

import pytest

from app.config.app_config import ContextConfig
from app.database.models import MessageType
from app.memory.short_term import ShortTermContextService


def make_service(db, **cfg) -> ShortTermContextService:
    defaults = dict(default_limit=50, hard_cap=200, char_budget=9000, reply_chain_depth=3)
    defaults.update(cfg)
    return ShortTermContextService(db, ContextConfig(**defaults))


async def seed(service, chat_id: int, count: int, start_id: int = 1):
    for i in range(start_id, start_id + count):
        await service.record(
            chat_id=chat_id,
            telegram_message_id=i,
            telegram_user_id=i,
            username=f"u{i}",
            display_name=f"user {i}",
            text=f"message number {i}",
            message_type="text",
        )


@pytest.mark.asyncio
async def test_latest_50_messages_default_window(db):
    service = make_service(db)
    await seed(service, -100, 60)
    bundle = await service.build_context(-100, None, max_messages=50)
    assert len(bundle.messages) == 50
    assert bundle.messages[0].telegram_message_id == 11  # oldest of the newest 50
    assert bundle.messages[-1].telegram_message_id == 60


@pytest.mark.asyncio
async def test_configurable_context_size_20_100(db):
    for limit in (20, 100):
        service = make_service(db, default_limit=limit)
        await seed(service, -200, 150)
        bundle = await service.build_context(-200, None, max_messages=limit)
        assert len(bundle.messages) == limit


@pytest.mark.asyncio
async def test_char_budget_trims_oldest_keeps_newest(db):
    service = make_service(db, char_budget=120)
    for i in range(1, 11):
        await service.record(
            chat_id=-300, telegram_message_id=i, telegram_user_id=1,
            display_name=f"u{i}", text="x" * 30, message_type="text",
        )
    bundle = await service.build_context(-300, None, max_messages=10, char_budget=100)
    assert bundle.dropped_count > 0
    assert bundle.messages[-1].telegram_message_id == 10  # newest always kept


@pytest.mark.asyncio
async def test_reply_chain_fetched_outside_window(db):
    # msg 1 is the root; msg 2 replies to it; then 40 newer messages push both out.
    await make_service(db).record(
        chat_id=-400, telegram_message_id=1, telegram_user_id=7,
        display_name="root", text="the original root message", message_type="text",
    )
    await make_service(db).record(
        chat_id=-400, telegram_message_id=2, telegram_user_id=8,
        display_name="replier", text="a reply", reply_to_message_id=1,
        message_type="text",
    )
    await seed(make_service(db), -400, 40, start_id=3)

    service = make_service(db)
    bundle = await service.build_context(-400, trigger_reply_to=2, max_messages=5)
    texts = [m.text or "" for m in bundle.reply_chain]
    assert "the original root message" in texts
    ids_in_window = [m.telegram_message_id for m in bundle.messages]
    if 2 in ids_in_window:
        assert not any(m.telegram_message_id == 2 for m in bundle.reply_chain), \
            "in-window messages must not duplicate into the chain"


@pytest.mark.asyncio
async def test_duplicate_insert_is_noop(db):
    service = make_service(db)
    first = await service.record(chat_id=-500, telegram_message_id=1,
                                 telegram_user_id=9, text="hello")
    second = await service.record(chat_id=-500, telegram_message_id=1,
                                  telegram_user_id=9, text="hello")
    assert first is True and second is False
    bundle = await service.build_context(-500, None, max_messages=10)
    assert len(bundle.messages) == 1


@pytest.mark.asyncio
async def test_prune_keeps_latest_n(db):
    service = make_service(db)
    await seed(service, -600, 80)
    pruned = await service.prune_chat(-600, keep=25)
    assert pruned == 55
    bundle = await service.build_context(-600, None, max_messages=100)
    assert len(bundle.messages) == 25
    assert bundle.messages[-1].telegram_message_id == 80


@pytest.mark.asyncio
async def test_bot_reply_recorded_with_type(db):
    service = make_service(db)
    await service.record(
        chat_id=-700, telegram_message_id=99, telegram_user_id=None,
        display_name="کسمگز", text="bot answer",
        reply_to_message_id=98, message_type=MessageType.BOT.value,
    )
    bundle = await service.build_context(-700, None, max_messages=10)
    assert bundle.messages[0].message_type == MessageType.BOT.value
