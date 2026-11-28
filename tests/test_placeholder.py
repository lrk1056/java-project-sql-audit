"""占位符填充测试（TR-7.2）。"""
from backend.analyzer.placeholder import fill_placeholders


def test_basic_and_in_and_limit():
    sql = "SELECT * FROM t WHERE a = ? AND b IN (?, ?) LIMIT ?"
    filled, count = fill_placeholders(sql)
    assert filled == "SELECT * FROM t WHERE a = '1' AND b IN ('1', '1') LIMIT 1"
    assert count == 4


def test_offset_integer():
    filled, count = fill_placeholders("SELECT * FROM t LIMIT ? OFFSET ?")
    assert filled == "SELECT * FROM t LIMIT 1 OFFSET 1"
    assert count == 2


def test_question_inside_string_untouched():
    filled, count = fill_placeholders("SELECT * FROM t WHERE name = '?' AND id = ?")
    assert filled == "SELECT * FROM t WHERE name = '?' AND id = '1'"
    assert count == 1


def test_question_in_backtick_untouched():
    filled, count = fill_placeholders("SELECT `what?` FROM t WHERE x = ?")
    assert filled == "SELECT `what?` FROM t WHERE x = '1'"
    assert count == 1


def test_no_placeholder():
    filled, count = fill_placeholders("SELECT 1")
    assert filled == "SELECT 1"
    assert count == 0


def test_order_by_then_limit_context():
    # ORDER BY 之后的 ? 是列位置/方向，不常见；LIMIT 后的 ? 必须是整数
    filled, count = fill_placeholders(
        "SELECT * FROM t WHERE name = ? ORDER BY id DESC LIMIT ?"
    )
    assert filled.endswith("LIMIT 1")
    assert "name = '1'" in filled
    assert count == 2
