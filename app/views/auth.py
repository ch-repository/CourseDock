from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for

from ..cli import create_or_reset_user
from ..db import get_db
from ..security import (
    constant_time_equals,
    generate_csrf_token,
    safe_next,
    validate_password,
    validate_username,
    verify_password,
)
from ..timeutil import to_iso, utcnow
from . import get_cfg, login_required

bp = Blueprint("auth", __name__)

MAX_FAILURES = 5
WINDOW_MINUTES = 15


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.get("user") is not None:
        return redirect(safe_next(request.values.get("next"), "/"))
    cfg = get_cfg()
    conn = get_db()
    next_target = safe_next(request.values.get("next"), "/")
    error = None
    username = ""
    status = 200

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = request.form.get("remember") == "1"
        ip = request.remote_addr or "unknown"
        now = utcnow()
        cutoff = to_iso(now - timedelta(minutes=WINDOW_MINUTES))
        conn.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (to_iso(now - timedelta(days=2)),))
        failures = conn.execute(
            "SELECT COUNT(*) AS c FROM login_attempts WHERE ip = ? AND attempted_at >= ?", (ip, cutoff)
        ).fetchone()["c"]
        if failures >= MAX_FAILURES:
            error = f"尝试次数过多，请约 {WINDOW_MINUTES} 分钟后再试"
            status = 429
        else:
            user = conn.execute("SELECT * FROM users WHERE id = 1").fetchone()
            username_ok = user is not None and username.casefold() == user["username"].casefold()
            password_ok = verify_password(user["password_hash"] if username_ok else None, password)
            if username_ok and password_ok:
                conn.execute("DELETE FROM login_attempts WHERE ip = ?", (ip,))
                session.clear()
                session["uid"] = user["id"]
                session["auth_version"] = user["auth_version"]
                session["csrf"] = generate_csrf_token()
                session.permanent = remember
                return redirect(next_target)
            conn.execute(
                "INSERT INTO login_attempts (ip, attempted_at) VALUES (?, ?)", (ip, to_iso(now))
            )
            error = "用户名或密码不正确"
            status = 401

    return (
        render_template(
            "auth/login.html",
            next=next_target,
            error=error,
            username=username,
            max_failures=MAX_FAILURES,
            window_minutes=WINDOW_MINUTES,
        ),
        status,
    )


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    conn = get_db()
    cfg = get_cfg()
    if g.get("has_user"):
        return redirect(url_for("main.dashboard") if g.get("user") is not None else url_for("auth.login"))
    error = None
    username = cfg.ADMIN_USERNAME or "admin"
    status = 200
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("password_confirm", "")
        setup_code = request.form.get("setup_code", "").strip()
        if cfg.SETUP_CODE and not constant_time_equals(setup_code, cfg.SETUP_CODE):
            error = "初始化口令不正确"
            status = 403
        elif error := validate_username(username):
            status = 400
        elif error := validate_password(password):
            status = 400
        elif password != confirm:
            error = "两次输入的密码不一致"
            status = 400
        else:
            try:
                create_or_reset_user(conn, username, password, reset=False)
            except ValueError as exc:
                error = str(exc)
                status = 400
            else:
                user = conn.execute("SELECT * FROM users WHERE id = 1").fetchone()
                session.clear()
                session["uid"] = user["id"]
                session["auth_version"] = user["auth_version"]
                session["csrf"] = generate_csrf_token()
                session.permanent = True
                flash("自习坞已初始化，欢迎使用。", "success")
                return redirect(url_for("main.dashboard"))
    return (
        render_template(
            "auth/setup.html",
            error=error,
            username=username,
            needs_code=bool(cfg.SETUP_CODE),
        ),
        status,
    )


@bp.post("/logout")
@login_required
def logout():
    session.clear()
    flash("已安全退出登录。", "info")
    return redirect(url_for("auth.login"))
