from __future__ import annotations

import base64
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
    }
)

MIME_TO_EXTENSION: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def normalize_emoji(emoji: str) -> str:
    """Entfernt Variation Selector-16 (U+FE0F), damit iOS/Android-Emojis identisch matchen."""
    return emoji.strip().replace("\ufe0f", "")


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "ja"}


def _parse_int_set(raw: str | None) -> frozenset[int]:
    if not raw or not raw.strip():
        return frozenset()
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        ids.add(int(cleaned))
    return frozenset(ids)


def _parse_emojis(raw: str | None, default: str) -> frozenset[str]:
    source = raw if (raw is not None and raw.strip()) else default
    emojis: set[str] = set()
    for part in source.split(","):
        norm = normalize_emoji(part)
        if norm:
            emojis.add(norm)
    return frozenset(emojis)


def _resolve_temp_dir(configured: str | None) -> Path:
    if configured and configured.strip():
        path = Path(configured.strip())
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        return path

    # Bevorzugt RAM-Disk (/dev/shm) unter Linux, damit Fotos nie auf die Festplatte geschrieben werden
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        path = shm / "telegram-frameo"
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        return path

    return Path(tempfile.mkdtemp(prefix="telegram-frameo-"))


def _resolve_unframeo_config(
    config_path: str | None, config_b64: str | None, temp_dir: Path
) -> Path | None:
    if config_b64 and config_b64.strip():
        decoded = base64.b64decode(config_b64.strip())
        target = temp_dir / "unframeo-config.json"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, decoded)
        finally:
            os.close(fd)
        return target

    if config_path and config_path.strip():
        return Path(config_path.strip())

    return None


@dataclass(frozen=True)
class BotConfig:
    telegram_bot_token: str
    allowed_chat_ids: frozenset[int]
    unframeo_bin: str
    unframeo_config: Path | None
    unframeo_frame: str | None
    unframeo_net: str
    unframeo_fit: bool
    forward_captions: bool
    accept_image_documents: bool
    react_on_success: bool
    enable_id_command: bool
    temp_photo_dir: Path
    group_mode: str = "trigger"
    group_trigger_emojis: frozenset[str] = frozenset(
        {normalize_emoji("🖼️"), normalize_emoji("🏆")}
    )
    allowed_trigger_user_ids: frozenset[int] = frozenset()
    private_min_image_long_edge: int = 1280
    private_only_uncompressed_documents: bool = False

    @classmethod
    def from_env(cls) -> BotConfig:
        load_dotenv()

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN ist nicht gesetzt.")

        net = os.getenv("UNFRAMEO_NET", "auto").strip().lower()
        if net not in {"auto", "local", "relay"}:
            raise ValueError(
                f"Ungültiger UNFRAMEO_NET Wert: {net!r}. Erlaubt sind: auto, local, relay."
            )

        group_mode = os.getenv("GROUP_MODE", "trigger").strip().lower()
        if group_mode not in {"trigger", "auto"}:
            raise ValueError(
                f"Ungültiger GROUP_MODE Wert: {group_mode!r}. Erlaubt sind: trigger, auto."
            )

        temp_dir = _resolve_temp_dir(os.getenv("TEMP_PHOTO_DIR"))
        unframeo_config = _resolve_unframeo_config(
            os.getenv("UNFRAMEO_CONFIG"),
            os.getenv("UNFRAMEO_CONFIG_B64"),
            temp_dir,
        )

        allowed_chat_ids = _parse_int_set(os.getenv("ALLOWED_CHAT_IDS"))
        if not allowed_chat_ids:
            logger.warning(
                "ALLOWED_CHAT_IDS ist leer! Es werden aus Sicherheitsgründen KEINE Bilder weitergeleitet, "
                "bis mindestens eine Chat-ID eingetragen ist."
            )

        frame_name = os.getenv("UNFRAMEO_FRAME", "").strip() or None

        raw_min_edge = os.getenv("PRIVATE_MIN_IMAGE_LONG_EDGE", "1280").strip()
        private_min_edge = int(raw_min_edge) if raw_min_edge else 0
        if private_min_edge < 0:
            raise ValueError("PRIVATE_MIN_IMAGE_LONG_EDGE darf nicht negativ sein.")

        return cls(
            telegram_bot_token=token,
            allowed_chat_ids=allowed_chat_ids,
            unframeo_bin=os.getenv("UNFRAMEO_BIN", "unframeo").strip() or "unframeo",
            unframeo_config=unframeo_config,
            unframeo_frame=frame_name,
            unframeo_net=net,
            unframeo_fit=_parse_bool(os.getenv("UNFRAMEO_FIT"), False),
            forward_captions=_parse_bool(os.getenv("FORWARD_CAPTIONS"), True),
            accept_image_documents=_parse_bool(
                os.getenv("ACCEPT_IMAGE_DOCUMENTS"), True
            ),
            react_on_success=_parse_bool(os.getenv("REACT_ON_SUCCESS"), True),
            enable_id_command=_parse_bool(os.getenv("ENABLE_ID_COMMAND"), False),
            temp_photo_dir=temp_dir,
            group_mode=group_mode,
            group_trigger_emojis=_parse_emojis(
                os.getenv("GROUP_TRIGGER_EMOJIS"), "🖼️,🏆"
            ),
            allowed_trigger_user_ids=_parse_int_set(
                os.getenv("ALLOWED_TRIGGER_USER_IDS")
            ),
            private_min_image_long_edge=private_min_edge,
            private_only_uncompressed_documents=_parse_bool(
                os.getenv("PRIVATE_ONLY_UNCOMPRESSED_DOCUMENTS"), False
            ),
        )
