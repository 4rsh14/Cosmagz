"""Trigger detection tests (cosmagz / کسمگز / mention / reply / command)."""

from app.bot.triggers import TriggerDetector


def make_detector() -> TriggerDetector:
    from tests.conftest import make_bot_cfg

    cfg = make_bot_cfg()
    detector = TriggerDetector(cfg.identity, cfg.triggers)
    detector.add_bot_username("cosmagz_bot")
    return detector


def test_mention_persian_name():
    d = make_detector().evaluate(
        text="کسمگز، نظرت درباره این چیه؟", is_reply_to_bot=False, chat_type="supergroup"
    )
    assert d.triggered and d.reason == "mention"
    assert "کسمگز" not in d.cleaned_text
    assert "نظرت" in d.cleaned_text


def test_mention_english_name_start_of_message():
    d = make_detector().evaluate(
        text="COSMAGZ explain recursion", is_reply_to_bot=False, chat_type="group"
    )
    assert d.triggered and d.reason == "mention"
    assert "explain recursion" in d.cleaned_text
    assert "COSMAGZ" not in d.cleaned_text


def test_mid_sentence_name_triggers():
    d = make_detector().evaluate(
        text="Hey COSMAGZ explain recursion", is_reply_to_bot=False, chat_type="group"
    )
    assert d.triggered and d.reason == "mention"
    assert "explain recursion" in d.cleaned_text


def test_bot_username_mention():
    d = make_detector().evaluate(
        text="@cosmagz_bot what do you think?", is_reply_to_bot=False, chat_type="supergroup"
    )
    assert d.triggered and d.reason == "mention"


def test_reply_to_bot_triggers():
    d = make_detector().evaluate(
        text="چرا؟ بیشتر توضیح بده", is_reply_to_bot=True, chat_type="supergroup"
    )
    assert d.triggered and d.reason == "reply"


def test_ask_command_with_argument():
    d = make_detector().evaluate(
        text="/ask تفاوت TCP و UDP چیه", is_reply_to_bot=False, chat_type="supergroup",
        command="/ask",
    )
    assert d.triggered and d.reason == "command"
    assert d.cleaned_text == "تفاوت TCP و UDP چیه"


def test_non_trigger_command_ignored():
    d = make_detector().evaluate(
        text="/help", is_reply_to_bot=False, chat_type="supergroup", command="/help"
    )
    assert not d.triggered


def test_private_chat_always_triggers():
    d = make_detector().evaluate(
        text="سلام ربات", is_reply_to_bot=False, chat_type="private"
    )
    assert d.triggered and d.reason == "private"


def test_group_message_without_trigger_ignored():
    d = make_detector().evaluate(
        text="سلام بچه‌ها امروز هوا خوبه", is_reply_to_bot=False, chat_type="supergroup"
    )
    assert not d.triggered


def test_empty_and_none_text():
    d = make_detector().evaluate(text=None, is_reply_to_bot=False, chat_type="supergroup")
    assert not d.triggered
    d2 = make_detector().evaluate(text="", is_reply_to_bot=True, chat_type="private")
    assert not d2.triggered  # nothing to respond to


def test_sticker_only_in_private_no_crash():
    d = make_detector().evaluate(
        text="", is_reply_to_bot=False, chat_type="private"
    )
    assert not d.triggered
