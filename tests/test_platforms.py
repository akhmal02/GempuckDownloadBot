"""Tests for URL extraction, platform classification, and SSRF protection."""

from __future__ import annotations

import pytest

from bot.platforms import SourcePlatform, classify_url, extract_supported_link


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", SourcePlatform.YOUTUBE),
        ("https://youtu.be/dQw4w9WgXcQ?si=123", SourcePlatform.YOUTUBE),
        ("https://youtube.com/shorts/abc123XYZ", SourcePlatform.YOUTUBE),
        ("https://www.tiktok.com/@user/video/1234567890", SourcePlatform.TIKTOK),
        ("https://vt.tiktok.com/ZSYabc123/", SourcePlatform.TIKTOK),
        ("https://vm.tiktok.com/ZMabc/", SourcePlatform.TIKTOK),
        ("https://www.facebook.com/reel/1234567890", SourcePlatform.FACEBOOK),
        ("https://fb.watch/abc123XYZ/", SourcePlatform.FACEBOOK),
        ("https://www.instagram.com/reel/C123456789/", SourcePlatform.INSTAGRAM),
        ("https://www.instagram.com/p/C987654321/", SourcePlatform.INSTAGRAM),
        ("https://www.threads.com/@natgeo/post/DgTQrtTnUbY", SourcePlatform.THREADS),
        ("https://www.threads.net/@user/post/AbCdEf12345", SourcePlatform.THREADS),
        ("https://x.com/user/status/1234567890123456789", SourcePlatform.TWITTER),
        ("https://twitter.com/user/status/1234567890123456789", SourcePlatform.TWITTER),
        ("https://t.me/durov/42", SourcePlatform.TELEGRAM),
        ("https://telegram.me/public_channel/100", SourcePlatform.TELEGRAM),
    ],
)
def test_classify_supported_platforms(url: str, expected: SourcePlatform):
    parsed = classify_url(url)
    assert parsed is not None
    assert parsed.platform == expected


def test_fxtwitter_normalizes_to_x_com():
    parsed = classify_url("https://fxtwitter.com/alice/status/99999")
    assert parsed is not None
    assert parsed.platform == SourcePlatform.TWITTER
    assert parsed.url == "https://x.com/alice/status/99999"


def test_tiktok_photo_prefers_gallery_first():
    parsed = classify_url("https://www.tiktok.com/@creator/photo/7345678901234567890")
    assert parsed is not None
    assert parsed.prefers_gallery_first is True


def test_extract_supported_link_from_chat_message():
    msg = "Bro download this pls https://vt.tiktok.com/ZSYabc123/ thanks!"
    parsed = extract_supported_link(msg)
    assert parsed is not None
    assert parsed.platform == SourcePlatform.TIKTOK
    assert parsed.url == "https://vt.tiktok.com/ZSYabc123/"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/health",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "https://evil-youtube.com/watch?v=1",
        "https://user:pass@youtube.com/watch?v=1",
        "https://example.com/video.mp4",
    ],
)
def test_ssrf_and_unsupported_urls_are_rejected(bad_url: str):
    assert classify_url(bad_url) is None
