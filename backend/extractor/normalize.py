"""SQL 标准化。

规则（对齐 sql-extractor SKILL.md 第三步）：
1. MyBatis 占位符 #{...} / ${...} 统一替换为 ?（安全网，解析器通常已处理）；
2. SQL 关键字统一大写 —— 不触碰单引号字符串、双引号字符串、反引号标识符内部；
3. 多余空白压缩为单空格；
4. 保留 SQL 逻辑结构。
"""
from __future__ import annotations

import re

# 需要统一大写的关键字（按原 SKILL.md 清单 + 常见子句关键字）
KEYWORDS = {
    "SELECT", "FROM", "WHERE", "AND", "OR", "ORDER", "GROUP", "BY", "HAVING",
    "LIMIT", "OFFSET", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "CROSS",
    "FULL", "ON", "IN", "NOT", "BETWEEN", "LIKE", "IS", "NULL", "AS",
    "DISTINCT", "COUNT", "SUM", "AVG", "MAX", "MIN", "ASC", "DESC",
    "UNION", "ALL", "EXISTS", "CASE", "WHEN", "THEN", "ELSE", "END",
    "WITH", "STRAIGHT_JOIN", "USE", "FORCE", "IGNORE", "KEY", "INDEX",
    "TRUE", "FALSE", "VALUES", "INTO",
}

# 形如 col IN (#{x}) 中残留的 mybatis 占位
_MYBATIS_PARAM = re.compile(r"#\{[^}]*\}|\$\{[^}]*\}")
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_WS_RE = re.compile(r"\s+")


def normalize_sql(sql: str) -> str:
    """标准化一条 SQL。"""
    if not sql:
        return ""
    # 1) MyBatis 占位符 → ?
    sql = _MYBATIS_PARAM.sub("?", sql)
    # 2) 词法扫描：跳过引号/反引号区域，区域外的关键字大写
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            while j < n:
                if sql[j] == quote:
                    if quote != "`" and j + 1 < n and sql[j + 1] == quote:
                        j += 2  # 转义的引号 ''
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
            continue
        m = _WORD_RE.match(sql, i)
        if m:
            word = m.group(0)
            upper = word.upper()
            out.append(upper if upper in KEYWORDS else word)
            i = m.end()
            continue
        out.append(c)
        i += 1
    text = "".join(out)
    # 3) 空白压缩（字符串内空白保留——上面已把字符串整体切出，但压缩是全局的；
    #    为安全起见，对字符串外的空白做压缩）
    text = _collapse_ws_preserve_strings(text)
    # 4) 动态 SQL 双分支渲染产物的修复：
    # 形如 <if>DESC</if><if>ASC</if> 因提取器无法评估 OGNL test，
    # 会把两个互斥分支都渲染出来，得到 "ORDER BY col DESC ASC"。
    # 连续出现的排序方向词（ASC/DESC）合并为第一个（保留该子句的排序意图）。
    text = _repair_order_direction(text)
    return text.strip()


_ORDER_DIR_RE = re.compile(r"\b(ASC|DESC)\s+(ASC|DESC)\b", re.IGNORECASE)


def _repair_order_direction(sql: str) -> str:
    """合并被动态 SQL 双分支渲染产生的连续排序方向词。"""
    return _ORDER_DIR_RE.sub(lambda m: m.group(1).upper(), sql)


def _collapse_ws_preserve_strings(sql: str) -> str:
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            while j < n:
                if sql[j] == quote:
                    if quote != "`" and j + 1 < n and sql[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
        elif c.isspace():
            # 吃掉连续空白；括号内侧不加空格（ ( ?, ? ) → (?, ?)）
            k = i + 1
            while k < n and sql[k].isspace():
                k += 1
            next_c = sql[k] if k < n else ""
            if (out and out[-1] not in ("(",) and next_c not in (")", "")):
                out.append(" ")
            i = k
        else:
            out.append(c)
            i += 1
    return "".join(out)


def strip_sql_comments(sql: str) -> str:
    """去除 -- 行注释、# 行注释、/* */ 块注释（保留字符串内内容）。"""
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            while j < n:
                if sql[j] == quote:
                    if quote != "`" and j + 1 < n and sql[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
        elif sql.startswith("--", i) or c == "#":
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)
