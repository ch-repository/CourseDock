from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import date, timedelta

import pytest
import requests

from app.db import connect_db, transaction
from app.services import plans, progress as progress_service, reminders
from app.timeutil import combine_local, now_iso, to_iso
from tests.util import (
    build_config,
    csrf_of,
    insert_course_with_episodes,
    login_client,
    make_app,
)

TZ = "Asia/Shanghai"
MON = date(2026, 1, 5)
TUE = date(2026, 1, 6)
WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/hook-token-secret-xyz"
SECRET = "signing-secret-xyz"


def at(day, clock="20:00", seconds=0, minutes=0):
    from datetime import datetime, time as dtime

    from app.timeutil import get_tz

    parts = [int(x) for x in clock.split(":")]
    hour = parts[0]
    minute = parts[1] if len(parts) > 1 else 0
    second = parts[2] if len(parts) > 2 else 0
    return datetime.combine(day, dtime(hour, minute, second), tzinfo=get_tz(TZ)) + timedelta(seconds=seconds, minutes=minutes)


@pytest.fixture
def env(tmp_path):
    app = make_app(
        tmp_path,
        FEISHU_WEBHOOK_URL=WEBHOOK,
        FEISHU_WEBHOOK_SECRET=SECRET,
        REMINDER_TIME="20:00",
        REMINDER_GRACE_MINUTES=180,
        REMINDER_MAX_ATTEMPTS=3,
        REMINDER_RETRY_BACKOFF=(30, 120),
    )
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    yield app, cfg, conn
    conn.close()


class Sender:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.calls = []

    def __call__(self, config, payload, timestamp=None):
        self.calls.append({"config": config, "payload": json.loads(json.dumps(payload)), "timestamp": timestamp})
        if self.outcomes:
            return self.outcomes[min(len(self.calls) - 1, len(self.outcomes) - 1)]
        return True, None


def reminder_rows(conn):
    return conn.execute("SELECT * FROM reminders ORDER BY id").fetchall()


def mark_done(conn, episode_id, day, hour="12:00"):
    progress_service.set_completed(conn, episode_id, True)
    ts = to_iso(combine_local(day, hour, TZ))
    with transaction(conn):
        conn.execute("UPDATE progress SET completed_at = ?, last_watched_at = ?, updated_at = ? WHERE episode_id = ?", (ts, ts, ts, episode_id))


