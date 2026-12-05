from __future__ import annotations

import calendar
import sqlite3
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple


class LeaveValidationError(Exception):
    """业务强校验错误（拦截提交）。"""


class LastSplitConfirmNeeded(Exception):
    """最后一次拆分机会未用完剩余天数，需前端弹窗确认。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def add_months(d: date, months: int) -> date:
    """精确按月偏移日期（月末自动钳位，如 11-30 + 3 月 -> 02-28）。"""
    total_months = d.year * 12 + (d.month - 1) + months
    year, month_idx = divmod(total_months, 12)
    month = month_idx + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


def fmt_days(val: Optional[float]) -> str:
    if val is None:
        return "不限"
    rounded = round(float(val), 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


def record_display_status(status: str, start_date: str, end_date: str, today_iso: Optional[str] = None) -> str:
    if status == "cancelled":
        return "cancelled"
    today = today_iso or date.today().isoformat()
    if end_date < today:
        return "taken"
    if start_date <= today <= end_date:
        return "ongoing"
    return "planned"


STATUS_LABELS = {
    "planned": "计划中",
    "ongoing": "休假中",
    "taken": "已休",
    "cancelled": "已取消",
}

CYCLE_LABELS = {
    "month": "按月",
    "quarter": "按季",
    "year": "按年",
}


def compute_cycle_bounds(ref_date: date, cycle_type: str) -> Tuple[str, str, str]:
    """根据周期类型（month / quarter / year）返回 (period_label, valid_from, valid_to)。"""
    ctype = cycle_type if cycle_type in ("month", "quarter", "year") else "year"
    if ctype == "month":
        last_d = calendar.monthrange(ref_date.year, ref_date.month)[1]
        return (
            f"{ref_date.year}年{ref_date.month:02d}月",
            date(ref_date.year, ref_date.month, 1).isoformat(),
            date(ref_date.year, ref_date.month, last_d).isoformat(),
        )
    if ctype == "quarter":
        q_num = (ref_date.month - 1) // 3 + 1
        start_m = (q_num - 1) * 3 + 1
        end_m = start_m + 2
        last_d = calendar.monthrange(ref_date.year, end_m)[1]
        return (
            f"{ref_date.year}年Q{q_num}",
            date(ref_date.year, start_m, 1).isoformat(),
            date(ref_date.year, end_m, last_d).isoformat(),
        )
    return (
        f"{ref_date.year}年度",
        f"{ref_date.year}-01-01",
        f"{ref_date.year}-12-31",
    )


def ensure_auto_renew_quotas(
    conn: sqlite3.Connection,
    user_id: int,
    today_iso: Optional[str] = None,
) -> int:
    """为开启「自动生成新周期额度」的启用中固定周期假，按月/季/年自动补齐当前周期额度（幂等）。"""
    ref_date = date.fromisoformat(today_iso) if today_iso else date.today()
    types = conn.execute(
        """
        SELECT * FROM leave_types
        WHERE user_id = ? AND quota_mode = 'fixed' AND is_archived = 0 AND auto_renew = 1
        ORDER BY sort_order ASC, id ASC
        """,
        (user_id,),
    ).fetchall()

    created = 0
    for lt in types:
        ctype = lt["cycle_type"] if "cycle_type" in lt.keys() and lt["cycle_type"] else "year"
        label, v_from, v_to = compute_cycle_bounds(ref_date, ctype)
        last_label = lt["last_auto_renew_label"] if "last_auto_renew_label" in lt.keys() else ""
        if last_label == label:
            continue
        exists = conn.execute(
            """
            SELECT 1 FROM leave_quotas
            WHERE user_id = ? AND type_id = ?
              AND (period_label = ? OR (valid_from = ? AND valid_to = ?))
            LIMIT 1
            """,
            (user_id, lt["id"], label, v_from, v_to),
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
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '新周期自动生成')
            """,
            (
                user_id,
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
        conn.execute(
            "UPDATE leave_types SET last_auto_renew_label = ? WHERE id = ?",
            (label, lt["id"]),
        )
        created += 1
    return created


def get_or_create_other_bucket_type(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    """获取或惰性创建该用户的内置「其他假」承载类型（用于婚假、产假等一次性假期）。"""
    row = conn.execute(
        "SELECT * FROM leave_types WHERE user_id = ? AND is_other_bucket = 1 LIMIT 1",
        (user_id,),
    ).fetchone()
    if row is not None:
        return row
    # 避免与用户手动创建的同名类型冲突
    base_name = "__其他假__"
    exists_name = conn.execute(
        "SELECT 1 FROM leave_types WHERE user_id = ? AND name = ?",
        (user_id, "其他假"),
    ).fetchone()
    bucket_name = base_name if exists_name else "其他假"
    cur = conn.execute(
        """
        INSERT INTO leave_types (
            user_id, name, color, quota_mode, min_unit, count_mode,
            cycle_type, auto_renew, is_other_bucket, sort_order, description
        )
        VALUES (?, ?, '#7C3AED', 'unlimited', 0.5, 'calendar_day', 'year', 0, 1, 999, '系统内置其他假（用于婚假、产假等临时/一次性假期）')
        """,
        (user_id, bucket_name),
    )
    return conn.execute("SELECT * FROM leave_types WHERE id = ?", (int(cur.lastrowid),)).fetchone()


def compute_fixed_quota_stats(
    conn: sqlite3.Connection,
    quota: sqlite3.Row | Dict[str, Any],
    today_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """计算单笔固定周期额度的使用情况、延期状态、缩减天数与剩余次数。"""
    today = today_iso or date.today().isoformat()
    qid = quota["id"]
    total_days = quota["total_days"]
    max_splits = quota["max_splits"]
    valid_from = quota["valid_from"]
    valid_to = quota["valid_to"]
    extend_to = quota["extend_to"]
    extend_max_days = quota["extend_max_days"]

    day_rows = conn.execute(
        """
        SELECT d.leave_date, d.day_value, r.start_date, r.end_date
        FROM leave_record_days d
        JOIN leave_records r ON r.id = d.record_id
        WHERE r.quota_id = ? AND r.status = 'active'
        """,
        (qid,),
    ).fetchall()

    used_normal = 0.0
    used_ext = 0.0
    taken_days = 0.0
    planned_days = 0.0

    for row in day_rows:
        dv = float(row["day_value"])
        ld = row["leave_date"]
        if valid_to and ld > valid_to:
            used_ext += dv
        else:
            used_normal += dv

        if ld <= today:
            taken_days += dv
        else:
            planned_days += dv

    used_normal = round(used_normal, 1)
    used_ext = round(used_ext, 1)
    used_total = round(used_normal + used_ext, 1)
    taken_days = round(taken_days, 1)
    planned_days = round(planned_days, 1)

    splits_used = conn.execute(
        """
        SELECT COALESCE(SUM(counts_split), 0)
        FROM leave_records
        WHERE quota_id = ? AND status = 'active'
        """,
        (qid,),
    ).fetchone()[0]
    splits_used = int(splits_used)
    splits_remaining = (max_splits - splits_used) if max_splits is not None else None

    effective_end = extend_to or valid_to
    phase = "normal"
    forfeited_by_extension = 0.0
    extended_cap = None
    available_days: Optional[float] = None
    days_to_expiry: Optional[int] = None

    if effective_end and today > effective_end:
        phase = "expired"
        available_days = 0.0 if total_days is not None else None
    elif valid_to and today > valid_to and extend_to:
        phase = "extended"
        if total_days is not None:
            base_rem = max(0.0, round(float(total_days) - used_normal, 1))
            extended_cap = (
                min(base_rem, float(extend_max_days))
                if extend_max_days is not None
                else base_rem
            )
            extended_cap = round(extended_cap, 1)
            forfeited_by_extension = round(max(0.0, base_rem - extended_cap), 1)
            available_days = round(max(0.0, extended_cap - used_ext), 1)
        days_to_expiry = (date.fromisoformat(extend_to) - date.fromisoformat(today)).days
    else:
        phase = "normal"
        if total_days is not None:
            available_days = round(max(0.0, float(total_days) - used_total), 1)
            if extend_to and extend_max_days is not None:
                base_rem = max(0.0, round(float(total_days) - used_normal, 1))
                extended_cap = round(min(base_rem, float(extend_max_days)), 1)
        if valid_to:
            days_to_expiry = (date.fromisoformat(valid_to) - date.fromisoformat(today)).days

    # 进度条百分比（分母在延期期用 extended_cap + used_normal 或有效上限展示更直观）
    if total_days is not None and float(total_days) > 0:
        if phase == "extended" and extended_cap is not None and extended_cap > 0:
            ext_taken = round(
                sum(float(r["day_value"]) for r in day_rows if valid_to and r["leave_date"] > valid_to and r["leave_date"] <= today),
                1,
            )
            ext_planned = round(
                sum(float(r["day_value"]) for r in day_rows if valid_to and r["leave_date"] > valid_to and r["leave_date"] > today),
                1,
            )
            taken_pct = min(100.0, round(ext_taken / extended_cap * 100, 1))
            planned_pct = min(100.0 - taken_pct, round(ext_planned / extended_cap * 100, 1))
        else:
            denom = float(total_days)
            taken_pct = min(100.0, round(taken_days / denom * 100, 1))
            planned_pct = min(100.0 - taken_pct, round(planned_days / denom * 100, 1))
    else:
        taken_pct = 0.0
        planned_pct = 0.0

    return {
        "quota_id": qid,
        "period_label": quota["period_label"],
        "total_days": total_days,
        "max_splits": max_splits,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "extend_to": extend_to,
        "extend_max_days": extend_max_days,
        "effective_end": effective_end,
        "note": quota["note"],
        "used_normal": used_normal,
        "used_ext": used_ext,
        "used_total": used_total,
        "taken_days": taken_days,
        "planned_days": planned_days,
        "available_days": available_days,
        "extended_cap": extended_cap,
        "forfeited_by_extension": forfeited_by_extension,
        "splits_used": splits_used,
        "splits_remaining": splits_remaining,
        "phase": phase,
        "days_to_expiry": days_to_expiry,
        "taken_pct": taken_pct,
        "planned_pct": planned_pct,
    }


def _simulate_accrual_fifo(
    batches: List[Dict[str, Any]],
    records_with_days: List[Dict[str, Any]],
) -> Tuple[bool, str, Dict[int, Dict[int, float]]]:
    """
    按日级 FIFO（最先到期优先）模拟所有补休休假单的扣减分配。
    返回: (是否全部满足, 错误信息, {record_id: {quota_id: days_allocated}})
    """
    # 按到期日升序排序（有到期日的优先，越早到期越优先；永不过期的放最后，按获得日升序）
    ordered_batches = sorted(
        batches,
        key=lambda b: (
            1 if b["valid_to"] is None else 0,
            b["valid_to"] or "9999-12-31",
            b["valid_from"],
            b["id"],
        ),
    )
    remaining: Dict[int, float] = {b["id"]: round(float(b["total_days"]), 1) for b in ordered_batches}
    allocations: Dict[int, Dict[int, float]] = {}

    # 按休假开始日期顺序回放
    ordered_records = sorted(records_with_days, key=lambda r: (r["start_date"], r["id"]))
    for rec in ordered_records:
        rec_id = rec["id"]
        rec_alloc: Dict[int, float] = {}
        for day_item in sorted(rec["days"], key=lambda x: x["leave_date"]):
            ld = day_item["leave_date"]
            need = round(float(day_item["day_value"]), 1)
            for b in ordered_batches:
                if need <= 1e-9:
                    break
                bid = b["id"]
                if remaining[bid] <= 1e-9:
                    continue
                # 该批次在休假当天必须已获得且未过期
                if b["valid_from"] > ld:
                    continue
                if b["valid_to"] is not None and b["valid_to"] < ld:
                    continue
                take = round(min(remaining[bid], need), 1)
                remaining[bid] = round(remaining[bid] - take, 1)
                need = round(need - take, 1)
                rec_alloc[bid] = round(rec_alloc.get(bid, 0.0) + take, 1)

            if need > 1e-9:
                return (
                    False,
                    f"日期 {ld} 可用补休余额不足（缺少 {fmt_days(need)} 天；请检查补休获得日与有效期）。",
                    {},
                )
        allocations[rec_id] = rec_alloc

    return True, "", allocations


def recalculate_accrual_allocations(conn: sqlite3.Connection, user_id: int, type_id: int) -> None:
    """重新计算某个补休池类型的全部 FIFO 扣减明细并落库。"""
    batches = [
        dict(r)
        for r in conn.execute(
            "SELECT id, total_days, valid_from, valid_to FROM leave_quotas WHERE user_id = ? AND type_id = ?",
            (user_id, type_id),
        ).fetchall()
    ]
    rec_rows = conn.execute(
        """
        SELECT id, start_date
        FROM leave_records
        WHERE user_id = ? AND type_id = ? AND status = 'active'
        ORDER BY start_date ASC, id ASC
        """,
        (user_id, type_id),
    ).fetchall()

    rec_ids = [r["id"] for r in rec_rows]
    if rec_ids:
        placeholders = ",".join("?" for _ in rec_ids)
        conn.execute(
            f"DELETE FROM leave_record_allocations WHERE record_id IN ({placeholders})",
            rec_ids,
        )

    if not rec_rows:
        return

    records_with_days: List[Dict[str, Any]] = []
    for r in rec_rows:
        days = [
            dict(d)
            for d in conn.execute(
                "SELECT leave_date, day_value FROM leave_record_days WHERE record_id = ? ORDER BY leave_date ASC",
                (r["id"],),
            ).fetchall()
        ]
        records_with_days.append({"id": r["id"], "start_date": r["start_date"], "days": days})

    ok, err, alloc_map = _simulate_accrual_fifo(batches, records_with_days)
    if not ok:
        raise LeaveValidationError(err)

    for rec_id, q_map in alloc_map.items():
        for qid, days_val in q_map.items():
            if days_val > 0:
                conn.execute(
                    """
                    INSERT INTO leave_record_allocations (record_id, quota_id, days_allocated)
                    VALUES (?, ?, ?)
                    """,
                    (rec_id, qid, days_val),
                )


def compute_accrual_type_stats(
    conn: sqlite3.Connection,
    user_id: int,
    leave_type: sqlite3.Row | Dict[str, Any],
    today_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """汇总补休池（accrual）类型的可用总余额、逐笔明细、最近到期与超上限预警。"""
    today = today_iso or date.today().isoformat()
    tid = leave_type["id"]
    max_warning = leave_type["max_balance_warning"]

    batch_rows = conn.execute(
        """
        SELECT q.*,
               COALESCE((
                   SELECT SUM(a.days_allocated)
                   FROM leave_record_allocations a
                   JOIN leave_records r ON r.id = a.record_id
                   WHERE a.quota_id = q.id AND r.status = 'active'
               ), 0) AS allocated_days
        FROM leave_quotas q
        WHERE q.user_id = ? AND q.type_id = ?
        ORDER BY (q.valid_to IS NULL) ASC, q.valid_to ASC, q.valid_from DESC, q.id DESC
        """,
        (user_id, tid),
    ).fetchall()

    batches: List[Dict[str, Any]] = []
    available_total = 0.0
    active_earned_total = 0.0
    expired_forfeited_total = 0.0
    nearest_expiry_batch = None

    for b in batch_rows:
        total_d = round(float(b["total_days"] or 0.0), 1)
        alloc_d = round(float(b["allocated_days"] or 0.0), 1)
        rem = round(max(0.0, total_d - alloc_d), 1)
        v_to = b["valid_to"]
        is_expired = bool(v_to is not None and today > v_to)
        avail = 0.0 if is_expired else rem
        days_left = (date.fromisoformat(v_to) - date.fromisoformat(today)).days if (v_to and not is_expired) else None

        if is_expired:
            expired_forfeited_total = round(expired_forfeited_total + rem, 1)
        else:
            available_total = round(available_total + avail, 1)
            active_earned_total = round(active_earned_total + total_d, 1)
            if v_to is not None and avail > 0 and nearest_expiry_batch is None:
                nearest_expiry_batch = {
                    "quota_id": b["id"],
                    "valid_to": v_to,
                    "available_days": avail,
                    "days_left": days_left,
                    "note": b["note"],
                }

        batches.append(
            {
                "id": b["id"],
                "period_label": b["period_label"],
                "total_days": total_d,
                "allocated_days": alloc_d,
                "remaining_days": rem,
                "available_days": avail,
                "valid_from": b["valid_from"],
                "valid_to": v_to,
                "note": b["note"],
                "is_expired": is_expired,
                "days_left": days_left,
            }
        )

    day_rows = conn.execute(
        """
        SELECT d.leave_date, d.day_value
        FROM leave_record_days d
        JOIN leave_records r ON r.id = d.record_id
        WHERE r.user_id = ? AND r.type_id = ? AND r.status = 'active'
        """,
        (user_id, tid),
    ).fetchall()
    taken_days = round(sum(float(r["day_value"]) for r in day_rows if r["leave_date"] <= today), 1)
    planned_days = round(sum(float(r["day_value"]) for r in day_rows if r["leave_date"] > today), 1)

    over_cap = bool(max_warning is not None and available_total > float(max_warning) + 1e-9)
    over_cap_excess = round(available_total - float(max_warning), 1) if over_cap else 0.0

    return {
        "type_id": tid,
        "available_days": available_total,
        "active_earned_total": active_earned_total,
        "taken_days": taken_days,
        "planned_days": planned_days,
        "expired_forfeited_total": expired_forfeited_total,
        "nearest_expiry_batch": nearest_expiry_batch,
        "max_balance_warning": max_warning,
        "over_cap": over_cap,
        "over_cap_excess": over_cap_excess,
        "batches": batches,
    }


def compute_unlimited_type_stats(
    conn: sqlite3.Connection,
    user_id: int,
    type_id: int,
    year: int,
    today_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """汇总无限制假（病假/事假等）在指定年度的累计休假天数与次数。"""
    today = today_iso or date.today().isoformat()
    year_prefix = f"{year:04d}-%"
    day_rows = conn.execute(
        """
        SELECT d.leave_date, d.day_value, r.id AS record_id
        FROM leave_record_days d
        JOIN leave_records r ON r.id = d.record_id
        WHERE r.user_id = ? AND r.type_id = ? AND r.status = 'active' AND d.leave_date LIKE ?
        """,
        (user_id, type_id, year_prefix),
    ).fetchall()

    taken_days = round(sum(float(r["day_value"]) for r in day_rows if r["leave_date"] <= today), 1)
    planned_days = round(sum(float(r["day_value"]) for r in day_rows if r["leave_date"] > today), 1)
    total_days = round(taken_days + planned_days, 1)
    record_count = len({r["record_id"] for r in day_rows})

    return {
        "year": year,
        "taken_days": taken_days,
        "planned_days": planned_days,
        "total_days": total_days,
        "record_count": record_count,
    }


def check_date_conflicts(
    conn: sqlite3.Connection,
    user_id: int,
    selected_days: List[Tuple[str, str]],
    exclude_record_id: Optional[int] = None,
) -> Optional[str]:
    """检查待录入的每日时段是否与用户现有有效休假重叠。"""
    if not selected_days:
        return None
    dates = [d for d, _ in selected_days]
    placeholders = ",".join("?" for _ in dates)
    params: List[Any] = [user_id, *dates]
    sql = f"""
        SELECT d.leave_date, d.period, COALESCE(NULLIF(r.custom_name, ''), t.name) AS type_name
        FROM leave_record_days d
        JOIN leave_records r ON r.id = d.record_id
        JOIN leave_types t ON t.id = r.type_id
        WHERE d.user_id = ? AND r.status = 'active' AND d.leave_date IN ({placeholders})
    """
    if exclude_record_id is not None:
        sql += " AND r.id != ?"
        params.append(exclude_record_id)

    existing = conn.execute(sql, params).fetchall()
    existing_by_date: Dict[str, List[sqlite3.Row]] = {}
    for row in existing:
        existing_by_date.setdefault(row["leave_date"], []).append(row)

    period_label = {"FULL": "全天", "AM": "上午", "PM": "下午"}
    for ld, inc_period in selected_days:
        for ex in existing_by_date.get(ld, []):
            ex_period = ex["period"]
            if ex_period == "FULL" or inc_period == "FULL" or ex_period == inc_period:
                return (
                    f"{ld}（{period_label[inc_period]}）与已有「{ex['type_name']}」"
                    f"（{period_label[ex_period]}）时间冲突。"
                )
    return None


def validate_and_save_record(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    type_id: int,
    quota_id: Optional[int],
    selected_days: List[Tuple[str, str]],
    counts_split: int = 1,
    remark: str = "",
    confirm_last_split: bool = False,
    editing_record_id: Optional[int] = None,
    today_iso: Optional[str] = None,
    custom_name: str = "",
    custom_color: str = "",
) -> int:
    """
    完整校验并保存（新增或编辑）一条休假主记录及其日级明细。
    - 强校验失败抛 LeaveValidationError
    - 触发最后一次拆分未休完提醒且未确认时抛 LastSplitConfirmNeeded
    """
    leave_type = conn.execute(
        "SELECT * FROM leave_types WHERE id = ? AND user_id = ?",
        (type_id, user_id),
    ).fetchone()
    if leave_type is None:
        raise LeaveValidationError("所选假期类型不存在。")

    if not selected_days:
        raise LeaveValidationError("请至少在日历上选择一天（或半天）休假日期。")

    # 去重、规范化并校验粒度
    min_unit = float(leave_type["min_unit"])
    normalized: Dict[str, Tuple[str, float]] = {}
    for ld, period in selected_days:
        try:
            date.fromisoformat(ld)
        except ValueError:
            raise LeaveValidationError(f"日期格式无效：{ld}")
        if period not in ("FULL", "AM", "PM"):
            raise LeaveValidationError(f"时段无效：{period}")
        if min_unit >= 1.0 and period != "FULL":
            raise LeaveValidationError(f"「{leave_type['name']}」最小休假粒度为 1 天，不能选择半天。")
        val = 1.0 if period == "FULL" else 0.5
        if ld in normalized:
            prev_p, _ = normalized[ld]
            if prev_p != period and {prev_p, period} == {"AM", "PM"}:
                normalized[ld] = ("FULL", 1.0)
            else:
                normalized[ld] = (period, val)
        else:
            normalized[ld] = (period, val)

    day_list = sorted([(ld, p, v) for ld, (p, v) in normalized.items()], key=lambda x: x[0])
    start_date = day_list[0][0]
    end_date = day_list[-1][0]
    days_used = round(sum(v for _, _, v in day_list), 1)
    counts_split = 1 if int(counts_split) else 0

    # 1. 日期重叠冲突校验
    conflict_err = check_date_conflicts(
        conn, user_id, [(ld, p) for ld, p, _ in day_list], exclude_record_id=editing_record_id
    )
    if conflict_err:
        raise LeaveValidationError(conflict_err)

    mode = leave_type["quota_mode"]
    final_quota_id: Optional[int] = None

    # 2. 按假期模式执行额度与次数校验
    if mode == "fixed":
        if not quota_id:
            raise LeaveValidationError(f"请选择「{leave_type['name']}」对应的周期额度。")
        quota = conn.execute(
            "SELECT * FROM leave_quotas WHERE id = ? AND user_id = ? AND type_id = ?",
            (quota_id, user_id, type_id),
        ).fetchone()
        if quota is None:
            raise LeaveValidationError("所选周期额度不存在。")
        final_quota_id = quota["id"]

        valid_from = quota["valid_from"]
        valid_to = quota["valid_to"]
        extend_to = quota["extend_to"]
        effective_end = extend_to or valid_to

        for ld, _, _ in day_list:
            if ld < valid_from:
                raise LeaveValidationError(f"休假日期 {ld} 早于额度生效日期 {valid_from}。")
            if effective_end and ld > effective_end:
                raise LeaveValidationError(f"休假日期 {ld} 超出额度最终截止日期 {effective_end}。")

        # 汇总除当前编辑记录外的已有使用天数
        other_params: List[Any] = [final_quota_id]
        other_sql = """
            SELECT d.leave_date, d.day_value
            FROM leave_record_days d
            JOIN leave_records r ON r.id = d.record_id
            WHERE r.quota_id = ? AND r.status = 'active'
        """
        if editing_record_id is not None:
            other_sql += " AND r.id != ?"
            other_params.append(editing_record_id)
        other_days = conn.execute(other_sql, other_params).fetchall()

        u_normal = 0.0
        u_ext = 0.0
        for row in other_days:
            if valid_to and row["leave_date"] > valid_to:
                u_ext += float(row["day_value"])
            else:
                u_normal += float(row["day_value"])
        for ld, _, dv in day_list:
            if valid_to and ld > valid_to:
                u_ext += dv
            else:
                u_normal += dv

        u_normal = round(u_normal, 1)
        u_ext = round(u_ext, 1)
        u_total = round(u_normal + u_ext, 1)

        total_days = quota["total_days"]
        if total_days is not None and u_total > float(total_days) + 1e-9:
            avail = round(max(0.0, float(total_days) - (u_total - days_used)), 1)
            raise LeaveValidationError(
                f"剩余额度不足：本次需 {fmt_days(days_used)} 天，当前仅剩 {fmt_days(avail)} 天。"
            )

        extend_max = quota["extend_max_days"]
        if extend_to and extend_max is not None and u_ext > float(extend_max) + 1e-9:
            raise LeaveValidationError(
                f"超出延期期可用上限：延期阶段最多可用 {fmt_days(extend_max)} 天，"
                f"加上本次后延期阶段合计 {fmt_days(u_ext)} 天。"
            )

        # 拆分次数校验
        max_splits = quota["max_splits"]
        if max_splits is not None:
            split_params: List[Any] = [final_quota_id]
            split_sql = """
                SELECT COALESCE(SUM(counts_split), 0)
                FROM leave_records
                WHERE quota_id = ? AND status = 'active'
            """
            if editing_record_id is not None:
                split_sql += " AND id != ?"
                split_params.append(editing_record_id)
            other_splits = int(conn.execute(split_sql, split_params).fetchone()[0])
            new_splits = other_splits + counts_split
            if new_splits > int(max_splits):
                raise LeaveValidationError(
                    f"拆分次数已达上限：该额度最多可分 {max_splits} 次休完，目前已用 {other_splits} 次。"
                )

            # 软提醒：最后一次拆分机会且未休完剩余天数
            if counts_split == 1 and new_splits == int(max_splits) and total_days is not None and not confirm_last_split:
                today = today_iso or date.today().isoformat()
                if valid_to and today > valid_to and extend_to and extend_max is not None:
                    cap = min(max(0.0, float(total_days) - u_normal), float(extend_max))
                    rem_after = round(max(0.0, cap - u_ext), 1)
                else:
                    rem_after = round(max(0.0, float(total_days) - u_total), 1)
                if rem_after > 1e-9:
                    raise LastSplitConfirmNeeded(
                        f"这是「{leave_type['name']}（{quota['period_label']}）」的最后一次拆分机会，"
                        f"本次休完后还将剩余 {fmt_days(rem_after)} 天无法再次拆分使用，确定仍要提交吗？"
                    )

    elif mode == "accrual":
        # 试算 FIFO 补休池扣减是否充足
        batches = [
            dict(r)
            for r in conn.execute(
                "SELECT id, total_days, valid_from, valid_to FROM leave_quotas WHERE user_id = ? AND type_id = ?",
                (user_id, type_id),
            ).fetchall()
        ]
        if not batches:
            raise LeaveValidationError(f"当前没有可用的「{leave_type['name']}」余额，请先点击「+ 加补休」添加。")

        rec_params: List[Any] = [user_id, type_id]
        rec_sql = """
            SELECT id, start_date
            FROM leave_records
            WHERE user_id = ? AND type_id = ? AND status = 'active'
        """
        if editing_record_id is not None:
            rec_sql += " AND id != ?"
            rec_params.append(editing_record_id)
        existing_recs = conn.execute(rec_sql, rec_params).fetchall()

        sim_records: List[Dict[str, Any]] = []
        for r in existing_recs:
            r_days = [
                dict(d)
                for d in conn.execute(
                    "SELECT leave_date, day_value FROM leave_record_days WHERE record_id = ? ORDER BY leave_date ASC",
                    (r["id"],),
                ).fetchall()
            ]
            sim_records.append({"id": r["id"], "start_date": r["start_date"], "days": r_days})

        sim_records.append(
            {
                "id": editing_record_id or -1,
                "start_date": start_date,
                "days": [{"leave_date": ld, "day_value": dv} for ld, _, dv in day_list],
            }
        )
        ok, err_msg, _ = _simulate_accrual_fifo(batches, sim_records)
        if not ok:
            raise LeaveValidationError(err_msg)

    # 3. 写入主表与日级明细表
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_custom_name = custom_name.strip()
    clean_custom_color = custom_color.strip()
    if editing_record_id is not None:
        existing_rec = conn.execute(
            "SELECT id, type_id FROM leave_records WHERE id = ? AND user_id = ?",
            (editing_record_id, user_id),
        ).fetchone()
        if existing_rec is None:
            raise LeaveValidationError("要编辑的休假记录不存在。")
        old_type_id = existing_rec["type_id"]
        conn.execute(
            """
            UPDATE leave_records
            SET type_id = ?, quota_id = ?, start_date = ?, end_date = ?,
                days_used = ?, counts_split = ?, status = 'active',
                custom_name = ?, custom_color = ?, remark = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                type_id,
                final_quota_id,
                start_date,
                end_date,
                days_used,
                counts_split,
                clean_custom_name,
                clean_custom_color,
                remark.strip(),
                now_str,
                editing_record_id,
                user_id,
            ),
        )
        record_id = editing_record_id
        conn.execute("DELETE FROM leave_record_days WHERE record_id = ?", (record_id,))
        conn.execute("DELETE FROM leave_record_allocations WHERE record_id = ?", (record_id,))
    else:
        old_type_id = None
        cur = conn.execute(
            """
            INSERT INTO leave_records (
                user_id, type_id, quota_id, start_date, end_date,
                days_used, counts_split, status, custom_name, custom_color, remark, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                type_id,
                final_quota_id,
                start_date,
                end_date,
                days_used,
                counts_split,
                clean_custom_name,
                clean_custom_color,
                remark.strip(),
                now_str,
                now_str,
            ),
        )
        record_id = int(cur.lastrowid)

    for ld, period, dv in day_list:
        conn.execute(
            """
            INSERT INTO leave_record_days (record_id, user_id, leave_date, period, day_value)
            VALUES (?, ?, ?, ?, ?)
            """,
            (record_id, user_id, ld, period, dv),
        )

    # 若涉及补休池，重算 FIFO 扣减表
    if mode == "accrual":
        recalculate_accrual_allocations(conn, user_id, type_id)
    if old_type_id is not None and old_type_id != type_id:
        old_t = conn.execute("SELECT quota_mode FROM leave_types WHERE id = ?", (old_type_id,)).fetchone()
        if old_t and old_t["quota_mode"] == "accrual":
            recalculate_accrual_allocations(conn, user_id, old_type_id)

    return record_id


def build_dashboard_data(
    conn: sqlite3.Connection,
    user_id: int,
    filter_mode: str = "active",
    today_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """构建首页总览所需的全部卡片数据与顶部提醒条。"""
    today = today_iso or date.today().isoformat()
    cur_year = date.fromisoformat(today).year

    # 自动按月/季/年为已开启自动续期的固定假补齐当前周期额度
    ensure_auto_renew_quotas(conn, user_id, today)

    types = conn.execute(
        """
        SELECT * FROM leave_types
        WHERE user_id = ? AND is_archived = 0 AND is_other_bucket = 0
        ORDER BY sort_order ASC, id ASC
        """,
        (user_id,),
    ).fetchall()

    fixed_cards: List[Dict[str, Any]] = []
    accrual_cards: List[Dict[str, Any]] = []
    unlimited_cards: List[Dict[str, Any]] = []
    alerts: List[Dict[str, str]] = []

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
                include = False
                if filter_mode == "active":
                    include = stats["phase"] != "expired"
                elif filter_mode == "expired":
                    include = stats["phase"] == "expired"
                elif filter_mode == "all":
                    include = True
                else:
                    # 按年份筛选
                    include = q["valid_from"].startswith(filter_mode) or (
                        q["valid_to"] and q["valid_to"].startswith(filter_mode)
                    ) or (q["extend_to"] and q["extend_to"].startswith(filter_mode))

                if include:
                    fixed_cards.append({"type": dict(lt), "stats": stats})

                # 预警逻辑（支持按假期类型自定义到期提前提醒天数；未配置时固定假默认 45 天，0 表示关闭）
                raw_remind = lt["remind_days_before"] if "remind_days_before" in lt.keys() else None
                remind_days = 45 if raw_remind is None else int(raw_remind)
                if remind_days > 0 and stats["phase"] == "extended" and (stats["available_days"] or 0) > 0:
                    alerts.append(
                        {
                            "level": "warning",
                            "text": (
                                f"{lt['name']}（{q['period_label']}）处于延期阶段，"
                                f"剩余 {fmt_days(stats['available_days'])} 天将于 {q['extend_to']} 失效"
                                f"（剩 {stats['days_to_expiry']} 天）。"
                            ),
                            "href": f"/quotas/{q['id']}",
                        }
                    )
                elif (
                    remind_days > 0
                    and stats["phase"] == "normal"
                    and stats["days_to_expiry"] is not None
                    and 0 <= stats["days_to_expiry"] <= remind_days
                    and (stats["available_days"] or 0) > 0
                ):
                    extra = ""
                    if q["extend_to"] and q["extend_max_days"] is not None:
                        extra = f"（延期后上限缩减为 {fmt_days(q['extend_max_days'])} 天）"
                    elif q["extend_to"]:
                        extra = f"（可延期至 {q['extend_to']}）"
                    alerts.append(
                        {
                            "level": "warning",
                            "text": (
                                f"{lt['name']}（{q['period_label']}）剩余 {fmt_days(stats['available_days'])} 天，"
                                f"将于 {q['valid_to']} 到期（剩 {stats['days_to_expiry']} 天）{extra}。"
                            ),
                            "href": f"/quotas/{q['id']}",
                        }
                    )

        elif mode == "accrual":
            stats = compute_accrual_type_stats(conn, user_id, lt, today)
            if filter_mode != "expired":
                accrual_cards.append({"type": dict(lt), "stats": stats})

            # B 单位：超过累计上限持续提醒
            if stats["over_cap"]:
                alerts.append(
                    {
                        "level": "danger",
                        "text": (
                            f"{lt['name']}当前累计 {fmt_days(stats['available_days'])} 天，"
                            f"已超过上限 {fmt_days(stats['max_balance_warning'])} 天"
                            f"（超出 {fmt_days(stats['over_cap_excess'])} 天），请尽快安排休假。"
                        ),
                        "href": f"/accrual/{lt['id']}",
                    }
                )
            # A 单位：临近过期提醒（支持自定义提前提醒天数，默认 30 天，0 表示关闭）
            raw_acc_remind = lt["remind_days_before"] if "remind_days_before" in lt.keys() else None
            acc_remind_days = 30 if raw_acc_remind is None else int(raw_acc_remind)
            nb = stats["nearest_expiry_batch"]
            if acc_remind_days > 0 and nb and nb["days_left"] is not None and 0 <= nb["days_left"] <= acc_remind_days:
                alerts.append(
                    {
                        "level": "warning",
                        "text": (
                            f"{lt['name']}有 {fmt_days(nb['available_days'])} 天将于 {nb['valid_to']} 过期清除"
                            f"（剩 {nb['days_left']} 天）。"
                        ),
                        "href": f"/accrual/{lt['id']}",
                    }
                )

        elif mode == "unlimited":
            stat_year = int(filter_mode) if filter_mode.isdigit() else cur_year
            stats = compute_unlimited_type_stats(conn, user_id, lt["id"], stat_year, today)
            if filter_mode != "expired":
                unlimited_cards.append({"type": dict(lt), "stats": stats})

    # 近期即将开始或正在进行的休假提醒（未来 14 天内）
    upcoming = conn.execute(
        """
        SELECT r.*,
               COALESCE(NULLIF(r.custom_name, ''), t.name) AS type_name,
               COALESCE(NULLIF(r.custom_color, ''), t.color) AS type_color
        FROM leave_records r
        JOIN leave_types t ON t.id = r.type_id
        WHERE r.user_id = ? AND r.status = 'active' AND r.end_date >= ?
        ORDER BY r.start_date ASC
        LIMIT 3
        """,
        (user_id, today),
    ).fetchall()
    for rec in upcoming:
        d_start = date.fromisoformat(rec["start_date"])
        diff = (d_start - date.fromisoformat(today)).days
        if rec["start_date"] <= today <= rec["end_date"]:
            alerts.append(
                {
                    "level": "info",
                    "text": f"休假中：{rec['type_name']}（{rec['start_date']} 至 {rec['end_date']}，共 {fmt_days(rec['days_used'])} 天）。",
                    "href": f"/records/{rec['id']}/edit",
                }
            )
        elif 0 < diff <= 14:
            alerts.append(
                {
                    "level": "info",
                    "text": f"{diff} 天后开始休假：{rec['type_name']}（{rec['start_date']} 至 {rec['end_date']}，共 {fmt_days(rec['days_used'])} 天）。",
                    "href": f"/records/{rec['id']}/edit",
                }
            )

    # 可选年份列表
    year_rows = conn.execute(
        """
        SELECT DISTINCT substr(valid_from, 1, 4) AS y FROM leave_quotas WHERE user_id = ?
        UNION
        SELECT DISTINCT substr(start_date, 1, 4) AS y FROM leave_records WHERE user_id = ?
        """,
        (user_id, user_id),
    ).fetchall()
    years = sorted({cur_year, *[int(r["y"]) for r in year_rows if r["y"] and r["y"].isdigit()]}, reverse=True)

    # 统计内置「其他假」本年度累计天数与次数
    stat_year = int(filter_mode) if filter_mode.isdigit() else cur_year
    other_bucket = conn.execute(
        "SELECT id FROM leave_types WHERE user_id = ? AND is_other_bucket = 1 LIMIT 1",
        (user_id,),
    ).fetchone()
    if other_bucket is not None:
        other_leave_stats = compute_unlimited_type_stats(conn, user_id, other_bucket["id"], stat_year, today)
    else:
        other_leave_stats = {
            "year": stat_year,
            "total_days": 0.0,
            "taken_days": 0.0,
            "planned_days": 0.0,
            "record_count": 0,
        }

    return {
        "fixed_cards": fixed_cards,
        "accrual_cards": accrual_cards,
        "unlimited_cards": unlimited_cards,
        "other_leave_stats": other_leave_stats,
        "alerts": alerts,
        "years": years,
        "has_any_type": len(types) > 0,
        "today": today,
        "cur_year": cur_year,
    }
