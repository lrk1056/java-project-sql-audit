/* SQL 审计平台 — 前端单页应用（零依赖，原生 JS） */
"use strict";

const SOURCE_COLORS = {
  "MyBatis-XML": "#3b82f6",
  "@Select注解": "#8b5cf6",
  "MyBatis-Plus": "#10b981",
  "原生JDBC": "#f59e0b",
};

// ================= 通用工具 =================

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = null;
  try { data = await resp.json(); } catch (e) { /* 非 JSON */ }
  if (!resp.ok) {
    const msg = (data && (data.detail || data.error)) || `请求失败 (${resp.status})`;
    throw new Error(msg);
  }
  return data;
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// ---- SQL 格式化（按语句结构换行缩进） ----

function formatSQL(sql) {
  const compoundGroups = [
    'LEFT OUTER JOIN', 'RIGHT OUTER JOIN', 'FULL OUTER JOIN',
    'INNER JOIN', 'LEFT JOIN', 'RIGHT JOIN', 'CROSS JOIN',
    'GROUP BY', 'ORDER BY', 'UNION ALL'
  ];
  compoundGroups.sort((a, b) => b.length - a.length);

  let text = sql;
  // 步骤1：复合关键字组替换为占位符（组内不换行）
  const placeholders = [];
  for (const grp of compoundGroups) {
    const re = new RegExp('\\b' + grp.replace(/ /g, '\\s+') + '\\b', 'gi');
    text = text.replace(re, m => {
      const ph = `G${placeholders.length}G`;
      placeholders.push(m.toUpperCase());
      return ph;
    });
  }
  // 步骤2：保护 ON ... AND ... 为一组
  const onGroups = [];
  text = text.replace(/\bON\b([\s\S]+?\S)(?=\s+\b(?:WHERE|GROUP\s+BY|ORDER\s+BY|LIMIT|OFFSET|UNION)\b|\s+G\d+G|$)/gi, m => {
    const ph = `O${onGroups.length}O`;
    onGroups.push(m.toUpperCase());
    return ph;
  });
  // 步骤3：保护 BETWEEN ... AND
  const betweenGroups = [];
  text = text.replace(/\bBETWEEN\b\s+([\s\S]+?)\s+\bAND\b/gi, (m) => {
    const ph = `B${betweenGroups.length}B`;
    betweenGroups.push(m.toUpperCase());
    return ph;
  });
  // 步骤4：单关键字前换行
  const breakBefore = ['SELECT', 'FROM', 'WHERE', 'AND', 'OR', 'JOIN', 'LIMIT', 'OFFSET', 'UNION'];
  for (const kw of breakBefore) {
    const re = new RegExp('\\s+(' + kw + ')\\b', 'gi');
    text = text.replace(re, '\n$1');
  }
  // 步骤5：占位符前换行
  for (let i = 0; i < placeholders.length; i++) {
    text = text.replace(new RegExp('\\s+G' + i + 'G', 'g'), '\nG' + i + 'G');
  }
  for (let i = 0; i < betweenGroups.length; i++) {
    text = text.replace(new RegExp('\\s+B' + i + 'B', 'g'), '\nB' + i + 'B');
  }
  for (let i = 0; i < onGroups.length; i++) {
    text = text.replace(new RegExp('\\s+O' + i + 'O', 'g'), ' O' + i + 'O');
  }
  // 步骤6：恢复占位符
  for (let i = 0; i < placeholders.length; i++) text = text.replace('G' + i + 'G', placeholders[i]);
  for (let i = 0; i < betweenGroups.length; i++) text = text.replace('B' + i + 'B', betweenGroups[i]);
  for (let i = 0; i < onGroups.length; i++) text = text.replace('O' + i + 'O', onGroups[i]);
  // 步骤7：子查询缩进 + 函数内 ORDER BY 不换行
  const lines = text.split('\n');
  let indent = 0;
  let prevOpen = 0;
  const result = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) { result.push(''); prevOpen = 0; continue; }
    if (/^ORDER\s+BY\b/i.test(trimmed) && prevOpen > 0 && result.length > 0) {
      result[result.length - 1] = result[result.length - 1] + ' ' + trimmed;
    } else {
      const openCount = (trimmed.match(/\(/g) || []).length;
      const closeCount = (trimmed.match(/\)/g) || []).length;
      const prefix = '  '.repeat(indent);
      indent = Math.max(0, indent + prevOpen);
      result.push(prefix + trimmed);
      prevOpen = openCount - closeCount;
    }
  }
  return result.join('\n');
}

