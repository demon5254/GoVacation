from __future__ import annotations

import sqlite3
from datetime import date


def import_starter_templates(conn: sqlite3.Connection, user_id: int) -> int:
    """
    一键导入基础模板（仅限：年假、病假、事假）。
    已存在同名假期类型时自动跳过，导入后用户可自由修改或删除。
    """
    cur_year = date.today().year
    created = 0

    starters = [
        {
            "name": "年假",
            "color": "#2563EB",
            "quota_mode": "fixed",
            "min_unit": 1.0,
            "count_mode": "workday",
            "default_days": 5.0,
            "default_max_splits": None,
            "cycle_type": "year",
            "auto_renew": 1,
            "sort_order": 10,
            "description": "年度带薪年假，可在设置中调整天数、粒度、次数与跨年延期规则。",
            "create_year_quota": True,
        },
        {
            "name": "病假",
            "color": "#D97706",
            "quota_mode": "unlimited",
            "min_unit": 0.5,
            "count_mode": "workday",
            "default_days": None,
            "default_max_splits": None,
            "cycle_type": "year",
            "auto_renew": 0,
            "sort_order": 80,
            "description": "默认不限天数与次数，随请随记；如有单位限制可在设置中补充。",
            "create_year_quota": False,
        },
        {
            "name": "事假",
            "color": "#64748B",
            "quota_mode": "unlimited",
            "min_unit": 0.5,
            "count_mode": "workday",
            "default_days": None,
            "default_max_splits": None,
            "cycle_type": "year",
            "auto_renew": 0,
            "sort_order": 90,
            "description": "默认不限天数与次数，随请随记；如有单位限制可在设置中补充。",
            "create_year_quota": False,
        },
    ]

    for item in starters:
        exists = conn.execute(
            "SELECT id FROM leave_types WHERE user_id = ? AND name = ?",
            (user_id, item["name"]),
        ).fetchone()
        if exists:
            continue

        cur = conn.execute(
            """
            INSERT INTO leave_types (
                user_id, name, color, quota_mode, min_unit, count_mode,
                default_days, default_max_splits, cycle_type, auto_renew, sort_order, description
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                item["name"],
                item["color"],
                item["quota_mode"],
                item["min_unit"],
                item["count_mode"],
                item["default_days"],
                item["default_max_splits"],
                item["cycle_type"],
                item["auto_renew"],
                item["sort_order"],
                item["description"],
            ),
        )
        type_id = int(cur.lastrowid)
        created += 1

        if item["create_year_quota"]:
            conn.execute(
                """
                INSERT INTO leave_quotas (
                    user_id, type_id, period_label, total_days, max_splits,
                    valid_from, valid_to, note
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    type_id,
                    f"{cur_year}年度",
                    item["default_days"],
                    item["default_max_splits"],
                    f"{cur_year}-01-01",
                    f"{cur_year}-12-31",
                    "初始化默认额度，可在设置中调整",
                ),
            )

    conn.execute("UPDATE users SET onboarding_dismissed = 1 WHERE id = ?", (user_id,))
    return created
