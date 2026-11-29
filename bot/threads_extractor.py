"""Public Meta Threads (threads.com / threads.net) video, photo, and carousel extractor."""

from __future__ import annotations

import asyncio
import html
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
    urls: tuple[str, ...]  # Ordered fallback CDN URLs for this single item
    width: int = 0
    height: int = 0

    @property
    def url(self) -> str:
        return self.urls[0]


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


def _is_profile_avatar_url(url: str) -> bool:
    low = url.lower()
    return (
        "profile_pic" in low
        or "yw5vbnltb3vz" in low  # base64("anonymous...")
        or "/t51.89012-19/" in low
        or "/t51.2885-19/" in low
    )


def _pick_video_asset(versions: list[dict], max_height: int | None) -> ThreadsAsset | None:
    candidates: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for item in versions:
        if not isinstance(item, dict):
            continue
        url = html.unescape(str(item.get("url") or "")).strip()
        if not url or url in seen or not _is_allowed_threads_cdn(url):
            continue
        seen.add(url)
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        candidates.append((w, h, url))

    if not candidates:
        return None

    # Sort descending by pixel area so highest quality is primary and lower ones act as CDN fallbacks
    candidates.sort(key=lambda c: (c[0] * c[1], c[1]), reverse=True)

    ordered = candidates
    if max_height is not None:
        fitting = [c for c in candidates if c[1] > 0 and min(c[0] or c[1], c[1]) <= max_height]
        if fitting:
            others = [c for c in candidates if c not in fitting]
            ordered = fitting + others

    top_w, top_h, _ = ordered[0]
    return ThreadsAsset(
        kind="video",
        urls=tuple(c[2] for c in ordered[:4]),
        width=top_w,
        height=top_h,
    )


def _pick_photo_asset(image_versions2: dict | None) -> ThreadsAsset | None:
    if not isinstance(image_versions2, dict):
        return None
    raw_cands = image_versions2.get("candidates") or []
    candidates: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for item in raw_cands:
        if not isinstance(item, dict):
            continue
        url = html.unescape(str(item.get("url") or "")).strip()
        if not url or url in seen or not _is_allowed_threads_cdn(url) or _is_profile_avatar_url(url):
            continue
        seen.add(url)
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        candidates.append((w, h, url))

    if not candidates:
        return None

    candidates.sort(key=lambda c: (c[0] * c[1], c[0]), reverse=True)
    top_w, top_h, _ = candidates[0]
    return ThreadsAsset(
        kind="photo",
        urls=tuple(c[2] for c in candidates[:3]),
        width=top_w,
        height=top_h,
    )


def _extract_media_from_post_node(post: dict, max_height: int | None) -> list[ThreadsAsset]:
    assets: list[ThreadsAsset] = []
    carousel = post.get("carousel_media") or []
    if isinstance(carousel, list) and carousel:
        for child in carousel[:10]:
            if not isinstance(child, dict):
                continue
            vid = _pick_video_asset(child.get("video_versions") or [], max_height)
            if vid:
                assets.append(vid)
                continue
            pic = _pick_photo_asset(child.get("image_versions2"))
            if pic:
                assets.append(pic)
        if assets:
            return assets

    vid = _pick_video_asset(post.get("video_versions") or [], max_height)
    if vid:
        return [vid]

    pic = _pick_photo_asset(post.get("image_versions2"))
    if pic:
        return [pic]

    # Check quoted or reposted post attached inside text_post_app_info.share_info
    share_info = (post.get("text_post_app_info") or {}).get("share_info") or {}
    for nested_key in ("quoted_post", "reposted_post"):
        nested = share_info.get(nested_key)
        if isinstance(nested, dict):
            nested_assets = _extract_media_from_post_node(nested, max_height)
            if nested_assets:
                return nested_assets

    return []


def _format_post_result(post: dict, shortcode: str | None, assets: list[ThreadsAsset]) -> ThreadsParseResult:
    raw_caption = ((post.get("caption") or {}).get("text") or "").strip()
    first_line = next((ln.strip() for ln in raw_caption.splitlines() if ln.strip()), "")
    title = first_line[:140] if first_line else f"Threads post {shortcode or ''}".strip()
    username = (post.get("user") or {}).get("username")
    author = f"@{username}" if username else None
    return ThreadsParseResult(title=title, author=author, assets=assets[:10])