def test_payload_snapshot_and_card_content(env):
    app, cfg, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=4, durations=[600, 1200, 1800, 900], title="飞书[测试]课程")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    mark_done(conn, eps[0], MON)

    payload = reminders.build_today_payload(conn, cfg, MON)
    assert payload["version"] == 1
    assert payload["date"] == MON.isoformat() and payload["weekday"] == "星期一"
    assert payload["mode"] == "remind" and payload["test"] is False
    assert payload["site_url"] == "https://study.example.test"
    assert payload["today_link"] == "https://study.example.test/"
    assert payload["calendar_link"] == "https://study.example.test/calendar?month=2026-01"
    assert payload["reminder_time"] == "20:00"
    assert len(payload["plans"]) == 1
    item = payload["plans"][0]
    assert item["course_id"] == course_id and item["plan_id"] == plan_id
    # deep link targets the first pending episode, not just the course home
    assert item["link"] == f"https://study.example.test/courses/{course_id}?ep={eps[1]}"
    assert item["range_label"] == "第 1–2 集"
    assert item["total_count"] == 2 and item["done_count"] == 1 and item["pending_count"] == 1
    assert item["total_duration"] == 1800 and item["pending_duration"] == 1200
    assert [(e["id"], e["status"]) for e in item["episodes"]] == [(eps[0], "done"), (eps[1], "pending")]
    assert payload["total_count"] == 2 and payload["pending_count"] == 1
    assert payload["pending_duration"] == 1200

    card = reminders.build_feishu_card(payload)
    text = json.dumps(card, ensure_ascii=False)
    assert card["header"]["title"]["content"] == "今日学习提醒"
    assert card["header"]["template"] == "blue"
    assert card["config"]["wide_screen_mode"] is True
    assert "飞书［测试］课程" in text and "飞书[测试]课程" not in text  # markdown link brackets escaped
    assert f"/courses/{course_id}?ep={eps[1]}" in text
    assert "（已完成）" in text and "待学习" in text
    assert "20 分钟" in text  # 1200s pending duration
    actions = [el for el in card["elements"] if el["tag"] == "action"][0]["actions"]
    assert actions[0]["text"]["content"] == "开始学习"
    assert actions[0]["url"] == item["link"]
    assert actions[1]["url"] == payload["calendar_link"]
    assert "20:00" in json.dumps(card["elements"][-1], ensure_ascii=False)

    # multiple plans -> generic dashboard button
    c2, eps2 = insert_course_with_episodes(conn, n=2, durations=[300, 300], title="第二门课")
    plans.create_plan(conn, c2, MON, [1, 2, 3, 4, 5, 6, 7], 1, today=MON)
    payload2 = reminders.build_today_payload(conn, cfg, MON)
    assert len(payload2["plans"]) == 2
    card2 = reminders.build_feishu_card(payload2)
    actions2 = [el for el in card2["elements"] if el["tag"] == "action"][0]["actions"]
    assert actions2[0]["text"]["content"] == "打开今日学习" and actions2[0]["url"] == payload2["today_link"]
    assert "2 门课程" in json.dumps(card2, ensure_ascii=False)

    # done mode
    mark_done(conn, eps[1], MON)
    # second plan's single episode is eps2[0]; mark both it and eps2[1]? per_day=1, only one scheduled
    done_payload = reminders.build_today_payload(conn, cfg, MON)
    assert done_payload["plans"][0]["pending_count"] == 0
    assert done_payload["mode"] == "remind"  # second course still has a pending task
    mark_done(conn, eps2[0], MON)
    done_payload = reminders.build_today_payload(conn, cfg, MON)
    assert done_payload["mode"] == "done" and done_payload["pending_count"] == 0
    done_card = reminders.build_feishu_card(done_payload)
    assert done_card["header"]["title"]["content"] == "今日学习已完成"
    assert done_card["header"]["template"] == "green"
    assert "全部完成" in json.dumps(done_card, ensure_ascii=False)

    # empty mode + test variants (a day before any plan starts)
    empty_payload = reminders.build_today_payload(conn, cfg, MON - timedelta(days=1))
    assert empty_payload["mode"] == "empty" and empty_payload["plans"] == []
    empty_card = reminders.build_feishu_card(empty_payload)
    assert empty_card["header"]["title"]["content"] == "今日无学习任务"
    assert empty_card["header"]["template"] == "grey"
    test_payload = reminders.build_today_payload(conn, cfg, MON, test=True)
    assert test_payload["test"] is True
    test_card = reminders.build_feishu_card(test_payload)
    assert test_card["header"]["title"]["content"] == "测试提醒 · 今日任务已完成"
    assert "测试消息" in json.dumps(test_card, ensure_ascii=False)
    test_empty = reminders.build_feishu_card(dict(empty_payload, test=True))
    assert test_empty["header"]["title"]["content"] == "测试提醒 · 今日无学习任务"
    test_remind = reminders.build_feishu_card(dict(payload, test=True))
    assert test_remind["header"]["title"]["content"] == "测试提醒 · 今日学习"