function highlightSQLInline(text) {
  const singleKw = ['SELECT','FROM','AND','OR','NOT','IN','BETWEEN','LIKE','IS','NULL','AS',
    'DISTINCT','JOIN','LEFT','RIGHT','INNER','OUTER','CROSS','FULL','ON','USING',
    'LIMIT','OFFSET','UNION','ALL','EXISTS',
    'CASE','WHEN','THEN','ELSE','END','ASC','DESC','TRUE','FALSE',
    'INSERT','INTO','VALUES','UPDATE','SET','DELETE','CREATE','DROP','ALTER','TABLE','INDEX','BY',
    'PRIMARY','KEY','UNIQUE','FOREIGN','REFERENCES','CONSTRAINT','DEFAULT','AUTO_INCREMENT','COMMENT',
    'IF','REPLACE','VIEW','TRIGGER','PROCEDURE','FUNCTION','DATABASE','SCHEMA','USE',
    'ENGINE','CHARSET','COLLATE','CHARACTER','SET','USING','BTREE','HASH','PARTITION','PARTITIONED'];
  const clauseKw = ['WHERE','GROUP BY','ORDER BY','HAVING'];
  const multiKw = ['GROUP BY','ORDER BY','LEFT JOIN','RIGHT JOIN','INNER JOIN','OUTER JOIN',
    'CROSS JOIN','FULL JOIN','FULL OUTER JOIN','LEFT OUTER JOIN','RIGHT OUTER JOIN',
    'INSERT INTO','IS NOT','IS NULL','IS NOT NULL','NOT IN','NOT BETWEEN','NOT LIKE','NOT EXISTS',
    'UNION ALL','PRIMARY KEY','UNIQUE KEY','FOREIGN KEY'];
  const fnList = ['COUNT','SUM','AVG','MAX','MIN','COALESCE','IFNULL','NULLIF',
    'CONCAT','SUBSTRING','TRIM','UPPER','LOWER','REPLACE','CAST','CONVERT',
    'DATE','DATE_FORMAT','DATE_ADD','DATEDIFF','NOW','CURDATE','YEAR','MONTH','DAY',
    'FIND_IN_SET','GROUP_CONCAT','FIELD','CURRENT_TIMESTAMP'];
  // DDL 数据类型
  const typeList = ['INT','TINYINT','SMALLINT','MEDIUMINT','BIGINT','DECIMAL','NUMERIC','FLOAT','DOUBLE','BIT',
    'CHAR','VARCHAR','TEXT','TINYTEXT','MEDIUMTEXT','LONGTEXT','JSON','ENUM','SET',
    'DATE','DATETIME','TIMESTAMP','TIME','YEAR',
    'BLOB','TINYBLOB','MEDIUMBLOB','LONGBLOB','BINARY','VARBINARY'];
  const kwSet = new Set([...singleKw, ...multiKw]);
  const clauseSet = new Set(clauseKw);
  const fnSet = new Set(fnList);
  const typeSet = new Set(typeList);

  // 保护字符串字面量
  const strings = [];
  text = text.replace(/'[^']*'/g, m => { strings.push(m); return `\x01S${strings.length-1}S\x02`; });
  // 保护反引号标识符
  const idents = [];
  text = text.replace(/`[^`]*`/g, m => { idents.push(m); return `\x01I${idents.length-1}I\x02`; });
  // 保护复合关键字
  const multiPlaceholders = [];
  const sortedMulti = [...multiKw].sort((a, b) => b.length - a.length);
  for (const mk of sortedMulti) {
    const re = new RegExp('\\b' + mk.replace(/ /g, '\\s+') + '\\b', 'gi');
    text = text.replace(re, m => { multiPlaceholders.push(m.toUpperCase()); return `\x01M${multiPlaceholders.length-1}M\x02`; });
  }
  const tokens = text.split(/(\x01M\d+M\x02)|(\x01S\d+S\x02)|(\x01I\d+I\x02)|(\s+|[(),;=<>!+\-*\/])/g).filter(Boolean);
  return tokens.map(tok => {
    const mMatch = tok.match(/^\x01M(\d+)M\x02$/);
    if (mMatch) return `<span class="kw">${multiPlaceholders[parseInt(mMatch[1])]}</span>`;
    const sMatch = tok.match(/^\x01S(\d+)S\x02$/);
    if (sMatch) return `<span class="str">${strings[parseInt(sMatch[1])]}</span>`;
    const iMatch = tok.match(/^\x01I(\d+)I\x02$/);
    if (iMatch) return `<span class="ident">${idents[parseInt(iMatch[1])]}</span>`;
    if (tok === '?') return `<span class="ph">?</span>`;
    if (/^\d+(\.\d+)?$/.test(tok)) return `<span class="num">${tok}</span>`;
    if (fnSet.has(tok.toUpperCase()) && tokens[tokens.indexOf(tok)+1] === '(') return `<span class="fn">${tok}</span>`;
    if (typeSet.has(tok.toUpperCase())) return `<span class="type">${tok}</span>`;
    if (clauseSet.has(tok.toUpperCase())) return `<span class="clause">${tok}</span>`;
    if (kwSet.has(tok.toUpperCase())) return `<span class="kw">${tok}</span>`;
    return tok;
  }).join('');
}

function highlightSql(sql) {
  return highlightSQLInline(esc(sql));
}

function formatSqlHighlighted(rawSql) {
  return highlightSQLInline(esc(formatSQL(rawSql)));
}

// 全局格式化模式：'compressed' | 'formatted'
let globalFormat = 'compressed';

function sourceTag(source) {
  const cls = source === "原生JDBC" ? "src-JDBC"
    : source === "@Select注解" ? "src-Select注解"
    : `src-${source.replace(/[^A-Za-z\u4e00-\u9fa5]/g, "")}`;
  return `<span class="type-badge ${cls}">${esc(source)}</span>`;
}

let toastTimer = null;
function toast(message, type = "") {
  document.querySelectorAll(".toast").forEach(t => t.remove());
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  document.body.appendChild(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), 3200);
}

const main = document.getElementById("main");

// ================= 视图：首页 =================

async function renderHome() {
  main.innerHTML = `
    <div class="panel">
      <h2 style="margin-bottom:6px">第一步 · 提取项目中的查询 SQL</h2>
      <div class="muted" style="margin-bottom:14px;font-size:13px">
        输入本机 Java 项目的绝对路径，或直接把项目文件夹拖到下方，自动扫描 MyBatis XML、@Select 注解、QueryWrapper 与原生 JDBC 中的 SELECT 语句。
      </div>
      <div class="scan-row">
        <input type="text" id="path-input" placeholder="例如：/Users/you/workspace/my-java-project" />
        <button class="btn btn-primary" id="btn-scan">🔍 开始扫描</button>
      </div>
      <div class="drop-zone" id="drop-zone">
        <div class="dz-icon">📁</div>
        <div class="dz-title">把项目文件夹拖到这里</div>
        <div class="dz-hint">拖入后自动在工作区目录中定位并开始扫描；也可以点击选择文件夹</div>
      </div>
      <input type="file" id="folder-picker" webkitdirectory multiple style="display:none" />
      <div id="drop-candidates" style="display:none"></div>
    </div>
    <div class="section-title">历史项目</div>
    <div id="project-list"><div class="empty">加载中…</div></div>
  `;
  document.getElementById("btn-scan").onclick = () => {
    const path = document.getElementById("path-input").value.trim();
    if (!path) return toast("请输入项目路径", "error");
    startScan(path);
  };
  document.getElementById("path-input").onkeydown = e => {
    if (e.key === "Enter") document.getElementById("btn-scan").click();
  };
  setupDropZone();

  try {
    const data = await api("/api/projects");
    const list = document.getElementById("project-list");
    if (!data.items.length) {
      list.innerHTML = `<div class="empty">还没有扫描过项目，输入路径开始第一次分析吧。</div>`;
      return;
    }
    list.innerHTML = data.items.map(p => `
      <div class="project-card">
        <div>
          <div class="p-name">${esc(p.name)}</div>
          <div class="p-path">${esc(p.path)}</div>
          <div class="p-stats">
            共扫描 ${p.scan_count || 0} 次 · 最近发现 ${p.last_total || 0} 条 SQL（去重 ${p.last_unique || 0}）
            ${p.last_git_branch ? ` · 🌿 ${esc(p.last_git_branch)}` : ""}
            ${p.last_scanned_at ? `· ${esc(p.last_scanned_at)}` : ""}
          </div>
        </div>
        <div class="project-actions">
          <button class="btn btn-sm" data-act="view" data-id="${p.id}">扫描历史</button>
          <button class="btn btn-sm" data-act="rescan" data-path="${esc(p.path)}">重新扫描</button>
          <button class="btn btn-sm btn-danger" data-act="delete" data-id="${p.id}">删除</button>
        </div>
      </div>
    `).join("");
    list.querySelectorAll("button[data-act]").forEach(btn => {
      btn.onclick = async () => {
        const act = btn.dataset.act;
        if (act === "rescan") return startScan(btn.dataset.path);
        if (act === "view") return renderScanHistory(btn.dataset.id);
        if (act === "delete") {
          if (!confirm("删除该项目及其所有扫描与分析记录？此操作不可恢复。")) return;
          await api(`/api/projects/${btn.dataset.id}`, { method: "DELETE" });
          toast("已删除", "success");
          renderHome();
        }
      };
    });
  } catch (e) {
    toast(e.message, "error");
  }
}

// ---- 拖拽文件夹 / 点击选择文件夹 ----
// 浏览器安全限制：拖拽与 <input webkitdirectory> 都只能拿到文件夹「名称」，
// 拿不到本机绝对路径，因此调用后端 /api/projects/resolve-folder
// 在常见工作区目录（~/workspace 等）中按名称反查。

function setupDropZone() {
  const zone = document.getElementById("drop-zone");
  const picker = document.getElementById("folder-picker");
  if (!zone) return;

  // 阻止浏览器打开拖入的文件夹
  ["dragover", "drop"].forEach(ev => window.addEventListener(ev, e => e.preventDefault()));

  zone.addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("drag-over"); });
  zone.addEventListener("dragleave", e => { e.preventDefault(); zone.classList.remove("drag-over"); });
  zone.addEventListener("drop", e => {
    e.preventDefault();
    zone.classList.remove("drag-over");
    handleDroppedItems(e.dataTransfer.items || e.dataTransfer.files);
  });

  // 点击降级：用 webkitdirectory 选择文件夹（同样只有名称）
  zone.addEventListener("click", () => picker.click());
  picker.addEventListener("change", () => {
    const files = [...picker.files || []];
    picker.value = "";
    // webkitRelativePath 形如 "my-project/src/main/java/.../Foo.java"
    const rel = files[0]?.webkitRelativePath || "";
    const name = rel.split("/")[0];
    if (name) resolveAndScan(name);
  });
}

// webkitGetAsEntry 支持时优先用 entry.fullPath（形如 "/my-project"），
// 否则退回 item.getAsFile().name；两者都只有名称，没有绝对路径。
function handleDroppedItems(items) {
  const entries = [...items].map(it =>
    it.webkitGetAsEntry ? it.webkitGetAsEntry() : null
  ).filter(Boolean);
  if (entries.length) {
    const dirEntry = entries.find(en => en.isDirectory);
    if (!dirEntry) return toast("请拖入文件夹而不是文件", "error");
    return resolveAndScan(dirEntry.name);
  }
  // 无 entry 支持（部分浏览器）时退回 File 对象
  const files = [...items].map(it => it.getAsFile ? it.getAsFile() : it).filter(Boolean);
  const dir = files.find(f => f.size === 0 && !f.type && f.name);
  if (dir) return resolveAndScan(dir.name);
  toast("未能识别拖入的文件夹，请手动输入路径", "error");
}

async function resolveAndScan(folderName) {
  const zone = document.getElementById("drop-zone");
  if (zone) zone.classList.add("resolving");
  const input = document.getElementById("path-input");
  const candBox = document.getElementById("drop-candidates");
  if (candBox) { candBox.style.display = "none"; candBox.innerHTML = ""; }
  try {
    const data = await api("/api/projects/resolve-folder", {
      method: "POST",
      body: JSON.stringify({ name: folderName }),
    });
    const candidates = data.candidates || [];
    if (candidates.length === 1) {
      // 唯一匹配：直接填入并开始扫描
      if (input) input.value = candidates[0];
      toast(`已定位项目：${candidates[0]}`, "success");
      startScan(candidates[0]);
    } else if (candidates.length > 1) {
      // 多个同名文件夹：列出候选让用户选择
      showCandidates(folderName, candidates);
    } else {
      // 索引中没找到：提供本机目录浏览兜底，让用户点选
      toast(`索引中未找到「${folderName}」（索引深度 ${4} 层），请在下方浏览选择`, "error");
      openFolderBrowser(candBox, folderName);
    }
  } catch (e) {
    toast(e.message, "error");
  } finally {
    if (zone) zone.classList.remove("resolving");
  }
}

function showCandidates(folderName, candidates) {
  const candBox = document.getElementById("drop-candidates");
  if (!candBox) return;
  candBox.style.display = "block";
  candBox.innerHTML = `
    <div class="cand-title">找到 ${candidates.length} 个同名文件夹「${esc(folderName)}」，请选择：</div>
    <div class="cand-list">
      ${candidates.map(p => `
        <button class="cand-item" data-path="${esc(p)}">
          <span class="cand-icon">📂</span><span class="cand-path">${esc(p)}</span>
        </button>`).join("")}
    </div>`;
  candBox.querySelectorAll(".cand-item").forEach(btn => {
    btn.onclick = () => {
      candBox.style.display = "none";
      const input = document.getElementById("path-input");
      if (input) input.value = btn.dataset.path;
      startScan(btn.dataset.path);
    };
  });
}

// ---- 内置目录浏览器（拖拽找不到时的兜底选择） ----

async function openFolderBrowser(box, highlightName) {
  if (!box) return;
  box.style.display = "block";
  box.innerHTML = `
    <div class="cand-title">浏览并选择项目文件夹：</div>
    <div class="fb-crumbs" id="fb-crumbs"></div>
    <div class="fb-list" id="fb-list"><div class="faint" style="padding:10px">加载中…</div></div>`;
  await fbNavigate(box, null, highlightName);
}

async function fbNavigate(box, path, highlightName) {
  const list = box.querySelector("#fb-list");
  const crumbs = box.querySelector("#fb-crumbs");
  let data;
  try {
    data = await api(`/api/local/dirs${path ? `?path=${encodeURIComponent(path)}` : ""}`);
  } catch (e) {
    if (list) list.innerHTML = `<div class="faint" style="padding:10px">加载失败：${esc(e.message)}</div>`;
    return;
  }
  // 面包屑
  const parts = [];
  if (data.current) {
    let acc = "";
    for (const seg of data.current.split("/")) {
      if (!seg) continue;
      acc += "/" + seg;
      parts.push({ path: acc, label: seg });
    }
  }
  crumbs.innerHTML = parts.map((p, i) =>
    `<a class="fb-crumb" data-path="${esc(p.path)}">${esc(p.label)}</a>${i < parts.length - 1 ? '<span class="fb-sep">/</span>' : ""}`
  ).join("") || '<span class="faint">选择起始位置</span>';
  crumbs.querySelectorAll(".fb-crumb").forEach(a => {
    a.onclick = () => fbNavigate(box, a.dataset.path, highlightName);
  });
  // 目录列表
  list.innerHTML = data.items.map(it => `
    <button class="fb-item ${data.parent != null || it.path !== data.current ? "" : ""}" data-path="${esc(it.path)}" data-label="${esc(it.label || "")}">
      <span class="fb-icon">${it.icon || "📁"}</span><span class="fb-label">${esc(it.label || it.path.split("/").pop())}</span>
    </button>`).join("") ||
    '<div class="faint" style="padding:10px">（空目录）</div>';
  list.querySelectorAll(".fb-item").forEach(btn => {
    btn.onclick = () => fbNavigate(box, btn.dataset.path, highlightName);
  });
  // 「选择当前目录」+ 返回上级
  const bar = document.createElement("div");
  bar.className = "fb-actions";
  bar.innerHTML = `
    ${data.parent ? `<button class="btn btn-sm" id="fb-up">← 上级</button>` : ""}
    ${data.current ? `<button class="btn btn-sm btn-primary" id="fb-pick">✓ 选择当前目录</button>` : ""}`;
  box.querySelector(".fb-actions")?.remove();
  box.appendChild(bar);
  const upBtn = bar.querySelector("#fb-up");
  if (upBtn) upBtn.onclick = () => fbNavigate(box, data.parent, highlightName);
  const pickBtn = bar.querySelector("#fb-pick");
  if (pickBtn) pickBtn.onclick = () => {
    box.style.display = "none";
    box.innerHTML = "";
    const input = document.getElementById("path-input");
    if (input) input.value = data.current;
    startScan(data.current);
  };
}

// ================= 视图：扫描历史（每条记录含 git 分支） =================

function scanStatusLabel(st) {
  if (st === "done") return "已完成";
  if (st === "error") return "失败";
  if (st === "running") return "进行中";
  return st || "";
}

async function renderScanHistory(projectId) {
  let scans = [];
  try {
    const data = await api(`/api/projects/${projectId}/scans`);
    scans = data.items || [];
  } catch (e) { return toast(e.message, "error"); }

  main.innerHTML = `
    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <h2 style="font-size:17px">扫描历史 <span class="faint">项目 #${projectId}</span></h2>
        <button class="btn btn-sm" onclick="renderHome()">← 返回</button>
      </div>
      <div id="scan-history-list" style="margin-top:16px;display:flex;flex-direction:column;gap:10px"></div>
    </div>`;
  const box = document.getElementById("scan-history-list");
  if (!scans.length) {
    box.innerHTML = `<div class="empty">该项目还没有扫描记录</div>`;
    return;
  }
  box.innerHTML = scans.map(s => `
    <div class="project-card" data-scan="${s.id}" style="cursor:pointer;margin:0">
      <div>
        <div class="p-name">#${s.id} · ${esc(s.created_at)}</div>
        <div class="p-stats">
          SQL 总数 ${s.total_count || 0} · 去重 ${s.unique_count || 0}
          ${s.git_branch ? ` · 🌿 ${esc(s.git_branch)}` : ""}
          · ${esc(scanStatusLabel(s.status))}
        </div>
      </div>
      <div class="project-actions">
        <button class="btn btn-sm" data-act-open>查看结果</button>
      </div>
    </div>`).join("");
  box.querySelectorAll(".project-card[data-scan]").forEach(card => {
    card.onclick = () => renderResults(parseInt(card.dataset.scan, 10));
  });
}

// ================= 视图：扫描进度 =================

function startScan(path) {
  api("/api/projects/scan", { method: "POST", body: JSON.stringify({ path }) })
    .then(data => renderProgress(data.job_id, data.scan_id))
    .catch(e => toast(e.message, "error"));
}

function renderProgress(jobId, scanId) {
  main.innerHTML = `
    <div class="panel">
      <h2 style="margin-bottom:10px"><span class="spinner"></span>&nbsp; 正在扫描项目…</h2>
      <div class="progress-track"><div class="progress-fill" id="prog-fill" style="width:0%"></div></div>
      <div class="progress-meta">
        <span id="prog-msg">作业已启动</span>
        <span><span id="prog-files">0</span> 个文件 · 发现 <span id="prog-sql">0</span> 条 SQL</span>
      </div>
      <div class="progress-current" id="prog-current"></div>
    </div>
  `;
  const es = new EventSource(`/api/jobs/${jobId}/stream`);
  es.onmessage = ev => {
    const p = JSON.parse(ev.data);
    document.getElementById("prog-fill").style.width = `${p.progress || 0}%`;
    if (p.message) document.getElementById("prog-msg").textContent = p.message;
    if (p.scanned_files != null) document.getElementById("prog-files").textContent = p.scanned_files;
    if (p.found_sql != null) document.getElementById("prog-sql").textContent = p.found_sql;
    if (p.current_file) document.getElementById("prog-current").textContent = `当前文件：${p.current_file}`;
    if (p.status === "done") {
      es.close();
      toast("扫描完成", "success");
      setTimeout(() => renderResults(scanId), 400);
    } else if (p.status === "error") {
      es.close();
      document.getElementById("prog-msg").innerHTML =
        `<span style="color:#fca5a5">扫描失败：${esc(p.message || "")}</span>`;
      main.insertAdjacentHTML("beforeend",
        `<div style="text-align:center;margin-top:16px">
           <button class="btn" onclick="renderHome()">返回首页</button>
         </div>`);
    }
  };
  es.onerror = () => { es.close(); toast("进度连接中断", "error"); };
}

// ================= 视图：扫描结果 =================

const resultState = { scanId: null, keyword: "", sources: new Set(), dedup: false, page: 1, pageSize: 10, sortCol: -1, sortDir: "asc", showStats: false };

async function renderResults(scanId) {
  resultState.scanId = scanId;
  resultState.keyword = "";
  resultState.sources = new Set();
  resultState.dedup = false;
  resultState.page = 1;
  resultState.sortCol = -1;
  resultState.sortDir = "asc";
  resultState.showStats = false;
  globalFormat = 'compressed';

  main.innerHTML = `
    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <h2 style="font-size:17px">扫描结果 <span class="faint" id="scan-sub"></span></h2>
        <div style="display:flex;gap:8px">
          <button class="btn btn-sm" id="btn-stats">📊 统计汇总</button>
          <button class="btn btn-sm btn-primary" id="btn-batch">🚀 批量索引分析</button>
          <a class="btn btn-sm" id="export-html">⬇️ 导出 HTML</a>
          <a class="btn btn-sm" id="export-md">⬇️ 导出 Markdown</a>
          <button class="btn btn-sm" onclick="renderHome()">← 返回</button>
        </div>
      </div>
      <div class="cards" style="margin-top:16px;margin-bottom:0">
        <div class="stat-card"><div class="num" style="color:var(--blue)" id="st-total">-</div><div class="lbl">SQL 总数</div></div>
        <div class="stat-card"><div class="num" style="color:var(--green)" id="st-unique">-</div><div class="lbl">去重后唯一</div></div>
        <div class="stat-card"><div class="num" style="color:var(--purple)" id="st-dup">-</div><div class="lbl">重复 SQL</div></div>
        <div class="stat-card"><div class="num" style="color:var(--amber)" id="st-srcs">-</div><div class="lbl">来源类型数</div></div>
      </div>
    </div>
    <div id="stats-panel"></div>
    <div class="panel" id="entries-panel">
      <div class="controls">
        <div class="search-box-wrap" style="flex:1;min-width:220px;position:relative">
          <input type="text" class="search" id="f-search" placeholder="搜索 SQL / 文件 / 方法名…" style="padding-left:34px">
          <span style="position:absolute;left:10px;top:50%;transform:translateY(-50%);font-size:13px;pointer-events:none">🔍</span>
        </div>
        <span id="f-chips" style="display:inline-flex;gap:8px;flex-wrap:wrap"></span>
        <div class="format-group" style="display:flex;gap:0">
          <button class="format-btn active" id="fmt-cmp" title="压缩显示">压缩</button>
          <button class="format-btn" id="fmt-fmt" title="格式化显示">格式化</button>
        </div>
        <label class="switch"><input type="checkbox" id="f-dedup"> 去重视图</label>
      </div>
      <div class="table-scroll">
      <table id="entries-table">
        <thead><tr>
          <th class="id-cell sticky-col-1" onclick="sortEntries(0)"># <span class="sort-icon">⇅</span></th>
          <th class="type-cell sticky-col-2" onclick="sortEntries(1)">来源类型 <span class="sort-icon">⇅</span></th>
          <th onclick="sortEntries(2)">文件 / 代码位置 <span class="sort-icon">⇅</span></th>
          <th onclick="sortEntries(3)">方法名(行号) <span class="sort-icon">⇅</span></th>
          <th>标准化 SQL</th>
          <th class="action-cell">操作</th>
        </tr></thead>
        <tbody id="entries-body"></tbody>
      </table>
      </div>
      <div class="empty" id="entries-empty" style="display:none">没有匹配的 SQL</div>
      <div class="pagination" id="pagination"></div>
    </div>
  `;
  document.getElementById("export-html").href = `/api/scans/${scanId}/export?format=html`;
  document.getElementById("export-md").href = `/api/scans/${scanId}/export?format=md`;
  document.getElementById("f-search").oninput = debounce(() => {
    resultState.keyword = document.getElementById("f-search").value.trim();
    resultState.page = 1;
    loadEntries();
  }, 250);
  document.getElementById("f-dedup").onchange = e => {
    resultState.dedup = e.target.checked;
    resultState.page = 1;
    loadEntries();
  };
  document.getElementById("fmt-cmp").onclick = () => setGlobalFormat('compressed');
  document.getElementById("fmt-fmt").onclick = () => setGlobalFormat('formatted');
  document.getElementById("btn-stats").onclick = () => toggleStats(scanId);

  try {
    const scan = await api(`/api/scans/${scanId}`);
    const stats = scan.stats || {};
    document.getElementById("btn-batch").onclick =
      () => renderBatchView(scanId, scan.project_id);
    document.getElementById("scan-sub").textContent =
      `#${scanId} · ${scan.created_at}` + (scan.git_branch ? ` · 🌿 ${scan.git_branch}` : "")
      + (stats.error_count ? ` · ⚠️ ${stats.error_count} 个文件解析异常` : "");
    document.getElementById("st-total").textContent = scan.total_count;
    document.getElementById("st-unique").textContent = scan.unique_count;
    document.getElementById("st-dup").textContent = (scan.total_count || 0) - (scan.unique_count || 0);
    const bySource = stats.by_source || {};
    document.getElementById("st-srcs").textContent = Object.keys(bySource).length;
    // 来源筛选 chips
    const chipsBox = document.getElementById("f-chips");
    Object.entries(bySource).forEach(([t, c]) => {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.dataset.type = t;
      chip.innerHTML = `<span class="dot" style="background:${SOURCE_COLORS[t] || "#6b7280"}"></span>${esc(t)} ${c}`;
      chip.onclick = () => {
        if (resultState.sources.has(t)) resultState.sources.delete(t);
        else resultState.sources.add(t);
        chip.classList.toggle("off", !resultState.sources.has(t));
        resultState.page = 1;
        loadEntries();
      };
      chipsBox.appendChild(chip);
    });
  } catch (e) {
    toast(e.message, "error");
  }
  loadEntries();
}

