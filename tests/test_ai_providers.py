"""AI provider tests with httpx.MockTransport — no network access needed."""

import json

import httpx
import pytest

from app.ai.providers import GeminiProvider, OpenAICompatibleProvider, build_provider
from app.ai.providers.base import ChatMessage, GenerateOptions, GenerationResult
from app.ai.router import ModelRouter
from app.ai.service import AIService
from app.config.app_config import PlanDefinition, RateLimitConfig, ProviderConfig
from app.exceptions import (
    ConfigurationError,
    EmptyResponseError,
    InvalidProviderResponseError,
    ModelUnavailableError,
    ProviderError,
    ProviderTimeoutError,
)
from app.ai.prompts import PromptBuilder
from tests.conftest import make_bot_cfg, make_plans


def openai_with_transport(handler) -> OpenAICompatibleProvider:
    provider = OpenAICompatibleProvider("test", "http://fake.local/v1")
    provider._client = httpx.AsyncClient(
        base_url="http://fake.local/v1", transport=httpx.MockTransport(handler)
    )
    return provider


def gemini_with_transport(handler) -> GeminiProvider:
    provider = GeminiProvider("gem", api_key="k", base_url="http://g.local/v1beta")
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://g.local/v1beta"
    )
    return provider


def ok_openai_body():
    return {
        "choices": [{"message": {"role": "assistant", "content": "سلام! پاسخ من این است."}}],
        "usage": {"prompt_tokens": 21, "completion_tokens": 9},
        "model": "gpt-x",
    }


@pytest.mark.asyncio
async def test_openai_success_parses_content_and_tokens():
    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["messages"][0]["role"] == "system"
        return httpx.Response(200, json=ok_openai_body())

    result = await openai_with_transport(handler).generate(
        [ChatMessage(role="system", content="sys"),
         ChatMessage(role="user", content="hi")],
        GenerateOptions(model="m", max_output_tokens=10),
    )
    assert result.content.startswith("سلام")
    assert (result.tokens_in, result.tokens_out) == (21, 9)


@pytest.mark.asyncio
async def test_openai_404_maps_to_model_unavailable():
    async def handler(request):
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    p = openai_with_transport(handler)
    with pytest.raises(ModelUnavailableError):
        await p.generate([ChatMessage(role="user", content="x")], GenerateOptions(model="nope"))


@pytest.mark.asyncio
async def test_openai_timeout_raises_domain_error():
    async def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(ProviderTimeoutError):
        await openai_with_transport(handler).generate(
            [ChatMessage(role="user", content="x")], GenerateOptions(model="m")
        )


@pytest.mark.asyncio
async def test_openai_garbage_body_is_invalid_response():
    async def handler(request):
        return httpx.Response(200, text="<html>not json</html>")

    with pytest.raises(InvalidProviderResponseError):
        await openai_with_transport(handler).generate(
            [ChatMessage(role="user", content="x")], GenerateOptions(model="m")
        )


@pytest.mark.asyncio
async def test_openai_empty_choice_is_empty_response():
    async def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})

    with pytest.raises(EmptyResponseError):
        await openai_with_transport(handler).generate(
            [ChatMessage(role="user", content="x")], GenerateOptions(model="m")
        )


@pytest.mark.asyncio
async def test_openai_auth_error_is_provider_error():
    async def handler(request):
        return httpx.Response(401, text="unauthorized")

    with pytest.raises(ProviderError):
        await openai_with_transport(handler).generate(
            [ChatMessage(role="user", content="x")], GenerateOptions(model="m")
        )


@pytest.mark.asyncio
async def test_openai_prompt_feedback_returns_polite_refusal():
    async def handler(request):
        return httpx.Response(
            200,
            json={
                "response": {
                    "promptFeedback": {
                        "blockReason": "PROHIBITED_CONTENT",
                        "blockReasonMessage": "Prohibited content detected",
                    }
                }
            },
        )

    result = await openai_with_transport(handler).generate(
        [ChatMessage(role="user", content="x")], GenerateOptions(model="m")
    )
    assert "فیلترهای ایمنی" in result.content
    assert result.tool_calls is None


