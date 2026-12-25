from __future__ import annotations

import logging
import os
import re
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from telegram import Message, ReactionTypeEmoji, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    MessageReactionHandler,
    filters,
)

from .config import (
    ALLOWED_IMAGE_MIME_TYPES,
    MIME_TO_EXTENSION,
    BotConfig,
    normalize_emoji,
)
from .frameo_client import FrameoClient, FrameoSendError
from .image_utils import get_image_dimensions

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
# Token-Leaks in HTTP-Request-Logs verhindern
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("telegram_frameo_bot")

# Matcht /frameo oder /frameo@MeinBotName als eigenes Wort (case-insensitive)
_FRAMEO_CMD_RE = re.compile(r"(?<!\S)/frameo(?:@[A-Za-z0-9_]+)?(?!\S)", re.IGNORECASE)

MAX_CACHED_GROUP_PHOTOS = 500
MAX_SENT_MESSAGE_HISTORY = 1000


@dataclass(frozen=True)
class CachedPhoto:
    file_id: str
    ext: str
    caption: str | None


def is_chat_allowed(chat_id: int, config: BotConfig) -> bool:
    return chat_id in config.allowed_chat_ids


def is_trigger_user_allowed(user_id: int | None, config: BotConfig) -> bool:
    """Prüft optional, ob ein bestimmter Nutzer in einer Gruppe den Versand auslösen darf."""
    if not config.allowed_trigger_user_ids:
        return True
    if user_id is None:
        return False
    return user_id in config.allowed_trigger_user_ids


def extract_frameo_caption_trigger(caption: str | None) -> tuple[bool, str | None]:
    """
    Prüft, ob '/frameo' in einer Bildunterschrift steht.
    Gibt (triggered, bereinigte_caption) zurück.
    """
    if not caption:
        return False, None
    if not _FRAMEO_CMD_RE.search(caption):
        return False, caption
    cleaned = _FRAMEO_CMD_RE.sub("", caption)
    cleaned = " ".join(cleaned.split()).strip()
    return True, (cleaned or None)


MAX_TELEGRAM_BOT_FILE_BYTES = 20 * 1024 * 1024


class FileTooLargeError(ValueError):
    """Wird ausgelöst, wenn ein Bild-Dokument das 20-MB-Limit der Telegram Bot API überschreitet."""


def extract_image_file_info(
    message: Message, config: BotConfig
) -> tuple[str, str] | None:
    """
    Prüft, ob die Nachricht ein erlaubtes statisches Bild enthält.
    Gibt (file_id, file_extension) zurück oder None (z. B. bei Videos, GIFs, Stickern).
    Löst FileTooLargeError aus, wenn ein Bild-Dokument > 20 MB groß ist.
    """
    # Videos, Animationen/GIFs und Videonachrichten strikt ignorieren
    if message.video or message.animation or message.video_note or message.sticker:
        return None

    if message.photo:
        # Höchste verfügbare Auflösung wählen
        best_photo = message.photo[-1]
        return best_photo.file_id, ".jpg"

    if config.accept_image_documents and message.document:
        mime = (message.document.mime_type or "").lower()
        if mime in ALLOWED_IMAGE_MIME_TYPES:
            # Telegram Bot API erlaubt max. 20 MB Downloadgröße
            file_size = getattr(message.document, "file_size", None)
            if isinstance(file_size, int) and file_size > MAX_TELEGRAM_BOT_FILE_BYTES:
                logger.warning(
                    "Bild-Dokument übersprungen (größer als 20 MB Telegram-Limit)."
                )
                raise FileTooLargeError("Bild ist größer als 20 MB (Telegram-Limit).")
            return message.document.file_id, MIME_TO_EXTENSION[mime]

    return None


