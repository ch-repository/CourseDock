from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

from app.db import connect_db, init_db_path, transaction
from app.services import courses as course_service, plans, progress as progress_service
from app.timeutil import combine_local, local_today, to_iso
from tests.util import csrf_of, insert_course_with_episodes, insert_episode, login_client, make_app

TZ = "Asia/Shanghai"
MON = date(2026, 1, 5)  # Monday
TUE = date(2026, 1, 6)
WED = date(2026, 1, 7)
THU = date(2026, 1, 8)
FRI = date(2026, 1, 9)
SAT = date(2026, 1, 10)
SUN = date(2026, 1, 11)
NEXT_MON = date(2026, 1, 12)


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    yield app, conn
    conn.close()


def mark_done(conn, episode_id, day, hour="12:00"):
    progress_service.set_completed(conn, episode_id, True)
    ts = to_iso(combine_local(day, hour, TZ))
    with transaction(conn):
        conn.execute(
            "UPDATE progress SET completed_at = ?, last_watched_at = ?, updated_at = ? WHERE episode_id = ?",
            (ts, ts, ts, episode_id),
        )


def mark_skipped(conn, episode_id, day, hour="12:00"):
    progress_service.set_skipped(conn, episode_id, True)
    ts = to_iso(combine_local(day, hour, TZ))
    with transaction(conn):
        conn.execute(
            "UPDATE progress SET skipped_at = ?, updated_at = ? WHERE episode_id = ?",
            (ts, ts, episode_id),
        )


def snapshot_ids(conn, plan_id, day):
    row = conn.execute(
        "SELECT episode_ids FROM daily_plans WHERE plan_id = ? AND plan_date = ?", (plan_id, day.isoformat())
    ).fetchone()
    return json.loads(row["episode_ids"]) if row else None


def snapshot_dates(conn, plan_id):
    return [r["plan_date"] for r in conn.execute("SELECT plan_date FROM daily_plans WHERE plan_id = ? ORDER BY plan_date", (plan_id,))]


def calendar_event(cal, day):
    cell = next(d for d in cal["days"] if d["iso"] == day.isoformat())
    return cell, cell["events"]


def entry_ids(entry):
    return [e["id"] for e in entry["episodes"]]


def test_normalizers_and_labels():
    assert plans.normalize_weekdays(" 5,1 3 ") == [1, 3, 5]
    assert plans.normalize_weekdays([7, 7, "2"]) == [2, 7]
    for bad in ([], "", [0], [8], ["x"], None):
        with pytest.raises(plans.PlanError):
            plans.normalize_weekdays(bad)
    assert plans.normalize_episodes_per_day("3") == 3
    for bad in (0, 51, "x", None, -1):
        with pytest.raises(plans.PlanError):
            plans.normalize_episodes_per_day(bad)
    assert plans.weekdays_to_text([1, 2, 3, 4, 5, 6, 7]) == "每天"
    assert plans.weekdays_to_text([1, 2, 3, 4, 5]) == "工作日"
    assert plans.weekdays_to_text([6, 7]) == "周末"
    assert plans.weekdays_to_text([1, 3, 5]) == "周一、周三、周五"
    assert plans.episode_range_label([3, 4, 5]) == "第 3–5 集"
    assert plans.episode_range_label([2]) == "第 2 集"
    assert plans.episode_range_label([1, 4, 7]) == "第 1、4、7 集"
    assert plans.episode_range_label([1, 3, 5, 7]) == "4 集"
    assert plans.episode_range_label([]) == ""


