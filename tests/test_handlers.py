"""Tests for Telegram keyboards, caption escaping, and authorization."""

from __future__ import annotations

from pathlib import Path

from bot.binaries import MediaBinaries
from bot.config import BotConfig
from bot.downloader import DownloadBundle, MediaItem
from bot.handlers import (
    BotRuntime,
    build_quality_keyboard,
    build_settings_keyboard,
    render_bundle_caption,
)
from bot.platforms import SourcePlatform
from bot.storage import PendingLinkStore, SettingsStore, UserSettings


def test_keyboards_obey_telegram_64_byte_callback_limit():
    for kb in (build_quality_keyboard("aBcDeFgHiJk"), build_settings_keyboard(UserSettings(user_id=1))):
        for row in kb.inline_keyboard:
            for btn in row:
                assert btn.callback_data is not None
                assert len(btn.callback_data.encode("utf-8")) <= 64


def test_bundle_caption_escapes_html(tmp_path: Path):
    bundle = DownloadBundle(
        platform=SourcePlatform.YOUTUBE,
        title="Top 5 <Best> Clips & Tricks",
        author="Creator <HD>",
        source_url="https://youtu.be/abc",
        items=[MediaItem(path=tmp_path / "v.mp4", kind="video", size_bytes=2_500_000, width=1080, height=1920)],
        extractor_used="yt-dlp",
    )
    cap = render_bundle_caption(bundle)
    assert "&lt;Best&gt;" in cap
    assert "&amp;" in cap
    assert "&lt;HD&gt;" in cap
    assert "1080×1920" in cap


def test_runtime_auth(tmp_path: Path):
    bins = MediaBinaries("ffmpeg", "ffprobe", ".", "ffmpeg 8", True)
    cfg = BotConfig(
        telegram_bot_token="1:x",
        allowed_user_ids=frozenset({777}),
        max_concurrent_jobs=1,
        download_timeout_seconds=180,
        port=8080,
        webhook_url=None,
        webhook_secret="sec",
        db_path=tmp_path / "b.db",
        cookies_txt_b64=None,
        cookies_file=None,
        telegram_api_base_url=None,
        telegram_api_file_url=None,
        ffmpeg_bin=None,
        ffprobe_bin=None,
        log_level="INFO",
    )
    rt = BotRuntime(cfg, bins, SettingsStore(cfg.db_path), PendingLinkStore())
    assert rt.is_authorized(777) is True
    assert rt.is_authorized(888) is False
