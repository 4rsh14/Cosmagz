"""Media Downloader Engine (Yoink / yt-dlp) with intelligent quality control per user tier."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

logger = logging.getLogger(__name__)

URL_PATTERN = re.compile(
    r"https?://(?:www\.)?[-a-zA-Z0-9@:%._\+~#=]{1,256}\.[a-zA-Z0-9()]{1,6}\b[-a-zA-Z0-9()@:%_\+.~#?&//=]*",
    re.IGNORECASE,
)

SUPPORTED_MEDIA_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "soundcloud.com",
    "reddit.com",
    "vimeo.com",
    "pinterest.com",
    "facebook.com",
    "fb.watch",
    "aparat.com",
    "twitch.tv",
    "spotify.com",
)


@dataclass(frozen=True, slots=True)
class QualityProfile:
    tier: str
    max_height: int
    video_format: str
    max_audio_abr: int  # kbps


QUALITY_PROFILES: dict[str, QualityProfile] = {
    "FREE": QualityProfile(
        tier="FREE",
        max_height=480,
        video_format="bestvideo[height<=480]+bestaudio/best[height<=480]",
        max_audio_abr=128,
    ),
    "PRO": QualityProfile(
        tier="PRO",
        max_height=720,
        video_format="bestvideo[height<=720]+bestaudio/best[height<=720]",
        max_audio_abr=256,
    ),
    "PLUS": QualityProfile(
        tier="PLUS",
        max_height=1080,
        video_format="bestvideo[height<=1080]+bestaudio/best[height<=1080]",
        max_audio_abr=320,
    ),
    "ULTRA": QualityProfile(
        tier="ULTRA",
        max_height=1080,
        video_format="bestvideo[height<=1080]+bestaudio/best[height<=1080]",
        max_audio_abr=320,
    ),
}


@dataclass(slots=True)
class MediaMetadata:
    url: str
    title: str
    duration: int | None
    uploader: str | None
    max_available_height: int
    is_audio: bool
    thumbnail_url: str | None


@dataclass(slots=True)
class DownloadResult:
    file_path: Path
    temp_dir: Path
    title: str
    duration: int | None
    width: int | None
    height: int | None
    is_audio: bool
    has_higher_quality: bool
    higher_quality_text: str | None
    filesize: int

    def cleanup(self) -> None:
        """Immediately delete the downloaded media file and temporary folder."""
        try:
            if self.file_path.exists():
                self.file_path.unlink(missing_ok=True)
        except Exception as exc:
            logger.debug("failed to remove downloaded media file %s: %s", self.file_path, exc)
        try:
            if self.temp_dir.exists():
                shutil.rmtree(self.temp_dir, ignore_errors=True)
        except Exception as exc:
            logger.debug("failed to remove temp dir %s: %s", self.temp_dir, exc)


class MediaDownloader:
    """Async wrapper around yt-dlp with role-based quality caps and zero-lock execution."""

    def __init__(
        self,
        *,
        ytdlp_path: str | None = None,
        proxy_url: str | None = None,
        cookies_path: str | None = None,
        ffmpeg_path: str | None = None,
    ) -> None:
        # Detect yt-dlp binary
        self._ytdlp_bin = ytdlp_path or self._find_ytdlp()
        self._proxy_url = proxy_url
        self._cookies_path = cookies_path or self._find_cookies()
        self._ffmpeg_path = ffmpeg_path or self._find_ffmpeg()

    @staticmethod
    def _find_ytdlp() -> str:
        venv_ytdlp = Path(sys.executable).parent / "yt-dlp"
        if venv_ytdlp.exists() and os.access(venv_ytdlp, os.X_OK):
            return str(venv_ytdlp)
        which_ytdlp = shutil.which("yt-dlp")
        if which_ytdlp:
            return which_ytdlp
        return sys.executable  # will be used with -m yt_dlp if needed

    @staticmethod
    def _find_cookies() -> str | None:
        common_paths = [
            Path("/root/cosmagz_bot/cookies.txt"),
            Path("/root/cosmagz_bot/data/cookies.txt"),
            Path("cookies.txt"),
        ]
        for p in common_paths:
            try:
                if p.exists() and p.is_file():
                    return str(p)
            except OSError:
                continue
        return None

    @staticmethod
    def _find_ffmpeg() -> str | None:
        if Path("/usr/local/bin/ffmpeg").exists():
            return "/usr/local/bin/ffmpeg"
        if Path("/usr/bin/ffmpeg").exists():
            return "/usr/bin/ffmpeg"
        return shutil.which("ffmpeg")

    def get_profile(self, user_tier: str | None) -> QualityProfile:
        tier_key = (user_tier or "FREE").strip().upper()
        return QUALITY_PROFILES.get(tier_key, QUALITY_PROFILES["FREE"])

    @staticmethod
    def extract_urls(text: str) -> list[str]:
        if not text:
            return []
        return URL_PATTERN.findall(text)

    @classmethod
    def is_supported_media_url(cls, url: str) -> bool:
        low = url.lower()
        return any(domain in low for domain in SUPPORTED_MEDIA_DOMAINS)

    def _build_base_cmd(self) -> list[str]:
        if self._ytdlp_bin.endswith("python") or self._ytdlp_bin.endswith("python3"):
            cmd = [self._ytdlp_bin, "-m", "yt_dlp"]
        else:
            cmd = [self._ytdlp_bin]

        if self._proxy_url:
            cmd.extend(["--proxy", self._proxy_url])

        if self._cookies_path and os.path.exists(self._cookies_path):
            cmd.extend(["--cookies", self._cookies_path])

        if self._ffmpeg_path and os.path.exists(self._ffmpeg_path):
            cmd.extend(["--ffmpeg-location", self._ffmpeg_path])

        cmd.extend([
            "--no-playlist",
            "--no-warnings",
            "--geo-bypass",
        ])
        return cmd

    async def extract_metadata(self, url: str, timeout_seconds: float = 30.0) -> MediaMetadata | None:
        """Extract media metadata and formats without downloading."""
        cmd = self._build_base_cmd()
        cmd.extend(["--dump-json", url])

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
            if proc.returncode != 0:
                err_text = stderr.decode(errors="replace").strip()
                logger.warning("yt-dlp extract_metadata failed for %s: %s", url, err_text[:300])
                return None

            raw_str = stdout.decode(errors="replace").strip()
            if not raw_str:
                return None

            data = json.loads(raw_str)
            title = (data.get("title") or "رسانه").strip()
            duration = data.get("duration")
            uploader = data.get("uploader") or data.get("channel") or data.get("creator")
            thumbnail = data.get("thumbnail")

            # Check formats to determine max available height
            formats = data.get("formats") or []
            heights = [int(f.get("height")) for f in formats if f.get("height")]
            max_height = max(heights) if heights else 0

            # Determine whether it is primarily an audio service
            extractor = (data.get("extractor") or "").lower()
            is_audio = "soundcloud" in extractor or not any(f.get("vcodec") and f.get("vcodec") != "none" for f in formats)

            return MediaMetadata(
                url=url,
                title=title,
                duration=duration,
                uploader=uploader,
                max_available_height=max_height,
                is_audio=is_audio,
                thumbnail_url=thumbnail,
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning("yt-dlp extract_metadata timeout for %s", url)
            return None
        except Exception as exc:
            logger.warning("yt-dlp extract_metadata exception for %s: %s", url, exc)
            return None

    async def download(
        self,
        url: str,
        user_tier: str | None = "FREE",
        *,
        timeout_seconds: float = 180.0,
        max_filesize_bytes: int = 50 * 1024 * 1024,  # Telegram Bot API 50MB limit
    ) -> DownloadResult:
        """Download media with role-based quality caps and return DownloadResult."""
        profile = self.get_profile(user_tier)

        # 1. Inspect metadata first to see available qualities and detect upsell opportunity
        meta = await self.extract_metadata(url, timeout_seconds=35.0)

        max_available_height = meta.max_available_height if meta else 0
        is_audio = meta.is_audio if meta else False
        title = meta.title if meta else "رسانه دانلود شده"
        duration = meta.duration if meta else None

        has_higher_quality = False
        higher_quality_text = None

        if profile.tier == "FREE" and max_available_height > 480:
            has_higher_quality = True
            higher_quality_text = f"{max_available_height}p"
        elif profile.tier == "PRO" and max_available_height > 720:
            has_higher_quality = True
            higher_quality_text = f"{max_available_height}p"

        # 2. Prepare temporary directory and filename
        temp_dir = Path(tempfile.mkdtemp(prefix="cosmagz_dl_"))
        output_template = str(temp_dir / "%(id)s.%(ext)s")

        cmd = self._build_base_cmd()
        cmd.extend([
            "-o", output_template,
            "--max-filesize", f"{max_filesize_bytes}",
        ])

        if is_audio:
            # Audio download with bitrate cap
            cmd.extend([
                "-x",
                "--audio-format", "mp3",
                "--audio-quality", f"{profile.max_audio_abr}k",
            ])
        else:
            # Video format with resolution cap
            cmd.extend([
                "-f", profile.video_format,
                "--merge-output-format", "mp4",
            ])

        cmd.append(url)

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)

            if proc.returncode != 0:
                err_text = stderr.decode(errors="replace").strip()
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise RuntimeError(f"خطا در دانلود مدیا: {err_text[:250]}")

            # Locate downloaded file in temp_dir
            downloaded_files = [f for f in temp_dir.iterdir() if f.is_file() and not f.name.endswith(".part")]
            if not downloaded_files:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise RuntimeError("فایل دانلود شده یافت نشد.")

            # Pick largest file if multiple exists
            downloaded_file = max(downloaded_files, key=lambda f: f.stat().st_size)
            filesize = downloaded_file.stat().st_size

            # Actual height based on profile or file
            actual_height = min(max_available_height, profile.max_height) if max_available_height else profile.max_height
            actual_width = int(actual_height * 16 / 9) if actual_height else None

            return DownloadResult(
                file_path=downloaded_file,
                temp_dir=temp_dir,
                title=title,
                duration=duration,
                width=actual_width,
                height=actual_height if not is_audio else None,
                is_audio=is_audio,
                has_higher_quality=has_higher_quality,
                higher_quality_text=higher_quality_text,
                filesize=filesize,
            )
        except Exception:
            # Guarantee cleanup on failure before re-raising
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise
