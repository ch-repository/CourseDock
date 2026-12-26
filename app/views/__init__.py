from __future__ import annotations

from datetime import date
from functools import wraps

from flask import abort, g, jsonify, redirect, render_template, request, session, url_for
from markupsafe import Markup

from ..db import get_db
from ..security import constant_time_equals, generate_csrf_token, safe_next
from ..services import courses as course_service
from ..timeutil import (
    WEEKDAY_CN,
    WEEKDAY_SHORT_CN,
    format_date_cn,
    format_date_full_cn,
    format_duration,
    format_duration_cn,
    humanize_clock,
    local_today,
    weekday_cn,
)

TOKEN_ENDPOINTS = {
    "api.import_resolve_course",
    "api.upload_session_create",
    "api.upload_session_get",
    "api.upload_chunk",
    "api.upload_complete",
    "api.upload_cancel",
}


def get_cfg():
    from flask import current_app

    return current_app.extensions["coursedock_config"]


def api_error(message: str, status: int = 400, **extra):
    payload = {"ok": False, "error": message}
    payload.update(extra)
    return jsonify(payload), status


def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = generate_csrf_token()
        session["csrf"] = token
    return token


def _is_non_html_request() -> bool:
    path = request.path or ""
    return path.startswith("/api/") or path.startswith("/media/")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            if _is_non_html_request():
                return api_error("请先登录", 401)
            target = request.full_path if request.method == "GET" else "/"
            if target.endswith("?"):
                target = target[:-1]
            return redirect(url_for("auth.login", next=safe_next(target)))
        return view(*args, **kwargs)

    return wrapped


def _load_user() -> None:
    conn = get_db()
    g.user = None
    uid = session.get("uid")
    if uid:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if user is not None and session.get("auth_version") == user["auth_version"]:
            g.user = user
        else:
            session.clear()


def _check_csrf() -> bool:
    supplied = request.headers.get("X-CSRF-Token")
    if not supplied and request.is_json:
        data = request.get_json(silent=True)
        if isinstance(data, dict):
            supplied = data.get("csrf_token")
    if not supplied and request.mimetype in ("application/x-www-form-urlencoded", "multipart/form-data"):
        supplied = request.form.get("csrf_token")
    return constant_time_equals(supplied, session.get("csrf"))


def _before_request():
    if request.endpoint == "static" or (request.path or "").startswith("/static/"):
        return None
    conn = get_db()
    _load_user()
    g.has_user = conn.execute("SELECT 1 FROM users WHERE id = 1").fetchone() is not None
    endpoint = request.endpoint or ""
    if not g.has_user:
        if endpoint in ("auth.setup", "main.healthz"):
            if request.method == "POST" and endpoint == "auth.setup" and not _check_csrf():
                abort(400, description="表单校验已失效，请返回刷新页面后重试")
            return None
        if _is_non_html_request():
            return api_error("站点尚未初始化", 503)
        return redirect(url_for("auth.setup"))

    if endpoint == "auth.setup":
        return redirect(url_for("main.dashboard") if g.user is not None else url_for("auth.login"))

    auth_header = request.headers.get("Authorization", "")
    bearer_present = auth_header.lower().startswith("bearer ")
    if bearer_present and endpoint in TOKEN_ENDPOINTS:
        return None

    if endpoint in ("auth.login", "main.healthz"):
        if request.method == "POST" and endpoint == "auth.login" and not _check_csrf():
            abort(400, description="表单校验已失效，请返回刷新页面后重试")
        return None

    if g.user is None:
        if _is_non_html_request():
            return api_error("请先登录", 401)
        target = request.full_path if request.method == "GET" else "/"
        if target.endswith("?"):
            target = target[:-1]
        return redirect(url_for("auth.login", next=safe_next(target)))

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if not _check_csrf():
            if _is_non_html_request():
                return api_error("页面校验已失效，请刷新后重试", 403)
            abort(400, description="表单校验已失效，请返回刷新页面后重试")
    return None


def _after_request(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; font-src 'self'; "
        "connect-src 'self'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'",
    )
    return response


def _error_response(code: int, title: str, message: str):
    if _is_non_html_request() or request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": message}), code
    return render_template("errors/error.html", code=code, title=title, message=message), code


def _handle_error(error):
    code = getattr(error, "code", 500)
    if code == 404:
        return _error_response(404, "页面走丢了", "你访问的页面不存在，或者已经被移除。")
    if code == 400:
        description = getattr(error, "description", None) or "请求无效，请返回刷新后重试。"
        return _error_response(400, "请求无效", description)
    if code == 403:
        return _error_response(403, "无法访问", "你没有权限执行这个操作。")
    if code == 413:
        return _error_response(413, "内容过大", "上传内容超过服务器允许的大小限制。")
    if code == 405:
        return _error_response(405, "请求方式不支持", "该地址不支持当前的请求方式。")
    return _error_response(500, "服务器开小差了", "处理请求时出现异常，请稍后重试；如果持续出现请查看服务日志。")


def _inject_context():
    cfg = get_cfg()
    today = local_today(cfg.TIMEZONE)
    return {
        "cfg": cfg,
        "today": today,
        "csrf_token": csrf_token,
        "current_user": g.get("user"),
        "has_user": g.get("has_user", True),
        "WEEKDAY_CN": WEEKDAY_CN,
        "WEEKDAY_SHORT_CN": WEEKDAY_SHORT_CN,
    }


def _json_script(value) -> Markup:
    from flask import current_app
    import json

    return Markup(current_app.json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def register_web(app) -> None:
    from . import api, auth, courses as courses_views, main, media, plans as plans_views, settings

    for blueprint in (
        auth.bp,
        main.bp,
        courses_views.bp,
        plans_views.bp,
        settings.bp,
        media.bp,
        api.bp,
    ):
        app.register_blueprint(blueprint)

    app.before_request(_before_request)
    app.after_request(_after_request)
    app.context_processor(_inject_context)

    app.jinja_env.filters["fmt_duration"] = format_duration
    app.jinja_env.filters["fmt_duration_cn"] = format_duration_cn
    app.jinja_env.filters["fmt_date"] = format_date_cn
    app.jinja_env.filters["fmt_date_full"] = format_date_full_cn
    app.jinja_env.filters["fmt_weekday"] = weekday_cn
    app.jinja_env.filters["fmt_datetime"] = humanize_clock
    app.jinja_env.filters["json_script"] = _json_script
    app.jinja_env.globals["course_tone"] = course_service.course_tone
    app.jinja_env.globals["format_duration_cn"] = format_duration_cn
    app.jinja_env.globals["WEEKDAY_CN"] = WEEKDAY_CN

    app.register_error_handler(404, _handle_error)
    app.register_error_handler(400, _handle_error)
    app.register_error_handler(403, _handle_error)
    app.register_error_handler(405, _handle_error)
    app.register_error_handler(413, _handle_error)
    app.register_error_handler(500, _handle_error)
