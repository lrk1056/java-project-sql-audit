"""规则诊断编排：证据 → 结构解析 → 规则 → 建议 → 统一诊断 JSON。"""
from __future__ import annotations

from typing import Any, Dict

from . import advisor, rules
from .sql_structure import parse_sql_structure

SEVERITY_ORDER = {"critical": 3, "warning": 2, "info": 1}


def diagnose(evidence: Dict[str, Any], filled_sql: str) -> Dict[str, Any]:
    """对一条 SQL 的探测证据做规则诊断。

    返回：
    {
      findings: [...],            # 问题列表（已按严重级排序）
      index_ddls: [...],          # 索引建议 DDL
      rewrites: [...],            # SQL 重写建议
      config_advice: [...],
      expected_effect: {...},
      version_gates: [...],
      summary: {critical, warning, info, total, max_severity}
    }
    """
    st = parse_sql_structure(filled_sql)
    findings = rules.run_rules(evidence, st)
    advice = advisor.advise(evidence, st, findings)

    # 内部字段（_candidate 等）不出现在输出中
    clean_findings = [
        {k: v for k, v in f.items() if not k.startswith("_")}
        for f in findings
    ]
    clean_findings.sort(
        key=lambda f: (-SEVERITY_ORDER.get(f["severity"], 0), f["rule_id"])
    )

    counts = {"critical": 0, "warning": 0, "info": 0}
    for f in clean_findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    max_sev = "none"
    for sev in ("critical", "warning", "info"):
        if counts.get(sev):
            max_sev = sev
            break

    return {
        "findings": clean_findings,
        "index_ddls": advice["index_ddls"],
        "rewrites": advice["rewrites"],
        "config_advice": advice["config_advice"],
        "expected_effect": advice["expected_effect"],
        "version_gates": advice["version_gates"],
        "summary": {
            "critical": counts["critical"],
            "warning": counts["warning"],
            "info": counts["info"],
            "total": len(clean_findings),
            "max_severity": max_sev,
        },
    }
