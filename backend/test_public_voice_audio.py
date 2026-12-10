"""Focused tests for deterministic WAV normalization."""
from __future__ import annotations

import hashlib
import math
import struct
import subprocess
import tempfile
import wave
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.public_voice_audio import (
    ALLOWED_FORMATS, MAX_DURATION_SECONDS, MAX_INPUT_BYTES, MAX_OUTPUT_BYTES,
    PublicVoiceAudioError, normalize_browser_audio,
)
def make_sine_wav(duration_s: float, rate: int = 16_000, freq: float = 440.0) -> bytes:
    frames = int(duration_s * rate)
    samples = bytearray()
    for i in range(frames):
        val = int(32767 * math.sin(2 * math.pi * freq * i / rate))
        samples.extend(struct.pack("<h", val))
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, rate, frames, "NONE", "not compressed"))
        wav.writeframes(bytes(samples))
    return out.getvalue()

def make_stereo_wav(duration_s: float, rate: int = 16_000) -> bytes:
    frames = int(duration_s * rate)
    samples = bytearray()
    for i in range(frames):
        left = int(16_000 * math.sin(2 * math.pi * 440 * i / rate))
        right = int(8_000 * math.sin(2 * math.pi * 880 * i / rate))
        samples.extend(struct.pack("<hh", left, right))
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((2, 2, rate, frames, "NONE", "not compressed"))
        wav.writeframes(bytes(samples))
    return out.getvalue()

def test_allowed_formats_exact_set():
    assert ALLOWED_FORMATS == frozenset({"webm", "ogg", "m4a", "mp4", "wav"})

def test_reject_unsupported_format():
    for fmt in ("mp3", "flac"):
        with pytest.raises(PublicVoiceAudioError) as exc:
            normalize_browser_audio(b"", fmt)
        assert exc.value.code == "FORMAT_UNSUPPORTED"

def test_reject_empty_input():
    with pytest.raises(PublicVoiceAudioError) as exc:
        normalize_browser_audio(b"", "wav")
    assert exc.value.code == "INVALID_AUDIO"

def test_reject_input_too_large():
    with pytest.raises(PublicVoiceAudioError) as exc:
        normalize_browser_audio(b"\x00" * (MAX_INPUT_BYTES + 1), "wav")
    assert exc.value.code == "INPUT_TOO_LARGE"

def test_wav_valid_mono_16k():
    result = normalize_browser_audio(make_sine_wav(1.0, 16_000), "wav")
    with wave.open(BytesIO(result), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16_000
        assert wav.getnframes() == 16_000

def test_wav_stereo_downmix():
    result = normalize_browser_audio(make_stereo_wav(0.5), "wav")
    with wave.open(BytesIO(result), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getframerate() == 16_000

def test_wav_resample_48k_to_16k():
    result = normalize_browser_audio(make_sine_wav(1.0, 48_000), "wav")
    with wave.open(BytesIO(result), "rb") as wav:
        assert wav.getframerate() == 16_000
        assert 0.95 < wav.getnframes() / wav.getframerate() < 1.05

def test_wav_reject_duration_and_invalid():
    with pytest.raises(PublicVoiceAudioError) as exc:
        normalize_browser_audio(make_sine_wav(121.0, 16_000), "wav")
    assert exc.value.code == "DURATION_EXCEEDED"

    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 1, 16_000, 100, "NONE", "not compressed"))
        wav.writeframes(b"\x00" * 100)
    with pytest.raises(PublicVoiceAudioError) as exc:
        normalize_browser_audio(out.getvalue(), "wav")
    assert exc.value.code == "INVALID_AUDIO"

def test_wav_reject_malformed_and_determinism():
    with pytest.raises(PublicVoiceAudioError) as exc:
        normalize_browser_audio(b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 100, "wav")
    assert exc.value.code == "INVALID_AUDIO"

    audio = make_sine_wav(2.0, 16_000)
    r1, r2 = normalize_browser_audio(audio, "wav"), normalize_browser_audio(audio, "wav")
    assert r1 == r2 and hashlib.sha256(r1).hexdigest() == hashlib.sha256(r2).hexdigest()
    assert len(r1) <= MAX_OUTPUT_BYTES

def test_ffmpeg_rejects_corrupt_and_canonical():
    with pytest.raises(PublicVoiceAudioError) as exc:
        normalize_browser_audio(b"\x00" * 1000, "webm")
    assert exc.value.code in ("CONVERSION_FAILED", "INVALID_AUDIO")

    result = normalize_browser_audio(make_sine_wav(1.0, 44_100), "wav")
    with wave.open(BytesIO(result), "rb") as wav:
        assert wav.getframerate() == 16_000 and wav.getnchannels() == 1 and wav.getsampwidth() == 2

def test_ffmpeg_command_and_121s_rejection():
    """Assert FFmpeg uses explicit demuxer/protocol, and 121s compressed is rejected."""
    import imageio_ffmpeg

    captured_cmd = []
    def mock_run(cmd, **kwargs):
        captured_cmd.append(cmd)
        Path(cmd[-1]).write_bytes(make_sine_wav(1.0, 16_000))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch("subprocess.run", side_effect=mock_run):
        normalize_browser_audio(b"\x00" * 100, "webm")

    cmd = captured_cmd[0]
    assert cmd[cmd.index("-f") + 1] == "matroska"
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
    assert int(cmd[cmd.index("-t") + 1]) == MAX_DURATION_SECONDS + 1

    # Create synthetic 121s compressed audio and verify rejection
    wav_121s = make_sine_wav(121.0, 16_000)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav_121s)
        wav_path = f.name

    webm_path = wav_path.replace(".wav", ".webm")
    try:
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run([exe, "-y", "-i", wav_path, "-c:a", "libopus", "-b:a", "32k", webm_path],
                       capture_output=True, check=True)
        with pytest.raises(PublicVoiceAudioError) as exc:
            normalize_browser_audio(Path(webm_path).read_bytes(), "webm")
        assert exc.value.code == "DURATION_EXCEEDED"
    finally:
        Path(wav_path).unlink(missing_ok=True)
        if Path(webm_path).exists():
            Path(webm_path).unlink(missing_ok=True)
