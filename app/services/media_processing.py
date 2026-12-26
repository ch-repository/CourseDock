from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from ..db import transaction
from ..timeutil import now_iso
from . import jobs

COMPATIBLE_PIX_FMTS = {"yuv420p", "yuvj420p"}


class ProcessingError(Exception):
    pass


def resolve_binary(value: str, label: str) -> str:
    if not value:
        raise ProcessingError(f"服务器未配置 {label}，请安装 FFmpeg 或设置对应环境变量")
    candidate = Path(value)
    if candidate.exists():
        return str(candidate)
    found = shutil.which(value)
    if found:
        return found
    raise ProcessingError(f"服务器未找到 {label}，请安装 FFmpeg 或在 .env 中设置对应的二进制路径变量")


def _run(cmd: list[str], timeout: int, label: str) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError:
        raise ProcessingError(f"服务器未找到 {label}")
    except subprocess.TimeoutExpired:
        raise ProcessingError(f"{label} 执行超时（超过 {timeout} 秒）")
    return result


def _tail_error(stderr: str, limit: int = 700) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    text = " / ".join(lines[-4:])
    return text[-limit:] if len(text) > limit else text


def probe_media(path: Path, config) -> dict:
    ffprobe = resolve_binary(config.FFPROBE_BIN, "ffprobe")
    result = _run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        timeout=120,
        label="ffprobe",
    )
    if result.returncode != 0:
        raise ProcessingError(f"无法读取媒体信息：{_tail_error(result.stderr) or '文件可能已损坏'}")
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        raise ProcessingError("ffprobe 返回了无法解析的结果")

    streams = data.get("streams") or []
    video = None
    audio = None
    for stream in streams:
        codec_type = stream.get("codec_type")
        if codec_type == "video" and video is None:
            if (stream.get("disposition") or {}).get("attached_pic") == 1:
                continue
            video = stream
        elif codec_type == "audio" and audio is None:
            audio = stream
    if video is None:
        raise ProcessingError("文件中没有可用的视频流")

    fmt = data.get("format") or {}
    duration = 0.0
    for raw in (fmt.get("duration"), video.get("duration"), audio.get("duration") if audio else None):
        try:
            value = float(raw)
            if value > 0:
                duration = value
                break
        except (TypeError, ValueError):
            continue
    if duration <= 0:
        raise ProcessingError("无法获取视频时长")

    try:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0
    if width <= 0 or height <= 0:
        raise ProcessingError("无法获取视频分辨率")

    rotation = 0.0
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            try:
                rotation = float(side["rotation"])
            except (TypeError, ValueError):
                rotation = 0.0
    if not rotation:
        try:
            rotation = float((video.get("tags") or {}).get("rotate") or 0)
        except (TypeError, ValueError):
            rotation = 0.0
    if int(abs(rotation)) % 180 == 90:
        width, height = height, width

    return {
        "duration": duration,
        "width": width,
        "height": height,
        "video_codec": (video.get("codec_name") or "").lower(),
        "pix_fmt": (video.get("pix_fmt") or "").lower(),
        "audio_codec": ((audio.get("codec_name") or "").lower() if audio else None),
        "format_name": (fmt.get("format_name") or "").lower(),
        "size": int(fmt.get("size") or 0),
    }


def is_browser_compatible(info: dict) -> bool:
    if info.get("video_codec") != "h264":
        return False
    if info.get("pix_fmt") not in COMPATIBLE_PIX_FMTS:
        return False
    audio = info.get("audio_codec")
    return audio in (None, "", "aac")


def _transcode_filter(config) -> str:
    max_w = int(config.TRANSCODE_MAX_WIDTH)
    max_h = int(config.TRANSCODE_MAX_HEIGHT)
    return (
        f"scale='min({max_w},iw)':'min({max_h},ih)'"
        ":force_original_aspect_ratio=decrease:force_divisible_by=2"
    )


def build_ffmpeg_command(config, source: Path, target: Path, info: dict) -> list[str]:
    ffmpeg = resolve_binary(config.FFMPEG_BIN, "ffmpeg")
    base = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(source)]
    maps = ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    if is_browser_compatible(info):
        return base + maps + [
            "-c", "copy",
            "-movflags", "+faststart",
            "-map_metadata", "-1",
            "-f", "mp4",
            str(target),
        ]
    return base + maps + [
        "-vf", _transcode_filter(config),
        "-c:v", "libx264",
        "-preset", str(config.TRANSCODE_PRESET),
        "-crf", str(int(config.TRANSCODE_CRF)),
        "-pix_fmt", "yuv420p",
        "-profile:v", "high",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ac", "2",
        "-movflags", "+faststart",
        "-max_muxing_queue_size", "2048",
        "-map_metadata", "-1",
        "-f", "mp4",
        str(target),
    ]


