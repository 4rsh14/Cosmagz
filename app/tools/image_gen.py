"""AI Image Generation tool supporting Cloudflare Workers AI (FLUX.1-schnell / SDXL),
Hugging Face Inference API, and Pollinations AI.
"""

from __future__ import annotations

import base64
import random
import re
import urllib.parse
from typing import Any, Callable

import httpx
from aiogram import Bot
from aiogram.types import BufferedInputFile

from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger("app.tools.image_gen")

# Standard dimensions
ASPECT_RATIOS = {
    "square": (1024, 1024),
    "landscape": (1280, 720),
    "portrait": (720, 1280),
}


def enhance_image_prompt(prompt: str) -> str:
    """Enhance user prompt with visual aesthetic boosters for diffusion models."""
    cleaned = prompt.strip()
    lower = cleaned.lower()

    # Style boosters tailored to user intent
    if any(k in lower for k in ("anime", "manga", "انیمه", "مانگا")):
        booster = "masterpiece, anime aesthetic, vibrant colors, detailed lineart, studio anime quality"
    elif any(k in lower for k in ("pixel", "8bit", "16bit", "پیکسل")):
        booster = "pixel art style, detailed 16-bit, clean pixel lines"
    elif any(k in lower for k in ("painting", "watercolor", "نقاشی", "آبرنگ")):
        booster = "masterpiece, artistic painting, detailed brushstrokes, expressive texture"
    elif any(k in lower for k in ("3d", "render", "سه بعدی", "رندر", "pixar")):
        booster = "masterpiece, 3D digital render, unreal engine 5, octane render, smooth volumetric lighting"
    else:
        # Default realistic / cinematic booster
        booster = "masterpiece, highly detailed, photorealistic, cinematic lighting, sharp focus, 8k resolution"

    # Don't duplicate if already present
    if "masterpiece" not in lower and "8k" not in lower and "photorealistic" not in lower:
        return f"{cleaned}, {booster}"
    return cleaned


async def generate_image_bytes(
    prompt: str,
    *,
    aspect_ratio: str = "square",
    settings: Any = None,
    proxy_url: str | None = None,
    timeout_seconds: float = 60.0,
) -> tuple[bytes, str]:
    """Generate image bytes using the best available provider with graceful fallbacks.

    Returns:
        (image_bytes, provider_engine_name)
    """
    enhanced = enhance_image_prompt(prompt)
    width, height = ASPECT_RATIOS.get(aspect_ratio.lower(), (1024, 1024))
    proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
    limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
    timeout = httpx.Timeout(timeout_seconds, connect=min(10.0, timeout_seconds))

    cf_account_id = getattr(settings, "cloudflare_account_id", None)
    cf_token = getattr(settings, "cloudflare_api_token", None)
    hf_token = getattr(settings, "huggingface_api_token", None)
    preferred_provider = getattr(settings, "image_generation_provider", "auto")

    # 1. Try Cloudflare Workers AI (Fast, high-fidelity FLUX.1-schnell & SDXL)
    if (preferred_provider in ("auto", "cloudflare")) and cf_account_id and cf_token:
        try:
            logger.info("generating image with Cloudflare Workers AI (FLUX.1-schnell)...")
            cf_url = f"https://api.cloudflare.com/client/v4/accounts/{cf_account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"
            async with httpx.AsyncClient(timeout=timeout, proxy=proxy, limits=limits) as client:
                resp = await client.post(
                    cf_url,
                    headers={"Authorization": f"Bearer {cf_token}"},
                    json={"prompt": enhanced},
                )
                if resp.status_code == 200:
                    ct = resp.headers.get("content-type", "").lower()
                    if ct.startswith("image/"):
                        return resp.content, "Cloudflare FLUX.1-schnell"
                    # Cloudflare returns JSON with base64 image field
                    try:
                        data = resp.json()
                        b64_str = (data.get("result") or {}).get("image")
                        if b64_str:
                            return base64.b64decode(b64_str), "Cloudflare FLUX.1-schnell"
                    except Exception as json_exc:
                        logger.debug("Cloudflare FLUX json decode error: %s", json_exc)

            # Fallback to SDXL-Lightning on Cloudflare
            logger.info("falling back to Cloudflare SDXL-Lightning...")
            sdxl_url = f"https://api.cloudflare.com/client/v4/accounts/{cf_account_id}/ai/run/@cf/bytedance/stable-diffusion-xl-lightning"
            async with httpx.AsyncClient(timeout=timeout, proxy=proxy, limits=limits) as client:
                resp = await client.post(
                    sdxl_url,
                    headers={"Authorization": f"Bearer {cf_token}"},
                    json={"prompt": enhanced, "num_steps": 8},
                )
                if resp.status_code == 200:
                    ct = resp.headers.get("content-type", "").lower()
                    if ct.startswith("image/"):
                        return resp.content, "Cloudflare SDXL-Lightning"
                    try:
                        data = resp.json()
                        b64_str = (data.get("result") or {}).get("image")
                        if b64_str:
                            return base64.b64decode(b64_str), "Cloudflare SDXL-Lightning"
                    except Exception as json_exc:
                        logger.debug("Cloudflare SDXL json decode error: %s", json_exc)
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            logger.warning("Cloudflare image generation network/timeout error, falling back: %s", exc)
        except Exception as exc:
            logger.warning("Cloudflare image generation failed, falling back: %s", exc)

    # 2. Try Hugging Face Inference API
    if (preferred_provider in ("auto", "huggingface")) and hf_token:
        try:
            logger.info("generating image with Hugging Face Inference API...")
            hf_url = "https://api-inference.huggingface.co/models/black-forest-labs/FLUX.1-schnell"
            async with httpx.AsyncClient(timeout=timeout, proxy=proxy, limits=limits) as client:
                resp = await client.post(
                    hf_url,
                    headers={"Authorization": f"Bearer {hf_token}"},
                    json={"inputs": enhanced},
                )
                if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image/"):
                    return resp.content, "Hugging Face FLUX.1-schnell"
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            logger.warning("Hugging Face image generation network/timeout error, falling back: %s", exc)
        except Exception as exc:
            logger.warning("Hugging Face image generation failed, falling back: %s", exc)

    # 3. Fallback: Pollinations AI with randomized seed and enhanced prompt
    logger.info("generating image with Pollinations AI...")
    seed = random.randint(1000, 9999999)
    encoded_prompt = urllib.parse.quote(enhanced)
    pollinations_url = (
        f"https://image.pollinations.ai/prompt/{encoded_prompt}"
        f"?width={width}&height={height}&nologo=true&model=flux&seed={seed}"
    )

    async with httpx.AsyncClient(timeout=timeout, proxy=proxy, limits=limits) as client:
        try:
            resp = await client.get(pollinations_url)
            resp.raise_for_status()
        except httpx.TimeoutException as exc:
            raise RuntimeError(f"Pollinations request timed out after {timeout_seconds}s") from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"Pollinations HTTP {exc.response.status_code}: {exc.response.text[:120]}") from exc
        except httpx.RequestError as exc:
            raise RuntimeError(f"Pollinations network error: {exc}") from exc
        content_type = resp.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            raise RuntimeError(f"Pollinations returned non-image response: {resp.text[:120]}")
        return resp.content, "Pollinations FLUX"


