/* R209 启动看门狗回归：不依赖浏览器，在 vm 沙箱里跑 static/theme-init.js。
 *
 * 守的是「页面静默卡死」：app.js 是模块脚本，任一静态请求挂住或模块求值抛错时
 * 整页停在初始 HTML 且无提示。看门狗必须做到：已启动不打扰 / 没启动自动刷新一次 /
 * 仍不行出可读错误条 / 绝不循环刷新。
 * 跑法：node --test workbench/test_boot_watchdog.mjs
 */
import assert from "node:assert";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SRC = readFileSync(new URL("./static/theme-init.js", import.meta.url), "utf8");

function makeEl(tag) {
  return {
    tagName: tag, children: [], style: {}, dataset: {}, handlers: {},
    textContent: "", className: "", src: "", href: "",
    setAttribute(k, v) { this[k] = v; },
    appendChild(c) { this.children.push(c); return c; },
  };
}

function boot({ booted = false, retryAt = 0, storageOk = true } = {}) {
  const calls = { reload: 0, timers: [] };
  const html = makeEl("HTML");
  if (booted) html.dataset.wbBooted = "1";
  const body = makeEl("BODY");
  const store = new Map(retryAt ? [["wb.bootRetryAt", String(retryAt)]] : []);
  const denied = () => { throw new Error("denied"); };
  const listeners = {};
  const sandbox = {
    document: { documentElement: html, body, querySelector: () => null, createElement: (t) => makeEl(t) },
    location: { search: "", reload: () => { calls.reload += 1; } },
    localStorage: { getItem: () => null },
    sessionStorage: {
      getItem: (k) => (storageOk ? (store.get(k) ?? null) : denied()),
      setItem: (k, v) => { if (!storageOk) denied(); store.set(k, v); },
      removeItem: (k) => store.delete(k),
    },
    URLSearchParams,
    setTimeout: (fn, ms) => { calls.timers.push({ fn, ms }); return calls.timers.length; },
    Date,
  };
  sandbox.window = sandbox;
  sandbox.matchMedia = () => ({ matches: false });
  sandbox.addEventListener = (type, fn, capture) => { (listeners[type] ||= []).push({ fn, capture }); };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return { calls, store, sandbox, listeners, body, fire: () => calls.timers[0].fn() };
}

test("theme-init registers the watchdog timer (10s) and a capture-phase error listener", () => {
  const w = boot();
  assert.equal(w.calls.timers.length, 1);
  assert.equal(w.calls.timers[0].ms, 10000);
  assert.equal(w.listeners.error?.length, 1);
  assert.equal(w.listeners.error[0].capture, true);
  assert.deepEqual(w.sandbox.__wbBootErrors, []);
});

test("app.js already booted: watchdog does nothing", () => {
  const w = boot({ booted: true });
  w.fire();
  assert.equal(w.calls.reload, 0);
  assert.equal(w.body.children.length, 0);
  assert.equal(w.store.size, 0);
});

test("not booted, never retried: reload once and remember the attempt", () => {
  const w = boot();
  w.fire();
  assert.equal(w.calls.reload, 1);
  assert.equal(w.body.children.length, 0);
  assert.ok(Date.now() - Number(w.store.get("wb.bootRetryAt")) < 5000);
});

test("not booted, just retried: show the banner with reason + reload button, no second reload", () => {
  const w = boot({ retryAt: Date.now() });
  w.fire();
  assert.equal(w.calls.reload, 0);
  const box = w.body.children[0];
  assert.ok(box, "banner appended");
  assert.equal(box.role, "alert");
  assert.equal(box.children[0].textContent, "工作台前端没有启动起来");
  assert.match(box.children[1].textContent, /静态资源加载卡住/);
  assert.match(box.children[2].textContent, /Ctrl\+F5/);
  const btn = box.children[3];
  assert.equal(btn.textContent, "重新加载");
  btn.onclick();                                   // 手动重载：清掉重试标记后再刷新
  assert.equal(w.calls.reload, 1);
  assert.equal(w.store.has("wb.bootRetryAt"), false);
});

test("not booted, last auto-retry older than 1 minute: allowed to retry again", () => {
  const w = boot({ retryAt: Date.now() - 61000 });
  w.fire();
  assert.equal(w.calls.reload, 1);
  assert.equal(w.body.children.length, 0);
});

test("resource / module errors are recorded and shown in the banner", () => {
  const w = boot({ retryAt: Date.now() });
  const onErr = w.listeners.error[0].fn;
  onErr({ target: { tagName: "LINK", href: "http://x/static/style.css" } });
  onErr({ target: { tagName: "SCRIPT", src: "http://x/static/views/env.js" } });
  onErr({ message: "foo is not defined", filename: "http://x/static/app.js", lineno: 42 });
  onErr({ target: { tagName: "IMG", src: "http://x/static/a.png" } });   // 图片失败与启动无关
  assert.deepEqual(Array.from(w.sandbox.__wbBootErrors), [
    "资源加载失败：style.css",
    "资源加载失败：env.js",
    "foo is not defined（app.js:42）",
  ]);
  w.fire();
  assert.match(w.body.children[0].children[1].textContent, /style\.css.*env\.js.*app\.js:42/);
});

test("private mode (sessionStorage unavailable): still recovers, never throws", () => {
  const w = boot({ storageOk: false });
  assert.doesNotThrow(() => w.fire());
  assert.equal(w.calls.reload, 1);                  // 读不到上次重试 → 当作首次，照常刷新
});
