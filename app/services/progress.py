from __future__ import annotations

import math

from ..db import transaction
from ..timeutil import now_iso

COMPLETE_RATIO = 0.9
NEAR_END_SECONDS = 60
NEAR_END_MIN_RATIO = 0.8
MAX_WATCH_REPORT_SECONDS = 300.0


class ProgressError(ValueError):
    pass


def parse_watch_seconds(value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise ProgressError("观看时长无效")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise ProgressError("观看时长无效")
    if not math.isfinite(seconds) or seconds < 0:
        raise ProgressError("观看时长无效")
    return min(seconds, MAX_WATCH_REPORT_SECONDS)


def _day_key(day) -> str:
    return day.isoformat() if hasattr(day, "isoformat") else str(day)


def add_watch_seconds(conn, user_id: int, day, seconds: float) -> None:
    if seconds <= 0:
        return
    now = now_iso()
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO watch_daily (user_id, day, seconds, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, day) DO UPDATE SET
                seconds = watch_daily.seconds + excluded.seconds,
                updated_at = excluded.updated_at
            """,
            (int(user_id), _day_key(day), float(seconds), now),
        )


def get_watch_seconds(conn, user_id: int, day) -> float:
    row = conn.execute(
        "SELECT seconds FROM watch_daily WHERE user_id = ? AND day = ?",
        (int(user_id), _day_key(day)),
    ).fetchone()
    return float(row["seconds"] or 0) if row is not None else 0.0


def _progress_dict(row) -> dict:
    if row is None:
        return {
            "position_seconds": 0.0,
            "max_position_seconds": 0.0,
            "completed": False,
            "completed_at": None,
            "skipped": False,
            "skipped_at": None,
            "last_watched_at": None,
        }
    return {
        "position_seconds": float(row["position_seconds"] or 0),
        "max_position_seconds": float(row["max_position_seconds"] or 0),
        "completed": bool(row["completed"]),
        "completed_at": row["completed_at"],
        "skipped": bool(row["skipped"]),
        "skipped_at": row["skipped_at"],
        "last_watched_at": row["last_watched_at"],
    }


def get_progress(conn, episode_id: int) -> dict:
    row = conn.execute("SELECT * FROM progress WHERE episode_id = ?", (episode_id,)).fetchone()
    return _progress_dict(row)


def _require_ready_episode(conn, episode_id: int):
    episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if episode is None:
        raise ProgressError("剧集不存在")
    if episode["status"] != "ready":
        raise ProgressError("剧集尚未处理完成，暂时不能记录进度")
    return episode


def record_progress(conn, episode_id: int, position, ended: bool = False) -> dict:
    episode = _require_ready_episode(conn, episode_id)
    if isinstance(position, bool):
        raise ProgressError("播放位置无效")
    try:
        pos = float(position)
    except (TypeError, ValueError):
        raise ProgressError("播放位置无效")
    if not math.isfinite(pos) or pos < 0:
        raise ProgressError("播放位置无效")
    duration = float(episode["duration_seconds"] or 0)
    if duration > 0:
        pos = min(pos, duration)
    now = now_iso()

    with transaction(conn):
        row = conn.execute("SELECT * FROM progress WHERE episode_id = ?", (episode_id,)).fetchone()
        old = _progress_dict(row)
        max_position = max(old["max_position_seconds"], pos)
        completed = old["completed"]
        completed_at = old["completed_at"]
        skipped = old["skipped"]
        skipped_at = old["skipped_at"]

        if not completed and duration > 0:
            reached_ratio = max_position >= duration * COMPLETE_RATIO
            near_end = (
                bool(ended)
                and max_position >= duration * NEAR_END_MIN_RATIO
                and (duration - max_position) <= NEAR_END_SECONDS
            )
            if reached_ratio or near_end:
                completed = True
                completed_at = now
                skipped = False
                skipped_at = None

        conn.execute(
            """
            INSERT INTO progress (
                episode_id, position_seconds, max_position_seconds, completed, completed_at,
                skipped, skipped_at, last_watched_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(episode_id) DO UPDATE SET
                position_seconds = excluded.position_seconds,
                max_position_seconds = excluded.max_position_seconds,
                completed = excluded.completed,
                completed_at = excluded.completed_at,
                skipped = excluded.skipped,
                skipped_at = excluded.skipped_at,
                last_watched_at = excluded.last_watched_at,
                updated_at = excluded.updated_at
            """,
            (
                episode_id,
                pos,
                max_position,
                int(completed),
                completed_at,
                int(skipped),
                skipped_at,
                now,
                now,
            ),
        )
    return get_progress(conn, episode_id)


def set_completed(conn, episode_id: int, completed: bool) -> dict:
    episode = _require_ready_episode(conn, episode_id)
    now = now_iso()
    with transaction(conn):
        old = _progress_dict(
            conn.execute("SELECT * FROM progress WHERE episode_id = ?", (episode_id,)).fetchone()
        )
        if completed:
            duration = float(episode["duration_seconds"] or 0)
            conn.execute(
                """
                INSERT INTO progress (
                    episode_id, position_seconds, max_position_seconds, completed, completed_at,
                    skipped, skipped_at, last_watched_at, updated_at
                ) VALUES (?, ?, ?, 1, ?, 0, NULL, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    position_seconds = excluded.position_seconds,
                    max_position_seconds = excluded.max_position_seconds,
                    completed = 1,
                    completed_at = excluded.completed_at,
                    skipped = 0,
                    skipped_at = NULL,
                    last_watched_at = excluded.last_watched_at,
                    updated_at = excluded.updated_at
                """,
                (episode_id, duration, duration, old["completed_at"] or now, old["last_watched_at"] or now, now),
            )
        else:
            conn.execute(
                """
                INSERT INTO progress (
                    episode_id, position_seconds, max_position_seconds, completed, completed_at,
                    skipped, skipped_at, last_watched_at, updated_at
                ) VALUES (?, 0, 0, 0, NULL, 0, NULL, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    position_seconds = 0,
                    max_position_seconds = 0,
                    completed = 0,
                    completed_at = NULL,
                    skipped = 0,
                    skipped_at = NULL,
                    updated_at = excluded.updated_at
                """,
                (episode_id, old["last_watched_at"], now),
            )
    return get_progress(conn, episode_id)


def set_skipped(conn, episode_id: int, skipped: bool) -> dict:
    _require_ready_episode(conn, episode_id)
    now = now_iso()
    with transaction(conn):
        old = _progress_dict(
            conn.execute("SELECT * FROM progress WHERE episode_id = ?", (episode_id,)).fetchone()
        )
        if skipped and old["completed"]:
            raise ProgressError("已完成的剧集无需跳过；如需重学，请先取消完成标记")
        conn.execute(
            """
            INSERT INTO progress (
                episode_id, position_seconds, max_position_seconds, completed, completed_at,
                skipped, skipped_at, last_watched_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(episode_id) DO UPDATE SET
                skipped = excluded.skipped,
                skipped_at = excluded.skipped_at,
                updated_at = excluded.updated_at
            """,
            (
                episode_id,
                old["position_seconds"],
                old["max_position_seconds"],
                int(old["completed"]),
                old["completed_at"],
                int(bool(skipped)),
                now if skipped else None,
                old["last_watched_at"],
                now,
            ),
        )
    return get_progress(conn, episode_id)
