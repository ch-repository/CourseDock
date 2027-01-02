from __future__ import annotations

import pytest
import requests

from app.services import clockin
from tests.util import csrf_of, login_client, make_app

EXPECTED_PAYLOAD = {
    "user_id": 396,
    "address": "逗号立方购物公园",
    "location_result": "Normal",
    "remark": "",
    "img": "",
    "device_sign": "5d41402abc4b2a76b9719d911017c592",
    "company": 1,
}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


def test_clockin_requires_login(app):
    resp = app.test_client().post("/api/clockin", json={})
    assert resp.status_code == 401
    assert resp.get_json() == {"ok": False, "error": "请先登录"}


def test_clockin_requires_csrf_and_does_not_call_upstream(app, monkeypatch):
    def fail_post(*args, **kwargs):
        raise AssertionError("CSRF 校验失败时不应调用打卡接口")

    monkeypatch.setattr(clockin.requests, "post", fail_post)
    client = login_client(app)
    resp = client.post("/api/clockin", json={})
    assert resp.status_code == 403
    assert resp.get_json() == {"ok": False, "error": "页面校验已失效，请刷新后重试"}


def test_dashboard_has_clockin_button(app):
    html = login_client(app).get("/").get_data(as_text=True)
    assert 'id="btn-clockin"' in html
    assert "一键打卡" in html
    assert "/static/js/dashboard.js" in html


def test_clockin_posts_fixed_payload_and_reports_success(app, monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse({"code": 1, "msg": "请求成功", "time": 1658200536, "data": []})

    monkeypatch.setattr(clockin.requests, "post", fake_post)
    client = login_client(app)
    resp = client.post("/api/clockin", json={}, headers={"X-CSRF-Token": csrf_of(client)})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "message": "打卡成功"}
    assert calls == [
        ("https://mg.commacube.com/api/Clockin/clockIn", {"json": EXPECTED_PAYLOAD, "timeout": 10})
    ]


def test_clockin_surfaces_upstream_business_error(app, monkeypatch):
    def fake_post(url, **kwargs):
        return FakeResponse({"code": "130003", "msg": "没有待审批的事项", "time": 1658201685, "data": []})

    monkeypatch.setattr(clockin.requests, "post", fake_post)
    client = login_client(app)
    resp = client.post("/api/clockin", json={}, headers={"X-CSRF-Token": csrf_of(client)})
    assert resp.status_code == 502
    assert resp.get_json() == {"ok": False, "error": "没有待审批的事项"}


@pytest.mark.parametrize(
    ("effect", "message"),
    [
        (requests.ConnectionError("boom"), "无法连接打卡服务，请稍后重试"),
        (requests.Timeout("slow"), "无法连接打卡服务，请稍后重试"),
    ],
)
def test_clockin_network_error(app, monkeypatch, effect, message):
    def fake_post(url, **kwargs):
        raise effect

    monkeypatch.setattr(clockin.requests, "post", fake_post)
    client = login_client(app)
    resp = client.post("/api/clockin", json={}, headers={"X-CSRF-Token": csrf_of(client)})
    assert resp.status_code == 502
    assert resp.get_json() == {"ok": False, "error": message}


@pytest.mark.parametrize("payload", [ValueError("not json"), ["unexpected"], {"code": 0, "msg": ""}])
def test_clockin_invalid_upstream_response(app, monkeypatch, payload):
    def fake_post(url, **kwargs):
        return FakeResponse(payload)

    monkeypatch.setattr(clockin.requests, "post", fake_post)
    client = login_client(app)
    resp = client.post("/api/clockin", json={}, headers={"X-CSRF-Token": csrf_of(client)})
    assert resp.status_code == 502
    data = resp.get_json()
    assert data["ok"] is False
    assert data["error"] in ("打卡服务返回异常，请稍后重试", "打卡失败，请稍后重试")
