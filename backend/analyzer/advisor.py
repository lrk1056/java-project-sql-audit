"""优化建议生成：索引 DDL、SQL 重写、配置建议、效果评估、版本门控。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import rules
from .sql_structure import SqlStructure

MAX_INDEX_NAME_LEN = 48
MAX_INDEX_COLS = 5


def _index_name(cols: List[str]) -> str:
    name = "idx_" + "_".join(cols)
    return name[:MAX_INDEX_NAME_LEN].rstrip("_")


def _table_order_cols(st: SqlStructure, table: str) -> List[str]:
    """该表的 ORDER BY/GROUP BY 列（用于消除 filesort/temporary）。"""
    out: List[str] = []
    aliases = {a for a, t in st.alias_map.items() if t == table}
    for oc in st.order_columns:
        # ORDER BY 列可能带别名前缀；结构解析只保留了裸列名，按表条件列归属推断
        out.append(oc.column)
    for gc in st.group_columns:
        out.append(gc)
    # 仅保留出现在该表条件列中的列（弱推断：多表场景保守处理）
    cond_cols = {c.column for c in st.conditions
                 if rules.condition_table(c, st) == table and c.column}
    return [c for c in dict.fromkeys(out) if c in cond_cols or len(st.tables) == 1]


def _primary_key_column(evidence: Dict[str, Any], table: str) -> Optional[str]:
    """从证据的 PRIMARY 索引推断主键首列。"""
    info = rules.table_info_for(evidence, table)
    if not info:
        return None
    for ic in info.get("index_columns") or []:
        if ic.get("INDEX_NAME") == "PRIMARY" and int(ic.get("SEQ_IN_INDEX") or 0) == 1:
            return ic.get("COLUMN_NAME")
    return None


def build_index_ddls(evidence: Dict[str, Any], st: SqlStructure,
                     findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """汇总规则给出的候选列，生成去重后的索引 DDL。"""
    # 表 → 候选列聚合
    candidates: Dict[str, Dict[str, List[str]]] = {}
    for f in findings:
        cand = f.get("_candidate")
        tbl = f.get("table")
        if not cand or not tbl:
            continue
        bucket = candidates.setdefault(tbl, {"eq": [], "range": []})
        for c in cand.get("eq", []):
            if c not in bucket["eq"]:
                bucket["eq"].append(c)
        for c in cand.get("range", []):
            if c not in bucket["range"]:
                bucket["range"].append(c)

    ddls: List[Dict[str, Any]] = []
    for tbl, cand in candidates.items():
        info = rules.table_info_for(evidence, tbl)
        if not info or info.get("create_table_error"):
            continue  # 拿不到表结构，无法安全生成 DDL
        indexes = rules.existing_indexes(info)
        known_cols = set(rules.column_types(info).keys())
        for rows in (info.get("index_columns") or []):
            known_cols.add(rows["COLUMN_NAME"])

        eq = [c for c in cand["eq"] if c in known_cols] if known_cols else cand["eq"]
        rng = [c for c in cand["range"] if c in known_cols] if known_cols else cand["range"]
        tail = [c for c in _table_order_cols(st, tbl)
                if c in known_cols and c not in eq and c not in rng]
        cols = dict.fromkeys(eq + rng + tail)
        cols = list(cols)[:MAX_INDEX_COLS]
        if not cols:
            continue
        # 与现有索引前缀去重：前导等值列已被覆盖则跳过
        if rules._prefix_matched(indexes, eq or cols[:1]):
            continue
        # 已有索引完全包含该列序则跳过
        if any(list(ic[: len(cols)]) == [c.lower() for c in cols]
               for ic in ([x.lower() for x in k] for k in indexes.values())):
            continue

        name = _index_name(cols)
        # 索引名冲突时加后缀
        existing_names = {n.lower() for n in indexes}
        if name.lower() in existing_names:
            name = f"{name}_2"[:MAX_INDEX_NAME_LEN]
        col_sql = ", ".join(f"`{c}`" for c in cols)
        ddl = f"ALTER TABLE `{tbl}` ADD INDEX `{name}` ({col_sql});"
        rationale_parts = []
        if eq:
            rationale_parts.append(f"等值过滤列 {eq} 放在最前（精确定位）")
        if rng:
            rationale_parts.append(f"范围列 {rng} 放等值列之后")
        if tail:
            rationale_parts.append(f"排序/分组列 {tail} 收尾以消除 filesort/temporary")
        ddls.append({
            "table": tbl,
            "name": name,
            "columns": cols,
            "ddl": ddl,
            "rationale": "；".join(rationale_parts) or "匹配 WHERE 过滤条件",
            "write_impact": "加索引会略微降低写入速度并占用磁盘（该表索引体积参考表结构面板），请在业务低峰期执行。",
            "covering_hint": "若 SELECT 只取少量列，可把查询列追加到索引末尾形成覆盖索引，避免回表。",
        })
    return ddls


def build_rewrites(evidence: Dict[str, Any], st: SqlStructure,
                   findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rewrites: List[Dict[str, Any]] = []
    rule_ids = {f["rule_id"] for f in findings}
    main_table = st.tables[0] if st.tables else "t"

    if "R06_DEEP_PAGING" in rule_ids:
        order_cols = ", ".join(f"{c.column} {c.direction}" for c in st.order_columns) or "id"
        # 主键列：从证据的 PRIMARY 索引推断；推断不到时用 id 并在模板中提示替换
        pk_col = _primary_key_column(evidence, main_table) or "id"
        pk_hint = "" if _primary_key_column(evidence, main_table) else \
            "  -- ⚠️ 未能自动识别主键，请把 id 替换为该表真实主键列\n"
        rewrites.append({
            "title": "深分页 → 延迟关联（先索引定位主键，再回表取列）",
            "reason": f"LIMIT {st.limit_offset}, {st.limit_count or '?'} 会扫描并丢弃前 {st.limit_offset} 行；"
                      "延迟关联先在索引上完成排序分页，只对最终一页回表。",
            "sql_template": (
                f"SELECT t.*\n"
                f"FROM `{main_table}` t\n"
                f"INNER JOIN (\n"
                f"{pk_hint}"
                f"  SELECT `{pk_col}` FROM `{main_table}`\n"
                f"  WHERE <你的过滤条件>\n"
                f"  ORDER BY {order_cols}\n"
                f"  LIMIT {st.limit_offset}, {st.limit_count or 10}\n"
                f") tmp ON tmp.`{pk_col}` = t.`{pk_col}`\n"
                f"ORDER BY {order_cols};"
            ),
        })

    for f in findings:
        if f["rule_id"] == "R04_FUNC_WRAP":
            raw = f.get("evidence", "")
            if "DATE(" in raw.upper():
                rewrites.append({
                    "title": "DATE(col) 包裹 → 范围区间改写",
                    "reason": "函数在列上导致索引失效；把函数移到常量侧，列本身保持裸露即可走范围索引。",
                    "sql_template": (
                        "-- 原：DATE(create_time) = '2024-01-01'\n"
                        "-- 改：\n"
                        "create_time >= '2024-01-01 00:00:00'\n"
                        "AND create_time < '2024-01-02 00:00:00'"
                    ),
                })
            else:
                rewrites.append({
                    "title": "列上运算 → 运算移到常量侧",
                    "reason": "如 col + 1 = 10 改写为 col = 9，让列保持裸列以使用索引。",
                    "sql_template": "-- 原：amount - 100 = 900\n-- 改：amount = 1000",
                })
            break

    if "R08_LIKE_PREFIX_WILDCARD" in rule_ids:
        rewrites.append({
            "title": "LIKE '%关键词' → 全文索引或业务改写",
            "reason": "前导通配符无法利用 B+Tree；右模糊可以走索引。",
            "sql_template": (
                f"-- 方案 A（能接受右模糊）：LIKE '关键词%'\n"
                "-- 方案 B（需要任意位置匹配，MySQL 5.7+ 全文索引）：\n"
                f"ALTER TABLE `{main_table}` ADD FULLTEXT INDEX ft_name (`name`);\n"
                "SELECT * FROM " + f"`{main_table}` WHERE MATCH(name) AGAINST('关键词' IN NATURAL LANGUAGE MODE);"
            ),
        })

    if "R03_OR_NO_INDEX" in rule_ids:
        rewrites.append({
            "title": "OR 条件 → UNION ALL 改写",
            "reason": "OR 各分支难以同时走索引；UNION ALL 每个子查询可独立走索引。",
            "sql_template": (
                "SELECT * FROM t WHERE a = 1\n"
                "UNION ALL\n"
                "SELECT * FROM t WHERE b = 2\n"
                "-- 注意：两分支可能有重复行时用 UNION（去重）替代 UNION ALL"
            ),
        })

    if "R07_SELECT_STAR" in rule_ids:
        rewrites.append({
            "title": "SELECT * → 只取需要的列（覆盖索引）",
            "reason": "减少 IO、避免回表：把查询列放进复合索引尾部即可成为覆盖索引。",
            "sql_template": "-- 原：SELECT * FROM t WHERE user_name = ?\n-- 改：SELECT id, user_name, email FROM t WHERE user_name = ?",
        })

    return rewrites


def build_config_advice(findings: List[Dict[str, Any]], evidence: Dict[str, Any]) -> List[str]:
    advice: List[str] = []
    rule_ids = {f["rule_id"] for f in findings}
    if "R02_FILESORT" in rule_ids:
        big = any(int(r.get("rows") or 0) >= 10_000
                  for r in evidence.get("explain", [])
                  if "filesort" in (r.get("Extra") or ""))
        if big:
            advice.append(
                "排序数据量较大：优先通过复合索引消除 filesort；"
                "若仍无法消除，可在会话级评估 sort_buffer_size（全局调整需 DBA 评估，避免盲目调大）。"
            )
    if "R02_TEMPORARY" in rule_ids:
        advice.append(
            "临时表：优先用索引覆盖 GROUP BY/排序；"
            "若内存临时表放不下落盘，可评估 tmp_table_size/max_heap_table_size（保守调整）。"
        )
    if not advice:
        advice.append("本例无需调整数据库参数，问题集中在索引与 SQL 写法上。")
    return advice


def build_expected_effect(evidence: Dict[str, Any], st: SqlStructure,
                          ddls: List[Dict[str, Any]],
                          findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    all_rows = sum(int(r.get("rows") or 0) for r in evidence.get("explain", []))
    full_scan_rows = sum(int(r.get("rows") or 0) for r in evidence.get("explain", [])
                         if (r.get("type") or "").lower() == "all")
    rule_ids = {f["rule_id"] for f in findings}
    points: List[str] = []
    if ddls and full_scan_rows:
        points.append(f"当前全表扫描合计约 {full_scan_rows} 行；"
                      "新索引生效后等值/范围条件转为索引精确定位，扫描行数量级预计降至百级以内。")
    elif ddls:
        points.append("新索引可让过滤条件走索引定位，替代当前的全量扫描。")
    if "R02_FILESORT" in rule_ids and any(d["columns"] for d in ddls):
        points.append("排序列已纳入复合索引尾部，预计消除 Using filesort。")
    if "R02_TEMPORARY" in rule_ids:
        points.append("GROUP BY 列与索引对齐后，预计消除 Using temporary。")
    if "R06_DEEP_PAGING" in rule_ids:
        points.append("延迟关联改写后，深分页只对最终一页回表，越靠后的页收益越大。")
    if not points:
        points.append("无明显结构性问题，当前 SQL 执行计划健康。")
    return {
        "summary": " ".join(points),
        "explain_rows_total": all_rows,
        "full_scan_rows": full_scan_rows,
        "filesort_removable": "R02_FILESORT" in rule_ids and bool(ddls),
        "temporary_removable": "R02_TEMPORARY" in rule_ids and bool(ddls),
    }


def version_gates(evidence: Dict[str, Any]) -> List[str]:
    major = rules.version_major(evidence)
    gates: List[str] = []
    if major < 8:
        gates.append(
            f"目标库为 MySQL {evidence.get('meta', {}).get('mysql_version', '5.7')}："
            "已自动禁用 8.0 专属语法建议（降序索引 DESC、不可见索引 INVISIBLE、函数索引）。"
        )
    else:
        gates.append("目标库为 MySQL 8.x：如需可考虑降序索引/不可见索引（灰度发布索引）等高级特性。")
    return gates


def advise(evidence: Dict[str, Any], st: SqlStructure,
           findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    ddls = build_index_ddls(evidence, st, findings)
    return {
        "index_ddls": ddls,
        "rewrites": build_rewrites(evidence, st, findings),
        "config_advice": build_config_advice(findings, evidence),
        "expected_effect": build_expected_effect(evidence, st, ddls, findings),
        "version_gates": version_gates(evidence),
    }
