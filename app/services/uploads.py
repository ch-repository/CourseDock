from __future__ import annotations

import hashlib
import math
import os
import re
import secrets
import shutil
import uuid
from datetime import timedelta
from pathlib import Path

from ..db import transaction
from ..timeutil import now_iso, parse_iso, utcnow
from . import courses, jobs

UPLOAD_KEY_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,160}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class UploadError(Exception):
    def __init__(self, message: str, status_code: int = 400, keep_chunks: bool = False):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.keep_chunks = keep_chunks


def sanitize_filename(filename: str) -> str:
    raw = (filename or "").replace("\\", "/")
    name = Path(raw).name
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f").strip()
    if not name:
        raise UploadError("文件名无效")
    if len(name) > 200:
        stem, dot, ext = name.rpartition(".")
        if dot:
            name = stem[: 200 - len(ext) - 1] + "." + ext
        else:
            name = name[:200]
    return name


def split_ext(filename: str) -> tuple[str, str]:
    name = sanitize_filename(filename)
    if "." not in name:
        raise UploadError("文件缺少扩展名")
    stem, ext = name.rsplit(".", 1)
    stem = stem.strip() or "video"
    return stem, ext.lower()


def _session_dir(config, session_id: str) -> Path:
    return Path(config.UPLOADS_DIR) / session_id


def _chunks_dir(config, session_id: str) -> Path:
    return _session_dir(config, session_id) / "chunks"


def expected_chunk_size(total_size: int, chunk_size: int, total_chunks: int, index: int) -> int:
    if index < total_chunks - 1:
        return chunk_size
    return total_size - chunk_size * (total_chunks - 1)


def received_chunks(config, session) -> list[int]:
    chunks_dir = _chunks_dir(config, session["id"])
    if not chunks_dir.exists():
        return []
    received = []
    for index in range(session["total_chunks"]):
        path = chunks_dir / f"{index:06d}.part"
        if path.exists():
            try:
                if path.stat().st_size == expected_chunk_size(
                    session["total_size"], session["chunk_size"], session["total_chunks"], index
                ):
                    received.append(index)
            except OSError:
                continue
    return received


def _episode_brief(conn, episode_id: int | None) -> dict | None:
    if not episode_id:
        return None
    row = conn.execute(
        "SELECT id, course_id, title, status, status_message FROM episodes WHERE id = ?", (episode_id,)
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "course_id": row["course_id"],
        "title": row["title"],
        "status": row["status"],
        "status_message": row["status_message"],
    }


def session_payload(conn, config, session, extra: dict | None = None) -> dict:
    received = received_chunks(config, session) if session["status"] in ("uploading", "assembling") else []
    payload = {
        "id": session["id"],
        "course_id": session["course_id"],
        "episode_id": session["episode_id"],
        "upload_key": session["upload_key"],
        "filename": session["filename"],
        "total_size": session["total_size"],
        "chunk_size": session["chunk_size"],
        "total_chunks": session["total_chunks"],
        "received_chunks": received,
        "status": session["status"],
        "sha256": session["sha256"],
        "episode": _episode_brief(conn, session["episode_id"]),
    }
    if extra:
        payload.update(extra)
    return payload


def get_session(conn, session_id: str):
    return conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (session_id,)).fetchone()


def _recover_stale_assembling(conn, config, session) -> None:
    if session["status"] != "assembling":
        return
    updated = parse_iso(session["updated_at"])
    if updated and utcnow() - updated < timedelta(minutes=10):
        return
    session_dir = _session_dir(config, session["id"])
    for entry in session_dir.glob("assembling-*"):
        entry.unlink(missing_ok=True)
    with transaction(conn):
        conn.execute(
            "UPDATE upload_sessions SET status = 'uploading', updated_at = ? WHERE id = ? AND status = 'assembling'",
            (now_iso(), session["id"]),
        )


