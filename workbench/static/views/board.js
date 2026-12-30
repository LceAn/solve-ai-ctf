/* Competition overview: summary, composable filters and keyboard-accessible cards. */
import { S } from "../state.js";
import { $, esc, toast } from "../ui.js";
import { api, apiFetch, authHeaders, post } from "../api.js";
import { adoptCompetition, loadCase, loadCompetition, openNewCompModal, setTab } from "../app.js";
import { categoryOf, categoriesOf, challengeStatus, isDone, boardSummary, filterChallenges, boardSections } from "./board-model.js";
import { difficultyLabel } from "../events.js";

export const CAT_COLORS = { crypto: "#8b79c9", pwn: "#d86e7b", web: "#c48740", reverse: "#b79c48",
  forensics: "#329c97", misc: "#7e9c61" };
export const catColor = (cat) => CAT_COLORS[String(cat || "").toLowerCase()] || "#698eb8";
export const STATUS_LABELS = {
  new: "待开始", triaged: "已分诊", in_progress: "进行中", candidate_found: "有候选",
  solved: "已解出", submitted: "已提交", closed: "已关闭", blocked: "已阻塞",
  abandoned: "已放弃", invalid: "无效", no_case: "未建 case",
};
export const statusLabel = (status) => STATUS_LABELS[String(status || "")] || String(status || "未知");
export const statusColor = (status) => ({
  solved: "var(--green)", submitted: "var(--purple)", closed: "var(--teal)", candidate_found: "var(--orange)",
  in_progress: "var(--yellow)", blocked: "var(--red)", triaged: "var(--accent)",
}[status] || "var(--muted)");

let runningBySlug = new Map();
let envRunning = new Set();
let runningFetched = 0;
let runningDir = null;
let runningRequest = 0;
let boardRequest = 0;
let lastOpened = null;
let boardRefreshTimer = null;
window.addEventListener("wb-event", (ev) => {
  if (!["challenges_new", "status_changed", "case_initialized"].includes(ev.detail?.kind)) return;
  runningFetched = 0;
  if (document.body.dataset.tab !== "board") return;
  clearTimeout(boardRefreshTimer);
  boardRefreshTimer = setTimeout(async () => {
    try { await (await import("../app.js")).loadCompetition(); } catch { /* Keep the last received view. */ }
    if (document.body.dataset.tab === "board") renderBoard();
  }, 300);
});

function lastActivity() {
  const evs = S.comp?.events || [];
  if (!evs.length) return "暂无活动";
  const ts = new Date(evs[evs.length - 1].time).getTime();
  if (isNaN(ts)) return "暂无活动";
  const m = Math.max(0, Math.floor((Date.now() - ts) / 60000));
  if (m < 1) return "刚刚";
  if (m < 60) return m + " 分钟前";
  const h = Math.floor(m / 60);
  return h < 24 ? h + " 小时前" : Math.floor(h / 24) + " 天前";
}

const statuses = [["all", "全部状态"], ["open", "待处理"], ["active", "推进中"], ["done", "已完成"], ...Object.entries(STATUS_LABELS)];
const sorts = [["open", "待处理优先"], ["points", "分值从高到低"], ["category", "题型顺序"]];
const legacyDir = localStorage.getItem("wb.dir");
let filterDir = null;
const filterKey = (dir) => "wb.boardFilters:" + dir;

function saveFilters() {
  const { boardQuery: query, boardStatus: status, boardCategory: category } = S;
  localStorage.setItem(filterKey(filterDir), JSON.stringify({ query, status, category }));
}

function restoreFilters(dir) {
  if (filterDir === dir) return;
  filterDir = dir;
  let saved;
  try { saved = JSON.parse(localStorage.getItem(filterKey(dir))); } catch { /* Ignore malformed preferences. */ }
  // Older versions shared one set of filters. Only the last competition inherits them.
  if (!saved && (!legacyDir || legacyDir === dir)) {
    saved = { query: localStorage.getItem("wb.boardQuery"), status: localStorage.getItem("wb.boardStatus"),
      category: localStorage.getItem("wb.boardCategory") };
    ["wb.boardQuery", "wb.boardStatus", "wb.boardCategory"].forEach((key) => localStorage.removeItem(key));
  }
  S.boardQuery = typeof saved?.query === "string" ? saved.query : "";
  S.boardStatus = statuses.some(([id]) => id === saved?.status) ? saved.status : "all";
  S.boardCategory = typeof saved?.category === "string" ? saved.category : "all";
  if (!sorts.some(([id]) => id === S.boardSort)) S.boardSort = "open";
  saveFilters();
}

