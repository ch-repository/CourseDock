from __future__ import annotations

import os
import secrets
from pathlib import Path

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..db import get_db, transaction
from ..services import courses, plans, uploads
from ..timeutil import local_today, now_iso
from . import get_cfg, login_required

bp = Blueprint("courses", __name__)


@bp.post("/courses")
@login_required
def create_course():
    title = request.form.get("title", "")
    description = request.form.get("description", "")
    try:
        course_id = courses.create_course(get_db(), title, description)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.courses_page"))
    flash("课程已创建，接下来可以上传视频。", "success")
    return redirect(url_for("courses.manage_page", course_id=course_id))


@bp.get("/courses/<int:course_id>")
@login_required
def study_page(course_id: int):
    cfg = get_cfg()
    conn = get_db()
    detail = courses.course_detail(conn, course_id)
    if detail is None:
        abort(404)
    today = local_today(cfg.TIMEZONE)
    plan = plans.get_current_plan(conn, course_id)
    plan_info = None
    if plan is not None:
        weekdays = [int(x) for x in plan["weekdays"].split(",") if x]
        plan_info = {
            "id": plan["id"],
            "status": plan["status"],
            "status_label": {"active": "进行中", "paused": "已暂停"}.get(plan["status"], plan["status"]),
            "weekdays_label": plans.weekdays_to_text(weekdays),
            "episodes_per_day": plan["episodes_per_day"],
            "start_date": plan["start_date"],
            "calendar_link": f"/calendar?month={plan['start_date'][:7]}",
            "today": None,
        }
        if plan["status"] == "active" and today.isoformat() >= plan["start_date"]:
            entries = plans.today_entries(conn, today, freeze=True)
            plan_info["today"] = next((e for e in entries if e["plan_id"] == plan["id"]), None)
            plan_info["calendar_link"] = f"/calendar?month={today.year:04d}-{today.month:02d}"

    episodes = detail["episodes"]
    ready_ids = {ep["id"] for ep in episodes}
    initial_id = None
    raw_ep = request.args.get("ep", "")
    if raw_ep.isdigit() and int(raw_ep) in ready_ids:
        initial_id = int(raw_ep)
    if initial_id is None:
        initial_id = detail["summary"]["resume_episode_id"]
    if initial_id is None and episodes:
        initial_id = episodes[0]["id"]

    study_data = {
        "course_id": course_id,
        "course_title": detail["course"]["title"],
        "initial_episode_id": initial_id,
        "episodes": episodes,
        "summary": detail["summary"],
    }
    initial_episode = next((ep for ep in episodes if ep["id"] == initial_id), episodes[0] if episodes else None)
    return render_template(
        "courses/study.html",
        active_nav="courses",
        page_title=detail["course"]["title"],
        body_class="study-body",
        course=detail["course"],
        detail=detail,
        episodes=episodes,
        initial_id=initial_id,
        initial_episode=initial_episode,
        plan_info=plan_info,
        study_data=study_data,
        cover_url=detail["cover_url"],
    )


@bp.get("/courses/<int:course_id>/manage")
@login_required
def manage_page(course_id: int):
    cfg = get_cfg()
    conn = get_db()
    course = courses.get_course(conn, course_id)
    if course is None:
        abort(404)
    detail = courses.course_detail(conn, course_id)
    rows = courses.all_episodes(conn, course_id)
    manage_episodes = []
    for row in rows:
        duration = float(row["duration_seconds"] or 0)
        max_pos = float(row["max_position_seconds"] or 0)
        ratio = 1.0 if row["completed"] else (min(max_pos / duration, 1.0) if duration > 0 else 0.0)
        manage_episodes.append(
            {
                "id": row["id"],
                "title": row["title"],
                "description": row["description"] or "",
                "status": row["status"],
                "status_message": row["status_message"],
                "duration_seconds": duration,
                "width": row["width"],
                "height": row["height"],
                "file_size": row["file_size"],
                "source_bvid": row["source_bvid"],
                "source_cid": row["source_cid"],
                "source_part": row["source_part"],
                "completed": bool(row["completed"]),
                "ratio": ratio,
                "position_seconds": float(row["position_seconds"] or 0),
                "ready_at": row["ready_at"],
            }
        )
    session_rows = uploads.list_active_sessions(conn, course_id)
    active_sessions = [uploads.session_payload(conn, cfg, row) for row in session_rows]
    manage_data = {
        "course_id": course_id,
        "course_title": course["title"],
        "chunk_size": int(cfg.UPLOAD_CHUNK_SIZE),
        "allowed_exts": list(cfg.ALLOWED_VIDEO_EXTS),
        "max_upload_bytes": int(cfg.MAX_UPLOAD_BYTES),
        "episodes": [
            {"id": e["id"], "status": e["status"], "title": e["title"], "status_message": e["status_message"]}
            for e in manage_episodes
        ],
        "active_sessions": active_sessions,
    }
    return render_template(
        "courses/manage.html",
        active_nav="courses",
        page_title=f"管理 · {course['title']}",
        body_class="manage-body",
        course=course,
        detail=detail,
        episodes=manage_episodes,
        active_sessions=active_sessions,
        manage_data=manage_data,
    )


