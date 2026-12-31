/* 首屏主题决策：URL 参数 > 用户选择 > 系统偏好。
   必须在 style.css 之前以阻塞方式加载，否则会先渲染深色再跳浅色（FOUC）。
   CSP 是 script-src 'self'，所以不能写成内联脚本。 */
(function () {
  const key = "wb.theme";
  const valid = value => ["dark", "light"].includes(value) ? value : null;
  let media, saved, preview;
  try { media = window.matchMedia("(prefers-color-scheme: light)"); } catch { /* default dark */ }
  try { saved = valid(localStorage.getItem(key)); } catch { /* private browsing */ }
  try { preview = valid(new URLSearchParams(location.search).get("theme")); } catch { /* optional */ }

  let btn, panel, choices;
  let temporary = false;
  function render() {
    const t = preview || saved || (media?.matches ? "light" : "dark");
    document.documentElement.dataset.theme = t;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = t === "light" ? "#f5f6f8" : "#10151c";
    if (!panel || !btn) return;
    btn.querySelector(".ic").innerHTML = t === "light"
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M20.5 14a8.5 8.5 0 0 1-10.5-10.5A8.5 8.5 0 1 0 20.5 14Z"/></svg>';
    const mode = preview ? "链接预览" : temporary ? "仅本页" : saved ? "已保存" : "跟随系统";
    const name = t === "light" ? "亮色" : "深色";
    btn.title = `选择主题，当前${name}（${mode}）。Shift+点击恢复跟随系统`;
    btn.setAttribute("aria-label", btn.title);
    document.querySelector("#themeStatus").textContent = `${mode} · ${name}`;
    choices.forEach(item => item.setAttribute("aria-pressed", String(
      item.dataset.choice === (preview || saved || "system")
    )));
  }

  function choose(value) {
    preview = null;
    saved = valid(value);
    temporary = false;
    try {
      const url = new URL(location.href);
      if (url.searchParams.has("theme")) {
        url.searchParams.delete("theme");
        history.replaceState(history.state, "", url);
      }
    } catch { temporary = true; }
    try {
      if (saved) localStorage.setItem(key, saved);
      else localStorage.removeItem(key);
    } catch { temporary = true; }
    render();
    close(true);
  }

  function close(restore) {
    panel.hidden = true;
    btn.setAttribute("aria-expanded", "false");
    if (restore) btn.focus({ preventScroll: true });
  }

  render();
  if (media?.addEventListener) media.addEventListener("change", render);
  else media?.addListener?.(render);
  window.addEventListener("storage", event => {
    if (event.key !== key && event.key !== null) return;
    try {
      if (event.storageArea && event.storageArea !== localStorage) return;
      saved = valid(localStorage.getItem(key));
      temporary = false;
      render();
    } catch { /* 保持本页选择 */ }
  });
  window.addEventListener("DOMContentLoaded", () => {
    btn = document.querySelector("#themeBtn");
    panel = document.querySelector("#themeChoices");
    if (!btn || !panel) return;
    choices = Array.from(panel.querySelectorAll("[data-choice]"));
    render();
    btn.onclick = event => {
      if (event.shiftKey) return choose("system");
      if (!panel.hidden) return close(true);
      panel.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      panel.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
    };
    choices.forEach(item => { item.onclick = () => choose(item.dataset.choice); });
    const dismiss = e => {
      if (!panel.hidden && !panel.contains(e.target) && !btn.contains(e.target)) close(false);
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", e => {
      if (panel.hidden || e.defaultPrevented || e.isComposing) return;
      if (e.key === "Escape") {
        e.preventDefault();
        close(true);
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const offset = e.key === "ArrowUp" ? -1 : 1;
        choices[(choices.indexOf(document.activeElement) + offset + choices.length) % choices.length].focus();
      }
    });
  }, { once: true });
})();

/* 启动看门狗：app.js 是模块脚本——29 个静态资源只要有一个请求挂住（刚重启过
   server.py、浏览器复用旧连接时最容易出现），或某个模块求值抛错，整个 app.js
   就永远不执行：页面停在初始 HTML，没有任何提示，也不会自己恢复。
   模块自身报告不了"我没被加载"，所以放在最先执行的这个普通脚本里兜底：
   ① 捕获阶段记下 error 原因 ② 10 秒内 app.js 没跑起来 → 自动刷新一次
   ③ 仍不行 → 顶出可读的错误条（原因 + 「重新加载」按钮）。 */
(function () {
  const BOOT_TIMEOUT_MS = 10000;
  const RETRY_KEY = "wb.bootRetryAt";
  const errors = [];
  window.__wbBootErrors = errors;                 // 远程排查：控制台里直接看

  const note = (msg) => {
    if (errors.length < 5 && errors.indexOf(msg) < 0) errors.push(msg);
  };

  window.addEventListener("error", (e) => {
    const t = e.target;
    if (t && (t.tagName === "SCRIPT" || t.tagName === "LINK")) {
      // 资源本身 404/网络失败时 e.message 为空，且只有捕获阶段拿得到元素
      note("资源加载失败：" + String(t.src || t.href || "").split("/").pop());
      return;
    }
    if (e.message) {
      const file = String(e.filename || "").split("/").pop();
      note(e.message + (file ? "（" + file + ":" + (e.lineno || 0) + "）" : ""));
    }
  }, true);

  function showBanner() {
    const box = document.createElement("div");
    box.id = "bootFail";
    box.setAttribute("role", "alert");
    box.style.cssText = "position:fixed;left:50%;top:24px;transform:translateX(-50%);z-index:9999;" +
      "max-width:min(720px,92vw);padding:14px 18px;border-radius:10px;word-break:break-word;" +
      "font:14px/1.7 system-ui,sans-serif;color:var(--fg,#e8edf6);background:var(--bg2,#161b22);" +
      "border:1px solid var(--red,#e57373);box-shadow:0 8px 30px rgba(0,0,0,.45)";
    const title = document.createElement("strong");
    title.textContent = "工作台前端没有启动起来";
    const why = document.createElement("div");
    why.className = "muted";
    why.textContent = errors.length
      ? errors.join("；")
      : "静态资源加载卡住（刚重启过 server.py 或网络抖动时会出现）";
    const hint = document.createElement("div");
    hint.textContent = "已自动重试一次仍未成功。按 Ctrl+F5 强制刷新；还不行请看 server.py 启动窗口的报错。";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "重新加载";
    btn.style.marginTop = "8px";
    btn.onclick = () => {
      try { sessionStorage.removeItem(RETRY_KEY); } catch { /* 隐私模式下不可用 */ }
      location.reload();
    };
    box.appendChild(title);
    box.appendChild(why);
    box.appendChild(hint);
    box.appendChild(btn);
    (document.body || document.documentElement).appendChild(box);
  }

  function check() {
    if (document.documentElement.dataset.wbBooted === "1") return;
    let last = 0;
    try { last = parseInt(sessionStorage.getItem(RETRY_KEY) || "0", 10) || 0; } catch { /* 隐私模式下不可用 */ }
    if (!last || Date.now() - last > 60000) {       // 一分钟内只自动重试一次，绝不循环刷新
      try { sessionStorage.setItem(RETRY_KEY, String(Date.now())); } catch { /* ignore */ }
      location.reload();
      return;
    }
    showBanner();
  }

  setTimeout(check, BOOT_TIMEOUT_MS);
})();
