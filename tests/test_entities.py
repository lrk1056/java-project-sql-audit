"""实体索引冲突回归测试。

核心回归点：多模块项目中常出现「简单类名相同」的类
（例如真实实体 ResumeSkillItem 与 DTO 里的嵌套静态类 ResumeSkillItem）。
build_index 必须优先保留带 @TableName 的「真实体」，否则表名会被
无 @TableName 的类覆盖，导致 Wrapper 重建 SQL 用到错误表名，
批量分析误报「表不存在」。
"""
import os
import tempfile

from backend.extractor.entities import build_index
from backend.extractor.scanner import SourceFile


def _write(tmpdir, name, content):
    path = os.path.join(tmpdir, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return SourceFile(rel_path=name, abs_path=path)


ENTITY = """
package com.example.data.repository.entity.demo;
import com.baomidou.mybatisplus.annotation.TableName;
@TableName("resume_skill")
public class ResumeSkillItem {
    private Long id;
    private Long resumeId;
}
"""

DTO = """
package com.example.data.dto.demo;
import java.io.Serializable;
public class ResumeSkillDTO {
    public static class ResumeSkillItem implements Serializable {
        private Long id;
    }
}
"""


def test_real_entity_wins_regardless_of_order():
    for order in (("Entity.java", ENTITY, "Dto.java", DTO),
                  ("Dto.java", DTO, "Entity.java", ENTITY)):
        with tempfile.TemporaryDirectory() as tmp:
            f1 = _write(tmp, order[0], order[1])
            f2 = _write(tmp, order[2], order[3])
            idx = build_index([f1, f2])
            assert idx["ResumeSkillItem"]["table"] == "resume_skill", \
                f"顺序 {order[0]},{order[2]} 下实体未被优先保留: {idx['ResumeSkillItem']}"
            assert idx["ResumeSkillItem"].get("has_table_name") is True


def test_plain_class_without_tablename_falls_back_to_snake():
    with tempfile.TemporaryDirectory() as tmp:
        f = _write(tmp, "Foo.java", "public class Foo { private int id; }")
        idx = build_index([f])
        assert idx["Foo"]["table"] == "foo"
        assert idx["Foo"].get("has_table_name") is False
