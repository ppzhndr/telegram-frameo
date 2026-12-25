from __future__ import annotations

import struct
from pathlib import Path


def get_image_dimensions(path: Path) -> tuple[int, int] | None:
    """
    Liest (width, height) direkt aus dem Datei-Header (PNG, JPEG, WebP)
    ohne externe Abhängigkeiten. Gibt None zurück, wenn das Format nicht erkannt wird.
    """
    try:
        with path.open("rb") as f:
            header = f.read(32)
            if len(header) < 12:
                return None

            # PNG: Signatur + IHDR Chunk
            if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24:
                width, height = struct.unpack(">II", header[16:24])
                return int(width), int(height)

            # WebP: RIFF....WEBP
            if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
                chunk_type = header[12:16]
                if chunk_type == b"VP8X" and len(header) >= 30:
                    w = 1 + int.from_bytes(header[24:27], "little")
                    h = 1 + int.from_bytes(header[27:30], "little")
                    return w, h
                if chunk_type == b"VP8 " and len(header) >= 30:
                    w = struct.unpack("<H", header[26:28])[0] & 0x3FFF
                    h = struct.unpack("<H", header[28:30])[0] & 0x3FFF
                    return int(w), int(h)
                if chunk_type == b"VP8L" and len(header) >= 25:
                    bits = struct.unpack("<I", header[21:25])[0]
                    w = (bits & 0x3FFF) + 1
                    h = ((bits >> 14) & 0x3FFF) + 1
                    return int(w), int(h)
                return None

            # JPEG: Beginnt mit 0xFFD8, suche SOF-Marker
            if header[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    byte = f.read(1)
                    if not byte:
                        return None
                    if byte != b"\xff":
                        continue
                    marker = f.read(1)
                    while marker == b"\xff":
                        marker = f.read(1)
                    if not marker:
                        return None
                    code = marker[0]
                    # Standalone-Marker ohne Länge (RST0..RST7, SOI, EOI, TEM)
                    if code in {0x01, 0xD8, 0xD9} or (0xD0 <= code <= 0xD7):
                        continue
                    seg_len_bytes = f.read(2)
                    if len(seg_len_bytes) < 2:
                        return None
                    seg_len = struct.unpack(">H", seg_len_bytes)[0]
                    if seg_len < 2:
                        return None
                    # SOF0..SOF3, SOF5..SOF7, SOF9..SOF11, SOF13..SOF15
                    if code in {
                        0xC0,
                        0xC1,
                        0xC2,
                        0xC3,
                        0xC5,
                        0xC6,
                        0xC7,
                        0xC9,
                        0xCA,
                        0xCB,
                        0xCD,
                        0xCE,
                        0xCF,
                    }:
                        sof = f.read(5)
                        if len(sof) < 5:
                            return None
                        height, width = struct.unpack(">HH", sof[1:5])
                        return int(width), int(height)
                    f.seek(seg_len - 2, 1)
    except OSError:
        return None
    return None
