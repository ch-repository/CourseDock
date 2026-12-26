from __future__ import annotations

import json
import math
import re

import pytest

from app.db import connect_db, transaction
from app.services import courses, progress as progress_service
from app.timeutil import local_today
from tests.util import (
    csrf_of,
    insert_course,
    insert_course_with_episodes,
    insert_episode,
    login_client,
    make_app,
)


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    yield app, conn
    conn.close()


def _row(conn, episode_id):
    return conn.execute(
        """
        SELECT e.duration_seconds, e.status,
               COALESCE(p.position_seconds, 0) AS position_seconds,
               COALESCE(p.max_position_seconds, 0) AS max_position_seconds,
               COALESCE(p.completed, 0) AS completed,
               COALESCE(p.skipped, 0) AS skipped
        FROM episodes e LEFT JOIN progress p ON p.episode_id = e.id WHERE e.id = ?
        """,
        (episode_id,),
    ).fetchone()


def test_completion_rules_and_monotonic_max(env):
    app, conn = env
    course_id, ids = insert_course_with_episodes(conn, n=2, durations=[1000, 600])
    long_ep, short_ep = ids

    p = progress_service.record_progress(conn, long_ep, 300)
    assert p["position_seconds"] == 300 and p["max_position_seconds"] == 300 and not p["completed"]

    # rewinding keeps the furthest position
    p = progress_service.record_progress(conn, long_ep, 200)
    assert p["position_seconds"] == 200 and p["max_position_seconds"] == 300 and not p["completed"]

    # 85% without ended is not enough (threshold is 90%)
    p = progress_service.record_progress(conn, long_ep, 850)
    assert not p["completed"]

    # 95% + ended within the last 60 seconds completes it
    p = progress_service.record_progress(conn, long_ep, 950, ended=True)
    assert p["completed"] and p["completed_at"]

    # replaying an already completed episode keeps it completed
    p = progress_service.record_progress(conn, long_ep, 10)
    assert p["completed"] and p["position_seconds"] == 10 and p["max_position_seconds"] == 950

    # natural end near the end completes even below 90% when the tail is <= 60s
    p = progress_service.record_progress(conn, short_ep, 500, ended=True)
    assert not p["completed"]  # 500/600 = 83%, 100s left
    p = progress_service.record_progress(conn, short_ep, 545, ended=True)
    assert p["completed"]  # 545/600 = 90.8% actually above threshold; use dedicated 1000s episode below too

    # explicit boundary: 1000s video, ended at 950 completes via near-end rule (950 < 900? no - 95% >= 90%)
    # verify near-end only path with a 900s video: 840s is 93.3%... pick 800s -> 90% boundary
    ep_boundary = insert_episode(conn, course_id, "临界", 9000, duration=1000.0)
    p = progress_service.record_progress(conn, ep_boundary, 899.9, ended=True)
    assert not p["completed"]
    # 899.9 is below 900 threshold, ended and remaining 100.1 > 60 -> not complete yet

    # clamp to duration
    p = progress_service.record_progress(conn, ep_boundary, 99999, ended=False)
    assert p["position_seconds"] == 1000 and p["completed"]

    # invalid inputs
    for bad in (-5, float("nan"), float("inf"), "abc", None, True):
        with pytest.raises(progress_service.ProgressError):
            progress_service.record_progress(conn, long_ep, bad)

    # non-ready episodes cannot record progress
    pending = insert_episode(conn, course_id, "未就绪", 10000, duration=100.0, status="processing")
    with pytest.raises(progress_service.ProgressError):
        progress_service.record_progress(conn, pending, 10)
    with pytest.raises(progress_service.ProgressError):
        progress_service.set_completed(conn, pending, True)


def test_near_end_rule_below_ninety_percent(env):
    app, conn = env
    course_id = insert_course(conn, "自然播完")
    # 300s video: 90% = 270s. Near-end rule requires max >= 240 and remaining <= 60s -> >= 240.
    ep = insert_episode(conn, course_id, "300 秒", 1000, duration=300.0)
    p = progress_service.record_progress(conn, ep, 239, ended=True)
    assert not p["completed"]
    p = progress_service.record_progress(conn, ep, 245, ended=False)
    assert not p["completed"]  # reached max 245 but not ended
    p = progress_service.record_progress(conn, ep, 200, ended=True)
    assert p["completed"]  # ended=True while max_position (245) is within 60s of the end


