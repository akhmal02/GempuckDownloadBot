"""Unified multi-platform media downloader (yt-dlp + gallery-dl + FxTwitter public API + Telegram embed)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PIL import Image

from bot.binaries import MediaBinaries
from bot.instagram_extractor import (
    InstagramExtractError,
    fetch_instagram_public_embed,
    resolve_share_redirect,
)
from bot.platforms import ParsedLink, SourcePlatform, classify_url
from bot.telegram_extractor import TelegramExtractError, fetch_telegram_public_media
from bot.threads_extractor import ThreadsExtractError, fetch_threads_media

logger = logging.getLogger(__name__)

IMAGE_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})
VIDEO_EXTS: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v"})
AUDIO_EXTS: frozenset[str] = frozenset({".mp3", ".m4a", ".ogg", ".opus", ".wav"})

_TWITTER_STATUS_RE = re.compile(
    r"^https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/(?P<user>[^/]+)/status/(?P<tweet_id>\d+)",
    re.IGNORECASE,
)


class DownloadQuality(str, Enum):
    BEST = "best"
    HD_720 = "720p"
    SD_480 = "480p"
    AUDIO_MP3 = "audio"


QUALITY_LABELS: dict[DownloadQuality, str] = {
    DownloadQuality.BEST: "🎬 Best / 1080p",
    DownloadQuality.HD_720: "📺 720p HD",
    DownloadQuality.SD_480: "📱 480p Small",
    DownloadQuality.AUDIO_MP3: "🎵 MP3 Audio",
}


class DownloadError(RuntimeError):
    """User-facing download error with optional audio-fallback suggestion."""

    def __init__(self, message: str, *, offer_audio_fallback: bool = False) -> None:
        super().__init__(message)
        self.offer_audio_fallback = offer_audio_fallback


@dataclass(frozen=True)
class MediaItem:
    path: Path
    kind: str  # "video" | "photo" | "audio"
    size_bytes: int
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    thumbnail_path: Path | None = None


@dataclass(frozen=True)
class DownloadBundle:
    platform: SourcePlatform
    title: str
    author: str | None
    source_url: str
    items: list[MediaItem]
    extractor_used: str


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024.0
    if kb < 1024.0:
        return f"{kb:.1f} KB"
    return f"{kb / 1024.0:.2f} MB"


def build_ytdlp_format_selector(quality: DownloadQuality, max_upload_bytes: int) -> str:
    """Select best Android-friendly MP4 stream matching chosen resolution inside Telegram's cap."""
    if quality == DownloadQuality.AUDIO_MP3:
        return "bestaudio/best"

    max_mb = max(10, int(max_upload_bytes // (1024 * 1024)))
    video_mb = max(8, max_mb - 2)

    if quality == DownloadQuality.SD_480:
        return (
            f"bv*[vcodec^=avc1][height<=480][filesize<={video_mb}M]+ba[acodec^=mp4a]/"
            f"bv*[height<=480][filesize<={video_mb}M]+ba/"
            f"b[ext=mp4][height<=480][filesize<={max_mb}M]/"
            f"b[height<=480][filesize<={max_mb}M]/"
            f"bv*[height<=480]+ba/b[height<=480]/b[ext=mp4]/b"
        )

    if quality == DownloadQuality.HD_720:
        return (
            f"bv*[vcodec^=avc1][height<=720][filesize<={video_mb}M]+ba[acodec^=mp4a]/"
            f"bv*[height<=720][filesize<={video_mb}M]+ba/"
            f"b[ext=mp4][height<=720][filesize<={max_mb}M]/"
            f"b[height<=720][filesize<={max_mb}M]/"
            f"bv*[height<=720]+ba/b[height<=720]/b[ext=mp4]/b"
        )

    return (
        f"bv*[vcodec^=avc1][height<=1080][filesize<={video_mb}M]+ba[acodec^=mp4a]/"
        f"bv*[height<=1080][filesize<={video_mb}M]+ba/"
        f"bv*[vcodec^=avc1][height<=720][filesize<={video_mb}M]+ba[acodec^=mp4a]/"
        f"b[ext=mp4][height<=1080][filesize<={max_mb}M]/"
        f"b[filesize<={max_mb}M]/"
        f"bv*[height<=1080]+ba/b[ext=mp4]/b"
    )


async def _run_subprocess(
    cmd: list[str],
    *,
    timeout_seconds: int,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise DownloadError(f"Download timed out after {timeout_seconds}s. Try a shorter clip.") from exc

    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


async def probe_video_metadata(
    video_path: Path,
    binaries: MediaBinaries,
) -> tuple[int | None, int | None, int | None]:
    """Return (width, height, duration_sec) using ffprobe."""
    cmd = [
        binaries.ffprobe_path,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    code, stdout, _ = await _run_subprocess(cmd, timeout_seconds=20)
    if code != 0:
        return None, None, None
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return None, None, None

    width: int | None = None
    height: int | None = None
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video":
            w = int(stream.get("width") or 0)
            h = int(stream.get("height") or 0)
            if w > 0 and h > 0:
                width, height = w, h
            break

    duration: int | None = None
    raw_dur = (data.get("format") or {}).get("duration")
    if raw_dur is not None:
        try:
            duration = max(1, int(round(float(raw_dur))))
        except (ValueError, TypeError):
            duration = None

    return width, height, duration


async def generate_video_thumbnail(
    video_path: Path,
    thumb_path: Path,
    binaries: MediaBinaries,
    duration: int | None = None,
) -> Path | None:
    seek = "00:00:00.2" if (duration is None or duration >= 1) else "00:00:00.0"
    cmd = [
        binaries.ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        seek,
        "-i",
        str(video_path),
        "-vframes",
        "1",
        "-vf",
        "scale=320:320:force_original_aspect_ratio=decrease",
        "-q:v",
        "4",
        str(thumb_path),
    ]
    try:
        code, _, _ = await _run_subprocess(cmd, timeout_seconds=20)
    except DownloadError:
        return None
    if code == 0 and thumb_path.is_file() and thumb_path.stat().st_size <= 200_000:
        return thumb_path
    return None


def _generate_photo_thumbnail(photo_path: Path, thumb_path: Path) -> Path | None:
    try:
        with Image.open(photo_path) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((320, 320), Image.Resampling.LANCZOS)
            rgb.save(thumb_path, format="JPEG", quality=80, optimize=True)
        if thumb_path.is_file() and thumb_path.stat().st_size <= 200_000:
            return thumb_path
    except Exception:
        pass
    return None


async def _build_media_item(
    file_path: Path,
    kind: str,
    binaries: MediaBinaries,
    out_dir: Path,
    idx: int,
) -> MediaItem:
    size = file_path.stat().st_size
    if kind == "video":
        w, h, dur = await probe_video_metadata(file_path, binaries)
        thumb = await generate_video_thumbnail(
            file_path,
            out_dir / f"thumb_{idx}.jpg",
            binaries,
            duration=dur,
        )
        return MediaItem(
            path=file_path,
            kind="video",
            size_bytes=size,
            width=w,
            height=h,
            duration=dur,
            thumbnail_path=thumb,
        )
    if kind == "photo":
        w: int | None = None
        h: int | None = None
        try:
            with Image.open(file_path) as img:
                w, h = img.size
        except Exception:
            pass
        thumb = await asyncio.to_thread(
            _generate_photo_thumbnail,
            file_path,
            out_dir / f"thumb_{idx}.jpg",
        )
        return MediaItem(
            path=file_path,
            kind="photo",
            size_bytes=size,
            width=w,
            height=h,
            thumbnail_path=thumb,
        )
    _, _, dur = await probe_video_metadata(file_path, binaries)
    return MediaItem(path=file_path, kind="audio", size_bytes=size, duration=dur)


def _classify_downloaded_files(directory: Path) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        if path.name.startswith("thumb_") or path.suffix.lower() in {".json", ".part", ".ytdl", ".txt"}:
            continue
        ext = path.suffix.lower()
        if ext in VIDEO_EXTS:
            found.append((path, "video"))
        elif ext in IMAGE_EXTS:
            found.append((path, "photo"))
        elif ext in AUDIO_EXTS:
            found.append((path, "audio"))
    return found


def _friendly_ytdlp_error(stderr: str, platform: SourcePlatform) -> str:
    lower = stderr.lower()
    if "sign in to confirm" in lower or "confirm you're not a bot" in lower or "confirm you’re not a bot" in lower:
        return (
            "YouTube asked for login on this free server IP. "
            "Try another link or add YouTube cookies in Render settings."
        )
    if (
        "empty media response" in lower
        or "rate-limit" in lower
        or "login required" in lower
        or "registered users" in lower
        or "private" in lower
        or "not available" in lower
    ):
        return (
            f"{platform.value.title()} blocked this link without login (or the post is private). "
            "Make sure it's public, try another link, or add cookies in Render settings."
        )
    if "is_live" in lower or "live event" in lower:
        return "Livestreams cannot be downloaded. Wait until the live ends and try again."
    if "file is larger than max-filesize" in lower:
        return "This video is bigger than Telegram's 50 MB limit."
    first_err = next(
        (ln.replace("ERROR:", "").strip() for ln in stderr.splitlines() if "ERROR:" in ln),
        stderr.strip()[:220],
    )
    return first_err or "Could not download from this link."


async def _download_via_ytdlp(
    *,
    link: ParsedLink,
    quality: DownloadQuality,
    out_dir: Path,
    binaries: MediaBinaries,
    max_upload_bytes: int,
    timeout_seconds: int,
    cookies_path: Path | None,
) -> DownloadBundle:
    dl_dir = out_dir / "ytdlp"
    dl_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(dl_dir / "%(id)s.%(ext)s")

    cmd: list[str] = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-playlist",
        "--no-warnings",
        "--newline",
        "--socket-timeout",
        "20",
        "--retries",
        "2",
        "-N",
        "2",
        "--match-filter",
        "!is_live & !is_upcoming",
        "--ffmpeg-location",
        binaries.ffmpeg_dir,
        "--write-info-json",
        "-o",
        output_template,
    ]

    if cookies_path:
        cmd.extend(["--cookies", str(cookies_path)])

    fmt = build_ytdlp_format_selector(quality, max_upload_bytes)
    cmd.extend(["-f", fmt])

    if quality == DownloadQuality.AUDIO_MP3:
        cmd.extend(["-x", "--audio-format", "mp3", "--audio-quality", "192K", "--add-metadata"])
    else:
        cmd.extend(["--merge-output-format", "mp4"])

    cmd.append(link.url)
    code, _, stderr = await _run_subprocess(cmd, timeout_seconds=timeout_seconds)

    files = _classify_downloaded_files(dl_dir)
    if code != 0 or not files:
        logger.warning(
            "yt-dlp failed [%s] code=%s stderr=%s",
            link.platform.value,
            code,
            stderr.strip()[:400],
        )
        msg = _friendly_ytdlp_error(stderr, link.platform)
        too_big = "50 mb" in msg.lower() or "max-filesize" in stderr.lower()
        raise DownloadError(msg, offer_audio_fallback=too_big and quality != DownloadQuality.AUDIO_MP3)

    title = f"{link.label} Media"
    author: str | None = None
    for info_file in dl_dir.glob("*.info.json"):
        try:
            meta = json.loads(info_file.read_text(encoding="utf-8", errors="replace"))
            title = str(meta.get("title") or meta.get("fulltitle") or title)[:140]
            author = str(meta.get("uploader") or meta.get("channel") or "").strip() or None
            break
        except Exception:
            pass

    items: list[MediaItem] = []
    for idx, (file_path, kind) in enumerate(files[:10], start=1):
        if file_path.stat().st_size > max_upload_bytes:
            raise DownloadError(
                f"Downloaded file is {format_size(file_path.stat().st_size)}, which exceeds "
                f"Telegram's {format_size(max_upload_bytes)} upload limit.",
                offer_audio_fallback=(kind == "video" and quality != DownloadQuality.AUDIO_MP3),
            )
        items.append(await _build_media_item(file_path, kind, binaries, out_dir, idx))

    return DownloadBundle(
        platform=link.platform,
        title=title,
        author=author,
        source_url=link.url,
        items=items,
        extractor_used="yt-dlp",
    )


async def _download_via_gallery_dl(
    *,
    link: ParsedLink,
    out_dir: Path,
    binaries: MediaBinaries,
    max_upload_bytes: int,
    timeout_seconds: int,
    cookies_path: Path | None,
) -> DownloadBundle:
    dl_dir = out_dir / "gallery"
    dl_dir.mkdir(parents=True, exist_ok=True)

    cmd: list[str] = [
        sys.executable,
        "-m",
        "gallery_dl",
        "-q",
        "-d",
        str(dl_dir),
        "--range",
        "1-10",
        "-o",
        "directory=[]",
        "-o",
        "extractor.timeout=20",
    ]
    if cookies_path:
        cmd.extend(["--cookies", str(cookies_path)])
    cmd.append(link.url)

    code, _, stderr = await _run_subprocess(cmd, timeout_seconds=timeout_seconds)
    files = _classify_downloaded_files(dl_dir)
    if code != 0 or not files:
        logger.warning(
            "gallery-dl failed [%s] code=%s stderr=%s",
            link.platform.value,
            code,
            stderr.strip()[:300],
        )
        raise DownloadError(stderr.strip()[:220] or "No media extracted by gallery-dl.")

    items: list[MediaItem] = []
    for idx, (file_path, kind) in enumerate(files[:10], start=1):
        if file_path.stat().st_size <= max_upload_bytes:
            items.append(await _build_media_item(file_path, kind, binaries, out_dir, idx))

    if not items:
        raise DownloadError("All extracted files exceed Telegram's 50 MB upload limit.")

    return DownloadBundle(
        platform=link.platform,
        title=f"{link.label} Post",
        author=None,
        source_url=link.url,
        items=items,
        extractor_used="gallery-dl",
    )


def parse_fxtwitter_payload(payload: dict) -> tuple[str, str | None, list[tuple[str, str]]]:
    """Parse public FxTwitter JSON response into (title, author, [(media_url, kind)])."""
    tweet = payload.get("tweet") or {}
    text = str(tweet.get("text") or "").strip()
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    title = first_line[:140] if first_line else "Twitter / X Post"

    author_obj = tweet.get("author") or {}
    screen_name = author_obj.get("screen_name")
    author = f"@{screen_name}" if screen_name else None

    media_obj = tweet.get("media") or {}
    assets: list[tuple[str, str]] = []

    for item in media_obj.get("all") or []:
        mtype = str(item.get("type") or "").lower()
        murl = str(item.get("url") or "").strip()
        if not murl:
            continue
        if mtype in ("video", "gif"):
            assets.append((murl, "video"))
        elif mtype == "photo":
            assets.append((murl, "photo"))

    if not assets:
        for vid in media_obj.get("videos") or []:
            if vid.get("url"):
                assets.append((str(vid["url"]), "video"))
        for pic in media_obj.get("photos") or []:
            if pic.get("url"):
                assets.append((str(pic["url"]), "photo"))

    return title, author, assets[:10]


async def _download_via_fxtwitter(
    *,
    link: ParsedLink,
    out_dir: Path,
    binaries: MediaBinaries,
    max_upload_bytes: int,
    timeout_seconds: int,
) -> DownloadBundle:
    match = _TWITTER_STATUS_RE.match(link.url)
    if not match:
        raise DownloadError("Could not parse Twitter / X status ID from link.")

    api_url = f"https://api.fxtwitter.com/{match.group('user')}/status/{match.group('tweet_id')}"
    dl_dir = out_dir / "fxtwitter"
    dl_dir.mkdir(parents=True, exist_ok=True)

    headers = {"User-Agent": "MediaSaverBot/1.0"}
    async with httpx.AsyncClient(follow_redirects=True, timeout=min(30, timeout_seconds), headers=headers) as client:
        resp = await client.get(api_url)
        resp.raise_for_status()
        payload = resp.json()

        title, author, assets = parse_fxtwitter_payload(payload)
        if not assets:
            raise DownloadError("This Twitter / X post contains no downloadable photos or videos.")

        items: list[MediaItem] = []
        for idx, (asset_url, kind) in enumerate(assets, start=1):
            host = (urlparse(asset_url).hostname or "").lower()
            if not (host.endswith("twimg.com") or host.endswith("twitter.com") or host.endswith("x.com")):
                continue
            ext = ".mp4" if kind == "video" else ".jpg"
            target = dl_dir / f"x_{match.group('tweet_id')}_{idx}{ext}"
            total = 0
            async with client.stream("GET", asset_url) as stream_resp:
                stream_resp.raise_for_status()
                with target.open("wb") as fp:
                    async for chunk in stream_resp.aiter_bytes(chunk_size=65536):
                        total += len(chunk)
                        if total > max_upload_bytes:
                            raise DownloadError("Video exceeds Telegram's 50 MB upload limit.")
                        fp.write(chunk)
            if target.is_file() and target.stat().st_size > 0:
                items.append(await _build_media_item(target, kind, binaries, out_dir, idx))

        if not items:
            raise DownloadError("Could not download media from this Twitter / X post.")

        return DownloadBundle(
            platform=SourcePlatform.TWITTER,
            title=title,
            author=author,
            source_url=link.url,
            items=items,
            extractor_used="fxtwitter",
        )


async def download_media(
    *,
    link: ParsedLink,
    quality: DownloadQuality,
    out_dir: Path,
    binaries: MediaBinaries,
    max_upload_bytes: int,
    timeout_seconds: int = 180,
    cookies_path: Path | None = None,
) -> DownloadBundle:
    """Download video, audio, or photo(s) from any supported platform cleanly."""
    # Resolve Instagram / Facebook /share/ redirect links safely before extraction
    if link.platform in (SourcePlatform.INSTAGRAM, SourcePlatform.FACEBOOK):
        resolved_url = await resolve_share_redirect(link.url)
        resolved_link = classify_url(resolved_url)
        if resolved_link is not None and resolved_link.platform == link.platform:
            link = resolved_link

    if link.platform == SourcePlatform.THREADS:
        max_h: int | None = None
        if quality == DownloadQuality.HD_720:
            max_h = 720
        elif quality == DownloadQuality.SD_480:
            max_h = 480
        try:
            th_dir = out_dir / "threads"
            th_dir.mkdir(parents=True, exist_ok=True)
            title, author, raw_files = await fetch_threads_media(
                url=link.url,
                out_dir=th_dir,
                max_file_bytes=max_upload_bytes,
                max_height=max_h,
                extract_mp3=(quality == DownloadQuality.AUDIO_MP3),
                ffmpeg_path=binaries.ffmpeg_path,
                timeout_seconds=min(60, timeout_seconds),
            )
        except ThreadsExtractError as exc:
            raise DownloadError(str(exc)) from exc
        items = [
            await _build_media_item(path, kind, binaries, out_dir, idx)
            for idx, (path, kind) in enumerate(raw_files, start=1)
        ]
        return DownloadBundle(
            platform=SourcePlatform.THREADS,
            title=title,
            author=author,
            source_url=link.url,
            items=items,
            extractor_used="threads-json",
        )

    if link.platform == SourcePlatform.TELEGRAM:
        if quality == DownloadQuality.AUDIO_MP3:
            raise DownloadError("Audio-only extraction isn't needed for Telegram links — download the file directly.")
        try:
            title, author, raw_files = await fetch_telegram_public_media(
                url=link.url,
                out_dir=out_dir,
                max_file_bytes=max_upload_bytes,
                timeout_seconds=min(45, timeout_seconds),
            )
        except TelegramExtractError as exc:
            raise DownloadError(str(exc)) from exc
        items = [
            await _build_media_item(path, kind, binaries, out_dir, idx)
            for idx, (path, kind) in enumerate(raw_files, start=1)
        ]
        return DownloadBundle(
            platform=SourcePlatform.TELEGRAM,
            title=title,
            author=author,
            source_url=link.url,
            items=items,
            extractor_used="telegram-embed",
        )

    if quality == DownloadQuality.AUDIO_MP3:
        return await _download_via_ytdlp(
            link=link,
            quality=DownloadQuality.AUDIO_MP3,
            out_dir=out_dir,
            binaries=binaries,
            max_upload_bytes=max_upload_bytes,
            timeout_seconds=timeout_seconds,
            cookies_path=cookies_path,
        )

    if link.prefers_gallery_first:
        try:
            return await _download_via_gallery_dl(
                link=link,
                out_dir=out_dir,
                binaries=binaries,
                max_upload_bytes=max_upload_bytes,
                timeout_seconds=timeout_seconds,
                cookies_path=cookies_path,
            )
        except DownloadError as gallery_err:
            logger.debug("gallery-dl primary attempt failed, trying yt-dlp: %s", gallery_err)

    ytdlp_error: DownloadError | None = None
    try:
        return await _download_via_ytdlp(
            link=link,
            quality=quality,
            out_dir=out_dir,
            binaries=binaries,
            max_upload_bytes=max_upload_bytes,
            timeout_seconds=timeout_seconds,
            cookies_path=cookies_path,
        )
    except DownloadError as exc:
        ytdlp_error = exc
        if exc.offer_audio_fallback or link.platform == SourcePlatform.YOUTUBE:
            raise

    try:
        return await _download_via_gallery_dl(
            link=link,
            out_dir=out_dir,
            binaries=binaries,
            max_upload_bytes=max_upload_bytes,
            timeout_seconds=timeout_seconds,
            cookies_path=cookies_path,
        )
    except DownloadError as gallery_err:
        logger.debug("gallery-dl fallback failed: %s", gallery_err)

    if link.platform == SourcePlatform.INSTAGRAM:
        try:
            ig_dir = out_dir / "ig_embed"
            ig_dir.mkdir(parents=True, exist_ok=True)
            title, raw_files = await fetch_instagram_public_embed(
                url=link.url,
                out_dir=ig_dir,
                max_file_bytes=max_upload_bytes,
                timeout_seconds=min(45, timeout_seconds),
            )
            items = [
                await _build_media_item(path, kind, binaries, out_dir, idx)
                for idx, (path, kind) in enumerate(raw_files, start=1)
            ]
            return DownloadBundle(
                platform=SourcePlatform.INSTAGRAM,
                title=title,
                author=None,
                source_url=link.url,
                items=items,
                extractor_used="instagram-embed",
            )
        except InstagramExtractError as ig_err:
            logger.info("Instagram embed fallback failed: %s", ig_err)
            raise DownloadError(str(ig_err)) from ig_err

    if link.platform == SourcePlatform.TWITTER:
        try:
            return await _download_via_fxtwitter(
                link=link,
                out_dir=out_dir,
                binaries=binaries,
                max_upload_bytes=max_upload_bytes,
                timeout_seconds=timeout_seconds,
            )
        except Exception as fx_err:
            logger.debug("FxTwitter fallback failed: %s", fx_err)

    assert ytdlp_error is not None
    raise ytdlp_error