def test_today_freezes_and_backlog_shifts_forward(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=10, title="积压课程")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    assert snapshot_dates(conn, plan_id) == [MON.isoformat()]
    assert snapshot_ids(conn, plan_id, MON) == eps[0:2]

    # today's plan is frozen: opening it again or editing plan settings doesn't change it
    entries = plans.today_entries(conn, MON)
    assert len(entries) == 1
    assert entry_ids(entries[0]) == eps[0:2]
    assert entries[0]["status"] == "today" and entries[0]["is_today"] is True
    assert entries[0]["range_label"] == "第 1–2 集"
    assert entries[0]["link"] == f"/courses/{course_id}?ep={eps[0]}"
    plans.update_plan(conn, plan_id, [1, 2, 3, 4, 5, 6, 7], 5)
    plans.materialize_plan(conn, plan_id, MON)
    assert snapshot_ids(conn, plan_id, MON) == eps[0:2]
    plans.update_plan(conn, plan_id, [1, 2, 3, 4, 5, 6, 7], 2)

    # nothing completed: two days later the backlog shifts forward and history stays missed
    cal = plans.month_calendar(conn, 2026, 1, WED)
    assert len(cal["days"]) == 42
    assert cal["grid_start"] == date(2025, 12, 29)
    assert cal["grid_end"] == date(2026, 2, 8)
    assert cal["prev"] == "2025-12" and cal["next"] == "2026-02"
    assert cal["is_current_month"] is True

    cell_mon, events_mon = calendar_event(cal, MON)
    assert cell_mon["in_month"] and events_mon[0]["status"] == "missed"
    assert all(e["status"] == "pending" for e in events_mon[0]["episodes"])
    cell_tue, events_tue = calendar_event(cal, TUE)
    assert events_tue[0]["status"] == "missed"
    assert entry_ids(events_tue[0]) == eps[0:2]
    cell_wed, events_wed = calendar_event(cal, WED)
    assert events_wed[0]["status"] == "today" and events_wed[0]["is_today"] is True
    assert entry_ids(events_wed[0]) == eps[0:2]
    # future days keep predicting from the earliest unfinished episode
    _, events_thu = calendar_event(cal, THU)
    assert events_thu[0]["kind"] == "future" and events_thu[0]["status"] == "upcoming"
    assert entry_ids(events_thu[0]) == eps[0:2]
    _, events_fri = calendar_event(cal, FRI)
    assert entry_ids(events_fri[0]) == eps[2:4]
    assert cal["current_plans"][0]["projected_finish"] == date(2026, 1, 12)  # 5 study days from Jan 8
    assert cal["current_plans"][0]["remaining_count"] == 10

    # freeze new day: Jan 6 gets ep1-2, Jan 7 was already frozen
    entries_tue = plans.today_entries(conn, TUE)
    assert snapshot_ids(conn, plan_id, TUE) == eps[0:2]
    assert snapshot_dates(conn, plan_id) == [MON.isoformat(), TUE.isoformat(), WED.isoformat()]
    assert entry_ids(entries_tue[0]) == eps[0:2] and entries_tue[0]["status"] == "today"


def test_on_time_history_late_completion_and_extra_today(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=10, title="按计划学习")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)

    # Mon: ep1-2 on time
    assert plans.today_entries(conn, MON)[0]["status"] == "today"
    mark_done(conn, eps[0], MON)
    mark_done(conn, eps[1], MON)
    entries = plans.today_entries(conn, MON)
    assert entries[0]["status"] == "done" and entries[0]["done_count"] == 2
    # completing today's episodes does NOT auto-add more
    assert entry_ids(entries[0]) == eps[0:2]

    # Tue: picks ep3-4, done on time
    entries = plans.today_entries(conn, TUE)
    assert entry_ids(entries[0]) == eps[2:4]
    mark_done(conn, eps[2], TUE)
    mark_done(conn, eps[3], TUE)

    # Wed: picks ep5-6, left undone
    wed = plans.today_entries(conn, WED)[0]
    assert entry_ids(wed) == eps[4:6] and wed["status"] == "today"

    # Thu: still frozen as ep5-6 because they are the earliest unfinished; then finished late
    thu = plans.today_entries(conn, THU)[0]
    assert entry_ids(thu) == eps[4:6]
    mark_done(conn, eps[4], THU)
    mark_done(conn, eps[5], THU)

    cal = plans.month_calendar(conn, 2026, 1, THU)
    _, mon_ev = calendar_event(cal, MON)
    assert mon_ev[0]["status"] == "done"
    assert [e["status"] for e in mon_ev[0]["episodes"]] == ["done", "done"]
    _, tue_ev = calendar_event(cal, TUE)
    assert tue_ev[0]["status"] == "done" and [e["status"] for e in tue_ev[0]["episodes"]] == ["done", "done"]
    _, wed_ev = calendar_event(cal, WED)
    assert wed_ev[0]["status"] == "missed"
    assert [e["status"] for e in wed_ev[0]["episodes"]] == ["late", "late"]
    assert wed_ev[0]["done_count"] == 0 and wed_ev[0]["pending_count"] == 2
    _, thu_ev = calendar_event(cal, THU)
    assert thu_ev[0]["status"] == "done" and thu_ev[0]["is_today"] is True
    assert [e["status"] for e in thu_ev[0]["episodes"]] == ["done", "done"]
    # early-completed episodes vanish from future predictions
    _, fri_ev = calendar_event(cal, FRI)
    assert entry_ids(fri_ev[0]) == eps[6:8]
    _, sat_ev = calendar_event(cal, SAT)
    assert entry_ids(sat_ev[0]) == eps[8:10]
    _, sun_ev = calendar_event(cal, SUN)
    assert sun_ev == []  # 4 episodes remain, all scheduled by Saturday
    assert cal["current_plans"][0]["projected_finish"] == SAT
    assert cal["current_plans"][0]["remaining_count"] == 4

    # extra episodes for today are appended only on request and never auto-added later
    added = plans.add_extra_to_today(conn, plan_id, THU, count=2)
    assert added == 2
    entry = plans.today_entries(conn, THU)[0]
    assert entry_ids(entry) == eps[4:8]
    assert entry["source"] == "manual"
    assert [e["status"] for e in entry["episodes"]] == ["done", "done", "pending", "pending"]
    # base plan is complete; extra episodes still pending do not reopen the day
    assert entry["status"] == "done"
    assert (entry["planned_count"], entry["planned_done_count"], entry["planned_pending_count"]) == (2, 2, 0)
    assert (entry["extra_count"], entry["extra_done_count"], entry["extra_pending_count"]) == (2, 0, 2)
    assert [e["is_extra"] for e in entry["episodes"]] == [False, False, True, True]
    # the two pending extras become the earliest unfinished episodes, so Friday's forecast repeats them
    cal2 = plans.month_calendar(conn, 2026, 1, THU)
    _, fri_ev = calendar_event(cal2, FRI)
    assert entry_ids(fri_ev[0]) == eps[6:8]
    # the default count uses episodes_per_day; the last two episodes are appended on request
    assert plans.add_extra_to_today(conn, plan_id, THU) == 2  # plan default = 2
    assert entry_ids(plans.today_entries(conn, THU)[0]) == eps[4:10]
    with pytest.raises(plans.PlanError):
        plans.add_extra_to_today(conn, plan_id, THU)
    # with every episode watched today, the forecast is empty and nothing is auto-added
    for ep in eps[6:10]:
        mark_done(conn, ep, THU)
    final_entry = plans.today_entries(conn, THU)[0]
    assert len(final_entry["episodes"]) == 6
    assert final_entry["status"] == "done" and final_entry["pending_count"] == 0
    assert final_entry["planned_done_count"] == 2 and final_entry["extra_done_count"] == 4
    assert final_entry["extra_pending_count"] == 0
    cal3 = plans.month_calendar(conn, 2026, 1, THU)
    assert calendar_event(cal3, FRI)[1] == []
    assert cal3["current_plans"][0]["projected_finish"] is None


