from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from app.config import ADMIN_INITIAL_PASSWORD, ADMIN_USERNAME, DATA_DIR, DB_PATH
from app.security import hash_password

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    username             TEXT    NOT NULL UNIQUE,
    password_hash        TEXT    NOT NULL,
    display_name         TEXT    NOT NULL DEFAULT '',
    is_admin             INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
    is_active            INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    onboarding_dismissed INTEGER NOT NULL DEFAULT 0 CHECK (onboarding_dismissed IN (0, 1)),
    must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1)),
    created_at           TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS user_sessions (
    token_hash TEXT    PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    expires_at TEXT    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS leave_types (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                 INTEGER NOT NULL,
    name                    TEXT    NOT NULL,
    color                   TEXT    NOT NULL DEFAULT '#2563EB',
    quota_mode              TEXT    NOT NULL DEFAULT 'fixed'
                            CHECK (quota_mode IN ('fixed', 'accrual', 'unlimited')),
    min_unit                REAL    NOT NULL DEFAULT 1.0
                            CHECK (min_unit IN (0.5, 1.0)),
    count_mode              TEXT    NOT NULL DEFAULT 'workday'
                            CHECK (count_mode IN ('workday', 'calendar_day')),
    default_days            REAL,
    default_max_splits      INTEGER,
    default_extend_months   INTEGER,
    default_extend_max_days REAL,
    default_valid_months    INTEGER,
    max_balance_warning     REAL,
    remind_days_before      INTEGER,
    cycle_type              TEXT    NOT NULL DEFAULT 'year'
                            CHECK (cycle_type IN ('month', 'quarter', 'year')),
    auto_renew              INTEGER NOT NULL DEFAULT 0 CHECK (auto_renew IN (0, 1)),
    last_auto_renew_label   TEXT    NOT NULL DEFAULT '',
    is_other_bucket         INTEGER NOT NULL DEFAULT 0 CHECK (is_other_bucket IN (0, 1)),
    sort_order              INTEGER NOT NULL DEFAULT 0,
    is_archived             INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    description             TEXT    NOT NULL DEFAULT '',
    created_at              TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE (user_id, name)
);

CREATE TABLE IF NOT EXISTS leave_quotas (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    type_id         INTEGER NOT NULL,
    period_label    TEXT    NOT NULL,
    total_days      REAL    CHECK (total_days IS NULL OR total_days > 0),
    max_splits      INTEGER CHECK (max_splits IS NULL OR max_splits >= 1),
    valid_from      TEXT    NOT NULL,
    valid_to        TEXT,
    extend_to       TEXT,
    extend_max_days REAL    CHECK (extend_max_days IS NULL OR extend_max_days > 0),
    note            TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (type_id) REFERENCES leave_types(id) ON DELETE RESTRICT,
    CHECK (valid_to IS NULL OR valid_to >= valid_from),
    CHECK (extend_to IS NULL OR (valid_to IS NOT NULL AND extend_to > valid_to))
);

CREATE TABLE IF NOT EXISTS leave_records (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    type_id      INTEGER NOT NULL,
    quota_id     INTEGER,
    start_date   TEXT    NOT NULL,
    end_date     TEXT    NOT NULL,
    days_used    REAL    NOT NULL CHECK (days_used > 0),
    counts_split INTEGER NOT NULL DEFAULT 1 CHECK (counts_split IN (0, 1)),
    status       TEXT    NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'cancelled')),
    custom_name  TEXT    NOT NULL DEFAULT '',
    custom_color TEXT    NOT NULL DEFAULT '',
    remark       TEXT    NOT NULL DEFAULT '',
    created_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id)  REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (type_id)  REFERENCES leave_types(id) ON DELETE RESTRICT,
    FOREIGN KEY (quota_id) REFERENCES leave_quotas(id) ON DELETE RESTRICT,
    CHECK (end_date >= start_date)
);

CREATE TABLE IF NOT EXISTS leave_record_days (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id  INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    leave_date TEXT    NOT NULL,
    period     TEXT    NOT NULL DEFAULT 'FULL'
               CHECK (period IN ('FULL', 'AM', 'PM')),
    day_value  REAL    NOT NULL CHECK (day_value IN (0.5, 1.0)),
    FOREIGN KEY (record_id) REFERENCES leave_records(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id)   REFERENCES users(id) ON DELETE CASCADE,
    CHECK ((period = 'FULL' AND day_value = 1.0) OR (period IN ('AM', 'PM') AND day_value = 0.5)),
    UNIQUE (record_id, leave_date)
);

