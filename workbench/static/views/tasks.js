/* ---------------- ③b 运行任务 ---------------- */
import { S } from "../state.js";
import { $, $$, esc, toast } from "../ui.js";
import { api, authHeaders, apiFetch } from "../api.js";
import { agentColor } from "./board2.js";

export const TaskUI = { selected: null, timer: null };

let deepLinkHandled = false;
// R213：页面加载后的第一次请求不带 rev。否则服务端按「没变化」返回 tasks:null，下面的就绪清单与
// 按钮禁用整段被跳过——没配置命令时「启动」按钮看起来也是可点的
let revReady = false;

// 就绪清单的一行：ok = 可用；warn = 处理后才可用；off = 可选功能未启用
function readyRow(state, name, text) {
  const icon = state === "ok" ? "✓" : state === "warn" ? "!" : "–";
  return `<div class="rdy-row rdy-${state}" title="${esc(text.replace(/<[^>]+>/g, ""))}">
    <span class="rdy-ic">${icon}</span><b>${esc(name)}</b><span class="rdy-txt">${text}</span></div>`;
}

function handleTaskDeepLink() {
  if (deepLinkHandled) return;
  deepLinkHandled = true;
  const m = new URLSearchParams(location.search).get("task");
  if (m && /^T\d+$/.test(m)) {
    TaskUI.selected = m;
    localStorage.setItem("wb.tab", "tasks");
    history.replaceState(null, "", location.pathname);  // 消费后清掉参数
  }
}

