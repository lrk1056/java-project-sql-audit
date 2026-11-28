"""第二步索引分析 API：单条分析、批量分析（后台作业）、历史、汇总、报告导出。"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import config, database, jobs
from ..analyzer import diagnosis as diagnosis_mod
from ..analyzer import report as report_mod
from ..analyzer.placeholder import fill_placeholders
from ..analyzer.sql_probe import (
    ProbeConnectionError,
    ProbeError,
    SqlRejectedError,
    classify_sql,
    probe,
)

router = APIRouter(prefix="/api", tags=["analyses"])


# ==================== 数据模型 ====================

class AnalyzeRequest(BaseModel):
    sql_entry_id: Optional[int] = None
    sql_text: Optional[str] = None
    project_id: Optional[int] = None
    profile_id: int
    database_name: Optional[str] = None   # 覆盖 profile 的默认库
    deep_trace: bool = False
    benchmark: bool = False


class BatchAnalyzeRequest(BaseModel):
    profile_id: int
    scan_id: Optional[int] = None
    deep_trace: bool = False
    benchmark: bool = False


# ==================== 核心流程 ====================

def _profile_for_probe(profile: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "host": profile["host"],
        "port": profile["port"],
        "username": profile["username"],
        "password": profile.get("password") or "",
        "database_name": profile.get("database_name") or "",
    }


def run_analysis(*, sql_text: str, project_id: Optional[int],
                 sql_entry_id: Optional[int], profile: Dict[str, Any],
                 database_override: Optional[str], deep_trace: bool,
                 benchmark: bool) -> Dict[str, Any]:
    """执行一次完整分析并持久化；任何失败都落库为 error/rejected 记录。"""
    mode = "deep" if (deep_trace or benchmark) else "basic"
    base_record: Dict[str, Any] = {
        "project_id": project_id,
        "sql_entry_id": sql_entry_id,
        "sql_text": sql_text,
        "profile_id": profile["id"],
        "database_name": database_override or profile.get("database_name") or "",
        "mode": mode,
    }

    # 1) 只读白名单
    _kind, rejected = classify_sql(sql_text)
    if rejected:
        base_record.update(status="rejected", error=rejected, evidence={}, diagnosis={})
        aid = database.create_analysis(base_record)
        return database.get_analysis(aid)

    # 2) 占位符填充
    filled, ph_count = fill_placeholders(sql_text)

    # 3) 证据采集（连接/执行失败不抛出，落库 error）
    try:
        evidence = probe(
            _profile_for_probe(profile), filled,
            deep_trace=deep_trace, benchmark=benchmark,
            timeout_ms=config.PROBE_READ_TIMEOUT_MS,
            database=database_override or profile.get("database_name") or None,
        )
    except SqlRejectedError as e:
        base_record.update(status="rejected", error=str(e), filled_sql=filled,
                           placeholder_count=ph_count, evidence={}, diagnosis={})
        aid = database.create_analysis(base_record)
        return database.get_analysis(aid)
    except ProbeConnectionError as e:
        base_record.update(status="error", error=f"数据库连接失败：{e}",
                           filled_sql=filled, placeholder_count=ph_count,
                           evidence={}, diagnosis={})
        aid = database.create_analysis(base_record)
        return database.get_analysis(aid)
    except ProbeError as e:
        base_record.update(status="error", error=f"探测失败：{e}",
                           filled_sql=filled, placeholder_count=ph_count,
                           evidence={}, diagnosis={})
        aid = database.create_analysis(base_record)
        return database.get_analysis(aid)

    # 4) 规则诊断
    diag = diagnosis_mod.diagnose(evidence, filled)

    base_record.update(
        status="ok", error="", filled_sql=filled, placeholder_count=ph_count,
        evidence=evidence, diagnosis=diag,
        database_name=(evidence.get("meta") or {}).get("database")
        or base_record["database_name"],
    )
    aid = database.create_analysis(base_record)
    return database.get_analysis(aid)


# ==================== 单条分析 ====================

@router.post("/analyses")
def create_analysis(req: AnalyzeRequest) -> Dict[str, Any]:
    profile = database.get_profile(req.profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="数据库配置不存在，请先在「数据库配置」中创建")

    project_id = req.project_id
    sql_text = (req.sql_text or "").strip()
    entry_id = req.sql_entry_id
    if entry_id is not None:
        entry = database.get_entry(entry_id)
        if not entry:
            raise HTTPException(status_code=404, detail="SQL 条目不存在")
        # 页面上编辑过的 SQL 优先；未编辑则用条目原始 SQL
        if not sql_text:
            sql_text = entry["sql"]
        project_id = entry["project_id"]
    elif not sql_text:
        raise HTTPException(status_code=400, detail="缺少 sql_entry_id 或 sql_text")

    record = run_analysis(
        sql_text=sql_text, project_id=project_id, sql_entry_id=entry_id,
        profile=profile, database_override=req.database_name,
        deep_trace=req.deep_trace, benchmark=req.benchmark,
    )
    # 安全：响应中剔除任何密码痕迹（probe meta 本身不含密码，这里双保险）
    record.pop("password", None)
    return record


@router.get("/sql-entries/{entry_id}")
def get_sql_entry(entry_id: int) -> Dict[str, Any]:
    entry = database.get_entry(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="SQL 条目不存在")
    return entry


@router.get("/sql-entries/{entry_id}/analyses")
def entry_analyses(entry_id: int) -> Dict[str, Any]:
    if not database.get_entry(entry_id):
        raise HTTPException(status_code=404, detail="SQL 条目不存在")
    return {"items": database.list_entry_analyses(entry_id)}


@router.get("/analyses/{analysis_id}")
def get_analysis(analysis_id: int) -> Dict[str, Any]:
    record = database.get_analysis(analysis_id)
    if not record:
        raise HTTPException(status_code=404, detail="分析记录不存在")
    return record


@router.get("/analyses/{analysis_id}/export")
def export_analysis(analysis_id: int):
    record = database.get_analysis(analysis_id)
    if not record:
        raise HTTPException(status_code=404, detail="分析记录不存在")
    md = report_mod.render_analysis_markdown(record)
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(
        content=md, media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="sql-analysis-{analysis_id}.md"'},
    )


# ==================== 批量分析 ====================

@router.post("/projects/{project_id}/analyze-batch")
def analyze_batch(project_id: int, req: BatchAnalyzeRequest) -> Dict[str, Any]:
    project = database.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    profile = database.get_profile(req.profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="数据库配置不存在")

    scan_id = req.scan_id
    if scan_id is None:
        scans = database.list_scans(project_id)
        if not scans:
            raise HTTPException(status_code=400, detail="该项目还没有扫描记录，请先执行第一步")
        scan_id = scans[0]["id"]
    else:
        scan = database.get_scan(scan_id)
        if not scan or scan["project_id"] != project_id:
            raise HTTPException(status_code=404, detail="扫描记录不存在或不属于该项目")

    entries = database.scan_deduped_entries(scan_id)
    if not entries:
        raise HTTPException(status_code=400, detail="该扫描没有可分析的 SQL 条目")

    payload = {
        "project_id": project_id, "scan_id": scan_id,
        "profile_id": req.profile_id, "total": len(entries),
        "deep_trace": req.deep_trace, "benchmark": req.benchmark,
    }
    job_id = jobs.start_job(
        "analyze-batch", payload, _run_batch,
        project_id=project_id, scan_id=scan_id, entries=entries,
        profile=profile, database_override=None,
        deep_trace=req.deep_trace, benchmark=req.benchmark,
    )
    return {"job_id": job_id, "total": len(entries)}


def _run_batch(job_id: int, cb, *, project_id: int, scan_id: int,
               entries: List[Dict[str, Any]], profile: Dict[str, Any],
               database_override: Optional[str], deep_trace: bool,
               benchmark: bool) -> None:
    total = len(entries)
    done = 0
    ok = 0
    failed = 0
    lock = threading.Lock()

    def _work(entry: Dict[str, Any]) -> None:
        nonlocal done, ok, failed
        try:
            record = run_analysis(
                sql_text=entry["sql"], project_id=project_id,
                sql_entry_id=entry["id"], profile=profile,
                database_override=database_override,
                deep_trace=deep_trace, benchmark=benchmark,
            )
            with lock:
                if record["status"] == "ok":
                    ok += 1
                else:
                    failed += 1
        except Exception as e:  # 单条失败不影响整批
            with lock:
                failed += 1
            # 落库 error 记录
            try:
                database.create_analysis({
                    "project_id": project_id, "sql_entry_id": entry["id"],
                    "sql_text": entry["sql"], "profile_id": profile["id"],
                    "database_name": profile.get("database_name", ""),
                    "mode": "deep" if (deep_trace or benchmark) else "basic",
                    "status": "error", "error": f"分析异常：{e}",
                    "evidence": {}, "diagnosis": {},
                })
            except Exception:
                pass
        finally:
            with lock:
                done += 1
                cur = done
        cb(progress=int(cur * 100 / total),
           message=f"已分析 {cur}/{total}（成功 {ok}，失败 {failed}）",
           analyzed=cur, succeeded=ok, failed=failed)

    cb(progress=0, message=f"开始批量分析，共 {total} 条去重 SQL",
       analyzed=0, succeeded=0, failed=0)
    with ThreadPoolExecutor(max_workers=config.BATCH_CONCURRENCY) as pool:
        list(pool.map(_work, entries))

    cb(status="done", progress=100,
       message=f"批量分析完成：共 {total} 条，成功 {ok}，失败 {failed}",
       analyzed=total, succeeded=ok, failed=failed)


# ==================== 批量汇总 ====================

@router.get("/scans/{scan_id}/analysis-summary")
def analysis_summary(
    scan_id: int,
    severity: str = Query("", description="按严重级过滤：critical/warning/info/none/error/rejected，逗号分隔"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> Dict[str, Any]:
    if not database.get_scan(scan_id):
        raise HTTPException(status_code=404, detail="扫描记录不存在")
    rows = database.list_scan_analyses(scan_id)
    counts = {"critical": 0, "warning": 0, "info": 0, "none": 0,
              "error": 0, "rejected": 0}
    problem_entries: List[Dict[str, Any]] = []
    for r in rows:
        if r["status"] in ("error", "rejected"):
            counts[r["status"]] += 1
            problem_entries.append({
                "analysis_id": r["id"], "sql_entry_id": r["sql_entry_id"],
                "file_path": r.get("file_path"), "line_no": r.get("line_no"),
                "source_type": r.get("source_type"), "sql": r.get("entry_sql"),
                "status": r["status"], "max_severity": r["status"],
                "error": r.get("error", ""),
            })
            continue
        summary = (r.get("diagnosis") or {}).get("summary") or {}
        sev = summary.get("max_severity", "none")
        counts[sev] = counts.get(sev, 0) + 1
        problem_entries.append({
            "analysis_id": r["id"], "sql_entry_id": r["sql_entry_id"],
            "file_path": r.get("file_path"), "line_no": r.get("line_no"),
            "source_type": r.get("source_type"), "sql": r.get("entry_sql"),
            "status": "ok", "max_severity": sev,
            "total_findings": summary.get("total", 0),
        })
    order = {"critical": 0, "error": 1, "rejected": 2, "warning": 3,
             "info": 4, "none": 5}
    problem_entries.sort(key=lambda x: order.get(x["max_severity"], 9))

    # 按 severity 过滤
    if severity:
        allowed = set(s.strip() for s in severity.split(",") if s.strip())
        problem_entries = [e for e in problem_entries if e["max_severity"] in allowed]

    # 分页
    total = len(problem_entries)
    start = (page - 1) * page_size
    end = start + page_size
    page_items = problem_entries[start:end]

    return {
        "scan_id": scan_id, "analyzed": len(rows),
        "counts": counts, "problem_entries": page_items,
        "total": total, "page": page, "page_size": page_size,
    }
