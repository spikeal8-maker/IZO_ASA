"""Deterministic bounded WAV normalization for browser voice recordings."""
from __future__ import annotations
import subprocess
import tempfile
import wave
from io import BytesIO
from pathlib import Path
from typing import Final
ALLOWED_FORMATS: Final = frozenset({"webm", "ogg", "m4a", "mp4", "wav"})
MAX_INPUT_BYTES: Final = 8 * 1024 * 1024
MAX_OUTPUT_BYTES: Final = 8 * 1024 * 1024
MAX_DURATION_SECONDS: Final = 120
TARGET_SAMPLE_RATE: Final = 16_000
CONVERSION_TIMEOUT_SECONDS: Final = 20
class PublicVoiceAudioError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
def normalize_browser_audio(audio: bytes, format_hint: str) -> bytes:
    if format_hint not in ALLOWED_FORMATS:
        raise PublicVoiceAudioError("FORMAT_UNSUPPORTED")
    if len(audio) > MAX_INPUT_BYTES:
        raise PublicVoiceAudioError("INPUT_TOO_LARGE")
    if format_hint == "wav":
        return _normalize_wav(audio)
    return _convert_via_ffmpeg(audio, format_hint)

def _normalize_wav(wav_data: bytes) -> bytes:
    try:
        with wave.open(BytesIO(wav_data), "rb") as wav:
            ch, w, rate, frames = wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()
            if w != 2 or ch not in (1, 2) or rate not in (8_000, 16_000, 22_050, 24_000, 32_000, 44_100, 48_000):
                raise PublicVoiceAudioError("INVALID_AUDIO")
            if frames <= 0:
                raise PublicVoiceAudioError("INVALID_AUDIO")
            if frames / rate > MAX_DURATION_SECONDS:
                raise PublicVoiceAudioError("DURATION_EXCEEDED")
            samples = wav.readframes(frames)
            if len(samples) != frames * ch * w:
                raise PublicVoiceAudioError("INVALID_AUDIO")
    except (wave.Error, EOFError, ValueError) as exc:
        raise PublicVoiceAudioError("INVALID_AUDIO") from exc

    if ch == 2:
        samples = _downmix_stereo(samples)
        ch = 1
    if rate != TARGET_SAMPLE_RATE:
        samples = _resample(samples, rate, TARGET_SAMPLE_RATE, ch)
        rate = TARGET_SAMPLE_RATE

    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((ch, 2, rate, len(samples) // (ch * 2), "NONE", "not compressed"))
        wav.writeframes(samples)
    return out.getvalue()

def _convert_via_ffmpeg(audio: bytes, fmt: str) -> bytes:
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise PublicVoiceAudioError("CONVERSION_FAILED") from exc

    inp = out = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=f".{fmt}", delete=False) as f:
            f.write(audio)
            inp = f.name
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            out = f.name

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        demuxer = {"webm": "matroska", "ogg": "ogg", "m4a": "mov", "mp4": "mov"}[fmt]
        cmd = [exe, "-nostdin", "-loglevel", "error", "-y", "-f", demuxer,
               "-protocol_whitelist", "file"]
        if demuxer == "mov":
            cmd += ["-enable_drefs", "0"]
        cmd += ["-i", inp, "-vn", "-ac", "1", "-ar", str(TARGET_SAMPLE_RATE),
                "-c:a", "pcm_s16le", "-t", str(MAX_DURATION_SECONDS + 1), out]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=CONVERSION_TIMEOUT_SECONDS, check=False)
        if proc.returncode != 0:
            raise PublicVoiceAudioError("CONVERSION_FAILED")
        size = Path(out).stat().st_size
        if not 0 < size <= MAX_OUTPUT_BYTES:
            raise PublicVoiceAudioError("INVALID_AUDIO" if size == 0 else "OUTPUT_TOO_LARGE")
        return _normalize_wav(Path(out).read_bytes())
    except subprocess.TimeoutExpired as exc:
        raise PublicVoiceAudioError("TIMEOUT") from exc
    finally:
        for p in (inp, out):
            if p:
                Path(p).unlink(missing_ok=True)

def _downmix_stereo(stereo: bytes) -> bytes:
    n = len(stereo) // 4
    mono = bytearray(n * 2)
    for i in range(n):
        off = i * 4
        l = int.from_bytes(stereo[off:off + 2], "little", signed=True)
        r = int.from_bytes(stereo[off + 2:off + 4], "little", signed=True)
        avg = max(-32768, min(32767, (l + r) // 2))
        mono[i * 2:i * 2 + 2] = avg.to_bytes(2, "little", signed=True)
    return bytes(mono)

def _resample(samples: bytes, src_rate: int, tgt_rate: int, ch: int) -> bytes:
    if src_rate == tgt_rate:
        return samples
    frame = ch * 2
    src_frames = len(samples) // frame
    tgt_frames = int((src_frames / src_rate) * tgt_rate)
    if not tgt_frames:
        return b""
    result = bytearray(tgt_frames * frame)
    ratio = src_rate / tgt_rate
    for i in range(tgt_frames):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        if idx + 1 < src_frames:
            off, toff = idx * frame, i * frame
            for c in range(ch):
                soff = off + c * 2
                s0 = int.from_bytes(samples[soff:soff + 2], "little", signed=True)
                s1 = int.from_bytes(samples[soff + frame:soff + frame + 2], "little", signed=True)
                val = max(-32768, min(32767, int(s0 + frac * (s1 - s0))))
                result[toff + c * 2:toff + c * 2 + 2] = val.to_bytes(2, "little", signed=True)
        elif idx < src_frames:
            result[i * frame:(i + 1) * frame] = samples[idx * frame:(idx + 1) * frame]
    return bytes(result)
