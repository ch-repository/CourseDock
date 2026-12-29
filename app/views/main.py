from __future__ import annotations

from flask import Blueprint, g, jsonify, redirect, render_template, request, url_for

from ..db import get_db
from ..services import courses, plans, progress, reminders
from ..timeutil import local_today, now_iso
from . import get_cfg, login_required

bp = Blueprint("main", __name__)


@bp.get("/healthz")
def healthz():
    conn = get_db()
    conn.execute("SELECT 1").fetchone()
    return jsonify({"status": "ok", "time": now_iso()})


@bp.get("/")
@login_required
def dashboard():
    cfg = get_cfg()
    conn = get_db()
    today = local_today(cfg.TIMEZONE)
    entries = plans.today_entries(conn, today, freeze=True)
    cards = courses.course_cards(conn)
    active_plan_count = conn.execute("SELECT COUNT(*) AS c FROM plans WHERE status = 'active'").fetchone()["c"]
    next_task = plans.next_task_date(conn, today) if not entries and active_plan_count else None
    stats = {
        "course_count": len(cards),
        "active_plan_count": active_plan_count,
        "ready_total": sum(c["summary"]["ready_count"] for c in cards),
        "completed_total": sum(c["summary"]["completed_count"] for c in cards),
        "watched_seconds": sum(c["summary"]["watched_seconds"] for c in cards),
        "today_watched_seconds": progress.get_watch_seconds(conn, g.user["id"], today),
        "today_total": sum(e["required_count"] for e in entries),
        "today_done": sum(e["required_done_count"] for e in entries),
        "today_pending": sum(e["required_pending_count"] for e in entries),
        "today_duration": sum(e["required_pending_duration"] for e in entries),
        "today_extra_pending": sum(e["extra_pending_count"] for e in entries if e["planned_count"]),
    }
    return render_template(
        "dashboard.html",
        active_nav="dashboard",
        page_title="总览",
        entries=entries,
        cards=cards,
        next_task=next_task,
        stats=stats,
    )


@bp.get("/courses")
@login_required
def courses_page():
    conn = get_db()
    cards = courses.course_cards(conn)
    return render_template(
        "courses/list.html",
        active_nav="courses",
        page_title="课程",
        cards=cards,
    )


@bp.get("/calendar")
@login_required
def calendar_page():
    cfg = get_cfg()
    conn = get_db()
    today = local_today(cfg.TIMEZONE)
    raw_month = request.args.get("month", "").strip()
    year, month = today.year, today.month
    if raw_month:
        try:
            parts = raw_month.split("-")
            if len(parts) == 2:
                y, m = int(parts[0]), int(parts[1])
                if 2000 <= y <= 2100 and 1 <= m <= 12:
                    year, month = y, m
        except ValueError:
            pass
    calendar = plans.month_calendar(conn, year, month, today)
    calendar_data = {"days": {}, "plans": [], "current_url": f"/calendar?month={year:04d}-{month:02d}", "today": today.isoformat()}
    for day in calendar["days"]:
        if day["events"] or day["rest"]:
            calendar_data["days"][day["iso"]] = {
                "rest": day["rest"],
                "events": [
                    {
                        "plan_id": ev["plan_id"],
                        "course_id": ev["course_id"],
                        "course_title": ev["course_title"],
                        "tone": ev["tone"],
                        "status": ev["status"],
                        "kind": ev["kind"],
                        "source": ev["source"],
                        "total_count": ev["total_count"],
                        "done_count": ev["done_count"],
                        "pending_count": ev["pending_count"],
                        "planned_count": ev["planned_count"],
                        "planned_done_count": ev["planned_done_count"],
                        "planned_pending_count": ev["planned_pending_count"],
                        "extra_count": ev["extra_count"],
                        "extra_done_count": ev["extra_done_count"],
                        "extra_pending_count": ev["extra_pending_count"],
                        "total_duration": ev["total_duration"],
                        "pending_duration": ev["pending_duration"],
                        "range_label": ev["range_label"],
                        "link": ev["link"],
                        "episodes": [
                            {
                                "id": ep["id"],
                                "index": ep["index"],
                                "title": ep["title"],
                                "duration": ep["duration"],
                                "status": ep["status"],
                                "position": ep["position"],
                                "is_extra": ep["is_extra"],
                            }
                            for ep in ev["episodes"]
                        ],
                    }
                    for ev in day["events"]
                ],
            }
    for pc in calendar["current_plans"]:
        rest_rows = conn.execute(
            "SELECT rest_date FROM plan_rest_days WHERE plan_id = ? AND rest_date > ? ORDER BY rest_date",
            (pc["plan"]["id"], today.isoformat()),
        ).fetchall()
        calendar_data["plans"].append(
            {
                "id": pc["plan"]["id"],
                "course_id": pc["course_id"],
                "course_title": pc["course_title"],
                "tone": pc["tone"],
                "status": pc["plan"]["status"],
                "weekdays": pc["weekdays"],
                "episodes_per_day": pc["plan"]["episodes_per_day"],
                "rest_days": [r["rest_date"] for r in rest_rows],
            }
        )
    return render_template(
        "calendar.html",
        active_nav="calendar",
        page_title="学习日历",
        cal=calendar,
        month_param=f"{year:04d}-{month:02d}",
        calendar_data=calendar_data,
    )


