"""Telegram bot handlers for multi-platform media downloads and forwarded media saving."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
from html import escape
from pathlib import Path

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot import __version__
from bot.binaries import MediaBinaries
from bot.config import BotConfig
from bot.downloader import (
    DownloadBundle,
    DownloadError,
    DownloadQuality,
    QUALITY_LABELS,
    download_media,
    format_size,
)
from bot.platforms import SourcePlatform, extract_any_url, extract_supported_link
from bot.storage import (
    DELIVERY_MODE_LABELS,
    DOWNLOAD_MODE_LABELS,
    DeliveryMode,
    DownloadMode,
    PendingLinkJob,
    PendingLinkStore,
    SettingsStore,
    UserSettings,
)
from bot.telegram_extractor import (
    TelegramPrivatePostSpec,
    parse_private_telegram_link,
)

logger = logging.getLogger(__name__)

STANDARD_BOT_DOWNLOAD_CAP = 20 * 1024 * 1024


class BotRuntime:
    def __init__(
        self,
        config: BotConfig,
        binaries: MediaBinaries,
        settings_store: SettingsStore,
        pending_store: PendingLinkStore,
    ) -> None:
        self.config = config
        self.binaries = binaries
        self.settings_store = settings_store
        self.pending_store = pending_store
        self.semaphore = asyncio.Semaphore(config.max_concurrent_jobs)
        self.active_jobs: set[tuple[str, str]] = set()
        self.active_count: int = 0
        self.completed_count: int = 0

    def is_authorized(self, user_id: int | None) -> bool:
        if not self.config.allowed_user_ids:
            return True
        return user_id is not None and user_id in self.config.allowed_user_ids


def _get_runtime(context: ContextTypes.DEFAULT_TYPE) -> BotRuntime:
    return context.application.bot_data["runtime"]


def build_quality_keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🎬 Best / 1080p", callback_data=f"dl:{token}:best"),
                InlineKeyboardButton("📺 720p HD", callback_data=f"dl:{token}:720p"),
            ],
            [
                InlineKeyboardButton("📱 480p Small", callback_data=f"dl:{token}:480p"),
                InlineKeyboardButton("🎵 MP3 Audio", callback_data=f"dl:{token}:audio"),
            ],
        ]
    )


def build_settings_keyboard(settings: UserSettings) -> InlineKeyboardMarkup:
    def mark(active: bool, label: str) -> str:
        return f"✅ {label}" if active else label

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    mark(settings.download_mode == DownloadMode.ASK_QUALITY, "🎛️ Pick Resolution"),
                    callback_data=f"set:dl:{DownloadMode.ASK_QUALITY.value}",
                ),
                InlineKeyboardButton(
                    mark(settings.download_mode == DownloadMode.AUTO_BEST, "⚡ Auto Best HD"),
                    callback_data=f"set:dl:{DownloadMode.AUTO_BEST.value}",
                ),
            ],
            [
                InlineKeyboardButton(
                    mark(settings.delivery_mode == DeliveryMode.MEDIA, "📱 Media Preview"),
                    callback_data=f"set:del:{DeliveryMode.MEDIA.value}",
                ),
                InlineKeyboardButton(
                    mark(settings.delivery_mode == DeliveryMode.DOCUMENT, "📁 File (Zero Compress)"),
                    callback_data=f"set:del:{DeliveryMode.DOCUMENT.value}",
                ),
            ],
        ]
    )


def render_welcome_message(settings: UserSettings) -> str:
    return (
        "<b>⬇️ Gempuck Download Bot</b>\n\n"
        "Download videos, photos &amp; MP3 from <b>YouTube, TikTok, Facebook, Instagram, Threads, X &amp; Telegram</b>.\n\n"
        "1️⃣ Paste any link (or forward a Telegram photo/video).\n"
        "2️⃣ Pick your resolution (<b>1080p / 720p / 480p / MP3</b>).\n"
        "3️⃣ Save it to your phone!\n\n"
        "🔒 <i>Private Telegram group link? Add this bot to that group first, then paste the link here.</i>"
    )


def render_settings_message(settings: UserSettings) -> str:
    return (
        "<b>⚙️ Media Saver Settings</b>\n\n"
        f"• <b>Download Mode:</b> <code>{escape(DOWNLOAD_MODE_LABELS[settings.download_mode])}</code>\n"
        f"• <b>Delivery:</b> <code>{escape(DELIVERY_MODE_LABELS[settings.delivery_mode])}</code>\n\n"
        "Tap any button below to update your preference."
    )


def render_bundle_caption(bundle: DownloadBundle) -> str:
    title = escape(bundle.title[:160])
    parts = [f"<b>{title}</b>"]
    if bundle.author:
        parts.append(f"👤 <i>{escape(bundle.author[:60])}</i>")
    if len(bundle.items) == 1:
        item = bundle.items[0]
        meta = [format_size(item.size_bytes)]
        if item.width and item.height:
            meta.append(f"{item.width}×{item.height}")
        parts.append(f"📦 <code>{' • '.join(meta)}</code>")
    else:
        total_size = sum(it.size_bytes for it in bundle.items)
        parts.append(f"📦 <code>{len(bundle.items)} items • {format_size(total_size)}</code>")
    return "\n".join(parts)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    runtime = _get_runtime(context)
    if not runtime.is_authorized(update.effective_user.id):
        await update.message.reply_text("🔒 This bot is private.")
        return
    settings = runtime.settings_store.get(update.effective_user.id)
    await update.message.reply_text(
        render_welcome_message(settings),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⚙️ Settings", callback_data="open:settings")]]
        ),
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_start(update, context)


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    runtime = _get_runtime(context)
    if not runtime.is_authorized(update.effective_user.id):
        await update.message.reply_text("🔒 This bot is private.")
        return
    settings = runtime.settings_store.get(update.effective_user.id)
    await update.message.reply_text(
        render_settings_message(settings),
        parse_mode=ParseMode.HTML,
        reply_markup=build_settings_keyboard(settings),
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    runtime = _get_runtime(context)
    if not runtime.is_authorized(update.effective_user.id):
        await update.message.reply_text("🔒 This bot is private.")
        return

    cookies_configured = bool(runtime.config.cookies_txt_b64 or runtime.config.cookies_file)
    text = (
        f"<b>🟢 Media Saver Bot v{__version__}</b>\n\n"
        f"• <b>FFmpeg:</b> <code>{escape(runtime.binaries.ffmpeg_version[:60])}</code>\n"
        f"• <b>Deno JS Runtime:</b> <code>{'Ready' if runtime.binaries.has_deno else 'Not installed'}</code>\n"
        f"• <b>Cookies Auth:</b> <code>{'Configured' if cookies_configured else 'None (Public mode)'}</code>\n"
        f"• <b>Active Jobs:</b> <code>{runtime.active_count}/{runtime.config.max_concurrent_jobs}</code>\n"
        f"• <b>Completed Downloads:</b> <code>{runtime.completed_count}</code>\n"
        f"• <b>Max Upload Cap:</b> <code>{format_size(runtime.config.max_upload_bytes)}</code>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not user or not message.text:
        return

    runtime = _get_runtime(context)
    if not runtime.is_authorized(user.id):
        await message.reply_text("🔒 This bot is private.")
        return

    link = extract_supported_link(message.text)
    if link is None:
        if extract_any_url(message.text):
            await message.reply_text(
                "❌ Unsupported website.\n"
                "Supported: <b>YouTube, TikTok, Facebook, Instagram, Threads, Twitter/X,</b> "
                "and <b>Telegram</b> links.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.reply_text(
                "📎 Paste any link from YouTube, TikTok, Facebook, Instagram, Threads, Twitter/X, or Telegram "
                "— or forward a Telegram photo/video here!"
            )
        return

    # Handle private Telegram group/channel links (t.me/c/<id>/<msg_id>) via official Bot API copy_message
    if link.platform == SourcePlatform.TELEGRAM:
        private_spec = parse_private_telegram_link(link.url)
        if private_spec is not None:
            await _handle_private_telegram_link(
                context=context,
                message=message,
                user_id=user.id,
                spec=private_spec,
            )
            return

    settings = runtime.settings_store.get(user.id)
    pending = runtime.pending_store.create(
        user_id=user.id,
        chat_id=message.chat_id,
        source_message_id=message.message_id,
        link=link,
    )

    if (
        settings.download_mode == DownloadMode.ASK_QUALITY
        and link.platform != SourcePlatform.TELEGRAM
        and not link.prefers_gallery_first
    ):
        await message.reply_text(
            f"<b>{link.emoji} {escape(link.label)} ready</b> — pick resolution:",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=message.message_id,
            reply_markup=build_quality_keyboard(pending.token),
        )
        return

    status_msg = await message.reply_text(
        f"⏳ Downloading from <b>{link.emoji} {escape(link.label)}</b>...",
        parse_mode=ParseMode.HTML,
        reply_to_message_id=message.message_id,
    )
    await _execute_download(
        runtime=runtime,
        context=context,
        pending=pending,
        quality=DownloadQuality.BEST,
        delivery_mode=settings.delivery_mode,
        status_message=status_msg,
    )


async def handle_forwarded_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Save forwarded/sent Telegram photos & videos as clean uncompressed Documents."""
    message = update.message
    user = update.effective_user
    if not message or not user:
        return

    runtime = _get_runtime(context)
    if not runtime.is_authorized(user.id):
        await message.reply_text("🔒 This bot is private.")
        return

    # If the media caption itself contains a supported social link, treat it as a link download!
    if message.caption and extract_supported_link(message.caption):
        link = extract_supported_link(message.caption)
        assert link is not None
        settings = runtime.settings_store.get(user.id)
        pending = runtime.pending_store.create(
            user_id=user.id,
            chat_id=message.chat_id,
            source_message_id=message.message_id,
            link=link,
        )
        status_msg = await message.reply_text(
            f"⏳ Downloading from <b>{link.emoji} {escape(link.label)}</b>...",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=message.message_id,
        )
        await _execute_download(
            runtime=runtime,
            context=context,
            pending=pending,
            quality=DownloadQuality.BEST,
            delivery_mode=settings.delivery_mode,
            status_message=status_msg,
        )
        return

    file_id: str | None = None
    filename: str = f"telegram_media_{message.message_id}"
    file_size: int = 0

    if message.photo:
        largest = message.photo[-1]
        file_id = largest.file_id
        filename = f"tg_photo_{message.message_id}.jpg"
        file_size = largest.file_size or 0
    elif message.video:
        file_id = message.video.file_id
        filename = message.video.file_name or f"tg_video_{message.message_id}.mp4"
        file_size = message.video.file_size or 0
    elif message.animation:
        file_id = message.animation.file_id
        filename = message.animation.file_name or f"tg_clip_{message.message_id}.mp4"
        file_size = message.animation.file_size or 0
    elif message.audio:
        file_id = message.audio.file_id
        filename = message.audio.file_name or f"tg_audio_{message.message_id}.mp3"
        file_size = message.audio.file_size or 0

    if not file_id:
        return

    max_dl = (
        runtime.config.max_upload_bytes
        if runtime.config.telegram_api_base_url
        else STANDARD_BOT_DOWNLOAD_CAP
    )

    if file_size > max_dl:
        # Still provide a direct clean re-send via file_id when over 20 MB download cap
        if message.video:
            await context.bot.send_video(
                chat_id=message.chat_id,
                video=file_id,
                caption="✅ <b>Saved from Telegram</b> (tap ⋮ → Save to Gallery).",
                parse_mode=ParseMode.HTML,
                reply_to_message_id=message.message_id,
            )
        return

    status = await message.reply_text("⏳ Converting Telegram media to downloadable file...")
    try:
        with tempfile.TemporaryDirectory(prefix="media_saver_tg_") as tmp_str:
            out_path = Path(tmp_str) / Path(filename).name
            tg_file = await context.bot.get_file(file_id, read_timeout=60)
            await tg_file.download_to_drive(custom_path=str(out_path), read_timeout=120)
            await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.UPLOAD_DOCUMENT)
            with out_path.open("rb") as doc_fp:
                await context.bot.send_document(
                    chat_id=message.chat_id,
                    document=doc_fp,
                    filename=out_path.name,
                    caption="✅ <b>Saved cleanly as an uncompressed file</b> (tap ⋮ → Save to Gallery).",
                    parse_mode=ParseMode.HTML,
                    disable_content_type_detection=True,
                    reply_to_message_id=message.message_id,
                    read_timeout=120,
                    write_timeout=180,
                )
        await _safe_delete(status)
    except Exception as exc:
        logger.warning("Could not save forwarded media: %s", exc)
        await _safe_edit(status, f"❌ Could not save this Telegram file: <code>{escape(str(exc)[:200])}</code>")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user or not query.data:
        return

    runtime = _get_runtime(context)
    if not runtime.is_authorized(user.id):
        await query.answer("🔒 This bot is private.", show_alert=True)
        return

    data = query.data

    if data == "open:settings":
        await query.answer()
        settings = runtime.settings_store.get(user.id)
        if query.message:
            await query.message.reply_text(
                render_settings_message(settings),
                parse_mode=ParseMode.HTML,
                reply_markup=build_settings_keyboard(settings),
            )
        return

    if data.startswith("set:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer()
            return
        _, field, value = parts
        settings = runtime.settings_store.get(user.id)
        if field == "dl":
            settings.download_mode = DownloadMode(value)
        elif field == "del":
            settings.delivery_mode = DeliveryMode(value)
        else:
            await query.answer()
            return
        runtime.settings_store.save(settings)
        await query.answer("Saved!")
        try:
            await query.edit_message_text(
                render_settings_message(settings),
                parse_mode=ParseMode.HTML,
                reply_markup=build_settings_keyboard(settings),
            )
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                logger.debug("Settings update skipped: %s", exc)
        return

    if data.startswith("dl:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer("Invalid button.", show_alert=True)
            return
        _, token, quality_raw = parts
        pending = runtime.pending_store.get(token)
        if pending is None:
            await query.answer("Link expired — please paste the link again.", show_alert=True)
            return
        if pending.user_id != user.id:
            await query.answer("Only the sender can trigger this download.", show_alert=True)
            return

        try:
            quality = DownloadQuality(quality_raw)
        except ValueError:
            await query.answer("Unknown quality.", show_alert=True)
            return

        job_key = (token, quality.value)
        if job_key in runtime.active_jobs:
            await query.answer("Already downloading — please wait!", show_alert=False)
            return

        await query.answer(f"Starting {QUALITY_LABELS[quality]}...")
        settings = runtime.settings_store.get(user.id)
        status_msg = await context.bot.send_message(
            chat_id=pending.chat_id,
            text=f"⏳ Fetching {QUALITY_LABELS[quality]} from <b>{pending.link.emoji} {escape(pending.link.label)}</b>...",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=pending.source_message_id,
        )
        await _execute_download(
            runtime=runtime,
            context=context,
            pending=pending,
            quality=quality,
            delivery_mode=settings.delivery_mode,
            status_message=status_msg,
        )


async def _handle_private_telegram_link(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    message,
    user_id: int,
    spec: TelegramPrivatePostSpec,
) -> None:
    """Copy a message from a private Telegram group/channel ONLY if both the bot and user are members."""
    status = await message.reply_text(
        "⏳ Checking private Telegram group access...",
        reply_to_message_id=message.message_id,
    )
    try:
        member = await context.bot.get_chat_member(chat_id=spec.chat_id, user_id=user_id)
    except TelegramError as exc:
        logger.info("Private Telegram group lookup denied for chat=%s: %s", spec.chat_id, exc)
        await _safe_edit(
            status,
            "🔒 <b>Can't open this private group yet</b>\n\n"
            "Telegram only lets a bot fetch from a private group if the bot is a member of it.\n"
            "• <b>Option 1:</b> Add this bot to that private group, then paste the link again.\n"
            "• <b>Option 2:</b> Forward the photo/video directly to me here!",
        )
        return

    if member.status not in {"creator", "administrator", "member", "restricted"}:
        await _safe_edit(status, "🔒 You must be a member of that private group to fetch messages from it.")
        return

    try:
        await context.bot.copy_message(
            chat_id=message.chat_id,
            from_chat_id=spec.chat_id,
            message_id=spec.message_id,
            reply_to_message_id=message.message_id,
        )
        await _safe_delete(status)
    except BadRequest as exc:
        low = str(exc).lower()
        logger.warning("copy_message failed chat=%s msg=%s: %s", spec.chat_id, spec.message_id, exc)
        if "protected" in low or "restrict" in low or "can't be copied" in low or "can't be forwarded" in low:
            await _safe_edit(
                status,
                "🔒 That private group has <b>Restrict Saving Content</b> turned ON, "
                "so Telegram blocks bots from copying or downloading it.",
            )
        elif "not found" in low:
            await _safe_edit(status, "❌ Message not found (or deleted) in that private group.")
        else:
            await _safe_edit(status, f"❌ Couldn't copy from private group: <code>{escape(str(exc)[:200])}</code>")
    except TelegramError as exc:
        logger.warning("Private Telegram copy error: %s", exc)
        await _safe_edit(status, f"❌ Telegram error: <code>{escape(str(exc)[:200])}</code>")


async def _safe_edit(message, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except TelegramError:
        pass


async def _safe_delete(message) -> None:
    try:
        await message.delete()
    except TelegramError:
        pass


async def _execute_download(
    *,
    runtime: BotRuntime,
    context: ContextTypes.DEFAULT_TYPE,
    pending: PendingLinkJob,
    quality: DownloadQuality,
    delivery_mode: DeliveryMode,
    status_message,
) -> None:
    job_key = (pending.token, quality.value)
    if job_key in runtime.active_jobs:
        return
    runtime.active_jobs.add(job_key)

    try:
        if runtime.semaphore.locked():
            await _safe_edit(status_message, "⏳ Queued — waiting for a free download slot...")

        async with runtime.semaphore:
            runtime.active_count += 1
            try:
                logger.info(
                    "Starting download [%s] quality=%s url=%s",
                    pending.link.platform.value,
                    quality.value,
                    pending.link.url,
                )
                with tempfile.TemporaryDirectory(prefix="media_saver_") as tmp_dir_str:
                    tmp_dir = Path(tmp_dir_str)
                    cookies_path = runtime.config.materialize_cookies(tmp_dir)

                    bundle = await download_media(
                        link=pending.link,
                        quality=quality,
                        out_dir=tmp_dir,
                        binaries=runtime.binaries,
                        max_upload_bytes=runtime.config.max_upload_bytes,
                        timeout_seconds=runtime.config.download_timeout_seconds,
                        cookies_path=cookies_path,
                    )

                    logger.info(
                        "Downloaded %d item(s) via %s for %s",
                        len(bundle.items),
                        bundle.extractor_used,
                        pending.link.platform.value,
                    )
                    await _safe_edit(
                        status_message,
                        f"⬆️ Uploading {len(bundle.items)} item(s) to Telegram...",
                    )
                    await _send_bundle(
                        context=context,
                        pending=pending,
                        bundle=bundle,
                        quality=quality,
                        delivery_mode=delivery_mode,
                    )
                runtime.completed_count += 1
                await _safe_delete(status_message)
            finally:
                runtime.active_count = max(0, runtime.active_count - 1)
    except DownloadError as exc:
        logger.warning("DownloadError [%s] %s -> %s", pending.link.platform.value, pending.link.url, exc)
        markup = None
        if exc.offer_audio_fallback:
            markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton("🎵 Download MP3 Audio Instead", callback_data=f"dl:{pending.token}:audio")]]
            )
        await _safe_edit(
            status_message,
            f"❌ <b>Couldn't download</b>\n{escape(str(exc)[:350])}",
            reply_markup=markup,
        )
    except BadRequest as exc:
        logger.warning("Telegram upload BadRequest: %s", exc)
        await _safe_edit(
            status_message,
            f"❌ Telegram rejected the upload: <code>{escape(str(exc)[:220])}</code>",
        )
    except Exception as exc:
        logger.exception("Unexpected error downloading %s", pending.link.url)
        await _safe_edit(
            status_message,
            f"❌ Unexpected error: <code>{escape(type(exc).__name__)}</code>. Please try again.",
        )
    finally:
        runtime.active_jobs.discard(job_key)