def test_extra_does_not_turn_completed_plan_day_into_missed(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=12, title="加餐判定")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    assert plans.add_extra_to_today(conn, plan_id, MON, count=2) == 2
    row = conn.execute(
        "SELECT * FROM daily_plans WHERE plan_id = ? AND plan_date = ?", (plan_id, MON.isoformat())
    ).fetchone()
    assert json.loads(row["extra_ids"]) == eps[2:4]

    # 周一完成计划内 2 集 + 1 集加餐，最后一集加餐留到周二
    for ep_id in (eps[0], eps[1], eps[2]):
        mark_done(conn, ep_id, MON)
    mon_entry = plans.today_entries(conn, MON)[0]
    assert mon_entry["status"] == "done"
    assert (
        mon_entry["planned_count"],
        mon_entry["planned_done_count"],
        mon_entry["planned_pending_count"],
    ) == (2, 2, 0)
    assert (
        mon_entry["extra_count"],
        mon_entry["extra_done_count"],
        mon_entry["extra_pending_count"],
    ) == (2, 1, 1)
    assert [e["is_extra"] for e in mon_entry["episodes"]] == [False, False, True, True]

    # 周二先顺延没看完的加餐；之后看历史，周一仍算完成，延期完成的只是加餐那一集
    tue = plans.today_entries(conn, TUE)[0]
    assert entry_ids(tue) == eps[3:5]
    mark_done(conn, eps[3], TUE)
    mark_done(conn, eps[4], TUE)
    cal = plans.month_calendar(conn, 2026, 1, TUE)
    _, mon_ev = calendar_event(cal, MON)
    ev = mon_ev[0]
    assert ev["status"] == "done"
    assert [e["status"] for e in ev["episodes"]] == ["done", "done", "done", "late"]
    assert ev["done_count"] == 3 and ev["pending_count"] == 1
    assert ev["planned_pending_count"] == 0 and ev["required_pending_count"] == 0
    assert ev["extra_pending_count"] == 1


def test_extra_day_still_missed_when_planned_quota_unfinished(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=6, title="加餐未完成计划")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    plans.add_extra_to_today(conn, plan_id, MON, count=2)
    # 只完成计划内 1 集和 1 集加餐，计划内仍有 1 集未完成
    mark_done(conn, eps[0], MON)
    mark_done(conn, eps[2], MON)
    cal = plans.month_calendar(conn, 2026, 1, TUE)
    _, mon_ev = calendar_event(cal, MON)
    ev = mon_ev[0]
    assert ev["status"] == "missed"
    assert ev["planned_done_count"] == 1 and ev["planned_pending_count"] == 1
    assert ev["extra_done_count"] == 1 and ev["extra_pending_count"] == 1
    assert ev["required_pending_count"] == 1


