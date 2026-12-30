"""Dedicated bounded Polza video Unix-socket client. Not mounted by default."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
import socket
import tempfile

import httpx

from ..integrations.polza_video_wire import (
    MediaContractError, VideoStatus, _artifact_url, _limited_bytes, _media_id,
    _response_headers, parse_ack, parse_status,
)
from ..services.polza_video_artifact import MAX_MP4_BYTES, verify_mp4_structure
from ..services.polza_video_offer import ExactVideoQuote, wire_body

SOCKET = "/run/izo-polza-video/polza-video.sock"
ENV = "IZO_POLZA_VIDEO_UNIX_SOCKET"
ORIGIN = "http://polza-video-relay.invalid"
_KEY = re.compile(r"pza_[A-Za-z0-9_-]{8,508}\Z")
_MAX_STATUS = 128 * 1024


@dataclass(frozen=True)
class VerifiedArtifact:
    size: int
    digest: str


@dataclass(frozen=True)
class PrivateVideoMedia:
    _key: str = field(repr=False)

    def __post_init__(self):
        if os.getenv(ENV) != SOCKET or not hasattr(socket, "AF_UNIX"):
            raise MediaContractError("VIDEO_RELAY_OFFLINE")
        if type(self._key) is not str or not _KEY.fullmatch(self._key):
            raise MediaContractError("VIDEO_RELAY_KEY_REQUIRED")

    def _client(self, mime: str, *, key=True):
        headers = {"Accept":mime, "Accept-Encoding":"identity"}
        if key:
            headers["Authorization"] = "Bearer " + self._key
        return httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=SOCKET,retries=0,trust_env=False),
            trust_env=False,follow_redirects=False,headers=headers,
        )

    async def ready(self) -> bool:
        try:
            async with asyncio.timeout(1.5), self._client("application/json",key=False) as c:
                async with c.stream("GET",ORIGIN + "/readyz") as r:
                    return r.status_code == 204
        except (httpx.HTTPError, TimeoutError, OSError):
            return False

    async def _status(self, method, suffix, *, body=None, expected=None):
        try:
            async with asyncio.timeout(14), self._client("application/json") as c:
                async with c.stream(method,ORIGIN + "/api/v1/media" + suffix,json=body) as r:
                    _response_headers(r,{200,201,202} if method == "POST" else {200},"application/json",_MAX_STATUS)
                    raw = await _limited_bytes(r,_MAX_STATUS)
                    return parse_ack(raw) if method == "POST" else parse_status(raw,expected_id=expected)
        except (httpx.HTTPError, TimeoutError, OSError, MediaContractError):
            raise MediaContractError(
                "VIDEO_SUBMIT_OUTCOME_UNKNOWN" if method == "POST" else "VIDEO_STATUS_UNAVAILABLE"
            ) from None

    async def submit(self, prompt: str, *, cap: Decimal) -> VideoStatus:
        """Send at most the admitted price, even if the supplier reprices mid-queue."""
        body = wire_body(prompt)
        ceiling = body["provider"]["max_price"]
        if not (cap.is_finite() and 0 < cap <= Decimal(str(ceiling["request"])) and Decimal(str(float(cap))) == cap):
            raise MediaContractError("VIDEO_PRICE_INVALID")
        ceiling["request"] = float(cap)
        return await self._status("POST","",body=body)

    async def poll(self, media_id: str) -> VideoStatus:
        expected = _media_id(media_id)
        return await self._status("GET","/" + expected,expected=expected)

    async def store(self, status: VideoStatus, quote: ExactVideoQuote, target: Path) -> VerifiedArtifact:
        """No client-controlled origin/path; crash reuse requires exact verified bytes."""
        if (type(status) is not VideoStatus or status.state != "completed"
                or type(quote) is not ExactVideoQuote or type(status.cost_rub) is not Decimal
                or not status.cost_rub.is_finite() or not 0 < status.cost_rub <= quote.clip_rub):
            raise MediaContractError("VIDEO_RECEIPT_REVIEW")
        media_id = _media_id(status.id)
        _artifact_url(status.artifact_url)
        if target.suffix != ".mp4" or target.is_symlink() or not target.parent.is_dir():
            raise MediaContractError("VIDEO_ARTIFACT_TARGET")
        fd, scratch_name = tempfile.mkstemp(prefix=".polza-video-",dir=target.parent)
        scratch = Path(scratch_name)
        try:
            digest, total = sha256(),0
            with os.fdopen(fd,"wb") as file:
                async with asyncio.timeout(32), self._client("video/mp4") as c:
                    async with c.stream("GET",ORIGIN + "/artifact/" + media_id) as r:
                        _response_headers(r,{200},"video/mp4",MAX_MP4_BYTES)
                        async for part in r.aiter_bytes(chunk_size=32 * 1024):
                            total += len(part)
                            if total > MAX_MP4_BYTES:
                                raise MediaContractError("VIDEO_ARTIFACT_OVER_LIMIT")
                            file.write(part)
                            digest.update(part)
                file.flush()
                os.fsync(file.fileno())
            if verify_mp4_structure(scratch) != total:
                raise MediaContractError("VIDEO_ARTIFACT_LENGTH")
            try:
                os.link(scratch,target)
            except FileExistsError:
                if target.is_symlink() or not target.is_file() or target.stat().st_size != total:
                    raise MediaContractError("VIDEO_ARTIFACT_CONFLICT") from None
                with target.open("rb") as file:
                    if file_digest(file,"sha256").digest() != digest.digest():
                        raise MediaContractError("VIDEO_ARTIFACT_CONFLICT") from None
            return VerifiedArtifact(total,digest.hexdigest())
        except (httpx.HTTPError, TimeoutError, OSError):
            raise MediaContractError("VIDEO_ARTIFACT_UNAVAILABLE") from None
        finally:
            scratch.unlink(missing_ok=True)
