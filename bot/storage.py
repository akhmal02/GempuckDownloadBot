"""SQLite user settings store and short-lived pending URL cache."""

from __future__ import annotations

import secrets
import sqlite3
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from bot.platforms import ParsedLink


class DownloadMode(str, Enum):
    AUTO_BEST = "auto_best"
    ASK_QUALITY = "ask_quality"


class DeliveryMode(str, Enum):
    MEDIA = "media"
    DOCUMENT = "document"


DOWNLOAD_MODE_LABELS: dict[DownloadMode, str] = {
    DownloadMode.AUTO_BEST: "⚡ Instant Best HD",
    DownloadMode.ASK_QUALITY: "🎛️ Ask Quality First",
}

DELIVERY_MODE_LABELS: dict[DeliveryMode, str] = {
    DeliveryMode.MEDIA: "📱 Media Preview",
    DeliveryMode.DOCUMENT: "📁 File (Zero Compression)",
}


@dataclass
class UserSettings:
    user_id: int
    download_mode: DownloadMode = DownloadMode.AUTO_BEST
    delivery_mode: DeliveryMode = DeliveryMode.MEDIA


@dataclass
class PendingLinkJob:
    token: str
    user_id: int
    chat_id: int
    source_message_id: int
    link: ParsedLink
    created_at: float


class SettingsStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    download_mode TEXT NOT NULL DEFAULT 'auto_best',
                    delivery_mode TEXT NOT NULL DEFAULT 'media',
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, user_id: int) -> UserSettings:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT user_id, download_mode, delivery_mode FROM user_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return UserSettings(user_id=user_id)

        try:
            dl_mode = DownloadMode(row["download_mode"])
        except ValueError:
            dl_mode = DownloadMode.AUTO_BEST

        try:
            del_mode = DeliveryMode(row["delivery_mode"])
        except ValueError:
            del_mode = DeliveryMode.MEDIA

        return UserSettings(user_id=user_id, download_mode=dl_mode, delivery_mode=del_mode)

    def save(self, settings: UserSettings) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_settings (user_id, download_mode, delivery_mode, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    download_mode = excluded.download_mode,
                    delivery_mode = excluded.delivery_mode,
                    updated_at = excluded.updated_at
                """,
                (
                    settings.user_id,
                    settings.download_mode.value,
                    settings.delivery_mode.value,
                    int(time.time()),
                ),
            )
            conn.commit()


class PendingLinkStore:
    def __init__(self, ttl_seconds: int = 1800, max_items: int = 1000) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_items = max_items
        self._items: dict[str, PendingLinkJob] = {}

    def _prune(self) -> None:
        now = time.time()
        expired = [k for k, v in self._items.items() if now - v.created_at > self._ttl_seconds]
        for key in expired:
            self._items.pop(key, None)

        if len(self._items) >= self._max_items:
            oldest = sorted(self._items.items(), key=lambda kv: kv[1].created_at)
            for key, _ in oldest[: len(self._items) - self._max_items + 1]:
                self._items.pop(key, None)

    def create(
        self,
        *,
        user_id: int,
        chat_id: int,
        source_message_id: int,
        link: ParsedLink,
    ) -> PendingLinkJob:
        self._prune()
        token = secrets.token_urlsafe(8)
        job = PendingLinkJob(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            source_message_id=source_message_id,
            link=link,
            created_at=time.time(),
        )
        self._items[token] = job
        return job

    def get(self, token: str) -> PendingLinkJob | None:
        self._prune()
        return self._items.get(token)
