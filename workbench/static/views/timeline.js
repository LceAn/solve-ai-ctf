/* ---------------- ④ 时间线（SSE 实时流） ---------------- */
import { S } from "../state.js";
import { $, esc, fmtTime } from "../ui.js";
import { stopEventStream, tlItemHtml, startEventStream, setTimelineFilter } from "../sse.js";
import { evKindLabel, evLabel } from "../events.js";

let TL_FILTER = localStorage.getItem("wb.tlfilter") || "";

export function renderTimeline() {
  const el = $("#timelineWrap");
  if (!S.comp) {
    // R215：没选比赛时此前留一片空白
    stopEventStream();
    el.innerHTML = `<div class="empty-state"><b>还没有可用的比赛</b><p>用顶部的比赛选择器新建或导入一场比赛。</p></div>`;
    return;
  }
  const total = (S.comp.events || []).length;
  let evs = [...(S.comp.events || [])].reverse();
  // R59-TL1：按事件类型过滤（chips，状态持久化）
  const kinds = [...new Set(evs.map((e) => e.kind).filter(Boolean))];
  const chip = (k, label, n) =>
    `<button class="small tl-chip ${TL_FILTER === k ? "on" : ""}" data-tlf="${esc(k)}" aria-pressed="${TL_FILTER === k}">${label} ${n}</button>`;
  const chips = kinds.slice(0, 12).map((k) => chip(k, esc(evKindLabel(k)), evs.filter((e) => e.kind === k).length)).join("");
  if (TL_FILTER) evs = evs.filter((e) => e.kind === TL_FILTER);
  // 实时推送来的新事件要守着当前筛选：此前筛「新尝试」时，别的事件也会插到最上面
  setTimelineFilter((e) => !TL_FILTER || e.kind === TL_FILTER);
  // R215：标题里的 events.jsonl / SSE 是实现细节
  const shown = TL_FILTER ? `显示 ${evs.length} / ${total} 条` : `共 ${total} 条`;
  el.innerHTML = `<div class="panel"><h3>比赛事件流 <span class="muted">${shown} · 实时更新</span></h3>
    <div class="tl-tools">
      ${chip("", "全部", total)}
      ${chips}
      <button class="small tl-export" id="tlExport" title="把当前列表导出为 Markdown">⬇ 导出 MD</button>
    </div>
    <div id="tlBody">${evs.map(tlItemHtml).join("") || `<p class='muted'>${total ? "这种事件还没有记录。" : "暂无事件。"}</p>`}</div></div>`;
  el.querySelectorAll("[data-tlf]").forEach((b) => b.onclick = () => {
    TL_FILTER = b.dataset.tlf;
    localStorage.setItem("wb.tlfilter", TL_FILTER);
    renderTimeline();
  });
  // R71-TL2：导出当前过滤后的事件流为 Markdown
  // R215：导出的文件给人看——事件名走译表（此前是 `attempt_added` 这类内部名），时间按本地时区
  const ex = document.getElementById("tlExport");
  if (ex) ex.onclick = () => {
    const lines = [`# ${S.comp.name || S.dir} 事件流`, "",
      `> 导出时间 ${new Date().toLocaleString("zh-CN")} · ${evs.length} 条${TL_FILTER ? `（只含「${evKindLabel(TL_FILTER)}」）` : ""}`, "",
      "| 时间 | 事件 | 详情 |", "| --- | --- | --- |"];
    for (const e of evs) {
      const cell = (s) => String(s).replace(/\|/g, "\\|").replace(/\n+/g, " ");
      lines.push(`| ${cell(fmtTime(e.time))} | ${cell(evKindLabel(e.kind))} | ${cell(evLabel(e).slice(0, 200))} |`);
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${S.dir}-events${TL_FILTER ? "-" + TL_FILTER : ""}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  stopEventStream();
  startEventStream();
}
