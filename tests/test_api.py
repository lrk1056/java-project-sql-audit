"""端到端 API 测试：扫描 → 条目 → 配置 → 分析（mock 探测）→ 导出 → 持久化。

所有 MySQL 访问均被 mock，无需真实数据库。
"""
import json
import tempfile
import time
from pathlib import Path

import pytest

# 临时数据库（必须在 import app 前设置）
_TMP = Path(tempfile.mkdtemp())
import backend.config as config  # noqa: E402

config.DB_PATH = _TMP / "test_api.db"
from backend import database  # noqa: E402

database.init_db()

from fastapi.testclient import TestClient  # noqa: E402

from backend.main import app  # noqa: E402
from backend.routers import analyses, profiles  # noqa: E402

FIXTURE_PROJECT = str(Path(__file__).parent / "fixtures" / "demo-project")


# ---------- mock 基础设施 ----------

class FakeCursor:
    _call = 0
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, *a, **k): pass
    def fetchall(self): return []
    def fetchone(self):
        # pymysql 普通游标返回元组，代码用 fetchone()[0]
        FakeCursor._call += 1
        return ("5.7.38",) if FakeCursor._call % 2 == 1 else ("shop",)


class FakeConn:
    def cursor(self, *a, **k): return FakeCursor()
    def close(self): pass


class FakePymysql:
    class err:
        class OperationalError(Exception):
            pass

    def connect(self, **kwargs):
        if kwargs.get("host") == "10.255.255.1":
            raise self.err.OperationalError(2003, "Can't connect to MySQL server")
        return FakeConn()


def fake_probe(profile, sql, deep_trace=False, benchmark=False,
               timeout_ms=30000, database=None):
    return {
        "meta": {"host": profile["host"], "port": profile["port"],
                 "user": profile["username"], "database": database or "shop",
                 "mysql_version": "5.7.38", "sql": sql, "sql_kind": "SELECT"},
        "explain": [{"id": 1, "select_type": "SIMPLE", "table": "t_user",
                     "type": "ALL", "possible_keys": None, "key": None,
                     "key_len": None, "ref": None, "rows": 500000,
                     "Extra": "Using where; Using filesort"}],
        "explain_json": {},
        "tables": {"shop.t_user": {
            "schema": "shop", "table": "t_user",
            "create_table": "CREATE TABLE `t_user` (\n`id` bigint NOT NULL,\n"
                            "`user_name` varchar(64) DEFAULT NULL,\nPRIMARY KEY (`id`))",
            "index_columns": [
                {"INDEX_NAME": "PRIMARY", "NON_UNIQUE": 0, "SEQ_IN_INDEX": 1,
                 "COLUMN_NAME": "id", "CARDINALITY": 500000, "SUB_PART": None,
                 "INDEX_TYPE": "BTREE"}],
            "row_count_estimate": 500000, "data_size_mb": 120,
            "index_size_mb": 30, "engine": "InnoDB"}},
    }


@pytest.fixture(autouse=True)
def patch_mysql(monkeypatch):
    monkeypatch.setattr(analyses, "probe", fake_probe)
    monkeypatch.setattr(profiles, "pymysql", FakePymysql())
    yield


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def _wait_job(client, job_id, timeout=30):
    for _ in range(timeout * 5):
        j = client.get(f"/api/jobs/{job_id}").json()
        st = j["progress"].get("status")
        if st in ("done", "error"):
            return j
        time.sleep(0.2)
    raise AssertionError("作业超时未完成")


# ---------- 第一步：扫描 ----------

def test_01_scan_end_to_end(client):
    r = client.post("/api/projects/scan", json={"path": FIXTURE_PROJECT})
    assert r.status_code == 200
    data = r.json()
    job = _wait_job(client, data["job_id"])
    assert job["progress"]["status"] == "done", job["progress"].get("message")

    scan_id = data["scan_id"]
    entries = client.get(f"/api/scans/{scan_id}/entries?page_size=200").json()
    assert entries["total"] >= 10  # fixture 共 10 条 SQL
    deduped = client.get(f"/api/scans/{scan_id}/entries?deduped=true&page_size=200").json()
    assert deduped["total"] >= 1
    # 来源类型齐全
    sources = {e["source_type"] for e in entries["items"]}
    assert {"MyBatis-XML", "@Select注解", "MyBatis-Plus", "原生JDBC"} <= sources


# ---------- 数据库配置 ----------

