"""Offline Polza video response and artifact contract; no live client."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

import httpx

from ..services.polza_video_artifact import MAX_MP4_BYTES, verify_mp4_structure
from ..services.polza_video_offer import UPSTREAM, ExactVideoQuote, wire_body

_ORIGIN = "https://polza.ai/api/v1/media"
_MEDIA_ID = re.compile(r"(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})\Z")
_ARTIFACT_PATH = re.compile(r"/f/(?:[A-Za-z0-9_-]+/){1,7}[A-Za-z0-9_-]+\.mp4\Z")
_STATES = {"pending", "processing", "completed", "failed", "cancelled"}
_MAX_STATUS_BYTES = 128 * 1024
_STATUS_SECONDS = 12
_DOWNLOAD_SECONDS = 18


class MediaContractError(ValueError):
    pass


@dataclass(frozen=True)
class VideoStatus:
    id: str
    state: str
    cost_rub: Decimal | None = None
    artifact_url: str | None = None


def _pairs(pairs):
    seen = dict(pairs)
    if len(seen) != len(pairs):
        raise MediaContractError("VIDEO_JSON_DUPLICATE")
    return seen


def _constant(_):
    raise MediaContractError("VIDEO_JSON_NONFINITE")


def _media_id(value):
    if type(value) is not str or not _MEDIA_ID.fullmatch(value):
        raise MediaContractError("VIDEO_BAD_ID")
    return value


def _artifact_url(value):
    if (
        type(value) is not str or not value.isascii() or not 1 <= len(value) <= 2048
        or any(ord(c) < 33 or ord(c) > 126 for c in value) or "\\" in value
    ):
        raise MediaContractError("VIDEO_BAD_ARTIFACT")
    url = urlsplit(value)
    if (url.scheme != "https" or url.netloc != "s3.polza.ai" or url.fragment
            or not _ARTIFACT_PATH.fullmatch(url.path)):
        raise MediaContractError("VIDEO_BAD_ARTIFACT")
    return value


def _envelope(raw: bytes, expected_id: str | None = None) -> tuple[dict,str,str]:
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_STATUS_BYTES:
        raise MediaContractError("VIDEO_BAD_STATUS")
    try:
        payload = json.loads(raw, parse_float=Decimal, parse_int=Decimal,
                             parse_constant=_constant, object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        raise MediaContractError("VIDEO_BAD_STATUS") from None
    if not isinstance(payload,dict) or payload.get("object") != "media.generation" or payload.get("model") != UPSTREAM:
        raise MediaContractError("VIDEO_BAD_STATUS")
    media_id = _media_id(payload.get("id"))
    if expected_id is not None and media_id != _media_id(expected_id):
        raise MediaContractError("VIDEO_STATUS_ID_MISMATCH")
    state = payload.get("status")
    if type(state) is not str or state not in _STATES:
        raise MediaContractError("VIDEO_BAD_STATUS")
    return payload,media_id,state


def parse_ack(raw: bytes) -> VideoStatus:
    """Bind the first valid supplier ID before requiring receipt or artifact data."""
    _, media_id, state = _envelope(raw)
    # A POST response cannot settle the job. Always read final status by exact ID.
    return VideoStatus(media_id,"processing" if state != "pending" else state)


def parse_status(raw: bytes, *, expected_id: str | None = None) -> VideoStatus:
    payload,media_id,state = _envelope(raw,expected_id)
    if state != "completed":
        return VideoStatus(media_id,state)
    data = payload.get("data")
    if isinstance(data,list) and len(data) == 1:
        data = data[0]
    usage = payload.get("usage")
    value = usage.get("cost_rub") if isinstance(usage,dict) else None
    if isinstance(value,str):
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?",value):
            raise MediaContractError("VIDEO_NATIVE_RECEIPT_REQUIRED")
        value = Decimal(value)
    if (type(value) is not Decimal or not value.is_finite()
            or not 0 < value <= 1_000_000 or value.as_tuple().exponent < -8):
        raise MediaContractError("VIDEO_NATIVE_RECEIPT_REQUIRED")
    return VideoStatus(media_id,state,value,_artifact_url(data.get("url") if isinstance(data,dict) else None))


def _response_headers(response, allowed_status, content_type, limit):
    actual_type = response.headers.get("content-type","").split(";",1)[0].strip().lower()
    declared = response.headers.get("content-length")
    if (response.status_code not in allowed_status or actual_type != content_type
            or response.headers.get("content-encoding","identity").strip().lower() != "identity"
            or (declared is not None and (not re.fullmatch(r"[0-9]{1,10}",declared) or int(declared)>limit))):
        raise MediaContractError("VIDEO_HTTP_CONTRACT")

async def _limited_bytes(response, limit):
    used = bytearray()
    async for b in response.aiter_bytes(chunk_size=32 * 1024):
        if len(used) + len(b) > limit:
            raise MediaContractError("VIDEO_RESPONSE_OVER_LIMIT")
        used.extend(b)
    return bytes(used)


class MockVideoMedia:
    """One bounded request; the caller owns the durable permit and all settlement."""

    def __init__(self, transport: httpx.MockTransport):
        if type(transport) is not httpx.MockTransport:
            raise TypeError("VIDEO_OFFLINE_TRANSPORT_REQUIRED")
        self._transport = transport

    def _client(self, content_type, timeout):
        return httpx.AsyncClient(
            transport=self._transport, follow_redirects=False, trust_env=False,
            headers={"Accept":content_type,"Accept-Encoding":"identity"}, timeout=timeout,
        )

    async def submit(self, prompt: str) -> VideoStatus:
        body = wire_body(prompt)
        try:
            async with asyncio.timeout(_STATUS_SECONDS), self._client("application/json",_STATUS_SECONDS) as c:
                async with c.stream("POST",_ORIGIN,json=body) as r:
                    _response_headers(r,{200,201,202},"application/json",_MAX_STATUS_BYTES)
                    return parse_status(await _limited_bytes(r,_MAX_STATUS_BYTES))
        except (httpx.HTTPError,TimeoutError,MediaContractError):
            raise MediaContractError("VIDEO_SUBMIT_OUTCOME_UNKNOWN") from None

    async def poll(self, media_id: str) -> VideoStatus:
        expected = _media_id(media_id)
        async with asyncio.timeout(_STATUS_SECONDS), self._client("application/json",_STATUS_SECONDS) as c:
            async with c.stream("GET",_ORIGIN + "/" + expected) as r:
                _response_headers(r,{200},"application/json",_MAX_STATUS_BYTES)
                return parse_status(await _limited_bytes(r,_MAX_STATUS_BYTES),expected_id=expected)

    async def store(self, status: VideoStatus, quote: ExactVideoQuote, target: Path) -> int:
        """Save first exact receipt result only, without contacting any real CDN."""
        if (status.state != "completed" or type(status.cost_rub) is not Decimal
                or not status.cost_rub.is_finite() or not 0 < status.cost_rub <= quote.clip_rub):
            raise MediaContractError("VIDEO_RECEIPT_REVIEW")
        url = _artifact_url(status.artifact_url)
        if target.suffix != ".mp4" or target.exists() or target.is_symlink() or not target.parent.is_dir():
            raise MediaContractError("VIDEO_ARTIFACT_TARGET")
        fd, scratch_name = tempfile.mkstemp(prefix=".polza-video-",dir=target.parent)
        scratch = Path(scratch_name)
        try:
            with os.fdopen(fd,"wb") as file:
                total = 0
                async with asyncio.timeout(_DOWNLOAD_SECONDS), self._client("video/mp4",_DOWNLOAD_SECONDS) as c:
                    async with c.stream("GET",url) as r:
                        _response_headers(r,{200},"video/mp4",MAX_MP4_BYTES)
                        async for b in r.aiter_bytes(chunk_size=32 * 1024):
                            total += len(b)
                            if total > MAX_MP4_BYTES:
                                raise MediaContractError("VIDEO_ARTIFACT_OVER_LIMIT")
                            file.write(b)
                file.flush()
                os.fsync(file.fileno())
            size = verify_mp4_structure(scratch)
            os.link(scratch,target)  # Atomic no-overwrite publication within one filesystem.
            return size
        finally:
            scratch.unlink(missing_ok=True)
