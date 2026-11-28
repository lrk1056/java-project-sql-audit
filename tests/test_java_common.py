"""java_common.find_enclosing_method 回归测试。

重点锁定：不能把 `new DateTime(...)` / `new BusinessException(...)` 这类
构造调用误判为方法声明（之前会把方法名标成类型名）。
"""
from backend.extractor import java_common


def test_enclosing_method_skips_constructor_call():
    src = (
        "public void foo() {\n"
        "    DateTime today = new DateTime(now.getYear(), now.getMonthOfYear(), 0, 0);\n"
        "    LambdaQueryWrapper<Job> w = new LambdaQueryWrapper<Job>().eq(Job::getId, id);\n"
        "}\n"
    )
    pos = src.index("LambdaQueryWrapper<Job>")
    assert java_common.find_enclosing_method(src, pos) == "foo"


def test_enclosing_method_skips_exception_constructor():
    src = (
        "private void batchSave() {\n"
        "    if (x) throw new BusinessException('bad');\n"
        "    corpTagMapper.selectList(new LambdaQueryWrapper<CorpTag>().eq(CorpTag::getCode, code));\n"
        "}\n"
    )
    pos = src.index("LambdaQueryWrapper<CorpTag>")
    assert java_common.find_enclosing_method(src, pos) == "batchSave"


def test_enclosing_method_finds_real_declaration():
    src = "public List<X> resolveStudentIdByUnionId(String u) {\n  return null;\n}\n"
    pos = src.index("return")
    assert java_common.find_enclosing_method(src, pos) == "resolveStudentIdByUnionId"