export async function renderTasks() {
  handleTaskDeepLink();
  if (!S.comp) {
    // R215：没选比赛时此前停在上一场比赛的内容上
    $("#taskCase").innerHTML = "";
    $("#taskList").innerHTML = "<p class='muted'>还没有可用的比赛。</p>";
    $("#taskMeta").textContent = "选择左侧任务查看实时输出。";
    $("#taskOut").textContent = "";
    return;
  }
  const sel = $("#taskCase");
  if (!sel.dataset.bound) {
    sel.dataset.bound = "1";
    $("#taskStart").onclick = startTask;
    $("#taskDemo").onclick = () => startTask(true);
  }
  const chs = S.comp.challenges.filter((c) => c.case?.exists);
  // R215：按比赛重建。此前只比较题数——两场比赛题数相同就还列着上一场的题目
  if (sel.dataset.dir !== S.dir || !sel.options.length || sel.options.length !== chs.length) {
    sel.dataset.dir = S.dir;
    const cur = sel.value;
    sel.innerHTML = chs.map((c) => `<option value="${esc(c.slug)}">${esc(c.name)}</option>`).join("");
    if (cur && chs.some((c) => c.slug === cur)) sel.value = cur;
  }
  let data;
  try {
    // R89：带 rev 轻量轮询——存储未变时服务端返回 tasks:null，跳过重渲染
    const prevRev = revReady ? (localStorage.getItem("wb.tasksrev") || "") : "";
    data = await api(`/api/tasks${prevRev ? `?rev=${encodeURIComponent(prevRev)}` : ""}`);
    if (data.tasks === null) { if (TaskUI.timer) clearTimeout(TaskUI.timer);
      TaskUI.timer = setTimeout(renderTasks, 1500); return; }
    revReady = true;
    if (data.rev) localStorage.setItem("wb.tasksrev", data.rev);
  }
  catch (e) { $("#taskAgentState").textContent = "任务服务不可用：" + e.message; return; }
  const taskStart = $("#taskStart");
  taskStart.disabled = !data.agent_cmd;
  taskStart.title = data.agent_cmd ? "使用 server 配置的命令模板启动求解任务" : "启动 server 时加 --agent-cmd，或设置 WB_AGENT_CMD";
  taskStart.textContent = data.agent_cmd ? "启动" : "启动（需配置命令）";
  // R213：三项前提做成「就绪清单」。此前是三段小字警告堆在一起，首次进来不知道该先做什么
  const agentRow = readyRow(data.agent_cmd ? "ok" : "warn", "求解命令",
    data.agent_cmd ? "已配置，可以直接启动"
                   : "未配置——启动 server 时加 <code>--agent-cmd \"...\"</code>（占位符 {prompt_file} {case_dir}）；在此之前可以先运行下方的演示 Agent");
  $("#taskAgentState").innerHTML = `<div class="rdy-list">${agentRow}</div>`;
  const demoBtn = $("#taskDemo");
  if (demoBtn) {
    demoBtn.disabled = data.demo_agent === false || !chs.length;
    demoBtn.title = demoBtn.disabled ? "暂无已初始化的题目 case" : "运行内置演示 Agent：只读取提示词并输出阶段日志，不提交 flag";
  }
  // 沙箱状态（Docker + 镜像）
  api("/api/sandbox").then((s) => {
    const docker = s.docker_ok
      ? (s.image_ok
          ? ["ok", `Docker ${esc(s.docker_ver)} · 按类别选镜像（${Object.keys(s.images || {}).length} 类） · 网络默认 <code>${esc(s.network)}</code>`]
          : ["warn", `Docker ${esc(s.docker_ver)} 正常，但镜像 <code>${esc(s.image)}</code> 未构建——到「环境」页构建，或见 docker/README.md`])
      : ["off", `引擎没有在运行，沙箱执行不可用——${esc(s.docker_hint || "请先启动 Docker Desktop")}。不用沙箱（宿主直跑）可以忽略`];
    const gw = s.upstream_configured
      ? (s.gateway ? ["ok", `已开启（已发令牌 ${s.gateway_tokens}，流量 ${(s.gateway_bytes / 1024).toFixed(1)}K）`]
                   : ["off", "上游已配置，派发任务时按需勾选"])
      : ["off", `未配置上游（${esc(s.upstream_key_env || "OPENAI_API_KEY")}）——容器里的 AI 要调模型时才需要`];
    // 三行同属一张清单：求解命令 → Docker 沙箱 → 模型网关（沙箱状态取不到时只留第一行）
    $("#taskAgentState").innerHTML = `<div class="rdy-list">${agentRow}${readyRow(docker[0], "Docker 沙箱", docker[1])}${readyRow(gw[0], "模型网关", gw[1])}</div>`;
  }).catch(() => {});
  const list = $("#taskList");
  const rows = data.tasks.filter((t) => !S.dir || t.dir === S.dir);
  list.innerHTML = rows.map((t) => `
    <div class="task-row ${TaskUI.selected === t.id ? "on" : ""}" data-id="${esc(t.id)}">
      <span class="dot s-${t.status === "running" ? "in_progress" : t.status === "done" || t.status === "submitted" ? "solved" : t.status === "failed" || t.status === "lost" ? "blocked" : "new"}"></span>
      <span class="tid">${esc(t.id)}</span>
      <span style="flex:1">${esc(t.slug)}</span>
      <span class="agent-tag" style="background:${agentColor(t.agent)}">${esc(t.agent || "solver")}</span>
      ${t.container ? `<span class="badge" style="--b-c:#58a6ff" title="${esc(t.container)}">📦 沙箱</span>` : ""}
      <span class="badge" style="--b-c:${t.status === "running" ? "#fbbf24" : t.status === "done" ? "#34d399" : "#f87171"}">${esc(taskStatusLabel(t.status))}</span>
      <span class="muted" style="font-size:11px">${esc((t.started || "").slice(11, 16))}${t.finished ? "→" + esc(t.finished.slice(11, 16)) : ""}</span>
      ${t.status === "running" ? `<button class="small" data-stop="${esc(t.id)}">停止</button>` : ""}
      ${t.status === "failed" && t.slug && !String(t.slug).startsWith("env-") && t.agent !== "flag-agent" ? `<button class="small" data-retry="${esc(t.id)}">重派</button>` : ""}
    </div>`).join("") || `<div class="empty"><div class="big">🛰️</div>尚无任务：选择题目后「启动」派发求解器。</div>`;
  $$("#taskList .task-row").forEach((row) => row.onclick = () => selectTask(row.dataset.id));
  // R215：没选任务时输出区的搜索 / 下载是两个没用的控件，置灰
  ["#taskOutSearch", "#taskOutDownload"].forEach((id) => { $(id).disabled = !TaskUI.selected; });
  $$("#taskList button[data-retry]").forEach((b) => b.onclick = async (e) => {
    e.stopPropagation();
    const id = b.dataset.retry;
    const task = (data.tasks || []).find((x) => x.id === id);
    if (!task) return;
    const r = await apiFetch("/api/task/start", { method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ dir: task.dir, slug: task.slug, sandbox: !!task.sandbox }) })
      .then((x) => x.json()).catch((err) => ({ ok: false, error: String(err) }));
    if (r.ok) { toast(`重派 ${task.slug} ✓（任务 ${r.task.id}）`); selectTask(r.task.id); renderTasks(); }
    else toast(r.error || "重派失败", true);
  });
  $$("#taskList button[data-stop]").forEach((b) => b.onclick = async (e) => {
    e.stopPropagation();
    if (!confirm("确认停止该任务？")) return;
    await apiFetch("/api/task/stop", { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ id: b.dataset.stop }) });
    renderTasks();
  });
  if (TaskUI.selected) pollTaskOutput();
}

