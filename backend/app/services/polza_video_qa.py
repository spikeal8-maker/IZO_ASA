"""Owner-scoped, single-use paid video QA fence; inert without complete configuration."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
import re

PROMPT = "A blue cube slowly rotating on a plain white background"
NAMES = ("IZO_POLZA_VIDEO_QA_OWNER", "IZO_POLZA_VIDEO_QA_RUN",
         "IZO_POLZA_VIDEO_QA_EXPIRES_UTC", "IZO_POLZA_VIDEO_QA_QUOTE")
CAP = Decimal("3.50")
_OWNER = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_RUN = re.compile(r"[a-f0-9]{32}\Z")
_QUOTE = re.compile(r"[a-f0-9]{64}\Z")


@dataclass(frozen=True)
class VideoQA:
    owner: str
    run: str
    expires: datetime
    quote: str

    @property
    def row_key(self):
        return "polza_video_qa_v1:" + self.run

    def live(self, now):
        return timedelta(0) < self.expires - now <= timedelta(minutes=20)


def current(environment=None):
    """(stack explicitly QA, complete server-only config or None)."""
    values = os.environ if environment is None else environment
    if not any(name in values for name in NAMES):
        return False, None
    owner, run, expiry, quote = (values.get(name, "") for name in NAMES)
    if not _OWNER.fullmatch(owner) or owner == "demo_user" or not _RUN.fullmatch(run) or not _QUOTE.fullmatch(quote):
        return True, None
    try:
        end = datetime.fromisoformat(expiry)
    except ValueError:
        return True, None
    if end.utcoffset() != timedelta(0):
        return True, None
    return True, VideoQA(owner, run, end, quote)


def can_offer(conn, config, owner, sale=None, *, now=None):
    instant = now or datetime.now(timezone.utc)
    if config is None or owner != config.owner or not config.live(instant):
        return False
    if conn.execute("SELECT 1 FROM admin_settings WHERE key=?", (config.row_key,)).fetchone():
        return False
    return sale is None or (sale.public()["fingerprint"] == config.quote and sale.supplier.clip_rub <= CAP)


def bind_once(conn, owner, sale, intent, job_id, *, now=None):
    """Write only inside existing atomic job admission; failure rolls back debit too."""
    qa, config = current()
    if not qa:
        return True
    instant = now or datetime.now(timezone.utc)
    if intent.prompt.strip() != PROMPT or not can_offer(conn,config,owner,sale,now=instant):
        return False
    payload=json.dumps({"owner":owner,"job":job_id,"quote":config.quote}, separators=(",",":"))
    # The caller holds SQLite BEGIN IMMEDIATE for the entire job and ledger admission.
    conn.execute("INSERT INTO admin_settings(key,value_json,updated_at) VALUES (?,?,?)",
                 (config.row_key,payload,instant.isoformat()))
    return True


def can_work(conn, config, job_id, *, now=None):
    """Only the bound fresh attempt, or an exact prior supplier ID for continuation."""
    if config is None:
        return False
    row=conn.execute("SELECT value_json FROM admin_settings WHERE key=?",(config.row_key,)).fetchone()
    if not row:
        return False
    if type(row[0]) is not str or len(row[0])>512:
        return False
    try:
        mark=json.loads(row[0])
    except (ValueError,RecursionError,TypeError):
        return False
    if mark != {"owner":config.owner,"job":job_id,"quote":config.quote}:
        return False
    job=conn.execute("""SELECT 1 FROM jobs WHERE id=? AND user_id=? AND provider='polza'
                       AND mode='text_to_video' AND prompt_original=?
                       AND CASE WHEN json_valid(settings_json)
                                THEN json_extract(settings_json,'$.polzaVideoAdmission.quote_id')=?
                                ELSE 0 END""",(job_id,config.owner,PROMPT,config.quote)).fetchone()
    if not job:
        return False
    if config.live(now or datetime.now(timezone.utc)):
        return True
    from .polza_video_admission import MARKER
    receipt=conn.execute("""
        SELECT json_extract(meta_json,?) FROM token_ledger
        WHERE user_id=? AND reason='generation' AND delta<0
          AND CASE WHEN json_valid(meta_json) AND length(meta_json)<=65536
                   THEN json_extract(meta_json,'$.jobId')=? ELSE 0 END
        LIMIT 2
        """,(f"$.{MARKER}.supplier_id",config.owner,job_id)).fetchall()
    return len(receipt)==1 and isinstance(receipt[0][0],str) and bool(re.fullmatch(
        r"(?:aig_[A-Za-z0-9_-]{1,96}|gen_[0-9]{8,32})", receipt[0][0]))
