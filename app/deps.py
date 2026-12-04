from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import ADMIN_USERNAME, BASE_DIR, PRESET_COLORS, SESSION_COOKIE_NAME
from app.database import get_connection
from app.security import hash_token
from app.services.leave_engine import STATUS_LABELS, fmt_days

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
templates.env.filters["fmt_days"] = fmt_days
templates.env.filters["status_label"] = lambda s: STATUS_LABELS.get(s, s)
templates.env.globals["PRESET_COLORS"] = PRESET_COLORS


class RedirectException(Exception):
    def __init__(self, url: str):
        self.url = url


def get_db():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_current_user_optional(request: Request, conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        return None
    row = conn.execute(
        """
        SELECT u.*
        FROM user_sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = ?
          AND s.expires_at > datetime('now', 'localtime')
          AND u.is_active = 1
        """,
        (hash_token(raw_token),),
    ).fetchone()
    return dict(row) if row else None


def require_user(request: Request, conn: sqlite3.Connection) -> Dict[str, Any]:
    """普通独立用户守卫；未登录跳转 /login，管理员账号跳转 /admin。"""
    user = get_current_user_optional(request, conn)
    if user is None:
        raise RedirectException("/login")
    if user["username"] == ADMIN_USERNAME or user["is_admin"] == 1:
        raise RedirectException("/admin")
    return user


def require_admin(request: Request, conn: sqlite3.Connection) -> Dict[str, Any]:
    """系统管理员守卫；仅 admin 可访问，普通用户跳转首页。"""
    user = get_current_user_optional(request, conn)
    if user is None:
        raise RedirectException("/login")
    if user["username"] != ADMIN_USERNAME or user["is_admin"] != 1:
        raise RedirectException("/")
    return user
