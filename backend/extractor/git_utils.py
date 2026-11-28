"""Git 分支检测：扫描项目时记录当前所在分支（若处于 git 仓库中）。

设计原则：
- 优先调用 `git -C <path> rev-parse --abbrev-ref HEAD`：git 会自动从 <path>
  向上查找最近的 .git，因此即使扫描路径是仓库的子目录也能取到分支名。
- 回退方案：直接解析 <path> 或祖先目录中的 .git/HEAD
  （同时支持 symbolic ref 与 detached HEAD，以及 .git 为文件指向真实目录的情况）。
- 任何异常（git 缺失、超时、解析失败、非仓库）一律返回 None，
  绝不因 git 探测失败而中断正常的扫描主流程。
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional


def detect_git_branch(project_path: str, timeout: float = 5.0) -> Optional[str]:
    """返回 project_path 当前所在的 git 分支名；非 git 仓库或检测失败返回 None。

    返回值约定：
    - 正常分支：分支名，如 "main"、"feature/login"
    - detached HEAD：固定返回 "detached"
    - 非仓库 / 检测失败：None
    """
    # 1) 优先使用 git CLI（自动向上查找仓库根，最可靠）
    try:
        out = subprocess.run(
            ["git", "-C", project_path, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if out.returncode == 0:
            branch = out.stdout.strip()
            if branch:
                return "detached" if branch == "HEAD" else branch
    except Exception:
        pass

    # 2) 回退：直接解析 .git/HEAD
    return _parse_git_head(project_path)


def _parse_git_head(project_path: str) -> Optional[str]:
    cur = Path(project_path)
    # 向上最多查找 8 层，找最近的 .git
    for _ in range(8):
        git_dir = cur / ".git"
        if git_dir.exists():
            if git_dir.is_file():
                # .git 可能是文件（submodule / worktree），内容形如 "gitdir: <真实目录>"
                real = Path(
                    git_dir.read_text(encoding="utf-8", errors="ignore")
                    .strip()
                    .removeprefix("gitdir: ")
                )
                if not real.is_absolute():
                    real = cur / real
                head = real / "HEAD"
            else:
                head = git_dir / "HEAD"
            if head.is_file():
                return _parse_head_ref(
                    head.read_text(encoding="utf-8", errors="ignore").strip()
                )
        if cur.parent == cur:  # 到达文件系统根
            break
        cur = cur.parent
    return None


def _parse_head_ref(content: str) -> Optional[str]:
    if not content:
        return None
    if content.startswith("ref:"):
        # 形如 "ref: refs/heads/main"
        return content[len("ref:"):].strip().removeprefix("refs/heads/")
    # 40 位十六进制 SHA -> detached HEAD
    if len(content) == 40 and all(c in "0123456789abcdef" for c in content):
        return "detached"
    return None
