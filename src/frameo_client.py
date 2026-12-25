from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from .config import BotConfig

logger = logging.getLogger(__name__)


class FrameoSendError(RuntimeError):
    """Wird ausgelöst, wenn unframeo ein Bild nicht übertragen konnte."""


class FrameoClient:
    """Asynchroner Wrapper um das unframeo-CLI (ohne Shell-Aufruf, sicher gegen Injection)."""

    def __init__(
        self,
        config: BotConfig,
        timeout_seconds: float = 90.0,
        max_attempts: int = 3,
        retry_delay_seconds: float = 3.0,
    ) -> None:
        self._config = config
        self._timeout = timeout_seconds
        self._max_attempts = max(1, max_attempts)
        self._retry_delay = max(0.0, retry_delay_seconds)
        self._send_lock = asyncio.Lock()

    def build_send_command(
        self, photo_path: Path, caption: str | None = None
    ) -> list[str]:
        # Wichtig: unframeo erwartet ALLE Flags VOR dem Subcommand "send"
        # (Usage: unframeo [options] <command> [arguments])
        cmd: list[str] = [self._config.unframeo_bin]

        if self._config.unframeo_config is not None:
            cmd.extend(["-config", str(self._config.unframeo_config)])

        if self._config.unframeo_frame is not None:
            cmd.extend(["-frame", self._config.unframeo_frame])

        cmd.extend(["-net", self._config.unframeo_net])
        cmd.extend(["-timeout", f"{int(self._timeout)}s"])

        if self._config.unframeo_fit:
            cmd.append("-fit")

        if self._config.forward_captions and caption:
            cleaned = " ".join(caption.strip().split())
            if cleaned:
                cmd.extend(["-caption", cleaned[:200]])

        cmd.append("send")
        cmd.append(str(photo_path))
        return cmd

    async def send_photo(self, photo_path: Path, caption: str | None = None) -> None:
        cmd = self.build_send_command(photo_path, caption=caption)

        # Sequenziell senden, damit z. B. Telegram-Alben (mehrere Fotos gleichzeitig) sauber ankommen
        async with self._send_lock:
            last_error: FrameoSendError | None = None
            for attempt in range(1, self._max_attempts + 1):
                try:
                    await self._run_send_once(cmd)
                    logger.info("Foto erfolgreich an Frameo übertragen.")
                    return
                except FrameoSendError as exc:
                    last_error = exc
                    if attempt < self._max_attempts:
                        delay = self._retry_delay * attempt
                        logger.warning(
                            "Frameo-Übertragung fehlgeschlagen (Versuch %d/%d): %s – erneuter Versuch in %.0fs.",
                            attempt,
                            self._max_attempts,
                            exc,
                            delay,
                        )
                        await asyncio.sleep(delay)

            assert last_error is not None
            raise last_error

    async def _run_send_once(self, cmd: list[str]) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise FrameoSendError(
                f"unframeo Binary nicht gefunden: {self._config.unframeo_bin!r}"
            ) from exc

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self._timeout
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise FrameoSendError(
                f"Timeout beim Senden an Frameo nach {self._timeout:.0f}s."
            ) from exc

        if proc.returncode != 0:
            err_msg = (
                stderr.decode("utf-8", errors="replace").strip()
                or stdout.decode("utf-8", errors="replace").strip()
                or f"Exit-Code {proc.returncode}"
            )
            raise FrameoSendError(f"unframeo Fehler: {err_msg}")