@bp.post("/courses/<int:course_id>/edit")
@login_required
def edit_course(course_id: int):
    conn = get_db()
    if courses.get_course(conn, course_id) is None:
        abort(404)
    try:
        courses.update_course(conn, course_id, request.form.get("title", ""), request.form.get("description", ""))
    except ValueError as exc:
        flash(str(exc), "error")
    else:
        flash("课程信息已保存。", "success")
    return redirect(url_for("courses.manage_page", course_id=course_id))


def _detect_image(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@bp.post("/courses/<int:course_id>/cover")
@login_required
def upload_cover(course_id: int):
    cfg = get_cfg()
    conn = get_db()
    course = courses.get_course(conn, course_id)
    if course is None:
        abort(404)
    file = request.files.get("cover")
    if file is None or not file.filename:
        flash("请选择要上传的封面图片。", "error")
        return redirect(url_for("courses.manage_page", course_id=course_id))
    data = file.stream.read(int(cfg.MAX_COVER_BYTES) + 1)
    if len(data) > int(cfg.MAX_COVER_BYTES):
        flash("封面图片不能超过 5 MB。", "error")
        return redirect(url_for("courses.manage_page", course_id=course_id))
    ext = _detect_image(data)
    if ext is None:
        flash("封面仅支持 JPG、PNG 或 WebP 图片。", "error")
        return redirect(url_for("courses.manage_page", course_id=course_id))
    covers_dir = Path(cfg.MEDIA_DIR) / "covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    target = covers_dir / f"{course_id}.{ext}"
    temp = covers_dir / f".{course_id}.{secrets.token_hex(4)}.tmp"
    temp.write_bytes(data)
    os.replace(temp, target)
    old_path = course["cover_path"]
    now = now_iso()
    with transaction(conn):
        conn.execute(
            "UPDATE courses SET cover_path = ?, cover_updated_at = ?, updated_at = ? WHERE id = ?",
            (f"covers/{course_id}.{ext}", now, now, course_id),
        )
    if old_path and old_path != f"covers/{course_id}.{ext}":
        (Path(cfg.MEDIA_DIR) / old_path).unlink(missing_ok=True)
    flash("课程封面已更新。", "success")
    return redirect(url_for("courses.manage_page", course_id=course_id))


@bp.post("/courses/<int:course_id>/cover/delete")
@login_required
def delete_cover(course_id: int):
    cfg = get_cfg()
    conn = get_db()
    course = courses.get_course(conn, course_id)
    if course is None:
        abort(404)
    old_path = course["cover_path"]
    with transaction(conn):
        conn.execute(
            "UPDATE courses SET cover_path = NULL, cover_updated_at = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), course_id),
        )
    if old_path:
        (Path(cfg.MEDIA_DIR) / old_path).unlink(missing_ok=True)
    flash("已恢复使用视频封面。", "success")
    return redirect(url_for("courses.manage_page", course_id=course_id))


@bp.post("/courses/<int:course_id>/delete")
@login_required
def delete_course(course_id: int):
    cfg = get_cfg()
    conn = get_db()
    if not courses.delete_course(conn, Path(cfg.MEDIA_DIR), Path(cfg.UPLOADS_DIR), course_id):
        abort(404)
    flash("课程已删除，媒体文件会在回收站保留一段时间后清理。", "info")
    return redirect(url_for("main.courses_page"))
