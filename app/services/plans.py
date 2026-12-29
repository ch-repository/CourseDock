from __future__ import annotations

import json
import re
from datetime import date, timedelta

from ..db import transaction
from ..timeutil import (
    WEEKDAY_SHORT_CN,
    daterange,
    format_date_cn,
    local_date_of,
    now_iso,
    parse_date,
)
from . import courses

TONE_COUNT = courses.PALETTE_SIZE


class PlanError(ValueError):
    pass


def normalize_weekdays(value) -> list[int]:
    if isinstance(value, str):
        parts = [p for p in re.split(r"[,\s]+", value.strip()) if p]
        items = parts
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    days: set[int] = set()
    for item in items:
        try:
            number = int(str(item).strip())
        except (TypeError, ValueError):
            raise PlanError("学习日设置无效")
        if not 1 <= number <= 7:
            raise PlanError("学习日只能是周一到周日")
        days.add(number)
    if not days:
        raise PlanError("请至少选择一个学习日")
    return sorted(days)


def normalize_episodes_per_day(value) -> int:
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise PlanError("每天集数必须是整数")
    if not 1 <= count <= 50:
        raise PlanError("每天集数需在 1–50 之间")
    return count


def weekdays_to_text(days: list[int]) -> str:
    normalized = sorted(set(int(d) for d in days))
    if normalized == [1, 2, 3, 4, 5, 6, 7]:
        return "每天"
    if normalized == [1, 2, 3, 4, 5]:
        return "工作日"
    if normalized == [6, 7]:
        return "周末"
    return "、".join(WEEKDAY_SHORT_CN[d - 1] for d in normalized)


def episode_range_label(indices: list[int]) -> str:
    clean = sorted(set(int(i) for i in indices if i))
    if not clean:
        return ""
    if len(clean) == 1:
        return f"第 {clean[0]} 集"
    contiguous = all(clean[i + 1] - clean[i] == 1 for i in range(len(clean) - 1))
    if contiguous:
        return f"第 {clean[0]}–{clean[-1]} 集"
    if len(clean) <= 3:
        return "第 " + "、".join(str(i) for i in clean) + " 集"
    return f"{len(clean)} 集"


def get_plan(conn, plan_id: int):
    return conn.execute(
        """
        SELECT p.*, c.title AS course_title
        FROM plans p JOIN courses c ON c.id = p.course_id
        WHERE p.id = ?
        """,
        (plan_id,),
    ).fetchone()


def get_current_plan(conn, course_id: int):
    return conn.execute(
        "SELECT * FROM plans WHERE course_id = ? AND status IN ('active','paused') ORDER BY id DESC LIMIT 1",
        (course_id,),
    ).fetchone()


def _plan_pauses(conn, plan_id: int) -> list[tuple[date, date | None]]:
    rows = conn.execute(
        "SELECT start_date, end_date FROM plan_pauses WHERE plan_id = ? ORDER BY id", (plan_id,)
    ).fetchall()
    return [(parse_date(r["start_date"]), parse_date(r["end_date"]) if r["end_date"] else None) for r in rows]


def _rest_days(conn, plan_id: int) -> set[date]:
    return {parse_date(r["rest_date"]) for r in conn.execute("SELECT rest_date FROM plan_rest_days WHERE plan_id = ?", (plan_id,))}


def _in_pauses(day: date, pauses: list[tuple[date, date | None]]) -> bool:
    for start, end in pauses:
        if day >= start and (end is None or day <= end):
            return True
    return False


def _is_study_day(day: date, weekdays: set[int], rest_days: set[date], pauses: list[tuple[date, date | None]]) -> bool:
    if day.isoweekday() not in weekdays:
        return False
    if day in rest_days:
        return False
    if _in_pauses(day, pauses):
        return False
    return True


def _select_remaining(conn, course_id: int, exclude: set[int] | None = None) -> list:
    rows = courses.ready_remaining_episodes(conn, course_id)
    if exclude:
        rows = [r for r in rows if int(r["id"]) not in exclude]
    return rows


def _ready_index_map(conn, course_id: int) -> dict[int, int]:
    rows = conn.execute(
        "SELECT id FROM episodes WHERE course_id = ? AND status = 'ready' ORDER BY position ASC, id ASC",
        (course_id,),
    ).fetchall()
    return {int(r["id"]): idx for idx, r in enumerate(rows, start=1)}