def generate_poster(config, video: Path, target: Path, duration: float) -> bool:
    ffmpeg = resolve_binary(config.FFMPEG_BIN, "ffmpeg")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.stem + ".tmp" + target.suffix)
    positions = [min(3.0, max(duration * 0.1, 0.0)), 0.0]
    for position in positions:
        result = _run(
            [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-ss",
                f"{position:.3f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-vf",
                "scale=1280:-2",
                "-q:v",
                "4",
                str(temp),
            ],
            timeout=120,
            label="ffmpeg",
        )
        if result.returncode == 0 and temp.exists() and temp.stat().st_size > 0:
            os.replace(temp, target)
            return True
        temp.unlink(missing_ok=True)
    return False


def _mark_processing(conn, episode_id: int) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE episodes SET status = 'processing', status_message = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), episode_id),
        )


def _clean_error(exc: BaseException, config) -> str:
    if isinstance(exc, ProcessingError):
        message = str(exc)
    else:
        message = f"处理失败：{exc}"
    for base in (str(config.MEDIA_DIR), str(config.UPLOADS_DIR), str(config.BASE_DIR)):
        message = message.replace(base, "")
    message = " ".join(message.split())
    return message[:1000] or "处理失败"


def process_episode_job(conn, config, job: dict) -> bool:
    job_id = int(job["id"])
    episode_id = job["episode_id"]
    media_dir = Path(config.MEDIA_DIR)
    uploads_dir = Path(config.UPLOADS_DIR)
    temp_video = None
    episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone() if episode_id else None
    try:
        if job.get("type") != "process_episode":
            raise ProcessingError(f"未知任务类型：{job.get('type')}")
        if episode is None:
            raise ProcessingError("剧集已被删除")
        if episode["status"] == "ready":
            jobs.finish_job(conn, job_id)
            return True

        _mark_processing(conn, episode_id)
        payload = json.loads(job.get("payload") or "{}")
        source_rel = payload.get("source") or ""
        session_id = payload.get("session_id") or ""
        uploads_root = uploads_dir.resolve()
        source = (uploads_root / source_rel).resolve()
        if not source_rel or not source.is_relative_to(uploads_root) or not source.is_file():
            raise ProcessingError("找不到上传的源文件，可能上传尚未完成或已被清理")

        resolve_binary(config.FFMPEG_BIN, "ffmpeg")
        resolve_binary(config.FFPROBE_BIN, "ffprobe")
        source_info = probe_media(source, config)

        course_id = int(episode["course_id"])
        target_dir = media_dir / "ready" / str(course_id) / str(episode_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        final_video = target_dir / "video.mp4"
        temp_video = target_dir / "video.tmp.mp4"
        temp_video.unlink(missing_ok=True)

        result = _run(
            build_ffmpeg_command(config, source, temp_video, source_info),
            timeout=int(config.FFMPEG_TIMEOUT_SECONDS),
            label="ffmpeg",
        )
        if result.returncode != 0 or not temp_video.exists() or temp_video.stat().st_size == 0:
            detail = _tail_error(result.stderr) or f"退出码 {result.returncode}"
            raise ProcessingError(f"FFmpeg 处理失败：{detail}")

        output_info = probe_media(temp_video, config)
        if is_browser_compatible(source_info):
            tolerance = max(2.0, source_info["duration"] * 0.02)
            if abs(output_info["duration"] - source_info["duration"]) > tolerance:
                raise ProcessingError("转封装后的视频时长与源文件不一致")

        os.replace(temp_video, final_video)
        temp_video = None

        poster_rel = None
        poster_target = media_dir / "posters" / f"{episode_id}.jpg"
        if generate_poster(config, final_video, poster_target, output_info["duration"]):
            poster_rel = f"posters/{episode_id}.jpg"

        final_info = output_info
        media_rel = f"ready/{course_id}/{episode_id}/video.mp4"
        size = final_video.stat().st_size
        now = now_iso()
        with transaction(conn):
            conn.execute(
                """
                UPDATE episodes
                SET status = 'ready', status_message = NULL, duration_seconds = ?, width = ?, height = ?,
                    media_path = ?, poster_path = ?, file_size = ?, ready_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    final_info["duration"],
                    final_info["width"],
                    final_info["height"],
                    media_rel,
                    poster_rel,
                    size,
                    now,
                    now,
                    episode_id,
                ),
            )
            conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (now, course_id))
            conn.execute(
                "UPDATE jobs SET status = 'done', last_error = NULL, locked_at = NULL, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
        if session_id:
            shutil.rmtree(uploads_dir / session_id, ignore_errors=True)
        return True
    except Exception as exc:
        if temp_video is not None:
            temp_video.unlink(missing_ok=True)
        message = _clean_error(exc, config)
        now = now_iso()
        with transaction(conn):
            if episode is not None:
                conn.execute(
                    "UPDATE episodes SET status = 'failed', status_message = ?, updated_at = ? WHERE id = ?",
                    (message, now, episode_id),
                )
            conn.execute(
                "UPDATE jobs SET status = 'failed', last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
                (message, now, job_id),
            )
        return False
