from __future__ import annotations

from pathlib import Path

from flask import Blueprint, g, jsonify, request

from ..db import get_db
from ..security import generate_upload_token, hash_token
from ..services import clockin as clockin_service, courses, jobs, progress as progress_service, reminders, uploads
from ..timeutil import local_today, now_iso
from . import api_error, get_cfg, login_required

bp = Blueprint("api", __name__)


def _json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _bearer_token() -> str | None:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        return token or None
    return None


def _upload_auth(require_token: bool = False, allow_session: bool = True):
    conn = get_db()
    token = _bearer_token()
    if token:
        row = conn.execute(
            "SELECT * FROM upload_tokens WHERE token_hash = ? AND revoked_at IS NULL", (hash_token(token),)
        ).fetchone()
        if row is None:
            return None, api_error("上传 Token 无效或已撤销", 401)
        conn.execute("UPDATE upload_tokens SET last_used_at = ? WHERE id = ?", (now_iso(), row["id"]))
        return {"kind": "token", "token_id": row["id"]}, None
    if require_token:
        return None, api_error("该接口需要使用上传 Token（Authorization: Bearer ...）", 401)
    if allow_session and g.get("user") is not None:
        return {"kind": "session"}, None
    return None, api_error("请先登录或提供上传 Token", 401)


def _summary(conn, course_id: int) -> dict:
    return courses.course_progress(conn, course_id)


# ---------------------------------------------------------------- import API


@bp.post("/api/import/resolve-course")
def import_resolve_course():
    _auth, error = _upload_auth(require_token=True, allow_session=False)
    if error:
        return error
    data = _json_body()
    series_key = str(data.get("series_key") or "").strip()
    title = str(data.get("title") or "").strip()
    description = str(data.get("description") or "").strip()
    if not uploads.UPLOAD_KEY_RE.fullmatch(series_key):
        return api_error("series_key 无效（仅允许字母、数字、下划线、点、冒号、短横线）")
    if not title:
        return api_error("缺少课程标题 title")
    conn = get_db()
    try:
        course_id, created = courses.ensure_course_for_source(conn, "bilibili", series_key, title, description)
    except ValueError as exc:
        return api_error(str(exc))
    row = courses.get_course(conn, course_id)
    return jsonify({"ok": True, "course_id": course_id, "created": created, "title": row["title"]})


# ---------------------------------------------------------------- upload sessions


@bp.post("/api/upload-sessions")
def upload_session_create():
    _auth, error = _upload_auth(allow_session=True)
    if error:
        return error
    data = _json_body()
    try:
        course_id = int(data.get("course_id"))
    except (TypeError, ValueError):
        return api_error("缺少有效的 course_id")
    source = data.get("source") if isinstance(data.get("source"), dict) else {}
    conn = get_db()
    cfg = get_cfg()
    try:
        payload = uploads.create_upload_session(
            conn,
            cfg,
            course_id=course_id,
            upload_key=str(data.get("upload_key") or ""),
            filename=str(data.get("filename") or ""),
            total_size=data.get("size"),
            title=data.get("title"),
            description=data.get("description") or "",
            source=source,
            sha256=data.get("sha256"),
        )
    except uploads.UploadError as exc:
        return api_error(exc.message, exc.status_code)
    return jsonify({"ok": True, **payload})


@bp.get("/api/upload-sessions/<session_id>")
def upload_session_get(session_id: str):
    _auth, error = _upload_auth(allow_session=True)
    if error:
        return error
    conn = get_db()
    cfg = get_cfg()
    session = uploads.get_session(conn, session_id)
    if session is None:
        return api_error("上传会话不存在", 404)
    return jsonify({"ok": True, **uploads.session_payload(conn, cfg, session)})


@bp.put("/api/upload-sessions/<session_id>/chunks/<int:index>")
def upload_chunk(session_id: str, index: int):
    _auth, error = _upload_auth(allow_session=True)
    if error:
        return error
    data = request.get_data(cache=False)
    conn = get_db()
    cfg = get_cfg()
    try:
        result = uploads.save_chunk(conn, cfg, session_id, index, data)
    except uploads.UploadError as exc:
        return api_error(exc.message, exc.status_code)
    return jsonify({"ok": True, **result})