function clearFilters(status = "all") {
  S.boardQuery = ""; S.boardStatus = status; S.boardCategory = "all";
  $("#boardQuery").value = "";
  $("#boardStatus").value = status;
  saveFilters(); renderCards();
  $(".category-options").scrollLeft = 0;
  $(status === "all" ? "#boardQuery" : "#boardStatus").focus({ preventScroll: true });
}

function renderFilters() {
  const cats = categoriesOf(S.comp?.challenges || []);
  if (S.boardCategory !== "all" && !cats.includes(S.boardCategory)) {
    S.boardCategory = "all"; saveFilters();
  }
  const tools = $("#boardTools");
  // Keep the search input and the IME session alive during event and polling updates.
  if (!$("#boardQuery")) {
    const options = (items) => items.map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
    tools.innerHTML = `
      <div class="board-search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/></svg>
        <input id="boardQuery" type="search" placeholder="搜索题名、描述或关键词…" aria-label="搜索题名、描述、slug 或类别">
      </div>
      <select id="boardStatus" aria-label="按状态筛选">${options(statuses)}</select>
      <select id="boardSort" aria-label="题目排序">${options(sorts)}</select>
      <label class="group-switch"><input id="boardGrouped" type="checkbox"> 按题型分组</label>
      <div class="layout-switch" role="group" aria-label="题目视图">
        <button type="button" data-layout="cards" title="卡片视图" aria-label="卡片视图"><svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2" y="2" width="6" height="6" rx="1"/><rect x="12" y="2" width="6" height="6" rx="1"/><rect x="2" y="12" width="6" height="6" rx="1"/><rect x="12" y="12" width="6" height="6" rx="1"/></svg></button>
        <button type="button" data-layout="list" title="紧凑列表" aria-label="紧凑列表"><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M2 4h1m4 0h11M2 10h1m4 0h11M2 16h1m4 0h11"/></svg></button>
      </div>`;
    $("#boardQuery").oninput = (e) => { S.boardQuery = e.target.value; saveFilters(); renderCards(); };
    $("#boardStatus").onchange = (e) => { S.boardStatus = e.target.value; saveFilters(); renderCards(); };
    $("#boardSort").onchange = (e) => {
      S.boardSort = e.target.value; localStorage.setItem("wb.boardSort", S.boardSort); renderCards();
    };
    $("#boardGrouped").onchange = (e) => {
      S.boardGrouped = e.target.checked; localStorage.setItem("wb.boardGrouped", S.boardGrouped ? "1" : "0"); renderCards();
    };
    tools.querySelectorAll("[data-layout]").forEach((b) => b.onclick = () => {
      S.boardLayout = b.dataset.layout;
      localStorage.setItem("wb.boardLayout", S.boardLayout);
      applyLayout();
    });
  }
  if ($("#boardQuery").value !== S.boardQuery) $("#boardQuery").value = S.boardQuery;
  $("#boardStatus").value = S.boardStatus;
  $("#boardSort").value = S.boardSort;
  $("#boardGrouped").checked = S.boardGrouped;
  applyLayout();

  const bar = $("#boardCategories");
  const signature = JSON.stringify([filterDir, ...cats]);
  if (bar.dataset.categories === signature && $("#boardClear")) return;
  bar.dataset.categories = signature;
  bar.innerHTML = `<div class="category-options">${["all", ...cats].map((cat) =>
    `<button type="button" data-board-category="${esc(cat)}" class="category-filter">
      ${cat === "all" ? "全部题型" : `<i style="--cat:${catColor(cat)}" aria-hidden="true"></i>${esc(cat.toUpperCase())}`}
      <span></span></button>`).join("")}</div>
    <div class="filter-result"><button id="boardClear" type="button" hidden>重置筛选</button>
    <span class="board-filter-count muted" aria-live="polite"></span></div>`;
  $("#boardClear").onclick = () => clearFilters();
  bar.onclick = (e) => {
    const button = e.target.closest("[data-board-category]");
    if (!button) return;
    S.boardCategory = button.dataset.boardCategory;
    saveFilters(); renderCards();
  };
}