CREATE TABLE IF NOT EXISTS leave_record_allocations (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id      INTEGER NOT NULL,
    quota_id       INTEGER NOT NULL,
    days_allocated REAL    NOT NULL CHECK (days_allocated > 0),
    FOREIGN KEY (record_id) REFERENCES leave_records(id) ON DELETE CASCADE,
    FOREIGN KEY (quota_id)  REFERENCES leave_quotas(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS calendar_overrides (
    date      TEXT PRIMARY KEY,
    day_type  TEXT NOT NULL CHECK (day_type IN ('holiday', 'workday')),
    name      TEXT NOT NULL DEFAULT '',
    is_custom INTEGER NOT NULL DEFAULT 0 CHECK (is_custom IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_sessions_user      ON user_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_types_user         ON leave_types(user_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_quotas_user_type   ON leave_quotas(user_id, type_id);
CREATE INDEX IF NOT EXISTS idx_records_user_type  ON leave_records(user_id, type_id, status);
CREATE INDEX IF NOT EXISTS idx_records_quota      ON leave_records(quota_id, status);
CREATE INDEX IF NOT EXISTS idx_days_user_date     ON leave_record_days(user_id, leave_date);
CREATE INDEX IF NOT EXISTS idx_days_record        ON leave_record_days(record_id);
CREATE INDEX IF NOT EXISTS idx_alloc_record       ON leave_record_allocations(record_id);
CREATE INDEX IF NOT EXISTS idx_alloc_quota        ON leave_record_allocations(quota_id);
"""


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    target = db_path or DB_PATH
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)

    with db_session(target) as conn:
        conn.executescript(SCHEMA_SQL)
        # 兼容已有数据库：补充新增字段
        user_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "must_change_password" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1))"
            )
        type_cols = {row["name"] for row in conn.execute("PRAGMA table_info(leave_types)").fetchall()}
        if "remind_days_before" not in type_cols:
            conn.execute("ALTER TABLE leave_types ADD COLUMN remind_days_before INTEGER")
        if "cycle_type" not in type_cols:
            conn.execute("ALTER TABLE leave_types ADD COLUMN cycle_type TEXT NOT NULL DEFAULT 'year'")
        if "auto_renew" not in type_cols:
            conn.execute("ALTER TABLE leave_types ADD COLUMN auto_renew INTEGER NOT NULL DEFAULT 0")
        if "last_auto_renew_label" not in type_cols:
            conn.execute("ALTER TABLE leave_types ADD COLUMN last_auto_renew_label TEXT NOT NULL DEFAULT ''")
        if "is_other_bucket" not in type_cols:
            conn.execute("ALTER TABLE leave_types ADD COLUMN is_other_bucket INTEGER NOT NULL DEFAULT 0")
        rec_cols = {row["name"] for row in conn.execute("PRAGMA table_info(leave_records)").fetchall()}
        if "custom_name" not in rec_cols:
            conn.execute("ALTER TABLE leave_records ADD COLUMN custom_name TEXT NOT NULL DEFAULT ''")
        if "custom_color" not in rec_cols:
            conn.execute("ALTER TABLE leave_records ADD COLUMN custom_color TEXT NOT NULL DEFAULT ''")
        # 确保固定系统管理员 admin 存在（密码使用 PBKDF2-SHA256 加密存储）
        row = conn.execute(
            "SELECT id FROM users WHERE username = ?", (ADMIN_USERNAME,)
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO users (username, password_hash, display_name, is_admin, is_active, onboarding_dismissed)
                VALUES (?, ?, ?, 1, 1, 1)
                """,
                (ADMIN_USERNAME, hash_password(ADMIN_INITIAL_PASSWORD), "系统管理员"),
            )


def backup_sqlite(dest_path: Path, db_path: Path | None = None) -> Path:
    """使用 SQLite 在线备份 API 生成一致的快照文件（WAL 安全）。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    src = get_connection(db_path)
    dst = sqlite3.connect(str(dest_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest_path
