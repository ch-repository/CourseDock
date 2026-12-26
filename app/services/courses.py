from __future__ import annotations

import json
import secrets
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from ..db import transaction
from ..timeutil import now_iso, parse_iso, utcnow

PALETTE_SIZE = 6


def course_tone(course_id: int) -> int:
    return (int(course_id) - 1) % PALETTE_SIZE


def _episode_select(only_ready: bool = False) -> str:
    ready_clause = "AND e.status = 'ready'" if only_ready else ""
    return f"""
        SELECT e.*,
               COALESCE(p.position_seconds, 0) AS position_seconds,
               COALESCE(p.max_position_seconds, 0) AS max_position_seconds,
               COALESCE(p.completed, 0) AS completed,
               p.completed_at AS completed_at,
               COALESCE(p.skipped, 0) AS skipped,
               p.skipped_at AS skipped_at,
               p.last_watched_at AS last_watched_at
        FROM episodes e
        LEFT JOIN progress p ON p.episode_id = e.id
        WHERE e.course_id = ? {ready_clause}
        ORDER BY e.position ASC, e.id ASC
    """


def get_course(conn, course_id: int):
    return conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()


def ready_episodes(conn, course_id: int) -> list:
    return conn.execute(_episode_select(only_ready=True), (course_id,)).fetchall()


def all_episodes(conn, course_id: int) -> list:
    return conn.execute(_episode_select(only_ready=False), (course_id,)).fetchall()


def get_episode(conn, episode_id: int):
    row = conn.execute(
        """
        SELECT e.*,
               COALESCE(p.position_seconds, 0) AS position_seconds,
               COALESCE(p.max_position_seconds, 0) AS max_position_seconds,
               COALESCE(p.completed, 0) AS completed,
               p.completed_at AS completed_at,
               COALESCE(p.skipped, 0) AS skipped,
               p.skipped_at AS skipped_at,
               p.last_watched_at AS last_watched_at
        FROM episodes e
        LEFT JOIN progress p ON p.episode_id = e.id
        WHERE e.id = ?
        """,
        (episode_id,),
    ).fetchone()
    return row


def summarize_episodes(rows) -> dict:
    ready = [r for r in rows if r["status"] == "ready"]
    completed_count = sum(1 for r in ready if r["completed"])
    skipped_count = sum(1 for r in ready if r["skipped"] and not r["completed"])
    total_duration = sum(float(r["duration_seconds"] or 0) for r in ready)

    weighted_sum = 0.0
    weighted_den = 0.0
    watched_seconds = 0.0
    for row in ready:
        duration = float(row["duration_seconds"] or 0)
        if duration <= 0:
            continue
        weighted_den += duration
        watched_seconds += min(float(row["max_position_seconds"] or 0), duration)
        if row["completed"]:
            weighted_sum += duration
        else:
            weighted_sum += min(max(float(row["max_position_seconds"] or 0) / duration, 0.0), 1.0) * duration

    if ready and completed_count == len(ready):
        fraction = 1.0
    elif weighted_den > 0:
        fraction = min(max(weighted_sum / weighted_den, 0.0), 1.0)
    else:
        fraction = 0.0
    if ready and completed_count == len(ready):
        percent = 100
    else:
        percent = min(99, int(round(fraction * 100)))

    first_unfinished_id = None
    current_index = None
    for idx, row in enumerate(ready, start=1):
        if not row["completed"] and not row["skipped"]:
            first_unfinished_id = row["id"]
            current_index = idx
            break

    last_watched_id = None
    last_watched_ts = None
    for row in ready:
        ts = row["last_watched_at"]
        if ts and (last_watched_ts is None or parse_iso(ts) > parse_iso(last_watched_ts)):
            last_watched_ts = ts
            last_watched_id = row["id"]

    resume_id = None
    if last_watched_id is not None:
        last_row = next(r for r in ready if r["id"] == last_watched_id)
        if (
            not last_row["completed"]
            and not last_row["skipped"]
            and float(last_row["position_seconds"] or 0) > 0
        ):
            resume_id = last_watched_id
    if resume_id is None:
        resume_id = first_unfinished_id
    if resume_id is None:
        for row in ready:
            if not row["completed"]:
                resume_id = row["id"]
                break
    if resume_id is None and ready:
        resume_id = last_watched_id or ready[0]["id"]

    return {
        "ready_count": len(ready),
        "total_episode_count": len(rows),
        "processing_count": sum(1 for r in rows if r["status"] in ("uploading", "queued", "processing")),
        "failed_count": sum(1 for r in rows if r["status"] == "failed"),
        "completed_count": completed_count,
        "skipped_count": skipped_count,
        "total_duration": total_duration,
        "watched_seconds": watched_seconds,
        "fraction": fraction,
        "percent": percent,
        "first_unfinished_id": first_unfinished_id,
        "current_index": current_index,
        "resume_episode_id": resume_id,
        "last_watched_id": last_watched_id,
        "last_watched_at": last_watched_ts,
        "all_completed": bool(ready) and completed_count == len(ready),
    }


