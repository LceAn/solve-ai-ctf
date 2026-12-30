/* ---------------- ⑤ 文件 / 日志 ---------------- */
import { S } from "../state.js";
import { $, esc, fmtSize } from "../ui.js";
import { api } from "../api.js";
import { chOf } from "./detail.js";

/* R215：可折叠的目录树。
   /api/tree 返回的是一张递归铺平的列表（上限 400 项），页面此前把每一行的文件名直接排成一列——
   真实比赛里是 680 多行只有文件名、看不出在哪个目录的列表，目录行点了也只显示一句「目录：xxx/」。
   现在按目录逐层展开：点开哪个目录才去取它下面有什么，每个目录拿到的都是完整的一份。 */
const EXPANDED = new Set();        // 展开着的目录（相对当前根目录，不带斜杠）；换根目录时清空
const TREE_LIMIT = 400;            // 与 wb_core.file_tree 的默认上限一致：到了上限说明没列全

const join = (a, b) => (a ? a + "/" : "") + b;
const fullPathOf = (rel) => (S.fileRoot ? S.fileRoot + "/" : "") + rel;

/** 某个目录的直接子项（目录在前、文件在后，服务端已排好序）。rel 为空串 = 当前根目录本身。 */
async function listDir(rel) {
  const rows = await api(`/api/tree?dir=${encodeURIComponent(S.dir)}&path=${encodeURIComponent(rel ? fullPathOf(rel) : (S.fileRoot || "."))}`)
    .then((r) => r.tree || []).catch(() => null);
  if (rows === null) return null;
  return { kids: rows.filter((f) => !f.path.includes("/")), truncated: rows.length >= TREE_LIMIT };
}

function dirBox(rel, name) {
  const open = EXPANDED.has(rel);
  return `<div class="fdir${open ? " open" : ""}" data-dir="${esc(rel)}">
    <button type="button" class="trow dir" aria-expanded="${open}" title="${open ? "收起" : "展开"} ${esc(name)}">
      <span class="caret" aria-hidden="true">${open ? "▾" : "▸"}</span>
      <span class="fname">${esc(name)}</span>
    </button>
    <div class="fkids" ${open ? "" : "hidden"}></div>
  </div>`;
}

function fileRow(rel, name, size) {
  return `<div class="trow file" data-p="${esc(rel)}" tabindex="0" role="button" title="点击查看 ${esc(name)}">
    <span class="caret" aria-hidden="true"></span><span class="fname">${esc(name)}</span>
    <span class="sz">${fmtSize(size)}</span>
    <a class="dl" href="/api/file?dir=${encodeURIComponent(S.dir)}&path=${encodeURIComponent(fullPathOf(rel))}&download=1"
      download title="下载 ${esc(name)}" aria-label="下载 ${esc(name)}">⬇</a>
  </div>`;
}

/** 把 rel 目录的直接子项画进 host；其中已经展开着的目录接着画下一层。 */
async function fillKids(host, rel) {
  const got = await listDir(rel);
  if (!host.isConnected) return;                       // 等待期间用户已经换了根目录 / 比赛
  host.innerHTML = (got === null ? `<p class="muted">读取失败。</p>`
    : got.kids.map((f) => (f.type === "dir" ? dirBox(join(rel, f.path), f.path) : fileRow(join(rel, f.path), f.path, f.size))).join("")
      || `<p class="muted">空目录。</p>`)
    + (got && got.truncated ? `<p class="muted">这个目录下的条目超过 ${TREE_LIMIT} 个，只列出了一部分。</p>` : "");
  host.querySelectorAll(".fdir").forEach((box) => {
    if (EXPANDED.has(box.dataset.dir)) fillKids(box.querySelector(".fkids"), box.dataset.dir);
  });
}

