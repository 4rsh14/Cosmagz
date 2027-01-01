"""Tests for text utilities including thinking blocks removal and normalization."""

from app.utils.text import (
    contains_trigger_word,
    detect_language,
    estimate_tokens,
    extract_details_and_thinking,
    format_display_name,
    normalize_for_matching,
    strip_thinking_blocks,
)


def test_normalize_folds_arabic_and_digits():

    raw = "يَكْتُبُ ١٢٣ کسم‌گز"
    norm = normalize_for_matching(raw)
    assert "ی" in norm
    assert "123" in norm
    assert "کسمگز" in norm


def test_contains_trigger_word_matches_anywhere():
    names = ["cosmagz", "کسمگز"]
    assert contains_trigger_word("کسمگز چطوری؟", names)
    assert contains_trigger_word("کسم‌گز چطوری", names)
    assert contains_trigger_word("cosmagz how are you", names)
    assert contains_trigger_word("سلام کسمگز، چطوری؟", names)
    assert contains_trigger_word("Hey cosmagz tell me a joke", names)


def test_contains_trigger_word_no_false_substring_match():
    names = ["کسمگز"]
    assert not contains_trigger_word("یک کسمگزی دیگر", names)


def test_detect_language_persian_vs_english():
    assert detect_language("سلام، حال شما چطوره؟") == "fa"
    assert detect_language("Hello, how are you today?") == "en"
    assert detect_language("12345 !!!") == "en"


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello") >= 1
    assert estimate_tokens("یک متن فارسی نسبتاً طولانی برای تست توکن‌ها") > 5


def test_format_display_name():
    assert format_display_name("John", "Doe") == "John Doe"
    assert format_display_name("John", None) == "John"
    assert format_display_name(None, "Doe") == "Doe"
    assert format_display_name(None, None) is None
    assert format_display_name("", "  ", fallback="کاربر") == "کاربر"
    assert format_display_name("Ali", "Reza", fallback="User") == "Ali Reza"


def test_strip_thinking_blocks_basic():

    text = "<think>Let me reason about this...</think>The answer is 42."
    assert strip_thinking_blocks(text) == "The answer is 42."


def test_strip_thinking_blocks_multiline():
    text = "<thinking>\nStep 1: analyze\nStep 2: compute\n</thinking>\nResult: OK"
    assert strip_thinking_blocks(text) == "Result: OK"


def test_strip_thinking_blocks_case_insensitive():
    text = "<THINK>hidden</THINK>visible"
    assert strip_thinking_blocks(text) == "visible"


def test_strip_thinking_blocks_with_attributes():
    text = '<think class="thought-process" id="1">hidden</think>visible output'
    assert strip_thinking_blocks(text) == "visible output"


def test_strip_thinking_blocks_reasoning_tag():
    text = "<reasoning>internal chain</reasoning>Final answer here."
    assert strip_thinking_blocks(text) == "Final answer here."


def test_strip_thinking_blocks_thought_tag():
    text = "<thought>internal thought</thought>Direct response"
    assert strip_thinking_blocks(text) == "Direct response"


def test_strip_thinking_blocks_unclosed_tag():
    text = "Some answer<think>truncated reasoning that never closes"
    assert strip_thinking_blocks(text) == "Some answer"


def test_strip_thinking_blocks_no_tags_passthrough():
    text = "Normal response without any thinking blocks."
    assert strip_thinking_blocks(text) == text


def test_strip_thinking_blocks_empty_and_none():
    assert strip_thinking_blocks("") == ""
    assert strip_thinking_blocks(None) is None  # type: ignore[arg-type]


def test_strip_thinking_blocks_only_thinking_returns_empty():
    text = "<think>only reasoning content here</think>"
    assert strip_thinking_blocks(text) == ""


def test_strip_thinking_blocks_preserves_user_content_with_angle_brackets():
    """HTML-like content that is NOT a thinking tag must be preserved."""
    text = "Use <code>print()</code> to output."
    assert strip_thinking_blocks(text) == text


def test_strip_thinking_blocks_multiple_blocks():
    text = "<think>a</think>Hello<thinking>b</thinking> World"
    assert strip_thinking_blocks(text) == "Hello World"


def test_extract_returns_clean_and_thinking():
    text = "<think>Let me reason...</think>The answer is 42."
    clean, extracted = extract_details_and_thinking(text)
    assert clean == "The answer is 42."
    assert extracted is not None
    assert "<think>" in extracted
    assert "Let me reason..." in extracted


def test_extract_no_blocks_returns_none():
    text = "Normal response without any thinking blocks."
    clean, extracted = extract_details_and_thinking(text)
    assert clean == text
    assert extracted is None


def test_extract_empty_and_none():
    assert extract_details_and_thinking("") == ("", None)
    assert extract_details_and_thinking(None) == (None, None)  # type: ignore[arg-type]


def test_extract_multiple_blocks_concatenated():
    text = "<think>a</think>Hello<thinking>b</thinking> World"
    clean, extracted = extract_details_and_thinking(text)
    assert clean == "Hello World"
    assert extracted is not None
    assert "<think>a</think>" in extracted
    assert "<thinking>b</thinking>" in extracted


def test_extract_details_metadata():
    text = "Answer here.<details><summary>Meta</summary><pre>Response ID: abc</pre></details>"
    clean, extracted = extract_details_and_thinking(text)
    assert clean == "Answer here."
    assert extracted is not None
    assert "Response ID: abc" in extracted


