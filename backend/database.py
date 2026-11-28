"""SQLite 数据访问层（仅依赖标准库 sqlite3）。

表结构：
- projects     被扫描的项目（按路径去重）
- scans        每次扫描作业（一个项目可多次扫描）
- sql_entries  第一步提取出的 SQL 条目
- db_profiles  MySQL 连接配置（密码本地存储，API 永不回显）
- analyses     第二步索引分析记录（证据 JSON + 诊断 JSON）
- jobs         后台作业（扫描/批量分析）状态与进度
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config

# 同一进程内串行化写操作（FastAPI 多线程访问）
_lock = threading.RLock()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_conn() -> sqlite3.Connection:
    """获取一个 SQLite 连接（row_factory=Row，外键开启）。"""
    config.ensure_dirs()
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """建表（幂等）。"""
    with _lock, get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                name            TEXT    NOT NULL,
                path            TEXT    NOT NULL UNIQUE,
                created_at      TEXT    NOT NULL,
                last_scanned_at TEXT
            );

            CREATE TABLE IF NOT EXISTS scans (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id   INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                created_at   TEXT    NOT NULL,
                total_count  INTEGER NOT NULL DEFAULT 0,
                unique_count INTEGER NOT NULL DEFAULT 0,
                stats_json   TEXT    NOT NULL DEFAULT '{}',
                status       TEXT    NOT NULL DEFAULT 'done',
                git_branch   TEXT    NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS sql_entries (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                scan_id     INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
                project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                file_path   TEXT    NOT NULL,
                location    TEXT    NOT NULL DEFAULT '',
                method_name TEXT    NOT NULL DEFAULT '',
                line_no     INTEGER,
                source_type TEXT    NOT NULL,
                sql         TEXT    NOT NULL,
                sql_hash    TEXT    NOT NULL,
                created_at  TEXT    NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_entries_scan    ON sql_entries(scan_id);
            CREATE INDEX IF NOT EXISTS idx_entries_project ON sql_entries(project_id);
            CREATE INDEX IF NOT EXISTS idx_entries_hash    ON sql_entries(sql_hash);

            CREATE TABLE IF NOT EXISTS db_profiles (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                name          TEXT    NOT NULL UNIQUE,
                host          TEXT    NOT NULL,
                port          INTEGER NOT NULL DEFAULT 3306,
                username      TEXT    NOT NULL,
                password      TEXT    NOT NULL DEFAULT '',
                database_name TEXT    NOT NULL DEFAULT '',
                is_default    INTEGER NOT NULL DEFAULT 0,
                created_at    TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS analyses (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id    INTEGER REFERENCES projects(id) ON DELETE CASCADE,
                sql_entry_id  INTEGER REFERENCES sql_entries(id) ON DELETE SET NULL,
                sql_text      TEXT    NOT NULL,
                filled_sql    TEXT    NOT NULL DEFAULT '',
                placeholder_count INTEGER NOT NULL DEFAULT 0,
                profile_id    INTEGER REFERENCES db_profiles(id) ON DELETE SET NULL,
                database_name TEXT    NOT NULL DEFAULT '',
                mode          TEXT    NOT NULL DEFAULT 'basic',
                status        TEXT    NOT NULL DEFAULT 'ok',
                evidence_json TEXT    NOT NULL DEFAULT '{}',
                diagnosis_json TEXT   NOT NULL DEFAULT '{}',
                error         TEXT    NOT NULL DEFAULT '',
                created_at    TEXT    NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_analyses_entry   ON analyses(sql_entry_id);
            CREATE INDEX IF NOT EXISTS idx_analyses_project ON analyses(project_id);

            CREATE TABLE IF NOT EXISTS jobs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                type        TEXT    NOT NULL,
                status      TEXT    NOT NULL DEFAULT 'queued',
                progress    INTEGER NOT NULL DEFAULT 0,
                message     TEXT    NOT NULL DEFAULT '',
                payload_json TEXT   NOT NULL DEFAULT '{}',
                created_at  TEXT    NOT NULL,
                finished_at TEXT
            );
            """
        )
        # 迁移：为旧库补充 is_default 列
        try:
            conn.execute("ALTER TABLE db_profiles ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0")
        except Exception:
            pass  # 列已存在

        # 迁移：为旧库补充 git_branch 列（扫描时的 git 分支名，非仓库则空串）
        try:
            conn.execute("ALTER TABLE scans ADD COLUMN git_branch TEXT NOT NULL DEFAULT ''")
        except Exception:
            pass  # 列已存在


