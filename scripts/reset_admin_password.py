#!/usr/bin/env python3
"""
应急重置系统管理员（admin）密码为默认初始密码（ADMIN_INITIAL_PASSWORD，默认 demon5254）。
用法（在项目根目录下执行）：
    .venv/bin/python scripts/reset_admin_password.py
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import ADMIN_INITIAL_PASSWORD, ADMIN_USERNAME  # noqa: E402
from app.database import db_session, init_db  # noqa: E402
from app.security import hash_password  # noqa: E402


def main() -> None:
    init_db()
    with db_session() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (ADMIN_USERNAME,)).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO users (username, password_hash, display_name, is_admin, is_active, onboarding_dismissed)
                VALUES (?, ?, '系统管理员', 1, 1, 1)
                """,
                (ADMIN_USERNAME, hash_password(ADMIN_INITIAL_PASSWORD)),
            )
        else:
            conn.execute(
                "UPDATE users SET password_hash = ?, is_active = 1 WHERE id = ?",
                (hash_password(ADMIN_INITIAL_PASSWORD), row["id"]),
            )
            conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (row["id"],))
    print(f"已将管理员账号 {ADMIN_USERNAME} 的密码重置为默认初始密码（{ADMIN_INITIAL_PASSWORD}），请登录后及时修改。")


if __name__ == "__main__":
    main()
