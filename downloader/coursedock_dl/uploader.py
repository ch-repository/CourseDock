from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .config import DownloaderConfig
from .errors import ApiError, ConfigError, DomainError
from .manifest import iso_now, load_manifest, resolve_course_dir, save_manifest
from .naming import file_sha256
from .timefmt import format_size

UPLOAD_KEY_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,160}$")


@dataclass
class UploadOutcome:
    order: int
    key: str
    title: str
    status: str  # uploaded | exists | skipped | failed
    episode_id: int | None = None
    reason: str = ""
    processing_status: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("uploaded", "exists", "skipped")


@dataclass
class UploadReport:
    course_id: int | None
    course_title: str
    course_created: bool
    course_dir: Path
    outcomes: list[UploadOutcome] = field(default_factory=list)

    @property
    def failures(self) -> list[UploadOutcome]:
        return [o for o in self.outcomes if not o.ok]

    @property
    def ok(self) -> bool:
        return not self.failures

    def count(self, status: str) -> int:
        return sum(1 for o in self.outcomes if o.status == status)


class CourseDockClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        request_timeout: float = 30.0,
        chunk_timeout: float = 300.0,
        retries: int = 4,
        complete_retries: int = 8,
        sleep=time.sleep,
        opener=None,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        if not self.base_url:
            raise ConfigError(
                "未配置学习站地址：请在 config.toml 的 [server] url 填写，或设置环境变量 COURSEDOCK_URL（例如 https://study.example.com）。"
            )
        if not (self.base_url.startswith("http://") or self.base_url.startswith("https://")):
            raise ConfigError("学习站地址必须以 http:// 或 https:// 开头。")
        self.token = (token or "").strip()
        if not self.token:
            raise ConfigError(
                "未配置上传 Token：请在网站“设置”页生成上传 Token，"
                "写入 config.toml 的 [server] token 或设置环境变量 COURSEDOCK_TOKEN。"
            )
        self.request_timeout = float(request_timeout)
        self.chunk_timeout = float(chunk_timeout)
        self.retries = max(1, int(retries))
        self.complete_retries = max(1, int(complete_retries))
        self.sleep = sleep
        self.opener = opener or urllib.request.urlopen

    @staticmethod
    def _decode_error(raw: bytes) -> tuple[str, dict]:
        text = raw.decode("utf-8", errors="replace").strip()
        try:
            data = json.loads(text)
        except ValueError:
            return (text[:300] if text else "空响应"), {}
        if isinstance(data, dict):
            message = str(data.get("error") or data.get("message") or "")
            if message:
                return message, data
        return (text[:300] if text else "空响应"), {}

    def _url(self, path: str) -> str:
        return self.base_url + path

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body=None,
        raw_body: bytes | None = None,
        timeout: float | None = None,
        retries: int | None = None,
    ) -> dict:
        attempts = self.retries if retries is None else max(1, int(retries))
        body = None
        headers = {"Accept": "application/json", "User-Agent": "CourseDock-Uploader/1.0"}
        headers["Authorization"] = f"Bearer {self.token}"
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif raw_body is not None:
            body = raw_body
            headers["Content-Type"] = "application/octet-stream"
        last_message = ""
        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(self._url(path), data=body, headers=headers, method=method)
            try:
                with self.opener(request, timeout=timeout or self.request_timeout) as response:
                    raw = response.read()
                if not raw:
                    return {}
                try:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    raise ApiError("服务器返回了无法解析的响应", None)
                if isinstance(data, dict) and data.get("ok") is False:
                    raise ApiError(str(data.get("error") or "请求失败"), None, data)
                return data if isinstance(data, dict) else {}
            except urllib.error.HTTPError as exc:
                try:
                    raw = exc.read()
                except Exception:
                    raw = b""
                message, payload = self._decode_error(raw)
                if exc.code in (429, 500, 502, 503, 504) and attempt < attempts:
                    last_message = f"HTTP {exc.code}：{message}"
                    self.sleep(min(5, 2 ** (attempt - 1)))
                    continue
                raise ApiError(message or f"服务器返回 HTTP {exc.code}", exc.code, payload)
            except ApiError:
                raise
            except (urllib.error.URLError, TimeoutError, OSError, ConnectionError) as exc:
                reason = getattr(exc, "reason", exc)
                last_message = f"无法连接服务器：{reason}"
                if attempt < attempts:
                    self.sleep(min(5, 2 ** (attempt - 1)))
                    continue
                raise ApiError(f"无法连接学习站 {self.base_url}（{reason}）", None)
        raise ApiError(last_message or "请求失败", None)

    # ------------------------------------------------------------ API wrappers
    def resolve_course(self, series_key: str, title: str, description: str = "") -> dict:
        return self.request(
            "POST",
            "/api/import/resolve-course",
            json_body={"series_key": series_key, "title": title, "description": description},
        )

    def create_upload_session(self, payload: dict) -> dict:
        return self.request("POST", "/api/upload-sessions", json_body=payload)

    def get_session(self, session_id: str) -> dict:
        return self.request("GET", f"/api/upload-sessions/{session_id}")

    def upload_chunk(self, session_id: str, index: int, data: bytes) -> dict:
        return self.request(
            "PUT",
            f"/api/upload-sessions/{session_id}/chunks/{index}",
            raw_body=data,
            timeout=self.chunk_timeout,
        )

    def complete_upload(self, session_id: str) -> dict:
        last: ApiError | None = None
        for attempt in range(1, self.complete_retries + 1):
            try:
                return self.request("POST", f"/api/upload-sessions/{session_id}/complete", json_body={})
            except ApiError as exc:
                if exc.status == 409 and ("合并" in exc.message or "稍后" in exc.message) and attempt < self.complete_retries:
                    last = exc
                    self.sleep(2.0)
                    continue
                raise
        assert last is not None
        raise last