def _item_status(episode, plan_date: date, kind: str, today: date, tz_name: str) -> str:
    if kind == "future":
        return "pending"
    if episode["completed"]:
        if plan_date >= today:
            return "done"
        completed_day = local_date_of(episode["completed_at"], tz_name)
        return "done" if completed_day is not None and completed_day <= plan_date else "late"
    if episode["skipped"]:
        if plan_date >= today:
            return "skipped"
        skipped_day = local_date_of(episode["skipped_at"], tz_name)
        return "skipped" if skipped_day is not None and skipped_day <= plan_date else "pending"
    return "pending"


def _legacy_extra_ids(conn, plan, plan_date: date, episode_ids: list[int]) -> set[int]:
    weekdays = set(int(x) for x in plan["weekdays"].split(",") if x)
    if not _is_study_day(plan_date, weekdays, _rest_days(conn, plan["id"]), _plan_pauses(conn, plan["id"])):
        return {int(x) for x in episode_ids}
    base_count = min(int(plan["episodes_per_day"]), len(episode_ids))
    return {int(x) for x in episode_ids[base_count:]}


def _build_day_entry(
    conn,
    plan,
    plan_date: date,
    episode_ids: list[int],
    kind: str,
    today: date,
    snapshot_source: str = "auto",
    index_map: dict[int, int] | None = None,
    extra_ids: list[int] | None = None,
) -> dict | None:
    tz_name = plan["timezone"] or "Asia/Shanghai"
    if index_map is None:
        index_map = _ready_index_map(conn, plan["course_id"])
    extra_set = {int(x) for x in (extra_ids or [])}
    if kind == "snapshot" and snapshot_source == "manual" and not extra_set:
        extra_set = _legacy_extra_ids(conn, plan, plan_date, episode_ids)
    entries = []
    for episode_id in episode_ids:
        episode = courses.get_episode(conn, int(episode_id))
        if episode is None or episode["course_id"] != plan["course_id"] or episode["status"] != "ready":
            continue
        status = _item_status(episode, plan_date, kind, today, tz_name)
        duration = float(episode["duration_seconds"] or 0)
        entries.append(
            {
                "id": episode["id"],
                "index": index_map.get(episode["id"]),
                "title": episode["title"],
                "duration": duration,
                "status": status,
                "position": float(episode["position_seconds"] or 0),
                "max_position": float(episode["max_position_seconds"] or 0),
                "completed": bool(episode["completed"]),
                "skipped": bool(episode["skipped"]),
                "completed_at": episode["completed_at"],
                "is_extra": int(episode["id"]) in extra_set,
            }
        )
    if not entries:
        return None

    done_count = sum(1 for e in entries if e["status"] in ("done", "skipped"))
    pending = [e for e in entries if e["status"] not in ("done", "skipped")]
    pending_count = len(pending)
    planned = [e for e in entries if not e["is_extra"]]
    extras = [e for e in entries if e["is_extra"]]
    planned_pending = [e for e in planned if e["status"] not in ("done", "skipped")]
    extra_pending = [e for e in extras if e["status"] not in ("done", "skipped")]
    planned_done_count = len(planned) - len(planned_pending)
    extra_done_count = len(extras) - len(extra_pending)
    required = planned if planned else entries
    required_pending = planned_pending if planned else pending
    required_pending_count = len(required_pending)
    required_pending_duration = sum(e["duration"] for e in required_pending)
    if kind == "future":
        day_status = "upcoming"
    elif plan_date > today:
        day_status = "upcoming"
    elif plan_date == today:
        day_status = "done" if required_pending_count == 0 else "today"
    else:
        day_status = "done" if required_pending_count == 0 else "missed"
    link_episode = pending[0]["id"] if pending else entries[0]["id"]
    indices = [e["index"] for e in entries if e["index"]]
    return {
        "plan_id": plan["id"],
        "course_id": plan["course_id"],
        "course_title": plan["course_title"],
        "tone": courses.course_tone(plan["course_id"]),
        "plan_date": plan_date.isoformat(),
        "kind": kind,
        "source": snapshot_source,
        "episodes": entries,
        "total_count": len(entries),
        "done_count": done_count,
        "pending_count": pending_count,
        "planned_count": len(planned),
        "planned_done_count": planned_done_count,
        "planned_pending_count": len(planned_pending),
        "planned_pending_duration": sum(e["duration"] for e in planned_pending),
        "extra_count": len(extras),
        "extra_done_count": extra_done_count,
        "extra_pending_count": len(extra_pending),
        "extra_pending_duration": sum(e["duration"] for e in extra_pending),
        "required_count": len(required),
        "required_done_count": sum(1 for e in required if e["status"] in ("done", "skipped")),
        "required_pending_count": required_pending_count,
        "required_pending_duration": required_pending_duration,
        "total_duration": sum(e["duration"] for e in entries),
        "pending_duration": sum(e["duration"] for e in pending),
        "range_label": episode_range_label(indices),
        "status": day_status,
        "is_today": plan_date == today and plan["status"] == "active",
        "link": f"/courses/{plan['course_id']}?ep={link_episode}",
        "is_active_plan": plan["status"] == "active",
    }


