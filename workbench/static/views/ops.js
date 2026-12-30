/* ---------------- ⑧ 比赛动作 ---------------- */
import { S } from "../state.js";
import { $, $$, esc, fmtTime, toast } from "../ui.js";
import { authHeaders, api, post, apiFetch } from "../api.js";
import { TaskUI } from "./tasks.js";
import { doAction, loadCompetition, setTab } from "../app.js";

export const OPS_TABS = [
  ["agents", "🔌 开赛自动化"], ["register", "📝 注册题目"], ["scoring", "🎯 训练模式"],
  ["grades", "⭐ 难度分级"], ["opsrun", "🛠️ 运维操作"],
];

export function renderOps() {
  const tabsEl = $("#opsSubtabs"), body = $("#opsBody");
  if (!S.comp) { tabsEl.innerHTML = ""; body.innerHTML = "<p class='muted'>没有可用比赛。</p>"; return; }
  const plat = S.comp.config?.platform || {};
  S.otab = localStorage.getItem("wb.otab") || "agents";
  tabsEl.innerHTML = OPS_TABS.map(([id, label]) =>
    `<button data-t="${id}" class="${S.otab === id ? "on" : ""}">${label}</button>`).join("");
  $$("#opsSubtabs button").forEach((b) => b.onclick = () => {
    S.otab = b.dataset.t;
    localStorage.setItem("wb.otab", S.otab);
    renderOps();
  });
  ({ agents: opsAgents, register: opsRegister, scoring: opsScoring,
     grades: opsGrades, opsrun: opsRun }[S.otab] || opsAgents)(plat);
}

/* platform.status 是程序写进去的英文（platform_agent.py 只写 auto-configured），页面上改成人话 */
const PLAT_STATUS_LABEL = { "auto-configured": "已自动对接", unconfigured: "未对接" };

export function platRows(plat) {
  const archived = plat.migration?.status === "archived" || plat.submission_mode === "browser_ui";
  const platColor = archived ? "#fbbf24" : plat.status === "auto-configured" ? "#34d399"
    : plat.status && plat.status !== "unconfigured" ? "#fbbf24" : "#94a3b8";
  const rawStatus = plat.status || "unconfigured";
  const displayStatus = archived ? "需浏览器 UI 提交" : (PLAT_STATUS_LABEL[rawStatus] || rawStatus);
  return `
    <table>
      <tr><th>状态</th><td><span class="badge" style="--b-c:${platColor}">${esc(displayStatus)}</span></td></tr>
      <tr><th>平台基址</th><td class="wrap mono">${esc(plat.base_url || "未配置")}</td></tr>
      <tr><th>令牌环境变量</th><td class="mono">${esc(plat.auth?.value_env || "CTF_TOKEN")}</td></tr>
      <tr><th>已注册题目</th><td>${(S.comp.challenges || []).length} 题</td></tr>
      <tr><th>门户</th><td class="wrap mono">${esc(plat.portal?.login_url || "未填写")}</td></tr>
      ${archived ? `<tr><th>迁移平台</th><td class="wrap"><b>${esc(plat.migration?.name || "新平台")}</b>` +
        `${plat.migration?.base_url ? ` · <a href="${esc(plat.migration.base_url)}" target="_blank" rel="noreferrer">打开平台</a>` : ""}` +
        `<div class="muted" style="margin-top:4px">${esc(plat.migration?.note || "旧平台已归档，需先在浏览器 UI 完成提交，再记录脱敏回执。")}</div></td></tr>` : ""}
    </table>`;
}

/* R48-F2：本地文档路径设置（写入 competition.json docs_path，文档页只读浏览） */
export function bindDocsPath() {
  const wrap = document.getElementById("docsPathWrap");
  if (!wrap) return;
  const input = document.getElementById("docsPathInput");
  const save = document.getElementById("docsPathSave");
  const msg = document.getElementById("docsPathMsg");
  input.value = S.comp?.docs_path || "";
  save.onclick = async () => {
    const r = await post("competition.set_docs", { dir: S.dir, path: input.value.trim() });
    if (r.ok) { toast("文档路径已保存 ✓"); await loadCompetition(); msg.textContent = "✓ 已保存"; }
    else { msg.textContent = "✗ " + (r.error || "保存失败"); }
  };
}

