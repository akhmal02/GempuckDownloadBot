"""FFmpeg / FFprobe binary discovery with optional static-ffmpeg fallback."""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MediaBinaries:
    ffmpeg_path: str
    ffprobe_path: str
    ffmpeg_dir: str
    ffmpeg_version: str
    has_deno: bool


def _resolve_binary(name: str, explicit: str | None) -> str | None:
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return str(path)
        found = shutil.which(explicit)
        if found:
            return found
        raise FileNotFoundError(f"Configured {name} binary not found: {explicit}")
    return shutil.which(name)


def resolve_binaries(
    ffmpeg_override: str | None = None,
    ffprobe_override: str | None = None,
) -> MediaBinaries:
    ffmpeg_path = _resolve_binary("ffmpeg", ffmpeg_override)
    ffprobe_path = _resolve_binary("ffprobe", ffprobe_override)

    if not (ffmpeg_path and ffprobe_path):
        try:
            from static_ffmpeg import run as static_ffmpeg_run  # type: ignore[import-untyped]

            sf_ffmpeg, sf_ffprobe = static_ffmpeg_run.get_or_fetch_platform_executables_else_raise()
            ffmpeg_path = ffmpeg_path or sf_ffmpeg
            ffprobe_path = ffprobe_path or sf_ffprobe
        except Exception as exc:  # pragma: no cover
            logger.debug("static-ffmpeg fallback unavailable: %s", exc)

    if not ffmpeg_path or not ffprobe_path:
        raise FileNotFoundError(
            "ffmpeg and ffprobe are required. Install FFmpeg or `static-ffmpeg`."
        )

    out = subprocess.run(
        [ffmpeg_path, "-version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    version = next((ln.strip() for ln in out.stdout.splitlines() if ln.strip()), "unknown")
    has_deno = shutil.which("deno") is not None

    return MediaBinaries(
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        ffmpeg_dir=str(Path(ffmpeg_path).parent),
        ffmpeg_version=version,
        has_deno=has_deno,
    )