def create_upload_session(
    conn,
    config,
    course_id: int,
    upload_key: str,
    filename: str,
    total_size: int,
    title: str | None = None,
    description: str = "",
    source: dict | None = None,
    sha256: str | None = None,
) -> dict:
    upload_key = (upload_key or "").strip()
    if not UPLOAD_KEY_RE.fullmatch(upload_key):
        raise UploadError("upload_key 只能包含字母、数字、下划线、点、冒号或短横线，长度 1–160")

    filename = sanitize_filename(filename)
    stem, ext = split_ext(filename)
    if ext not in config.ALLOWED_VIDEO_EXTS:
        raise UploadError(f"不支持的视频格式 .{ext}，支持：{', '.join(config.ALLOWED_VIDEO_EXTS)}")

    try:
        total_size = int(total_size)
    except (TypeError, ValueError):
        raise UploadError("文件大小无效")
    if total_size <= 0:
        raise UploadError("文件大小必须大于 0")
    if total_size > config.MAX_UPLOAD_BYTES:
        raise UploadError("文件超过服务器允许的最大上传大小")

    if sha256:
        sha256 = sha256.strip().lower()
        if not SHA256_RE.fullmatch(sha256):
            raise UploadError("sha256 格式无效")
    else:
        sha256 = None

    title_clean = (title or stem).strip()[:200]
    if not title_clean:
        title_clean = stem[:200]
    description_clean = (description or "").strip()[:5000]

    source = source or {}
    bvid = (source.get("bvid") or "").strip() or None
    cid = (source.get("cid") or "").strip() or None
    if bvid and not cid or cid and not bvid:
        raise UploadError("source.bvid 与 source.cid 必须同时提供")
    if bvid and (len(bvid) > 64 or len(cid) > 64):
        raise UploadError("source.bvid 或 source.cid 过长")
    try:
        source_part = int(source["part"]) if source.get("part") is not None else None
    except (TypeError, ValueError):
        raise UploadError("source.part 无效")
    try:
        source_order = int(source["order"]) if source.get("order") is not None else None
    except (TypeError, ValueError):
        raise UploadError("source.order 无效")

    course = courses.get_course(conn, course_id)
    if course is None:
        raise UploadError("目标课程不存在", 404)

    chunk_size = int(config.UPLOAD_CHUNK_SIZE)
    total_chunks = int(math.ceil(total_size / chunk_size))
    now = now_iso()

    pre_existing = conn.execute("SELECT * FROM upload_sessions WHERE upload_key = ?", (upload_key,)).fetchone()
    if pre_existing is not None and pre_existing["status"] == "assembling":
        _recover_stale_assembling(conn, config, pre_existing)

    with transaction(conn):
        existing_session = conn.execute(
            "SELECT * FROM upload_sessions WHERE upload_key = ?", (upload_key,)
        ).fetchone()
        if existing_session is not None:
            episode = (
                conn.execute(
                    "SELECT id FROM episodes WHERE id = ?", (existing_session["episode_id"],)
                ).fetchone()
                if existing_session["episode_id"]
                else None
            )
            if existing_session["status"] == "completed" and episode is not None:
                return session_payload(conn, config, existing_session, {"result": "exists"})
            if existing_session["status"] in ("uploading", "assembling") and episode is not None:
                if existing_session["total_size"] != total_size or existing_session["filename"] != filename:
                    raise UploadError("upload_key 已被另一份文件占用，请更换 upload_key", 409)
                if existing_session["course_id"] != course_id:
                    raise UploadError("upload_key 已用于其他课程的上传", 409)
                return session_payload(conn, config, existing_session, {"result": "resumed"})
            conn.execute("DELETE FROM upload_sessions WHERE id = ?", (existing_session["id"],))
            shutil.rmtree(_session_dir(config, existing_session["id"]), ignore_errors=True)

        if bvid and cid:
            duplicate = conn.execute(
                "SELECT id FROM episodes WHERE course_id = ? AND source_bvid = ? AND source_cid = ?",
                (course_id, bvid, cid),
            ).fetchone()
            if duplicate is not None:
                return {
                    "result": "exists",
                    "id": None,
                    "course_id": course_id,
                    "episode_id": duplicate["id"],
                    "upload_key": upload_key,
                    "filename": filename,
                    "total_size": total_size,
                    "chunk_size": chunk_size,
                    "total_chunks": total_chunks,
                    "received_chunks": [],
                    "sha256": None,
                    "status": "completed",
                    "episode": _episode_brief(conn, duplicate["id"]),
                }

        position = courses.next_position(conn, course_id)
        cur = conn.execute(
            """
            INSERT INTO episodes (
                course_id, title, description, position, source_bvid, source_cid, source_part, source_order,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'uploading', ?, ?)
            """,
            (
                course_id,
                title_clean,
                description_clean,
                position,
                bvid,
                cid,
                source_part,
                source_order,
                now,
                now,
            ),
        )
        episode_id = int(cur.lastrowid)
        session_id = uuid.uuid4().hex
        conn.execute(
            """
            INSERT INTO upload_sessions (
                id, course_id, episode_id, upload_key, filename, ext, total_size, chunk_size, total_chunks,
                status, expected_sha256, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'uploading', ?, ?, ?)
            """,
            (
                session_id,
                course_id,
                episode_id,
                upload_key,
                filename,
                ext,
                total_size,
                chunk_size,
                total_chunks,
                sha256,
                now,
                now,
            ),
        )
        _chunks_dir(config, session_id).mkdir(parents=True, exist_ok=True)
        conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (now, course_id))
        session = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (session_id,)).fetchone()
        return session_payload(conn, config, session, {"result": "created"})


