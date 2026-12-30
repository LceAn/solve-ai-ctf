/* CTF Workbench 前端（原生 JS，无构建步骤）
 * 数据源：/api/*（由 workbench/server.py 提供），写操作全部经既有脚本执行。
 * 所有 /api 请求经 api.js 的 api()/post()/apiFetch()：共享模式下自动登录与续期。 */
"use strict";

import { S } from "./state.js";
import { api, apiFetch, authHeaders, isAdmin, post } from "./api.js";
import { $, $$, esc, toast, busy, openModal, closeModal, copyText } from "./ui.js";
import { mdRender } from "./md.js";
import { startEventStream, stopEventStream } from "./sse.js";
import { renderBoard, returnToChallenge } from "./views/board.js";
import { renderPipeline } from "./views/pipeline.js";
import { renderDetail, updateCatSubnav } from "./views/detail.js";
import { renderFlags } from "./views/flags.js";
import { renderTimeline } from "./views/timeline.js";
import { renderFiles } from "./views/files.js";
import { renderKb } from "./views/kb.js";
import { renderDocs } from "./views/docs.js";
import { renderOps } from "./views/ops.js";
import { renderTasks, TaskUI } from "./views/tasks.js";
import { renderHealth } from "./views/health.js";
import { renderBoard2 } from "./views/board2.js";
import { renderLeaderboard } from "./views/leaderboard.js";
import { renderConnections } from "./views/connections.js";
import { renderResources } from "./views/resources.js";
import { renderEnv } from "./views/env.js";
import { compSelectHtml, runFolderWatchPoll } from "./folder-watch.js";

/* ---------------- 新建比赛 / 文件夹导入 ---------------- */
// 两个子页签：空白比赛（Web 表单）与从文件夹导入（比赛/<比赛>/<分类>/<题目>/ 目录树）
export function openNewCompModal() {
  openModal(`
    <h3>＋ 新建比赛</h3>
    <div class="subtabs" id="ncTabs" style="margin:6px 0 12px">
      <button data-nc="blank" class="on">空白比赛</button>
      <button data-nc="folder">📁 从文件夹导入</button>
    </div>
    <div id="ncBlank">
      <p class="muted" style="margin:4px 0 10px">在 比赛/ 下创建目录并初始化（cases / artifacts / env 骨架）。目录名默认取比赛名，可含中文与空格。</p>
      <div class="row" style="margin:0 0 8px"><label style="width:72px" class="muted">比赛名称</label>
        <input id="ncName" style="flex:1" placeholder="例：261115 新比赛"></div>
      <div class="row" style="margin:0 0 8px"><label style="width:72px" class="muted">目录名</label>
        <input id="ncDir" class="mono" style="flex:1" placeholder="留空 = 比赛名称"></div>
      <div class="row" style="margin:0 0 10px"><label style="width:72px" class="muted">范围说明</label>
        <input id="ncScope" style="flex:1" placeholder="授权范围（可选）"></div>
      <div class="row" style="justify-content:flex-end">
        <button id="ncCancel">取消</button>
        <button id="ncCreate" class="primary">创建</button>
      </div>
    </div>
    <div id="ncFolder" class="hidden">
      <p class="muted" style="margin:4px 0 8px">在文件管理器里按下述结构建好目录、把题目附件放进题目文件夹，再填一级目录名一键导入：</p>
      <pre class="nc-tree">比赛/
└─ 261115新比赛/        ← 一级 = 比赛
   ├─ crypto/           ← 二级 = 分类
   │  └─ RSA分析题/     ← 三级 = 题目（附件放这里）
   └─ web/
      └─ SQL注入题/</pre>
      <div class="row" style="margin:10px 0 0">
        <input id="ncScanName" style="flex:1" placeholder="一级目录名（例：261115新比赛）" list="ncDirList">
        <datalist id="ncDirList"></datalist>
        <button id="ncScan" class="primary">扫描导入</button>
      </div>
      <p class="muted" style="margin:8px 0 0;font-size:11.5px">
        分类目录中英文都认：crypto / 密码、reverse / 逆向、misc / 杂项、forensics / 取证、pwn、web、ai。
        题目名可以是中文；目录里的 README.md / 题面.md 会作为题面；重复导入只导新题，原文件保持原位。</p>
      <div id="ncScanResult" class="muted" style="margin:6px 0 0;font-size:11.5px"></div>
    </div>`);
  const showPane = (which) => {
    ["blank", "folder"].forEach((k) => $("#nc" + (k === "blank" ? "Blank" : "Folder"))?.classList.toggle("hidden", k !== which));
    document.querySelectorAll("#ncTabs [data-nc]").forEach((b) => b.classList.toggle("on", b.dataset.nc === which));
  };
  document.querySelectorAll("#ncTabs [data-nc]").forEach((b) => b.onclick = () => showPane(b.dataset.nc));
  $("#ncCancel").onclick = closeModal;
  // 未初始化的目录名直接列出来，省得手敲
  const unconf = (S.competitions || []).filter((c) => !c.configured).map((c) => c.dir);
  const dl = $("#ncDirList");
  if (dl) dl.innerHTML = unconf.map((d) => `<option value="${esc(d)}">`).join("");
  if (unconf.length === 1) $("#ncScanName").value = unconf[0];
  $("#ncScan").onclick = async () => {
    const name = $("#ncScanName").value.trim();
    if (!name) { toast("请填一级目录名", true); return; }
    const btn = $("#ncScan");
    btn.disabled = true;
    $("#ncScanResult").textContent = "扫描导入中…（附件会逐个登记，题目多时稍等）";
    let r;
    try {
      r = await apiFetch("/api/competition/scan-folder", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ name }),
      }).then((x) => x.json());
    } catch (e) { r = { ok: false, error: String(e) }; }
    btn.disabled = false;
    if (r.ok) {
      localStorage.setItem("wb.dir", r.dir || name);
      $("#ncScanResult").innerHTML =
        `✓ 导入完成：注册 <b>${Number(r.registered) || 0}</b> 题 · 附件 ${Number(r.artifacts) || 0} 个` +
        (r.skipped ? ` · 已存在跳过 ${r.skipped}` : "") +
        (r.errors?.length ? `<br>⚠ ${r.errors.length} 项出错：${esc(r.errors[0])}` : "");
      toast(`「${name}」导入完成：注册 ${r.registered} 题 ✓`);
      setTimeout(() => { closeModal(); location.reload(); }, 1200);
    } else if (r.code === "E_AUTH_REQUIRED" && isAdmin() === false) {
      $("#ncScanResult").textContent = "✗ 当前是队员浏览模式（只读）——导入比赛需要管理员，请在服务器本机打开或输入访问令牌";
    } else {
      $("#ncScanResult").innerHTML = `✗ ${esc(r.error || "失败")}` +
        (r.hint ? `<br><span class="muted">${esc(r.hint)}</span>` : "");
    }
  };
  $("#ncCreate").onclick = async () => {
    const name = $("#ncName").value.trim();
    if (!name) { toast("请填写比赛名称", true); return; }
    const r = await post("competition.init", {
      name, dir_name: $("#ncDir").value.trim(), scope: $("#ncScope").value.trim() });
    if (r.ok) {
      toast(`比赛「${name}」已创建 ✓`);
      closeModal();
      localStorage.setItem("wb.dir", r.dir || $("#ncDir").value.trim());
      location.reload();
    } else toast(r.error || "创建失败", true);
  };
}