function setGlobalFormat(mode) {
  globalFormat = mode;
  document.getElementById("fmt-cmp").classList.toggle("active", mode === 'compressed');
  document.getElementById("fmt-fmt").classList.toggle("active", mode === 'formatted');
  document.querySelectorAll('#entries-body .sql-text').forEach(el => {
    const raw = el.parentElement.querySelector('.sql-raw')?.textContent || el.textContent;
    if (mode === 'formatted') {
      el.innerHTML = formatSqlHighlighted(raw);
      el.classList.add('formatted');
    } else {
      el.innerHTML = highlightSql(raw);
      el.classList.remove('formatted');
    }
  });
}

function sortEntries(colIdx) {
  if (resultState.sortCol === colIdx) {
    resultState.sortDir = resultState.sortDir === "asc" ? "desc" : "asc";
  } else {
    resultState.sortCol = colIdx;
    resultState.sortDir = "asc";
  }
  loadEntries();
}

async function loadEntries() {
  const s = resultState;
  const params = new URLSearchParams({
    page: s.page, page_size: s.pageSize, deduped: s.dedup,
  });
  if (s.keyword) params.set("keyword", s.keyword);
  if (s.sources.size) params.set("source_type", [...s.sources].join(","));
  let data;
  try {
    data = await api(`/api/scans/${s.scanId}/entries?${params}`);
  } catch (e) { return toast(e.message, "error"); }

  let items = data.items;

  // 客户端排序（当前页内）
  if (s.sortCol >= 0) {
    const getVal = (r) => {
      switch (s.sortCol) {
        case 0: return (s.page - 1) * s.pageSize + items.indexOf(r) + 1;
        case 1: return r.source_type || "";
        case 2: return (r.file_path || "") + " " + (r.method_name || "");
        case 3: return (r.method_name || "") + " " + (r.line_no || 0);
        default: return "";
      }
    };
    items.sort((a, b) => {
      let va = getVal(a), vb = getVal(b);
      if (typeof va === "number") return s.sortDir === "asc" ? va - vb : vb - va;
      return s.sortDir === "asc" ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va));
    });
  }

  const body = document.getElementById("entries-body");
  body.innerHTML = items.map((r, i) => {
    const seq = (s.page - 1) * s.pageSize + i + 1;
    const dupBadge = r.occurrence_count && r.occurrence_count > 1
      ? `<span class="badge">×${r.occurrence_count}</span>` : "";
    const fileName = (r.file_path || "").split("/").pop();
    const locInfo = r.file_path || "";
    return `<tr data-entry="${r.id}" style="cursor:pointer">
      <td class="id-cell sticky-col-1">${seq}</td>
      <td class="type-cell sticky-col-2">${sourceTag(r.source_type)}</td>
      <td class="file-cell" title="${esc(locInfo)}">
        <span class="file-name">${esc(fileName)}</span>
        <span class="loc-info">${esc(locInfo)}</span>
      </td>
      <td class="method-line-cell">
        <span class="method-name">${esc(r.method_name || "—")}</span><span class="line-no">(${r.line_no || "?"})</span>
      </td>
      <td class="sql-cell">
        <code class="sql-text">${highlightSql(r.sql)}</code>
        <span class="sql-raw" style="display:none">${esc(r.sql)}</span>
        <button class="format-btn row-fmt-btn" onclick="event.stopPropagation(); toggleRowFormat(this)" title="切换格式化">⬍</button>
        ${dupBadge}
      </td>
      <td class="action-cell"><div class="row-actions">
        <button class="btn btn-analyze" data-analyze="${r.id}">🔍 分析</button>
      </div></td>
    </tr>`;
  }).join("");
  document.getElementById("entries-empty").style.display = items.length ? "none" : "block";

  body.querySelectorAll("tr[data-entry]").forEach(tr => {
    tr.onclick = () => openAnalysis(tr.dataset.entry);
  });
  body.querySelectorAll("button[data-analyze]").forEach(btn => {
    btn.onclick = e => {
      e.stopPropagation();
      openAnalysis(btn.dataset.analyze);
    };
  });

  // 分页
  const totalPages = Math.max(1, Math.ceil(data.total / s.pageSize));
  const pg = document.getElementById("pagination");
  pg.innerHTML = `
    <button class="btn btn-sm" ${s.page <= 1 ? "disabled" : ""} id="pg-prev">上一页</button>
    <span>第 ${s.page} / ${totalPages} 页 · 共 ${data.total} 条</span>
    <button class="btn btn-sm" ${s.page >= totalPages ? "disabled" : ""} id="pg-next">下一页</button>
    <label class="page-size-label">每页
      <select id="pg-size">
        ${[10, 20, 50, 100].map(n => `<option value="${n}" ${s.pageSize === n ? "selected" : ""}>${n}</option>`).join("")}
      </select>
    </label>
  `;
  const prev = document.getElementById("pg-prev");
  const next = document.getElementById("pg-next");
  if (prev) prev.onclick = () => { resultState.page--; loadEntries(); window.scrollTo(0, 0); };
  if (next) next.onclick = () => { resultState.page++; loadEntries(); window.scrollTo(0, 0); };
  const sizeSel = document.getElementById("pg-size");
  if (sizeSel) sizeSel.onchange = e => {
    resultState.pageSize = parseInt(e.target.value, 10);
    resultState.page = 1;
    loadEntries();
  };
}

