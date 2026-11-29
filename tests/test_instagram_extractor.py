"""Tests for public Instagram embed HTML extraction and shortcode parsing."""

from __future__ import annotations

from bot.instagram_extractor import (
    extract_instagram_shortcode,
    parse_instagram_embed_html,
)


def test_extract_instagram_shortcode():
    assert extract_instagram_shortcode("https://www.instagram.com/reel/C8xYz123AbC/?igsh=123") == "C8xYz123AbC"
    assert extract_instagram_shortcode("https://instagram.com/reels/D9abc_456/") == "D9abc_456"
    assert extract_instagram_shortcode("https://www.instagram.com/p/A1B2C3D4/") == "A1B2C3D4"
    assert extract_instagram_shortcode("https://www.instagram.com/") is None


def test_parse_instagram_embed_html_prefers_video_and_blocks_non_cdn():
    sample = r"""
    <html><body>
      <script>
        window.__additionalData = {
          "video_url": "https:\/\/scontent-sin6-1.cdninstagram.com\/v\/t50.2886-16\/clip.mp4?a=1\u0026b=2",
          "display_url": "https:\/\/scontent-sin6-1.cdninstagram.com\/v\/t51\/thumb.jpg",
          "evil_video": {"video_url": "http:\/\/127.0.0.1\/secret.mp4"}
        };
      </script>
      <div class="Caption">Check out this sunset!</div>
    </body></html>
    """
    parsed = parse_instagram_embed_html(sample, "C8xYz123AbC")
    assert parsed.title == "Check out this sunset!"
    assert parsed.assets == [
        ("https://scontent-sin6-1.cdninstagram.com/v/t50.2886-16/clip.mp4?a=1&b=2", "video")
    ]


def test_parse_instagram_embed_html_photo_post():
    sample = """
    <html><body>
      <img class="EmbeddedMediaImage" src="https://scontent.fbcdn.net/v/t51.2885-15/photo1.jpg?a=1&amp;b=2" />
    </body></html>
    """
    parsed = parse_instagram_embed_html(sample, "A1B2C3D4")
    assert parsed.assets == [
        ("https://scontent.fbcdn.net/v/t51.2885-15/photo1.jpg?a=1&b=2", "photo")
    ]