def test_02_profile_crud_and_password_safety(client):
    r = client.post("/api/db-profiles", json={
        "name": "测试库", "host": "127.0.0.1", "port": 3306,
        "username": "root", "password": "super-secret-pw",
        "database_name": "shop",
    })
    assert r.status_code == 200
    pid = r.json()["id"]

    # 列表/详情不回显密码
    listed = client.get("/api/db-profiles").json()["items"]
    me = next(p for p in listed if p["id"] == pid)
    assert me["has_password"] is True
    assert "password" not in me or not me.get("password")
    assert "super-secret-pw" not in json.dumps(listed)

    # 测试连接（mock 成功）
    r = client.post(f"/api/db-profiles/{pid}/test", json={})
    assert r.status_code == 200
    assert r.json()["mysql_version"] == "5.7.38"

    # 未保存表单试连失败
    r = client.post("/api/db-profiles/test", json={
        "name": "x", "host": "10.255.255.1", "port": 3306,
        "username": "root", "password": "", "database_name": "shop",
    })
    assert r.status_code == 400

    # 编辑留空密码 → 保留原密码（不报 401/400）
    r = client.put(f"/api/db-profiles/{pid}", json={
        "name": "测试库2", "host": "127.0.0.1", "port": 3306,
        "username": "root", "password": "", "database_name": "shop",
    })
    assert r.status_code == 200


# ---------- 第二步：单条分析 ----------

def test_03_single_analysis_and_rerun(client):
    # 取最新扫描的第一个条目
    projects = client.get("/api/projects").json()["items"]
    scan = client.get(f"/api/projects/{projects[0]['id']}/scans").json()["items"][0]
    entry = client.get(f"/api/scans/{scan['id']}/entries?page_size=1").json()["items"][0]
    pid = client.get("/api/db-profiles").json()["items"][0]["id"]

    # 分析
    r = client.post("/api/analyses", json={
        "sql_entry_id": entry["id"], "profile_id": pid,
    })
    assert r.status_code == 200
    rec = r.json()
    assert rec["status"] == "ok"
    assert rec["diagnosis"]["summary"]["total"] >= 1
    assert rec["filled_sql"] and "?" not in rec["filled_sql"].split("WHERE")[-1][:200] \
        or "'1'" in rec["filled_sql"]
    # 密码不出现在任何响应字段
    assert "super-secret-pw" not in json.dumps(rec)
    assert rec["evidence"]["meta"].get("password") is None

    # 历史
    hist = client.get(f"/api/sql-entries/{entry['id']}/analyses").json()["items"]
    assert len(hist) >= 1

    # 编辑 SQL 后重新分析（仍挂同一 entry）
    r2 = client.post("/api/analyses", json={
        "sql_entry_id": entry["id"], "profile_id": pid,
        "sql_text": "SELECT id FROM t_user WHERE id = 1",
    })
    rec2 = r2.json()
    assert rec2["sql_text"] == "SELECT id FROM t_user WHERE id = 1"
    hist2 = client.get(f"/api/sql-entries/{entry['id']}/analyses").json()["items"]
    assert len(hist2) == len(hist) + 1

    # 导出报告
    rpt = client.get(f"/api/analyses/{rec['id']}/export")
    assert rpt.status_code == 200
    assert "根因定位" in rpt.text and "推荐" in rpt.text or "索引" in rpt.text
    assert "super-secret-pw" not in rpt.text


# ---------- 只读红线 ----------

def test_04_rejected_sql(client):
    pid = client.get("/api/db-profiles").json()["items"][0]["id"]
    r = client.post("/api/analyses", json={
        "sql_text": "DELETE FROM t_user WHERE id = 1; DROP TABLE t_user",
        "profile_id": pid,
    })
    assert r.status_code == 200
    rec = r.json()
    assert rec["status"] == "rejected"
    assert "白名单" in rec["error"] or "多条语句" in rec["error"] or "分号" in rec["error"]


# ---------- 批量分析 + 汇总 ----------

def test_05_batch_and_summary(client):
    projects = client.get("/api/projects").json()["items"]
    project_id = projects[0]["id"]
    scan = client.get(f"/api/projects/{project_id}/scans").json()["items"][0]
    pid = client.get("/api/db-profiles").json()["items"][0]["id"]

    r = client.post(f"/api/projects/{project_id}/analyze-batch",
                    json={"profile_id": pid, "scan_id": scan["id"]})
    assert r.status_code == 200
    job = _wait_job(client, r.json()["job_id"], timeout=60)
    assert job["progress"]["status"] == "done"

    summary = client.get(f"/api/scans/{scan['id']}/analysis-summary").json()
    assert summary["analyzed"] >= 1
    assert (summary["counts"]["critical"]
            + summary["counts"]["warning"]
            + summary["counts"]["none"]) >= 1
    # 问题条目可定位回 entry
    if summary["problem_entries"]:
        pe = summary["problem_entries"][0]
        assert pe["sql_entry_id"] and pe["max_severity"] in (
            "critical", "warning", "error", "rejected")


# ---------- 持久化（模拟重启） ----------

def test_06_persistence_across_restart(client):
    # 重新 init_db（幂等）后数据仍在
    database.init_db()
    projects = client.get("/api/projects").json()["items"]
    assert projects, "重启后项目数据丢失"
    pid = projects[0]["id"]
    scans = client.get(f"/api/projects/{pid}/scans").json()["items"]
    assert scans
    entries = client.get(f"/api/scans/{scans[0]['id']}/entries?page_size=1").json()
    assert entries["total"] >= 10
    summ = client.get(f"/api/scans/{scans[0]['id']}/analysis-summary").json()
    assert summ["analyzed"] >= 1
