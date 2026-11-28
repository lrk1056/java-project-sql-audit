"""第一步扫描结果 HTML 报告（自包含单文件，无外部 CDN/链接）。

移植自 sql-extractor skill 的 generate_html.py，数据契约：
{
  "project_name": str,
  "generated_at": str,
  "entries": [{id, file_path, location, method_name, line_no, source_type, sql}]
}
"""
from __future__ import annotations

import html
from collections import Counter
from typing import Any, Dict, List

TYPE_COLORS = {
    "MyBatis-XML": "#3b82f6",
    "@Select注解": "#8b5cf6",
    "MyBatis-Plus": "#10b981",
    "原生JDBC": "#f59e0b",
}


def render_scan_html(data: Dict[str, Any]) -> str:
    entries: List[Dict[str, Any]] = data.get("entries", [])
    project_name = data.get("project_name", "Java 项目")
    generated_at = data.get("generated_at", "")
    git_branch = data.get("git_branch", "") or ""

    total = len(entries)
    sql_counter = Counter(e["sql"] for e in entries)
    unique_count = len(sql_counter)
    dup_count = total - unique_count
    type_counter = Counter(e["source_type"] for e in entries)
    max_type = max(type_counter.values()) if type_counter else 1

    type_bars = ""
    for t, c in type_counter.most_common():
        color = TYPE_COLORS.get(t, "#6b7280")
        pct = int(c / max_type * 100)
        type_bars += (
            f'<div class="bar-row"><span class="bar-label">{html.escape(t)}</span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{pct}%;background:{color}"></div></div>'
            f'<span class="bar-count">{c}</span></div>'
        )

    # 条目数据嵌入 JS（HTML 转义由前端 textContent/render 处理）
    rows_js = []
    for e in entries:
        rows_js.append({
            "id": e.get("id"),
            "file": e.get("file_path", ""),
            "location": e.get("location", ""),
            "method": e.get("method_name", ""),
            "line": e.get("line_no"),
            "source": e.get("source_type", ""),
            "sql": e.get("sql", ""),
            "count": sql_counter.get(e["sql"], 1),
        })
    import json
    rows_json = json.dumps(rows_js, ensure_ascii=False)
    types_json = json.dumps(list(type_counter.keys()), ensure_ascii=False)

    return _HTML_TEMPLATE.format(
        title=html.escape(project_name),
        project=html.escape(project_name),
        generated=html.escape(generated_at),
        branch_line=(f" · 分支：{html.escape(git_branch)}" if git_branch else ""),
        total=total,
        unique=unique_count,
        dup=dup_count,
        type_count=len(type_counter),
        type_bars=type_bars,
        rows_json=rows_json,
        types_json=types_json,
    )


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SQL 提取报告 - {title}</title>
<style>
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ background:#0f172a; color:#e2e8f0; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",sans-serif; padding:24px; }}
  .container {{ max-width:1200px; margin:0 auto; }}
  h1 {{ font-size:22px; margin-bottom:4px; }}
  .subtitle {{ color:#94a3b8; font-size:13px; margin-bottom:20px; }}
  .cards {{ display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin-bottom:20px; }}
  .card {{ background:#1e293b; border:1px solid #334155; border-radius:10px; padding:16px; }}
  .card .num {{ font-size:28px; font-weight:700; }}
  .card .lbl {{ color:#94a3b8; font-size:12px; margin-top:4px; }}
  .panel {{ background:#1e293b; border:1px solid #334155; border-radius:10px; padding:16px; margin-bottom:16px; }}
  .bars {{ display:flex; flex-direction:column; gap:8px; }}
  .bar-row {{ display:flex; align-items:center; gap:10px; font-size:12px; }}
  .bar-label {{ width:90px; color:#cbd5e1; }}
  .bar-track {{ flex:1; height:10px; background:#0f172a; border-radius:5px; overflow:hidden; }}
  .bar-fill {{ height:100%; border-radius:5px; }}
  .bar-count {{ width:36px; text-align:right; color:#94a3b8; }}
  .controls {{ display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-bottom:14px; }}
  .controls input[type=text] {{ flex:1; min-width:220px; background:#0f172a; border:1px solid #334155; color:#e2e8f0; border-radius:8px; padding:8px 12px; font-size:13px; }}
  .chip {{ display:inline-flex; align-items:center; gap:6px; background:#0f172a; border:1px solid #334155; border-radius:999px; padding:5px 12px; font-size:12px; cursor:pointer; user-select:none; }}
  .chip.off {{ opacity:.45; }}
  .chip .dot {{ width:8px; height:8px; border-radius:50%; }}
  .switch {{ display:inline-flex; align-items:center; gap:6px; font-size:12px; cursor:pointer; user-select:none; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th {{ text-align:left; color:#94a3b8; font-weight:600; padding:8px 10px; border-bottom:1px solid #334155; position:sticky; top:0; background:#1e293b; }}
  td {{ padding:10px; border-bottom:1px solid #263449; vertical-align:top; }}
  tr:hover td {{ background:#243449; }}
  .tag {{ display:inline-block; padding:2px 8px; border-radius:6px; font-size:11px; white-space:nowrap; }}
  .loc {{ color:#94a3b8; font-size:11px; word-break:break-all; }}
  .method {{ color:#cbd5e1; }}
  .sql-cell {{ font-family:"SF Mono",Menlo,Consolas,monospace; font-size:12px; line-height:1.6; white-space:pre-wrap; word-break:break-all; }}
  .kw {{ color:#7dd3fc; font-weight:600; }}
  .str {{ color:#86efac; }}
  .num2 {{ color:#fca5a5; }}
  .ph {{ color:#fbbf24; font-weight:700; }}
  .badge {{ display:inline-block; background:#475569; color:#fff; border-radius:999px; font-size:10px; padding:1px 7px; margin-left:6px; }}
  .empty {{ text-align:center; color:#64748b; padding:40px; }}
</style>
</head>
<body>
<div class="container">
  <h1>SQL 提取报告 · {project}</h1>
  <div class="subtitle">生成时间：{generated}{branch_line} · 本报告为自包含离线文件</div>

  <div class="cards">
    <div class="card"><div class="num">{total}</div><div class="lbl">SQL 总数</div></div>
    <div class="card"><div class="num">{unique}</div><div class="lbl">去重后</div></div>
    <div class="card"><div class="num">{dup}</div><div class="lbl">重复条目</div></div>
    <div class="card"><div class="num">{type_count}</div><div class="lbl">来源类型</div></div>
  </div>

  <div class="panel">
    <div class="bars">{type_bars}</div>
  </div>

  <div class="panel">
    <div class="controls">
      <input type="text" id="search" placeholder="搜索 SQL / 文件 / 方法名…">
      <span id="chips"></span>
      <label class="switch"><input type="checkbox" id="dedup"> 仅看重复 SQL 分组</label>
      <span style="color:#64748b;font-size:12px;" id="count-lbl"></span>
    </div>
    <table>
      <thead><tr><th style="width:40px">#</th><th style="width:110px">来源</th><th style="width:260px">位置</th><th>SQL</th></tr></thead>
      <tbody id="tbody"></tbody>
    </table>
    <div class="empty" id="empty" style="display:none">没有匹配的 SQL</div>
  </div>
</div>

<script>
const ROWS = {rows_json};
const TYPES = {types_json};
const COLORS = {{"MyBatis-XML":"#3b82f6","@Select注解":"#8b5cf6","MyBatis-Plus":"#10b981","原生JDBC":"#f59e0b"}};
const activeTypes = new Set(TYPES);
let dedup = false;

function esc(s) {{
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
}}
function highlight(sql) {{
  let s = esc(sql);
  s = s.replace(/'(?:[^']|'')*'/g, m => '<span class="str">' + m + "</span>");
  s = s.replace(/\\b\\d+(\\.\\d+)?\\b/g, '<span class="num2">$&</span>');
  s = s.replace(/\\?/g, '<span class="ph">?</span>');
  s = s.replace(/\\b(SELECT|FROM|WHERE|AND|OR|ORDER|BY|GROUP|HAVING|LIMIT|OFFSET|JOIN|LEFT|RIGHT|INNER|ON|IN|NOT|NULL|BETWEEN|LIKE|IS|AS|DISTINCT|COUNT|SUM|AVG|MAX|MIN|ASC|DESC|UNION|ALL|EXISTS|CASE|WHEN|THEN|ELSE|END|WITH)\\b/g,
    '<span class="kw">$1</span>');
  return s;
}}
function renderChips() {{
  const box = document.getElementById("chips");
  box.innerHTML = "";
  TYPES.forEach(t => {{
    const chip = document.createElement("span");
    chip.className = "chip" + (activeTypes.has(t) ? "" : " off");
    chip.innerHTML = '<span class="dot" style="background:' + (COLORS[t] || "#6b7280") + '"></span>' + esc(t);
    chip.onclick = () => {{ activeTypes.has(t) ? activeTypes.delete(t) : activeTypes.add(t); renderChips(); render(); }};
    box.appendChild(chip);
  }});
}}
function render() {{
  const kw = document.getElementById("search").value.trim().toLowerCase();
  let rows = ROWS.filter(r => activeTypes.has(r.source));
  if (kw) rows = rows.filter(r => (r.sql + " " + r.file + " " + r.method + " " + r.location).toLowerCase().includes(kw));
  if (dedup) rows = rows.filter(r => r.count > 1);
  // 去重视角下相同 SQL 只显示一次
  const seen = new Set();
  const tbody = document.getElementById("tbody");
  tbody.innerHTML = "";
  let n = 0;
  rows.forEach(r => {{
    if (dedup && seen.has(r.sql)) return;
    seen.add(r.sql); n++;
    const color = COLORS[r.source] || "#6b7280";
    const tr = document.createElement("tr");
    const loc = esc(r.file) + '<div class="loc">' + esc(r.location || "") + "</div>";
    const method = esc(r.method || "") + (r.line ? '<span class="loc"> :' + r.line + "</span>" : "");
    tr.innerHTML =
      "<td>" + n + "</td>" +
      '<td><span class="tag" style="background:' + color + '22;color:' + color + ';border:1px solid ' + color + '55">' + esc(r.source) + "</span></td>" +
      "<td><div class='method'>" + method + "</div><div class='loc'>" + loc + "</div></td>" +
      '<td class="sql-cell">' + highlight(r.sql) + (r.count > 1 ? '<span class="badge">×' + r.count + "</span>" : "") + "</td>";
    tbody.appendChild(tr);
  }});
  document.getElementById("count-lbl").textContent = "共 " + n + " 条";
  document.getElementById("empty").style.display = n ? "none" : "block";
}}
document.getElementById("search").oninput = render;
document.getElementById("dedup").onchange = e => {{ dedup = e.target.checked; render(); }};
renderChips();
render();
</script>
</body>
</html>
"""
