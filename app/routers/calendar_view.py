from __future__ import annotations

import calendar
import json
import sqlite3
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.deps import get_db, require_user, templates
from app.services.holidays import get_holiday_map
from app.services.leave_engine import STATUS_LABELS, fmt_days, record_display_status

router = APIRouter()


def _shift_ym(y: int, m: int, delta: int) -> Tuple[int, int]:
    total = y * 12 + (m - 1) + delta
    return total // 12, (total % 12) + 1


def _load_calendar_month_data(
    conn: sqlite3.Connection,
    user_id: int,
    y: int,
    m: int,
    today_iso: str,
) -> Dict[str, Any]:
    days_in_month = calendar.monthrange(y, m)[1]
    start_iso = f"{y:04d}-{m:02d}-01"
    end_iso = f"{y:04d}-{m:02d}-{days_in_month:02d}"

    holidays = get_holiday_map(conn, start_iso, end_iso)

    day_rows = conn.execute(
        """
        SELECT d.leave_date, d.period, d.day_value,
               r.id AS record_id, r.start_date, r.end_date, r.days_used, r.remark, r.status,
               t.id AS type_id,
               COALESCE(NULLIF(r.custom_name, ''), t.name) AS type_name,
               COALESCE(NULLIF(r.custom_color, ''), t.color) AS type_color
        FROM leave_record_days d
        JOIN leave_records r ON r.id = d.record_id
        JOIN leave_types t ON t.id = r.type_id
        WHERE d.user_id = ? AND r.status = 'active'
          AND d.leave_date >= ? AND d.leave_date <= ?
        ORDER BY d.leave_date ASC, CASE d.period WHEN 'AM' THEN 1 WHEN 'FULL' THEN 2 ELSE 3 END
        """,
        (user_id, start_iso, end_iso),
    ).fetchall()

    by_date: Dict[str, List[Dict[str, Any]]] = {}
    legend_map: Dict[Tuple[str, str], Dict[str, str]] = {}

    for r in day_rows:
        disp = record_display_status(r["status"], r["start_date"], r["end_date"], today_iso)
        entry = {
            "record_id": r["record_id"],
            "period": r["period"],
            "period_text": {"FULL": "全天", "AM": "上午", "PM": "下午"}[r["period"]],
            "day_value": r["day_value"],
            "type_name": r["type_name"],
            "type_color": r["type_color"],
            "start_date": r["start_date"],
            "end_date": r["end_date"],
            "days_used_text": fmt_days(r["days_used"]),
            "remark": r["remark"],
            "status_key": disp,
            "status_label": STATUS_LABELS.get(disp, disp),
        }
        by_date.setdefault(r["leave_date"], []).append(entry)
        legend_map[(r["type_name"], r["type_color"])] = {
            "name": r["type_name"],
            "color": r["type_color"],
        }

    return {
        "year": y,
        "month": m,
        "holidays": holidays,
        "by_date": by_date,
        "legend": list(legend_map.values()),
    }


@router.get("/api/calendar-view-data", response_class=JSONResponse)
def calendar_view_data_api(
    request: Request,
    year: int,
    month: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    if month < 1 or month > 12 or year < 2000 or year > 2100:
        return JSONResponse({"error": "无效年月"}, status_code=400)
    today_iso = date.today().isoformat()
    return JSONResponse(_load_calendar_month_data(conn, user["id"], year, month, today_iso))


@router.get("/calendar", response_class=HTMLResponse)
def calendar_page(
    request: Request,
    year: Optional[int] = None,
    month: Optional[int] = None,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    today = date.today()
    y = year or today.year
    m = month or today.month
    if m < 1:
        y -= 1
        m = 12
    elif m > 12:
        y += 1
        m = 1

    today_iso = today.isoformat()
    # 预加载前后各 2 个月，首屏即可顺滑上下连续滑动查看跨月日程
    initial_months: Dict[str, Dict[str, Any]] = {}
    for delta in (-2, -1, 0, 1, 2):
        ty, tm = _shift_ym(y, m, delta)
        key = f"{ty:04d}-{tm:02d}"
        initial_months[key] = _load_calendar_month_data(conn, user["id"], ty, tm, today_iso)

    return templates.TemplateResponse(
        request,
        "calendar.html",
        {
            "user": user,
            "page_title": "日历视图",
            "active_nav": "calendar",
            "year": y,
            "month": m,
            "today_iso": today_iso,
            "today_y": today.year,
            "today_m": today.month,
            "initial_months_json": json.dumps(initial_months, ensure_ascii=False).replace("</", "<\\/"),
        },
    )
