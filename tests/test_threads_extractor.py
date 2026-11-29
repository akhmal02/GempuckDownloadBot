"""Tests for Meta Threads (threads.com / threads.net) extractor."""

from __future__ import annotations

import json

from bot.threads_extractor import (
    extract_threads_shortcode,
    normalize_threads_url,
    parse_threads_html,
)


def test_threads_url_normalization_and_shortcode():
    assert extract_threads_shortcode("https://www.threads.com/@natgeo/post/DgTQrtTnUbY?xmt=1") == "DgTQrtTnUbY"
    assert extract_threads_shortcode("https://www.threads.net/@alice/post/AbC_123-xyZ") == "AbC_123-xyZ"
    assert extract_threads_shortcode("https://threads.net/t/C9xYz12345/") == "C9xYz12345"
    assert normalize_threads_url("https://www.threads.net/@a/post/12345") == "https://www.threads.com/@a/post/12345"


def test_parse_threads_video_prefers_video_over_poster_and_respects_max_height():
    payload = {
        "data": {
            "post": {
                "code": "VidCode123",
                "user": {"username": "creator"},
                "caption": {"text": "Cool Threads clip!\nSecond line"},
                "video_versions": [
                    {"url": "https://scontent.cdninstagram.com/v/480.mp4", "width": 480, "height": 480},
                    {"url": "https://scontent.cdninstagram.com/v/1080.mp4", "width": 1080, "height": 1080},
                    {"url": "http://127.0.0.1/evil.mp4", "width": 4000, "height": 4000},
                ],
                "image_versions2": {
                    "candidates": [
                        {"url": "https://scontent.cdninstagram.com/v/poster.jpg", "width": 1080, "height": 1080}
                    ]
                },
            }
        }
    }
    html = f'<script type="application/json">{json.dumps(payload)}</script>'

    best = parse_threads_html(html, "VidCode123", max_height=None)
    assert best.title == "Cool Threads clip!"
    assert best.author == "@creator"
    assert len(best.assets) == 1
    assert best.assets[0].kind == "video"
    assert best.assets[0].url == "https://scontent.cdninstagram.com/v/1080.mp4"

    sd = parse_threads_html(html, "VidCode123", max_height=480)
    assert sd.assets[0].url == "https://scontent.cdninstagram.com/v/480.mp4"


def test_parse_threads_carousel_mixed_video_and_photos():
    payload = {
        "post": {
            "code": "CarCode99",
            "user": {"username": "photos"},
            "caption": {"text": "Album"},
            "carousel_media": [
                {
                    "image_versions2": {
                        "candidates": [
                            {"url": "https://scontent.fbcdn.net/small.jpg", "width": 320, "height": 320},
                            {"url": "https://scontent.fbcdn.net/full.jpg", "width": 1440, "height": 1080},
                        ]
                    }
                },
                {
                    "video_versions": [
                        {"url": "https://scontent.cdninstagram.com/clip2.mp4", "width": 720, "height": 1280}
                    ],
                    "image_versions2": {
                        "candidates": [
                            {"url": "https://scontent.cdninstagram.com/thumb2.jpg", "width": 720, "height": 1280}
                        ]
                    },
                },
            ],
        }
    }
    html = f'<script type="application/json">{json.dumps(payload)}</script>'
    parsed = parse_threads_html(html, "CarCode99")
    assert [(a.kind, a.url) for a in parsed.assets] == [
        ("photo", "https://scontent.fbcdn.net/full.jpg"),
        ("video", "https://scontent.cdninstagram.com/clip2.mp4"),
    ]


def test_parse_threads_reply_extracts_parent_thread_video_and_skips_profile_pic():
    payload = {
        "thread_items": [
            {
                "post": {
                    "code": "ParentVid1",
                    "user": {"username": "ellesingapore"},
                    "caption": {"text": "Parent clip"},
                    "video_versions": [
                        {"url": "https://scontent.cdninstagram.com/v/parent.mp4?a=1&amp;b=2", "width": 720, "height": 1280}
                    ],
                }
            },
            {
                "post": {
                    "code": "ReplyCode2",
                    "user": {"username": "replier"},
                    "caption": {"text": "Love this!"},
                    "video_versions": [],
                    "image_versions2": {"candidates": []},
                }
            },
        ]
    }
    html_page = (
        f'<meta property="og:image" content="https://scontent.cdninstagram.com/v/t51.89012-19/pic.png?ig_cache_key=YW5vbnltb3VzX3Byb2ZpbGVfcGlj" />'
        f'<script type="application/json">{json.dumps(payload)}</script>'
    )
    parsed = parse_threads_html(html_page, "ReplyCode2")
    assert parsed.author == "@ellesingapore"
    assert len(parsed.assets) == 1
    assert parsed.assets[0].kind == "video"
    assert parsed.assets[0].url == "https://scontent.cdninstagram.com/v/parent.mp4?a=1&b=2"


def test_parse_threads_ignores_anonymous_profile_avatar_og_image():
    html_page = (
        '<meta property="og:image" content="https://scontent-den2-1.cdninstagram.com/v/t51.89012-19/pic.png?'
        'stp=dst-jpg_tt6&amp;ig_cache_key=YW5vbnltb3VzX3Byb2ZpbGVfcGlj" />'
    )
    parsed = parse_threads_html(html_page, "NoMedia123")
    assert parsed.assets == []
