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
    tg_ext_stub.MessageReactionHandler = MagicMock  # type: ignore[attr-defined]
    tg_ext_stub.filters = MagicMock()  # type: ignore[attr-defined]
    sys.modules["telegram.ext"] = tg_ext_stub

from src.bot import (
    FileTooLargeError,
    TelegramFrameoBot,
    extract_frameo_caption_trigger,
    extract_image_file_info,
    is_chat_allowed,
)
from src.config import BotConfig, normalize_emoji
from src.frameo_client import FrameoClient, FrameoSendError
from src.image_utils import get_image_dimensions


def _make_png_bytes(width: int, height: int) -> bytes:
    import struct

    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"


def _make_jpeg_bytes(width: int, height: int) -> bytes:
    import struct

    # SOI + SOF0 segment (length=11, precision=8, height, width, components=3)
    return b"\xff\xd8\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 3) + b"\x00" * 6 + b"\xff\xd9"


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
        enable_id_command=False,
        temp_photo_dir=tmp_dir,
        group_mode="trigger",
        group_trigger_emojis=frozenset({normalize_emoji("🖼️"), normalize_emoji("🏆")}),
        allowed_trigger_user_ids=frozenset(),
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
    msg.text = kwargs.get("text", None)
    msg.message_id = kwargs.get("message_id", 1)
    msg.reply_to_message = kwargs.get("reply_to_message", None)
    msg.reply_text = AsyncMock()
    return msg