function applyLayout() {
  $("#boardGrid").classList.toggle("board-list", S.boardLayout === "list");
  $("#boardTools").querySelectorAll("[data-layout]").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.layout === S.boardLayout)));
}

function challengeCard(c) {
  const st = challengeStatus(c);
  const displaySt = c.case?.exists ? st : "no_case";
  const cands = c.case?.candidates || [];
  const valid = cands.filter((x) => ["validated", "submitted", "accepted"].includes(x.status)).length;
  const cat = categoryOf(c);
  return `<button type="button" class="ch-card ${isDone(c) ? "is-solved" : ""}" aria-label="打开 ${esc(c.name)}，${esc(statusLabel(displaySt))}，${esc(c.points ?? '未知')} 分" data-slug="${esc(c.slug)}" style="--cat:${catColor(cat)}">
    <span class="card-topline"><span class="card-category">${esc(cat.toUpperCase())}</span><span class="pts">${esc(c.points ?? "?")} <small>分</small></span></span>
    <span class="name">${esc(c.name)}</span>
    <span class="card-statusline"><span class="badge" style="--b-c:${statusColor(st)}"><span class="status-dot" aria-hidden="true"></span>${esc(statusLabel(displaySt))}</span>
      <span class="env-label" hidden>容器运行中</span>
      ${c.difficulty ? `<span class="difficulty">${esc(difficultyLabel(c.difficulty))}</span>` : ""}
      <span class="running-label" hidden>求解器运行中</span></span>
    <span class="desc ${c.description ? "" : "no-description"}">${esc(c.description || "暂无题面描述，进入工作区查看附件与线索。")}</span>
    <span class="card-footer"><span>假设 <b>${c.case?.hypotheses ?? 0}</b></span><span>尝试 <b>${c.case?.attempts ?? 0}</b></span>
      <span title="${valid} 个已验证、已提交或已接受的候选">候选 <b>${cands.length}</b>${valid ? '<i class="candidate-check" aria-label="含有效候选">✓</i>' : ""}</span>
      ${c.case?.participants ? `<span>${c.case.participants} 人</span>` : ""}<span class="card-arrow" aria-hidden="true">↗</span></span>
  </button>`;
}

// Update only the indicators when background requests finish, avoiding a layout reset.
function updateRuntimeLabels() {
  for (const card of $("#boardGrid").querySelectorAll(".ch-card")) {
    const slug = card.dataset.slug;
    card.querySelector(".env-label").hidden = !envRunning.has(slug);
    const label = card.querySelector(".running-label");
    const tasks = runningBySlug.get(slug) || [];
    label.hidden = !tasks.length;
    label.title = tasks.map((t) => t.id + " " + (t.agent || "solver")).join(" · ");
  }
}

function focusChallenge(slug) {
  const card = Array.from($("#boardGrid").querySelectorAll(".ch-card")).find((b) => b.dataset.slug === slug);
  card?.focus({ preventScroll: true });
  return card;
}

export function returnToChallenge() {
  if (!lastOpened || lastOpened.dir !== S.dir) return;
  const { slug, scroll } = lastOpened;
  lastOpened = null;
  const card = focusChallenge(slug);
  if (!card) return;
  $("#main").scrollTop = scroll;
  card.scrollIntoView({ block: "nearest" });
}

