/* ---------------- ⑪ 资源库 ---------------- */
import { S } from "../state.js";
import { $, $$, esc, toast, copyText } from "../ui.js";
import { api } from "../api.js";
import { openModal, closeModal } from "../ui.js";
import { mdRender } from "../md.js";

let PROMPT_BUFFER = "";

export async function renderResources() {
  const body = $("#resourcesBody");
  if (!S.comp) { body.innerHTML = "<p class='muted'>没有可用的比赛目录。</p>"; return; }
  S.resKind = localStorage.getItem("wb.resKind") || "all";
  S.resQ = localStorage.getItem("wb.resQ") || "";
  body.innerHTML = `
    <div class="res-toolbar">
      <input id="resQuery" type="search" value="${esc(S.resQ)}"
        placeholder="搜索 references / writeup / 外部链接…" aria-label="搜索资源">
      <div class="res-kind-tabs" role="tablist" aria-label="资源类型">
        ${[["all", "全部"], ["reference", "📘 参考"], ["writeup", "📄 WP"], ["external", "🔗 外部"], ["external_kb", "📚 外部库"]].map(([k, l]) =>
          `<button data-kind="${k}" class="${S.resKind === k ? "on" : ""}" role="tab" aria-selected="${S.resKind === k}">${l}</button>`
        ).join("")}
      </div>
      <button id="resSearch" class="primary">检索</button>
      <button id="resPrompt" class="small" title="查看已加入提示词的内容" aria-label="提示词缓冲区">提示词 (${PROMPT_BUFFER.length})</button>
    </div>
    <div id="resResults"></div>`;
  const q = $("#resQuery");
  q.value = S.resQ;
  q.oninput = (e) => { S.resQ = e.target.value; localStorage.setItem("wb.resQ", S.resQ); };
  q.onkeydown = (e) => { if (e.key === "Enter") doSearch(); };
  $("#resSearch").onclick = () => doSearch();
  $$("#resToolbar .res-kind-tabs button, #resourcesBody .res-kind-tabs button").forEach((b) => b.onclick = () => {
    S.resKind = b.dataset.kind;
    localStorage.setItem("wb.resKind", S.resKind);
    $$("#resourcesBody .res-kind-tabs button").forEach((x) => {
      const on = x.dataset.kind === S.resKind;
      x.classList.toggle("on", on);
      x.setAttribute("aria-selected", on ? "true" : "false");
    });
    doSearch();
  });
  $("#resPrompt").onclick = () => {
    import("../ui.js").then(({ openModal, closeModal }) => {
      openModal(`
        <h3 id="modalTitle">📋 提示词缓冲区</h3>
        <p class="muted">已加入 ${PROMPT_BUFFER.length} 字符。复制后粘贴到「知识库 / 提示词」生成器或 Agent 输入。</p>
        <pre class="out" style="max-height:50vh">${esc(PROMPT_BUFFER) || "（空）"}</pre>
        <div class="row" style="margin-top:10px">
          <button id="pbCopy" class="primary">复制</button>
          <button id="pbClear" class="small">清空</button>
          <button id="pbClose" class="small">关闭</button>
        </div>`);
      $("#pbCopy").onclick = () => copyText(PROMPT_BUFFER, "提示词缓冲区");
      $("#pbClear").onclick = () => { PROMPT_BUFFER = ""; closeModal(); renderResources(); };
      $("#pbClose").onclick = closeModal;
    });
  };
  // R213：一进来就列出全部资源。此前没有关键词就摆一个空态，还写着「点击『全部』浏览」——
  // 「全部」本来就选着，再点一下还是同一个空态
  doSearch();
}

async function doSearch() {
  const results = $("#resResults");
  const q = (S.resQ || "").trim();
  results.innerHTML = `<div class="res-grid">${Array.from({ length: 4 }, () => `<div class="skeleton skeleton-card" style="height:120px"></div>`).join("")}</div>`;
  try {
    const r = await api(`/api/resources?q=${encodeURIComponent(q)}&kind=${S.resKind}&dir=${encodeURIComponent(S.dir || "")}`);
    renderResults(r, q);
  } catch (e) {
    results.innerHTML = `<div class="panel" style="color:var(--red)">检索失败：${esc(e.message)}</div>`;
  }
}

