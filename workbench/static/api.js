/* ---------------- 访问令牌（--token / --lan 共享模式） ---------------- */
/* 凭证模型：
 *   - 浏览器靠 HttpOnly 的 wb_session cookie（POST /api/auth/exchange 或 /api/auth/local 换取）
 *   - localStorage 只留裸令牌，用于会话过期后静默续期
 *   - 服务器本机打开的页面免令牌自动登录（/api/auth/local 只接受回环连接）
 *   - 其他设备的无令牌访客 = 队员浏览模式：只读数据照常看，写操作返回可读提示，绝不弹窗骚扰
 * 所有 /api 请求都必须经本文件的 api()/post()/apiFetch()：401 时自动续期并重试一次。 */

export function authHeaders(extra) {
  return { ...((window.__extraHeaders) || {}), ...(extra || {}) };
}

const LOOPBACK = /^(127\.0\.0\.1|localhost|\[::1\]|::1)$/;

export function isLoopback() {
  return LOOPBACK.test(location.hostname);
}

async function exchange(token) {
  try {
    const r = await fetch("/api/auth/exchange", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    return r.ok;
  } catch { return false; }
}

let authPending = null;   // 并发 401 只触发一次登录流程
let authed = null;        // null=尚未探测 / true=已持有管理员会话 / false=队员浏览模式
let localTried = false;   // 本机免密登录：每个页面生命周期最多探测一次
let localOk = false;

// 服务器本机免密登录（失败 = 不是本机，或服务端用 --no-local-admin 关闭了）
async function localLogin() {
  if (!localTried) {
    localTried = true;
    try {
      const r = await fetch("/api/auth/local", { method: "POST" });
      localOk = r.ok;
    } catch { localOk = false; }
  }
  return localOk;
}

/** 显式登录（AI 看板「输入访问令牌」按钮）：成功返回 true。
 *  此前的按钮只把令牌写进 localStorage 就刷新——没有换 session，页面永远进不去。 */
export async function loginWithToken(token) {
  const t = String(token || "").trim();
  if (!t || !(await exchange(t))) {
    localStorage.removeItem("wb.token");
    return false;
  }
  localStorage.setItem("wb.token", t);
  authed = true;
  return true;
}

/** 当前是否管理员会话（null = 尚未探测到需要凭证的接口）。 */
export function isAdmin() {
  return authed;
}

// 续期：已存令牌 → 静默换 session；本机 → 免密登录；都没有 → 队员浏览模式（只读）
async function renew() {
  const saved = localStorage.getItem("wb.token");
  if (saved && await exchange(saved)) { authed = true; return true; }
  if (saved) {
    localStorage.removeItem("wb.token");   // 令牌已更换或失效
    if (isLoopback() && await localLogin()) { authed = true; return true; }
    // 这台浏览器以前是管理员，令牌换了才需要重输一次（新令牌在启动窗口的「令牌」一行）
    const nt = prompt("访问令牌已更换，请输入新的访问令牌（服务器启动窗口里的「令牌」一行）：");
    if (nt && await exchange(nt.trim())) {
      localStorage.setItem("wb.token", nt.trim());
      authed = true;
      return true;
    }
    authed = false;
    return false;
  }
  if (isLoopback() && await localLogin()) { authed = true; return true; }
  authed = false;
  return false;
}

export async function ensureToken(res, retry) {
  if (res.status !== 401) return null;
  if (!authPending) authPending = renew().finally(() => { authPending = null; });
  await authPending;
  return authed ? retry() : null;
}

/** 带自动续期的 fetch：任何 401 先续期再重试一次。写接口一律走它——
 *  此前各视图直接 fetch POST，共享模式 15 分钟会话一过期，全部按钮集体失效。 */
export async function apiFetch(path, init) {
  const run = () => fetch(path, init);
  const res = await run();
  const again = await ensureToken(res, run);
  return again || res;
}

export async function api(path) {
  const res = await apiFetch(path, { headers: authHeaders() });
  const data = await res.json().catch(() => ({ error: "bad json" }));
  if (!res.ok) {
    if (res.status === 401 && authed === false) return { _guestDenied: true };
    throw new Error(data.error || res.status);
  }
  return data;
}

export async function post(action, params) {
  const body = JSON.stringify({ action, params });
  const res = await apiFetch("/api/action", {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body });
  if (res.status === 401 && authed === false) {
    return { ok: false, error: "写操作需要访问令牌（当前是队员浏览模式，只读）——请找工作台持有者获取",
             code: "E_GUEST_READONLY" };
  }
  return res.json().catch(() => ({ ok: false, error: "bad json" }));
}

/** 兼容旧调用：身份现在按 401 实际探测，不再需要开机标记。 */
export function noteBootOk() { /* no-op */ }
