"""MyBatis XML mapper 解析：提取 <select> 中的 SELECT SQL 并展开动态标签。

支持的动态标签（对齐 sql-extractor SKILL.md 来源类型 1）：
- <if>            条件体保留（AND/OR 连接词保留，由 <where>/<trim> 去除首部）
- <where>         转为 WHERE 子句，自动去掉首部 AND/OR
- <foreach>       转为 (?, ?, ?) 形式（IN 集合近似 3 个占位符）
- <include>       内联展开同文件 <sql> 片段（支持嵌套、<property> 属性替换）
- <trim>          prefix/suffix/prefixOverrides/suffixOverrides 语义
- <choose>        取第一个 <when>（无则 <otherwise>）作为静态近似
- <when>/<otherwise> 渲染子内容
- <bind>          忽略（OGNL 绑定不产生 SQL）

占位符：#{...} / ${...} 统一替换为 ?（${} 属字符串拼接，有注入风险，
标准化时同样按 ? 处理）。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

from .normalize import normalize_sql

SOURCE_TYPE = "MyBatis-XML"

_PARAM_RE = re.compile(r"#\{[^}]*\}|\$\{[^}]*\}")
_LEADING_ANDOR_RE = re.compile(r"^\s*(?:AND|OR)\b", re.IGNORECASE)


def _replace_params(text: str, properties: Optional[Dict[str, str]] = None) -> str:
    """替换 MyBatis 参数占位符为 ?；include 的 <property> 先做标识符替换。"""
    if properties:
        def _prop(m: re.Match) -> str:
            inner = m.group(0)[2:-1]
            # ${prop} 形式且属性存在 → 替换为属性值（如表名/列名别名前缀）
            if m.group(0).startswith("${") and inner in properties:
                return properties[inner]
            return "?"
        text = _PARAM_RE.sub(_prop, text)
    else:
        text = _PARAM_RE.sub("?", text)
    return text


def _render_children(el: ET.Element, fragments: Dict[str, ET.Element],
                     properties: Optional[Dict[str, str]] = None) -> str:
    parts: List[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        parts.append(_render_element(child, fragments, properties))
        # 相邻标签间若无空白，补一个空格（SQL 边界安全，最终会被空白压缩归一）
        if child.tail:
            parts.append(child.tail)
        parts.append(" ")
    return "".join(parts)


def _strip_leading(text: str, tokens: List[str]) -> str:
    """去除开头的任意一个覆盖词（大小写不敏感），循环去除。"""
    text = text.lstrip()
    changed = True
    while changed:
        changed = False
        for tok in tokens:
            t = tok.strip()
            if text[: len(t)].upper() == t.upper() and (
                len(text) == len(t) or not text[len(t)].isalnum()
            ):
                text = text[len(t):].lstrip()
                changed = True
    return text


def _strip_trailing(text: str, tokens: List[str]) -> str:
    text = text.rstrip()
    changed = True
    while changed:
        changed = False
        for tok in tokens:
            t = tok.strip()
            if text[-len(t):].upper() == t.upper() and (
                len(text) == len(t) or not text[-len(t) - 1].isalnum()
            ):
                text = text[: -len(t)].rstrip()
                changed = True
    return text


def _render_element(el: ET.Element, fragments: Dict[str, ET.Element],
                    properties: Optional[Dict[str, str]] = None) -> str:
    tag = el.tag
    if tag == "include":
        refid = el.get("refid", "")
        props = dict(properties or {})
        for p in el.findall("property"):
            if p.get("name"):
                props[p.get("name")] = p.get("value", "")
        frag = fragments.get(refid)
        if frag is None:
            return ""
        return _render_element(frag, fragments, props)

    if tag == "foreach":
        open_c = el.get("open", "")
        close_c = el.get("close", "")
        sep = el.get("separator", ",")
        inner = _replace_params(_render_children(el, fragments, properties), properties).strip()
        if not inner:
            return f" {open_c} {close_c} "
        # 注意：不要 strip(sep)！MyBatis 的 separator 可能带语义空格
        # （如 " OR " / " AND "），strip 会把它变成 "OR"/"AND"，使
        # FIND_IN_SET(?)ORFIND_IN_SET(?) 这类 token 粘连、SQL 报错。
        # 集合近似展开为 3 个占位符（与 SKILL.md 约定一致）
        return f" {open_c} {sep.join([inner] * 3)} {close_c} "

    if tag == "if":
        return _render_children(el, fragments, properties)

    if tag == "where":
        inner = _render_children(el, fragments, properties)
        inner = _replace_params(inner, properties)
        inner = _strip_leading(inner, ["AND", "OR"])
        if not inner.strip():
            return ""
        return f" WHERE {inner} "

    if tag == "trim":
        prefix = el.get("prefix", "")
        suffix = el.get("suffix", "")
        prefix_over = [t for t in el.get("prefixOverrides", "").split("|") if t.strip()]
        suffix_over = [t for t in el.get("suffixOverrides", "").split("|") if t.strip()]
        inner = _render_children(el, fragments, properties)
        inner = _replace_params(inner, properties)
        if prefix_over:
            inner = _strip_leading(inner, prefix_over)
        if suffix_over:
            inner = _strip_trailing(inner, suffix_over)
        if not inner.strip():
            return ""
        return f" {prefix} {inner} {suffix} "

    if tag == "choose":
        when = el.find("when")
        target = when if when is not None else el.find("otherwise")
        if target is None:
            return ""
        return _render_element(target, fragments, properties)

    if tag in ("when", "otherwise"):
        return _render_children(el, fragments, properties)

    if tag == "set":
        inner = _replace_params(_render_children(el, fragments, properties), properties)
        inner = _strip_trailing(inner, [","])
        return f" SET {inner} " if inner.strip() else ""

    if tag == "bind":
        return el.tail or ""

    # 其他标签（select/sql/未知）：渲染子内容
    return _render_children(el, fragments, properties)


def _build_fragment_map(root: ET.Element) -> Dict[str, ET.Element]:
    fragments: Dict[str, ET.Element] = {}
    for el in root.iter():
        if el.tag == "sql" and el.get("id"):
            fragments[el.get("id")] = el
    return fragments


def _prolog_newlines(content: str) -> int:
    """统计根元素之前（XML 声明、DOCTYPE、注释、空白）的换行数。

    expat 不会把根元素之前的空白回调给 TreeBuilder.data，需要手动补齐。
    """
    i, n = 0, len(content)
    while i < n:
        if content[i] != "<":
            i += 1
            continue
        if content.startswith("<?", i):
            j = content.find("?>", i)
        elif content.startswith("<!--", i):
            j = content.find("-->", i)
            j = j + 2 if j != -1 else -1
        elif content.startswith("<!", i):
            j = content.find(">", i)
        else:
            break  # 根元素
        i = (j + 1) if j != -1 else n
    return content[:i].count("\n")


class _LineBuilder(ET.TreeBuilder):
    """TreeBuilder 扩展：通过累计文本中的换行为每个起始元素记录行号。

    （C 加速的 Element 不允许挂自定义属性，用 id(el) 做旁路映射。）
    """

    def __init__(self, start_line: int = 1) -> None:
        super().__init__()
        self._line = start_line
        self.lines: Dict[int, int] = {}

    def data(self, data: str) -> None:  # noqa: D401
        self._line += data.count("\n")
        super().data(data)

    def comment(self, data: str) -> ET.Element:
        self._line += data.count("\n")
        return super().comment(data)

    def start(self, tag: str, attrs: Dict[str, str]) -> ET.Element:
        el = super().start(tag, attrs)
        self.lines[id(el)] = self._line
        return el


def parse_mapper_xml(content: str) -> List[Dict[str, str]]:
    """解析 mapper XML 文本，返回未标准化的条目列表。

    条目字段：namespace, select_id, line_no, raw_sql
    """
    # expat 默认不发起网络请求加载外部 DTD
    builder = _LineBuilder(start_line=1 + _prolog_newlines(content))
    try:
        root = ET.fromstring(content, parser=ET.XMLParser(target=builder))
    except ET.ParseError:
        return []

    if root.tag != "mapper":
        return []

    namespace = root.get("namespace", "")
    fragments = _build_fragment_map(root)

    entries: List[Dict[str, str]] = []
    for el in root.iter("select"):
        select_id = el.get("id", "")
        line_no = builder.lines.get(id(el))
        raw = _render_element(el, fragments)
        raw = _replace_params(raw)
        raw = re.sub(r"\s+", " ", raw).strip()
        if not raw:
            continue
        entries.append({
            "namespace": namespace,
            "select_id": select_id,
            "line_no": line_no,
            "raw_sql": raw,
        })
    return entries


def extract_from_xml(abs_path: str, rel_path: str, content: str) -> List[Dict[str, object]]:
    """解析 XML 文件并产出标准条目（source_type=MyBatis-XML）。"""
    items = parse_mapper_xml(content)
    entries: List[Dict[str, object]] = []
    for it in items:
        ns = it["namespace"]
        sid = it["select_id"]
        line = it["line_no"]
        location = f"namespace={ns} id={sid} 行号={line}"
        entries.append({
            "file_path": rel_path,
            "location": location,
            "method_name": sid,
            "line_no": line,
            "source_type": SOURCE_TYPE,
            "sql": normalize_sql(it["raw_sql"]),
        })
    return entries
