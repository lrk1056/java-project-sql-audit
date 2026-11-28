"""白名单红线测试（TR-7.1）。"""
import pytest

from backend.analyzer.sql_probe import classify_sql, first_keyword


@pytest.mark.parametrize("sql", [
    "SELECT * FROM t",
    "  select id from t where a=1",
    "WITH x AS (SELECT 1) SELECT * FROM x",
    "SHOW TABLES",
    "EXPLAIN SELECT * FROM t",
    "DESCRIBE t",
    "DESC t",
    "/* 注释 */ SELECT 1",
    "-- 行注释\nSELECT 2",
])
def test_allowed(sql):
    kind, reason = classify_sql(sql)
    assert reason is None
    assert kind in ("SELECT", "WITH", "SHOW", "EXPLAIN", "DESCRIBE", "DESC")


@pytest.mark.parametrize("sql", [
    "UPDATE t SET a=1",
    "DELETE FROM t WHERE id=1",
    "DROP TABLE t",
    "ALTER TABLE t ADD COLUMN x INT",
    "INSERT INTO t VALUES (1)",
    "CREATE INDEX idx ON t(a)",
    "TRUNCATE TABLE t",
    "",
    "   ",
])
def test_rejected(sql):
    kind, reason = classify_sql(sql)
    assert kind is None
    assert reason


def test_multiple_statements_rejected():
    kind, reason = classify_sql("SELECT * FROM t; DROP TABLE t;")
    assert kind is None
    assert "多条语句" in reason


def test_trailing_semicolon_ok():
    kind, reason = classify_sql("SELECT * FROM t;")
    assert reason is None
    assert kind == "SELECT"


def test_first_keyword_skips_comments():
    assert first_keyword("-- xx\n   SELECT 1") == "SELECT"
    assert first_keyword("/* c */ WITH x SELECT 1") == "WITH"


@pytest.mark.parametrize("sql", [
    "SELECT * FROM t INTO OUTFILE '/tmp/x.csv'",
    "SELECT * FROM t INTO DUMPFILE '/tmp/x'",
    "SELECT LOAD_FILE('/etc/passwd')",
    "select * from t into outfile '/tmp/x'",
])
def test_danger_construct_rejected(sql):
    """INTO OUTFILE/DUMPFILE、LOAD_FILE 即使在 SELECT 中也必须拒绝（M1 回归）。"""
    kind, reason = classify_sql(sql)
    assert kind is None
    assert "只读红线" in reason


def test_danger_word_inside_string_literal_ok():
    """字符串字面量里出现 OUTFILE 字样不能误判。"""
    kind, reason = classify_sql("SELECT 'INTO OUTFILE' AS label FROM t")
    assert reason is None
    assert kind == "SELECT"