def test_feishu_signing_and_response_parsing(env, monkeypatch):
    app, cfg, conn = env
    payload = {"mode": "empty", "date": MON.isoformat(), "weekday": "星期一", "plans": [], "total_count": 0, "pending_count": 0,
               "total_duration": 0, "pending_duration": 0, "today_link": "https://x/", "calendar_link": "https://x/calendar", "test": False}

    expected = base64.b64encode(
        hmac.new(f"{1700000000}\n{SECRET}".encode("utf-8"), digestmod=hashlib.sha256).digest()
    ).decode("utf-8")
    assert reminders.feishu_sign(SECRET, 1700000000) == expected

    message = reminders.build_feishu_message(cfg, payload, timestamp=1700000000)
    assert message["msg_type"] == "interactive"
    assert message["timestamp"] == "1700000000" and message["sign"] == expected
    assert message["card"]["header"]["title"]["content"] == "今日无学习任务"

    cfg.FEISHU_WEBHOOK_SECRET = ""
    unsigned = reminders.build_feishu_message(cfg, payload, timestamp=1700000000)
    assert "timestamp" not in unsigned and "sign" not in unsigned
    cfg.FEISHU_WEBHOOK_SECRET = SECRET

    class FakeResponse:
        def __init__(self, status_code=200, data=None, bad_json=False):
            self.status_code = status_code
            self._data = data
            self._bad_json = bad_json

        def json(self):
            if self._bad_json:
                raise ValueError("not json")
            return self._data

    calls = []

    def fake_post(url, payload, timeout=10):
        calls.append((url, payload, timeout))
        return fake_post.response

    monkeypatch.setattr(reminders, "_http_post", fake_post)

    fake_post.response = FakeResponse(200, {"code": 0, "msg": "success"})
    assert reminders.send_feishu_payload(cfg, payload, timestamp=123) == (True, None)
    url, sent, timeout = calls[-1]
    assert url == WEBHOOK and timeout == 10
    assert sent["timestamp"] == "123" and sent["sign"] == reminders.feishu_sign(SECRET, 123)

    fake_post.response = FakeResponse(200, {"StatusCode": 0, "StatusMessage": "success"})
    assert reminders.send_feishu_payload(cfg, payload) == (True, None)

    fake_post.response = FakeResponse(200, {"code": 19021, "msg": "sign match fail"})
    ok, err = reminders.send_feishu_payload(cfg, payload)
    assert ok is False and "sign match fail" in err and "19021" in err

    fake_post.response = FakeResponse(200, {"StatusCode": 9499, "StatusMessage": "Bad Request"})
    ok, err = reminders.send_feishu_payload(cfg, payload)
    assert ok is False and "Bad Request" in err and "9499" in err

    fake_post.response = FakeResponse(500, {})
    ok, err = reminders.send_feishu_payload(cfg, payload)
    assert ok is False and "HTTP 500" in err

    fake_post.response = FakeResponse(200, bad_json=True)
    ok, err = reminders.send_feishu_payload(cfg, payload)
    assert ok is False and "无法解析" in err

    def raise_post(url, payload=None, timeout=10):
        raise requests.Timeout("timed out")

    monkeypatch.setattr(reminders, "_http_post", raise_post)
    ok, err = reminders.send_feishu_payload(cfg, payload)
    assert ok is False and "请求飞书失败" in err and "Timeout" in err

    cfg.FEISHU_WEBHOOK_URL = ""
    ok, err = reminders.send_feishu_payload(cfg, payload)
    assert ok is False and "尚未配置" in err


