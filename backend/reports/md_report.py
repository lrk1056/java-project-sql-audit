"""第一步扫描结果 Markdown 报告。"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List


def render_scan_markdown(data: Dict[str, Any]) -> str:
    entries: List[Dict[str, Any]] = data.get("entries", [])
    project_name = data.get("project_name", "Java 项目")
    generated_at = data.get("generated_at", "")
    git_branch = data.get("git_branch", "") or ""

    total = len(entries)
    sql_counter = Counter(e["sql"] for e in entries)
    unique_count = len(sql_counter)
    type_counter = Counter(e["source_type"] for e in entries)

    lines: List[str] = []
    lines.append(f"# SQL 提取报告 · {project_name}")
    lines.append("")
    lines.append(f"- 生成时间：{generated_at}")
    if git_branch:
        lines.append(f"- Git 分支：**{git_branch}**")
    lines.append(f"- SQL 总数：**{total}**")
    lines.append(f"- 去重后：**{unique_count}**")
    lines.append(f"- 重复条目：**{total - unique_count}**")
    lines.append("")
    lines.append("## 来源分布")
    lines.append("")
    lines.append("| 来源类型 | 数量 |")
    lines.append("| --- | --- |")
    for t, c in type_counter.most_common():
        lines.append(f"| {t} | {c} |")
    lines.append("")

    # 去重列表（相同 SQL 合并，附出现次数与位置）
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for e in entries:
        groups.setdefault(e["sql"], []).append(e)

    lines.append(f"## SQL 清单（去重后 {unique_count} 条）")
    lines.append("")
    for i, (sql, group) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1])), 1):
        first = group[0]
        count = len(group)
        locs = []
        for e in group:
            loc = f"`{e['file_path']}` {e.get('location', '')}".strip()
            if loc not in locs:
                locs.append(loc)
        lines.append(f"### {i}. {first['source_type']}" + (f"（出现 {count} 次）" if count > 1 else ""))
        lines.append("")
        lines.append("```sql")
        lines.append(sql)
        lines.append("```")
        lines.append("")
        for loc in locs[:10]:
            lines.append(f"- {loc}")
        if len(locs) > 10:
            lines.append(f"- ……另有 {len(locs) - 10} 处")
        lines.append("")

    return "\n".join(lines)