def materialize_plan(conn, plan_id: int, today: date, freeze_today: bool = True, reset_today: bool = False) -> None:
    plan = get_plan(conn, plan_id)
    if plan is None or plan["status"] != "active":
        return
    start = parse_date(plan["start_date"])
    if today < start:
        return
    weekdays = set(int(x) for x in plan["weekdays"].split(",") if x)
    per_day = int(plan["episodes_per_day"])
    course_id = int(plan["course_id"])

    with transaction(conn):
        fresh = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if fresh is None or fresh["status"] != "active":
            return
        rest_days = _rest_days(conn, plan_id)
        pauses = _plan_pauses(conn, plan_id)
        existing = {
            r["plan_date"]
            for r in conn.execute("SELECT plan_date FROM daily_plans WHERE plan_id = ?", (plan_id,)).fetchall()
        }
        now = now_iso()

        yesterday = today - timedelta(days=1)
        if start <= yesterday:
            for day in daterange(start, yesterday):
                key = day.isoformat()
                if key in existing:
                    continue
                if not _is_study_day(day, weekdays, rest_days, pauses):
                    continue
                remaining = _select_remaining(conn, course_id)
                picked = remaining[:per_day]
                if picked:
                    ids = [int(r["id"]) for r in picked]
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO daily_plans (plan_id, plan_date, episode_ids, source, created_at, updated_at)
                        VALUES (?, ?, ?, 'auto', ?, ?)
                        """,
                        (plan_id, key, json.dumps(ids), now, now),
                    )

        if freeze_today and _is_study_day(today, weekdays, rest_days, pauses):
            key = today.isoformat()
            row = conn.execute(
                "SELECT * FROM daily_plans WHERE plan_id = ? AND plan_date = ?", (plan_id, key)
            ).fetchone()
            if row is not None and not reset_today:
                return
            remaining = _select_remaining(conn, course_id)
            picked = remaining[:per_day]
            if picked:
                ids = [int(r["id"]) for r in picked]
                if row is not None:
                    conn.execute(
                        "UPDATE daily_plans SET episode_ids = ?, extra_ids = '[]', source = 'auto', updated_at = ? WHERE plan_id = ? AND plan_date = ?",
                        (json.dumps(ids), now, plan_id, key),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO daily_plans (plan_id, plan_date, episode_ids, source, created_at, updated_at)
                        VALUES (?, ?, ?, 'auto', ?, ?)
                        """,
                        (plan_id, key, json.dumps(ids), now, now),
                    )
            elif row is not None:
                conn.execute("DELETE FROM daily_plans WHERE plan_id = ? AND plan_date = ?", (plan_id, key))


def materialize_active_plans(conn, today: date, freeze_today: bool = True) -> None:
    rows = conn.execute(
        "SELECT id FROM plans WHERE status = 'active' AND start_date <= ? ORDER BY id", (today.isoformat(),)
    ).fetchall()
    for row in rows:
        materialize_plan(conn, int(row["id"]), today, freeze_today=freeze_today)


