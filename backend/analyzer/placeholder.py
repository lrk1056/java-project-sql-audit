"""占位符填充：把 MyBatis 风格的 ? 替换为可执行的字面值。

规则：
- 普通比较/IN 上下文的 ? → '1'（字符串字面值，避免类型推断问题）
- LIMIT ? / OFFSET ? 上下文 → 1（整数）
- 引号字符串内、反引号标识符内、注释内的 ? 不动

EXPLAIN 只需要生成一个"能跑且计划有代表性"的 SQL，
字面值内容不重要（'1' 对大多数列都能形成合理的等值/IN 探测）。
"""
from __future__ import annotations

from typing import Tuple

_INT_CLAUSE_KEYWORDS = {"LIMIT", "OFFSET"}


def fill_placeholders(sql: str) -> Tuple[str, int]:
    """返回 (填充后 SQL, 替换计数)。"""
    out = []
    i, n = 0, len(sql)
    count = 0
    last_keyword = ""  # 最近一个顶层关键字（用于 LIMIT/OFFSET 判定）

    while i < n:
        c = sql[i]
        # 字符串 / 标识符原样复制
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            while j < n:
                if sql[j] == "\\" and quote != "`":
                    j += 2
                    continue
                if sql[j] == quote:
                    if quote != "`" and j + 1 < n and sql[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
            continue
        # 注释原样复制
        if sql.startswith("--", i) or c == "#":
            j = sql.find("\n", i)
            j = n if j == -1 else j
            out.append(sql[i:j])
            i = j
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append(sql[i:j])
            i = j
            continue
        # 关键字追踪
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            word = sql[i:j].upper()
            out.append(sql[i:j])
            last_keyword = word
            i = j
            continue
        if c == "?":
            count += 1
            out.append("1" if last_keyword in _INT_CLAUSE_KEYWORDS else "'1'")
            i += 1
            continue
        out.append(c)
        i += 1

    return "".join(out), count
