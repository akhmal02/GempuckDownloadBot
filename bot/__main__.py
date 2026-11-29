"""Main entrypoint for Media Saver Bot (`python -m bot`)."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

from telegram import BotCommand, Update
from telegram.ext import Application

from bot import __version__
from bot.binaries import resolve_binaries
from bot.config import BotConfig
from bot.handlers import BotRuntime, register_handlers
from bot.health import HealthServer
from bot.storage import PendingLinkStore, SettingsStore

logger = logging.getLogger(__name__)


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def _post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Supported sites & quick guide"),
            BotCommand("settings", "Change quality & delivery mode"),
            BotCommand("status", "Bot health & runtime status"),
            BotCommand("help", "How to download videos & photos"),
        ]
    )
    me = await application.bot.get_me()
    logger.info("Connected to Telegram as @%s (id=%s)", me.username, me.id)


def build_application(config: BotConfig) -> Application:
    binaries = resolve_binaries(config.ffmpeg_bin, config.ffprobe_bin)
    runtime = BotRuntime(
        config=config,
        binaries=binaries,
        settings_store=SettingsStore(config.db_path),
        pending_store=PendingLinkStore(),
    )

    builder = (
        Application.builder()
        .token(config.telegram_bot_token)
        .concurrent_updates(True)
        .post_init(_post_init)
    )
    if config.telegram_api_base_url:
        builder = builder.base_url(config.telegram_api_base_url)
    if config.telegram_api_file_url:
        builder = builder.base_file_url(config.telegram_api_file_url)

    app = builder.build()
    register_handlers(app, runtime)
    return app


async def _run_polling_with_health(app: Application, config: BotConfig) -> None:
    health_server = HealthServer(host="0.0.0.0", port=config.port)
    await health_server.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        async with app:
            await app.start()
            assert app.updater is not None
            await app.updater.start_polling(
                allowed_updates=Update.ALL_TYPES,
                drop_pending_updates=True,
            )
            logger.info("Media Saver Bot v%s is live in polling mode.", __version__)
            await stop_event.wait()
            logger.info("Shutdown signal received; stopping cleanly...")
            await app.updater.stop()
            await app.stop()
    finally:
        await health_server.stop()


def main() -> None:
    try:
        config = BotConfig.from_env(require_token=True)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    _configure_logging(config.log_level)
    app = build_application(config)

    if config.webhook_url:
        webhook_path = "telegram-webhook"
        full_webhook_url = f"{config.webhook_url}/{webhook_path}"
        logger.info("Starting Media Saver Bot v%s in webhook mode on %s", __version__, full_webhook_url)
        app.run_webhook(
            listen="0.0.0.0",
            port=config.port,
            url_path=webhook_path,
            webhook_url=full_webhook_url,
            secret_token=config.webhook_secret,
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )
        return

    try:
        asyncio.run(_run_polling_with_health(app, config))
    except KeyboardInterrupt:
        logger.info("Stopped by user.")


if __name__ == "__main__":
    main()
