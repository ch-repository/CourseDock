from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError, DomainError, DownloadError, QualityError


@dataclass
class FormatSelection:
    selector: str
    height: int
    width: int
    fps: float
    vcodec: str
    acodec: str
    label: str


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def format_quality_height(fmt: dict) -> int:
    """Quality ceiling is based on the short side so portrait 1080p videos also count as 1080p."""
    h = _int(fmt.get("height"))
    w = _int(fmt.get("width"))
    if h <= 0:
        return 0
    if w > 0:
        return min(w, h)
    return h


def _is_video(fmt: dict) -> bool:
    vcodec = str(fmt.get("vcodec") or "").lower()
    return vcodec != "none" and format_quality_height(fmt) > 0


def _has_audio(fmt: dict) -> bool:
    acodec = str(fmt.get("acodec") or "").lower()
    return acodec not in ("", "none")


def _is_audio_only(fmt: dict) -> bool:
    vcodec = str(fmt.get("vcodec") or "").lower()
    return vcodec in ("none", "") and _has_audio(fmt) and _int(fmt.get("height")) <= 0


def _codec_short(name: str) -> str:
    return (name or "").split(".")[0] or "未知"


def _rank(candidate: dict) -> tuple:
    return (
        _float(candidate.get("fps")),
        _float(candidate.get("tbr")),
        _int(candidate.get("filesize") or candidate.get("filesize_approx")),
        -_int(candidate.get("format_id")) if str(candidate.get("format_id") or "").isdigit() else 0,
    )


def _audio_rank(candidate: dict) -> tuple:
    acodec = str(candidate.get("acodec") or "").lower()
    good = 1 if (acodec.startswith("mp4a") or acodec.startswith("aac")) else 0
    return (good, _float(candidate.get("abr") or candidate.get("tbr")), _int(candidate.get("filesize") or candidate.get("filesize_approx")))


def select_formats(info: dict, max_height: int = 1080, min_height: int = 720) -> FormatSelection:
    formats = info.get("formats") or []
    if not isinstance(formats, list) or not formats:
        raise QualityError("没有读取到可用清晰度列表（formats 为空），无法确认清晰度，已中止。请更新 yt-dlp 后重试。")
    max_height = int(max_height)
    min_height = int(min_height)

    videos = [fmt for fmt in formats if isinstance(fmt, dict) and _is_video(fmt)]
    if not videos:
        raise QualityError("这个视频没有可用的视频流（可能未登录、需要权限或视频已失效）。")

    all_heights = sorted({format_quality_height(fmt) for fmt in videos})
    within_cap = [fmt for fmt in videos if format_quality_height(fmt) <= max_height]
    if not within_cap:
        raise QualityError(
            f"没有找到不超过 {max_height}p 的视频流（可用清晰度：{', '.join(f'{h}p' for h in all_heights)}）。"
        )
    heights = sorted({format_quality_height(fmt) for fmt in within_cap})
    best_height = heights[-1]
    if best_height < min_height:
        hint = ""
        if best_height < max_height:
            hint = (
                "B 站未登录时通常只能获取 480p/720p：请使用 --cookies-from-browser edge（或 chrome）"
                "或 --cookies cookies.txt 提供登录后的 Cookie 再试；"
            )
        raise QualityError(
            f"当前可获取的最高清晰度为 {best_height}p，低于最低要求 {min_height}p，已中止以避免静默降级。"
            f"{hint}如果这个视频本身只有 {best_height}p，请显式加 --min-height {best_height}"
            f"（或 --allow-low-quality）确认接受。"
        )

    audio_only = [fmt for fmt in formats if isinstance(fmt, dict) and _is_audio_only(fmt)]
    mp4_audio = [fmt for fmt in audio_only if str(fmt.get("acodec") or "").lower().startswith(("mp4a", "aac"))]
    best_mp4_audio = max(mp4_audio, key=_audio_rank) if mp4_audio else None
    best_audio = max(audio_only, key=_audio_rank) if audio_only else None

    at_height = [fmt for fmt in within_cap if format_quality_height(fmt) == best_height]
    avc = [fmt for fmt in at_height if str(fmt.get("vcodec") or "").lower().startswith("avc1")]
    avc_video = [fmt for fmt in avc if not _has_audio(fmt)]
    avc_muxed = [fmt for fmt in avc if _has_audio(fmt)]
    any_video = [fmt for fmt in at_height if not _has_audio(fmt)]
    any_muxed = [fmt for fmt in at_height if _has_audio(fmt)]
    preferred_audio = best_mp4_audio or best_audio

    video = None
    audio = None
    if avc_video and preferred_audio:
        video, audio = max(avc_video, key=_rank), preferred_audio
    elif avc_video and not any_muxed and not audio_only:
        video = max(avc_video, key=_rank)
    elif avc_muxed:
        video = max(avc_muxed, key=_rank)
    elif any_video and preferred_audio:
        video, audio = max(any_video, key=_rank), preferred_audio
    elif any_muxed:
        video = max(any_muxed, key=_rank)
    elif any_video:
        video = max(any_video, key=_rank)
    else:
        raise QualityError(f"在 {best_height}p 清晰度下没有可用的视频格式。")

    selector = str(video["format_id"]) + (f"+{audio['format_id']}" if audio is not None else "")
    fps = _float(video.get("fps"))
    vcodec = _codec_short(str(video.get("vcodec") or ""))
    if audio is not None:
        acodec = _codec_short(str(audio.get("acodec") or ""))
    elif _has_audio(video):
        acodec = _codec_short(str(video.get("acodec") or ""))
    else:
        acodec = ""
    width = _int(video.get("width"))
    height_raw = _int(video.get("height"))
    parts = [f"{best_height}p"]
    if fps >= 48:
        parts.append(f"{fps:.0f}fps")
    parts.append(vcodec)
    if acodec:
        parts.append(f"+ {acodec}")
    else:
        parts.append("（无音频）")
    label = " ".join(parts) + (f"  [{width}x{height_raw}]" if width and height_raw else "")
    return FormatSelection(
        selector=selector,
        height=best_height,
        width=width,
        fps=fps,
        vcodec=vcodec,
        acodec=acodec,
        label=label,
    )


