from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.config import ADMIN_INITIAL_PASSWORD, ADMIN_USERNAME
from app.database import db_session, init_db
from app.security import hash_password, verify_password
from app.services.leave_engine import (
    LastSplitConfirmNeeded,
    LeaveValidationError,
    add_months,
    build_dashboard_data,
    compute_accrual_type_stats,
    compute_fixed_quota_stats,
    recalculate_accrual_allocations,
    validate_and_save_record,
)
from app.services.templates_seed import import_starter_templates


@pytest.fixture()
def temp_db(tmp_path: Path):
    db_file = tmp_path / "test_govacation.db"
    init_db(db_file)
    return db_file


def _create_normal_user(conn, username: str = "alice") -> int:
    cur = conn.execute(
        "INSERT INTO users (username, password_hash, display_name, is_admin, is_active) VALUES (?, ?, ?, 0, 1)",
        (username, hash_password("secret123"), "Alice"),
    )
    return int(cur.lastrowid)


def test_admin_seeded_encrypted(temp_db: Path):
    with db_session(temp_db) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (ADMIN_USERNAME,)).fetchone()
        assert row is not None
        assert row["is_admin"] == 1
        assert row["password_hash"] != ADMIN_INITIAL_PASSWORD
        assert row["password_hash"].startswith("pbkdf2_sha256$")
        assert verify_password(ADMIN_INITIAL_PASSWORD, row["password_hash"])
        assert not verify_password("wrongpass", row["password_hash"])


def test_starter_templates_only_three_types(temp_db: Path):
    with db_session(temp_db) as conn:
        uid = _create_normal_user(conn)
        created = import_starter_templates(conn, uid)
        assert created == 3

        rows = conn.execute("SELECT name, quota_mode, min_unit FROM leave_types WHERE user_id = ?", (uid,)).fetchall()
        names = {r["name"]: (r["quota_mode"], r["min_unit"]) for r in rows}
        assert names == {
            "年假": ("fixed", 1.0),
            "病假": ("unlimited", 0.5),
            "事假": ("unlimited", 0.5),
        }

        # 病假无需额度即可直接记假（支持 0.5 天）
        sick_id = conn.execute("SELECT id FROM leave_types WHERE user_id = ? AND name = '病假'", (uid,)).fetchone()["id"]
        rec_id = validate_and_save_record(
            conn,
            user_id=uid,
            type_id=sick_id,
            quota_id=None,
            selected_days=[("2026-11-18", "AM"), ("2026-11-19", "FULL")],
            remark="感冒休息",
        )
        rec = conn.execute("SELECT days_used FROM leave_records WHERE id = ?", (rec_id,)).fetchone()
        assert rec["days_used"] == 1.5