function renderResults(r, q) {
  const results = $("#resResults");
  const hits = r.hits || [];
  const kindMeta = {
    reference: { color: "var(--accent)", label: "参考" },
    writeup: { color: "var(--purple)", label: "WP" },
    external: { color: "var(--teal)", label: "外部" },
    external_kb: { color: "var(--orange)", label: "外部库" },
  };
  results.innerHTML = hits.length ? `
    <div class="muted" style="margin:0 0 12px">${r.browse
      ? `共 ${hits.length} 条资源（输入关键词可检索正文）`
      : `${hits.length} 条命中${S.resKind !== "all" ? ` · 类型：${esc(kindMeta[S.resKind]?.label || S.resKind)}` : ""}`}</div>
    <div class="res-grid">
      ${hits.map((h) => {
        const km = kindMeta[h.kind] || { color: "var(--muted)", label: h.kind || "?" };
        // 浏览模式 line 是「哪道题 · 哪份文档」，直接当标题；检索模式仍用文件名
        const title = h.title || (r.browse ? h.line : "") || h.file || h.source || h.url || "未命名";
        const snippet = (h.context || []).join("\n").slice(0, 280);
        // R213：外链的地址在 source 里（此前只读不存在的 h.url，「打开」按钮从不显示）
        const href = h.kind === "external" && /^https?:\/\//.test(String(h.source || h.url)) ? (h.source || h.url) : null;
        const fileLabel = h.file || (r.browse ? "" : h.source);
        return `<div class="res-card" style="--oc:${km.color}">
          <div class="res-kind">${esc(km.label)}</div>
          <div class="res-title">${esc(title)}</div>
          ${h.category ? `<div class="res-meta">分类：${esc(h.category)}</div>` : ""}
          ${snippet ? `<pre class="res-snippet">${esc(snippet)}</pre>` : ""}
          <div class="res-meta">${fileLabel ? `📄 ${esc(fileLabel)}:${h.line_no ?? h.line ?? ""}` : ""}
            ${!r.browse && h.score !== undefined ? ` · score=${h.score}` : ""}</div>
          <div class="res-actions">
            <button class="small" data-prompt="${esc(title + (snippet ? "\n" + snippet : ""))}" aria-label="加入提示词">＋ 提示词</button>
            ${h.rel && h.kind === "writeup" ? `<button class="small" data-read="${esc(h.rel)}" data-title="${esc(title)}">📄 阅读</button>` : ""}
            ${href ? `<a href="${esc(href)}" target="_blank" rel="noreferrer" class="small" style="display:inline-block;padding:3px 10px;font-size:12px;border-radius:7px;background:var(--bg4);border:1px solid var(--border2);color:var(--fg)">打开 ↗</a>` : ""}
          </div>
        </div>`;
      }).join("")}
    </div>` : `<div class="empty"><div class="big">🔎</div>
      <strong>没有命中</strong>
      <div class="muted">试试更宽泛的关键词，或把资源类型切到「全部」</div></div>`;
  // R213：比赛里的 writeup 直接弹窗阅读（此前只能看到三行摘要）
  $$("#resResults [data-read]").forEach((b) => b.onclick = async () => {
    try {
      const f = await api(`/api/file?dir=${encodeURIComponent(S.dir || "")}&path=${encodeURIComponent(b.dataset.read)}`);
      openModal(`<h3 id="modalTitle">${esc(b.dataset.title)}</h3>
        <div class="md" style="max-height:70vh;overflow:auto">${mdRender(f.content || "")}</div>
        <div class="row" style="margin-top:10px"><button class="small" id="resReadClose">关闭</button></div>`);
      $("#resReadClose").onclick = closeModal;
    } catch (e) { toast(`读取失败：${e.message}`, "err"); }
  });
  $$("#resResults [data-prompt]").forEach((b) => b.onclick = () => {
    const text = b.dataset.prompt;
    PROMPT_BUFFER += (PROMPT_BUFFER ? "\n\n---\n" : "") + text;
    toast(`已加入提示词缓冲区（${PROMPT_BUFFER.length} 字符）`, "ok");
    $("#resPrompt").textContent = `提示词 (${PROMPT_BUFFER.length})`;
  });
}
