"""Iran market prices (TGJU) and crypto prices (CoinGecko) tools."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.tools.base import (
    DEFAULT_TOOL_HEADERS,
    DEFAULT_TOOL_LIMITS,
    DEFAULT_TOOL_TIMEOUT,
    Tool,
    ToolResult,
    ToolSchema,
)
from app.utils.cache import TTLCache
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

_TGJU_KEYS = {

    "dollar": "price_dollar_rl",
    "eur": "price_eur",
    "tether": "crypto-tether",
    "geram18": "geram18",
    "mesghal": "mesghal",
    "sekee": "sekee",      # سکه امامی
    "sekeb": "sekeb",      # سکه بهار آزادی
    "nim": "nim",          # نیم‌سکه
    "rob": "rob",          # ربع‌سکه
}
_FA_NAME = {
    "dollar": "دلار",
    "eur": "یورو",
    "tether": "تتر",
    "geram18": "طلای ۱۸ عیار",
    "mesghal": "مثقال طلا",
    "sekee": "سکه امامی",
    "sekeb": "سکه بهار آزادی",
    "nim": "نیم‌سکه",
    "rob": "ربع‌سکه",
}

_IRAN_ITEM_ALIASES: dict[str, list[str]] = {
    # Currencies
    "dollar": ["dollar"],
    "usd": ["dollar"],
    "دلار": ["dollar"],
    "eur": ["eur"],
    "euro": ["eur"],
    "یورو": ["eur"],
    "tether": ["tether"],
    "usdt": ["tether"],
    "تتر": ["tether"],
    # Gold & Coin basket (resolves all gold/coin rates)
    "gold": ["geram18", "mesghal", "sekee", "sekeb", "nim", "rob"],
    "طلا": ["geram18", "mesghal", "sekee", "sekeb", "nim", "rob"],
    "طلا و سکه": ["geram18", "mesghal", "sekee", "sekeb", "nim", "rob"],
    # Gold specific
    "geram18": ["geram18"],
    "18k": ["geram18"],
    "طلای ۱۸ عیار": ["geram18"],
    "طلای 18 عیار": ["geram18"],
    "طلای ۱۸": ["geram18"],
    "طلای 18": ["geram18"],
    "گرم طلا": ["geram18"],
    "mesghal": ["mesghal"],
    "مسقال": ["mesghal"],
    "مثقال": ["mesghal"],
    # Coins basket
    "coin": ["sekee", "sekeb", "nim", "rob"],
    "coins": ["sekee", "sekeb", "nim", "rob"],
    "سکه": ["sekee", "sekeb", "nim", "rob"],
    "سکه‌ها": ["sekee", "sekeb", "nim", "rob"],
    # Coin specific
    "sekee": ["sekee"],
    "سکه امامی": ["sekee"],
    "امامی": ["sekee"],
    "sekeb": ["sekeb"],
    "سکه بهار آزادی": ["sekeb"],
    "بهار آزادی": ["sekeb"],
    "بهار": ["sekeb"],
    "nim": ["nim"],
    "نیم": ["nim"],
    "نیم‌سکه": ["nim"],
    "نیم سکه": ["nim"],
    "rob": ["rob"],
    "ربع": ["rob"],
    "ربع‌سکه": ["rob"],
    "ربع سکه": ["rob"],
    "all": list(_TGJU_KEYS.keys()),
    "همه": list(_TGJU_KEYS.keys()),
    "بازار": list(_TGJU_KEYS.keys()),
}

_tgju_cache: dict[str, Any] = {"data": None, "ts": 0.0}
_tgju_lock = asyncio.Lock()
_crypto_cache = TTLCache(ttl_seconds=120.0, max_size=256)
_crypto_stale_cache: dict[str, Any] = {}
_crypto_lock = asyncio.Lock()

_COINS = {
    "btc": "bitcoin",
    "eth": "ethereum",
    "sol": "solana",
    "ton": "the-open-network",
    "doge": "dogecoin",
    "xrp": "ripple",
    "bnb": "binancecoin",
    "trx": "tron",
    "ada": "cardano",
    "link": "chainlink",
}

_CRYPTO_ALIASES: dict[str, list[str]] = {
    "btc": ["btc"],
    "bitcoin": ["btc"],
    "بیت کوین": ["btc"],
    "بیت‌کوین": ["btc"],
    "بیتکوین": ["btc"],
    "eth": ["eth"],
    "ethereum": ["eth"],
    "ether": ["eth"],
    "اتریوم": ["eth"],
    "sol": ["sol"],
    "solana": ["sol"],
    "سولانا": ["sol"],
    "ton": ["ton"],
    "toncoin": ["ton"],
    "تون": ["ton"],
    "تن": ["ton"],
    "doge": ["doge"],
    "dogecoin": ["doge"],
    "دوج": ["doge"],
    "دوج کوین": ["doge"],
    "دوج‌کوین": ["doge"],
    "xrp": ["xrp"],
    "ripple": ["xrp"],
    "ریپل": ["xrp"],
    "bnb": ["bnb"],
    "binance": ["bnb"],
    "binancecoin": ["bnb"],
    "بایننس": ["bnb"],
    "trx": ["trx"],
    "tron": ["trx"],
    "ترون": ["trx"],
    "ada": ["ada"],
    "cardano": ["ada"],
    "کاردانو": ["ada"],
    "link": ["link"],
    "chainlink": ["link"],
    "چین‌لینک": ["link"],
    "چین لینک": ["link"],
    "all": list(_COINS.keys()),
    "crypto": ["btc", "eth", "sol", "ton", "doge"],
    "کریپتو": ["btc", "eth", "sol", "ton", "doge"],
    "ارز دیجیتال": ["btc", "eth", "sol", "ton", "doge"],
}


class IranPriceTool(Tool):
    def __init__(self, *, proxy_url: str | None = None) -> None:
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="iran_price",
            description=(
                "Get live market prices in Iran (Tomans) from TGJU for: dollar, eur, tether, "
                "gold/طلا (geram18, mesghal), coins/سکه (sekee, sekeb, nim, rob). "
                "Returns current price in Tomans and daily change percentage."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of items (e.g. ['dollar', 'طلا', 'سکه', 'tether'])",
                    },
                },
                "required": ["items"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
    ) -> ToolResult:
        raw_items = arguments.get("items", [])
        if not raw_items:
            raw_items = ["dollar"]

        resolved_items: list[str] = []
        for i in raw_items:
            cleaned = str(i).lower().strip()
            targets = _IRAN_ITEM_ALIASES.get(cleaned, [cleaned] if cleaned in _TGJU_KEYS else [])
            for target in targets:
                if target in _TGJU_KEYS and target not in resolved_items:
                    resolved_items.append(target)

        if not resolved_items:
            resolved_items = ["dollar"]

        now = time.time()
        is_stale_data = False
        if _tgju_cache["data"] is None or now - _tgju_cache["ts"] > 180:
            async with _tgju_lock:
                if _tgju_cache["data"] is None or now - _tgju_cache["ts"] > 180:
                    try:
                        async with httpx.AsyncClient(
                            timeout=DEFAULT_TOOL_TIMEOUT,
                            headers=DEFAULT_TOOL_HEADERS,
                            proxy=self._proxy,
                            limits=DEFAULT_TOOL_LIMITS,
                        ) as client:
                            r = await client.get("https://call1.tgju.org/ajax.json")
                            r.raise_for_status()
                            _tgju_cache["data"] = r.json()
                            _tgju_cache["ts"] = now
                    except Exception as exc:
                        logger.warning("failed to fetch TGJU prices", extra={"error": str(exc)[:200]})
                        if _tgju_cache["data"] is not None:
                            is_stale_data = True
                        else:
                            return ToolResult(success=False, content=f"خطا در دریافت نرخ‌های بازار ایران: {type(exc).__name__}")

        if not _tgju_cache["data"] or "current" not in _tgju_cache["data"]:
            return ToolResult(success=False, content="سامانه نرخ‌های بازار در حال حاضر در دسترس نیست.")

        current = _tgju_cache["data"]["current"]
        lines: list[str] = []
        for item in resolved_items:
            key = _TGJU_KEYS.get(item)
            if not key or key not in current:
                continue
            row = current[key]
            try:
                p_str = str(row.get("p", "0")).replace(",", "")
                price = int(float(p_str)) // 10
                dp_str = str(row.get("dp", "0")).replace(",", "")
                change = float(dp_str)
                arrow = "🟢 +" if change >= 0 else "🔴 "
                lines.append(f"{_FA_NAME[item]}: `{price:,}` تومان ({arrow}{change}%)")
            except (ValueError, TypeError):
                continue

        content = "\n".join(lines) if lines else "موردی پیدا نشد."
        if is_stale_data:
            content += "\n⚠️ (توجه: به دلیل اختلال موقت در سامانه مبدا، آخرین نرخ‌های دریافت شده نمایش داده شد)"
        return ToolResult(success=bool(lines), content=content, metadata={"stale": is_stale_data})


class CryptoPriceTool(Tool):
    def __init__(self, *, proxy_url: str | None = None) -> None:
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="crypto_price",
            description=(
                "Get live cryptocurrency prices and 24h change from CoinGecko for any crypto symbol or coin "
                "(e.g. BTC, ETH, SOL, TON, DOGE, PEPE, SUI, XRP, BNB, etc.). Returns USD price and 24h change percentage."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of crypto symbols or coin names (e.g. ['btc', 'eth', 'sol', 'pepe'])",
                    },
                },
                "required": ["symbols"],
            },
        )

    async def _resolve_dynamic_coin_id(self, symbol: str, client: httpx.AsyncClient) -> str | None:
        """Dynamically resolve coin ID from CoinGecko search endpoint if not pre-cached."""
        try:
            r = await client.get(
                "https://api.coingecko.com/api/v3/search",
                params={"query": symbol},
            )
            if r.status_code != 200:
                return None
            data = r.json()
            coins = data.get("coins", [])
            if not coins:
                return None

            clean = symbol.lower().strip()
            # 1. Exact symbol match
            for c in coins:
                if (c.get("symbol") or "").lower() == clean:
                    return str(c.get("id"))
            # 2. Exact name/id match
            for c in coins:
                if (c.get("id") or "").lower() == clean or (c.get("name") or "").lower() == clean:
                    return str(c.get("id"))
            # 3. Top ranked match
            return str(coins[0].get("id"))
        except Exception as exc:
            logger.debug("CoinGecko search failed for %s: %s", symbol, exc)
            return None

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        raw_symbols = arguments.get("symbols", [])
        if not raw_symbols:
            return ToolResult(success=False, content="Symbols parameter is required.")

        resolved_symbols: list[str] = []
        coin_id_map: dict[str, str] = {}
        unresolved: list[str] = []

        for s in raw_symbols:
            cleaned = str(s).lower().strip()
            targets = _CRYPTO_ALIASES.get(cleaned, [cleaned] if cleaned in _COINS else [])
            matched = False
            for target in targets:
                if target in _COINS:
                    if target not in resolved_symbols:
                        resolved_symbols.append(target)
                        coin_id_map[target] = _COINS[target]
                    matched = True
            if not matched:
                unresolved.append(cleaned)

        # Dynamically query CoinGecko search for any un-cached symbols
        if unresolved:
            timeout_search = httpx.Timeout(6.0, connect=3.0)
            try:
                async with httpx.AsyncClient(
                    timeout=timeout_search,
                    headers=DEFAULT_TOOL_HEADERS,
                    proxy=self._proxy,
                    limits=DEFAULT_TOOL_LIMITS,
                ) as client:
                    for sym in unresolved:
                        cid = await self._resolve_dynamic_coin_id(sym, client)
                        if cid:
                            _COINS[sym] = cid
                            if sym not in resolved_symbols:
                                resolved_symbols.append(sym)
                                coin_id_map[sym] = cid
            except Exception as exc:
                logger.warning("Dynamic crypto symbol search failed: %s", exc)

        if not resolved_symbols:
            return ToolResult(
                success=False,
                content=f"ارز دیجیتال مورد نظر ({', '.join(raw_symbols)}) در سامانه کوین‌گکو یافت نشد.",
                metadata={"error": "Coins not found"},
            )

        ids = ",".join(sorted(set(coin_id_map[s] for s in resolved_symbols)))
        cache_key = ids
        cached_data = _crypto_cache.get(cache_key)
        is_stale_data = False

        if cached_data is not None:
            data = cached_data
        else:
            async with _crypto_lock:
                cached_data = _crypto_cache.get(cache_key)
                if cached_data is not None:
                    data = cached_data
                else:
                    try:
                        timeout_price = httpx.Timeout(6.0, connect=3.0)
                        async with httpx.AsyncClient(
                            timeout=timeout_price,
                            headers=DEFAULT_TOOL_HEADERS,
                            proxy=self._proxy,
                            limits=DEFAULT_TOOL_LIMITS,
                        ) as client:
                            r = await client.get(
                                "https://api.coingecko.com/api/v3/simple/price",
                                params={
                                    "ids": ids,
                                    "vs_currencies": "usd",
                                    "include_24hr_change": "true",
                                },
                            )
                            r.raise_for_status()
                            data = r.json()
                            _crypto_cache.set(cache_key, data)
                            _crypto_stale_cache.update(data)
                    except Exception as exc:
                        logger.warning("failed to fetch crypto prices from CoinGecko", extra={"error": str(exc)[:200]})
                        # Check if stale data has our coins
                        if any(coin_id_map.get(s) in _crypto_stale_cache for s in resolved_symbols):
                            data = _crypto_stale_cache
                            is_stale_data = True
                        else:
                            return ToolResult(success=False, content=f"خطا در دریافت قیمت‌های ارز دیجیتال: {type(exc).__name__}", metadata={"error": str(exc)})

        lines: list[str] = []
        for symbol in resolved_symbols:
            coin_id = coin_id_map.get(symbol, _COINS.get(symbol))
            if not coin_id or coin_id not in data:
                continue
            info = data[coin_id]
            usd_price = info.get("usd", 0)
            change = float(info.get("usd_24h_change", 0) or 0)

            if usd_price >= 1:
                price_str = f"${usd_price:,.2f}" if usd_price != int(usd_price) else f"${usd_price:,.0f}"
            else:
                price_str = f"${usd_price:,.4f}"

            arrow = "🟢 +" if change >= 0 else "🔴 "
            lines.append(f"`{symbol.upper()}`: `{price_str}` ({arrow}{change:.1f}%)")

        content = "\n".join(lines) if lines else "داده‌ای برای ارزهای انتخابی دریافت نشد."
        if is_stale_data:
            content += "\n⚠️ (توجه: به دلیل اختلال موقت در سامانه مبدا، آخرین نرخ‌های ذخیره شده نمایش داده شد)"
        return ToolResult(success=bool(lines), content=content, metadata={"stale": is_stale_data})