function renderCards() {
  const chs = S.comp?.challenges || [];
  const matches = filterChallenges(chs, { query: S.boardQuery, status: S.boardStatus });
  const counts = new Map();
  for (const c of matches) counts.set(categoryOf(c), (counts.get(categoryOf(c)) || 0) + 1);
  const visible = S.boardCategory === "all" ? matches : matches.filter((c) => categoryOf(c) === S.boardCategory);
  const grid = $("#boardGrid");
  const focusedSlug = grid.contains(document.activeElement) && document.activeElement.dataset.slug;
  $(".board-filter-count").textContent = `显示 ${visible.length} / ${chs.length} 题`;
  $("#boardClear").hidden = !S.boardQuery && S.boardStatus === "all" && S.boardCategory === "all";
  $("#boardCategories").querySelectorAll("[data-board-category]").forEach((b) => {
    const cat = b.dataset.boardCategory, on = cat === S.boardCategory;
    b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on));
    b.querySelector("span").textContent = cat === "all" ? matches.length : counts.get(cat) || 0;
  });
  $("#boardStats").querySelectorAll("[data-quick]").forEach((b) => {
    b.setAttribute("aria-pressed", String(S.boardStatus === b.dataset.quick && !S.boardQuery && S.boardCategory === "all"));
  });
  grid.innerHTML = boardSections(visible, S.boardSort, S.boardGrouped).map(([cat, members]) => {
    return (S.boardGrouped ? `<div class="cat-head"><span class="chip" style="--cat:${catColor(cat)}">${esc(cat.toUpperCase())}</span>
      <span class="muted">${members.length} 题 · 已解 ${members.filter(isDone).length}</span><span class="category-rule"></span></div>` : "")
      + members.map(challengeCard).join("");
  }).join("") || emptyStateHtml(chs.length);
  updateRuntimeLabels();
  if (focusedSlug) focusChallenge(focusedSlug);
  if (!grid.dataset.bound) {
    grid.dataset.bound = "1";
    grid.addEventListener("click", async (e) => {
      if (e.target.closest("[data-board-empty-clear]")) { clearFilters(); return; }
      if (e.target.closest("[data-board-register]")) { setTab("ops"); return; }
      if (e.target.closest("[data-board-open-new]")) { openNewCompModal(); return; }
      const adopt = e.target.closest("[data-board-adopt]");
      if (adopt) { adopt.disabled = true; adoptCompetition(S.dir, S.comp?.name || S.dir); return; }
      const imp = e.target.closest("[data-board-folder-import]");
      if (imp) {
        imp.disabled = true; imp.textContent = "导入中…";
        let r;
        try {
          r = await apiFetch("/api/competition/scan-folder", {
            method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
            body: JSON.stringify({ name: S.dir }),
          }).then((x) => x.json());
        } catch (err) { r = { ok: false, error: String(err) }; }
        if (r.ok) { toast(`导入完成：注册 ${r.registered} 题 ✓`); location.reload(); }
        else { toast(`导入失败：${r.error || "未知错误"}`, true); imp.disabled = false; }
        return;
      }
      const card = e.target.closest(".ch-card");
      if (card && filterDir === S.dir) {
        const dir = S.dir, slug = card.dataset.slug, scroll = $("#main").scrollTop;
        await loadCase(slug);
        if (dir !== S.dir || slug !== S.slug || document.body.dataset.tab !== "board") return;
        lastOpened = { dir, slug, scroll };
        setTab("detail");
      }
    }); // Native buttons handle Enter and Space without duplicate key handlers.
  }
}

/* cases/ 下有 case.json、却没登记进 competition.json 的目录：不进任何题目的统计，
 * 此前在页面上完全看不出来（2026-12 实际出过：Agent 把占位词 challenge 当成 slug 建了 case）。 */
function orphanNoticeHtml(orphans) {
  if (!orphans.length) return "";
  return `<div class="board-notice" role="status"><span aria-hidden="true">⚠️</span>
    <span><b>${orphans.length}</b> 个 case 未登记，未计入统计
      <span class="mono">${orphans.map(esc).join("、")}</span></span>
    <button type="button" class="small" id="boardSync"
      title="把它们登记为题目。如果只是废弃的目录，直接删掉 比赛/${esc(S.dir || "")}/cases/ 下的对应目录即可">登记为题目</button></div>`;
}