_ERROR_LINE_RE = re.compile(r"ERROR:\s*(.+)$")


def extract_error_line(text: str, limit: int = 320) -> str:
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line).strip() for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    chosen = ""
    for line in lines:
        match = _ERROR_LINE_RE.search(line)
        if match:
            chosen = match.group(1).strip()
    if not chosen and lines:
        chosen = lines[-1]
    if len(chosen) > limit:
        chosen = chosen[: limit - 1] + "…"
    return chosen or "未知错误"


def classify_ytdlp_error(text: str) -> DownloadError:
    lower = (text or "").lower()
    tail = extract_error_line(text)
    if "requested format is not available" in lower or "format is not available" in lower:
        return DownloadError(f"指定的清晰度格式不可用：{tail}", retryable=False)
    if "unsupported url" in lower:
        return DownloadError(f"yt-dlp 不支持该地址：{tail}", retryable=False)
    if any(
        token in lower
        for token in ("http error 404", "video unavailable", "稿件不可见", "video has been deleted", "no video formats found", "not found")
    ):
        return DownloadError(f"视频不存在、已删除或当前不可见：{tail}", retryable=False)
    if any(token in lower for token in ("sign in", "login", "logged in", "premium", "vip", "大会员", "need to login")):
        return DownloadError(
            f"该视频需要登录或大会员权限：{tail}。请使用 --cookies-from-browser 或 --cookies 提供已登录账号的 Cookie。",
            retryable=False,
            permission=True,
        )
    if any(token in lower for token in ("http error 403", "http error 412", "forbidden", "risk control", "风控", "access denied")):
        return DownloadError(
            f"B 站拒绝了请求（{tail}）。可能是未登录、链接过期或触发风控；会自动重试，仍失败请提供 Cookie 或稍后再试。",
            retryable=True,
            permission=True,
        )
    if any(token in lower for token in ("http error 429", "too many requests")):
        return DownloadError(f"B 站限流（429）：{tail}", retryable=True)
    if any(
        token in lower
        for token in (
            "timed out",
            "timeout",
            "connection",
            "temporary failure",
            "network",
            "remote end closed",
            "unable to download",
            "http error 5",
            "fragment",
            "eof occurred",
            "reset by peer",
            "ssl",
        )
    ):
        return DownloadError(f"下载遇到网络或临时错误：{tail}", retryable=True)
    return DownloadError(f"yt-dlp 下载失败：{tail}", retryable=False)


def command_prefix(config) -> list[str]:
    configured = getattr(config, "yt_dlp_path", "")
    if configured:
        path = Path(configured).expanduser()
        if not path.exists():
            raise ConfigError(f"advanced.yt_dlp_path 指定的路径不存在：{path}")
        if path.suffix.lower() == ".py":
            return [sys.executable, str(path)]
        return [str(path)]
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    raise ConfigError("未找到 yt-dlp。请在运行脚本的 Python 环境中执行：pip install -r requirements.txt")


