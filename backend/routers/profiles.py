"""数据库连接配置管理 API（Task 2）。

- GET/POST/PUT/DELETE /api/db-profiles
- POST /api/db-profiles/{id}/test   测试连接
- POST /api/db-profiles/test        直接用表单数据测试（未保存时）

安全约定：密码永远不随响应返回（仅返回 has_password 布尔）；
密码不写入日志、报告。
"""
from __future__ import annotations

from typing import Optional

import pymysql
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import config, database

router = APIRouter(prefix="/api/db-profiles", tags=["db-profiles"])


class ProfileIn(BaseModel):
    name: str = Field(..., min_length=1)
    host: str = Field(..., min_length=1)
    port: int = 3306
    username: str = ""
    password: Optional[str] = None  # 编辑时留空 = 不修改
    database_name: str = ""


def _profile_to_conn_kwargs(profile: dict, database_override: Optional[str] = None) -> dict:
    return dict(
        host=profile["host"],
        port=int(profile["port"]),
        user=profile["username"],
        password=profile.get("password") or "",
        database=database_override or profile.get("database_name") or None,
        charset="utf8mb4",
        connect_timeout=config.DB_CONNECT_TIMEOUT,
    )


def test_connection(profile: dict, database_override: Optional[str] = None) -> dict:
    """尝试连接，返回 {ok, mysql_version, database}；失败抛 HTTPException(400)。"""
    try:
        conn = pymysql.connect(**_profile_to_conn_kwargs(profile, database_override))
    except pymysql.err.OperationalError as e:
        code = e.args[0] if e.args else None
        msg = e.args[1] if len(e.args) > 1 else str(e)
        if code in (1045, 1698):
            hint = "用户名或密码错误（认证失败）"
        elif code in (2003, 2006):
            hint = "无法连接到主机（检查 host/port、网络、防火墙）"
        elif code == 1049:
            hint = "数据库不存在（检查库名）"
        elif code == 1044:
            hint = "账号无该库访问权限"
        else:
            hint = "连接失败"
        raise HTTPException(status_code=400, detail=f"{hint}: {msg}")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"连接失败: {e}")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            version = cur.fetchone()[0]
            cur.execute("SELECT DATABASE()")
            current_db = cur.fetchone()[0]
        return {"ok": True, "mysql_version": version, "database": current_db}
    finally:
        conn.close()


@router.get("")
def list_profiles():
    items = database.list_profiles()
    for p in items:
        p["is_default"] = bool(p.get("is_default", 0))
    return {"items": items}


@router.post("/{profile_id}/default")
def set_default(profile_id: int):
    if not database.get_profile(profile_id):
        raise HTTPException(status_code=404, detail="配置不存在")
    database.set_default_profile(profile_id)
    return {"ok": True}


@router.post("")
def create_profile(data: ProfileIn):
    if database.query_one("SELECT id FROM db_profiles WHERE name = ?", (data.name,)):
        raise HTTPException(status_code=400, detail=f"配置名称已存在: {data.name}")
    pid = database.create_profile(data.model_dump())
    return {"ok": True, "id": pid}


@router.put("/{profile_id}")
def update_profile(profile_id: int, data: ProfileIn):
    if not database.get_profile(profile_id):
        raise HTTPException(status_code=404, detail="配置不存在")
    database.update_profile(profile_id, data.model_dump())
    return {"ok": True}


@router.delete("/{profile_id}")
def delete_profile(profile_id: int):
    if not database.get_profile(profile_id):
        raise HTTPException(status_code=404, detail="配置不存在")
    database.delete_profile(profile_id)
    return {"ok": True}


@router.post("/{profile_id}/test")
def test_saved_profile(profile_id: int, body: Optional[dict] = None):
    profile = database.get_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="配置不存在")
    override = (body or {}).get("database")
    return test_connection(profile, override)


class TestBody(BaseModel):
    host: str
    port: int = 3306
    username: str = ""
    password: str = ""
    database_name: str = ""


@router.post("/test")
def test_unsaved(data: TestBody):
    """未保存的表单数据直接试连。"""
    return test_connection(data.model_dump())
