from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Dict, Tuple

try:
    import chinese_calendar  # type: ignore
except ImportError:
    chinese_calendar = None

# 内置 2025-2027 年常见法定节假日基础兜底数据（当未安装 chinese_calendar 时使用）
BUILTIN_HOLIDAYS: Dict[int, list[Tuple[str, str, str]]] = {
    2025: [
        ("2025-01-01", "holiday", "元旦"),
        ("2025-01-26", "workday", "春节调休"),
        ("2025-01-28", "holiday", "春节"),
        ("2025-01-29", "holiday", "春节"),
        ("2025-01-30", "holiday", "春节"),
        ("2025-01-31", "holiday", "春节"),
        ("2025-02-01", "holiday", "春节"),
        ("2025-02-02", "holiday", "春节"),
        ("2025-02-03", "holiday", "春节"),
        ("2025-02-04", "holiday", "春节"),
        ("2025-02-08", "workday", "春节调休"),
        ("2025-04-04", "holiday", "清明节"),
        ("2025-04-05", "holiday", "清明节"),
        ("2025-04-06", "holiday", "清明节"),
        ("2025-04-27", "workday", "劳动节调休"),
        ("2025-05-01", "holiday", "劳动节"),
        ("2025-05-02", "holiday", "劳动节"),
        ("2025-05-03", "holiday", "劳动节"),
        ("2025-05-04", "holiday", "劳动节"),
        ("2025-05-05", "holiday", "劳动节"),
        ("2025-05-31", "holiday", "端午节"),
        ("2025-06-01", "holiday", "端午节"),
        ("2025-06-02", "holiday", "端午节"),
        ("2025-09-28", "workday", "国庆节调休"),
        ("2025-10-01", "holiday", "国庆节"),
        ("2025-10-02", "holiday", "国庆节"),
        ("2025-10-03", "holiday", "国庆节"),
        ("2025-10-04", "holiday", "国庆节"),
        ("2025-10-05", "holiday", "国庆节"),
        ("2025-10-06", "holiday", "中秋节"),
        ("2025-10-07", "holiday", "国庆节"),
        ("2025-10-08", "holiday", "国庆节"),
        ("2025-10-11", "workday", "国庆节调休"),
    ],
    2026: [
        ("2026-01-01", "holiday", "元旦"),
        ("2026-01-02", "holiday", "元旦"),
        ("2026-01-03", "holiday", "元旦"),
        ("2026-01-04", "workday", "元旦调休"),
        ("2026-02-14", "workday", "春节调休"),
        ("2026-02-15", "holiday", "春节"),
        ("2026-02-16", "holiday", "春节"),
        ("2026-02-17", "holiday", "春节"),
        ("2026-02-18", "holiday", "春节"),
        ("2026-02-19", "holiday", "春节"),
        ("2026-02-20", "holiday", "春节"),
        ("2026-02-21", "holiday", "春节"),
        ("2026-02-22", "holiday", "春节"),
        ("2026-02-23", "holiday", "春节"),
        ("2026-02-28", "workday", "春节调休"),
        ("2026-04-04", "holiday", "清明节"),
        ("2026-04-05", "holiday", "清明节"),
        ("2026-04-06", "holiday", "清明节"),
        ("2026-05-01", "holiday", "劳动节"),
        ("2026-05-02", "holiday", "劳动节"),
        ("2026-05-03", "holiday", "劳动节"),
        ("2026-05-04", "holiday", "劳动节"),
        ("2026-05-05", "holiday", "劳动节"),
        ("2026-05-09", "workday", "劳动节调休"),
        ("2026-06-19", "holiday", "端午节"),
        ("2026-06-20", "holiday", "端午节"),
        ("2026-06-21", "holiday", "端午节"),
        ("2026-09-20", "workday", "国庆节调休"),
        ("2026-09-25", "holiday", "中秋节"),
        ("2026-09-26", "holiday", "中秋节"),
        ("2026-09-27", "holiday", "中秋节"),
        ("2026-10-01", "holiday", "国庆节"),
        ("2026-10-02", "holiday", "国庆节"),
        ("2026-10-03", "holiday", "国庆节"),
        ("2026-10-04", "holiday", "国庆节"),
        ("2026-10-05", "holiday", "国庆节"),
        ("2026-10-06", "holiday", "国庆节"),
        ("2026-10-07", "holiday", "国庆节"),
        ("2026-10-10", "workday", "国庆节调休"),
    ],
    2027: [
        ("2027-01-01", "holiday", "元旦"),
        ("2027-01-02", "holiday", "元旦"),
        ("2027-01-03", "holiday", "元旦"),
    ],
}

HOLIDAY_NAME_MAP = {
    "New Year's Day": "元旦",
    "Spring Festival": "春节",
    "Tomb-sweeping Day": "清明节",
    "Labour Day": "劳动节",
    "Dragon Boat Festival": "端午节",
    "Mid-autumn Festival": "中秋节",
    "National Day": "国庆节",
}


def sync_year_holidays(conn: sqlite3.Connection, year: int) -> int:
    """同步指定年份的法定节假日与补班日（保留用户自定义的 is_custom=1 记录）。"""
    rows: list[Tuple[str, str, str]] = []

    if chinese_calendar is not None:
        try:
            cur = date(year, 1, 1)
            end = date(year, 12, 31)
            while cur <= end:
                is_hol, hol_name = chinese_calendar.get_holiday_detail(cur)
                if hol_name is not None:
                    cn_name = HOLIDAY_NAME_MAP.get(hol_name, str(hol_name))
                    if is_hol:
                        rows.append((cur.isoformat(), "holiday", cn_name))
                    elif cur.weekday() >= 5:
                        rows.append((cur.isoformat(), "workday", f"{cn_name}调休"))
                cur += timedelta(days=1)
        except NotImplementedError:
            rows = []

    if not rows and year in BUILTIN_HOLIDAYS:
        rows = BUILTIN_HOLIDAYS[year]

    if not rows:
        return 0

    conn.execute(
        "DELETE FROM calendar_overrides WHERE date LIKE ? AND is_custom = 0",
        (f"{year:04d}-%",),
    )
    inserted = 0
    for d_str, day_type, name in rows:
        exists_custom = conn.execute(
            "SELECT 1 FROM calendar_overrides WHERE date = ? AND is_custom = 1", (d_str,)
        ).fetchone()
        if exists_custom:
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO calendar_overrides (date, day_type, name, is_custom)
            VALUES (?, ?, ?, 0)
            """,
            (d_str, day_type, name),
        )
        inserted += 1
    return inserted


def ensure_default_holidays(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) FROM calendar_overrides").fetchone()[0]
    if count == 0:
        cur_year = date.today().year
        for y in (cur_year - 1, cur_year, cur_year + 1):
            sync_year_holidays(conn, y)


def get_holiday_map(conn: sqlite3.Connection, start_iso: str, end_iso: str) -> Dict[str, Dict[str, str]]:
    rows = conn.execute(
        "SELECT date, day_type, name FROM calendar_overrides WHERE date >= ? AND date <= ?",
        (start_iso, end_iso),
    ).fetchall()
    return {r["date"]: {"day_type": r["day_type"], "name": r["name"]} for r in rows}


def is_workday(d: date, holiday_map: Dict[str, Dict[str, str]]) -> bool:
    iso = d.isoformat()
    override = holiday_map.get(iso)
    if override:
        return override["day_type"] == "workday"
    return d.weekday() < 5
