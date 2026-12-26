from __future__ import annotations

import json
import os
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .bilibili import SeriesMeta
from .errors import DomainError
from .naming import course_folder_name, key_tag, sanitize_title

COURSEDOCK_DIR = ".coursedock"
MANIFEST_FILE = "manifest.json"
TMP_DIRNAME = "tmp"
QUARANTINE_DIRNAME = "quarantine"


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def manifest_dir(course_dir: Path) -> Path:
    return Path(course_dir) / COURSEDOCK_DIR


def manifest_path(course_dir: Path) -> Path:
    return manifest_dir(course_dir) / MANIFEST_FILE


def tmp_root(course_dir: Path) -> Path:
    return manifest_dir(course_dir) / TMP_DIRNAME


def quarantine_root(course_dir: Path) -> Path:
    return manifest_dir(course_dir) / QUARANTINE_DIRNAME


def ensure_internal_dirs(course_dir: Path) -> None:
    tmp_root(course_dir).mkdir(parents=True, exist_ok=True)
    quarantine_root(course_dir).mkdir(parents=True, exist_ok=True)


def resolve_course_dir(path: str | os.PathLike) -> Path:
    p = Path(path).expanduser()
    if not p.exists():
        raise DomainError(f"路径不存在：{p}")
    if p.is_file():
        if p.name == MANIFEST_FILE and p.parent.name == COURSEDOCK_DIR:
            return p.parent.parent
        raise DomainError("请传入下载脚本生成的课程目录（或其中的 .coursedock/manifest.json）。")
    if (p / COURSEDOCK_DIR / MANIFEST_FILE).is_file():
        return p
    if p.name == COURSEDOCK_DIR and (p / MANIFEST_FILE).is_file():
        return p.parent
    raise DomainError(
        f"在 {p} 中没有找到 CourseDock 清单（{COURSEDOCK_DIR}/{MANIFEST_FILE}）。"
        "请传入 download 命令生成的课程目录（包含 .coursedock 文件夹）。"
    )


def load_manifest(course_dir: Path) -> dict | None:
    path = manifest_path(course_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DomainError(f"清单文件无法读取或已损坏：{path}（{exc.__class__.__name__}）。请检查文件内容或重新下载。")
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("episodes"), dict):
        raise DomainError(f"清单文件格式不正确：{path}")
    return data


def save_manifest(course_dir: Path, manifest: dict) -> None:
    ensure_internal_dirs(course_dir)
    manifest["version"] = 1
    manifest["updated_at"] = iso_now()
    target = manifest_path(course_dir)
    temp = target.with_name(f".{MANIFEST_FILE}.{secrets.token_hex(4)}.tmp")
    payload = json.dumps(manifest, ensure_ascii=False, indent=2)
    try:
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def find_course_directory(output_root: Path, series: SeriesMeta) -> Path:
    output_root = Path(output_root).expanduser()
    tag = key_tag(series.series_key)
    if output_root.is_dir():
        for child in sorted(output_root.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or not child.name.endswith(f"[{tag}]"):
                continue
            existing = load_manifest(child)
            if existing is not None and existing.get("series_key") == series.series_key:
                return child
    return output_root / course_folder_name(series.title, series.series_key)


def ensure_manifest(course_dir: Path, series: SeriesMeta) -> dict:
    course_dir = Path(course_dir)
    manifest = load_manifest(course_dir)
    if manifest is None:
        if course_dir.exists() and any(course_dir.iterdir()):
            raise DomainError(
                f"输出目录已存在且不是 CourseDock 课程目录（缺少 {COURSEDOCK_DIR}/{MANIFEST_FILE}）：{course_dir}。"
                "为避免覆盖已有文件已停止，请更换输出目录或手动移走该目录。"
            )
        manifest = {
            "version": 1,
            "platform": "bilibili",
            "series_key": series.series_key,
            "title": series.title,
            "description": series.description,
            "kind": series.kind,
            "source_url": series.source_url,
            "created_at": iso_now(),
            "updated_at": iso_now(),
            "episodes": {},
        }
        ensure_internal_dirs(course_dir)
        save_manifest(course_dir, manifest)
        return manifest

    if manifest.get("series_key") != series.series_key:
        raise DomainError(
            f"目录 {course_dir} 的清单属于另一个上游课程（{manifest.get('series_key')}），"
            f"与当前链接（{series.series_key}）不一致，已停止。"
        )
    changed = False
    for key, value in (
        ("title", series.title),
        ("description", series.description),
        ("kind", series.kind),
        ("source_url", series.source_url),
    ):
        if value and manifest.get(key) != value:
            manifest[key] = value
            changed = True
    if changed:
        save_manifest(course_dir, manifest)
    ensure_internal_dirs(course_dir)
    return manifest


def quarantine_file(course_dir: Path, source: Path, label: str) -> Path:
    source = Path(source)
    quarantine = quarantine_root(course_dir)
    quarantine.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    safe_label = sanitize_title(label, max_len=60, fallback="item")
    target_dir = quarantine / f"{stamp}-{secrets.token_hex(2)}-{safe_label}"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    shutil.move(str(source), str(target))
    return target