/* 空态：未初始化的目录给出三种开局方式，而不是一句「已就绪」把人晾在那里 */
function emptyStateHtml(hasChallenges) {
  if (hasChallenges) {
    return `<div class="empty board-empty"><div class="empty-symbol" aria-hidden="true">⌕</div>
      <strong>没有匹配的题目</strong>
      <div class="muted">调整关键词、题型或状态，继续寻找下一道题。</div>
      <button type="button" class="small" data-board-empty-clear>重置筛选</button></div>`;
  }
  if (!S.comp?.configured) {
    const dir = S.dir || "";
    const setup = S.comp?.setup || {};
    const n = setup.pending_import || 0;
    const orphans = setup.orphan_cases || 0;
    return `<div class="empty board-empty"><div class="empty-symbol" aria-hidden="true">🗂️</div>
      <strong>这场比赛还没有初始化</strong>
      <div class="muted">比赛/${esc(dir)}/ 下还没有 competition.json。选一种开局方式：</div>
      <div class="row" style="justify-content:center;flex-wrap:wrap;gap:8px">
        ${n ? `<button type="button" class="primary" data-board-folder-import>📁 导入文件夹里的 ${n} 道题</button>` : ""}
        <button type="button" data-board-open-new>📁 新建 / 导入…</button>
        ${orphans ? `<button type="button" data-board-adopt>纳入已有的 ${orphans} 个 case</button>` : ""}
        <button type="button" data-board-adopt>初始化为空比赛</button>
      </div>
      <div class="muted" style="margin-top:8px">目录结构：比赛/${esc(dir)}/&lt;分类&gt;/&lt;题目&gt;/
        （分类如 crypto / web / reverse / misc…）；或把附件放进 比赛/${esc(dir)}/inbox/ 后到「比赛管理」导入</div>
    </div>`;
  }
  return `<div class="empty board-empty"><div class="empty-symbol" aria-hidden="true">+</div>
    <strong>比赛工作区已就绪</strong>
    <div class="muted">还没有题目。新建 比赛/${esc(S.dir || "")}/&lt;分类&gt;/&lt;题目&gt;/ 目录后刷新即可一键导入，
      或到比赛管理注册 / 从平台抓题。</div>
    <div class="row" style="justify-content:center;gap:8px">
      <button type="button" class="small primary" data-board-open-new>📁 新建 / 导入…</button>
      <button type="button" class="small" data-board-register>去比赛管理</button></div></div>`;
}

function quickMetric(key, label, count, hint, icon) {
  return `<button class="summary-metric" data-quick="${key}" type="button" aria-label="筛选${label}的 ${count} 道题">
    <span class="metric-label"><svg viewBox="0 0 24 24" aria-hidden="true">${icon}</svg>${label}<span aria-hidden="true">↗</span></span>
    <span class="metric-value">${count}<small>题</small></span><span class="metric-note">${hint}</span></button>`;
}

