"""Bounded Polza image contract and private relay transport."""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from .polza import POLZA_BASE_URL, PolzaTransportError, extract_polza_actual_cost_rub

IMAGE_MODEL = "bytedance/seedream-4"
NANO_BANANA_MODEL = "google/gemini-2.5-flash-image"
_IMAGE_MODELS = frozenset({IMAGE_MODEL, NANO_BANANA_MODEL})


def _checked_model(value: str) -> str:
    if type(value) is not str or value not in _IMAGE_MODELS:
        raise ValueError("POLZA_MEDIA_MODEL_INVALID")
    return value
SOCKET_PATH = "/run/izo-polza-image/polza-image.sock"
SOCKET_ENV = "IZO_POLZA_IMAGE_UNIX_SOCKET"
RELAY_ORIGIN = "http://polza-image-relay.invalid/api/v1"
_KEY = re.compile(r"pza_[A-Za-z0-9_-]{8,508}\Z")
MAX_RESPONSE_BYTES = 128 * 1024
MAX_PROMPT_CHARS = 1200
_MAX_SECONDS = 12.0
_MEDIA_ID = re.compile(r"(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})\Z")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_STATES = {"pending", "processing", "completed", "failed"}


@dataclass(frozen=True)
class PolzaImageStatus:
    id: str
    status: str
    result_url: str | None
    cost_rub: Decimal | None


def _checked_id(value: object) -> str:
    if not isinstance(value, str) or not _MEDIA_ID.fullmatch(value):
        raise ValueError("POLZA_MEDIA_ID_INVALID")
    return value


def _result_url(value: object) -> str:
    if not isinstance(value, str) or not value.isascii() or not 1 <= len(value) <= 2048:
        raise ValueError("POLZA_MEDIA_RESULT_URL_INVALID")
    if _CONTROL.search(value) or any(c.isspace() for c in value) or "\\" in value:
        raise ValueError("POLZA_MEDIA_RESULT_URL_INVALID")
    url = urlsplit(value)
    if (url.scheme != "https" or url.netloc != "s3.polza.ai" or url.fragment
            or not url.path.startswith("/f/") or url.path == "/f/"):
        raise ValueError("POLZA_MEDIA_RESULT_URL_INVALID")
    return value


def parse_image_status(payload: object, *, expected_id: str | None = None, expected_model: str = IMAGE_MODEL) -> PolzaImageStatus:
    """Parse documented fields without pretending a missing RUB receipt is free."""
    if not isinstance(payload, dict) or payload.get("object") != "media.generation":
        raise ValueError("POLZA_MEDIA_PAYLOAD_INVALID")
    media_id = _checked_id(payload.get("id"))
    if expected_id is not None and media_id != _checked_id(expected_id):
        raise ValueError("POLZA_MEDIA_ID_MISMATCH")
    status = payload.get("status")
    if not isinstance(status, str) or status not in _STATES or payload.get("model") != _checked_model(expected_model):
        raise ValueError("POLZA_MEDIA_STATUS_OR_MODEL_INVALID")
    cost = extract_polza_actual_cost_rub(payload)
    if status != "completed":
        return PolzaImageStatus(media_id, status, None, cost)
    data = payload.get("data")
    if isinstance(data, list) and len(data) == 1:
        data = data[0]  # Verified Seedream production response uses a single output array.
    return PolzaImageStatus(media_id, status, _result_url(data.get("url") if isinstance(data, dict) else None), cost)


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _reject_constant(_):
    raise ValueError("nonfinite JSON value")


_RELAY_ERROR_CODES = frozenset({
    "RELAY_HOST_INVALID", "RELAY_PATH_FORBIDDEN", "RELAY_FRAMING_INVALID", "RELAY_UNAUTHORIZED",
    "RELAY_BODY_INVALID", "RELAY_UPSTREAM_TIMEOUT", "RELAY_UPSTREAM_UNKNOWN", "RELAY_INVALID_UPSTREAM",
    "RELAY_PROVIDER_BAD_REQUEST", "RELAY_PROVIDER_UNAUTHORIZED", "RELAY_PROVIDER_PAYMENT_REQUIRED",
    "RELAY_PROVIDER_FORBIDDEN", "RELAY_PROVIDER_NOT_FOUND", "RELAY_PROVIDER_RATE_LIMITED",
})
_SUBMIT_STAGES = _RELAY_ERROR_CODES | {"http_rejected", "response_unreadable", "ack_shape_invalid"}


class _MediaWireError(PolzaTransportError):
    def __init__(self, code: str, *, stage: str, status_code: int | None = None):
        super().__init__(code, status_code=status_code)
        self.stage = stage