/* 文件夹导入横幅：比赛/ 下有「分类/题目」目录树尚未导入时，页面顶部给一键入口。
 * startFolderWatch() 每 15 秒刷新一次——内容没变时不重绘，免得打断正在点的按钮 */
export function renderImportBanner(items) {
  const el = document.getElementById("importBanner");
  if (!el) return;
  const sig = items.map((x) => `${x.dir}:${x.count}`).join("|");
  if (!items.length || sessionStorage.getItem("wb.importDismissed") === sig) { el.hidden = true; el.dataset.sig = ""; return; }
  if (!el.hidden && el.dataset.sig === sig) return;
  const cats = (c) => Object.entries(c || {}).map(([k, n]) => `${esc(k)} ${n}`).join(" · ");
  el.innerHTML = `
    <span class="ib-icon" aria-hidden="true">📁</span>
    <div class="ib-body">
      <b>发现按文件夹组织、还没导入的题目</b>
      ${items.map((x) => `<div class="ib-item">
        <span>${esc(x.name || x.dir)}<span class="muted">（${x.initialized ? "已有比赛的新增题目" : "未初始化"}）· ${cats(x.categories)} 共 ${x.count} 题</span></span>
        <button class="small primary" data-import="${esc(x.dir)}">${x.initialized ? "导入新增题目" : "导入为比赛"}</button></div>`).join("")}
      <div class="muted ib-hint">结构：比赛/&lt;比赛&gt;/&lt;分类&gt;/&lt;题目&gt;/ —— 导入后题目出现在总览，原文件保持原位</div>
    </div>
    <button class="ib-close" aria-label="暂不提示" title="暂不提示">×</button>`;
  el.hidden = false;
  el.dataset.sig = sig;
  el.querySelector(".ib-close").onclick = () => {
    sessionStorage.setItem("wb.importDismissed", sig);
    el.hidden = true;
  };
  el.querySelectorAll("[data-import]").forEach((b) => b.onclick = async () => {
    b.disabled = true; b.textContent = "导入中…";
    let r;
    try {
      r = await apiFetch("/api/competition/scan-folder", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ name: b.dataset.import }),
      }).then((x) => x.json());
    } catch (e) { r = { ok: false, error: String(e) }; }
    if (r.ok) {
      toast(`导入完成：注册 ${r.registered} 题${r.artifacts ? ` · 附件 ${r.artifacts} 个` : ""} ✓`);
      location.reload();
    } else {
      toast(`导入失败：${r.error || "未知错误"}`, true);
      b.disabled = false; b.textContent = "导入为比赛";
    }
  });
}