def course_progress(conn, course_id: int) -> dict:
    return summarize_episodes(all_episodes(conn, course_id))


def course_detail(conn, course_id: int) -> dict | None:
    course = get_course(conn, course_id)
    if course is None:
        return None
    ready = ready_episodes(conn, course_id)
    all_rows = all_episodes(conn, course_id)
    summary = summarize_episodes(all_rows)
    episodes = []
    index = 0
    for row in ready:
        index += 1
        duration = float(row["duration_seconds"] or 0)
        max_pos = float(row["max_position_seconds"] or 0)
        if row["completed"]:
            ratio = 1.0
        elif duration > 0:
            ratio = min(max_pos / duration, 1.0)
        else:
            ratio = 0.0
        episodes.append(
            {
                "id": row["id"],
                "index": index,
                "title": row["title"],
                "description": row["description"] or "",
                "duration": duration,
                "position": float(row["position_seconds"] or 0),
                "max_position": max_pos,
                "completed": bool(row["completed"]),
                "completed_at": row["completed_at"],
                "skipped": bool(row["skipped"]) and not bool(row["completed"]),
                "skipped_at": row["skipped_at"],
                "last_watched_at": row["last_watched_at"],
                "ratio": ratio,
                "width": row["width"],
                "height": row["height"],
                "video_url": f"/media/videos/{row['id']}",
                "poster_url": f"/media/posters/{row['id']}" if row["poster_path"] else None,
            }
        )
    cover_episode_id = None
    for row in ready:
        if row["poster_path"]:
            cover_episode_id = row["id"]
            break
    if cover_episode_id is None and ready:
        cover_episode_id = ready[0]["id"]
    return {
        "course": course,
        "summary": summary,
        "episodes": episodes,
        "cover_episode_id": cover_episode_id,
        "cover_url": _cover_url(course, cover_episode_id),
    }


def _cover_url(course, cover_episode_id: int | None) -> str | None:
    if course["cover_path"] and course["cover_updated_at"]:
        stamp = int(parse_iso(course["cover_updated_at"]).timestamp())
        return f"/media/covers/{course['id']}?v={stamp}"
    if cover_episode_id:
        return f"/media/posters/{cover_episode_id}"
    return None


def course_cards(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM courses ORDER BY updated_at DESC, id DESC").fetchall()
    cards = []
    for course in rows:
        detail = course_detail(conn, course["id"])
        if detail is None:
            continue
        plan = conn.execute(
            "SELECT * FROM plans WHERE course_id = ? AND status IN ('active','paused') ORDER BY id DESC LIMIT 1",
            (course["id"],),
        ).fetchone()
        cards.append(
            {
                "course": course,
                "summary": detail["summary"],
                "cover_url": detail["cover_url"],
                "tone": course_tone(course["id"]),
                "plan": plan,
                "episodes": detail["episodes"],
            }
        )
    return cards


def _clean_title(title: str, field: str = "标题", max_len: int = 200) -> str:
    value = (title or "").strip()
    if not value:
        raise ValueError(f"{field}不能为空")
    if len(value) > max_len:
        raise ValueError(f"{field}不能超过 {max_len} 个字符")
    return value


def create_course(
    conn,
    title: str,
    description: str = "",
    source_platform: str | None = None,
    source_series_id: str | None = None,
) -> int:
    title = _clean_title(title, "课程名称")
    description = (description or "").strip()[:5000]
    now = now_iso()
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO courses (title, description, source_platform, source_series_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (title, description, source_platform, source_series_id, now, now),
        )
        return int(cur.lastrowid)


def ensure_course_for_source(
    conn, platform: str, series_id: str, title: str, description: str = ""
) -> tuple[int, bool]:
    existing = conn.execute(
        "SELECT id FROM courses WHERE source_platform = ? AND source_series_id = ?",
        (platform, series_id),
    ).fetchone()
    if existing:
        return int(existing["id"]), False
    title = _clean_title(title or "未命名课程", "课程名称")
    now = now_iso()
    try:
        with transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO courses (title, description, source_platform, source_series_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (title, (description or "").strip()[:5000], platform, series_id, now, now),
            )
            return int(cur.lastrowid), True
    except Exception:
        existing = conn.execute(
            "SELECT id FROM courses WHERE source_platform = ? AND source_series_id = ?",
            (platform, series_id),
        ).fetchone()
        if existing:
            return int(existing["id"]), False
        raise


def update_course(conn, course_id: int, title: str, description: str) -> None:
    title = _clean_title(title, "课程名称")
    description = (description or "").strip()[:5000]
    with transaction(conn):
        conn.execute(
            "UPDATE courses SET title = ?, description = ?, updated_at = ? WHERE id = ?",
            (title, description, now_iso(), course_id),
        )


def touch_course(conn, course_id: int) -> None:
    conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (now_iso(), course_id))