def test_exclude_middle_days_keeps_single_split_and_extension_shrinkage(temp_db: Path):
    """
    场景：2026 探亲假 20 天、限分 2 次、延至 2027-03-31 且延期上限 10 天。
    休假 2026-12-30 至 2027-01-08，剔除 2027-01-01 ~ 2027-01-03：
    实际 7 天（正常期 2 天 + 延期期 5 天），仅占 1 次拆分。
    """
    with db_session(temp_db) as conn:
        uid = _create_normal_user(conn)
        t_cur = conn.execute(
            """
            INSERT INTO leave_types (user_id, name, quota_mode, min_unit, count_mode)
            VALUES (?, '探亲假', 'fixed', 1.0, 'calendar_day')
            """,
            (uid,),
        )
        tid = int(t_cur.lastrowid)
        q_cur = conn.execute(
            """
            INSERT INTO leave_quotas (
                user_id, type_id, period_label, total_days, max_splits,
                valid_from, valid_to, extend_to, extend_max_days
            )
            VALUES (?, ?, '2026年度', 20.0, 2, '2026-01-01', '2026-12-31', '2027-03-31', 10.0)
            """,
            (uid, tid),
        )
        qid = int(q_cur.lastrowid)

        # 整天假不允许选半天
        with pytest.raises(LeaveValidationError):
            validate_and_save_record(
                conn,
                user_id=uid,
                type_id=tid,
                quota_id=qid,
                selected_days=[("2026-12-30", "AM")],
            )

        # 12/30 ~ 01/08 剔除 01/01 ~ 01/03，共 7 天
        days = [
            ("2026-12-30", "FULL"),
            ("2026-12-31", "FULL"),
            ("2027-01-04", "FULL"),
            ("2027-01-05", "FULL"),
            ("2027-01-06", "FULL"),
            ("2027-01-07", "FULL"),
            ("2027-01-08", "FULL"),
        ]
        rec_id = validate_and_save_record(
            conn,
            user_id=uid,
            type_id=tid,
            quota_id=qid,
            selected_days=days,
            today_iso="2026-12-10",
        )
        rec = conn.execute("SELECT * FROM leave_records WHERE id = ?", (rec_id,)).fetchone()
        assert rec["days_used"] == 7.0
        assert rec["counts_split"] == 1
        assert rec["start_date"] == "2026-12-30"
        assert rec["end_date"] == "2027-01-08"

        # 2027-02-01 查看延期期状态：原剩 20-2=18 天 -> 延期上限封顶 10 天 -> 已在延期期用 5 天 -> 剩 5 天、剩 1 次
        quota = conn.execute("SELECT * FROM leave_quotas WHERE id = ?", (qid,)).fetchone()
        stats_2027 = compute_fixed_quota_stats(conn, quota, today_iso="2027-02-01")
        assert stats_2027["phase"] == "extended"
        assert stats_2027["used_normal"] == 2.0
        assert stats_2027["used_ext"] == 5.0
        assert stats_2027["extended_cap"] == 10.0
        assert stats_2027["forfeited_by_extension"] == 8.0
        assert stats_2027["available_days"] == 5.0
        assert stats_2027["splits_remaining"] == 1

        # 尝试再休 6 天（超过延期期剩余 5 天）应拦截
        with pytest.raises(LeaveValidationError):
            validate_and_save_record(
                conn,
                user_id=uid,
                type_id=tid,
                quota_id=qid,
                selected_days=[(f"2027-02-{d:02d}", "FULL") for d in range(1, 7)],
                today_iso="2027-02-01",
            )

        # 第 2 次（最后一次拆分）只休 3 天未休完 5 天 -> 先抛弹窗确认提醒
        with pytest.raises(LastSplitConfirmNeeded):
            validate_and_save_record(
                conn,
                user_id=uid,
                type_id=tid,
                quota_id=qid,
                selected_days=[("2027-02-10", "FULL"), ("2027-02-11", "FULL"), ("2027-02-12", "FULL")],
                confirm_last_split=False,
                today_iso="2027-02-01",
            )

        # 确认后可正常保存
        validate_and_save_record(
            conn,
            user_id=uid,
            type_id=tid,
            quota_id=qid,
            selected_days=[("2027-02-10", "FULL"), ("2027-02-11", "FULL"), ("2027-02-12", "FULL")],
            confirm_last_split=True,
            today_iso="2027-02-01",
        )


def test_annual_leave_full_carryover_without_shrinkage(temp_db: Path):
    """2026年假共5天限制2次，2026已用3天1次，延至2027依然有2天1次可完整休完。"""
    with db_session(temp_db) as conn:
        uid = _create_normal_user(conn)
        tid = int(
            conn.execute(
                "INSERT INTO leave_types (user_id, name, quota_mode, min_unit) VALUES (?, '年假', 'fixed', 0.5)",
                (uid,),
            ).lastrowid
        )
        qid = int(
            conn.execute(
                """
                INSERT INTO leave_quotas (
                    user_id, type_id, period_label, total_days, max_splits,
                    valid_from, valid_to, extend_to, extend_max_days
                )
                VALUES (?, ?, '2026年度', 5.0, 2, '2026-01-01', '2026-12-31', '2027-12-31', NULL)
                """,
                (uid, tid),
            ).lastrowid
        )
        validate_and_save_record(
            conn,
            user_id=uid,
            type_id=tid,
            quota_id=qid,
            selected_days=[("2026-08-03", "FULL"), ("2026-08-04", "FULL"), ("2026-08-05", "FULL")],
            today_iso="2026-08-01",
        )
        q = conn.execute("SELECT * FROM leave_quotas WHERE id = ?", (qid,)).fetchone()
        stats = compute_fixed_quota_stats(conn, q, today_iso="2027-02-01")
        assert stats["phase"] == "extended"
        assert stats["available_days"] == 2.0
        assert stats["splits_remaining"] == 1
        assert stats["forfeited_by_extension"] == 0.0

        # 2027年一次性休完剩余 2 天，不触发未休完提醒
        validate_and_save_record(
            conn,
            user_id=uid,
            type_id=tid,
            quota_id=qid,
            selected_days=[("2027-02-15", "FULL"), ("2027-02-16", "FULL")],
            today_iso="2027-02-01",
        )


