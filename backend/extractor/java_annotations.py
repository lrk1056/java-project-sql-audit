"""@Select 注解解析（来源类型 2）。

支持：
- @Select("SELECT ...")
- @Select({"SELECT ...", "WHERE ..."})   多行数组拼接
- <script>...</script> 动态 SQL（复用 XML 动态标签渲染）

@SelectProvider 为动态拼装 SQL，v1 不支持（列入已知限制）。
"""
from __future__ import annotations

import re
from typing import List

from . import java_common
from .normalize import normalize_sql
from .xml_mapper import parse_mapper_xml

SOURCE_TYPE = "@Select注解"

_SELECT_ANN_RE = re.compile(r"@(Select|Query)\s*\(")


def _extract_annotation_body(text: str, paren_idx: int) -> str:
    """paren_idx 指向注解后的 '('，返回括号内文本。"""
    end = java_common.find_matching_paren(text, paren_idx)
    if end == -1:
        return ""
    return text[paren_idx + 1: end]


def _parse_script(script_inner: str) -> str:
    """把 <script> 内的动态 SQL 按 mapper XML 规则展开为静态近似 SQL。"""
    from .normalize import normalize_sql as _norm
    wrapped = f'<mapper><select id="x">{script_inner}</select></mapper>'
    items = parse_mapper_xml(wrapped)
    return _norm(items[0]["raw_sql"]) if items else ""


def extract_from_java(abs_path: str, rel_path: str, content: str) -> List[dict]:
    package = java_common.find_package(content)
    entries: List[dict] = []
    for m in _SELECT_ANN_RE.finditer(content):
        kind = m.group(1)
        close_idx = java_common.find_matching_paren(content, m.end() - 1)
        body = content[m.end(): close_idx] if close_idx != -1 else ""
        if not body:
            continue

        # 拼接字符串数组
        sql = java_common.extract_string_concat(body)
        if not sql:
            continue

        # <script> 动态 SQL：复用 XML 渲染
        if "<script>" in sql:
            script_inner = sql.split("<script>", 1)[1].split("</script>", 1)[0]
            sql = _parse_script(script_inner)
            if not sql:
                continue
        else:
            sql = normalize_sql(sql)

        if not java_common.looks_like_select(sql):
            continue

        line_no = java_common.line_of(content, m.start())
        class_name = java_common.find_enclosing_class(content, m.start())
        method_name = (java_common.find_next_method(content, close_idx)
                       or "<unknown>")
        location = f"{java_common.fqn(package, class_name)}.{method_name}:{line_no}"
        source = SOURCE_TYPE if kind == "Select" else "原生JDBC"
        entries.append({
            "file_path": rel_path,
            "location": location,
            "method_name": method_name,
            "line_no": line_no,
            "source_type": source,
            "sql": sql,
        })
    return entries
