from __future__ import annotations

import csv
import io
import json
import sqlite3
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse

from app.deps import get_db, require_user, templates
from app.security import hash_password, verify_password
from app.services.backup_service import (
    MAX_IMPORT_BYTES,
    BackupImportError,
    export_user_sqlite,
    import_user_sqlite,
)
from app.services.holidays import sync_year_holidays
from app.services.leave_engine import (
    CYCLE_LABELS,
    STATUS_LABELS,
    add_months,
    compute_cycle_bounds,
    fmt_days,
    record_display_status,
)

router = APIRouter(prefix="/settings")


def _parse_opt_float(val: str) -> Optional[float]:
    s = (val or "").strip()
    if not s:
        return None
    v = round(float(s), 1)
    if v <= 0:
        raise ValueError("天数须大于 0")
    return v


def _parse_opt_int(val: str) -> Optional[int]:
    s = (val or "").strip()
    if not s:
        return None
    v = int(s)
    if v <= 0:
        raise ValueError("数值须为正整数")
    return v


def _parse_opt_nonneg_int(val: str) -> Optional[int]:
    s = (val or "").strip()
    if not s:
        return None
    v = int(s)
    if v < 0 or v > 365:
        raise ValueError("提醒天数须为 0-365 的整数")
    return v


# -------------------- 1. 假期类型管理 --------------------