def test_accrual_comp_off_unit_a_and_unit_b(temp_db: Path):
    """
    A 单位：10/3 获得 3 天（3 个月后 01/03 清零），10/4 获得 1 天（01/04 清零），FIFO 跨批扣减与过期清零。
    B 单位：无时限但累计上限 5 天，已有 5 天再加 1 天持续触发首页提醒。
    """
    with db_session(temp_db) as conn:
        uid = _create_normal_user(conn)

        # A 单位补休池
        ta_id = int(
            conn.execute(
                """
                INSERT INTO leave_types (user_id, name, quota_mode, min_unit, default_valid_months)
                VALUES (?, 'A补休', 'accrual', 0.5, 3)
                """,
                (uid,),
            ).lastrowid
        )
        exp1 = add_months(date(2026, 10, 3), 3).isoformat()
        exp2 = add_months(date(2026, 10, 4), 3).isoformat()
        assert exp1 == "2027-01-03"
        assert exp2 == "2027-01-04"

        conn.execute(
            "INSERT INTO leave_quotas (user_id, type_id, period_label, total_days, valid_from, valid_to) VALUES (?, ?, 'b1', 3.0, '2026-10-03', ?)",
            (uid, ta_id, exp1),
        )
        conn.execute(
            "INSERT INTO leave_quotas (user_id, type_id, period_label, total_days, valid_from, valid_to) VALUES (?, ?, 'b2', 1.0, '2026-10-04', ?)",
            (uid, ta_id, exp2),
        )

        # 休 2.5 天 -> FIFO 优先从 01-03 到期的第一笔扣 2.5 天，第一笔剩 0.5 天，第二笔剩 1 天
        validate_and_save_record(
            conn,
            user_id=uid,
            type_id=ta_id,
            quota_id=None,
            selected_days=[("2026-11-10", "FULL"), ("2026-11-11", "FULL"), ("2026-11-12", "AM")],
        )
        ta = conn.execute("SELECT * FROM leave_types WHERE id = ?", (ta_id,)).fetchone()
        # 2027-01-04 当天：01-03 批次剩余的 0.5 天已自动清除，01-04 批次的 1 天仍可用
        stats_jan4 = compute_accrual_type_stats(conn, uid, ta, today_iso="2027-01-04")
        assert stats_jan4["available_days"] == 1.0
        assert stats_jan4["expired_forfeited_total"] == 0.5

        # B 单位补休池（无时限，累计上限 5 天）
        tb_id = int(
            conn.execute(
                """
                INSERT INTO leave_types (user_id, name, quota_mode, min_unit, max_balance_warning)
                VALUES (?, 'B补休', 'accrual', 0.5, 5.0)
                """,
                (uid,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO leave_quotas (user_id, type_id, period_label, total_days, valid_from, valid_to) VALUES (?, ?, 'p1', 5.0, '2026-01-10', NULL)",
            (uid, tb_id),
        )
        conn.execute(
            "INSERT INTO leave_quotas (user_id, type_id, period_label, total_days, valid_from, valid_to) VALUES (?, ?, 'p2', 1.0, '2026-03-04', NULL)",
            (uid, tb_id),
        )
        recalculate_accrual_allocations(conn, uid, tb_id)
        tb = conn.execute("SELECT * FROM leave_types WHERE id = ?", (tb_id,)).fetchone()
        stats_b = compute_accrual_type_stats(conn, uid, tb, today_iso="2026-03-05")
        assert stats_b["available_days"] == 6.0
        assert stats_b["over_cap"] is True
        assert stats_b["over_cap_excess"] == 1.0

        dash = build_dashboard_data(conn, uid, today_iso="2026-03-05")
        assert any("B补休当前累计 6 天" in a["text"] for a in dash["alerts"])
