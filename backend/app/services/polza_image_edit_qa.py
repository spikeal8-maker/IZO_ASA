"""Private proof of one Seedream photo reference; no provider submission or price."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
import json

from PIL import Image, ImageOps

from ..integrations.polza_media import IMAGE_MODEL, validate_image_prompt

_MAX_INPUT_BYTES = 2 * 1024 * 1024
_MAX_DIMENSION = 2048
_MAX_PIXELS = 4_000_000
_MAX_JPEG = 768 * 1024
_MAX_WIRE = 1024 * 1024 + 8192
_QA_PLANS = frozenset({"mini", "plus", "pro", "business"})


@dataclass(frozen=True, slots=True)
class ClosedEditGrant:
    owner_id: str
    plan: str


@dataclass(frozen=True, slots=True)
class SyntheticOwnedUpload:
    """Constructed only from test-owned bytes, never deserialized from a request."""
    owner_id: str
    data: bytes


@dataclass(frozen=True, slots=True)
class ClosedEditProof:
    wire: bytes
    wire_sha256: str
    reference_sha256: str
    can_submit: bool = False
    supplier_quote_rub: None = None


def _sanitized_jpeg(data: bytes) -> bytes:
    if type(data) is not bytes or not 0 < len(data) <= _MAX_INPUT_BYTES:
        raise ValueError("EDIT_REFERENCE_INPUT_BOUNDS")
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as image:
            w, h = image.size
            if not (1 <= w <= _MAX_DIMENSION and 1 <= h <= _MAX_DIMENSION and w * h <= _MAX_PIXELS):
                raise ValueError("EDIT_REFERENCE_PIXEL_BOUNDS")
            if getattr(image, "n_frames", 1) != 1 or bool(getattr(image, "is_animated", False)):
                raise ValueError("EDIT_REFERENCE_ANIMATION")
            image.verify()
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as source:
            source.load()
            with ImageOps.exif_transpose(source).convert("RGBA") as oriented:
                oriented.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                with Image.new("RGB", oriented.size, "white") as clean:
                    clean.paste(oriented, mask=oriented.getchannel("A"))
                    output = io.BytesIO()
                    clean.save(output, format="JPEG", quality=88)
        jpeg = output.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("EDIT_REFERENCE_DECODE_INVALID") from exc
    if not 0 < len(jpeg) <= _MAX_JPEG:
        raise ValueError("EDIT_REFERENCE_OUTPUT_BOUNDS")
    return jpeg


def prepare_closed_reference(*, grant: ClosedEditGrant, session_user: str,
                             session_plan: str, upload: SyntheticOwnedUpload, prompt: str) -> ClosedEditProof:
    if (
        type(grant) is not ClosedEditGrant or type(upload) is not SyntheticOwnedUpload
        or type(session_user) is not str or not session_user or type(grant.owner_id) is not str
        or type(upload.owner_id) is not str or not (session_user == grant.owner_id == upload.owner_id)
        or type(session_plan) is not str or session_plan not in _QA_PLANS
        or type(grant.plan) is not str or grant.plan != session_plan
    ):
        raise PermissionError("EDIT_QA_OWNER_OR_PLAN")
    validate_image_prompt(prompt)
    image = _sanitized_jpeg(upload.data)
    payload = {"model": IMAGE_MODEL, "input": {
        "prompt": prompt.strip(), "aspect_ratio": "1:1", "image_resolution": "1K",
        "images": [{"type": "base64", "data": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}],
    }, "async": True}
    try:
        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeError:
        raise ValueError("EDIT_QA_PROMPT_ENCODING") from None
    if len(wire) > _MAX_WIRE:
        raise ValueError("EDIT_QA_WIRE_BOUNDS")
    return ClosedEditProof(wire, hashlib.sha256(wire).hexdigest(), hashlib.sha256(image).hexdigest())