def save_chunk(conn, config, session_id: str, index: int, data: bytes) -> dict:
    session = get_session(conn, session_id)
    if session is None:
        raise UploadError("上传会话不存在", 404)
    if session["status"] == "completed":
        return {"session_id": session_id, "index": index, "status": "completed", "already_complete": True}
    if session["status"] != "uploading":
        raise UploadError("上传会话当前不可写入", 409)
    total_chunks = session["total_chunks"]
    if index < 0 or index >= total_chunks:
        raise UploadError("分块序号超出范围", 400)
    expected = expected_chunk_size(session["total_size"], session["chunk_size"], total_chunks, index)
    if len(data) != expected:
        raise UploadError(f"分块 {index} 大小不正确：期望 {expected} 字节，收到 {len(data)} 字节", 400)
    chunks_dir = _chunks_dir(config, session_id)
    chunks_dir.mkdir(parents=True, exist_ok=True)
    target = chunks_dir / f"{index:06d}.part"
    temp = chunks_dir / f".{index:06d}.{secrets.token_hex(4)}.tmp"
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    conn.execute(
        "UPDATE upload_sessions SET updated_at = ? WHERE id = ? AND status = 'uploading'",
        (now_iso(), session_id),
    )
    return {"session_id": session_id, "index": index, "size": expected, "status": "received"}


def _verify_chunks(config, session) -> None:
    chunks_dir = _chunks_dir(config, session["id"])
    for index in range(session["total_chunks"]):
        path = chunks_dir / f"{index:06d}.part"
        expected = expected_chunk_size(session["total_size"], session["chunk_size"], session["total_chunks"], index)
        if not path.exists():
            raise UploadError(f"缺少分块 {index}，请补传后再完成上传", 409, keep_chunks=True)
        actual = path.stat().st_size
        if actual != expected:
            raise UploadError(f"分块 {index} 大小不正确：期望 {expected}，实际 {actual}", 409, keep_chunks=True)


def _assemble_files(config, session) -> tuple[Path, str]:
    _verify_chunks(config, session)
    session_dir = _session_dir(config, session["id"])
    temp = session_dir / f"assembling-{secrets.token_hex(5)}.tmp"
    final = session_dir / f"source.{session['ext']}"
    digest = hashlib.sha256()
    total = 0
    try:
        with open(temp, "wb") as out:
            for index in range(session["total_chunks"]):
                chunk = _chunks_dir(config, session["id"]) / f"{index:06d}.part"
                with open(chunk, "rb") as handle:
                    while True:
                        block = handle.read(1024 * 1024)
                        if not block:
                            break
                        digest.update(block)
                        out.write(block)
                        total += len(block)
            out.flush()
            os.fsync(out.fileno())
        if total != session["total_size"]:
            raise UploadError(f"合并后大小不一致：声明 {session['total_size']} 字节，实际 {total} 字节", 422)
        checksum = digest.hexdigest()
        os.replace(temp, final)
        return final, checksum
    finally:
        temp.unlink(missing_ok=True)


def _clear_upload_data(config, session_id: str, keep_source: bool = False, keep_chunks: bool = False) -> None:
    session_dir = _session_dir(config, session_id)
    if not keep_chunks:
        shutil.rmtree(_chunks_dir(config, session_id), ignore_errors=True)
    for entry in session_dir.glob("assembling-*.tmp"):
        entry.unlink(missing_ok=True)
    if not keep_source:
        for entry in session_dir.glob("source.*"):
            entry.unlink(missing_ok=True)


