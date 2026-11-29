"""Tests for yt-dlp format selection, FxTwitter parser, cookies config, and FFmpeg metadata/thumbs."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import pytest

from bot.binaries import MediaBinaries, resolve_binaries
from bot.config import BotConfig
from bot.downloader import (
    DownloadQuality,
    _friendly_ytdlp_error,
    build_ytdlp_format_selector,
    generate_video_thumbnail,
    parse_fxtwitter_payload,
    probe_video_metadata,
)
from bot.platforms import SourcePlatform


@pytest.fixture(scope="module")
def media_binaries() -> MediaBinaries:
    return resolve_binaries()


def test_format_selectors_respect_quality_and_cap():
    cap = 49 * 1024 * 1024
    best_fmt = build_ytdlp_format_selector(DownloadQuality.BEST, cap)
    assert "height<=1080" in best_fmt
    assert "avc1" in best_fmt
    assert "filesize<=47M" in best_fmt

    hd720_fmt = build_ytdlp_format_selector(DownloadQuality.HD_720, cap)
    assert "height<=720" in hd720_fmt

    sd480_fmt = build_ytdlp_format_selector(DownloadQuality.SD_480, cap)
    assert "height<=480" in sd480_fmt

    audio_fmt = build_ytdlp_format_selector(DownloadQuality.AUDIO_MP3, cap)
    assert audio_fmt == "bestaudio/best"


def test_parse_fxtwitter_payload_photos_and_videos():
    payload = {
        "tweet": {
            "text": "Amazing sunset!\n#nature",
            "author": {"screen_name": "photographer"},
            "media": {
                "all": [
                    {"type": "photo", "url": "https://pbs.twimg.com/media/abc.jpg"},
                    {"type": "video", "url": "https://video.twimg.com/ext_tw_video/1/pu/vid/a.mp4"},
                ]
            },
        }
    }
    title, author, assets = parse_fxtwitter_payload(payload)
    assert title == "Amazing sunset!"
    assert author == "@photographer"
    assert assets == [
        ("https://pbs.twimg.com/media/abc.jpg", "photo"),
        ("https://video.twimg.com/ext_tw_video/1/pu/vid/a.mp4", "video"),
    ]


def test_friendly_ytdlp_errors():
    assert "login" in _friendly_ytdlp_error(
        "ERROR: Sign in to confirm you're not a bot", SourcePlatform.YOUTUBE
    ).lower()
    assert "private" in _friendly_ytdlp_error(
        "ERROR: Login required to view this post", SourcePlatform.INSTAGRAM
    ).lower()
    assert "livestreams" in _friendly_ytdlp_error(
        "ERROR: is_live filter matched", SourcePlatform.YOUTUBE
    ).lower()


def test_cookies_materialization_from_base64(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    sample_cookies = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tTEST\t1\n"
    b64 = base64.b64encode(sample_cookies.encode("utf-8")).decode("ascii")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
    monkeypatch.setenv("COOKIES_TXT_B64", b64)
    monkeypatch.delenv("COOKIES_FILE", raising=False)

    cfg = BotConfig.from_env(require_token=True)
    cookie_path = cfg.materialize_cookies(tmp_path)
    assert cookie_path is not None and cookie_path.is_file()
    assert cookie_path.read_text(encoding="utf-8") == sample_cookies


@pytest.mark.asyncio
async def test_probe_and_thumbnail_real_ffmpeg(media_binaries: MediaBinaries, tmp_path: Path):
    vid = tmp_path / "sample.mp4"
    subprocess.run(
        [
            media_binaries.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=720x1280:rate=30:duration=1.2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "ultrafast",
            str(vid),
        ],
        check=True,
    )

    w, h, dur = await probe_video_metadata(vid, media_binaries)
    assert (w, h) == (720, 1280)
    assert dur == 1

    thumb = await generate_video_thumbnail(vid, tmp_path / "thumb.jpg", media_binaries, duration=dur)
    assert thumb is not None and thumb.is_file()
    assert thumb.stat().st_size <= 200_000
