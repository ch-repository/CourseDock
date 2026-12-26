from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16)
_dummy_hash: str | None = None


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    global _dummy_hash
    if not password_hash:
        if _dummy_hash is None:
            _dummy_hash = _hasher.hash("coursedock-dummy-password")
        password_hash = _dummy_hash
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_password(password: str) -> str | None:
    if not isinstance(password, str) or len(password) < 8:
        return "密码至少需要 8 个字符"
    if len(password) > 256:
        return "密码过长"
    return None


def validate_username(username: str) -> str | None:
    if not isinstance(username, str):
        return "用户名无效"
    username = username.strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", username):
        return "用户名需为 2–32 位字母、数字、点、下划线或短横线"
    return None


def generate_upload_token() -> tuple[str, str, str]:
    token = "cdl_" + secrets.token_urlsafe(32)
    return token, token[:12], hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def safe_next(target: str | None, fallback: str = "/") -> str:
    if not target or not isinstance(target, str):
        return fallback
    target = target.strip()
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return fallback
    if "\r" in target or "\n" in target:
        return fallback
    return target


def constant_time_equals(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