def test_weighted_progress_and_resume_selection(env):
    app, conn = env
    course_id, ids = insert_course_with_episodes(conn, n=2, durations=[100, 300])
    ep1, ep2 = ids
    pending = insert_episode(conn, course_id, "处理中", 9000, duration=0.0, status="processing")

    s = courses.course_progress(conn, course_id)
    assert s["ready_count"] == 2 and s["total_episode_count"] == 3 and s["processing_count"] == 1
    assert s["percent"] == 0 and s["first_unfinished_id"] == ep1 and s["current_index"] == 1
    assert s["resume_episode_id"] == ep1

    progress_service.record_progress(conn, ep1, 60)
    s = courses.course_progress(conn, course_id)
    assert s["percent"] == 15  # 60 / 400
    assert s["watched_seconds"] == 60

    progress_service.set_completed(conn, ep1, True)
    s = courses.course_progress(conn, course_id)
    assert s["percent"] == 25  # 100 / 400
    assert s["first_unfinished_id"] == ep2 and s["current_index"] == 2

    progress_service.record_progress(conn, ep2, 120)
    s = courses.course_progress(conn, course_id)
    assert s["percent"] == 55  # (100 + 120) / 400
    assert s["first_unfinished_id"] == ep2
    assert s["resume_episode_id"] == ep2  # last watched and partially watched
    assert s["last_watched_id"] == ep2

    # last watched finished episode falls back to the first unfinished one
    c2, [a, b] = insert_course_with_episodes(conn, n=2, durations=[100, 100], title="回退")
    progress_service.record_progress(conn, a, 30)
    progress_service.set_completed(conn, b, True)
    s2 = courses.course_progress(conn, c2)
    assert s2["last_watched_id"] == b
    assert s2["resume_episode_id"] == a
    assert s2["first_unfinished_id"] == a

    # incomplete episodes never report 100% (below-threshold progress tops out in the 90s)
    progress_service.record_progress(conn, a, 89.9)
    s2 = courses.course_progress(conn, c2)
    assert 0.9 < s2["fraction"] < 1.0
    assert s2["percent"] == int(round(s2["fraction"] * 100)) and s2["percent"] < 100
    assert not s2["all_completed"]
    progress_service.set_completed(conn, a, True)
    s2 = courses.course_progress(conn, c2)
    assert s2["percent"] == 100 and s2["all_completed"]

    # the non-ready episode never affects the weighted percentage
    s = courses.course_progress(conn, course_id)
    assert s["ready_count"] == 2 and s["percent"] == 55


def test_manual_complete_skip_and_restore(env):
    app, conn = env
    course_id, ids = insert_course_with_episodes(conn, n=3, durations=[200, 200, 200])
    ep1, ep2, ep3 = ids

    p = progress_service.set_completed(conn, ep1, True)
    assert p["completed"] and p["position_seconds"] == 200 and p["max_position_seconds"] == 200 and p["completed_at"]

    p = progress_service.set_completed(conn, ep1, False)
    assert not p["completed"] and p["position_seconds"] == 0 and p["max_position_seconds"] == 0 and p["completed_at"] is None

    # skip ep2 after partial watch; position is preserved
    progress_service.record_progress(conn, ep2, 50)
    p = progress_service.set_skipped(conn, ep2, True)
    assert p["skipped"] and not p["completed"] and p["position_seconds"] == 50 and p["skipped_at"]

    summary = courses.course_progress(conn, course_id)
    assert summary["skipped_count"] == 1
    assert summary["first_unfinished_id"] == ep1
    # last watched skipped episode should not be used as resume target
    assert summary["resume_episode_id"] == ep1

    # skipping a completed episode is rejected
    progress_service.set_completed(conn, ep3, True)
    with pytest.raises(progress_service.ProgressError):
        progress_service.set_skipped(conn, ep3, True)

    # completing a skipped episode clears the skip flag
    progress_service.record_progress(conn, ep2, 195)
    p = progress_service.get_progress(conn, ep2)
    assert p["completed"] and not p["skipped"] and p["skipped_at"] is None

    # undo skip
    progress_service.set_skipped(conn, ep2, False)
    assert not progress_service.get_progress(conn, ep2)["skipped"]

    # skip ep3 after un-completing
    progress_service.set_completed(conn, ep3, False)
    progress_service.set_skipped(conn, ep3, True)
    summary = courses.course_progress(conn, course_id)
    assert summary["skipped_count"] == 1 and summary["first_unfinished_id"] == ep1