function toggleRowFormat(btn) {
  const cell = btn.parentElement;
  const sqlEl = cell.querySelector('.sql-text');
  const raw = cell.querySelector('.sql-raw')?.textContent || "";
  const isFormatted = sqlEl.classList.toggle('formatted');
  if (isFormatted) {
    sqlEl.innerHTML = formatSqlHighlighted(raw);
  } else {
    sqlEl.innerHTML = highlightSql(raw);
  }
}

// ---- 统计汇总面板 ----

async function toggleStats(scanId) {
  const panel = document.getElementById("stats-panel");
  if (resultState.showStats) {
    panel.innerHTML = "";
    resultState.showStats = false;
    document.getElementById("btn-stats").textContent = "📊 统计汇总";
    return;
  }
  resultState.showStats = true;
  document.getElementById("btn-stats").textContent = "📊 收起统计";
  panel.innerHTML = `<div class="panel"><span class="spinner"></span> <span class="muted">加载统计中…</span></div>`;
  try {
    const [scan, dedupData] = await Promise.all([
      api(`/api/scans/${scanId}`),
      api(`/api/scans/${scanId}/entries?deduped=true&page=1&page_size=500`),
    ]);
    renderStatsPanel(panel, scan, dedupData.items || []);
  } catch (e) {
    panel.innerHTML = `<div class="panel"><span class="faint">统计加载失败：${esc(e.message)}</span></div>`;
  }
}

