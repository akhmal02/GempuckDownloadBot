"""Strict SSRF-safe URL extraction and platform classification."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlparse


class SourcePlatform(str, Enum):
    YOUTUBE = "youtube"
    TIKTOK = "tiktok"
    FACEBOOK = "facebook"
    INSTAGRAM = "instagram"
    THREADS = "threads"
    TWITTER = "twitter"
    TELEGRAM = "telegram"


PLATFORM_LABELS: dict[SourcePlatform, tuple[str, str]] = {
    SourcePlatform.YOUTUBE: ("🔴", "YouTube"),
    SourcePlatform.TIKTOK: ("🎵", "TikTok"),
    SourcePlatform.FACEBOOK: ("🔵", "Facebook"),
    SourcePlatform.INSTAGRAM: ("🟣", "Instagram"),
    SourcePlatform.THREADS: ("🧵", "Threads"),
    SourcePlatform.TWITTER: ("✖️", "Twitter / X"),
    SourcePlatform.TELEGRAM: ("✈️", "Telegram"),
}

_URL_REGEX = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)

_DOMAIN_MAP: dict[SourcePlatform, tuple[str, ...]] = {
    SourcePlatform.YOUTUBE: (
        "youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
    ),
    SourcePlatform.TIKTOK: (
        "tiktok.com",
        "tiktokv.com",
    ),
    SourcePlatform.FACEBOOK: (
        "facebook.com",
        "fb.watch",
        "fb.com",
    ),
    SourcePlatform.INSTAGRAM: (
        "instagram.com",
        "instagr.am",
    ),
    SourcePlatform.THREADS: (
        "threads.com",
        "threads.net",
    ),
    SourcePlatform.TWITTER: (
        "x.com",
        "twitter.com",
        "fxtwitter.com",
        "vxtwitter.com",
        "fixupx.com",
        "fixvx.com",
        "t.co",
    ),
    SourcePlatform.TELEGRAM: (
        "t.me",
        "telegram.me",
        "telegram.dog",
    ),
}


@dataclass(frozen=True)
class ParsedLink:
    url: str
    platform: SourcePlatform
    host: str

    @property
    def emoji(self) -> str:
        return PLATFORM_LABELS[self.platform][0]

    @property
    def label(self) -> str:
        return PLATFORM_LABELS[self.platform][1]

    @property
    def prefers_gallery_first(self) -> bool:
        """Return True for URLs that are typically photo-only posts or carousels."""
        lower = self.url.lower()
        if self.platform == SourcePlatform.TIKTOK and "/photo/" in lower:
            return True
        if self.platform == SourcePlatform.FACEBOOK and (
            "/photo" in lower or "photo.php" in lower or "/posts/" in lower
        ):
            return False  # Try yt-dlp first in case FB post has video; auto-fallback to gallery-dl
        return False


def _host_matches(host: str, base_domain: str) -> bool:
    return host == base_domain or host.endswith(f".{base_domain}")


def classify_url(raw_url: str) -> ParsedLink | None:
    """Validate scheme + host against supported platforms only (prevents SSRF)."""
    cleaned = raw_url.strip().rstrip(".,;:!?")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        return None
    if not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None

    host = parsed.hostname.lower().rstrip(".")
    for platform, domains in _DOMAIN_MAP.items():
        if any(_host_matches(host, dom) for dom in domains):
            # Normalize mirror links back to x.com for consistent yt-dlp/gallery-dl handling
            normalized_url = cleaned
            if platform == SourcePlatform.TWITTER and host in {
                "fxtwitter.com",
                "vxtwitter.com",
                "fixupx.com",
                "fixvx.com",
            }:
                normalized_url = re.sub(
                    r"^https?://[^/]+",
                    "https://x.com",
                    cleaned,
                    flags=re.IGNORECASE,
                )
            return ParsedLink(url=normalized_url, platform=platform, host=host)
    return None


def extract_supported_link(text: str | None) -> ParsedLink | None:
    """Find the first supported social media URL inside a user message."""
    if not text:
        return None
    for match in _URL_REGEX.finditer(text):
        candidate = classify_url(match.group(0))
        if candidate is not None:
            return candidate
    return None


def extract_any_url(text: str | None) -> str | None:
    """Return the first HTTP(S) URL in text, regardless of platform."""
    if not text:
        return None
    match = _URL_REGEX.search(text)
    return match.group(0).rstrip(".,;:!?") if match else None