export function bindAgentButtons() {
  const startAgent = (kind, label, extra) => async () => {
    const r = await apiFetch("/api/agent/start", { method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ dir: S.dir, kind, ...(extra || {}) }) }).then((x) => x.json()).catch((e) => ({ ok: false, error: String(e) }));
    if (r.ok) {
      toast(`${label} 已派发 ✓（任务 ${r.task.id}）· 进度见「运行任务」`);
      TaskUI.selected = r.task.id;
    } else toast(r.error || "派发失败", true);
  };
  const bp = $("#agentPlat"), bf = $("#agentFetch"), bb = $("#agentBuu");
  if (bp) bp.onclick = startAgent("platform", "平台对接代理");
  if (bf) bf.onclick = () => startAgent("fetch", "抓题代理", {
    limit: parseInt($("#fetchLimit")?.value, 10) || 0,
    categories: $("#fetchCats")?.value.trim() || "" })();
  if (bb) bb.onclick = () => {
    const preset = $("#presetSel")?.value || "buuctf";
    startAgent("buuctf", `预设 ${preset} 对接`, { preset })();
  };
  api("/api/presets").then((r) => {
    const sel = $("#presetSel");
    if (!sel || !r.presets?.length) return;
    sel.innerHTML = r.presets.map((x) =>
      `<option value="${esc(x.name)}">${esc(x.name)}${x.base_url ? " · " + esc(x.base_url.replace("https://", "")) : ""}</option>`).join("");
  }).catch(() => {});
}

/* ---- 子页签 1：开赛自动化 ---- */
export function opsAgents(plat) {
  const body = $("#opsBody");
  const archived = plat.migration?.status === "archived" || plat.submission_mode === "browser_ui";
  body.innerHTML = `
    ${archived ? `<div class="panel" style="border-color:rgba(251,191,36,.45);background:rgba(251,191,36,.06)">
      <b style="color:var(--yellow)">⚠ 旧平台已归档</b>
      <p class="muted" style="margin:6px 0 0">当前 BUUCTF 提交不能再走 buuoj.cn API。请在 ${esc(plat.migration?.name || "迁移平台")} 浏览器 UI 完成提交；成功后用 <code>submitter.py record</code> 写入脱敏回执。下面的自动对接按钮仅用于重新探测，不会替代浏览器提交。</p>
    </div>` : ""}
    <div class="agent-grid">
      <div class="panel agent-big" style="--oc:var(--accent)">
        <div class="ag-top">
          <span class="oc-ic">🔌</span>
          <div class="ag-tt"><b>自动对接平台</b>
            <p class="muted">自动识别平台类型（CTFd 系优先）并写好提交配置。完成后先到「Flag 审核」做一次演练提交，确认能通再真实提交。</p></div>
        </div>
        <span class="ag-badge" data-agent-badge="platform-agent"></span>
        <button id="agentPlat" class="primary">派发对接代理</button>
        <p class="muted" style="margin:8px 0 0">前置：先用环境变量设置平台令牌（变量名见下方「平台状态」）。</p>
      </div>
      <div class="panel agent-big" style="--oc:var(--teal)">
        <div class="ag-top">
          <span class="oc-ic">📥</span>
          <div class="ag-tt"><b>自动抓题注册</b>
            <p class="muted">拉取题目列表 → 逐题注册 case（名称/类别/分值/平台 ID 自动填，已存在自动跳过）。附件需手动放入对应 artifacts/。</p></div>
        </div>
        <div class="row" style="margin:0 0 8px">
          <label class="muted" style="white-space:nowrap">上限 <input id="fetchLimit" type="number" value="0" min="0" style="width:64px" title="0=不限"></label>
          <input id="fetchCats" placeholder="类别过滤 web,crypto" style="flex:1;min-width:150px">
        </div>
        <button id="agentFetch" class="primary">派发抓题代理</button>
        <p class="muted" style="margin:8px 0 0">前置：平台对接完成，或题目已经手动注册。</p>
      </div>
    </div>
    <div class="panel agent-big" style="--oc:var(--pink)">
      <div class="ag-top">
        <span class="oc-ic">🦋</span>
        <div class="ag-tt"><b>BUUCTF（buuoj.cn）一键对接</b>
          <p class="muted">套用 BUUCTF 预设（表单登录 + 会话拉题）→ 自动探测并写入配置。需环境变量
          <code>CTF_CREDENTIALS_JSON</code>（JSON：username/password）。</p></div>
      </div>
      <div class="row" style="margin:0 0 8px">
        <label class="muted" style="white-space:nowrap">预设
          <select id="presetSel" style="min-width:150px"></select></label>
      </div>
      <button id="agentBuu" class="primary">${archived ? "重新套用旧站预设" : "套用预设并自动对接"}</button>
    </div>
    <div class="panel">
      <h3>平台状态</h3>
      ${platRows(plat)}
    </div>`;
  bindAgentButtons();
}

