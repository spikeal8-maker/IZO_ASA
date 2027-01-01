"""Durable, bounded scheduler for admitted Polza video jobs."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from uuid import uuid4

from . import runtime_health
from .polza_video_admission import _unique_pairs, _write
from .polza_video_settlement import JOB, MAY_FINISH
from .polza_video_review import MANUAL, TICK
LEASE = timedelta(seconds=70)
DELAYS = {"awaiting_readiness":25, "awaiting_provider":5, "awaiting_artifact":14}
QUERY = """
SELECT id,user_id,settings_json FROM jobs
WHERE provider='polza' AND mode='text_to_video' AND status IN ('queued','pending','in_progress')
  AND EXISTS(SELECT 1 FROM generation_admissions a WHERE a.job_id=jobs.id AND a.user_id=jobs.user_id)
  AND CASE WHEN json_valid(settings_json) AND length(settings_json)<=65536
           THEN json_type(settings_json,'$.polzaVideoAdmission')='object'
           ELSE 0 END
  AND CASE WHEN json_valid(settings_json)
           THEN coalesce(json_extract(settings_json,'$.polzaVideoScheduleV1.manual'),0)=0
             AND coalesce(json_extract(settings_json,'$.polzaVideoScheduleV1.next_at'),'')<=?
           ELSE 0 END
ORDER BY CASE WHEN json_valid(settings_json)
         THEN coalesce(json_extract(settings_json,'$.polzaVideoScheduleV1.next_at'),created_at)
         ELSE created_at END,id
LIMIT 8
"""


@dataclass(frozen=True)
class Claim:
    owner: str
    job: str
    lease_id: str


def _utc(now):
    if now.tzinfo is None:
        raise ValueError("VIDEO_SCHEDULER_CLOCK_INVALID")
    return now.astimezone(timezone.utc)


def claim_due(connect, *, now, allow_job: Callable[[sqlite3.Connection,str],bool]) -> Claim | None:
    now=_utc(now)
    with _write(connect) as conn:
        for job, owner, raw in conn.execute(QUERY,(now.isoformat(),)):
            if (type(job) is not str or not JOB.fullmatch(job) or type(owner) is not str or not owner or owner=="demo_user"
                    or not allow_job(conn,job)):
                continue
            try:
                settings=json.loads(raw,object_pairs_hook=_unique_pairs)
            except (ValueError,TypeError,RecursionError):
                continue
            grant=uuid4().hex
            settings[TICK]={"lease":grant,"next_at":(now+LEASE).isoformat(),"manual":False}
            conn.execute("UPDATE jobs SET settings_json=? WHERE id=? AND user_id=?",
                         (json.dumps(settings,ensure_ascii=False),job,owner))
            return Claim(owner,job,grant)
    return None


def finish(connect, claim, *, state, now) -> bool:
    now=_utc(now)
    if state not in (MANUAL | DELAYS.keys() | {"completed"}):
        raise ValueError("VIDEO_SCHEDULER_STATE_INVALID")
    with _write(connect) as conn:
        row=conn.execute("SELECT status,settings_json FROM jobs WHERE id=? AND user_id=? AND provider='polza' AND mode='text_to_video'",
                         (claim.job,claim.owner)).fetchone()
        if row is None or row[0] not in MAY_FINISH:
            return False
        settings=json.loads(row[1],object_pairs_hook=_unique_pairs)
        mark=settings.get(TICK)
        if not isinstance(mark,dict) or mark.get("lease")!=claim.lease_id:
            return False
        # The settlement transaction must be the one that marks the job complete.
        if state=="completed":
            raise ValueError("VIDEO_SCHEDULER_SETTLEMENT_MISSING")
        schedule={"manual":state in MANUAL,"state":state}
        if state not in MANUAL:
            schedule["next_at"]=(now+timedelta(seconds=DELAYS[state])).isoformat()
        settings[TICK]=schedule
        conn.execute("UPDATE jobs SET settings_json=? WHERE id=? AND user_id=?",
                     (json.dumps(settings,ensure_ascii=False),claim.job,claim.owner))
        return True


async def run_worker(connect, advance: Callable[[str,str],Awaitable[str]], *, allow_job,
                     clock=lambda:datetime.now(timezone.utc), on_state=lambda _:None,
                     pause=asyncio.sleep):
    """Cancellation retains the durable schedule; never log raw prompts/IDs/receipts."""
    while True:
        try:
            item=await asyncio.to_thread(claim_due,connect,now=clock(),allow_job=allow_job)
            if item is None:
                # An empty poll is a heartbeat, not evidence that a failing delivery recovered.
                runtime_health.observe("polling", timeout=70)
                await pause(2)
                continue
            try:
                runtime_health.observe("processing", timeout=70)
                state=await advance(item.owner,item.job)
            except sqlite3.Error:
                # DB busy? Let the committed lease expire instead of losing ownership.
                runtime_health.observe("retry", timeout=70, ok=False)
                on_state("database_busy")
                await pause(2)
                continue
            except ValueError:
                # Proven invalid admission; no unbounded retry of corrupt data.
                state="admission_review"
            stored = await asyncio.to_thread(finish,connect,item,state=state,now=clock())
            progressed = state == "completed" or (stored and state not in MANUAL and state != "awaiting_readiness")
            runtime_health.observe("polling", timeout=70, ok=progressed)
            on_state(state)
        except sqlite3.Error:
            runtime_health.observe("retry", timeout=70, ok=False)
            on_state("database_busy")
        await pause(0.35)
