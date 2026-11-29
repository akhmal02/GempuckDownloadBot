"""Tests for HTTP healthcheck server."""

from __future__ import annotations

import asyncio
import json

import pytest

from bot.health import HealthServer


async def _req(port: int, raw: bytes) -> tuple[str, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(raw)
        await writer.drain()
        data = await reader.read()
    finally:
        writer.close()
        await writer.wait_closed()
    head, _, body = data.partition(b"\r\n\r\n")
    return head.decode("ascii").splitlines()[0], body


@pytest.mark.asyncio
async def test_health_server():
    srv = HealthServer(host="127.0.0.1", port=0)
    await srv.start()
    try:
        status, body = await _req(srv.bound_port, b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
        assert status == "HTTP/1.1 200 OK"
        data = json.loads(body.decode("utf-8"))
        assert data["status"] == "ok"
        assert data["service"] == "media-saver-bot"
    finally:
        await srv.stop()
