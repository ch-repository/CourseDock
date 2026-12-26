from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError, VerifyError
from .naming import file_sha256


@dataclass
class MediaInfo:
    duration: float
    width: int
    height: int
    short_side: int
    vcodec: str
    acodec: str
    size: int
    sha256: str
    has_audio: bool


def _binary_name(name: str) -> str:
    return f"{name}.exe" if os.name == "nt" else name


def _find_in_dir(directory: Path, name: str) -> str | None:
    if directory.is_file():
        if directory.stem.lower() == name.lower():
            return str(directory)
        return None
    for candidate in (directory / _binary_name(name), directory / name):
        if candidate.is_file():
            return str(candidate)
    return None


def resolve_ffmpeg_dir(config) -> Path:
    """Return a directory containing both ffmpeg and ffprobe."""
    errors = []
    configured = getattr(config, "ffmpeg_dir", "")
    if configured:
        path = Path(configured).expanduser()
        ffmpeg = _find_in_dir(path, "ffmpeg")
        ffprobe = _find_in_dir(path, "ffprobe")
        if ffmpeg and ffprobe:
            return Path(ffmpeg).parent
        raise ConfigError(f"media.ffmpeg_dir 指向的目录里没有同时找到 ffmpeg 和 ffprobe：{path}")

    ffmpeg_which = shutil.which("ffmpeg")
    ffprobe_which = shutil.which("ffprobe")
    if ffmpeg_which and ffprobe_which:
        return Path(ffmpeg_which).parent

    try:
        import static_ffmpeg  # type: ignore

        static_ffmpeg.add_paths()
        ffmpeg_which = shutil.which("ffmpeg")
        ffprobe_which = shutil.which("ffprobe")
        if ffmpeg_which and ffprobe_which:
            return Path(ffmpeg_which).parent
    except Exception as exc:  # pragma: no cover - optional helper package
        errors.append(str(exc))

    raise ConfigError(
        "未找到 FFmpeg / ffprobe。请先安装 FFmpeg 并加入 PATH，"
        "或在 config.toml 的 [media] ffmpeg_dir 中填写包含 ffmpeg 与 ffprobe 的目录。"
    )


def binary_path(ffmpeg_dir: Path, name: str) -> str:
    found = _find_in_dir(Path(ffmpeg_dir), name)
    if not found:
        raise ConfigError(f"在 {ffmpeg_dir} 中找不到 {name}")
    return found


def probe_media_file(path: Path, ffmpeg_dir: Path, timeout: int = 120) -> dict:
    ffprobe = binary_path(ffmpeg_dir, "ffprobe")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError:
        raise VerifyError("找不到 ffprobe，无法校验下载的视频")
    except subprocess.TimeoutExpired:
        raise VerifyError("ffprobe 读取媒体信息超时")
    if result.returncode != 0:
        detail = " / ".join(line.strip() for line in (result.stderr or "").splitlines() if line.strip())[-300:]
        raise VerifyError(f"ffprobe 无法读取视频：{detail or '文件可能已损坏'}")
    try:
        return json.loads(result.stdout or "{}")
    except ValueError:
        raise VerifyError("ffprobe 返回了无法解析的结果")


def duration_tolerance(expected: float) -> float:
    return max(3.0, float(expected) * 0.03)


def verify_media_file(
    path: Path,
    ffmpeg_dir: Path,
    *,
    expected_duration: float | None = None,
    min_height: int = 0,
    compute_sha256: bool = True,
) -> MediaInfo:
    path = Path(path)
    if not path.is_file():
        raise VerifyError("下载的输出文件不存在")
    size = path.stat().st_size
    if size <= 0:
        raise VerifyError("下载的输出文件为空")
    data = probe_media_file(path, ffmpeg_dir)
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
        raise VerifyError("输出文件中没有视频流")
    try:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0
    if width <= 0 or height <= 0:
        raise VerifyError("无法读取输出视频的分辨率")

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
        raise VerifyError("无法读取输出视频的时长")
    if expected_duration and float(expected_duration) > 0:
        tolerance = duration_tolerance(float(expected_duration))
        if abs(duration - float(expected_duration)) > tolerance:
            raise VerifyError(
                f"视频时长与元数据不一致：期望约 {float(expected_duration):.0f} 秒，实际 {duration:.0f} 秒"
            )
    short_side = min(width, height)
    if min_height and short_side < int(min_height):
        raise VerifyError(f"视频实际清晰度为 {short_side}p，低于最低要求 {int(min_height)}p")
    digest = file_sha256(path) if compute_sha256 else ""
    return MediaInfo(
        duration=duration,
        width=width,
        height=height,
        short_side=short_side,
        vcodec=str(video.get("codec_name") or "").lower(),
        acodec=str((audio or {}).get("codec_name") or "").lower(),
        size=size,
        sha256=digest,
        has_audio=audio is not None,
    )