def parse_threads_html(
    page_html: str,
    shortcode: str | None,
    *,
    max_height: int | None = None,
) -> ThreadsParseResult:
    """Extract media from the target Threads post, its quoted/reposted post, or parent thread post."""
    exact_posts: list[dict] = []
    same_script_posts: list[dict] = []

    def _walk(obj: object, target_list: list[dict]) -> None:
        if isinstance(obj, dict):
            code = obj.get("code")
            has_media_fields = (
                "video_versions" in obj or "image_versions2" in obj or "carousel_media" in obj
            )
            if has_media_fields and isinstance(code, str):
                target_list.append(obj)
            for value in obj.values():
                _walk(value, target_list)
        elif isinstance(obj, list):
            for entry in obj:
                _walk(entry, target_list)

    for script_body in _JSON_SCRIPT_RE.findall(page_html):
        if "video_versions" not in script_body and "image_versions2" not in script_body:
            continue
        if shortcode and shortcode not in script_body:
            continue
        try:
            parsed = json.loads(script_body)
        except json.JSONDecodeError:
            continue

        found_here: list[dict] = []
        _walk(parsed, found_here)
        for post in found_here:
            if shortcode is None or post.get("code") == shortcode:
                exact_posts.append(post)
            else:
                same_script_posts.append(post)

    # 1. Exact post (including its quoted_post / reposted_post)
    for post in exact_posts:
        assets = _extract_media_from_post_node(post, max_height)
        if assets:
            return _format_post_result(post, shortcode, assets)

    # 2. Parent / sibling post in the exact same thread script (handles reply links to video/photo posts!)
    for post in same_script_posts:
        assets = _extract_media_from_post_node(post, max_height)
        if assets:
            return _format_post_result(post, post.get("code") or shortcode, assets)

    # 3. OpenGraph fallback (strictly HTML-unescaped and skipping profile avatars)
    og_vid = _OG_VIDEO_RE.search(page_html)
    if og_vid:
        clean_vid = html.unescape(og_vid.group(1)).strip()
        if _is_allowed_threads_cdn(clean_vid):
            return ThreadsParseResult(
                title=f"Threads post {shortcode or ''}".strip(),
                author=None,
                assets=[ThreadsAsset(kind="video", urls=(clean_vid,))],
            )

    og_img = _OG_IMAGE_RE.search(page_html)
    if og_img:
        clean_img = html.unescape(og_img.group(1)).strip()
        if _is_allowed_threads_cdn(clean_img) and not _is_profile_avatar_url(clean_img):
            return ThreadsParseResult(
                title=f"Threads post {shortcode or ''}".strip(),
                author=None,
                assets=[ThreadsAsset(kind="photo", urls=(clean_img,))],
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
    page_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Mode": "navigate",
    }
    media_headers = {
        "User-Agent": page_headers["User-Agent"],
        "Accept": "*/*",
        "Referer": "https://www.threads.com/",
    }

    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout_seconds) as client:
        try:
            resp = await client.get(target_url, headers=page_headers)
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
        last_http_err: Exception | None = None

        for idx, asset in enumerate(assets_to_fetch, start=1):
            ext = ".mp4" if asset.kind == "video" else ".jpg"
            file_path = out_dir / f"threads_{code_tag}_{idx}{ext}"
            fetched = False

            for candidate_url in asset.urls:
                total = 0
                try:
                    async with client.stream("GET", candidate_url, headers=media_headers) as media_resp:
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
                                    raise ThreadsExtractError(
                                        "Threads media exceeds Telegram's 50 MB upload limit."
                                    )
                                fp.write(chunk)
                    if file_path.is_file() and file_path.stat().st_size > 0:
                        fetched = True
                        break
                except httpx.HTTPError as exc:
                    last_http_err = exc
                    logger.warning("Threads CDN candidate failed (%s): %s", candidate_url[:80], exc)
                    continue

            if not fetched:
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
            if last_http_err:
                raise ThreadsExtractError(
                    "Threads CDN blocked this download right now. Please try again in a moment."
                ) from last_http_err
            raise ThreadsExtractError("Could not download media from this Threads post.")

        return parsed.title, parsed.author, downloaded
