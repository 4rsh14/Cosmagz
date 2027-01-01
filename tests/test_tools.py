"""Tests for tools and automatic tool calling integration."""

import pytest
from app.tools.calculator import CalculatorTool
from app.tools.prices import IranPriceTool, CryptoPriceTool
from app.tools.weather import WeatherTool
from app.tools.wiki import WikiTool
from app.tools.search import WebSearchTool
from app.tools.base import ToolRegistry


@pytest.mark.asyncio
async def test_calculator_tool_evaluation():
    calc = CalculatorTool()
    res = await calc.execute(arguments={"expression": "(5 + 3) * 2"})
    assert res.success is True
    assert "16" in res.content

    res_func = await calc.execute(arguments={"expression": "sqrt(16) + 4"})
    assert res_func.success is True
    assert "8" in res_func.content

    res_invalid = await calc.execute(arguments={"expression": "__import__('os')"})
    assert res_invalid.success is False


@pytest.mark.asyncio
async def test_tool_registry():
    registry = ToolRegistry()
    registry.register(CalculatorTool())
    registry.register(IranPriceTool())
    registry.register(CryptoPriceTool())
    registry.register(WeatherTool())
    registry.register(WikiTool())
    registry.register(WebSearchTool())

    schemas = registry.list_schemas()
    schema_names = [s.name for s in schemas]
    assert "calculator" in schema_names
    assert "iran_price" in schema_names
    assert "crypto_price" in schema_names
    assert "weather" in schema_names
    assert "wikipedia" in schema_names
    assert "web_search" in schema_names


@pytest.mark.asyncio
async def test_create_tool_client():
    from app.tools.base import DEFAULT_TOOL_LIMITS, create_tool_client
    import httpx

    client = create_tool_client(proxy_url="socks5://127.0.0.1:9050", timeout=10.0)
    assert isinstance(client, httpx.AsyncClient)
    transport = getattr(client, "_transport", None)
    pool = getattr(transport, "_pool", None)
    if pool is not None:
        assert getattr(pool, "_max_keepalive_connections", None) == DEFAULT_TOOL_LIMITS.max_keepalive_connections
        assert getattr(pool, "_max_connections", None) == DEFAULT_TOOL_LIMITS.max_connections
    assert client.timeout.connect == 5.0
    await client.aclose()


@pytest.mark.asyncio
async def test_search_backends_httpx_configuration():
    from app.tools.search import DuckDuckGoBackend, SearXNGBackend, TavilyBackend, TinyFishBackend

    ddg = DuckDuckGoBackend(proxy_url="socks5://127.0.0.1:1080", timeout_seconds=8.0)
    client_ddg = await ddg._get_client()
    pool_ddg = getattr(getattr(client_ddg, "_transport", None), "_pool", None)
    if pool_ddg is not None:
        assert getattr(pool_ddg, "_max_keepalive_connections", None) == 20
        assert getattr(pool_ddg, "_max_connections", None) == 50
    await ddg.aclose()

    searx = SearXNGBackend(base_url="https://searx.example.com", proxy_url="http://127.0.0.1:8080")
    client_searx = await searx._get_client()
    pool_searx = getattr(getattr(client_searx, "_transport", None), "_pool", None)
    if pool_searx is not None:
        assert getattr(pool_searx, "_max_keepalive_connections", None) == 20
        assert getattr(pool_searx, "_max_connections", None) == 50
    await searx.aclose()

    tavily = TavilyBackend(api_key="tvly-test", proxy_url="http://127.0.0.1:8080")
    client_tavily = await tavily._get_client()
    pool_tavily = getattr(getattr(client_tavily, "_transport", None), "_pool", None)
    if pool_tavily is not None:
        assert getattr(pool_tavily, "_max_keepalive_connections", None) == 20
        assert getattr(pool_tavily, "_max_connections", None) == 50
    await tavily.aclose()

    tiny = TinyFishBackend(api_key="tf-test", proxy_url="socks5://127.0.0.1:1080")
    client_tiny = await tiny._get_client()
    pool_tiny = getattr(getattr(client_tiny, "_transport", None), "_pool", None)
    if pool_tiny is not None:
        assert getattr(pool_tiny, "_max_keepalive_connections", None) == 20
        assert getattr(pool_tiny, "_max_connections", None) == 50
    await tiny.aclose()


@pytest.mark.asyncio
async def test_tool_registry_close_all_lifecycle():
    from app.tools.base import ToolRegistry
    from app.tools.search import WebSearchTool

    registry = ToolRegistry()
    search_tool = WebSearchTool()
    registry.register(search_tool)
    await registry.close_all()
    assert len(registry.list_schemas()) == 0