@pytest.mark.asyncio
async def test_openai_upstream_error_in_200_raises_provider_error():
    async def handler(request):
        return httpx.Response(200, json={"error": {"message": "upstream model overloaded"}})

    with pytest.raises(ProviderError) as exc_info:
        await openai_with_transport(handler).generate(
            [ChatMessage(role="user", content="x")], GenerateOptions(model="m")
        )
    assert "upstream model overloaded" in str(exc_info.value)


@pytest.mark.asyncio
async def test_gemini_success_with_system_instruction():
    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "پاسخ گمینی"}], "role": "model"}}],
            "usageMetadata": {"promptTokenCount": 33, "candidatesTokenCount": 12},
        })

    result = await gemini_with_transport(handler).generate(
        [
            ChatMessage(role="system", content="be nice"),
            ChatMessage(role="user", content="salam"),
            ChatMessage(role="assistant", content="hi there"),
            ChatMessage(role="user", content="how are you"),
        ],
        GenerateOptions(model="gemini-2.0-flash"),
    )
    assert "models/gemini-2.0-flash:generateContent" in captured["url"]
    assert captured["body"]["systemInstruction"]["parts"][0]["text"] == "be nice"
    roles = [c["role"] for c in captured["body"]["contents"]]
    assert roles == ["user", "model", "user"]
    assert result.tokens_in == 33 and result.tokens_out == 12
    assert result.content == "پاسخ گمینی"


@pytest.mark.asyncio
async def test_gemini_blocked_prompt_raises_provider_error():
    async def handler(request):
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

    with pytest.raises(ProviderError):
        await gemini_with_transport(handler).generate(
            [ChatMessage(role="user", content="x")], GenerateOptions(model="g")
        )


@pytest.mark.asyncio
async def test_router_routes_plans_to_provider_and_model():
    settings = _settings_for_builder()
    plans = make_plans()
    router = ModelRouter(make_bot_cfg(), plans, settings)

    class AnyProvider:
        name = "any"

        async def generate(self, messages, options):  # pragma: no cover
            raise NotImplementedError

    router.register("fake", AnyProvider())

    free_provider, free_model = router.route_for_plan(plans.get_plan("FREE"))
    assert free_model == "fake-free-model"
    assert isinstance(free_provider, AnyProvider)

    ultra_provider, ultra_model = router.route_for_plan(plans.get_plan("ULTRA"))
    assert ultra_model == "fake-ultra-model"


def test_missing_model_configuration_error(settings):
    plans = make_plans()
    bad_plan = PlanDefinition(tier="X", provider="fake", model=None)
    plans.tiers["X"] = bad_plan
    settings_no_default = settings.model_copy(update={"default_model": None})
    router = ModelRouter(make_bot_cfg(), plans, settings_no_default)

    from tests.helpers import FakeProvider

    router.register("fake", FakeProvider())
    with pytest.raises(ConfigurationError):
        router.route_for_plan(bad_plan)


def test_build_provider_requires_base_url(bot_cfg):
    cfg = ProviderConfig(name="broken", type="openai_compatible", base_url=None)
    with pytest.raises(ConfigurationError):
        build_provider(cfg, settings=_settings_for_builder())


def test_openai_compatible_provider_proxy_url_passed(monkeypatch):
    captured_kwargs = {}
    orig_init = httpx.AsyncClient.__init__

    def mock_init(self, *args, **kwargs):
        captured_kwargs.update(kwargs)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", mock_init)
    provider = OpenAICompatibleProvider("test", "http://fake.local/v1", proxy_url="socks5://127.0.0.1:1080")
    assert captured_kwargs.get("proxy") == "socks5://127.0.0.1:1080"
    assert captured_kwargs.get("limits") is not None
    assert captured_kwargs["limits"].max_keepalive_connections == 20
    assert captured_kwargs["limits"].max_connections == 50


