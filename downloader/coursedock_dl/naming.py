from __future__ import annotations

import re
from pathlib import Path

_ILLEGAL_MAP = str.maketrans(
    {
        "<": "＜",
        ">": "＞",
        ":": "：",
        '"': "＂",
        "/": "／",
        "\\": "＼",
        "|": "｜",
        "?": "？",
        "*": "＊",
    }
)
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_WS_RE = re.compile(r"\s+")


def sanitize_title(text: str | None, max_len: int = 80, fallback: str = "未命名") -> str:
    """Make a single path component safe on Windows, macOS and Linux."""
    value = str(text or "")
    value = "".join(" " if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in value)
    value = value.translate(_ILLEGAL_MAP)
    value = _WS_RE.sub(" ", value).strip(" .")
    if not value:
        value = fallback
    if value.split(".")[0].upper() in _RESERVED:
        value = "_" + value
    if len(value) > max_len:
        value = value[:max_len].rstrip(" .") or fallback
    return value


def key_tag(series_key: str) -> str:
    """Short filesystem-friendly tag derived from a series key."""
    tag = re.sub(r"[^A-Za-z0-9._-]+", "_", series_key or "course").strip("_")
    if len(tag) > 48:
        import hashlib

        digest = hashlib.sha1(series_key.encode("utf-8")).hexdigest()[:8]
        tag = f"{tag[:38]}_{digest}"
    return tag or "course"


def course_folder_name(title: str, series_key: str, max_len: int = 60) -> str:
    safe = sanitize_title(title, max_len=max_len, fallback="未命名课程")
    return f"{safe} [{key_tag(series_key)}]"


def order_prefix(order: int, total: int = 0) -> str:
    width = max(3, len(str(max(int(order), int(total or 0)))))
    return f"{int(order):0{width}d}"


def episode_filename(order: int, title: str, total: int = 0, ext: str = ".mp4", max_title: int = 80) -> str:
    ext = ext if ext.startswith(".") else "." + ext
    safe = sanitize_title(title, max_len=max_title, fallback="未命名")
    return f"{order_prefix(order, total)} - {safe}{ext}"


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()
