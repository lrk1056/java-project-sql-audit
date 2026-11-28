"""规则诊断引擎测试（TR-8.1 ~ TR-8.4）。"""
from backend.analyzer.diagnosis import diagnose


def make_evidence(explain, tables, version="5.7.36", database="app"):
    """组装 probe 风格证据。

    tables: {表名: {"create_table": str, "index_columns": [...], "row_count_estimate": n}}
    explain: [{"table","type","key","rows","Extra",...}]
    """
    return {
        "meta": {"mysql_version": version, "database": database, "sql": ""},
        "explain": explain,
        "tables": {
            f"{database}.{name}": {
                "schema": database, "table": name,
                "create_table": info.get("create_table", f"CREATE TABLE `{name}` (`id` bigint NOT NULL)"),
                "index_columns": info.get("index_columns", []),
                "row_count_estimate": info.get("row_count_estimate", 0),
                "data_size_mb": 10, "index_size_mb": 2, "engine": "InnoDB",
            }
            for name, info in tables.items()
        },
    }


def idx(name, *cols, non_unique=1, cardinality=100):
    return [
        {"INDEX_NAME": name, "NON_UNIQUE": non_unique, "SEQ_IN_INDEX": i + 1,
         "COLUMN_NAME": c, "CARDINALITY": cardinality, "SUB_PART": None,
         "INDEX_TYPE": "BTREE"}
        for i, c in enumerate(cols)
    ]


# ---------- TR-8.1：大表全表扫描 + 缺索引 → critical + DDL ----------

def test_big_table_full_scan_missing_index_critical():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ALL", "key": None, "rows": 500000,
                  "Extra": "Using where"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`user_name` varchar(64) DEFAULT NULL,\nPRIMARY KEY (`id`)\n)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=500000),
            "row_count_estimate": 500000,
        }},
    )
    sql = "SELECT * FROM t WHERE user_name = '1'"
    diag = diagnose(ev, sql)
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R01_FULL_SCAN" in rule_ids
    assert "R03_MISSING_INDEX" in rule_ids
    critical = [f for f in diag["findings"] if f["severity"] == "critical"]
    assert critical, "应至少 1 条 critical"
    assert diag["index_ddls"], "应生成索引 DDL"
    ddl = diag["index_ddls"][0]["ddl"]
    assert "user_name" in ddl
    assert ddl.startswith("ALTER TABLE `t` ADD INDEX")


# ---------- TR-8.2：已有等值前缀索引不误报 ----------

def test_existing_prefix_index_no_missing_finding():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ref", "key": "idx_un", "rows": 10,
                  "Extra": "Using where"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`user_name` varchar(64) DEFAULT NULL,\n`age` int DEFAULT NULL\n)",
            "index_columns": idx("PRIMARY", "id", non_unique=0) +
                             idx("idx_un", "user_name", "age", cardinality=400000),
            "row_count_estimate": 500000,
        }},
    )
    diag = diagnose(ev, "SELECT id FROM t WHERE user_name = '1' AND age > 1")
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R03_MISSING_INDEX" not in rule_ids
    assert "R01_FULL_SCAN" not in rule_ids
    assert diag["index_ddls"] == []


# ---------- TR-8.3：深分页 + 前置通配符 ----------

def test_deep_paging_and_like_prefix_wildcard():
    ev = make_evidence(
        explain=[{"table": "t", "type": "range", "key": "idx_name", "rows": 20,
                  "Extra": "Using index condition; Using filesort"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`name` varchar(64) DEFAULT NULL\n)",
            "index_columns": idx("idx_name", "name", cardinality=1000),
            "row_count_estimate": 50000,
        }},
    )
    sql = "SELECT * FROM t WHERE name LIKE '%abc' ORDER BY id LIMIT 100000, 10"
    diag = diagnose(ev, sql)
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R06_DEEP_PAGING" in rule_ids
    assert "R08_LIKE_PREFIX_WILDCARD" in rule_ids
    assert "R02_FILESORT" in rule_ids
    rewrite_text = " ".join(r["sql_template"] for r in diag["rewrites"])
    assert "INNER JOIN" in rewrite_text.upper() or "延迟关联" in " ".join(
        r["title"] for r in diag["rewrites"])
    # LIKE 右模糊/全文建议
    assert any("FULLTEXT" in r["sql_template"].upper() or "LIKE " in r["sql_template"]
               for r in diag["rewrites"])


