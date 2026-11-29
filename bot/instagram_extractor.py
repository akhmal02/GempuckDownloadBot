"""Public Instagram embed fallback & share-link redirect resolver."""

from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_IG_SHORTCODE_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:instagram\.com|instagr\.am)/(?:reel|reels|p|tv)/(?P<code>[A-Za-z0-9_-]{5,32})",
    re.IGNORECASE,
)
_JSON_VIDEO_URL_RE = re.compile(r'"video_url"\s*:\s*"(https?:\\?/\\?/[^"]+)"')
_JSON_DISPLAY_URL_RE = re.compile(r'"display_url"\s*:\s*"(https?:\\?/\\?/[^"]+)"')
_HTML_VIDEO_SRC_RE = re.compile(r'<(?:video|source)[^>]+src=["\'](https?://[^"\']+)["\']', re.IGNORECASE)
_HTML_EMBED_IMG_RE = re.compile(
    r'<img[^>]+class="[^"]*EmbeddedMediaImage[^"]*"[^>]+src=["\'](https?://[^"\']+)["\']',
    re.IGNORECASE,
)
_CAPTION_RE = re.compile(
    r'<div[^>]+class="[^"]*Caption[^"]*"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")

_ALLOWED_IG_CDN_SUFFIXES = (
    "cdninstagram.com",
    "fbcdn.net",
)


class InstagramExtractError(RuntimeError):
    """Raised when public Instagram embed extraction yields no media."""


@dataclass(frozen=True)
class InstagramEmbedResult:
    title: str
    assets: list[tuple[str, str]]  # [(url, "video"|"photo")]


def extract_instagram_shortcode(url: str) -> str | None:
    match = _IG_SHORTCODE_RE.search(url)
    return match.group("code") if match else None


def _is_allowed_instagram_cdn(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _ALLOWED_IG_CDN_SUFFIXES)


def _decode_json_url(raw: str) -> str:
    try:
        decoded = json.loads(f'"{raw}"')
    except Exception:
        decoded = raw.replace(r"\/", "/").replace(r"\u0026", "&")
    return html.unescape(decoded).strip()


def parse_instagram_embed_html(page_html: str, shortcode: str) -> InstagramEmbedResult:
    """Extract public video/photo CDN URLs from Instagram's official embed page."""
    assets: list[tuple[str, str]] = []
    seen: set[str] = set()

    for raw in _JSON_VIDEO_URL_RE.findall(page_html):
        url = _decode_json_url(raw)
        if url not in seen and _is_allowed_instagram_cdn(url):
            seen.add(url)
            assets.append((url, "video"))

    for raw in _HTML_VIDEO_SRC_RE.findall(page_html):
        url = html.unescape(raw).strip()
        if url not in seen and _is_allowed_instagram_cdn(url):
            seen.add(url)
            assets.append((url, "video"))

    # Only fall back to photos if no video was found (avoids grabbing video poster thumbnail as extra photo)
    if not assets:
        for raw in _JSON_DISPLAY_URL_RE.findall(page_html):
            url = _decode_json_url(raw)
            if url not in seen and _is_allowed_instagram_cdn(url):
                seen.add(url)
                assets.append((url, "photo"))
        for raw in _HTML_EMBED_IMG_RE.findall(page_html):
            url = html.unescape(raw).strip()
            if url not in seen and _is_allowed_instagram_cdn(url):
                seen.add(url)
                assets.append((url, "photo"))

    title = f"Instagram {shortcode}"
    cap_match = _CAPTION_RE.search(page_html)
    if cap_match:
        cleaned = html.unescape(_TAG_STRIP_RE.sub(" ", cap_match.group(1)))
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned:
            title = cleaned[:120]

    return InstagramEmbedResult(title=title, assets=assets[:10])


async def resolve_share_redirect(url: str, timeout_seconds: int = 15) -> str:
    """Resolve Instagram/Facebook /share/ redirect links to their canonical URL."""
    lower = url.lower()
    if "/share/" not in lower and "fb.watch" not in lower and "instagr.am" not in lower:
        return url

    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
    }
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout_seconds, headers=headers) as client:
            resp = await client.get(url)
            final_url = str(resp.url)
            if final_url.startswith(("http://", "https://")) and "login" not in final_url.lower():
                return final_url
    except Exception as exc:
        logger.debug("Share redirect resolution skipped for %s: %s", url, exc)
    return url


async def fetch_instagram_public_embed(
    *,
    url: str,
    out_dir: Path,
    max_file_bytes: int,
    timeout_seconds: int = 30,
) -> tuple[str, list[tuple[Path, str]]]:
    """Fallback downloader using Instagram's official public /embed/captioned/ page."""
    resolved = await resolve_share_redirect(url)
    shortcode = extract_instagram_shortcode(resolved)
    if not shortcode:
        raise InstagramExtractError("Could not find Instagram post/reel ID in this link.")

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    embed_candidates = [
        f"https://www.instagram.com/p/{shortcode}/embed/captioned/",
        f"https://www.instagram.com/reel/{shortcode}/embed/captioned/",
    ]

    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout_seconds, headers=headers) as client:
        parsed: InstagramEmbedResult | None = None
        for embed_url in embed_candidates:
            try:
                resp = await client.get(embed_url)
                if resp.status_code == 200:
                    candidate = parse_instagram_embed_html(resp.text, shortcode)
                    if candidate.assets:
                        parsed = candidate
                        break
            except httpx.HTTPError as exc:
                logger.debug("Instagram embed attempt failed (%s): %s", embed_url, exc)

        if parsed is None or not parsed.assets:
            raise InstagramExtractError(
                "Instagram blocked this download without login on this server.\n"
                "Make sure the post is public, try another link, or add Instagram cookies in Render settings."
            )

        downloaded: list[tuple[Path, str]] = []
        for idx, (asset_url, kind) in enumerate(parsed.assets, start=1):
            ext = ".mp4" if kind == "video" else ".jpg"
            target = out_dir / f"ig_{shortcode}_{idx}{ext}"
            total = 0
            async with client.stream("GET", asset_url) as media_resp:
                media_resp.raise_for_status()
                with target.open("wb") as fp:
                    async for chunk in media_resp.aiter_bytes(chunk_size=65536):
                        total += len(chunk)
                        if total > max_file_bytes:
                            raise InstagramExtractError("Video exceeds Telegram's 50 MB upload limit.")
                        fp.write(chunk)
            if target.is_file() and target.stat().st_size > 0:
                downloaded.append((target, kind))

        if not downloaded:
            raise InstagramExtractError("Could not download media from Instagram embed.")

        return parsed.title, downloaded