def test_progress_api_csrf_persistence_and_beacon(env):
    app, conn = env
    course_id, ids = insert_course_with_episodes(conn, n=3, durations=[1000, 1000, 1000])
    ep1, ep2, ep3 = ids

    anon = app.test_client()
    assert anon.post(f"/api/episodes/{ep1}/progress", json={"position": 10}).status_code == 401

    client = login_client(app)
    csrf = csrf_of(client)
    no_csrf = client.post(f"/api/episodes/{ep1}/progress", json={"position": 420})
    assert no_csrf.status_code == 403

    resp = client.post(f"/api/episodes/{ep1}/progress", json={"position": 420}, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["progress"]["position_seconds"] == 420
    assert body["just_completed"] is False
    assert body["summary"]["first_unfinished_id"] == ep1
    assert body["summary"]["resume_episode_id"] == ep1

    # 90% completes and reports just_completed once
    resp = client.post(f"/api/episodes/{ep1}/progress", json={"position": 900}, headers={"X-CSRF-Token": csrf})
    body = resp.get_json()
    assert body["just_completed"] is True and body["progress"]["completed"] is True
    assert body["summary"]["completed_count"] == 1
    assert body["summary"]["first_unfinished_id"] == ep2
    resp = client.post(f"/api/episodes/{ep1}/progress", json={"position": 100}, headers={"X-CSRF-Token": csrf})
    assert resp.get_json()["just_completed"] is False

    # sendBeacon style: JSON body carries csrf_token, no header
    resp = client.post(
        f"/api/episodes/{ep2}/progress",
        json={"position": 333, "csrf_token": csrf, "ended": False},
    )
    assert resp.status_code == 200
    assert resp.get_json()["progress"]["position_seconds"] == 333

    # invalid payloads
    assert client.post(f"/api/episodes/{ep2}/progress", json={}, headers={"X-CSRF-Token": csrf}).status_code == 400
    assert client.post(f"/api/episodes/{ep2}/progress", json={"position": True}, headers={"X-CSRF-Token": csrf}).status_code == 400
    assert client.post(f"/api/episodes/{ep2}/progress", json={"position": "x"}, headers={"X-CSRF-Token": csrf}).status_code == 400
    assert client.post("/api/episodes/999999/progress", json={"position": 1}, headers={"X-CSRF-Token": csrf}).status_code == 404

    # skip / complete endpoints
    resp = client.post(f"/api/episodes/{ep2}/skip", json={"skipped": True}, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200 and resp.get_json()["progress"]["skipped"] is True
    assert resp.get_json()["summary"]["first_unfinished_id"] == ep3
    resp = client.post(f"/api/episodes/{ep3}/complete", json={"completed": True}, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200 and resp.get_json()["progress"]["completed"] is True
    resp = client.post(f"/api/episodes/{ep3}/skip", json={"skipped": True}, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 400  # cannot skip a completed episode

    # progress survives re-login and reload: a brand new session sees the saved position
    fresh = login_client(app)
    html = fresh.get(f"/courses/{course_id}").get_data(as_text=True)
    match = re.search(r'<script id="study-data" type="application/json">(.*?)</script>', html, re.S)
    assert match, "study page should embed study-data JSON"
    study = json.loads(match.group(1))
    eps = {e["id"]: e for e in study["episodes"]}
    assert eps[ep1]["completed"] is True
    assert eps[ep2]["position"] == 333 and eps[ep2]["skipped"] is True
    assert eps[ep3]["completed"] is True
    assert study["summary"]["completed_count"] == 2
    assert study["summary"]["skipped_count"] == 1
    assert study["initial_episode_id"] == ep2  # no unfinished episodes remain -> resume picks the skipped/unfinished one


def test_watch_time_today_accumulates_and_shows_on_dashboard(env):
    app, conn = env
    cfg = app.extensions["coursedock_config"]
    course_id, ids = insert_course_with_episodes(conn, n=2, durations=[1000, 600])
    ep1, ep2 = ids
    today = local_today(cfg.TIMEZONE)
    assert progress_service.get_watch_seconds(conn, 1, today) == 0

    client = login_client(app)
    csrf = csrf_of(client)

    resp = client.post(
        f"/api/episodes/{ep1}/progress",
        json={"position": 30, "watched": 12},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200
    assert progress_service.get_watch_seconds(conn, 1, today) == pytest.approx(12)

    # sendBeacon style payload (csrf inside JSON) also counts
    resp = client.post(f"/api/episodes/{ep2}/progress", json={"position": 20, "watched": 48, "csrf_token": csrf})
    assert resp.status_code == 200
    assert progress_service.get_watch_seconds(conn, 1, today) == pytest.approx(60)

    # progress without watched keeps the total unchanged
    resp = client.post(f"/api/episodes/{ep1}/progress", json={"position": 40}, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200
    assert progress_service.get_watch_seconds(conn, 1, today) == pytest.approx(60)

    # invalid watched is rejected and does not change saved progress
    for bad in (-5, "x", True):
        resp = client.post(
            f"/api/episodes/{ep1}/progress",
            json={"position": 500, "watched": bad},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 400
    assert progress_service.get_progress(conn, ep1)["position_seconds"] == 40

    # a single report is clamped to the per-report cap
    resp = client.post(
        f"/api/episodes/{ep1}/progress",
        json={"position": 50, "watched": 100000},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200
    assert progress_service.get_watch_seconds(conn, 1, today) == pytest.approx(
        60 + progress_service.MAX_WATCH_REPORT_SECONDS
    )

    page = client.get("/").get_data(as_text=True)
    assert "今日观看" in page
    assert "6 分钟" in page