// 复用：把已有目录纳入比赛（未初始化目录的「初始化」按钮）
export async function adoptCompetition(dir, name) {
  const r = await post("competition.init", { name: name || dir, dir_name: dir, adopt: true });
  if (r.ok) {
    const n = (r.sync_stdout || "").split("registered orphan case:").length - 1;
    toast(`「${name || dir}」已初始化${n > 0 ? `，纳入 ${n} 个已有 case` : ""} ✓`);
    await loadCompetition();
    renderCurrent();
  } else toast(r.error || "初始化失败", true);
  return r;
}

export function setTab(name) {
  const previousTab = document.body.dataset.tab;
  document.body.dataset.tab = name;  // 供 CSS 按页显隐侧栏分类子导航
  const pageLabel = $("#currentPage");
  if (pageLabel) pageLabel.textContent = $(`#tabs button[data-tab="${name}"]`)?.getAttribute("aria-label") || "工作台";
  $$("#tabs button").forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle("on", on);
    if (on) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $$(".view").forEach((v) => v.classList.toggle("on", v.id === "view-" + name));
  localStorage.setItem("wb.tab", name);
  updateTitle();
  // R169：事件流常开——wb-event 总线服务全部视图（总览/流程/AI 看板/时间线），
  // 不再随页启停（R157 重构丢了 startEventStream 调用，总线一直是死的）。
  if (name !== "tasks") clearTimeout(TaskUI.timer);
  updateCatSubnav();
  // R202 removed
  renderCurrent();
  if (previousTab !== name) $("#main").scrollTop = 0;
  if (previousTab === "detail" && name === "board") returnToChallenge();
  // 视图切换淡入动效
  const view = $("#view-" + name);
  if (view && view.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    view.animate(
      [{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "translateY(0)" }],
      { duration: 180, easing: "ease-out" }
    );
  }
}
function renderCurrent() {
  const name = localStorage.getItem("wb.tab") || "board";
  if (name !== "detail") S.preserveForms = false; /* 表单快照只服务详情页，切页即失效 */
  ({ board: renderBoard, pipeline: renderPipeline, detail: renderDetail, flags: renderFlags, timeline: renderTimeline,
     files: renderFiles, kb: renderKb, docs: renderDocs, ops: renderOps,
     env: () => renderEnv("#envBody"),
     tasks: renderTasks, health: renderHealth, board2: renderBoard2,
     leaderboard: renderLeaderboard,
     resources: renderResources,
     connections: renderConnections }[name] || renderBoard)();
}

/* ---------------- R205：关于模态（footer 版本号点击弹出） ---------------- */
async function showAboutModal() {
  openModal("<p class='muted'>加载中…</p>");
  try {
    const d = await api("/api/about");
    const featureCard = (g) => `
      <div class="panel about-feature">
        <h3>${esc(g.group)}</h3>
        <ul>${g.items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>
      </div>`;
    openModal(`
      <div class="about-head" style="margin-bottom:14px">
        <div class="about-logo">🦋</div>
        <div>
          <h2 style="margin:0">Solve-AI-CTF <span class="muted" style="font-size:13px">${esc(d.version)}</span></h2>
          <p class="muted" style="margin:4px 0 0">AI 驱动的 CTF 解题工作台 —— 全流程留痕 · 多 AI 同场协作</p>
          <p class="muted" style="margin:6px 0 0;font-size:12px">
            ${esc(d.stack)} ·
            <a href="${esc(d.repo)}" target="_blank" rel="noreferrer">GitHub ↗</a> · MIT</p>
        </div>
      </div>
      <div class="subtabs" id="aboutMTabs" style="margin:12px 0 10px">
        <button data-at="features" class="on">🧩 平台功能</button>
        <button data-at="changelog">📜 更新记录</button>
      </div>
      <div id="aboutMBody"></div>
      <div class="row" style="margin-top:12px">
        <button class="small" id="aboutMClose">关闭</button>
      </div>`);
    document.getElementById("aboutMClose").onclick = closeModal;
    const renderTab = (tab) => {
      const body = document.getElementById("aboutMBody");
      if (!body) return;
      if (tab === "changelog") {
        body.innerHTML = `<div class="md panel" style="padding:14px 18px;margin:0">${mdRender(d.changelog_md || "")}</div>`;
      } else {
        body.innerHTML = `<div class="about-features">${(d.features || []).map(featureCard).join("")}</div>`;
      }
      document.querySelectorAll("#aboutMTabs [data-at]").forEach((b) => {
        b.classList.toggle("on", b.dataset.at === tab);
        b.onclick = () => renderTab(b.dataset.at);
      });
    };
    renderTab("features");
  } catch (e) {
    openModal(`<p style="color:var(--red)">${esc(e.message)}</p>`);
  }
}