def test_gemini_provider_proxy_url_passed(monkeypatch):
    captured_kwargs = {}
    orig_init = httpx.AsyncClient.__init__

    def mock_init(self, *args, **kwargs):
        captured_kwargs.update(kwargs)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", mock_init)
    provider = GeminiProvider("gem", api_key="k", proxy_url="socks5://127.0.0.1:1080")
    assert captured_kwargs.get("proxy") == "socks5://127.0.0.1:1080"
    assert captured_kwargs.get("limits") is not None
    assert captured_kwargs["limits"].max_keepalive_connections == 20
    assert captured_kwargs["limits"].max_connections == 50


def test_build_provider_uses_cfg_proxy_url(monkeypatch):
    captured_kwargs = {}
    orig_init = httpx.AsyncClient.__init__

    def mock_init(self, *args, **kwargs):
        captured_kwargs.update(kwargs)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", mock_init)
    settings = _settings_for_builder()
    settings.llm_proxy_url = "http://global-proxy:8080"

    # When cfg has explicit proxy_url, it should take precedence over settings
    cfg_openai = ProviderConfig(
        name="test_openai",
        type="openai_compatible",
        base_url="http://fake.local/v1",
        proxy_url="http://cfg-proxy:9090",
    )
    provider_openai = build_provider(cfg_openai, settings=settings)
    assert isinstance(provider_openai, OpenAICompatibleProvider)
    assert captured_kwargs.get("proxy") == "http://cfg-proxy:9090"

    cfg_gemini = ProviderConfig(
        name="test_gemini",
        type="gemini",
        api_key="gem-key",
        proxy_url="http://cfg-gemini-proxy:9090",
    )
    provider_gemini = build_provider(cfg_gemini, settings=settings)
    assert isinstance(provider_gemini, GeminiProvider)
    assert captured_kwargs.get("proxy") == "http://cfg-gemini-proxy:9090"


def test_build_provider_uses_settings_llm_proxy_url(monkeypatch):
    captured_kwargs = {}
    orig_init = httpx.AsyncClient.__init__

    def mock_init(self, *args, **kwargs):
        captured_kwargs.update(kwargs)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", mock_init)
    settings = _settings_for_builder()
    settings.llm_proxy_url = "http://global-proxy:8080"

    # When cfg has no proxy_url, settings.llm_proxy_url should be used
    cfg_openai = ProviderConfig(
        name="test_openai",
        type="openai_compatible",
        base_url="http://fake.local/v1",
        proxy_url=None,
    )
    provider_openai = build_provider(cfg_openai, settings=settings)
    assert isinstance(provider_openai, OpenAICompatibleProvider)
    assert captured_kwargs.get("proxy") == "http://global-proxy:8080"

    cfg_gemini = ProviderConfig(
        name="test_gemini",
        type="gemini",
        api_key="gem-key",
        proxy_url=None,
    )
    provider_gemini = build_provider(cfg_gemini, settings=settings)
    assert isinstance(provider_gemini, GeminiProvider)
    assert captured_kwargs.get("proxy") == "http://global-proxy:8080"


def _settings_for_builder():
    from app.config.settings import Settings

    return Settings(
        _env_file=None,
        telegram_bot_token="t",
        database_url="sqlite+aiosqlite://",
        llm_provider="local",
        default_model="m",
    )