def test_legacy_manual_snapshot_without_extra_ids_infers_extras(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=6, title="旧快照兼容")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    plans.add_extra_to_today(conn, plan_id, MON, count=2)
    # 模拟旧版本只写了 source='manual'、没有 extra_ids 的快照
    with transaction(conn):
        conn.execute(
            "UPDATE daily_plans SET extra_ids = '[]' WHERE plan_id = ? AND plan_date = ?",
            (plan_id, MON.isoformat()),
        )
    for ep_id in (eps[0], eps[1], eps[2]):
        mark_done(conn, ep_id, MON)
    cal = plans.month_calendar(conn, 2026, 1, TUE)
    _, mon_ev = calendar_event(cal, MON)
    ev = mon_ev[0]
    assert ev["source"] == "manual"
    assert [e["is_extra"] for e in ev["episodes"]] == [False, False, True, True]
    assert ev["status"] == "done"
    assert ev["planned_done_count"] == 2
    assert ev["extra_done_count"] == 1 and ev["extra_pending_count"] == 1


def test_init_db_migrates_legacy_daily_plans_table(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    conn = connect_db(db_path)
    conn.executescript(
        """
        CREATE TABLE daily_plans (
            plan_id INTEGER NOT NULL,
            plan_date TEXT NOT NULL,
            episode_ids TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'auto',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (plan_id, plan_date)
        );
        INSERT INTO daily_plans (plan_id, plan_date, episode_ids, source, created_at, updated_at)
        VALUES (1, '2026-01-05', '[1, 2]', 'manual', '2026-01-05T00:00:00Z', '2026-01-05T00:00:00Z');
        """
    )
    conn.close()
    init_db_path(db_path)
    init_db_path(db_path)
    conn = connect_db(db_path)
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(daily_plans)").fetchall()}
    row = conn.execute("SELECT episode_ids, extra_ids FROM daily_plans").fetchone()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    assert "extra_ids" in columns
    assert row["episode_ids"] == "[1, 2]" and row["extra_ids"] == "[]"
    assert version == 2


def test_extra_on_rest_day_creates_manual_snapshot(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=4, title="休息日加餐")
    # only weekends are study days; MON is a Monday, so today has no snapshot
    plan_id = plans.create_plan(conn, course_id, MON, [6, 7], 1, today=MON)
    assert plans.today_entries(conn, MON) == []
    assert snapshot_ids(conn, plan_id, MON) is None

    added = plans.add_extra_to_today(conn, plan_id, MON, count=1)
    assert added == 1
    entry = plans.today_entries(conn, MON)[0]
    assert entry_ids(entry) == eps[0:1] and entry["source"] == "manual"
    assert entry["planned_count"] == 0 and entry["extra_count"] == 1
    assert [e["is_extra"] for e in entry["episodes"]] == [True]
    # while the extra episode is unfinished it stays first in line for Saturday
    cal = plans.month_calendar(conn, 2026, 1, MON)
    cell = next(d for d in cal["days"] if d["iso"] == SAT.isoformat())
    assert cell["events"] and entry_ids(cell["events"][0]) == eps[0:1]
    tue_cell = next(d for d in cal["days"] if d["iso"] == TUE.isoformat())
    assert tue_cell["events"] == [] and tue_cell["rest"] is True
    # finishing it moves Saturday's prediction to the next unfinished episode
    mark_done(conn, eps[0], MON)
    cal = plans.month_calendar(conn, 2026, 1, MON)
    cell = next(d for d in cal["days"] if d["iso"] == SAT.isoformat())
    assert entry_ids(cell["events"][0]) == eps[1:2]


def test_early_completion_removes_episodes_from_future(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=8, title="提前完成")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    assert entry_ids(plans.today_entries(conn, MON)[0]) == eps[0:2]
    for ep in eps[0:4]:
        mark_done(conn, ep, MON)

    cal = plans.month_calendar(conn, 2026, 1, MON)
    today_entry = plans.today_entries(conn, MON)[0]
    assert entry_ids(today_entry) == eps[0:2]  # today stays exactly as frozen
    _, tue_ev = calendar_event(cal, TUE)
    assert entry_ids(tue_ev[0]) == eps[4:6]
    _, wed_ev = calendar_event(cal, WED)
    assert entry_ids(wed_ev[0]) == eps[6:8]
    assert cal["current_plans"][0]["projected_finish"] == WED
    _, thu_ev = calendar_event(cal, THU)
    assert thu_ev == []


def test_weekdays_rest_days_future_start_and_edit(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=8, title="工作日计划")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5], 2, today=MON)
    assert snapshot_ids(conn, plan_id, MON) == eps[0:2]
    # finish today's episodes so predictions move on to the next ones
    mark_done(conn, eps[0], MON)
    mark_done(conn, eps[1], MON)

    cal = plans.month_calendar(conn, 2026, 1, MON)
    assert entry_ids(calendar_event(cal, TUE)[1][0]) == eps[2:4]
    assert entry_ids(calendar_event(cal, WED)[1][0]) == eps[4:6]
    assert entry_ids(calendar_event(cal, THU)[1][0]) == eps[6:8]
    fri_cell, fri_ev = calendar_event(cal, FRI)
    assert fri_ev == []  # no episodes left
    sat_cell, _ = calendar_event(cal, SAT)
    sun_cell, _ = calendar_event(cal, SUN)
    assert sat_cell["rest"] is True and sun_cell["rest"] is True
    assert cal["current_plans"][0]["projected_finish"] == THU
    assert cal["current_plans"][0]["weekdays_label"] == "工作日"

    # rest day moves predictions forward
    plans.add_rest_day(conn, plan_id, WED, MON)
    cal = plans.month_calendar(conn, 2026, 1, MON)
    wed_cell, wed_ev = calendar_event(cal, WED)
    assert wed_ev == [] and wed_cell["rest"] is True
    assert entry_ids(calendar_event(cal, TUE)[1][0]) == eps[2:4]
    assert entry_ids(calendar_event(cal, THU)[1][0]) == eps[4:6]
    assert entry_ids(calendar_event(cal, FRI)[1][0]) == eps[6:8]
    assert cal["current_plans"][0]["projected_finish"] == FRI

    # rest day cannot be today/past or before plan start
    for bad in (MON, date(2026, 1, 4)):
        with pytest.raises(plans.PlanError):
            plans.add_rest_day(conn, plan_id, bad, MON)

    plans.remove_rest_day(conn, plan_id, WED)
    cal = plans.month_calendar(conn, 2026, 1, MON)
    assert entry_ids(calendar_event(cal, WED)[1][0]) == eps[4:6]

    # changing weekdays/per-day only affects days after today; today's snapshot stays frozen
    plans.update_plan(conn, plan_id, [5, 6, 7], 1)  # FRI? (Jan 9 is Friday=5), Sat, Sun
    cal = plans.month_calendar(conn, 2026, 1, MON)
    assert snapshot_ids(conn, plan_id, MON) == eps[0:2]  # frozen; no longer a study day under new settings
    assert calendar_event(cal, TUE)[1] == []
    tue_cell, _ = calendar_event(cal, TUE)
    assert tue_cell["rest"] is True
    fri_ev = calendar_event(cal, FRI)[1]
    assert entry_ids(fri_ev[0]) == eps[2:3]  # today's ep1-2 are done, so prediction starts at ep3
    assert cal["current_plans"][0]["weekdays_label"] == "周五、周六、周日"
    # 6 remaining, 1/day on Fri/Sat/Sun: Jan 9, 10, 11, 16, 17, 18
    assert cal["current_plans"][0]["projected_finish"] == date(2026, 1, 18)
    # an old rest-day request under the new settings no longer blocks anything
    plans.remove_rest_day(conn, plan_id, WED)

    # a plan that starts in the future does not create snapshots or predictions before its start
    c2, eps2 = insert_course_with_episodes(conn, n=5, title="未来开课")
    plan2 = plans.create_plan(conn, c2, NEXT_MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    assert [e for e in plans.today_entries(conn, MON) if e["plan_id"] == plan2] == []
    assert snapshot_dates(conn, plan2) == []
    cal2 = plans.month_calendar(conn, 2026, 1, MON)
    assert cal2["current_plans"][1]["remaining_count"] == 5
    assert [e for e in calendar_event(cal2, SUN)[1] if e["plan_id"] == plan2] == []
    mon2_cell, mon2_ev = calendar_event(cal2, NEXT_MON)
    plan2_ev = [e for e in mon2_ev if e["plan_id"] == plan2]
    assert plan2_ev and entry_ids(plan2_ev[0]) == eps2[0:2]
    with pytest.raises(plans.PlanError):
        plans.add_extra_to_today(conn, plan2, MON)
    with pytest.raises(plans.PlanError):
        plans.add_rest_day(conn, plan2, SAT, MON)  # before start date
    with pytest.raises(plans.PlanError):
        plans.create_plan(conn, c2, MON - timedelta(days=1), [1], 1, today=MON)


def test_pause_resume_keeps_history_and_skips_paused_days(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=10, title="暂停恢复")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    mark_done(conn, eps[0], MON)
    mark_done(conn, eps[1], MON)

    # pause on Tue
    plans.pause_plan(conn, plan_id, TUE)
    assert plans.get_plan(conn, plan_id)["status"] == "paused"
    assert snapshot_dates(conn, plan_id) == [MON.isoformat()]
    assert plans.today_entries(conn, TUE) == []

    pause_row = conn.execute("SELECT * FROM plan_pauses WHERE plan_id = ?", (plan_id,)).fetchone()
    assert pause_row["start_date"] == TUE.isoformat() and pause_row["end_date"] is None
    with pytest.raises(plans.PlanError):
        plans.pause_plan(conn, plan_id, TUE)
    with pytest.raises(plans.PlanError):
        plans.add_extra_to_today(conn, plan_id, TUE)
    with pytest.raises(plans.PlanError):
        plans.add_rest_day(conn, plan_id, FRI, TUE)

    # while paused, no snapshots or predictions are created for skipped days
    cal = plans.month_calendar(conn, 2026, 1, THU)
    wed_cell, wed_ev = calendar_event(cal, WED)
    assert wed_ev == []
    assert cal["current_plans"][0]["plan"]["status"] == "paused"
    assert cal["current_plans"][0]["projected_finish"] is None
    assert cal["current_plans"][0]["remaining_count"] == 8
    _, mon_ev = calendar_event(cal, MON)
    assert mon_ev[0]["status"] == "done"  # history preserved

    # resume on Friday: Tue-Thu stay empty (not backfilled as missed), today gets earliest unfinished
    plans.resume_plan(conn, plan_id, FRI)
    pause_row = conn.execute("SELECT * FROM plan_pauses WHERE plan_id = ?", (plan_id,)).fetchone()
    assert pause_row["end_date"] == THU.isoformat()
    entries = plans.today_entries(conn, FRI)
    assert entry_ids(entries[0]) == eps[2:4]
    assert snapshot_dates(conn, plan_id) == [MON.isoformat(), FRI.isoformat()]
    cal = plans.month_calendar(conn, 2026, 1, FRI)
    for gap_day in (TUE, WED, THU):
        assert calendar_event(cal, gap_day)[1] == []
    assert cal["current_plans"][0]["projected_finish"] == date(2026, 1, 13)  # 8 remaining, 2/day from Sat Jan 10

    # next day continues normally; the resumed day's snapshot becomes on-time history
    mark_done(conn, eps[2], FRI)
    mark_done(conn, eps[3], FRI)
    sat = plans.today_entries(conn, SAT)
    assert entry_ids(sat[0]) == eps[4:6]
    cal = plans.month_calendar(conn, 2026, 1, SAT)
    _, fri_ev = calendar_event(cal, FRI)
    assert fri_ev[0]["status"] == "done"

    # same-day pause + resume leaves no gap and re-freezes today
    c2, eps2 = insert_course_with_episodes(conn, n=4, title="当天暂停")
    p2 = plans.create_plan(conn, c2, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    plans.pause_plan(conn, p2, MON)
    plans.resume_plan(conn, p2, MON)
    assert snapshot_ids(conn, p2, MON) == eps2[0:2]
    next_entries = plans.today_entries(conn, TUE)
    assert [e for e in next_entries if e["plan_id"] == p2][0]["status"] == "today"


def test_end_and_replace_plan(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=12, title="更换计划")
    plan1 = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    mark_done(conn, eps[0], MON)
    mark_done(conn, eps[1], MON)
    # residual snapshot for a future day should be removed when the plan ends
    plans.materialize_plan(conn, plan1, TUE)
    assert snapshot_ids(conn, plan1, TUE) == eps[2:4]

    # creating a new plan ends the current one but keeps its history (up to yesterday)
    plan2 = plans.create_plan(conn, course_id, TUE, [1, 2, 3, 4, 5, 6, 7], 1, today=TUE)
    assert plan1 != plan2
    p1 = plans.get_plan(conn, plan1)
    assert p1["status"] == "ended" and p1["ended_at"]
    assert snapshot_dates(conn, plan1) == [MON.isoformat()]
    assert snapshot_ids(conn, plan2, TUE) == eps[2:3]
    current = conn.execute("SELECT id FROM plans WHERE course_id = ? AND status IN ('active','paused')", (course_id,)).fetchall()
    assert [r["id"] for r in current] == [plan2]
    mark_done(conn, eps[2], TUE)

    cal = plans.month_calendar(conn, 2026, 1, TUE)
    _, mon_ev = calendar_event(cal, MON)
    assert [e["plan_id"] for e in mon_ev] == [plan1] and mon_ev[0]["status"] == "done"
    _, tue_ev = calendar_event(cal, TUE)
    assert [e["plan_id"] for e in tue_ev] == [plan2] and entry_ids(tue_ev[0]) == eps[2:3]
    _, wed_ev = calendar_event(cal, WED)
    assert entry_ids(wed_ev[0]) == eps[3:4]  # new pace: 1 per day

    # editing an ended plan is refused; ending a plan keeps history and removes today's snapshot
    with pytest.raises(plans.PlanError):
        plans.update_plan(conn, plan1, [1, 2], 2)
    plans.end_plan(conn, plan2, TUE)
    assert plans.get_plan(conn, plan2)["status"] == "ended"
    assert snapshot_ids(conn, plan2, TUE) is None
    with pytest.raises(plans.PlanError):
        plans.end_plan(conn, plan2, TUE)
    with pytest.raises(plans.PlanError):
        plans.resume_plan(conn, plan2, WED)
    cal = plans.month_calendar(conn, 2026, 1, WED)
    assert calendar_event(cal, TUE)[1] == []
    assert cal["current_plans"] == []

    # a course can have a fresh plan afterwards
    plan3 = plans.create_plan(conn, course_id, WED, [1, 2, 3, 4, 5, 6, 7], 3, today=WED)
    assert snapshot_ids(conn, plan3, WED) == eps[3:6]


def test_skipped_episodes_in_snapshot_and_planning(env):
    app, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=6, title="跳过课程")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)

    mark_skipped(conn, eps[0], MON)
    mark_done(conn, eps[1], MON)
    entries = plans.today_entries(conn, MON)
    assert [e["status"] for e in entries[0]["episodes"]] == ["skipped", "done"]
    assert entries[0]["done_count"] == 2 and entries[0]["pending_count"] == 0
    assert entries[0]["status"] == "done"

    # tomorrow's plan excludes skipped episodes; Jan 5 stays done in history
    tue = plans.today_entries(conn, TUE)
    assert entry_ids(tue[0]) == eps[2:4]
    cal = plans.month_calendar(conn, 2026, 1, TUE)
    _, mon_ev = calendar_event(cal, MON)
    assert mon_ev[0]["status"] == "done"
    assert [e["status"] for e in mon_ev[0]["episodes"]] == ["skipped", "done"]
    # while today's tasks are unfinished, tomorrow's prediction repeats them
    _, wed_ev = calendar_event(cal, WED)
    assert entry_ids(wed_ev[0]) == eps[2:4]
    # once Tuesday's episodes are done, Wednesday predicts the following pair
    mark_done(conn, eps[2], TUE)
    mark_done(conn, eps[3], TUE)
    cal = plans.month_calendar(conn, 2026, 1, TUE)
    _, wed_ev = calendar_event(cal, WED)
    assert entry_ids(wed_ev[0]) == eps[4:6]

    # all-skipped day also counts as done
    c2, eps2 = insert_course_with_episodes(conn, n=2, title="全部跳过")
    plans.create_plan(conn, c2, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    mark_skipped(conn, eps2[0], MON)
    mark_skipped(conn, eps2[1], MON)
    e2 = [e for e in plans.today_entries(conn, MON) if e["course_id"] == c2][0]
    assert e2["status"] == "done" and e2["done_count"] == 2


def test_http_plan_flows_and_dashboard(tmp_path):
    app = make_app(tmp_path)
    conn = connect_db(app.extensions["coursedock_config"].DATABASE_PATH)
    course_id, eps = insert_course_with_episodes(conn, n=6, title="网页计划课程")
    conn.close()
    client = login_client(app)
    today = local_today(TZ)
    csrf = csrf_of(client)

    page = client.get("/plans/new")
    assert page.status_code == 200
    page_html = page.get_data(as_text=True)
    assert 'id="plan-page-data"' in page_html
    assert f'name="course_id" value="{course_id}"' in page_html
    assert "网页计划课程" in page_html
    match = re.search(r'<script id="plan-page-data" type="application/json">(.*?)</script>', page_html, re.S)
    page_json = json.loads(match.group(1))
    assert any(opt["title"] == "网页计划课程" for opt in page_json["course_options"])

    # invalid submissions keep the form with an error
    bad_days = client.post("/plans/new", data={"csrf_token": csrf, "course_id": course_id, "start_date": today.isoformat(), "episodes_per_day": 2})
    assert bad_days.status_code == 400 and "至少选择一个学习日" in bad_days.get_data(as_text=True)
    bad_date = client.post(
        "/plans/new",
        data={"csrf_token": csrf, "course_id": course_id, "start_date": (today - timedelta(days=1)).isoformat(), "weekdays": ["1"], "episodes_per_day": 1},
    )
    assert bad_date.status_code == 400 and "不能早于今天" in bad_date.get_data(as_text=True)

    resp = client.post(
        "/plans/new",
        data={"csrf_token": csrf, "course_id": course_id, "start_date": today.isoformat(), "weekdays": ["1", "2", "3", "4", "5", "6", "7"], "episodes_per_day": "2"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/calendar?month={today.isoformat()[:7]}")
    row = conn_db(app).execute("SELECT * FROM plans WHERE course_id = ?", (course_id,)).fetchone()
    plan_id = row["id"]
    assert row["status"] == "active" and row["episodes_per_day"] == 2

    cal_page = client.get(f"/calendar?month={today.isoformat()[:7]}")
    assert cal_page.status_code == 200
    html = cal_page.get_data(as_text=True)
    assert "网页计划课程" in html
    assert 'id="calendar-data"' in html
    # calendar JSON should carry today's frozen snapshot
    match = re.search(r'<script id="calendar-data" type="application/json">(.*?)</script>', html, re.S)
    cal_json = json.loads(match.group(1))
    assert cal_json["today"] == today.isoformat()
    today_cell = cal_json["days"][today.isoformat()]
    assert today_cell["events"][0]["plan_id"] == plan_id
    assert today_cell["events"][0]["status"] == "today"
    assert today_cell["events"][0]["total_count"] == 2
    assert len(today_cell["events"][0]["episodes"]) == 2
    assert "今天" in html

    # dashboard shows today's tasks
    dash = client.get("/")
    assert dash.status_code == 200
    dash_html = dash.get_data(as_text=True)
    assert "网页计划课程" in dash_html

    # extra episodes to today through the form
    resp = client.post(f"/plans/{plan_id}/today/add", data={"csrf_token": csrf, "count": "1"})
    assert resp.status_code == 302
    dates = snapshot_dates(conn_db(app), plan_id)
    assert dates == [today.isoformat()]
    ids = snapshot_ids(conn_db(app), plan_id, today)
    assert len(ids) == 3
    cal_after = client.get(f"/calendar?month={today.isoformat()[:7]}").get_data(as_text=True)
    match = re.search(r'<script id="calendar-data" type="application/json">(.*?)</script>', cal_after, re.S)
    after_ev = json.loads(match.group(1))["days"][today.isoformat()]["events"][0]
    assert after_ev["planned_count"] == 2 and after_ev["extra_count"] == 1
    assert [e["is_extra"] for e in after_ev["episodes"]] == [False, False, True]
    dash_after = client.get("/").get_data(as_text=True)
    assert "今日加餐 0/1" in dash_after
    assert "待学 2 集 · 加餐 1 集" in dash_after

    # update / rest day / pause / resume / end
    resp = client.post(f"/plans/{plan_id}/update", data={"csrf_token": csrf, "weekdays": ["6", "7"], "episodes_per_day": "3"})
    assert resp.status_code == 302
    row = conn_db(app).execute("SELECT weekdays, episodes_per_day FROM plans WHERE id = ?", (plan_id,)).fetchone()
    assert row["weekdays"] == "6,7" and row["episodes_per_day"] == 3

    tomorrow = (today + timedelta(days=1)).isoformat()
    resp = client.post(f"/plans/{plan_id}/rest-days", data={"csrf_token": csrf, "action": "add", "rest_date": tomorrow})
    assert resp.status_code == 302
    assert conn_db(app).execute("SELECT COUNT(*) AS c FROM plan_rest_days WHERE plan_id = ?", (plan_id,)).fetchone()["c"] == 1
    resp = client.post(f"/plans/{plan_id}/rest-days", data={"csrf_token": csrf, "action": "remove", "rest_date": tomorrow})
    assert conn_db(app).execute("SELECT COUNT(*) AS c FROM plan_rest_days WHERE plan_id = ?", (plan_id,)).fetchone()["c"] == 0
    resp = client.post(f"/plans/{plan_id}/rest-days", data={"csrf_token": csrf, "action": "add", "rest_date": today.isoformat()})
    assert conn_db(app).execute("SELECT COUNT(*) AS c FROM plan_rest_days WHERE plan_id = ?", (plan_id,)).fetchone()["c"] == 0
    resp = client.post(f"/plans/{plan_id}/rest-days", data={"csrf_token": csrf, "action": "add", "rest_date": "not-a-date"})
    assert resp.status_code == 302

    client.post(f"/plans/{plan_id}/pause", data={"csrf_token": csrf})
    assert conn_db(app).execute("SELECT status FROM plans WHERE id = ?", (plan_id,)).fetchone()["status"] == "paused"
    client.post(f"/plans/{plan_id}/resume", data={"csrf_token": csrf})
    assert conn_db(app).execute("SELECT status FROM plans WHERE id = ?", (plan_id,)).fetchone()["status"] == "active"
    client.post(f"/plans/{plan_id}/end", data={"csrf_token": csrf})
    assert conn_db(app).execute("SELECT status FROM plans WHERE id = ?", (plan_id,)).fetchone()["status"] == "ended"

    # no episodes course / all-done course cannot get a new plan
    conn = conn_db(app)
    empty_course = course_service.create_course(conn, "空课程")
    resp = client.post("/plans/new", data={"csrf_token": csrf, "course_id": empty_course, "start_date": today.isoformat(), "weekdays": ["1"], "episodes_per_day": 1})
    assert resp.status_code == 400 and "还没有可播放的剧集" in resp.get_data(as_text=True)
    for ep in eps:
        progress_service.set_completed(conn, ep, True)
    resp = client.post("/plans/new", data={"csrf_token": csrf, "course_id": course_id, "start_date": today.isoformat(), "weekdays": ["1"], "episodes_per_day": 1})
    assert resp.status_code == 400 and "都已经完成或跳过" in resp.get_data(as_text=True)

    # invalid month parameter falls back gracefully
    assert client.get("/calendar?month=2026-13").status_code == 200
    assert client.get("/calendar?month=abcd").status_code == 200


def conn_db(app):
    return connect_db(app.extensions["coursedock_config"].DATABASE_PATH)
