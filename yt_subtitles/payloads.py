"""Compact, verified storage for canonical subtitle payload bytes."""

from __future__ import annotations

import hashlib
import zlib


PAYLOAD_COMPRESSION = "zlib"
PAYLOAD_COMPRESSION_LEVEL = 6


def compress_payload(raw_bytes: bytes) -> bytes:
    if not raw_bytes:
        raise ValueError("Subtitle payload is empty")
    return zlib.compress(raw_bytes, PAYLOAD_COMPRESSION_LEVEL)


def decompress_payload(
    payload_blob: bytes,
    *,
    compression: str,
    byte_length: int,
    content_sha256: str | None = None,
) -> bytes:
    if compression != PAYLOAD_COMPRESSION:
        raise ValueError(f"Unsupported subtitle payload compression: {compression}")
    raw_bytes = zlib.decompress(payload_blob)
    if len(raw_bytes) != int(byte_length):
        raise ValueError(
            "Subtitle payload length mismatch: "
            f"expected {byte_length}, decoded {len(raw_bytes)}"
        )
    if content_sha256 is not None:
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha256 != content_sha256:
            raise ValueError(
                "Subtitle payload checksum mismatch: "
                f"expected {content_sha256}, decoded {actual_sha256}"
            )
    return raw_bytes
