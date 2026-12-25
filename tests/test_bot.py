from __future__ import annotations

import asyncio
import base64
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Leichte Stubs, falls python-telegram-bot / python-dotenv lokal noch nicht installiert sind
try:
    import dotenv  # noqa: F401
except ImportError:
    dotenv_stub = types.ModuleType("dotenv")
    dotenv_stub.load_dotenv = lambda *args, **kwargs: False  # type: ignore[attr-defined]
    sys.modules["dotenv"] = dotenv_stub

try:
    import telegram  # noqa: F401
except ImportError:
    tg_stub = types.ModuleType("telegram")
    tg_stub.Message = MagicMock  # type: ignore[attr-defined]
    tg_stub.Update = MagicMock  # type: ignore[attr-defined]
    tg_stub.ReactionTypeEmoji = lambda emoji: ("reaction", emoji)  # type: ignore[attr-defined]
    sys.modules["telegram"] = tg_stub

    tg_ext_stub = types.ModuleType("telegram.ext")
    tg_ext_stub.Application = MagicMock  # type: ignore[attr-defined]
    tg_ext_stub.ApplicationBuilder = MagicMock  # type: ignore[attr-defined]
    tg_ext_stub.CommandHandler = MagicMock  # type: ignore[attr-defined]
    tg_ext_stub.ContextTypes = MagicMock  # type: ignore[attr-defined]
    tg_ext_stub.MessageHandler = MagicMock  # type: ignore[attr-defined]
    tg_ext_stub.filters = MagicMock()  # type: ignore[attr-defined]
    sys.modules["telegram.ext"] = tg_ext_stub

from src.bot import TelegramFrameoBot, extract_image_file_info, is_chat_allowed
from src.config import BotConfig
from src.frameo_client import FrameoClient, FrameoSendError


def _make_config(tmp_dir: Path, **overrides) -> BotConfig:
    defaults = dict(
        telegram_bot_token="123:test-token",
        allowed_chat_ids=frozenset({-100111222333, 424242}),
        unframeo_bin="unframeo",
        unframeo_config=tmp_dir / "config.json",
        unframeo_frame=None,
        unframeo_net="auto",
        unframeo_fit=False,
        forward_captions=True,
        accept_image_documents=True,
        react_on_success=True,
        enable_id_command=True,
        temp_photo_dir=tmp_dir,
    )
    defaults.update(overrides)
    return BotConfig(**defaults)


def _make_message(**kwargs) -> MagicMock:
    msg = MagicMock()
    msg.photo = kwargs.get("photo", [])
    msg.video = kwargs.get("video", None)
    msg.animation = kwargs.get("animation", None)
    msg.video_note = kwargs.get("video_note", None)
    msg.sticker = kwargs.get("sticker", None)
    msg.document = kwargs.get("document", None)
    msg.caption = kwargs.get("caption", None)
    msg.message_id = kwargs.get("message_id", 1)
    msg.set_reaction = AsyncMock()
    msg.reply_text = AsyncMock()
    return msg


