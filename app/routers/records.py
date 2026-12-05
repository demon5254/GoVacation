from __future__ import annotations

import calendar
import json
import sqlite3
from datetime import date
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.deps import get_db, require_user, templates
from app.services.holidays import get_holiday_map
from app.services.leave_engine import (
    LastSplitConfirmNeeded,
    LeaveValidationError,
    compute_accrual_type_stats,
    compute_fixed_quota_stats,
    ensure_auto_renew_quotas,
    fmt_days,
    get_or_create_other_bucket_type,
    recalculate_accrual_allocations,
    record_display_status,
    validate_and_save_record,
)

router = APIRouter()


def _build_record_options(
    conn: sqlite3.Connection,
    user_id: int,
    editing_quota_id: Optional[int] = None,
    editing_type_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """构建记一笔页面可选的「假期/额度」清单（固定假按有效额度列出，补休与无限制假按类型列出）。"""
    today = date.today().isoformat()
    ensure_auto_renew_quotas(conn, user_id, today)
    types = conn.execute(
        """
        SELECT * FROM leave_types
        WHERE user_id = ? AND ((is_archived = 0 AND is_other_bucket = 0) OR id = ?)
        ORDER BY sort_order ASC, id ASC
        """,
        (user_id, editing_type_id or -1),
    ).fetchall()

    options: List[Dict[str, Any]] = []
    for lt in types:
        mode = lt["quota_mode"]
        if mode == "fixed":
            quotas = conn.execute(
                """
                SELECT * FROM leave_quotas
                WHERE user_id = ? AND type_id = ?
                ORDER BY valid_from DESC, id DESC
                """,
                (user_id, lt["id"]),
            ).fetchall()
            for q in quotas:
                stats = compute_fixed_quota_stats(conn, q, today)
                if stats["phase"] == "expired" and q["id"] != editing_quota_id:
                    continue
                avail_text = f"剩 {fmt_days(stats['available_days'])} 天" if stats["available_days"] is not None else "不限天数"
                split_text = (
                    f"剩 {stats['splits_remaining']}/{q['max_splits']} 次"
                    if q["max_splits"] is not None
                    else "不限次数"
                )
                phase_tag = " · 延期中" if stats["phase"] == "extended" else ""
                options.append(
                    {
                        "key": f"q:{q['id']}",
                        "type_id": lt["id"],
                        "quota_id": q["id"],
                        "quota_mode": "fixed",
                        "label": f"{lt['name']}（{q['period_label']}）",
                        "sub_label": f"{avail_text} · {split_text}{phase_tag}",
                        "color": lt["color"],
                        "min_unit": float(lt["min_unit"]),
                        "count_mode": lt["count_mode"],
                        "valid_from": q["valid_from"],
                        "valid_to": q["valid_to"],
                        "extend_to": q["extend_to"],
                        "effective_end": stats["effective_end"],
                        "available_days": stats["available_days"],
                        "max_splits": q["max_splits"],
                        "splits_remaining": stats["splits_remaining"],
                    }
                )
        elif mode == "accrual":
            stats = compute_accrual_type_stats(conn, user_id, lt, today)
            options.append(
                {
                    "key": f"t:{lt['id']}",
                    "type_id": lt["id"],
                    "quota_id": None,
                    "quota_mode": "accrual",
                    "label": lt["name"],
                    "sub_label": f"可用 {fmt_days(stats['available_days'])} 天 · 优先扣先到期",
                    "color": lt["color"],
                    "min_unit": float(lt["min_unit"]),
                    "count_mode": lt["count_mode"],
                    "valid_from": None,
                    "valid_to": None,
                    "extend_to": None,
                    "effective_end": None,
                    "available_days": stats["available_days"],
                    "max_splits": None,
                    "splits_remaining": None,
                }
            )
        elif mode == "unlimited":
            options.append(
                {
                    "key": f"t:{lt['id']}",
                    "type_id": lt["id"],
                    "quota_id": None,
                    "quota_mode": "unlimited",
                    "label": lt["name"],
                    "sub_label": "不限天数与次数 · 随请随记",
                    "color": lt["color"],
                    "min_unit": float(lt["min_unit"]),
                    "count_mode": lt["count_mode"],
                    "valid_from": None,
                    "valid_to": None,
                    "extend_to": None,
                    "effective_end": None,
                    "available_days": None,
                    "max_splits": None,
                    "splits_remaining": None,
                }
            )
    return options


@router.get("/records", response_class=HTMLResponse)
def records_list_page(
    request: Request,
    year: str = "",
    type_id: str = "",
    status: str = "all",
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    today = date.today().isoformat()

    params: List[Any] = [user["id"]]
    where = ["r.user_id = ?"]
    if year and year.isdigit():
        where.append("(r.start_date LIKE ? OR r.end_date LIKE ?)")
        params.extend([f"{year}-%", f"{year}-%"])
    if type_id and type_id.isdigit():
        where.append("r.type_id = ?")
        params.append(int(type_id))

    rows = conn.execute(
        f"""
        SELECT r.*,
               COALESCE(NULLIF(r.custom_name, ''), t.name) AS type_name,
               COALESCE(NULLIF(r.custom_color, ''), t.color) AS type_color,
               t.quota_mode,
               t.is_other_bucket,
               q.period_label
        FROM leave_records r
        JOIN leave_types t ON t.id = r.type_id
        LEFT JOIN leave_quotas q ON q.id = r.quota_id
        WHERE {' AND '.join(where)}
        ORDER BY r.start_date DESC, r.id DESC
        """,
        params,
    ).fetchall()

    records: List[Dict[str, Any]] = []
    for r in rows:
        disp = record_display_status(r["status"], r["start_date"], r["end_date"], today)
        if status != "all" and disp != status:
            continue
        days = conn.execute(
            "SELECT leave_date, period, day_value FROM leave_record_days WHERE record_id = ? ORDER BY leave_date ASC",
            (r["id"],),
        ).fetchall()
        span_days = (date.fromisoformat(r["end_date"]) - date.fromisoformat(r["start_date"])).days + 1
        excluded_count = max(0, span_days - len(days))
        item = dict(r)
        item["display_status"] = disp
        item["days"] = [dict(d) for d in days]
        item["excluded_count"] = excluded_count
        records.append(item)

    types = conn.execute(
        """
        SELECT id, CASE WHEN is_other_bucket = 1 THEN '其他假' ELSE name END AS name
        FROM leave_types
        WHERE user_id = ?
        ORDER BY is_other_bucket ASC, sort_order ASC, id ASC
        """,
        (user["id"],),
    ).fetchall()
    year_rows = conn.execute(
        "SELECT DISTINCT substr(start_date, 1, 4) AS y FROM leave_records WHERE user_id = ?",
        (user["id"],),
    ).fetchall()
    cur_year = date.today().year
    years = sorted({cur_year, *[int(r["y"]) for r in year_rows if r["y"] and r["y"].isdigit()]}, reverse=True)

    return templates.TemplateResponse(
        request,
        "records.html",
        {
            "user": user,
            "page_title": "休假记录",
            "active_nav": "records",
            "records": records,
            "types": [dict(t) for t in types],
            "years": years,
            "filter_year": year,
            "filter_type_id": type_id,
            "filter_status": status,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.get("/records/new", response_class=HTMLResponse)
def record_new_page(
    request: Request,
    type_id: Optional[int] = None,
    quota_id: Optional[int] = None,
    date_str: str = "",
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    options = _build_record_options(conn, user["id"])

    initial_key = ""
    if quota_id:
        initial_key = f"q:{quota_id}"
    elif type_id:
        for opt in options:
            if opt["type_id"] == type_id:
                initial_key = opt["key"]
                break
    if not initial_key and options:
        initial_key = options[0]["key"]

    init_date = request.query_params.get("date", "") or date_str
    initial_days: List[Dict[str, str]] = []
    init_year = date.today().year
    init_month = date.today().month
    if init_date:
        try:
            d = date.fromisoformat(init_date)
            init_year, init_month = d.year, d.month
            initial_days = [{"date": d.isoformat(), "period": "FULL"}]
        except ValueError:
            pass

    return templates.TemplateResponse(
        request,
        "record_form.html",
        {
            "user": user,
            "page_title": "休假登记",
            "active_nav": "records",
            "is_edit": False,
            "is_other_record": False,
            "record": None,
            "options": options,
            "options_json": json.dumps(options, ensure_ascii=False),
            "initial_key": initial_key,
            "initial_days_json": json.dumps(initial_days, ensure_ascii=False),
            "init_year": init_year,
            "init_month": init_month,
            "submit_url": "/records",
        },
    )


@router.get("/records/{record_id}/edit", response_class=HTMLResponse)
def record_edit_page(
    request: Request,
    record_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    rec = conn.execute(
        """
        SELECT r.*, t.is_other_bucket
        FROM leave_records r
        JOIN leave_types t ON t.id = r.type_id
        WHERE r.id = ? AND r.user_id = ?
        """,
        (record_id, user["id"]),
    ).fetchone()
    if rec is None:
        return RedirectResponse(f"/records?err={quote('休假记录不存在')}", status_code=303)

    is_other_record = bool(rec["is_other_bucket"] == 1 or rec["custom_name"])
    options = _build_record_options(
        conn, user["id"], editing_quota_id=rec["quota_id"], editing_type_id=rec["type_id"]
    )
    initial_key = f"q:{rec['quota_id']}" if rec["quota_id"] else f"t:{rec['type_id']}"
    day_rows = conn.execute(
        "SELECT leave_date, period FROM leave_record_days WHERE record_id = ? ORDER BY leave_date ASC",
        (record_id,),
    ).fetchall()
    initial_days = [{"date": r["leave_date"], "period": r["period"]} for r in day_rows]
    d0 = date.fromisoformat(rec["start_date"])

    return templates.TemplateResponse(
        request,
        "record_form.html",
        {
            "user": user,
            "page_title": "编辑休假",
            "active_nav": "records",
            "is_edit": True,
            "is_other_record": is_other_record,
            "record": dict(rec),
            "options": options,
            "options_json": json.dumps(options, ensure_ascii=False),
            "initial_key": initial_key,
            "initial_days_json": json.dumps(initial_days, ensure_ascii=False),
            "init_year": d0.year,
            "init_month": d0.month,
            "submit_url": f"/records/{record_id}",
        },
    )


@router.get("/api/calendar-picker-data", response_class=JSONResponse)
def calendar_picker_data_api(
    request: Request,
    year: int,
    month: int,
    exclude_record_id: Optional[int] = None,
    conn: sqlite3.Connection = Depends(get_db),
):
    """为内嵌交互日历选择器提供指定月份的法定节假日/补班日和用户已占用休假时段。"""
    user = require_user(request, conn)
    if month < 1 or month > 12 or year < 2000 or year > 2100:
        return JSONResponse({"error": "无效年月"}, status_code=400)

    last_day = calendar.monthrange(year, month)[1]
    start_iso = f"{year:04d}-{month:02d}-01"
    end_iso = f"{year:04d}-{month:02d}-{last_day:02d}"

    holidays = get_holiday_map(conn, start_iso, end_iso)

    params: List[Any] = [user["id"], start_iso, end_iso]
    sql = """
        SELECT d.leave_date, d.period, COALESCE(NULLIF(r.custom_name, ''), t.name) AS type_name
        FROM leave_record_days d
        JOIN leave_records r ON r.id = d.record_id
        JOIN leave_types t ON t.id = r.type_id
        WHERE d.user_id = ? AND r.status = 'active'
          AND d.leave_date >= ? AND d.leave_date <= ?
    """
    if exclude_record_id is not None:
        sql += " AND r.id != ?"
        params.append(exclude_record_id)

    occ_rows = conn.execute(sql, params).fetchall()
    occupied: Dict[str, List[Dict[str, str]]] = {}
    for r in occ_rows:
        occupied.setdefault(r["leave_date"], []).append(
            {"period": r["period"], "type_name": r["type_name"]}
        )

    return JSONResponse(
        {
            "year": year,
            "month": month,
            "days_in_month": last_day,
            "first_weekday": date(year, month, 1).weekday(),  # 0=Mon..6=Sun
            "holidays": holidays,
            "occupied": occupied,
        }
    )


@router.post("/records/other", response_class=JSONResponse)
async def record_create_other_submit(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    """随请随记「其他假」快捷录入（婚假、产假、丧假等一次性假期，不建复杂规则、不计拆分）。"""
    user = require_user(request, conn)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "请求数据格式错误。"}, status_code=400)

    clean_name = str(payload.get("custom_name", "")).strip()
    if not clean_name:
        return JSONResponse({"ok": False, "error": "请填写假期名称（如：婚假、产假）。"}, status_code=400)
    if len(clean_name) > 32:
        return JSONResponse({"ok": False, "error": "假期名称不能超过 32 个字符。"}, status_code=400)

    clean_color = str(payload.get("custom_color", "#7C3AED")).strip() or "#7C3AED"
    raw_days = payload.get("days") or []
    selected_days = [(str(d.get("date", "")), str(d.get("period", "FULL"))) for d in raw_days]
    remark = str(payload.get("remark", ""))

    bucket = get_or_create_other_bucket_type(conn, user["id"])
    try:
        saved_id = validate_and_save_record(
            conn,
            user_id=user["id"],
            type_id=int(bucket["id"]),
            quota_id=None,
            selected_days=selected_days,
            counts_split=0,
            remark=remark,
            confirm_last_split=True,
            editing_record_id=None,
            custom_name=clean_name,
            custom_color=clean_color,
        )
    except LeaveValidationError as err:
        return JSONResponse({"ok": False, "error": str(err)}, status_code=400)

    return JSONResponse(
        {
            "ok": True,
            "record_id": saved_id,
            "redirect": f"/?msg={quote(f'已保存「{clean_name}」休假记录')}",
        }
    )


@router.post("/records", response_class=JSONResponse)
async def record_create_submit(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    return await _handle_record_save(request, conn, user["id"], editing_record_id=None)


@router.post("/records/{record_id}", response_class=JSONResponse)
async def record_update_submit(
    request: Request,
    record_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    return await _handle_record_save(request, conn, user["id"], editing_record_id=record_id)


async def _handle_record_save(
    request: Request,
    conn: sqlite3.Connection,
    user_id: int,
    editing_record_id: Optional[int],
) -> JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "请求数据格式错误。"}, status_code=400)

    try:
        type_id = int(payload.get("type_id"))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "请选择假期类型。"}, status_code=400)

    raw_qid = payload.get("quota_id")
    quota_id = int(raw_qid) if raw_qid not in (None, "", 0) else None
    raw_days = payload.get("days") or []
    selected_days = [(str(d.get("date", "")), str(d.get("period", "FULL"))) for d in raw_days]
    counts_split = 1 if payload.get("counts_split", True) else 0
    remark = str(payload.get("remark", ""))
    custom_name = str(payload.get("custom_name", "")).strip()
    custom_color = str(payload.get("custom_color", "")).strip()
    confirm_last_split = bool(payload.get("confirm_last_split", False))

    try:
        saved_id = validate_and_save_record(
            conn,
            user_id=user_id,
            type_id=type_id,
            quota_id=quota_id,
            selected_days=selected_days,
            counts_split=counts_split,
            remark=remark,
            confirm_last_split=confirm_last_split,
            editing_record_id=editing_record_id,
            custom_name=custom_name,
            custom_color=custom_color,
        )
    except LastSplitConfirmNeeded as warn:
        return JSONResponse({"ok": False, "needs_confirm": True, "warning": warn.message})
    except LeaveValidationError as err:
        return JSONResponse({"ok": False, "error": str(err)}, status_code=400)

    msg = "休假记录已更新" if editing_record_id else "休假记录已保存"
    return JSONResponse({"ok": True, "record_id": saved_id, "redirect": f"/?msg={quote(msg)}"})


@router.post("/records/{record_id}/cancel")
def record_cancel(
    request: Request,
    record_id: int,
    next_url: str = Form("/records"),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    target = next_url if next_url.startswith("/") and not next_url.startswith("//") else "/records"
    sep = "&" if "?" in target else "?"
    rec = conn.execute(
        """
        SELECT r.id, r.type_id, t.quota_mode
        FROM leave_records r
        JOIN leave_types t ON t.id = r.type_id
        WHERE r.id = ? AND r.user_id = ?
        """,
        (record_id, user["id"]),
    ).fetchone()
    if rec is None:
        return RedirectResponse(f"{target}{sep}err={quote('记录不存在')}", status_code=303)

    conn.execute(
        "UPDATE leave_records SET status = 'cancelled', updated_at = datetime('now', 'localtime') WHERE id = ?",
        (record_id,),
    )
    conn.execute("DELETE FROM leave_record_allocations WHERE record_id = ?", (record_id,))
    if rec["quota_mode"] == "accrual":
        recalculate_accrual_allocations(conn, user["id"], rec["type_id"])

    return RedirectResponse(f"{target}{sep}msg={quote('已取消本次休假，额度与次数已释放')}", status_code=303)


@router.post("/records/{record_id}/delete")
def record_delete(
    request: Request,
    record_id: int,
    next_url: str = Form("/records"),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    target = next_url if next_url.startswith("/") and not next_url.startswith("//") else "/records"
    sep = "&" if "?" in target else "?"
    rec = conn.execute(
        "SELECT id, status FROM leave_records WHERE id = ? AND user_id = ?",
        (record_id, user["id"]),
    ).fetchone()
    if rec is None:
        return RedirectResponse(f"{target}{sep}err={quote('记录不存在')}", status_code=303)
    if rec["status"] != "cancelled":
        return RedirectResponse(f"{target}{sep}err={quote('请先取消休假后再彻底删除')}", status_code=303)

    conn.execute("DELETE FROM leave_records WHERE id = ? AND user_id = ?", (record_id, user["id"]))
    return RedirectResponse(f"{target}{sep}msg={quote('已彻底删除该记录')}", status_code=303)
