"""原生 JDBC / JdbcTemplate / Spring Data 调用点 SQL 提取（来源类型 4）。

覆盖：
- Statement.executeQuery("SELECT ...") / Connection.prepareStatement("SELECT ...")
- jdbcTemplate.query / queryForList / queryForObject / queryForMap / queryForRowSet
- 字符串拼接中的变量 → ?
- 局部 String 变量：String sql = "SELECT ..." + x; jdbcTemplate.queryForList(sql);
  （方法体内先做变量→SQL 映射，调用点引用变量时回填）

@Query 注解在 java_annotations.py 中一并处理（source_type=原生JDBC）。
"""
from __future__ import annotations

import re
from typing import Dict, List

from . import java_common
from .normalize import normalize_sql

SOURCE_TYPE = "原生JDBC"

_CALL_RE = re.compile(
    r"\.\s*(executeQuery|prepareStatement|query|queryForList|queryForObject|"
    r"queryForMap|queryForRowSet|queryForStream|batchUpdate)\s*\("
)
# 局部 String 变量赋值：String sql = "SELECT ..." + x;
_STRING_VAR_RE = re.compile(
    r"\b(?:final\s+)?String\s+(\w+)\s*=\s*([^;]{1,2000});"
)


def _build_local_sql_map(content: str) -> Dict[str, str]:
    """方法体内 String 变量 → SQL 文本映射（仅收录 SELECT 开头的）。"""
    mapping: Dict[str, str] = {}
    for m in _STRING_VAR_RE.finditer(content):
        var, expr = m.group(1), m.group(2)
        if '"' not in expr:
            continue
        sql = java_common.extract_string_concat(expr)
        if sql and java_common.looks_like_select(sql):
            mapping[var] = sql
    return mapping


def extract_from_java(abs_path: str, rel_path: str, content: str) -> List[dict]:
    package = java_common.find_package(content)
    local_sql = _build_local_sql_map(content)
    entries: List[dict] = []

    for m in _CALL_RE.finditer(content):
        open_paren = content.find("(", m.start())
        close = java_common.find_matching_paren(content, open_paren)
        if close == -1:
            continue
        args_text = content[open_paren + 1: close]
        # SQL 只取第一个参数（后续参数是 RowMapper/参数数组等，不属于 SQL）
        first_arg = java_common.split_top_level_commas(args_text)
        first_arg = first_arg[0] if first_arg else args_text

        sql = None
        if '"' in first_arg:
            sql = java_common.extract_string_concat(first_arg)
        else:
            ident = re.match(r"^\s*(\w+)\s*$", first_arg)
            if ident and ident.group(1) in local_sql:
                sql = local_sql[ident.group(1)]
        if not sql:
            continue
        sql = normalize_sql(sql)
        if not java_common.looks_like_select(sql):
            continue

        line_no = java_common.line_of(content, m.start())
        class_name = java_common.find_enclosing_class(content, m.start())
        method_name = java_common.find_enclosing_method(content, m.start()) or "<unknown>"
        location = f"{java_common.fqn(package, class_name)}.{method_name}:{line_no}"
        entries.append({
            "file_path": rel_path,
            "location": location,
            "method_name": method_name,
            "line_no": line_no,
            "source_type": SOURCE_TYPE,
            "sql": sql,
        })
    return entries
