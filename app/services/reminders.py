from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, time, timedelta

import requests

from ..db import transaction
from ..timeutil import (
    UTC,
    combine_local,
    format_date_cn,
    format_duration_cn,
    get_tz,
    now_iso,
    parse_clock,
    parse_iso,
    to_iso,
    utcnow,
    weekday_cn,
)
from . import plans

MAX_CARD_EPISODES = 15


def _http_post(url: str, payload: dict, timeout: int = 10):
    return requests.post(url, json=payload, timeout=timeout)


def feishu_configured(config) -> bool:
    return bool(config.FEISHU_WEBHOOK_URL)


def feishu_sign(secret: str, timestamp: int) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_today_payload(conn, config, today, test: bool = False) -> dict:
    entries = plans.today_entries(conn, today, freeze=True)
    base = config.APP_BASE_URL.rstrip("/")
    plan_items = []
    for entry in entries:
        plan_items.append(
            {
                "plan_id": entry["plan_id"],
                "course_id": entry["course_id"],
                "course_title": entry["course_title"],
                "link": f"{base}{entry['link']}",
                "range_label": entry["range_label"],
                "total_count": entry["total_count"],
                "done_count": entry["done_count"],
                "pending_count": entry["pending_count"],
                "total_duration": entry["total_duration"],
                "pending_duration": entry["pending_duration"],
                "episodes": [
                    {
                        "id": ep["id"],
                        "index": ep["index"],
                        "title": ep["title"],
                        "duration": ep["duration"],
                        "status": ep["status"],
                    }
                    for ep in entry["episodes"]
                ],
            }
        )
    if not plan_items:
        mode = "empty"
    elif all(p["pending_count"] == 0 for p in plan_items):
        mode = "done"
    else:
        mode = "remind"
    return {
        "version": 1,
        "date": today.isoformat(),
        "weekday": weekday_cn(today),
        "site_url": base,
        "today_link": f"{base}/",
        "calendar_link": f"{base}/calendar?month={today.year:04d}-{today.month:02d}",
        "plans": plan_items,
        "total_count": sum(p["total_count"] for p in plan_items),
        "pending_count": sum(p["pending_count"] for p in plan_items),
        "total_duration": sum(p["total_duration"] for p in plan_items),
        "pending_duration": sum(p["pending_duration"] for p in plan_items),
        "mode": mode,
        "test": test,
        "reminder_time": config.REMINDER_TIME,
        "generated_at": now_iso(),
    }


def _md_link_label(text: str) -> str:
    return text.replace("[", "［").replace("]", "］").replace("\n", " ").strip()


def _card_title(payload: dict) -> tuple[str, str]:
    mode = payload.get("mode")
    is_test = payload.get("test")
    if is_test:
        if mode == "empty":
            return "测试提醒 · 今日无学习任务", "grey"
        if mode == "done":
            return "测试提醒 · 今日任务已完成", "green"
        return "测试提醒 · 今日学习", "orange"
    if mode == "empty":
        return "今日无学习任务", "grey"
    if mode == "done":
        return "今日学习已完成", "green"
    return "今日学习提醒", "blue"


def build_feishu_card(payload: dict) -> dict:
    title, template = _card_title(payload)
    mode = payload.get("mode")
    date_text = format_date_cn(payload["date"])
    weekday = payload.get("weekday", "")
    elements: list[dict] = []

    if mode == "remind":
        stats = (
            f"**{date_text} {weekday}**\n"
            f"今天有 **{len(payload['plans'])} 门课程** 的学习安排，"
            f"还有 **{payload['pending_count']} 集** 待学习，预计需要 **{format_duration_cn(payload['pending_duration'])}**。"
        )
    elif mode == "done":
        stats = (
            f"**{date_text} {weekday}**\n"
            f"今天安排的 **{payload['total_count']} 集** 已全部完成，做得不错。"
        )
    else:
        stats = (
            f"**{date_text} {weekday}**\n"
            "今天没有安排学习任务，休息一下，或者去日历看看接下来的安排。"
        )
    if payload.get("test"):
        stats += "\n这是一条测试消息，不会影响今天的正式提醒。"
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": stats}})

    if payload.get("plans"):
        elements.append({"tag": "hr"})
    for item in payload.get("plans", []):
        if mode == "done":
            content = (
                f"**[{_md_link_label(item['course_title'])}]({item['link']})** · {item['range_label']}\n"
                f"计划 {item['total_count']} 集，已全部完成。"
            )
        elif mode == "remind":
            lines = []
            episodes = item["episodes"]
            for number, ep in enumerate(episodes[:MAX_CARD_EPISODES], start=1):
                suffix = ""
                if ep["status"] == "done":
                    suffix = "（已完成）"
                elif ep["status"] == "skipped":
                    suffix = "（已跳过）"
                title_ep = ep["title"].replace("\n", " ").strip()
                lines.append(f"{number}. {title_ep} · {format_duration_cn(ep['duration'])}{suffix}")
            if len(episodes) > MAX_CARD_EPISODES:
                lines.append(f"…… 另有 {len(episodes) - MAX_CARD_EPISODES} 集，请在学习页查看")
            duration = item["pending_duration"] or item["total_duration"]
            heading = (
                f"**[{_md_link_label(item['course_title'])}]({item['link']})**"
                f" · {item['range_label']} · 预计 {format_duration_cn(duration)}"
            )
            content = heading + "\n" + "\n".join(lines)
        else:
            content = ""
        if content:
            elements.append({"tag": "div", "text": {"tag": "lark_md", "content": content}})

    actions = []
    if mode == "remind" and payload.get("plans"):
        if len(payload["plans"]) == 1:
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "开始学习"},
                    "type": "primary",
                    "url": payload["plans"][0]["link"],
                }
            )
        else:
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "打开今日学习"},
                    "type": "primary",
                    "url": payload["today_link"],
                }
            )
    else:
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "打开自习坞"},
                "type": "primary",
                "url": payload["today_link"],
            }
        )
    actions.append(
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "学习日历"},
            "type": "default",
            "url": payload["calendar_link"],
        }
    )
    elements.append({"tag": "action", "actions": actions})
    footer = "自习坞 · 每日学习提醒"
    if payload.get("reminder_time") and not payload.get("test"):
        footer = f"自习坞 · 每天 {payload['reminder_time']} 自动提醒"
    elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": footer}]})

    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": template, "title": {"tag": "plain_text", "content": title}},
        "elements": elements,
    }