export function renderBoard() {
  const dir = S.dir, request = ++boardRequest;
  const el = $("#boardStats");
  if (!S.comp) {
    el.innerHTML = "<div class='empty-state'><b>还没有可用的比赛</b><p>使用顶部比赛选择器创建一个工作区。</p></div>";
    ["#boardTools", "#boardCategories", "#boardGrid"].forEach((id) => $(id).innerHTML = "");
    return;
  }
  if (dir !== S.comp.dir) return;
  if (dir !== runningDir) {
    runningFetched = 0; runningBySlug = new Map(); envRunning = new Set();
    runningDir = dir;
  }
  restoreFilters(dir);
  const chs = S.comp.challenges || [];
  const stats = boardSummary(chs);
  const artifacts = (S.comp.artifacts || []).length + chs.reduce((n, c) => n + (c.case?.artifacts_count || 0), 0);
  const docs = (S.comp.docs || []).length + chs.reduce((n, c) => n + (c.case?.docs_count || 0), 0);
  const focused = el.contains(document.activeElement) && document.activeElement.dataset.quick;
  el.innerHTML = `<div class="overview-summary">
    <div class="summary-progress">
      <div class="progress-ring" role="progressbar" aria-label="解题完成度" aria-valuenow="${stats.percent}" aria-valuemin="0" aria-valuemax="100">
        <svg viewBox="0 0 84 84" aria-hidden="true"><circle cx="42" cy="42" r="37"/><circle cx="42" cy="42" r="37" pathLength="100" stroke-dasharray="${stats.percent} 100"/></svg>
        <span>${stats.percent}<small>%</small></span>
      </div>
      <div class="summary-numbers"><span class="metric-label" title="已解出、已提交和已关闭的题目">解题进度</span>
        <span class="metric-value">${stats.solved}<small>/ ${stats.total} 题</small></span>
        <span class="metric-note" title="按本地题目状态统计">已解分值 <b>${stats.solvedPoints}</b> / ${stats.points}</span>
      </div>
    </div>
    ${quickMetric("open", "待处理", stats.open, "含推进中和已阻塞", '<path d="M5 5h14a2 2 0 0 1 2 2v12H3V7a2 2 0 0 1 2-2ZM3 13h5l2 3h4l2-3h5"/>')}
    ${quickMetric("active", "推进中", stats.active, "进行中或已有候选", '<path d="M2 12h5l3-8 4 16 3-8h5"/>')}
    ${quickMetric("blocked", "已阻塞", stats.blocked, "需排查阻塞原因", '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 3v.1"/>')}
    </div><div class="overview-meta"><span>附件 <b>${artifacts}</b></span><span>文档 / WP <b>${docs}</b></span><span>首清 <b id="statFC">—</b></span><span class="last-activity">最近活动 · ${lastActivity()}</span></div>
    ${orphanNoticeHtml(S.comp.orphan_cases || [])}`;
  el.querySelectorAll("[data-quick]").forEach((b) => {
    if (b.dataset.quick === focused) b.focus({ preventScroll: true });
    b.onclick = () => clearFilters(b.getAttribute("aria-pressed") === "true" ? "all" : b.dataset.quick);
  });
  const syncBtn = $("#boardSync");
  if (syncBtn) syncBtn.onclick = async () => {
    syncBtn.disabled = true; syncBtn.textContent = "登记中…";
    let r;
    try { r = await post("competition.sync", { dir: S.dir }); }
    catch (e) { r = { ok: false, error: String(e) }; }
    if (r.ok) {
      toast(`已把 ${r.registered ?? 0} 个 case 登记为题目 ✓`);
      await loadCompetition(); renderBoard();
    } else { toast(r.error || "登记失败", true); syncBtn.disabled = false; syncBtn.textContent = "登记为题目"; }
  };
  $("#boardPipeline").onclick = () => setTab("pipeline");
  $("#boardCollab").onclick = () => setTab("board2");
  renderFilters(); renderCards();

  api(`/api/env/container?dir=${encodeURIComponent(dir)}`).then((r) => {
    if (request !== boardRequest || S.dir !== dir) return;
    envRunning = new Set(Object.entries(r.envs || {}).filter(([, v]) => v.running).map(([slug]) => slug));
    updateRuntimeLabels();
  }).catch(() => {
    if (request !== boardRequest || S.dir !== dir) return;
    envRunning.clear(); updateRuntimeLabels();
  });
  api(`/api/leaderboard?dir=${encodeURIComponent(dir)}&mode=individual`).then((r) => {
    if (request !== boardRequest || S.dir !== dir) return;
    const fc = $("#statFC");
    if (fc) fc.textContent = (r.progress?.by_operator || []).reduce((n, o) => n + (o.first_clears || 0), 0);
  }).catch(() => { /* Unknown is not the same as zero; retain the dash. */ });
  if (Date.now() - runningFetched > 10000) {
    runningFetched = Date.now();
    const taskRequest = ++runningRequest;
    api("/api/tasks?status=running").then((r) => {
      if (S.dir !== dir || taskRequest !== runningRequest) return;
      const nextRunning = new Map();
      for (const t of r.tasks || []) {
        if (!t.slug || t.dir !== dir) continue;
        if (!nextRunning.has(t.slug)) nextRunning.set(t.slug, []);
        nextRunning.get(t.slug).push(t);
      }
      runningBySlug = nextRunning;
      updateRuntimeLabels();
    }).catch(() => {
      if (S.dir !== dir || taskRequest !== runningRequest) return;
      runningFetched = 0; runningBySlug.clear(); updateRuntimeLabels();
    });
  }
}