/* ---------------- 主题切换 ---------------- */
function initTheme() {
  const btn = $("#themeBtn");
  if (!btn) return;
  const systemTheme = () =>
    (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches)
      ? "light" : "dark";
  const update = () => {
    const t = document.documentElement.dataset.theme || systemTheme();
    btn.querySelector(".ic").innerHTML = t === "light"
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M20.5 14a8.5 8.5 0 0 1-10.5-10.5A8.5 8.5 0 1 0 20.5 14Z"/></svg>';
    const following = !localStorage.getItem("wb.theme");
    btn.setAttribute("aria-label",
      `当前${t === "light" ? "亮色" : "深色"}主题，点击切换${following ? "（Shift+点击恢复跟随系统）" : ""}`);
    btn.title = `切换主题${following ? " · 当前跟随系统（Shift+点击可保持跟随）" : "（Shift+点击恢复跟随系统）"}`;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = t === "light" ? "#f5f6f8" : "#10151c";
  };
  // 首屏脚本已按（URL > 用户选择 > 系统）设好；这里兜底并同步按钮状态
  if (!document.documentElement.dataset.theme) {
    document.documentElement.dataset.theme = systemTheme();
  }
  update();
  btn.onclick = (e) => {
    // 清掉 URL 里的临时主题参数，否则刷新时它会盖过用户这次的选择
    try {
      const url = new URL(location.href);
      if (url.searchParams.has("theme")) {
        url.searchParams.delete("theme");
        history.replaceState(null, "", url);
      }
    } catch (err) { /* ignore */ }
    if (e.shiftKey) {                     // Shift+点击：清除手动选择，回到跟随系统
      localStorage.removeItem("wb.theme");
      document.documentElement.dataset.theme = systemTheme();
      update();
      return;
    }
    const cur = document.documentElement.dataset.theme || systemTheme();
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("wb.theme", next);
    update();
  };
  // 跟随系统主题变化（仅当用户未显式设置过）
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", (e) => {
      if (!localStorage.getItem("wb.theme")) {
        document.documentElement.dataset.theme = e.matches ? "light" : "dark";
        update();
      }
    });
  }
}

/* ---------------- 数据加载 ---------------- */
// 主题在 module 顶层立即应用（比 boot 早，缩短 light 用户从 dark 到 light 的闪烁）
initTheme();

/* ---------------- 目录监听 ---------------- */
// 页面开着时往 比赛/ 里放了新的「分类/题目」目录，不必刷新页面——回到页面或 15 秒内
// 横幅自动出现，新出现的一流目录同步补进下拉。逻辑在 folder-watch.js（纯函数，有单测）。
// 用轮询而不是再开一条 SSE：浏览器对同一主机最多 6 条并发连接，事件流已占一条。
const FOLDER_WATCH_MS = 15000;
let folderWatchBusy = false;

async function pollFolderWatch() {
  if (folderWatchBusy || document.hidden) return;   // 后台标签页不轮询，回到页面时立即补一次
  folderWatchBusy = true;
  try {
    await runFolderWatchPoll({
      fetchAll: () => Promise.all([api("/api/competitions"), api("/api/competition/importable")]),
      current: () => S.competitions || [],
      onChange: (competitions) => {
        S.competitions = competitions;
        const sel = $("#compSelect");
        if (sel) {
          sel.innerHTML = compSelectHtml(competitions, esc);
          if (S.dir && competitions.some((c) => c.dir === S.dir)) sel.value = S.dir;
        }
      },
      onImportable: (items) => renderImportBanner(items),
    });
  } catch { /* 服务暂不可用：下一轮再试 */ }
  folderWatchBusy = false;
}

function startFolderWatch() {
  pollFolderWatch();
  setInterval(pollFolderWatch, FOLDER_WATCH_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pollFolderWatch(); });
  window.addEventListener("focus", () => pollFolderWatch());
}

