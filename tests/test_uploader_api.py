from __future__ import annotations

import io
import json
import shutil
import threading
import time
import urllib.error
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app import worker as worker_module
from app.db import connect_db
from downloader.coursedock_dl import cli, config as dl_config, manifest, media, naming, uploader
from downloader.coursedock_dl.errors import ApiError, ConfigError, DomainError
from downloader.coursedock_dl.uploader import CourseDockClient, UploadOutcome, UploadReport, build_upload_key
from tests.util import create_token, ffmpeg_bins, login_client, make_app, make_sample_video

BVID = "BV1UPLOADVI1"


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory):
    return make_sample_video(tmp_path_factory.mktemp("upload-video") / "sample.mp4")


@pytest.fixture
def live(tmp_path, sample_video):
    app = make_app(tmp_path)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    authed = login_client(app)
    token = create_token(authed, "uploader-test")
    cfg = app.extensions["coursedock_config"]
    try:
        yield {
            "app": app,
            "cfg": cfg,
            "url": f"http://127.0.0.1:{port}",
            "token": token,
            "tmp": tmp_path,
            "sample": sample_video,
            "ffmpeg_dir": Path(ffmpeg_bins()[0]).parent,
        }
    finally:
        server.shutdown()
        thread.join(timeout=5)


def db(app):
    return connect_db(app.extensions["coursedock_config"].DATABASE_PATH)


def make_course_dir(tmp: Path, sample: Path, ffmpeg_dir: Path, *, n=2, title="上传课程", series_key=None, bvid=BVID,
                    dirname="course", tamper=None, duplicates=False, failed_index=None, cid_start=100):
    course_dir = tmp / dirname
    (course_dir / ".coursedock").mkdir(parents=True, exist_ok=True)
    series_key = series_key or f"bilibili:video:{bvid}"
    episodes = {}
    order = 0
    for i in range(1, n + 1):
        order += 1
        cid = str(cid_start + i)
        name = naming.episode_filename(order, f"第{i}讲", total=n)
        path = course_dir / name
        shutil.copyfile(sample, path)
        info = media.verify_media_file(path, ffmpeg_dir, expected_duration=6.0)
        rec = {
            "order": order, "bvid": bvid, "cid": cid, "part": i, "title": f"第{i}讲",
            "source_url": f"https://www.bilibili.com/video/{bvid}" + (f"?p={i}" if n > 1 else ""),
            "status": "downloaded", "filename": name, "ext": ".mp4", "size": info.size,
            "duration": info.duration, "width": info.width, "height": info.height,
            "vcodec": info.vcodec, "acodec": info.acodec, "sha256": info.sha256,
            "verified_at": manifest.iso_now(), "downloaded_at": manifest.iso_now(),
        }
        if failed_index == i:
            rec["status"] = "failed"
            rec["last_error"] = "模拟下载失败"
            rec.pop("filename", None)
            path.unlink()
        episodes[f"{bvid}:{cid}"] = rec
    if duplicates and n >= 1:
        first = episodes[f"{bvid}:{cid_start + 1}"]
        order += 1
        dup_name = naming.episode_filename(order, "重复剧集", total=order)
        shutil.copyfile(sample, course_dir / dup_name)
        dup = dict(first)
        dup.update(order=order, title="重复剧集", filename=dup_name, uploaded_at=None)
        episodes[f"{bvid}:{cid_start + 1}:dup"] = dup
    if tamper:
        target = course_dir / episodes[f"{bvid}:{cid_start + tamper}"]["filename"]
        data = bytearray(target.read_bytes())
        data[-1] ^= 0xFF
        target.write_bytes(bytes(data))
    manifest.save_manifest(course_dir, {
        "version": 1, "platform": "bilibili", "series_key": series_key, "title": title,
        "description": "上传测试简介", "kind": "video",
        "source_url": f"https://www.bilibili.com/video/{bvid}",
        "created_at": manifest.iso_now(), "updated_at": manifest.iso_now(), "episodes": episodes,
    })
    return course_dir