function bindTree() {
  const tree = $("#fileTree");
  if (tree.dataset.bound) return;
  tree.dataset.bound = "1";
  tree.addEventListener("click", async (e) => {
    if (e.target.closest("a.dl")) return;              // 下载：交给链接自己
    const row = e.target.closest(".trow");
    if (!row) return;
    if (row.classList.contains("dir")) {
      const box = row.parentElement, rel = box.dataset.dir;
      const open = !EXPANDED.has(rel);
      open ? EXPANDED.add(rel) : EXPANDED.delete(rel);
      box.classList.toggle("open", open);
      row.setAttribute("aria-expanded", String(open));
      row.title = `${open ? "收起" : "展开"} ${rel.split("/").pop()}`;
      row.querySelector(".caret").textContent = open ? "▾" : "▸";
      const kids = box.querySelector(".fkids");
      kids.hidden = !open;
      if (open && !kids.dataset.loaded) {
        kids.innerHTML = `<p class="muted">读取中…</p>`;
        await fillKids(kids, rel);
        if (kids.isConnected) kids.dataset.loaded = "1";
      }
      return;
    }
    openFile(row.dataset.p);
  });
  tree.addEventListener("keydown", (e) => {            // 文件行可以用键盘打开
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest(".trow.file");
    if (!row) return;
    e.preventDefault();
    openFile(row.dataset.p);
  });
}

export async function renderFiles() {
  const sel = $("#fileCaseSelect"), tree = $("#fileTree"), meta = $("#fileMeta"), view = $("#fileView");
  if (!S.comp) {
    // R215：没选比赛时此前留一片空白
    sel.innerHTML = `<option value="">（还没有比赛）</option>`;
    tree.innerHTML = `<p class="muted">还没有可用的比赛。</p>`;
    meta.textContent = ""; view.textContent = ""; S.fileRoot = ""; EXPANDED.clear();
    return;
  }
  bindTree();
  const withCase = S.comp.challenges.filter((c) => c.case?.exists);
  const current = sel.dataset.root !== undefined ? sel.dataset.root
    : (S.slug && withCase.some((c) => c.slug === S.slug) ? (chOf(S.slug).case_dir || "cases/" + S.slug) : "");
  sel.innerHTML = `<option value="">（比赛根目录）</option>` + withCase.map((c) =>
    `<option value="${esc(c.case_dir || "cases/" + c.slug)}" ${c.case_dir === current ? "selected" : ""}>${esc(c.name)}</option>`).join("");
  sel.onchange = () => { sel.dataset.root = sel.value; renderFiles(); };
  const rootChanged = S.fileRoot !== current;
  S.fileRoot = current;
  if (rootChanged) {   // 右侧内容属于上一个目录
    EXPANDED.clear(); view.textContent = "";
    meta.textContent = "从左侧点一个文件查看内容；点目录前的 ▸ 展开。";
  }
  tree.innerHTML = `<p class="muted">读取中…</p>`;
  await fillKids(tree, "");
}

export async function openFile(relPath) {
  const meta = $("#fileMeta"), view = $("#fileView");
  const fullPath = fullPathOf(relPath);
  meta.textContent = "读取中… " + relPath;
  try {
    const r = await api(`/api/file?dir=${encodeURIComponent(S.dir)}&path=${encodeURIComponent(fullPath)}`);
    if (r.binary) { view.textContent = `（二进制文件，${fmtSize(r.size)}）\n路径：比赛/${S.dir}/${fullPath}`; meta.textContent = r.note; return; }
    meta.textContent = `比赛/${S.dir}/${fullPath} · ${fmtSize(r.size)}${r.truncated ? " · 已截断至 2MB" : ""}`;
    // R96：行号渲染 + 2000 行外截断提示（防超大文件拖死 DOM）
    const linesArr = r.content.split("\n");
    const MAXV = 2000;
    const shown = linesArr.slice(0, MAXV);
    view.innerHTML = shown.map((l, i) =>
      `<span class="ln">${i + 1}</span>${esc(l)}`).join("\n")
      + (linesArr.length > MAXV ? `\n… 共 ${linesArr.length} 行，仅显示前 ${MAXV} 行（下载按钮取全文）` : "");
  } catch (e) { meta.textContent = "读取失败：" + e.message; view.textContent = ""; }
}