@bp.post("/api/upload-sessions/<session_id>/complete")
def upload_complete(session_id: str):
    _auth, error = _upload_auth(allow_session=True)
    if error:
        return error
    conn = get_db()
    cfg = get_cfg()
    try:
        payload = uploads.complete_upload(conn, cfg, session_id)
    except uploads.UploadError as exc:
        return api_error(exc.message, exc.status_code)
    except OSError as exc:
        return api_error(f"合并上传文件失败：{exc.__class__.__name__}", 500)
    return jsonify({"ok": True, **payload})


@bp.delete("/api/upload-sessions/<session_id>")
def upload_cancel(session_id: str):
    _auth, error = _upload_auth(allow_session=True)
    if error:
        return error
    conn = get_db()
    cfg = get_cfg()
    try:
        payload = uploads.cancel_upload(conn, cfg, session_id)
    except uploads.UploadError as exc:
        return api_error(exc.message, exc.status_code)
    return jsonify({"ok": True, **payload})


@bp.get("/api/courses/<int:course_id>/upload-sessions")
@login_required
def course_upload_sessions(course_id: int):
    conn = get_db()
    cfg = get_cfg()
    if courses.get_course(conn, course_id) is None:
        return api_error("课程不存在", 404)
    rows = uploads.list_active_sessions(conn, course_id)
    payloads = [uploads.session_payload(conn, cfg, row) for row in rows]
    return jsonify({"ok": True, "sessions": payloads})


@bp.get("/api/courses/<int:course_id>/manage-state")
@login_required
def manage_state(course_id: int):
    conn = get_db()
    if courses.get_course(conn, course_id) is None:
        return api_error("课程不存在", 404)
    rows = courses.all_episodes(conn, course_id)
    episodes = [
        {
            "id": r["id"],
            "status": r["status"],
            "status_message": r["status_message"],
            "title": r["title"],
            "duration": float(r["duration_seconds"] or 0),
            "width": r["width"],
            "height": r["height"],
            "file_size": r["file_size"],
        }
        for r in rows
    ]
    summary = _summary(conn, course_id)
    return jsonify({"ok": True, "episodes": episodes, "summary": summary})


# ---------------------------------------------------------------- episodes & progress


def _get_episode_or_error(conn, episode_id: int):
    episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if episode is None:
        return None, api_error("剧集不存在", 404)
    return episode, None


@bp.post("/api/episodes/<int:episode_id>/progress")
@login_required
def episode_progress(episode_id: int):
    conn = get_db()
    episode, error = _get_episode_or_error(conn, episode_id)
    if error:
        return error
    data = _json_body()
    if "position" not in data:
        return api_error("缺少播放位置 position")
    if isinstance(data.get("position"), bool):
        return api_error("播放位置无效")
    before = progress_service.get_progress(conn, episode_id)
    try:
        watched = progress_service.parse_watch_seconds(data.get("watched"))
        updated = progress_service.record_progress(
            conn, episode_id, data.get("position"), ended=bool(data.get("ended"))
        )
    except progress_service.ProgressError as exc:
        return api_error(str(exc), 400)
    if watched > 0:
        progress_service.add_watch_seconds(
            conn, g.user["id"], local_today(get_cfg().TIMEZONE), watched
        )
    summary = _summary(conn, episode["course_id"])
    return jsonify(
        {
            "ok": True,
            "progress": updated,
            "just_completed": bool(updated["completed"] and not before["completed"]),
            "summary": summary,
        }
    )


@bp.post("/api/episodes/<int:episode_id>/complete")
@login_required
def episode_complete(episode_id: int):
    conn = get_db()
    episode, error = _get_episode_or_error(conn, episode_id)
    if error:
        return error
    data = _json_body()
    completed = bool(data.get("completed", True))
    try:
        updated = progress_service.set_completed(conn, episode_id, completed)
    except progress_service.ProgressError as exc:
        return api_error(str(exc), 400)
    return jsonify(
        {"ok": True, "progress": updated, "summary": _summary(conn, episode["course_id"])}
    )


@bp.post("/api/episodes/<int:episode_id>/skip")
@login_required
def episode_skip(episode_id: int):
    conn = get_db()
    episode, error = _get_episode_or_error(conn, episode_id)
    if error:
        return error
    data = _json_body()
    skipped = bool(data.get("skipped", True))
    try:
        updated = progress_service.set_skipped(conn, episode_id, skipped)
    except progress_service.ProgressError as exc:
        return api_error(str(exc), 400)
    return jsonify(
        {"ok": True, "progress": updated, "summary": _summary(conn, episode["course_id"])}
    )