@router.get("/types", response_class=HTMLResponse)
def settings_types_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    types = conn.execute(
        """
        SELECT t.*,
               (SELECT COUNT(*) FROM leave_quotas q WHERE q.type_id = t.id) AS quota_count,
               (SELECT COUNT(*) FROM leave_records r WHERE r.type_id = t.id AND r.status = 'active') AS record_count,
               (SELECT COUNT(*) FROM leave_records r WHERE r.type_id = t.id) AS total_record_count
        FROM leave_types t
        WHERE t.user_id = ? AND t.is_other_bucket = 0
        ORDER BY t.is_archived ASC, t.sort_order ASC, t.id ASC
        """,
        (user["id"],),
    ).fetchall()

    return templates.TemplateResponse(
        request,
        "settings/types.html",
        {
            "user": user,
            "page_title": "假期类型设置",
            "active_nav": "settings_types",
            "types": [dict(t) for t in types],
            "cycle_labels": CYCLE_LABELS,
            "cur_year": date.today().year,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.post("/types")
def settings_create_type(
    request: Request,
    name: str = Form(...),
    color: str = Form("#2563EB"),
    quota_mode: str = Form("fixed"),
    min_unit: str = Form("1.0"),
    count_mode: str = Form("workday"),
    default_days: str = Form(""),
    default_max_splits: str = Form(""),
    default_extend_months: str = Form(""),
    default_extend_max_days: str = Form(""),
    default_valid_months: str = Form(""),
    max_balance_warning: str = Form(""),
    fixed_remind_days: str = Form(""),
    accrual_remind_days: str = Form(""),
    remind_days_before: str = Form(""),
    cycle_type: str = Form("year"),
    auto_renew: str = Form(""),
    description: str = Form(""),
    create_current_quota: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    clean_name = name.strip()
    if not clean_name:
        return RedirectResponse(f"/settings/types?err={quote('假期名称不能为空')}", status_code=303)

    if quota_mode not in ("fixed", "accrual", "unlimited"):
        quota_mode = "fixed"
    unit_val = 0.5 if float(min_unit) == 0.5 else 1.0
    if count_mode not in ("workday", "calendar_day"):
        count_mode = "workday"
    clean_cycle = cycle_type if cycle_type in ("month", "quarter", "year") else "year"
    auto_renew_val = 1 if (quota_mode == "fixed" and auto_renew == "1") else 0

    try:
        d_days = _parse_opt_float(default_days) if quota_mode == "fixed" else None
        d_splits = _parse_opt_int(default_max_splits) if quota_mode == "fixed" else None
        d_ext_m = _parse_opt_int(default_extend_months) if quota_mode == "fixed" else None
        d_ext_max = _parse_opt_float(default_extend_max_days) if quota_mode == "fixed" else None
        d_val_m = _parse_opt_int(default_valid_months) if quota_mode == "accrual" else None
        max_warn = _parse_opt_float(max_balance_warning) if quota_mode == "accrual" else None
        if quota_mode == "fixed":
            remind_days = _parse_opt_nonneg_int(fixed_remind_days or remind_days_before)
        elif quota_mode == "accrual":
            remind_days = _parse_opt_nonneg_int(accrual_remind_days or remind_days_before)
        else:
            remind_days = None
    except ValueError as exc:
        return RedirectResponse(f"/settings/types?err={quote(f'参数格式错误：{exc}')}", status_code=303)

    exists = conn.execute(
        "SELECT 1 FROM leave_types WHERE user_id = ? AND name = ?", (user["id"], clean_name)
    ).fetchone()
    if exists:
        return RedirectResponse(f"/settings/types?err={quote(f'假期类型「{clean_name}」已存在')}", status_code=303)

    cur = conn.execute(
        """
        INSERT INTO leave_types (
            user_id, name, color, quota_mode, min_unit, count_mode,
            default_days, default_max_splits, default_extend_months, default_extend_max_days,
            default_valid_months, max_balance_warning, remind_days_before,
            cycle_type, auto_renew, description
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user["id"],
            clean_name,
            color.strip() or "#2563EB",
            quota_mode,
            unit_val,
            count_mode,
            d_days,
            d_splits,
            d_ext_m,
            d_ext_max,
            d_val_m,
            max_warn,
            remind_days,
            clean_cycle,
            auto_renew_val,
            description.strip(),
        ),
    )
    new_type_id = int(cur.lastrowid)
    conn.execute("UPDATE users SET onboarding_dismissed = 1 WHERE id = ?", (user["id"],))

    # 快捷体验：创建固定假期类型时勾选同时生成当前周期额度（按月/季/年计算边界）
    if quota_mode == "fixed" and create_current_quota == "1":
        p_label, v_from, v_to = compute_cycle_bounds(date.today(), clean_cycle)
        ext_to = add_months(date.fromisoformat(v_to), d_ext_m).isoformat() if d_ext_m else None
        conn.execute(
            """
            INSERT INTO leave_quotas (
                user_id, type_id, period_label, total_days, max_splits,
                valid_from, valid_to, extend_to, extend_max_days, note
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '')
            """,
            (
                user["id"],
                new_type_id,
                p_label,
                d_days,
                d_splits,
                v_from,
                v_to,
                ext_to,
                d_ext_max if ext_to else None,
            ),
        )

    return RedirectResponse(f"/settings/types?msg={quote(f'已新建假期类型「{clean_name}」')}", status_code=303)


@router.post("/types/{type_id}/update")
def settings_update_type(
    request: Request,
    type_id: int,
    name: str = Form(...),
    color: str = Form("#2563EB"),
    quota_mode: str = Form("fixed"),
    min_unit: str = Form("1.0"),
    count_mode: str = Form("workday"),
    default_days: str = Form(""),
    default_max_splits: str = Form(""),
    default_extend_months: str = Form(""),
    default_extend_max_days: str = Form(""),
    default_valid_months: str = Form(""),
    max_balance_warning: str = Form(""),
    remind_days_before: str = Form(""),
    cycle_type: str = Form("year"),
    auto_renew: str = Form(""),
    description: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    existing = conn.execute(
        "SELECT * FROM leave_types WHERE id = ? AND user_id = ?", (type_id, user["id"])
    ).fetchone()
    if existing is None:
        return RedirectResponse(f"/settings/types?err={quote('假期类型不存在')}", status_code=303)

    clean_name = name.strip()
    if not clean_name:
        return RedirectResponse(f"/settings/types?err={quote('假期名称不能为空')}", status_code=303)

    if quota_mode not in ("fixed", "accrual", "unlimited"):
        quota_mode = existing["quota_mode"]
    unit_val = 0.5 if float(min_unit) == 0.5 else 1.0
    if count_mode not in ("workday", "calendar_day"):
        count_mode = "workday"
    clean_cycle = cycle_type if cycle_type in ("month", "quarter", "year") else "year"
    auto_renew_val = 1 if (quota_mode == "fixed" and auto_renew == "1") else 0

    try:
        d_days = _parse_opt_float(default_days) if quota_mode == "fixed" else None
        d_splits = _parse_opt_int(default_max_splits) if quota_mode == "fixed" else None
        d_ext_m = _parse_opt_int(default_extend_months) if quota_mode == "fixed" else None
        d_ext_max = _parse_opt_float(default_extend_max_days) if quota_mode == "fixed" else None
        d_val_m = _parse_opt_int(default_valid_months) if quota_mode == "accrual" else None
        max_warn = _parse_opt_float(max_balance_warning) if quota_mode == "accrual" else None
        remind_days = _parse_opt_nonneg_int(remind_days_before) if quota_mode in ("fixed", "accrual") else None
    except ValueError as exc:
        return RedirectResponse(f"/settings/types?err={quote(f'参数格式错误：{exc}')}", status_code=303)

    dup = conn.execute(
        "SELECT 1 FROM leave_types WHERE user_id = ? AND name = ? AND id != ?",
        (user["id"], clean_name, type_id),
    ).fetchone()
    if dup:
        return RedirectResponse(f"/settings/types?err={quote(f'假期名称「{clean_name}」重复')}", status_code=303)

    conn.execute(
        """
        UPDATE leave_types
        SET name = ?, color = ?, quota_mode = ?, min_unit = ?, count_mode = ?,
            default_days = ?, default_max_splits = ?, default_extend_months = ?,
            default_extend_max_days = ?, default_valid_months = ?, max_balance_warning = ?,
            remind_days_before = ?, cycle_type = ?, auto_renew = ?, description = ?
        WHERE id = ? AND user_id = ?
        """,
        (
            clean_name,
            color.strip() or "#2563EB",
            quota_mode,
            unit_val,
            count_mode,
            d_days,
            d_splits,
            d_ext_m,
            d_ext_max,
            d_val_m,
            max_warn,
            remind_days,
            clean_cycle,
            auto_renew_val,
            description.strip(),
            type_id,
            user["id"],
        ),
    )
    return RedirectResponse(f"/settings/types?msg={quote(f'已更新「{clean_name}」设置')}", status_code=303)


@router.post("/types/{type_id}/toggle-archive")
def settings_toggle_archive_type(
    request: Request,
    type_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    lt = conn.execute(
        "SELECT id, name, is_archived FROM leave_types WHERE id = ? AND user_id = ?",
        (type_id, user["id"]),
    ).fetchone()
    if lt is None:
        return RedirectResponse(f"/settings/types?err={quote('假期类型不存在')}", status_code=303)
    new_val = 0 if lt["is_archived"] == 1 else 1
    conn.execute("UPDATE leave_types SET is_archived = ? WHERE id = ?", (new_val, type_id))
    action = "已停用（保留历史记录）" if new_val == 1 else "已重新启用"
    type_name = lt["name"]
    return RedirectResponse(f"/settings/types?msg={quote(f'「{type_name}」{action}')}", status_code=303)


@router.post("/types/{type_id}/delete")
def settings_delete_type(
    request: Request,
    type_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    lt = conn.execute(
        "SELECT id, name FROM leave_types WHERE id = ? AND user_id = ? AND is_other_bucket = 0",
        (type_id, user["id"]),
    ).fetchone()
    if lt is None:
        return RedirectResponse(f"/settings/types?err={quote('假期类型不存在')}", status_code=303)

    rec_cnt = conn.execute(
        "SELECT COUNT(*) FROM leave_records WHERE type_id = ? AND user_id = ?",
        (type_id, user["id"]),
    ).fetchone()[0]
    type_name = lt["name"]
    if rec_cnt > 0:
        return RedirectResponse(
            f"/settings/types?err={quote(f'「{type_name}」已关联 {rec_cnt} 条休假记录，请先取消并彻底删除关联记录后再删除，或点“停用”保留历史')}",
            status_code=303,
        )

    # 无休假记录时，自动连带清理该类型下未使用的周期额度/补休批次，再删除假期类型
    conn.execute("DELETE FROM leave_quotas WHERE type_id = ? AND user_id = ?", (type_id, user["id"]))
    conn.execute("DELETE FROM leave_types WHERE id = ? AND user_id = ?", (type_id, user["id"]))
    return RedirectResponse(f"/settings/types?msg={quote(f'已删除假期类型「{type_name}」')}", status_code=303)


# -------------------- 2. 周期额度管理 --------------------

@router.get("/quotas", response_class=HTMLResponse)
def settings_quotas_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    fixed_types = conn.execute(
        """
        SELECT * FROM leave_types
        WHERE user_id = ? AND quota_mode = 'fixed' AND is_archived = 0
        ORDER BY sort_order ASC, id ASC
        """,
        (user["id"],),
    ).fetchall()
    quotas = conn.execute(
        """
        SELECT q.*, t.name AS type_name, t.color AS type_color, t.quota_mode
        FROM leave_quotas q
        JOIN leave_types t ON t.id = q.type_id
        WHERE q.user_id = ? AND t.quota_mode = 'fixed'
        ORDER BY q.valid_from DESC, q.id DESC
        """,
        (user["id"],),
    ).fetchall()

    today = date.today()
    cur_year = today.year
    return templates.TemplateResponse(
        request,
        "settings/quotas.html",
        {
            "user": user,
            "page_title": "每期额度管理",
            "active_nav": "settings_quotas",
            "fixed_types": [dict(t) for t in fixed_types],
            "quotas": [dict(q) for q in quotas],
            "cur_year": cur_year,
            "cur_month": today.month,
            "next_year": cur_year + 1,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.post("/quotas")
def settings_create_quota(
    request: Request,
    type_id: int = Form(...),
    period_label: str = Form(...),
    total_days: str = Form(""),
    max_splits: str = Form(""),
    valid_from: str = Form(...),
    valid_to: str = Form(""),
    extend_to: str = Form(""),
    extend_max_days: str = Form(""),
    note: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    lt = conn.execute(
        "SELECT id, name FROM leave_types WHERE id = ? AND user_id = ? AND quota_mode = 'fixed'",
        (type_id, user["id"]),
    ).fetchone()
    if lt is None:
        return RedirectResponse(f"/settings/quotas?err={quote('所选固定假期类型不存在')}", status_code=303)

    try:
        t_days = _parse_opt_float(total_days)
        m_splits = _parse_opt_int(max_splits)
        e_max = _parse_opt_float(extend_max_days)
        vf = date.fromisoformat(valid_from.strip()).isoformat()
        vt = date.fromisoformat(valid_to.strip()).isoformat() if valid_to.strip() else None
        et = date.fromisoformat(extend_to.strip()).isoformat() if extend_to.strip() else None
        if vt and vt < vf:
            raise ValueError("周期截止日期不能早于生效日期")
        if et:
            if not vt:
                raise ValueError("设置延期截止日期前请先填写原周期截止日期")
            if et <= vt:
                raise ValueError("延期截止日期必须晚于原周期截止日期")
        else:
            e_max = None
    except ValueError as exc:
        return RedirectResponse(f"/settings/quotas?err={quote(f'填写有误：{exc}')}", status_code=303)

    conn.execute(
        """
        INSERT INTO leave_quotas (
            user_id, type_id, period_label, total_days, max_splits,
            valid_from, valid_to, extend_to, extend_max_days, note
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user["id"], type_id, period_label.strip() or f"{vf[:4]}年度", t_days, m_splits, vf, vt, et, e_max, note.strip()),
    )
    type_name = lt["name"]
    return RedirectResponse(f"/settings/quotas?msg={quote(f'已新增「{type_name}」周期额度')}", status_code=303)


@router.post("/quotas/{quota_id}/update")
def settings_update_quota(
    request: Request,
    quota_id: int,
    period_label: str = Form(...),
    total_days: str = Form(""),
    max_splits: str = Form(""),
    valid_from: str = Form(...),
    valid_to: str = Form(""),
    extend_to: str = Form(""),
    extend_max_days: str = Form(""),
    remind_days_before: str = Form("__KEEP__"),
    note: str = Form(""),
    next_url: str = Form("/settings/quotas"),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    target = next_url if next_url.startswith("/") else "/settings/quotas"
    existing = conn.execute(
        "SELECT id, type_id FROM leave_quotas WHERE id = ? AND user_id = ?", (quota_id, user["id"])
    ).fetchone()
    if existing is None:
        return RedirectResponse(f"{target}?err={quote('额度不存在')}", status_code=303)

    try:
        t_days = _parse_opt_float(total_days)
        m_splits = _parse_opt_int(max_splits)
        e_max = _parse_opt_float(extend_max_days)
        vf = date.fromisoformat(valid_from.strip()).isoformat()
        vt = date.fromisoformat(valid_to.strip()).isoformat() if valid_to.strip() else None
        et = date.fromisoformat(extend_to.strip()).isoformat() if extend_to.strip() else None
        if vt and vt < vf:
            raise ValueError("周期截止日期不能早于生效日期")
        if et:
            if not vt:
                raise ValueError("设置延期截止日期前请先填写原周期截止日期")
            if et <= vt:
                raise ValueError("延期截止日期必须晚于原周期截止日期")
        else:
            e_max = None
        new_remind = None
        update_remind = remind_days_before != "__KEEP__"
        if update_remind:
            new_remind = _parse_opt_nonneg_int(remind_days_before)
    except ValueError as exc:
        return RedirectResponse(f"{target}?err={quote(f'填写有误：{exc}')}", status_code=303)

    conn.execute(
        """
        UPDATE leave_quotas
        SET period_label = ?, total_days = ?, max_splits = ?, valid_from = ?,
            valid_to = ?, extend_to = ?, extend_max_days = ?, note = ?
        WHERE id = ? AND user_id = ?
        """,
        (period_label.strip(), t_days, m_splits, vf, vt, et, e_max, note.strip(), quota_id, user["id"]),
    )
    if update_remind:
        conn.execute(
            "UPDATE leave_types SET remind_days_before = ? WHERE id = ? AND user_id = ?",
            (new_remind, existing["type_id"], user["id"]),
        )
    return RedirectResponse(f"{target}?msg={quote('周期额度已更新')}", status_code=303)


@router.post("/quotas/{quota_id}/delete")
def settings_delete_quota(
    request: Request,
    quota_id: int,
    next_url: str = Form("/settings/quotas"),
    err_url: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    ok_target = next_url if next_url.startswith("/") and not next_url.startswith("//") else "/settings/quotas"
    fail_target = err_url if err_url.startswith("/") and not err_url.startswith("//") else ok_target
    ok_sep = "&" if "?" in ok_target else "?"
    fail_sep = "&" if "?" in fail_target else "?"

    quota = conn.execute(
        "SELECT id, type_id, period_label FROM leave_quotas WHERE id = ? AND user_id = ?",
        (quota_id, user["id"]),
    ).fetchone()
    if quota is None:
        return RedirectResponse(f"{fail_target}{fail_sep}err={quote('该周期额度不存在')}", status_code=303)

    used_cnt = conn.execute(
        "SELECT COUNT(*) FROM leave_records WHERE quota_id = ? AND user_id = ?",
        (quota_id, user["id"]),
    ).fetchone()[0]
    if used_cnt > 0:
        return RedirectResponse(
            f"{fail_target}{fail_sep}err={quote('该周期已关联休假记录，请先取消并彻底删除关联记录后再删除本期')}",
            status_code=303,
        )

    conn.execute("DELETE FROM leave_quotas WHERE id = ? AND user_id = ?", (quota_id, user["id"]))
    # 若删除的是当前自动续期周期，记录该周期标签避免返回首页时立刻被自动重建（下一周期仍会正常自动生成）
    lt = conn.execute(
        "SELECT id, cycle_type, auto_renew FROM leave_types WHERE id = ? AND user_id = ?",
        (quota["type_id"], user["id"]),
    ).fetchone()
    if lt is not None and lt["auto_renew"] == 1:
        cur_label, _, _ = compute_cycle_bounds(date.today(), lt["cycle_type"] or "year")
        if quota["period_label"] == cur_label:
            conn.execute(
                "UPDATE leave_types SET last_auto_renew_label = ? WHERE id = ?",
                (cur_label, lt["id"]),
            )

    return RedirectResponse(f"{ok_target}{ok_sep}msg={quote('已删除该周期额度')}", status_code=303)


@router.post("/quotas/generate-year")
def settings_generate_year_quotas(
    request: Request,
    target_year: int = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    if target_year < 2020 or target_year > 2100:
        return RedirectResponse(f"/settings/quotas?err={quote('年份无效')}", status_code=303)

    fixed_types = conn.execute(
        """
        SELECT * FROM leave_types
        WHERE user_id = ? AND quota_mode = 'fixed' AND is_archived = 0
        """,
        (user["id"],),
    ).fetchall()

    created = 0
    for lt in fixed_types:
        ctype = lt["cycle_type"] if "cycle_type" in lt.keys() and lt["cycle_type"] else "year"
        if ctype == "month":
            ref_dates = [date(target_year, m, 1) for m in range(1, 13)]
        elif ctype == "quarter":
            ref_dates = [date(target_year, m, 1) for m in (1, 4, 7, 10)]
        else:
            ref_dates = [date(target_year, 1, 1)]

        for rd in ref_dates:
            label, v_from, v_to = compute_cycle_bounds(rd, ctype)
            exists = conn.execute(
                """
                SELECT 1 FROM leave_quotas
                WHERE user_id = ? AND type_id = ?
                  AND (period_label = ? OR (valid_from = ? AND valid_to = ?))
                """,
                (user["id"], lt["id"], label, v_from, v_to),
            ).fetchone()
            if exists:
                continue
            ext_to = (
                add_months(date.fromisoformat(v_to), int(lt["default_extend_months"])).isoformat()
                if lt["default_extend_months"]
                else None
            )
            conn.execute(
                """
                INSERT INTO leave_quotas (
                    user_id, type_id, period_label, total_days, max_splits,
                    valid_from, valid_to, extend_to, extend_max_days, note
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '按类型默认规则一键生成')
                """,
                (
                    user["id"],
                    lt["id"],
                    label,
                    lt["default_days"],
                    lt["default_max_splits"],
                    v_from,
                    v_to,
                    ext_to,
                    lt["default_extend_max_days"] if ext_to else None,
                ),
            )
            created += 1

    return RedirectResponse(
        f"/settings/quotas?msg={quote(f'已为 {target_year} 年生成 {created} 笔固定周期额度')}",
        status_code=303,
    )


# -------------------- 3. 节假日与调休管理 --------------------

@router.get("/holidays", response_class=HTMLResponse)
def settings_holidays_page(
    request: Request,
    year: Optional[int] = None,
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    today = date.today()
    cur_year = year or today.year
    rows = conn.execute(
        "SELECT * FROM calendar_overrides WHERE date LIKE ? ORDER BY date ASC",
        (f"{cur_year:04d}-%",),
    ).fetchall()
    # 提供前后跨年的已配置标记，便于多选日历上直接看到已有「休/班」状态
    near_rows = conn.execute(
        "SELECT date, day_type, name FROM calendar_overrides WHERE date >= ? AND date <= ?",
        (f"{cur_year - 1:04d}-01-01", f"{cur_year + 1:04d}-12-31"),
    ).fetchall()
    overrides_map = {
        r["date"]: {"day_type": r["day_type"], "name": r["name"]} for r in near_rows
    }

    return templates.TemplateResponse(
        request,
        "settings/holidays.html",
        {
            "user": user,
            "page_title": "节假日与调休",
            "active_nav": "settings_holidays",
            "year": cur_year,
            "init_month": today.month if cur_year == today.year else 1,
            "today_iso": today.isoformat(),
            "years": [cur_year - 1, cur_year, cur_year + 1],
            "items": [dict(r) for r in rows],
            "overrides_json": json.dumps(overrides_map, ensure_ascii=False).replace("</", "<\\/"),
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.post("/holidays/sync")
def settings_holidays_sync(
    request: Request,
    year: int = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_user(request, conn)
    count = sync_year_holidays(conn, year)
    msg = f"已同步 {year} 年 {count} 条法定节假日与调休记录" if count else f"暂未找到 {year} 年的内置节假日数据，可手动添加"
    return RedirectResponse(f"/settings/holidays?year={year}&msg={quote(msg)}", status_code=303)


@router.post("/holidays/custom")
def settings_holidays_custom(
    request: Request,
    target_dates: str = Form(""),
    target_date: str = Form(""),
    day_type: str = Form("holiday"),
    name: str = Form(""),
    year: Optional[int] = Form(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_user(request, conn)
    raw_items = []
    if target_dates.strip():
        raw_items.extend(part.strip() for part in target_dates.split(",") if part.strip())
    if target_date.strip():
        raw_items.append(target_date.strip())

    parsed_dates = []
    seen = set()
    for item in raw_items:
        try:
            d = date.fromisoformat(item)
        except ValueError:
            return RedirectResponse(
                f"/settings/holidays?err={quote(f'日期格式错误：{item}')}", status_code=303
            )
        iso = d.isoformat()
        if iso not in seen:
            seen.add(iso)
            parsed_dates.append(d)

    if not parsed_dates:
        fallback_y = year or date.today().year
        return RedirectResponse(
            f"/settings/holidays?year={fallback_y}&err={quote('请先在日历上点选至少一个日期')}",
            status_code=303,
        )

    if day_type not in ("holiday", "workday"):
        day_type = "holiday"
    clean_name = name.strip() or ("自定义放假" if day_type == "holiday" else "自定义补班")

    for d in parsed_dates:
        conn.execute(
            """
            INSERT OR REPLACE INTO calendar_overrides (date, day_type, name, is_custom)
            VALUES (?, ?, ?, 1)
            """,
            (d.isoformat(), day_type, clean_name),
        )

    redirect_year = year or parsed_dates[0].year
    msg = f"已保存 {len(parsed_dates)} 个自定义日期规则"
    return RedirectResponse(f"/settings/holidays?year={redirect_year}&msg={quote(msg)}", status_code=303)


@router.post("/holidays/delete")
def settings_holidays_delete(
    request: Request,
    target_date: str = Form(...),
    year: int = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_user(request, conn)
    conn.execute("DELETE FROM calendar_overrides WHERE date = ?", (target_date.strip(),))
    return RedirectResponse(f"/settings/holidays?year={year}&msg={quote('已删除该日期标记')}", status_code=303)


# -------------------- 4. 账号安全与数据导出 --------------------

@router.get("/account", response_class=HTMLResponse)
def settings_account_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    return templates.TemplateResponse(
        request,
        "settings/account.html",
        {
            "user": user,
            "page_title": "账号与备份",
            "active_nav": "settings_account",
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.post("/account/profile")
def settings_update_profile(
    request: Request,
    display_name: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    clean_name = display_name.strip()
    if not clean_name:
        return RedirectResponse(f"/settings/account?err={quote('用户名不能为空')}", status_code=303)
    if len(clean_name) > 32:
        return RedirectResponse(f"/settings/account?err={quote('用户名长度不能超过 32 个字符')}", status_code=303)

    conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (clean_name, user["id"]))
    return RedirectResponse(f"/settings/account?msg={quote('用户名已更新')}", status_code=303)


@router.post("/account/password")
def settings_change_password(
    request: Request,
    old_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    next_url: str = Form("/settings/account"),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    target = next_url if next_url.startswith("/") and not next_url.startswith("//") else "/settings/account"
    sep = "&" if "?" in target else "?"
    if not verify_password(old_password, user["password_hash"]):
        return RedirectResponse(f"{target}{sep}err={quote('当前密码不正确')}", status_code=303)
    if len(new_password) < 6:
        return RedirectResponse(f"{target}{sep}err={quote('新密码长度不能少于 6 位')}", status_code=303)
    if new_password != confirm_password:
        return RedirectResponse(f"{target}{sep}err={quote('两次输入的新密码不一致')}", status_code=303)

    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
        (hash_password(new_password), user["id"]),
    )
    return RedirectResponse(f"{target}{sep}msg={quote('密码已更新')}", status_code=303)


@router.get("/export/csv")
def settings_export_csv(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    today = date.today().isoformat()
    rows = conn.execute(
        """
        SELECT r.*, COALESCE(NULLIF(r.custom_name, ''), t.name) AS type_name, q.period_label
        FROM leave_records r
        JOIN leave_types t ON t.id = r.type_id
        LEFT JOIN leave_quotas q ON q.id = r.quota_id
        WHERE r.user_id = ?
        ORDER BY r.start_date DESC, r.id DESC
        """,
        (user["id"],),
    ).fetchall()

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel
    writer = csv.writer(buf)
    writer.writerow(["假期类型", "周期标签", "开始日期", "结束日期", "实际天数", "占用次数", "状态", "具体休假日期", "备注"])

    for r in rows:
        days = conn.execute(
            "SELECT leave_date, period FROM leave_record_days WHERE record_id = ? ORDER BY leave_date ASC",
            (r["id"],),
        ).fetchall()
        day_str = ", ".join(
            f"{d['leave_date']}({'全' if d['period']=='FULL' else ('上' if d['period']=='AM' else '下')})"
            for d in days
        )
        disp = record_display_status(r["status"], r["start_date"], r["end_date"], today)
        writer.writerow(
            [
                r["type_name"],
                r["period_label"] or "",
                r["start_date"],
                r["end_date"],
                fmt_days(r["days_used"]),
                r["counts_split"],
                STATUS_LABELS.get(disp, disp),
                day_str,
                r["remark"],
            ]
        )

    filename = f"govacation_{user['username']}_{datetime.now().strftime('%Y%m%d')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/db")
def settings_export_db(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = require_user(request, conn)
    tmp_dir = Path(tempfile.gettempdir()) / "govacation_backups"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = tmp_dir / f"govacation_{user['username']}_{stamp}.db"
    export_user_sqlite(conn, user, dest)
    return FileResponse(
        path=str(dest),
        media_type="application/octet-stream",
        filename=f"govacation_{user['username']}_{stamp}.db",
    )


@router.post("/import/db")
async def settings_import_db(
    request: Request,
    db_file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = require_user(request, conn)
    if not db_file.filename:
        return RedirectResponse(f"/settings/account?err={quote('请选择要导入的 SQLite (.db) 快照文件')}", status_code=303)

    tmp_dir = Path(tempfile.gettempdir()) / "govacation_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    tmp_path = tmp_dir / f"import_{user['id']}_{stamp}.db"

    try:
        total = 0
        with open(tmp_path, "wb") as out:
            while True:
                chunk = await db_file.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMPORT_BYTES:
                    raise BackupImportError("备份文件超过 20 MB 上限，无法导入。")
                out.write(chunk)

        summary = import_user_sqlite(conn, user, tmp_path)
    except BackupImportError as exc:
        return RedirectResponse(f"/settings/account?err={quote(str(exc))}", status_code=303)
    finally:
        await db_file.close()
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    msg = (
        f"快照导入成功：已恢复 {summary['types']} 个假期类型、"
        f"{summary['quotas']} 笔额度、{summary['records']} 条休假记录"
    )
    return RedirectResponse(f"/settings/account?msg={quote(msg)}", status_code=303)
