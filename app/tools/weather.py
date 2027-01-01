"""Weather tool using Open-Meteo API with Persian localization."""

from __future__ import annotations

import asyncio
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

_weather_cache = TTLCache(ttl_seconds=300.0, max_size=256)
_weather_stale: dict[str, str] = {}
_weather_lock = asyncio.Lock()

_WMO: dict[int, str] = {

    0: "صاف و آفتابی ☀️",
    1: "عمدتاً صاف 🌤",
    2: "نیمه‌ابری ⛅",
    3: "تمام‌ابری ☁️",
    45: "مه‌آلود 🌫",
    48: "مه یخ‌زده 🌫",
    51: "نم‌نم باران خفیف 🌦",
    53: "نم‌نم باران معتدل 🌦",
    55: "نم‌نم باران شدید 🌧",
    56: "باران ریزه یخ‌بندان خفیف 🌧❄️",
    57: "باران ریزه یخ‌بندان شدید 🌧❄️",
    61: "باران ملایم 🌧",
    63: "باران متوسط 🌧",
    65: "باران شدید 🌧",
    66: "باران منجمد خفیف 🌧❄️",
    67: "باران منجمد شدید 🌧❄️",
    71: "بارش برف خفیف 🌨",
    73: "بارش برف متوسط 🌨",
    75: "بارش برف سنگین ❄️",
    77: "دانه‌های برف ❄️",
    80: "رگبار باران پراکنده 🌦",
    81: "رگبار باران معتدل 🌧",
    82: "رگبار باران سیل‌آسا ⛈",
    85: "رگبار برف سبک 🌨",
    86: "رگبار برف سنگین ❄️",
    95: "رعد و برق ⚡",
    96: "رعد و برق همراه با تگرگ خفیف ⛈",
    99: "رعد و برق همراه با تگرگ شدید ⛈",
}


class WeatherTool(Tool):
    def __init__(self, *, proxy_url: str | None = None) -> None:
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="weather",
            description=(
                "Get current weather and 3-day daily forecast for a city using Open-Meteo. "
                "Returns current temperature, humidity, wind, and upcoming days forecast "
                "(including tomorrow / فردا, پس‌فردا, max/min temps, and rain probability). "
                "Use when user asks about current or upcoming weather."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "city": {
                        "type": "string",
                        "description": "City name (in Persian or English, e.g. 'تهران', 'Tehran', 'مشهد')",
                    },
                },
                "required": ["city"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        city = arguments.get("city", "").strip()
        if not city:
            return ToolResult(success=False, content="City parameter is required.")

        cache_key = city.lower()
        cached = _weather_cache.get(cache_key)
        if cached:
            return ToolResult(success=True, content=cached, metadata={"cached": True})

        is_stale_data = False
        content = None

        async with _weather_lock:
            cached = _weather_cache.get(cache_key)
            if cached:
                return ToolResult(success=True, content=cached, metadata={"cached": True})

            timeout_weather = httpx.Timeout(6.0, connect=3.0)
            try:
                async with httpx.AsyncClient(
                    timeout=timeout_weather,
                    headers=DEFAULT_TOOL_HEADERS,
                    proxy=self._proxy,
                    limits=DEFAULT_TOOL_LIMITS,
                ) as client:
                    geo_r = await client.get(
                        "https://geocoding-api.open-meteo.com/v1/search",
                        params={"count": 1, "language": "fa", "name": city},
                    )
                    geo_r.raise_for_status()
                    geo = geo_r.json()

                    if not geo.get("results"):
                        return ToolResult(success=False, content=f"شهر '{city}' یافت نشد.")

                    location = geo["results"][0]
                    w_r = await client.get(
                        "https://api.open-meteo.com/v1/forecast",
                        params={
                            "latitude": location["latitude"],
                            "longitude": location["longitude"],
                            "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
                            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                            "forecast_days": 4,
                            "timezone": "auto",
                        },
                    )
                    w_r.raise_for_status()
                    forecast = w_r.json()

                current = forecast.get("current", {})
                code = current.get("weather_code", -1)
                desc = _WMO.get(code, "نامشخص")
                city_name = location.get("name", city)
                country = location.get("country", "")
                location_label = f"{city_name} ({country})" if country else city_name

                lines = [
                    f"وضعیت هوای {location_label}:",
                    f"• وضعیت کنونی: {desc}",
                    f"• دمای فعلی: `{current.get('temperature_2m', 'N/A')}°C`",
                    f"• رطوبت: `{current.get('relative_humidity_2m', 'N/A')}%`",
                    f"• سرعت باد: `{current.get('wind_speed_10m', 'N/A')} km/h`",
                ]

                daily = forecast.get("daily", {})
                dates = daily.get("time", [])
                w_codes = daily.get("weather_code", [])
                t_max = daily.get("temperature_2m_max", [])
                t_min = daily.get("temperature_2m_min", [])
                rain_probs = daily.get("precipitation_probability_max", [])

                if dates and len(dates) > 1:
                    lines.append("\n📅 پیش‌بینی ۳ روز آینده:")
                    day_names = ["امروز", "فردا", "پس‌فردا", "۳ روز دیگر"]
                    for idx in range(1, min(len(dates), 4)):
                        day_lbl = day_names[idx] if idx < len(day_names) else dates[idx]
                        d_code = w_codes[idx] if idx < len(w_codes) else -1
                        d_desc = _WMO.get(d_code, "نامشخص")
                        min_t = t_min[idx] if idx < len(t_min) else "N/A"
                        max_t = t_max[idx] if idx < len(t_max) else "N/A"
                        r_prob = rain_probs[idx] if idx < len(rain_probs) else 0
                        lines.append(
                            f"• {day_lbl} ({dates[idx]}): {d_desc} | دما: {min_t}° تا {max_t}°C | احتمال بارش: {r_prob}%"
                        )

                content = "\n".join(lines)
                _weather_cache.set(cache_key, content)
                _weather_stale[cache_key] = content
            except Exception as exc:
                logger.warning("weather lookup failed", extra={"city": city, "error": str(exc)[:200]})
                if cache_key in _weather_stale:
                    content = _weather_stale[cache_key] + "\n⚠️ (اطلاعات ذخیره شده - ارتباط با هواشناسی موقتاً برقرار نشد)"
                    is_stale_data = True
                else:
                    return ToolResult(success=False, content=f"خطا در دریافت وضعیت آب‌وهوا: {type(exc).__name__}", metadata={"error": str(exc)})

        return ToolResult(success=True, content=content, metadata={"stale": is_stale_data})
