/* R210 目录监听回归：不依赖浏览器，直接跑 static/folder-watch.js 的纯逻辑。
 *
 * 守的是「页面开着时放进 比赛/ 的新目录能被看到」：比赛列表指纹变了要通知、
 * 没变不要重绘下拉、可导入列表每轮都要交给横幅。
 * 跑法：node --test workbench/test_folder_watch.mjs
 */
import assert from "node:assert";
import { test } from "node:test";

import { compSelectHtml, listSignature, runFolderWatchPoll } from "./static/folder-watch.js";

// 与 ui.js 的 esc 保持一致（这里不 import ui.js：它顶层就碰 DOM）
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const mk = (dir, configured = true, name = dir) => ({ dir, configured, name, challenges: 0 });

test("competition select groups configured first and always offers 新建比赛", () => {
  const html = compSelectHtml([mk("new-dir", false), mk("2608 ISG", true, "2026 ISG")], esc);
  const configured = html.indexOf('<optgroup label="已初始化">');
  const unconfigured = html.indexOf('<optgroup label="未初始化">');
  assert.ok(configured >= 0 && unconfigured > configured, html);
  assert.match(html, /<option value="2608 ISG">2026 ISG<\/option>/);
  assert.match(html, /<option value="new-dir">new-dir<\/option>/);
  assert.ok(html.endsWith('<optgroup label="操作"><option value="__new__">＋ 新建比赛…</option></optgroup>'));
});

test("competition select escapes dir / name and handles an empty list", () => {
  const html = compSelectHtml([mk('a"<x>', true, "<b>&</b>")], esc);
  assert.ok(!html.includes("<b>") && html.includes("&lt;b&gt;&amp;&lt;/b&gt;") && html.includes("&quot;"), html);
  assert.match(compSelectHtml([], esc), /^<option value=''>（比赛\/ 目录为空）<\/option>/);
  assert.match(compSelectHtml(undefined, esc), /目录为空/);
});

test("list signature reacts to dir set, configured flag and display name", () => {
  const a = [mk("a"), mk("b", false)];
  assert.equal(listSignature(a), listSignature([mk("a"), mk("b", false)]));
  assert.notEqual(listSignature(a), listSignature([mk("a")]), "a competition dir disappeared");
  assert.notEqual(listSignature(a), listSignature([mk("a"), mk("b", true)]), "got initialised");
  assert.notEqual(listSignature(a), listSignature([mk("a"), mk("b", false, "别名")]), "renamed");
  assert.equal(listSignature([]), listSignature(undefined));   // 空列表与 undefined 同指纹
});

test("a poll reports a changed competition list once and always hands over importable items", async () => {
  const state = { current: [mk("old")] };
  const changes = [];
  const importable = [];
  const respond = (competitions, items) => async () => [{ competitions }, { importable: items }];
  let seen = await runFolderWatchPoll({
    fetchAll: respond([mk("old"), mk("新比赛", false)], [{ dir: "新比赛", count: 2 }]),
    current: () => state.current,
    onChange: (list) => { changes.push(list); state.current = list; },
    onImportable: async (items) => { importable.push(items); },
  });
  assert.deepEqual(seen.map((c) => c.dir), ["old", "新比赛"]);
  assert.equal(changes.length, 1);
  assert.deepEqual(importable, [[{ dir: "新比赛", count: 2 }]]);

  // 第二轮：列表没变 → 不再回调 onChange；可导入列表照常每轮交付
  await runFolderWatchPoll({
    fetchAll: respond([mk("old"), mk("新比赛", false)], []),
    current: () => state.current,
    onChange: (list) => { changes.push(list); },
    onImportable: async (items) => { importable.push(items); },
  });
  assert.equal(changes.length, 1);
  assert.deepEqual(importable[1], []);
});

test("a poll tolerates malformed / empty responses without throwing", async () => {
  const changes = [];
  let got;
  const seen = await runFolderWatchPoll({
    fetchAll: async () => [{}, null],
    current: () => [mk("stale")],
    onChange: (list) => { changes.push(list); },
    onImportable: async (items) => { got = items; },
  });
  assert.deepEqual(seen, []);
  assert.deepEqual(changes, [[]]);          // 服务端说一场比赛都没有：列表要清空，而不是保留陈值
  assert.deepEqual(got, []);
});

test("a failing fetch is left to the caller (poll keeps the previous list)", async () => {
  await assert.rejects(runFolderWatchPoll({
    fetchAll: async () => { throw new Error("server down"); },
    current: () => [mk("keep")],
    onChange: () => { assert.fail("must not be called"); },
    onImportable: () => { assert.fail("must not be called"); },
  }), /server down/);
});