def test_extract_unclosed_tag():
    text = "Some answer<think>truncated reasoning that never closes"
    clean, extracted = extract_details_and_thinking(text)
    assert clean == "Some answer"
    assert extracted is not None
    assert "truncated reasoning" in extracted


def test_extract_preserves_non_thinking_angle_brackets():
    text = "Use <code>print()</code> to output."
    clean, extracted = extract_details_and_thinking(text)
    assert clean == text
    assert extracted is None


def test_extract_matches_strip_output():
    cases = [
        "<think>hidden</think>visible",
        "<THINK>hidden</THINK>visible",
        "<thinking>\nStep 1\n</thinking>\nResult: OK",
        '<think class="x">h</think>out',
        "No blocks at all",
        "",
        "<think>only thinking</think>",
        "A<think>B</think>C<thinking>D</thinking>E",
    ]
    for text in cases:
        clean, _ = extract_details_and_thinking(text)
        assert clean == strip_thinking_blocks(text), f"Mismatch for: {text!r}"


def test_extract_reaction_emoji_tags():
    from app.utils.text import extract_reaction_emoji

    # Standard <reaction> tag
    text = "این یک جواب عالی است.\n<reaction>🔥</reaction>"
    clean, emoji = extract_reaction_emoji(text)
    assert clean == "این یک جواب عالی است."
    assert emoji == "🔥"

    # <react> tag
    text = "خیلی ممنون!\n<react>❤️</react>"
    clean, emoji = extract_reaction_emoji(text)
    assert clean == "خیلی ممنون!"
    assert emoji == "❤️"

    # [reaction: ...] tag
    text = "پاسخ محاسباتی\n[reaction: ⚡]"
    clean, emoji = extract_reaction_emoji(text)
    assert clean == "پاسخ محاسباتی"
    assert emoji == "⚡"

    # No tag
    text = "پاسخ بدون هیچ تگ واکنشی"
    clean, emoji = extract_reaction_emoji(text)
    assert clean == "پاسخ بدون هیچ تگ واکنشی"
    assert emoji is None


def test_sanitize_reaction_emoji():
    from app.utils.text import sanitize_reaction_emoji

    assert sanitize_reaction_emoji("🔥") == "🔥"
    assert sanitize_reaction_emoji("❤️‍🔥") == "❤️‍🔥"
    assert sanitize_reaction_emoji("🚀") == "🔥"  # mapped
    assert sanitize_reaction_emoji("✨") == "🤩"  # mapped
    assert sanitize_reaction_emoji("not an emoji") is None
    assert sanitize_reaction_emoji(None) is None


def test_select_contextual_reaction():
    from app.utils.text import select_contextual_reaction

    assert select_contextual_reaction("خیلی خنده دار بود ههههه", "اره دمت گرم") == "😂"
    assert select_contextual_reaction("تولدت مبارک رفیق", "ممنون تبریک میگم") == "🎉"
    assert select_contextual_reaction("یک اسکریپت پایتون بنویس", "def hello(): pass") == "⚡"
    assert select_contextual_reaction("عاشقتم خیلی گلی", "قربونت فدات شم") == "❤️"
    assert select_contextual_reaction("سگم مرده خیلی ناراحتم", "تسلیت میگم خیلی غم‌انگیزه") == "💔"
    assert select_contextual_reaction("چشم الان کار رو انجام میدم", "اطاعت شد") == "🫡"
    assert select_contextual_reaction("نظرت راجع به این موضوع چیه؟", "باید بررسی کنیم شاید بشه") == "🤔"


def test_markdown_v2_converter_single_asterisk_bold():
    from app.utils.markdown_v2 import MarkdownV2Converter, strip_markdown_v2

    # Single asterisk bold (user scenario: *کنار* موضوع)
    raw = "مدل گاهی برا بولد کردن متن *کنار* موضوع می‌زاره"
    converted = MarkdownV2Converter.convert(raw)
    assert "*کنار*" in converted
    assert "_کنار_" not in converted

    # Both single and double asterisks become Telegram MarkdownV2 bold (*text*)
    raw2 = "**عنوان دو ستاره** و *عنوان تک ستاره:* توضیحات"
    converted2 = MarkdownV2Converter.convert(raw2)
    assert "*عنوان دو ستاره*" in converted2
    assert "*عنوان تک ستاره:*" in converted2

    # Math and standalone asterisks are escaped and not bolded
    raw3 = "2 * 3 = 6 و 4 * 5 = 20"
    converted3 = MarkdownV2Converter.convert(raw3)
    assert r"2 \* 3 \= 6" in converted3
    assert r"4 \* 5 \= 20" in converted3

    # List items with asterisk bullets are converted to bullets, not bold
    raw4 = "* آیتم اول\n  * آیتم دوم\n- *عنوان آیتم:* توضیحات"
    converted4 = MarkdownV2Converter.convert(raw4)
    assert "• آیتم اول" in converted4
    assert "  • آیتم دوم" in converted4
    assert "• *عنوان آیتم:* توضیحات" in converted4

    # Italic with underscore remains italic (_text_)
    raw5 = "این _متن کج_ است."
    converted5 = MarkdownV2Converter.convert(raw5)
    assert "_متن کج_" in converted5

    # Stripping MarkdownV2 produces clean plain text
    assert strip_markdown_v2(converted) == "مدل گاهی برا بولد کردن متن کنار موضوع می‌زاره"
    assert strip_markdown_v2(converted2) == "عنوان دو ستاره و عنوان تک ستاره: توضیحات"

