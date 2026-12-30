/* ---------------- ②b AI 看板（多 Agent 泳道时间线，源自老 warroom v4） ---------------- */
import { S } from "../state.js";
import { evKindLabel, evLabel, agentStatusLabel } from "../events.js";
import { TaskUI, taskStatusLabel } from "./tasks.js";
import { statusLabel } from "./board.js";
import { setTab } from "../app.js";
import { $, $$, esc, fmtTime, toast, openModal, closeModal } from "../ui.js";
import { api, apiFetch, authHeaders, loginWithToken } from "../api.js";

export const AGENT_PALETTE = ["#6b93d6", "#63b08c", "#b08ac0", "#c09a6b", "#7ba8b8", "#a085b8"];
export // R54 原则05：图表色收敛到 3 系（蓝=过程 / 绿=成果 / 琥珀=里程碑），其余灰阶
// R213：键名此前是 attempt_logged / candidate_found——都不是真实事件名，尝试与候选在图里
// 一直落在灰色兜底色上
const EV_COLORS = { hypothesis_added: "#5b8def", evidence_added: "#8189e0",
  status_changed: "#5d6a84", attempt_added: "#4e7cc0", candidate_status_changed: "#45c48f",
  candidate_added: "#34b37a", case_initialized: "#8a94a8" };

export function agentColor(name) {
  let h = 0;
  for (const ch of String(name || "")) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return AGENT_PALETTE[h % AGENT_PALETTE.length];
}

let b2Timer = null;
let b2BusBound = false;

// R62-A1：SSE 事件触发即时刷新（新题/状态变化/尝试/候选发现）
if (!b2BusBound && typeof window !== "undefined") {
  b2BusBound = true;
  window.addEventListener("wb-event", (ev) => {
    const kind = ev.detail && ev.detail.kind;
    if (["challenge_registered", "challenge_updated", "challenge_removed", "cases_synced",
         "status_changed", "attempt_added", "hypothesis_added", "evidence_added",
         "candidate_added", "candidate_status_changed", "case_initialized"].includes(kind)
        && localStorage.getItem("wb.tab") === "board2") {
      renderBoard2();
    }
  });
}
let B2_FILTER = localStorage.getItem("wb.b2filter") || "all";
let AGENT_FILTER = "";

const B2_TABS = [["situation", "📡 协作态势"], ["roster", "👥 名册"], ["join", "🔌 接入"]];
let b2Tab = localStorage.getItem("wb.b2tab") || "situation";

function renderB2Subtabs() {
  const host = document.getElementById("b2Subtabs");
  if (!host) return;
  host.innerHTML = B2_TABS.map(([id, label]) =>
    `<button class="${b2Tab === id ? "on" : ""}" data-b2="${id}">${label}</button>`).join("");
  host.querySelectorAll("[data-b2]").forEach((b) => b.onclick = () => {
    b2Tab = b.dataset.b2;
    localStorage.setItem("wb.b2tab", b2Tab);
    renderBoard2();
  });
  B2_TABS.forEach(([id]) => {
    const pane = document.getElementById("b2tab-" + id);
    if (pane) pane.classList.toggle("hidden", id !== b2Tab);
  });
}

