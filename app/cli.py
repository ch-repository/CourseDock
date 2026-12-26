from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from .config import Config
from .db import connect_db, init_db_path, transaction
from .security import hash_password, validate_password, validate_username
from .services import courses
from .timeutil import now_iso


def create_or_reset_user(conn, username: str, password: str, reset: bool = False) -> str:
    error = validate_username(username)
    if error:
        raise ValueError(error)
    error = validate_password(password)
    if error:
        raise ValueError(error)
    existing = conn.execute("SELECT id FROM users WHERE id = 1").fetchone()
    now = now_iso()
    password_hash = hash_password(password)
    if existing:
        if not reset:
            raise ValueError("管理员已存在；如需重置请使用 set-password")
        with transaction(conn):
            conn.execute(
                "UPDATE users SET username = ?, password_hash = ?, auth_version = auth_version + 1, updated_at = ? WHERE id = 1",
                (username.strip(), password_hash, now),
            )
            conn.execute("DELETE FROM login_attempts")
        return "updated"
    with transaction(conn):
        conn.execute(
            "INSERT INTO users (id, username, password_hash, auth_version, created_at, updated_at) VALUES (1, ?, ?, 1, ?, ?)",
            (username.strip(), password_hash, now, now),
        )
    return "created"


def maybe_create_admin_from_env(conn, config) -> bool:
    existing = conn.execute("SELECT id FROM users WHERE id = 1").fetchone()
    if existing or not config.ADMIN_PASSWORD:
        return False
    create_or_reset_user(conn, config.ADMIN_USERNAME, config.ADMIN_PASSWORD, reset=False)
    return True


def cmd_init_db(_args) -> int:
    config = Config()
    config.ensure_directories()
    init_db_path(config.DATABASE_PATH)
    conn = connect_db(config.DATABASE_PATH)
    try:
        created = maybe_create_admin_from_env(conn, config)
    finally:
        conn.close()
    print("数据库已初始化：" + str(config.DATABASE_PATH))
    if created:
        print(f"已根据环境变量创建管理员账号：{config.ADMIN_USERNAME}")
    return 0


def cmd_create_user(args) -> int:
    config = Config()
    config.ensure_directories()
    init_db_path(config.DATABASE_PATH)
    username = args.username or input("用户名: ").strip()
    password = args.password or getpass.getpass("密码（至少 8 位）: ")
    if not args.password:
        confirm = getpass.getpass("再次输入密码: ")
        if password != confirm:
            print("两次输入的密码不一致", file=sys.stderr)
            return 1
    conn = connect_db(config.DATABASE_PATH)
    try:
        action = create_or_reset_user(conn, username, password, reset=args.reset)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        conn.close()
    print("管理员账号已创建" if action == "created" else "管理员账号已更新，旧会话已全部失效")
    return 0


def cmd_set_password(args) -> int:
    config = Config()
    config.ensure_directories()
    init_db_path(config.DATABASE_PATH)
    conn = connect_db(config.DATABASE_PATH)
    row = conn.execute("SELECT username FROM users WHERE id = 1").fetchone()
    if row is None:
        conn.close()
        print("尚未创建管理员账号，请先运行 create-user", file=sys.stderr)
        return 1
    password = getpass.getpass("新密码（至少 8 位）: ")
    confirm = getpass.getpass("再次输入新密码: ")
    if password != confirm:
        conn.close()
        print("两次输入的密码不一致", file=sys.stderr)
        return 1
    try:
        create_or_reset_user(conn, args.username or row["username"], password, reset=True)
    except ValueError as exc:
        conn.close()
        print(str(exc), file=sys.stderr)
        return 1
    conn.close()
    print("密码已重置，所有旧会话已失效")
    return 0


def cmd_purge_trash(_args) -> int:
    config = Config()
    removed = courses.purge_trash(Path(config.MEDIA_DIR), 0)
    print(f"已清理回收站项目：{removed}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="自习坞管理命令")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="初始化数据库并根据环境变量创建管理员").set_defaults(func=cmd_init_db)

    p_create = sub.add_parser("create-user", help="创建或更新单用户管理员")
    p_create.add_argument("--username", help="用户名（默认交互输入）")
    p_create.add_argument("--password", help="密码（不建议在命令行明文传入）")
    p_create.add_argument("--reset", action="store_true", help="覆盖已存在的管理员")
    p_create.set_defaults(func=cmd_create_user)

    p_pass = sub.add_parser("set-password", help="交互式重置管理员密码")
    p_pass.add_argument("--username", help="同时修改用户名（可选）")
    p_pass.set_defaults(func=cmd_set_password)

    sub.add_parser("purge-trash", help="立即清空媒体回收站").set_defaults(func=cmd_purge_trash)

    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
