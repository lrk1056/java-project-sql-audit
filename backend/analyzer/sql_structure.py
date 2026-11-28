"""SQL 轻量结构解析（规则引擎输入）。

只做规则诊断需要的静态信息抽取，不追求成为完整 SQL parser：
- 子句切分（SELECT/FROM/WHERE/GROUP BY/ORDER BY/LIMIT，顶层关键字）
- WHERE 条件：列、操作符、IN/BETWEEN/LIKE/IS NULL、函数包裹、OR 分支、前置 %
- JOIN ON 关联列
- 表与别名（复用 sql_probe 的别名解析）
- ORDER BY / GROUP BY 列与方向
- LIMIT 偏移量、SELECT * 检测
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import sql_probe

_CONDITION_OPS = ("!=", ">=", "<=", "<>", "=", ">", "<")


@dataclass
class Condition:
    raw: str
    column: str = ""            # 裸列名（去掉别名前缀/反引号）
    qualifier: str = ""         # 别名/表名前缀
    operator: str = ""          # = != > < >= <= IN BETWEEN LIKE IS
    is_equality: bool = False
    is_range: bool = False
    is_in: bool = False
    is_like: bool = False
    is_null: bool = False
    like_leading_wildcard: bool = False
    function_wrapped: bool = False  # 列被函数/运算包裹（DATE(col)/col+1）
    or_branch: bool = False     # 处于 OR 的任一侧


@dataclass
class JoinClause:
    table: str = ""
    alias: str = ""
    on_columns: List[str] = field(default_factory=list)      # 被关联表侧列名
    on_pairs: List[Tuple[str, str]] = field(default_factory=list)  # ON 中所有 (别名限定, 列名)


@dataclass
class OrderColumn:
    column: str
    direction: str = "ASC"


@dataclass
class SqlStructure:
    tables: List[str] = field(default_factory=list)               # 真实表名
    alias_map: Dict[str, str] = field(default_factory=dict)
    conditions: List[Condition] = field(default_factory=list)
    joins: List[JoinClause] = field(default_factory=list)
    order_columns: List[OrderColumn] = field(default_factory=list)
    group_columns: List[str] = field(default_factory=list)
    limit_offset: int = 0
    limit_count: Optional[int] = None
    select_star: bool = False
    has_or: bool = False
    where_text: str = ""
    order_text: str = ""


# ==================== 词法辅助 ====================

def _strip_outer_parens(text: str) -> str:
    """反复剥掉包裹整个片段的成对括号（如 "(a = 1 OR b = 2)" → "a = 1 OR b = 2"）。"""
    t = text.strip()
    while t.startswith("(") and t.endswith(")"):
        depth = 0
        outer_wraps_all = True
        i, n = 0, len(t)
        while i < n:
            ch = t[i]
            if ch in ("'", '"', "`"):
                # 跳过引号内容，避免括号计数被字符串干扰
                quote = ch
                j = i + 1
                while j < n:
                    if t[j] == "\\" and quote != "`":
                        j += 2
                        continue
                    if t[j] == quote:
                        if quote != "`" and j + 1 < n and t[j + 1] == quote:
                            j += 2
                            continue
                        j += 1
                        break
                    j += 1
                i = j
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != n - 1:
                    outer_wraps_all = False
                    break
            i += 1
        if outer_wraps_all:
            t = t[1:-1].strip()
        else:
            break
    return t


def _split_top_level(text: str, separators: Tuple[str, ...]) -> List[str]:
    """按顶层 AND/OR/逗号切分（忽略括号/引号内）。返回 [片段, 分隔符, 片段, ...]。"""
    parts: List[str] = []
    depth = 0
    buf: List[str] = []
    i, n = 0, len(text)
    upper = text.upper()
    seps = tuple(s.upper().strip() for s in separators)
    while i < n:
        c = text[i]
        if c in ("'", '"', "`"):
            quote = c
            j = i + 1
            while j < n:
                if text[j] == "\\" and quote != "`":
                    j += 2
                    continue
                if text[j] == quote:
                    if quote != "`" and j + 1 < n and text[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(text[i:j])
            i = j
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if depth == 0:
            matched = None
            for sep in seps:
                if not upper.startswith(sep, i):
                    continue
                if sep == "," or _is_word_boundary(upper, i, sep):
                    matched = sep
                    break
            if matched is not None:
                parts.append("".join(buf))
                parts.append(matched)
                buf = []
                i += len(matched)
                # 跳过分隔词后的空白
                while i < n and text[i].isspace():
                    i += 1
                continue
        buf.append(c)
        i += 1
    parts.append("".join(buf))
    return [p for p in parts if p is not None]


def _is_word_boundary(upper: str, i: int, kw: str) -> bool:
    before_ok = i == 0 or not upper[i - 1].isalnum()
    after = i + len(kw)
    after_ok = after >= len(upper) or not upper[after].isalnum()
    return before_ok and after_ok


def _find_clause_positions(sql: str) -> Dict[str, Tuple[int, int]]:
    """定位顶层子句关键字位置区间：FROM/WHERE/GROUP BY/ORDER BY/LIMIT/HAVING。"""
    positions: List[Tuple[str, int]] = []
    depth = 0
    i, n = 0, len(sql)
    up = sql.upper()
    while i < n:
        c = sql[i]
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
            i = j
            continue
        if c == "(":
            depth += 1
            i += 1
            continue
        if c == ")":
            depth -= 1
            i += 1
            continue
        if depth == 0:
            for kw in ("GROUP BY", "ORDER BY", "LIMIT", "WHERE", "HAVING", "FROM"):
                if up.startswith(kw, i) and _is_word_boundary(up, i, kw):
                    # FROM 可能出现在子查询括号内——depth==0 已保证顶层
                    positions.append((kw, i))
                    i += len(kw)
                    break
            else:
                i += 1
                continue
        else:
            i += 1
    result: Dict[str, Tuple[int, int]] = {}
    for idx, (kw, pos) in enumerate(positions):
        end = positions[idx + 1][1] if idx + 1 < len(positions) else n
        result[kw] = (pos + len(kw), end)
    return result


def _strip_qualifier(col: str) -> Tuple[str, str]:
    """t.col / `t`.`col` → (qualifier, bare_col)。"""
    col = col.strip().strip("`")
    if "." in col:
        q, _, c = col.rpartition(".")
        return q.strip("`"), c.strip("`")
    return "", col


_FUNC_WRAP_RE = re.compile(
    r"\b(DATE|DATE_FORMAT|STR_TO_DATE|YEAR|MONTH|DAY|HOUR|IFNULL|COALESCE|CAST|CONVERT|SUBSTRING|TRIM|UPPER|LOWER)\s*\(",
    re.IGNORECASE,
)
_COLUMN_REF_RE = re.compile(r"`?([A-Za-z_][\w$]*)`?(?:\.`?([A-Za-z_][\w$]*)`?)?")


def _parse_condition(text: str, or_branch: bool) -> Condition:
    raw = text.strip()
    cond = Condition(raw=raw, or_branch=or_branch)
    up = raw.upper()

    # IS NULL / IS NOT NULL
    mn = re.search(r"\bIS(\s+NOT)?\s+NULL\b", up)
    if mn:
        cond.is_null = True
        cond.is_equality = True
        lhs = raw[: mn.start()].strip()
        cond.function_wrapped = _lhs_is_wrapped(lhs)
        q, c = _extract_lhs_column(lhs)
        cond.qualifier, cond.column = q, c
        return cond

    # BETWEEN
    mb = re.search(r"\bBETWEEN\b", up)
    if mb:
        cond.operator = "BETWEEN"
        cond.is_range = True
        lhs = raw[: mb.start()].strip()
        cond.function_wrapped = _lhs_is_wrapped(lhs)
        q, c = _extract_lhs_column(lhs)
        cond.qualifier, cond.column = q, c
        return cond

    # IN
    mi = re.search(r"\bIN\s*\(", up)
    if mi:
        cond.operator = "IN"
        cond.is_in = True
        lhs = raw[: mi.start()].strip()
        cond.function_wrapped = _lhs_is_wrapped(lhs)
        q, c = _extract_lhs_column(lhs)
        cond.qualifier, cond.column = q, c
        return cond

    # LIKE
    ml = re.search(r"\bLIKE\b", up)
    if ml:
        cond.operator = "LIKE"
        cond.is_like = True
        lhs = raw[: ml.start()].strip()
        cond.function_wrapped = _lhs_is_wrapped(lhs)
        q, c = _extract_lhs_column(lhs)
        cond.qualifier, cond.column = q, c
        rhs = raw[ml.end():].strip()
        # 右侧为字面量且以 % 开头（CONCAT 等动态拼接触发不到）
        mstr = re.match(r"'((?:[^']|'')*)'", rhs)
        if mstr and mstr.group(1).startswith("%"):
            cond.like_leading_wildcard = True
        return cond

    # 普通比较运算
    for op in _CONDITION_OPS:
        idx = raw.find(op)
        if idx != -1:
            cond.operator = "=" if op == "=" else op
            cond.is_equality = (op == "=")
            cond.is_range = op in (">", "<", ">=", "<=", "!=", "<>")
            lhs = raw[:idx].strip()
            cond.function_wrapped = _lhs_is_wrapped(lhs)
            q, c = _extract_lhs_column(lhs)
            cond.qualifier, cond.column = q, c
            return cond

    # 无法识别：尝试提取裸列
    m = _COLUMN_REF_RE.search(raw)
    if m:
        if m.group(2):
            cond.qualifier, cond.column = m.group(1), m.group(2)
        else:
            cond.qualifier, cond.column = "", m.group(1)
    cond.function_wrapped = bool(_FUNC_WRAP_RE.search(raw))
    return cond


def _lhs_is_wrapped(lhs: str) -> bool:
    """LHS 是否为函数包裹或算术运算表达式（而非裸列）。"""
    if _FUNC_WRAP_RE.search(lhs):
        return True
    # 列上做算术：col + 1 / col - 2 等（括号内函数不算）
    depth = 0
    for ch in lhs:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in "+-*/":
            return True
    return False


def _extract_lhs_column(lhs: str) -> Tuple[str, str]:
    """从条件左值提取列：函数包裹时取函数第一个参数内的列；否则取裸列。"""
    lhs = lhs.strip()
    mfn = _FUNC_WRAP_RE.search(lhs)
    if mfn:
        # 找第一个括号内的第一个列引用
        paren = lhs.find("(", mfn.start())
        depth = 0
        for j in range(paren, len(lhs)):
            if lhs[j] == "(":
                depth += 1
            elif lhs[j] == ")":
                depth -= 1
                if depth == 0:
                    inner = lhs[paren + 1: j]
                    break
        else:
            inner = lhs[paren + 1:]
        mc = _COLUMN_REF_RE.search(inner)
        if mc:
            if mc.group(2):
                return mc.group(1), mc.group(2)
            return "", mc.group(1)
        return "", ""
    mc = _COLUMN_REF_RE.search(lhs)
    if mc:
        if mc.group(2):
            return mc.group(1), mc.group(2)
        return "", mc.group(1)
    return "", ""


def _parse_order_columns(text: str) -> List[OrderColumn]:
    cols: List[OrderColumn] = []
    for part in _split_top_level(text, (",",)):
        if part == ",":
            continue
        p = part.strip()
        if not p:
            continue
        direction = "ASC"
        mdir = re.search(r"\b(ASC|DESC)\s*$", p, re.IGNORECASE)
        if mdir:
            direction = mdir.group(1).upper()
            p = p[: mdir.start()].strip()
        # 函数包裹的排序列（如 DATE(t)）不提取裸列
        mc = _COLUMN_REF_RE.search(p)
        if mc:
            col = mc.group(2) or mc.group(1)
            cols.append(OrderColumn(column=col.strip("`"), direction=direction))
    return cols


def _parse_limit(text: str) -> Tuple[int, Optional[int]]:
    """解析 LIMIT，支持三种形态：
    - LIMIT count              → (0, count)
    - LIMIT offset, count      → (offset, count)
    - LIMIT count OFFSET offset → (offset, count)
    """
    t = text.strip()
    m = re.search(r"(?i)\bOFFSET\s+(\d+)", t)
    nums = re.findall(r"\d+", t)
    if m:
        offset = int(m.group(1))
        # count 是 OFFSET 之前的那个数字
        before = re.findall(r"\d+", t[: m.start()])
        count = int(before[0]) if before else (int(nums[0]) if nums else None)
        return offset, count
    if not nums:
        return 0, None
    if len(nums) == 1:
        return 0, int(nums[0])
    return int(nums[0]), int(nums[1])


_JOIN_RE = re.compile(
    r"(?i)\b(?:LEFT|RIGHT|INNER|OUTER|CROSS|FULL)?\s*(?:STRAIGHT_)?JOIN\s+"
    r"(?:`[^`]+`\s*\.\s*`[^`]+`|`[^`]+`|[\w$]+(?:\s*\.\s*[\w$]+)?)"
    r"(?:\s+(?:AS\s+)?(`[^`]+`|[\w$]+))?"
    r"(?:\s+ON\s+(.+?))?(?=(?:\b(?:LEFT|RIGHT|INNER|OUTER|CROSS|FULL)?\s*(?:STRAIGHT_)?JOIN\b)|\bWHERE\b|\bGROUP\b|\bORDER\b|\bLIMIT\b|$)",
    re.DOTALL,
)


def _parse_joins(sql: str, alias_map: Dict[str, str]) -> List[JoinClause]:
    joins: List[JoinClause] = []
    for m in _JOIN_RE.finditer(sql):
        ref = m.group(0)
        head = re.search(
            r"(?i)JOIN\s+((?:`[^`]+`\s*\.\s*`[^`]+`|`[^`]+`|[\w$]+(?:\s*\.\s*[\w$]+)?))",
            ref,
        )
        if not head:
            continue
        table = head.group(1).replace("`", "").replace(" ", "")
        alias_m = re.search(
            r"(?i)JOIN\s+(?:`[^`]+`|[\w$.]+)(?:\s*\.\s*(?:`[^`]+`|[\w$]+))?\s+(?:AS\s+)?(`?[\w$]+`?)",
            ref,
        )
        alias = ""
        if alias_m:
            cand = alias_m.group(1).strip("`")
            if cand.upper() not in sql_probe._NON_ALIAS_KEYWORDS and cand.upper() != "ON":
                alias = cand
        on_text = m.group(2) or ""
        on_cols: List[str] = []
        on_pairs: List[Tuple[str, str]] = []
        for cm in _COLUMN_REF_RE.finditer(on_text):
            # ON a.x = b.y — 记录两侧 (别名限定, 列名)
            if cm.group(2):
                q, c = cm.group(1).strip("`"), cm.group(2).strip("`")
                on_pairs.append((q, c))
                if alias and q == alias:
                    on_cols.append(c)
                elif not alias and q == table:
                    on_cols.append(c)
        joins.append(JoinClause(table=table, alias=alias,
                                on_columns=on_cols, on_pairs=on_pairs))
    return joins


def parse_sql_structure(sql: str) -> SqlStructure:
    """解析一条（已填充占位符的）SELECT SQL 的结构。"""
    st = SqlStructure()
    st.alias_map = sql_probe.extract_alias_map(sql)

    # 真实表名集合（含无别名的表）
    for m in sql_probe._ALIAS_RE.finditer(sql):
        table = m.group(1).replace("`", "").replace(" ", "")
        if table and table not in st.tables:
            st.tables.append(table)

    clauses = _find_clause_positions(sql)

    def clause_text(name: str) -> str:
        if name not in clauses:
            return ""
        a, b = clauses[name]
        return sql[a:b].strip()

    # SELECT * 检测（SELECT 段为 0 → FROM 起点）
    from_start = clauses.get("FROM", (len(sql), 0))[0]
    select_seg = sql[: from_start]
    if re.search(r"(?i)SELECT\s+(?:DISTINCT\s+)?(?:[\w$]+\.)?\*", select_seg):
        st.select_star = True

    where = clause_text("WHERE")
    st.where_text = where
    if where:
        tokens = _split_top_level(where, (" AND ", " OR "))
        # 标记 OR 分支（顶层 OR）
        or_present = any(t.strip().upper() == "OR" for t in tokens)
        st.has_or = or_present
        for tok in tokens:
            t = tok.strip()
            if not t or t.upper() in ("AND", "OR"):
                continue
            # 展开括号组：(b = ? OR c = ?) → 两个 or_branch 条件
            inner = _strip_outer_parens(t)
            sub_tokens = _split_top_level(inner, (" OR ",))
            has_inner_or = any(x.strip().upper() == "OR" for x in sub_tokens)
            if has_inner_or:
                st.has_or = True
                for stok in sub_tokens:
                    s = _strip_outer_parens(stok.strip())
                    if not s or s.upper() == "OR":
                        continue
                    cond = _parse_condition(s, or_branch=True)
                    if cond.column or cond.function_wrapped:
                        st.conditions.append(cond)
            else:
                cond = _parse_condition(inner, or_branch=or_present)
                # BETWEEN x AND y 的第二个片段是裸值，没有列名，丢弃
                if not cond.column and not cond.function_wrapped:
                    continue
                st.conditions.append(cond)

    # JOIN
    st.joins = _parse_joins(sql, st.alias_map)

    order = clause_text("ORDER BY")
    st.order_text = order
    if order:
        st.order_columns = _parse_order_columns(order)

    group = clause_text("GROUP BY")
    if group:
        for part in _split_top_level(group, (",",)):
            if part == ",":
                continue
            mc = _COLUMN_REF_RE.search(part)
            if mc:
                st.group_columns.append((mc.group(2) or mc.group(1)).strip("`"))

    limit = clause_text("LIMIT")
    if limit:
        st.limit_offset, st.limit_count = _parse_limit(limit)

    return st