def _end_current_plans(conn, course_id: int, today: date, now: str) -> None:
    current = conn.execute(
        "SELECT * FROM plans WHERE course_id = ? AND status IN ('active','paused')", (course_id,)
    ).fetchall()
    for plan in current:
        if plan["status"] == "active":
            conn.execute(
                "UPDATE plan_pauses SET end_date = ? WHERE plan_id = ? AND end_date IS NULL",
                (today.isoformat(), plan["id"]),
            )
        conn.execute(
            "UPDATE plans SET status = 'ended', ended_at = COALESCE(ended_at, ?), updated_at = ? WHERE id = ?",
            (now, now, plan["id"]),
        )
        conn.execute("DELETE FROM daily_plans WHERE plan_id = ? AND plan_date >= ?", (plan["id"], today.isoformat()))


def create_plan(
    conn,
    course_id: int,
    start_date,
    weekdays,
    episodes_per_day,
    today: date,
    tz_name: str = "Asia/Shanghai",
) -> int:
    if courses.get_course(conn, course_id) is None:
        raise PlanError("课程不存在")
    try:
        start = parse_date(start_date) if isinstance(start_date, str) else start_date
    except ValueError:
        raise PlanError("开始日期格式无效")
    if start < today:
        raise PlanError("开始日期不能早于今天")
    days = normalize_weekdays(weekdays)
    per_day = normalize_episodes_per_day(episodes_per_day)
    now = now_iso()
    with transaction(conn):
        current = conn.execute(
            "SELECT id FROM plans WHERE course_id = ? AND status = 'active'", (course_id,)
        ).fetchall()
        for row in current:
            materialize_plan_history_locked(conn, int(row["id"]), today)
        _end_current_plans(conn, course_id, today, now)
        cur = conn.execute(
            """
            INSERT INTO plans (course_id, start_date, weekdays, episodes_per_day, timezone, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (course_id, start.isoformat(), ",".join(str(d) for d in days), per_day, tz_name, now, now),
        )
        plan_id = int(cur.lastrowid)
    materialize_plan(conn, plan_id, today, freeze_today=True)
    return plan_id


def materialize_plan_history_locked(conn, plan_id: int, today: date) -> None:
    """Fill all past study days for an active plan; must be called inside an open transaction."""
    plan = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    if plan is None:
        return
    start = parse_date(plan["start_date"])
    yesterday = today - timedelta(days=1)
    if start > yesterday:
        return
    weekdays = set(int(x) for x in plan["weekdays"].split(",") if x)
    per_day = int(plan["episodes_per_day"])
    rest_days = _rest_days(conn, plan_id)
    pauses = _plan_pauses(conn, plan_id)
    existing = {
        r["plan_date"]
        for r in conn.execute("SELECT plan_date FROM daily_plans WHERE plan_id = ?", (plan_id,)).fetchall()
    }
    now = now_iso()
    for day in daterange(start, yesterday):
        key = day.isoformat()
        if key in existing or not _is_study_day(day, weekdays, rest_days, pauses):
            continue
        remaining = _select_remaining(conn, int(plan["course_id"]))
        picked = remaining[:per_day]
        if picked:
            conn.execute(
                """
                INSERT OR IGNORE INTO daily_plans (plan_id, plan_date, episode_ids, source, created_at, updated_at)
                VALUES (?, ?, ?, 'auto', ?, ?)
                """,
                (plan_id, key, json.dumps([int(r["id"]) for r in picked]), now, now),
            )


def update_plan(conn, plan_id: int, weekdays, episodes_per_day: int) -> None:
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanError("计划不存在")
    if plan["status"] == "ended":
        raise PlanError("已结束的计划不能修改")
    days = normalize_weekdays(weekdays)
    per_day = normalize_episodes_per_day(episodes_per_day)
    with transaction(conn):
        conn.execute(
            "UPDATE plans SET weekdays = ?, episodes_per_day = ?, updated_at = ? WHERE id = ?",
            (",".join(str(d) for d in days), per_day, now_iso(), plan_id),
        )


def pause_plan(conn, plan_id: int, today: date) -> None:
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanError("计划不存在")
    if plan["status"] != "active":
        raise PlanError("只有进行中的计划可以暂停")
    now = now_iso()
    with transaction(conn):
        materialize_plan_history_locked(conn, plan_id, today)
        conn.execute(
            "UPDATE plans SET status = 'paused', updated_at = ? WHERE id = ?", (now, plan_id)
        )
        conn.execute(
            "INSERT INTO plan_pauses (plan_id, start_date, end_date, created_at) VALUES (?, ?, NULL, ?)",
            (plan_id, today.isoformat(), now),
        )
        conn.execute("DELETE FROM daily_plans WHERE plan_id = ? AND plan_date >= ?", (plan_id, today.isoformat()))


def resume_plan(conn, plan_id: int, today: date) -> None:
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanError("计划不存在")
    if plan["status"] != "paused":
        raise PlanError("只有已暂停的计划可以恢复")
    yesterday = (today - timedelta(days=1)).isoformat()
    with transaction(conn):
        conn.execute(
            "UPDATE plan_pauses SET end_date = ? WHERE plan_id = ? AND end_date IS NULL",
            (yesterday, plan_id),
        )
        conn.execute("UPDATE plans SET status = 'active', updated_at = ? WHERE id = ?", (now_iso(), plan_id))
    materialize_plan(conn, plan_id, today, freeze_today=True, reset_today=True)


def end_plan(conn, plan_id: int, today: date) -> None:
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanError("计划不存在")
    if plan["status"] == "ended":
        raise PlanError("计划已经结束")
    now = now_iso()
    with transaction(conn):
        if plan["status"] == "active":
            materialize_plan_history_locked(conn, plan_id, today)
            conn.execute(
                "UPDATE plan_pauses SET end_date = ? WHERE plan_id = ? AND end_date IS NULL",
                ((today - timedelta(days=1)).isoformat(), plan_id),
            )
        conn.execute(
            "UPDATE plans SET status = 'ended', ended_at = ?, updated_at = ? WHERE id = ?",
            (now, now, plan_id),
        )
        conn.execute("DELETE FROM daily_plans WHERE plan_id = ? AND plan_date >= ?", (plan_id, today.isoformat()))


def add_rest_day(conn, plan_id: int, day, today: date) -> None:
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanError("计划不存在")
    if plan["status"] != "active":
        raise PlanError("只能为进行中的计划设置休息日")
    target = parse_date(day) if isinstance(day, str) else day
    if target <= today:
        raise PlanError("只能把今天之后的日期设为休息日")
    if target < parse_date(plan["start_date"]):
        raise PlanError("休息日不能早于计划开始日期")
    conn.execute(
        "INSERT OR IGNORE INTO plan_rest_days (plan_id, rest_date, created_at) VALUES (?, ?, ?)",
        (plan_id, target.isoformat(), now_iso()),
    )


def remove_rest_day(conn, plan_id: int, day) -> None:
    target = parse_date(day) if isinstance(day, str) else day
    conn.execute(
        "DELETE FROM plan_rest_days WHERE plan_id = ? AND rest_date = ?", (plan_id, target.isoformat())
    )


def add_extra_to_today(conn, plan_id: int, today: date, count: int | None = None) -> int:
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanError("计划不存在")
    if plan["status"] != "active":
        raise PlanError("计划当前未在进行中")
    if today < parse_date(plan["start_date"]):
        raise PlanError("计划尚未开始")
    amount = normalize_episodes_per_day(count if count is not None else plan["episodes_per_day"])
    materialize_plan(conn, plan_id, today, freeze_today=False)
    now = now_iso()
    with transaction(conn):
        row = conn.execute(
            "SELECT * FROM daily_plans WHERE plan_id = ? AND plan_date = ?", (plan_id, today.isoformat())
        ).fetchone()
        existing_ids = courses.parse_episode_ids(row["episode_ids"]) if row else []
        existing_extra_ids = courses.parse_episode_ids(row["extra_ids"]) if row else []
        if row is not None and row["source"] == "manual" and not existing_extra_ids and existing_ids:
            legacy = _legacy_extra_ids(conn, plan, today, existing_ids)
            existing_extra_ids = [ep_id for ep_id in existing_ids if ep_id in legacy]
        exclude = set(existing_ids)
        remaining = [r for r in _select_remaining(conn, int(plan["course_id"])) if int(r["id"]) not in exclude]
        picked = remaining[:amount]
        if not picked:
            raise PlanError("没有更多未完成的剧集可以加入今天")
        picked_ids = [int(r["id"]) for r in picked]
        new_ids = existing_ids + picked_ids
        new_extra_ids = existing_extra_ids + picked_ids
        if row is None:
            conn.execute(
                """
                INSERT INTO daily_plans (plan_id, plan_date, episode_ids, extra_ids, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'manual', ?, ?)
                """,
                (plan_id, today.isoformat(), json.dumps(new_ids), json.dumps(new_extra_ids), now, now),
            )
        else:
            conn.execute(
                "UPDATE daily_plans SET episode_ids = ?, extra_ids = ?, source = 'manual', updated_at = ? WHERE plan_id = ? AND plan_date = ?",
                (json.dumps(new_ids), json.dumps(new_extra_ids), now, plan_id, today.isoformat()),
            )
        return len(picked)


def today_entries(conn, today: date, freeze: bool = True) -> list[dict]:
    if freeze:
        materialize_active_plans(conn, today, freeze_today=True)
    plans = conn.execute(
        """
        SELECT p.*, c.title AS course_title
        FROM plans p JOIN courses c ON c.id = p.course_id
        WHERE p.status = 'active' AND p.start_date <= ?
        ORDER BY p.id
        """,
        (today.isoformat(),),
    ).fetchall()
    result = []
    for plan in plans:
        row = conn.execute(
            "SELECT * FROM daily_plans WHERE plan_id = ? AND plan_date = ?", (plan["id"], today.isoformat())
        ).fetchone()
        if row is None:
            continue
        entry = _build_day_entry(
            conn,
            plan,
            today,
            courses.parse_episode_ids(row["episode_ids"]),
            kind="snapshot",
            today=today,
            snapshot_source=row["source"],
            extra_ids=courses.parse_episode_ids(row["extra_ids"]),
        )
        if entry is not None:
            result.append(entry)
    return result


def _grid_bounds(year: int, month: int) -> tuple[date, date, date, date]:
    first = date(year, month, 1)
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    last = next_first - timedelta(days=1)
    grid_start = first - timedelta(days=first.weekday())
    grid_end = grid_start + timedelta(days=41)
    return first, last, grid_start, grid_end


def _simulate_future(conn, plan, start: date, end: date | None, today: date) -> list[tuple[date, list[int]]]:
    if plan["status"] != "active":
        return []
    course_id = int(plan["course_id"])
    weekdays = set(int(x) for x in plan["weekdays"].split(",") if x)
    per_day = int(plan["episodes_per_day"])
    rest_days = _rest_days(conn, plan["id"])
    pauses = _plan_pauses(conn, plan["id"])
    plan_start = parse_date(plan["start_date"])
    cursor = max(start, plan_start, today + timedelta(days=1))
    remaining = _select_remaining(conn, course_id)
    if not remaining:
        return []
    result: list[tuple[date, list[int]]] = []
    safety = 0
    while remaining and safety < 2000:
        safety += 1
        if end is not None and cursor > end:
            break
        if _is_study_day(cursor, weekdays, rest_days, pauses):
            picked = remaining[:per_day]
            remaining = remaining[per_day:]
            result.append((cursor, [int(r["id"]) for r in picked]))
        cursor += timedelta(days=1)
    return result


def projected_finish_date(conn, plan, today: date) -> date | None:
    simulated = _simulate_future(conn, plan, today + timedelta(days=1), None, today)
    if not simulated:
        return None
    return simulated[-1][0]


def next_task_date(conn, today: date) -> date | None:
    """在没有任何今日任务时，找出下一次有学习任务的日期（休息日提示用）。"""
    rows = conn.execute(
        "SELECT * FROM plans WHERE status = 'active' AND start_date <= ? ORDER BY id", (today.isoformat(),)
    ).fetchall()
    earliest: date | None = None
    for plan in rows:
        simulated = _simulate_future(conn, plan, today + timedelta(days=1), None, today)
        if simulated:
            day = simulated[0][0]
            if earliest is None or day < earliest:
                earliest = day
    return earliest


def month_calendar(conn, year: int, month: int, today: date) -> dict:
    first, last, grid_start, grid_end = _grid_bounds(year, month)
    materialize_active_plans(conn, today, freeze_today=True)

    plans = conn.execute(
        """
        SELECT p.*, c.title AS course_title
        FROM plans p JOIN courses c ON c.id = p.course_id
        ORDER BY p.id
        """
    ).fetchall()
    events: dict[str, list[dict]] = {}

    for plan in plans:
        index_map = _ready_index_map(conn, int(plan["course_id"]))
        snapshots = conn.execute(
            "SELECT * FROM daily_plans WHERE plan_id = ? AND plan_date BETWEEN ? AND ? ORDER BY plan_date",
            (plan["id"], grid_start.isoformat(), grid_end.isoformat()),
        ).fetchall()
        for snap in snapshots:
            plan_date = parse_date(snap["plan_date"])
            if plan_date > today:
                continue
            entry = _build_day_entry(
                conn,
                plan,
                plan_date,
                courses.parse_episode_ids(snap["episode_ids"]),
                kind="snapshot",
                today=today,
                snapshot_source=snap["source"],
                index_map=index_map,
                extra_ids=courses.parse_episode_ids(snap["extra_ids"]),
            )
            if entry is not None:
                events.setdefault(snap["plan_date"], []).append(entry)

        if plan["status"] == "active":
            for day, ids in _simulate_future(conn, plan, grid_start, grid_end, today):
                entry = _build_day_entry(
                    conn,
                    plan,
                    day,
                    ids,
                    kind="future",
                    today=today,
                    snapshot_source="predicted",
                    index_map=index_map,
                )
                if entry is not None:
                    events.setdefault(day.isoformat(), []).append(entry)

    active_plans = [p for p in plans if p["status"] == "active"]
    remaining_by_plan = {}
    for plan in active_plans:
        remaining_by_plan[plan["id"]] = len(_select_remaining(conn, int(plan["course_id"])))

    days = []
    for offset in range(42):
        day = grid_start + timedelta(days=offset)
        iso = day.isoformat()
        day_events = events.get(iso, [])
        rest = False
        if not day_events:
            for plan in active_plans:
                if remaining_by_plan.get(plan["id"], 0) <= 0:
                    continue
                check_from = max(today, parse_date(plan["start_date"]))
                if day < check_from:
                    continue
                weekdays = set(int(x) for x in plan["weekdays"].split(",") if x)
                if not _is_study_day(day, weekdays, _rest_days(conn, plan["id"]), _plan_pauses(conn, plan["id"])):
                    rest = True
                    break
        days.append(
            {
                "date": day,
                "iso": iso,
                "day": day.day,
                "in_month": day.month == month and day.year == year,
                "events": day_events,
                "rest": rest,
                "is_today": day == today,
                "is_past": day < today,
            }
        )

    current_plans = []
    for plan in plans:
        if plan["status"] not in ("active", "paused"):
            continue
        detail_summary = courses.course_progress(conn, int(plan["course_id"]))
        weekdays = [int(x) for x in plan["weekdays"].split(",") if x]
        finish = None
        if plan["status"] == "active":
            finish = projected_finish_date(conn, plan, today)
        current_plans.append(
            {
                "plan": plan,
                "course_id": plan["course_id"],
                "course_title": plan["course_title"],
                "tone": courses.course_tone(plan["course_id"]),
                "weekdays": weekdays,
                "weekdays_label": weekdays_to_text(weekdays),
                "start_date": parse_date(plan["start_date"]),
                "summary": detail_summary,
                "projected_finish": finish,
                "remaining_count": remaining_by_plan.get(plan["id"], len(_select_remaining(conn, int(plan["course_id"])))),
            }
        )

    prev_month = date(year - 1, 12, 1) if month == 1 else date(year, month - 1, 1)
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return {
        "year": year,
        "month": month,
        "first": first,
        "last": last,
        "grid_start": grid_start,
        "grid_end": grid_end,
        "weekday_headers": [WEEKDAY_SHORT_CN[i] for i in range(7)],
        "days": days,
        "prev": f"{prev_month.year:04d}-{prev_month.month:02d}",
        "next": f"{next_month.year:04d}-{next_month.month:02d}",
        "is_current_month": (today.year == year and today.month == month),
        "current_plans": current_plans,
    }


def month_title(year: int, month: int) -> str:
    return f"{year}年{month}月"


def today_label(today: date) -> str:
    return format_date_cn(today)
