"""Read one active, owned gallery image without HTTP or supplier access."""
from __future__ import annotations

import os
import re
import sqlite3
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field

MAX_BYTES = 2 * 1024 * 1024
_MEDIA_URL = re.compile(r"/api/media/([A-Za-z0-9][A-Za-z0-9._-]{0,122}\.(?:png|jpg|jpeg))(?:\?[^#]*)?\Z")
_NOT_FOUND = "POLZA_IMAGE_SOURCE_NOT_FOUND"
_UNAVAILABLE = "POLZA_IMAGE_SOURCE_UNAVAILABLE"


@dataclass(frozen=True)
class OwnedImageSource:
    image_id: str
    user_id: str
    data: bytes = field(repr=False)


def supported_platform() -> bool:
    return os.name == "posix" and os.open in os.supports_dir_fd and all(
        hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
    )


def load_owned_image_source(
    conn: sqlite3.Connection, *, trusted_root: str | os.PathLike[str], image_id: str, user_id: str
) -> OwnedImageSource:
    """Select by trusted session owner and exact id before any file operation."""
    if any(type(value) is not str or not 1 <= len(value) <= 180
           for value in (image_id, user_id)):
        raise ValueError(_NOT_FOUND)
    try:
        row = conn.execute(
            "SELECT url FROM images WHERE id=? AND user_id=? AND deleted_at IS NULL",
            (image_id, user_id),
        ).fetchone()
    except sqlite3.Error:
        raise ValueError(_UNAVAILABLE) from None
    url = row[0] if row else None
    match = _MEDIA_URL.fullmatch(url) if type(url) is str and len(url) <= 2048 else None
    if not match:
        raise ValueError(_NOT_FOUND)
    if not supported_platform() or not os.path.isabs(trusted_root):
        raise ValueError(_UNAVAILABLE)
    try:
        with ExitStack() as stack:
            root_fd = os.open(trusted_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, root_fd)
            fd = os.open(match[1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=root_fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= MAX_BYTES:
                raise ValueError(_UNAVAILABLE)
            with os.fdopen(fd, "rb", closefd=False) as source:
                data = source.read(MAX_BYTES + 1)
            if len(data) != info.st_size:
                raise ValueError(_UNAVAILABLE)
    except OSError:
        raise ValueError(_UNAVAILABLE) from None
    return OwnedImageSource(image_id, user_id, data)