class TestTelegramFrameoBot(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.config = _make_config(self.tmp_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_allowlist_checks(self) -> None:
        self.assertTrue(is_chat_allowed(-100111222333, self.config))
        self.assertTrue(is_chat_allowed(424242, self.config))
        self.assertFalse(is_chat_allowed(999999, self.config))

        empty_cfg = _make_config(self.tmp_dir, allowed_chat_ids=frozenset())
        self.assertFalse(is_chat_allowed(424242, empty_cfg))

    def test_extract_photo_picks_highest_resolution(self) -> None:
        small = MagicMock(file_id="small_id")
        large = MagicMock(file_id="large_id")
        msg = _make_message(photo=[small, large])
        self.assertEqual(extract_image_file_info(msg, self.config), ("large_id", ".jpg"))

    def test_ignores_videos_gifs_and_stickers(self) -> None:
        self.assertIsNone(extract_image_file_info(_make_message(video=MagicMock()), self.config))
        self.assertIsNone(extract_image_file_info(_make_message(animation=MagicMock()), self.config))
        self.assertIsNone(extract_image_file_info(_make_message(video_note=MagicMock()), self.config))
        self.assertIsNone(extract_image_file_info(_make_message(sticker=MagicMock()), self.config))

        gif_doc = MagicMock(file_id="gif_id", mime_type="image/gif")
        self.assertIsNone(extract_image_file_info(_make_message(document=gif_doc), self.config))

        mp4_doc = MagicMock(file_id="mp4_id", mime_type="video/mp4")
        self.assertIsNone(extract_image_file_info(_make_message(document=mp4_doc), self.config))

    def test_accepts_static_image_documents_only_when_enabled(self) -> None:
        png_doc = MagicMock(file_id="png_id", mime_type="image/png", file_size=1024)
        msg = _make_message(document=png_doc)
        self.assertEqual(extract_image_file_info(msg, self.config), ("png_id", ".png"))

        huge_doc = MagicMock(
            file_id="huge_id", mime_type="image/png", file_size=25 * 1024 * 1024
        )
        self.assertIsNone(
            extract_image_file_info(_make_message(document=huge_doc), self.config)
        )

        disabled_cfg = _make_config(self.tmp_dir, accept_image_documents=False)
        self.assertIsNone(extract_image_file_info(msg, disabled_cfg))

    def test_build_send_command(self) -> None:
        cfg = _make_config(
            self.tmp_dir,
            unframeo_frame="OmaRahmen",
            unframeo_net="local",
            unframeo_fit=True,
        )
        client = FrameoClient(cfg)
        photo = self.tmp_dir / "test.jpg"
        cmd = client.build_send_command(photo, caption="  Hallo\nFamilie!  ")
        self.assertEqual(
            cmd,
            [
                "unframeo",
                "-config",
                str(self.tmp_dir / "config.json"),
                "-frame",
                "OmaRahmen",
                "-net",
                "local",
                "-timeout",
                "90s",
                "-fit",
                "-caption",
                "Hallo Familie!",
                "send",
                str(photo),
            ],
        )

    def test_handle_media_deletes_temp_file_on_success_and_error(self) -> None:
        async def _run() -> None:
            # 1) Erfolgsfall: Temp-Datei wird erstellt und danach gelöscht
            seen_paths: list[Path] = []

            async def fake_download(custom_path: Path) -> None:
                custom_path.write_bytes(b"fake-jpeg-data")
                seen_paths.append(custom_path)

            tg_file = MagicMock()
            tg_file.download_to_drive = AsyncMock(side_effect=fake_download)

            context = MagicMock()
            context.bot.get_file = AsyncMock(return_value=tg_file)

            update = MagicMock()
            update.effective_chat = MagicMock(id=-100111222333, type="supergroup")
            update.effective_message = _make_message(
                photo=[MagicMock(file_id="p1")], caption="Urlaub"
            )

            frameo = MagicMock(spec=FrameoClient)
            frameo.send_photo = AsyncMock()

            bot = TelegramFrameoBot(self.config, frameo=frameo)
            await bot.handle_media(update, context)

            frameo.send_photo.assert_awaited_once()
            self.assertEqual(len(seen_paths), 1)
            self.assertFalse(seen_paths[0].exists(), "Temporäres Foto wurde nicht gelöscht!")

            # 2) Fehlerfall: Auch bei FrameoSendError wird die Temp-Datei gelöscht
            frameo.send_photo = AsyncMock(side_effect=FrameoSendError("offline"))
            await bot.handle_media(update, context)
            self.assertEqual(len(seen_paths), 2)
            self.assertFalse(seen_paths[1].exists(), "Temporäres Foto blieb nach Fehler liegen!")

        asyncio.run(_run())

    def test_unframeo_config_b64_decoding(self) -> None:
        payload = b'{"frames": []}'
        b64 = base64.b64encode(payload).decode("ascii")
        env = {
            "TELEGRAM_BOT_TOKEN": "123:abc",
            "ALLOWED_CHAT_IDS": "42",
            "UNFRAMEO_CONFIG_B64": b64,
            "TEMP_PHOTO_DIR": str(self.tmp_dir),
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = BotConfig.from_env()
            self.assertIsNotNone(cfg.unframeo_config)
            assert cfg.unframeo_config is not None
            self.assertEqual(cfg.unframeo_config.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
