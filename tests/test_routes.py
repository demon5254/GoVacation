from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, database


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "e2e_govacation.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(database, "DB_PATH", db_file)

    from app.main import app

    with TestClient(app) as tc:
        yield tc


def test_admin_and_normal_user_end_to_end_flows(client: TestClient):
    # 1. 未登录访问首页跳转到登录页
    res = client.get("/", follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == "/login"

    # 2. 登录页不提供自助注册接口
    login_html = client.get("/login")
    assert login_html.status_code == 200
    assert "GoVacation" in login_html.text

    # 3. 管理员 admin / demon5254 登录 -> 跳转到 /admin
    res = client.post(
        "/login",
        data={"username": "admin", "password": "demon5254"},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers["location"] == "/admin"

    # 管理员访问 /admin 查看服务器运行状态与初始密码提示
    admin_page = client.get("/admin")
    assert admin_page.status_code == 200
    assert "服务器基本运行情况" in admin_page.text
    assert "123456" in admin_page.text
    assert "刷新数据" in admin_page.text

    metrics = client.get("/admin/api/metrics")
    assert metrics.status_code == 200
    assert "cpu_percent" in metrics.json()

    # 管理员访问普通用户首页应被重定向回 /admin
    res_home = client.get("/", follow_redirects=False)
    assert res_home.status_code == 303
    assert res_home.headers["location"] == "/admin"

    # 4. 管理员创建独立用户 tom（无需手动填密码，默认 123456）
    res_create = client.post(
        "/admin/users",
        data={"username": "tom", "display_name": "汤姆"},
        follow_redirects=False,
    )
    assert res_create.status_code == 303

    admin_page2 = client.get("/admin")
    assert "tom" in admin_page2.text
    assert "创建时间：" in admin_page2.text
    assert "假期类型" not in admin_page2.text
    assert "有效记录" not in admin_page2.text
    assert "重置密码" in admin_page2.text
    assert "删除用户" in admin_page2.text

    # 管理员退出登录
    client.post("/logout", follow_redirects=False)

    # 5. 普通用户 tom 首次以初始密码 123456 登录 -> 跳转到 /?prompt_pwd=1 并提示修改密码
    res_tom = client.post(
        "/login",
        data={"username": "tom", "password": "123456"},
        follow_redirects=False,
    )
    assert res_tom.status_code == 303
    assert res_tom.headers["location"] == "/?prompt_pwd=1"

    # 普通用户访问 /admin 应被重定向回 /
    res_deny = client.get("/admin", follow_redirects=False)
    assert res_deny.status_code == 303
    assert res_deny.headers["location"] == "/"

    # 首次进入应看到改密提示、一键导入模板引导；顶部已去掉“记一笔”并有主页/菜单按钮
    home1 = client.get("/?prompt_pwd=1")
    assert home1.status_code == 200
    assert "首次登录请修改初始密码" in home1.text
    assert "一键导入基础模板" in home1.text
    assert "返回主页" in home1.text
    assert "打开菜单" in home1.text
    assert "记一笔" not in home1.text

    # 修改密码后，不再处于初始密码待改状态
    res_pwd = client.post(
        "/settings/account/password",
        data={
            "old_password": "123456",
            "new_password": "newpass888",
            "confirm_password": "newpass888",
            "next_url": "/",
        },
        follow_redirects=False,
    )
    assert res_pwd.status_code == 303
    home_after_pwd = client.get("/")
    assert "首次登录请修改初始密码" not in home_after_pwd.text

    # 一键导入（仅年假、病假、事假）
    res_imp = client.post("/onboarding/import", follow_redirects=True)
    assert res_imp.status_code == 200
    assert "年假" in res_imp.text
    assert "病假" in res_imp.text
    assert "事假" in res_imp.text

    # 6. 新建补休池类型并通过 +加补休（获得日）增加补休
    res_acc = client.post(
        "/settings/types",
        data={
            "name": "补休假",
            "color": "#0D9488",
            "quota_mode": "accrual",
            "min_unit": "0.5",
            "count_mode": "workday",
            "max_balance_warning": "5",
        },
        follow_redirects=True,
    )
    assert res_acc.status_code == 200
    assert "补休假" in res_acc.text

    home2 = client.get("/")
    assert "获得日" in home2.text
    assert "过期时效" in home2.text

    # 6.1 多选获得日 + 按月过期时效自动计算每个补休的失效日期
    with database.db_session() as conn:
        acc_type = conn.execute("SELECT id FROM leave_types WHERE name = '补休假'").fetchone()
        assert acc_type is not None
        acc_type_id = acc_type["id"]
    res_add_multi = client.post(
        f"/accrual/{acc_type_id}/add",
        data={
            "total_days": "1",
            "valid_from_dates": "2026-10-01,2026-10-02",
            "valid_months": "3",
            "note": "国庆加班",
            "next_url": f"/accrual/{acc_type_id}",
        },
        follow_redirects=True,
    )
    assert res_add_multi.status_code == 200
    assert "2027-01-01" in res_add_multi.text
    assert "2027-01-02" in res_add_multi.text
    assert 'data-auto-toast="10"' in res_add_multi.text
    assert "返回" in res_add_multi.text

    # 6.1.1 用补休请 1 天假，再直接在补休明细页取消休假，校验返回原页且展示彩色状态标签
    res_rec = client.post(
        "/records",
        json={
            "type_id": acc_type_id,
            "quota_id": None,
            "days": [{"date": "2026-12-15", "period": "FULL"}],
            "counts_split": True,
            "remark": "补休测试",
        },
    )
    assert res_rec.status_code == 200 and res_rec.json()["ok"] is True
    rec_id = res_rec.json()["record_id"]
    acc_detail = client.get(f"/accrual/{acc_type_id}")
    assert acc_detail.status_code == 200
    assert "取消休假" in acc_detail.text
    assert "tag-status-planned" in acc_detail.text

    res_cancel = client.post(
        f"/records/{rec_id}/cancel",
        data={"next_url": f"/accrual/{acc_type_id}"},
        follow_redirects=False,
    )
    assert res_cancel.status_code == 303
    assert res_cancel.headers["location"].startswith(f"/accrual/{acc_type_id}?")
    acc_after_cancel = client.get(f"/accrual/{acc_type_id}")
    assert "tag-status-cancelled" in acc_after_cancel.text

    # 6.2 固定周期假详情页有返回按钮且支持自定义到期提前提醒天数
    with database.db_session() as conn:
        q_row = conn.execute("SELECT id, type_id FROM leave_quotas WHERE period_label LIKE '%年度' LIMIT 1").fetchone()
        assert q_row is not None
        qid, annual_tid = q_row["id"], q_row["type_id"]
    q_detail = client.get(f"/quotas/{qid}")
    assert q_detail.status_code == 200
    assert "返回" in q_detail.text
    assert "修改本期" in q_detail.text
    assert "删除本期" in q_detail.text
    assert "modal-edit-quota" in q_detail.text
    assert "modal-delete-quota" in q_detail.text
    assert "到期提前提醒天数" in q_detail.text

    t_page = client.get("/settings/types")
    assert t_page.status_code == 200
    assert "假期类型设置" in t_page.text
    assert "modal-create-type" in t_page.text

    q_page = client.get("/settings/quotas")
    assert q_page.status_code == 200
    assert "每期额度管理" in q_page.text
    assert "modal-create-quota" in q_page.text
    assert 'data-default-days="5"' in q_page.text
    assert 'data-cycle-type="year"' in q_page.text

    # 关闭年假到期提醒（remind_days_before=0）后，首页不再弹出年假到期预警
    client.post(
        f"/settings/quotas/{qid}/update",
        data={
            "period_label": "2026年度",
            "total_days": "5",
            "max_splits": "2",
            "valid_from": "2026-01-01",
            "valid_to": "2026-12-31",
            "extend_to": "",
            "extend_max_days": "",
            "remind_days_before": "0",
            "note": "",
            "next_url": f"/quotas/{qid}",
        },
    )
    with database.db_session() as conn:
        rem_row = conn.execute("SELECT remind_days_before FROM leave_types WHERE id = ?", (annual_tid,)).fetchone()
        assert rem_row["remind_days_before"] == 0

    # 6.3 账号页面修改“用户名”并校验“账户”/二次改密弹窗文案
    acc_page = client.get("/settings/account")
    assert acc_page.status_code == 200
    assert "账户" in acc_page.text
    assert "用户名" in acc_page.text
    assert "modal-confirm-password-update" in acc_page.text

    res_prof = client.post(
        "/settings/account/profile",
        data={"display_name": "汤姆猫"},
        follow_redirects=True,
    )
    assert res_prof.status_code == 200
    assert "汤姆猫" in res_prof.text
    assert "用户名已更新" in res_prof.text

    # 7. 节假日设置支持滑动连续日历与多选日期批量保存
    hol_page = client.get("/settings/holidays")
    assert hol_page.status_code == 200
    assert "cal-scroll-viewport" in hol_page.text

    res_hol = client.post(
        "/settings/holidays/custom",
        data={
            "year": "2026",
            "target_dates": "2026-06-10,2026-06-11,2026-06-12",
            "day_type": "holiday",
            "name": "公司团建假",
        },
        follow_redirects=True,
    )
    assert res_hol.status_code == 200
    assert "2026-06-10" in res_hol.text
    assert "2026-06-11" in res_hol.text
    assert "2026-06-12" in res_hol.text

    # 8. 访问休假登记、日历视图、日历数据 API、休假记录、设置各子页均正常 200
    for path in (
        "/records/new",
        "/records",
        "/calendar",
        "/api/calendar-view-data?year=2026&month=12",
        "/settings/types",
        "/settings/quotas",
        "/settings/holidays",
        "/settings/account",
        "/api/calendar-picker-data?year=2026&month=12",
        "/settings/export/csv",
        "/favicon.ico",
        "/static/img/favicon-32x32.png",
        "/static/img/apple-touch-icon.png",
    ):
        r = client.get(path)
        assert r.status_code == 200, f"Path {path} returned {r.status_code}"

    cal_api = client.get("/api/calendar-view-data?year=2026&month=6").json()
    assert cal_api["holidays"]["2026-06-10"]["name"] == "公司团建假"


def test_admin_pagination_reset_and_delete_user_with_data(client: TestClient):
    # 管理员登录
    client.post("/login", data={"username": "admin", "password": "demon5254"})

    # 批量创建 12 个用户测试分页（默认每页 10 条）
    for i in range(1, 13):
        r = client.post(
            "/admin/users",
            data={"username": f"user{i:02d}", "display_name": f"用户{i}"},
            follow_redirects=False,
        )
        assert r.status_code == 303

    page1 = client.get("/admin?page=1")
    assert page1.status_code == 200
    assert "第 1 / 2 页" in page1.text
    assert "user12" in page1.text
    assert "user03" in page1.text
    assert "user02" not in page1.text

    page2 = client.get("/admin?page=2")
    assert page2.status_code == 200
    assert "第 2 / 2 页" in page2.text
    assert "user02" in page2.text
    assert "user01" in page2.text

    # 给 user01 导入数据并新增请假记录，测试删除用户不会触发外键 RESTRICT 失败
    client.post("/logout")
    client.post("/login", data={"username": "user01", "password": "123456"})
    client.post("/onboarding/import")
    # 改一次密码
    client.post(
        "/settings/account/password",
        data={
            "old_password": "123456",
            "new_password": "custom999",
            "confirm_password": "custom999",
        },
    )
    client.post("/logout")

    # 管理员重置 user01 密码 -> 恢复 123456 且要求首次改密
    client.post("/login", data={"username": "admin", "password": "demon5254"})
    with database.db_session() as conn:
        u1 = conn.execute("SELECT id FROM users WHERE username = 'user01'").fetchone()
        assert u1 is not None
        u1_id = u1["id"]

    res_reset = client.post(f"/admin/users/{u1_id}/reset-password", data={"page": "2"}, follow_redirects=False)
    assert res_reset.status_code == 303
    client.post("/logout")

    # 验证重置后能用 123456 登录并提示改密
    res_login_again = client.post(
        "/login", data={"username": "user01", "password": "123456"}, follow_redirects=False
    )
    assert res_login_again.status_code == 303
    assert res_login_again.headers["location"] == "/?prompt_pwd=1"
    client.post("/logout")

    # 管理员删除已有业务数据的 user01
    client.post("/login", data={"username": "admin", "password": "demon5254"})
    res_del = client.post(f"/admin/users/{u1_id}/delete", data={"page": "2"}, follow_redirects=True)
    assert res_del.status_code == 200
    assert "已删除账号 user01" in res_del.text
    with database.db_session() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE id = ?", (u1_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM leave_types WHERE user_id = ?", (u1_id,)).fetchone() is None


def test_cycle_auto_renew_and_other_leave_flow(client: TestClient):
    from app.services.leave_engine import ensure_auto_renew_quotas

    # 创建并登录测试用户
    client.post("/login", data={"username": "admin", "password": "demon5254"})
    client.post("/admin/users", data={"username": "cyc_user", "display_name": "周期用户"})
    client.post("/logout")
    client.post("/login", data={"username": "cyc_user", "password": "123456"})
    client.post("/onboarding/import")

    # 1. 创建按月自动续期、按季自动续期、以及关闭自动续期的固定假
    client.post(
        "/settings/types",
        data={
            "name": "月度育儿假",
            "color": "#059669",
            "quota_mode": "fixed",
            "cycle_type": "month",
            "auto_renew": "1",
            "min_unit": "0.5",
            "count_mode": "workday",
            "default_days": "1",
            "create_current_quota": "1",
        },
    )
    client.post(
        "/settings/types",
        data={
            "name": "季度福利假",
            "color": "#4F46E5",
            "quota_mode": "fixed",
            "cycle_type": "quarter",
            "auto_renew": "1",
            "min_unit": "1.0",
            "count_mode": "workday",
            "default_days": "2",
        },
    )
    client.post(
        "/settings/types",
        data={
            "name": "手动周期假",
            "color": "#64748B",
            "quota_mode": "fixed",
            "cycle_type": "month",
            "auto_renew": "",
            "min_unit": "1.0",
            "count_mode": "workday",
            "default_days": "1",
        },
    )

    with database.db_session() as conn:
        uid = conn.execute("SELECT id FROM users WHERE username = 'cyc_user'").fetchone()["id"]
        # 模拟跨月/跨季/跨年到达 2027-01-05，自动生成新周期额度
        created1 = ensure_auto_renew_quotas(conn, uid, today_iso="2027-01-05")
        assert created1 == 3  # 年假(2027年度)、月度育儿假(2027年01月)、季度福利假(2027年Q1)
        # 幂等校验：再次调用不重复生成
        created2 = ensure_auto_renew_quotas(conn, uid, today_iso="2027-01-15")
        assert created2 == 0

        labels = {
            r["period_label"]
            for r in conn.execute("SELECT period_label FROM leave_quotas WHERE user_id = ?", (uid,)).fetchall()
        }
        assert "2027年度" in labels
        assert "2027年01月" in labels
        assert "2027年Q1" in labels
        # 关闭自动续期的类型不会被自动生成
        manual_tid = conn.execute(
            "SELECT id FROM leave_types WHERE user_id = ? AND name = '手动周期假'", (uid,)
        ).fetchone()["id"]
        assert conn.execute("SELECT COUNT(*) FROM leave_quotas WHERE type_id = ?", (manual_tid,)).fetchone()[0] == 0

    # 2. 首页“随请随记”显示「其他假」卡片并支持一键登记婚假（自定义名称与颜色、不计拆分）
    home = client.get("/")
    assert home.status_code == 200
    assert "其他假" in home.text
    assert "modal-other-leave" in home.text

    res_other = client.post(
        "/records/other",
        json={
            "custom_name": "婚假",
            "custom_color": "#DC2626",
            "days": [
                {"date": "2026-12-21", "period": "FULL"},
                {"date": "2026-12-22", "period": "FULL"},
                {"date": "2026-12-23", "period": "FULL"},
            ],
            "remark": "领证",
        },
    )
    assert res_other.status_code == 200
    assert res_other.json()["ok"] is True
    other_rec_id = res_other.json()["record_id"]

    # 在休假记录、日历视图、CSV 中均按自定义名称「婚假」和颜色「#DC2626」展示，且不污染假期类型设置页
    recs_page = client.get("/records")
    assert "婚假" in recs_page.text
    assert "#DC2626" in recs_page.text

    cal_json = client.get("/api/calendar-view-data?year=2026&month=12").json()
    assert cal_json["by_date"]["2026-12-21"][0]["type_name"] == "婚假"
    assert cal_json["by_date"]["2026-12-21"][0]["type_color"] == "#DC2626"

    types_page = client.get("/settings/types")
    assert "__其他假__" not in types_page.text

    csv_resp = client.get("/settings/export/csv")
    assert "婚假" in csv_resp.text

    edit_page = client.get(f"/records/{other_rec_id}/edit")
    assert edit_page.status_code == 200
    assert "custom-name-input" in edit_page.text
    assert "婚假" in edit_page.text


def test_user_and_admin_sqlite_export_and_import_isolation(client: TestClient, tmp_path: Path):
    import sqlite3

    # 管理员创建两个独立用户 alice 和 bob
    client.post("/login", data={"username": "admin", "password": "demon5254"})
    client.post("/admin/users", data={"username": "alice", "display_name": "爱丽丝"})
    client.post("/admin/users", data={"username": "bob", "display_name": "鲍勃"})
    client.post("/logout")

    # bob 先录入自己的专属假期，用来验证 alice 导入不会影响 bob
    client.post("/login", data={"username": "bob", "password": "123456"})
    client.post("/onboarding/import")
    client.post(
        "/settings/types",
        data={
            "name": "鲍勃专属假",
            "color": "#059669",
            "quota_mode": "unlimited",
            "min_unit": "1.0",
            "count_mode": "workday",
        },
    )
    client.post("/logout")

    # alice 登录、导入模板、登记一条「婚假」，然后下载个人 SQLite 快照
    client.post("/login", data={"username": "alice", "password": "123456"})
    client.post("/onboarding/import")
    res_other = client.post(
        "/records/other",
        json={
            "custom_name": "婚假",
            "custom_color": "#DC2626",
            "days": [{"date": "2026-12-18", "period": "FULL"}],
            "remark": "备份前记录",
        },
    )
    assert res_other.status_code == 200 and res_other.json()["ok"] is True

    export_resp = client.get("/settings/export/db")
    assert export_resp.status_code == 200
    snap_bytes = export_resp.content
    assert snap_bytes.startswith(b"SQLite format 3\x00")

    # 校验普通用户导出的快照完全隔离了 bob 和 admin
    snap_file = tmp_path / "alice_snap.db"
    snap_file.write_bytes(snap_bytes)
    sconn = sqlite3.connect(str(snap_file))
    usernames_in_snap = {r[0] for r in sconn.execute("SELECT username FROM users").fetchall()}
    pwd_hashes = {r[0] for r in sconn.execute("SELECT password_hash FROM users").fetchall()}
    sconn.close()
    assert usernames_in_snap == {"alice"}
    assert pwd_hashes == {"REDACTED"}

    # alice 在快照后又新增了一个假期类型「临时新增假」
    client.post(
        "/settings/types",
        data={
            "name": "临时新增假",
            "color": "#2563EB",
            "quota_mode": "unlimited",
            "min_unit": "1.0",
            "count_mode": "workday",
        },
    )
    assert "临时新增假" in client.get("/settings/types").text

    # 上传非法文件应被拦截且不破坏现有数据
    bad_resp = client.post(
        "/settings/import/db",
        files={"db_file": ("bad.db", b"not a sqlite file", "application/octet-stream")},
        follow_redirects=True,
    )
    assert bad_resp.status_code == 200
    assert "文件格式无效" in bad_resp.text
    assert "临时新增假" in client.get("/settings/types").text

    # alice 导入此前快照 -> 应恢复到快照时刻（「婚假」仍在，「临时新增假」消失），且保持登录
    imp_resp = client.post(
        "/settings/import/db",
        files={"db_file": ("alice_snap.db", snap_bytes, "application/octet-stream")},
        follow_redirects=True,
    )
    assert imp_resp.status_code == 200
    assert "快照导入成功" in imp_resp.text
    assert "临时新增假" not in client.get("/settings/types").text
    assert "婚假" in client.get("/records").text
    client.post("/logout")

    # 校验 bob 的数据丝毫未受 alice 导入影响
    client.post("/login", data={"username": "bob", "password": "123456"})
    assert "鲍勃专属假" in client.get("/settings/types").text
    client.post("/logout")

    # 管理员整库导出与整库恢复校验
    client.post("/login", data={"username": "admin", "password": "demon5254"})
    full_exp = client.get("/admin/export/db")
    assert full_exp.status_code == 200
    assert full_exp.content.startswith(b"SQLite format 3\x00")
    full_imp = client.post(
        "/admin/import/db",
        files={"db_file": ("full.db", full_exp.content, "application/octet-stream")},
        follow_redirects=True,
    )
    assert full_imp.status_code == 200
    assert "整库快照恢复成功" in full_imp.text
    client.post("/logout")

    # 删除本期额度测试：删除当前自动续期周期的额度后，返回首页不会立刻自动重建
    client.post("/login", data={"username": "alice", "password": "123456"})
    with database.db_session() as conn:
        q_row = conn.execute(
            "SELECT id, period_label FROM leave_quotas WHERE user_id = (SELECT id FROM users WHERE username = 'alice') LIMIT 1"
        ).fetchone()
        assert q_row is not None
        alice_qid = q_row["id"]
    res_del_q = client.post(
        f"/settings/quotas/{alice_qid}/delete",
        data={"next_url": "/", "err_url": f"/quotas/{alice_qid}"},
        follow_redirects=True,
    )
    assert res_del_q.status_code == 200
    assert "已删除该周期额度" in res_del_q.text
    # 再次访问首页，不应立即自动重建已删除的当期额度
    client.get("/")
    with database.db_session() as conn:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM leave_quotas WHERE user_id = (SELECT id FROM users WHERE username = 'alice')"
        ).fetchone()[0]
        assert cnt == 0

    # 假期类型设置：新建带默认额度的临时类型 -> 直接一键删除（连带清理未使用额度）
    client.post(
        "/settings/types",
        data={
            "name": "待删测试假",
            "color": "#64748B",
            "quota_mode": "fixed",
            "cycle_type": "year",
            "default_days": "3",
            "create_current_quota": "1",
        },
    )
    with database.db_session() as conn:
        tmp_t = conn.execute(
            "SELECT id FROM leave_types WHERE user_id = (SELECT id FROM users WHERE username = 'alice') AND name = '待删测试假'"
        ).fetchone()
        assert tmp_t is not None
        tmp_tid = tmp_t["id"]
    res_del_t = client.post(f"/settings/types/{tmp_tid}/delete", follow_redirects=True)
    assert res_del_t.status_code == 200
    assert "已删除假期类型「待删测试假」" in res_del_t.text
    assert "待删测试假" not in client.get("/settings/types").text
    client.post("/logout")

    # 管理员自助修改密码校验
    client.post("/login", data={"username": "admin", "password": "demon5254"})
    bad_pwd = client.post(
        "/admin/password",
        data={"old_password": "wrong", "new_password": "AdminNew999", "confirm_password": "AdminNew999"},
        follow_redirects=True,
    )
    assert "当前管理员密码不正确" in bad_pwd.text

    ok_pwd = client.post(
        "/admin/password",
        data={"old_password": "demon5254", "new_password": "AdminNew999", "confirm_password": "AdminNew999"},
        follow_redirects=True,
    )
    assert ok_pwd.status_code == 200
    assert "管理员密码已更新" in ok_pwd.text
    client.post("/logout")

    # 旧密码应失效，新密码可正常登录后台
    old_login = client.post("/login", data={"username": "admin", "password": "demon5254"})
    assert old_login.status_code == 401
    new_login = client.post(
        "/login", data={"username": "admin", "password": "AdminNew999"}, follow_redirects=False
    )
    assert new_login.status_code == 303
    assert new_login.headers["location"] == "/admin"