def build_feishu_message(config, payload: dict, timestamp: int | None = None) -> dict:
    message = {"msg_type": "interactive", "card": build_feishu_card(payload)}
    if config.FEISHU_WEBHOOK_SECRET:
        ts = int(timestamp if timestamp is not None else utcnow().timestamp())
        message["timestamp"] = str(ts)
        message["sign"] = feishu_sign(config.FEISHU_WEBHOOK_SECRET, ts)
    return message


def send_feishu_payload(config, payload: dict, timestamp: int | None = None) -> tuple[bool, str | None]:
    if not config.FEISHU_WEBHOOK_URL:
        return False, "尚未配置飞书 Webhook 地址（FEISHU_WEBHOOK_URL）"
    message = build_feishu_message(config, payload, timestamp=timestamp)
    try:
        response = _http_post(config.FEISHU_WEBHOOK_URL, message, timeout=10)
    except requests.RequestException as exc:
        return False, f"请求飞书失败：{exc.__class__.__name__}: {str(exc)[:200]}"
    except Exception as exc:
        return False, f"请求飞书失败：{exc.__class__.__name__}: {str(exc)[:200]}"
    if response.status_code != 200:
        return False, f"飞书返回 HTTP {response.status_code}"
    try:
        data = response.json()
    except ValueError:
        return False, "飞书返回了无法解析的响应"
    code = data.get("code")
    status_code = data.get("StatusCode")
    failed = (code is not None and code != 0) or (status_code is not None and status_code != 0)
    if failed:
        detail = data.get("msg") or data.get("StatusMessage") or "未知错误"
        return False, f"飞书返回错误：{detail}（code={code if code is not None else status_code}）"
    return True, None


def summarize_payload(payload: dict) -> str:
    mode = payload.get("mode")
    if mode == "empty":
        return "今日无学习任务"
    if mode == "done":
        return f"今日 {payload.get('total_count', 0)} 集任务已全部完成"
    return f"{len(payload.get('plans', []))} 门课程 · {payload.get('pending_count', 0)} 集待学"


