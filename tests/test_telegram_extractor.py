"""Tests for public Telegram link parsing and embed HTML extraction."""

from __future__ import annotations

import pytest

from bot.telegram_extractor import (
    TelegramExtractError,
    parse_private_telegram_link,
    parse_telegram_embed_html,
    parse_telegram_link,
)


def test_parse_public_telegram_links():
    spec1 = parse_telegram_link("https://t.me/durov/42")
    assert (spec1.channel, spec1.message_id) == ("durov", 42)
    assert spec1.embed_url == "https://t.me/durov/42?embed=1&mode=tme"

    spec2 = parse_telegram_link("https://t.me/s/my_channel/999?single")
    assert (spec2.channel, spec2.message_id) == ("my_channel", 999)


def test_parse_private_telegram_group_links():
    priv1 = parse_private_telegram_link("https://t.me/c/1234567890/42")
    assert priv1 is not None
    assert priv1.chat_id == -1001234567890
    assert priv1.message_id == 42

    # Topics-enabled private group link (chat_id/topic_id/message_id)
    priv2 = parse_private_telegram_link("https://t.me/c/987654321/5/88?thread=5")
    assert priv2 is not None
    assert priv2.chat_id == -100987654321
    assert priv2.message_id == 88

    assert parse_private_telegram_link("https://t.me/public_channel/42") is None


def test_private_telegram_link_gives_clear_error():
    with pytest.raises(TelegramExtractError, match="Private Telegram"):
        parse_telegram_link("https://t.me/c/1234567890/42")


def test_parse_telegram_embed_html_extracts_cdn_media_only():
    sample_html = """
    <html><body>
      <a class="tgme_widget_message_owner_name"><span>Tech News</span></a>
      <div class="tgme_widget_message_text">Awesome clip!<br/>Check it out</div>
      <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn4.cdn-telegram.org/file/pic1.jpg')"></a>
      <a class="tgme_widget_message_photo_wrap" style="background-image:url('http://127.0.0.1/internal.jpg')"></a>
      <video src="https://cdn1.telesco.pe/file/clip1.mp4"></video>
    </body></html>
    """
    parsed = parse_telegram_embed_html(sample_html, "technews", 10)
    assert parsed.author == "Tech News"
    assert parsed.title == "Awesome clip!"
    assert len(parsed.assets) == 2
    assert parsed.assets[0].kind == "video"
    assert parsed.assets[0].url == "https://cdn1.telesco.pe/file/clip1.mp4"
    assert parsed.assets[1].kind == "photo"
    assert parsed.assets[1].url == "https://cdn4.cdn-telegram.org/file/pic1.jpg"


def test_parse_telegram_embed_detects_too_big_hint():
    html_text = '<div class="message_media_not_supported">Media is too big. View in Telegram</div>'
    parsed = parse_telegram_embed_html(html_text, "movies", 5)
    assert parsed.assets == []
    assert parsed.media_too_big_hint is True
