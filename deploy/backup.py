#!/usr/bin/env python3
"""CourseDock 备份脚本（只依赖 Python 标准库）。

- 使用 SQLite 在线备份 API 生成一致性快照（Web/Worker 运行时也可以执行），并做 integrity_check 校验。
- 每个快照旁边写入 .sha256 校验文件；按 --keep 保留最近 N 份。
- 可选：--include-media 生成媒体目录的校验清单（相对路径、大小、SHA-256），用于发现媒体损坏或丢失。
- 不读取、不打包 .env、Cookie、飞书密钥等敏感文件；数据库里只有 Argon2id 密码哈希与 Token 的哈希。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

COUNTED_TABLES = ("users", "courses", "episodes", "plans", "daily_plans", "progress", "upload_tokens", "reminders")


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def make_snapshot(database: Path, backup_dir: Path, keep: int) -> tuple[Path, str, dict]:
    if not database.is_file():
        raise RuntimeError(f"找不到数据库文件：{database}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    final = backup_dir / f"study-{stamp}.sqlite3"
    temp = backup_dir / f".study-{stamp}.sqlite3.tmp"
    temp.unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=30)
    target = sqlite3.connect(temp)
    try:
        source.backup(target)
        # 让快照成为不依赖 -wal/-shm 的单文件数据库，便于复制、校验与恢复
        target.execute("PRAGMA journal_mode=DELETE")
    finally:
        target.close()
        source.close()

    check = sqlite3.connect(f"file:{temp}?mode=ro", uri=True)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        existing = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        counts = {name: check.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in COUNTED_TABLES if name in existing}
    finally:
        check.close()
    if integrity != "ok":
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"备份快照 integrity_check 未通过：{integrity}")
    os.replace(temp, final)
    digest = sha256_file(final)
    final.with_name(final.name + ".sha256").write_text(f"{digest}  {final.name}\n", encoding="utf-8")

    snapshots = sorted(backup_dir.glob("study-*.sqlite3"))
    for old in snapshots[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
        old.with_name(old.name + ".sha256").unlink(missing_ok=True)
    return final, digest, counts


def make_media_manifest(media_dir: Path, backup_dir: Path, keep: int, stamp: str) -> tuple[Path, int, int]:
    if not media_dir.is_dir():
        raise RuntimeError(f"找不到媒体目录：{media_dir}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    final = backup_dir / f"media-manifest-{stamp}.json"
    temp = final.with_name(final.name + ".tmp")
    files = []
    total = 0
    for path in sorted(media_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(media_dir).as_posix()
        if rel.startswith("trash/") or "/trash/" in rel:
            continue
        size = path.stat().st_size
        total += size
        files.append({"path": rel, "size": size, "sha256": sha256_file(path)})
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "media_dir": str(media_dir),
        "file_count": len(files),
        "total_bytes": total,
        "files": files,
    }
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, final)
    manifests = sorted(backup_dir.glob("media-manifest-*.json"))
    for old in manifests[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return final, len(files), total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CourseDock SQLite 在线快照备份与媒体校验清单")
    parser.add_argument("--database", default="data/study.sqlite3", help="SQLite 数据库路径（默认 data/study.sqlite3）")
    parser.add_argument("--backup-dir", default="backups", help="备份输出目录（默认 backups）")
    parser.add_argument("--keep", type=int, default=7, help="保留最近多少份快照（默认 7）")
    parser.add_argument("--include-media", metavar="MEDIA_DIR", help="可选：同时生成该媒体目录的校验清单（例如 media）")
    args = parser.parse_args(argv)
    if args.keep < 1:
        print("错误：--keep 必须大于等于 1", file=sys.stderr)
        return 2
    database = Path(args.database).expanduser()
    backup_dir = Path(args.backup_dir).expanduser()
    try:
        snapshot, digest, counts = make_snapshot(database, backup_dir, args.keep)
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"错误：备份失败：{exc}", file=sys.stderr)
        return 1
    summary = "，".join(f"{k}={v}" for k, v in counts.items())
    print(f"数据库快照：{snapshot}")
    print(f"SHA-256：{digest}")
    print(f"完整性校验：ok（{summary}）")
    if args.include_media:
        try:
            manifest, file_count, total_bytes = make_media_manifest(Path(args.include_media).expanduser(), backup_dir, args.keep, snapshot.name.removeprefix("study-").removesuffix(".sqlite3"))
        except (RuntimeError, OSError) as exc:
            print(f"错误：生成媒体校验清单失败：{exc}", file=sys.stderr)
            return 1
        print(f"媒体校验清单：{manifest}（{file_count} 个文件，{total_bytes} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