@pytest.mark.asyncio
async def test_ai_service_clamps_input_budget(db, bot_cfg, settings):
    from tests.helpers import FakeProvider

    provider = FakeProvider()
    builder = PromptBuilder(bot_cfg.identity, bot_cfg.personality)
    service = AIService(
        _static_router(provider), builder, settings, bot_cfg, sessionmaker=db
    )
    tiny_plan = PlanDefinition(
        tier="TINY", monthly_message_limit=None, daily_message_limit=None,
        max_context_messages=10, max_memory_items=5, max_input_tokens=40,
        max_output_tokens=50, provider="fake", model="m",
        rate_limit=RateLimitConfig(),
    )
    messages = [ChatMessage(role="system", content="sys prompt")]
    messages += [ChatMessage(role="user", content=f"user turn {i} " + "w" * 60) for i in range(20)]
    messages.append(ChatMessage(role="user", content="current question"))

    await service.complete(plan=tiny_plan, messages=messages)
    sent = provider.last_messages
    assert sent[0].content == "sys prompt"
    assert sent[-1].content == "current question"
    assert len(sent) < len(messages)


class _static_router:
    """Router double returning one fixed provider."""

    def __init__(self, provider) -> None:
        self.provider = provider

    def route_for_plan(self, plan, user_telegram_id: int | None = None):
        return self.provider, plan.model or "m"

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_ai_service_writes_request_log_rows(db, bot_cfg, settings):
    from sqlalchemy import select

    from app.database.models import RequestLog
    from app.ai.providers.base import ChatMessage
    from tests.helpers import FakeProvider

    provider = FakeProvider()
    service = AIService(
        _static_router(provider), PromptBuilder(bot_cfg.identity, bot_cfg.personality),
        settings, bot_cfg, sessionmaker=db,
    )
    plan = make_plans().get_plan("PRO")

    await service.complete(plan=plan, messages=[ChatMessage(role="user", content="q")],
                           user_telegram_id=42, chat_id=-100)

    provider.behavior = "fail"
    with pytest.raises(ProviderError):
        await service.complete(plan=plan, messages=[ChatMessage(role="user", content="q")],
                               user_telegram_id=42, chat_id=-100)

    async with db() as session:
        rows = list((await session.execute(select(RequestLog))).scalars().all())
    assert len(rows) == 2
    assert rows[0].success is True and rows[0].tokens_out == 7
    assert rows[1].success is False and rows[1].error


@pytest.mark.asyncio
async def test_ai_service_tool_calling_flow(bot_cfg, settings):
    from app.tools.base import Tool, ToolResult, ToolSchema, ToolRegistry
    from app.ai.providers.base import ToolCall

    class MockPriceTool(Tool):
        @property
        def schema(self) -> ToolSchema:
            return ToolSchema(name="iran_price", description="Get prices", parameters={"type": "object"})

        async def execute(self, *, arguments, user_telegram_id=None, chat_id=None):
            return ToolResult(success=True, content="دلار: 90,000 تومان (+0.5%)")

    tools = ToolRegistry()
    tools.register(MockPriceTool())

    class ToolCallingFakeProvider:
        name = "fake_tool_provider"

        def __init__(self):
            self.calls = 0

        async def generate(self, messages, options):
            self.calls += 1
            if self.calls == 1:
                assert options.tools is not None
                return GenerationResult(
                    content="",
                    provider="fake_tool_provider",
                    model=options.model,
                    tokens_in=10,
                    tokens_out=5,
                    latency_ms=50,
                    tool_calls=[ToolCall(id="call_1", name="iran_price", arguments={"items": ["dollar"]})],
                )
            else:
                # Second call receives tool results in messages
                tool_msg = next((m for m in messages if m.role == "tool"), None)
                assert tool_msg is not None
                assert "90,000" in tool_msg.content
                return GenerationResult(
                    content="قیمت دلار در حال حاضر ۹۰ هزار تومان است.",
                    provider="fake_tool_provider",
                    model=options.model,
                    tokens_in=25,
                    tokens_out=15,
                    latency_ms=70,
                )

    provider = ToolCallingFakeProvider()
    builder = PromptBuilder(bot_cfg.identity, bot_cfg.personality)
    service = AIService(_static_router(provider), builder, settings, bot_cfg, sessionmaker=None, tools=tools)

    plan = make_plans().get_plan("PRO")
    messages = [ChatMessage(role="user", content="قیمت دلار چنده؟")]
    res = await service.complete(plan=plan, messages=messages)

    assert provider.calls == 2
    assert "۹۰ هزار تومان" in res.content
    assert res.tokens_in == 35
    assert res.tokens_out == 20


