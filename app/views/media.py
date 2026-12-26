from __future__ import annotations

from pathlib import Path

from flask import Blueprint, abort, current_app, send_file

from ..db import get_db
from . import get_cfg, login_required

bp = Blueprint("media", __name__)


def _safe_media_path(cfg, relative: str) -> Path:
    root = Path(cfg.MEDIA_DIR).resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        abort(404)
    return target


@bp.get("/media/videos/<int:episode_id>")
@login_required
def video(episode_id: int):
    cfg = get_cfg()
    conn = get_db()
    episode = conn.execute(
        "SELECT id, media_path, status, title FROM episodes WHERE id = ? AND status = 'ready'", (episode_id,)
    ).fetchone()
    if episode is None or not episode["media_path"]:
        abort(404)
    path = _safe_media_path(cfg, episode["media_path"])
    response = send_file(
        path,
        mimetype="video/mp4",
        conditional=True,
        etag=True,
        last_modified=path.stat().st_mtime,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Accept-Ranges"] = "bytes"
    return response


@bp.get("/media/posters/<int:episode_id>")
@login_required
def poster(episode_id: int):
    cfg = get_cfg()
    conn = get_db()
    episode = conn.execute("SELECT poster_path FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if episode is None or not episode["poster_path"]:
        abort(404)
    path = _safe_media_path(cfg, episode["poster_path"])
    response = send_file(
        path,
        mimetype="image/jpeg",
        conditional=True,
        etag=True,
        last_modified=path.stat().st_mtime,
        max_age=86400,
    )
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


@bp.get("/media/covers/<int:course_id>")
@login_required
def cover(course_id: int):
    cfg = get_cfg()
    conn = get_db()
    course = conn.execute("SELECT cover_path FROM courses WHERE id = ?", (course_id,)).fetchone()
    if course is None or not course["cover_path"]:
        abort(404)
    path = _safe_media_path(cfg, course["cover_path"])
    ext = path.suffix.lower().lstrip(".")
    mimetype = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "application/octet-stream")
    response = send_file(
        path,
        mimetype=mimetype,
        conditional=True,
        etag=True,
        last_modified=path.stat().st_mtime,
        max_age=86400,
    )
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response
