"""诊断规则：SQL 结构 + EXPLAIN 证据 + 表结构 → findings。

每条 finding：
  {rule_id, severity: critical|warning|info, title, evidence, suggestion, table}

大表阈值：EXPLAIN rows 或 information_schema 估算行数 >= BIG_TABLE_ROWS 视为大表。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .sql_structure import Condition, SqlStructure

BIG_TABLE_ROWS = 1000
HUGE_TABLE_ROWS = 100_000
LOW_SELECTIVITY = 0.05


# ==================== 证据辅助 ====================

def version_major(evidence: Dict[str, Any]) -> int:
    v = str(evidence.get("meta", {}).get("mysql_version", "5.7"))
    m = re.match(r"(\d+)", v)
    return int(m.group(1)) if m else 5


def table_info_for(evidence: Dict[str, Any], table: str) -> Optional[Dict[str, Any]]:
    tables = evidence.get("tables", {})
    for key, info in tables.items():
        if key == table or key.endswith(f".{table}"):
            return info
    return None


def explain_rows_for(evidence: Dict[str, Any], alias_map: Dict[str, str],
                     table: str) -> List[Dict[str, Any]]:
    """取某张表（真实表名）的 EXPLAIN 行。EXPLAIN table 列可能是别名。"""
    aliases = {a for a, t in alias_map.items() if t == table}
    out: List[Dict[str, Any]] = []
    for row in evidence.get("explain", []):
        name = str(row.get("table") or "")
        if name.startswith("<"):
            continue
        real = alias_map.get(name, name)
        if real == table or name in aliases:
            out.append(row)
    return out


def table_row_count(info: Optional[Dict[str, Any]], explain_rows: List[Dict[str, Any]]) -> int:
    est = 0
    if info and info.get("row_count_estimate"):
        try:
            est = int(info["row_count_estimate"])
        except (TypeError, ValueError):
            est = 0
    exp = 0
    for r in explain_rows:
        try:
            exp = max(exp, int(r.get("rows") or 0))
        except (TypeError, ValueError):
            pass
    return max(est, exp)


def existing_indexes(info: Optional[Dict[str, Any]]) -> Dict[str, List[str]]:
    """索引名 → 有序列名列表。"""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for row in (info or {}).get("index_columns", []) or []:
        groups.setdefault(row["INDEX_NAME"], []).append(row)
    out: Dict[str, List[str]] = {}
    for name, rows in groups.items():
        rows.sort(key=lambda r: r["SEQ_IN_INDEX"])
        # 前缀索引（SUB_PART 非空）仍可作为前导列用于等值/范围定位，一并计入
        out[name] = [r["COLUMN_NAME"] for r in rows]
    return out


def column_types(info: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """从 SHOW CREATE TABLE 解析 列名 → 类型（小写）。"""
    types: Dict[str, str] = {}
    ddl = (info or {}).get("create_table") or ""
    for m in re.finditer(r"^\s*`?(\w+)`?\s+([A-Za-z]+)(?:\s*\([^)]*\))?", ddl, re.MULTILINE):
        col, typ = m.group(1), m.group(2).lower()
        if col.upper() in ("PRIMARY", "UNIQUE", "KEY", "INDEX", "CONSTRAINT",
                          "FOREIGN", "CREATE"):
            continue
        types[col.lower()] = typ
    return types


def condition_table(cond: Condition, st: SqlStructure) -> Optional[str]:
    if cond.qualifier:
        return st.alias_map.get(cond.qualifier, cond.qualifier.strip("`"))
    return st.tables[0] if len(st.tables) == 1 else (st.tables[0] if st.tables else None)


# ==================== 规则 ====================

def rule_full_table_scan(evidence, st):
    findings = []
    for row in evidence.get("explain", []):
        t = str(row.get("table") or "")
        if t.startswith("<"):
            continue
        real = st.alias_map.get(t, t)
        rtype = (row.get("type") or "").lower()
        rows = int(row.get("rows") or 0)
        info = table_info_for(evidence, real)
        total = table_row_count(info, [row])
        extra = row.get("Extra") or ""
        if rtype == "all":
            severity = "critical" if total >= BIG_TABLE_ROWS else "info"
            findings.append({
                "rule_id": "R01_FULL_SCAN",
                "severity": severity,
                "title": f"表 {real} 全表扫描（type=ALL）",
                "evidence": f"EXPLAIN type=ALL，预计扫描 {rows} 行"
                            f"（表估算约 {info.get('row_count_estimate', '?') if info else '?'} 行）；Extra: {extra or '无'}",
                "suggestion": "为 WHERE/JOIN 条件列建立合适索引（见索引建议）。",
                "table": real,
            })
        elif rtype == "index":
            findings.append({
                "rule_id": "R01_INDEX_SCAN",
                "severity": "warning" if total >= BIG_TABLE_ROWS else "info",
                "title": f"表 {real} 全索引扫描（type=INDEX）",
                "evidence": f"EXPLAIN type=INDEX，扫描整个索引（{rows} 行）；使用索引: {row.get('key')}",
                "suggestion": "缩小过滤条件或建立更匹配的复合索引。",
                "table": real,
            })
    return findings


def rule_filesort_temporary(evidence, st):
    findings = []
    for row in evidence.get("explain", []):
        t = str(row.get("table") or "")
        if t.startswith("<"):
            continue
        real = st.alias_map.get(t, t)
        extra = row.get("Extra") or ""
        rows = int(row.get("rows") or 0)
        if "Using filesort" in extra:
            findings.append({
                "rule_id": "R02_FILESORT",
                "severity": "warning",
                "title": f"表 {real} 使用 filesort 额外排序",
                "evidence": f"EXPLAIN Extra 含 Using filesort；预计排序 {rows} 行",
                "suggestion": "让 ORDER BY 列顺序与复合索引一致，利用索引有序性消除 filesort。",
                "table": real,
            })
        if "Using temporary" in extra:
            findings.append({
                "rule_id": "R02_TEMPORARY",
                "severity": "warning",
                "title": f"表 {real} 使用临时表（Using temporary）",
                "evidence": "EXPLAIN Extra 含 Using temporary（GROUP BY/DISTINCT/排序常见）",
                "suggestion": "为 GROUP BY/排序列建立复合索引；必要时评估 tmp_table_size。",
                "table": real,
            })
    return findings


def _prefix_matched(indexes: Dict[str, List[str]], cols: List[str]) -> bool:
    """是否存在以 cols 为前缀的索引。"""
    if not cols:
        return True
    for idx_cols in indexes.values():
        if [c.lower() for c in idx_cols[: len(cols)]] == [c.lower() for c in cols]:
            return True
    return False


def rule_missing_index(evidence, st):
    findings = []
    # 按表聚合条件列
    per_table: Dict[str, Dict[str, List[str]]] = {}
    for cond in st.conditions:
        tbl = condition_table(cond, st)
        if not tbl or not cond.column:
            continue
        bucket = per_table.setdefault(tbl, {"eq": [], "range": [], "in": []})
        if cond.is_equality and not cond.function_wrapped:
            if cond.column not in bucket["eq"]:
                bucket["eq"].append(cond.column)
        elif cond.is_in and not cond.function_wrapped:
            if cond.column not in bucket["in"]:
                bucket["in"].append(cond.column)
        elif cond.is_range and not cond.function_wrapped:
            if cond.column not in bucket["range"]:
                bucket["range"].append(cond.column)

    for tbl, cols in per_table.items():
        info = table_info_for(evidence, tbl)
        indexes = existing_indexes(info)
        ex_rows = explain_rows_for(evidence, st.alias_map, tbl)
        total = table_row_count(info, ex_rows)
        eq = cols["eq"] + [c for c in cols["in"] if c not in cols["eq"]]
        candidate = eq + cols["range"]
        if not candidate:
            continue
        if _prefix_matched(indexes, eq[:1] if eq else candidate[:1]):
            continue
        # 有等值/范围条件但没有前导匹配索引
        worst_type = ""
        used_key = None
        for r in ex_rows:
            worst_type = (r.get("type") or "").lower()
            used_key = r.get("key")
        severity = "critical" if total >= BIG_TABLE_ROWS else "warning"
        findings.append({
            "rule_id": "R03_MISSING_INDEX",
            "severity": severity,
            "title": f"表 {tbl} 缺少匹配的复合索引",
            "evidence": f"过滤列：等值 {eq or '无'}、范围 {cols['range'] or '无'}；"
                        f"现有索引前缀：{', '.join(f'{k}({', '.join(v)})' for k, v in indexes.items()) or '无'}；"
                        f"EXPLAIN type={worst_type or '?'}，key={used_key or 'NULL'}，rows≈{total}",
            "suggestion": f"建议按『等值列 → 范围列 → 排序列』建立复合索引（见索引建议）。",
            "table": tbl,
            "_candidate": {"eq": eq, "range": cols["range"]},
        })

    # JOIN 关联列：ON 两侧列都应是某索引的前导列
    seen_join_cols = set()
    for join in st.joins:
        for q, col in join.on_pairs:
            real = st.alias_map.get(q, q)
            if (real, col) in seen_join_cols:
                continue
            seen_join_cols.add((real, col))
            info = table_info_for(evidence, real)
            indexes = existing_indexes(info)
            ex_rows = explain_rows_for(evidence, st.alias_map, real)
            total = table_row_count(info, ex_rows)
            if any(col.lower() == ic[0].lower() for ic in indexes.values() if ic):
                continue
            severity = "critical" if total >= BIG_TABLE_ROWS else "warning"
            findings.append({
                "rule_id": "R03_JOIN_NO_INDEX",
                "severity": severity,
                "title": f"JOIN 关联列 {real}.{col} 无索引",
                "evidence": f"表 {real} 的关联列 {col} 未作为任何索引前导列；"
                            f"EXPLAIN rows≈{total}，嵌套循环会逐行扫描放大",
                "suggestion": f"为 {real}.{col} 建立索引（通常是关联外键列）。",
                "table": real,
                "_candidate": {"eq": [col], "range": []},
            })

    # OR 分支
    if st.has_or:
        # OR 两侧列都需要独立索引（或改写 UNION）；任一条件表无索引即提示
        or_tables = {condition_table(c, st) for c in st.conditions if c.or_branch and c.column}
        for tbl in or_tables:
            if not tbl:
                continue
            info = table_info_for(evidence, tbl)
            indexes = existing_indexes(info)
            or_cols = [c.column for c in st.conditions
                       if c.or_branch and condition_table(c, st) == tbl and c.column
                       and not c.function_wrapped]
            missing = [c for c in or_cols
                       if not any(c.lower() == ic[0].lower() for ic in indexes.values() if ic)]
            if missing:
                findings.append({
                    "rule_id": "R03_OR_NO_INDEX",
                    "severity": "warning",
                    "title": f"OR 条件列缺少独立索引（表 {tbl}）",
                    "evidence": f"OR 分支列 {missing} 无对应索引前导列；MySQL 对 OR 需各分支均能走索引",
                    "suggestion": "为每个 OR 分支列分别建索引，或改写为 UNION ALL（见重写建议）。",
                    "table": tbl,
                })
    return findings


def rule_function_wrapped(evidence, st):
    findings = []
    for cond in st.conditions:
        if not cond.function_wrapped or not cond.raw:
            continue
        tbl = condition_table(cond, st)
        findings.append({
            "rule_id": "R04_FUNC_WRAP",
            "severity": "warning",
            "title": f"索引列被函数/运算包裹（{tbl}.{cond.column or '?'}）",
            "evidence": f"条件：{cond.raw.strip()} —— 列上有函数或运算，B+Tree 索引失效",
            "suggestion": "把函数/运算移到等号右侧常量侧，或改写成范围查询（见重写建议）。",
            "table": tbl,
        })
    return findings


def rule_implicit_cast(evidence, st):
    findings = []
    string_types = {"varchar", "char", "text", "tinytext", "mediumtext", "longtext"}
    for cond in st.conditions:
        if not cond.column or cond.function_wrapped:
            continue
        tbl = condition_table(cond, st)
        info = table_info_for(evidence, tbl)
        types = column_types(info)
        col_type = types.get(cond.column.lower()) or types.get(cond.column)
        if col_type not in string_types:
            continue
        # RHS 是否为裸数字字面量（未加引号）
        m = re.search(r"(?:=|>|<|>=|<=|!=|<>)\s*(-?\d+(?:\.\d+)?)\s*(?:AND|$)",
                      cond.raw.strip(), re.IGNORECASE)
        if m:
            findings.append({
                "rule_id": "R05_IMPLICIT_CAST",
                "severity": "warning",
                "title": f"隐式类型转换（{tbl}.{cond.column} 是 {col_type}，与数字比较）",
                "evidence": f"条件：{cond.raw.strip()} —— 字符串列与数字比较会触发隐式转换，索引失效",
                "suggestion": "给字符串参数加引号，保证与列类型一致。",
                "table": tbl,
            })
    return findings


def rule_deep_paging(evidence, st):
    if st.limit_offset >= 1000:
        return [{
            "rule_id": "R06_DEEP_PAGING",
            "severity": "warning",
            "title": f"深分页：LIMIT 偏移 {st.limit_offset}",
            "evidence": f"LIMIT {st.limit_offset}, {st.limit_count or '?'} —— 越往后的页需要丢弃越多行",
            "suggestion": "改用延迟关联/游标分页（见重写建议）。",
            "table": st.tables[0] if st.tables else None,
        }]
    return []


def rule_select_star(evidence, st):
    if not st.select_star:
        return []
    big = False
    for tbl in st.tables:
        info = table_info_for(evidence, tbl)
        ex = explain_rows_for(evidence, st.alias_map, tbl)
        if table_row_count(info, ex) >= HUGE_TABLE_ROWS:
            big = True
    return [{
        "rule_id": "R07_SELECT_STAR",
        "severity": "info" if not big else "warning",
        "title": "SELECT * 全列查询",
        "evidence": "SELECT * 会读取不需要的列、难以利用覆盖索引、增加网络与内存开销",
        "suggestion": "只 SELECT 业务需要的列，配合复合索引形成覆盖索引。",
        "table": None,
    }]


def rule_like_prefix_wildcard(evidence, st):
    findings = []
    for cond in st.conditions:
        if cond.like_leading_wildcard:
            tbl = condition_table(cond, st)
            findings.append({
                "rule_id": "R08_LIKE_PREFIX_WILDCARD",
                "severity": "warning",
                "title": f"LIKE 前置通配符（{tbl}.{cond.column}）",
                "evidence": f"条件：{cond.raw.strip()} —— 前导 % 无法使用 B+Tree 索引",
                "suggestion": "改为后缀模糊（右模糊）或使用全文索引/搜索引擎（见重写建议）。",
                "table": tbl,
            })
    return findings


def rule_low_selectivity(evidence, st):
    findings = []
    for tbl in st.tables:
        info = table_info_for(evidence, tbl)
        if not info:
            continue
        total = table_row_count(info, [])
        if total < BIG_TABLE_ROWS:
            continue
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for row in info.get("index_columns", []) or []:
            groups.setdefault(row["INDEX_NAME"], []).append(row)
        used_keys = {str(r.get("key")) for r in explain_rows_for(evidence, st.alias_map, tbl)}
        for name, rows in groups.items():
            if name not in used_keys:
                continue
            rows.sort(key=lambda r: r["SEQ_IN_INDEX"])
            if len(rows) != 1:
                continue
            card = int(rows[0].get("CARDINALITY") or 0)
            if card and card / total < LOW_SELECTIVITY:
                findings.append({
                    "rule_id": "R09_LOW_SELECTIVITY",
                    "severity": "info",
                    "title": f"索引 {name} 区分度很低（{tbl}）",
                    "evidence": f"单列索引 {name}({rows[0]['COLUMN_NAME']}) cardinality≈{card} / 表行数≈{total}，"
                                f"选择率 {card/total:.2%}，优化器可能放弃该索引",
                    "suggestion": "低区分度列（如状态/性别）不要单独建索引；与高频过滤列组成复合索引。",
                    "table": tbl,
                })
    return findings


ALL_RULES = [
    rule_full_table_scan,
    rule_filesort_temporary,
    rule_missing_index,
    rule_function_wrapped,
    rule_implicit_cast,
    rule_deep_paging,
    rule_select_star,
    rule_like_prefix_wildcard,
    rule_low_selectivity,
]


def run_rules(evidence: Dict[str, Any], st: SqlStructure) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for rule in ALL_RULES:
        try:
            findings.extend(rule(evidence, st))
        except Exception:  # noqa: BLE001 — 单条规则失败不影响其他规则
            continue
    return findings
