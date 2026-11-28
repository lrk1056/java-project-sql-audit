"""实体类信息预扫描：为 QueryWrapper/Lambda 解析提供表名与列名映射。

索引结构：简单类名 → {
    "table": 表名（@TableName 值，缺省类名下划线）,
    "columns": { 字段名: 列名 },   # 字段名 → @TableField 值或字段名下划线
    "getters": { getter方法名: 列名 },  # getName → user_name
}
"""
from __future__ import annotations

import re
from typing import Dict, List

from . import java_common
from .scanner import SourceFile

_TABLENAME_RE = re.compile(r"@TableName\s*\(\s*(?:value\s*=\s*)?\"([^\"]+)\"")
# 类声明（注解可能在前面多行）
_CLASS_DECL_RE = re.compile(
    r"(?:public|private|protected)?\s*(?:abstract\s+)?(?:final\s+)?"
    r"class\s+(\w+)"
)
_TABLEFIELD_RE = re.compile(
    r"@TableField\s*\(\s*(?:value\s*=\s*)?\"([^\"]+)\""
)
_TABLEFIELD_EXIST_RE = re.compile(r"@TableField\s*\([^)]*exist\s*=\s*false")
# 字段声明：private String userName;
_FIELD_RE = re.compile(
    r"(?:private|protected|public)\s+(?:static\s+)?(?:final\s+)?[\w<>\[\],.\s]+?\s+(\w+)\s*(?:=|;)"
)


def _snake(name: str) -> str:
    return java_common.camel_to_snake(name)


def parse_entity_file(content: str) -> Dict[str, dict]:
    """解析单个 Java 文件，返回 {简单类名: entity_info}。

    一个文件可能含多个类；@TableName 出现在类声明前最近的位置。
    """
    result: Dict[str, dict] = {}
    # 找所有类声明位置
    class_matches = list(_CLASS_DECL_RE.finditer(content))
    for idx, cm in enumerate(class_matches):
        class_name = cm.group(1)
        class_start = cm.end()
        class_end = class_matches[idx + 1].start() if idx + 1 < len(class_matches) else len(content)
        body = content[class_start:class_end]

        # 表名：类声明前 400 字符内的 @TableName
        before = content[max(0, cm.start() - 400): cm.start()]
        tn = _TABLENAME_RE.findall(before)
        table = tn[-1] if tn else _snake(class_name)

        info = {"table": table, "columns": {}, "getters": {},
                "has_table_name": bool(tn)}

        # 字段：逐行扫描字段声明及其前面的 @TableField 注解
        # 注解归属区为"上一个字段声明结束 → 当前字段开始"，避免拿到上一字段的注解
        prev_end = 0
        for fm in _FIELD_RE.finditer(body):
            field = fm.group(1)
            if field in ("serialVersionUID",):
                prev_end = fm.end()
                continue
            annot_zone = body[prev_end: fm.start()]
            prev_end = fm.end()
            if _TABLEFIELD_EXIST_RE.search(annot_zone):
                continue
            tfs = _TABLEFIELD_RE.findall(annot_zone)
            column = tfs[-1] if tfs else _snake(field)
            info["columns"][field] = column
            # getter: getXxx / isXxx
            cap = field[0].upper() + field[1:]
            info["getters"][f"get{cap}"] = column
            info["getters"][f"is{cap}"] = column
        result[class_name] = info
    return result


def build_index(files: List[SourceFile]) -> Dict[str, dict]:
    """扫描全部 .java 文件构建实体索引（按简单类名）。

    同名冲突处理：优先保留带 @TableName 的「真实体」，避免 DTO / VO /
    嵌套静态类（无 @TableName）以相同简单类名覆盖实体表名，导致 Wrapper
    重建 SQL 用了错误表名（@TableName 被类名推导的表名覆盖）。
    双方都带 / 都不带 @TableName 时，后出现的覆盖（保持旧行为）。
    """
    index: Dict[str, dict] = {}
    for sf in files:
        if not sf.abs_path.endswith(".java"):
            continue
        try:
            content = java_common.read_text(sf.abs_path)
        except OSError:
            continue
        try:
            for name, info in parse_entity_file(content).items():
                existing = index.get(name)
                if existing is None:
                    index[name] = info
                    continue
                new_has = info.get("has_table_name")
                old_has = existing.get("has_table_name")
                if new_has and not old_has:
                    index[name] = info          # 新的是真实体，覆盖
                elif not new_has and old_has:
                    pass                        # 保留已有的真实体
                else:
                    index[name] = info          # 都带/都不带：后出现的覆盖
        except Exception:  # noqa: BLE001 — 单个实体解析失败不影响整体
            continue
    return index
