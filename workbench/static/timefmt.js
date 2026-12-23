/* ---------------- 时间显示（纯函数，不碰 DOM） ----------------
 * case.json / events.jsonl / submissions.jsonl 里的时间都是 UTC（case_manager.utcnow()
 * 写成 2026-11-10T03:18:53.123456+00:00）。此前的 fmtTime 只是去掉 T 再截前 19 位，
 * 于是页面上所有记录都按 UTC 钟面显示——在 UTC+8 的机器上，上午 11:18 的尝试显示成 03:18，
 * 而同一页顶栏的「已同步 HH:MM:SS」是本地时间，两处对不上。
 *
 * 现在：带时区的时间串按浏览器本地时区显示；不带时区的（任务启动时间等按本地时间写的）
 * 原样显示。输出统一是 "YYYY-MM-DD HH:MM:SS"，调用方的 .slice(5, 16) / .slice(11, 16) 照旧可用。
 */
const ISO_TZ_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})$/;

const pad = (n) => String(n).padStart(2, "0");

/** 把 Date 格式化成本地的 "YYYY-MM-DD HH:MM:SS"。 */
export function localDateTime(d) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} `
    + `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtTime(t) {
  if (t === null || t === undefined || t === "") return "";
  const s = String(t);
  if (ISO_TZ_RE.test(s)) {
    // 小数秒截到 3 位再交给 Date：6 位小数秒不是所有引擎都认
    const d = new Date(s.replace(/(\.\d{3})\d+/, "$1"));
    if (!Number.isNaN(d.getTime())) return localDateTime(d);
  }
  return s.replace("T", " ").slice(0, 19);
}