class GenerateImageTool(Tool):
    """Tool to generate AI images and send them directly to Telegram chats."""

    execution_timeout: float = 60.0

    def __init__(
        self,
        bot_getter: Callable[[], Bot],
        proxy_url: str | None = None,
        timeout_seconds: float = 60.0,
        settings: Any = None,
    ) -> None:
        self._bot_getter = bot_getter
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        self._timeout = timeout_seconds
        self._settings = settings

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="generate_image",
            description=(
                "Generate, paint, or draw an AI image based on a descriptive prompt and send it to the chat. "
                "You MUST call this tool whenever a user asks to draw, paint, create, or generate an image/photo "
                "(مثلاً: «یه عکس از ... بکش»، «تصویر فلان رو بساز»، «draw an image of...»)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Visual descriptive prompt in English (translate user idea to English with vivid visual descriptors for best diffusion model quality).",
                    },
                    "aspect_ratio": {
                        "type": "string",
                        "enum": ["square", "landscape", "portrait"],
                        "description": "Aspect ratio of the generated image (default 'square').",
                    },
                },
                "required": ["prompt"],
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
        if chat_id is None:
            return ToolResult(success=False, content="شناسه چت برای ارسال تصویر مشخص نیست.")

        prompt = (arguments.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(success=False, content="پرامپت ساخت تصویر نباید خالی باشد.")

        aspect = (arguments.get("aspect_ratio") or "square").lower()

        try:
            bot = self._bot_getter()
            thread_id = (metadata or {}).get("message_thread_id")

            # Inform user in Telegram UI that a photo is being rendered/uploaded
            try:
                action_kwargs: dict[str, Any] = {"chat_id": chat_id, "action": "upload_photo"}
                if thread_id is not None:
                    action_kwargs["message_thread_id"] = thread_id
                await bot.send_chat_action(**action_kwargs)
            except Exception:
                pass

            image_bytes, engine_name = await generate_image_bytes(
                prompt=prompt,
                aspect_ratio=aspect,
                settings=self._settings,
                proxy_url=self._proxy,
                timeout_seconds=self._timeout,
            )

            photo_file = BufferedInputFile(image_bytes, filename="generated.jpg")
            caption = f"🎨 «{prompt[:200]}»\n✨ موتور: {engine_name}"

            kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                "photo": photo_file,
                "caption": caption,
            }
            if thread_id is not None:
                kwargs["message_thread_id"] = thread_id

            await bot.send_photo(**kwargs)
            return ToolResult(
                success=True,
                content=f"تصویر با پرامپت «{prompt[:100]}» توسط موتور {engine_name} با موفقیت ساخته و در چت ارسال شد.",
            )
        except Exception as exc:
            logger.warning("generate_image execution error: %s", exc)
            return ToolResult(
                success=False,
                content=f"خطا در تولید تصویر: {type(exc).__name__}: {str(exc)[:150]}",
            )

    async def close(self) -> None:
        pass


__all__ = ["GenerateImageTool", "enhance_image_prompt", "generate_image_bytes"]