/* ---- 子页签 2：注册题目 ---- */
export function opsRegister(plat) {
  const body = $("#opsBody");
  // 类别下拉：固定几类 + 这场比赛里已经在用的类别（如 ai）——否则已有的题在下拉里选不回来
  const cats = [...new Set(["crypto", "pwn", "reverse", "web", "misc", "forensics", "ai",
    ...(S.comp?.challenges || []).map((c) => String(c.category || "").toLowerCase()).filter(Boolean)])];
  body.innerHTML = `
    <div class="panel" id="inboxPanel">
      <h3>📥 半接入比赛：附件投料口 <span class="muted">平台登录不在你手里也能开赛</span></h3>
      <p class="muted" style="margin:4px 0 8px;font-size:12.5px">
        把拿到的附件放进 <code>比赛/${esc(S.dir || "<dir>")}/inbox/</code>——<b>顶层一个条目 = 一道题</b>
        （文件名即题名；目录题可放 README.md 作题面；<code>题名.meta.json</code> 可覆盖
        category/points/description）。导入后自动：注册题目 → 建 case → 附件 sha256 入库，立即可开解。</p>
      <div class="row" id="inboxStatus"><span class="muted">检查 inbox/…</span></div>
    </div>
    <div class="panel">
      <h3>注册新题目 <span class="muted">常用字段在前，其余按需</span></h3>
      <form id="regForm">
        <div class="form-sec">
          <div class="fs-lbl">基本信息</div>
          <div class="fgrid c3">
            <label class="f">题目名 *<input name="name" required></label>
            <label class="f">类别 *
              <select name="category">${cats.map((c) => `<option>${esc(c)}</option>`).join("")}</select></label>
            <label class="f">slug（留空自动）<input name="slug"></label>
          </div>
        </div>
        <div class="form-sec">
          <div class="fs-lbl">评分与平台</div>
          <div class="fgrid c5">
            <label class="f">平台题目 ID<input name="challenge_id"></label>
            <label class="f" title="自由填写，如 Easy / Medium / Hard">难度
              <input name="difficulty" list="difficultyList" placeholder="Easy…">
              <datalist id="difficultyList"><option>Easy</option><option>Medium</option><option>Hard</option></datalist></label>
            <label class="f">分值<input name="points" type="number" step="1"></label>
            <label class="f" title="预计解出这道题需要多少分钟，用于排解题顺序">预期(分钟)<input name="expected_minutes" type="number" step="1" value="30"></label>
            <label class="f" title="预估能解出的概率（0–1），用于排解题顺序">预估可解率<input name="p_solve" type="number" step="0.05" value="0.3" min="0" max="1"></label>
          </div>
        </div>
        <div class="form-sec">
          <div class="fs-lbl">题面与 Flag</div>
          <label class="f" style="margin-bottom:8px">题面描述<textarea name="description" rows="2"></textarea></label>
          <label class="f">flag 正则（可选，多条换行）<textarea name="flag_patterns" rows="2"></textarea></label>
        </div>
        <div class="row" style="margin:12px 0 0">
          <button class="primary">注册题目</button>
          <span class="muted">注册后自动生成独立 case 目录，出现在总览与题目工作区</span>
        </div>
      </form>
    </div>`;
  $("#regForm").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const nl = String.fromCharCode(10);
    const params = {
      name: f.get("name"), category: f.get("category"),
      slug: f.get("slug") || undefined, challenge_id: f.get("challenge_id") || undefined,
      difficulty: f.get("difficulty") || undefined, description: f.get("description") || undefined,
      points: f.get("points") || undefined, p_solve: f.get("p_solve") || undefined,
      expected_minutes: f.get("expected_minutes") || undefined,
      flag_patterns: String(f.get("flag_patterns") || "").split(nl).map((s) => s.trim()).filter(Boolean),
    };
    const r = await doAction("challenge.register", params);
    if (r.ok) { await loadCompetition(); renderOps(); }
  };
  // R173：投料口状态 + 一键导入；R214：目录不存在时可以直接建好，不用自己去文件管理器里建
  const inboxHost = document.getElementById("inboxStatus");
  if (inboxHost) api(`/api/inbox/status?dir=${encodeURIComponent(S.dir)}`).then((st) => {
    if (!st.exists) {
      inboxHost.innerHTML = `<span class="muted">还没有 inbox/ 目录——点一下建好，再把附件放进去。</span>
        <button class="small primary" id="inboxPrepare">📁 创建 inbox/</button>`;
      const pb = document.getElementById("inboxPrepare");
      if (pb) pb.onclick = async () => {
        pb.disabled = true; pb.textContent = "创建中…";
        const r = await post("competition.inbox_prepare", { dir: S.dir });
        if (r.ok) { toast("inbox/ 已建好，把附件放进去再回来导入 ✓"); renderOps(); }
        else { toast(r.error || "创建失败", true); pb.disabled = false; pb.textContent = "📁 创建 inbox/"; }
      };
    } else if (!st.pending.length) {
      inboxHost.innerHTML = `<span class="muted">inbox/ 为空——把附件放进去后点「重新检查」（已导入的原件归档在 inbox/.done/）。
        <button class="small" id="inboxRecheck">重新检查</button></span>`;
    } else {
      inboxHost.innerHTML = `
        <span><b>${st.pending.length}</b> 个待导入：<span class="mono" style="font-size:11.5px">${esc(st.pending.slice(0, 6).join("、"))}${st.pending.length > 6 ? " …" : ""}</span></span>
        <button class="small primary" id="inboxImport">📥 导入 ${st.pending.length} 个附件为题目</button>
        <button class="small" id="inboxRecheck">重新检查</button>`;
    }
    const re = document.getElementById("inboxRecheck");
    if (re) re.onclick = () => renderOps();
    const btn = document.getElementById("inboxImport");
    if (btn) btn.onclick = async () => {
      btn.disabled = true; btn.textContent = "导入中…";
      const r = await post("competition.inbox_import", { dir: S.dir });
      const im = r.import || {};
      btn.disabled = false; btn.textContent = "📥 导入附件为题目";
      if (r.ok) {
        const n = (im.imported || []).length;
        toast(`已导入 ${n} 题${(im.skipped || []).length ? `，跳过 ${im.skipped.length}（已注册）` : ""} ✓`);
        await loadCompetition(); renderOps();
      } else toast(r.error || "导入失败", true);
    };
  }).catch(() => { inboxHost.innerHTML = "<span class='muted'>inbox 状态读取失败。</span>"; });
}