# ==================== 通用辅助 ====================

def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None


def execute(sql: str, params: tuple = ()) -> int:
    """写操作，返回 lastrowid。"""
    with _lock, get_conn() as conn:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def query_one(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        return _row_to_dict(conn.execute(sql, params).fetchone())


def query_all(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ==================== projects ====================

def upsert_project(name: str, path: str) -> int:
    """按路径返回项目 id（不存在则创建）。"""
    with _lock, get_conn() as conn:
        row = conn.execute("SELECT id FROM projects WHERE path = ?", (path,)).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO projects(name, path, created_at) VALUES (?, ?, ?)",
            (name, path, _now()),
        )
        conn.commit()
        return cur.lastrowid


def touch_project(project_id: int) -> None:
    execute("UPDATE projects SET last_scanned_at = ? WHERE id = ?", (_now(), project_id))


def list_projects() -> List[Dict[str, Any]]:
    return query_all(
        """
        SELECT p.*,
               (SELECT COUNT(*) FROM scans s WHERE s.project_id = p.id) AS scan_count,
               (SELECT total_count  FROM scans s WHERE s.project_id = p.id
                  ORDER BY s.id DESC LIMIT 1) AS last_total,
               (SELECT unique_count FROM scans s WHERE s.project_id = p.id
                  ORDER BY s.id DESC LIMIT 1) AS last_unique,
               (SELECT git_branch  FROM scans s WHERE s.project_id = p.id
                  ORDER BY s.id DESC LIMIT 1) AS last_git_branch
        FROM projects p
        ORDER BY p.last_scanned_at DESC, p.id DESC
        """
    )


def get_project(project_id: int) -> Optional[Dict[str, Any]]:
    return query_one("SELECT * FROM projects WHERE id = ?", (project_id,))


def delete_project(project_id: int) -> None:
    execute("DELETE FROM projects WHERE id = ?", (project_id,))


# ==================== scans / sql_entries ====================

def create_scan(project_id: int) -> int:
    return execute(
        "INSERT INTO scans(project_id, created_at, status) VALUES (?, ?, 'running')",
        (project_id, _now()),
    )


def finish_scan(scan_id: int, total: int, unique: int, stats: Dict[str, Any],
                git_branch: str = "") -> None:
    execute(
        "UPDATE scans SET status='done', total_count=?, unique_count=?, stats_json=?, git_branch=? WHERE id=?",
        (total, unique, json.dumps(stats, ensure_ascii=False), git_branch or "", scan_id),
    )


def fail_scan(scan_id: int, message: str) -> None:
    execute(
        "UPDATE scans SET status='error', stats_json=? WHERE id=?",
        (json.dumps({"error": message}, ensure_ascii=False), scan_id),
    )


def list_scans(project_id: int) -> List[Dict[str, Any]]:
    return query_all(
        "SELECT * FROM scans WHERE project_id = ? ORDER BY id DESC", (project_id,)
    )


def get_scan(scan_id: int) -> Optional[Dict[str, Any]]:
    row = query_one("SELECT * FROM scans WHERE id = ?", (scan_id,))
    if row and row.get("stats_json"):
        row["stats"] = json.loads(row["stats_json"])
    return row


def insert_entries(entries: List[Dict[str, Any]]) -> None:
    """批量写入 SQL 条目。"""
    if not entries:
        return
    now = _now()
    rows = [
        (
            e["scan_id"], e["project_id"], e["file_path"], e.get("location", ""),
            e.get("method_name", ""), e.get("line_no"), e["source_type"],
            e["sql"], e["sql_hash"], now,
        )
        for e in entries
    ]
    with _lock, get_conn() as conn:
        conn.executemany(
            """INSERT INTO sql_entries
               (scan_id, project_id, file_path, location, method_name, line_no,
                source_type, sql, sql_hash, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        conn.commit()


def get_entry(entry_id: int) -> Optional[Dict[str, Any]]:
    return query_one("SELECT * FROM sql_entries WHERE id = ?", (entry_id,))


def list_entries(
    scan_id: int,
    keyword: str = "",
    source_type: str = "",
    deduped: bool = False,
    page: int = 1,
    page_size: int = 50,
) -> Dict[str, Any]:
    """查询某次扫描的 SQL 条目（搜索 / 来源过滤 / 去重 / 分页）。"""
    where = ["scan_id = ?"]
    params: List[Any] = [scan_id]
    if keyword:
        where.append("(sql LIKE ? OR file_path LIKE ? OR location LIKE ? OR method_name LIKE ?)")
        kw = f"%{keyword}%"
        params.extend([kw, kw, kw, kw])
    if source_type:
        parts = [s.strip() for s in source_type.split(",") if s.strip()]
        if len(parts) == 1:
            where.append("source_type = ?")
            params.append(parts[0])
        elif len(parts) > 1:
            placeholders = ",".join(["?"] * len(parts))
            where.append(f"source_type IN ({placeholders})")
            params.extend(parts)
    where_sql = " AND ".join(where)

    if deduped:
        # 去重视图：每条标准化 SQL 只保留首次出现的条目，附出现次数
        sql = f"""
            SELECT e.*, c.cnt AS occurrence_count
            FROM sql_entries e
            JOIN (
                SELECT sql_hash, MIN(id) AS min_id, COUNT(*) AS cnt
                FROM sql_entries WHERE {where_sql}
                GROUP BY sql_hash
            ) c ON c.min_id = e.id
            ORDER BY c.cnt DESC, e.id
        """
        count_sql = f"SELECT COUNT(DISTINCT sql_hash) AS n FROM sql_entries WHERE {where_sql}"
    else:
        sql = f"SELECT * FROM sql_entries WHERE {where_sql} ORDER BY id"
        count_sql = f"SELECT COUNT(*) AS n FROM sql_entries WHERE {where_sql}"

    with get_conn() as conn:
        total = conn.execute(count_sql, params).fetchone()["n"]
        if not deduped:
            sql += " LIMIT ? OFFSET ?"
            rows = conn.execute(sql, (*params, page_size, (page - 1) * page_size)).fetchall()
        else:
            # 去重视图分页
            sql += " LIMIT ? OFFSET ?"
            rows = conn.execute(sql, (*params, page_size, (page - 1) * page_size)).fetchall()
    return {"total": total, "page": page, "page_size": page_size,
            "items": [dict(r) for r in rows]}


def scan_deduped_entries(scan_id: int) -> List[Dict[str, Any]]:
    """批量分析用：返回该扫描下去重后的代表条目（每个 hash 取 id 最小者）。"""
    return query_all(
        """
        SELECT e.* FROM sql_entries e
        JOIN (SELECT sql_hash, MIN(id) AS min_id FROM sql_entries
              WHERE scan_id = ? GROUP BY sql_hash) c
          ON c.min_id = e.id
        ORDER BY e.id
        """,
        (scan_id,),
    )


# ==================== db_profiles ====================

def list_profiles() -> List[Dict[str, Any]]:
    rows = query_all("SELECT * FROM db_profiles ORDER BY id")
    for r in rows:
        r["has_password"] = bool(r.pop("password"))
    return rows


def get_profile(profile_id: int) -> Optional[Dict[str, Any]]:
    return query_one("SELECT * FROM db_profiles WHERE id = ?", (profile_id,))


def create_profile(data: Dict[str, Any]) -> int:
    return execute(
        """INSERT INTO db_profiles(name, host, port, username, password, database_name, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (data["name"], data["host"], int(data.get("port") or 3306),
         data["username"], data.get("password", ""), data.get("database_name", ""), _now()),
    )


def update_profile(profile_id: int, data: Dict[str, Any]) -> None:
    fields = ["name=?", "host=?", "port=?", "username=?", "database_name=?"]
    params: List[Any] = [data["name"], data["host"], int(data.get("port") or 3306),
                         data["username"], data.get("database_name", "")]
    if data.get("password"):  # 留空表示不修改密码
        fields.append("password=?")
        params.append(data["password"])
    params.append(profile_id)
    execute(f"UPDATE db_profiles SET {', '.join(fields)} WHERE id = ?", tuple(params))


def delete_profile(profile_id: int) -> None:
    execute("DELETE FROM db_profiles WHERE id = ?", (profile_id,))


def set_default_profile(profile_id: int) -> None:
    """设置默认配置（先清除所有默认，再设置当前）。"""
    with _lock, get_conn() as conn:
        conn.execute("UPDATE db_profiles SET is_default = 0")
        conn.execute("UPDATE db_profiles SET is_default = 1 WHERE id = ?", (profile_id,))
        conn.commit()


def get_default_profile() -> Optional[Dict[str, Any]]:
    row = query_one("SELECT * FROM db_profiles WHERE is_default = 1 LIMIT 1")
    return row


# ==================== analyses ====================

def create_analysis(record: Dict[str, Any]) -> int:
    return execute(
        """INSERT INTO analyses
           (project_id, sql_entry_id, sql_text, filled_sql, placeholder_count,
            profile_id, database_name, mode, status, evidence_json, diagnosis_json,
            error, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            record.get("project_id"), record.get("sql_entry_id"),
            record["sql_text"], record.get("filled_sql", ""),
            record.get("placeholder_count", 0), record.get("profile_id"),
            record.get("database_name", ""), record.get("mode", "basic"),
            record.get("status", "ok"),
            json.dumps(record.get("evidence", {}), ensure_ascii=False),
            json.dumps(record.get("diagnosis", {}), ensure_ascii=False),
            record.get("error", ""), _now(),
        ),
    )


def _parse_analysis(row: Dict[str, Any]) -> Dict[str, Any]:
    row["evidence"] = json.loads(row.pop("evidence_json") or "{}")
    row["diagnosis"] = json.loads(row.pop("diagnosis_json") or "{}")
    return row


def get_analysis(analysis_id: int) -> Optional[Dict[str, Any]]:
    row = query_one("SELECT * FROM analyses WHERE id = ?", (analysis_id,))
    return _parse_analysis(row) if row else None


def list_entry_analyses(entry_id: int) -> List[Dict[str, Any]]:
    rows = query_all(
        """SELECT id, sql_entry_id, sql_text, status, mode, database_name, error, created_at
           FROM analyses WHERE sql_entry_id = ? ORDER BY id DESC""",
        (entry_id,),
    )
    return rows


def list_scan_analyses(scan_id: int) -> List[Dict[str, Any]]:
    """批量结果汇总：每个去重条目取其最新一条分析。"""
    rows = query_all(
        """
        SELECT a.*, e.file_path, e.location, e.method_name, e.line_no,
               e.source_type, e.sql AS entry_sql
        FROM analyses a
        JOIN (
            SELECT sql_entry_id, MAX(id) AS max_id
            FROM analyses WHERE sql_entry_id IS NOT NULL
              AND sql_entry_id IN (SELECT id FROM sql_entries WHERE scan_id = ?)
            GROUP BY sql_entry_id
        ) m ON m.max_id = a.id
        JOIN sql_entries e ON e.id = a.sql_entry_id
        ORDER BY a.id DESC
        """,
        (scan_id,),
    )
    out = []
    for r in rows:
        r["diagnosis"] = json.loads(r.pop("diagnosis_json") or "{}")
        r.pop("evidence_json", None)
        out.append(r)
    return out


# ==================== jobs ====================

def create_job(job_type: str, payload: Optional[Dict[str, Any]] = None) -> int:
    return execute(
        "INSERT INTO jobs(type, status, progress, message, payload_json, created_at) "
        "VALUES (?, 'queued', 0, '', ?, ?)",
        (job_type, json.dumps(payload or {}, ensure_ascii=False), _now()),
    )


def update_job(job_id: int, status: str, progress: int, message: str = "") -> None:
    if status in ("done", "error"):
        execute(
            "UPDATE jobs SET status=?, progress=?, message=?, finished_at=? WHERE id=?",
            (status, progress, message, _now(), job_id),
        )
    else:
        execute(
            "UPDATE jobs SET status=?, progress=?, message=? WHERE id=?",
            (status, progress, message, job_id),
        )


def get_job(job_id: int) -> Optional[Dict[str, Any]]:
    row = query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if row:
        row["payload"] = json.loads(row.pop("payload_json") or "{}")
    return row


def reset_stale_jobs() -> None:
    """服务重启时，把上次未完成的作业标记为 error（内存进度已丢失）。"""
    execute("UPDATE jobs SET status='error', message='服务重启，作业中断', finished_at=? "
            "WHERE status IN ('queued','running')", (_now(),))