@bp.post("/api/episodes/<int:episode_id>/edit")
@login_required
def episode_edit(episode_id: int):
    conn = get_db()
    _episode, error = _get_episode_or_error(conn, episode_id)
    if error:
        return error
    data = _json_body()
    try:
        courses.update_episode_meta(conn, episode_id, str(data.get("title") or ""), str(data.get("description") or ""))
    except ValueError as exc:
        return api_error(str(exc), 400)
    row = courses.get_episode(conn, episode_id)
    return jsonify({"ok": True, "episode": {"id": row["id"], "title": row["title"], "description": row["description"] or ""}})


@bp.post("/api/episodes/<int:episode_id>/retry")
@login_required
def episode_retry(episode_id: int):
    conn = get_db()
    episode, error = _get_episode_or_error(conn, episode_id)
    if error:
        return error
    if episode["status"] != "failed":
        return api_error("只有处理失败的剧集可以重试", 409)
    if not jobs.retry_failed_job(conn, episode_id):
        return api_error("找不到可重试的处理任务，请删除后重新上传", 409)
    return jsonify({"ok": True, "status": "queued"})


@bp.post("/api/episodes/<int:episode_id>/delete")
@login_required
def episode_delete(episode_id: int):
    cfg = get_cfg()
    conn = get_db()
    course_id = courses.delete_episode(conn, Path(cfg.MEDIA_DIR), episode_id)
    if course_id is None:
        return api_error("剧集不存在", 404)
    return jsonify({"ok": True, "course_id": course_id})


@bp.post("/api/courses/<int:course_id>/episodes/reorder")
@login_required
def episodes_reorder(course_id: int):
    conn = get_db()
    if courses.get_course(conn, course_id) is None:
        return api_error("课程不存在", 404)
    data = _json_body()
    raw_ids = data.get("episode_ids")
    if not isinstance(raw_ids, list):
        return api_error("episode_ids 必须是数组")
    ordered_ids = []
    for item in raw_ids:
        if isinstance(item, bool):
            return api_error("episode_ids 只能包含整数")
        try:
            ordered_ids.append(int(item))
        except (TypeError, ValueError):
            return api_error("episode_ids 只能包含整数")
    try:
        courses.reorder_episodes(conn, course_id, ordered_ids)
    except ValueError as exc:
        return api_error(str(exc), 400)
    return jsonify({"ok": True, "summary": _summary(conn, course_id)})


# ---------------------------------------------------------------- tokens & reminders


@bp.post("/api/tokens")
@login_required
def token_create():
    data = _json_body()
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 60:
        return api_error("请填写 Token 名称（不超过 60 个字符）")
    token, prefix, token_hash = generate_upload_token()
    now = now_iso()
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO upload_tokens (name, token_prefix, token_hash, created_at) VALUES (?, ?, ?, ?)",
        (name, prefix, token_hash, now),
    )
    return jsonify(
        {
            "ok": True,
            "token": token,
            "token_info": {"id": cur.lastrowid, "name": name, "prefix": prefix, "created_at": now},
        }
    )


@bp.post("/api/tokens/<int:token_id>/revoke")
@login_required
def token_revoke(token_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM upload_tokens WHERE id = ?", (token_id,)).fetchone()
    if row is None:
        return api_error("上传 Token 不存在", 404)
    if row["revoked_at"] is None:
        conn.execute("UPDATE upload_tokens SET revoked_at = ? WHERE id = ?", (now_iso(), token_id))
    return jsonify({"ok": True})


@bp.post("/api/reminders/test")
@login_required
def reminder_test():
    cfg = get_cfg()
    conn = get_db()
    if not reminders.feishu_configured(cfg):
        return api_error("尚未配置飞书 Webhook（FEISHU_WEBHOOK_URL），请先在服务器 .env 中配置并重启服务", 400)
    today = local_today(cfg.TIMEZONE)
    ok, error = reminders.send_test_reminder(conn, cfg, today)
    if not ok:
        return api_error(error or "发送测试提醒失败", 502)
    return jsonify({"ok": True, "message": "测试消息已发送，请到飞书群查看。"})


@bp.post("/api/clockin")
@login_required
def clock_in():
    try:
        clockin_service.clock_in()
    except clockin_service.ClockInError as exc:
        return api_error(str(exc), 502)
    return jsonify({"ok": True, "message": "打卡成功"})
