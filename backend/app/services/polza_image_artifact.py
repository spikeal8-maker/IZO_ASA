"""Validate Polza image bytes before handing them to the existing owner gallery."""
from __future__ import annotations

from dataclasses import dataclass
import io
from pathlib import Path
import re
from typing import Callable

from PIL import Image, UnidentifiedImageError

MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 4096 * 4096
_FORMATS = {"PNG", "JPEG", "WEBP"}
_JOB = re.compile(r"job_[A-Za-z0-9_]{1,92}\Z")


@dataclass(frozen=True)
class PolzaImageFiles:
    image_path: Path
    thumbnail_path: Path
    width: int
    height: int


def save_verified_image(data: bytes, job_id: str, *, save_original: Callable, create_thumbnail: Callable) -> PolzaImageFiles:
    """No supplier URLs or HTML are persisted as user-visible gallery media."""
    if type(data) is not bytes or not 1 <= len(data) <= MAX_BYTES or not _JOB.fullmatch(job_id):
        raise ValueError("POLZA_IMAGE_OUTPUT_INVALID")
    try:
        with Image.open(io.BytesIO(data)) as check:
            w, h = check.size
            if (check.format not in _FORMATS or w != h or not 1 <= w * h <= MAX_PIXELS or max(w, h) > 6144
                    or getattr(check, "n_frames", 1) != 1):
                raise ValueError("POLZA_IMAGE_OUTPUT_INVALID")
            check.verify()
        with Image.open(io.BytesIO(data)) as original:
            safe = original.convert("RGBA" if "A" in original.getbands() else "RGB")
            safe.info.clear()
            image_path = save_original(safe, f"{job_id}_polza")
        with Image.open(image_path) as stored:
            w, h = stored.size
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError("POLZA_IMAGE_OUTPUT_INVALID") from None
    return PolzaImageFiles(image_path, create_thumbnail(image_path), w, h)
