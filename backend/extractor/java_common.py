"""Java 源码解析共享工具：括号配对、字符串字面量、类/方法定位、命名转换。"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

_PACKAGE_RE = re.compile(r"package\s+([\w.]+)\s*;")
_CLASS_RE = re.compile(
    r"(?:public|private|protected)?\s*(?:abstract\s+)?(?:final\s+)?"
    r"(?:class|interface|enum)\s+(\w+)"
)
_METHOD_RE = re.compile(
    r"(?:public|protected|private|static|final|synchronized|abstract|default|\s)+"
    r"[\w<>\[\],.?\s]+?\s+(\w+)\s*\("
)
_KEYWORDS_NOT_METHOD = {"if", "for", "while", "switch", "catch", "return", "new", "synchronized"}

# Java 字符串字面量（处理转义）
_STRING_RE = re.compile(r'"((?:\\.|[^"\\])*)"')


def read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def find_package(text: str) -> str:
    m = _PACKAGE_RE.search(text)
    return m.group(1) if m else ""


def find_enclosing_class(text: str, pos: int) -> str:
    """返回 pos 之前最近的类/接口/枚举简单名。"""
    before = text[:pos]
    matches = list(_CLASS_RE.finditer(before))
    return matches[-1].group(1) if matches else ""


def find_enclosing_method(text: str, pos: int) -> str:
    """返回 pos 之前最近的方法名（跳过控制流关键字与构造调用）。

    宽松正则会把 `new DateTime(...)` / `new BusinessException(...)` 这类
    构造调用误判成方法声明，导致方法名被标成类型名。这里跳过"方法名前是
    `new `"的匹配（构造调用），继续向前找真正的方法声明。
    """
    before = text[:pos]
    for m in reversed(list(_METHOD_RE.finditer(before))):
        name = m.group(1)
        if name in _KEYWORDS_NOT_METHOD:
            continue
        # 跳过构造调用：捕获名前（去掉尾随空白）以 "new" 结尾
        if before[: m.start(1)].rstrip().endswith("new"):
            continue
        return name
    return ""


def fqn(package: str, class_name: str) -> str:
    return f"{package}.{class_name}" if package else class_name


def find_next_method(text: str, pos: int) -> str:
    """从 pos 向后找第一个方法名（声明/调用处的 xxx(），跳过控制流关键字。"""
    for m in re.finditer(r"\b(\w+)\s*\(", text[pos: pos + 800]):
        name = m.group(1)
        if name not in _KEYWORDS_NOT_METHOD:
            return name
    return ""


def camel_to_snake(name: str) -> str:
    """驼峰转下划线：userName → user_name；URLPath → url_path。"""
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return name.lower()


def find_matching_paren(text: str, open_idx: int) -> int:
    """从 '(' 位置找配对 ')' 的位置（尊重字符串/字符字面量、注释），找不到返回 -1。"""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == '"':
                    break
                i += 1
        elif c == "'":
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == "'":
                    break
                i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def split_top_level_commas(s: str) -> List[str]:
    """按顶层逗号切分参数（尊重括号/字符串/尖括号）。"""
    parts: List[str] = []
    depth = 0
    start = 0
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            i += 1
            while i < n:
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == '"':
                    break
                i += 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(s[start:i].strip())
            start = i + 1
        i += 1
    last = s[start:].strip()
    if last or parts:
        parts.append(last)
    return [p for p in parts if p]


def decode_java_string(literal: str) -> str:
    """解码 Java 字符串字面量内容（含转义）。"""
    out: List[str] = []
    i, n = 0, len(literal)
    while i < n:
        c = literal[i]
        if c == "\\" and i + 1 < n:
            nxt = literal[i + 1]
            mapping = {"n": "\n", "t": "\t", "r": "\r", '"': '"',
                       "'": "'", "\\": "\\", "0": "\0"}
            out.append(mapping.get(nxt, nxt))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def extract_string_concat(expr: str) -> Optional[str]:
    """把 Java 字符串拼接表达式还原为 SQL 片段。

    "SELECT * FROM t WHERE a = " + var + " AND b = 'x'"
    → "SELECT * FROM t WHERE a = ? AND b = 'x'"
    纯数字/变量段统一替换为 ?；若无任何字符串字面量返回 None。
    """
    literals = list(_STRING_RE.finditer(expr))
    if not literals:
        return None
    parts: List[str] = []
    prev_end = 0
    for m in literals:
        gap = expr[prev_end: m.start()]
        if re.search(r"[\w)]", gap) and parts is not None:
            # 间隙中有变量/方法调用 → 一个参数占位
            parts.append("?")
        parts.append(decode_java_string(m.group(1)))
        prev_end = m.end()
    tail = expr[prev_end:]
    if re.search(r"[\w(]", tail):
        parts.append("?")
    text = "".join(parts)
    # 变量被引号包裹的拼接：'...' + var + '...' → 去掉引号，统一为占位符
    # 例如 WHERE name = '" + name + "'  →  WHERE name = ?
    text = re.sub(r"'\s*\?\s*'", "?", text)
    text = re.sub(r'"\s*\?\s*"', "?", text)
    return " ".join(p for p in text.split())


def looks_like_select(sql: str) -> bool:
    """去掉前导空白/注释后是否以 SELECT/WITH 开头。"""
    s = sql.strip().lstrip("(").strip()
    return bool(re.match(r"(?is)^(?:select|with)\b", s))