async function boot() {
  // theme-init.js 的启动看门狗据此判定「模块已跑起来」——必须排在第一个 await 之前
  document.documentElement.dataset.wbBooted = "1";
  try { sessionStorage.removeItem("wb.bootRetryAt"); } catch { /* 隐私模式下不可用 */ }
  const catalog = await api("/api/competitions");
  const competitions = catalog.competitions || [];
  S.competitions = competitions;
  const sel = $("#compSelect");
  sel.innerHTML = compSelectHtml(competitions, esc);
  // R203：左下角版本号（来自 /api/about，与服务端一致）
  // R215：只要版本号就用轻量接口——完整的那份带着整份更新日志（约 130 KB），打开「关于」时才需要
  const aboutBtn = document.getElementById("footAbout");
  if (aboutBtn) aboutBtn.onclick = () => showAboutModal();
  api("/api/about?lite=1").then((d) => {
    const el = document.getElementById("footVersion");
    if (el && d.version) el.textContent = d.version;
  }).catch(() => {});

  const saved = localStorage.getItem("wb.dir");
  const savedExists = saved && competitions.some((c) => c.dir === saved);
  if (saved && !savedExists) localStorage.removeItem("wb.dir");   // 记住的比赛已删除/改名：清掉陈值
  const apiDefault = catalog.default && competitions.some((c) => c.dir === catalog.default)
    ? catalog.default : "";
  const configuredDefault = competitions.find((c) => c.configured)?.dir || "";
  const initial = savedExists ? saved : (apiDefault || configuredDefault || competitions[0]?.dir || "");
  if (initial) sel.value = initial;
  sel.onchange = async () => {
    if (sel.value === "__new__") { openNewCompModal(); sel.value = S.dir || competitions[0]?.dir || ""; return; }
    const dir = sel.value;
    S.dir = dir;
    localStorage.setItem("wb.dir", S.dir);
    S.slug = null; S.caseData = null; S.caseDir = null;
    await loadCompetition();
    if (dir !== S.dir) return;
    renderCurrent();
    $("#main").scrollTop = 0;
    stopEventStream(); startEventStream();   // R169：换比赛重订事件流（URL 绑定 dir）
  };
  S.dir = sel.value || null;
  await loadCompetition();
  startEventStream();   // R169：恢复事件总线（R157 重构遗失，全视图实时联动失效）
  // R170：topbar 常驻共享状态芯片 + R177 左下角常驻地址（多网卡切换后同步）
  const chip = $("#shareChip");
  const addrBtn = document.getElementById("shareAddr");
  const refreshShareUi = async () => {
    let info = null;
    try { info = await api("/api/agent-gw/join-info"); } catch { info = null; }
    const denied = !info || info._guestDenied;   // 非管理员：拿不到入网码，但共享状态仍可展示
    if (denied) {
      // 共享状态不是秘密（零认证的 hello 也拿得到）；队员浏览器只显示「共享中 / 仅本机」
      try { info = Object.assign({}, info, await api("/api/agent-gw/hello")); } catch { /* 保留原值 */ }
    }
    if (chip) {
      if (!info) chip.style.display = "none";
      else {
        chip.style.display = "";
        chip.textContent = info.exposed ? "共享中" : "仅本机";
        chip.classList.toggle("on", !!info.exposed);
        chip.title = info.exposed
          ? `局域网共享中：${info.base_url}（点击查看共享面板）`
          : "当前仅本机可访问——点击去 AI 看板开启共享";
      }
    }
    // R177：左下角地址常驻——共享开启显示当前选定地址（点击复制；网卡在面板切换）
    if (addrBtn) {
      if (info && info.exposed) {
        addrBtn.hidden = false;
        addrBtn.innerHTML = `<span>${esc(info.base_url)}</span>`;
        addrBtn.title = `共享地址 ${info.base_url}——点击复制；切换网卡去 AI 看板共享面板`;
        addrBtn.onclick = () => copyText(info.base_url, "共享地址已复制 ✓");
      } else {
        addrBtn.hidden = true;
      }
    }
  };
  if (chip) {
    chip.onclick = () => {
      setTab("board2");
      $("#b2Subtabs [data-b2='join']")?.click();
      const p = document.getElementById("gwShare");
      if (p) p.scrollIntoView({ behavior: "smooth", block: "center" });
    };
  }
  refreshShareUi();
  window.addEventListener("wb-share-changed", refreshShareUi);
  startFolderWatch();   // 文件夹导入提示 + 目录监听（比赛/ 下尚未导入的「分类/题目」目录树）

  $$("#tabs button").forEach((b) => b.onclick = () => setTab(b.dataset.tab));
  // R157：折叠状态与可用性标签同步（图标方向由 CSS 控制，不再改写文本节点）
  const collapseBtn = $("#collapseBtn");
  const syncCollapseLabel = (collapsed) => {
    const label = window.matchMedia("(max-width: 1023px)").matches ? "关闭导航菜单" : (collapsed ? "展开侧边栏" : "折叠侧边栏");
    collapseBtn.setAttribute("aria-label", label);
    collapseBtn.title = label;
  };
  if (localStorage.getItem("wb.collapsed") === "1") $("#sidebar").classList.add("collapsed");
  syncCollapseLabel($("#sidebar").classList.contains("collapsed"));
  collapseBtn.onclick = () => {
    if (window.matchMedia("(max-width: 1023px)").matches) { closeDrawer(); return; }
    const collapsed = $("#sidebar").classList.toggle("collapsed");
    localStorage.setItem("wb.collapsed", collapsed ? "1" : "0");
    syncCollapseLabel(collapsed);
  };
  // R156：移动端抽屉——汉堡开合 / 遮罩或 Escape 关闭 / 抽屉内点导航即收起
  const burger = $("#hamburgerBtn");
  const drawerMedia = window.matchMedia("(max-width: 1023px)");
  const syncDrawer = () => {
    const open = drawerMedia.matches && document.body.classList.contains("drawer-open");
    $("#sidebar").inert = drawerMedia.matches && !open;
    $("#mainwrap").inert = open;
    burger?.setAttribute("aria-expanded", String(open));
    syncCollapseLabel($("#sidebar").classList.contains("collapsed"));
  };
  const closeDrawer = () => {
    const wasOpen = document.body.classList.contains("drawer-open");
    document.body.classList.remove("drawer-open"); syncDrawer();
    if (wasOpen && drawerMedia.matches) burger?.focus();
  };
  if (burger) burger.onclick = () => {
    document.body.classList.add("drawer-open"); syncDrawer();
    collapseBtn.focus();
  };
  drawerMedia.addEventListener("change", closeDrawer);
  syncDrawer();
  const sbOverlay = $("#sbOverlay");
  if (sbOverlay) sbOverlay.onclick = closeDrawer;
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDrawer();
    if (e.key !== "Tab" || !document.body.classList.contains("drawer-open")) return;
    const focusable = $$("#sidebar button:not([hidden]):not([disabled])").filter((el) => el.getClientRects().length);
    const first = focusable[0], last = focusable[focusable.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
    if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
  });
  $("#sidebar").addEventListener("click", (e) => {
    if (e.target.closest("#collapseBtn")) return;
    if (document.body.classList.contains("drawer-open")) closeDrawer();
  });
  const helpBtn = $("#helpBtn");
  if (helpBtn) helpBtn.onclick = () => showHelp();
  // ?tab= 深链接优先（可分享 / 自动化验证），否则回到上次页面
  const urlTab = new URLSearchParams(location.search).get("tab");
  const knownTabs = $$("#tabs button").map((b) => b.dataset.tab);
  setTab(knownTabs.includes(urlTab) ? urlTab : (localStorage.getItem("wb.tab") || "board"));
  setInterval(pollTick, 3000);
  setInterval(watchSubmissions, 3000);
}