@pytest.mark.asyncio
async def test_key_pool_round_robin_and_rate_limiting():
    from app.ai.key_pool import KeyPool

    pool = KeyPool("test", "k1, k2, k3", default_cooldown_seconds=60.0)
    assert pool.has_keys is True
    assert pool.total_keys == 3
    assert pool.all_keys == ["k1", "k2", "k3"]

    assert await pool.get_next_key() == "k1"
    assert await pool.get_next_key() == "k2"
    assert await pool.get_next_key() == "k3"
    assert await pool.get_next_key() == "k1"

    # Mark k2 rate limited
    await pool.mark_rate_limited("k2")
    # k2 is skipped
    assert await pool.get_next_key() == "k3"
    assert await pool.get_next_key() == "k1"
    assert await pool.get_next_key() == "k3"

    # Mark k1 and k3 invalid
    await pool.mark_invalid("k1")
    await pool.mark_invalid("k3")

    # Only k2 is left, but it's in cooldown
    with pytest.raises(ProviderError, match="cooldown"):
        await pool.get_next_key()

    # Mark k2 invalid as well
    await pool.mark_invalid("k2")
    with pytest.raises(ProviderError, match="disabled"):
        await pool.get_next_key()


@pytest.mark.asyncio
async def test_openai_provider_multi_key_rotation():
    seen_auth_headers = []

    async def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization")
        seen_auth_headers.append(auth)
        if auth == "Bearer k1":
            return httpx.Response(429, headers={"Retry-After": "10"})
        if auth == "Bearer k2":
            return httpx.Response(401, text="unauthorized")
        return httpx.Response(200, json=ok_openai_body())

    p = OpenAICompatibleProvider("test", "http://fake.local/v1", api_keys=["k1", "k2", "k3"])
    p._client = httpx.AsyncClient(
        base_url="http://fake.local/v1", transport=httpx.MockTransport(handler)
    )

    # First call uses k1 -> 429
    with pytest.raises(ProviderError):
        await p.generate([ChatMessage(role="user", content="x")], GenerateOptions(model="m"))
    assert seen_auth_headers[-1] == "Bearer k1"

    # Second call uses k2 (k1 in cooldown) -> 401 (disabled)
    with pytest.raises(ProviderError):
        await p.generate([ChatMessage(role="user", content="x")], GenerateOptions(model="m"))
    assert seen_auth_headers[-1] == "Bearer k2"

    # Third call uses k3 -> 200 OK
    res = await p.generate([ChatMessage(role="user", content="x")], GenerateOptions(model="m"))
    assert seen_auth_headers[-1] == "Bearer k3"
    assert res.tokens_in == 21


@pytest.mark.asyncio
async def test_gemini_provider_multi_key_rotation():
    seen_api_keys = []

    async def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers.get("x-goog-api-key")
        seen_api_keys.append(key)
        if key == "gk1":
            return httpx.Response(429)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "پاسخ گمینی"}], "role": "model"}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        })

    p = GeminiProvider("gem", api_keys=["gk1", "gk2"], base_url="http://g.local/v1beta")
    p._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://g.local/v1beta"
    )

    # 1st call -> gk1 -> 429
    with pytest.raises(ProviderError):
        await p.generate([ChatMessage(role="user", content="x")], GenerateOptions(model="m"))
    assert seen_api_keys[-1] == "gk1"

    # 2nd call -> gk2 -> 200 OK
    res = await p.generate([ChatMessage(role="user", content="x")], GenerateOptions(model="m"))
    assert seen_api_keys[-1] == "gk2"
    assert res.content == "پاسخ گمینی"


