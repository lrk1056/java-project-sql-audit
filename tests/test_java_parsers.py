"""Java 解析器测试：@Select / QueryWrapper / JDBC（AC-1/AC-3）。"""
import os

from backend.extractor import java_annotations, java_common, java_jdbc, java_wrapper
from backend.extractor.entities import build_index
from backend.extractor.extract import extract_project
from backend.extractor.scanner import scan_files

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "demo-project")


def test_lambda_wrapper_resolves_entity_and_columns():
    java = """
package com.example.service;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.example.entity.User;
public class UserService {
    private UserMapper userMapper;
    public Object find(String name, String email) {
        LambdaQueryWrapper<User> wrapper = new LambdaQueryWrapper<>();
        wrapper.eq(StringUtils.hasText(name), User::getUserName, name)
               .likeRight(User::getEmail, email)
               .orderByDesc(User::getId);
        return userMapper.selectList(wrapper);
    }
}
"""
    files = list(scan_files(FIXTURE))
    entities = build_index(files)
    entries = java_wrapper.extract_from_java("S.java", "S.java", java, entities)
    assert len(entries) == 1
    sql = entries[0]["sql"]
    assert "FROM t_user" in sql
    assert "user_name = ?" in sql
    assert "email LIKE ?" in sql
    assert "ORDER BY id DESC" in sql
    assert entries[0]["source_type"] == "MyBatis-Plus"


def test_inline_query_wrapper_string_columns():
    java = """
package com.example.service;
import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.example.entity.User;
public class S {
    private UserMapper userMapper;
    public Object q(Long id) {
        return userMapper.selectOne(new QueryWrapper<User>().eq("id", id).gt("gender", 0).last("LIMIT 1"));
    }
}
"""
    files = list(scan_files(FIXTURE))
    entities = build_index(files)
    entries = java_wrapper.extract_from_java("S.java", "S.java", java, entities)
    sql = entries[0]["sql"]
    assert "FROM t_user" in sql
    assert "id = ?" in sql and "gender > ?" in sql
    assert sql.endswith("LIMIT 1")


def test_select_annotation_simple_and_script():
    java = '''
package com.example.mapper;
import org.apache.ibatis.annotations.Select;
public interface M {
    @Select("SELECT id FROM t WHERE a = #{a}")
    Object findA(String a);

    @Select({"<script>", "SELECT * FROM t",
             "<where><if test=\\"b != null\\">AND b = #{b}</if></where>",
             "</script>"})
    Object findB(String b);
}
'''
    entries = java_annotations.extract_from_java("M.java", "M.java", java)
    assert len(entries) == 2
    assert entries[0]["method_name"] == "findA"
    assert entries[0]["sql"] == "SELECT id FROM t WHERE a = ?"
    assert entries[1]["method_name"] == "findB"
    assert entries[1]["sql"] == "SELECT * FROM t WHERE b = ?"
    assert entries[0]["source_type"] == "@Select注解"


def test_jdbc_string_var_and_concat():
    java = '''
package com.example.dao;
import org.springframework.jdbc.core.JdbcTemplate;
public class D {
    private JdbcTemplate jdbcTemplate;
    public Object find(String name) {
        String sql = "SELECT id FROM t WHERE name = '" + name + "'";
        return jdbcTemplate.queryForList(sql);
    }
    public Object one(Long id) {
        return jdbcTemplate.queryForObject("SELECT * FROM t WHERE id = ?", Long.class);
    }
}
'''
    entries = java_jdbc.extract_from_java("D.java", "D.java", java)
    sqls = {e["method_name"]: e["sql"] for e in entries}
    assert sqls["find"] == "SELECT id FROM t WHERE name = ?"
    assert sqls["one"] == "SELECT * FROM t WHERE id = ?"
    assert all(e["source_type"] == "原生JDBC" for e in entries)


def test_non_select_string_not_extracted():
    java = '''
public class D {
    void x() { jdbcTemplate.update("DELETE FROM t WHERE id = ?", 1); }
}
'''
    assert java_jdbc.extract_from_java("D.java", "D.java", java) == []


def test_end_to_end_fixture_all_four_sources():
    result = extract_project(FIXTURE)
    stats = result["stats"]
    by_source = stats["by_source"]
    assert by_source.get("MyBatis-XML", 0) >= 3
    assert by_source.get("@Select注解", 0) >= 2
    assert by_source.get("MyBatis-Plus", 0) >= 3
    assert by_source.get("原生JDBC", 0) >= 2
    # 无解析错误
    assert stats["errors"] == []
    assert stats["error_count"] == 0
