"""Unit tests for Media Downloader (Yoink / yt-dlp) with role-based quality caps."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.services.media_downloader import (
    QUALITY_PROFILES,
    DownloadResult,
    MediaDownloader,
    MediaMetadata,
)


def test_quality_profiles_match_spec():
    free = QUALITY_PROFILES["FREE"]
    assert free.max_height == 480
    assert free.max_audio_abr == 128
    assert "height<=480" in free.video_format

    pro = QUALITY_PROFILES["PRO"]
    assert pro.max_height == 720
    assert pro.max_audio_abr == 256
    assert "height<=720" in pro.video_format

    plus = QUALITY_PROFILES["PLUS"]
    assert plus.max_height == 1080
    assert "height<=1080" in plus.video_format

    ultra = QUALITY_PROFILES["ULTRA"]
    assert ultra.max_height == 1080
    assert "height<=1080" in ultra.video_format


def test_get_profile_fallback():
    dl = MediaDownloader()
    assert dl.get_profile("free").tier == "FREE"
    assert dl.get_profile("PRO").tier == "PRO"
    assert dl.get_profile(None).tier == "FREE"
    assert dl.get_profile("unknown").tier == "FREE"


def test_url_extraction_and_domain_support():
    text = "سلام این ویدیو رو دانلود کن: https://www.youtube.com/watch?v=123456 ممنون"
    urls = MediaDownloader.extract_urls(text)
    assert len(urls) == 1
    assert "youtube.com" in urls[0]
    assert MediaDownloader.is_supported_media_url(urls[0]) is True

    assert MediaDownloader.is_supported_media_url("https://instagram.com/reel/xyz") is True
    assert MediaDownloader.is_supported_media_url("https://x.com/user/status/789") is True
    assert MediaDownloader.is_supported_media_url("https://soundcloud.com/artist/track") is True
    assert MediaDownloader.is_supported_media_url("https://example.com/unsupported") is False


def test_cleanup_deletes_file_and_temp_dir():
    temp_dir = Path(tempfile.mkdtemp(prefix="test_media_cleanup_"))
    file_path = temp_dir / "sample.mp4"
    file_path.write_bytes(b"dummy video data")

    assert file_path.exists()
    assert temp_dir.exists()

    result = DownloadResult(
        file_path=file_path,
        temp_dir=temp_dir,
        title="Test Media",
        duration=120,
        width=1280,
        height=720,
        is_audio=False,
        has_higher_quality=True,
        higher_quality_text="1080p",
        filesize=16,
    )

    result.cleanup()
    assert not file_path.exists()
    assert not temp_dir.exists()


@pytest.mark.asyncio
async def test_higher_quality_detection():
    dl = MediaDownloader()

    # Mock extract_metadata to return 1080p video
    fake_meta = MediaMetadata(
        url="https://youtube.com/watch?v=test",
        title="Sample Video",
        duration=60,
        uploader="Channel",
        max_available_height=1080,
        is_audio=False,
        thumbnail_url=None,
    )

    with patch.object(dl, "extract_metadata", new=AsyncMock(return_value=fake_meta)):
        # Mock subprocess execution for download
        async def fake_subprocess(*args, **kwargs):
            mock_proc = MagicMock()
            mock_proc.returncode = 0

            # Find the output directory from args
            out_template = args[args.index("-o") + 1]
            out_dir = Path(out_template).parent
            dummy_file = out_dir / "test.mp4"
            dummy_file.write_bytes(b"0" * 1024)

            mock_proc.communicate = AsyncMock(return_value=(b"", b""))
            return mock_proc

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            # 1. FREE user -> capped at 480p, higher quality (1080p) detected
            res_free = await dl.download("https://youtube.com/watch?v=test", user_tier="FREE")
            assert res_free.height == 480
            assert res_free.has_higher_quality is True
            assert res_free.higher_quality_text == "1080p"
            res_free.cleanup()

            # 2. PRO user -> capped at 720p, higher quality (1080p) detected
            res_pro = await dl.download("https://youtube.com/watch?v=test", user_tier="PRO")
            assert res_pro.height == 720
            assert res_pro.has_higher_quality is True
            assert res_pro.higher_quality_text == "1080p"
            res_pro.cleanup()

            # 3. PLUS user -> max 1080p, no higher quality notification
            res_plus = await dl.download("https://youtube.com/watch?v=test", user_tier="PLUS")
            assert res_plus.height == 1080
            assert res_plus.has_higher_quality is False
            res_plus.cleanup()