/* ---- 子页签 3：训练模式 ----
 * 平台定位：CTF 解题训练系统。这里不暴露竞技评分策略（dynamic/static/decay/
 * first_blood_bonus），只组织三种训练场景：自由练习 / 模拟赛 / 复盘。
 * R214：此前这个开关写进 competition.json 的 mode 后没有任何地方读——排行榜页面用的是
 * 自己存在浏览器里的一页签。现在排行榜默认跟随比赛模式，在那个页面手动切过则优先。
 * 难度与基础分值都在「难度分级」子页签（原来两处互相指路，被指的「模式与评分」早已不存在）。
 */
const MODE_LABEL = { individual: "自由练习", timed: "限时模拟", team: "模拟赛" };

export function opsScoring(plat) {
  const body = $("#opsBody");
  const cfg = S.comp?.config || {};
  const mode = cfg.mode || "individual";
  const teams = cfg.teams || [];
  const current = mode === "team" ? "team" : "individual";   // 旧数据里的 timed 归到自由练习
  const modes = [
    { id: "individual", icon: "📖", label: "自由练习",
      hint: "无时限 · 按个人进度统计 · 适合刷题与技能补强" },
    { id: "team", icon: "🤝", label: "模拟赛",
      hint: "组队限时模拟 · 按训练小组聚合统计 · 适合赛前备战" },
    { id: "review", icon: "🔄", label: "复盘",
      hint: "打开时间线与排行榜 · 复盘历史提交与薄弱方向" },
  ];
  body.innerHTML = `
    <div class="panel">
      <h3>训练模式 <span class="muted">自由练习 / 模拟赛 / 复盘</span></h3>
      <div class="row" role="tablist" aria-label="训练模式">
        ${modes.map((m) => {
          const on = m.id === current;
          return `<button data-mode="${m.id}" data-is-review="${m.id === "review"}" class="op-card mode-seg ${on ? "on" : ""}" style="--oc:var(--accent);width:auto;flex:1;max-width:240px" role="tab" aria-selected="${on}">
            <span class="oc-ic">${m.icon}</span>
            <span class="oc-tt">${m.label}<small>${m.hint}</small></span>
          </button>`;
        }).join("")}
      </div>
      <p class="muted" style="margin:8px 0 0">当前：<b>${esc(MODE_LABEL[mode] || mode)}</b>。模式决定「排行榜」默认按个人还是按小组统计；「复盘」不改模式，直接打开时间线。</p>
    </div>
    <div class="panel">
      <h3>训练小组 <span class="muted">模拟赛下按小组统计</span></h3>
      ${teams.length ? `
        <table style="margin-bottom:12px">
          <tr><th>编号</th><th>名称</th><th>颜色</th><th>创建时间</th></tr>
          ${teams.map((t) => `<tr><td class="mono">${esc(t.team_id || t.id || "")}</td>
            <td>${esc(t.name || "")}</td>
            <td><span class="cat-dot" style="background:${esc(t.color || "#4f8cff")}" title="${esc(t.color || "")}"></span></td>
            <td class="muted">${esc(t.created_at ? fmtTime(t.created_at) : "")}</td></tr>`).join("")}
        </table>` : `<p class="muted">还没有训练小组，使用下方表单添加。</p>`}
      <form id="teamForm" class="row" aria-label="添加训练小组">
        <label class="f" style="min-width:140px">编号（留空自动）<input name="team_id" placeholder="自动"></label>
        <label class="f" style="flex:1;min-width:180px">名称 *<input name="name" required placeholder="例如：赛前备战组"></label>
        <label class="f" style="min-width:120px">颜色<input name="color" type="color" value="#4f8cff"></label>
        <button class="primary">添加小组</button>
      </form>
    </div>
    <div class="panel" style="border-color:rgba(79,140,255,.4);background:rgba(79,140,255,.05)">
      <h3>📌 难度与分值怎么算</h3>
      <p class="muted" style="margin:0">每道题可以标 1–5 星，排行榜按星级取基础分值；没标星级的题按「中等」计。
        训练进度（技能雷达、各方向覆盖率、近 7 天活跃）在「排行榜」页。
        <a href="#" id="gotoGrades" class="tap-link">去调整难度与分值 →</a></p>
    </div>`;
  $$("#opsBody .mode-seg").forEach((b) => b.onclick = async () => {
    if (b.dataset.isReview === "true") { setTab("timeline"); return; }
    if (b.dataset.mode === current) return;
    const r = await doAction("competition.set_mode", { mode: b.dataset.mode }, { noReload: true });
    if (r.ok) { localStorage.removeItem("wb.lbMode");   // 排行榜回到跟随比赛模式
      await loadCompetition(); renderOps(); }
  });
  const gg = $("#gotoGrades");
  if (gg) gg.onclick = (e) => { e.preventDefault(); localStorage.setItem("wb.otab", "grades"); renderOps(); };
  const teamForm = $("#teamForm");
  if (teamForm) teamForm.onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const params = { name: f.get("name") };
    if (f.get("team_id")) params.team_id = f.get("team_id");
    if (f.get("color")) params.color = f.get("color");
    const r = await doAction("competition.add_team", params, { noReload: true });
    if (r.ok) { await loadCompetition(); renderOps(); }
  };
}

