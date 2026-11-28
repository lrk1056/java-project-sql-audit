"""第一步提取流水线编排：文件扫描 → 实体预扫描 → 逐文件解析 → 统计。

对外主入口：extract_project(project_path, progress_cb=None)
返回 {entries, stats, errors}。
"""
from __future__ import annotations

import hashlib
from collections import Counter
from typing import Callable, Dict, List, Optional

from . import entities, java_annotations, java_common, java_jdbc, java_wrapper, scanner, xml_mapper
from .scanner import SourceFile

ProgressCb = Optional[Callable[..., None]]


def _hash_sql(sql: str) -> str:
    return hashlib.md5(sql.strip().encode("utf-8")).hexdigest()


def extract_project(project_path: str, progress_cb: ProgressCb = None) -> Dict:
    def progress(**kw):
        if progress_cb:
            progress_cb(**kw)

    files: List[SourceFile] = list(scanner.scan_files(project_path))
    total_files = len(files) or 1

    # 预扫描实体（@TableName / @TableField）
    progress(status="running", progress=2, message="正在索引实体类…",
             scanned_files=0, found_sql=0, total_files=len(files))
    entity_index = entities.build_index(files)

    entries: List[Dict] = []
    errors: List[str] = []

    for idx, sf in enumerate(files):
        progress(
            status="running",
            progress=5 + int(90 * idx / total_files),
            message=f"扫描 {sf.rel_path}",
            scanned_files=idx,
            found_sql=len(entries),
            current_file=sf.rel_path,
            total_files=len(files),
        )
        try:
            content = java_common.read_text(sf.abs_path)
        except OSError as e:
            errors.append(f"{sf.rel_path}: 无法读取 ({e})")
            continue

        # 各解析器独立容错：单个解析器失败不影响同文件其他来源
        parsers = []
        if sf.abs_path.endswith(".xml"):
            parsers = [("xml", lambda: xml_mapper.extract_from_xml(sf.abs_path, sf.rel_path, content))]
        else:
            parsers = [
                ("annotation", lambda: java_annotations.extract_from_java(sf.abs_path, sf.rel_path, content)),
                ("wrapper", lambda: java_wrapper.extract_from_java(sf.abs_path, sf.rel_path, content, entity_index)),
                ("jdbc", lambda: java_jdbc.extract_from_java(sf.abs_path, sf.rel_path, content)),
            ]
        for name, fn in parsers:
            try:
                entries += fn()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{sf.rel_path}[{name}]: {type(e).__name__}: {e}")

    # 分配 id 与哈希
    by_type = Counter(e["source_type"] for e in entries)
    sql_counter = Counter(e["sql"] for e in entries)
    for i, e in enumerate(entries, start=1):
        e["id"] = i
        e["sql_hash"] = _hash_sql(e["sql"])

    top5 = [{"sql": s, "count": c} for s, c in sql_counter.most_common(5)]
    stats = {
        "total": len(entries),
        "unique": len(sql_counter),
        "duplicate": len(entries) - len(sql_counter),
        "by_source": dict(by_type),
        "top5": top5,
        "file_count": len(files),
        "error_count": len(errors),
        "errors": errors[:50],
    }

    progress(status="done", progress=100, message=f"完成：发现 {len(entries)} 条 SQL",
             scanned_files=len(files), found_sql=len(entries), total_files=len(files))
    return {"entries": entries, "stats": stats}