def upload_cfg(live, **extra):
    overrides = {
        "server_url": live["url"], "token": live["token"], "retries": 2, "wait_timeout": 20,
    }
    overrides.update(extra)
    return dl_config.load_config(overrides=overrides)


def no_sleep(seconds):
    return None


def read_manifest(course_dir):
    return json.loads(manifest.manifest_path(course_dir).read_text(encoding="utf-8"))


def test_upload_end_to_end_and_dedupe(live):
    live_cfg = upload_cfg(live)
    course_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=2)
    logs = []
    report = uploader.run_upload(live_cfg, str(course_dir), wait=False, log=logs.append, sleep=no_sleep)
    assert report.ok and report.course_created is True and report.course_id
    assert [o.status for o in report.outcomes] == ["uploaded", "uploaded"]
    assert all(o.episode_id for o in report.outcomes)
    text = "\n".join(logs)
    assert "开始分块上传" in text and "上传完成，服务器已接收全部数据" in text and "上传进度：" in text

    data = read_manifest(course_dir)
    recs = sorted(data["episodes"].values(), key=lambda r: r["order"])
    assert all(r.get("uploaded_at") and r.get("uploaded_episode_id") and r.get("uploaded_session_id") for r in recs)
    assert data["description"] == "上传测试简介"

    conn = db(live["app"])
    try:
        course = conn.execute("SELECT * FROM courses WHERE id = ?", (report.course_id,)).fetchone()
        assert course["title"] == "上传课程" and course["description"] == "上传测试简介"
        assert course["source_platform"] == "bilibili" and course["source_series_id"] == f"bilibili:video:{BVID}"
        eps = conn.execute("SELECT * FROM episodes WHERE course_id = ? ORDER BY position", (report.course_id,)).fetchall()
        assert len(eps) == 2
        assert [(e["source_bvid"], e["source_cid"], e["source_part"], e["source_order"], e["title"], e["status"]) for e in eps] == [
            (BVID, "101", 1, 1, "第1讲", "queued"),
            (BVID, "102", 2, 2, "第2讲", "queued"),
        ]
        assert [e["sha256"] for e in eps] == [r["sha256"] for r in recs]
        sessions = conn.execute("SELECT * FROM upload_sessions WHERE course_id = ?", (report.course_id,)).fetchall()
        assert len(sessions) == 2 and all(s["status"] == "completed" for s in sessions)
        assert conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status = 'pending'").fetchone()["c"] == 2
    finally:
        conn.close()

    # second run: manifest upload markers let the uploader skip without contacting upload endpoints
    report2 = uploader.run_upload(live_cfg, str(course_dir), wait=False, log=lambda *a: None, sleep=no_sleep)
    assert report2.ok and [o.status for o in report2.outcomes] == ["skipped", "skipped"]
    assert report2.course_id == report.course_id and report2.course_created is False

    # a second local copy of the same course (another machine / lost manifest) adds only the new episode;
    # the overlapping BVID+CID is deduplicated by the server
    course_dir4 = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=2, dirname="course-overlap", cid_start=102)
    data4 = read_manifest(course_dir4)
    # make the first record (cid 103) match an uploaded episode by pointing its source at cid 102
    recs4 = sorted(data4["episodes"].values(), key=lambda r: r["order"])
    recs4[0]["cid"] = "102"
    recs4[0]["source_url"] = f"https://www.bilibili.com/video/{BVID}?p=2"
    manifest.save_manifest(course_dir4, data4)
    report4 = uploader.run_upload(live_cfg, str(course_dir4), wait=True, poll_interval=2.0, log=lambda *a: None, sleep=no_sleep)
    assert report4.ok and report4.course_id == report.course_id and report4.course_created is False
    assert [o.status for o in report4.outcomes] == ["exists", "uploaded"]
    assert report4.outcomes[0].episode_id == report.outcomes[1].episode_id

    conn = db(live["app"])
    try:
        eps = conn.execute("SELECT source_cid FROM episodes WHERE course_id = ? ORDER BY position", (report.course_id,)).fetchall()
        assert [e["source_cid"] for e in eps] == ["101", "102", "104"]
    finally:
        conn.close()

    # worker turns queued episodes into playable ones
    conn = db(live["app"])
    try:
        assert worker_module.run_pending_jobs(conn, live["cfg"]) == 3
        ready = conn.execute("SELECT COUNT(*) AS c FROM episodes WHERE course_id = ? AND status = 'ready'", (report.course_id,)).fetchone()["c"]
        assert ready == 3
    finally:
        conn.close()


