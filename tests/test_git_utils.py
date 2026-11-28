"""git 分支检测与扫描记录持久化测试。"""
import subprocess
import tempfile
from pathlib import Path

from backend.extractor import git_utils
from backend import database


def _make_repo(root: Path, branch: str = "main") -> None:
    subprocess.run(["git", "-C", str(root), "init", "-b", branch],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t.io"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"],
                   check=True, capture_output=True)
    (root / "f.txt").write_text("hello")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", "init"],
                   check=True, capture_output=True)


def test_detect_on_real_repo():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "repo"
        root.mkdir()
        _make_repo(root, "main")
        assert git_utils.detect_git_branch(str(root)) == "main"


def test_detect_subdir_of_repo():
    """扫描路径是仓库子目录时，应向上找到分支名。"""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "repo"
        root.mkdir()
        _make_repo(root, "develop")
        sub = root / "src" / "main"
        sub.mkdir(parents=True)
        assert git_utils.detect_git_branch(str(sub)) == "develop"


def test_detect_renamed_branch():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "repo"
        root.mkdir()
        _make_repo(root, "main")
        subprocess.run(["git", "-C", str(root), "checkout", "-b", "feature/login"],
                       check=True, capture_output=True)
        assert git_utils.detect_git_branch(str(root)) == "feature/login"


def test_detect_non_repo_returns_none():
    with tempfile.TemporaryDirectory() as d:
        assert git_utils.detect_git_branch(d) is None


def test_parse_head_fallback():
    """git CLI 不可用时，回退到解析 .git/HEAD。"""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "proj"
        (root / "sub").mkdir(parents=True)
        gitdir = root / ".git"
        gitdir.mkdir()
        (gitdir / "HEAD").write_text("ref: refs/heads/staging\n")
        # sub 不是真实仓库，CLI 会失败 -> 走回退解析
        assert git_utils.detect_git_branch(str(root / "sub")) == "staging"


def test_scan_persists_git_branch():
    """finish_scan 写入的分支名能被 get_scan / list_scans 读回。"""
    import backend.config as config
    saved = config.DB_PATH
    tmp = Path(tempfile.mkdtemp()) / "t.db"
    config.DB_PATH = tmp
    try:
        database.init_db()
        pid = database.upsert_project("demo", "/tmp/demo")
        sid = database.create_scan(pid)
        database.finish_scan(sid, 10, 8, {"total": 10, "unique": 8}, git_branch="main")

        scan = database.get_scan(sid)
        assert scan["git_branch"] == "main"

        scans = database.list_scans(pid)
        assert scans[0]["git_branch"] == "main"
    finally:
        config.DB_PATH = saved
