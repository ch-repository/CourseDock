from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import media, ytdlp
from .bilibili import (
    BilibiliApi,
    EpisodeMeta,
    ParsedUrl,
    SeriesMeta,
    build_collection_series,
    build_video_series,
    episode_key,
    parse_bilibili_url,
)
from .config import DownloaderConfig
from .errors import ConfigError, DomainError, DownloadError, QualityError, VerifyError
from .manifest import (
    ensure_manifest,
    find_course_directory,
    iso_now,
    load_manifest,
    manifest_path,
    quarantine_file,
    save_manifest,
    tmp_root,
)
from .naming import episode_filename
from .timefmt import format_duration


@dataclass
class EpisodeOutcome:
    order: int
    key: str
    title: str
    status: str  # downloaded | skipped | failed | planned_download | planned_skip | planned_redownload
    filename: str = ""
    reason: str = ""
    quality: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("downloaded", "skipped", "planned_download", "planned_skip", "planned_redownload")


@dataclass
class DownloadReport:
    series: SeriesMeta
    course_dir: Path
    dry_run: bool = False
    outcomes: list[EpisodeOutcome] = field(default_factory=list)

    @property
    def failures(self) -> list[EpisodeOutcome]:
        return [o for o in self.outcomes if not o.ok]

    @property
    def ok(self) -> bool:
        return not self.failures

    def count(self, status: str) -> int:
        return sum(1 for o in self.outcomes if o.status == status)


def prepare_series(config: DownloaderConfig, url: str, *, part: int | None = None, api: BilibiliApi | None = None) -> tuple[ParsedUrl, SeriesMeta]:
    parsed = parse_bilibili_url(url)
    if part is not None:
        if parsed.kind != "video":
            raise DomainError("--part 只能用于单个视频（多 P）链接；合集/系列/收藏夹链接不支持指定 --part。")
        if int(part) < 1:
            raise DomainError("--part 必须大于等于 1。")
        if parsed.page is not None and parsed.page != int(part):
            raise DomainError(f"链接中的 ?p={parsed.page} 与 --part {part} 不一致，请只保留一个分 P 指定。")
    only_page = int(part) if part is not None else parsed.page
    client = api or BilibiliApi(timeout=getattr(config, "request_timeout", 20))
    if parsed.kind == "video":
        view = client.get_view(parsed.bvid)
        series = build_video_series(parsed, view, only_page=only_page)
    else:
        flat = ytdlp.flat_playlist(config, parsed.canonical_url)
        series = build_collection_series(parsed, flat, client)
    if not series.episodes:
        raise DomainError("没有解析到任何可下载的视频。")
    return parsed, series


def _desired_name(ep: EpisodeMeta, total: int, ext: str = ".mp4") -> str:
    return episode_filename(ep.order, ep.title, total=total, ext=ext or ".mp4")


