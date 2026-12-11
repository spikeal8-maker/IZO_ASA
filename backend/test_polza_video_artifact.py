import subprocess

import imageio_ffmpeg
import pytest

from app.services.polza_video_artifact import verify_mp4_structure


def box(kind,body):
    return (len(body)+8).to_bytes(4,"big")+kind+body


def test_actual_ffmpeg_one_second_color_clip_and_truncation(tmp_path):
    p=tmp_path/"real_fixture.mp4"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),"-nostdin","-hide_banner","-loglevel","error",
                    "-f","lavfi","-i","color=c=blue:s=64x64:d=1:r=8",
                    "-an","-c:v","libx264","-pix_fmt","yuv420p","-movflags","+faststart",str(p)],
                   check=True,timeout=12)
    assert verify_mp4_structure(p)==p.stat().st_size
    data=p.read_bytes()
    p.write_bytes(data[:-18])
    with pytest.raises(ValueError,match="MP4_BOX_INVALID"):
        verify_mp4_structure(p)


@pytest.mark.parametrize("data",[
    b"<html>not an mp4 ftyp</html>"+b"-"*80,
    box(b"ftyp",b"isom"+b"\0"*8)+box(b"mdat",b"x"*70),
    box(b"ftyp",b"isom"+b"\0"*8)+box(b"mdat",b"x"*70)+box(b"moov",box(b"trak",box(b"mdia",box(b"hdlr",b"\0"*8+b"soun")))),
    box(b"ftyp",b"isom"+b"\0"*8)+box(b"mdat",b"x"*70)+box(b"moov",box(b"trak",box(b"mdia",box(b"hdlr",b"\0"*8+b"vide")))+b"x"),
])
def test_false_magic_missing_metadata_or_audio_only_rejected(tmp_path,data):
    p=tmp_path/"invalid.mp4"
    p.write_bytes(data)
    with pytest.raises(ValueError,match="MP4_"):
        verify_mp4_structure(p)
