from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import APP_NAME, APP_VERSION, BASE_DIR
from app.database import db_session, init_db
from app.deps import RedirectException
from app.routers import admin, auth, calendar_view, dashboard, records, settings
from app.services.holidays import ensure_default_holidays


class CachedStaticFiles(StaticFiles):
    """为本地静态资源添加长缓存头，优化 3M 带宽下的移动端二次访问速度。"""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=604800"
        return response


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with db_session() as conn:
        ensure_default_holidays(conn)
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

# 内置 GZip 压缩（免 Nginx 直连时也能大幅压缩页面与静态资源流量）
app.add_middleware(GZipMiddleware, minimum_size=500)

app.mount(
    "/static",
    CachedStaticFiles(directory=str(BASE_DIR / "app" / "static")),
    name="static",
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico():
    return FileResponse(
        str(BASE_DIR / "app" / "static" / "favicon.ico"),
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=604800"},
    )


@app.exception_handler(RedirectException)
async def redirect_exception_handler(_request: Request, exc: RedirectException):
    return RedirectResponse(exc.url, status_code=303)


app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(dashboard.router)
app.include_router(records.router)
app.include_router(calendar_view.router)
app.include_router(settings.router)
