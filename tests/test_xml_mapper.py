"""MyBatis XML 动态标签展开测试（AC-2 / TR-3.1）。"""
from backend.extractor.xml_mapper import extract_from_xml

BASE = '<mapper namespace="com.example.M">{body}</mapper>'


def parse(xml_body: str):
    entries = extract_from_xml("M.xml", "M.xml", BASE.format(body=xml_body))
    assert len(entries) == 1
    return entries[0]["sql"]


def test_where_if_and_foreach():
    sql = parse(
        '<select id="a">'
        'SELECT * FROM t '
        '<where>'
        '<if test="n != null">AND name = #{n}</if>'
        '<if test="s != null">AND status = ${s}</if>'
        '</where>'
        '</select>'
    )
    assert sql == "SELECT * FROM t WHERE name = ? AND status = ?"


def test_foreach_in():
    sql = parse(
        '<select id="a">SELECT id FROM t WHERE id IN '
        '<foreach collection="ids" item="i" open="(" separator="," close=")">#{i}</foreach>'
        '</select>'
    )
    assert sql == "SELECT id FROM t WHERE id IN (?,?,?)"


def test_include_sql_fragment():
    sql = parse(
        '<sql id="cols">id, name</sql>'
        '<select id="a">SELECT <include refid="cols"/> FROM t</select>'
    )
    assert sql == "SELECT id, name FROM t"


def test_trim_prefix_overrides():
    sql = parse(
        '<select id="a">SELECT * FROM t '
        '<trim prefix="WHERE" prefixOverrides="AND |OR ">'
        '<if test="g != null">AND gender = #{g}</if>'
        '</trim></select>'
    )
    assert sql == "SELECT * FROM t WHERE gender = ?"


def test_dollar_and_hash_both_placeholder():
    sql = parse('<select id="a">SELECT * FROM t WHERE a = #{x} AND b = ${y}</select>')
    assert "a = ?" in sql and "b = ?" in sql


def test_foreach_textual_separator_keeps_spaces():
    # 分隔符带语义空格（如 " OR "）必须保留，否则会产生
    # FIND_IN_SET(?)ORFIND_IN_SET(?) 这种 token 粘连导致 SQL 报错。
    sql = parse(
        '<select id="a">SELECT * FROM t WHERE '
        '<if test="tags != null">AND ('
        '<foreach collection="tags" item="i" separator=" OR ">FIND_IN_SET(#{i}, tags)</foreach>'
        ')</if>'
        '</select>'
    )
    assert "FIND_IN_SET(?, tags) OR FIND_IN_SET(?, tags) OR FIND_IN_SET(?, tags)" in sql


def test_if_both_branches_render_order_direction_collapsed():
    # 两个互斥 <if> 分别输出 DESC / ASC，因无法评估 OGNL 会都被渲染，
    # 标准化阶段应合并为单一排序方向（取第一个）。
    from backend.extractor.normalize import normalize_sql
    sql = parse(
        '<select id="a">SELECT * FROM t '
        '<if test="x != null">ORDER BY a</if>'
        '<if test="d != null">DESC</if>'
        '<if test="d == null">ASC</if>'
        '</select>'
    )
    norm = normalize_sql(sql)
    assert "DESC ASC" not in norm and "ASC DESC" not in norm
    assert norm.endswith("DESC") or norm.endswith("ASC")


def test_line_number_present():
    xml = (
        '<?xml version="1.0"?>\n'
        '<mapper namespace="c">\n'
        '  <select id="a">SELECT 1</select>\n'
        '</mapper>'
    )
    entries = extract_from_xml("M.xml", "M.xml", xml)
    assert entries[0]["line_no"] == 3
    assert entries[0]["method_name"] == "a"