def _make_context(seen_paths: list[Path]) -> MagicMock:
    async def fake_download(custom_path: Path) -> None:
        custom_path.write_bytes(b"fake-jpeg-data")
        seen_paths.append(custom_path)

    tg_file = MagicMock()
    tg_file.download_to_drive = AsyncMock(side_effect=fake_download)

    context = MagicMock()
    context.bot.get_file = AsyncMock(return_value=tg_file)
    context.bot.set_message_reaction = AsyncMock()
    context.bot.send_message = AsyncMock()
    return context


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

    def test_extract_frameo_caption_trigger(self) -> None:
        self.assertEqual(extract_frameo_caption_trigger("/frameo"), (True, None))
        self.assertEqual(
            extract_frameo_caption_trigger("/frameo Urlaub in Rom"),
            (True, "Urlaub in Rom"),
        )
        self.assertEqual(
            extract_frameo_caption_trigger("Schönes Foto /FRAMEO@MeinBot!"),
            (False, "Schönes Foto /FRAMEO@MeinBot!"),
        )
        self.assertEqual(
            extract_frameo_caption_trigger("Schönes Foto /frameo@MeinBot"),
            (True, "Schönes Foto"),
        )
        self.assertEqual(
            extract_frameo_caption_trigger("Nur ein normales Foto"),
            (False, "Nur ein normales Foto"),
        )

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
        with self.assertRaises(FileTooLargeError):
            extract_image_file_info(_make_message(document=huge_doc), self.config)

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

    def test_private_chat_sends_immediately_and_deletes_temp_file(self) -> None:
        async def _run() -> None:
            seen_paths: list[Path] = []
            context = _make_context(seen_paths)

            update = MagicMock()
            update.effective_chat = MagicMock(id=424242, type="private")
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

            # Fehlerfall: Auch bei FrameoSendError wird die Temp-Datei gelöscht + Fehlermeldung gesendet
            frameo.send_photo = AsyncMock(side_effect=FrameoSendError("offline"))
            await bot.handle_media(update, context)
            self.assertEqual(len(seen_paths), 2)
            self.assertFalse(seen_paths[1].exists(), "Temporäres Foto blieb nach Fehler liegen!")
            update.effective_message.reply_text.assert_awaited_once()

        asyncio.run(_run())

    def test_group_trigger_mode_caption_reply_and_emoji_reaction(self) -> None:
        async def _run() -> None:
            seen_paths: list[Path] = []
            context = _make_context(seen_paths)
            frameo = MagicMock(spec=FrameoClient)
            frameo.send_photo = AsyncMock()
            bot = TelegramFrameoBot(self.config, frameo=frameo)

            # 1) Normales Gruppenfoto OHNE /frameo -> nicht sofort senden, nur Metadaten cachen
            normal_msg = _make_message(
                message_id=10, photo=[MagicMock(file_id="g1")], caption="Oma & Opa"
            )
            upd1 = MagicMock(
                effective_chat=MagicMock(id=-100111222333, type="supergroup"),
                effective_message=normal_msg,
                effective_user=MagicMock(id=777),
            )
            await bot.handle_media(upd1, context)
            frameo.send_photo.assert_not_awaited()

            # 2) Unbekannte Reaktion (😂) -> nichts passiert
            react_other = MagicMock()
            react_other.message_reaction = MagicMock(
                chat=MagicMock(id=-100111222333, type="supergroup"),
                message_id=10,
                user=MagicMock(id=777),
                old_reaction=(),
                new_reaction=(MagicMock(emoji="😂"),),
            )
            await bot.handle_reaction(react_other, context)
            frameo.send_photo.assert_not_awaited()

            # 3) Bilderrahmen-Reaktion (auch ohne U+FE0F Variation Selector!) -> Foto wird gesendet
            react_frame = MagicMock()
            react_frame.message_reaction = MagicMock(
                chat=MagicMock(id=-100111222333, type="supergroup"),
                message_id=10,
                user=MagicMock(id=777),
                old_reaction=(),
                new_reaction=(MagicMock(emoji="🖼"),),
            )
            await bot.handle_reaction(react_frame, context)
            self.assertEqual(frameo.send_photo.await_count, 1)
            self.assertEqual(frameo.send_photo.call_args.kwargs["caption"], "Oma & Opa")
            self.assertFalse(seen_paths[-1].exists())

            # 4) Zweite Reaktion auf dasselbe Foto -> kein doppelter Versand!
            react_dup = MagicMock()
            react_dup.message_reaction = MagicMock(
                chat=MagicMock(id=-100111222333, type="supergroup"),
                message_id=10,
                user=MagicMock(id=888),
                old_reaction=(),
                new_reaction=(MagicMock(emoji="🏆"),),
            )
            await bot.handle_reaction(react_dup, context)
            self.assertEqual(frameo.send_photo.await_count, 1)

            # 5) Foto MIT /frameo direkt in der Bildunterschrift -> sofort gesendet, /frameo entfernt
            cmd_caption_msg = _make_message(
                message_id=11,
                photo=[MagicMock(file_id="g2")],
                caption="/frameo Grüße aus den Bergen",
            )
            upd2 = MagicMock(
                effective_chat=MagicMock(id=-100111222333, type="supergroup"),
                effective_message=cmd_caption_msg,
                effective_user=MagicMock(id=777),
            )
            await bot.handle_media(upd2, context)
            self.assertEqual(frameo.send_photo.await_count, 2)
            self.assertEqual(
                frameo.send_photo.call_args.kwargs["caption"], "Grüße aus den Bergen"
            )

            # 6) Reply mit /frameo auf ein Foto (mit neuer Caption)
            reply_msg = _make_message(
                message_id=12,
                text="/frameo Neuer Titel",
                reply_to_message=normal_msg,
            )
            upd3 = MagicMock(
                effective_chat=MagicMock(id=-100111222333, type="supergroup"),
                effective_message=reply_msg,
                effective_user=MagicMock(id=777),
            )
            await bot.handle_frameo_command(upd3, context)
            self.assertEqual(frameo.send_photo.await_count, 3)
            self.assertEqual(frameo.send_photo.call_args.kwargs["caption"], "Neuer Titel")

        asyncio.run(_run())

    def test_private_quality_filters_do_not_affect_groups(self) -> None:
        async def _run() -> None:
            # Header-Parser testen (PNG & JPEG)
            png_path = self.tmp_dir / "sample.png"
            png_path.write_bytes(_make_png_bytes(2560, 1440))
            self.assertEqual(get_image_dimensions(png_path), (2560, 1440))

            jpg_path = self.tmp_dir / "sample.jpg"
            jpg_path.write_bytes(_make_jpeg_bytes(1920, 1080))
            self.assertEqual(get_image_dimensions(jpg_path), (1920, 1080))

            cfg = _make_config(
                self.tmp_dir,
                private_min_image_long_edge=1920,
                private_only_uncompressed_documents=True,
            )
            frameo = MagicMock(spec=FrameoClient)
            frameo.send_photo = AsyncMock()
            bot = TelegramFrameoBot(cfg, frameo=frameo)

            # 1) Privatchat: komprimiertes Foto wird bei private_only_uncompressed_documents=True abgelehnt (ohne Download)
            seen_paths: list[Path] = []
            context = _make_context(seen_paths)
            priv_photo_msg = _make_message(
                photo=[MagicMock(file_id="p_comp", width=2560, height=1440)]
            )
            upd_priv_comp = MagicMock(
                effective_chat=MagicMock(id=424242, type="private"),
                effective_message=priv_photo_msg,
            )
            await bot.handle_media(upd_priv_comp, context)
            frameo.send_photo.assert_not_awaited()
            context.bot.get_file.assert_not_awaited()
            priv_photo_msg.reply_text.assert_awaited_once()

            # 2) Privatchat: unkomprimiertes PNG-Dokument mit nur 800x600 -> abgelehnt & Temp-Datei gelöscht
            small_png_bytes = _make_png_bytes(800, 600)

            async def fake_download_small_png(custom_path: Path) -> None:
                custom_path.write_bytes(small_png_bytes)
                seen_paths.append(custom_path)

            tg_file_small = MagicMock()
            tg_file_small.download_to_drive = AsyncMock(side_effect=fake_download_small_png)
            context.bot.get_file = AsyncMock(return_value=tg_file_small)

            priv_small_doc = _make_message(
                document=MagicMock(file_id="doc_small", mime_type="image/png", file_size=5000)
            )
            upd_priv_small = MagicMock(
                effective_chat=MagicMock(id=424242, type="private"),
                effective_message=priv_small_doc,
            )
            await bot.handle_media(upd_priv_small, context)
            frameo.send_photo.assert_not_awaited()
            priv_small_doc.reply_text.assert_awaited_once()
            self.assertFalse(seen_paths[-1].exists(), "Abgelehnte Temp-Datei wurde nicht gelöscht!")

            # 3) Gruppe: dasselbe kleine komprimierte Foto mit /frameo geht TROTZDEM durch!
            group_small_msg = _make_message(
                message_id=99,
                photo=[MagicMock(file_id="g_small", width=800, height=600)],
                caption="/frameo Gruppenfoto",
            )
            upd_group = MagicMock(
                effective_chat=MagicMock(id=-100111222333, type="supergroup"),
                effective_message=group_small_msg,
                effective_user=MagicMock(id=777),
            )
            await bot.handle_media(upd_group, context)
            frameo.send_photo.assert_awaited_once()

        asyncio.run(_run())

    def test_frameo_client_retries_transient_errors(self) -> None:
        async def _run() -> None:
            client = FrameoClient(
                self.config, max_attempts=3, retry_delay_seconds=0.0
            )
            calls = 0

            async def flaky_send(cmd: list[str]) -> None:
                nonlocal calls
                calls += 1
                if calls < 2:
                    raise FrameoSendError("unframeo: sdg: connection closed")

            with patch.object(client, "_run_send_once", side_effect=flaky_send):
                await client.send_photo(self.tmp_dir / "photo.jpg")
            self.assertEqual(calls, 2)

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
