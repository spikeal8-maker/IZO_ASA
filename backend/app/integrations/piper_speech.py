"""Local, fixed Russian Piper voice. Never discovers or downloads assets."""
from __future__ import annotations

import hashlib
import json
import os
import re
import selectors
import stat
import subprocess
import tempfile
import time
import wave
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, Lock

MAX_PCM_BYTES = 12 * 1024 * 1024
TIMEOUT_SECONDS = 30
VOICE_FILES = ("piper", "voice-ru.onnx", "voice-ru.onnx.json")
_SLOTS = BoundedSemaphore(2)
_PROBE_LOCK = Lock()
_PROBE_OK_SECONDS = 60
_PROBE_ERROR_SECONDS = 5
_PROBE_TIMEOUT_SECONDS = 8
_PROBE_TEXT = "Проверка голоса.\n".encode("utf-8")
_runtime_probe: tuple[tuple, float, bool] | None = None


def _file(root: Path, name: str, max_bytes: int) -> tuple[Path, os.stat_result]:
    file = root / name
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= max_bytes:
        raise ValueError("invalid local TTS asset")
    return file, info


@lru_cache(maxsize=12)
def _digest(path: Path, identity: tuple[int, ...]) -> str:
    del identity
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def voice_assets(configured_root: str) -> tuple[Path, Path, Path, int]:
    """Readiness is availability of the administrator's preverified local bundle."""
    root = Path(configured_root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("missing local TTS bundle")
    manifest = json.loads(_file(root, "sha256.json", 4096)[0].read_bytes())
    if type(manifest) is not dict or set(manifest) != set(VOICE_FILES):
        raise ValueError("missing local TTS pins")
    paths = []
    identities = []
    for name, limit in zip(VOICE_FILES, (256 << 20, 256 << 20, 1 << 20), strict=True):
        path, info = _file(root, name, limit)
        identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        pin = manifest[name]
        if (type(pin) is not str or not re.fullmatch(r"[0-9a-f]{64}", pin)
                or _digest(path, identity) != pin):
            raise ValueError("local TTS asset pin mismatch")
        paths.append(path)
        identities.append(identity)
    binary, model, config = paths
    if not os.access(binary, os.X_OK):
        raise ValueError("local TTS executable unavailable")
    voice = json.loads(config.read_bytes())
    sample_rate = voice["audio"]["sample_rate"]
    if (voice.get("espeak", {}).get("voice") != "ru" or type(sample_rate) is not int
            or not 8000 <= sample_rate <= 48000):
        raise ValueError("invalid Russian TTS voice")
    assets = binary, model, config, sample_rate
    _verify_runtime(assets, tuple(identities))
    return assets


def _verify_runtime(assets: tuple[Path, Path, Path, int], identities: tuple) -> None:
    """Coalesce real offline synthesis probes; recover after a missing runtime is mounted."""
    global _runtime_probe
    binary, model, config, sample_rate = assets
    fingerprint = (assets, identities)
    with _PROBE_LOCK:
        cached = _runtime_probe
        if cached is None or cached[0] != fingerprint or time.monotonic() >= cached[1]:
            ready = False
            if _SLOTS.acquire(blocking=False):
                try:
                    audio = _collect(
                        [str(binary), "-m", str(model), "-c", str(config), "--output-raw"],
                        _PROBE_TEXT, timeout=_PROBE_TIMEOUT_SECONDS,
                    )
                    ready = len(audio) >= sample_rate // 5 and len(audio) % 2 == 0 and any(audio)
                except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
                    pass
                finally:
                    _SLOTS.release()
            ttl = _PROBE_OK_SECONDS if ready else _PROBE_ERROR_SECONDS
            cached = _runtime_probe = (fingerprint, time.monotonic() + ttl, ready)
        if not cached[2]:
            raise ValueError("local TTS runtime unavailable")


def _collect(command: list[str], text: bytes, *, timeout: float = TIMEOUT_SECONDS) -> bytes:
    """Read at most a fixed PCM budget from a trusted, local executable."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as stdin:
        stdin.write(text)
        stdin.seek(0)
        with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              shell=False, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}) as process:
            try:
                output = bytearray()
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not ready.select(remaining):
                            raise TimeoutError("local TTS timed out")
                        chunk = os.read(process.stdout.fileno(), min(65536, MAX_PCM_BYTES + 1 - len(output)))
                        if not chunk:
                            break
                        output.extend(chunk)
                        if len(output) > MAX_PCM_BYTES:
                            raise ValueError("local TTS output too large")
                if process.wait(timeout=max(0.001, deadline - time.monotonic())) != 0:
                    raise ValueError("local TTS failed")
                return bytes(output)
            finally:
                if process.poll() is None:
                    process.kill()


def synthesize(assets: tuple[Path, Path, Path, int], text: str, rate: int, output_path: str) -> None:
    binary, model, config, sample_rate = assets
    # Piper supports inline phoneme escapes; this feature accepts plain text only.
    clean = " ".join(text.split()).replace("[[", " [ [ ").replace("]]", " ] ] ")
    data = (clean + "\n").encode("utf-8", "strict")
    if not clean or len(data) > 20000:
        raise ValueError("local TTS input invalid")
    scale = f"{1 - rate * 0.08:.2f}"
    # Cancellation of the HTTP await must not leave an uncounted running engine.
    if not _SLOTS.acquire(blocking=False):
        raise ValueError("local TTS busy")
    try:
        audio = _collect([str(binary), "-m", str(model), "-c", str(config), "--length-scale", scale, "--output-raw"], data)
    finally:
        _SLOTS.release()
    if len(audio) < sample_rate // 5 or len(audio) % 2 or not any(audio):
        raise ValueError("local TTS returned invalid or silent PCM")
    with wave.open(output_path, "wb") as wav:
        wav.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        wav.writeframes(audio)