export async function renderBoard2() {
  const wrap = $("#boardWrap"), legend = $("#boardLegend");
  if (!S.comp) { wrap.innerHTML = "<p class='muted'>请先选择比赛。</p>"; return; }
  renderB2Subtabs();
  renderGwShare();  // R168：共享接入面板（地址/入网码/可复制指令）
  // R52：过滤 chips + 自动刷新开关（空看板时也要能用——绑定放 fetch 之前）
  $("#boardRefresh").onclick = renderBoard2;
  $("#boardHours").onchange = renderBoard2;
  const tools = $("#boardLegend");
  if (tools && !tools.dataset.wired) {
    tools.dataset.wired = "1";
    tools.insertAdjacentHTML("afterend", ["all", "running", "failed"].map((f) =>
      `<button class="small" data-b2f="${f}" style="margin-right:4px">${{ all: "全部", running: "运行中", failed: "失败/丢失" }[f]}</button>`).join("")
      + `<label class="muted" style="margin-left:8px"><input type="checkbox" id="b2auto"
           ${localStorage.getItem("wb.b2auto") === "1" ? "checked" : ""}> 自动刷新(30s)</label>`
      + `<button class="small" id="b2snapshot" style="margin-left:8px" title="复制当前协作态势为 Markdown（发给其他 AI / 群）">📋 协作快照</button>`);
    document.querySelectorAll("[data-b2f]").forEach((b) => b.onclick = () => {
      B2_FILTER = b.dataset.b2f;
      localStorage.setItem("wb.b2filter", B2_FILTER);
      renderBoard2();
    });
    document.getElementById("b2auto").onchange = (e) => {
      localStorage.setItem("wb.b2auto", e.target.checked ? "1" : "0");
      renderBoard2();
    };
    const snap = tools.querySelector("#b2snapshot");
    if (snap) snap.onclick = () => {
      const d2 = window.__b2data;
      if (!d2) { toast("看板数据未就绪", true); return; }
      const lines = [`# ${S.comp?.name || S.dir} · AI 协作态势快照`, "",
        `> ${new Date().toLocaleString("zh-CN")} · 时间窗 ${d2.window_hours ? d2.window_hours + "h" : "全部"}`, ""];
      lines.push("## Agents");
      for (const a of (d2.agents || [])) {
        lines.push(`- **${a.agent}**：⚡${a.running} 运行 · ✓${a.done} 完成 · ✗${a.failed} 失败` +
          (a.slugs && a.slugs.length ? ` · 题：${a.slugs.join(", ")}` : ""));
      }
      lines.push("", "## 活动泳道");
      for (const l of (d2.lanes || [])) {
        if (l.kind === "task") {
          lines.push(`- [task] ${l.id} ${l.agent || ""} · ${l.slug || "?"} · ${l.status}` +
            (l.sandbox ? " · 沙箱" : ""));
        } else {
          lines.push(`- [题目] ${l.label}（${l.category || "?"}）· ${l.status} · ${(l.events || []).length} 事件`);
        }
      }
      lines.push("", "## 协作提示", "- GET /api/board 可获取本快照的结构化数据",
        "- POST /api/task/start 派发任务；GET /api/prompt 取题面", "- 候选 flag 用 case.candidate 登记，提交走 submit.dryrun → 人工放行");
      copyText(lines.join("\n"), "协作快照已复制到剪贴板 ✓");   // R215：统一走带兜底的复制（局域网 http 下可用）
      // R84：快照采样归档到事件流（协作态势可回溯）
      apiFetch("/api/action", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "competition.event", params: {
          dir: S.dir, kind: "collab_snapshot",
          detail: (d2.agents || []).map((a) => a.agent + " ✓" + a.done + " ✗" + a.failed
            + (a.running ? " ⚡" + a.running : "")).join("；").slice(0, 300) } })
      }).catch(() => {});
    };
  }
  if (b2Timer) { clearInterval(b2Timer); b2Timer = null; }
  if (localStorage.getItem("wb.b2auto") === "1") {
    b2Timer = setInterval(() => {
      if (localStorage.getItem("wb.tab") === "board2") renderBoard2();
      else { clearInterval(b2Timer); b2Timer = null; }
    }, 30000);
  }
  const hours = $("#boardHours")?.value || 24;
  wrap.innerHTML = "<p class='muted'>加载看板数据…</p>";
  let d, fellBackFrom = "";
  try {
    d = await api(`/api/board?dir=${encodeURIComponent(S.dir)}&hours=${hours}`);
    // R213：这个时间窗里什么都没有、但比赛有过活动——自动切到「全部时间」并说明原因。
    // 此前最大只有 30 天，比赛结束一个月后回来看到的就是一张空图
    if (hours !== "all" && !(d.lanes || []).length) {
      const all = await api(`/api/board?dir=${encodeURIComponent(S.dir)}&hours=all`);
      if ((all.lanes || []).length) {
        d = all; fellBackFrom = hours;
        if ($("#boardHours")) $("#boardHours").value = "all";
      }
    }
    window.__b2data = d;  // R74：供协作快照使用
  } catch (e) { wrap.innerHTML = `<p style="color:var(--red)">${esc(e.message)}</p>`; return; }
  const windowHours = $("#boardHours")?.value || hours;   // 回退后下拉已改成 all
  // R167：图例默认折叠，把首屏空间让给态势与名册
  legend.innerHTML = `<details class="b2-legend"><summary>图例（事件与任务颜色）</summary>
    <div style="margin-top:6px">${Object.entries(EV_COLORS).map(([k, c]) =>
      `<span class="legend-dot" style="background:${c}"></span>${esc(evKindLabel(k))}`).join("")}
      <span class="legend-dot" style="background:var(--green)"></span>任务（进行中）
      <span class="legend-dot" style="background:var(--gray)"></span>任务（已结束）</div>
  </details>`;

  // R106：Agent 网关面板（名册/认领/注册/吊销）
  const gwHost = document.getElementById("gwPanel");
  if (gwHost) {
    gwHost.innerHTML = `<p class="muted">加载网关名册…</p>`;
    api("/api/agent-gw/directory").then((gw) => {
      const ags = gw.agents || [];
      const claims = gw.claims || [];
      // R131：活跃排前，已吊销默认折叠；last_seen 相对时间
      const relTime = (mins) => {
        if (typeof mins !== "number" || mins < 0) return "";
        if (mins === 0) return "刚刚";
        if (mins < 60) return mins + " 分前";
        const h = Math.floor(mins / 60);
        if (h < 24) return h + " 小时前";
        return Math.floor(h / 24) + " 天前";
      };
      const aliveAgents = ags.filter((a) => !a.revoked);
      const deadAgents = ags.filter((a) => a.revoked);
      // R167：名册加「状态」列；R168：状态区分「自报忙闲」与「心跳活性」
      const statusOf = (a) => a.revoked
        ? `<span class="badge" style="--b-c:#e57373">已吊销</span>`
        : (typeof a.last_seen_minutes === "number" && a.last_seen_minutes >= 0 && a.last_seen_minutes <= 10)
          ? (a.status_display === "offline"
              ? `<span class="badge" style="--b-c:#64748b">离线</span>`
              : `<span class="badge" style="--b-c:#34d399">活跃</span>${(a.status_display || a.status) && a.status_display !== "idle"
              ? `<div class="muted" style="font-size:11px;margin-top:2px">${esc(agentStatusLabel(a.status_display || a.status))}${a.current_slug ? " · " + esc(a.current_slug) : ""}</div>` : ""}`)
          : (typeof a.last_seen_minutes === "number" && a.last_seen_minutes >= 0 && a.last_seen_minutes <= 60)
            ? `<span class="badge" style="--b-c:#d9a93f">空闲</span>`
            : `<span class="badge" style="--b-c:#94a3b8">离线</span>`;
      const tagOf = (a) => {
        const idx = (Number(a.seq) || 0) - 1;
        const c = idx >= 0 ? AGENT_PALETTE[idx % AGENT_PALETTE.length] : agentColor(a.tag || a.name);
        return `<span class="gw-tag" style="--c:${c}">${esc(a.tag || "AI?")}</span>`;
      };
      const rowOf = (a) => {
        const alive = !a.revoked;
        const myClaims = claims.filter((cl) => cl.agent_id === a.id);
        const lastSeen = a.last_seen || "—";
        return `<tr style="${alive ? "" : "opacity:.4"}">
          <td style="white-space:nowrap">${tagOf(a)}</td>
          <td>${esc(a.label || a.name)}
            ${a.label ? `<span class="muted mono" style="font-size:11px"> ${esc(a.name)}</span>` : ""}
            <div class="muted" style="font-size:11px">${esc(a.note || "")}</div>
            <div class="muted mono" style="font-size:11px">${esc(a.id)}</div></td>
          <td>${statusOf(a)}</td>
          <td>${a.capabilities?.length ? a.capabilities.map((cp) =>
              `<span class="badge" style="--b-c:#5d6c86">${esc(cp)}</span>`).join(" ") : "—"}</td>
          <td>${alive
            ? (myClaims.length
                ? myClaims.map((cl) => {
                    const expMin = (() => {
                      try {
                        const exp = new Date(cl.expires_at).getTime();
                        return Math.max(0, Math.round((exp - Date.now()) / 60000));
                      } catch { return 0; }
                    })();
                    const warn = expMin < 10;
                    return `<span class="badge" style="--b-c:${warn ? "#d9a93f" : "#5d6c86"}"
                      title="认领于 ${esc(fmtTime(cl.claimed_at) || "—")} · ${warn ? "即将过期" : expMin + " 分钟后过期"}">${esc(cl.slug)}${warn ? " ⏳" : ""}</span>`;
                  }).join(" ")
                : `<span class="badge" style="--b-c:#5d6c86">无认领</span>`)
            : `<span class="badge" style="--b-c:#e57373">已吊销</span>`}</td>
          <td class="muted" style="font-size:11px">${esc(fmtTime(lastSeen))}
            ${alive && typeof a.last_seen_minutes === "number" && a.last_seen_minutes >= 0
              ? `<div style="font-size:11px;${a.last_seen_minutes > 30 ? "color:var(--red)" : ""}">${relTime(a.last_seen_minutes)}</div>` : ""}</td>
          <td style="white-space:nowrap">
            ${alive ? `<button class="small danger" data-gwrevoke="${esc(a.id)}" data-gwname="${esc(a.name)}">吊销</button>` : "—"}
          </td>
        </tr>`;
      };
      const rows = aliveAgents.map(rowOf).join("")
        + (deadAgents.length
          ? `<tr><td colspan="7" class="muted" style="font-size:11px;padding:4px 12px">
              <details><summary style="cursor:pointer">已吊销（${deadAgents.length}）</summary>
                <table style="width:100%;margin-top:4px">${deadAgents.map(rowOf).join("")}</table>
              </details></td></tr>`
          : "");
      // R167：名册加「状态」列；交接记录入表；接入说明折叠
      const handoffs = gw.handoffs || [];
      const handoffRows = handoffs.slice().reverse().slice(0, 6).map((h) => `<tr>
        <td class="mono" style="font-size:11px;white-space:nowrap">${esc(fmtTime(h.time))}</td>
        <td class="mono">${esc(h.slug || "")}</td>
        <td>${esc(h.agent_name || "")}</td>
        <td class="muted" style="font-size:11.5px">${esc((h.summary || "").slice(0, 90))}</td></tr>`).join("");
      const activeAgents = aliveAgents.filter(
        (a) => typeof a.last_seen_minutes === "number" && a.last_seen_minutes >= 0 && a.last_seen_minutes <= 10).length;
      const taskRunning = (d.agents || []).reduce((n, a) => n + (Number(a.running) || 0), 0);

      gwHost.innerHTML = `<div class="panel">
        <div class="row" style="justify-content:space-between;margin-bottom:10px">
          <h3 style="margin:0">AI 名册 <span class="muted">AI1 / AI2… 按入网顺序固定编号，吊销不回收</span></h3>
          <button class="small primary" id="gwRegister">＋ 注册 Agent</button>
        </div>
        <div class="gw-stats">
          <div><b>${activeAgents}</b><span>在线 AI</span></div>
          <div><b>${claims.length}</b><span>认领中</span></div>
          <div><b>${taskRunning}</b><span>运行任务</span></div>
          <div><b>${handoffs.length}</b><span>交接记录</span></div>
        </div>
        ${ags.length ? `<table style="width:100%">
          <tr><th>#</th><th>Agent（自报标签）</th><th>状态</th><th>能力</th><th>认领</th><th>最近心跳</th><th>操作</th></tr>${rows}</table>`
          : `<p class="muted" style="margin:0">还没有 AI 接入。到「🔌 接入」页签复制介入提示词发给它，它会自动入网并拿到 AI1 的编号。<button class="small" data-goto-join style="margin-left:8px">去接入页</button></p>`}
        ${handoffRows ? `<h3 style="margin:16px 0 8px">交接记录 <span class="muted">最近 ${Math.min(6, handoffs.length)} 条</span></h3>
          <table><tr><th>时间</th><th>题目</th><th>交接人</th><th>简报摘要</th></tr>${handoffRows}</table>` : ""}
        <details class="gw-help"><summary>协作协议速查</summary>
          <p class="muted" style="margin:6px 0 0;font-size:11.5px">
          <code>join</code> 入网拿密钥 → <code>label</code> 自报标签 → <code>dispatch</code> 领题（自动 claim，TTL 45 分钟）→
          <code>heartbeat</code> 每 5 分钟报状态 → 换人时 <code>handoff</code> 写简报并释放认领。
          一个 agent 同时只持一道题；别人认领的题 claim 返回 409、写 case 返回 403。</p>
        </details>
      </div>`;
      const reg = document.getElementById("gwRegister");
      gwHost.querySelector("[data-goto-join]")?.addEventListener("click", () =>
        document.querySelector("#b2Subtabs [data-b2='join']")?.click());
      if (reg) reg.onclick = () => {
        openModal(`
          <h3>＋ 注册协作 Agent</h3>
          <p class="muted" style="margin:4px 0 8px">发放独立密钥（仅显示一次）；吊销立即失效，不影响其他 agent。</p>
          <div class="row" style="margin:0 0 8px"><label style="width:60px" class="muted">名称</label>
            <input id="gwName" style="flex:1" placeholder="唯一标识，例：claude-main"></div>
          <div class="row" style="margin:0 0 8px"><label style="width:60px" class="muted">标签</label>
            <input id="gwLabel" style="flex:1" placeholder="展示名，例：主攻 Web（可留空，AI 自己也能改）"></div>
          <div class="row" style="margin:0 0 10px"><label style="width:60px" class="muted">能力</label>
            <input id="gwCaps" style="flex:1" placeholder="逗号分隔：web, pwn"></div>
          <div class="row" style="justify-content:flex-end">
            <button id="gwCancel">取消</button>
            <button id="gwCreate" class="primary">注册</button>
          </div>`);
        document.getElementById("gwCancel").onclick = closeModal;
        document.getElementById("gwCreate").onclick = async () => {
          const r = await apiFetch("/api/agent-gw/register", { method: "POST",
            headers: authHeaders({ "Content-Type": "application/json" }),
            body: JSON.stringify({ name: document.getElementById("gwName").value,
              label: document.getElementById("gwLabel").value,
              capabilities: document.getElementById("gwCaps").value.split(",").map((x) => x.trim()).filter(Boolean) }) })
            .then((x) => x.json()).catch((e) => ({ error: String(e) }));
          if (r.agent_key) {
            closeModal();
            openModal(`<h3>🔑 密钥已发放（仅显示一次）</h3>
              <p class="muted" style="margin:4px 0 8px">编号 <b>${esc(r.agent?.tag || "")}</b>
                · ${esc(r.agent?.name || "")}${r.agent?.label ? " · " + esc(r.agent.label) : ""}</p>
              <pre class="out" style="user-select:all;word-break:break-all">${esc(r.agent_key)}</pre>
              <p class="muted" style="margin:8px 0">AI 侧用法：<code>Authorization: Bearer ${esc(r.agent_key)}</code>
              或 <code>X-Agent-Key: ${esc(r.agent_key)}</code> 头调用全部 /api 端点。</p>
              <div class="row" style="justify-content:flex-end"><button id="gwKeyOk" class="primary">我已保存</button></div>`);
            document.getElementById("gwKeyOk").onclick = () => { closeModal(); renderBoard2(); };
          } else toast(r.error || "注册失败", true);
        };
      };
      gwHost.querySelectorAll("[data-gwrevoke]").forEach((b) => b.onclick = async () => {
        if (!confirm(`确认吊销 ${b.dataset.gwname}？其密钥立即失效，认领自动释放。`)) return;
        const r = await apiFetch("/api/agent-gw/revoke", { method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ agent_id: b.dataset.gwrevoke }) }).then((x) => x.json())
          .catch((e) => ({ error: String(e) }));
        if (r.ok) { toast(`${b.dataset.gwname} 已吊销 ✓`); renderBoard2(); }
        else toast(r.error || "吊销失败", true);
      });
    }).catch(() => { gwHost.innerHTML = ""; });
  }

  // R81：无人认领提醒——活跃状态但无 agent 在跑的题（点题跳工作区）
  const uncl = document.getElementById("unclaimedBar");
  if (uncl) {
    const u = d.unclaimed || [];
    uncl.innerHTML = u.length
      ? `<div class="panel" style="margin:0 0 10px;padding:10px 14px;border-color:rgba(217,169,63,.35);background:rgba(217,169,63,.05)">
          <b style="color:var(--yellow)">⚑ ${u.length} 题活跃但无人认领</b>
          ${u.slice(0, 5).map((x) => `<button class="small" data-unclaim="${esc(x.slug)}"
            style="margin:2px 6px 2px 0" title="${esc(x.status)} · 假设 ${x.hypotheses}"> ${esc(x.name)}${x.points ? ` (${x.points})` : ""}</button>`).join("")}
          ${u.length > 5 ? `<span class="muted">…等 ${u.length} 题</span>` : ""}
        </div>`
      : "";
    uncl.querySelectorAll("[data-unclaim]").forEach((b) => b.onclick = () => {
      localStorage.setItem("wb.slug", b.dataset.unclaim);
      localStorage.setItem("wb.tab", "detail");
      setTab("detail");
    });
  }
  // R72：Agent 状态卡——人一眼看清当前协作态势
  const agents = d.agents || [];
  const agentRow = document.getElementById("agentSummary");
  if (agentRow) {
    agentRow.innerHTML = agents.length ? agents.map((a) => {
      const c = agentColor(a.agent);
      const on = AGENT_FILTER === a.agent;
      const state = a.running ? `<span class="badge" style="--b-c:#d9a93f">⚡ ${a.running} 运行中</span>`
        : `<span class="badge" style="--b-c:#5d6c86">空闲</span>`;
      return `<div class="stat" data-agent-card="${esc(a.agent)}" role="button" tabindex="0"
        style="--stat-c:${c};min-width:150px;flex:1;cursor:pointer;${on ? "border-color:" + c + ";box-shadow:0 0 0 1px " + c : ""}"
        title="${on ? "点击取消过滤" : "点击只看该 agent 的任务泳道"}">
        <span class="ic" style="color:${c}">🤖</span>
        <b style="font-size:15px">${esc(a.agent)}</b>
        <span>${state} · ✓${a.done} ✗${a.failed}${a.slugs.length ? ` · ${a.slugs.length} 题` : ""}${a.gw_claims ? ` · 🔒${a.gw_claims}` : ""}</span>
        <span class="muted" style="font-size:11px" title="${esc(a.slugs.join(", "))}">${esc((a.slugs.slice(0, 3).join(", ") + (a.slugs.length > 3 ? "…" : "")) || "—")}</span>
      </div>`;
    }).join("") : `<p class="muted" style="margin:0">时间窗内没有求解任务 · 名册与认领在「👥 名册」页签</p>`;
    // R76：点卡过滤该 agent 的任务泳道（再点取消）
    agentRow.querySelectorAll("[data-agent-card]").forEach((card) => {
      card.onclick = () => {
        AGENT_FILTER = AGENT_FILTER === card.dataset.agentCard ? "" : card.dataset.agentCard;
        renderBoard2();
      };
    });
  }

  let lanes = d.lanes || [];
  if (B2_FILTER !== "all") {
    lanes = lanes.filter((l) => l.kind === "challenge"
      || (B2_FILTER === "running" ? l.status === "running"
                                  : ["failed", "lost"].includes(l.status)));
  }
  // R76：agent 过滤——保留题目泳道 + 该 agent 的任务泳道
  if (AGENT_FILTER) {
    lanes = lanes.filter((l) => l.kind === "challenge" || l.agent === AGENT_FILTER);
  }
  if (!lanes.length) {
    const win = windowHours === "all" ? "全部时间" : `近 ${esc(windowHours)} 小时`;
    wrap.innerHTML = `<div class="panel"><p class='muted'>时间窗内（${win}）没有题目事件或任务。
      派发任务或在题目页登记假设/尝试后，这里会出现多 Agent 泳道。</p></div>`;
    return;
  }
  // R72：泳道排序——题目泳道在前，其关联任务泳道紧随（按 slug 聚焦协作上下文）
  const chLanes = lanes.filter((l) => l.kind === "challenge");
  const tLanes = lanes.filter((l) => l.kind === "task");
  const slugSet = new Set(chLanes.map((l) => l.id));
  const orphan = tLanes.filter((l) => !slugSet.has(l.slug));
  const ordered = [];
  for (const cl of chLanes) {
    ordered.push(cl);
    ordered.push(...tLanes.filter((tl) => tl.slug === cl.id));
  }
  ordered.push(...orphan);
  lanes = ordered;
  const W = 1400, LBL = 210, ROW = 46, TOP = 34;
  let t0 = d.now - d.window_hours * 3600, t1 = d.now;
  if (!d.window_hours && d.oldest) {
    // 不限时间窗：横轴贴着活动范围、两侧各留 15 分钟；跨度不足 1 小时的撑到 1 小时
    t0 = d.oldest - 900; t1 = Math.max(d.newest, d.oldest) + 900;
    if (t1 - t0 < 3600) { const mid = (t0 + t1) / 2; t0 = mid - 1800; t1 = mid + 1800; }
  }
  const x = (t) => LBL + ((t - t0) / (t1 - t0)) * (W - LBL - 30);
  const H = TOP + lanes.length * ROW + 16;
  const parts = [];
  // 时间网格
  for (let i = 0; i <= 6; i++) {
    const t = t0 + ((t1 - t0) * i) / 6;
    const gx = x(t);
    const label = new Date(t * 1000).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    parts.push(`<line x1="${gx}" y1="${TOP - 8}" x2="${gx}" y2="${H - 8}" stroke="var(--border2)" stroke-dasharray="2 5"/>`);
    parts.push(`<text x="${gx}" y="${TOP - 14}" fill="var(--muted2)" font-size="11" text-anchor="middle">${esc(label)}</text>`);
  }
  lanes.forEach((lane, li) => {
    const y = TOP + li * ROW;
    parts.push(`<line x1="0" y1="${y + ROW - 8}" x2="${W}" y2="${y + ROW - 8}" stroke="var(--border)"/>`);
    // R73：泳道副标——题目带类别与事件数，任务带沙箱标记
    // R213：副标题里的状态此前是原始标识符（solved / submitted / blocked）
    const sub = lane.kind === "task"
      ? `task ${esc(lane.id)} · ${esc(taskStatusLabel(lane.status))}${lane.sandbox ? " · 📦沙箱" : ""}`
      : `${esc(lane.category || "")} · ${(lane.events || []).length} 事件 · ${esc(statusLabel(lane.status || ""))}`;
    parts.push(`<g data-lane-slug="${esc(lane.kind === "challenge" ? lane.id : (lane.slug || lane.id))}"
      ${lane.kind === "challenge" ? `data-goto-chall="${esc(lane.id)}" style="cursor:pointer"` : ""}>`);
    parts.push(`<text x="12" y="${y + 20}" fill="var(--fg)" font-size="12.5" font-weight="600">${esc(lane.label)}</text>`);
    parts.push(`<text x="12" y="${y + 34}" fill="var(--muted2)" font-size="11">${sub}</text>`);
    if (lane.kind === "task") {
      const color = agentColor(lane.agent);
      const x1 = Math.max(x(lane.start), LBL), x2 = Math.min(x(lane.end || d.now), W - 20);
      const running = lane.status === "running";
      // R52-A2：泳道任务可点击跳运行任务页并选中
      parts.push(`<g data-goto-task="${esc(lane.id)}" data-slug="${esc(lane.slug || "")}" style="cursor:pointer">
        <rect x="${x1}" y="${y + 10}" width="${Math.max(x2 - x1, 6)}" height="18" rx="9"
        fill="${running ? color : "#6e7681"}" opacity="${running ? 0.85 : 0.4}"/>
        <circle cx="${x1}" cy="${y + 19}" r="4" fill="${color}"/>
        <text x="${x1 + 10}" y="${y + 23}" fill="#0d1117" font-size="11" font-weight="700">${esc(lane.agent || "")}</text>
        ${running && lane.last_line ? `<text x="${Math.min(x1 + 14, W - 260)}" y="${y + 8}" fill="var(--muted2)" font-size="10.5" font-family="monospace">${esc(lane.last_line)}</text>` : ""}
        </g>`);
    } else {
      for (const ev of lane.events || []) {
        const cx = x(ev.ts), cy = y + 19;
        // R213：悬停提示此前是内部事件名 + 原始 JSON
        parts.push(`<circle cx="${cx}" cy="${cy}" r="4.5" fill="${EV_COLORS[ev.kind] || "#7a869c"}" opacity="0.8">
          <title>${esc(evKindLabel(ev.kind))} ${esc(fmtTime(new Date(ev.ts * 1000).toISOString()))}
${esc(evLabel(ev).slice(0, 140))}</title></circle>`);
      }
    }
    parts.push("</g>");
  });
  let notice = "";
  if (fellBackFrom) {
    const gap = d.newest ? d.now - d.newest : 0;
    const ago = gap >= 86400 ? `${Math.round(gap / 86400)} 天前` : `${Math.max(1, Math.round(gap / 3600))} 小时前`;
    notice = `<div class="panel b2-window-note"><span class="muted">近 ${esc(fellBackFrom)} 小时没有活动，已切换到全部时间（最近活动在 ${ago}）。</span>
      <button class="small" id="b2BackWindow">只看近 ${esc(fellBackFrom)} 小时</button></div>`;
  }
  wrap.innerHTML = `${notice}<div class="swimlane-hint muted">← 左右滑动查看完整时间线 →</div>
    <div class="swimlane" role="region" aria-label="AI 看板时间线，可横向滚动">
      <svg viewBox="0 0 ${W} ${H}" width="100%" style="min-width:900px">
        ${parts.join("")}</svg>
    </div>`;
  $("#boardHours").onchange = renderBoard2;
  const backWin = $("#b2BackWindow");
  if (backWin) backWin.onclick = () => { $("#boardHours").value = fellBackFrom; renderBoard2(); };
  $$("#boardWrap [data-goto-task]").forEach((g) => g.onclick = () => {
    TaskUI.selected = g.dataset.gotoTask;
    localStorage.setItem("wb.tab", "tasks");
    setTab("tasks");
  });
  // R80：题目泳道点击 → 跳题目工作区并选中该题
  $$("#boardWrap [data-goto-chall]").forEach((g) => g.onclick = () => {
    localStorage.setItem("wb.slug", g.dataset.gotoChall);
    localStorage.setItem("wb.tab", "detail");
    setTab("detail");
  });
  // R76b：任务条悬停 → 高亮同题泳道、压暗其他（协作上下文一眼可见）
  $$("#boardWrap [data-goto-task]").forEach((g) => {
    const slug = g.dataset.slug;
    if (!slug) return;
    g.addEventListener("mouseenter", () => {
      $$("#boardWrap [data-lane-slug]").forEach((el) => {
        el.style.opacity = el.dataset.laneSlug === slug ? "1" : "0.2";
      });
    });
    g.addEventListener("mouseleave", () => {
      $$("#boardWrap [data-lane-slug]").forEach((el) => { el.style.opacity = ""; });
    });
  });
}

/* ---------------- 接入面板（R168 起；本版按「人要做的三步」重排） ---------------- */
/* 人的动作只有三步：① 开共享拿到地址 → ② 把介入提示词发给 AI → ③ 到名册看它接进来。 */

function copyText(text, okMsg) {
  const done = () => toast(okMsg || "已复制 ✓");
  const fallback = () => {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:-1000px;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); done(); }
    catch { toast("复制失败，请手动选中复制", true); }
    ta.remove();
  };
  // 局域网 http 页面不是 secure context，clipboard API 会缺席 → 退回 execCommand
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done, fallback);
  } else fallback();
}

/* 完整介入提示词：服务端唯一模板（wb_gateway.invite_prompt），地址/入网码/当前比赛已填好。
 * 走 apiFetch：会话过期自动续期——此前裸 fetch，401 时复制到剪贴板的是一段报错 JSON。 */
let _inviteCache = { at: 0, text: "", dir: "" };
async function loadInvite(force = false) {
  const dir = S.dir || "";
  if (!force && _inviteCache.text && _inviteCache.dir === dir && Date.now() - _inviteCache.at < 30000) {
    return _inviteCache.text;
  }
  const res = await apiFetch(`/api/agent-gw/invite?dir=${encodeURIComponent(dir)}`);
  const text = await res.text();
  if (!res.ok) {
    let msg = text;
    try { msg = JSON.parse(text).error || text; } catch { /* 非 JSON 原样显示 */ }
    throw new Error(msg.slice(0, 160));
  }
  _inviteCache = { at: Date.now(), text, dir };
  return text;
}

async function sharePost(path, body) {
  return apiFetch(path, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body || {}),
  }).then((x) => x.json()).catch((e) => ({ ok: false, error: String(e) }));
}

async function renderGwShare() {
  const host = document.getElementById("gwShare");
  if (!host) return;
  let info;
  try { info = await api("/api/agent-gw/join-info"); }
  catch (e) { info = { _denied: true, error: e.message }; }
  if (!info || info._guestDenied || info._denied) {
    renderGwShareGuest(host, info);
    return;
  }
  const urls = info.urls || [];
  const lan = urls.filter((u) => !/127\.0\.0\.1|localhost|\[::1\]/.test(u));
  // 后端 preferred_url 已按 192.168 → 10.x → 172.16/12 → 100.x 排过序，优先用它
  const addr = (info.base_url && !/127\.0\.0\.1|localhost/.test(info.base_url))
    ? info.base_url : (lan[0] || urls[0] || "");
  const on = !!info.exposed;
  const ordered = [...urls].sort((a, b) => (a === addr ? -1 : b === addr ? 1 : 0));

  const step = (n, title, body) => `<div class="gw-step"><span class="n">${n}</span><div>
    <div class="t">${title}</div>${body}</div></div>`;

  host.innerHTML = `<div class="panel gw-share${on ? " on" : ""}">
    <div class="row" style="justify-content:space-between;margin-bottom:12px">
      <h3 style="margin:0">让其他 AI 接入
        <span class="muted">${on ? "全部网卡监听中" : "当前仅本机"}</span></h3>
      <span class="badge" style="--b-c:${on ? "#34d399" : "#94a3b8"}">${on ? "🟢 已开放" : "未开放"}</span>
    </div>
    ${step(1, on ? "接入地址（全部网卡都在监听，任选一个对方能连通的）" : "开启局域网共享", `
      ${on ? `
        <div class="gw-url-grid">${ordered.map((u) => `
          <div class="gw-url ${u === addr ? "preferred" : ""}" data-gwurl="${esc(u)}"
               title="点击把这个地址设为「推荐」（介入提示词里会优先写它）">
            <code>${esc(u)}</code>
            <button class="small copy-btn" data-gwcopy="${esc(u)}">复制</button>
            ${u === addr ? '<span class="badge" style="--b-c:#34d399">推荐</span>' : ""}
          </div>`).join("")}</div>
        <p class="muted" style="margin:6px 0 0;font-size:11.5px">
          局域网 / Tailscale / 虚拟网卡全列出——Tailscale 跨网段也能通（100.x 地址）。
          点卡片切换推荐地址。</p>`
      : `<div class="row" style="margin:6px 0 0">
           <button class="small primary" id="gwShareOn">⚡ 开启局域网共享</button>
           <span class="muted" style="font-size:11.5px">不用重启；自动生成访问令牌与入网码</span>
         </div>
         <p class="muted" style="margin:6px 0 0;font-size:11.5px">现在只监听 127.0.0.1，别的机器连不上。
           共享后：同网段的人用<b>令牌</b>管理，其他 AI 只需<b>入网码</b>——两套凭证分开，吊销某个 AI 不影响其他人。</p>`}`)}
    ${step(2, "入网码（其他 AI 凭它自助加入，不需要管理员令牌）", `
      ${info.join_enabled
        ? `<div class="gw-big-code"><code>${esc(info.join_token)}</code>
             <button class="small copy-btn" data-gwcopy="${esc(info.join_token)}">复制</button>
             <button class="small" id="gwRotateJoin" title="换一个新入网码，旧码立即作废">轮换</button></div>`
        : `<div class="row" style="margin:6px 0 0"><span class="muted">未开启</span>
             <button class="small primary" id="gwGenJoin">生成入网码</button></div>`}`)}
    ${step(3, "把介入提示词发给 AI（整段复制发给它，它自己完成入网 → 领题 → 开环境 → 写过程）", `
      <div class="row" style="margin:6px 0 0">
        <button class="primary" id="gwCopyBrief">📋 复制完整介入提示词</button>
        <button id="gwPreviewBrief">👁 预览</button>
        <button id="gwCopyJoinCmd" title="只复制入网那一条 curl 命令">只复制入网命令</button>
      </div>
      <p class="muted" style="margin:6px 0 0;font-size:11.5px">
        提示词由服务端实时生成：接入地址、入网码、当前比赛（${esc(S.comp?.name || S.dir || "")}）都已填好。
        内容依次是：入网 → 自检/打标签/心跳 → 领题（含同题共解）→ 题目容器环境 → 登记假设/尝试/证据/flag 候选 → 交接，附协作规则。</p>`)}
    <div class="gw-step"><span class="n">✓</span><div>
      <div class="t">AI 接入后会出现在名册里</div>
      <div class="d">在「👥 名册」页签能看到它的编号（AI1/AI2…）、标签、心跳与认领的题目；密钥泄露时在那里吊销。
        <button class="small" id="gwGotoRoster" style="margin-left:6px">查看名册</button></div>
    </div></div>
    <details class="gw-help"><summary>⌨ 命令速查（AI 要执行的接口清单，可直接贴给 AI）</summary>
      <div class="row" style="margin:8px 0 6px">
        <button class="small" id="gwCopyRef">📋 复制</button>
        <span class="muted" style="font-size:11.5px">与上面的介入提示词是同一份内容（服务端唯一模板）</span>
      </div>
      <pre class="out" id="gwRefOut" style="max-height:46vh;white-space:pre-wrap">展开中加载…</pre>
    </details>
    ${on ? `<details class="gw-help"><summary>⚙ 管理</summary>
      <div class="row" style="margin:8px 0 0">
        <button class="small danger" id="gwShareOff">■ 停止共享（回到仅本机；令牌/入网码/已入网 AI 的密钥都保留）</button>
      </div></details>` : ""}
  </div>`;

  const gen = () => sharePost("/api/agent-gw/join-token", { rotate: true });
  const onGen = async () => {
    const r = await gen();
    if (r.ok) { _inviteCache.at = 0; toast("入网码已生成 ✓"); renderBoard2(); }
    else toast(r.error || "生成失败", true);
  };
  const g1 = document.getElementById("gwGenJoin");
  if (g1) g1.onclick = onGen;
  const rot = document.getElementById("gwRotateJoin");
  if (rot) rot.onclick = async () => {
    if (!confirm("轮换后旧入网码立即失效（已加入的 AI 不受影响，它们用的是各自的密钥）。继续？")) return;
    const r = await gen();
    if (r.ok) { _inviteCache.at = 0; toast("入网码已轮换，旧码作废 ✓"); renderBoard2(); }
    else toast(r.error || "轮换失败", true);
  };
  const guard = async (fn) => {
    try { await fn(); }
    catch (e) { toast(`拿不到介入提示词：${e.message}`, true); }
  };
  const cp = document.getElementById("gwCopyBrief");
  if (cp) cp.onclick = () => guard(async () => {
    copyText(await loadInvite(), "完整介入提示词已复制，直接发给其他 AI ✓");
  });
  const jc = document.getElementById("gwCopyJoinCmd");
  if (jc) jc.onclick = () => guard(async () => {
    const text = await loadInvite();
    const line = text.split("\n").find((l) => l.includes("agent-gw/join") && l.startsWith("curl")) || "";
    if (!line) throw new Error("提示词里没找到入网命令");
    copyText(line, "入网命令已复制 ✓");
  });
  const pv = document.getElementById("gwPreviewBrief");
  if (pv) pv.onclick = () => guard(async () => {
    const text = await loadInvite();
    openModal(`<h3>AI 介入提示词 <span class="muted" style="font-weight:400;font-size:12px">服务端实时生成 · 地址 / 入网码 / 当前比赛已填</span></h3>
      <pre class="out" id="inviteOut" style="max-height:56vh;white-space:pre-wrap"></pre>
      <div class="row" style="margin-top:10px">
        <button id="inviteCopy" class="primary">📋 复制全文</button>
        <button id="inviteClose">关闭</button>
      </div>`);
    $("#inviteOut").textContent = text;
    $("#inviteCopy").onclick = () => copyText(text, "已复制 ✓");
    $("#inviteClose").onclick = closeModal;
  });
  const ref = host.querySelector("details.gw-help");
  if (ref) ref.ontoggle = () => {
    if (!ref.open) return;
    const out = document.getElementById("gwRefOut");
    guard(async () => { out.textContent = await loadInvite(); });
  };
  const cr = document.getElementById("gwCopyRef");
  if (cr) cr.onclick = () => guard(async () => copyText(await loadInvite(), "已复制 ✓"));
  const go = document.getElementById("gwGotoRoster");
  if (go) go.onclick = () => document.querySelector("#b2Subtabs [data-b2='roster']")?.click();
  // R194：地址卡片点击 = 设为推荐地址（服务端校验须为本机网卡）
  host.querySelectorAll("[data-gwurl]").forEach((el) => {
    el.onclick = async (e) => {
      if (e.target.closest("[data-gwcopy]")) return;
      const url = el.dataset.gwurl;
      const r = await sharePost("/api/share/base-url", { url });
      if (r.ok) {
        _inviteCache.at = 0;
        toast(`推荐地址 → ${url}`);
        window.dispatchEvent(new CustomEvent("wb-share-changed", { detail: { exposed: true } }));
        renderBoard2();
      } else toast(r.error || "切换失败", true);
    };
  });
  host.querySelectorAll("[data-gwcopy]").forEach((b) => {
    b.onclick = () => copyText(b.dataset.gwcopy, "已复制 ✓");
  });
  // R170：一键开关局域网共享（热切换，免重启进程）——切换会换监听套接字，
  // 先应答后 0.25s 执行；前端轮询 join-info 等落地（连接会瞬断重连）
  const doShare = async (enabled, btn) => {
    const label = btn.textContent;
    btn.disabled = true; btn.textContent = "切换中…";
    try {
      const r = await sharePost("/api/share", { enabled });
      if (!r.ok) throw new Error(r.error || "切换失败");
      if (r.token) localStorage.setItem("wb.token", r.token);  // 新令牌存下，会话过期可静默续期
      for (let i = 0; i < 20; i++) {
        await new Promise((res) => setTimeout(res, 500));
        try {
          const ji = await api("/api/agent-gw/join-info");
          if (ji._guestDenied) throw new Error("需要管理员会话");
          if (!!ji.exposed === enabled) {
            _inviteCache.at = 0;
            toast(enabled
              ? `局域网共享已开启 ✓ 地址 ${ji.base_url}`
              : "已停止共享，回到仅本机 ✓");
            window.dispatchEvent(new CustomEvent("wb-share-changed",
              { detail: { exposed: enabled } }));
            renderBoard2();
            return;
          }
        } catch { /* 切换窗口期连接瞬断，继续轮询 */ }
      }
      throw new Error("切换超时（看启动窗口日志确认端口/防火墙）");
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false; btn.textContent = label;
    }
  };
  const onBtn = document.getElementById("gwShareOn");
  if (onBtn) onBtn.onclick = () => {
    if (!confirm("开启后本机端口将对局域网开放（自动启用访问令牌）。继续？")) return;
    doShare(true, onBtn);
  };
  const offBtn = document.getElementById("gwShareOff");
  if (offBtn) offBtn.onclick = () => {
    if (!confirm("停止后局域网内将无法访问（已入网 AI 的密钥保留，下次开启即恢复）。继续？")) return;
    doShare(false, offBtn);
  };
}

/* 非管理员看到的接入页：共享状态照常可看（不是秘密），管理操作需要登录。
 * 服务器本机的浏览器会自动登录，走不到这里；这里服务的是「其他电脑上的管理员」。 */
async function renderGwShareGuest(host, info) {
  const hello = await api("/api/agent-gw/hello").catch(() => null);
  const on = !!(hello && hello.exposed);
  const base = (hello && hello.base_url) || "";
  host.innerHTML = `<div class="panel gw-share${on ? " on" : ""}">
    <div class="row" style="justify-content:space-between;margin-bottom:10px">
      <h3 style="margin:0">让其他 AI 接入 <span class="muted">${on ? "局域网共享中" : "当前仅本机"}</span></h3>
      <span class="badge" style="--b-c:${on ? "#34d399" : "#94a3b8"}">${on ? "🟢 已开放" : "未开放"}</span>
    </div>
    ${on && base ? `<div class="gw-big-code"><code>${esc(base)}</code>
      <button class="small copy-btn" data-gwcopy="${esc(base)}">复制</button></div>` : ""}
    <div class="gw-step" style="margin-top:12px"><span class="n">🔑</span><div>
      <div class="t">管理操作需要管理员登录</div>
      <div class="d">入网码、介入提示词、开关共享、注册/吊销 AI 只对管理员开放。
        在<b>运行工作台的那台电脑</b>上打开本页会自动登录；在其他电脑上请输入启动窗口里「令牌」一行的访问令牌。</div>
      <div class="row" style="margin-top:8px;flex-wrap:wrap">
        <input id="gwLoginToken" type="password" autocomplete="off" spellcheck="false" aria-label="访问令牌"
          placeholder="访问令牌（wb_ 开头）" style="flex:1 1 200px;min-width:0">
        <button class="small primary" id="gwLogin">🔑 登录为管理员</button>
      </div>
      <div id="gwLoginErr" class="muted" style="margin-top:6px;font-size:11.5px">${esc(info?.error && !info._guestDenied ? info.error : "")}</div>
    </div></div>
  </div>`;
  host.querySelectorAll("[data-gwcopy]").forEach((b) => { b.onclick = () => copyText(b.dataset.gwcopy, "已复制 ✓"); });
  const lg = document.getElementById("gwLogin");
  // R215：令牌改在页内的输入框里填（回车或点按钮）。此前点按钮弹的是浏览器原生的 prompt()——
  // 输入的内容看得见、没法粘贴后核对，也和 R214「不用浏览器弹窗要参数」不一致
  const login = async () => {
    const input = document.getElementById("gwLoginToken");
    const t = (input?.value || "").trim();
    if (!t) { toast("请输入访问令牌", true); input?.focus(); return; }
    lg.disabled = true;
    if (await loginWithToken(t)) {
      toast("已登录为管理员 ✓");
      _inviteCache.at = 0;
      window.dispatchEvent(new CustomEvent("wb-share-changed", { detail: { exposed: on } }));
      renderBoard2();
    } else {
      document.getElementById("gwLoginErr").textContent = "令牌无效——请核对启动窗口里的「令牌」一行（wb_ 开头）";
      lg.disabled = false;
    }
  };
  if (lg) {
    lg.onclick = login;
    document.getElementById("gwLoginToken")?.addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
  }
}