/* ---- 子页签 4：难度分级 ----
 * R214：没标星级的题此前按「1 星」显示，排行榜实际按「中等」计分（leaderboard._base_points），
 * 页面和排行榜对不上；「实算分值（动态）」也没有任何动态成分。现在：未分级单独标出并说明
 * 按中等计；基础分值可以直接改（competition.set_scoring），不用再去找不存在的「模式与评分」。
 */
const GRADE_NAMES = ["", "入门", "简单", "中等", "进阶", "困难"];
// R215：星级颜色改走主题变量（workspace.css 的 --grade-1..5）——原来是一组照深色底挑的十六进制色，
// 亮色主题下星级文字对比度只有 1.7–2.8。下标即星级，0 不用。
const GRADE_COLORS = [null, "var(--grade-1)", "var(--grade-2)", "var(--grade-3)", "var(--grade-4)", "var(--grade-5)"];
const DEFAULT_BASE = { 1: 100, 2: 200, 3: 300, 4: 400, 5: 500 };
const UNGRADED_AS = 3;   // 未分级在排行榜里按这个星级计分

export function opsGrades(plat) {
  const body = $("#opsBody");
  const chs = S.comp?.challenges || [];
  const cfg = S.comp?.config || {};
  const base = Object.assign({}, DEFAULT_BASE, cfg.scoring?.base_by_difficulty || {});
  const baseOf = (g) => Number(base[g] ?? g * 100);
  const gradeOf = (c) => Number(c.difficulty_grade ?? c.case?.difficulty_grade ?? 0);   // 0 = 未分级
  const stars = (g) => "★".repeat(g) + "☆".repeat(5 - g);
  const ungraded = chs.filter((c) => !gradeOf(c)).length;
  body.innerHTML = `
    <div class="panel">
      <h3>难度分级体系 <span class="muted">每题 1–5 星 · 排行榜按星级取基础分值</span></h3>
      <table style="max-width:680px">
        <tr><th>星级</th><th>标签</th><th>基础分值</th><th>这一星的题</th></tr>
        ${[1, 2, 3, 4, 5].map((g) => `<tr><td><span style="color:${GRADE_COLORS[g]}">${stars(g)}</span></td>
          <td>${GRADE_NAMES[g]}</td>
          <td><input class="base-input" data-grade="${g}" type="number" min="0" step="10" value="${baseOf(g)}"
            aria-label="${GRADE_NAMES[g]}的基础分值" style="width:96px"></td>
          <td>${chs.filter((c) => gradeOf(c) === g).length}</td></tr>`).join("")}
      </table>
      <div class="row" style="margin:10px 0 0;align-items:center">
        <button type="button" class="small primary" id="baseSave">保存基础分值</button>
        <span class="muted">只影响排行榜的训练分，不改平台上的题目分值。</span>
      </div>
      ${ungraded ? `<p class="muted" style="margin:8px 0 0">有 ${ungraded} 道题还没分级，排行榜按「中等」计（基础分值 ${baseOf(UNGRADED_AS)}）。在下面逐题选星级即可。</p>` : ""}
    </div>
    <div class="panel">
      <h3>逐题分级 <span class="muted">星级会同步写进题目记录</span></h3>
      ${chs.length ? `
        <table>
          <tr><th>题目</th><th>类别</th><th>平台分值</th><th>难度</th><th>计分基础分值</th><th>调整</th></tr>
          ${chs.map((c) => {
            const g = gradeOf(c);
            return `<tr data-slug="${esc(c.slug)}">
              <td>${esc(c.name)} <span class="muted">${esc(c.slug)}</span></td>
              <td>${esc(c.category)}</td>
              <td class="mono">${c.points ?? 0}</td>
              <td>${g ? `<span class="star" style="color:${GRADE_COLORS[g]}">${stars(g)}</span> ${GRADE_NAMES[g]}`
                : '<span class="muted">未分级</span>'}</td>
              <td class="mono">${baseOf(g || UNGRADED_AS)}</td>
              <td>
                <select class="grade-select" data-slug="${esc(c.slug)}" aria-label="调整 ${esc(c.name)} 难度">
                  <option value="" ${g ? "" : "selected"}>未分级</option>
                  ${[1, 2, 3, 4, 5].map((gg) =>
                    `<option value="${gg}" ${gg === g ? "selected" : ""}>${stars(gg)} ${GRADE_NAMES[gg]}</option>`).join("")}
                </select>
              </td></tr>`;
          }).join("")}
        </table>` : `<p class="muted">还没有题目，请先到「注册题目」子页签添加。</p>`}
    </div>`;
  $("#baseSave").onclick = async () => {
    const next = Object.fromEntries($$("#opsBody .base-input").map((i) =>
      [i.dataset.grade, Math.max(0, Number(i.value) || 0)]));
    const r = await doAction("competition.set_scoring", { base_by_difficulty: next }, { noReload: true, quiet: true });
    if (r.ok) { toast("基础分值已保存 ✓"); await loadCompetition(); renderOps(); }
  };
  $$("#opsBody .grade-select").forEach((sel) => sel.onchange = async (e) => {
    const grade = parseInt(e.target.value, 10);
    if (!grade) { renderOps(); return; }   // 后端只收 1–5：选回「未分级」只是恢复显示
    const r = await doAction("case.set_grade", { slug: sel.dataset.slug, grade }, { noReload: true });
    if (r.ok) { await loadCompetition(); renderOps(); }
  });
}

