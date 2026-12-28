from __future__ import annotations

import pytest

from app.db import connect_db
from tests.util import login_client, make_app


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    yield app, conn
    conn.close()


def test_settings_requires_login(env):
    app, _ = env
    client = app.test_client()
    resp = client.get("/settings")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_settings_page_sections_and_controls(env):
    app, _ = env
    client = login_client(app)
    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/static/css/settings.css" in html
    for section_id in ("account", "tokens", "reminder", "logs"):
        assert f'id="{section_id}"' in html
    # 页内分区导航与三个编号分区
    for anchor in ("#account", "#tokens", "#reminder"):
        assert f'href="{anchor}"' in html
    for num in ("01", "02", "03"):
        assert f'<span class="settings-section-num" aria-hidden="true">{num}</span>' in html
    # 原有交互所需的表单与按钮保持完整
    for element_id in (
        "current-password",
        "new-password",
        "new-password-confirm",
        "token-form",
        "token-name",
        "btn-create-token",
        "token-count-badge",
        "jump-token-badge",
        "token-list",
        "btn-test-reminder",
        "token-dialog",
    ):
        assert f'id="{element_id}"' in html
    # 下载器教程与完整手册入口
    assert "下载器怎么用" in html
    assert 'href="/manual#downloader"' in html
    assert "/static/js/docs-nav.js" in html
    assert 'class="sj-badge is-warn" id="jump-reminder-badge">未配置</span>' in html
    assert 'class="badge bg-yellow-lt">未配置</span>' in html


@pytest.mark.parametrize(
    ("overrides", "label", "jump_class", "card_class"),
    [
        ({}, "未配置", "is-warn", "bg-yellow-lt"),
        (
            {"FEISHU_WEBHOOK_URL": "https://open.feishu.cn/open-apis/bot/v2/hook/test-only", "REMINDER_ENABLED": False},
            "已关闭",
            "is-off",
            "bg-secondary-lt",
        ),
        (
            {"FEISHU_WEBHOOK_URL": "https://open.feishu.cn/open-apis/bot/v2/hook/test-only", "REMINDER_ENABLED": True},
            "已启用",
            "is-ok",
            "bg-green-lt",
        ),
    ],
)
def test_settings_reminder_badge_three_states(tmp_path, overrides, label, jump_class, card_class):
    app = make_app(tmp_path, **overrides)
    html = login_client(app).get("/settings").get_data(as_text=True)
    assert f'class="sj-badge {jump_class}" id="jump-reminder-badge">{label}</span>' in html
    assert f'class="badge {card_class}">{label}</span>' in html


def test_settings_reminder_hint_when_scheduler_disabled(tmp_path):
    app = make_app(
        tmp_path,
        FEISHU_WEBHOOK_URL="https://open.feishu.cn/open-apis/bot/v2/hook/test-only",
        REMINDER_ENABLED=False,
    )
    client = login_client(app)
    html = client.get("/settings").get_data(as_text=True)
    assert "已配置（内容已隐藏）" in html
    assert "已关闭" in html
    assert 'class="sj-badge is-ok"' not in html
    assert "REMINDER_ENABLED=1" in html
    assert 'id="btn-test-reminder" disabled' in html
    assert "test-only" not in html
