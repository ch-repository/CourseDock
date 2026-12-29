from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for

from ..db import get_db, transaction
from ..security import hash_password, validate_password, verify_password
from ..timeutil import now_iso
from . import login_required

bp = Blueprint("settings", __name__)


@bp.post("/settings/password")
@login_required
def change_password():
    conn = get_db()
    user = g.user
    current = request.form.get("current_password", "")
    new = request.form.get("new_password", "")
    confirm = request.form.get("new_password_confirm", "")
    if not verify_password(user["password_hash"], current):
        flash("当前密码不正确。", "error")
    elif error := validate_password(new):
        flash(error, "error")
    elif new != confirm:
        flash("两次输入的新密码不一致。", "error")
    else:
        new_version = int(user["auth_version"]) + 1
        with transaction(conn):
            conn.execute(
                "UPDATE users SET password_hash = ?, auth_version = ?, updated_at = ? WHERE id = 1",
                (hash_password(new), new_version, now_iso()),
            )
            conn.execute("DELETE FROM login_attempts")
        session["auth_version"] = new_version
        flash("密码已更新，其他设备上的登录会话已失效。", "success")
    return redirect(url_for("main.settings_page", tab="account"))