# ---------- 函数包裹 + 隐式转换 ----------

def test_function_wrap_and_implicit_cast():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ALL", "key": None, "rows": 50000, "Extra": "Using where"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`phone` varchar(20) DEFAULT NULL,\n`create_time` datetime DEFAULT NULL\n)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=50000),
            "row_count_estimate": 50000,
        }},
    )
    sql = "SELECT id FROM t WHERE DATE(create_time) = '2024-01-01' AND phone = 13800001234"
    diag = diagnose(ev, sql)
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R04_FUNC_WRAP" in rule_ids
    assert "R05_IMPLICIT_CAST" in rule_ids
    rewrite = " ".join(r["sql_template"] for r in diag["rewrites"])
    assert "create_time <" in rewrite  # DATE → 范围改写


# ---------- filesort / temporary 触发 ----------

def test_filesort_and_temporary():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ALL", "key": None, "rows": 20000,
                  "Extra": "Using where; Using temporary; Using filesort"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`gid` int DEFAULT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=20000),
            "row_count_estimate": 20000,
        }},
    )
    diag = diagnose(ev, "SELECT gid, COUNT(*) FROM t WHERE gid > 1 GROUP BY gid ORDER BY gid")
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R02_FILESORT" in rule_ids
    assert "R02_TEMPORARY" in rule_ids
    # 配置建议出现
    assert any("tmp_table" in a or "sort_buffer" in a for a in diag["config_advice"])


# ---------- TR-8.4：5.7 版本门控，无 8.0 语法 ----------

def test_version_gate_57_no_80_syntax():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ALL", "key": None, "rows": 500000, "Extra": "Using where"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`a` int DEFAULT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=500000),
            "row_count_estimate": 500000,
        }},
        version="5.7.36",
    )
    diag = diagnose(ev, "SELECT * FROM t WHERE a = 1 ORDER BY id DESC")
    # 8.0 专属语法不得出现在任何可执行 DDL 中
    ddl_text = " ".join(d["ddl"].upper() for d in diag["index_ddls"])
    assert "INVISIBLE" not in ddl_text
    assert "DESC" not in ddl_text
    assert "FUNCTIONAL" not in ddl_text or "CREATE INDEX" not in ddl_text
    assert any("5.7" in g for g in diag["version_gates"])


# ---------- JOIN 关联列缺索引 ----------

def test_join_column_no_index():
    ev = make_evidence(
        explain=[
            {"table": "u", "type": "ALL", "key": None, "rows": 100000, "Extra": "Using where; Using join buffer"},
            {"table": "o", "type": "ALL", "key": None, "rows": 200000, "Extra": ""},
        ],
        tables={
            "user": {
                "create_table": "CREATE TABLE `user` (\n`id` bigint NOT NULL)",
                "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=100000),
                "row_count_estimate": 100000,
            },
            "orders": {
                "create_table": "CREATE TABLE `orders` (\n`id` bigint NOT NULL,\n`uid` bigint DEFAULT NULL)",
                "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=200000),
                "row_count_estimate": 200000,
            },
        },
    )
    sql = "SELECT o.id FROM orders o JOIN user u ON o.uid = u.id WHERE u.status = 1"
    diag = diagnose(ev, sql)
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R03_JOIN_NO_INDEX" in rule_ids
    ddl_text = " ".join(d["ddl"] for d in diag["index_ddls"])
    assert "orders" in ddl_text and "uid" in ddl_text


# ---------- 低区分度索引 ----------

def test_low_selectivity_info():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ref", "key": "idx_status", "rows": 300000, "Extra": "Using where"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`status` tinyint DEFAULT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=500000)
                             + idx("idx_status", "status", cardinality=3),
            "row_count_estimate": 500000,
        }},
    )
    diag = diagnose(ev, "SELECT id FROM t WHERE status = 1")
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R09_LOW_SELECTIVITY" in rule_ids


