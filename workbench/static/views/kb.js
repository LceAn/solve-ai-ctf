/* ---------------- ⑥ 知识库 / 提示词 ---------------- */
import { S } from "../state.js";
import { $, esc, toast, copyText } from "../ui.js";
import { api } from "../api.js";


// R66-K1：命中词高亮（mark 包裹当前查询词，大小写不敏感）
// R176：转义改标准正则集——旧字符集漏 [ ] - 等，查询 "[" 直接 SyntaxError 变「读取失败」
let KB_QUERY = "";
function hi(text) {
  const q = KB_QUERY.trim();
  if (!q) return text;
  const safe = q.replace(/[.*+?^${}()|[\]\\-]/g, "\\$&");
  return text.replace(new RegExp(safe, "gi"), (m) => "<mark>" + m + "</mark>");
}

export function renderKb() {
  // 结果区空态：否则进页面只有表单，下方一片空白
  const results = $("#kbResults");
  if (results && !results.innerHTML.trim()) {
    results.innerHTML = `<div class="empty-state"><b>还没有检索结果</b>
      <p>输入关键词（如 <code>堆利用</code>、<code>SSTI</code>）后回车，或点「检索」。</p></div>`;
  }
  // R55-K2：检索统计（命中率 + 零命中补洞清单）
  api("/api/kb/stats").then((st) => {
    const host = document.getElementById("kbStats");
    if (!host) return;
    // R213：一次都没检索过时此前直接 return，副标题永远停在「统计加载中…」
    if (!st.total) { host.textContent = "暂无检索记录"; }
    else host.textContent = `${st.rate}% 命中（${st.hit}/${st.total}）`;
    // R215：零命中查询从页头搬到检索框下面。此前是页头里一排不换行的徽章，一句话长的查询把整页
    // 撑出视口（390 宽下横向溢出 167px）；现在逐条列出、过长截断，点一条直接重搜
    const zero = document.getElementById("kbZero");
    if (!zero) return;
    const list = (st.zero_queries || []).slice(0, 8);
    zero.hidden = !list.length;
    zero.innerHTML = list.length ? `<b>这些查询没搜到结果</b>
      <span> · 点一条重新搜；参考库里确实没有的内容可以补进 references/</span>
      <div class="kb-zero-list">${list.map((z) =>
        `<span class="badge" role="button" tabindex="0" data-zero="${esc(z.query)}"
          title="${esc(z.query)}（出现 ${z.count} 次 · 点击重搜）">${esc(z.query)}</span>`).join("")}</div>` : "";
    zero.querySelectorAll("[data-zero]").forEach((b) => {
      const again = () => { $("#kbQuery").value = b.dataset.zero; $("#kbForm").requestSubmit(); };
      b.onclick = again;
      b.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); again(); } };
    });
  }).catch(() => {});
  const sel = $("#promptCase");
  // R215：按比赛重建。此前只在下拉为空时填一次——换了一场比赛，「生成提示词」里还列着上一场的题目
  if (S.comp && (sel.dataset.dir !== S.dir || !sel.options.length)) {
    sel.dataset.dir = S.dir;
    sel.innerHTML = S.comp.challenges.map((c) => `<option value="${esc(c.slug)}">${esc(c.name)}</option>`).join("");
  } else if (!S.comp && sel.options.length) {
    sel.dataset.dir = "";
    sel.innerHTML = "";
  }
  if (!$("#kbForm").dataset.bound) {
    $("#kbForm").dataset.bound = "1";
    $("#kbForm").onsubmit = async (e) => {
      e.preventDefault();
      KB_QUERY = $("#kbQuery").value || "";
      $("#kbResults").innerHTML = "<p class='muted'>检索中…</p>";
      const q = encodeURIComponent($("#kbQuery").value);
      const cat = $("#kbCategory").value ? "&category=" + $("#kbCategory").value : "";
      try {
        const r = await api(`/api/kb?q=${q}${cat}`);
        $("#kbResults").innerHTML = r.hits.length ? r.hits.map((h) => `
          <div class="panel"><b>${esc(h.file)}:${h.line}</b> <span class="muted">相关度 ${esc(h.score)}</span>
          <pre class="out">${hi(esc(h.context.join("\n")))}</pre></div>`).join("")
          : `<div class='empty'><div class='big'>🔍</div><strong>无命中</strong>
             <div class='muted' style='margin-top:6px'>试试更短的关键词（如 "rsa"、"pwn"），
             或切换上方分类重试。</div></div>`;
      } catch (e2) { $("#kbResults").innerHTML = `<p style="color:var(--red)">${esc(e2.message)}</p>`; }
    };
    $("#promptGen").onclick = async () => {
      const slug = $("#promptCase").value;
      if (!slug) return toast("请先选择比赛与题目", true);
      $("#promptOut").textContent = "生成中…";
      try {
        const r = await api(`/api/prompt?dir=${encodeURIComponent(S.dir)}&slug=${encodeURIComponent(slug)}` +
          `&style=${document.getElementById("promptStyle")?.value || "continue"}`);
        $("#promptOut").textContent = r.prompt;
      } catch (e2) { $("#promptOut").textContent = "生成失败：" + e2.message; }
    };
    $("#promptCopy").onclick = async () => {
      const text = $("#promptOut").textContent;
      if (!text) return;
      // 局域网 http 页面不是 secure context，navigator.clipboard 会缺席——兜底在 ui.copyText 里
      copyText(text, "提示词");
    };
  }
}