def test_upload_resumes_interrupted_session(live):
    live_cfg = upload_cfg(live)
    course_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=1)
    rec = next(iter(read_manifest(course_dir)["episodes"].values()))
    series_key = f"bilibili:video:{BVID}"
    client = CourseDockClient(live["url"], live["token"], sleep=no_sleep)
    resolved = client.resolve_course(series_key, "上传课程", "上传测试简介")
    course_id = resolved["course_id"]
    upload_key = build_upload_key(series_key, rec["bvid"], rec["cid"])
    payload = {
        "course_id": course_id, "upload_key": upload_key, "filename": rec["filename"], "size": rec["size"],
        "sha256": rec["sha256"], "title": rec["title"], "description": "",
        "source": {"bvid": rec["bvid"], "cid": rec["cid"], "part": rec["part"], "order": rec["order"]},
    }
    info = client.create_upload_session(payload)
    assert info["result"] == "created" and info["total_chunks"] >= 3
    raw = (course_dir / rec["filename"]).read_bytes()
    chunk_size = info["chunk_size"]
    # simulate an interrupted upload: only the first and third chunks reached the server
    client.upload_chunk(info["id"], 0, raw[:chunk_size])
    client.upload_chunk(info["id"], 2, raw[2 * chunk_size:3 * chunk_size])
    before = client.get_session(info["id"])
    assert before["received_chunks"] == [0, 2]

    logs = []
    report = uploader.run_upload(live_cfg, str(course_dir), wait=False, log=logs.append, sleep=no_sleep)
    assert report.ok and [o.status for o in report.outcomes] == ["uploaded"]
    text = "\n".join(logs)
    assert "从已上传的分块继续" in text and "服务器已有 2/" in text
    after = client.get_session(info["id"])
    assert after["status"] == "completed" and after["sha256"] == rec["sha256"]
    assert read_manifest(course_dir)["episodes"][f"{BVID}:{rec['cid']}"]["uploaded_at"]

    conn = db(live["app"])
    try:
        ep = conn.execute("SELECT * FROM episodes WHERE course_id = ?", (course_id,)).fetchone()
        assert ep["status"] == "queued" and ep["sha256"] == rec["sha256"]
    finally:
        conn.close()


def test_upload_wait_polls_until_server_processing_finishes(live):
    live_cfg = upload_cfg(live, wait_timeout=30)
    course_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=1)
    stop = threading.Event()
    worker_errors = []

    def run_worker():
        conn = connect_db(live["cfg"].DATABASE_PATH)
        try:
            while not stop.is_set():
                try:
                    processed = worker_module.run_pending_jobs(conn, live["cfg"], limit=1)
                except Exception as exc:  # pragma: no cover
                    worker_errors.append(exc)
                    break
                stop.wait(0.05 if not processed else 0.01)
        finally:
            conn.close()

    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()
    logs = []
    try:
        report = uploader.run_upload(live_cfg, str(course_dir), wait=True, poll_interval=0.05, log=logs.append, sleep=time.sleep)
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not worker_errors
    assert report.ok and report.outcomes[0].status == "uploaded"
    assert report.outcomes[0].processing_status == "ready"
    text = "\n".join(logs)
    assert "等待服务器处理完成" in text and "服务器处理完成，可以在学习站观看" in text

    conn = db(live["app"])
    try:
        ep = conn.execute("SELECT * FROM episodes WHERE course_id = ?", (report.course_id,)).fetchone()
        assert ep["status"] == "ready" and ep["duration_seconds"] and ep["media_path"]
        assert (Path(live["cfg"].MEDIA_DIR) / ep["media_path"]).is_file()
    finally:
        conn.close()


