from __future__ import annotations

import math
import re
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from app.config import ADMIN_USERNAME, DEFAULT_USER_INITIAL_PASSWORD, SESSION_COOKIE_NAME
from app.database import backup_sqlite
from app.deps import get_db, require_admin, templates
from app.security import hash_password, hash_token, verify_password
from app.services.backup_service import MAX_IMPORT_BYTES, BackupImportError, restore_full_sqlite
from app.services.sysinfo import collect_server_metrics

router = APIRouter(prefix="/admin")

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{2,32}$")
DEFAULT_PAGE_SIZE = 10


def _build_page_numbers(current: int, total: int) -> list[int | None]:
    """生成带省略号的分页页码序列。"""
    if total <= 7:
        return list(range(1, total + 1))
    pages: list[int | None] = [1]
    left = max(2, current - 1)
    right = min(total - 1, current + 1)
    if left > 2:
        pages.append(None)
    pages.extend(range(left, right + 1))
    if right < total - 1:
        pages.append(None)
    pages.append(total)
    return pages


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def admin_home(
    request: Request,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    conn: sqlite3.Connection = Depends(get_db),
):
    admin = require_admin(request, conn)
    metrics = collect_server_metrics(conn)

    size = max(5, min(50, page_size))
    total_users = int(
        conn.execute("SELECT COUNT(*) FROM users WHERE is_admin = 0").fetchone()[0]
    )
    total_pages = max(1, math.ceil(total_users / size))
    cur_page = max(1, min(page, total_pages))
    offset = (cur_page - 1) * size

    users = conn.execute(
        """
        SELECT id, username, display_name, is_active, must_change_password, created_at
        FROM users
        WHERE is_admin = 0
        ORDER BY id DESC
        LIMIT ? OFFSET ?
        """,
        (size, offset),
    ).fetchall()

    return templates.TemplateResponse(
        request,
        "admin/index.html",
        {
            "admin": admin,
            "metrics": metrics,
            "users": [dict(u) for u in users],
            "total_users": total_users,
            "page": cur_page,
            "page_size": size,
            "total_pages": total_pages,
            "page_numbers": _build_page_numbers(cur_page, total_pages),
            "default_initial_password": DEFAULT_USER_INITIAL_PASSWORD,
            "msg": request.query_params.get("msg", ""),
            "err": request.query_params.get("err", ""),
        },
    )


@router.get("/api/metrics", response_class=JSONResponse)
def admin_metrics_api(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    require_admin(request, conn)
    return JSONResponse(collect_server_metrics(conn))


@router.post("/users")
def admin_create_user(
    request: Request,
    username: str = Form(...),
    display_name: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_admin(request, conn)
    uname = username.strip()
    dname = display_name.strip() or uname

    if uname.lower() == ADMIN_USERNAME:
        return RedirectResponse(f"/admin?err={quote('不能使用保留账号名 admin')}", status_code=303)
    if not USERNAME_RE.match(uname):
        return RedirectResponse(
            f"/admin?err={quote('用户名需为 2-32 位字母、数字或 _ . -')}", status_code=303
        )

    exists = conn.execute("SELECT 1 FROM users WHERE lower(username) = lower(?)", (uname,)).fetchone()
    if exists:
        return RedirectResponse(f"/admin?err={quote(f'用户名 {uname} 已存在')}", status_code=303)

    conn.execute(
        """
        INSERT INTO users (
            username, password_hash, display_name, is_admin, is_active,
            onboarding_dismissed, must_change_password
        )
        VALUES (?, ?, ?, 0, 1, 0, 1)
        """,
        (uname, hash_password(DEFAULT_USER_INITIAL_PASSWORD), dname),
    )
    msg = f"已成功创建账号：{uname}（初始密码 {DEFAULT_USER_INITIAL_PASSWORD}，首次登录将提示修改密码）"
    return RedirectResponse(f"/admin?msg={quote(msg)}", status_code=303)


@router.post("/users/{uid}/toggle")
def admin_toggle_user(
    request: Request,
    uid: int,
    page: int = Form(1),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_admin(request, conn)
    target = conn.execute("SELECT id, username, is_active FROM users WHERE id = ? AND is_admin = 0", (uid,)).fetchone()
    if target is None:
        return RedirectResponse(f"/admin?page={page}&err={quote('用户不存在')}", status_code=303)

    new_active = 0 if target["is_active"] == 1 else 1
    conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_active, uid))
    if new_active == 0:
        conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (uid,))
    action_text = "已启用" if new_active == 1 else "已停用"
    uname_val = target["username"]
    return RedirectResponse(f"/admin?page={page}&msg={quote(f'账号 {uname_val} {action_text}')}", status_code=303)