export async function loadCompetition() {
  if (!S.dir) { S.comp = null; return; }
  const dir = S.dir;
  const comp = await api("/api/competition?dir=" + encodeURIComponent(dir));
  if (dir !== S.dir) return;
  S.comp = comp;
  S.syncAt = new Date();
  // R23 audit: trusted（客户端时钟，非平台数据）
  $("#syncInfo").innerHTML = `<span class="live-dot"></span>已同步 ${S.syncAt.toLocaleTimeString()}`;
  updateTitle();
  updateCatSubnav();
}

export async function loadCase(slug, quiet = false) {
  const dir = S.dir;
  const ch = S.comp.challenges.find((c) => c.slug === slug);
  if (!ch) return;
  S.slug = slug;
  S.caseDir = (ch.case_dir || "cases/" + slug);
  try {
    const data = await api(`/api/case?dir=${encodeURIComponent(dir)}&case_dir=${encodeURIComponent(S.caseDir)}`);
    if (dir === S.dir && slug === S.slug) S.caseData = data;
  } catch (e) {
    if (dir !== S.dir || slug !== S.slug) return;
    S.caseData = null;
    if (!quiet) toast("case.json 不存在（尚未初始化该 case）", true);
  }
}

export async function refreshCase() {
  if (S.slug) await loadCase(S.slug);
}

