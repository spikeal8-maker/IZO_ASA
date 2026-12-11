"""Transactional startup recovery for generation jobs orphaned by a restart."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Protocol
from collections.abc import Callable

from .history_replay import history_policy_for_connection


ACTIVE_GENERATION_STATUSES = (
    "queued",
    "running",
    "uploading",
    "sent_to_comfyui",
    "sent_to_openrouter",
)
RESUMABLE_VIDEO_PROVIDERS = ("openrouter", "local_ltx")
POLZA_IMAGE_QUEUE_LIMIT = 48
STARTUP_INTERRUPTION_MESSAGE = "Генерация прервана перезапуском сервиса. Токены возвращены."


class RecoveryConnection(Protocol):
    in_transaction: bool

    def execute(self, sql: str, parameters: tuple[Any, ...] = ()) -> Any: ...


class RefundJob(Protocol):
    def __call__(
        self,
        conn: RecoveryConnection,
        job_id: str,
        *,
        reason: str,
    ) -> bool: ...


@dataclass(frozen=True)
class GenerationRecoveryReport:
    checked: int = 0
    completed_from_images: int = 0
    failed: int = 0
    refunds_created: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "checked": self.checked,
            "completed_from_images": self.completed_from_images,
            "failed": self.failed,
            "refunds_created": self.refunds_created,
        }


def resumable_polza_images(conn: RecoveryConnection) -> list[dict[str, Any]]:
    """Only nonterminal, explicitly owned, historically eligible Polza jobs."""
    policy = history_policy_for_connection(conn)
    allowed, bindings = policy.where_allowed("jobs", "id")
    states = ",".join("?" for _ in ACTIVE_GENERATION_STATUSES)
    rows = conn.execute(
        f"""SELECT id,user_id,mode,provider,status,progress,created_at,started_at,settings_json
            FROM jobs WHERE provider='polza' AND mode='text_to_image' AND status IN ({states})
            AND ({allowed}) ORDER BY created_at,id LIMIT ?""",
        (*ACTIVE_GENERATION_STATUSES, *bindings, POLZA_IMAGE_QUEUE_LIMIT),
    ).fetchall()
    result = []
    for row in rows:
        try:
            settings = json.loads(row["settings_json"] or "")
            if not isinstance(settings, dict) or settings.get("provider") != "polza" or settings.get("mode") != "text_to_image":
                continue
        except (ValueError, TypeError, RecursionError):
            continue
        result.append(dict(
            id=row["id"], userId=row["user_id"], mode=row["mode"], provider=row["provider"],
            status=row["status"], progress=row["progress"], createdAt=row["created_at"],
            startedAt=row["started_at"], request=settings, tokenCost=settings.get("tokenCost"), polzaPolls=settings.get("polzaPolls"),
            polzaCostRub=settings.get("polzaCostRub"), polzaStatus=settings.get("polzaStatus"),
        ))
    return result


def reconcile_stale_generation_jobs(
    conn: RecoveryConnection,
    *,
    completed_at: str,
    refund_job: RefundJob,
    settle_job: Callable[..., bool] | None = None,
) -> GenerationRecoveryReport:
    """Finish jobs that cannot be resumed by the new single-process worker.

    A persisted active image proves that generation output was already committed,
    so that job is completed without a refund. Every other active row belongs to
    the previous process and is failed and refunded under a writer reservation.
    The caller owns commit and rollback; exceptions propagate unchanged.
    """

    if conn.in_transaction:
        conn.execute("UPDATE jobs SET status = status WHERE 0")
    else:
        conn.execute("BEGIN IMMEDIATE")

    policy = history_policy_for_connection(conn)
    allowed, bindings = policy.where_allowed("jobs", "id")
    placeholders = ",".join("?" for _ in ACTIVE_GENERATION_STATUSES)
    rows = conn.execute(
        f"""
        SELECT id, user_id, provider
        FROM jobs
        WHERE status IN ({placeholders})
          AND COALESCE(provider, '') NOT IN (?, ?) AND ({allowed})
        ORDER BY created_at, id
        """,
        (*ACTIVE_GENERATION_STATUSES, *RESUMABLE_VIDEO_PROVIDERS, *bindings),
    ).fetchall()
    completed_from_images = 0
    failed = 0
    refunds_created = 0

    for row in rows:
        job_id = str(row["id"])
        policy.require_allowed("jobs", job_id)
        user_id = str(row["user_id"] or "")
        image = conn.execute(
            """
            SELECT id, created_at
            FROM images
            WHERE job_id = ? AND user_id = ? AND deleted_at IS NULL
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (job_id, user_id),
        ).fetchone()
        if image is not None:
            conn.execute(
                f"""
                UPDATE jobs
                SET status = 'completed', progress = 100, result_image_id = ?,
                    error_message = NULL, completed_at = ?
                WHERE id = ? AND status IN ({placeholders})
                """,
                (str(image["id"]), str(image["created_at"] or completed_at), job_id, *ACTIVE_GENERATION_STATUSES),
            )
            if settle_job is not None:
                settle_job(conn, job_id, job_status="completed", now=str(image["created_at"] or completed_at))
            completed_from_images += 1
            continue

        if row["provider"] == "polza":
            continue  # The dedicated driver resumes from the admitted receipt, never refunds here.
        if refund_job(conn, job_id, reason="startup_reconciliation"):
            refunds_created += 1
        conn.execute(
            f"""
            UPDATE jobs
            SET status = 'failed', progress = 100, result_image_id = NULL,
                error_message = ?, completed_at = ?
            WHERE id = ? AND status IN ({placeholders})
            """,
            (STARTUP_INTERRUPTION_MESSAGE, completed_at, job_id, *ACTIVE_GENERATION_STATUSES),
        )
        if settle_job is not None:
            settle_job(conn, job_id, job_status="failed", now=completed_at)
        failed += 1

    return GenerationRecoveryReport(
        checked=len(rows),
        completed_from_images=completed_from_images,
        failed=failed,
        refunds_created=refunds_created,
    )