async def _send_bundle(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    pending: PendingLinkJob,
    bundle: DownloadBundle,
    quality: DownloadQuality,
    delivery_mode: DeliveryMode,
) -> None:
    caption = render_bundle_caption(bundle)
    items = bundle.items

    # Quick MP3 button attached under single downloaded videos (except Telegram embeds)
    extra_markup = None
    if (
        len(items) == 1
        and items[0].kind == "video"
        and quality != DownloadQuality.AUDIO_MP3
        and bundle.platform != SourcePlatform.TELEGRAM
    ):
        extra_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🎵 Extract MP3 Audio", callback_data=f"dl:{pending.token}:audio")]]
        )

    # Single Audio
    if len(items) == 1 and items[0].kind == "audio":
        item = items[0]
        await context.bot.send_chat_action(chat_id=pending.chat_id, action=ChatAction.UPLOAD_VOICE)
        with item.path.open("rb") as audio_fp:
            await context.bot.send_audio(
                chat_id=pending.chat_id,
                audio=audio_fp,
                title=bundle.title[:64],
                performer=(bundle.author or bundle.platform.value.title())[:64],
                duration=item.duration,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=pending.source_message_id,
                read_timeout=120,
                write_timeout=180,
            )
        return

    # Document (zero-compression) delivery mode
    if delivery_mode == DeliveryMode.DOCUMENT:
        await context.bot.send_chat_action(chat_id=pending.chat_id, action=ChatAction.UPLOAD_DOCUMENT)
        for idx, item in enumerate(items):
            item_caption = caption if idx == 0 else None
            item_markup = extra_markup if idx == 0 else None
            with contextlib.ExitStack() as stack:
                doc_fp = stack.enter_context(item.path.open("rb"))
                thumb_fp = (
                    stack.enter_context(item.thumbnail_path.open("rb"))
                    if item.thumbnail_path and item.thumbnail_path.is_file()
                    else None
                )
                await context.bot.send_document(
                    chat_id=pending.chat_id,
                    document=doc_fp,
                    filename=item.path.name,
                    thumbnail=thumb_fp,
                    caption=item_caption,
                    parse_mode=ParseMode.HTML if item_caption else None,
                    disable_content_type_detection=True,
                    reply_to_message_id=pending.source_message_id,
                    reply_markup=item_markup,
                    read_timeout=120,
                    write_timeout=180,
                )
        return

    # Native Media Preview mode — single video
    if len(items) == 1 and items[0].kind == "video":
        item = items[0]
        await context.bot.send_chat_action(chat_id=pending.chat_id, action=ChatAction.UPLOAD_VIDEO)
        with contextlib.ExitStack() as stack:
            vid_fp = stack.enter_context(item.path.open("rb"))
            thumb_fp = (
                stack.enter_context(item.thumbnail_path.open("rb"))
                if item.thumbnail_path and item.thumbnail_path.is_file()
                else None
            )
            await context.bot.send_video(
                chat_id=pending.chat_id,
                video=vid_fp,
                width=item.width,
                height=item.height,
                duration=item.duration,
                thumbnail=thumb_fp,
                supports_streaming=True,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=pending.source_message_id,
                reply_markup=extra_markup,
                read_timeout=120,
                write_timeout=180,
            )
        return

    # Native Media Preview mode — single photo
    if len(items) == 1 and items[0].kind == "photo":
        item = items[0]
        await context.bot.send_chat_action(chat_id=pending.chat_id, action=ChatAction.UPLOAD_PHOTO)
        with item.path.open("rb") as photo_fp:
            await context.bot.send_photo(
                chat_id=pending.chat_id,
                photo=photo_fp,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=pending.source_message_id,
                read_timeout=120,
                write_timeout=180,
            )
        return

    # Native Media Preview mode — multi-item carousel (up to 10 items)
    await context.bot.send_chat_action(chat_id=pending.chat_id, action=ChatAction.UPLOAD_PHOTO)
    with contextlib.ExitStack() as stack:
        media_group = []
        for idx, item in enumerate(items[:10]):
            fp = stack.enter_context(item.path.open("rb"))
            item_caption = caption if idx == 0 else None
            parse_mode = ParseMode.HTML if idx == 0 else None
            if item.kind == "video":
                thumb_fp = (
                    stack.enter_context(item.thumbnail_path.open("rb"))
                    if item.thumbnail_path and item.thumbnail_path.is_file()
                    else None
                )
                media_group.append(
                    InputMediaVideo(
                        media=fp,
                        width=item.width,
                        height=item.height,
                        duration=item.duration,
                        thumbnail=thumb_fp,
                        supports_streaming=True,
                        caption=item_caption,
                        parse_mode=parse_mode,
                    )
                )
            else:
                media_group.append(
                    InputMediaPhoto(
                        media=fp,
                        caption=item_caption,
                        parse_mode=parse_mode,
                    )
                )

        await context.bot.send_media_group(
            chat_id=pending.chat_id,
            media=media_group,
            reply_to_message_id=pending.source_message_id,
            read_timeout=120,
            write_timeout=180,
        )


def register_handlers(app: Application, runtime: BotRuntime) -> None:
    app.bot_data["runtime"] = runtime
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(
        MessageHandler(
            filters.PHOTO | filters.VIDEO | filters.ANIMATION | filters.AUDIO,
            handle_forwarded_media,
        )
    )
