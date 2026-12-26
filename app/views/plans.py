from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..db import get_db
from ..security import safe_next
from ..services import courses, plans
from ..timeutil import local_today, parse_date
from . import get_cfg, login_required

bp = Blueprint("plans", __name__)


def _next_url(default: str = "/calendar") -> str:
    return safe_next(request.form.get("next") or request.args.get("next"), default)


@bp.route("/plans/new", methods=["GET", "POST"])
@login_required
def new_plan():
    cfg = get_cfg()
    conn = get_db()
    today = local_today(cfg.TIMEZONE)
    cards = courses.course_cards(conn)
    if not cards:
        flash("先创建一门课程并上传视频，再制定学习计划。", "info")
        return redirect(url_for("main.courses_page"))

    form = {
        "course_id": request.values.get("course_id", type=int) or cards[0]["course"]["id"],
        "start_date": today.isoformat(),
        "weekdays": ["1", "2", "3", "4", "5", "6", "7"],
        "episodes_per_day": 1,
    }
    error = None
    if request.method == "POST":
        form = {
            "course_id": request.form.get("course_id", type=int) or 0,
            "start_date": request.form.get("start_date", "").strip(),
            "weekdays": request.form.getlist("weekdays"),
            "episodes_per_day": request.form.get("episodes_per_day", "1").strip(),
        }
        card_by_id = {c["course"]["id"]: c for c in cards}
        card = card_by_id.get(form["course_id"])
        if card is None:
            error = "请选择一门课程"
        elif card["summary"]["ready_count"] == 0:
            error = "这门课程还没有可播放的剧集，请先上传并等待处理完成"
        elif card["summary"]["ready_count"] - card["summary"]["completed_count"] - card["summary"]["skipped_count"] <= 0:
            error = "这门课程的剧集都已经完成或跳过，不需要再制定学习计划"
        else:
            try:
                plan_id = plans.create_plan(
                    conn,
                    form["course_id"],
                    form["start_date"],
                    form["weekdays"],
                    form["episodes_per_day"],
                    today,
                    tz_name=cfg.TIMEZONE,
                )
            except plans.PlanError as exc:
                error = str(exc)
            else:
                flash("学习计划已创建，之后的学习安排会自动出现在日历中。", "success")
                month = form["start_date"][:7]
                if len(month) == 7 and month[4] == "-":
                    return redirect(url_for("main.calendar_page", month=month))
                return redirect(url_for("main.calendar_page"))

    plan_rows = {
        r["course_id"]: r
        for r in conn.execute("SELECT * FROM plans WHERE status IN ('active','paused')").fetchall()
    }
    course_options = []
    for card in cards:
        course_id = card["course"]["id"]
        course_options.append(
            {
                "id": course_id,
                "title": card["course"]["title"],
                "ready_count": card["summary"]["ready_count"],
                "remaining": card["summary"]["ready_count"] - card["summary"]["completed_count"] - card["summary"]["skipped_count"],
                "current_plan_status": plan_rows[course_id]["status"] if course_id in plan_rows else None,
            }
        )
    page_data = {
        "today": today.isoformat(),
        "selected_course_id": form["course_id"],
        "course_options": course_options,
    }
    return (
        render_template(
            "courses/plan_form.html",
            active_nav="calendar",
            page_title="制定学习计划",
            form=form,
            course_options=course_options,
            error=error,
            page_data=page_data,
            today_date=today,
        ),
        400 if error else 200,
    )


@bp.post("/plans/<int:plan_id>/update")
@login_required
def update_plan(plan_id: int):
    conn = get_db()
    try:
        plans.update_plan(
            conn,
            plan_id,
            request.form.getlist("weekdays"),
            request.form.get("episodes_per_day", ""),
        )
    except plans.PlanError as exc:
        flash(str(exc), "error")
    else:
        flash("计划设置已更新，新的安排只影响今天之后的日历。", "success")
    return redirect(_next_url())


@bp.post("/plans/<int:plan_id>/pause")
@login_required
def pause_plan(plan_id: int):
    cfg = get_cfg()
    try:
        plans.pause_plan(get_db(), plan_id, local_today(cfg.TIMEZONE))
    except plans.PlanError as exc:
        flash(str(exc), "error")
    else:
        flash("学习计划已暂停，历史记录会保留。", "info")
    return redirect(_next_url())


@bp.post("/plans/<int:plan_id>/resume")
@login_required
def resume_plan(plan_id: int):
    cfg = get_cfg()
    try:
        plans.resume_plan(get_db(), plan_id, local_today(cfg.TIMEZONE))
    except plans.PlanError as exc:
        flash(str(exc), "error")
    else:
        flash("学习计划已恢复，今天的任务已重新安排。", "success")
    return redirect(_next_url())


@bp.post("/plans/<int:plan_id>/end")
@login_required
def end_plan(plan_id: int):
    cfg = get_cfg()
    try:
        plans.end_plan(get_db(), plan_id, local_today(cfg.TIMEZONE))
    except plans.PlanError as exc:
        flash(str(exc), "error")
    else:
        flash("学习计划已结束，历史日历仍然保留。", "info")
    return redirect(_next_url())


@bp.post("/plans/<int:plan_id>/rest-days")
@login_required
def rest_day(plan_id: int):
    cfg = get_cfg()
    conn = get_db()
    today = local_today(cfg.TIMEZONE)
    action = request.form.get("action", "add")
    raw_date = request.form.get("rest_date", "").strip()
    try:
        target = parse_date(raw_date)
        if action == "remove":
            plans.remove_rest_day(conn, plan_id, target)
            flash(f"{target.month}月{target.day}日已恢复为学习日。", "success")
        else:
            plans.add_rest_day(conn, plan_id, target, today)
            flash(f"{target.month}月{target.day}日已设为休息日，之后的安排会自动顺延。", "success")
    except ValueError as exc:
        message = str(exc) if isinstance(exc, plans.PlanError) else "日期格式无效"
        flash(message, "error")
    return redirect(_next_url())


@bp.post("/plans/<int:plan_id>/today/add")
@login_required
def add_extra(plan_id: int):
    cfg = get_cfg()
    conn = get_db()
    today = local_today(cfg.TIMEZONE)
    raw_count = request.form.get("count", "").strip()
    count = None
    if raw_count:
        try:
            count = int(raw_count)
        except ValueError:
            flash("增加的集数无效。", "error")
            return redirect(_next_url("/"))
    try:
        added = plans.add_extra_to_today(conn, plan_id, today, count=count)
    except plans.PlanError as exc:
        flash(str(exc), "error")
    else:
        flash(f"已为今天追加 {added} 集，今天之内不会自动再加；需要时可以再次点击。", "success")
    return redirect(_next_url("/"))
