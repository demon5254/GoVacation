from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Tuple

from app.config import LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_SECONDS, SESSION_EXPIRE_DAYS

PBKDF2_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    """使用 PBKDF2-HMAC-SHA256 加盐加密存储密码。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """常量时间校验密码。"""
    try:
        algo, iter_str, salt_hex, dk_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
    except (ValueError, TypeError):
        return False

    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_session_token() -> Tuple[str, str, str]:
    """返回 (明文 token, sha256 哈希, ISO 过期时间)。"""
    raw = secrets.token_urlsafe(32)
    expires_at = (datetime.now() + timedelta(days=SESSION_EXPIRE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    return raw, hash_token(raw), expires_at


class LoginRateLimiter:
    """基于滑动窗口的内存登录限流，防止公网 IP 暴力破解。"""

    def __init__(self, max_attempts: int = LOGIN_MAX_ATTEMPTS, window_seconds: int = LOGIN_WINDOW_SECONDS):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: Dict[str, List[float]] = defaultdict(list)

    def _prune(self, key: str, now: float) -> None:
        cutoff = now - self.window_seconds
        self._attempts[key] = [ts for ts in self._attempts[key] if ts > cutoff]

    def is_blocked(self, key: str) -> Tuple[bool, int]:
        now = time.monotonic()
        self._prune(key, now)
        attempts = self._attempts[key]
        if len(attempts) >= self.max_attempts:
            retry_after = int(max(1, self.window_seconds - (now - attempts[0])))
            return True, retry_after
        return False, 0

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        self._prune(key, now)
        self._attempts[key].append(now)

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)


login_limiter = LoginRateLimiter()