def test_upload_wait_timeout_is_not_a_failure_and_processing_failure_is(live):
    live_cfg = upload_cfg(live, wait_timeout=5)
    course_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=1)
    logs = []
    # no worker running: polling eventually gives up and reports the upload as successful but still processing
    report = uploader.run_upload(live_cfg, str(course_dir), wait=True, poll_interval=2.5, log=logs.append, sleep=no_sleep)
    assert report.ok and report.outcomes[0].status == "uploaded"
    assert report.outcomes[0].processing_status == "queued"
    assert "服务器仍在处理" in "\n".join(logs)

    class FakeClient:
        def __init__(self, statuses):
            self.statuses = list(statuses)
            self.calls = 0

        def get_session(self, sid):
            status, msg = self.statuses[min(self.calls, len(self.statuses) - 1)]
            self.calls += 1
            return {"ok": True, "episode": {"status": status, "status_message": msg}}

    fake_ok = FakeClient([("queued", None), ("processing", None), ("ready", None)])
    assert uploader.poll_processing(fake_ok, "sid", timeout=10, interval=0.5, log=lambda *a: None, sleep=no_sleep) == ("ready", "")
    assert fake_ok.calls == 3

    fake_fail = FakeClient([("processing", None), ("failed", "FFmpeg 处理失败：坏文件")])
    status, msg = uploader.poll_processing(fake_fail, "sid", timeout=10, interval=0.5, log=lambda *a: None, sleep=no_sleep)
    assert status == "failed" and "坏文件" in msg

    class FailingGet:
        def get_session(self, sid):
            raise ApiError("无法连接学习站", None)

    status, msg = uploader.poll_processing(FailingGet(), "sid", timeout=10, interval=0.5, log=lambda *a: None, sleep=no_sleep)
    assert status == "unknown" and "查询处理状态失败" in msg


def test_upload_validates_local_files_and_credentials(live):
    live_cfg = upload_cfg(live)

    # 1) tampered file (same size, different bytes) is rejected before creating any upload session
    tampered = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=1, dirname="tampered", tamper=1)
    report = uploader.run_upload(live_cfg, str(tampered), wait=False, log=lambda *a: None, sleep=no_sleep)
    assert not report.ok and len(report.outcomes) == 1
    assert report.outcomes[0].status == "failed"
    assert "SHA-256" in report.outcomes[0].reason and "download --force" in report.outcomes[0].reason
    assert not any(r.get("uploaded_at") for r in read_manifest(tampered)["episodes"].values())
    conn = db(live["app"])
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM upload_sessions").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM episodes").fetchone()["c"] == 0
    finally:
        conn.close()

    # 2) missing local file is an explicit failure, other episodes still upload
    missing_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=2, dirname="missing")
    recs = sorted(read_manifest(missing_dir)["episodes"].values(), key=lambda r: r["order"])
    (missing_dir / recs[1]["filename"]).unlink()
    report2 = uploader.run_upload(live_cfg, str(missing_dir), wait=False, log=lambda *a: None, sleep=no_sleep)
    assert [o.status for o in report2.outcomes] == ["uploaded", "failed"]
    assert "本地文件不存在" in report2.outcomes[1].reason
    # failed episode is not marked uploaded and can be retried after the file is restored
    data = read_manifest(missing_dir)
    assert data["episodes"][f"{BVID}:{recs[1]['cid']}"].get("uploaded_at") is None
    shutil.copyfile(live["sample"], missing_dir / recs[1]["filename"])
    report3 = uploader.run_upload(live_cfg, str(missing_dir), wait=False, log=lambda *a: None, sleep=no_sleep)
    assert [o.status for o in report3.outcomes] == ["skipped", "uploaded"]

    # 3) config / credential errors are clear
    with pytest.raises(ConfigError) as exc:
        CourseDockClient("", "tok")
    assert "未配置学习站地址" in str(exc.value)
    with pytest.raises(ConfigError) as exc:
        CourseDockClient("https://study.example.com", "  ")
    assert "未配置上传 Token" in str(exc.value)
    with pytest.raises(ConfigError):
        CourseDockClient("ftp://study.example.com", "tok")
    bad_token_cfg = upload_cfg(live, token="cdl_this-is-not-a-valid-token")
    other_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=1, dirname="other")
    with pytest.raises(ConfigError) as exc:
        uploader.run_upload(bad_token_cfg, str(other_dir), wait=False, log=lambda *a: None, sleep=no_sleep)
    assert "无效或已撤销" in str(exc.value) and "设置" in str(exc.value)


