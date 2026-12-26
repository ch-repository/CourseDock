from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from .errors import ConfigError

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


@dataclass
class DownloaderConfig:
    server_url: str = ""
    token: str = ""
    output_dir: str = "./downloads"
    max_height: int = 1080
    min_height: int = 720
    retries: int = 3
    cookies_file: str = ""
    cookies_from_browser: str = ""
    ffmpeg_dir: str = ""
    yt_dlp_path: str = ""
    concurrent_fragments: int = 4
    wait_timeout: int = 300
    config_path: str = ""


def _get(section: dict, key: str, default=""):
    value = section.get(key, default)
    return default if value is None else value


def _to_int(value, label: str, default: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ConfigError(f"配置项 {label} 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"配置项 {label} 必须是整数，当前值：{value!r}")


def load_config(path: str | os.PathLike | None = None, overrides: dict | None = None) -> DownloaderConfig:
    explicit = path is not None
    config_path = Path(path).expanduser() if explicit else DEFAULT_CONFIG_PATH
    raw: dict = {}
    if config_path.is_file():
        try:
            with open(config_path, "rb") as handle:
                raw = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"配置文件 {config_path} 不是有效的 TOML：{exc}")
        except OSError as exc:
            raise ConfigError(f"无法读取配置文件 {config_path}：{exc}")
    elif explicit:
        raise ConfigError(f"找不到配置文件：{config_path}")

    server = raw.get("server") if isinstance(raw.get("server"), dict) else {}
    download = raw.get("download") if isinstance(raw.get("download"), dict) else {}
    media = raw.get("media") if isinstance(raw.get("media"), dict) else {}
    upload = raw.get("upload") if isinstance(raw.get("upload"), dict) else {}
    advanced = raw.get("advanced") if isinstance(raw.get("advanced"), dict) else {}

    cfg = DownloaderConfig(
        server_url=str(_get(server, "url", "")).strip(),
        token=str(_get(server, "token", "")).strip(),
        output_dir=str(_get(download, "output_dir", "./downloads")).strip() or "./downloads",
        max_height=_to_int(_get(download, "max_height", 1080), "download.max_height", 1080),
        min_height=_to_int(_get(download, "min_height", 720), "download.min_height", 720),
        retries=_to_int(_get(download, "retries", 3), "download.retries", 3),
        cookies_file=str(_get(download, "cookies_file", "")).strip(),
        cookies_from_browser=str(_get(download, "cookies_from_browser", "")).strip(),
        ffmpeg_dir=str(_get(media, "ffmpeg_dir", "")).strip(),
        yt_dlp_path=str(_get(advanced, "yt_dlp_path", "")).strip(),
        concurrent_fragments=_to_int(_get(download, "concurrent_fragments", 4), "download.concurrent_fragments", 4),
        wait_timeout=_to_int(_get(upload, "wait_timeout", 300), "upload.wait_timeout", 300),
        config_path=str(config_path) if config_path.is_file() else "",
    )

    env_map = {
        "COURSEDOCK_URL": "server_url",
        "COURSEDOCK_TOKEN": "token",
        "COURSEDOCK_OUTPUT_DIR": "output_dir",
        "COURSEDOCK_COOKIES": "cookies_file",
        "COURSEDOCK_COOKIES_FROM_BROWSER": "cookies_from_browser",
        "COURSEDOCK_FFMPEG_DIR": "ffmpeg_dir",
    }
    for env_name, attr in env_map.items():
        value = os.environ.get(env_name)
        if value is not None and value.strip() != "":
            setattr(cfg, attr, value.strip())
    for env_name, attr in (("COURSEDOCK_MAX_HEIGHT", "max_height"), ("COURSEDOCK_MIN_HEIGHT", "min_height")):
        value = os.environ.get(env_name)
        if value is not None and value.strip() != "":
            setattr(cfg, attr, _to_int(value, env_name, getattr(cfg, attr)))

    valid_fields = {f.name for f in fields(DownloaderConfig)}
    for key, value in (overrides or {}).items():
        if key not in valid_fields:
            raise ConfigError(f"未知配置项：{key}")
        if value is not None:
            setattr(cfg, key, value)

    _validate(cfg)
    return cfg


def _validate(cfg: DownloaderConfig) -> None:
    if not (144 <= int(cfg.max_height) <= 4320):
        raise ConfigError("max_height 需在 144–4320 之间")
    if not (0 <= int(cfg.min_height) <= 4320):
        raise ConfigError("min_height 需在 0–4320 之间")
    if int(cfg.min_height) > int(cfg.max_height):
        raise ConfigError(
            f"min_height（{cfg.min_height}）不能大于 max_height（{cfg.max_height}）；"
            "如果确实需要更低清晰度，请同时调低 min_height，或使用 --allow-low-quality"
        )
    if not (1 <= int(cfg.retries) <= 10):
        raise ConfigError("retries 需在 1–10 之间")
    if not (1 <= int(cfg.concurrent_fragments) <= 16):
        raise ConfigError("concurrent_fragments 需在 1–16 之间")
    if int(cfg.wait_timeout) < 5:
        raise ConfigError("upload.wait_timeout 不能小于 5 秒")
    if cfg.cookies_file and cfg.cookies_from_browser:
        raise ConfigError("cookies_file 与 cookies_from_browser 只能设置一个")
    if cfg.cookies_file:
        cookie_path = Path(cfg.cookies_file).expanduser()
        if not cookie_path.is_file():
            raise ConfigError(f"找不到 Cookie 文件：{cookie_path}")
        cfg.cookies_file = str(cookie_path)
    if cfg.ffmpeg_dir:
        ff = Path(cfg.ffmpeg_dir).expanduser()
        if not ff.exists():
            raise ConfigError(f"找不到 media.ffmpeg_dir 指定的路径：{ff}")
        cfg.ffmpeg_dir = str(ff)
    if cfg.server_url:
        cfg.server_url = cfg.server_url.rstrip("/")
        if not (cfg.server_url.startswith("http://") or cfg.server_url.startswith("https://")):
            raise ConfigError("server.url 必须以 http:// 或 https:// 开头")
    cfg.output_dir = str(Path(cfg.output_dir).expanduser())
    cfg.token = (cfg.token or "").strip()
