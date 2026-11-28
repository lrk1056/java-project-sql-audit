"""SQL 标准化测试（TR-3.3）。"""
from backend.extractor.normalize import normalize_sql


def test_keyword_uppercase_keep_string():
    sql = normalize_sql("select 'select from' as x from t where name = 'a'  and id=1")
    assert sql == "SELECT 'select from' AS x FROM t WHERE name = 'a' AND id=1"


def test_whitespace_collapse():
    sql = normalize_sql("SELECT  *\nFROM\t t   WHERE  x = 1")
    assert sql == "SELECT * FROM t WHERE x = 1"


def test_mybatis_params_replaced():
    sql = normalize_sql("SELECT * FROM t WHERE a = #{a} AND b = ${b}")
    assert "#{" not in sql and "${" not in sql
    assert sql.count("?") == 2


def test_backtick_identifier_preserved():
    sql = normalize_sql("select `order`, `Select` from `T`")
    assert "`order`" in sql and "`Select`" in sql and "`T`" in sql
    assert sql.startswith("SELECT")


def test_repair_order_direction_collapses_double():
    # 动态 SQL 双分支渲染产物：ORDER BY col DESC ASC → ORDER BY col DESC
    sql = normalize_sql("SELECT * FROM t ORDER BY subscription_total DESC ASC")
    assert sql == "SELECT * FROM t ORDER BY subscription_total DESC"
    sql2 = normalize_sql("SELECT * FROM t ORDER BY a ASC DESC")
    assert sql2 == "SELECT * FROM t ORDER BY a ASC"


def test_repair_order_direction_keeps_multi_column():
    # 多列排序（用逗号分隔）不应被误合并
    sql = normalize_sql("SELECT * FROM t ORDER BY a ASC, b DESC")
    assert sql == "SELECT * FROM t ORDER BY a ASC, b DESC"