def test_tick_before_time_sends_once_and_dedupes(env, monkeypatch):
    app, cfg, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=4, title="提醒课程")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    sender = Sender()
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "19:59:59"))["action"] == "before_time"
    assert sender.calls == [] and reminder_rows(conn) == []

    result = reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))
    assert result["action"] == "sent"
    rows = reminder_rows(conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "sent" and row["attempts"] == 1
    assert row["remind_date"] == MON.isoformat() and row["kind"] == "daily"
    assert row["sent_at"] and row["next_attempt_at"] is None and row["last_error"] is None
    assert row["summary"] == "1 门课程 · 2 集待学"
    stored = json.loads(row["payload"])
    assert stored["mode"] == "remind" and stored["pending_count"] == 2
    assert len(sender.calls) == 1 and sender.calls[0]["payload"] == stored

    # repeated ticks on the same day never resend
    for now in (at(MON, "20:00:05"), at(MON, "20:30:00"), at(MON, "23:59:59")):
        assert reminders.run_reminder_tick(conn, cfg, now=now)["action"] == "sent"
    assert len(sender.calls) == 1
    assert len(reminder_rows(conn)) == 1

    # the next day is a fresh reminder; with no active plan left it is skipped instead of sent
    plans.end_plan(conn, plan_id, TUE)
    assert reminders.run_reminder_tick(conn, cfg, now=at(TUE, "20:00:00"))["action"] == "skipped_empty"
    rows = reminder_rows(conn)
    assert len(rows) == 2 and rows[1]["status"] == "skipped" and len(sender.calls) == 1

    # the database itself rejects a second row for the same day
    with pytest.raises(Exception):
        conn.execute(
            "INSERT INTO reminders (user_id, kind, remind_date, status, payload, summary, created_at, updated_at) VALUES (1, 'daily', ?, 'sent', '{}', 'x', ?, ?)",
            (MON.isoformat(), now_iso(), now_iso()),
        )


def test_tick_retries_with_backoff_and_keeps_payload_snapshot(env, monkeypatch):
    app, cfg, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=6, title="重试课程")
    plan_id = plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 2, today=MON)
    sender = Sender([(False, "飞书返回错误：rate limited（code=11232）"), (False, "请求飞书失败：ConnectionError"), (True, None)])
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    r1 = reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))
    assert r1["action"] == "retry_scheduled" and r1["attempts"] == 1
    row = reminder_rows(conn)[0]
    assert row["status"] == "failed" and row["attempts"] == 1
    assert row["next_attempt_at"] == to_iso(at(MON, "20:00:30"))
    assert "rate limited" in row["last_error"]
    assert len(sender.calls) == 1

    # the plan changes after the first failed attempt, but retries keep using the stored snapshot
    plans.add_extra_to_today(conn, plan_id, MON, count=2)
    plans.add_rest_day(conn, plan_id, TUE, MON)

    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:10"))["action"] == "waiting_retry"
    assert len(sender.calls) == 1
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:29"))["action"] == "waiting_retry"

    r2 = reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:30"))
    assert r2["action"] == "retry_scheduled" and r2["attempts"] == 2
    row = reminder_rows(conn)[0]
    assert row["attempts"] == 2 and row["status"] == "failed"
    assert row["next_attempt_at"] == to_iso(at(MON, "20:00:30") + timedelta(seconds=120))
    assert "ConnectionError" in row["last_error"]

    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:01:30"))["action"] == "waiting_retry"
    r3 = reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:02:30"))
    assert r3["action"] == "sent"
    row = reminder_rows(conn)[0]
    assert row["status"] == "sent" and row["attempts"] == 3 and row["sent_at"] and row["last_error"] is None
    assert len(sender.calls) == 3

    # every attempt sent the exact same snapshot (total_count=2), not the updated plan (total 4)
    first = sender.calls[0]["payload"]
    assert first["total_count"] == 2
    assert all(call["payload"] == first for call in sender.calls)
    assert json.loads(row["payload"]) == first

    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:10:00"))["action"] == "sent"
    assert len(sender.calls) == 3


def test_tick_exhausts_attempts(env, monkeypatch):
    app, cfg, conn = env
    course_id, _ = insert_course_with_episodes(conn, n=2, title="失败课程")
    plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 1, today=MON)
    sender = Sender([(False, "请求飞书失败：ServerDisconnected")])
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))["action"] == "retry_scheduled"
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:30"))["action"] == "retry_scheduled"
    r3 = reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:02:30"))
    assert r3["action"] == "failed" and r3["attempts"] == 3
    row = reminder_rows(conn)[0]
    assert row["status"] == "failed" and row["attempts"] == 3 and row["next_attempt_at"] is None
    assert "ServerDisconnected" in row["last_error"]

    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:10:00"))["action"] == "exhausted"
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "21:00:00"))["action"] == "exhausted"
    assert len(sender.calls) == 3


