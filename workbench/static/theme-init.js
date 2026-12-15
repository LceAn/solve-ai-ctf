/* 首屏主题决策：URL 参数 > 用户选择 > 系统偏好。
   必须在 style.css 之前以阻塞方式加载，否则会先渲染深色再跳浅色（FOUC）。
   CSP 是 script-src 'self'，所以不能写成内联脚本。 */
(function () {
  var saved = null;
  try { saved = localStorage.getItem("wb.theme"); } catch (e) { /* 隐私模式下不可用 */ }
  var fromUrl = null;
  try { fromUrl = new URLSearchParams(location.search).get("theme"); } catch (e) { /* ignore */ }
  var sys = "dark";
  try {
    sys = window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  } catch (e) { /* ignore */ }

  var theme = (fromUrl === "light" || fromUrl === "dark")
    ? fromUrl
    : ((saved === "light" || saved === "dark") ? saved : sys);

  document.documentElement.dataset.theme = theme;
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = theme === "light" ? "#f5f6f8" : "#10151c";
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