async def _failure_stage(response: httpx.Response, *, private: bool) -> str:
    if not private or response.headers.get("content-encoding", "identity").lower() != "identity":
        return "http_rejected"
    data = bytearray()
    try:
        async for part in response.aiter_bytes(chunk_size=512):
            if len(data) + len(part) >= 512:
                return "http_rejected"
            data.extend(part)
        root = json.loads(data)
        code = root.get("error", {}).get("code") if isinstance(root, dict) else None
        return code if isinstance(code, str) and code in _RELAY_ERROR_CODES else "http_rejected"
    except (httpx.HTTPError, ValueError, AttributeError, RecursionError):
        return "http_rejected"


def submit_evidence(error: Exception) -> dict[str, str | int]:
    """Only numeric HTTP status and fixed stages; no raw vendor body or secrets."""
    result: dict[str, str | int] = {}
    code = getattr(error, "status_code", None)
    if type(code) is int and 100 <= code <= 599:
        result["httpStatus"] = code
    stage = getattr(error, "stage", None)
    if isinstance(stage, str) and stage in _SUBMIT_STAGES:
        result["stage"] = stage
    return result


class PolzaImageMockTransport:
    """Executable contract proof, not a live vendor client or a job worker."""

    def __init__(self, transport: httpx.MockTransport, *, model: str = IMAGE_MODEL):
        self._model = _checked_model(model)
        if type(transport) is not httpx.MockTransport:
            raise TypeError("POLZA_MEDIA_MOCK_TRANSPORT_REQUIRED")
        self._transport = transport
        self._origin = POLZA_BASE_URL
        self._headers = {}

    async def _request(self, method: str, suffix: str, body: dict | None = None) -> dict:
        unknown = method == "POST"
        err = "POLZA_MEDIA_SUBMIT_OUTCOME_UNKNOWN" if unknown else "POLZA_MEDIA_STATUS_UNAVAILABLE"
        try:
            async with asyncio.timeout(_MAX_SECONDS):
                async with httpx.AsyncClient(
                    transport=self._transport, trust_env=False, follow_redirects=False,
                    headers={"Accept": "application/json", "Accept-Encoding": "identity", **self._headers},
                ) as client:
                    async with client.stream(method, self._origin + "/media" + suffix, json=body) as response:
                        if response.status_code not in ({200, 201} if unknown else {200}):
                            stage = await _failure_stage(response, private=self._origin != POLZA_BASE_URL)
                            raise _MediaWireError(err, status_code=response.status_code, stage=stage)
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise PolzaTransportError(err)
                        data = bytearray()
                        async for part in response.aiter_bytes():
                            if len(data) + len(part) > MAX_RESPONSE_BYTES:
                                raise PolzaTransportError(err)
                            data.extend(part)
                        payload = json.loads(data, parse_float=Decimal, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
        except (httpx.HTTPError, TimeoutError, ValueError, RecursionError) as exc:
            raise _MediaWireError(err, stage="response_unreadable") from exc
        if not isinstance(payload, dict):
            raise _MediaWireError(err, stage="ack_shape_invalid")
        return payload

    async def submit(self, prompt: str) -> PolzaImageStatus:
        validate_image_prompt(prompt)
        inputs = {"prompt": prompt.strip(), "aspect_ratio": "1:1"}
        if self._model == IMAGE_MODEL:
            inputs["image_resolution"] = "1K"
        payload = await self._request("POST", "", {"model": self._model, "input": inputs, "async": True})
        try:
            return parse_image_status(payload, expected_model=self._model)
        except (PolzaTransportError, ValueError) as exc:
            raise _MediaWireError("POLZA_MEDIA_SUBMIT_OUTCOME_UNKNOWN", stage="ack_shape_invalid") from exc

    async def status(self, media_id: str) -> PolzaImageStatus:
        payload = await self._request("GET", "/" + _checked_id(media_id))
        return parse_image_status(payload, expected_id=media_id, expected_model=self._model)


def validate_image_prompt(prompt: str) -> None:
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS or _CONTROL.search(prompt):
        raise ValueError("POLZA_MEDIA_PROMPT_INVALID")


class PolzaImagePrivateTransport(PolzaImageMockTransport):
    """The only live transport: the operator-mounted same-host private Unix socket."""

    _socket = SOCKET_PATH
    _socket_env = SOCKET_ENV
    _relay_origin = RELAY_ORIGIN

    def __init__(self, *, api_key: str, model: str = IMAGE_MODEL):
        self._model = _checked_model(model)
        if self._model == NANO_BANANA_MODEL and self._relay_origin == RELAY_ORIGIN:
            raise PolzaTransportError("POLZA_NANO25_DEDICATED_RELAY_REQUIRED")
        if os.getenv(self._socket_env) != self._socket or not hasattr(socket, "AF_UNIX"):
            raise PolzaTransportError("POLZA_IMAGE_RELAY_OFFLINE")
        if type(api_key) is not str or not _KEY.fullmatch(api_key):
            raise PolzaTransportError("POLZA_IMAGE_KEY_REQUIRED")
        self._transport = httpx.AsyncHTTPTransport(uds=self._socket, retries=0, trust_env=False)
        self._origin = self._relay_origin
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def ready(self) -> bool:
        """Check local submit readiness before accepting a new paid request."""
        try:
            async with asyncio.timeout(1.5):
                async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=self._socket, retries=0, trust_env=False),
                    trust_env=False, follow_redirects=False,
                ) as client:
                    async with client.stream("GET", self._relay_origin.removesuffix("/api/v1") + "/readyz") as response:
                        return response.status_code == 204
        except (httpx.HTTPError, TimeoutError, OSError):
            return False

    async def download(self, supplier_id: str) -> bytes:
        """Fetch only a status-validated artifact via the dedicated sidecar."""
        url = self._relay_origin.removesuffix("/api/v1") + "/artifact/" + _checked_id(supplier_id)
        try:
            async with asyncio.timeout(38):
                async with httpx.AsyncClient(
                    transport=self._transport, trust_env=False, follow_redirects=False,
                    headers={"Accept-Encoding": "identity", **self._headers},
                ) as client:
                    async with client.stream("GET", url) as response:
                        mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        if (response.status_code != 200 or mime not in {"image/png", "image/jpeg", "image/webp"}
                                or response.headers.get("content-encoding", "identity").lower() != "identity"):
                            raise PolzaTransportError("POLZA_IMAGE_ARTIFACT_UNAVAILABLE")
                        data = bytearray()
                        async for part in response.aiter_bytes():
                            if len(data) + len(part) > 16 * 1024 * 1024:
                                raise PolzaTransportError("POLZA_IMAGE_ARTIFACT_TOO_LARGE")
                            data.extend(part)
                        if not data:
                            raise PolzaTransportError("POLZA_IMAGE_ARTIFACT_UNAVAILABLE")
                        return bytes(data)
        except (httpx.HTTPError, TimeoutError, OSError):
            raise PolzaTransportError("POLZA_IMAGE_ARTIFACT_UNAVAILABLE") from None


