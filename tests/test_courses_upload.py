from __future__ import annotations

import hashlib
import os
import time
from datetime import timedelta
from pathlib import Path

from app import worker as worker_module
from app.db import connect_db
from app.services import media_processing
from app.timeutil import now_iso
from tests.util import (
    auth_headers,
    create_token,
    csrf_of,
    insert_course,
    insert_course_with_episodes,
    login_client,
    make_app,
    reset_course,
    resolve_course,
    upload_via_api,
)


def process_all(app):
    cfg = app.extensions["coursedock_config"]
    conn = connect_db(cfg.DATABASE_PATH)
    try:
        return worker_module.run_pending_jobs(conn, cfg)
    finally:
        conn.close()


def db_conn(app):
    return connect_db(app.extensions["coursedock_config"].DATABASE_PATH)


def test_resolve_course_is_idempotent_and_token_scoped(tmp_app):
    client = tmp_app.test_client()
    resp = client.post("/api/import/resolve-course", json={"series_key": "2142762_3662502", "title": "A"})
    assert resp.status_code == 401

    authed = login_client(tmp_app)
    token = create_token(authed, "laptop")
    headers = auth_headers(token)

    resp = client.post("/api/import/resolve-course", json={"series_key": "2142762_3662502", "title": "黑神话 攻略"}, headers=headers)
    assert resp.status_code == 200
    first = resp.get_json()
    assert first["created"] is True

    # same upstream key keeps the same course even if a different title comes in
    resp = client.post("/api/import/resolve-course", json={"series_key": "2142762_3662502", "title": "改了名字"}, headers=headers)
    second = resp.get_json()
    assert second["created"] is False
    assert second["course_id"] == first["course_id"]
    assert second["title"] == "黑神话 攻略"

    resp = client.post("/api/import/resolve-course", json={"series_key": "BV1bK411W797", "title": "多 P 视频"}, headers=headers)
    assert resp.get_json()["created"] is True
    assert resp.get_json()["course_id"] != first["course_id"]

    assert client.post("/api/import/resolve-course", json={"series_key": "bad key!", "title": "x"}, headers=headers).status_code == 400
    assert client.post("/api/import/resolve-course", json={"series_key": "valid_key", "title": ""}, headers=headers).status_code == 400