@router.post("/users/{uid}/reset-password")
def admin_reset_password(
    request: Request,
    uid: int,
    page: int = Form(1),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_admin(request, conn)
    target = conn.execute("SELECT id, username FROM users WHERE id = ? AND is_admin = 0", (uid,)).fetchone()
    if target is None:
        return RedirectResponse(f"/admin?page={page}&err={quote('用户不存在')}", status_code=303)

    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 1 WHERE id = ?",
        (hash_password(DEFAULT_USER_INITIAL_PASSWORD), uid),
    )
    conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (uid,))
    uname_val = target["username"]
    msg = f"已将账号 {uname_val} 的密码重置为初始密码 {DEFAULT_USER_INITIAL_PASSWORD}，下次登录将提示修改"
    return RedirectResponse(f"/admin?page={page}&msg={quote(msg)}", status_code=303)


@router.post("/users/{uid}/delete")
def admin_delete_user(
    request: Request,
    uid: int,
    page: int = Form(1),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_admin(request, conn)
    target = conn.execute("SELECT id, username FROM users WHERE id = ? AND is_admin = 0", (uid,)).fetchone()
    if target is None:
        return RedirectResponse(f"/admin?page={page}&err={quote('用户不存在')}", status_code=303)

    # 按外键依赖顺序彻底清理该用户全部业务数据，避免 ON DELETE RESTRICT 冲突
    conn.execute(
        "DELETE FROM leave_record_allocations WHERE record_id IN (SELECT id FROM leave_records WHERE user_id = ?)",
        (uid,),
    )
    conn.execute("DELETE FROM leave_record_days WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM leave_records WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM leave_quotas WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM leave_types WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM users WHERE id = ? AND is_admin = 0", (uid,))

    uname_val = target["username"]
    return RedirectResponse(f"/admin?page={page}&msg={quote(f'已删除账号 {uname_val} 及其全部数据')}", status_code=303)


@router.post("/password")
def admin_change_own_password(
    request: Request,
    old_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    admin = require_admin(request, conn)
    if not verify_password(old_password, admin["password_hash"]):
        return RedirectResponse(f"/admin?err={quote('当前管理员密码不正确')}", status_code=303)
    if len(new_password) < 6:
        return RedirectResponse(f"/admin?err={quote('新密码长度不能少于 6 位')}", status_code=303)
    if new_password != confirm_password:
        return RedirectResponse(f"/admin?err={quote('两次输入的新密码不一致')}", status_code=303)

    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new_password), admin["id"]))
    # 清理该管理员的其他登录会话，保留当前会话避免被踢出
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if raw_token:
        conn.execute(
            "DELETE FROM user_sessions WHERE user_id = ? AND token_hash != ?",
            (admin["id"], hash_token(raw_token)),
        )
    return RedirectResponse(f"/admin?msg={quote('管理员密码已更新，下次请使用新密码登录')}", status_code=303)


@router.get("/export/db")
def admin_export_full_db(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    require_admin(request, conn)
    tmp_dir = Path(tempfile.gettempdir()) / "govacation_backups"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = tmp_dir / f"govacation_full_{stamp}.db"
    backup_sqlite(dest)
    return FileResponse(
        path=str(dest),
        media_type="application/octet-stream",
        filename=f"govacation_full_{stamp}.db",
    )


@router.post("/import/db")
async def admin_import_full_db(
    request: Request,
    db_file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    require_admin(request, conn)
    if not db_file.filename:
        return RedirectResponse(f"/admin?err={quote('请选择要恢复的整库 SQLite (.db) 文件')}", status_code=303)

    tmp_dir = Path(tempfile.gettempdir()) / "govacation_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    tmp_path = tmp_dir / f"admin_restore_{stamp}.db"

    try:
        total = 0
        with open(tmp_path, "wb") as out:
            while True:
                chunk = await db_file.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMPORT_BYTES:
                    raise BackupImportError("备份文件超过 20 MB 上限，无法恢复。")
                out.write(chunk)
        # 先提交/释放当前只读事务再做整库覆盖
        conn.commit()
        restore_full_sqlite(tmp_path)
    except BackupImportError as exc:
        return RedirectResponse(f"/admin?err={quote(str(exc))}", status_code=303)
    finally:
        await db_file.close()
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return RedirectResponse(
        f"/admin?msg={quote('整库快照恢复成功（已自动留存恢复前备份），如会话变更请重新登录')}",
        status_code=303,
    )
