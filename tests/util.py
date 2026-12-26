from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from app import create_app
from app.db import connect_db, transaction
from app.timeutil import now_iso, to_iso, utcnow

ADMIN_USERNAME = "owner"
ADMIN_PASSWORD = "correct-horse-1"


def ffmpeg_bins():
    try:
        import static_ffmpeg

        static_ffmpeg.add_paths()
    except Exception:
        pass
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("ffmpeg/ffprobe not available")
    return ffmpeg, ffprobe


def build_config(tmp_path: Path, **overrides) -> dict:
    ffmpeg, ffprobe = ffmpeg_bins()
    config = {
        "DATA_DIR": tmp_path / "data",
        "DATABASE_PATH": tmp_path / "data" / "study.sqlite3",
        "UPLOADS_DIR": tmp_path / "uploads",
        "MEDIA_DIR": tmp_path / "media",
        "BACKUP_DIR": tmp_path / "backups",
        "SECRET_KEY": "test-secret-key-please-change",
        "ADMIN_PASSWORD": ADMIN_PASSWORD,
        "ADMIN_USERNAME": ADMIN_USERNAME,
        "APP_BASE_URL": "https://study.example.test",
        "SESSION_COOKIE_SECURE": False,
        "UPLOAD_CHUNK_SIZE": 32 * 1024,
        "MAX_CONTENT_LENGTH": 512 * 1024,
        "TESTING": True,
        "FFMPEG_BIN": ffmpeg,
        "FFPROBE_BIN": ffprobe,
        "REMINDER_ENABLED": True,
        "REMINDER_TIME": "20:00",
        "REMINDER_GRACE_MINUTES": 180,
        "REMINDER_MAX_ATTEMPTS": 3,
        "FEISHU_WEBHOOK_URL": "",
        "FEISHU_WEBHOOK_SECRET": "",
        "WORKER_POLL_SECONDS": 0.05,
    }
    config.update(overrides)
    return config


def make_app(tmp_path: Path, **overrides):
    return create_app(build_config(tmp_path, **overrides))


def make_sample_video(target: Path) -> Path:
    ffmpeg, _ = ffmpeg_bins()
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", "6",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-shortest", "-movflags", "+faststart",
        str(target),
    ]
    subprocess.run(cmd, check=True, timeout=120)
    return target


def make_sample_video_variant(target: Path, vcodec: str = "mpeg4", acodec: str = "libmp3lame",
                              size: str = "640x360", duration: int = 3) -> Path:
    ffmpeg, _ = ffmpeg_bins()
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100",
        "-t", str(duration),
        "-c:v", vcodec, "-q:v", "8",
        "-c:a", acodec, "-b:a", "96k", "-shortest",
        str(target),
    ]
    subprocess.run(cmd, check=True, timeout=120)
    return target


def login(client, username=ADMIN_USERNAME, password=ADMIN_PASSWORD, next_url=None, remember=True):
    data = {"username": username, "password": password}
    if remember:
        data["remember"] = "1"
    if next_url:
        data["next"] = next_url
    return client.post("/login", data=data, follow_redirects=False)


def fetch_csrf(client, path="/login"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess.get("csrf", "")


def login_client(app):
    client = app.test_client()
    csrf = fetch_csrf(client, "/login")
    resp = client.post(
        "/login",
        data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD, "remember": "1", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 302, resp.data[:500]
    return client


def csrf_of(client) -> str:
    with client.session_transaction() as sess:
        return sess.get("csrf", "")


def create_token(client, name="downloader") -> str:
    resp = client.post("/api/tokens", json={"name": name}, headers={"X-CSRF-Token": csrf_of(client)})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["token"]


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def resolve_course(client, token: str, series_key: str, title: str = "测试课程") -> dict:
    resp = client.post(
        "/api/import/resolve-course",
        json={"series_key": series_key, "title": title},
        headers=auth_headers(token),
    )
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def reset_course(client, token: str, course_id: int, video_path: Path, upload_key: str = "key-1",
                 bvid: str | None = "BV1TEST", cid: str | None = "1001", title: str | None = None,
                 size: int | None = None, sha256: str | None = None):
    payload = {
        "course_id": course_id,
        "upload_key": upload_key,
        "filename": video_path.name,
        "size": size if size is not None else video_path.stat().st_size,
        "title": title or video_path.stem,
    }
    if bvid is not None or cid is not None:
        payload["source"] = {"bvid": bvid, "cid": cid, "part": 1, "order": 1}
    if sha256:
        payload["sha256"] = sha256
    return client.post("/api/upload-sessions", json=payload, headers=auth_headers(token))


def upload_via_api(client, token: str, course_id: int, video_path: Path, upload_key: str = "key-1",
                   bvid: str | None = "BV1TEST", cid: str | None = "1001", title: str | None = None,
                   skip_chunks: set[int] | None = None, complete: bool = True, extra: dict | None = None):
    resp = reset_course(client, token, course_id, video_path, upload_key=upload_key, bvid=bvid, cid=cid, title=title)
    assert resp.status_code == 200, resp.get_json()
    info = resp.get_json()
    if info["result"] == "exists":
        return info
    data = video_path.read_bytes()
    chunk_size = info["chunk_size"]
    received = set(info.get("received_chunks") or [])
    for index in range(info["total_chunks"]):
        if index in received or (skip_chunks and index in skip_chunks):
            continue
        chunk = data[index * chunk_size:(index + 1) * chunk_size]
        put = client.put(
            f"/api/upload-sessions/{info['id']}/chunks/{index}",
            data=chunk,
            headers={**auth_headers(token), "Content-Type": "application/octet-stream"},
        )
        assert put.status_code == 200, put.get_json()
    if not complete:
        return info
    done = client.post(f"/api/upload-sessions/{info['id']}/complete", json={}, headers=auth_headers(token))
    assert done.status_code == 200, done.get_json()
    return done.get_json()


def insert_course(conn, title="测试课程", description="", platform=None, series_id=None) -> int:
    now = now_iso()
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO courses (title, description, source_platform, source_series_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (title, description, platform, series_id, now, now),
        )
        return int(cur.lastrowid)


def insert_episode(conn, course_id: int, title: str, position: int, duration: float = 600.0,
                   status: str = "ready", media_path: str | None = None, poster_path: str | None = None,
                   bvid: str | None = None, cid: str | None = None) -> int:
    now = now_iso()
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO episodes (
                course_id, title, position, source_bvid, source_cid, status, duration_seconds,
                width, height, media_path, poster_path, file_size, created_at, updated_at, ready_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1080, 1920, ?, ?, 0, ?, ?, ?)
            """,
            (course_id, title, position, bvid, cid, status, duration, media_path, poster_path, now, now,
             now if status == "ready" else None),
        )
        return int(cur.lastrowid)


def insert_course_with_episodes(conn, n=4, durations=None, title="测试课程") -> tuple[int, list[int]]:
    course_id = insert_course(conn, title=title)
    ids = []
    for i in range(n):
        duration = durations[i] if durations else 600.0
        ids.append(insert_episode(conn, course_id, f"第{i + 1}讲 内容", (i + 1) * 1000, duration))
    return course_id, ids


def default_sender_ok(config, payload, timestamp=None):
    return True, None