/* 提交动态监听：任何页面下，真实提交（--live）发生即弹提示（抢一血反馈） */
async function watchSubmissions() {
  if (!S.dir || document.visibilityState !== "visible") return;
  try {
    const r = await api(`/api/submissions?dir=${encodeURIComponent(S.dir)}` +
                        `&after=${S.subSeen ?? -1}`);
    if (S.subSeen === null || S.subSeen === undefined) { S.subSeen = r.total; return; }
    const fresh = r.entries.filter((e) => !e.dry_run);
    if (!fresh.length) return;
    S.subSeen = r.total;
    const ok = fresh.filter((e) => e.outcome === "accepted");
    const wrong = fresh.filter((e) => e.outcome !== "accepted");
    if (ok.length) {
      const first = ok[ok.length - 1];
      toast(`🎉 ${first.challenge_slug} 已被接受！` +
            (fresh.length > 1 ? `（本时段 ${fresh.length} 条提交动态）` : ""), false);
    } else {
      const last = wrong[wrong.length - 1];
      toast(`📣 提交动态：${last.challenge_slug} → ${last.outcome}` +
            (fresh.length > 1 ? `（${fresh.length} 条）` : ""), true);
    }
    await loadCompetition();
    S.preserveForms = true;
    renderCurrent();
  } catch { /* 静默 */ }
}

let polling = false;
/* case.json 中会变化的部分做指纹，避免 _tree 等大字段抖动触发无意义重渲染 */
function caseFp() {
  const k = S.caseData;
  return JSON.stringify([k?.status, k?.updated_at,
    k?.hypotheses?.length, k?.attempts?.length,
    k?.candidates?.length, k?.evidence?.length]);
}
/* 用户正在详情区输入时不轮询重渲染，避免焦点/输入被打断（配合表单快照双保险） */
function userTypingInDetail() {
  const ae = document.activeElement, body = $("#detailBody");
  return !!(ae && body && body.contains(ae) &&
    /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName));
}
async function pollTick() {
  if (polling || document.visibilityState !== "visible" || !S.comp) return;
  const tab = localStorage.getItem("wb.tab") || "board";
  if (!["board", "timeline", "detail", "leaderboard"].includes(tab)) return;
  if (tab === "detail" && userTypingInDetail()) return;
  polling = true;
  try {
    const before = JSON.stringify(S.comp.challenges) + JSON.stringify(S.comp.events) + caseFp();
    await loadCompetition();
    if (tab === "detail" && S.slug) await loadCase(S.slug, true);
    const after = JSON.stringify(S.comp.challenges) + JSON.stringify(S.comp.events) + caseFp();
    if (before !== after) { S.preserveForms = true; renderCurrent(); }
    // 排行榜视图：SSE 缺席时降级为轮询刷新（3s 已足够，避免抖动）
    if (tab === "leaderboard") renderCurrent();
  } catch (e) { /* 服务器暂不可达时静默 */ }
  polling = false;
}

/* 动作完成后的提示语。R214：此前 toast 直接显示动作名（「case.hypothesis ✓」），那是内部标识符。 */
const ACTION_LABELS = {
  "case.status": "状态已更新", "case.triage": "分诊完成", "case.scan_flags": "flag 扫描完成",
  "case.hypothesis": "假设已登记", "case.finding": "证据已登记", "case.attempt": "尝试已登记",
  "case.candidate": "候选状态已更新", "case.candidate_add": "候选已登记", "case.validate": "校验完成",
  "case.writeup": "WP 草稿已生成", "case.summary": "总结已生成", "case.init": "case 已初始化",
  "case.set_grade": "难度已更新", "challenge.register": "题目已注册",
  "competition.event": "事件已追加", "competition.prioritize": "优先级已重算",
  "competition.dashboard": "看板已重新生成", "competition.report": "复盘报告已导出",
  "competition.set_mode": "训练模式已切换", "competition.set_scoring": "评分已保存",
  "competition.add_team": "训练小组已添加", "competition.set_docs": "文档路径已保存",
  "competition.update_challenge": "题目已更新", "competition.remove_challenge": "题目已移除",
  "competition.export": "交付包已导出", "competition.inbox_import": "附件已导入",
  "competition.inbox_prepare": "inbox/ 已建好", "competition.sync": "已登记为题目",
  "docs.write": "文档已写入", "achievement.check": "成就已检查",
};

export async function doAction(action, params, opts = {}) {
  busy(true);
  let res;
  try { res = await post(action, { dir: S.dir, ...params }); }
  finally { busy(false); }
  if (res.ok) {
    if (!opts.quiet) toast(`${ACTION_LABELS[action] || action + " 完成"} ✓`);
    if (!opts.noReload) { await loadCompetition(); if (S.slug) await refreshCase(); }
    renderCurrent();
    if (opts.showOutput !== false) S.result = res;
  } else {
    // R215：失败提示也用人话（此前成功是「假设已登记 ✓」、失败却是「case.hypothesis 失败：…」）
    toast(`${ACTION_LABELS[action] || action} 失败：${res.error || "exit=" + res.exit}`, true);
    S.result = res;
  }
  return res;
}