def cookie_args(config) -> list[str]:
    browser = getattr(config, "cookies_from_browser", "")
    cookie_file = getattr(config, "cookies_file", "")
    if browser and cookie_file:
        raise ConfigError("cookies_from_browser 与 cookies_file 只能设置一个")
    if browser:
        return ["--cookies-from-browser", browser]
    if cookie_file:
        path = Path(cookie_file).expanduser()
        if not path.is_file():
            raise ConfigError(f"找不到 Cookie 文件：{path}")
        return ["--cookies", str(path)]
    return []


def _env() -> dict:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("NO_COLOR", "1")
    return env


def _run_json(cmd: list[str], timeout: int, label: str) -> tuple[int, str, str]:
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
            env=_env(),
        )
    except FileNotFoundError:
        raise ConfigError(f"无法启动 {label}（未找到可执行文件）")
    except subprocess.TimeoutExpired:
        raise DomainError(f"{label} 执行超时（超过 {timeout} 秒）")
    return result.returncode, result.stdout or "", result.stderr or ""


def flat_playlist(config, url: str, timeout: int = 240) -> dict:
    cmd = command_prefix(config) + ["--ignore-config", "--no-warnings", "--no-progress", "--flat-playlist", "-J"]
    cmd += cookie_args(config) + [url]
    code, stdout, stderr = _run_json(cmd, timeout, "yt-dlp")
    if code != 0:
        raise DomainError(f"读取合集/系列/收藏夹列表失败：{extract_error_line(stderr)}")
    try:
        data = json.loads(stdout or "{}")
    except ValueError:
        raise DomainError("yt-dlp 返回了无法解析的列表数据")
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise DomainError("yt-dlp 没有返回可用的列表条目")
    return data


def inspect_video(config, url: str, timeout: int = 180) -> dict:
    cmd = command_prefix(config) + ["--ignore-config", "--no-warnings", "--no-progress", "--no-playlist", "-J"]
    cmd += cookie_args(config) + [url]
    code, stdout, stderr = _run_json(cmd, timeout, "yt-dlp")
    if code != 0:
        raise classify_ytdlp_error(stderr)
    if not stdout.strip():
        if stderr.strip():
            raise classify_ytdlp_error(stderr)
        raise DownloadError("yt-dlp 没有返回视频信息", retryable=True)
    try:
        data = json.loads(stdout)
    except ValueError:
        raise DownloadError("yt-dlp 返回了无法解析的视频信息", retryable=True)
    if not isinstance(data, dict):
        raise DownloadError("yt-dlp 返回了异常的视频信息", retryable=True)
    if not data.get("formats"):
        format_list = data.get("requested_formats") or []
        if not format_list:
            raise DownloadError("yt-dlp 没有返回可用清晰度列表", retryable=False)
    return data


_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


def download_video(
    config,
    url: str,
    selector: str,
    tmp_dir: Path,
    ffmpeg_dir: Path,
    progress=None,
) -> Path:
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    cmd = command_prefix(config) + [
        "--ignore-config",
        "--no-warnings",
        "--newline",
        "--progress",
        "--no-playlist",
        "--continue",
        "--no-mtime",
        "--format",
        selector,
        "--merge-output-format",
        "mp4",
        "--remux-video",
        "mp4",
        "--retries",
        "5",
        "--fragment-retries",
        "10",
        "--concurrent-fragments",
        str(int(config.concurrent_fragments)),
        "-P",
        str(tmp_dir),
        "-o",
        "media.%(ext)s",
        "--ffmpeg-location",
        str(ffmpeg_dir),
    ]
    cmd += cookie_args(config) + [url]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=_env(),
        )
    except FileNotFoundError:
        raise ConfigError("无法启动 yt-dlp（未找到可执行文件）")

    tail: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
            if not clean:
                continue
            tail.append(clean)
            if len(tail) > 40:
                tail.pop(0)
            if progress and "[download]" in clean:
                match = _PERCENT_RE.search(clean)
                if match:
                    try:
                        progress(min(100.0, float(match.group(1))))
                    except Exception:
                        pass
        code = proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise
    if code != 0:
        raise classify_ytdlp_error("\n".join(tail))

    candidates = []
    for entry in tmp_dir.iterdir():
        if not entry.is_file() or not entry.name.startswith("media."):
            continue
        if entry.name.endswith((".part", ".ytdl", ".temp")):
            continue
        if entry.suffix.lower() not in (".mp4", ".mkv", ".webm", ".flv", ".mov"):
            continue
        candidates.append(entry)
    if not candidates:
        raise DownloadError("yt-dlp 已结束，但没有找到下载完成的视频文件", retryable=True)
    candidates.sort(key=lambda p: (p.suffix.lower() == ".mp4", p.stat().st_mtime), reverse=True)
    return candidates[0]
