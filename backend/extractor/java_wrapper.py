"""MyBatis-Plus QueryWrapper / LambdaQueryWrapper 方法链还原（来源类型 3）。

近似还原策略（动态分支合并为完整 SQL，参数值一律 → ?）：
- 识别 new QueryWrapper<X>() / new LambdaQueryWrapper<X>() / Wrappers.lambdaQuery(X.class)
- 截取从构造到终结调用（selectList/selectPage/...）之间的完整代码区域，
  变量形式（wrapper.eq(...) 多语句）与链式形式均覆盖；
- 解析 .select/.from/.eq/.ne/.gt/.ge/.lt/.le/.like/.in/.between/
  .orderByAsc/.orderByDesc/.groupBy/.having/.or/.last/.apply 等方法；
- 列名：字符串实参原样使用；Entity::getX 方法引用经实体索引（@TableField/下划线）；
- 表名：泛型/X.class → 实体 @TableName；其次 .from()；其次 Lambda 类推断；兜底类名下划线。
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from . import java_common
from .normalize import normalize_sql

SOURCE_TYPE = "MyBatis-Plus"

_CONSTRUCT_RE = re.compile(
    r"new\s+(LambdaQueryWrapper|QueryWrapper|LambdaQueryChainWrapper|QueryChainWrapper)"
    r"\s*(?:<([^>]*)>)?\s*\("
    r"|Wrappers\s*\.\s*(lambdaQuery|lambdaUpdate|query|update)\s*"
    r"\(\s*(?:([\w.]+)\.class\s*)?"
)

_TERMINAL_METHODS = {
    "selectList", "selectOne", "selectCount", "selectMaps", "selectObjs",
    "selectPage", "selectBatchIds", "selectByMap", "count", "page", "list",
    "one", "all", "exists", "update", "remove", "delete", "insert", "save",
    "getOne", "listPage",
}

_COND_METHODS = {
    "eq", "ne", "gt", "ge", "lt", "le", "like", "notLike", "likeLeft",
    "likeRight", "in", "notIn", "between", "notBetween", "isNull", "isNotNull",
    "exists", "notExists",
}
_ORDER_METHODS = {"orderByAsc", "orderByDesc", "orderBy"}
_CALL_RE = re.compile(r"\.\s*(\w+)\s*\(")
_LAMBDA_RE = re.compile(r"([\w.]+)\s*::\s*(\w+)")
_BARE_PLACEHOLDER_RE = re.compile(r"\{\d+\}")


def _simple_class(fqcn: str) -> str:
    return fqcn.split(".")[-1]


def _resolve_column(arg: str, entities: Dict[str, dict]) -> Optional[str]:
    """把方法实参解析为列名；非列参数（值/布尔表达式）返回 None。"""
    arg = arg.strip()
    if not arg:
        return None
    m = _LAMBDA_RE.search(arg)
    if m:
        cls = _simple_class(m.group(1))
        method = m.group(2)
        info = entities.get(cls)
        if info:
            if method in info["getters"]:
                return info["getters"][method]
            for f, c in info["columns"].items():
                cap = f[0].upper() + f[1:]
                if method in (f"get{cap}", f"is{cap}"):
                    return c
        # 兜底：getXxx → xxx → 下划线
        field = method
        if field.startswith("get") and len(field) > 3:
            field = field[3:]
        elif field.startswith("is") and len(field) > 2:
            field = field[2:]
        return java_common.camel_to_snake(field)
    # 字符串字面量列名
    sm = re.match(r'^"([^"]+)"$', arg)
    if sm:
        col = sm.group(1).strip()
        return col or None
    return None


def _is_column_arg(arg: str) -> bool:
    arg = arg.strip()
    return bool(_LAMBDA_RE.search(arg)) or bool(re.match(r'^"[^"]*"$', arg))


def _extract_calls(region: str, construct_start_in_region: int):
    """提取区域内全部 wrapper 方法调用：[(method, args_text, start_pos)]。"""
    calls = []
    for m in _CALL_RE.finditer(region):
        method = m.group(1)
        if method not in (
            _COND_METHODS | _ORDER_METHODS
            | {"select", "from", "groupBy", "having", "or", "and", "last", "apply"}
        ):
            continue
        open_paren = region.find("(", m.start())
        close = java_common.find_matching_paren(region, open_paren)
        if close == -1:
            continue
        calls.append((method, region[open_paren + 1: close], m.start()))
    return calls


def _build_condition(method: str, args: List[str], entities: Dict[str, dict]) -> Optional[str]:
    """把单个条件方法渲染为 SQL 片段。返回 None 表示无 SQL（如 .or()）。"""
    args = [a for a in args]

    # .or() / .and() 无实质列参数（嵌套 lambda 体内的调用会被单独提取）
    if method in ("or", "and") and not any(_is_column_arg(a) for a in args):
        return None

    # 条件布尔首参：.eq(condition, col, val)
    col_start = 0
    if len(args) >= 3 and _is_column_arg(args[1]) and not _is_column_arg(args[0]):
        col_start = 1

    def cols_from(indices):
        out = []
        for i in indices:
            if i < len(args):
                c = _resolve_column(args[i], entities)
                if c:
                    out.append(c)
        return out

    if method in ("eq", "ne", "gt", "ge", "lt", "le"):
        cols = cols_from([col_start])
        if not cols:
            return None
        op = {"eq": "=", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}[method]
        return f"{cols[0]} {op} ?"
    if method in ("like", "likeLeft", "likeRight", "notLike"):
        cols = cols_from([col_start])
        if not cols:
            return None
        return f"{cols[0]} {'NOT LIKE' if method == 'notLike' else 'LIKE'} ?"
    if method in ("in", "notIn"):
        cols = cols_from([col_start])
        if not cols:
            return None
        kw = "NOT IN" if method == "notIn" else "IN"
        return f"{cols[0]} {kw} (?, ?, ?)"
    if method in ("between", "notBetween"):
        cols = cols_from([col_start])
        if not cols:
            return None
        kw = "NOT BETWEEN" if method == "notBetween" else "BETWEEN"
        return f"{cols[0]} {kw} ? AND ?"
    if method == "isNull":
        cols = cols_from([col_start])
        return f"{cols[0]} IS NULL" if cols else None
    if method == "isNotNull":
        cols = cols_from([col_start])
        return f"{cols[0]} IS NOT NULL" if cols else None
    if method in ("exists", "notExists"):
        return "EXISTS (?)" if method == "exists" else "NOT EXISTS (?)"
    return None


def _render_wrapper(method: str, args_text: str, entities: Dict[str, dict],
                    state: dict) -> None:
    """把方法调用渲染进 state（select/from/where/order/group/having/last）。"""
    args = java_common.split_top_level_commas(args_text)

    if method == "select":
        cols = []
        for a in args:
            c = _resolve_column(a, entities)
            if c:
                cols.append(c)
        if cols:
            state["select"] = ", ".join(cols)
    elif method == "from":
        sm = re.search(r'"([^"]+)"', args_text)
        if sm:
            state["from"] = sm.group(1)
    elif method in _ORDER_METHODS:
        col_args = args
        if len(args) >= 2 and _is_column_arg(args[1]) and not _is_column_arg(args[0]):
            col_args = args[1:]
        cols = []
        for a in col_args:
            c = _resolve_column(a, entities)
            if c:
                cols.append(c)
        if cols:
            direction = "DESC" if method == "orderByDesc" else "ASC"
            state.setdefault("order", []).append(f"{', '.join(cols)} {direction}")
    elif method == "groupBy":
        cols = []
        col_args = args[1:] if (len(args) >= 2 and _is_column_arg(args[1])
                                and not _is_column_arg(args[0])) else args
        for a in col_args:
            c = _resolve_column(a, entities)
            if c:
                cols.append(c)
        if cols:
            state["group"] = ", ".join(cols)
    elif method in ("having", "apply", "last"):
        raw = java_common.extract_string_concat(args_text)
        if raw:
            raw = _BARE_PLACEHOLDER_RE.sub("?", raw)
            if method == "having":
                state["having"] = raw
            elif method == "last":
                state["last"] = (state.get("last", "") + " " + raw).strip()
            else:
                if state["conds"]:
                    state["conds"].append(f"{state['connector']} {raw}".strip())
                else:
                    state["conds"].append(raw)
                state["connector"] = "AND"
    elif method == "or":
        state["connector"] = "OR"
    elif method == "and":
        state["connector"] = "AND"
    else:
        cond = _build_condition(method, args, entities)
        if cond:
            if state["conds"]:
                state["conds"].append(f"{state['connector']} {cond}".strip())
            else:
                state["conds"].append(cond)
            state["connector"] = "AND"


def _find_region_end(text: str, start: int, var: Optional[str]) -> int:
    """定位终结调用结束位置；找不到则给一个保守窗口。

    终结调用可能是链式（.selectList(）、裸调用（selectList(wrapper)）或
    mapper 方法（userMapper.selectPage(）。
    也支持内联形式：service.remove(new LambdaQueryWrapper<...>().in(...))
    ——此时 constructor 在 terminal 方法的参数内部，需要向后搜索找到该 terminal。
    """
    window = text[start: start + 4000]
    offset = start
    for m in re.finditer(r"\b(" + "|".join(sorted(_TERMINAL_METHODS, key=len, reverse=True))
                         + r")\s*\(", window):
        method = m.group(1)
        if method not in _TERMINAL_METHODS:
            continue
        abs_open = offset + window.find("(", m.start())
        close = java_common.find_matching_paren(text, abs_open)
        if close == -1:
            continue
        span = text[abs_open: close + 1]
        # 链式/内联：终结调用包围构造点；变量形式：实参引用变量
        if abs_open < start or (var and re.search(rf"\b{re.escape(var)}\b", span)):
            return close

    # 向前搜索：constructor 可能在某个 terminal 方法的参数内部
    # 例如：service.remove(new LambdaQueryWrapper<...>().in(...))
    lookback_start = max(0, start - 300)
    lookback = text[lookback_start:start]
    for m in re.finditer(r"\b(" + "|".join(sorted(_TERMINAL_METHODS, key=len, reverse=True))
                         + r")\s*\(", lookback):
        method = m.group(1)
        if method not in _TERMINAL_METHODS:
            continue
        abs_open = lookback_start + lookback.find("(", m.start())
        close = java_common.find_matching_paren(text, abs_open)
        if close == -1:
            continue
        # 确认 constructor 在该 terminal 的参数范围内
        if abs_open < start < close:
            return close

    # 兜底：构造后 1500 字符
    return min(start + 1500, len(text) - 1)


def extract_from_java(abs_path: str, rel_path: str, content: str,
                      entities: Dict[str, dict]) -> List[dict]:
    package = java_common.find_package(content)
    entries: List[dict] = []
    seen_spans = set()

    for m in _CONSTRUCT_RE.finditer(content):
        if m.start() in seen_spans:
            continue
        seen_spans.add(m.start())

        generic = m.group(2) or m.group(4)
        entity_simple = _simple_class(generic) if generic else None

        # 变量名（LHS）
        lhs = content[: m.start()].rstrip()
        var_m = re.search(r"([A-Za-z_]\w*)\s*=\s*$", lhs)
        var = var_m.group(1) if var_m else None

        # 泛型可能写在 LHS 声明上：LambdaQueryWrapper<User> wrapper = new LambdaQueryWrapper<>()
        if not entity_simple:
            decl_zone = content[max(0, m.start() - 300): m.start()]
            gm = re.findall(
                r"(?:LambdaQueryWrapper|QueryWrapper|LambdaQueryChainWrapper|QueryChainWrapper)"
                r"\s*<\s*([\w.]+)\s*>",
                decl_zone,
            )
            if gm:
                entity_simple = _simple_class(gm[-1])

        region_end = _find_region_end(content, m.start(), var)
        region = content[m.start(): region_end + 1]
        calls = _extract_calls(region, 0)
        if not calls:
            continue

        state = {"select": "*", "from": None, "conds": [], "order": [],
                 "group": None, "having": None, "last": "", "connector": "AND",
                 "lambda_classes": set()}
        # 记录 Lambda 类用于表名兜底
        for lm in _LAMBDA_RE.finditer(region):
            state["lambda_classes"].add(_simple_class(lm.group(1)))

        for method, args_text, _pos in calls:
            _render_wrapper(method, args_text, entities, state)

        # 表名推断
        table = state["from"]
        if not table and entity_simple:
            info = entities.get(entity_simple)
            table = info["table"] if info else java_common.camel_to_snake(entity_simple)
        if not table:
            for cls in state["lambda_classes"]:
                info = entities.get(cls)
                if info:
                    table = info["table"]
                    break
            else:
                table = "unknown_table" if not state["lambda_classes"] else \
                    java_common.camel_to_snake(next(iter(state["lambda_classes"])))

        parts = [f"SELECT {state['select']}", f"FROM {table}"]
        if state["conds"]:
            parts.append("WHERE " + " ".join(state["conds"]))
        if state["group"]:
            parts.append(f"GROUP BY {state['group']}")
        if state["having"]:
            parts.append(f"HAVING {state['having']}")
        if state["order"]:
            parts.append("ORDER BY " + ", ".join(state["order"]))
        if state["last"]:
            parts.append(state["last"])

        sql = normalize_sql(" ".join(parts))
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
