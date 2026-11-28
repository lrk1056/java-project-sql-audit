"""MySQL 只读证据探测（移植自 sql-index-analysis skill 的 sql_probe.py）。

对一条 SQL 做只读证据采集，输出结构化 dict 供规则引擎诊断：
  默认五件套：
    1. EXPLAIN（经典表格）
    2. EXPLAIN FORMAT=JSON（cost 估算）
    3. SHOW CREATE TABLE（涉及表结构与索引定义）
    4. 索引统计（information_schema.STATISTICS，含 cardinality）
    5. 表行数/体积估算（information_schema.TABLES）
  按需深挖：
    deep_trace  OPTIMIZER_TRACE（仅会话级临时 SET）
    benchmark   真实执行一次并计时（仅 SELECT，注入 MAX_EXECUTION_TIME）

红线（全局只读）：
  - 白名单：仅 SELECT / SHOW / EXPLAIN / DESCRIBE / WITH 开头
  - 永不执行 DDL/DML；唯一允许的非查询语句是会话级 SET optimizer_trace
  - 拒绝多语句

与原 skill 的差异：连接配置从 db_profiles 记录（dict）传入，不再读 env 文件。
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

import pymysql
from pymysql.cursors import DictCursor, SSCursor

# 白名单：允许的 SQL 首个关键字
ALLOWED_LEADING_KEYWORDS = {"SELECT", "SHOW", "EXPLAIN", "DESCRIBE", "DESC", "WITH"}
BENCHMARKABLE_KEYWORDS = {"SELECT"}


class SqlRejectedError(Exception):
    """违反只读红线（白名单拒绝 / 多语句）。"""


class ProbeConnectionError(Exception):
    """数据库连接失败。"""


class ProbeError(Exception):
    """探测过程中的 MySQL 错误（如 EXPLAIN 语法错误）。"""


# ==================== SQL 安全分类 ====================

def _skip_comments(sql: str, i: int) -> int:
    n = len(sql)
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
        elif sql.startswith("#", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
        else:
            break
    return i


def first_keyword(sql: str) -> str:
    i = _skip_comments(sql, 0)
    m = re.match(r"[A-Za-z_]+", sql[i:])
    return m.group(0).upper() if m else ""


def has_multiple_statements(sql: str) -> bool:
    """保守检测：去掉末尾分号后仍含分号即拒绝（字符串内分号宁可误拒）。"""
    body = sql.strip().rstrip(";").strip()
    return ";" in body


def mask_literals_and_comments(sql: str) -> str:
    """把字符串字面量、反引号标识符、注释内容替换为空格，保留关键字与结构。

    用于在"跳过引号内容"的前提下做危险模式检测。
    """
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if sql.startswith("--", i) or sql.startswith("#", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
            out.append(" ")
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
            out.append(" ")
            continue
        if c in ("'", '"', "`"):
            quote = c
            i += 1
            while i < n:
                if sql[i] == quote:
                    # 字符串内双写转义（'' / ""）
                    if quote != "`" and i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append("  ")
            continue
        out.append(c)
        i += 1
    return "".join(out)


# SELECT 中仍可能产生写/读文件副作用的危险构造
_DANGER_PATTERNS = (
    r"\bINTO\s+OUTFILE\b",
    r"\bINTO\s+DUMPFILE\b",
    r"\bLOAD_FILE\s*\(",
)


def has_danger_construct(sql: str) -> Optional[str]:
    """检测白名单语句内的危险构造（INTO OUTFILE/DUMPFILE、LOAD_FILE）。"""
    masked = mask_literals_and_comments(sql)
    for pat in _DANGER_PATTERNS:
        if re.search(pat, masked, re.IGNORECASE):
            return pat
    return None


def classify_sql(sql: str) -> Tuple[Optional[str], Optional[str]]:
    """返回 (语句类型, 拒绝原因)。"""
    if not sql or not sql.strip():
        return None, "SQL 为空"
    if has_multiple_statements(sql):
        return None, "检测到多条语句（分号分隔）。只读红线：一次只允许一条语句"
    if has_danger_construct(sql):
        return None, (
            "SQL 包含 INTO OUTFILE/DUMPFILE 或 LOAD_FILE 等危险构造，"
            "可能在数据库服务器上读写文件，违反只读红线，已拒绝。"
        )
    kw = first_keyword(sql)
    if kw not in ALLOWED_LEADING_KEYWORDS:
        return None, (
            f"SQL 以 {kw or '<无法识别>'} 开头，不在白名单内。"
            f"只允许: {', '.join(sorted(ALLOWED_LEADING_KEYWORDS))}。"
            "任何 DDL/DML 修改操作一律拒绝（只读红线）"
        )
    return kw, None


# ==================== 连接 ====================

def connect(profile: Dict[str, Any], database: Optional[str] = None,
            read_timeout: Optional[int] = None) -> pymysql.connections.Connection:
    """用 db_profiles 记录建立连接。

    profile 键：host/port/username/password/database_name；
    database 非空时覆盖默认库（跨库分析）。
    """
    kwargs = dict(
        host=profile["host"],
        port=int(profile.get("port") or 3306),
        user=profile.get("username") or profile.get("user") or "root",
        password=profile.get("password") or "",
        database=database or profile.get("database_name") or profile.get("database") or None,
        charset="utf8mb4",
        connect_timeout=10,
        cursorclass=DictCursor,
    )
    if read_timeout:
        kwargs["read_timeout"] = read_timeout
    return pymysql.connect(**kwargs)


# ==================== 证据采集 ====================

def extract_tables(explain_rows: List[Dict[str, Any]]) -> List[str]:
    tables: List[str] = []
    for row in explain_rows:
        name = row.get("table")
        if not name or str(name).startswith("<"):
            continue
        if name not in tables:
            tables.append(name)
    return tables


_NON_ALIAS_KEYWORDS = {
    "AS", "ON", "USING", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "OUTER",
    "CROSS", "NATURAL", "STRAIGHT_JOIN", "GROUP", "ORDER", "LIMIT", "HAVING",
    "UNION", "SET", "FORCE", "USE", "IGNORE", "INDEX", "KEY", "FOR",
}

_TABLE_REF = r"(?:`[^`]+`\s*\.\s*`[^`]+`|`[^`]+`|[\w$]+(?:\s*\.\s*[\w$]+)?)"
_ALIAS_RE = re.compile(
    rf"(?i)\b(?:FROM|JOIN)\s+({_TABLE_REF})(?:\s+(?:AS\s+)?(`[^`]+`|[\w$]+))?",
)


def extract_alias_map(sql: str) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for m in _ALIAS_RE.finditer(sql):
        table = m.group(1).replace("`", "").replace(" ", "")
        alias = (m.group(2) or "").replace("`", "")
        if not alias or alias.upper() in _NON_ALIAS_KEYWORDS:
            continue
        mapping[alias] = table
    return mapping


def resolve_schema(default_db: str, table_name: str) -> Tuple[str, str]:
    if "." in table_name:
        schema, _, name = table_name.partition(".")
        return schema.strip("`"), name.strip("`")
    return default_db, table_name.strip("`")


def fetch_table_info(conn, schema: str, table: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {"schema": schema, "table": table}
    try:
        with conn.cursor() as cur:
            cur.execute(f"SHOW CREATE TABLE `{schema}`.`{table}`")
            row = cur.fetchone()
            info["create_table"] = (row.get("Create Table")
                                   or row.get("Create View") or "")
    except Exception as e:  # noqa: BLE001
        info["create_table_error"] = str(e)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, "
                "CARDINALITY, SUB_PART, INDEX_TYPE "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
                "ORDER BY INDEX_NAME, SEQ_IN_INDEX",
                (schema, table),
            )
            info["index_columns"] = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        info["index_columns_error"] = str(e)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, ENGINE, "
                "ROW_FORMAT, TABLE_COLLATION FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                (schema, table),
            )
            trow = cur.fetchone()
            if trow:
                info["row_count_estimate"] = trow.get("TABLE_ROWS")
                info["data_size_mb"] = round((trow.get("DATA_LENGTH") or 0) / 1024 / 1024, 2)
                info["index_size_mb"] = round((trow.get("INDEX_LENGTH") or 0) / 1024 / 1024, 2)
                info["engine"] = trow.get("ENGINE")
                info["row_format"] = trow.get("ROW_FORMAT")
            else:
                info["table_stats_error"] = "information_schema.TABLES 未找到该表"
    except Exception as e:  # noqa: BLE001
        info["table_stats_error"] = str(e)
    return info


def collect_optimizer_trace(conn, sql: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    cur = conn.cursor()
    try:
        cur.execute("SET optimizer_trace='enabled=on'")
        try:
            cur.execute(f"EXPLAIN {sql}")
            cur.fetchall()
            cur.execute(
                "SELECT TRACE, MISSING_BYTES_BEYOND_MAX_MEM_SIZE, "
                "INSUFFICIENT_PRIVILEGES FROM information_schema.OPTIMIZER_TRACE"
            )
            rows = cur.fetchall()
            if rows and rows[0].get("TRACE"):
                trace_str = rows[0]["TRACE"]
                try:
                    result["trace"] = json.loads(trace_str)
                except json.JSONDecodeError:
                    result["trace_raw"] = trace_str
                missing = rows[0].get("MISSING_BYTES_BEYOND_MAX_MEM_SIZE") or 0
                if missing > 0:
                    result["warning"] = (
                        f"trace 被截断，超出 optimizer_trace_max_mem_size {missing} 字节"
                    )
                if rows[0].get("INSUFFICIENT_PRIVILEGES"):
                    result["warning"] = "权限不足，trace 内容可能不完整"
            else:
                result["warning"] = "OPTIMIZER_TRACE 为空（该语句类型可能不被追踪）"
        finally:
            try:
                cur.execute("SET optimizer_trace='enabled=off'")
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        result["error"] = str(e)
    finally:
        cur.close()
    return result


def inject_max_execution_time(sql: str, timeout_ms: int) -> Tuple[str, bool]:
    i = _skip_comments(sql, 0)
    m = re.match(r"(?i:select)\b", sql[i:])
    if not m:
        return sql, False
    insert_at = i + m.end()
    hint = f" /*+ MAX_EXECUTION_TIME({int(timeout_ms)}) */"
    return sql[:insert_at] + hint + sql[insert_at:], True


def run_benchmark(profile: Dict[str, Any], sql: str, timeout_ms: int,
                  database: Optional[str] = None) -> Dict[str, Any]:
    kw = first_keyword(sql)
    if kw not in BENCHMARKABLE_KEYWORDS:
        return {"skipped": f"只允许对 SELECT 实测计时，当前语句类型: {kw}"}
    timed_sql, injected = inject_max_execution_time(sql, timeout_ms)
    conn = connect(profile, database=database, read_timeout=int(timeout_ms / 1000) + 10)
    result: Dict[str, Any] = {"max_execution_time_ms": timeout_ms,
                              "hint_injected": injected}
    try:
        start = time.perf_counter()
        cur = conn.cursor(SSCursor)
        row_count = 0
        try:
            cur.execute(timed_sql)
            for _ in cur:
                row_count += 1
        finally:
            cur.close()
        result["elapsed_seconds"] = round(time.perf_counter() - start, 3)
        result["row_count"] = row_count
    except pymysql.err.OperationalError as e:
        code = e.args[0] if e.args else None
        if code == 3024:
            result["timeout"] = f"查询执行时间超过 {timeout_ms}ms 上限，已被服务端中断"
        else:
            result["error"] = str(e)
    except Exception as e:  # noqa: BLE001
        result["error"] = str(e)
    finally:
        conn.close()
    return result


# ==================== 序列化辅助 ====================

def json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if isinstance(obj, set):
        return sorted(obj)
    return str(obj)


def to_jsonable(obj: Any) -> Any:
    """把探测结果转为可 JSON 序列化的纯数据。"""
    return json.loads(json.dumps(obj, ensure_ascii=False, default=json_default))


# ==================== 主入口 ====================

def run_probe(profile: Dict[str, Any], sql: str, deep_trace: bool = False,
              benchmark: bool = False, timeout_ms: int = 30000,
              database: Optional[str] = None) -> Dict[str, Any]:
    """采集证据。调用方应先通过 classify_sql 白名单校验。"""
    result: Dict[str, Any] = {"warnings": []}
    # read_timeout 兜底：防止统计信息查询等会话长时间挂起占用批量线程
    conn = connect(profile, database=database,
                   read_timeout=max(10, int(timeout_ms / 1000)))
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            version = cur.fetchone()["VERSION()"]
            cur.execute("SELECT DATABASE()")
            current_db = cur.fetchone()["DATABASE()"] or database or profile.get("database_name") or ""

        result["meta"] = {
            "host": profile.get("host"),
            "port": int(profile.get("port") or 3306),
            "user": profile.get("username"),
            "database": current_db,
            "mysql_version": version,
            "sql": sql.strip(),
            "sql_kind": first_keyword(sql),
        }

        with conn.cursor() as cur:
            cur.execute(f"EXPLAIN {sql}")
            result["explain"] = cur.fetchall()

        try:
            with conn.cursor() as cur:
                cur.execute(f"EXPLAIN FORMAT=JSON {sql}")
                row = cur.fetchone()
                raw = row.get("EXPLAIN") if row else None
                result["explain_json"] = json.loads(raw) if raw else None
        except Exception as e:  # noqa: BLE001
            result["explain_json_error"] = str(e)

        alias_map = extract_alias_map(sql)
        tables_info: Dict[str, Any] = {}
        for name in extract_tables(result["explain"]):
            name = alias_map.get(name, name)
            sch, tbl = resolve_schema(current_db, name)
            tables_info[f"{sch}.{tbl}"] = fetch_table_info(conn, sch, tbl)
        result["tables"] = tables_info

        if deep_trace:
            result["optimizer_trace"] = collect_optimizer_trace(conn, sql)
    finally:
        conn.close()

    if benchmark:
        try:
            result["benchmark"] = run_benchmark(profile, sql, timeout_ms, database=database)
        except Exception as e:  # noqa: BLE001 — 基准失败不影响五件套
            result["benchmark"] = {"error": str(e)}

    return to_jsonable(result)


def probe(profile: Dict[str, Any], sql: str, deep_trace: bool = False,
          benchmark: bool = False, timeout_ms: int = 30000,
          database: Optional[str] = None) -> Dict[str, Any]:
    """函数式入口：白名单校验 → 证据采集；异常分类抛出。

    - SqlRejectedError     白名单/多语句拒绝
    - ProbeConnectionError 连接失败
    - ProbeError           MySQL 执行错误（EXPLAIN 阶段等）
    """
    kind, reason = classify_sql(sql)
    if reason:
        raise SqlRejectedError(reason)
    try:
        return run_probe(profile, sql, deep_trace=deep_trace, benchmark=benchmark,
                         timeout_ms=timeout_ms, database=database)
    except pymysql.err.OperationalError as e:
        code = e.args[0] if e.args else None
        msg = e.args[1] if len(e.args) > 1 else str(e)
        if code in (2003, 2006, 1045, 1698, 1044):
            raise ProbeConnectionError(f"数据库连接失败: {msg}") from e
        raise ProbeError(f"MySQL 错误: {msg}") from e
    except pymysql.err.MySQLError as e:
        raise ProbeError(f"MySQL 错误: {e}") from e