def _format_size(num_bytes: int) -> str:
    for unit, factor in (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if num_bytes >= factor:
            value = f"{num_bytes / factor:.1f}".rstrip("0").rstrip(".")
            return f"{value} {unit}"
    return f"{int(num_bytes)} B"


def _format_delay(seconds: int) -> str:
    seconds = int(seconds)
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds} 秒"


@bp.get("/manual")
@login_required
def manual_page():
    cfg = get_cfg()
    from .auth import MAX_FAILURES, WINDOW_MINUTES

    manual = {
        "complete_ratio": round(progress.COMPLETE_RATIO * 100),
        "near_end_min_ratio": round(progress.NEAR_END_MIN_RATIO * 100),
        "near_end_seconds": progress.NEAR_END_SECONDS,
        "chunk_size": _format_size(cfg.UPLOAD_CHUNK_SIZE),
        "max_upload_size": _format_size(cfg.MAX_UPLOAD_BYTES),
        "max_cover_mb": max(1, int(cfg.MAX_COVER_BYTES) // (1024 * 1024)),
        "transcode_max_width": int(cfg.TRANSCODE_MAX_WIDTH),
        "transcode_max_height": int(cfg.TRANSCODE_MAX_HEIGHT),
        "trash_days": int(cfg.TRASH_RETENTION_DAYS),
        "session_days": int(cfg.PERMANENT_SESSION_LIFETIME.days),
        "timezone": cfg.TIMEZONE,
        "video_formats": " / ".join(cfg.ALLOWED_VIDEO_EXTS),
        "reminder_time": cfg.REMINDER_TIME,
        "reminder_grace_minutes": int(cfg.REMINDER_GRACE_MINUTES),
        "reminder_max_attempts": int(cfg.REMINDER_MAX_ATTEMPTS),
        "reminder_backoff": " / ".join(_format_delay(s) for s in cfg.REMINDER_RETRY_BACKOFF),
        "login_max_failures": MAX_FAILURES,
        "login_lock_minutes": WINDOW_MINUTES,
    }
    return render_template(
        "manual.html",
        active_nav="manual",
        page_title="使用手册",
        manual=manual,
    )


@bp.get("/settings")
@login_required
def settings_page():
    cfg = get_cfg()
    conn = get_db()
    tokens = conn.execute("SELECT * FROM upload_tokens ORDER BY created_at DESC, id DESC").fetchall()
    active_tokens = [t for t in tokens if t["revoked_at"] is None]
    revoked_tokens = [t for t in tokens if t["revoked_at"] is not None]
    logs = reminders.recent_reminders(conn, limit=14)
    feishu_ready = reminders.feishu_configured(cfg)
    if not feishu_ready:
        reminder_state = "unconfigured"
    elif cfg.REMINDER_ENABLED:
        reminder_state = "enabled"
    else:
        reminder_state = "disabled"
    tab = request.args.get("tab", "reminder")
    active_tab = tab if tab in ("reminder", "tokens", "account") else "reminder"
    return render_template(
        "settings.html",
        active_nav="settings",
        page_title="设置",
        active_tokens=active_tokens,
        revoked_tokens=revoked_tokens,
        reminder_logs=logs,
        feishu_ready=feishu_ready,
        reminder_state=reminder_state,
        active_tab=active_tab,
    )
