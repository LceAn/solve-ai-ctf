// Run with node --test workbench/test_accessibility.mjs. No server or network.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
import { openModal, closeModal } from "./static/ui.js";

const bootstrap = readFileSync(new URL("./static/theme-init.js", import.meta.url), "utf8");
function theme({ search = "", saved = null, blocked = false } = {}) {
  const listeners = {};
  const listen = (type, fn) => { listeners[type] = fn; };
  const media = { matches: false, addEventListener: listen };
  const html = { dataset: {} };
  const meta = {};
  const sandbox = {
    URLSearchParams, document: { documentElement: html, querySelector: () => meta },
    location: { search }, localStorage: { getItem() {
      if (blocked) throw new Error("storage denied");
      return saved;
    } },
    setTimeout() {}, matchMedia: () => media, addEventListener: listen,
  };
  sandbox.window = sandbox;
  vm.runInNewContext(bootstrap, sandbox);
  return {
    read: () => html.dataset.theme, meta,
    sync(value) { saved = value; listeners.storage({ key: "wb.theme" }); },
    os(light) { media.matches = light; listeners.change(); },
  };
}

test("URL preview survives system and cross-tab changes", () => {
  const t = theme({ search: "?theme=light", saved: "dark" });
  t.os(false);
  t.sync("dark");
  assert.equal(t.read(), "light");
  assert.equal(t.meta.content, "#f5f6f8");
});

test("preferences sync, reset and reject unrecognized values", () => {
  const t = theme({ search: "?theme=broken", saved: "broken" });
  assert.equal(t.read(), "dark");
  t.os(true);
  assert.equal(t.read(), "light");
  t.sync("dark");
  t.os(true);
  assert.equal(t.read(), "dark");
  assert.equal(t.meta.content, "#10151c");
  t.sync(null);
  assert.equal(t.read(), "light");
});

test("theme bootstrap can work with denied storage", () => {
  const t = theme({ blocked: true });
  t.os(true);
  t.sync("dark");
  assert.equal(t.read(), "light");
});

test("modal replacement keeps the original opener, isolates focus and clears stale fields", async t => {
  let key;
  const el = (props = {}) => ({
    isConnected: true, tabIndex: 0, id: "", classList: { add() {}, remove() {} },
    focus() { document.activeElement = this; },
    setAttribute(name, value) { this[name] = value; }, removeAttribute(name) { delete this[name]; },
    matches: () => false, closest: () => null, getClientRects: () => [{}], ...props,
  });
  const opener = el(), main = el(), disabled = el({ inert: true }), mask = el();
  const first = el(), last = el(), hidden = el({ getClientRects: () => [] });
  let nodes = [];
  const box = el({
    querySelector: () => null, querySelectorAll: () => nodes,
    replaceChildren() { this.innerHTML = ""; },
  });
  globalThis.getComputedStyle = () => ({ visibility: "visible" });
  globalThis.document = {
    querySelector: sel => sel === "#modalBox" ? box : mask,
    querySelectorAll: () => [main, disabled],
    addEventListener(type, fn) { if (type === "keydown") key = fn; },
    removeEventListener(type, fn) { if (key === fn) key = null; },
  };
  t.after(() => {
    closeModal();
    delete globalThis.document;
    delete globalThis.getComputedStyle;
  });
  opener.focus();
  openModal("loading");
  assert.equal(document.activeElement, box);
  assert.equal(main.inert, true);
  let prevented = false;
  const tab = { key: "Tab", preventDefault() { prevented = true; } };
  key(tab);
  assert.equal(prevented, true);
  key({ key: "Escape", isComposing: true });
  assert.equal(main.inert, true);

  const field = el({ matches: sel => sel === "input, select, textarea" });
  const hiddenField = el({ matches: field.matches, getClientRects: () => [] });
  nodes = [hiddenField, first, field, last];
  openModal("form");
  assert.equal(document.activeElement, field);

  nodes = [hidden, first, last, hidden];
  openModal("content");
  key({ ...tab, shiftKey: true });
  assert.equal(document.activeElement, last);
  key(tab);
  assert.equal(document.activeElement, first);
  key({ ...tab, key: "Escape" });
  assert.equal(key, null);
  assert.equal(document.activeElement, opener);
  assert.equal(main.inert, false);
  assert.equal(disabled.inert, true);
  assert.equal(box.innerHTML, "content");
  openModal("reopened");
  await Promise.resolve();
  assert.equal(box.innerHTML, "reopened");
  closeModal();
  await Promise.resolve();
  assert.equal(box.innerHTML, "");
});