def test_upload_skips_unfinished_and_dedupes_same_bvid_cid(live):
    live_cfg = upload_cfg(live)
    course_dir = make_course_dir(live["tmp"], live["sample"], live["ffmpeg_dir"], n=2, dirname="dedupe", duplicates=True, failed_index=2)
    logs = []
    report = uploader.run_upload(live_cfg, str(course_dir), wait=False, log=logs.append, sleep=no_sleep)
    assert report.ok
    assert [o.status for o in report.outcomes] == ["uploaded", "skipped", "exists"]
    assert report.outcomes[1].reason.startswith("尚未下载完成")
    assert report.outcomes[2].episode_id == report.outcomes[0].episode_id
    text = "\n".join(logs)
    assert "BVID+CID 去重" in text
    data = read_manifest(course_dir)
    recs = sorted(data["episodes"].values(), key=lambda r: r["order"])
    assert recs[0].get("uploaded_at") and not recs[1].get("uploaded_at") and recs[2].get("uploaded_at")
    assert recs[1]["status"] == "failed"

    conn = db(live["app"])
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM episodes").fetchone()["c"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM upload_sessions").fetchone()["c"] == 1
    finally:
        conn.close()

    # --force re-submits already-uploaded episodes, but the server still dedupes by upload_key/source
    report2 = uploader.run_upload(live_cfg, str(course_dir), force=True, wait=False, log=lambda *a: None, sleep=no_sleep)
    assert report2.ok
    assert [o.status for o in report2.outcomes] == ["exists", "skipped", "exists"]
    conn = db(live["app"])
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM episodes").fetchone()["c"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM upload_sessions").fetchone()["c"] == 1
    finally:
        conn.close()


def test_upload_rejects_bad_manifest_and_series_key():
    with pytest.raises(DomainError) as exc:
        build_upload_key("bilibili:video:BV1 bad key", BVID, "1")
    assert "upload_key" in str(exc.value)
    assert len(build_upload_key(f"bilibili:video:{BVID}", BVID, "123")) <= 160
    with pytest.raises(DomainError):
        uploader.run_upload(dl_config.load_config(overrides={"server_url": "https://x", "token": "t"}), "/definitely/not/here")


