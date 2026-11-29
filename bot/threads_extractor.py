"""Public Meta Threads (threads.com / threads.net) video, photo, and carousel extractor."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_THREADS_CODE_RE = re.compile(
    r"https?://(?:www\.|m\.)?threads\.(?:com|net)/(?:@[^/]+/post|t)/(?P<code>[A-Za-z0-9_-]{5,32})",
    re.IGNORECASE,
)
_JSON_SCRIPT_RE = re.compile(
    r'<script[^>]+type=["\']application/json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_OG_VIDEO_RE = re.compile(
    r'<meta[^>]+property=["\']og:video["\'][^>]+content=["\'](https?://[^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https?://[^"\']+)["\']',
    re.IGNORECASE,
)

_ALLOWED_THREADS_CDN_SUFFIXES = (
    "cdninstagram.com",
    "fbcdn.net",
)


class ThreadsExtractError(RuntimeError):
    """Raised when a Threads post cannot be extracted."""


@dataclass(frozen=True)
class ThreadsAsset:
    kind: str  # "video" | "photo"
    url: str
    width: int = 0
    height: int = 0


@dataclass(frozen=True)
class ThreadsParseResult:
    title: str
    author: str | None
    assets: list[ThreadsAsset]


def extract_threads_shortcode(url: str) -> str | None:
    match = _THREADS_CODE_RE.search(url)
    return match.group("code") if match else None


def normalize_threads_url(url: str) -> str:
    return re.sub(
        r"^(https?://(?:www\.|m\.)?)threads\.net",
        r"\1threads.com",
        url.strip(),
        flags=re.IGNORECASE,
    )


def _is_allowed_threads_cdn(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _ALLOWED_THREADS_CDN_SUFFIXES)


def _pick_best_video(versions: list[dict], max_height: int | None) -> ThreadsAsset | None:
    candidates: list[ThreadsAsset] = []
    for item in versions:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url or not _is_allowed_threads_cdn(url):
            continue
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        candidates.append(ThreadsAsset(kind="video", url=url, width=w, height=h))

    if not candidates:
        return None

    if max_height is not None:
        fitting = [c for c in candidates if c.height > 0 and min(c.width or c.height, c.height) <= max_height]
        if fitting:
            return max(fitting, key=lambda c: (c.width * c.height, c.height))

    return max(candidates, key=lambda c: (c.width * c.height, c.height))


def _pick_best_photo(image_versions2: dict | None) -> ThreadsAsset | None:
    if not isinstance(image_versions2, dict):
        return None
    raw_cands = image_versions2.get("candidates") or []
    candidates: list[ThreadsAsset] = []
    for item in raw_cands:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url or not _is_allowed_threads_cdn(url):
            continue
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        candidates.append(ThreadsAsset(kind="photo", url=url, width=w, height=h))
    if not candidates:
        return None
    return max(candidates, key=lambda c: (c.width * c.height, c.width))


def _extract_media_from_post_node(post: dict, max_height: int | None) -> list[ThreadsAsset]:
    assets: list[ThreadsAsset] = []
    carousel = post.get("carousel_media") or []
    if isinstance(carousel, list) and carousel:
        for child in carousel[:10]:
            if not isinstance(child, dict):
                continue
            vid = _pick_best_video(child.get("video_versions") or [], max_height)
            if vid:
                assets.append(vid)
                continue
            pic = _pick_best_photo(child.get("image_versions2"))
            if pic:
                assets.append(pic)
        return assets

    vid = _pick_best_video(post.get("video_versions") or [], max_height)
    if vid:
        return [vid]

    pic = _pick_best_photo(post.get("image_versions2"))
    if pic:
        return [pic]

    return []


def parse_threads_html(
    page_html: str,
    shortcode: str | None,
    *,
    max_height: int | None = None,
) -> ThreadsParseResult:
    """Extract media assets, title, and author from Threads embedded application/json payloads."""
    matched_posts: list[dict] = []

    def _walk(obj: object) -> None:
        if isinstance(obj, dict):
            code = obj.get("code")
            has_media_fields = (
                "video_versions" in obj or "image_versions2" in obj or "carousel_media" in obj
            )
            if has_media_fields and isinstance(code, str):
                if shortcode is None or code == shortcode:
                    matched_posts.append(obj)
            for value in obj.values():
                _walk(value)
        elif isinstance(obj, list):
            for entry in obj:
                _walk(entry)

    for script_body in _JSON_SCRIPT_RE.findall(page_html):
        if "video_versions" not in script_body and "image_versions2" not in script_body:
            continue
        if shortcode and shortcode not in script_body:
            continue
        try:
            parsed = json.loads(script_body)
        except json.JSONDecodeError:
            continue
        _walk(parsed)

    for post in matched_posts:
        assets = _extract_media_from_post_node(post, max_height)
        if assets:
            raw_caption = ((post.get("caption") or {}).get("text") or "").strip()
            first_line = next((ln.strip() for ln in raw_caption.splitlines() if ln.strip()), "")
            title = first_line[:140] if first_line else f"Threads post {shortcode or ''}".strip()
            username = (post.get("user") or {}).get("username")
            author = f"@{username}" if username else None
            return ThreadsParseResult(title=title, author=author, assets=assets[:10])

    # Fallback to OpenGraph meta tags (skipping generic Threads brand icons)
    og_vid = _OG_VIDEO_RE.search(page_html)
    if og_vid and _is_allowed_threads_cdn(og_vid.group(1)):
        return ThreadsParseResult(
            title=f"Threads post {shortcode or ''}".strip(),
            author=None,
            assets=[ThreadsAsset(kind="video", url=og_vid.group(1))],
        )

    og_img = _OG_IMAGE_RE.search(page_html)
    if og_img and _is_allowed_threads_cdn(og_img.group(1)):
        return ThreadsParseResult(
            title=f"Threads post {shortcode or ''}".strip(),
            author=None,
            assets=[ThreadsAsset(kind="photo", url=og_img.group(1))],
        )

    return ThreadsParseResult(title="Threads post", author=None, assets=[])


async def fetch_threads_media(
    *,
    url: str,
    out_dir: Path,
    max_file_bytes: int,
    max_height: int | None = None,
    extract_mp3: bool = False,
    ffmpeg_path: str | None = None,
    timeout_seconds: int = 45,
) -> tuple[str, str | None, list[tuple[Path, str]]]:
    """Download public video(s), photo(s), or MP3 audio from a Meta Threads post."""
    target_url = normalize_threads_url(url)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Mode": "navigate",
    }

    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout_seconds, headers=headers) as client:
        try:
            resp = await client.get(target_url)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ThreadsExtractError(f"Could not open Threads post: {exc}") from exc

        shortcode = extract_threads_shortcode(str(resp.url)) or extract_threads_shortcode(target_url)
        parsed = parse_threads_html(resp.text, shortcode, max_height=max_height)

        if not parsed.assets:
            raise ThreadsExtractError(
                "No downloadable photo or video found in this Threads post "
                "(it may be text-only or from a private account)."
            )

        if extract_mp3:
            video_assets = [a for a in parsed.assets if a.kind == "video"]
            if not video_assets:
                raise ThreadsExtractError("This Threads post has no video to extract MP3 audio from.")
            assets_to_fetch = [video_assets[0]]
        else:
            assets_to_fetch = parsed.assets

        code_tag = shortcode or "post"
        downloaded: list[tuple[Path, str]] = []
        for idx, asset in enumerate(assets_to_fetch, start=1):
            ext = ".mp4" if asset.kind == "video" else ".jpg"
            file_path = out_dir / f"threads_{code_tag}_{idx}{ext}"
            total = 0
            async with client.stream("GET", asset.url) as media_resp:
                media_resp.raise_for_status()
                ctype = (media_resp.headers.get("content-type") or "").lower()
                if asset.kind == "photo":
                    if "png" in ctype:
                        file_path = file_path.with_suffix(".png")
                    elif "webp" in ctype:
                        file_path = file_path.with_suffix(".webp")
                with file_path.open("wb") as fp:
                    async for chunk in media_resp.aiter_bytes(chunk_size=65536):
                        total += len(chunk)
                        if total > max_file_bytes:
                            raise ThreadsExtractError("Threads media exceeds Telegram's 50 MB upload limit.")
                        fp.write(chunk)

            if not file_path.is_file() or file_path.stat().st_size == 0:
                continue

            if extract_mp3 and asset.kind == "video" and ffmpeg_path:
                mp3_path = out_dir / f"threads_{code_tag}.mp3"
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(file_path),
                    "-vn",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    str(mp3_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    _, err_b = await asyncio.wait_for(proc.communicate(), timeout=60)
                except asyncio.TimeoutError as exc:
                    proc.kill()
                    await proc.wait()
                    raise ThreadsExtractError("Timed out converting Threads video to MP3.") from exc
                if proc.returncode != 0 or not mp3_path.is_file():
                    raise ThreadsExtractError(
                        f"Could not extract MP3 audio: {err_b.decode('utf-8', errors='replace')[:180]}"
                    )
                downloaded.append((mp3_path, "audio"))
            else:
                downloaded.append((file_path, asset.kind))

        if not downloaded:
            raise ThreadsExtractError("Could not download media from this Threads post.")

        return parsed.title, parsed.author, downloaded
