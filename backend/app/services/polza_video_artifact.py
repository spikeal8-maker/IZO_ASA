"""Small, unrouted MP4 structure check for a received video artifact."""
from pathlib import Path

MAX_MP4_BYTES = 16 * 1024 * 1024
_MAX_BOXES = 256
_ALLOWED_BRANDS = {b"isom", b"iso2", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1"}


def _boxes(handle, start, end):
    pos = start
    for _ in range(_MAX_BOXES):
        if pos == end:
            return
        if pos + 8 > end:
            break
        handle.seek(pos)
        raw = handle.read(8)
        size = int.from_bytes(raw[:4], "big")
        header, kind = 8, raw[4:]
        if size == 1:
            raw = handle.read(8)
            header = 16
            size = int.from_bytes(raw, "big")
        if not header <= size <= end - pos:
            break
        yield kind, pos + header, pos + size
        pos += size
    raise ValueError("MP4_BOX_INVALID")


def _has_video_track(infile, moov_start, moov_end):
    has_video = False
    for kind, a, b in _boxes(infile, moov_start, moov_end):
        if kind != b"trak":
            continue
        for kind, c, d in _boxes(infile, a, b):
            if kind != b"mdia":
                continue
            for kind, p, q in _boxes(infile, c, d):
                if kind == b"hdlr" and q - p >= 12:
                    infile.seek(p + 8)
                    if infile.read(4) == b"vide":
                        has_video = True
    return has_video


def verify_mp4_structure(path: Path) -> int:
    """Check structure only; exact claim of playback still needs decoder/browser."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("MP4_PATH_INVALID")
    size = path.stat().st_size
    if not 64 <= size <= MAX_MP4_BYTES:
        raise ValueError("MP4_SIZE_INVALID")
    with path.open("rb") as f:
        boxes = list(_boxes(f, 0, size))
        first, a, b = boxes[0]
        if first != b"ftyp" or b - a < 8:
            raise ValueError("MP4_FTYP_INVALID")
        f.seek(a)
        if f.read(4) not in _ALLOWED_BRANDS:
            raise ValueError("MP4_BRAND_INVALID")
        tracks = [(x,y) for k,x,y in boxes if k == b"moov"]
        if len(tracks) != 1 or not any(k == b"mdat" and y > x for k,x,y in boxes):
            raise ValueError("MP4_PAYLOAD_INVALID")
        if not _has_video_track(f,*tracks[0]):
            raise ValueError("MP4_NO_VIDEO_TRACK")
    return size
