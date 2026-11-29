"""Extract public photos and videos from Telegram public channel post links (t.me/<channel>/<id>)."""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_TG_LINK_RE = re.compile(
    r"^https?://(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?(?P<channel>[A-Za-z0-9_]{4,64})/(?P<msg_id>\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
_TG_PRIVATE_RE = re.compile(
    r"^https?://(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/c/(?P<chat_id>\d+)/(?:(?P<topic_id>\d+)/)?(?P<msg_id>\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)

_PHOTO_STYLE_RE = re.compile(
    r'class="[^"]*tgme_widget_message_photo_wrap[^"]*"[^>]*style="[^"]*background-image:url\([\'"]?(https?://[^\'")\s]+)[\'"]?\)',
    re.IGNORECASE,
)
_VIDEO_SRC_RE = re.compile(
    r'<(?:video|source)[^>]+src=["\'](https?://[^"\']+)["\']',
    re.IGNORECASE,
)
_TEXT_DIV_RE = re.compile(
    r'<div[^>]+class="[^"]*tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_OWNER_RE = re.compile(
    r'<a[^>]+class="[^"]*tgme_widget_message_owner_name[^"]*"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")

_ALLOWED_TG_MEDIA_SUFFIXES = (
    "telesco.pe",
    "cdn-telegram.org",
    "telegram.org",
    "t.me",
)


class TelegramExtractError(RuntimeError):
    """Raised when a Telegram link cannot be extracted publicly."""


@dataclass(frozen=True)
class TelegramPostSpec:
    channel: str
    message_id: int

    @property
    def embed_url(self) -> str:
        return f"https://t.me/{self.channel}/{self.message_id}?embed=1&mode=tme"


@dataclass(frozen=True)
class TelegramExtractedAsset:
    url: str
    kind: str  # "photo" | "video"


@dataclass(frozen=True)
class TelegramEmbedParseResult:
    title: str
    author: str | None
    assets: list[TelegramExtractedAsset]
    media_too_big_hint: bool


@dataclass(frozen=True)
class TelegramPrivatePostSpec:
    internal_chat_id: int
    message_id: int

    @property
    def chat_id(self) -> int:
        return int(f"-100{self.internal_chat_id}")


def parse_private_telegram_link(url: str) -> TelegramPrivatePostSpec | None:
    """Parse private group/channel links like https://t.me/c/1234567890/42 or .../topic/42."""
    match = _TG_PRIVATE_RE.match(url.strip())
    if not match:
        return None
    return TelegramPrivatePostSpec(
        internal_chat_id=int(match.group("chat_id")),
        message_id=int(match.group("msg_id")),
    )


def parse_telegram_link(url: str) -> TelegramPostSpec:
    cleaned = url.strip()
    if _TG_PRIVATE_RE.match(cleaned):
        raise TelegramExtractError(
            "Private Telegram group/channel links (t.me/c/...) require adding this bot to that group.\n"
            "Add me to the group and paste the link again, or forward the photo/video directly to me!"
        )
    match = _TG_LINK_RE.match(cleaned)
    if not match:
        raise TelegramExtractError(
            "Invalid Telegram post link. Send a public post link like https://t.me/channel_name/123 "
            "or a private group link (after adding me to that group)."
        )
    return TelegramPostSpec(channel=match.group("channel"), message_id=int(match.group("msg_id")))


def _is_allowed_telegram_cdn(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _ALLOWED_TG_MEDIA_SUFFIXES)


def _strip_html(raw: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    text = _TAG_STRIP_RE.sub("", text)
    return html.unescape(text).strip()


def parse_telegram_embed_html(page_html: str, channel: str, msg_id: int) -> TelegramEmbedParseResult:
    """Extract public media URLs and caption from Telegram's embed HTML."""
    assets: list[TelegramExtractedAsset] = []
    seen_urls: set[str] = set()

    for vid_url in _VIDEO_SRC_RE.findall(page_html):
        clean_url = html.unescape(vid_url).strip()
        if clean_url not in seen_urls and _is_allowed_telegram_cdn(clean_url):
            seen_urls.add(clean_url)
            assets.append(TelegramExtractedAsset(url=clean_url, kind="video"))

    for photo_url in _PHOTO_STYLE_RE.findall(page_html):
        clean_url = html.unescape(photo_url).strip()
        if clean_url not in seen_urls and _is_allowed_telegram_cdn(clean_url):
            seen_urls.add(clean_url)
            assets.append(TelegramExtractedAsset(url=clean_url, kind="photo"))

    owner_match = _OWNER_RE.search(page_html)
    author = _strip_html(owner_match.group(1)) if owner_match else f"@{channel}"

    text_match = _TEXT_DIV_RE.search(page_html)
    caption = _strip_html(text_match.group(1)) if text_match else ""
    first_line = next((ln.strip() for ln in caption.splitlines() if ln.strip()), "")
    title = first_line[:120] if first_line else f"Telegram post {channel}/{msg_id}"

    too_big = "media is too big" in page_html.lower() or "view in telegram" in page_html.lower()
    return TelegramEmbedParseResult(
        title=title,
        author=author,
        assets=assets[:10],
        media_too_big_hint=too_big,
    )


async def fetch_telegram_public_media(
    *,
    url: str,
    out_dir: Path,
    max_file_bytes: int,
    timeout_seconds: int = 30,
) -> tuple[str, str | None, list[tuple[Path, str]]]:
    """Download public photo/video assets from a public t.me/<channel>/<id> link."""
    spec = parse_telegram_link(url)
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; MediaSaverBot/1.0)",
        "Accept-Language": "en-US,en;q=0.9",
    }

    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout_seconds, headers=headers) as client:
        try:
            resp = await client.get(spec.embed_url)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise TelegramExtractError(f"Could not load public Telegram post: {exc}") from exc

        parsed = parse_telegram_embed_html(resp.text, spec.channel, spec.message_id)
        if not parsed.assets:
            if parsed.media_too_big_hint:
                raise TelegramExtractError(
                    "Telegram's public web preview doesn't expose full downloads for large videos (>20 MB).\n"
                    "💡 Tip: Simply forward that message directly to this bot to save it!"
                )
            raise TelegramExtractError(
                "No downloadable photo or video found at this Telegram link. "
                "Make sure the channel is public and the post contains media, or forward the message to me."
            )

        downloaded: list[tuple[Path, str]] = []
        for idx, asset in enumerate(parsed.assets, start=1):
            ext = ".mp4" if asset.kind == "video" else ".jpg"
            target = out_dir / f"tg_{spec.channel}_{spec.message_id}_{idx}{ext}"
            total = 0
            async with client.stream("GET", asset.url) as media_resp:
                media_resp.raise_for_status()
                content_type = (media_resp.headers.get("content-type") or "").lower()
                if asset.kind == "photo":
                    if "png" in content_type:
                        target = target.with_suffix(".png")
                    elif "webp" in content_type:
                        target = target.with_suffix(".webp")
                with target.open("wb") as fp:
                    async for chunk in media_resp.aiter_bytes(chunk_size=65536):
                        total += len(chunk)
                        if total > max_file_bytes:
                            raise TelegramExtractError(
                                "Media file exceeds Telegram Bot API's 50 MB upload limit."
                            )
                        fp.write(chunk)
            if target.is_file() and target.stat().st_size > 0:
                downloaded.append((target, asset.kind))

        if not downloaded:
            raise TelegramExtractError("Could not download media from this Telegram post.")

        return parsed.title, parsed.author, downloaded
