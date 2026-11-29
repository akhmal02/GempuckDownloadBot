"""Lightweight zero-dependency asyncio HTTP healthcheck server for Render/Railway/Docker."""

from __future__ import annotations

import asyncio
import json
import logging
import time

from bot import __version__

logger = logging.getLogger(__name__)


class HealthServer:
    def __init__(self, host: str = "0.0.0.0", port: int = 8080) -> None:
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._started_at = time.time()

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self.port

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        logger.info("Health HTTP server listening on http://%s:%d/health", self.host, self.bound_port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            req_line_b = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not req_line_b:
                return
            req_line = req_line_b.decode("latin-1", errors="replace").strip()
            parts = req_line.split()
            method = parts[0].upper() if len(parts) >= 1 else "GET"
            path = parts[1].split("?", 1)[0] if len(parts) >= 2 else "/"

            for _ in range(64):
                hdr = await asyncio.wait_for(reader.readline(), timeout=2.0)
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break

            if path in ("/", "/health", "/healthz"):
                payload = json.dumps(
                    {
                        "status": "ok",
                        "service": "media-saver-bot",
                        "version": __version__,
                        "uptime_seconds": int(time.time() - self._started_at),
                    }
                ).encode("utf-8")
                status_line = "HTTP/1.1 200 OK"
            else:
                payload = json.dumps({"status": "not_found"}).encode("utf-8")
                status_line = "HTTP/1.1 404 Not Found"

            body = b"" if method == "HEAD" else payload
            headers = (
                f"{status_line}\r\n"
                f"Content-Type: application/json; charset=utf-8\r\n"
                f"Content-Length: {len(payload)}\r\n"
                f"Connection: close\r\n"
                f"\r\n"
            ).encode("ascii")
            writer.write(headers + body)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