function renderStatsPanel(panel, scan, dedupItems) {
  const bySource = (scan.stats || {}).by_source || {};
  const total = scan.unique_count || 0;
  const maxCount = Math.max(...Object.values(bySource), 1);

  // 来源类型条形图
  const bars = Object.entries(bySource)
    .sort((a, b) => b[1] - a[1])
    .map(([type, count]) => {
      const pct = Math.max(2, Math.round((count / maxCount) * 100));
      const color = SOURCE_COLORS[type] || "#6b7280";
      return `<div class="stat-bar-row">
        <span class="stat-bar-label">${esc(type)}</span>
        <div class="stat-bar-track"><div class="stat-bar-fill" style="width:${pct}%;background:${color}"></div></div>
        <span class="stat-bar-count">${count} 条</span>
      </div>`;
    }).join("");

  // 重复 SQL 列表
  const dups = dedupItems.filter(r => r.occurrence_count && r.occurrence_count > 1);
  const dupList = dups.length ? dups.map((r, i) => `
    <div class="dup-item">
      <span class="dup-rank">#${i + 1}</span>
      <span class="dup-count">×${r.occurrence_count}</span>
      <code class="dup-sql">${highlightSql(r.sql)}</code>
      <div class="dup-locations">
        <span class="dup-loc">${esc(r.source_type)}: ${esc((r.file_path || "").split("/").pop())} · ${esc(r.method_name || "")}(${r.line_no || "?"})</span>
      </div>
    </div>`).join("") : '<div class="faint" style="padding:12px 0">🎉 没有重复 SQL</div>';

  panel.innerHTML = `
    <div class="panel">
      <div class="section-title" style="margin:0 0 14px">📁 按来源类型分组</div>
      ${bars || '<div class="faint">无数据</div>'}
    </div>
    <div class="panel">
      <div class="section-title" style="margin:0 0 14px">🔁 重复 SQL 列表（共 ${dups.length} 条）</div>
      ${dupList}
    </div>`;
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

// ================= 第二步：单条索引分析 =================

const SEV_META = {
  critical: { label: "严重", color: "#ef4444", bg: "#ef444418", border: "#ef444466" },
  warning: { label: "警告", color: "#f59e0b", bg: "#f59e0b18", border: "#f59e0b55" },
  info: { label: "提示", color: "#3b82f6", bg: "#3b82f618", border: "#3b82f655" },
};

async function openAnalysis(entryId) {
  let entry, profiles;
  try {
    [entry, profiles] = await Promise.all([
      api(`/api/sql-entries/${entryId}`),
      api("/api/db-profiles"),
    ]);
  } catch (e) { return toast(e.message, "error"); }

  main.innerHTML = `
    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <h2 style="font-size:17px">第二步 · 索引诊断 <span class="faint">${esc(entry.source_type)} · ${esc(entry.method_name || "")} :${entry.line_no || ""}</span></h2>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-sm" onclick="renderBatchView(${entry.scan_id}, ${entry.project_id})">← 返回批量索引分析</button>
          <button class="btn btn-sm" onclick="renderResults(${entry.scan_id})">← 返回扫描结果</button>
        </div>
      </div>
      <div class="faint" style="margin-top:6px;word-break:break-all">${esc(entry.file_path)}</div>
    </div>
    <div class="panel">
      <label class="field"><span>SQL（可直接修改后重新分析；<b style="color:#fbbf24">?</b> 占位符会自动填充为安全字面量）</span>
        <div class="sql-editor-wrap">
          <div class="sql-editor-toolbar">
            <button class="btn btn-sm" id="an-sql-format">📝 格式化</button>
            <button class="btn btn-sm" id="an-sql-compress">📉 压缩</button>
          </div>
          <div class="sql-editor-box">
            <pre id="an-sql-hl" class="sql-editor-hl"></pre>
            <textarea id="an-sql" rows="6" class="sql-editor-ta">${esc(entry.sql)}</textarea>
          </div>
        </div>
      </label>
      <div class="an-options">
        <label class="field" style="margin:0;flex:1;min-width:200px">
          <span>目标数据库</span>
          <select id="an-profile">
            ${profiles.items.length ? "" : '<option value="">— 请先点右上角「数据库配置」新增 —</option>'}
            ${profiles.items.map(p => `<option value="${p.id}" ${p.is_default ? "selected" : ""}>${esc(p.name)}（${esc(p.host)}:${p.port}/${esc(p.database_name)}）${p.is_default ? " · 默认" : ""}</option>`).join("")}
          </select>
        </label>
        <label class="switch"><input type="checkbox" id="an-deep"> 深度分析（optimizer trace）</label>
        <label class="switch" title="会真实执行一次查询（带 MAX_EXECUTION_TIME 超时保护）"><input type="checkbox" id="an-bench"> ⚠️ 实测耗时</label>
        <button class="btn btn-primary" id="an-run">🔍 开始分析</button>
      </div>
      <div class="faint" style="margin-top:10px;font-size:12px">
        🔒 只读红线：仅允许 SELECT / SHOW / EXPLAIN / DESCRIBE / WITH；探测只执行 EXPLAIN 与元数据查询，不会修改任何数据。
      </div>
    </div>
    <div id="an-result"></div>
    <div class="panel" id="an-history-panel"><div class="faint">历史分析加载中…</div></div>
  `;

  document.getElementById("an-run").onclick = () => runAnalysis(entry);
  loadHistory(entryId);

  // SQL 编辑器高亮同步
  const sqlTa = document.getElementById("an-sql");
  const sqlHl = document.getElementById("an-sql-hl");
  function syncHighlight() {
    sqlHl.innerHTML = highlightSQLInline(esc(sqlTa.value)) + "\n";
  }
  function syncScroll() {
    sqlHl.scrollTop = sqlTa.scrollTop;
    sqlHl.scrollLeft = sqlTa.scrollLeft;
  }
  sqlTa.addEventListener("input", syncHighlight);
  sqlTa.addEventListener("scroll", syncScroll);
  // 格式化 / 压缩
  document.getElementById("an-sql-format").onclick = () => {
    sqlTa.value = formatSQL(sqlTa.value);
    syncHighlight();
  };
  document.getElementById("an-sql-compress").onclick = () => {
    sqlTa.value = sqlTa.value.replace(/\s+/g, " ").trim();
    syncHighlight();
  };
  syncHighlight();
}

async function runAnalysis(entry) {
  const profileId = document.getElementById("an-profile").value;
  if (!profileId) return toast("请先选择（或新建）数据库配置", "error");
  const sqlText = document.getElementById("an-sql").value.trim();
  if (!sqlText) return toast("SQL 不能为空", "error");
  const btn = document.getElementById("an-run");
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>&nbsp; 分析中…';
  const box = document.getElementById("an-result");
  box.innerHTML = `<div class="panel"><span class="spinner"></span> <span class="muted">正在连接数据库并采集 EXPLAIN 证据…（大表深度分析可能需要几十秒）</span></div>`;
  try {
    const rec = await api("/api/analyses", {
      method: "POST",
      body: JSON.stringify({
        sql_entry_id: entry.id,
        sql_text: sqlText === entry.sql ? undefined : sqlText,
        profile_id: parseInt(profileId, 10),
        deep_trace: document.getElementById("an-deep").checked,
        benchmark: document.getElementById("an-bench").checked,
      }),
    });
    renderAnalysisResult(rec);
    loadHistory(entry.id);
  } catch (e) {
    box.innerHTML = `<div class="panel an-banner critical">✗ ${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 开始分析";
  }
}

function renderAnalysisResult(rec) {
  const box = document.getElementById("an-result");
  if (rec.status !== "ok") {
    box.innerHTML = `
      <div class="panel an-banner ${rec.status === "rejected" ? "warning" : "critical"}">
        <b>${rec.status === "rejected" ? "⛔ SQL 被只读红线拦截" : "✗ 分析失败"}</b>
        <div style="margin-top:6px">${esc(rec.error || "")}</div>
      </div>`;
    return;
  }
  const ev = rec.evidence || {};
  const meta = ev.meta || {};
  const diag = rec.diagnosis || {};
  const findings = diag.findings || [];
  const sum = diag.summary || {};

  box.innerHTML = `
    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
        <div class="an-meta">
          <span class="chip">${esc(meta.host)}:${meta.port}/${esc(meta.database || "")}</span>
          <span class="chip">MySQL ${esc(meta.mysql_version || "?")}</span>
          <span class="chip">${rec.mode === "deep" ? "深度分析" : "基础分析"}</span>
          ${rec.placeholder_count ? `<span class="chip">已填充 ${rec.placeholder_count} 个占位符</span>` : ""}
          <span class="faint">${esc(rec.created_at || "")}</span>
        </div>
        <a class="btn btn-sm" href="/api/analyses/${rec.id}/export">⬇️ 导出诊断报告</a>
      </div>
      <div class="an-verdict" style="margin-top:14px">
        ${verdictBadge(sum)}
        <span class="muted" style="font-size:13px">
          共 ${sum.total || 0} 项发现：严重 ${sum.critical || 0} · 警告 ${sum.warning || 0} · 提示 ${sum.info || 0}
        </span>
      </div>
    </div>

    <div class="panel">
      <div class="section-title" style="margin:0 0 10px">执行计划 EXPLAIN</div>
      <div style="overflow-x:auto">
      <table class="explain-table">
        <thead><tr><th>id</th><th>select_type</th><th>table</th><th>type</th><th>possible_keys</th><th>key</th><th>rows</th><th>Extra</th></tr></thead>
        <tbody>
          ${(ev.explain || []).map(r => `
            <tr class="${explainRowClass(r)}">
              <td>${esc(r.id)}</td>
              <td>${esc(r.select_type)}</td>
              <td><b>${esc(r.table)}</b></td>
              <td class="cell-type">${esc(r.type)}</td>
              <td class="faint">${esc(r.possible_keys || "—")}</td>
              <td>${esc(r.key || "—")}</td>
              <td>${fmtNum(r.rows)}</td>
              <td class="cell-extra">${esc(r.Extra || "")}</td>
            </tr>`).join("")}
        </tbody>
      </table>
      </div>
      ${ev.benchmark ? `<div class="faint" style="margin-top:8px">⏱ 实测耗时：${esc(ev.benchmark.elapsed_ms)} ms（带超时保护）</div>` : ""}
    </div>

    <div class="panel">
      <div class="section-title" style="margin:0 0 10px">涉及表结构与索引</div>
      ${Object.entries(ev.tables || {}).map(([tname, t]) => tableDetail(tname, t)).join("") || '<div class="faint">无表信息</div>'}
    </div>

    <div class="panel">
      <div class="section-title" style="margin:0 0 12px">根因定位（规则诊断）</div>
      ${findings.length ? findings.map(f => {
        const m = SEV_META[f.severity] || SEV_META.info;
        return `
        <div class="finding" style="border-left:3px solid ${m.color};background:${m.bg}">
          <div><span class="sev-badge" style="background:${m.color}">${m.label}</span>
            <b>${esc(f.title)}</b> <span class="faint">${esc(f.rule_id)}</span></div>
          <div class="finding-ev">📌 ${esc(f.evidence || "")}</div>
          <div class="finding-sg">💡 ${esc(f.suggestion || "")}</div>
        </div>`;
      }).join("") : '<div class="faint">未发现明显问题，执行计划健康。</div>'}
    </div>

    ${(diag.index_ddls || []).length ? `
    <div class="panel">
      <div class="section-title" style="margin:0 0 6px">推荐索引 DDL</div>
      <div class="faint" style="margin-bottom:12px;font-size:12px">执行前请在测试库验证；大表建议用 pt-osc / gh-ost 在线变更。</div>
      ${diag.index_ddls.map(d => codeBlock(d.ddl, `目标表 ${d.table}：${d.rationale || ""}`)).join("")}
    </div>` : ""}

    ${(diag.rewrites || []).length ? `
    <div class="panel">
      <div class="section-title" style="margin:0 0 12px">SQL 重写建议</div>
      ${diag.rewrites.map(r => `
        <div style="margin-bottom:16px">
          <div><b>${esc(r.title || "")}</b></div>
          <div class="faint" style="margin:4px 0 8px">${esc(r.reason || "")}</div>
          ${r.sql_template ? codeBlock(r.sql_template) : ""}
        </div>`).join("")}
    </div>` : ""}

    ${(diag.config_advice || []).length || (diag.version_gates || []).length ? `
    <div class="panel">
      <div class="section-title" style="margin:0 0 10px">配置与版本提示</div>
      ${(diag.version_gates || []).map(g => `<div class="an-banner warning" style="margin-bottom:8px">⚠️ ${esc(g)}</div>`).join("")}
      <ul class="advice-list">
        ${(diag.config_advice || []).map(c => `<li>${esc(c)}</li>`).join("")}
      </ul>
      ${diag.expected_effect && diag.expected_effect.summary ? `
        <div class="effect-box">🎯 <b>预期效果：</b>${esc(diag.expected_effect.summary)}</div>` : ""}
    </div>` : ""}
  `;
  box.querySelectorAll("button[data-copy]").forEach(b => {
    b.onclick = () => copyText(b.dataset.copy, b);
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function verdictBadge(sum) {
  const sev = sum.max_severity === "none" ? "info" : (sum.max_severity || "info");
  const m = SEV_META[sev] || SEV_META.info;
  const text = sum.max_severity === "critical" ? "存在严重性能问题"
    : sum.max_severity === "warning" ? "存在需要关注的问题"
    : "执行计划健康";
  return `<span class="sev-badge" style="background:${m.color};font-size:14px;padding:5px 14px">${text}</span>`;
}

function explainRowClass(r) {
  const extra = (r.Extra || "").toLowerCase();
  if (r.type === "ALL" || (r.key == null && /ref|eq_ref|const|range/.test(String(r.type)) === false && r.type !== "index_merge")) return "row-bad";
  if (extra.includes("filesort") || extra.includes("temporary")) return "row-warn";
  return "";
}

function tableDetail(tname, t) {
  const idxGroup = {};
  (t.index_columns || []).forEach(ic => {
    (idxGroup[ic.INDEX_NAME] = idxGroup[ic.INDEX_NAME] || []).push(ic);
  });
  const idxRows = Object.entries(idxGroup).map(([name, cols]) => {
    cols.sort((a, b) => (a.SEQ_IN_INDEX || 0) - (b.SEQ_IN_INDEX || 0));
    const colText = cols.map(c => c.SUB_PART ? `${c.COLUMN_NAME}(${c.SUB_PART})` : c.COLUMN_NAME).join(", ");
    const card = cols[cols.length - 1].CARDINALITY;
    return `<tr><td><b>${esc(name)}</b>${name === "PRIMARY" ? " 🔑" : ""}</td><td>${esc(colText)}</td><td>${fmtNum(card)}</td><td>${esc(cols[0].INDEX_TYPE || "BTREE")}</td></tr>`;
  }).join("");
  return `
    <details class="table-detail">
      <summary>
        <b>${esc(tname)}</b>
        <span class="faint">· ${esc(t.engine || "")} · 约 ${fmtNum(t.row_count_estimate)} 行 · 数据 ${fmtNum(t.data_size_mb)} MB · 索引 ${fmtNum(t.index_size_mb)} MB</span>
      </summary>
      <div style="margin-top:10px">
        <div class="faint" style="margin-bottom:6px">现有索引（基数 Cardinality 越低区分度越差）：</div>
        <table class="idx-table">
          <thead><tr><th>索引名</th><th>列（按顺序）</th><th>基数</th><th>类型</th></tr></thead>
          <tbody>${idxRows || '<tr><td colspan="4" class="faint">（无索引）</td></tr>'}</tbody>
        </table>
        <div class="faint" style="margin:12px 0 6px">SHOW CREATE TABLE：</div>
        ${codeBlock(t.create_table || "")}
      </div>
    </details>`;
}

function codeBlock(sql, note) {
  const id = "cp-" + Math.random().toString(36).slice(2);
  const highlighted = highlightSQLInline(esc((sql || "").trim()));
  return `
    <div class="code-block">
      <div class="code-bar">
        <span class="faint">${esc(note || "SQL")}</span>
        <button class="btn btn-sm" data-copy="${id}">📋 复制</button>
      </div>
      <pre id="${id}">${highlighted}</pre>
    </div>`;
}

function copyText(targetId, btn) {
  const text = document.getElementById(targetId)?.textContent || "";
  const done = () => { btn.textContent = "✓ 已复制"; setTimeout(() => (btn.textContent = "📋 复制"), 1500); };
  if (navigator.clipboard) navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
  else fallbackCopy(text, done);
}
function fallbackCopy(text, done) {
  const ta = document.createElement("textarea");
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand("copy"); done(); } catch (e) { toast("复制失败", "error"); }
  ta.remove();
}

function fmtNum(n) {
  if (n == null) return "—";
  return Number(n).toLocaleString("en-US");
}

async function loadHistory(entryId) {
  const panel = document.getElementById("an-history-panel");
  if (!panel) return;
  try {
    const data = await api(`/api/sql-entries/${entryId}/analyses`);
    if (!data.items.length) {
      panel.innerHTML = '<div class="faint">还没有历史分析记录。</div>';
      return;
    }
    panel.innerHTML = `
      <div class="section-title" style="margin:0 0 10px">历史分析（${data.items.length} 次，点击可回看）</div>
      <div class="history-list">
        ${data.items.map(a => {
          const badge = a.status === "ok" ? "✓ 完成" : a.status === "rejected" ? "⛔ 拦截" : "✗ 失败";
          const cls = a.status === "ok" ? "hist-ok" : "hist-err";
          return `<div class="hist-item ${cls}" data-aid="${a.id}">
            <span>${esc(a.created_at)}</span>
            <span class="chip">${a.mode === "deep" ? "深度" : "基础"}</span>
            <span class="chip">${esc(a.database_name || "")}</span>
            <b>${badge}</b>
            ${a.error ? `<span class="faint" style="word-break:break-all">${esc(a.error.slice(0, 80))}</span>` : ""}
          </div>`;
        }).join("")}
      </div>`;
    panel.querySelectorAll(".hist-item").forEach(el => {
      el.onclick = async () => {
        try {
          const rec = await api(`/api/analyses/${el.dataset.aid}`);
          document.getElementById("an-sql").value = rec.sql_text || "";
          document.getElementById("an-sql").dispatchEvent(new Event("input"));
          renderAnalysisResult(rec);
        } catch (e) { toast(e.message, "error"); }
      };
    });
  } catch (e) { panel.innerHTML = `<div class="faint">历史加载失败：${esc(e.message)}</div>`; }
}

// ================= 第二步：批量分析视图 =================

async function renderBatchView(scanId, projectId) {
  batchState.scanId = scanId;
  batchState.projectId = projectId;
  batchState.severity = "";
  batchState.page = 1;
  batchState.pageSize = 10;

  let profiles, summary;
  try {
    [profiles, summary] = await Promise.all([
      api("/api/db-profiles"),
      api(`/api/scans/${scanId}/analysis-summary`),
    ]);
  } catch (e) { return toast(e.message, "error"); }

  main.innerHTML = `
    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <h2 style="font-size:17px">批量索引分析 <span class="faint">扫描 #${scanId} · 去重后统一分析</span></h2>
        <button class="btn btn-sm" onclick="renderResults(${scanId})">← 返回扫描结果</button>
      </div>
      <div class="an-options" style="margin-top:16px">
        <label class="field" style="margin:0;flex:1;min-width:220px"><span>目标数据库</span>
          <select id="ba-profile">
            ${profiles.items.length ? "" : '<option value="">— 请先点右上角「数据库配置」新增 —</option>'}
            ${profiles.items.map(p => `<option value="${p.id}" ${p.is_default ? "selected" : ""}>${esc(p.name)}（${esc(p.host)}:${p.port}/${esc(p.database_name)}）${p.is_default ? " · 默认" : ""}</option>`).join("")}
          </select>
        </label>
        <label class="switch"><input type="checkbox" id="ba-deep"> 深度分析</label>
        <button class="btn btn-primary" id="ba-run">🚀 开始批量分析（${summary.analyzed ? "重新" : ""}去重 SQL）</button>
      </div>
      <div class="faint" style="margin-top:10px;font-size:12px">并发上限 4，单条失败不影响其他 SQL；结果自动保存，可随时回看。</div>
    </div>
    <div id="ba-progress"></div>
    <div id="ba-summary"></div>
  `;
  document.getElementById("ba-run").onclick = () => startBatch(scanId, projectId);
  renderBatchSummary(summary);
}

function startBatch(scanId, projectId) {
  const profileId = document.getElementById("ba-profile").value;
  if (!profileId) return toast("请先选择数据库配置", "error");
  const btn = document.getElementById("ba-run");
  btn.disabled = true;
  const box = document.getElementById("ba-progress");
  box.innerHTML = `
    <div class="panel">
      <h2 style="font-size:15px;margin-bottom:10px"><span class="spinner"></span>&nbsp; 批量分析进行中…</h2>
      <div class="progress-track"><div class="progress-fill" id="ba-fill" style="width:0%"></div></div>
      <div class="progress-meta"><span id="ba-msg">已启动</span><span id="ba-counts"></span></div>
    </div>`;
  api(`/api/projects/${projectId}/analyze-batch`, {
    method: "POST",
    body: JSON.stringify({
      profile_id: parseInt(profileId, 10), scan_id: scanId,
      deep_trace: document.getElementById("ba-deep").checked,
    }),
  }).then(data => {
    const es = new EventSource(`/api/jobs/${data.job_id}/stream`);
    es.onmessage = ev => {
      const p = JSON.parse(ev.data);
      document.getElementById("ba-fill").style.width = `${p.progress || 0}%`;
      if (p.message) document.getElementById("ba-msg").textContent = p.message;
      if (p.analyzed != null)
        document.getElementById("ba-counts").textContent =
          `${p.analyzed} 条 · 成功 ${p.succeeded || 0} · 失败 ${p.failed || 0}`;
      if (p.status === "done") {
        es.close();
        toast("批量分析完成", "success");
        btn.disabled = false;
        refreshBatchSummary(scanId);
      } else if (p.status === "error") {
        es.close();
        btn.disabled = false;
        toast(p.message || "批量分析失败", "error");
      }
    };
    es.onerror = () => { es.close(); btn.disabled = false; toast("进度连接中断", "error"); };
  }).catch(e => { btn.disabled = false; toast(e.message, "error"); });
}

async function refreshBatchSummary(scanId) {
  batchState.scanId = scanId;
  await loadBatchSummary();
}

// 批量分析状态
const batchState = { scanId: null, projectId: null, severity: "", page: 1, pageSize: 10 };

function renderBatchSummary(summary) {
  const box = document.getElementById("ba-summary");
  if (!box) return;
  const c = summary.counts || {};
  if (!summary.analyzed) {
    box.innerHTML = `<div class="panel"><div class="empty">还没有分析记录，选择数据库后点击「开始批量分析」。</div></div>`;
    return;
  }
  const items = summary.problem_entries || [];
  const total = summary.total || items.length;
  const totalPages = Math.ceil(total / batchState.pageSize);
  batchState.page = Math.min(batchState.page, totalPages || 1);

  box.innerHTML = `
    <div class="cards">
      <div class="stat-card"><div class="num" style="color:#f87171">${c.critical || 0}</div><div class="lbl">严重</div></div>
      <div class="stat-card"><div class="num" style="color:#fbbf24">${c.warning || 0}</div><div class="lbl">警告</div></div>
      <div class="stat-card"><div class="num" style="color:#34d399">${c.none || 0}${c.info ? `+${c.info}` : ""}</div><div class="lbl">健康 / 提示</div></div>
      <div class="stat-card"><div class="num" style="color:#94a3b8">${(c.error || 0) + (c.rejected || 0)}</div><div class="lbl">失败 / 拦截</div></div>
    </div>
    <div class="panel">
      <div class="controls" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
        <div id="batch-severity-chips" style="display:flex;gap:6px;flex-wrap:wrap">
          <span class="muted" style="font-size:13px;line-height:28px">筛选：</span>
          ${["", "critical", "warning", "info,none", "error,rejected"].map(s => {
            const label = s === "" ? "全部" : s === "critical" ? "严重" : s === "warning" ? "警告" : s === "info,none" ? "健康/提示" : "失败/拦截";
            const active = batchState.severity === s ? "chip-active" : "";
            return `<button class="chip ${active}" data-sev="${s}">${label}${s ? ` (${s.split(",").reduce((sum, k) => sum + (c[k]||0), 0)})` : ` (${total})`}</button>`;
          }).join("")}
        </div>
      </div>
      <div style="overflow-x:auto">
      <table>
        <thead><tr><th style="width:70px">级别</th><th style="width:100px">来源</th><th style="width:240px">位置</th><th>SQL</th><th style="width:90px">操作</th></tr></thead>
        <tbody>
          ${items.map(r => `
            <tr style="cursor:pointer" data-entry="${r.sql_entry_id}">
              <td>${sevPill(r.max_severity)}</td>
              <td>${sourceTag(r.source_type)}</td>
              <td><div style="color:#cbd5e1">${esc(r.method_name || "")}</div><div class="faint" style="word-break:break-all">${esc((r.file_path || "").split("/").pop())} :${r.line_no || ""}</div></td>
              <td class="sql-cell">${r.status === "ok" ? highlightSql(r.sql || "") : `<span style="color:#fca5a5">${esc(r.error || "分析失败")}</span>`}</td>
              <td><button class="btn btn-sm btn-primary" data-entry-btn="${r.sql_entry_id}">查看</button></td>
            </tr>`).join("") || '<tr><td colspan="5" class="empty">🎉 没有发现该级别的问题</td></tr>'}
        </tbody>
      </table>
      </div>
      <div class="batch-pager">
        <div class="batch-pager-left">
          共 <span class="pg-num">${total}</span> 条 · 第 <span class="pg-num">${batchState.page}</span> / ${totalPages} 页
        </div>
        <div class="batch-pager-right">
          <button class="batch-pg-btn" id="batch-prev" ${batchState.page <= 1 ? "disabled" : ""}>‹ 上一页</button>
          <button class="batch-pg-btn" id="batch-next" ${batchState.page >= totalPages ? "disabled" : ""}>下一页 ›</button>
          <select class="batch-pg-select" id="batch-page-size">
            ${[10, 20, 50, 100].map(n => `<option value="${n}" ${n === batchState.pageSize ? "selected" : ""}>每页 ${n}</option>`).join("")}
          </select>
        </div>
      </div>
    </div>`;

  // 事件绑定
  box.querySelectorAll("#batch-severity-chips .chip").forEach(btn => {
    btn.onclick = () => {
      batchState.severity = btn.dataset.sev;
      batchState.page = 1;
      loadBatchSummary();
    };
  });
  const prevBtn = box.querySelector("#batch-prev");
  if (prevBtn) prevBtn.onclick = () => { if (batchState.page > 1) { batchState.page--; loadBatchSummary(); } };
  const nextBtn = box.querySelector("#batch-next");
  if (nextBtn) nextBtn.onclick = () => { if (batchState.page < totalPages) { batchState.page++; loadBatchSummary(); } };
  const sizeSel = box.querySelector("#batch-page-size");
  if (sizeSel) sizeSel.onchange = () => { batchState.pageSize = parseInt(sizeSel.value); batchState.page = 1; loadBatchSummary(); };

  box.querySelectorAll("[data-entry]").forEach(tr => {
    tr.onclick = e => {
      if (e.target.dataset.entryBtn) return;
      openAnalysis(tr.dataset.entry);
    };
  });
  box.querySelectorAll("[data-entry-btn]").forEach(b => {
    b.onclick = e => { e.stopPropagation(); openAnalysis(b.dataset.entryBtn); };
  });
}

async function loadBatchSummary() {
  if (!batchState.scanId) return;
  try {
    const params = new URLSearchParams({
      page: batchState.page,
      page_size: batchState.pageSize,
    });
    if (batchState.severity) params.set("severity", batchState.severity);
    const summary = await api(`/api/scans/${batchState.scanId}/analysis-summary?${params}`);
    renderBatchSummary(summary);
  } catch (e) { toast(e.message, "error"); }
}

function sevPill(sev) {
  const map = {
    critical: ["严重", "#ef4444"], warning: ["警告", "#f59e0b"],
    info: ["提示", "#3b82f6"], none: ["健康", "#10b981"],
    error: ["失败", "#94a3b8"], rejected: ["拦截", "#f97316"],
  };
  const [label, color] = map[sev] || map.info;
  return `<span class="sev-badge" style="background:${color}">${label}</span>`;
}

// ================= 数据库配置弹窗（Task 2 前端） =================

async function openProfilesModal() {
  const mask = document.createElement("div");
  mask.className = "modal-mask";
  mask.innerHTML = `
    <div class="modal">
      <h2>⚙️ 数据库连接配置</h2>
      <div class="profile-tip-bar">
        <span class="muted">💡 配置仅保存在本机 SQLite 中；密码不会回显，也不会出现在导出报告里。</span>
        <button class="btn btn-primary btn-sm" id="btn-add-profile">＋ 新增配置</button>
      </div>
      <div id="profile-list"></div>
      <div id="profile-form" style="display:none"></div>
      <div class="modal-foot">
        <button class="btn" id="btn-close">关闭</button>
      </div>
    </div>`;
  document.body.appendChild(mask);
  mask.addEventListener("click", e => { if (e.target === mask) mask.remove(); });
  mask.querySelector("#btn-close").onclick = () => mask.remove();

  async function loadList() {
    const data = await api("/api/db-profiles");
    const box = mask.querySelector("#profile-list");
    if (!data.items.length) {
      box.innerHTML = `<div class="empty" style="padding:20px">还没有数据库配置</div>`;
      return;
    }
    box.innerHTML = data.items.map(p => `
      <div class="profile-item">
        <div class="profile-info">
          <div class="p-title">${esc(p.name)} ${p.is_default ? '<span class="default-badge">默认</span>' : ''}</div>
          <div class="p-conn">${esc(p.username)}@${esc(p.host)}:${p.port}/${esc(p.database_name)} · ${p.has_password ? "密码已保存" : "无密码"}</div>
        </div>
        <div class="profile-actions">
          ${p.is_default ? "" : `<button class="btn btn-sm btn-default" data-default="${p.id}">设为默认</button>`}
          <button class="btn btn-sm" data-edit="${p.id}">编辑</button>
          <button class="btn btn-sm btn-danger" data-del="${p.id}">删除</button>
        </div>
      </div>`).join("");
    box.querySelectorAll("button[data-edit]").forEach(b => b.onclick = () => showForm(data.items.find(x => x.id == b.dataset.edit)));
    box.querySelectorAll("button[data-del]").forEach(b => b.onclick = async () => {
      if (!confirm("删除该数据库配置？")) return;
      await api(`/api/db-profiles/${b.dataset.del}`, { method: "DELETE" });
      toast("已删除", "success");
      loadList();
    });
    box.querySelectorAll("button[data-default]").forEach(b => b.onclick = async () => {
      await api(`/api/db-profiles/${b.dataset.default}/default`, { method: "POST" });
      toast("已设为默认", "success");
      loadList();
    });
  }

  function showForm(profile) {
    const formBox = mask.querySelector("#profile-form");
    formBox.style.display = "block";
    formBox.innerHTML = `
      <h3 style="font-size:14px;margin-bottom:12px">${profile ? "编辑配置" : "新增配置"}</h3>
      <div class="form-grid">
        <label class="field full"><span>配置名称</span><input type="text" id="pf-name" value="${esc(profile?.name || "")}"></label>
        <label class="field"><span>主机 Host</span><input type="text" id="pf-host" value="${esc(profile?.host || "127.0.0.1")}"></label>
        <label class="field"><span>端口 Port</span><input type="number" id="pf-port" value="${profile?.port || 3306}"></label>
        <label class="field"><span>用户名</span><input type="text" id="pf-user" value="${esc(profile?.username || "root")}"></label>
        <label class="field"><span>密码 ${profile ? "（已保存，留空不修改）" : ""}</span><input type="password" id="pf-pass" placeholder="${profile ? "已保存，留空不修改" : "输入密码"}"></label>
        <label class="field full"><span>数据库名（schema）</span><input type="text" id="pf-db" value="${esc(profile?.database_name || "")}"></label>
      </div>
      <div id="test-result"></div>
      <div class="modal-foot">
        <button class="btn" id="pf-test">🔌 测试连接</button>
        <button class="btn btn-primary" id="pf-save">保存</button>
        <button class="btn" id="pf-cancel">取消</button>
      </div>`;
    formBox.querySelector("#pf-cancel").onclick = () => { formBox.style.display = "none"; };
    formBox.querySelector("#pf-test").onclick = async () => {
      const body = collectForm();
      const resBox = formBox.querySelector("#test-result");
      resBox.innerHTML = `<div class="test-result">连接中…</div>`;
      try {
        let r;
        if (profile) r = await api(`/api/db-profiles/${profile.id}/test`, { method: "POST", body: JSON.stringify({}) });
        else r = await api("/api/db-profiles/test", { method: "POST", body: JSON.stringify(body) });
        resBox.innerHTML = `<div class="test-result ok">✓ 连接成功 · MySQL ${esc(r.mysql_version)} · 当前库 ${esc(r.database || "(未指定)")}</div>`;
      } catch (e) {
        resBox.innerHTML = `<div class="test-result fail">✗ ${esc(e.message)}</div>`;
      }
    };
    formBox.querySelector("#pf-save").onclick = async () => {
      const body = collectForm();
      if (!body.name || !body.host) return toast("名称和主机必填", "error");
      try {
        if (profile) await api(`/api/db-profiles/${profile.id}`, { method: "PUT", body: JSON.stringify(body) });
        else await api("/api/db-profiles", { method: "POST", body: JSON.stringify(body) });
        toast("已保存", "success");
        formBox.style.display = "none";
        loadList();
      } catch (e) { toast(e.message, "error"); }
    };
    function collectForm() {
      return {
        name: formBox.querySelector("#pf-name").value.trim(),
        host: formBox.querySelector("#pf-host").value.trim(),
        port: parseInt(formBox.querySelector("#pf-port").value || "3306", 10),
        username: formBox.querySelector("#pf-user").value.trim(),
        password: formBox.querySelector("#pf-pass").value,
        database_name: formBox.querySelector("#pf-db").value.trim(),
      };
    }
  }

  mask.querySelector("#btn-add-profile").onclick = () => showForm(null);
  loadList();
}

// ================= 启动 =================

document.getElementById("btn-home").onclick = renderHome;
document.getElementById("btn-profiles").onclick = openProfilesModal;
renderHome();