def test_grace_window_missed_and_catch_up(env, monkeypatch):
    app, cfg, conn = env
    course_id, _ = insert_course_with_episodes(conn, n=3, title="宽限课程")
    plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 1, today=MON)
    sender = Sender()
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    # just past 20:00 + 180 minutes -> missed, nothing sent
    res = reminders.run_reminder_tick(conn, cfg, now=at(MON, "23:00:01"))
    assert res["action"] == "missed"
    row = reminder_rows(conn)[0]
    assert row["status"] == "missed" and row["attempts"] == 0 and row["sent_at"] is None
    assert "宽限期" in row["summary"] or "宽限期" in (row["last_error"] or "")
    assert sender.calls == []
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "23:30:00"))["action"] == "missed"
    assert len(sender.calls) == 0

    # next day inside the grace window is still sent (catch-up after downtime)
    res = reminders.run_reminder_tick(conn, cfg, now=at(TUE, "22:59:00"))
    assert res["action"] == "sent" and len(sender.calls) == 1
    assert sender.calls[0]["payload"]["date"] == TUE.isoformat()

    # pending row that passes the grace window while retrying becomes missed
    cfg.REMINDER_GRACE_MINUTES = 180
    c3, _ = insert_course_with_episodes(conn, n=2, title="过期重试")
    plans.create_plan(conn, c3, MON + timedelta(days=2), [1, 2, 3, 4, 5, 6, 7], 1, today=MON)
    day3 = MON + timedelta(days=2)
    sender_fail = Sender([(False, "boom")])
    monkeypatch.setattr(reminders, "send_feishu_payload", sender_fail)
    assert reminders.run_reminder_tick(conn, cfg, now=at(day3, "20:00:00"))["action"] == "retry_scheduled"
    res = reminders.run_reminder_tick(conn, cfg, now=at(day3, "23:30:00"))
    assert res["action"] == "missed"
    row3 = conn.execute("SELECT * FROM reminders WHERE remind_date = ?", (day3.isoformat(),)).fetchone()
    assert row3["status"] == "missed" and row3["next_attempt_at"] is None and "boom" in row3["last_error"]


def test_disabled_unconfigured_and_bad_config(env, monkeypatch):
    app, cfg, conn = env
    sender = Sender()
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    cfg.REMINDER_ENABLED = False
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))["action"] == "disabled"
    cfg.REMINDER_ENABLED = True
    cfg.FEISHU_WEBHOOK_URL = ""
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))["action"] == "unconfigured"
    cfg.FEISHU_WEBHOOK_URL = WEBHOOK
    cfg.REMINDER_TIME = "25:00"
    result = reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))
    assert result["action"] == "config_error" and result["error"]
    assert sender.calls == [] and reminder_rows(conn) == []


def test_empty_and_done_modes(env, monkeypatch):
    app, cfg, conn = env
    sender = Sender()
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    # no plans -> skipped, no send
    assert reminders.run_reminder_tick(conn, cfg, now=at(MON, "20:00:00"))["action"] == "skipped_empty"
    row = reminder_rows(conn)[0]
    assert row["status"] == "skipped" and row["summary"] == "今日无学习任务" and sender.calls == []

    # with REMINDER_NOTIFY_EMPTY enabled, an empty day sends a summary card
    cfg.REMINDER_NOTIFY_EMPTY = True
    assert reminders.run_reminder_tick(conn, cfg, now=at(TUE, "20:00:00"))["action"] == "sent"
    assert len(sender.calls) == 1
    assert sender.calls[0]["payload"]["mode"] == "empty"
    cfg.REMINDER_NOTIFY_EMPTY = False

    # done mode default (summary) sends a congratulation card
    course_id, eps = insert_course_with_episodes(conn, n=2, title="完成课程")
    plans.create_plan(conn, course_id, date(2026, 1, 7), [1, 2, 3, 4, 5, 6, 7], 2, today=date(2026, 1, 7))
    day = date(2026, 1, 7)
    mark_done(conn, eps[0], day)
    mark_done(conn, eps[1], day)
    res = reminders.run_reminder_tick(conn, cfg, now=at(day, "20:00:00"))
    assert res["action"] == "sent"
    payload = sender.calls[-1]["payload"]
    assert payload["mode"] == "done" and payload["pending_count"] == 0
    card = reminders.build_feishu_card(payload)
    assert card["header"]["title"]["content"] == "今日学习已完成"

    # REMINDER_DONE_MODE=skip records a skipped row instead
    cfg.REMINDER_DONE_MODE = "skip"
    c2, eps2 = insert_course_with_episodes(conn, n=1, title="完成跳过课程")
    day2 = date(2026, 1, 8)
    plans.create_plan(conn, c2, day2, [1, 2, 3, 4, 5, 6, 7], 1, today=day2)
    mark_done(conn, eps2[0], day2)
    before = len(sender.calls)
    assert reminders.run_reminder_tick(conn, cfg, now=at(day2, "20:00:00"))["action"] == "skipped_done"
    assert len(sender.calls) == before
    row = conn.execute("SELECT * FROM reminders WHERE remind_date = ?", (day2.isoformat(),)).fetchone()
    assert row["status"] == "skipped" and "全部完成" in row["summary"]