class Downloader:
    def __init__(self, config: DownloaderConfig, *, api: BilibiliApi | None = None, log=print, sleep=time.sleep):
        self.config = config
        self.api = api
        self.log = log
        self.sleep = sleep

    # ------------------------------------------------------------ helpers
    def _base_record(self, ep: EpisodeMeta, old: dict | None) -> dict:
        record = {
            "order": ep.order,
            "bvid": ep.bvid,
            "cid": ep.cid,
            "part": ep.part,
            "title": ep.title,
            "source_url": ep.url,
        }
        if old:
            for key in ("uploaded_at", "uploaded_episode_id", "uploaded_session_id", "uploaded_sha256"):
                if old.get(key) is not None:
                    record[key] = old[key]
        return record

    def _log_progress(self, ep: EpisodeMeta):
        state = {"step": -1}

        def callback(pct: float) -> None:
            value = min(100.0, max(0.0, float(pct)))
            step = 100 if value >= 100 else int(value // 10) * 10
            if step > state["step"]:
                state["step"] = step
                self.log(f"    第 {ep.order} 集下载进度：{int(round(value))}%")

        return callback

    # ------------------------------------------------------------ precheck (real run)
    def _precheck_real(self, course_dir: Path, manifest: dict, ep: EpisodeMeta, total: int, force: bool, get_ffmpeg_dir):
        records = manifest["episodes"]
        key = ep.key
        record = records.get(key)
        desired_ext = ".mp4"
        if record and record.get("status") == "downloaded":
            old_name = record.get("filename") or ""
            old_path = course_dir / old_name if old_name else None
            ext = Path(old_name).suffix.lower() or ".mp4"
            desired_ext = ext
            desired = _desired_name(ep, total, ext)
            desired_path = course_dir / desired
            valid = old_path is not None and old_path.is_file()
            if valid and old_path.stat().st_size != int(record.get("size") or 0):
                moved = quarantine_file(course_dir, old_path, f"{ep.order:03d}-size-mismatch")
                self.log(f"    本地文件大小与清单不一致，已隔离到 {moved.relative_to(course_dir)}，将重新下载")
                record = self._base_record(ep, record)
                record.update(status="quarantined", filename="", quarantine_reason="本地文件大小与清单不一致", quarantined_at=iso_now())
                records[key] = record
                save_manifest(course_dir, manifest)
                valid = False
                old_path = None
            elif valid and old_name != desired:
                if desired_path.exists():
                    moved = quarantine_file(course_dir, old_path, f"{ep.order:03d}-old-name")
                    self.log(f"    发现旧文件名的重复副本，已隔离到 {moved.relative_to(course_dir)}")
                    old_path = None
                else:
                    os.replace(old_path, desired_path)
                    record["filename"] = desired
                    record["ext"] = ext
                    record["order"] = ep.order
                    record["title"] = ep.title
                    save_manifest(course_dir, manifest)
                    old_path = desired_path
            if valid and old_path is not None and old_path.is_file():
                if force:
                    return "download", old_path, record
                return "skip", old_path, record
            if record.get("status") == "downloaded":
                record = self._base_record(ep, record)
                record.update(status="missing", filename=record.get("filename") or "", last_error="本地文件不存在，将重新下载", last_attempt_at=iso_now())
                records[key] = record
                save_manifest(course_dir, manifest)

        desired = _desired_name(ep, total, desired_ext)
        untracked = course_dir / desired
        if untracked.is_file() and not force:
            try:
                ffmpeg_dir = get_ffmpeg_dir()
                info = media.verify_media_file(
                    untracked,
                    ffmpeg_dir,
                    expected_duration=ep.duration or None,
                    min_height=int(self.config.min_height),
                )
            except VerifyError as exc:
                moved = quarantine_file(course_dir, untracked, f"{ep.order:03d}-invalid")
                self.log(f"    同名文件未登记且校验失败，已隔离到 {moved.relative_to(course_dir)}，将重新下载")
                rec = self._base_record(ep, records.get(key))
                rec.update(status="quarantined", filename="", quarantine_reason=str(exc), quarantined_at=iso_now(), last_error=str(exc))
                records[key] = rec
                save_manifest(course_dir, manifest)
            else:
                rec = self._base_record(ep, records.get(key))
                rec.update(
                    status="downloaded",
                    filename=desired,
                    ext=untracked.suffix.lower() or ".mp4",
                    size=info.size,
                    duration=info.duration,
                    width=info.width,
                    height=info.height,
                    vcodec=info.vcodec,
                    acodec=info.acodec,
                    sha256=info.sha256,
                    verified_at=iso_now(),
                    downloaded_at=rec.get("downloaded_at") or iso_now(),
                    last_error=None,
                    quarantine_reason=None,
                )
                records[key] = rec
                save_manifest(course_dir, manifest)
                self.log(f"    发现已下载但未登记的视频，校验通过后已补登记：{desired}")
                return "skip", untracked, rec
        return "download", course_dir / desired, None

    # ------------------------------------------------------------ single episode download
    def _download_episode(self, course_dir: Path, manifest: dict, ep: EpisodeMeta, total: int, get_ffmpeg_dir) -> EpisodeOutcome:
        key = ep.key
        attempts = max(1, int(self.config.retries))
        last_reason = ""
        for attempt in range(1, attempts + 1):
            try:
                ffmpeg_dir = get_ffmpeg_dir()
                info = ytdlp.inspect_video(self.config, ep.url)
                selection = ytdlp.select_formats(info, self.config.max_height, self.config.min_height)
                expected_duration = ep.duration or (float(info.get("duration") or 0) or None)
                self.log(f"    选择清晰度：{selection.label}（格式 {selection.selector}）")
                if attempt > 1:
                    self.log(f"    第 {attempt}/{attempts} 次尝试下载：{ep.title}")
                tmp_ep_dir = tmp_root(course_dir) / f"{ep.order:03d}-{ep.bvid}-{ep.cid}"
                out_file = ytdlp.download_video(
                    self.config,
                    ep.url,
                    selection.selector,
                    tmp_ep_dir,
                    ffmpeg_dir,
                    progress=self._log_progress(ep),
                )
                try:
                    info_media = media.verify_media_file(
                        out_file,
                        ffmpeg_dir,
                        expected_duration=expected_duration,
                        min_height=int(self.config.min_height),
                    )
                except VerifyError as exc:
                    moved = quarantine_file(course_dir, out_file, f"{ep.order:03d}-verify-failed")
                    shutil.rmtree(tmp_ep_dir, ignore_errors=True)
                    rec = self._base_record(ep, manifest["episodes"].get(key))
                    rec.update(
                        status="quarantined",
                        filename="",
                        quarantine_reason=str(exc),
                        quarantined_at=iso_now(),
                        last_error=str(exc),
                        last_attempt_at=iso_now(),
                    )
                    manifest["episodes"][key] = rec
                    save_manifest(course_dir, manifest)
                    self.log(f"    下载文件校验失败，已隔离到 {moved.relative_to(course_dir)}：{exc}")
                    return EpisodeOutcome(ep.order, key, ep.title, "failed", "", f"下载文件校验失败（已隔离）：{exc}")
                ext = out_file.suffix.lower() or ".mp4"
                final_name = episode_filename(ep.order, ep.title, total=total, ext=ext)
                final_path = course_dir / final_name
                os.replace(out_file, final_path)
                shutil.rmtree(tmp_ep_dir, ignore_errors=True)
                now = iso_now()
                rec = self._base_record(ep, manifest["episodes"].get(key))
                rec.update(
                    status="downloaded",
                    filename=final_name,
                    ext=ext,
                    size=info_media.size,
                    duration=info_media.duration,
                    width=info_media.width,
                    height=info_media.height,
                    vcodec=info_media.vcodec,
                    acodec=info_media.acodec,
                    sha256=info_media.sha256,
                    quality=selection.label,
                    format_selector=selection.selector,
                    requested_height=selection.height,
                    verified_at=now,
                    downloaded_at=now,
                    last_error=None,
                    quarantine_reason=None,
                )
                manifest["episodes"][key] = rec
                save_manifest(course_dir, manifest)
                self.log(
                    f"    已保存并校验通过：{final_name}"
                    f"（{info_media.width}x{info_media.height}，{format_duration(info_media.duration)}，SHA-256 {info_media.sha256[:12]}…）"
                )
                return EpisodeOutcome(ep.order, key, ep.title, "downloaded", final_name, "", selection.label)
            except QualityError as exc:
                last_reason = str(exc)
                break
            except ConfigError:
                raise
            except DownloadError as exc:
                last_reason = exc.message
                if not exc.retryable:
                    break
                if attempt < attempts:
                    delay = min(30, 2 ** attempt)
                    self.log(f"    下载失败：{last_reason}；{delay} 秒后重试（已尝试 {attempt}/{attempts} 次）")
                    self.sleep(delay)
                    continue
                break
            except VerifyError as exc:
                last_reason = f"校验失败：{exc}"
                break
            except OSError as exc:
                last_reason = f"本地文件写入失败：{exc}"
                break

        latest = manifest["episodes"].get(key)
        if latest and latest.get("status") == "downloaded":
            candidate = course_dir / (latest.get("filename") or "")
            if latest.get("filename") and candidate.is_file():
                save_manifest(course_dir, manifest)
                self.log(f"    保留之前已校验通过的文件：{latest['filename']}")
                return EpisodeOutcome(ep.order, key, ep.title, "failed", latest["filename"], f"重新下载失败（保留旧文件）：{last_reason}")
        rec = self._base_record(ep, latest)
        previous_quarantine = (latest or {}).get("quarantine_reason")
        rec.update(status="failed", last_error=last_reason, last_attempt_at=iso_now())
        if previous_quarantine:
            rec["quarantine_reason"] = previous_quarantine
        manifest["episodes"][key] = rec
        save_manifest(course_dir, manifest)
        self.log(f"    下载失败：{last_reason}")
        return EpisodeOutcome(ep.order, key, ep.title, "failed", "", last_reason)

    # ------------------------------------------------------------ commands
    def download(self, url: str, *, part: int | None = None, dry_run: bool = False, force: bool = False) -> DownloadReport:
        parsed, series = prepare_series(self.config, url, part=part, api=self.api)
        total = max(ep.order for ep in series.episodes)
        output_root = Path(self.config.output_dir).expanduser()
        course_dir = find_course_directory(output_root, series)

        if dry_run:
            manifest = load_manifest(course_dir) if manifest_path(course_dir).is_file() else None
            records = manifest["episodes"] if manifest else {}
            outcomes: list[EpisodeOutcome] = []
            for ep in series.episodes:
                rec = records.get(ep.key)
                desired = _desired_name(ep, total)
                if rec and rec.get("status") == "downloaded" and rec.get("filename"):
                    existing = course_dir / rec["filename"]
                    valid = existing.is_file() and existing.stat().st_size == int(rec.get("size") or 0)
                    if valid:
                        status = "planned_redownload" if force else "planned_skip"
                        reason = "已下载且校验通过，将强制重新下载" if force else "已下载且校验通过，将跳过"
                        outcomes.append(EpisodeOutcome(ep.order, ep.key, ep.title, status, rec["filename"], reason, rec.get("quality") or ""))
                        continue
                    outcomes.append(EpisodeOutcome(ep.order, ep.key, ep.title, "planned_download", desired, "清单已登记但本地文件缺失或大小不符，将重新下载"))
                else:
                    outcomes.append(EpisodeOutcome(ep.order, ep.key, ep.title, "planned_download", desired, "待下载"))
            return DownloadReport(series=series, course_dir=course_dir, dry_run=True, outcomes=outcomes)

        manifest = ensure_manifest(course_dir, series)
        ffmpeg_dir_holder: dict[str, Path] = {}

        def get_ffmpeg_dir() -> Path:
            if "dir" not in ffmpeg_dir_holder:
                ffmpeg_dir_holder["dir"] = media.resolve_ffmpeg_dir(self.config)
            return ffmpeg_dir_holder["dir"]

        total_count = len(series.episodes)
        self.log(f"课程：{series.title}")
        self.log(f"上游标识：{series.series_key} · 共 {total_count} 集 · 输出目录：{course_dir}")
        for warning in series.warnings:
            self.log(f"提示：{warning}")
        outcomes = []
        for index, ep in enumerate(series.episodes, start=1):
            prefix = f"[{index}/{total_count}] 第 {ep.order} 集 {ep.title}"
            self.log(prefix)
            action, path, record = self._precheck_real(course_dir, manifest, ep, total, force, get_ffmpeg_dir)
            if action == "skip":
                self.log(f"    已存在且校验通过，跳过：{path.name}")
                outcomes.append(EpisodeOutcome(ep.order, ep.key, ep.title, "skipped", path.name, "已存在", (record or {}).get("quality") or ""))
                continue
            outcome = self._download_episode(course_dir, manifest, ep, total, get_ffmpeg_dir)
            outcomes.append(outcome)
        return DownloadReport(series=series, course_dir=course_dir, dry_run=False, outcomes=outcomes)


def download_series(
    config: DownloaderConfig,
    url: str,
    *,
    part: int | None = None,
    dry_run: bool = False,
    force: bool = False,
    api: BilibiliApi | None = None,
    log=print,
    sleep=time.sleep,
) -> DownloadReport:
    return Downloader(config, api=api, log=log, sleep=sleep).download(url, part=part, dry_run=dry_run, force=force)


def episode_identity(ep: EpisodeMeta) -> dict:
    return {"order": ep.order, "bvid": ep.bvid, "cid": ep.cid, "part": ep.part, "title": ep.title, "key": episode_key(ep.bvid, ep.cid)}
