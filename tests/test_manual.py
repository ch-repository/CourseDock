from __future__ import annotations

from datetime import timedelta

import pytest

from app.db import connect_db
from app.services import progress as progress_service
from tests.util import insert_course_with_episodes, login_client, make_app


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    yield app, conn
    conn.close()


def test_manual_requires_login(env):
    app, _ = env
    client = app.test_client()
    resp = client.get("/manual")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_manual_page_renders_toc_and_sections(env):
    app, _ = env
    client = login_client(app)
    resp = client.get("/manual")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "自习坞使用指南" in html
    assert "/static/css/manual.css" in html
    anchors = (
        "start",
        "navigation",
        "courses",
        "study",
        "progress",
        "plans",
        "calendar",
        "settings",
        "downloader",
        "faq",
    )
    for anchor in anchors:
        assert f'id="{anchor}"' in html
        assert f'href="#{anchor}"' in html
    # 侧边栏菜单入口处于当前页高亮状态
    assert 'href="/manual"' in html
    assert 'aria-current="page"' in html
    assert "/static/js/docs-nav.js" in html


def test_manual_matches_rule_constants_and_default_config(env):
    app, _ = env
    cfg = app.extensions["coursedock_config"]
    client = login_client(app)
    html = client.get("/manual").get_data(as_text=True)
    assert f"{round(progress_service.COMPLETE_RATIO * 100)}%" in html
    assert f"{round(progress_service.NEAR_END_MIN_RATIO * 100)}%" in html
    assert f"{progress_service.NEAR_END_SECONDS} 秒" in html
    # tests/util.py 把上传分块调小为 32 KiB，手册应展示生效后的配置值
    assert f"{cfg.UPLOAD_CHUNK_SIZE // 1024} KiB" in html
    assert "20 GiB" in html
    assert "5 MB" in html
    assert "30 秒 / 2 分钟 / 5 分钟" in html
    assert f"最多 {cfg.REMINDER_MAX_ATTEMPTS} 次" in html
    assert f"宽限期（{cfg.REMINDER_GRACE_MINUTES} 分钟）" in html
    assert cfg.TIMEZONE in html


def test_manual_uses_live_config_values(tmp_path):
    app = make_app(
        tmp_path,
        UPLOAD_CHUNK_SIZE=4 * 1024 * 1024,
        MAX_UPLOAD_BYTES=2 * 1024 ** 3,
        TRANSCODE_MAX_WIDTH=1280,
        TRANSCODE_MAX_HEIGHT=720,
        TRASH_RETENTION_DAYS=3,
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),
        REMINDER_TIME="21:30",
        REMINDER_GRACE_MINUTES=90,
        REMINDER_MAX_ATTEMPTS=6,
        REMINDER_RETRY_BACKOFF=(45, 180),
    )
    client = login_client(app)
    html = client.get("/manual").get_data(as_text=True)
    for expected in (
        "4 MiB",
        "2 GiB",
        "1280×720",
        "默认保留 3 天",
        "保持登录 14 天",
        "REMINDER_TIME=21:30",
        "REMINDER_GRACE_MINUTES=90",
        "宽限期（90 分钟）",
        "最多 6 次",
        "45 秒 / 3 分钟",
    ):
        assert expected in html
    assert "8 MiB" not in html
    assert "20 GiB" not in html


def test_manual_documents_watch_totals_and_skipped_stats(env):
    app, _ = env
    html = login_client(app).get("/manual").get_data(as_text=True)
    assert "「累计观看」显示所有可播放剧集已覆盖的时长" in html
    assert "同一集重看不会重复累计" in html
    assert "全部历史时长" not in html
    assert "既不算完成，也不算待学" not in html
    assert "仍保留在课程统计中" in html
    assert "只有全部可播放剧集都标记完成时，进度才会达到 100%" in html
    assert "已启用（Webhook 已配置且定时任务开启）" in html
    assert "已关闭（Webhook 已配置但定时任务关闭）" in html
    assert "未配置（缺少 Webhook）" in html
    assert "没看完的加餐不会把这一天记为「未完成」" in html
    assert "设置页分为「学习提醒」「下载器与 Token」「账号与安全」三个页签" in html
    assert "「设置 → 下载器与 Token」" in html
    assert "「设置 → 账号与安全」" in html
    assert "「设置 → 学习提醒」" in html


def test_manual_link_in_global_sidebar(env):
    app, _ = env
    client = login_client(app)
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'href="/manual"' in html
    assert "使用手册" in html


def test_study_page_has_no_episode_help_hint(env):
    app, conn = env
    course_id, _ = insert_course_with_episodes(conn, n=1)
    client = login_client(app)
    resp = client.get(f"/courses/{course_id}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "episode-help" not in html
    assert "单击画面" not in html
    assert "双击画面" not in html
    assert "进度自动保存" not in html