def _secure_delete(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError as exc:
        logger.warning("Temporäre Datei konnte nicht gelöscht werden: %s", exc)


class TelegramFrameoBot:
    def __init__(self, config: BotConfig, frameo: FrameoClient | None = None) -> None:
        self.config = config
        self.frameo = frameo or FrameoClient(config)
        # Speichert nur (chat_id, message_id) -> Telegram file_id im RAM (NIEMALS Bilddaten)
        self._group_photo_cache: OrderedDict[tuple[int, int], CachedPhoto] = (
            OrderedDict()
        )
        # Verhindert doppelten Versand bei mehrfachen Reaktionen auf dasselbe Bild
        self._sent_messages: OrderedDict[tuple[int, int], None] = OrderedDict()

    def _cache_group_photo(
        self, chat_id: int, message_id: int, photo: CachedPhoto
    ) -> None:
        key = (chat_id, message_id)
        self._group_photo_cache[key] = photo
        self._group_photo_cache.move_to_end(key)
        while len(self._group_photo_cache) > MAX_CACHED_GROUP_PHOTOS:
            self._group_photo_cache.popitem(last=False)

    def _mark_sent(self, chat_id: int, message_id: int) -> None:
        key = (chat_id, message_id)
        self._sent_messages[key] = None
        self._sent_messages.move_to_end(key)
        while len(self._sent_messages) > MAX_SENT_MESSAGE_HISTORY:
            self._sent_messages.popitem(last=False)

    def _was_already_sent(self, chat_id: int, message_id: int) -> bool:
        return (chat_id, message_id) in self._sent_messages

    async def handle_start(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        chat = update.effective_chat
        message = update.effective_message
        if not chat or not message:
            return

        if not is_chat_allowed(chat.id, self.config):
            logger.info("Unautorisierter /start Versuch ignoriert (chat_id=%s).", chat.id)
            return

        if chat.type == "private":
            text = (
                "Hallo! Schicke mir hier direkt Fotos (oder leite sie aus einer Gruppe weiter) – "
                "ich sende sie automatisch an deinen Frameo-Bilderrahmen. Videos werden ignoriert."
            )
        else:
            text = (
                "Hallo! In dieser Gruppe schicke ich Fotos an den Frameo-Bilderrahmen, wenn:\n"
                "• `/frameo` in der Bildunterschrift steht,\n"
                "• jemand mit `/frameo` auf ein Foto antwortet, oder\n"
                "• mit dem freigegebenen Emoji auf das Foto reagiert wird."
            )
        await message.reply_text(text, parse_mode="Markdown")

    async def handle_id(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not self.config.enable_id_command:
            return
        chat = update.effective_chat
        message = update.effective_message
        if not chat or not message:
            return

        await message.reply_text(f"Chat-ID: `{chat.id}`", parse_mode="Markdown")

    async def handle_frameo_command(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Verarbeitet '/frameo [optionale Caption]' als Antwort (Reply) auf ein Foto."""
        chat = update.effective_chat
        message = update.effective_message
        if not chat or not message:
            return

        if not is_chat_allowed(chat.id, self.config):
            logger.info(
                "/frameo aus nicht freigegebenem Chat ignoriert (chat_id=%s).", chat.id
            )
            return

        user_id = update.effective_user.id if update.effective_user else None
        if chat.type != "private" and not is_trigger_user_allowed(user_id, self.config):
            logger.info(
                "/frameo von nicht berechtigtem Nutzer ignoriert (chat_id=%s).", chat.id
            )
            return

        target = message.reply_to_message
        if not target:
            if chat.type == "private":
                await message.reply_text(
                    "Tipp: Schicke mir einfach direkt ein Foto oder antworte mit /frameo auf ein Foto."
                )
            return

        try:
            image_info = extract_image_file_info(target, self.config)
        except FileTooLargeError:
            await message.reply_text(
                "❌ Das Bild ist größer als 20 MB (Telegram-Bot-Limit) und kann leider nicht automatisch übertragen werden."
            )
            return
        if image_info is None:
            await message.reply_text(
                "❌ Diese Nachricht enthält kein unterstütztes Bild (Videos, GIFs und Text werden nicht an den Bilderrahmen gesendet)."
            )
            return

        file_id, ext = image_info
        # Optional neue Bildunterschrift aus '/frameo Neue Caption', sonst Original-Caption
        _, override_caption = extract_frameo_caption_trigger(message.text)
        caption = override_caption if override_caption is not None else target.caption

        await self._download_and_send(
            context=context,
            chat_id=chat.id,
            chat_type=chat.type,
            target_message_id=target.message_id,
            file_id=file_id,
            ext=ext,
            caption=caption,
            reply_message_for_errors=message,
        )

    async def handle_media(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        chat = update.effective_chat
        message = update.effective_message
        if not chat or not message:
            return

        if not is_chat_allowed(chat.id, self.config):
            logger.info(
                "Nachricht aus nicht freigegebenem Chat ignoriert (chat_id=%s).",
                chat.id,
            )
            return

        try:
            image_info = extract_image_file_info(message, self.config)
        except FileTooLargeError:
            if chat.type == "private":
                await message.reply_text(
                    "❌ Das Bild ist größer als 20 MB (Telegram-Bot-Limit) und kann leider nicht automatisch übertragen werden."
                )
            return
        if image_info is None:
            return

        file_id, ext = image_info
        has_cmd, cleaned_caption = extract_frameo_caption_trigger(message.caption)

        # In Privatchats: Qualitätsfilter prüfen (gilt NICHT für Gruppen) und direkt senden
        if chat.type == "private":
            if not await self._check_private_quality_pre_download(message):
                return
            await self._download_and_send(
                context=context,
                chat_id=chat.id,
                chat_type=chat.type,
                target_message_id=message.message_id,
                file_id=file_id,
                ext=ext,
                caption=cleaned_caption,
                reply_message_for_errors=message,
                enforce_min_long_edge=self.config.private_min_image_long_edge,
            )
            return

        # In Gruppen: Metadaten im RAM merken (für spätere Emoji-Reaktionen)
        self._cache_group_photo(
            chat.id,
            message.message_id,
            CachedPhoto(file_id=file_id, ext=ext, caption=cleaned_caption),
        )

        if self.config.group_mode == "auto":
            await self._download_and_send(
                context=context,
                chat_id=chat.id,
                chat_type=chat.type,
                target_message_id=message.message_id,
                file_id=file_id,
                ext=ext,
                caption=cleaned_caption,
                reply_message_for_errors=None,
            )
            return

        # group_mode == "trigger": nur senden, wenn '/frameo' in der Bildunterschrift steht
        if has_cmd:
            user_id = update.effective_user.id if update.effective_user else None
            if not is_trigger_user_allowed(user_id, self.config):
                logger.info(
                    "/frameo Caption von nicht berechtigtem Nutzer ignoriert (chat_id=%s).",
                    chat.id,
                )
                return
            await self._download_and_send(
                context=context,
                chat_id=chat.id,
                chat_type=chat.type,
                target_message_id=message.message_id,
                file_id=file_id,
                ext=ext,
                caption=cleaned_caption,
                reply_message_for_errors=None,
            )

    async def handle_reaction(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        reaction = update.message_reaction
        if not reaction:
            return

        chat = reaction.chat
        if not is_chat_allowed(chat.id, self.config):
            return

        user_id = reaction.user.id if reaction.user else None
        if chat.type != "private" and not is_trigger_user_allowed(user_id, self.config):
            return

        old_emojis = {
            normalize_emoji(r.emoji)
            for r in reaction.old_reaction
            if getattr(r, "emoji", None)
        }
        new_emojis = {
            normalize_emoji(r.emoji)
            for r in reaction.new_reaction
            if getattr(r, "emoji", None)
        }
        added_emojis = new_emojis - old_emojis
        if not (added_emojis & self.config.group_trigger_emojis):
            return

        key = (chat.id, reaction.message_id)
        if self._was_already_sent(chat.id, reaction.message_id):
            logger.info(
                "Foto wurde bereits an Frameo gesendet, ignoriere weitere Reaktion (chat_id=%s, message_id=%s).",
                chat.id,
                reaction.message_id,
            )
            return

        cached = self._group_photo_cache.get(key)
        if cached is None:
            logger.info(
                "Reaktion auf nicht gecachtes Foto (z. B. vor Bot-Neustart gepostet) (chat_id=%s, message_id=%s).",
                chat.id,
                reaction.message_id,
            )
            return

        await self._download_and_send(
            context=context,
            chat_id=chat.id,
            chat_type=chat.type,
            target_message_id=reaction.message_id,
            file_id=cached.file_id,
            ext=cached.ext,
            caption=cached.caption,
            reply_message_for_errors=None,
        )

    async def _check_private_quality_pre_download(self, message: Message) -> bool:
        """
        Prüft Qualitätsregeln im Direktchat (vor dem Download).
        Gibt True zurück, wenn das Bild weiterverarbeitet werden darf.
        """
        if self.config.private_only_uncompressed_documents and message.photo:
            await message.reply_text(
                "Im Direktchat sind nur unkomprimierte Bilddateien erlaubt. "
                "Bitte sende das Foto über das Büroklammer-Symbol als *Datei (ohne Komprimierung)*.",
                parse_mode="Markdown",
            )
            return False

        min_edge = self.config.private_min_image_long_edge
        if min_edge > 0 and message.photo:
            best = message.photo[-1]
            w = getattr(best, "width", None)
            h = getattr(best, "height", None)
            if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
                if max(w, h) < min_edge:
                    await message.reply_text(
                        f"Das Bild hat nur {w}×{h} px (Minimum im Direktchat: {min_edge} px auf der längeren Seite). "
                        "Bitte als HD-Foto oder unkomprimierte Datei senden."
                    )
                    return False
        return True

    async def _download_and_send(
        self,
        *,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        chat_type: str,
        target_message_id: int,
        file_id: str,
        ext: str,
        caption: str | None,
        reply_message_for_errors: Message | None,
        enforce_min_long_edge: int = 0,
    ) -> None:
        temp_path = self.config.temp_photo_dir / f"{uuid.uuid4().hex}{ext}"

        try:
            tg_file = await context.bot.get_file(file_id)
            await tg_file.download_to_drive(custom_path=temp_path)
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass

            if enforce_min_long_edge > 0:
                dims = get_image_dimensions(temp_path)
                if dims is not None and max(dims) < enforce_min_long_edge:
                    w, h = dims
                    logger.info(
                        "Bild im Direktchat wegen zu geringer Auflösung abgelehnt (%dx%d < %d).",
                        w,
                        h,
                        enforce_min_long_edge,
                    )
                    if reply_message_for_errors is not None:
                        await reply_message_for_errors.reply_text(
                            f"Das Bild hat nur {w}×{h} px (Minimum im Direktchat: {enforce_min_long_edge} px auf der längeren Seite). "
                            "Bitte in höherer Auflösung senden."
                        )
                    return

            effective_caption = caption if self.config.forward_captions else None
            await self.frameo.send_photo(temp_path, caption=effective_caption)
            self._mark_sent(chat_id, target_message_id)
            logger.info(
                "Bild weitergeleitet (chat_id=%s, message_id=%s).",
                chat_id,
                target_message_id,
            )

            if self.config.react_on_success:
                await self._mark_success(context, chat_id, target_message_id)

        except FrameoSendError as exc:
            logger.error(
                "Fehler beim Senden an Frameo (chat_id=%s, message_id=%s): %s",
                chat_id,
                target_message_id,
                exc,
            )
            await self._notify_send_error(
                context=context,
                chat_id=chat_id,
                target_message_id=target_message_id,
                reply_message=reply_message_for_errors,
            )
        except Exception:
            logger.exception(
                "Unerwarteter Fehler bei Bildverarbeitung (chat_id=%s, message_id=%s).",
                chat_id,
                target_message_id,
            )
            await self._notify_send_error(
                context=context,
                chat_id=chat_id,
                target_message_id=target_message_id,
                reply_message=reply_message_for_errors,
            )
        finally:
            # Datenschutz: Temporäres Bild IMMER sofort löschen
            _secure_delete(temp_path)

    async def _notify_send_error(
        self,
        *,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        target_message_id: int,
        reply_message: Message | None,
    ) -> None:
        err_text = (
            "❌ Das Bild konnte leider nicht an den Frameo-Bilderrahmen gesendet werden. "
            "Bitte prüfe, ob der Rahmen online ist, und versuche es später erneut."
        )
        try:
            if reply_message is not None:
                await reply_message.reply_text(err_text)
            else:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=err_text,
                    reply_to_message_id=target_message_id,
                )
        except Exception:
            logger.warning(
                "Fehlermeldung konnte nicht in Telegram gesendet werden (chat_id=%s).",
                chat_id,
            )

    async def _mark_success(
        self, context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int
    ) -> None:
        try:
            await context.bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=[ReactionTypeEmoji("👍")],
            )
        except Exception:
            # Falls Reaktionen in einer Gruppe deaktiviert sind, still ignorieren
            pass

    def build_application(self) -> Application:
        app = ApplicationBuilder().token(self.config.telegram_bot_token).build()

        app.add_handler(CommandHandler("start", self.handle_start))
        app.add_handler(CommandHandler("frameo", self.handle_frameo_command))
        if self.config.enable_id_command:
            app.add_handler(CommandHandler("id", self.handle_id))

        # Nur neue Fotos und (optional) Bild-Dokumente annehmen – Videos/GIFs/Audio und bearbeitete Nachrichten ignorieren
        media_filter = (
            (filters.PHOTO | filters.Document.ALL)
            & ~filters.UpdateType.EDITED_MESSAGE
        )
        app.add_handler(MessageHandler(media_filter, self.handle_media))
        app.add_handler(MessageReactionHandler(self.handle_reaction))

        return app


def main() -> None:
    config = BotConfig.from_env()
    bot = TelegramFrameoBot(config)
    app = bot.build_application()

    logger.info(
        "Bot gestartet (erlaubte Chats: %d, Gruppenmodus: %s, Netzwerkmodus: %s, RAM/Temp-Ordner: %s).",
        len(config.allowed_chat_ids),
        config.group_mode,
        config.unframeo_net,
        config.temp_photo_dir,
    )
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
