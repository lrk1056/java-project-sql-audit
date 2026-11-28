"""项目扫描与第一步结果 API。

- POST   /api/projects/scan             启动扫描作业（后台线程 + SSE 进度）
- POST   /api/projects/resolve-folder   拖拽文件夹名 → 反查本机绝对路径
- GET    /api/local/dirs                目录浏览（前端兜底选择文件夹）
- GET    /api/jobs/{job_id}/stream      SSE 进度推送
- GET    /api/jobs/{job_id}             作业状态（断线轮询兜底）
- GET    /api/projects                  项目列表（含最近扫描统计）
- GET    /api/projects/{id}/scans       项目的扫描历史
- GET    /api/scans/{id}                扫描详情（含 stats）
- GET    /api/scans/{id}/entries        SQL 条目（搜索/来源过滤/去重/分页）
- DELETE /api/projects/{id}             删除项目（级联 scans/entries/analyses）
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from datetime import datetime

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse

from .. import config, database, jobs
from ..extractor import extract as extract_mod
from ..extractor import git_utils
from ..reports import html_report, md_report

router = APIRouter(prefix="/api", tags=["projects"])


# ==================== 扫描作业 ====================

def _validate_project_path(raw_path: str) -> str:
    """校验本机项目路径：必须绝对路径、存在且为目录。"""
    if not raw_path or not raw_path.strip():
        raise HTTPException(status_code=400, detail="项目路径不能为空")
    path = os.path.abspath(os.path.expanduser(raw_path.strip()))
    if not os.path.isabs(path):
        raise HTTPException(status_code=400, detail=f"请输入绝对路径：{path}")
    if not os.path.exists(path):
        raise HTTPException(status_code=400, detail=f"路径不存在：{path}")
    if not os.path.isdir(path):
        raise HTTPException(status_code=400, detail=f"路径不是目录：{path}")
    return path


# ==================== 拖拽文件夹解析 ====================
# 浏览器安全限制：拖拽文件夹只能拿到「名称」，拿不到本机绝对路径。
# 这里遍历用户主目录（及外接磁盘等额外根）建立「文件夹名 → 路径」索引后反查，
# 并提供 /api/local/dirs 目录浏览接口作为前端兜底选择。

import threading
import time as _time

# RLock：同步重建时 rebuild() 会在持有锁的同一线程内再次加锁，必须可重入
_folder_index_lock = threading.RLock()
_folder_index_cache: Dict[str, list] = {}   # 文件夹名 -> 去重后的绝对路径列表
_folder_index_built_at: float = 0.0


def _index_excluded(name: str) -> bool:
    """目录名是否在排除列表（不区分大小写）。"""
    return name.lower() in config.FOLDER_INDEX_EXCLUDES


def _iter_candidate_dirs(root: Path, depth: int):
    """遍历 root 下最多 depth 层的子目录（跳过隐藏目录与排除目录）。"""
    if depth < 1:
        return
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            if _index_excluded(entry.name):
                continue
        except OSError:
            continue
        yield entry
        if depth > 1:
            yield from _iter_candidate_dirs(entry, depth - 1)


def _build_folder_index() -> Dict[str, list]:
    """遍历所有索引根，构建「文件夹名 -> 绝对路径列表」映射。"""
    index: Dict[str, list] = {}
    roots = [(Path.home(), config.FOLDER_INDEX_DEPTH)]
    for extra in config.FOLDER_INDEX_EXTRA_ROOTS:
        p = Path(extra)
        if p.is_dir():
            # 额外根（如 /Volumes）下第一层是卷/挂载点，额外 +1 层保证同样深度
            roots.append((p, config.FOLDER_INDEX_DEPTH + 1))
    for root, depth in roots:
        for d in _iter_candidate_dirs(root, depth):
            # 记录目录自身；路径统一 resolve 处理符号链接
            try:
                resolved = str(d.resolve())
            except OSError:
                resolved = str(d)
            index.setdefault(d.name, [])
            if resolved not in index[d.name]:
                index[d.name].append(resolved)
    return index


def _get_folder_index() -> Dict[str, list]:
    """带 TTL 的索引缓存；过期后后台线程重建，本次先用旧索引返回。"""
    global _folder_index_cache, _folder_index_built_at
    with _folder_index_lock:
        fresh = (_time.time() - _folder_index_built_at) < config.FOLDER_INDEX_TTL_SECONDS
        if _folder_index_cache and fresh:
            return _folder_index_cache
        # 缓存为空（首次）时同步构建，保证首次调用可用
        # 缓存过期但存在旧值时后台异步重建，避免阻塞请求
        stale = dict(_folder_index_cache)
        built_at = _folder_index_built_at

        def rebuild():
            global _folder_index_cache, _folder_index_built_at
            try:
                new_index = _build_folder_index()
                with _folder_index_lock:
                    _folder_index_cache = new_index
                    _folder_index_built_at = _time.time()
            except Exception:
                pass  # 重建失败时保留旧索引

        if stale:
            threading.Thread(target=rebuild, daemon=True, name="folder-index-rebuild").start()
            return stale
        rebuild()
        return _folder_index_cache


def _resolve_folder_candidates(folder_name: str) -> list:
    """按名称在文件夹索引中查找，返回候选绝对路径列表。"""
    name = folder_name.strip().strip("/")
    if not name or name in (".", ".."):
        return []
    index = _get_folder_index()
    return list(index.get(name, []))


@router.post("/projects/resolve-folder")
def resolve_folder(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """拖拽文件夹解析：浏览器只能拿到文件夹名称，这里按名称反查绝对路径。"""
    folder_name = str(payload.get("name", ""))
    if not folder_name.strip():
        raise HTTPException(status_code=400, detail="文件夹名称不能为空")
    hits = _resolve_folder_candidates(folder_name)
    return {"ok": True, "name": folder_name.strip().strip("/"), "candidates": hits}


@router.get("/local/dirs")
def list_local_dirs(path: Optional[str] = Query(default=None)):
    """目录浏览兜底：列出指定目录的子目录（供前端内置文件浏览器使用）。

    不传 path 时返回「起始位置列表」：主目录 + 各磁盘根 + 常用子目录。
    仅列目录、不读文件内容，无路径穿越风险。
    """
    if not path:
        home = Path.home()
        starts = [{"path": str(home), "label": "主目录", "icon": "🏠"}]
        # macOS / Linux 磁盘根
        for vol in Path("/Volumes").iterdir() if Path("/Volumes").is_dir() else []:
            try:
                if vol.is_dir() and not vol.name.startswith("."):
                    starts.append({"path": str(vol), "label": vol.name, "icon": "💾"})
            except OSError:
                continue
        # 主目录下的一层常用目录作为快捷入口
        for d in _iter_candidate_dirs(home, 1):
            starts.append({"path": str(d), "label": d.name, "icon": "📁"})
        return {"ok": True, "current": None, "items": starts, "parent": None}

    cur = Path(os.path.expanduser(path.strip()))
    if not cur.is_absolute():
        raise HTTPException(status_code=400, detail="必须是绝对路径")
    if not cur.is_dir():
        raise HTTPException(status_code=400, detail=f"目录不存在：{cur}")
    items = [
        {"path": str(d.resolve()), "label": d.name}
        for d in _iter_candidate_dirs(cur, 1)
    ]
    parent = str(cur.parent) if cur.parent != cur else None
    return {"ok": True, "current": str(cur), "items": items, "parent": parent}


def _run_scan(job_id: int, cb, project_id: int, scan_id: int, path: str) -> None:
    """扫描作业体：提取 → 入库 → 更新 scan/project 状态。"""
    # 提取器自带的 done 进度仅表示内存提取完成，入库后才是真正完成，
    # 这里将其降级为 running，避免前端提前拉取结果。
    def wrapped_cb(**fields: Any) -> None:
        if fields.get("status") == "done":
            fields["status"] = "running"
            fields["progress"] = 95
            fields["message"] = "提取完成，正在写入结果…"
        cb(**fields)

    try:
        result = extract_mod.extract_project(path, progress_cb=wrapped_cb)
    except Exception as e:  # noqa: BLE001
        database.fail_scan(scan_id, str(e))
        cb(status="error", progress=100, message=f"扫描失败: {e}")
        return

    entries = result["entries"]
    stats = result["stats"]
    for e in entries:
        e["scan_id"] = scan_id
        e["project_id"] = project_id
    database.insert_entries(entries)

    # 记录扫描时所在的 git 分支（非 git 仓库则为空串，不阻断扫描）
    git_branch = ""
    try:
        git_branch = git_utils.detect_git_branch(path) or ""
    except Exception:  # noqa: BLE001
        git_branch = ""

    database.finish_scan(scan_id, stats["total"], stats["unique"], stats, git_branch=git_branch)
    database.touch_project(project_id)
    cb(
        status="done",
        progress=100,
        message=f"扫描完成：发现 {stats['total']} 条 SQL（去重后 {stats['unique']} 条）",
        scanned_files=stats["file_count"],
        found_sql=stats["total"],
        scan_id=scan_id,
        project_id=project_id,
        stats=stats,
    )


@router.post("/projects/scan")
def start_scan(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    path = _validate_project_path(str(payload.get("path", "")))
    name = Path(path).name
    project_id = database.upsert_project(name, path)
    scan_id = database.create_scan(project_id)
    job_id = jobs.start_job(
        "scan",
        {"project_id": project_id, "scan_id": scan_id, "path": path},
        _run_scan,
        project_id=project_id,
        scan_id=scan_id,
        path=path,
    )
    return {"ok": True, "job_id": job_id, "project_id": project_id, "scan_id": scan_id}


@router.get("/jobs/{job_id}")
def get_job(job_id: int) -> Dict[str, Any]:
    job = database.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="作业不存在")
    prog = jobs.get_progress(job_id) or {}
    return {"job": job, "progress": prog}


@router.get("/jobs/{job_id}/stream")
async def stream_job(job_id: int):
    """SSE：推送作业进度直到 done/error。"""
    if not database.get_job(job_id):
        raise HTTPException(status_code=404, detail="作业不存在")

    async def event_gen():
        seq = 0
        # 连接建立时先推一次当前状态
        prog = jobs.get_progress(job_id)
        if prog:
            seq = prog.get("seq", 0)
            yield f"data: {json.dumps(prog, ensure_ascii=False)}\n\n"
        while True:
            prog, seq = await asyncio.to_thread(jobs.wait_progress, job_id, seq, 20.0)
            if prog is None:
                # 服务重启等场景：作业已不在内存
                job = database.get_job(job_id) or {}
                yield f"data: {json.dumps({'status': job.get('status', 'error'), 'progress': 100, 'message': job.get('message', '作业状态丢失')}, ensure_ascii=False)}\n\n"
                break
            yield f"data: {json.dumps(prog, ensure_ascii=False)}\n\n"
            if prog.get("status") in ("done", "error"):
                break

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ==================== 项目 / 扫描 / 条目查询 ====================

@router.get("/projects")
def list_projects() -> Dict[str, Any]:
    return {"items": database.list_projects()}


@router.get("/projects/{project_id}/scans")
def list_project_scans(project_id: int) -> Dict[str, Any]:
    if not database.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    return {"items": database.list_scans(project_id)}


@router.get("/scans/{scan_id}")
def get_scan(scan_id: int) -> Dict[str, Any]:
    scan = database.get_scan(scan_id)
    if not scan:
        raise HTTPException(status_code=404, detail="扫描记录不存在")
    return scan


@router.get("/scans/{scan_id}/entries")
def list_entries(
    scan_id: int,
    keyword: str = Query("", description="关键词（SQL/文件/方法名）"),
    source_type: str = Query("", description="来源类型过滤"),
    deduped: bool = Query(False, description="去重视图（按 SQL 哈希）"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> Dict[str, Any]:
    if not database.get_scan(scan_id):
        raise HTTPException(status_code=404, detail="扫描记录不存在")
    result = database.list_entries(
        scan_id, keyword=keyword, source_type=source_type,
        deduped=deduped, page=page, page_size=page_size,
    )
    result["scan_id"] = scan_id
    return result


@router.delete("/projects/{project_id}")
def delete_project(project_id: int) -> Dict[str, Any]:
    if not database.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    database.delete_project(project_id)
    return {"ok": True}


# ==================== 报告导出 ====================

@router.get("/scans/{scan_id}/export")
def export_scan(scan_id: int, format: str = Query("html", pattern="^(html|md)$")):
    """导出扫描报告（html 自包含单文件 / md），落盘 data/exports/ 并下载。"""
    scan = database.get_scan(scan_id)
    if not scan:
        raise HTTPException(status_code=404, detail="扫描记录不存在")
    project = database.get_project(scan["project_id"]) or {}
    entries = database.query_all(
        "SELECT * FROM sql_entries WHERE scan_id = ? ORDER BY id", (scan_id,)
    )
    data = {
        "project_name": project.get("name", "Java 项目"),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "git_branch": scan.get("git_branch", "") or "",
        "entries": entries,
    }
    config.ensure_dirs()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if format == "html":
        content = html_report.render_scan_html(data)
        out_path = config.EXPORT_DIR / f"scan_{scan_id}_{ts}.html"
        media = "text/html; charset=utf-8"
    else:
        content = md_report.render_scan_markdown(data)
        out_path = config.EXPORT_DIR / f"scan_{scan_id}_{ts}.md"
        media = "text/markdown; charset=utf-8"
    out_path.write_text(content, encoding="utf-8")
    return FileResponse(
        str(out_path), media_type=media, filename=out_path.name
    )