class PolzaNano25PrivateTransport(PolzaImagePrivateTransport):
    """Separate Nano-only UDS transport. Never falls back to Seedream or TCP."""

    _socket = "/run/izo-polza-nano25/polza-nano25.sock"
    _socket_env = "IZO_POLZA_NANO25_UNIX_SOCKET"
    _relay_origin = "http://polza-nano25-relay.invalid/api/v1"

    def __init__(self, *, api_key: str, quote_rub: Decimal):
        if (type(quote_rub) is not Decimal or not quote_rub.is_finite() or not 0 < quote_rub <= 10
                or quote_rub.as_tuple().exponent < -2):
            raise ValueError("POLZA_NANO25_CAP_INVALID")
        super().__init__(api_key=api_key, model=NANO_BANANA_MODEL)
        self._quote_rub = quote_rub

    async def submit(self, prompt: str) -> PolzaImageStatus:
        validate_image_prompt(prompt)
        cap = float(self._quote_rub)
        payload = await self._request("POST", "", {
            "model": NANO_BANANA_MODEL, "input": {"prompt": prompt.strip(), "aspect_ratio": "1:1"},
            "async": True, "provider": {
                "only": ["mie"], "allow_fallbacks": False, "require_parameters": True,
                "max_price": {"image": cap, "request": cap},
            },
        })
        # Binding the known ID must not depend on early terminal receipt/artifact fields.
        state = payload.get("status")
        if (payload.get("object") != "media.generation" or payload.get("model") != NANO_BANANA_MODEL
                or not isinstance(state, str) or state not in _STATES):
            raise _MediaWireError("POLZA_MEDIA_SUBMIT_OUTCOME_UNKNOWN", stage="ack_shape_invalid")
        return PolzaImageStatus(_checked_id(payload.get("id")), "processing", None, None)

    async def status(self, media_id: str) -> PolzaImageStatus:
        payload = await self._request("GET", "/" + _checked_id(media_id))
        status = parse_image_status(payload, expected_id=media_id, expected_model=NANO_BANANA_MODEL)
        if status.status == "completed":
            usage = payload.get("usage")
            if (not isinstance(usage, dict) or type(usage.get("output_units")) is not int
                    or usage["output_units"] != 1 or usage.get("cost_rub") is None
                    or status.cost_rub is None):
                raise PolzaTransportError("POLZA_NANO25_RECEIPT_REQUIRED")
        return status

    async def download(self, supplier_id: str) -> bytes:
        receipt = await self.status(supplier_id)
        if (receipt.status != "completed" or receipt.cost_rub is None or receipt.cost_rub > self._quote_rub):
            raise PolzaTransportError("POLZA_NANO25_RECEIPT_REQUIRED")
        return await super().download(supplier_id)
