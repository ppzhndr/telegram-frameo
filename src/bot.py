from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path

from telegram import Message, ReactionTypeEmoji, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import ALLOWED_IMAGE_MIME_TYPES, MIME_TO_EXTENSION, BotConfig
from .frameo_client import FrameoClient, FrameoSendError

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
# Token-Leaks in HTTP-Request-Logs verhindern
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("telegram_frameo_bot")


def is_chat_allowed(chat_id: int, config: BotConfig) -> bool:
    return chat_id in config.allowed_chat_ids


def extract_image_file_info(
    message: Message, config: BotConfig
) -> tuple[str, str] | None:
    """
    Prüft, ob die Nachricht ein erlaubtes statisches Bild enthält.
    Gibt (file_id, file_extension) zurück oder None (z. B. bei Videos, GIFs, Stickern).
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
            if isinstance(file_size, int) and file_size > 20 * 1024 * 1024:
                logger.warning(
                    "Bild-Dokument übersprungen (größer als 20 MB Telegram-Limit)."
                )
                return None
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

        await message.reply_text(
            "Hallo! Sende mir einfach Fotos (direkt hier oder in der freigegebenen Gruppe) – "
            "ich schicke sie automatisch an den Frameo-Bilderrahmen. Videos werden ignoriert."
        )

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

    async def handle_media(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        chat = update.effective_chat
        message = update.effective_message
        if not chat or not message:
            return

        if not is_chat_allowed(chat.id, self.config):
            logger.info("Nachricht aus nicht freigegebenem Chat ignoriert (chat_id=%s).", chat.id)
            return

        image_info = extract_image_file_info(message, self.config)
        if image_info is None:
            return

        file_id, ext = image_info
        temp_path = self.config.temp_photo_dir / f"{uuid.uuid4().hex}{ext}"

        try:
            tg_file = await context.bot.get_file(file_id)
            await tg_file.download_to_drive(custom_path=temp_path)
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass

            caption = message.caption if self.config.forward_captions else None
            await self.frameo.send_photo(temp_path, caption=caption)
            logger.info(
                "Bild weitergeleitet (chat_id=%s, message_id=%s).",
                chat.id,
                message.message_id,
            )

            if self.config.react_on_success:
                await self._mark_success(message)

        except FrameoSendError as exc:
            logger.error(
                "Fehler beim Senden an Frameo (chat_id=%s, message_id=%s): %s",
                chat.id,
                message.message_id,
                exc,
            )
            if chat.type == "private":
                await message.reply_text(
                    "Das Bild konnte leider nicht an den Bilderrahmen gesendet werden. "
                    "Bitte später erneut versuchen."
                )
        except Exception:
            logger.exception(
                "Unerwarteter Fehler bei Bildverarbeitung (chat_id=%s, message_id=%s).",
                chat.id,
                message.message_id,
            )
        finally:
            # Datenschutz: Temporäres Bild IMMER sofort löschen
            _secure_delete(temp_path)

    async def _mark_success(self, message: Message) -> None:
        try:
            await message.set_reaction([ReactionTypeEmoji("👍")])
        except Exception:
            # Falls Reaktionen in einer Gruppe deaktiviert sind, still ignorieren
            pass

    def build_application(self) -> Application:
        app = ApplicationBuilder().token(self.config.telegram_bot_token).build()

        app.add_handler(CommandHandler("start", self.handle_start))
        if self.config.enable_id_command:
            app.add_handler(CommandHandler("id", self.handle_id))

        # Nur neue Fotos und (optional) Bild-Dokumente annehmen – Videos/GIFs/Audio und bearbeitete Nachrichten ignorieren
        media_filter = (
            (filters.PHOTO | filters.Document.ALL)
            & ~filters.UpdateType.EDITED_MESSAGE
        )
        app.add_handler(MessageHandler(media_filter, self.handle_media))

        return app


def main() -> None:
    config = BotConfig.from_env()
    bot = TelegramFrameoBot(config)
    app = bot.build_application()

    logger.info(
        "Bot gestartet (erlaubte Chats: %d, Netzwerkmodus: %s, RAM/Temp-Ordner: %s).",
        len(config.allowed_chat_ids),
        config.unframeo_net,
        config.temp_photo_dir,
    )
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
