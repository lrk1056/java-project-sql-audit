"""后台作业管理：线程池执行 + 内存进度状态（SSE 推送用）。

作业的持久化记录在 SQLite jobs 表；实时进度额外保存在内存字典中，
供 SSE 通道读取。服务重启后未完成作业由 database.reset_stale_jobs() 标记。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional

from . import database

# 单线程足够（扫描为 IO+CPU 混合，批量分析自行管理并发）
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="audit-job")

# job_id -> 实时进度 dict
_progress: Dict[int, Dict[str, Any]] = {}
_cond = threading.Condition()


def _set_progress(job_id: int, **fields: Any) -> None:
    with _cond:
        prog = _progress.setdefault(job_id, {})
        prog.update(fields)
        _cond.notify_all()


def get_progress(job_id: int) -> Optional[Dict[str, Any]]:
    with _cond:
        p = _progress.get(job_id)
        return dict(p) if p else None


def wait_progress(job_id: int, after_seq: int, timeout: float = 15.0):
    """等待进度更新，返回 (progress_dict, seq)。用于 SSE 长轮询。"""
    with _cond:
        _cond.wait_for(
            lambda: (_progress.get(job_id, {}).get("seq", 0) > after_seq
                     or _progress.get(job_id, {}).get("status") in ("done", "error")),
            timeout=timeout,
        )
        p = _progress.get(job_id)
        return (dict(p) if p else None, p.get("seq", after_seq) if p else after_seq)


def start_job(job_type: str, payload: Dict[str, Any],
              worker: Callable[..., None], **worker_kwargs) -> int:
    """创建作业并在线程池中执行。

    worker 签名: worker(job_id, progress_cb, **kwargs)
    progress_cb 关键字参数会合并进进度 dict。
    """
    job_id = database.create_job(job_type, payload)
    _set_progress(job_id, seq=1, status="running", progress=0, message="作业已启动",
                  **({k: v for k, v in payload.items() if k in ("scanned_files", "found_sql")}))
    database.update_job(job_id, "running", 0, "作业已启动")

    def cb(**fields: Any) -> None:
        with _cond:
            prog = _progress.setdefault(job_id, {})
            prog["seq"] = prog.get("seq", 1) + 1
            prog.update(fields)
            _cond.notify_all()
            status = prog.get("status", "running")
            progress = int(prog.get("progress", 0))
            message = prog.get("message", "")
        # 同步持久化进度百分比/消息
        database.update_job(job_id, status, progress, message)

    def run() -> None:
        try:
            worker(job_id, cb, **worker_kwargs)
        except Exception as e:  # noqa: BLE001 — 后台作业兜底
            cb(status="error", progress=100, message=f"作业失败: {e}")
            database.update_job(job_id, "error", 100, f"作业失败: {e}")

    _executor.submit(run)
    return job_id
