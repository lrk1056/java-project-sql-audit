# SQL 审计平台

扫描本机 Java 项目中的 SQL，连接 MySQL 执行 EXPLAIN，定位全表扫描、缺索引、filesort 等问题，并给出索引 DDL 与 SQL 改写建议。

前后端分离：FastAPI 后端 + 原生 HTML/CSS/JS 前端。数据保存在本地 SQLite，服务只监听 `127.0.0.1`。

## 解决的问题

- 项目里的 SQL 分散在 MyBatis XML、@Select 注解、QueryWrapper 和原生 JDBC 中，没有统一清单，SQL 规范评审只能靠人工翻代码。
- 全表扫描、缺索引、filesort、隐式转换、深分页等问题通常在上线后才暴露，排查依赖 DBA 手工执行 EXPLAIN。
- 即使定位到慢 SQL，索引怎么建、SQL 怎么改，也缺少可以直接执行的结论。

平台在本地完成两件事：先把项目里的 SELECT 收拢成可检索、可导出的清单，作为 SQL 规范检查的底稿；再连接 MySQL 执行 EXPLAIN，按规则给出索引 DDL 和改写建议，尽量在开发和测试阶段暴露慢 SQL 风险。

![首页](assets/home.png)

## 快速开始

```bash
bash start.sh
```

脚本会创建虚拟环境、安装依赖（fastapi / uvicorn / pymysql），启动服务并打开浏览器：

- 地址：<http://127.0.0.1:8000>
- 数据目录：`data/`（SQLite 数据库 + 导出报告，删除即清空）

手动启动：

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

运行测试：

```bash
venv/bin/python -m pytest tests/ -q
```

共 98 个用例，覆盖提取器、规则引擎和 API 端到端流程。

## 使用流程

### 1. 提取 SQL

首页输入 Java 项目的绝对路径，或把项目文件夹拖入页面。扫描进度通过 SSE 推送，实时显示已扫描文件数和发现的 SQL 数。

支持四类来源：

| 来源 | 覆盖范围 |
|---|---|
| MyBatis XML | `<select>` 节点，含 `<if>` / `<foreach>` 等动态标签 |
| @Select 注解 | 单行、多行数组，以及 `<script>` 动态 SQL |
| MyBatis-Plus | QueryWrapper / LambdaQueryWrapper 方法链，还原为完整 SQL |
| 原生 JDBC | Statement、PreparedStatement、JdbcTemplate 调用和局部 SQL 变量 |

![扫描结果](assets/scan-results.png)

结果页可按来源筛选、关键词搜索、去重视图、查看统计汇总、切换格式化显示，并导出 HTML / Markdown 报告。每条记录保留文件路径、方法名和行号。

### 2. 配置数据库

右上角「数据库配置」新增 MySQL 连接，填写名称、主机、端口、用户、密码和库名，保存前可先测试连接。

![数据库配置](assets/db-profiles.png)

密码只写入本机 `data/sql_audit.db`；接口只返回 `has_password`，不回传明文。

### 3. 单条诊断

在结果表中点击任意一行进入诊断页。SQL 可在页面上修改后重新分析，MyBatis 的 `?` 占位符会自动填充为安全字面量：普通条件填 `'1'`，LIMIT / OFFSET 上下文填 `1`。

![诊断结果](assets/analysis.png)

分析内容包括：

- EXPLAIN 表格，`type=ALL`、`Using filesort` 等风险行高亮
- 涉及表的结构、行数、现有索引与基数
- 规则诊断：问题、证据、建议
- 推荐索引 DDL，可一键复制
- SQL 重写建议、版本兼容提示和预期效果

可选「深度分析」采集 optimizer trace；可选「实测耗时」真实执行一次查询，并注入 `MAX_EXECUTION_TIME` 超时保护。

![根因定位](assets/analysis-findings.png)

![索引建议](assets/analysis-ddl.png)

分析记录自动保存，可回看历史，也可导出 Markdown 诊断报告。

### 4. 批量诊断

结果页点击「批量索引分析」，对去重后的 SQL 并发诊断，最大并发 4。完成后按严重级汇总，点击问题条目回到对应的单条诊断。

![批量分析](assets/batch-analysis.png)

## 诊断规则

| 规则 | 说明 |
|---|---|
| R01 全表扫描 | EXPLAIN type=ALL/index，且扫描行数接近表总量 |
| R02 filesort / temporary | Extra 出现 Using filesort 或 Using temporary |
| R03 缺索引 | WHERE 等值/范围列、JOIN 关联列、OR 分支列无可用的索引前缀 |
| R04 函数包裹 | `DATE(col)`、`col+1` 等写法导致索引失效 |
| R05 隐式类型转换 | 字符串列与数字比较 |
| R06 深分页 | `LIMIT offset >= 1000`，建议延迟关联改写 |
| R07 SELECT * | 回表开销大，覆盖索引难以生效 |
| R08 LIKE 前置通配符 | `LIKE '%x'` 无法使用索引 |
| R09 低区分度索引 | 索引基数 / 行数 < 5%，建索引收益低 |

索引建议按「等值列 → 范围列 → 排序/分组列」生成复合索引，并跳过已存在的前缀索引。目标库为 MySQL 5.7 时，自动禁用 8.0 专属语法（降序索引、不可见索引、函数索引）。

## 安全边界

- 只读：仅允许 `SELECT / SHOW / EXPLAIN / DESCRIBE / WITH`，分号分隔的多语句直接拒绝。
- 探测阶段只执行 `EXPLAIN`、`SHOW CREATE TABLE` 和 `information_schema` 查询；只有勾选「实测耗时」才会执行原查询，并限制执行时间。
- 密码只保存在本机 SQLite；日志、导出报告、EXPLAIN 证据中均不出现密码。
- 服务绑定 `127.0.0.1`，不对外暴露；建议使用只读数据库账号。

## 项目结构

```text
backend/
  config.py            配置（端口、并发、跳过目录）
  database.py          SQLite 数据层（6 张表）
  jobs.py              后台作业线程池 + SSE 进度
  main.py              FastAPI 入口
  routers/             projects（扫描）/ profiles（连接配置）/ analyses（诊断）
  extractor/           扫描、XML / 注解 / Wrapper / JDBC 解析
  analyzer/            EXPLAIN 采集、占位符填充、SQL 结构解析、
                       9 条规则、建议生成、Markdown 报告
frontend/              原生 HTML / CSS / JS，零 CDN、零构建
assets/                README 截图
tests/                 pytest 用例
start.sh               一键启动
```

## 已知限制

- 只支持 MySQL（5.7 / 8.x），SQL 按 MySQL 方言解析；8.0 专属特性按目标库版本启用。
- 规则基于 EXPLAIN 和元数据做启发式判断，适合发现问题。索引 DDL 上线前请在测试库验证，大表变更建议使用 pt-osc / gh-ost。
- 占位符统一填充为字面量，仅用于让 EXPLAIN 可执行，不代表真实参数。
- 子查询和 CTE 的结构解析为启发式实现，复杂 SQL 可能漏报或误报；EXPLAIN 原始结果始终完整展示，便于人工复核。
- 批量分析处理的是去重后的代表 SQL，重复 SQL 可在单条页面单独分析。

---

截图数据来自本地演示库 `shop_demo` 与示例项目 `shop-service`。

---

## 许可证

本项目采用 MIT License，详见 [LICENSE](./LICENSE)。