/* ---- 子页签 5：运维操作 ---- */
const EVENT_KINDS = [["manual_note", "备注"], ["manual_milestone", "里程碑"],
  ["manual_blocker", "阻塞"], ["manual_decision", "决策"]];

export function opsRun(plat) {
  const body = $("#opsBody");
  // 事件总数由接口单独给出；S.comp.events 只是末尾一段（最多 300 条），此前显示的「事件 N 条」数的是它
  const eventsN = S.comp?.events_total ?? (S.comp?.events || []).length;
  body.innerHTML = `
    <div class="cols">
      <div class="col-main">
        <div class="panel">
          <h3>比赛级操作</h3>
          <button id="prioBtn" class="op-card" style="--oc:var(--purple);width:100%">
            <span class="oc-ic">🧮</span>
            <span class="oc-tt">重算解题优先级<small>按 预估可解率 × 分值 × 时间价值 ÷ 预期耗时 重排</small></span>
          </button>
          <button id="dashBtn" class="op-card" style="--oc:var(--teal);width:100%;margin-top:8px">
            <span class="oc-ic">🖥️</span>
            <span class="oc-tt">重生成 warroom.html<small>静态看板快照（降级备用）</small></span>
          </button>
          <button id="reportBtn" class="op-card" style="--oc:var(--pink);width:100%;margin-top:8px">
            <span class="oc-ic">📄</span>
            <span class="oc-tt">导出复盘报告<small>比赛级 report，输出显示在右侧「动作输出」</small></span>
          </button>
          <button id="eventBtn" class="op-card" style="--oc:var(--orange);width:100%;margin-top:8px">
            <span class="oc-ic">📌</span>
            <span class="oc-tt">追加比赛事件<small>记一笔备注 / 里程碑 / 阻塞，会出现在时间线里</small></span>
          </button>
          <div id="eventForm" class="hidden" style="margin-top:8px;padding:10px 12px;border:1px dashed var(--border);border-radius:8px">
            <div class="row" style="margin:0 0 6px">
              <label class="f" style="min-width:150px">类型
                <select id="eventKind">${EVENT_KINDS.map(([k, lbl]) => `<option value="${k}">${lbl}</option>`).join("")}</select></label>
            </div>
            <textarea id="eventDetail" rows="2" placeholder="写点什么…" style="width:100%"></textarea>
            <div class="row" style="margin:6px 0 0">
              <button id="eventSave" class="small primary">写入事件</button>
              <button id="eventCancel" class="small">取消</button>
            </div>
          </div>
          <div id="docsPathWrap" style="margin-top:10px;padding-top:10px;border-top:1px dashed var(--border, #2a3140)">
            <h4 style="margin:0 0 6px">本地文档路径</h4>
            <p class="muted" style="margin:0 0 6px;font-size:12px">指向比赛资料目录（本机任意路径，只读浏览），保存后「文档 / WP」页列出该目录文件。</p>
            <div class="row" style="margin:0">
              <input id="docsPathInput" class="mono" style="flex:1;min-width:240px"
                     placeholder="D:/ctf-docs/2608isg" value="${esc(S.comp?.docs_path || "")}">
              <button id="docsPathSave" class="small primary">保存</button>
            </div>
            <div id="docsPathMsg" class="muted" style="margin-top:4px;font-size:12px"></div>
          </div>
        </div>
        <div class="panel">
          <h3>目录状态</h3>
          <p class="muted" style="margin:0;line-height:1.8">比赛/${esc(S.dir)}<br>
          ${S.comp.configured
            ? "✅ 已初始化（competition.json）"
            : `⛔ 还没有初始化 <button type="button" class="small" id="gotoAdopt" style="margin-left:6px">去「比赛总览」初始化</button>`}
          <br>事件 ${eventsN} 条 · 文档 ${(S.comp.docs || []).length} 篇</p>
        </div>
      </div>
      <div class="col-side">
        <div class="panel term">
          <div class="term-bar"><span></span><span></span><span></span><b>动作输出</b></div>
          ${S.result ? `<pre class="term-body">[${esc(S.result.action)}] exit=${esc(S.result.exit)}
${esc((S.result.stdout || "") + (S.result.stderr ? " | [stderr] | " + S.result.stderr : ""))}</pre>`
            : "<p class='muted' style='margin:10px 0 0'>尚无动作输出：任何按钮动作的 stdout/stderr 都会显示在这里。</p>"}
        </div>
      </div>
    </div>`;
  $("#prioBtn").onclick = () => doAction("competition.prioritize", {}, { noReload: true });
  const rb = document.getElementById("reportBtn");
  if (rb) rb.onclick = () => doAction("competition.report", {});
  $("#dashBtn").onclick = () => doAction("competition.dashboard", {}, { noReload: true });
  const ga = document.getElementById("gotoAdopt");
  if (ga) ga.onclick = () => setTab("board");
  // R214：追加事件改为页内小表单。此前连弹两个浏览器 prompt() 问「事件 kind」「detail」，
  // 是开发者口径，而且浏览器一旦记下「阻止此页再显示对话框」按钮就永久没反应。
  const form = document.getElementById("eventForm");
  $("#eventBtn").onclick = () => {
    form.classList.toggle("hidden");
    if (!form.classList.contains("hidden")) document.getElementById("eventDetail").focus();
  };
  document.getElementById("eventCancel").onclick = () => { form.classList.add("hidden"); };
  document.getElementById("eventSave").onclick = async () => {
    const kind = document.getElementById("eventKind").value;
    const detail = document.getElementById("eventDetail").value.trim();
    if (!detail) return toast("写点什么再保存", true);
    const r = await doAction("competition.event", { kind, detail });
    if (r.ok) { form.classList.add("hidden"); document.getElementById("eventDetail").value = ""; }
  };
  if (typeof bindDocsPath === "function") bindDocsPath();
}