def next_position(conn, course_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(position), 0) AS max_pos FROM episodes WHERE course_id = ?",
        (course_id,),
    ).fetchone()
    return int(row["max_pos"]) + 1000


def ready_remaining_episodes(conn, course_id: int) -> list:
    return conn.execute(
        """
        SELECT e.*
        FROM episodes e
        LEFT JOIN progress p ON p.episode_id = e.id
        WHERE e.course_id = ?
          AND e.status = 'ready'
          AND COALESCE(p.completed, 0) = 0
          AND COALESCE(p.skipped, 0) = 0
        ORDER BY e.position ASC, e.id ASC
        """,
        (course_id,),
    ).fetchall()


def update_episode_meta(conn, episode_id: int, title: str, description: str = "") -> None:
    title = _clean_title(title, "剧集标题")
    description = (description or "").strip()[:5000]
    with transaction(conn):
        conn.execute(
            "UPDATE episodes SET title = ?, description = ?, updated_at = ? WHERE id = ?",
            (title, description, now_iso(), episode_id),
        )


def reorder_episodes(conn, course_id: int, ordered_ids: list[int]) -> None:
    existing = [int(r["id"]) for r in conn.execute("SELECT id FROM episodes WHERE course_id = ?", (course_id,))]
    if sorted(existing) != sorted(ordered_ids) or len(set(ordered_ids)) != len(ordered_ids):
        raise ValueError("排序列表与课程剧集不一致")
    now = now_iso()
    with transaction(conn):
        for index, episode_id in enumerate(ordered_ids, start=1):
            conn.execute(
                "UPDATE episodes SET position = ?, updated_at = ? WHERE id = ? AND course_id = ?",
                (index * 1000, now, episode_id, course_id),
            )
        conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (now, course_id))


def _trash_target(media_dir: Path, label: str) -> Path:
    stamp = utcnow().strftime("%Y%m%d%H%M%S")
    return media_dir / "trash" / f"{stamp}-{label}-{secrets.token_hex(3)}"


def _move_into_trash(media_dir: Path, source: Path, label: str) -> None:
    if not source.exists():
        return
    target_dir = _trash_target(media_dir, label)
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target_dir / source.name))


def delete_episode(conn, media_dir: Path, episode_id: int) -> int | None:
    row = conn.execute("SELECT id, course_id, media_path, poster_path FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if row is None:
        return None
    course_id = int(row["course_id"])
    if row["media_path"]:
        media_file = media_dir / row["media_path"]
        if media_file.exists():
            _move_into_trash(media_dir, media_file.parent, f"episode-{episode_id}")
    if row["poster_path"]:
        _move_into_trash(media_dir, media_dir / row["poster_path"], f"poster-{episode_id}")
    with transaction(conn):
        conn.execute("DELETE FROM jobs WHERE episode_id = ?", (episode_id,))
        conn.execute("DELETE FROM episodes WHERE id = ?", (episode_id,))
        conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (now_iso(), course_id))
    return course_id


def delete_course(conn, media_dir: Path, uploads_dir: Path, course_id: int) -> bool:
    course = get_course(conn, course_id)
    if course is None:
        return False
    episode_ids = [int(r["id"]) for r in conn.execute("SELECT id FROM episodes WHERE course_id = ?", (course_id,))]
    session_ids = [r["id"] for r in conn.execute("SELECT id FROM upload_sessions WHERE course_id = ?", (course_id,))]
    ready_dir = media_dir / "ready" / str(course_id)
    if ready_dir.exists():
        _move_into_trash(media_dir, ready_dir, f"course-{course_id}")
    for episode_id in episode_ids:
        poster = media_dir / "posters" / f"{episode_id}.jpg"
        if poster.exists():
            _move_into_trash(media_dir, poster, f"poster-{episode_id}")
    if course["cover_path"]:
        cover = media_dir / course["cover_path"]
        if cover.exists():
            _move_into_trash(media_dir, cover, f"cover-{course_id}")
    with transaction(conn):
        conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
    for session_id in session_ids:
        shutil.rmtree(uploads_dir / session_id, ignore_errors=True)
    return True


def purge_trash(media_dir: Path, retention_days: int) -> int:
    trash_root = media_dir / "trash"
    if not trash_root.exists():
        return 0
    cutoff = datetime.now().timestamp() - max(retention_days, 0) * 86400
    removed = 0
    for entry in trash_root.iterdir():
        try:
            if entry.stat().st_mtime < cutoff:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def parse_episode_ids(raw: str | None) -> list[int]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [int(x) for x in data]
    except (ValueError, TypeError):
        return []
