"""拖拽文件夹解析接口测试：/api/projects/resolve-folder 与 /api/local/dirs。

浏览器拖拽只能拿到文件夹名称，后端遍历主目录建立「文件夹名 → 路径」索引后反查。
通过 monkeypatch 把索引根指向临时目录，不依赖真实用户目录。
"""
import tempfile
from pathlib import Path

import pytest

import backend.config as config  # noqa: E402

_TMP = Path(tempfile.mkdtemp())
config.DB_PATH = _TMP / "test_resolve.db"

from backend import database  # noqa: E402

database.init_db()

from fastapi.testclient import TestClient  # noqa: E402

from backend.main import app  # noqa: E402
from backend.routers import projects as projects_router  # noqa: E402


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    """构造临时「主目录」并让索引构建只扫它（清空索引缓存保证隔离）。"""
    home = tmp_path / "fakehome"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(config, "FOLDER_INDEX_EXTRA_ROOTS", [])
    monkeypatch.setattr(config, "FOLDER_INDEX_DEPTH", 4)
    monkeypatch.setattr(projects_router, "_folder_index_cache", {})
    monkeypatch.setattr(projects_router, "_folder_index_built_at", 0.0)
    return home


def _invalidate_index(monkeypatch):
    monkeypatch.setattr(projects_router, "_folder_index_cache", {})
    monkeypatch.setattr(projects_router, "_folder_index_built_at", 0.0)


# ---------- 基础解析（按名称反查索引） ----------

def test_resolve_01_unique_match(client, fake_home):
    """唯一同名文件夹 → 返回单个绝对路径候选。"""
    target = fake_home / "workspace" / "demo-java-project"
    target.mkdir(parents=True)
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "demo-java-project"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["candidates"] == [str(target.resolve())]


def test_resolve_02_multiple_candidates(client, fake_home):
    """多层多个同名文件夹 → 全部返回。"""
    (fake_home / "my-app").mkdir()
    nested = fake_home / "sub" / "my-app"
    nested.mkdir(parents=True)
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "my-app"})
    assert r.status_code == 200
    cands = r.json()["candidates"]
    assert len(cands) == 2
    assert str((fake_home / "my-app").resolve()) in cands
    assert str(nested.resolve()) in cands


def test_resolve_03_not_found(client, fake_home):
    """名称不存在 → 空候选列表（前端据此打开目录浏览兜底）。"""
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "no-such-folder"})
    assert r.status_code == 200
    assert r.json()["candidates"] == []


def test_resolve_04_empty_name_rejected(client, fake_home):
    """空名称 → 400。"""
    r = client.post("/api/projects/resolve-folder", json={"name": "  "})
    assert r.status_code == 400


def test_resolve_05_dots_rejected(client, fake_home):
    """「.」「..」等目录名 → 空候选，不返回任何路径。"""
    for name in (".", ".."):
        r = client.post("/api/projects/resolve-folder", json={"name": name})
        assert r.status_code == 200
        assert r.json()["candidates"] == []


def test_resolve_06_depth_limit(client, fake_home):
    """深度限制（4 层）：第 5 层的同名文件夹不应被找到。"""
    deep = fake_home / "a" / "b" / "c" / "d" / "deep-project"
    deep.mkdir(parents=True)
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "deep-project"})
    assert r.json()["candidates"] == []


def test_resolve_07_skips_hidden_and_excluded_dirs(client, fake_home):
    """隐藏目录（.cache）与排除目录（node_modules、Library）内不索引。"""
    for parent in (".cache", "node_modules", "Library"):
        (fake_home / parent / "demo-project").mkdir(parents=True)
    (fake_home / "workspace" / "demo-project").mkdir(parents=True)
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "demo-project"})
    assert r.json()["candidates"] == [str((fake_home / "workspace" / "demo-project").resolve())]


def test_resolve_08_skips_broken_symlinks(client, fake_home):
    """断链符号链接不应导致 500。"""
    (fake_home / "broken-link").symlink_to(fake_home / "not-exist")
    (fake_home / "real-project").mkdir()
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "real-project"})
    assert r.status_code == 200
    assert r.json()["candidates"] == [str((fake_home / "real-project").resolve())]


def _invalidate_index_on(home):
    """强制下一次解析时按 fake_home 重建索引。"""
    projects_router._folder_index_cache = {}
    projects_router._folder_index_built_at = 0.0


# ---------- 索引缓存 ----------

def test_index_09_ttl_cache_reuse(client, fake_home):
    """TTL 内重复调用复用缓存：新建目录后立刻查询应看不到（未过期未重建）。"""
    (fake_home / "cached-project").mkdir()
    _invalidate_index_on(fake_home)
    r1 = client.post("/api/projects/resolve-folder", json={"name": "cached-project"})
    assert len(r1.json()["candidates"]) == 1
    # 缓存已建立；再新建同名目录，TTL 内查询仍走旧缓存
    (fake_home / "workspace" / "cached-project").mkdir(parents=True)
    r2 = client.post("/api/projects/resolve-folder", json={"name": "cached-project"})
    assert len(r2.json()["candidates"]) == 1


# ---------- 目录浏览兜底接口 ----------

def test_local_dirs_10_start_points(client, fake_home):
    """不传 path → 返回起始位置（主目录 + 主目录下一层子目录）。"""
    r = client.get("/api/local/dirs")
    assert r.status_code == 200
    data = r.json()
    assert data["current"] is None
    paths = [it["path"] for it in data["items"]]
    assert str(fake_home) in paths


def test_local_dirs_11_list_children(client, fake_home):
    """传 path → 返回该目录的子目录列表与上级路径。"""
    parent = fake_home / "browse-me"
    (parent / "child-a").mkdir(parents=True)
    (parent / "child-b").mkdir(parents=True)
    r = client.get("/api/local/dirs", params={"path": str(parent)})
    data = r.json()
    assert data["current"] == str(parent)
    labels = {it["label"] for it in data["items"]}
    assert {"child-a", "child-b"} <= labels
    assert data["parent"] == str(fake_home)


def test_local_dirs_12_relative_path_rejected(client, fake_home):
    """相对路径 → 400。"""
    r = client.get("/api/local/dirs", params={"path": "relative/path"})
    assert r.status_code == 400


def test_local_dirs_13_missing_dir_rejected(client, fake_home):
    """不存在的目录 → 400。"""
    r = client.get("/api/local/dirs", params={"path": str(fake_home / "nope")})
    assert r.status_code == 400


def test_local_dirs_14_hidden_dirs_hidden(client, fake_home):
    """目录浏览不显示隐藏目录。"""
    parent = fake_home / "browse2"
    (parent / ".hidden").mkdir(parents=True)
    (parent / "visible").mkdir(parents=True)
    r = client.get("/api/local/dirs", params={"path": str(parent)})
    labels = {it["label"] for it in r.json()["items"]}
    assert "visible" in labels and ".hidden" not in labels


# ---------- 与扫描流程联动 ----------

def test_resolve_15_resolved_path_can_scan(client, fake_home):
    """解析出的路径可以直接通过扫描接口的路径校验（端到端联动）。"""
    target = fake_home / "scannable-project"
    target.mkdir()
    _invalidate_index_on(fake_home)
    r = client.post("/api/projects/resolve-folder", json={"name": "scannable-project"})
    path = r.json()["candidates"][0]
    assert projects_router._validate_project_path(path) == path
