from __future__ import annotations

from app.db import connect_db, transaction
from tests.util import ADMIN_PASSWORD, ADMIN_USERNAME, csrf_of, fetch_csrf, login, make_app


def test_setup_flow_when_no_admin_exists(tmp_path):
    app = make_app(tmp_path, ADMIN_PASSWORD="", SETUP_CODE="let-me-in")
    client = app.test_client()

    resp = client.get("/")
    assert resp.status_code == 302
    assert "/setup" in resp.headers["Location"]

    api = client.get("/api/courses/1/manage-state")
    assert api.status_code == 503
    assert api.get_json()["ok"] is False

    resp = client.get("/setup")
    assert resp.status_code == 200
    csrf = fetch_csrf(client, "/setup")

    bad = client.post(
        "/setup",
        data={"csrf_token": csrf, "username": "owner", "password": "longpassword", "password_confirm": "longpassword", "setup_code": "wrong"},
    )
    assert bad.status_code == 403
    assert "初始化口令不正确" in bad.get_data(as_text=True)

    ok = client.post(
        "/setup",
        data={"csrf_token": csrf, "username": "owner", "password": "longpassword", "password_confirm": "longpassword", "setup_code": "let-me-in"},
        follow_redirects=False,
    )
    assert ok.status_code == 302
    assert ok.headers["Location"].endswith("/")

    conn = connect_db(app.config["DATABASE_PATH"])
    user = conn.execute("SELECT * FROM users WHERE id = 1").fetchone()
    conn.close()
    assert user["username"] == "owner"
    assert user["password_hash"].startswith("$argon2id$")
    assert "longpassword" not in user["password_hash"]

    # setup closes forever after first account
    resp = client.get("/setup", follow_redirects=False)
    assert resp.status_code == 302
    assert client.get("/").status_code == 200


def test_login_redirect_csrf_errors_and_rate_limit(tmp_app):
    client = tmp_app.test_client()
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]

    # missing CSRF is rejected
    no_csrf = client.post("/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    assert no_csrf.status_code == 400

    csrf = fetch_csrf(client, "/login")
    wrong = client.post(
        "/login",
        data={"csrf_token": csrf, "username": ADMIN_USERNAME, "password": "wrong-password"},
    )
    assert wrong.status_code == 401
    assert "用户名或密码不正确" in wrong.get_data(as_text=True)

    # valid login with safe next keeps the target
    resp = client.post(
        "/login",
        data={"csrf_token": csrf, "username": ADMIN_USERNAME, "password": ADMIN_PASSWORD, "next": "/calendar?month=2026-01", "remember": "1"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/calendar?month=2026-01"
    assert client.get("/").status_code == 200

    # logged in users visiting /login go to dashboard
    resp = client.get("/login", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")


def test_open_redirect_is_blocked(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    csrf = fetch_csrf(client, "/login")
    resp = client.post(
        "/login",
        data={"csrf_token": csrf, "username": ADMIN_USERNAME, "password": ADMIN_PASSWORD, "next": "//evil.example/steal"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/"


def test_rate_limit_after_repeated_failures(tmp_app):
    client = tmp_app.test_client()
    csrf = fetch_csrf(client, "/login")
    for _ in range(5):
        resp = client.post("/login", data={"csrf_token": csrf, "username": ADMIN_USERNAME, "password": "nope-nope"})
        assert resp.status_code == 401
    blocked = client.post("/login", data={"csrf_token": csrf, "username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    assert blocked.status_code == 429
    assert "尝试次数过多" in blocked.get_data(as_text=True)


def test_api_requires_login_and_csrf(tmp_app):
    client = tmp_app.test_client()
    resp = client.post("/api/tokens", json={"name": "x"})
    assert resp.status_code == 401
    assert resp.get_json()["ok"] is False

    # logged in via helper
    from tests.util import login_client

    authed = login_client(tmp_app)
    resp = authed.post("/api/tokens", json={"name": "x"})
    assert resp.status_code == 403
    assert resp.get_json()["ok"] is False

    resp = authed.post("/api/tokens", json={"name": "laptop"}, headers={"X-CSRF-Token": csrf_of(authed)})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["token"].startswith("cdl_")
    assert len(body["token"]) > 30

    # token cannot be used as a session replacement for non-upload endpoints
    anonymous = tmp_app.test_client()
    resp = anonymous.get("/api/courses/1/manage-state", headers={"Authorization": f"Bearer {body['token']}"})
    assert resp.status_code == 401
    assert resp.get_json()["ok"] is False


def test_security_headers_and_range_media_auth(tmp_app):
    resp = tmp_app.test_client().get("/healthz")
    assert resp.status_code == 200
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"

    resp = tmp_app.test_client().get("/media/videos/1")
    assert resp.status_code == 401
    assert resp.get_json()["ok"] is False


def test_password_change_revokes_other_sessions(tmp_app):
    from tests.util import login_client

    client_a = login_client(tmp_app)
    client_b = login_client(tmp_app)
    csrf = csrf_of(client_a)
    resp = client_a.post(
        "/settings/password",
        data={
            "csrf_token": csrf,
            "current_password": "wrong",
            "new_password": "new-password-123",
            "new_password_confirm": "new-password-123",
        },
    )
    assert resp.status_code == 302
    assert client_b.get("/").status_code == 200

    resp = client_a.post(
        "/settings/password",
        data={
            "csrf_token": csrf,
            "current_password": ADMIN_PASSWORD,
            "new_password": "new-password-123",
            "new_password_confirm": "new-password-123",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    # current session stays valid, the other one is revoked
    assert client_a.get("/").status_code == 200
    assert client_b.get("/").status_code == 302
    assert client_b.get("/login").status_code == 200