def complete_upload(conn, config, session_id: str) -> dict:
    session = get_session(conn, session_id)
    if session is None:
        raise UploadError("上传会话不存在", 404)
    if session["status"] == "completed":
        return session_payload(conn, config, session, {"result": "completed"})
    if session["status"] == "canceled":
        raise UploadError("上传会话已取消", 409)
    if session["status"] == "assembling":
        updated = parse_iso(session["updated_at"])
        if updated and utcnow() - updated < timedelta(minutes=10):
            raise UploadError("文件正在合并校验，请稍后重试", 409)
        _recover_stale_assembling(conn, config, session)
        session = get_session(conn, session_id)

    now = now_iso()
    with transaction(conn):
        claimed = conn.execute(
            "UPDATE upload_sessions SET status = 'assembling', updated_at = ? WHERE id = ? AND status = 'uploading'",
            (now, session_id),
        )
        if claimed.rowcount != 1:
            raise UploadError("上传会话状态已变化，请刷新后重试", 409)
    session = get_session(conn, session_id)

    try:
        _, checksum = _assemble_files(config, session)
        declared = session["expected_sha256"]
        if declared and checksum != declared:
            raise UploadError("文件内容校验失败（SHA-256 不一致），已清空分块，请重新上传", 422)

        finished = now_iso()
        with transaction(conn):
            conn.execute(
                "UPDATE upload_sessions SET status = 'completed', sha256 = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                (checksum, finished, finished, session_id),
            )
            if session["episode_id"]:
                conn.execute(
                    "UPDATE episodes SET status = 'queued', status_message = NULL, file_size = ?, sha256 = ?, updated_at = ? WHERE id = ?",
                    (session["total_size"], checksum, finished, session["episode_id"]),
                )
            jobs.enqueue_job(
                conn,
                "process_episode",
                session["episode_id"],
                {"session_id": session_id, "source": f"{session_id}/source.{session['ext']}"},
            )
            conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (finished, session["course_id"]))
    except UploadError as exc:
        _clear_upload_data(config, session_id, keep_source=False, keep_chunks=exc.keep_chunks)
        with transaction(conn):
            conn.execute(
                "UPDATE upload_sessions SET status = 'uploading', updated_at = ? WHERE id = ? AND status = 'assembling'",
                (now_iso(), session_id),
            )
        raise
    except Exception:
        _clear_upload_data(config, session_id, keep_source=False, keep_chunks=True)
        with transaction(conn):
            conn.execute(
                "UPDATE upload_sessions SET status = 'uploading', updated_at = ? WHERE id = ? AND status = 'assembling'",
                (now_iso(), session_id),
            )
        raise

    shutil.rmtree(_chunks_dir(config, session_id), ignore_errors=True)
    final_session = get_session(conn, session_id)
    return session_payload(conn, config, final_session, {"result": "completed"})


def cancel_upload(conn, config, session_id: str) -> dict:
    session = get_session(conn, session_id)
    if session is None:
        raise UploadError("上传会话不存在", 404)
    if session["status"] == "completed":
        raise UploadError("上传已完成，如需移除请删除对应剧集", 409)
    with transaction(conn):
        current = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (session_id,)).fetchone()
        if current["status"] == "canceled":
            return {"status": "canceled", "id": session_id}
        if current["status"] == "assembling":
            raise UploadError("文件正在合并校验，请稍后再取消", 409)
        episode = (
            conn.execute("SELECT id, status FROM episodes WHERE id = ?", (current["episode_id"],)).fetchone()
            if current["episode_id"]
            else None
        )
        if episode is not None:
            if episode["status"] != "uploading":
                raise UploadError("剧集已进入处理流程，无法取消上传", 409)
            conn.execute("DELETE FROM episodes WHERE id = ?", (episode["id"],))
        conn.execute(
            "UPDATE upload_sessions SET status = 'canceled', updated_at = ? WHERE id = ?",
            (now_iso(), session_id),
        )
    _clear_upload_data(config, session_id, keep_source=False)
    shutil.rmtree(_session_dir(config, session_id), ignore_errors=True)
    return {"status": "canceled", "id": session_id}


def list_active_sessions(conn, course_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT s.* FROM upload_sessions s
        JOIN episodes e ON e.id = s.episode_id
        WHERE s.course_id = ? AND s.status = 'uploading' AND e.status = 'uploading'
        ORDER BY s.created_at ASC
        """,
        (course_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def cleanup_orphan_upload_dirs(conn, config, older_than_hours: int = 24) -> int:
    uploads_dir = Path(config.UPLOADS_DIR)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    cutoff_ts = utcnow().timestamp() - older_than_hours * 3600
    known_ids = {r["id"] for r in conn.execute("SELECT id FROM upload_sessions").fetchall()}
    removed = 0
    for entry in uploads_dir.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        try:
            modified_ts = entry.stat().st_mtime
        except OSError:
            continue
        if modified_ts < cutoff_ts and entry.name not in known_ids:
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed
