/* ---------------- ④ 时间线（SSE 实时流） ---------------- */
import { S } from "./state.js";
import { $, esc, fmtTime } from "./ui.js";
import { evDetail, evKindLabel } from "./events.js";

let eventSource = null;
let timelineVisible = () => true;   // 时间线当前的筛选（R215）：实时推送的新事件要守着它

/** 时间线视图渲染时登记「哪些事件现在看得见」。 */
export function setTimelineFilter(pred) {
  timelineVisible = pred || (() => true);
}

export function stopEventStream() {
  if (eventSource) { eventSource.close(); eventSource = null; }
}

// R213：左列是事件名、右列只放具体对象。此前两列都渲染同一句整句
// （「新假设 H0001  新假设 H0001」），而且事件名是 attempt_added 这类内部标识符。
export function tlItemHtml(e) {
  const d = (typeof e.detail === "string" ? {} : e.detail) || {};
  const detail = (d.agent ? `[${d.agent}] ` : "") + evDetail(e);
  return `<div class="tl-item">
    <span class="tl-time">${esc(fmtTime(e.time))}</span>
    <span class="tl-kind" title="${esc(e.kind || "")}">${esc(evKindLabel(e.kind))}</span>
    <span class="tl-detail">${esc(detail)}</span>
  </div>`;
}

export function startEventStream() {
  // ?nosse=1 断开实时流：无头截图、排查"页面一直转圈是不是 SSE 卡住"时用
  if (new URLSearchParams(location.search).has("nosse")) return;
  // R215：没有比赛（刚装好、一场都没有）就不订——空 dir 的流只会被服务端拒掉，然后自动重连个没完
  if (!S.dir) return;
  if ("EventSource" in window) {
    // 认证走 wb_session cookie（EventSource 不能设请求头，也不再往 URL 塞令牌）
    eventSource = new EventSource(`/api/events/stream?dir=${encodeURIComponent(S.dir)}`);
    eventSource.onmessage = (m) => {
      try {
        const e = JSON.parse(m.data);
        const body = $("#tlBody");
        // R215：守着时间线当前的筛选。此前筛着「新尝试」时，别的事件也会插到列表最上面
        if (body && timelineVisible(e)) body.insertAdjacentHTML("afterbegin", tlItemHtml(e));
        // R62-A1：事件总线——关键事件触发相关视图即时刷新（免等轮询）
        window.dispatchEvent(new CustomEvent("wb-event", { detail: e }));
      } catch { /* 忽略坏帧 */ }
    };
    eventSource.onerror = () => { /* EventSource 自动重连 */ };
  }
}