def _insert_reminder(conn, remind_date: str, status: str, payload: dict, summary: str, now_iso_value: str, next_attempt_at: str | None = None) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO reminders (
            user_id, kind, remind_date, status, payload, summary, attempts, next_attempt_at,
            created_at, updated_at
        ) VALUES (1, 'daily', ?, ?, ?, ?, 0, ?, ?, ?)
        """,
        (
            remind_date,
            status,
            json.dumps(payload, ensure_ascii=False),
            summary,
            next_attempt_at,
            now_iso_value,
            now_iso_value,
        ),
    )


def run_reminder_tick(conn, config, now: datetime | None = None) -> dict:
    if not config.REMINDER_ENABLED:
        return {"action": "disabled"}
    if not config.FEISHU_WEBHOOK_URL:
        return {"action": "unconfigured"}
    try:
        parse_clock(config.REMINDER_TIME)
    except ValueError as exc:
        return {"action": "config_error", "error": str(exc)}

    tz = get_tz(config.TIMEZONE)
    now_utc = now or utcnow()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    now_utc = now_utc.astimezone(UTC)
    now_local = now_utc.astimezone(tz)
    today = now_local.date()
    today_key = today.isoformat()
    scheduled = combine_local(today, config.REMINDER_TIME, config.TIMEZONE)
    grace = timedelta(minutes=int(config.REMINDER_GRACE_MINUTES))
    now_text = to_iso(now_utc)

    stale_cutoff = to_iso(now_utc - timedelta(minutes=5))
    conn.execute(
        """
        UPDATE reminders
        SET status = 'failed', updated_at = ?, last_error = COALESCE(last_error, '上次发送过程被中断')
        WHERE status = 'sending' AND updated_at < ?
        """,
        (now_text, stale_cutoff),
    )

    if now_local < scheduled:
        return {"action": "before_time"}

    row = conn.execute(
        "SELECT * FROM reminders WHERE user_id = 1 AND kind = 'daily' AND remind_date = ?", (today_key,)
    ).fetchone()

    if row is None:
        payload = build_today_payload(conn, config, today)
        if now_local > scheduled + grace:
            _insert_reminder(
                conn,
                today_key,
                "missed",
                payload,
                "超过补发宽限期，未发送",
                now_text,
            )
            return {"action": "missed"}
        if payload["mode"] == "empty" and not config.REMINDER_NOTIFY_EMPTY:
            _insert_reminder(conn, today_key, "skipped", payload, "今日无学习任务", now_text)
            return {"action": "skipped_empty"}
        if payload["mode"] == "done" and config.REMINDER_DONE_MODE == "skip":
            _insert_reminder(conn, today_key, "skipped", payload, summarize_payload(payload), now_text)
            return {"action": "skipped_done"}
        _insert_reminder(
            conn,
            today_key,
            "pending",
            payload,
            summarize_payload(payload),
            now_text,
            next_attempt_at=now_text,
        )
        row = conn.execute(
            "SELECT * FROM reminders WHERE user_id = 1 AND kind = 'daily' AND remind_date = ?", (today_key,)
        ).fetchone()

    if row is None or row["status"] not in ("pending", "failed"):
        return {"action": row["status"] if row is not None else "none"}

    max_attempts = max(1, int(config.REMINDER_MAX_ATTEMPTS))
    if now_local > scheduled + grace:
        conn.execute(
            """
            UPDATE reminders
            SET status = 'missed', next_attempt_at = NULL, updated_at = ?,
                last_error = COALESCE(last_error, '超过补发宽限期，未发送')
            WHERE id = ? AND status IN ('pending', 'failed')
            """,
            (now_text, row["id"]),
        )
        return {"action": "missed"}
    if int(row["attempts"]) >= max_attempts:
        conn.execute(
            "UPDATE reminders SET status = 'failed', next_attempt_at = NULL, updated_at = ? WHERE id = ? AND status IN ('pending', 'failed')",
            (now_text, row["id"]),
        )
        return {"action": "exhausted"}
    if row["next_attempt_at"]:
        next_at = parse_iso(row["next_attempt_at"])
        if next_at is not None and now_utc < next_at:
            return {"action": "waiting_retry"}

    claimed = conn.execute(
        """
        UPDATE reminders
        SET status = 'sending', attempts = attempts + 1, updated_at = ?
        WHERE id = ? AND status IN ('pending', 'failed')
        """,
        (now_text, row["id"]),
    )
    if claimed.rowcount != 1:
        return {"action": "not_claimed"}

    try:
        payload = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        payload = {}

    ok, error = send_feishu_payload(config, payload)
    finished_at = to_iso(utcnow() if now is None else now_utc)
    if ok:
        conn.execute(
            """
            UPDATE reminders
            SET status = 'sent', sent_at = ?, updated_at = ?, next_attempt_at = NULL, last_error = NULL
            WHERE id = ?
            """,
            (finished_at, finished_at, row["id"]),
        )
        return {"action": "sent", "reminder_id": row["id"]}

    attempts = int(row["attempts"]) + 1
    if attempts >= max_attempts:
        conn.execute(
            "UPDATE reminders SET status = 'failed', last_error = ?, next_attempt_at = NULL, updated_at = ? WHERE id = ?",
            (error, finished_at, row["id"]),
        )
        return {"action": "failed", "error": error, "attempts": attempts}
    backoffs = list(config.REMINDER_RETRY_BACKOFF) or [30]
    delay = backoffs[min(attempts - 1, len(backoffs) - 1)]
    next_attempt = to_iso(now_utc + timedelta(seconds=delay))
    conn.execute(
        "UPDATE reminders SET status = 'failed', last_error = ?, next_attempt_at = ?, updated_at = ? WHERE id = ?",
        (error, next_attempt, finished_at, row["id"]),
    )
    return {"action": "retry_scheduled", "error": error, "attempts": attempts}


def send_test_reminder(conn, config, today) -> tuple[bool, str | None]:
    payload = build_today_payload(conn, config, today, test=True)
    return send_feishu_payload(config, payload)


def recent_reminders(conn, limit: int = 14) -> list:
    return conn.execute(
        "SELECT * FROM reminders WHERE user_id = 1 AND kind = 'daily' ORDER BY remind_date DESC LIMIT ?",
        (limit,),
    ).fetchall()
