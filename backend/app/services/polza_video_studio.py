"""Owned, durable admission for the gated Polza video profile."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
import sqlite3
from typing import ClassVar
from uuid import uuid4

from .generation_admission import IdempotencyConflict, admit_generation, lookup_generation_admission
from .polza_video_offer import ExactVideoQuote, UPSTREAM, wire_body

MODEL = "polza:" + UPSTREAM
_ID = re.compile(r"pzv-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


class VideoStudioError(ValueError):
    def __init__(self,status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def _rub(amount: Decimal) -> str:
    if (type(amount) is not Decimal or not amount.is_finite()
            or not 0 < amount < 1_000_000 or amount.as_tuple().exponent < -8):
        raise VideoStudioError(503,"POLZA_VIDEO_UNAVAILABLE")
    return format(amount.normalize(),"f")


@dataclass(frozen=True)
class Sale:
    """Only trusted server policy can create this, not a browser payload."""
    supplier: ExactVideoQuote
    retail_rub: Decimal
    credits: int

    def public(self) -> dict:
        if (type(self.supplier) is not ExactVideoQuote
                or type(self.supplier.fingerprint) is not str or not _SHA.fullmatch(self.supplier.fingerprint)
                or type(self.credits) is not int or not 1 <= self.credits <= 10000):
            raise VideoStudioError(503,"POLZA_VIDEO_UNAVAILABLE")
        supplier, retail = _rub(self.supplier.clip_rub), _rub(self.retail_rub)
        if self.retail_rub < self.supplier.clip_rub:
            raise VideoStudioError(503,"POLZA_VIDEO_UNAVAILABLE")
        data = (MODEL,self.supplier.fingerprint,supplier,retail,self.credits)
        fingerprint = sha256(json.dumps(data,separators=(",",":")).encode()).hexdigest()
        return {"model":MODEL,"fingerprint":fingerprint,"priceRub":retail,"credits":self.credits,
                "chargedTokens":self.credits,"duration":1,"resolution":"480p","aspectRatio":"16:9"}


@dataclass(frozen=True)
class Request:
    prompt: str
    mode: ClassVar[str] = "text_to_video"
    provider: ClassVar[str] = "polza"

    def snapshot(self, quote_id: str) -> dict:
        try:
            wire = wire_body(self.prompt)
        except ValueError:
            raise VideoStudioError(422,"POLZA_VIDEO_INVALID_REQUEST") from None
        return {"provider":self.provider,"mode":self.mode,"quote_id":quote_id,"wire":wire}


@dataclass(frozen=True)
class Studio:
    connect: Callable[[], sqlite3.Connection]
    resolve_sale: Callable[[sqlite3.Connection,str], Sale | None]
    reserve_storage: Callable
    debit: Callable

    def offer(self, user_id: str, *, check_funds: Callable[[Decimal], bool] | None = None) -> dict:
        self._user(user_id)
        with closing(self.connect()) as conn:
            sale = self._sale(conn,user_id)
            public = sale.public()
            self._require_funds(sale, check_funds)
            return public

    @staticmethod
    def _require_funds(sale: Sale, check_funds: Callable[[Decimal], bool] | None) -> None:
        if check_funds is not None and not check_funds(sale.supplier.clip_rub):
            raise VideoStudioError(503,"POLZA_VIDEO_UNAVAILABLE")

    @staticmethod
    def _user(user_id: str) -> None:
        if type(user_id) is not str or not user_id or user_id == "demo_user":
            raise VideoStudioError(403,"POLZA_VIDEO_UNAVAILABLE")

    def _sale(self, conn, user_id) -> Sale:
        sale = self.resolve_sale(conn,user_id)
        if sale is None:
            raise VideoStudioError(503,"POLZA_VIDEO_UNAVAILABLE")
        return sale

    def _admission(self, user_id: str, req: Request, key: str, quote_id: str) -> dict:
        self._user(user_id)
        if (type(key) is not str or not _ID.fullmatch(key)
                or type(quote_id) is not str or not _SHA.fullmatch(quote_id)):
            raise VideoStudioError(422,"POLZA_VIDEO_INVALID_REQUEST")
        return dict(trusted_user_id=user_id,idempotency_key=key,normalized_request=req.snapshot(quote_id))

    def preflight(self, user_id: str, req: Request, *, key: str, quote_id: str,
                  check_new: Callable[[], None]) -> dict | None:
        """Resolve exact replay or validate a new purchase before any remote balance check."""
        admission = self._admission(user_id,req,key,quote_id)
        try:
            with closing(self.connect()) as conn:
                existing = lookup_generation_admission(conn,**admission)
                if existing is not None:
                    return existing.response
                check_new()
                if self._sale(conn,user_id).public()["fingerprint"] != quote_id:
                    raise VideoStudioError(409,"POLZA_VIDEO_QUOTE_CHANGED")
        except IdempotencyConflict:
            raise VideoStudioError(409,"POLZA_VIDEO_ATTEMPT_CONFLICT") from None
        return None

    def submit(self, user_id: str, req: Request, *, key: str, quote_id: str,
               check_new: Callable[[], None] | None = None,
               check_funds: Callable[[Decimal], bool] | None = None) -> dict:
        admission = self._admission(user_id,req,key,quote_id)
        snapshot = admission["normalized_request"]

        def create(conn):
            # Eligibility guards new spending only. An authenticated owner can still learn the
            # result of an already accepted exact attempt after a non-financial policy changes.
            if check_new is not None:
                check_new()
            sale = self._sale(conn,user_id)
            public = sale.public()
            if public["fingerprint"] != quote_id:
                raise VideoStudioError(409,"POLZA_VIDEO_QUOTE_CHANGED")
            self._require_funds(sale, check_funds)
            def check_storage():
                user = conn.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
                if user is None:
                    raise VideoStudioError(403,"POLZA_VIDEO_UNAVAILABLE")
                self.reserve_storage(conn,user,user_id)

            check_storage()
            job_id = "video_" + uuid4().hex
            billing = {"provider":"polza","model_id":MODEL,"currency":"RUB","unit":"video",
                       "quote_rub":_rub(sale.supplier.clip_rub),"retail_rub":public["priceRub"],
                       "supplier_quote":sale.supplier.fingerprint}
            try:
                charge = self.debit(conn,user_id,sale.credits,job_id,req,billing)
            except Exception as exc:
                if getattr(exc,"status_code",None) == 402:
                    raise VideoStudioError(402,"POLZA_VIDEO_INSUFFICIENT_BALANCE") from None
                raise
            if (type(charge.get("daily_part")) is not int or charge["daily_part"] != 0
                    or type(charge.get("balance_part")) is not int or charge["balance_part"] != sale.credits):
                raise VideoStudioError(503,"POLZA_VIDEO_UNAVAILABLE")
            # Reconciliation during the debit can expire the owner's paid plan.
            if self._sale(conn,user_id).public()["fingerprint"] != quote_id:
                raise VideoStudioError(409,"POLZA_VIDEO_QUOTE_CHANGED")
            check_storage()
            settings = {"model":MODEL,"provider":"polza","duration":1,"resolution":"480p","aspectRatio":"16:9",
                        "generateAudio":False,"tokenCost":sale.credits,"polzaVideoAdmission":snapshot}
            conn.execute(
                "INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
                "VALUES (?,?,'text_to_video','polza','queued',5,?,?,?)",
                (job_id,user_id,req.prompt.strip(),json.dumps(settings,ensure_ascii=False),datetime.now(timezone.utc).isoformat()),
            )
            return job_id,{"id":job_id,"status":"queued","progress":5,"tokenCost":sale.credits}

        try:
            # Early replay avoids a fresh provider/price lookup, then admission always rechecks
            # after taking the SQLite writer lock before calling create().
            with closing(self.connect()) as conn:
                existing = lookup_generation_admission(conn,**admission)
            if existing is not None:
                return existing.response
            with closing(self.connect()) as conn, conn:
                return admit_generation(conn,**admission,create_job_and_accounting=create).response
        except IdempotencyConflict:
            raise VideoStudioError(409,"POLZA_VIDEO_ATTEMPT_CONFLICT") from None
