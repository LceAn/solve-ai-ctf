/* ---------------- ⑦ 文档 / WP ---------------- */
import { S } from "../state.js";
import { $, $$, esc, fmtSize, toast, openModal, closeModal } from "../ui.js";
import { api, post } from "../api.js";
import { loadCompetition } from "../app.js";
import { mdRender } from "../md.js";
import { chOf } from "./detail.js";

const downloadUrl = (path) =>
  `/api/file?dir=${encodeURIComponent(S.dir)}&path=${encodeURIComponent(path)}&download=1`;

export function renderDocs() {
  const view = $("#docView");
  // R215：没选比赛时此前停在上一场比赛的列表上
  if (!S.comp) {
    ["#docList", "#artifactList", "#caseDocList", "#caseArtifactList"].forEach((id) => { $(id).innerHTML = ""; });
    view.innerHTML = `<div class="empty-state fill"><b>还没有可用的比赛</b><p>用顶部的比赛选择器新建或导入一场比赛。</p></div>`;
    return;
  }
  bindExport();
  if (view && !view.innerHTML.trim()) {
    view.innerHTML = `<div class="empty-state fill"><b>未选择文档</b>
      <p>从左侧列表选择一份 writeup 或复盘文档，这里会渲染 Markdown。</p></div>`;
  }
  const row = (path, label, size, icon = "·", kind = "doc") =>
    `<div class="trow ${kind}" data-p="${esc(path)}"><span>${icon}</span><span style="flex:1">${esc(label)}</span>
     <span class="sz">${fmtSize(size)}</span>
     ${kind === "binary" ? `<a class="dl" href="${downloadUrl(path)}" download title="下载 ${esc(label)}"
        aria-label="下载 ${esc(label)}">⬇</a>` : ""}</div>`;
  $("#docList").innerHTML = (S.comp.docs || []).map((d) =>
    row(`docs/${d.name}`, d.name, d.size)).join("") || "<p class='muted'>比赛级 docs/ 为空。</p>";
  // R215：附件（压缩包 / 图片 / 安装包…）此前点了只会得到一句「二进制文件不支持预览」——现在带下载入口
  $("#artifactList").innerHTML = (S.comp.artifacts || []).map((a) =>
    row(`artifacts/${a.name}`, a.name, a.size, "◆", "binary")).join("") || "<p class='muted'>比赛级 artifacts/ 为空。</p>";

  const tree = S.caseData?._tree || [];
  const caseDocs = tree.filter((f) => f.type === "file" && /\.md$/i.test(f.path || ""));
  const caseFiles = tree.filter((f) => f.type === "file" && !/\.md$/i.test(f.path || "") &&
    (/^(?:artifacts|solution)\//i.test(f.path || "") || /^(?:triage\.json|case\.json)$/i.test(f.path || "")));
  const casePrefix = S.caseDir ? `${S.caseDir}/` : "";
  $("#caseDocsTitle").textContent = S.slug ? `当前题目 WP / 复盘 · ${chOf(S.slug)?.name || S.slug}` : "当前题目 WP / 复盘";
  $("#caseArtifactsTitle").textContent = S.slug ? `当前题目附件 / 日志 · ${chOf(S.slug)?.name || S.slug}` : "当前题目附件 / 日志";
  $("#caseDocList").innerHTML = S.slug
    ? (caseDocs.map((f) => row(`${casePrefix}${f.path}`, f.path, f.size, "📄")).join("") || "<p class='muted'>该题目还没有 WP / 复盘文档。</p>")
    : "<p class='muted'>先在题目工作区选择一道题。</p>";
  // 题目工作区里的附件 / 日志多是文本（solve.py、triage.json），照旧点开预览
  $("#caseArtifactList").innerHTML = S.slug
    ? (caseFiles.map((f) => row(`${casePrefix}${f.path}`, f.path, f.size, "◆")).join("") || "<p class='muted'>该题目还没有附件或日志。</p>")
    : "<p class='muted'>先在题目工作区选择一道题。</p>";
  // R68-DOC1：新建 writeup 模态框
  const nwb = document.getElementById("newWriteupBtn");
  if (nwb) nwb.onclick = () => {
    openModal(`
      <h3>＋ 新建 writeup</h3>
      <div class="row" style="margin:0 0 8px"><label style="width:60px" class="muted">文件名</label>
        <input id="nwName" class="mono" style="flex:1" placeholder="例：day1-writeup.md（自动补 .md）"></div>
      <textarea id="nwContent" rows="8" style="width:100%" placeholder="# 标题&#10;&#10;内容…"></textarea>
      <div class="row" style="justify-content:flex-end;margin-top:8px">
        <button id="nwCancel">取消</button>
        <button id="nwCreate" class="primary">创建</button>
      </div>`);
    document.getElementById("nwCancel").onclick = closeModal;
    document.getElementById("nwCreate").onclick = async () => {
      let name = document.getElementById("nwName").value.trim();
      if (!name) { toast("请填写文件名", true); return; }
      if (!name.endsWith(".md")) name += ".md";
      const r = await post("docs.write", { name,
        content: document.getElementById("nwContent").value });
      if (r.ok) { toast(`已创建 docs/${name} ✓`); closeModal(); loadCompetition().then(renderDocs); }
      else toast(r.error || "创建失败", true);
    };
  };
  $$("#docList .trow, #caseDocList .trow, #artifactList .trow").forEach((item) => item.onclick = () => openDoc(item.dataset.p));
  // R48-F2：本地文档路径（外部目录只读浏览）
  const extHost = document.getElementById("extDocsHost") || document.querySelector("#docList")?.parentElement;
  if (extHost) {
    let host = document.getElementById("extDocsHost");
    if (!host) {
      host = document.createElement("div");
      host.id = "extDocsHost";
      extHost.appendChild(host);
    }
    if (!S.comp.docs_path) { host.innerHTML = "<p class='muted'>本地文档路径未设置（比赛管理 → 运维操作）。</p>"; }
    else {
      host.innerHTML = `<div class="muted" style="margin:8px 0 4px">本地文档路径：<span class="mono">${esc(S.comp.docs_path)}</span></div><div id="extDocList" class="muted">加载中…</div>`;
      api(`/api/docs/tree?dir=${encodeURIComponent(S.dir)}`).then((d) => {
        const list = document.getElementById("extDocList");
        if (!list) return;
        const files = (d.tree || []).filter((f) => f.type === "file");
        list.innerHTML = files.map((f) =>
          `<div class="trow" data-docs-p="${esc(f.path)}"><span>📄</span><span style="flex:1">${esc(f.path)}</span>
           <span class="sz">${fmtSize(f.size)}</span></div>`).join("") || "<p class='muted'>该目录暂无文件。</p>";
        list.querySelectorAll("[data-docs-p]").forEach((b) => b.onclick = async () => {
          try {
            const d2 = await api(`/api/docs/file?dir=${encodeURIComponent(S.dir)}&path=${encodeURIComponent(b.dataset.docsP)}`);
            // R215：外部目录里的 Markdown 也渲染着读（此前一律塞进 <pre>，和左侧的 writeup 两副样子）
            const body = /\.md$/i.test(b.dataset.docsP) && !d2.binary
              ? `<div class="md" style="max-height:60vh;overflow:auto">${mdRender(d2.content || "")}</div>`
              : `<pre class="out" style="max-height:60vh;overflow:auto">${esc(d2.content || d2.note || "")}</pre>`;
            openModal(`<h3>${esc(b.dataset.docsP)}</h3>${body}
              <div class="row" style="justify-content:flex-end;margin-top:8px"><button id="docClose" class="primary">关闭</button></div>`);
            document.getElementById("docClose").onclick = closeModal;
          } catch (err) { toast(err.message, true); }
        });
      }).catch(() => { const l = document.getElementById("extDocList"); if (l) l.innerHTML = "<p class='muted'>加载失败。</p>"; });
    }
  }

}
export async function openDoc(relPath) {
  const view = $("#docView");
  view.innerHTML = "<p class='muted'>加载中…</p>";
  try {
    const r = await api(`/api/file?dir=${encodeURIComponent(S.dir)}&path=${encodeURIComponent(relPath)}`);
    if (r.binary) {
      // 附件（压缩包 / 图片 / 安装包）：看不了就下载——此前这里只有一句「二进制文件不支持预览。」
      view.innerHTML = `<p class="muted">这是二进制附件，不能在页面里预览。
        <a href="${downloadUrl(relPath)}" download>下载 ${esc(relPath.split("/").pop())}（${fmtSize(r.size)}）</a></p>`;
      return;
    }
    view.innerHTML = mdRender(r.content);
    view.dataset.open = relPath;
  } catch (e) { view.innerHTML = `<p style="color:var(--red)">读取失败：${esc(e.message)}</p>`; }
}


/* R162：一键打包交付（writeup + case + 复盘报告，flag 脱敏） */
function bindExport() {
  const btn = $("#exportPkgBtn");
  if (!btn || btn.dataset.bound) return;
  btn.dataset.bound = "1";
  btn.onclick = async () => {
    const host = $("#exportResult");
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "打包中…";
    try {
      const scope = $("#exportScope");
      const arts = document.getElementById("exportArtifacts");
      const r = await post("competition.export",
        { dir: S.dir, solved_only: scope && scope.value === "solved",
          include_artifacts: !!(arts && arts.checked) });
      const pkg = r.package;
      if (r.ok && pkg) {
        const mb = (pkg.bytes / 1048576).toFixed(2);
        const url = `/api/export/download?dir=${encodeURIComponent(S.dir)}&name=${encodeURIComponent(pkg.name)}`;
        host.hidden = false;
        host.innerHTML = `<a class="dl-btn" href="${url}" download>下载 ${esc(pkg.name)}</a>
          <span class="muted">${pkg.files} 个文件 · ${mb} MB · 脱敏 ${pkg.redacted} 处</span>`;
        toast("交付包已生成 ✓", "ok");
      } else {
        toast("打包失败：" + (r.error || r.stderr || "未知错误"), true);
      }
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  };
}