def _chunk_size_for(total_size: int, chunk_size: int, total_chunks: int, index: int) -> int:
    if index < total_chunks - 1:
        return chunk_size
    return total_size - chunk_size * (total_chunks - 1)


def upload_file_via_api(client: CourseDockClient, info: dict, file_path: Path, log=print) -> dict:
    session_id = info["id"]
    chunk_size = int(info["chunk_size"])
    total_chunks = int(info["total_chunks"])
    total_size = int(info["total_size"])
    if total_size != file_path.stat().st_size:
        raise ApiError("本地文件大小与上传会话不一致（文件可能已被修改）", None)
    received = set(int(i) for i in (info.get("received_chunks") or []))
    pending = [i for i in range(total_chunks) if i not in received]
    if received:
        log(f"    续传：服务器已有 {len(received)}/{total_chunks} 个分块，还需上传 {len(pending)} 个")
    bytes_done = sum(_chunk_size_for(total_size, chunk_size, total_chunks, i) for i in received)
    last_step = {"value": -1}

    def report(force: bool = False):
        pct = 100.0 if total_size <= 0 else min(100.0, bytes_done * 100.0 / total_size)
        step = 100 if bytes_done >= total_size else int(pct // 10) * 10
        if force or step > last_step["value"]:
            last_step["value"] = step
            log(f"    上传进度：{int(pct)}%（{format_size(bytes_done)} / {format_size(total_size)}）")

    report(force=True)
    with open(file_path, "rb") as handle:
        for index in pending:
            expected = _chunk_size_for(total_size, chunk_size, total_chunks, index)
            handle.seek(index * chunk_size)
            data = handle.read(chunk_size)
            if len(data) != expected:
                raise ApiError("读取本地文件时发现分块大小不符（文件可能在上传过程中被修改）", None)
            client.upload_chunk(session_id, index, data)
            bytes_done += expected
            report()
    return client.complete_upload(session_id)


def build_upload_key(series_key: str, bvid: str, cid: str) -> str:
    key = f"{series_key}:{bvid}:{cid}"
    if not UPLOAD_KEY_RE.fullmatch(key):
        raise DomainError(f"无法生成合法的 upload_key（series_key 含有不支持字符或过长）：{key[:80]}")
    return key


def poll_processing(server_client: CourseDockClient, session_id: str, timeout: float, interval: float = 2.0, log=print, sleep=time.sleep) -> tuple[str, str]:
    attempts = max(1, int(float(timeout) / max(0.01, float(interval))))
    status = "unknown"
    message = ""
    announced = False
    for attempt in range(attempts):
        try:
            data = server_client.get_session(session_id)
        except ApiError as exc:
            return "unknown", f"查询处理状态失败：{exc.message}"
        episode = data.get("episode") or {}
        status = str(episode.get("status") or "")
        message = str(episode.get("status_message") or "")
        if status in ("ready", "failed"):
            return status, message
        if not announced:
            log("    等待服务器处理完成…")
            announced = True
        if attempt < attempts - 1:
            sleep(interval)
    return status or "unknown", message


def run_upload(
    config: DownloaderConfig,
    path: str,
    *,
    force: bool = False,
    wait: bool = True,
    log=print,
    sleep=time.sleep,
    client: CourseDockClient | None = None,
    poll_interval: float = 2.0,
) -> UploadReport:
    course_dir = resolve_course_dir(path)
    manifest = load_manifest(course_dir)
    if manifest is None:
        raise DomainError(f"找不到课程清单：{course_dir}")
    series_key = str(manifest.get("series_key") or "").strip()
    title = str(manifest.get("title") or "").strip()
    if not series_key or not title:
        raise DomainError("清单缺少 series_key 或 title，无法上传。")
    description = str(manifest.get("description") or "")
    if client is None:
        client = CourseDockClient(config.server_url, config.token, sleep=sleep)

    try:
        resolved = client.resolve_course(series_key, title, description)
    except ApiError as exc:
        if exc.status == 401:
            raise ConfigError(f"上传 Token 无效或已撤销（{exc.message}）。请在网站“设置”页重新生成 Token 并更新配置。")
        raise
    course_id = int(resolved["course_id"])
    course_title = str(resolved.get("title") or title)
    created = bool(resolved.get("created"))
    log(f"学习站课程：{course_title}（ID {course_id}，{'新建' if created else '已存在'}）")

    records = []
    for rec in manifest["episodes"].values():
        if not isinstance(rec, dict):
            continue
        records.append(rec)
    records.sort(key=lambda r: (int(r.get("order") or 0), str(r.get("bvid") or ""), str(r.get("cid") or "")))

    outcomes: list[UploadOutcome] = []
    total = len(records)
    log(f"清单中共有 {total} 条剧集记录，开始上传…" if total else "清单中还没有任何剧集记录，请先运行 download。")

    for index, rec in enumerate(records, start=1):
        order = int(rec.get("order") or index)
        bvid = str(rec.get("bvid") or "").strip()
        cid = str(rec.get("cid") or "").strip()
        ep_title = str(rec.get("title") or rec.get("filename") or f"第 {order} 集")
        key = f"{bvid}:{cid}" if bvid and cid else str(order)
        filename = str(rec.get("filename") or "")
        label = f"[{index}/{total}] 第 {order} 集 {ep_title}"
        file_path = course_dir / filename if filename else None

        def fail(reason: str) -> UploadOutcome:
            log(f"{label}")
            log(f"    失败：{reason}")
            return UploadOutcome(order, key, ep_title, "failed", None, reason)

        def skip(reason: str, status: str = "skipped") -> UploadOutcome:
            log(f"{label}")
            log(f"    {reason}")
            return UploadOutcome(order, key, ep_title, status, rec.get("uploaded_episode_id"), reason)

        if not bvid or not cid:
            outcomes.append(fail("清单记录缺少 BVID 或 CID，无法上传"))
            continue
        if rec.get("uploaded_at") and not force:
            note = "已上传过，跳过" if file_path is not None and file_path.is_file() else "已上传过（本地文件不存在），跳过"
            outcomes.append(skip(note))
            continue
        if rec.get("status") != "downloaded":
            outcomes.append(skip(f"尚未下载完成（状态：{rec.get('status') or '未知'}），跳过"))
            continue
        if file_path is None or not file_path.is_file():
            outcomes.append(fail("本地文件不存在，请重新运行 download"))
            continue
        size = file_path.stat().st_size
        if int(rec.get("size") or 0) != size:
            outcomes.append(fail("本地文件大小与清单不一致，请重新运行 download --force 下载"))
            continue
        if int(rec.get("part") or 0) < 1:
            outcomes.append(fail("清单记录缺少有效的分 P 序号"))
            continue
        log(label)
        log("    校验本地文件（SHA-256）…")
        digest = file_sha256(file_path)
        recorded_sha = str(rec.get("sha256") or "")
        if recorded_sha and recorded_sha != digest:
            outcomes.append(fail("本地文件 SHA-256 与清单不一致（文件可能损坏），请重新运行 download --force"))
            continue
        try:
            upload_key = build_upload_key(series_key, bvid, cid)
        except DomainError as exc:
            outcomes.append(fail(str(exc)))
            continue
        payload = {
            "course_id": course_id,
            "upload_key": upload_key,
            "filename": rec.get("filename"),
            "size": size,
            "sha256": digest,
            "title": ep_title,
            "description": str(rec.get("description") or ""),
            "source": {"bvid": bvid, "cid": cid, "part": int(rec.get("part") or 1), "order": order},
        }
        try:
            info = client.create_upload_session(payload)
        except ApiError as exc:
            if exc.status == 401:
                raise ConfigError(f"上传 Token 无效或已撤销（{exc.message}）。请在网站“设置”页重新生成 Token 并更新配置。")
            rec["last_upload_error"] = exc.message
            rec["last_attempt_at"] = iso_now()
            save_manifest(course_dir, manifest)
            outcomes.append(fail(f"创建上传会话失败：{exc.message}"))
            continue

        result = info.get("result")
        if result == "exists" or info.get("status") == "completed":
            episode_id = info.get("episode_id") or (info.get("episode") or {}).get("id")
            rec["uploaded_at"] = iso_now()
            rec["uploaded_episode_id"] = episode_id
            rec["uploaded_sha256"] = digest
            rec.pop("last_upload_error", None)
            save_manifest(course_dir, manifest)
            log("    服务器已存在该视频（BVID+CID 去重），跳过上传")
            outcomes.append(UploadOutcome(order, key, ep_title, "exists", episode_id, "服务器已存在"))
            continue
        if result == "resumed":
            log("    发现未完成的上传会话，从已上传的分块继续")
        elif result != "created":
            outcomes.append(fail(f"服务器返回了未知的上传会话状态：{result}"))
            continue
        else:
            log("    创建上传会话，开始分块上传…")

        try:
            done = upload_file_via_api(client, info, file_path, log=log)
        except ApiError as exc:
            if exc.status == 401:
                raise ConfigError(f"上传 Token 无效或已撤销（{exc.message}）。请在网站“设置”页重新生成 Token 并更新配置。")
            rec["last_upload_error"] = exc.message
            rec["last_attempt_at"] = iso_now()
            save_manifest(course_dir, manifest)
            outcomes.append(fail(f"上传失败：{exc.message}（重新运行 upload 可断点续传）"))
            continue

        episode_id = done.get("episode_id")
        session_id = done.get("id") or info.get("id")
        rec["uploaded_at"] = iso_now()
        rec["uploaded_episode_id"] = episode_id
        rec["uploaded_session_id"] = session_id
        rec["uploaded_sha256"] = done.get("sha256") or digest
        rec.pop("last_upload_error", None)
        rec.pop("last_attempt_at", None)
        save_manifest(course_dir, manifest)
        log("    上传完成，服务器已接收全部数据")

        processing_status = ""
        if wait and session_id:
            processing_status, status_message = poll_processing(
                client, session_id, timeout=float(config.wait_timeout), interval=poll_interval, log=log, sleep=sleep
            )
            if processing_status == "ready":
                log("    服务器处理完成，可以在学习站观看")
            elif processing_status == "failed":
                reason = f"已上传，但服务器处理失败：{status_message or '未知错误'}（可在网站课程管理页重试处理）"
                log(f"    {reason}")
                outcomes.append(UploadOutcome(order, key, ep_title, "failed", episode_id, reason, "failed"))
                continue
            else:
                log("    服务器仍在处理（转码/生成封面），可稍后在课程管理页查看状态")
        outcomes.append(UploadOutcome(order, key, ep_title, "uploaded", episode_id, "", processing_status))

    return UploadReport(course_id=course_id, course_title=course_title, course_created=created, course_dir=course_dir, outcomes=outcomes)
