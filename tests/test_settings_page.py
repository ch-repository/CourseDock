from __future__ import annotations

import re

import pytest

from app.db import connect_db
from tests.util import ADMIN_PASSWORD, csrf_of, login_client, make_app


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path)
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    yield app, conn
    conn.close()


def tab_tag(html: str, name: str) -> str:
    match = re.search(rf'<a class="settings-tab[^"]*" id="tab-{name}"[^>]*>', html)
    assert match, f"missing tab {name}"
    return match.group(0)


def panel_tag(html: str, name: str) -> str:
    match = re.search(rf'<section class="settings-panel" id="{name}"[^>]*>', html)
    assert match, f"missing panel {name}"
    return match.group(0)


def test_settings_requires_login(env):
    app, _ = env
    client = app.test_client()
    resp = client.get("/settings")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_settings_page_tabs_and_controls(env):
    app, _ = env
    client = login_client(app)
    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/static/css/settings.css" in html
    assert "/static/js/settings.js" in html
    assert "/static/js/docs-nav.js" not in html
    for section_id in ("account", "tokens", "reminder", "logs"):
        assert f'id="{section_id}"' in html
    # 三个页签：顺序为学习提醒、下载器与 Token、账号与安全
    assert 'role="tablist"' in html
    assert html.count('role="tab"') == 3
    assert html.count('role="tabpanel"') == 3
    assert html.index('id="tab-reminder"') < html.index('id="tab-tokens"') < html.index('id="tab-account"')
    for name in ("reminder", "tokens", "account"):
        assert f'href="/settings?tab={name}"' in html
        assert f'aria-controls="{name}"' in html
        assert f'aria-labelledby="tab-{name}"' in html
    assert "settings-section-num" not in html
    assert "settings-jump" not in html
    # 默认显示学习提醒，其余面板使用 hidden 收起
    reminder_tab = tab_tag(html, "reminder")
    assert 'class="settings-tab is-active"' in reminder_tab
    assert 'aria-selected="true"' in reminder_tab
    assert 'tabindex="0"' in reminder_tab
    for name in ("tokens", "account"):
        tab = tab_tag(html, name)
        assert 'class="settings-tab"' in tab
        assert 'aria-selected="false"' in tab
        assert 'tabindex="-1"' in tab
    assert " hidden" not in panel_tag(html, "reminder")
    assert panel_tag(html, "tokens").endswith(" hidden>")
    assert panel_tag(html, "account").endswith(" hidden>")
    # 原有交互所需的表单与按钮保持完整
    for element_id in (
        "current-password",
        "new-password",
        "new-password-confirm",
        "token-form",
        "token-name",
        "btn-create-token",
        "token-count-badge",
        "token-tab-badge",
        "reminder-tab-badge",
        "token-list",
        "btn-test-reminder",
        "token-dialog",
    ):
        assert f'id="{element_id}"' in html
    # 下载器教程默认折叠，保留完整手册入口
    assert '<details class="card settings-card settings-guide-card">' in html
    assert 'settings-guide-card" open' not in html
    assert "下载器怎么用" in html
    assert 'href="/manual#downloader"' in html
    assert 'class="sj-badge is-warn" id="reminder-tab-badge">未配置</span>' in html
    assert 'id="token-tab-badge">0 个有效</span>' in html
    assert 'class="badge bg-yellow-lt">未配置</span>' in html


@pytest.mark.parametrize("tab", ["tokens", "account"])
def test_settings_tab_query_activates_panel(env, tab):
    app, _ = env
    html = login_client(app).get(f"/settings?tab={tab}").get_data(as_text=True)
    active = tab_tag(html, tab)
    assert 'class="settings-tab is-active"' in active
    assert 'aria-selected="true"' in active
    assert 'tabindex="0"' in active
    for name in ("reminder", "tokens", "account"):
        panel = panel_tag(html, name)
        if name == tab:
            assert " hidden" not in panel
        else:
            assert panel.endswith(" hidden>")


def test_settings_invalid_tab_falls_back_to_reminder(env):
    app, _ = env
    html = login_client(app).get("/settings?tab=unknown").get_data(as_text=True)
    assert 'class="settings-tab is-active" id="tab-reminder"' in html
    assert " hidden" not in panel_tag(html, "reminder")


@pytest.mark.parametrize(
    ("overrides", "label", "tab_class", "card_class"),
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
def test_settings_reminder_badge_three_states(tmp_path, overrides, label, tab_class, card_class):
    app = make_app(tmp_path, **overrides)
    html = login_client(app).get("/settings").get_data(as_text=True)
    assert f'class="sj-badge {tab_class}" id="reminder-tab-badge">{label}</span>' in html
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


def test_password_change_redirects_back_to_account_tab(env):
    app, _ = env
    client = login_client(app)
    resp = client.post(
        "/settings/password",
        data={
            "csrf_token": csrf_of(client),
            "current_password": ADMIN_PASSWORD,
            "new_password": "new-password-123",
            "new_password_confirm": "new-password-123",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/settings?tab=account")
