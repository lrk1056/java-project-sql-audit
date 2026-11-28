"""FastAPI 应用入口。

路由模块随实现进度挂载：
- /api/health        健康检查
- /api/db-profiles   数据库连接配置（Task 2）
- /api/projects      项目扫描与 SQL 条目（Task 5）
- /api/analyses      索引分析（Task 9）
- /                  前端静态页面
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, database
from .routers import analyses, profiles, projects

config.ensure_dirs()
database.init_db()
database.reset_stale_jobs()

app = FastAPI(title="SQL 审计平台", version="1.0.0")

app.include_router(projects.router)
app.include_router(profiles.router)
app.include_router(analyses.router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """兜底异常处理：返回 JSON 业务错误而不是 500 HTML。"""
    return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.get("/api/health")
def health():
    return {"ok": True, "app": "sql-audit-platform", "version": "1.0.0"}


# 前端静态文件（挂载在最后，避免覆盖 /api 路由）
if config.FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="frontend")