/* R215：表格一律包进一层可横向滚动的容器。窄屏上表格不再把整个页面撑宽——连接监控在 390 宽下主体
   横向溢出 296px，右边几列要拖着整页左右滑才看得到；现在只有表格自己那一块横向滚动。
   各视图是用 innerHTML 整段重绘的，所以盯着 #main 的变动，新出现的表格顺手包上。 */
function wrapTables(scope) {
  scope.querySelectorAll("table").forEach((t) => {
    if (t.closest(".table-wrap")) return;
    const cols = (t.tHead?.rows[0]?.cells.length) || (t.rows[0]?.cells.length) || 0;
    const wrap = document.createElement("div");
    wrap.className = cols >= 5 ? "table-wrap table-wide" : "table-wrap";
    t.before(wrap);
    wrap.append(t);
  });
}
new window.MutationObserver((muts) => {
  for (const m of muts) {
    m.addedNodes.forEach((n) => {
      if (n.nodeType !== 1) return;
      wrapTables(n.matches("table") ? n.parentElement : n);
    });
  }
}).observe($("#main"), { childList: true, subtree: true });

/* R215：浏览器标签页标题跟着当前页面和比赛走——开了好几个工作台标签页时分得清哪个是哪个 */
function updateTitle() {
  const page = $("#currentPage")?.textContent || "工作台";
  document.title = S.dir ? `${page} · ${S.dir} — CTF Workbench` : `${page} — CTF Workbench`;
}

/* ---------------- 快捷键与帮助 ---------------- */
document.addEventListener("keydown", (e) => {
  if (e.altKey && e.key >= "1" && e.key <= "9") {
    const btn = $$("#tabs button")[parseInt(e.key, 10) - 1];
    if (btn) { e.preventDefault(); setTab(btn.dataset.tab); }
  } else if (e.key === "?" || (e.key === "/" && e.shiftKey)) {
    const tag = document.activeElement?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    e.preventDefault(); showHelp();
  }
});

function showHelp() {
  openModal(`
    <h3 id="modalTitle">⌨️ 快捷键与协作</h3>
    <table style="margin:10px 0">
      <tr><td><kbd>Alt</kbd>+<kbd>1..9</kbd></td><td>切换左侧页面</td></tr>
      <tr><td><kbd>?</kbd></td><td>本帮助</td></tr>
      <tr><td><kbd>Esc</kbd></td><td>关闭弹窗</td></tr>
      <tr><td>侧边栏 «</td><td>折叠/展开导航</td></tr>
    </table>
    <h3>🤖 Agent 协作端点</h3>
    <div class="help-api" id="helpApi">加载 /api/help …</div>
    <div class="row" style="margin-top:10px">
      <button id="helpClose" class="primary">关闭</button>
    </div>`);
  $("#helpClose").onclick = closeModal;
  // 分组列表而不是截断的原始 JSON：此前只显示前 2200 字符，写操作那一组根本看不到
  api("/api/help").then((h) => {
    const GROUPS = [["auth", "🔑 会话"], ["read", "📖 只读（免登录）"], ["write", "✍ 写操作（会话 / agent key）"]];
    const row = ([k, v]) => `<div class="help-row"><code>${esc(k)}</code><span>${esc(v)}</span></div>`;
    $("#helpApi").innerHTML =
      `<p class="muted" style="margin:0 0 6px">${esc(h.description || "")}</p>`
      + GROUPS.filter(([g]) => h[g] && Object.keys(h[g]).length)
        .map(([g, title]) => `<h4>${title}</h4>${Object.entries(h[g]).map(row).join("")}`).join("")
      + `<p class="muted" style="margin:8px 0 0">${esc(h.agent_workflow || "")}</p>`;
  }).catch((e) => { $("#helpApi").textContent = e.message; });
}

/* ---------------- 启动 ---------------- */
// R57-G4：全局错误捕获——未处理的 Promise 拒绝与脚本错误统一 toast（限频去重）
(() => {
  const seen = new Map();
  const show = (msg) => {
    const now = Date.now();
    const last = seen.get(msg) || 0;
    if (now - last < 5000) return;  // 同一错误 5s 内只报一次
    seen.set(msg, now);
    if (seen.size > 50) seen.clear();
    toast("未处理异常：" + msg, true);
  };
  window.addEventListener("unhandledrejection", (e) => {
    show(String(e.reason && e.reason.message || e.reason || "unknown").slice(0, 120));
  });
  window.addEventListener("error", (e) => {
    if (e.message) show(e.message.slice(0, 120));
  });
})();

boot().catch((e) => {
  document.body.insertAdjacentHTML("beforeend",
    `<div class="panel" style="margin:20px;color:var(--red)">初始化失败：${esc(e.message)}（server.py 未启动？）</div>`);
});
