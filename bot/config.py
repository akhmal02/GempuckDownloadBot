"""Configuration loaded cleanly from environment variables."""

from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

STANDARD_TELEGRAM_MAX_UPLOAD_BYTES = 49 * 1024 * 1024  # Safe margin under Telegram's 50 MB limit
LOCAL_TELEGRAM_MAX_UPLOAD_BYTES = 1950 * 1024 * 1024  # Safe margin under Local Bot API 2 GB limit


def _parse_int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got: {raw!r}") from exc
    return max(minimum, value)


def _parse_allowed_users(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            ids.add(int(cleaned))
        except ValueError as exc:
            raise ValueError(
                f"ALLOWED_USER_IDS must contain comma-separated integers, got: {cleaned!r}"
            ) from exc
    return frozenset(ids)


def _derive_webhook_secret(token: str) -> str:
    return hashlib.sha256(f"media-saver-bot:{token}".encode("utf-8")).hexdigest()[:48]


@dataclass(frozen=True)
class BotConfig:
    telegram_bot_token: str
    allowed_user_ids: frozenset[int]
    max_concurrent_jobs: int
    download_timeout_seconds: int
    port: int
    webhook_url: str | None
    webhook_secret: str
    db_path: Path
    cookies_txt_b64: str | None
    cookies_file: Path | None
    telegram_api_base_url: str | None
    telegram_api_file_url: str | None
    ffmpeg_bin: str | None
    ffprobe_bin: str | None
    log_level: str

    @property
    def max_upload_bytes(self) -> int:
        if self.telegram_api_base_url:
            return LOCAL_TELEGRAM_MAX_UPLOAD_BYTES
        return STANDARD_TELEGRAM_MAX_UPLOAD_BYTES

    def materialize_cookies(self, target_dir: Path) -> Path | None:
        """Return path to a Netscape cookies.txt file if configured via env or path."""
        if self.cookies_file and self.cookies_file.is_file():
            return self.cookies_file
        if self.cookies_txt_b64:
            try:
                decoded = base64.b64decode(self.cookies_txt_b64.strip())
            except Exception as exc:
                raise ValueError(f"Invalid base64 in COOKIES_TXT_B64: {exc}") from exc
            cookie_path = target_dir / "cookies.txt"
            cookie_path.write_bytes(decoded)
            try:
                os.chmod(cookie_path, 0o600)
            except OSError:
                pass
            return cookie_path
        return None

    @classmethod
    def from_env(cls, *, require_token: bool = True) -> "BotConfig":
        load_dotenv()

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if require_token and (not token or token == "your_telegram_bot_token_here"):
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is missing. Create a bot with @BotFather on Telegram "
                "and set TELEGRAM_BOT_TOKEN in your .env file or Render environment variables."
            )

        webhook_url = os.getenv("WEBHOOK_URL", "").strip().rstrip("/") or None
        webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip() or _derive_webhook_secret(token)

        cookies_file_raw = os.getenv("COOKIES_FILE", "").strip()
        cookies_file = Path(cookies_file_raw) if cookies_file_raw else None
        cookies_b64 = os.getenv("COOKIES_TXT_B64", "").strip() or None

        return cls(
            telegram_bot_token=token,
            allowed_user_ids=_parse_allowed_users(os.getenv("ALLOWED_USER_IDS", "")),
            max_concurrent_jobs=_parse_int_env("MAX_CONCURRENT_JOBS", default=2, minimum=1),
            download_timeout_seconds=_parse_int_env("DOWNLOAD_TIMEOUT_SECONDS", default=180, minimum=30),
            port=_parse_int_env("PORT", default=8080, minimum=1),
            webhook_url=webhook_url,
            webhook_secret=webhook_secret,
            db_path=Path(os.getenv("DB_PATH", "data/bot.db").strip() or "data/bot.db"),
            cookies_txt_b64=cookies_b64,
            cookies_file=cookies_file,
            telegram_api_base_url=os.getenv("TELEGRAM_API_BASE_URL", "").strip() or None,
            telegram_api_file_url=os.getenv("TELEGRAM_API_FILE_URL", "").strip() or None,
            ffmpeg_bin=os.getenv("FFMPEG_BIN", "").strip() or None,
            ffprobe_bin=os.getenv("FFPROBE_BIN", "").strip() or None,
            log_level=(os.getenv("LOG_LEVEL", "INFO").strip() or "INFO").upper(),
        )
