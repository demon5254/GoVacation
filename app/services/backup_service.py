from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from app import config, database
from app.database import SCHEMA_SQL, backup_sqlite, get_connection, init_db

SQLITE_MAGIC = b"SQLite format 3\x00"
MAX_IMPORT_BYTES = 20 * 1024 * 1024  # 20 MB


class BackupImportError(Exception):
    """数据库快照导入校验或执行失败。"""


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _row_get(row: sqlite3.Row, cols: set[str], name: str, default: Any = None) -> Any:
    if name in cols:
        val = row[name]
        return default if val is None and default is not None else val
    return default


def _validate_sqlite_file(file_path: Path) -> None:
    if not file_path.exists():
        raise BackupImportError("上传文件不存在。")
    size = file_path.stat().st_size
    if size == 0:
        raise BackupImportError("上传文件为空。")
    if size > MAX_IMPORT_BYTES:
        raise BackupImportError("备份文件超过 20 MB 上限，无法导入。")
    with open(file_path, "rb") as f:
        header = f.read(16)
    if header != SQLITE_MAGIC:
        raise BackupImportError("文件格式无效，请上传 GoVacation 导出的 SQLite (.db) 数据库快照。")

    try:
        src = sqlite3.connect(f"file:{file_path}?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise BackupImportError(f"无法打开 SQLite 文件：{exc}") from exc

    try:
        chk = src.execute("PRAGMA quick_check").fetchone()
        if not chk or chk[0] != "ok":
            raise BackupImportError("数据库文件完整性校验失败，文件可能已损坏。")
        tables = {
            r["name"]
            for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        required = {"users", "leave_types", "leave_quotas", "leave_records", "leave_record_days"}
        missing = required - tables
        if missing:
            raise BackupImportError(f"该数据库缺少 GoVacation 必要数据表：{', '.join(sorted(missing))}。")
    except sqlite3.Error as exc:
        raise BackupImportError(f"读取数据库结构失败：{exc}") from exc
    finally:
        src.close()


def export_user_sqlite(
    conn: sqlite3.Connection,
    user: Dict[str, Any],
    dest_path: Path,
) -> Path:
    """导出仅包含当前用户个人业务数据与自定义节假日的 SQLite 快照（完全隔离其他用户数据）。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists():
        dest_path.unlink()

    dst = sqlite3.connect(str(dest_path))
    dst.row_factory = sqlite3.Row
    try:
        dst.execute("PRAGMA foreign_keys = ON;")
        dst.executescript(SCHEMA_SQL)

        uid = int(user["id"])
        # 仅写入当前用户元信息（脱敏密码占位，不包含管理员或其他用户）
        dst.execute(
            """
            INSERT INTO users (
                id, username, password_hash, display_name, is_admin, is_active,
                onboarding_dismissed, must_change_password, created_at
            )
            VALUES (?, ?, 'REDACTED', ?, 0, 1, ?, 0, ?)
            """,
            (
                uid,
                user["username"],
                user.get("display_name") or user["username"],
                int(user.get("onboarding_dismissed", 1)),
                user.get("created_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )

        # 复制该用户 leave_types
        lt_cols = _table_columns(conn, "leave_types")
        for r in conn.execute("SELECT * FROM leave_types WHERE user_id = ?", (uid,)).fetchall():
            dst.execute(
                """
                INSERT INTO leave_types (
                    id, user_id, name, color, quota_mode, min_unit, count_mode,
                    default_days, default_max_splits, default_extend_months, default_extend_max_days,
                    default_valid_months, max_balance_warning, remind_days_before,
                    cycle_type, auto_renew, is_other_bucket, sort_order, is_archived,
                    description, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["id"],
                    uid,
                    r["name"],
                    r["color"],
                    r["quota_mode"],
                    r["min_unit"],
                    r["count_mode"],
                    r["default_days"],
                    r["default_max_splits"],
                    r["default_extend_months"],
                    r["default_extend_max_days"],
                    r["default_valid_months"],
                    r["max_balance_warning"],
                    _row_get(r, lt_cols, "remind_days_before", None),
                    _row_get(r, lt_cols, "cycle_type", "year"),
                    _row_get(r, lt_cols, "auto_renew", 0),
                    _row_get(r, lt_cols, "is_other_bucket", 0),
                    r["sort_order"],
                    r["is_archived"],
                    r["description"],
                    r["created_at"],
                ),
            )

        # 复制 leave_quotas
        for r in conn.execute("SELECT * FROM leave_quotas WHERE user_id = ?", (uid,)).fetchall():
            dst.execute(
                """
                INSERT INTO leave_quotas (
                    id, user_id, type_id, period_label, total_days, max_splits,
                    valid_from, valid_to, extend_to, extend_max_days, note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["id"],
                    uid,
                    r["type_id"],
                    r["period_label"],
                    r["total_days"],
                    r["max_splits"],
                    r["valid_from"],
                    r["valid_to"],
                    r["extend_to"],
                    r["extend_max_days"],
                    r["note"],
                    r["created_at"],
                ),
            )

        # 复制 leave_records
        lr_cols = _table_columns(conn, "leave_records")
        for r in conn.execute("SELECT * FROM leave_records WHERE user_id = ?", (uid,)).fetchall():
            dst.execute(
                """
                INSERT INTO leave_records (
                    id, user_id, type_id, quota_id, start_date, end_date,
                    days_used, counts_split, status, custom_name, custom_color,
                    remark, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["id"],
                    uid,
                    r["type_id"],
                    r["quota_id"],
                    r["start_date"],
                    r["end_date"],
                    r["days_used"],
                    r["counts_split"],
                    r["status"],
                    _row_get(r, lr_cols, "custom_name", ""),
                    _row_get(r, lr_cols, "custom_color", ""),
                    r["remark"],
                    r["created_at"],
                    r["updated_at"],
                ),
            )

        # 复制 leave_record_days
        for r in conn.execute("SELECT * FROM leave_record_days WHERE user_id = ?", (uid,)).fetchall():
            dst.execute(
                """
                INSERT INTO leave_record_days (id, record_id, user_id, leave_date, period, day_value)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (r["id"], r["record_id"], uid, r["leave_date"], r["period"], r["day_value"]),
            )

        # 复制 leave_record_allocations
        for r in conn.execute(
            """
            SELECT a.* FROM leave_record_allocations a
            JOIN leave_records r ON r.id = a.record_id
            WHERE r.user_id = ?
            """,
            (uid,),
        ).fetchall():
            dst.execute(
                """
                INSERT INTO leave_record_allocations (id, record_id, quota_id, days_allocated)
                VALUES (?, ?, ?, ?)
                """,
                (r["id"], r["record_id"], r["quota_id"], r["days_allocated"]),
            )

        # 复制自定义节假日覆盖规则
        for r in conn.execute("SELECT * FROM calendar_overrides WHERE is_custom = 1").fetchall():
            dst.execute(
                """
                INSERT OR REPLACE INTO calendar_overrides (date, day_type, name, is_custom)
                VALUES (?, ?, ?, 1)
                """,
                (r["date"], r["day_type"], r["name"]),
            )

        dst.commit()
    finally:
        dst.close()
    return dest_path


def _create_safety_backup(db_path: Optional[Path] = None) -> None:
    target_db = db_path or database.DB_PATH
    if not target_db.exists():
        return
    backups_dir = target_db.parent / "backups"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_sqlite(backups_dir / f"pre_import_{stamp}.db", db_path=target_db)


def import_user_sqlite(
    conn: sqlite3.Connection,
    user: Dict[str, Any],
    uploaded_path: Path,
    db_path: Optional[Path] = None,
) -> Dict[str, int]:
    """
    从 SQLite 快照恢复当前用户的假期数据（支持个人快照或旧版整库快照）。
    - 仅替换当前用户的 leave_types / leave_quotas / leave_records / leave_record_days / leave_record_allocations
    - 自动重映射主键 ID，绝不影响其他用户、管理员及当前登录会话
    - 导入前自动生成一份安全快照到 data/backups/
    """
    _validate_sqlite_file(uploaded_path)

    src = sqlite3.connect(f"file:{uploaded_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        # 1. 在源库中定位目标用户：优先匹配同名账户；若源库仅含 1 个普通用户则自动兼容跨账户迁移
        src_users = src.execute("SELECT id, username FROM users WHERE is_admin = 0").fetchall()
        matched_src_uid: Optional[int] = None
        for su in src_users:
            if su["username"].lower() == user["username"].lower():
                matched_src_uid = int(su["id"])
                break
        if matched_src_uid is None and len(src_users) == 1:
            matched_src_uid = int(src_users[0]["id"])
        if matched_src_uid is None:
            if not src_users:
                raise BackupImportError("备份文件中未找到任何普通用户数据。")
            raise BackupImportError(
                f"该多用户整库备份中未找到账户「{user['username']}」，无法导入到当前账号。"
            )

        lt_cols = _table_columns(src, "leave_types")
        lr_cols = _table_columns(src, "leave_records")
        src_tables = {
            r["name"]
            for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        src_types = src.execute(
            "SELECT * FROM leave_types WHERE user_id = ? ORDER BY id ASC", (matched_src_uid,)
        ).fetchall()
        src_quotas = src.execute(
            "SELECT * FROM leave_quotas WHERE user_id = ? ORDER BY id ASC", (matched_src_uid,)
        ).fetchall()
        src_records = src.execute(
            "SELECT * FROM leave_records WHERE user_id = ? ORDER BY id ASC", (matched_src_uid,)
        ).fetchall()
        src_days = src.execute(
            "SELECT * FROM leave_record_days WHERE user_id = ? ORDER BY id ASC", (matched_src_uid,)
        ).fetchall()
        src_allocs = (
            src.execute(
                """
                SELECT a.* FROM leave_record_allocations a
                JOIN leave_records r ON r.id = a.record_id
                WHERE r.user_id = ?
                ORDER BY a.id ASC
                """,
                (matched_src_uid,),
            ).fetchall()
            if "leave_record_allocations" in src_tables
            else []
        )
        src_custom_holidays = (
            src.execute("SELECT * FROM calendar_overrides WHERE is_custom = 1").fetchall()
            if "calendar_overrides" in src_tables
            else []
        )
    except BackupImportError:
        src.close()
        raise
    except sqlite3.Error as exc:
        src.close()
        raise BackupImportError(f"读取备份数据失败：{exc}") from exc

    # 导入前先对当前库做一次安全快照
    _create_safety_backup(db_path=db_path)

    uid = int(user["id"])
    type_id_map: Dict[int, int] = {}
    quota_id_map: Dict[int, int] = {}
    record_id_map: Dict[int, int] = {}

    try:
        # 按外键依赖顺序清理当前用户旧数据（绝不触碰其他用户与会话）
        conn.execute(
            "DELETE FROM leave_record_allocations WHERE record_id IN (SELECT id FROM leave_records WHERE user_id = ?)",
            (uid,),
        )
        conn.execute("DELETE FROM leave_record_days WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM leave_records WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM leave_quotas WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM leave_types WHERE user_id = ?", (uid,))

        for r in src_types:
            cur = conn.execute(
                """
                INSERT INTO leave_types (
                    user_id, name, color, quota_mode, min_unit, count_mode,
                    default_days, default_max_splits, default_extend_months, default_extend_max_days,
                    default_valid_months, max_balance_warning, remind_days_before,
                    cycle_type, auto_renew, is_other_bucket, sort_order, is_archived,
                    description, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    r["name"],
                    r["color"],
                    r["quota_mode"],
                    r["min_unit"],
                    r["count_mode"],
                    r["default_days"],
                    r["default_max_splits"],
                    r["default_extend_months"],
                    r["default_extend_max_days"],
                    r["default_valid_months"],
                    r["max_balance_warning"],
                    _row_get(r, lt_cols, "remind_days_before", None),
                    _row_get(r, lt_cols, "cycle_type", "year"),
                    _row_get(r, lt_cols, "auto_renew", 0),
                    _row_get(r, lt_cols, "is_other_bucket", 0),
                    r["sort_order"],
                    r["is_archived"],
                    r["description"],
                    r["created_at"],
                ),
            )
            type_id_map[int(r["id"])] = int(cur.lastrowid)

        for r in src_quotas:
            new_tid = type_id_map.get(int(r["type_id"]))
            if new_tid is None:
                continue
            cur = conn.execute(
                """
                INSERT INTO leave_quotas (
                    user_id, type_id, period_label, total_days, max_splits,
                    valid_from, valid_to, extend_to, extend_max_days, note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    new_tid,
                    r["period_label"],
                    r["total_days"],
                    r["max_splits"],
                    r["valid_from"],
                    r["valid_to"],
                    r["extend_to"],
                    r["extend_max_days"],
                    r["note"],
                    r["created_at"],
                ),
            )
            quota_id_map[int(r["id"])] = int(cur.lastrowid)

        for r in src_records:
            new_tid = type_id_map.get(int(r["type_id"]))
            if new_tid is None:
                continue
            old_qid = r["quota_id"]
            new_qid = quota_id_map.get(int(old_qid)) if old_qid is not None else None
            cur = conn.execute(
                """
                INSERT INTO leave_records (
                    user_id, type_id, quota_id, start_date, end_date,
                    days_used, counts_split, status, custom_name, custom_color,
                    remark, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    new_tid,
                    new_qid,
                    r["start_date"],
                    r["end_date"],
                    r["days_used"],
                    r["counts_split"],
                    r["status"],
                    _row_get(r, lr_cols, "custom_name", ""),
                    _row_get(r, lr_cols, "custom_color", ""),
                    r["remark"],
                    r["created_at"],
                    r["updated_at"],
                ),
            )
            record_id_map[int(r["id"])] = int(cur.lastrowid)

        for r in src_days:
            new_rid = record_id_map.get(int(r["record_id"]))
            if new_rid is None:
                continue
            conn.execute(
                """
                INSERT INTO leave_record_days (record_id, user_id, leave_date, period, day_value)
                VALUES (?, ?, ?, ?, ?)
                """,
                (new_rid, uid, r["leave_date"], r["period"], r["day_value"]),
            )

        for r in src_allocs:
            new_rid = record_id_map.get(int(r["record_id"]))
            new_qid = quota_id_map.get(int(r["quota_id"]))
            if new_rid is None or new_qid is None:
                continue
            conn.execute(
                """
                INSERT INTO leave_record_allocations (record_id, quota_id, days_allocated)
                VALUES (?, ?, ?)
                """,
                (new_rid, new_qid, r["days_allocated"]),
            )

        for r in src_custom_holidays:
            conn.execute(
                """
                INSERT OR REPLACE INTO calendar_overrides (date, day_type, name, is_custom)
                VALUES (?, ?, ?, 1)
                """,
                (r["date"], r["day_type"], r["name"]),
            )

        if type_id_map:
            conn.execute("UPDATE users SET onboarding_dismissed = 1 WHERE id = ?", (uid,))
    except sqlite3.Error as exc:
        conn.rollback()
        raise BackupImportError(f"写入恢复数据时发生错误：{exc}") from exc
    finally:
        src.close()

    return {
        "types": len(type_id_map),
        "quotas": len(quota_id_map),
        "records": len(record_id_map),
    }


def restore_full_sqlite(uploaded_path: Path, db_path: Optional[Path] = None) -> None:
    """管理员整库恢复：校验并安全备份当前库后，用 SQLite 在线备份 API 覆盖目标数据库并执行结构迁移。"""
    _validate_sqlite_file(uploaded_path)
    target_db = db_path or database.DB_PATH
    _create_safety_backup(db_path=target_db)

    src = sqlite3.connect(str(uploaded_path))
    dst = get_connection(target_db)
    try:
        src.backup(dst)
    except sqlite3.Error as exc:
        raise BackupImportError(f"整库恢复失败：{exc}") from exc
    finally:
        dst.close()
        src.close()

    # 确保旧版本快照恢复后自动补齐新字段并保留 admin
    init_db(target_db)
