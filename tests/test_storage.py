"""Tests for SQLite user settings and pending URL cache."""

from __future__ import annotations

import time
from pathlib import Path

from bot.platforms import SourcePlatform, classify_url
from bot.storage import (
    DeliveryMode,
    DownloadMode,
    PendingLinkStore,
    SettingsStore,
    UserSettings,
)


def test_settings_store_persists(tmp_path: Path):
    db = tmp_path / "data" / "bot.db"
    store = SettingsStore(db)
    s = store.get(101)
    assert s.download_mode == DownloadMode.AUTO_BEST
    assert s.delivery_mode == DeliveryMode.MEDIA

    store.save(
        UserSettings(
            user_id=101,
            download_mode=DownloadMode.ASK_QUALITY,
            delivery_mode=DeliveryMode.DOCUMENT,
        )
    )
    reloaded = SettingsStore(db).get(101)
    assert reloaded.download_mode == DownloadMode.ASK_QUALITY
    assert reloaded.delivery_mode == DeliveryMode.DOCUMENT


def test_pending_link_store_expiry():
    link = classify_url("https://youtu.be/abc123")
    assert link is not None and link.platform == SourcePlatform.YOUTUBE
    cache = PendingLinkStore(ttl_seconds=1)
    job = cache.create(user_id=1, chat_id=1, source_message_id=5, link=link)
    assert cache.get(job.token) is job
    job.created_at = time.time() - 5
    assert cache.get(job.token) is None
