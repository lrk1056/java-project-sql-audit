"""文件扫描：递归发现 .java / .xml 文件，跳过构建与依赖目录。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterator

from .. import config


@dataclass
class SourceFile:
    rel_path: str   # 相对项目根目录的路径（POSIX 风格）
    abs_path: str


def scan_files(root: str) -> Iterator[SourceFile]:
    """遍历项目目录，产出 .java / .xml 文件。

    跳过 target/ build/ .git/ node_modules/ out/ dist/ .idea 等目录
    （在任意层级生效）。
    """
    root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        # 原地修改 dirnames 以剪枝
        dirnames[:] = [d for d in dirnames if d not in config.SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn.endswith(config.JAVA_EXT) or fn.endswith(config.XML_EXT):
                abs_path = os.path.join(dirpath, fn)
                rel_path = os.path.relpath(abs_path, root).replace(os.sep, "/")
                yield SourceFile(rel_path=rel_path, abs_path=abs_path)
