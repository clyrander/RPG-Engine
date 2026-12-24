"""Recognise image files by their first bytes, as names and headers can lie."""

from __future__ import annotations

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
# How much of a file image_extension() needs.
SIGNATURE_BYTES = 12


def image_extension(header: bytes) -> str | None:
    """The extension for this content, or None if it is not a supported image."""
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ".webp"
    return None


def image_matches(extension: str, header: bytes) -> bool:
    """Whether the content is what a lowercase file extension says."""
    return image_extension(header) == (".jpg" if extension == ".jpeg" else extension)
