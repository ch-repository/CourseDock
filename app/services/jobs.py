from __future__ import annotations

import json

from ..db import transaction
from ..timeutil import now_iso


def enqueue_job(conn, job_type: str, episode_id: int | None, payload: dict | None = None) -> int:
    now = now_iso()
    cur = conn.execute(
        """
        INSERT INTO jobs (type, episode_id, payload, status, attempts, available_at, created_at, updated_at)
        VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)
        """,
        (job_type, episode_id, json.dumps(payload or {}, ensure_ascii=False), now, now, now),
    )
    return int(cur.lastrowid)


def claim_next_job(conn):
    now = now_iso()
    with transaction(conn):
        row = conn.execute(
            """
            SELECT * FROM jobs
            WHERE status = 'pending' AND available_at <= ?
            ORDER BY id ASC LIMIT 1
            """,
            (now,),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = ?, updated_at = ? WHERE id = ?",
            (now, now, row["id"]),
        )
        claimed = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
        return dict(claimed)


def finish_job(conn, job_id: int, error: str | None = None) -> None:
    now = now_iso()
    with transaction(conn):
        if error:
            conn.execute(
                "UPDATE jobs SET status = 'failed', last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
                (error[:2000], now, job_id),
            )
        else:
            conn.execute(
                "UPDATE jobs SET status = 'done', last_error = NULL, locked_at = NULL, updated_at = ? WHERE id = ?",
                (now, job_id),
            )


def recover_stale_jobs(conn, max_attempts: int = 3) -> int:
    now = now_iso()
    recovered = 0
    with transaction(conn):
        rows = conn.execute("SELECT * FROM jobs WHERE status = 'running'").fetchall()
        for row in rows:
            if row["attempts"] >= max_attempts:
                error = "处理进程多次中断，可能是内存不足；请检查服务器资源后手动重试"
                conn.execute(
                    "UPDATE jobs SET status = 'failed', last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
                    (error, now, row["id"]),
                )
                if row["episode_id"]:
                    conn.execute(
                        "UPDATE episodes SET status = 'failed', status_message = ?, updated_at = ? WHERE id = ? AND status = 'processing'",
                        (error, now, row["episode_id"]),
                    )
            else:
                conn.execute(
                    "UPDATE jobs SET status = 'pending', locked_at = NULL, updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                if row["episode_id"]:
                    conn.execute(
                        "UPDATE episodes SET status = 'queued', updated_at = ? WHERE id = ? AND status = 'processing'",
                        (now, row["episode_id"]),
                    )
            recovered += 1
    return recovered


def retry_failed_job(conn, episode_id: int) -> bool:
    with transaction(conn):
        job = conn.execute(
            "SELECT * FROM jobs WHERE episode_id = ? ORDER BY id DESC LIMIT 1", (episode_id,)
        ).fetchone()
        if job is None or job["status"] != "failed":
            return False
        now = now_iso()
        conn.execute(
            """
            UPDATE jobs SET status = 'pending', attempts = 0, available_at = ?, locked_at = NULL,
                            last_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, now, job["id"]),
        )
        conn.execute(
            "UPDATE episodes SET status = 'queued', status_message = NULL, updated_at = ? WHERE id = ?",
            (now, episode_id),
        )
    return True