def test_http_client_retry_and_error_mapping():
    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    calls = []
    sleeps = []

    def opener(request, timeout=None):
        calls.append((request.full_url, request.get_method(), timeout, dict(request.header_items())))
        if len(calls) == 1:
            raise urllib.error.URLError("temporary dns failure")
        if len(calls) == 2:
            raise TimeoutError("read timed out")
        return FakeResponse({"ok": True, "id": "sess", "status": "uploading"})

    client = CourseDockClient("https://study.example.com/", "cdl_secret_token", retries=3, sleep=sleeps.append, opener=opener)
    data = client.get_session("sess")
    assert data["id"] == "sess" and len(calls) == 3 and sleeps == [1, 2]
    url, method, timeout, headers = calls[0]
    assert url == "https://study.example.com/api/upload-sessions/sess" and method == "GET"
    assert headers.get("Authorization") == "Bearer cdl_secret_token"
    assert "cdl_secret_token" not in url

    # non-retryable HTTP errors surface the server's JSON error message
    calls.clear()

    def opener_401(request, timeout=None):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"ok": false, "error": "\\u4e0a\\u4f20 Token \\u65e0\\u6548\\u6216\\u5df2\\u64a4\\u9500"}'))

    client2 = CourseDockClient("https://study.example.com", "cdl_x", retries=3, sleep=lambda s: None, opener=opener_401)
    with pytest.raises(ApiError) as exc:
        client2.create_upload_session({"course_id": 1})
    assert exc.value.status == 401 and "无效或已撤销" in exc.value.message
    assert len(calls) == 1

    # 5xx is retried then reported
    calls.clear()

    def opener_503(request, timeout=None):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 503, "Unavailable", {}, io.BytesIO(b"<html>down</html>"))

    sleeps2 = []
    client3 = CourseDockClient("https://study.example.com", "cdl_x", retries=2, sleep=sleeps2.append, opener=opener_503)
    with pytest.raises(ApiError) as exc:
        client3.get_session("s")
    assert exc.value.status == 503 and len(calls) == 2 and len(sleeps2) == 1

    # complete_upload retries 409 "assembling" responses with a delay
    class FlakyComplete(CourseDockClient):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.n = 0

        def request(self, method, path, **kw):
            self.n += 1
            if self.n < 3:
                raise ApiError("文件正在合并校验，请稍后重试", 409)
            return {"ok": True, "result": "completed", "id": "s"}

    sleeps3 = []
    flaky = FlakyComplete("https://study.example.com", "cdl_x", sleep=sleeps3.append, complete_retries=4)
    assert flaky.complete_upload("s")["result"] == "completed"
    assert flaky.n == 3 and sleeps3 == [2.0, 2.0]

    # network failure exhausts retries with a clear message
    def opener_fail(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    client4 = CourseDockClient("https://study.example.com", "cdl_x", retries=2, sleep=lambda s: None, opener=opener_fail)
    with pytest.raises(ApiError) as exc:
        client4.get_session("s")
    assert exc.value.status is None and "无法连接学习站" in exc.value.message and "connection refused" in exc.value.message


def test_cli_upload_report_and_status(tmp_path, sample_video):
    ffmpeg_dir = Path(ffmpeg_bins()[0]).parent
    course_dir = make_course_dir(tmp_path, sample_video, ffmpeg_dir, n=2, dirname="cli-course")
    recs = sorted(read_manifest(course_dir)["episodes"].values(), key=lambda r: r["order"])
    recs[0]["uploaded_at"] = manifest.iso_now()
    recs[0]["uploaded_episode_id"] = 7
    manifest.save_manifest(course_dir, read_manifest(course_dir))

    # status command reads the manifest and reports local/uploaded state
    code = cli.main(["status", str(course_dir)])
    assert code == 0
    # capsys not used here; main returned 0 and printed the summary

    # upload command prints summary and returns 1 when any episode failed
    def fake_upload_fail(cfg, path, force=False, wait=True, log=print):
        assert cfg.server_url == "https://study.example.com" and cfg.token == "cdl_cli_token"
        return UploadReport(
            course_id=3, course_title="CLI 上传课程", course_created=False, course_dir=Path(path),
            outcomes=[
                UploadOutcome(1, "k1", "第1讲", "uploaded", 11, "", "ready"),
                UploadOutcome(2, "k2", "第2讲", "failed", None, "服务器处理失败：坏文件", "failed"),
            ],
        )

    import downloader.coursedock_dl.cli as cli_module

    original = cli_module.run_upload
    cli_module.run_upload = fake_upload_fail
    try:
        code = cli_module.main(["upload", str(course_dir), "--url", "https://study.example.com", "--token", "cdl_cli_token", "--no-wait"])
    finally:
        cli_module.run_upload = original
    assert code == 1

    def fake_upload_ok(cfg, path, force=False, wait=True, log=print):
        assert wait is False
        return UploadReport(
            course_id=3, course_title="CLI 上传课程", course_created=True, course_dir=Path(path),
            outcomes=[UploadOutcome(1, "k1", "第1讲", "uploaded", 11)],
        )

    cli_module.run_upload = fake_upload_ok
    try:
        code = cli_module.main(["upload", str(course_dir), "--url", "https://study.example.com", "--token", "cdl_cli_token", "--no-wait"])
    finally:
        cli_module.run_upload = original
    assert code == 0
