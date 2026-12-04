from __future__ import annotations

import sqlite3
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.deps import get_db, require_user, templates
from app.services.leave_engine import (
    LeaveValidationError,
    add_months,
    build_dashboard_data,
    compute_accrual_type_stats,
    compute_fixed_quota_stats,
    recalculate_accrual_allocations,
    record_display_status,
)
from app.services.templates_seed import import_starter_templates

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    filter: str = "active",
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    data = build_dashboard_data(conn, user["id"], filter_mode=filter)
    show_onboarding = (not data["has_any_type"]) and (user["onboarding_dismissed"] == 0)

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "user": user,
            "page_title": "假期总览",
            "active_nav": "dashboard",
            "filter_mode": filter,
            "show_onboarding": show_onboarding,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
            **data,
        },
    )


@router.post("/onboarding/import")
def onboarding_import(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    created = import_starter_templates(conn, user["id"])
    msg = f"已导入 {created} 项基础假期模板（年假、病假、事假），可随时在设置中微调。" if created else "基础模板已存在。"
    return RedirectResponse(f"/?msg={quote(msg)}", status_code=303)


@router.post("/onboarding/dismiss")
def onboarding_dismiss(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    conn.execute("UPDATE users SET onboarding_dismissed = 1 WHERE id = ?", (user["id"],))
    return RedirectResponse("/", status_code=303)


@router.get("/quotas/{quota_id}", response_class=HTMLResponse)
def quota_detail_page(
    request: Request,
    quota_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    quota = conn.execute(
        """
        SELECT q.*, t.name AS type_name, t.color AS type_color, t.min_unit, t.count_mode, t.quota_mode
        FROM leave_quotas q
        JOIN leave_types t ON t.id = q.type_id
        WHERE q.id = ? AND q.user_id = ?
        """,
        (quota_id, user["id"]),
    ).fetchone()
    if quota is None:
        return RedirectResponse(f"/?err={quote('未找到该假期额度')}", status_code=303)

    if quota["quota_mode"] == "accrual":
        return RedirectResponse(f"/accrual/{quota['type_id']}", status_code=303)

    today = date.today().isoformat()
    stats = compute_fixed_quota_stats(conn, quota, today)
    recs = conn.execute(
        """
        SELECT r.*,
               (SELECT COUNT(*) FROM leave_record_days d WHERE d.record_id = r.id) AS actual_day_count
        FROM leave_records r
        WHERE r.quota_id = ? AND r.user_id = ?
        ORDER BY r.start_date DESC, r.id DESC
        """,
        (quota_id, user["id"]),
    ).fetchall()

    record_list = []
    for r in recs:
        item = dict(r)
        span_days = (date.fromisoformat(r["end_date"]) - date.fromisoformat(r["start_date"])).days + 1
        item["excluded_count"] = max(0, span_days - int(r["actual_day_count"]))
        item["display_status"] = record_display_status(r["status"], r["start_date"], r["end_date"], today)
        record_list.append(item)

    return templates.TemplateResponse(
        request,
        "quota_detail.html",
        {
            "user": user,
            "page_title": f"{quota['type_name']} · {quota['period_label']}",
            "active_nav": "dashboard",
            "quota": dict(quota),
            "stats": stats,
            "records": record_list,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.get("/accrual/{type_id}", response_class=HTMLResponse)
def accrual_detail_page(
    request: Request,
    type_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    lt = conn.execute(
        "SELECT * FROM leave_types WHERE id = ? AND user_id = ? AND quota_mode = 'accrual'",
        (type_id, user["id"]),
    ).fetchone()
    if lt is None:
        return RedirectResponse(f"/?err={quote('未找到该补休假期类型')}", status_code=303)

    today = date.today().isoformat()
    stats = compute_accrual_type_stats(conn, user["id"], lt, today)

    default_valid_to = ""
    if lt["default_valid_months"]:
        default_valid_to = add_months(date.today(), int(lt["default_valid_months"])).isoformat()

    recs = conn.execute(
        """
        SELECT r.*,
               (SELECT COUNT(*) FROM leave_record_days d WHERE d.record_id = r.id) AS actual_day_count
        FROM leave_records r
        WHERE r.user_id = ? AND r.type_id = ?
        ORDER BY r.start_date DESC, r.id DESC
        LIMIT 30
        """,
        (user["id"], type_id),
    ).fetchall()
    record_list = []
    for r in recs:
        item = dict(r)
        span_days = (date.fromisoformat(r["end_date"]) - date.fromisoformat(r["start_date"])).days + 1
        item["excluded_count"] = max(0, span_days - int(r["actual_day_count"]))
        item["display_status"] = record_display_status(r["status"], r["start_date"], r["end_date"], today)
        record_list.append(item)

    return templates.TemplateResponse(
        request,
        "accrual_detail.html",
        {
            "user": user,
            "page_title": f"{lt['name']}明细",
            "active_nav": "dashboard",
            "leave_type": dict(lt),
            "stats": stats,
            "records": record_list,
            "today": today,
            "default_valid_to": default_valid_to,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.post("/accrual/{type_id}/add")
def accrual_add_batch(
    request: Request,
    type_id: int,
    total_days: str = Form(...),
    valid_from: str = Form(...),
    valid_to: str = Form(""),
    note: str = Form(""),
    next_url: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    lt = conn.execute(
        "SELECT * FROM leave_types WHERE id = ? AND user_id = ? AND quota_mode = 'accrual'",
        (type_id, user["id"]),
    ).fetchone()
    fallback = next_url if next_url.startswith("/") else f"/accrual/{type_id}"
    if lt is None:
        return RedirectResponse(f"/?err={quote('未找到该补休假期类型')}", status_code=303)

    try:
        days_val = round(float(total_days), 1)
        if days_val <= 0 or (days_val * 2) % 1 != 0:
            raise ValueError("天数须为大于 0 且为 0.5 的整数倍")
        earned_date = date.fromisoformat(valid_from.strip())
    except ValueError as exc:
        return RedirectResponse(f"{fallback}?err={quote(f'参数错误：{exc}')}", status_code=303)

    v_to_str = valid_to.strip() or None
    if v_to_str:
        try:
            exp_date = date.fromisoformat(v_to_str)
            if exp_date < earned_date:
                return RedirectResponse(f"{fallback}?err={quote('失效日期不能早于获得日')}", status_code=303)
        except ValueError:
            return RedirectResponse(f"{fallback}?err={quote('失效日期格式无效')}", status_code=303)

    label = f"获得于 {earned_date.isoformat()}"
    conn.execute(
        """
        INSERT INTO leave_quotas (
            user_id, type_id, period_label, total_days, max_splits,
            valid_from, valid_to, note
        )
        VALUES (?, ?, ?, ?, NULL, ?, ?, ?)
        """,
        (user["id"], type_id, label, days_val, earned_date.isoformat(), v_to_str, note.strip()),
    )
    try:
        recalculate_accrual_allocations(conn, user["id"], type_id)
    except LeaveValidationError:
        pass

    type_name = lt["name"]
    return RedirectResponse(f"{fallback}?msg={quote(f'已新增 {type_name} {total_days} 天')}", status_code=303)


@router.post("/accrual/{type_id}/batches/{quota_id}/delete")
def accrual_delete_batch(
    request: Request,
    type_id: int,
    quota_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    batch = conn.execute(
        "SELECT id FROM leave_quotas WHERE id = ? AND user_id = ? AND type_id = ?",
        (quota_id, user["id"], type_id),
    ).fetchone()
    if batch is None:
        return RedirectResponse(f"/accrual/{type_id}?err={quote('未找到该补休批次')}", status_code=303)

    # 先检查删除后是否仍满足现有补休记录的 FIFO 扣减
    conn.execute("DELETE FROM leave_record_allocations WHERE quota_id = ?", (quota_id,))
    conn.execute("DELETE FROM leave_quotas WHERE id = ? AND user_id = ?", (quota_id, user["id"]))
    try:
        recalculate_accrual_allocations(conn, user["id"], type_id)
    except LeaveValidationError as exc:
        conn.rollback()
        return RedirectResponse(
            f"/accrual/{type_id}?err={quote(f'无法删除该批次：{exc}')}", status_code=303
        )

    return RedirectResponse(f"/accrual/{type_id}?msg={quote('已删除该笔补休记录')}", status_code=303)