def test_stale_sending_rows_are_recovered(env, monkeypatch):
    app, cfg, conn = env
    course_id, _ = insert_course_with_episodes(conn, n=2, title="中断恢复")
    plans.create_plan(conn, course_id, MON, [1, 2, 3, 4, 5, 6, 7], 1, today=MON)
    sender = Sender()
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    payload = reminders.build_today_payload(conn, cfg, MON)
    now = at(MON, "20:00:00")
    # a fresh 'sending' row is left alone (another worker may be mid-request)
    conn.execute(
        "INSERT INTO reminders (user_id, kind, remind_date, status, payload, summary, attempts, created_at, updated_at) VALUES (1, 'daily', ?, 'sending', ?, 'x', 1, ?, ?)",
        (MON.isoformat(), json.dumps(payload), to_iso(now), to_iso(now)),
    )
    assert reminders.run_reminder_tick(conn, cfg, now=now + timedelta(minutes=1))["action"] == "sending"
    assert sender.calls == []

    # after five minutes without an update, the row is recovered and retried
    res = reminders.run_reminder_tick(conn, cfg, now=now + timedelta(minutes=6))
    assert res["action"] == "sent"
    row = reminder_rows(conn)[0]
    assert row["status"] == "sent" and row["attempts"] == 2
    assert len(sender.calls) == 1


def test_test_reminder_endpoint_and_settings_redaction(env, monkeypatch):
    app, cfg, conn = env
    course_id, eps = insert_course_with_episodes(conn, n=2, title="设置页课程")
    plans.create_plan(conn, course_id, date(2026, 1, 5), [1, 2, 3, 4, 5, 6, 7], 2, today=date(2026, 1, 5))
    sender = Sender()
    monkeypatch.setattr(reminders, "send_feishu_payload", sender)

    client = login_client(app)
    csrf = {"X-CSRF-Token": csrf_of(client)}
    assert client.post("/api/reminders/test", json={}).status_code == 403

    resp = client.post("/api/reminders/test", json={}, headers=csrf)
    assert resp.status_code == 200, resp.get_json()
    assert "已发送" in resp.get_json()["message"]
    assert len(sender.calls) == 1
    test_payload = sender.calls[0]["payload"]
    assert test_payload["test"] is True
    assert test_payload["date"] == date.today().isoformat() or test_payload["date"] >= "2026-12-26"
    # sending a test must not consume today's real reminder row
    assert reminder_rows(conn) == []

    sender.outcomes = [(False, "签名校验失败")]
    sender.calls.clear()
    resp = client.post("/api/reminders/test", json={}, headers=csrf)
    assert resp.status_code == 502
    assert "签名校验失败" in resp.get_json()["error"]

    cfg.FEISHU_WEBHOOK_URL = ""
    resp = client.post("/api/reminders/test", json={}, headers=csrf)
    assert resp.status_code == 400 and "尚未配置" in resp.get_json()["error"]

    # settings page never exposes the webhook URL or signing secret, even after reminders were logged
    cfg.FEISHU_WEBHOOK_URL = WEBHOOK
    sender.outcomes = []
    reminders.run_reminder_tick(conn, cfg, now=at(date(2026, 1, 5), "20:00:00"))
    html = client.get("/settings").get_data(as_text=True)
    assert "hook-token-secret-xyz" not in html
    assert WEBHOOK not in html
    assert SECRET not in html
    assert "已配置" in html
    # the reminder history renders the date with a weekday instead of crashing on string dates
    assert "1月5日" in html and "周一" in html
