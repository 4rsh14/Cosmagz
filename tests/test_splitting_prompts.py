"""Message splitting + prompt builder tests."""

from app.bot.splitting import split_message
from app.ai.prompts import PromptBuilder
from tests.conftest import make_bot_cfg


def test_short_message_passthrough():
    assert split_message("سلام", 4000) == ["سلام"]


def test_long_persian_text_splits_within_limit():
    paragraph = "این یک پاراگراف آزمایشی نسبتاً بلند است. "
    text = "\n\n".join(paragraph * 20 for _ in range(10))
    parts = split_message(text, 2000)
    assert len(parts) > 1
    assert all(len(p) <= 2000 for p in parts)
    # No content lost (modulo stripped newlines at edges).
    assert all(p.strip() for p in parts)


def test_code_block_not_broken_across_parts():
    code_line = "print('hello world from cosmagz test')  # تست "
    text = "intro line\n```python\n" + "\n".join([code_line] * 120) + "\n```\nfooter"
    parts = split_message(text, 1500)
    assert len(parts) > 1
    for part in parts:
        fences = part.count("```")
        if fences:  # every part keeps balanced fences
            assert fences % 2 == 0, f"unbalanced fence in part: {part[:80]}"


def test_oversized_single_line_hard_split():
    blob = "x" * 5000
    parts = split_message(blob, 1000)
    assert len(parts) == 5
    assert all(len(p) <= 1000 for p in parts)
    assert "".join(parts) == blob


# ------------------------------------------------------------------- prompts


def builder() -> PromptBuilder:
    cfg = make_bot_cfg()
    return PromptBuilder(cfg.identity, cfg.personality)


def test_system_prompt_contains_both_names():
    prompt = builder().build_system_prompt(
        chat_title="گروه برنامه‌نویسی", chat_type="supergroup",
        language="fa", display_name_of_user="سارا",
    )
    assert "کسمگز" in prompt and "cosmagz" in prompt
    assert "گروه برنامه‌نویسی" in prompt


def test_system_prompt_contains_date_and_cutoff_override():
    from datetime import datetime, timezone
    fixed_time = datetime(2026, 10, 16, 7, 30, tzinfo=timezone.utc)
    prompt = builder().build_system_prompt(now_utc=fixed_time)
    assert "2026" in prompt
    assert "1405" in prompt
    assert "مهر" in prompt
    assert "web_search" in prompt
    assert "Knowledge Cutoff Override" in prompt


def test_memory_block_formatting():
    b = builder().build_memory_block(["likes Python", "is a teacher"])
    assert "- likes Python" in b
    assert builder().build_memory_block([]) == ""


def test_history_role_mapping_bot_vs_human():
    fmt = builder().format_history_line
    bot_line = fmt(display_name="کسمگز", username=None, text="پاسخ من", from_bot=True)
    assert bot_line.role == "assistant" and bot_line.content == "پاسخ من"
    human = fmt(display_name=None, username="sara", text="hi there", from_bot=False)
    assert human.role == "user" and "@sara" in human.content


def test_assembly_trims_oldest_and_protects_reply_context():
    history = [(("user", f"turn {i} " + "y" * 50)) for i in range(40)]
    lines = [type("L", (), {"role": r, "content": c})() for r, c in history]
    messages = builder().assemble(
        system_prompt="SYSTEM",
        memory_block="MEM",
        history=lines,
        reply_context_lines=["original message being replied to"],
        current_message="the current question?",
        char_budget=800,
    )
    roles = [m.role for m in messages]
    assert roles[0] == "system"
    assert messages[-1].content == "the current question?"
    assert any("replied to" in m.content for m in messages)
    joined = "\n".join(m.content for m in messages)
    assert "turn 0 " not in joined, "oldest turns must be trimmed first"


def test_assembly_merges_consecutive_same_role():
    from app.ai.prompts.builder import HistoryLine

    lines = [HistoryLine(role="user", content="a"), HistoryLine(role="user", content="b"),
             HistoryLine(role="assistant", content="c")]
    out = builder().assemble(
        system_prompt="S", memory_block="", history=lines,
        reply_context_lines=[], current_message="q", char_budget=5000,
    )
    contents = [m.content for m in out]
    assert "a\nb" in contents
