"""Non-fragmented, local-media MP4 structure check; not decoder validation."""
from pathlib import Path

MAX_MP4_BYTES = 16 * 1024 * 1024
_MAX_BOXES = 256
_MAX_ROWS = 8192
_ALLOWED_BRANDS = {b"isom", b"iso2", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1"}
_VIDEO_CODECS = {b"avc1", b"avc3", b"hev1", b"hvc1", b"vp09", b"av01", b"mp4v"}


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


def _only(boxes, kind):
    matches = [(a,b) for k,a,b in boxes if k == kind]
    if len(matches) != 1:
        raise ValueError("MP4_REQUIRED_BOX")
    return matches[0]


def _prefix(f, box, length):
    a,b = box
    if b - a < length:
        raise ValueError("MP4_REQUIRED_PAYLOAD")
    f.seek(a)
    return f.read(length)


def _header(f, box, minimum, *, with_timescale=False):
    version = _prefix(f,box,1)[0]
    if version not in (0,1):
        raise ValueError("MP4_HEADER_VERSION")
    data = _prefix(f,box,minimum + 12 * version)
    scale = 12 + 8 * version
    if with_timescale and (not int.from_bytes(data[scale:scale+4],"big")
                          or not int.from_bytes(data[scale+4:scale+8+4*version],"big")):
        raise ValueError("MP4_ZERO_DURATION")


def _table(f, box, widths):
    a,b = box
    head = _prefix(f,box,8)
    count = int.from_bytes(head[4:],"big")
    width = sum(widths)
    if head[:4] != b"\0"*4 or not 1 <= count <= _MAX_ROWS or a+8+count*width != b:
        raise ValueError("MP4_SAMPLE_TABLE")
    raw = f.read(count * width)
    starts = [sum(widths[:i]) for i in range(len(widths))]
    return [
        tuple(int.from_bytes(raw[p+j:p+j+n],"big") for j,n in zip(starts,widths))
        for p in range(0,len(raw),width)
    ]


def _sample_sizes(f, box):
    a,b = box
    head = _prefix(f,box,12)
    uniform = int.from_bytes(head[4:8],"big")
    count = int.from_bytes(head[8:],"big")
    if (head[:4] != b"\0"*4 or not 1 <= count <= _MAX_ROWS
            or a + 12 + (0 if uniform else 4*count) != b):
        raise ValueError("MP4_SAMPLE_COUNT")
    if uniform:
        return [uniform] * count
    raw = f.read(4*count)
    sizes = [int.from_bytes(raw[i:i+4],"big") for i in range(0,len(raw),4)]
    if not all(sizes):
        raise ValueError("MP4_SAMPLE_SIZE")
    return sizes


def _descriptions(f, box, local_refs):
    a,b = box
    head = _prefix(f,box,8)
    entries = list(_boxes(f,a+8,b))
    if head[:4] != b"\0"*4 or not entries or len(entries) != int.from_bytes(head[4:],"big"):
        raise ValueError("MP4_SAMPLE_DESCRIPTION")
    for kind,x,y in entries:
        data = _prefix(f,(x,y),78)  # ISO VisualSampleEntry base payload.
        ref = int.from_bytes(data[6:8],"big")
        if (kind not in _VIDEO_CODECS or not 1 <= ref <= local_refs
                or not int.from_bytes(data[24:26],"big") or not int.from_bytes(data[26:28],"big")):
            raise ValueError("MP4_SAMPLE_DESCRIPTION")
    return len(entries)


def _local_refs(f, boxes):
    a,b = _only(boxes,b"dref")
    head = _prefix(f,(a,b),8)
    entries = list(_boxes(f,a+8,b))
    if head[:4] != b"\0"*4 or not entries or len(entries) != int.from_bytes(head[4:],"big"):
        raise ValueError("MP4_DATA_REFERENCE")
    for kind,p,q in entries:
        if kind != b"url " or q-p != 4 or _prefix(f,(p,q),4) != b"\0\0\0\1":
            raise ValueError("MP4_DATA_REFERENCE")
    return len(entries)


def _validate_samples(f, track, mdia, media):
    _header(f,_only(track,b"tkhd"),84)
    _header(f,_only(mdia,b"mdhd"),24,with_timescale=True)
    layout = list(_boxes(f,*_only(mdia,b"minf")))
    _prefix(f,_only(layout,b"vmhd"),12)
    refs = _local_refs(f,list(_boxes(f,*_only(layout,b"dinf"))))
    tables = list(_boxes(f,*_only(layout,b"stbl")))
    descriptions = _descriptions(f,_only(tables,b"stsd"),refs)
    sizes = _sample_sizes(f,_only(tables,b"stsz"))
    times = _table(f,_only(tables,b"stts"),(4,4))
    if any(n <= 0 or delta <= 0 for n,delta in times) or sum(n for n,_ in times) != len(sizes):
        raise ValueError("MP4_SAMPLE_TIMES")
    offsets = [(k,a,b) for k,a,b in tables if k in {b"stco",b"co64"}]
    if len(offsets) != 1:
        raise ValueError("MP4_SAMPLE_OFFSETS")
    kind,a,b = offsets[0]
    chunks = _table(f,(a,b),(4 if kind == b"stco" else 8,))
    layout = _table(f,_only(tables,b"stsc"),(4,4,4))
    if layout[0][0] != 1 or any(
        not 1 <= first <= len(chunks) or per <= 0 or not 1 <= desc <= descriptions
        or (i and first <= layout[i-1][0])
        for i,(first,per,desc) in enumerate(layout)
    ):
        raise ValueError("MP4_SAMPLE_TO_CHUNK")
    row = used = 0
    extents = []
    for i,(offset,) in enumerate(chunks,1):
        if row+1 < len(layout) and i == layout[row+1][0]:
            row += 1
        count = layout[row][1]
        if used+count > len(sizes):
            raise ValueError("MP4_SAMPLE_COUNT")
        end = offset + sum(sizes[used:used+count])
        if not any(start <= offset < end <= stop for start,stop in media):
            raise ValueError("MP4_SAMPLE_OUTSIDE_MEDIA")
        extents.append((offset,end))
        used += count
    extents.sort()
    if used != len(sizes) or any(extents[i-1][1] > a for i,(a,_) in enumerate(extents) if i):
        raise ValueError("MP4_SAMPLE_COUNT")


def verify_mp4_structure(path: Path) -> int:
    """Check required independent sample tables; still verify playback separately."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("MP4_PATH_INVALID")
    size = path.stat().st_size
    if not 64 <= size <= MAX_MP4_BYTES:
        raise ValueError("MP4_SIZE_INVALID")
    with path.open("rb") as f:
        boxes = list(_boxes(f,0,size))
        first,a,b = boxes[0]
        if first != b"ftyp" or b - a < 8 or _prefix(f,(a,b),4) not in _ALLOWED_BRANDS:
            raise ValueError("MP4_FTYP_INVALID")
        if any(k == b"moof" for k,_,_ in boxes):
            raise ValueError("MP4_FRAGMENTED_UNSUPPORTED")
        media = [(a,b) for k,a,b in boxes if k == b"mdat" and b > a]
        if not media:
            raise ValueError("MP4_PAYLOAD_INVALID")
        movie = list(_boxes(f,*_only(boxes,b"moov")))
        _header(f,_only(movie,b"mvhd"),100,with_timescale=True)
        videos = 0
        for kind,a,b in movie:
            if kind != b"trak":
                continue
            track = list(_boxes(f,a,b))
            mdia = list(_boxes(f,*_only(track,b"mdia")))
            if _prefix(f,_only(mdia,b"hdlr"),12)[8:12] != b"vide":
                continue
            _validate_samples(f,track,mdia,media)
            videos += 1
        if videos != 1:
            raise ValueError("MP4_VIDEO_TRACK_COUNT")
    return size
