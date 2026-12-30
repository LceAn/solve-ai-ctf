/* 📶 连接监控 */
import { $, esc, fmtTime } from "../ui.js";
import { api } from "../api.js";
import { agentStatusLabel } from "../events.js";

const REFRESH_MS = 20000;

export async function renderConnections(quiet = false) {
  const host = document.getElementById("connectionsBody");
  if (!host) return;
  // quiet：后台定时刷新时不闪一下「采集中…」，等新数据到了直接替换
  if (!quiet || !host.innerHTML.trim()) host.innerHTML = "<p class='muted'>采集中…</p>";
  let d;
  try { d = await api("/api/connections"); }
  catch (e) {
    if (!quiet) host.innerHTML = `<p style="color:var(--red)">${esc(e.message)}</p>`;
    else {
      const note = document.getElementById("connMeta");
      if (note) note.textContent = `刷新失败（${new Date().toLocaleTimeString()}）：${e.message}——保留上一次的数据`;
    }
    return;
  }
  const devices = d.devices || [], agents = d.agents || [];

  const devRow = (x) => `
    <tr>
      <td class="mono">${esc(x.ip)}</td>
      <td>${x.online
        ? '<span class="badge" style="--b-c:#34d399">🟢 在线</span>'
        : '<span class="badge" style="--b-c:#64748b">离线</span>'}</td>
      <td>${(x.creds || []).map((c2) => `<span class="badge">${esc(c2)}</span>`).join(" ")}</td>
      <td>${esc(x.hits)}</td>
      <td class="muted">${esc(x.last_seen_ago)}</td>
      <td class="muted conn-ua">${esc(x.ua)}</td>
      <td class="muted mono conn-paths">${esc((x.recent_paths || []).join(" · "))}</td>
    </tr>`;

  const agentRow = (a) => `
    <tr>
      <td><b>${esc(a.tag)}</b></td>
      <td>${esc(a.name)}${a.label ? ` <span class="muted">· ${esc(a.label)}</span>` : ""}</td>
      <td>${a.online
        ? `<span class="badge" style="--b-c:#34d399">在线</span> <span class="muted">${esc(a.last_seen_ago)}</span>`
        : `<span class="badge" style="--b-c:#64748b">离线</span> <span class="muted">${esc(a.last_seen_ago)}</span>`}</td>
      <td>${esc(agentStatusLabel(a.status_display || a.status))}${a.current_slug ? ` · ${esc(a.current_slug)}` : ""}</td>
    </tr>`;

  host.innerHTML = `
    <div class="conn-meta muted" id="connMeta">更新于 ${new Date().toLocaleTimeString()} · 在本页时每 ${REFRESH_MS / 1000} 秒自动刷新</div>
    <div class="stats">
      <div class="stat" style="--stat-c:var(--green)"><b>${d.online_now}</b><span>在线设备</span></div>
      <div class="stat" style="--stat-c:var(--accent)"><b>${d.total_tracked}</b><span>累计设备</span></div>
      <div class="stat" style="--stat-c:var(--purple)"><b>${d.agents_online}</b><span>在线 AI</span></div>
      <div class="stat" style="--stat-c:var(--teal)"><b>${d.agents_total}</b><span>注册 AI</span></div>
    </div>
    <div class="panel">
      <h3>🖥️ 设备连接 <span class="muted">按 IP（120s 内有请求 = 在线；凭证类型自动识别）</span></h3>
      ${devices.length ? `<table><tr><th>IP</th><th>状态</th><th>凭证</th><th>请求数</th><th>最近</th><th>客户端</th><th>最近路径</th></tr>
        ${devices.map(devRow).join("")}</table>`
        : "<p class='muted'>暂无记录（服务启动后开始统计）。</p>"}
    </div>
    <div class="panel">
      <h3>🤖 AI 活跃 <span class="muted">按心跳（15 分钟内 = 在线）</span></h3>
      ${agents.length ? `<table><tr><th>编号</th><th>名称</th><th>心跳</th><th>状态 / 当前题</th></tr>
        ${agents.map(agentRow).join("")}</table>`
        : "<p class='muted'>暂无注册 AI。</p>"}
    </div>`;
}

/* R215：这是一页「监控」数据，此前只在切进来时取一次——挂着不动，「在线 / 离线」越放越不对。
   在本页且标签页可见时每 20 秒刷新；鼠标正停在表格上、或正在选取文字准备复制时不打断。 */
let started = false;
function startAutoRefresh() {
  if (started) return;
  started = true;
  setInterval(async () => {
    if (localStorage.getItem("wb.tab") !== "connections" || document.visibilityState !== "visible") return;
    const host = document.getElementById("connectionsBody");
    if (host && (host.matches(":hover") || String(window.getSelection()).length)) return;
    await renderConnections(true);
  }, REFRESH_MS);
}
startAutoRefresh();