def test_chunked_upload_resume_checksum_and_processing(tmp_app, sample_video):
    authed = login_client(tmp_app)
    token = create_token(authed)
    client = tmp_app.test_client()
    headers = auth_headers(token)

    course_id = resolve_course(client, token, "series-demo", "演示课程")["course_id"]
    data = sample_video.read_bytes()
    assert len(data) > 64 * 1024, "sample video should span several chunks"
    digest = hashlib.sha256(data).hexdigest()

    payload = {
        "course_id": course_id,
        "upload_key": "ep-001",
        "filename": "001 - 开场.mp4",
        "size": len(data),
        "title": "第一讲",
        "sha256": digest,
        "source": {"bvid": "BV1TEST0001", "cid": "111", "part": 1, "order": 1},
    }
    resp = client.post("/api/upload-sessions", json=payload, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    info = resp.get_json()
    assert info["result"] == "created"
    assert info["total_chunks"] >= 3
    assert info["received_chunks"] == []
    sid = info["id"]
    chunk_size = info["chunk_size"]

    # 1) upload only the first chunk, then resume with the same upload key
    resp = client.put(f"/api/upload-sessions/{sid}/chunks/0", data=data[:chunk_size], headers=headers)
    assert resp.status_code == 200
    resp = client.get(f"/api/upload-sessions/{sid}", headers=headers)
    assert resp.get_json()["received_chunks"] == [0]

    resumed = reset_course(client, token, course_id, sample_video, upload_key="ep-001", bvid="BV1TEST0001", cid="111")
    # filename/size differ from the original session (sample.mp4 vs 001 - 开场.mp4) -> conflict
    assert resumed.status_code == 409

    resume_payload = dict(payload)
    resp = client.post("/api/upload-sessions", json=resume_payload, headers=headers)
    resumed_info = resp.get_json()
    assert resumed_info["result"] == "resumed"
    assert resumed_info["id"] == sid
    assert resumed_info["received_chunks"] == [0]

    # 2) premature complete keeps already uploaded chunks
    early = client.post(f"/api/upload-sessions/{sid}/complete", json={}, headers=headers)
    assert early.status_code == 409
    resp = client.get(f"/api/upload-sessions/{sid}", headers=headers)
    assert resp.get_json()["received_chunks"] == [0]
    assert resp.get_json()["status"] == "uploading"

    # 3) upload remaining chunks (re-uploading chunk 0 is idempotent)
    for index in range(info["total_chunks"]):
        chunk = data[index * chunk_size:(index + 1) * chunk_size]
        put = client.put(f"/api/upload-sessions/{sid}/chunks/{index}", data=chunk, headers=headers)
        assert put.status_code == 200, put.get_json()

    # wrong sized chunk is rejected
    bad = client.put(f"/api/upload-sessions/{sid}/chunks/0", data=b"short", headers=headers)
    assert bad.status_code == 400

    done = client.post(f"/api/upload-sessions/{sid}/complete", json={}, headers=headers)
    assert done.status_code == 200, done.get_json()
    done_info = done.get_json()
    assert done_info["result"] == "completed"
    assert done_info["status"] == "completed"
    assert done_info["sha256"] == digest
    assert done_info["episode"]["status"] == "queued"
    episode_id = done_info["episode_id"]

    # re-completing is idempotent
    again = client.post(f"/api/upload-sessions/{sid}/complete", json={}, headers=headers)
    assert again.get_json()["result"] == "completed"

    # same upload key -> exists
    dup_key = client.post("/api/upload-sessions", json=payload, headers=headers)
    assert dup_key.get_json()["result"] == "exists"
    assert dup_key.get_json()["episode_id"] == episode_id

    # same bvid/cid with another upload key -> exists pointing at the same episode
    dup_source = dict(payload, upload_key="ep-001-other", filename="another.mp4")
    dup = client.post("/api/upload-sessions", json=dup_source, headers=headers)
    assert dup.get_json()["result"] == "exists"
    assert dup.get_json()["episode_id"] == episode_id

    conn = db_conn(tmp_app)
    try:
        job = conn.execute("SELECT * FROM jobs WHERE episode_id = ?", (episode_id,)).fetchone()
        assert job["status"] == "pending"
    finally:
        conn.close()

    assert process_all(tmp_app) == 1

    conn = db_conn(tmp_app)
    try:
        episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        assert episode["status"] == "ready", episode["status_message"]
        assert episode["title"] == "第一讲"
        assert abs(episode["duration_seconds"] - 6.0) < 0.5
        assert episode["width"] == 640 and episode["height"] == 360
        assert episode["media_path"] == f"ready/{course_id}/{episode_id}/video.mp4"
        assert episode["poster_path"] == f"posters/{episode_id}.jpg"
        assert episode["sha256"] == digest
        media_dir = Path(tmp_app.extensions["coursedock_config"].MEDIA_DIR)
        assert (media_dir / episode["media_path"]).is_file()
        assert (media_dir / episode["poster_path"]).is_file()
        assert not (Path(tmp_app.extensions["coursedock_config"].UPLOADS_DIR) / sid).exists()
        job = conn.execute("SELECT * FROM jobs WHERE episode_id = ?", (episode_id,)).fetchone()
        assert job["status"] == "done"
    finally:
        conn.close()

    # manage state
    state = authed.get(f"/api/courses/{course_id}/manage-state").get_json()
    assert state["episodes"][0]["status"] == "ready"
    assert state["summary"]["ready_count"] == 1
    assert state["summary"]["percent"] == 0

    # study page renders ready episode
    page = authed.get(f"/courses/{course_id}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "第一讲" in html
    assert f"/media/videos/{episode_id}" in html

    # streaming with Range
    full = authed.get(f"/media/videos/{episode_id}")
    assert full.status_code == 200
    assert full.headers["Accept-Ranges"] == "bytes"
    assert full.headers["Cache-Control"] == "private, no-cache"
    assert int(full.headers["Content-Length"]) == (media_dir / episode["media_path"]).stat().st_size
    full.close()

    part = authed.get(f"/media/videos/{episode_id}", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206
    assert part.headers["Content-Range"].startswith("bytes 0-99/")
    assert len(part.get_data()) == 100
    assert full.headers["Content-Type"] == "video/mp4"

    poster = authed.get(f"/media/posters/{episode_id}")
    assert poster.status_code == 200
    assert poster.headers["Content-Type"].startswith("image/")
    poster.close()

    anonymous = tmp_app.test_client()
    assert anonymous.get(f"/media/videos/{episode_id}").status_code == 401


def test_sha256_mismatch_clears_chunks_and_allows_reupload(tmp_app, sample_video):
    authed = login_client(tmp_app)
    token = create_token(authed)
    client = tmp_app.test_client()
    headers = auth_headers(token)
    course_id = resolve_course(client, token, "series-sha", "校验课程")["course_id"]

    data = sample_video.read_bytes()
    wrong = "0" * 64
    resp = client.post(
        "/api/upload-sessions",
        json={"course_id": course_id, "upload_key": "sha-1", "filename": "bad.mp4", "size": len(data), "sha256": wrong},
        headers=headers,
    )
    info = resp.get_json()
    sid, chunk_size = info["id"], info["chunk_size"]
    for index in range(info["total_chunks"]):
        client.put(f"/api/upload-sessions/{sid}/chunks/{index}", data=data[index * chunk_size:(index + 1) * chunk_size], headers=headers)
    done = client.post(f"/api/upload-sessions/{sid}/complete", json={}, headers=headers)
    assert done.status_code == 422
    assert "SHA-256" in done.get_json()["error"]

    session = client.get(f"/api/upload-sessions/{sid}", headers=headers).get_json()
    assert session["status"] == "uploading"
    assert session["received_chunks"] == []

    conn = db_conn(tmp_app)
    try:
        assert conn.execute("SELECT status FROM episodes WHERE id = ?", (session["episode_id"],)).fetchone()["status"] == "uploading"
        assert conn.execute("SELECT COUNT(*) AS c FROM jobs").fetchone()["c"] == 0
    finally:
        conn.close()

    # invalid extensions and malformed checksums are rejected up-front
    bad_ext = client.post(
        "/api/upload-sessions",
        json={"course_id": course_id, "upload_key": "bad-ext", "filename": "notes.txt", "size": 12},
        headers=headers,
    )
    assert bad_ext.status_code == 400
    bad_sha = client.post(
        "/api/upload-sessions",
        json={"course_id": course_id, "upload_key": "bad-sha", "filename": "a.mp4", "size": 12, "sha256": "xyz"},
        headers=headers,
    )
    assert bad_sha.status_code == 400

    # re-uploading all chunks to the same session with matching declared hash would succeed;
    # here we only verify the session is clean and writable again
    first = client.put(f"/api/upload-sessions/{sid}/chunks/0", data=data[:chunk_size], headers=headers)
    assert first.status_code == 200


def test_cancel_upload_removes_episode_and_files(tmp_app, sample_video):
    authed = login_client(tmp_app)
    token = create_token(authed)
    client = tmp_app.test_client()
    headers = auth_headers(token)
    course_id = resolve_course(client, token, "series-cancel", "取消课程")["course_id"]

    data = sample_video.read_bytes()
    info = client.post(
        "/api/upload-sessions",
        json={"course_id": course_id, "upload_key": "cancel-1", "filename": "a.mp4", "size": len(data)},
        headers=headers,
    ).get_json()
    sid = info["id"]
    client.put(f"/api/upload-sessions/{sid}/chunks/0", data=data[: info["chunk_size"]], headers=headers)

    resp = client.delete(f"/api/upload-sessions/{sid}", headers=headers)
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "canceled"
    assert not (Path(tmp_app.extensions["coursedock_config"].UPLOADS_DIR) / sid).exists()

    conn = db_conn(tmp_app)
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM episodes WHERE course_id = ?", (course_id,)).fetchone()["c"] == 0
        assert conn.execute("SELECT status FROM upload_sessions WHERE id = ?", (sid,)).fetchone()["status"] == "canceled"
    finally:
        conn.close()

    # canceled key can be reused for a fresh session
    again = client.post(
        "/api/upload-sessions",
        json={"course_id": course_id, "upload_key": "cancel-1", "filename": "a.mp4", "size": len(data)},
        headers=headers,
    ).get_json()
    assert again["result"] == "created"
    assert again["id"] != sid


def test_browser_session_upload_requires_csrf_and_works(tmp_app, sample_video):
    authed = login_client(tmp_app)
    course_id = insert_course(db_conn(tmp_app), "浏览器上传")
    data = sample_video.read_bytes()

    payload = {"course_id": course_id, "upload_key": "web-1", "filename": "课.mp4", "size": len(data)}
    no_csrf = authed.post("/api/upload-sessions", json=payload)
    assert no_csrf.status_code == 403

    info = authed.post("/api/upload-sessions", json=payload, headers={"X-CSRF-Token": csrf_of(authed)}).get_json()
    assert info["result"] == "created"
    sid, chunk_size = info["id"], info["chunk_size"]
    for index in range(info["total_chunks"]):
        resp = authed.put(
            f"/api/upload-sessions/{sid}/chunks/{index}",
            data=data[index * chunk_size:(index + 1) * chunk_size],
            headers={"X-CSRF-Token": csrf_of(authed)},
        )
        assert resp.status_code == 200
    done = authed.post(f"/api/upload-sessions/{sid}/complete", json={}, headers={"X-CSRF-Token": csrf_of(authed)})
    assert done.status_code == 200, done.get_json()
    episode_id = done.get_json()["episode_id"]

    assert process_all(tmp_app) == 1
    conn = db_conn(tmp_app)
    try:
        assert conn.execute("SELECT status FROM episodes WHERE id = ?", (episode_id,)).fetchone()["status"] == "ready"
    finally:
        conn.close()

    # bearer token only, no session, must not reach session-only endpoints
    token = create_token(authed)
    anon = tmp_app.test_client()
    assert anon.get(f"/api/courses/{course_id}/upload-sessions", headers=auth_headers(token)).status_code == 401
    assert anon.post("/api/tokens", json={"name": "x"}, headers=auth_headers(token)).status_code == 401


def test_upload_token_revocation(tmp_app, sample_video):
    authed = login_client(tmp_app)
    token = create_token(authed, "旧电脑")
    client = tmp_app.test_client()
    headers = auth_headers(token)
    course_id = resolve_course(client, token, "series-revoke", "撤销测试")["course_id"]

    tokens = authed.get("/settings").get_data(as_text=True)
    assert "旧电脑" in tokens
    assert token not in tokens  # raw token is shown once, never stored/rendered again

    conn = db_conn(tmp_app)
    token_id = conn.execute("SELECT id FROM upload_tokens").fetchone()["id"]
    stored = conn.execute("SELECT token_hash, token_prefix FROM upload_tokens").fetchone()
    conn.close()
    assert stored["token_hash"] != token
    assert stored["token_hash"] == hashlib.sha256(token.encode()).hexdigest()

    revoke = authed.post(f"/api/tokens/{token_id}/revoke", headers={"X-CSRF-Token": csrf_of(authed)})
    assert revoke.status_code == 200

    denied = reset_course(client, token, course_id, sample_video, upload_key="after-revoke")
    assert denied.status_code == 401
    assert "撤销" in denied.get_json()["error"]

    # garbage bearer token
    bogus = client.get("/api/upload-sessions/does-not-exist", headers={"Authorization": "Bearer cdl_not-a-real-token"})
    assert bogus.status_code == 401


def test_reorder_edit_delete_and_progress_preserved(tmp_app):
    authed = login_client(tmp_app)
    conn = db_conn(tmp_app)
    course_id, ids = insert_course_with_episodes(conn, n=3, durations=[300, 600, 900], title="排序课程")
    conn.close()
    csrf = {"X-CSRF-Token": csrf_of(authed)}
    a, b, c = ids

    # watch episode A partially, complete B
    resp = authed.post(f"/api/episodes/{a}/progress", json={"position": 120}, headers=csrf)
    assert resp.status_code == 200
    resp = authed.post(f"/api/episodes/{b}/complete", json={"completed": True}, headers=csrf)
    assert resp.status_code == 200
    summary = resp.get_json()["summary"]
    assert summary["first_unfinished_id"] == a
    assert summary["resume_episode_id"] == a

    # reorder: C, A, B -> first unfinished becomes C; the last touched episode (B) is now completed,
    # so resume also points at the first unfinished episode, while A's partial progress is untouched
    resp = authed.post(f"/api/courses/{course_id}/episodes/reorder", json={"episode_ids": [c, a, b]}, headers=csrf)
    assert resp.status_code == 200, resp.get_json()
    summary = resp.get_json()["summary"]
    assert summary["first_unfinished_id"] == c
    assert summary["current_index"] == 1
    assert summary["resume_episode_id"] == c
    assert summary["last_watched_id"] == b
    assert summary["completed_count"] == 1

    conn = db_conn(tmp_app)
    rows = conn.execute("SELECT id, position FROM episodes WHERE course_id = ? ORDER BY position", (course_id,)).fetchall()
    assert [r["id"] for r in rows] == [c, a, b]
    prog = conn.execute("SELECT * FROM progress WHERE episode_id = ?", (a,)).fetchone()
    assert prog["position_seconds"] == 120
    conn.close()

    # invalid reorder payloads
    assert authed.post(f"/api/courses/{course_id}/episodes/reorder", json={"episode_ids": [a, b]}, headers=csrf).status_code == 400
    assert authed.post(f"/api/courses/{course_id}/episodes/reorder", json={"episode_ids": [a, a, b]}, headers=csrf).status_code == 400
    assert authed.post(f"/api/courses/{course_id}/episodes/reorder", json={"episode_ids": [c, a, 999999]}, headers=csrf).status_code == 400

    # edit episode meta
    resp = authed.post(f"/api/episodes/{a}/edit", json={"title": "新标题 A", "description": "说明"}, headers=csrf)
    assert resp.status_code == 200
    assert resp.get_json()["episode"]["title"] == "新标题 A"
    assert authed.post(f"/api/episodes/{a}/edit", json={"title": "   "}, headers=csrf).status_code == 400

    # delete one episode
    resp = authed.post(f"/api/episodes/{c}/delete", json={}, headers=csrf)
    assert resp.status_code == 200
    summary = authed.get(f"/api/courses/{course_id}/manage-state").get_json()["summary"]
    assert summary["ready_count"] == 2
    assert summary["first_unfinished_id"] == a

    # delete whole course
    resp = authed.post(f"/courses/{course_id}/delete", data={"csrf_token": csrf_of(authed)}, follow_redirects=False)
    assert resp.status_code == 302
    conn = db_conn(tmp_app)
    assert conn.execute("SELECT COUNT(*) AS c FROM courses WHERE id = ?", (course_id,)).fetchone()["c"] == 0
    assert conn.execute("SELECT COUNT(*) AS c FROM episodes WHERE course_id = ?", (course_id,)).fetchone()["c"] == 0
    assert conn.execute("SELECT COUNT(*) AS c FROM progress WHERE episode_id IN (?, ?)", (a, b)).fetchone()["c"] == 0
    conn.close()


def test_real_upload_delete_moves_media_to_trash(tmp_app, sample_video):
    authed = login_client(tmp_app)
    token = create_token(authed)
    client = tmp_app.test_client()
    course_id = resolve_course(client, token, "series-trash", "回收站课程")["course_id"]
    result = upload_via_api(client, token, course_id, sample_video, upload_key="trash-1", bvid="BVTRASH", cid="1")
    episode_id = result["episode_id"]
    assert process_all(tmp_app) == 1

    cfg = tmp_app.extensions["coursedock_config"]
    media_dir = Path(cfg.MEDIA_DIR)
    video = media_dir / "ready" / str(course_id) / str(episode_id) / "video.mp4"
    poster = media_dir / "posters" / f"{episode_id}.jpg"
    assert video.is_file() and poster.is_file()

    resp = authed.post(f"/api/episodes/{episode_id}/delete", json={}, headers={"X-CSRF-Token": csrf_of(authed)})
    assert resp.status_code == 200
    assert not video.exists()
    assert not poster.exists()
    trash_files = list((media_dir / "trash").rglob("video.mp4"))
    assert len(trash_files) == 1

    # re-uploading the same BVID+CID is allowed after deletion
    again = upload_via_api(client, token, course_id, sample_video, upload_key="trash-2", bvid="BVTRASH", cid="1")
    assert again["episode_id"] != episode_id


def test_course_create_cover_and_upload(tmp_path, sample_video):
    app = make_app(tmp_path)
    authed = login_client(app)
    csrf = csrf_of(authed)

    resp = authed.post("/courses", data={"csrf_token": csrf, "title": "手建课程", "description": "描述"})
    assert resp.status_code == 302
    course_id = int(resp.headers["Location"].rsplit("/", 2)[-2])
    page = authed.get(f"/courses/{course_id}/manage")
    assert page.status_code == 200
    assert "手建课程" in page.get_data(as_text=True)

    # upload invalid cover (text bytes) -> rejected
    from io import BytesIO

    bad = authed.post(
        f"/courses/{course_id}/cover",
        data={"csrf_token": csrf, "cover": (BytesIO(b"not an image"), "cover.png")},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 302
    conn = db_conn(app)
    assert conn.execute("SELECT cover_path FROM courses WHERE id = ?", (course_id,)).fetchone()["cover_path"] is None

    # valid PNG signature accepted even if not decodable; only magic bytes are trusted for the type
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    ok = authed.post(
        f"/courses/{course_id}/cover",
        data={"csrf_token": csrf, "cover": (BytesIO(png), "cover.png")},
        content_type="multipart/form-data",
    )
    assert ok.status_code == 302
    row = conn.execute("SELECT cover_path, cover_updated_at FROM courses WHERE id = ?", (course_id,)).fetchone()
    assert row["cover_path"] == f"covers/{course_id}.png"
    cover = authed.get(f"/media/covers/{course_id}")
    assert cover.status_code == 200
    assert cover.headers["Content-Type"].startswith("image/png")
    cover.close()

    # edit course info
    resp = authed.post(f"/courses/{course_id}/edit", data={"csrf_token": csrf, "title": "改名课程", "description": "新描述"})
    assert resp.status_code == 302
    row = conn.execute("SELECT title, description FROM courses WHERE id = ?", (course_id,)).fetchone()
    assert row["title"] == "改名课程" and row["description"] == "新描述"
    assert authed.post(f"/courses/{course_id}/edit", data={"csrf_token": csrf, "title": "  "}).status_code == 302
    assert conn.execute("SELECT title FROM courses WHERE id = ?", (course_id,)).fetchone()["title"] == "改名课程"

    # delete cover
    resp = authed.post(f"/courses/{course_id}/cover/delete", data={"csrf_token": csrf})
    assert resp.status_code == 302
    assert conn.execute("SELECT cover_path FROM courses WHERE id = ?", (course_id,)).fetchone()["cover_path"] is None
    conn.close()


def test_failed_processing_can_be_retried(tmp_path, sample_video):
    app = make_app(tmp_path)
    authed = login_client(app)
    token = create_token(authed)
    client = app.test_client()
    course_id = resolve_course(client, token, "series-retry", "重试课程")["course_id"]

    cfg = app.extensions["coursedock_config"]
    original_ffmpeg = cfg.FFMPEG_BIN
    cfg.FFMPEG_BIN = str(tmp_path / "missing-ffmpeg")
    cfg.FFPROBE_BIN = cfg.FFPROBE_BIN  # unchanged

    info = upload_via_api(client, token, course_id, sample_video, upload_key="retry-1", bvid="BVRETRY", cid="2")
    episode_id = info["episode_id"]
    assert process_all(app) == 1

    conn = db_conn(app)
    episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    assert episode["status"] == "failed"
    assert episode["status_message"]
    assert "ffmpeg" in episode["status_message"].lower() or "ffprobe" in episode["status_message"].lower()
    assert str(tmp_path) not in episode["status_message"]
    job = conn.execute("SELECT * FROM jobs WHERE episode_id = ?", (episode_id,)).fetchone()
    assert job["status"] == "failed"
    conn.close()

    state = authed.get(f"/api/courses/{course_id}/manage-state").get_json()
    assert state["episodes"][0]["status"] == "failed"
    assert state["summary"]["failed_count"] == 1
    assert "重试" in authed.get(f"/courses/{course_id}/manage").get_data(as_text=True)

    csrf = {"X-CSRF-Token": csrf_of(authed)}
    resp = authed.post(f"/api/episodes/{episode_id}/retry", json={}, headers=csrf)
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "queued"
    # cannot retry twice while queued
    assert authed.post(f"/api/episodes/{episode_id}/retry", json={}, headers=csrf).status_code == 409

    cfg.FFMPEG_BIN = original_ffmpeg
    assert process_all(app) == 1
    conn = db_conn(app)
    episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    assert episode["status"] == "ready", episode["status_message"]
    conn.close()


def test_non_compatible_video_is_transcoded_to_h264(tmp_path):
    app = make_app(tmp_path, TRANSCODE_PRESET="ultrafast", TRANSCODE_MAX_WIDTH=640, TRANSCODE_MAX_HEIGHT=360)
    authed = login_client(app)
    token = create_token(authed)
    client = app.test_client()
    course_id = resolve_course(client, token, "series-transcode", "转码课程")["course_id"]

    source = tmp_path / "mpeg4.avi"
    from tests.util import make_sample_video_variant

    make_sample_video_variant(source, vcodec="mpeg4", acodec="libmp3lame", size="1280x720", duration=3)
    info = upload_via_api(client, token, course_id, source, upload_key="transcode-1", bvid="BVTRANS", cid="3")
    episode_id = info["episode_id"]
    assert process_all(app) == 1

    cfg = app.extensions["coursedock_config"]
    conn = db_conn(app)
    try:
        episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        assert episode["status"] == "ready", episode["status_message"]
        media = Path(cfg.MEDIA_DIR) / episode["media_path"]
        out = media_processing.probe_media(media, cfg)
        assert out["video_codec"] == "h264"
        assert out["audio_codec"] == "aac"
        assert out["pix_fmt"] in ("yuv420p", "yuvj420p")
        assert out["width"] <= 640 and out["height"] <= 360
        assert out["height"] == 360 and out["width"] == 640
        assert abs(out["duration"] - 3.0) < 0.6
        assert episode["height"] == 360 and episode["width"] == 640
    finally:
        conn.close()


def test_cleanup_orphan_upload_dirs_removes_only_stale_unknown_dirs(tmp_app):
    cfg = tmp_app.extensions["coursedock_config"]
    conn = db_conn(tmp_app)
    try:
        course_id = insert_course(conn, "清理课程")
        now = now_iso()
        conn.execute(
            """
            INSERT INTO upload_sessions (
                id, course_id, upload_key, filename, ext, total_size, chunk_size, total_chunks,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'uploading', ?, ?)
            """,
            ("knownsession", course_id, "cleanup-known", "a.mp4", ".mp4", 10, 10, 1, now, now),
        )
        uploads_dir = Path(cfg.UPLOADS_DIR)
        old = time.time() - 48 * 3600
        stale_orphan = uploads_dir / "staleorphan"
        fresh_orphan = uploads_dir / "freshorphan"
        known_dir = uploads_dir / "knownsession"
        hidden = uploads_dir / ".hidden"
        for directory in (stale_orphan, fresh_orphan, known_dir, hidden):
            directory.mkdir(parents=True, exist_ok=True)
        for directory in (stale_orphan, known_dir, hidden):
            os.utime(directory, (old, old))
        loose_file = uploads_dir / "loose-file.txt"
        loose_file.write_text("x", encoding="utf-8")

        result = worker_module.run_cleanup(conn, cfg)
        assert result["uploads"] == 1
        assert not stale_orphan.exists()
        assert fresh_orphan.exists()
        assert known_dir.exists()
        assert hidden.exists()
        assert loose_file.exists()
    finally:
        conn.close()
