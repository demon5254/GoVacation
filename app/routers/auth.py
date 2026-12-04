from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import ADMIN_USERNAME, SESSION_COOKIE_NAME, SESSION_EXPIRE_DAYS
from app.deps import get_current_user_optional, get_db, templates
from app.security import generate_session_token, hash_token, login_limiter, verify_password

router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    user = get_current_user_optional(request, conn)
    if user is not None:
        if user["username"] == ADMIN_USERNAME or user["is_admin"] == 1:
            return RedirectResponse("/admin", status_code=303)
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": request.query_params.get("error", ""), "username": ""},
    )


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    uname = username.strip()
    client_ip = request.client.host if request.client else "unknown"
    limit_key = f"{client_ip}:{uname.lower()}"

    blocked, retry_after = login_limiter.is_blocked(limit_key)
    if blocked:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "error": f"登录失败次数过多，请 {retry_after} 秒后再试。",
                "username": uname,
            },
            status_code=429,
        )

    user = conn.execute("SELECT * FROM users WHERE username = ?", (uname,)).fetchone()
    if user is None or not verify_password(password, user["password_hash"]):
        login_limiter.record_failure(limit_key)
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "用户名或密码错误。", "username": uname},
            status_code=401,
        )

    if user["is_active"] != 1:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "该账号已被管理员停用。", "username": uname},
            status_code=403,
        )

    login_limiter.reset(limit_key)

    # 清理过期会话并签发新会话
    conn.execute("DELETE FROM user_sessions WHERE expires_at <= datetime('now', 'localtime')")
    raw_token, token_hash_val, expires_at = generate_session_token()
    conn.execute(
        "INSERT INTO user_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (token_hash_val, user["id"], expires_at),
    )

    # 明确分流：admin 进入后台管理页，普通用户进入个人假期首页（首次使用初始密码时触发改密提醒）
    if user["username"] == ADMIN_USERNAME:
        target_url = "/admin"
    elif user["must_change_password"] == 1:
        target_url = "/?prompt_pwd=1"
    else:
        target_url = "/"
    resp = RedirectResponse(target_url, status_code=303)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=SESSION_EXPIRE_DAYS * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return resp


@router.post("/logout")
@router.get("/logout")
def logout(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if raw_token:
        conn.execute("DELETE FROM user_sessions WHERE token_hash = ?", (hash_token(raw_token),))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return resp