# ---------- M3 回归：括号内 OR 组必须解析并触发 OR 规则 ----------

def test_parenthesized_or_group_parsed():
    from backend.analyzer.sql_structure import parse_sql_structure
    st = parse_sql_structure(
        "SELECT id FROM t WHERE a = '1' AND (b = '2' OR c = '3')")
    assert st.has_or is True
    cols = {cd.column for cd in st.conditions}
    assert "b" in cols and "c" in cols and "a" in cols


def test_parenthesized_or_triggers_or_rule():
    ev = make_evidence(
        explain=[{"table": "t", "type": "ref", "key": "idx_a", "rows": 100,
                  "Extra": "Using where"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`a` int DEFAULT NULL,\n`b` int DEFAULT NULL,\n`c` int DEFAULT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=50000)
                             + idx("idx_a", "a", cardinality=50000),
            "row_count_estimate": 50000,
        }},
    )
    diag = diagnose(ev, "SELECT id FROM t WHERE a = 1 AND (b = 2 OR c = 3)")
    rule_ids = {f["rule_id"] for f in diag["findings"]}
    assert "R03_OR_NO_INDEX" in rule_ids


# ---------- L2 回归：LIMIT count OFFSET offset 语义 ----------

def test_limit_offset_keyword_syntax():
    from backend.analyzer.sql_structure import parse_sql_structure
    st = parse_sql_structure("SELECT id FROM t WHERE a = 1 LIMIT 10 OFFSET 100000")
    assert st.limit_offset == 100000
    assert st.limit_count == 10
    # 逗号形态保持不变
    st2 = parse_sql_structure("SELECT id FROM t LIMIT 50000, 20")
    assert st2.limit_offset == 50000 and st2.limit_count == 20


def test_offset_keyword_triggers_deep_paging():
    ev = make_evidence(
        explain=[{"table": "t", "type": "range", "key": "idx_a", "rows": 20,
                  "Extra": "Using index condition"}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL,\n`a` int DEFAULT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=50000)
                             + idx("idx_a", "a", cardinality=50000),
            "row_count_estimate": 50000,
        }},
    )
    diag = diagnose(ev, "SELECT id FROM t WHERE a = 1 LIMIT 10 OFFSET 100000")
    assert "R06_DEEP_PAGING" in {f["rule_id"] for f in diag["findings"]}


# ---------- M2 回归：延迟关联模板用主键 JOIN ----------

def test_delayed_join_uses_primary_key():
    ev = make_evidence(
        explain=[{"table": "orders", "type": "range", "key": "idx_ct",
                  "rows": 20, "Extra": "Using filesort"}],
        tables={"orders": {
            "create_table": "CREATE TABLE `orders` (\n`id` bigint NOT NULL,\n`create_time` datetime DEFAULT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=800000)
                             + idx("idx_ct", "create_time", cardinality=800000),
            "row_count_estimate": 800000,
        }},
    )
    diag = diagnose(ev,
        "SELECT * FROM orders ORDER BY create_time DESC LIMIT 100000, 10")
    rw = [r for r in diag["rewrites"] if "延迟关联" in r["title"]]
    assert rw, "应生成延迟关联重写"
    sql_tpl = rw[0]["sql_template"]
    # JOIN 条件必须是主键=主键，不能拿排序列关联
    assert "tmp.`id` = t.`id`" in sql_tpl
    assert "tmp.id = t.`create_time`" not in sql_tpl


# ---------- 健康 SQL 无 critical ----------

def test_healthy_query_no_critical():
    ev = make_evidence(
        explain=[{"table": "t", "type": "const", "key": "PRIMARY", "rows": 1, "Extra": ""}],
        tables={"t": {
            "create_table": "CREATE TABLE `t` (\n`id` bigint NOT NULL)",
            "index_columns": idx("PRIMARY", "id", non_unique=0, cardinality=1000),
            "row_count_estimate": 1000,
        }},
    )
    diag = diagnose(ev, "SELECT id FROM t WHERE id = 1")
    assert diag["summary"]["critical"] == 0
    assert diag["summary"]["max_severity"] in ("none", "info")
