"""单条 SQL 诊断报告（Markdown 四段式）。

安全：报告只含主机/端口/用户名/库名/版本与 SQL、诊断结论；
绝不包含数据库密码或任何连接凭据。
"""
from __future__ import annotations

from typing import Any, Dict, List

SEVERITY_LABEL = {"critical": "严重", "warning": "警告", "info": "提示"}


def render_analysis_markdown(record: Dict[str, Any]) -> str:
    """record 为 database.get_analysis 返回的分析记录。"""
    evidence: Dict[str, Any] = record.get("evidence") or {}
    diagnosis: Dict[str, Any] = record.get("diagnosis") or {}
    meta = evidence.get("meta") or {}

    lines: List[str] = []
    lines.append("# SQL 索引诊断报告")
    lines.append("")
    if meta:
        lines.append(
            f"- 目标库：`{meta.get('host')}:{meta.get('port')}` / "
            f"库 `{meta.get('database')}` / 用户 `{meta.get('user')}` / "
            f"MySQL `{meta.get('mysql_version')}`"
        )
    lines.append(f"- 分析模式：{'深度分析' if record.get('mode') == 'deep' else '基础分析'}")
    lines.append(f"- 分析时间：{record.get('created_at', '')}")
    if record.get("placeholder_count"):
        lines.append(f"- 占位符：原 SQL 含 {record['placeholder_count']} 个 `?`，"
                     f"已自动填充为安全字面量后执行 EXPLAIN（不产生真实数据变更）")
    lines.append("")

    # ---------- 一、待分析 SQL ----------
    lines.append("## 一、待分析 SQL")
    lines.append("")
    lines.append("```sql")
    lines.append((record.get("filled_sql") or record.get("sql_text") or "").strip())
    lines.append("```")
    lines.append("")

    # ---------- 二、执行计划诊断 ----------
    lines.append("## 二、执行计划诊断（EXPLAIN）")
    lines.append("")
    explains = evidence.get("explain") or []
    if explains:
        cols = ["id", "select_type", "table", "type", "possible_keys", "key",
                "key_len", "ref", "rows", "Extra"]
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "---|" * len(cols))
        for row in explains:
            cells = []
            for c in cols:
                v = row.get(c)
                cells.append("" if v is None else str(v))
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
        # 表规模
        tables = evidence.get("tables") or {}
        if tables:
            lines.append("**涉及表规模：**")
            lines.append("")
            lines.append("| 表 | 引擎 | 估算行数 | 数据(MB) | 索引(MB) | 现有索引 |")
            lines.append("|---|---|---|---|---|---|")
            for tname, info in tables.items():
                grouped: Dict[str, List[str]] = {}
                for ic in (info.get("index_columns") or []):
                    grouped.setdefault(ic.get("INDEX_NAME", "?"), []).append(
                        ic.get("COLUMN_NAME", "?"))
                idx_names = ", ".join(f"{n}({', '.join(cs)})"
                                      for n, cs in grouped.items()) or "（无）"
                lines.append(
                    f"| `{tname}` | {info.get('engine', '')} | "
                    f"{info.get('row_count_estimate', '?')} | "
                    f"{info.get('data_size_mb', '?')} | "
                    f"{info.get('index_size_mb', '?')} | {idx_names} |"
                )
            lines.append("")
        if evidence.get("optimizer_trace"):
            lines.append("> 已采集 optimizer_trace 深度信息（用于 RANGE 分析）。")
            lines.append("")
        if evidence.get("benchmark"):
            bm = evidence["benchmark"]
            elapsed = bm.get("elapsed_seconds", bm.get("elapsed_ms", "?"))
            lines.append(f"> 基准执行耗时：{elapsed} 秒"
                         f"（MAX_EXECUTION_TIME 保护，超时自动中断）。")
            lines.append("")
    else:
        lines.append("（未获取到 EXPLAIN 结果）")
        lines.append("")

    # ---------- 三、根因定位 ----------
    lines.append("## 三、根因定位（规则诊断）")
    lines.append("")
    findings = diagnosis.get("findings") or []
    if not findings:
        lines.append("未发现明显问题：该 SQL 的执行计划健康。")
        lines.append("")
    else:
        for i, f in enumerate(findings, 1):
            sev = SEVERITY_LABEL.get(f.get("severity"), f.get("severity", ""))
            lines.append(f"### {i}. [{sev}] {f.get('title', '')}")
            lines.append("")
            lines.append(f"- **规则**：{f.get('rule_id', '')}")
            lines.append(f"- **证据**：{f.get('evidence', '')}")
            lines.append(f"- **建议**：{f.get('suggestion', '')}")
            lines.append("")

    # ---------- 四、优化方案 ----------
    lines.append("## 四、优化方案")
    lines.append("")
    ddls = diagnosis.get("index_ddls") or []
    if ddls:
        lines.append("### 4.1 索引建议")
        lines.append("")
        lines.append("> 以下 DDL 仅供参考，执行前请在测试库验证：")
        lines.append("> 1) 确认列名与表名；2) 评估写入放大与磁盘空间；"
                     "3) 大表建议使用 pt-osc / gh-ost 在线变更。")
        lines.append("")
        for d in ddls:
            lines.append(f"**目标表 `{d.get('table', '')}`** — {d.get('rationale', '')}")
            lines.append("")
            lines.append("```sql")
            lines.append(d.get("ddl", ""))
            lines.append("```")
            lines.append("")
    rewrites = diagnosis.get("rewrites") or []
    if rewrites:
        lines.append("### 4.2 SQL 重写建议")
        lines.append("")
        for r in rewrites:
            lines.append(f"- **{r.get('title', '')}**：{r.get('reason', '')}")
            if r.get("sql_template"):
                lines.append("")
                lines.append("```sql")
                lines.append(r["sql_template"])
                lines.append("```")
        lines.append("")
    cfg = diagnosis.get("config_advice") or []
    if cfg:
        lines.append("### 4.3 配置/参数建议")
        lines.append("")
        for c in cfg:
            lines.append(f"- {c}")
        lines.append("")
    gates = diagnosis.get("version_gates") or []
    for g in gates:
        lines.append(f"> ⚠️ 版本兼容：{g}")
        lines.append("")

    # ---------- 五、预期效果 ----------
    lines.append("## 五、预期效果")
    lines.append("")
    effect = diagnosis.get("expected_effect") or {}
    if effect.get("summary"):
        lines.append(effect["summary"])
        lines.append("")
    for item in effect.get("items", []):
        lines.append(f"- {item}")
    if effect.get("items"):
        lines.append("")

    lines.append("---")
    lines.append("*本报告由 SQL 审计平台自动生成，全部诊断基于只读 EXPLAIN/元数据采集，"
                 "未对数据库执行任何写操作。*")
    return "\n".join(lines)