export const TASK_STATUS_LABELS = { running: "运行中", done: "已完成", failed: "失败", lost: "已丢失", submitted: "已提交" };
export const taskStatusLabel = (status) => TASK_STATUS_LABELS[String(status || "")] || String(status || "未知");

export function selectTask(id) { TaskUI.selected = id; renderTasks(); }

export async function startTask(demo = false) {
  const slug = $("#taskCase").value;
  if (!slug) return toast("请先选择题目", true);
  const demoBtn = $("#taskDemo");
  const startBtn = $("#taskStart");
  if (demo) { if (demoBtn) demoBtn.disabled = true; }
  else if (startBtn) startBtn.disabled = true;
  let r;
  try {
    const res = await apiFetch("/api/task/start", { method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ dir: S.dir, slug, agent: $("#taskAgent").value.trim(),
                             demo,
                             sandbox: $("#taskSandbox")?.checked || false,
                             gateway: $("#taskGateway")?.checked || false }) });
    r = await res.json();
  } catch (e) {
    r = { ok: false, error: `任务服务不可达：${e.message || e}` };
  }
  if (demoBtn) demoBtn.disabled = false;
  if (startBtn) startBtn.disabled = false;
  if (r.ok) {
    toast(`${demo ? "演示 Agent" : "任务"} ${r.task.id} 已启动 ✓${r.sandbox ? "（Docker 沙箱）" : ""}`);
    TaskUI.selected = r.task.id;
    renderTasks();
  } else {
    toast(r.error || "启动失败", true);
    // Re-read the server capability so a transient error cannot leave the
    // real-start button in the wrong enabled/disabled state.
    renderTasks();
  }
}

let taskOutBound = false;
function bindTaskOutTools() {
  if (taskOutBound) return;
  taskOutBound = true;
  const search = document.getElementById("taskOutSearch");
  if (search) search.oninput = () => pollTaskOutput();
  const dl = document.getElementById("taskOutDownload");
  if (dl) dl.onclick = () => {
    const blob = new Blob([TaskUI.lastOutput || ""], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${TaskUI.selected || "task"}.log`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
}

let taskPollBusy = false;
export async function pollTaskOutput() {
  bindTaskOutTools();
  if (taskPollBusy || !TaskUI.selected) return;
  taskPollBusy = true;
  try {
    const r = await api(`/api/task/tail?id=${encodeURIComponent(TaskUI.selected)}`);
    if (TaskUI.selected === r.task.id) {
      $("#taskMeta").innerHTML =
        `<span class="mono">${esc(r.task.id)}</span> · ${esc(r.task.slug)} · ` +
        `<span class="badge" style="--b-c:${r.task.status === "running" ? "#fbbf24" : r.task.status === "done" ? "#34d399" : "#f87171"}">${esc(taskStatusLabel(r.task.status))}</span>` +
        (r.task.exit !== undefined ? ` · exit=${esc(r.task.exit)}` : "") +
        (r.task.container ? ` · <span title="${esc(r.task.container)}">📦 沙箱</span>` : "") +
        `<br><span class="muted" style="font-size:11px">${esc(r.task.command)}</span>`;
      // R58-T1：输出渲染——搜索词高亮（mark 包裹）+ 自动滚动可暂停 + 下载按钮
      const q = esc(($("#taskOutSearch")?.value || "").trim());  // R141：对查询词同样 esc（内容已 esc）
      let html = esc(r.output || "（暂无输出）");
      if (q) {
        // R180：标准正则转义集——旧手写集漏 [ ] -，搜索"["直接 SyntaxError 被
        // 下方 catch 静默吞掉，输出区永远停在旧内容（与 R176 kb.js 同源 bug 的漏网处）
        const safe = q.replace(/[.*+?^${}()|[\]\\-]/g, "\\$&");
        html = html.replace(new RegExp(safe, "gi"), (m) => `<mark>${m}</mark>`);
      }
      TaskUI.lastOutput = r.output || "";
      $("#taskOut").innerHTML = html;
      const box = $("#taskOut");
      if ($("#taskOutAutoScroll")?.checked) box.scrollTop = box.scrollHeight;
    }
  } catch (e) {
    // R180：不再静默——输出区停在旧内容而无提示，用户无从得知轮询已断
    const el = $("#taskMeta");
    if (el && TaskUI.selected) el.innerHTML += `<span class="muted" style="font-size:11px"> · 轮询中断：${esc(e.message || e)}</span>`;
  }
  taskPollBusy = false;
  if (localStorage.getItem("wb.tab") === "tasks") {
    clearTimeout(TaskUI.timer);
    TaskUI.timer = setTimeout(() => { renderTasks(); }, 1500);
  }
}
