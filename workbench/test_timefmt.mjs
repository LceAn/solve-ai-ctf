/* R214 时间显示回归：不依赖浏览器，直接跑 static/timefmt.js 的纯函数。
 *
 * 守的是「记录时间按本地时区显示」：此前 fmtTime 只是去掉 T 再截前 19 位，UTC 存的记录
 * 在 UTC+8 的机器上整页差 8 小时。这里用固定时区跑，结果不随机器设置变化。
 * 跑法：TZ=Asia/Shanghai node --test workbench/test_timefmt.mjs
 */
import assert from "node:assert";
import { test } from "node:test";

import { fmtTime, localDateTime } from "./static/timefmt.js";

const offsetMin = new Date("2026-11-10T00:00:00Z").getTimezoneOffset();
const LOCAL_H = (24 - offsetMin / 60) % 24;   // 2026-11-10T00:00:00Z 的本地钟点

test("timestamps with a timezone are shown in the browser's local time", (t) => {
  const want = `2026-11-10 ${String(LOCAL_H).padStart(2, "0")}:00:00`;
  assert.equal(fmtTime("2026-11-10T00:00:00+00:00"), want);
  assert.equal(fmtTime("2026-11-10T00:00:00Z"), want);
  if (offsetMin === 0) { t.skip("machine runs in UTC; run with TZ=Asia/Shanghai for the full check"); return; }
  assert.notEqual(fmtTime("2026-11-10T00:00:00Z"), "2026-11-10 00:00:00", "UTC wall clock leaked");
});

test("microseconds and Z suffix parse; output is always YYYY-MM-DD HH:MM:SS", () => {
  const six = fmtTime("2026-11-10T03:18:53.123456+00:00");
  const three = fmtTime("2026-11-10T03:18:53.123+00:00");
  const zulu = fmtTime("2026-11-10T03:18:53Z");
  assert.ok(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(six), six);
  assert.equal(six, three);
  assert.equal(six, zulu);
  assert.equal(fmtTime(new Date(0).toISOString()), localDateTime(new Date(0)));
});

test("the same instant is shown the same however it was written", () => {
  // 03:18:53Z == 11:18:53+08:00
  assert.equal(fmtTime("2026-11-10T11:18:53+08:00"), fmtTime("2026-11-10T03:18:53+00:00"));
  assert.equal(fmtTime("2026-11-10T11:18:53+0800"), fmtTime("2026-11-10T03:18:53Z"));
});

test("timestamps without a timezone (written in local time) are shown untouched", () => {
  assert.equal(fmtTime("2026-11-10T11:18:53"), "2026-11-10 11:18:53");
  assert.equal(fmtTime("2026-11-10 11:18:53"), "2026-11-10 11:18:53");
  assert.equal(fmtTime("2026-11-10T11:18:53.123456"), "2026-11-10 11:18:53");
});

test("empty and odd inputs stay empty instead of throwing", () => {
  assert.equal(fmtTime(""), "");
  assert.equal(fmtTime(null), "");
  assert.equal(fmtTime(undefined), "");
  assert.notEqual(fmtTime("not a time"), "");
});
