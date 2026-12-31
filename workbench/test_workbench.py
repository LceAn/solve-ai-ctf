#!/usr/bin/env python3
"""Workbench 冒烟测试：临时目录起真实服务，覆盖全部 API 与关键动作。

用法：python solve-ai-ctf/workbench/test_workbench.py
不触碰 比赛/ 下的真实数据。
"""
from __future__ import annotations

import json
import errno
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Windows consoles may use a legacy code page; keep failure diagnostics
# printable even when a solver emits Chinese/emoji output.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="backslashreplace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(errors="backslashreplace")

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
ROOT = HERE.parents[1]

import importlib.util
import sys as _sys

spec = importlib.util.spec_from_file_location("platform_adapters", HERE / "platform_adapters.py")
padapters = importlib.util.module_from_spec(spec)
spec.loader.exec_module(padapters)
spec = importlib.util.spec_from_file_location("wb_server", HERE / "server.py")
wb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wb)

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _urlopen_retry(url, timeout, data=None, headers=None, tries=4):
    """R77：WinError 10048（TIME_WAIT 端口耗尽）退避重试——测试高频短连接的顽疾。

    R214：POST 只在「请求还没发出去」的连接失败上重试。此前对任何 OSError 都重试——连接被重置 /
    读超时可能发生在服务端已经处理完之后，重试会把写操作执行两遍（一次 competition.sync 被执行了
    两遍，第二遍的返回值让断言偶发失败）。GET 没有副作用，照旧都重试。
    """
    import time as _t
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers or {})
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise  # HTTP 错误码是业务结果，不重试
        except OSError as exc:
            if data is not None and not _request_never_sent(exc):
                raise
            last = exc
            _t.sleep(0.5 * (i + 1))
    raise last


# 10048 / EADDRINUSE：本机端口耗尽；10061 / ECONNREFUSED、EADDRNOTAVAIL：连接根本没建立
_CONNECT_ERRNOS = frozenset((10048, 10061, errno.EADDRINUSE, errno.EADDRNOTAVAIL, errno.ECONNREFUSED))


def _request_never_sent(exc: BaseException) -> bool:
    """失败是否发生在请求发出之前（只有这种失败，重试才不会产生副作用）。"""
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    code = getattr(reason, "winerror", None) or getattr(reason, "errno", None)
    return code in _CONNECT_ERRNOS


def http_get(port: int, path: str, timeout: int = 15,
             headers: dict | None = None) -> tuple[int, dict | bytes]:
    try:
        with _urlopen_retry(f"http://127.0.0.1:{port}{path}", timeout,
                            headers=headers) as r:
            body = r.read()
            if r.headers.get("Content-Type", "").startswith("application/json"):
                return r.status, json.loads(body)
            return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except OSError as exc:
        return _network_failure("GET", path, exc)


def http_post_json(port: int, path: str, payload: dict, timeout: int = 60,
                   headers: dict | None = None) -> tuple[int, dict]:
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    try:
        with _urlopen_retry(f"http://127.0.0.1:{port}{path}", timeout,
                            data=json.dumps(payload).encode(), headers=hdrs) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except OSError as exc:
        return _network_failure("POST", path, exc)


# 请求发出去之后才失败的连接（重置 / 读超时）。写请求不盲目重试——见 _request_never_sent；
# 也不带着堆栈中断整轮：对应的断言失败即可，其余断言照常跑完，收尾时统一列出。
NETWORK_FAILURES: list[str] = []


def _network_failure(method: str, path: str, exc: BaseException) -> tuple[int, dict]:
    NETWORK_FAILURES.append(f"{method} {path}: {exc!r}")
    return 0, {"error": f"连接层失败（未重试）: {exc!r}", "code": "E_NETWORK"}


def run_text(*popenargs, **kwargs) -> subprocess.CompletedProcess:
    """跑子进程并按 UTF-8 解码输出（main() 开头已把子进程的输出编码固定为 UTF-8）。

    `text=True` 不指定编码时按系统 locale 解码，中文 Windows 是 GBK：子进程输出 UTF-8 时
    读取线程抛 UnicodeDecodeError 死掉，stdout 成了 None，整轮回归带着 TypeError 中断——
    只要带着 PYTHONIOENCODING=utf-8 启动回归脚本就会这样。
    """
    kwargs.setdefault("capture_output", True)
    return subprocess.run(*popenargs, encoding="utf-8", errors="replace", **kwargs)


def case_fingerprint(port: int, case_dir: str, dir_name: str = "wbtest") -> tuple:
    """一份 case 的指纹：状态与各类记录的条数。

    用来断言「被拒绝的写请求确实什么都没改」。回归此前只断言状态码，而 agent 密钥的写权限
    闸门回完 403 之后照做不误——observer 的状态变更、solver 的真实提交 / 删题 / 启动任务、
    带密钥的 sync 每轮都真的执行了，测试一直是绿的。
    """
    st, c = http_get(port, f"/api/case?dir={urllib.parse.quote(dir_name)}&case_dir={case_dir}")
    if st != 200 or not isinstance(c, dict):
        return (st, str(c)[:80])
    return (c.get("status"),) + tuple(
        len(c.get(k) or []) for k in ("hypotheses", "attempts", "evidence", "candidates"))


def http_headers(port: int, path: str) -> dict:
    """取响应头（用于断言安全响应头确实下发）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=15) as r:
            r.read()
            return {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return {k.lower(): v for k, v in e.headers.items()}


def strip_js_comments(src: str) -> str:
    """剔除 /* */ 与 // 注释后再判断关键字，避免把注释里的说明文字当成代码。"""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"(?m)^\s*//.*$", "", src)
    return re.sub(r"(?m)\s//\s[^\n]*$", "", src)


def main() -> int:
    # 子进程（competition.py / kb_search.py …）的输出统一 UTF-8，与工作台启动时做的一致
    # （wb_core.child_output_utf8）；这里是测试进程，不论怎么启动都固定下来，解码才对得上。
    os.environ["PYTHONIOENCODING"] = "utf-8"
    tmp = Path(tempfile.mkdtemp(prefix="wb_test_"))
    (tmp / "比赛").mkdir()
    (tmp / "比赛" / "aaa-empty").mkdir()
    comp = tmp / "比赛" / "wbtest"
    try:
        print("== 静态检查 ==")
        # 1) 前端不得引入 CSP 不允许的动态代码：静态 JS 去注释后不得出现 new Function( / eval(
        #    （CSP 为 script-src 'self'，无 'unsafe-eval'；这条断言就是它的守卫）
        offenders = []
        for js in sorted((HERE / "static").rglob("*.js")):
            code = strip_js_comments(js.read_text(encoding="utf-8", errors="replace"))
            for pat in ("new Function(", "eval("):
                if pat in code:
                    offenders.append(f"{js.relative_to(HERE)}:{pat}")
        check("static js is CSP-safe (no eval/new Function)", not offenders, "; ".join(offenders))

        # 1b) R155：侧边栏导航图标必须是内联 SVG（单色随主题）——emoji 图标
        #     跨平台渲染不一致且无法跟随主题变灰/提亮，是"上个世纪感"的根源
        nav_html = (HERE / "static" / "index.html").read_text(encoding="utf-8")
        nav_sec = nav_html.split('<nav id="tabs"')[1].split("</nav>")[0]
        svg_icons = nav_sec.count('<svg class="ic"')
        emoji_spans = nav_sec.count('<span class="ic"')
        check("sidebar nav icons are inline SVG (R155)",
              svg_icons >= 14 and emoji_spans == 0,
              f"svg={svg_icons} emoji_span={emoji_spans}")

        # 1c) R156：Fixed Sidebar 布局规范——fixed 侧栏 + 主区左边距 + 抽屉（汉堡/遮罩）
        css_text = (HERE / "static" / "style.css").read_text(encoding="utf-8")
        check("fixed sidebar shell present (R156)",
              "position: fixed" in css_text.split("#sidebar {")[1][:400]
              and "#sidebar.collapsed ~ #mainwrap" in css_text
              and "id=\"hamburgerBtn\"" in nav_html
              and "sb-overlay" in nav_html
              and "drawer-open" in css_text
              and "prefers-reduced-motion" in css_text,
              "缺 fixed 定位/左边距联动/汉堡/遮罩/抽屉态/reduced-motion 之一")

        # 1d) R169：SSE 事件总线三要素——app.js 必须启动事件流（R157 重构遗失调用，
        #     总线全死）；case_manager 事件必须镜像到比赛级 events.jsonl（此前只写
        #     case.json，流端点 tail 不到，全视图实时联动失效）
        app_js = (HERE / "static" / "app.js").read_text(encoding="utf-8")
        cm_py = (SCRIPTS / "case_manager.py").read_text(encoding="utf-8")
        check("sse event bus wired (R169)",
              "startEventStream()" in app_js
              and "events.jsonl" in cm_py.split("def event(")[1].split("def ")[0],
              "app.js 未启动事件流 / case_manager 未镜像事件")

        # 1e) R170：局域网共享热切换——路由/切换函数/面板按钮/topbar 芯片四位一体
        routes_py = (HERE / "wb_routes.py").read_text(encoding="utf-8")
        http_py = (HERE / "wb_http.py").read_text(encoding="utf-8")
        b2_js = (HERE / "static" / "views" / "board2.js").read_text(encoding="utf-8")
        check("lan share hot-switch wired (R170)",
              '"/api/share"' in routes_py and "_admin_ok" in routes_py.split("def share_toggle")[1][:400]
              and "share_switch" in http_py and "switch_share_mode" in http_py
              and "gwShareOn" in b2_js and "gwShareOff" in b2_js
              and 'id="shareChip"' in nav_html,
              "缺 /api/share 路由 / admin 门 / 切换函数 / 面板按钮 / topbar 芯片之一")

        # 1g) R172：题目工作区快速记录——裸 post 必须自带 dir（doAction 才会自动补，
        #     此前 quickAtt 每次提交都 missing param: dir 静默失败）；成功后必须刷新视图
        detail_js = (HERE / "static" / "views" / "detail.js").read_text(encoding="utf-8")
        # quickAttSave 首现于 HTML 模板 id，处理函数在末次出现之后——按末次切分
        quick_block = detail_js.rsplit("quickAttSave", 1)[1][:900]
        check("quick attempt wired correctly (R172)",
              "dir: S.dir" in quick_block
              and "refreshCase()" in quick_block
              and "renderDetail()" in quick_block,
              "快速记录缺 dir 参数 / 成功后未刷新视图")

        # 1h) R173：半接入比赛——导入器/动作/状态端点/注册页签面板四位一体
        ops_js = (HERE / "static" / "views" / "ops.js").read_text(encoding="utf-8")
        inbox_py = (SCRIPTS / "inbox_import.py").read_text(encoding="utf-8")
        check("inbox import wired (R173)",
              "inbox_import.py" in (HERE / "wb_actions.py").read_text(encoding="utf-8")
              and "/api/inbox/status" in routes_py
              and "inboxPanel" in ops_js and "inboxImport" in ops_js
              and "competition.inbox_import\", { dir: S.dir }" in ops_js
              and ".done" in inbox_py,
              "缺 导入动作 / 状态端点 / 注册页签面板 / post 带.dir / 原件归档 之一")

        # 1i) R174：提交模态防御——换题/改 flag 回锁 live、dry/live 请求有 catch、防连点
        flags_js = (HERE / "static" / "views" / "flags.js").read_text(encoding="utf-8")
        check("submit modal guards (R174)",
              "relockLive" in flags_js
              and flags_js.count("catch (e)") >= 2
              and 'f.flag.oninput = relockLive' in flags_js
              and 'f.challenge.onchange = relockLive' in flags_js,
              "缺 回锁联动 / 请求 catch / 防连点 之一")

        # 1j) R175：docker 断路器——熔断期调用即时降级 + images 单次合并 + slow 标记
        import env_builder as _envb3
        import types as _types2
        calls = {"n": 0}

        def _hang_run(*a, **k):
            calls["n"] += 1
            raise subprocess.TimeoutExpired("docker version", 1)  # 模拟真超时：run 本身抛

        real_sub = _envb3.subprocess
        real_health = dict(_envb3._DOCKER_HEALTH)
        try:
            # 只换 env_builder 视角的 subprocess（R154b 教训：绝不 patch 全局模块）
            _envb3.subprocess = _types2.SimpleNamespace(
                run=_hang_run, TimeoutExpired=subprocess.TimeoutExpired)
            _envb3._DOCKER_HEALTH.update({"ok": None, "at": 0.0, "checking": False})
            gate1 = _envb3.docker_gate()
            gate2 = _envb3.docker_gate()   # 熔断期内：即时 False，不再探活
            check("docker breaker trips and cools (R175)",
                  gate1 is False and gate2 is False and calls["n"] == 1,
                  f"gate1={gate1} gate2={gate2} probes={calls['n']}")
            # 熔断期 images 快照即时空返回（不跑 docker images）
            n_before = calls["n"]
            tags, meta = _envb3._images_snapshot()
            check("breaker short-circuits images (R175)",
                  tags == frozenset() and meta == {} and calls["n"] == n_before,
                  f"tags={tags} probes={calls['n'] - n_before}")
        finally:
            _envb3.subprocess = real_sub
            _envb3._DOCKER_HEALTH.clear()
            _envb3._DOCKER_HEALTH.update(real_health)

        # 1k) R176：知识库——高亮转义标准集（旧字符集漏 [] 查询"[ "即 SyntaxError）
        #     + 复制走 copyText（裸 clipboard 在共享 http 下 undefined）
        kb_js = (HERE / "static" / "views" / "kb.js").read_text(encoding="utf-8")
        check("kb highlight+copy robust (R176)",
              ".*+?^" in kb_js                     # 转义集字面量（标准正则集）
              and "copyText(text" in kb_js
              and "navigator.clipboard.writeText" not in kb_js,  # 无裸调用（注释除外）
              "高亮转义未用标准集 / 复制未走 copyText 兜底")

        # 1l) R177：多网卡地址切换 + 左下角常驻地址
        check("share addr switch + corner display (R177)",
              "/api/share/base-url" in routes_py
              and "effective_base_url" in routes_py
              and "lan_url_pref" in (HERE / "wb_core.py").read_text(encoding="utf-8")
              and ('id="gwUrlSel"' in b2_js or 'data-gwurl' in b2_js) and 'id="shareAddr"' in nav_html,
              "缺 切换路由 / 偏好融合 / 面板下拉 / 左下角地址槽 之一")

        # 1f) R171：交付打包完整性——小结收录 + 大小写无关 writeup + 含附件选项已暴露
        exp_py = (SCRIPTS / "export_package.py").read_text(encoding="utf-8")
        docs_html = nav_html  # index.html 全文
        check("export package completeness (R171)",
              "summary.md" in exp_py and "[Ww][Rr][Ii][Tt][Ee][Uu][Pp]" in exp_py
              and "include_artifacts" in exp_py
              and 'id="exportArtifacts"' in docs_html,
              "缺 小结收录 / 大小写无关 glob / 附件选项后端 / 附件选项前端")

        # 2) 技能树内不得残留合并冲突标记
        #    只认三个无歧义的标记（<<<<<<< / >>>>>>> / |||||||）；裸 ======= 会误伤
        #    markdown 标题下划线。范围限定技能树，避免扫到 tools/ 与第三方 .venv。
        markers = []
        skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "vendor"}
        for ext in ("*.md", "*.py", "*.js", "*.json", "*.yml", "*.yaml", "*.html", "*.css"):
            for f in sorted((HERE.parent).rglob(ext)):
                if any(p in skip_dirs for p in f.parts):
                    continue
                try:
                    text = f.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if line.startswith(("<<<<<<<", ">>>>>>>", "|||||||")):
                        markers.append(f"{f.relative_to(HERE.parent)}:{i}")
        check("no VCS conflict markers", not markers, "; ".join(markers[:5]))

        # 3) Origin 白名单必须覆盖本机全部访问地址：否则 --host 0.0.0.0 --token 共享模式下，
        #    用局域网/Tailscale 地址打开工作台的浏览器所有写操作都会被 403（能看不能点）
        wb._LOCAL_ORIGINS_CACHE.clear()
        probe = wb._port or 8787
        want = {f"http://{h}:{probe}" for h in ("127.0.0.1", "localhost", "[::1]")}
        want |= {u.rstrip("/") for u in wb.local_urls(probe)}
        missing = sorted(want - set(wb._local_origins()))
        check("origin whitelist covers all local addresses", not missing, "; ".join(missing))
        wb._LOCAL_ORIGINS_CACHE.clear()

        # 4) 知识库：无孤儿文档 + 分类白名单确实收录新专题
        #    （2026-09-11 实际出过：新增 15 份专题文档未登记进 CATEGORY_FILES，
        #     带分类检索时静默搜不到，只有"全部"能命中）
        kb_spec = importlib.util.spec_from_file_location("kb_search_t", SCRIPTS / "kb_search.py")
        kb = importlib.util.module_from_spec(kb_spec)
        # 必须先注册进 sys.modules：kb_search 用了 @dataclass，
        # dataclass 装饰器要经 sys.modules[cls.__module__] 解析类型注解
        sys.modules["kb_search_t"] = kb
        kb_spec.loader.exec_module(kb)
        registered = set(kb.COMMON_FILES) | set(kb.EXCLUDED_FROM_SEARCH)
        for files in kb.CATEGORY_FILES.values():
            registered |= set(files)
        on_disk = {p.name for p in (SCRIPTS.parent / "references").glob("*.md")}
        orphan = sorted(on_disk - registered)
        check("no orphan reference docs", not orphan,
              "未登记进任何分类/通用/排除清单: " + "; ".join(orphan))
        for cat, name in (("web", "PHP反序列化漏洞总结.md"), ("web", "SQL.md"),
                          ("forensics", "图片隐写.md"), ("misc", "压缩包总结.md")):
            check(f"category {cat} includes {name}",
                  name in (kb.allowed_files(cat) or set()), f"{name} 未被 {cat} 收录")
        check("index files excluded from search",
              not kb.searchable(SCRIPTS.parent / "references" / "AI-SEARCH-INDEX.md"),
              "AI-SEARCH-INDEX.md 仍会参与内容检索并霸榜")

        # 5) R154：前端 no-undef 门——env.js 曾因结构修复丢函数（node --check 可过、
        #    运行时点击才 ReferenceError）。本地有 node_modules 时跑 CI 同款
        #    errors-only eslint；无 node 环境则跳过（CI lint 步骤兜底）。
        # 直接 node 跑本地 eslint：`npx eslint` 在本地 bin 缺失/版本漂移时会联网下载
        # 最新 eslint（npx canceled due to missing packages...）并挂到超时——曾让整套
        # 回归卡死在 21 条断言后，"346 全过" 在本机根本跑不完。
        _eslint_bin = HERE / "node_modules" / "eslint" / "bin" / "eslint.js"
        if shutil.which("node") and _eslint_bin.is_file():
            # --format json：结果在收尾一次性输出。进程跑完却卡在退出阶段时（本机安全软件
            # 拦截 _publish/ 目录下的 node_modules 时会出现），已输出的完整结果仍然可用——
            # 按 results 判定并如实注明，而不是把一次有效的 lint 记成失败。
            out, rc = "", None
            try:
                r = subprocess.run(["node", str(_eslint_bin), "static/", "--format", "json"], cwd=HERE,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                out, rc = r.stdout or "", r.returncode     # 0=无问题 1=有 error 2=配置/内部错误
            except subprocess.TimeoutExpired as exc:
                out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
                print("  note  eslint 120s 内没有自行退出——尝试采用已输出的结果")
            try:
                results = json.loads(out)
            except ValueError:
                results = None
            lint_ok, lint_detail = False, "eslint 没有输出可解析的结果"
            if isinstance(results, list) and (results or rc in (0, 1)):
                n_err = sum(int(f.get("errorCount") or 0) + int(f.get("fatalErrorCount") or 0) for f in results)
                n_warn = sum(int(f.get("warningCount") or 0) for f in results)
                lint_ok, lint_detail = n_err == 0, f"{len(results)} 个文件，{n_err} errors / {n_warn} warnings"
                first = next((m for f in results for m in (f.get("messages") or []) if m.get("severity") == 2), None)
                if first:
                    lint_detail += f"；首条：{os.path.basename(first.get('filePath') or '')}:{first.get('line')} {first.get('message')}"
            check("eslint static 0 errors (R154)", lint_ok, lint_detail)
        else:
            print("  skip  eslint static（无 node_modules，CI lint 步骤兜底）")

        # 5b) R209：前端 Node 侧单测（vm 沙箱里跑渲染/看门狗，毫秒级）——
        #     与 eslint 同一入口，免得 test_*.mjs 只能靠人记得手动跑
        mjs = sorted(str(p.relative_to(HERE)) for p in HERE.glob("test_*.mjs"))
        if shutil.which("node") and mjs:
            try:
                r = run_text(["node", "--test", *mjs], cwd=HERE, timeout=120)
                out = (r.stdout or "") + (r.stderr or "")
                msum = re.search(r"pass (\d+)", out)
                check(f"node --test frontend suites (R209, {len(mjs)} files, pass {msum.group(1) if msum else '?'})",
                      r.returncode == 0, out.strip()[-400:])
            except subprocess.TimeoutExpired:
                check("node --test frontend suites (R209)", False, "120s 未结束")
        else:
            print("  skip  node --test（无 node）")

        # 6) R154：docker prefix 陈值即用（stale-while-revalidate）——TTL 过期后
        #    首个请求不再陪跑 60-150s WSL 冷探测（env/status 曾实测 97.8s 挂起）
        import env_builder as _envb2
        import types as _types
        with tempfile.TemporaryDirectory() as td2:
            cache_file = Path(td2) / "docker-prefix.json"
            cache_file.write_text(json.dumps(
                {"prefix": ["wsl", "--exec", "docker"], "at": time.time() - 7200}),
                encoding="utf-8")
            real_file = _envb2._PREFIX_CACHE_FILE
            real_threading = _envb2.threading
            old_probed, old_prefix = _envb2._DOCKER_PROBED, _envb2._DOCKER_PREFIX
            spawned = []
            real_thread_cls = real_threading.Thread

            def _fake_thread(*a, **k):
                # 只替换 env_builder 视角的 threading（shim），绝不污染全局模块——
                # 全局打桩会让本函数内的 Thread 调用无限递归（R154 首版教训）
                spawned.append(k.get("name"))
                return real_thread_cls(target=lambda: None, daemon=True)

            _envb2._PREFIX_CACHE_FILE = cache_file
            _envb2.threading = _types.SimpleNamespace(Thread=_fake_thread)
            try:
                _envb2._DOCKER_PROBED = False
                got = _envb2._publish_stale_locked()
                check("docker prefix stale-while-revalidate (R154)",
                      got == ["wsl", "--exec", "docker"] and len(spawned) == 1
                      and _envb2._DOCKER_PROBED is True,
                      f"got={got} spawned={spawned}")
            finally:
                _envb2._PREFIX_CACHE_FILE = real_file
                _envb2.threading = real_threading
                _envb2._DOCKER_PROBED, _envb2._DOCKER_PREFIX = old_probed, old_prefix

        print("== 准备临时比赛 ==")
        for argv in (
            [SCRIPTS / "competition.py", "init", comp, "--name", "WB Test CTF", "--scope", "test-only"],
            [SCRIPTS / "competition.py", "add-challenge", comp, "--name", "Test Chall",
             "--category", "crypto", "--slug", "testc", "--points", "100",
             "--description", "冒烟测试题目"],
            [SCRIPTS / "competition.py", "add-challenge", comp, "--name", "ID Chall",
             "--category", "crypto", "--challenge-id", "241",
             "--description", "平台 ID slug 回归测试"],
        ):
            r = run_text([sys.executable, *map(str, argv)])
            check(f"script {argv[1]}", r.returncode == 0, r.stderr[-300:])
        cfg = json.loads((comp / "competition.json").read_text(encoding="utf-8"))
        check("platform ID slug defaults to c<ID>",
              any(c.get("slug") == "c241" and c.get("platform_id") == "241"
                  for c in cfg.get("challenges", [])), str(cfg.get("challenges")))

        art = comp / "artifacts"
        art.mkdir(exist_ok=True)
        (art / "note.txt").write_text("ignored flag{wb_test_flag_001} tail", encoding="utf-8")
        case_art = comp / "cases" / "testc" / "artifacts"
        case_art.mkdir(parents=True, exist_ok=True)
        (case_art / "challenge.txt").write_text("case artifact", encoding="utf-8")
        r = run_text(
            [sys.executable, str(SCRIPTS / "case_manager.py"), "scan-flags",
             str(comp / "cases" / "testc"), str(art), "--store"])
        check("scan-flags --store", r.returncode == 0, r.stderr[-300:])

        print("== 启动服务 ==")
        wb.configure(root=tmp, scripts=SCRIPTS, static=HERE / "static")
        httpd = wb.ThreadingHTTPServer(("127.0.0.1", 0), wb.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        print("== 只读 API ==")
        st, body = http_get(port, "/api/health")
        check("health", st == 200 and body.get("ok") is True)

        st, body = http_get(port, "/api/competitions")
        names = [c["dir"] for c in body.get("competitions", [])]
        check("competitions contains wbtest", "wbtest" in names, str(names))
        check("default prefers initialized competition", body.get("default") == "wbtest",
              str(body.get("default")))
        check("explicit default accepts competition path",
              wb.select_default_competition(body["competitions"], "比赛/wbtest") == "wbtest")

        st, comp_view = http_get(port, "/api/competition?dir=wbtest")
        check("competition 200", st == 200)
        check("challenge listed", any(c["slug"] == "testc" for c in comp_view.get("challenges", [])))
        testc = next((c for c in comp_view["challenges"] if c["slug"] == "testc"), {})
        check("challenge description exposed", testc.get("description") == "冒烟测试题目",
              str(testc.get("description")))
        check("case summary exists", testc.get("case", {}).get("exists") is True)
        check("case artifact count exposed", testc.get("case", {}).get("artifacts_count") == 1,
              str(testc.get("case", {})))
        check("scan stored candidate",
              any(c["status"] == "unverified" for c in testc.get("case", {}).get("candidates", [])),
              str(testc.get("case", {}).get("candidates")))
        check("enums present", set(comp_view.get("enums", {})) >= {"statuses", "candidate_statuses"})

        st, case = http_get(port, "/api/case?dir=wbtest&case_dir=cases/testc")
        check("case 200", st == 200 and case.get("challenge", {}).get("name") == "Test Chall")
        check("case tree", any(f["path"] == "case.json" for f in case.get("_tree", [])))

        st, pr = http_get(port, "/api/prompt?dir=wbtest&slug=testc")
        check("prompt has slug", st == 200 and "testc" in pr.get("prompt", ""))

        st, kb = http_get(port, "/api/kb?q=triage")
        check("kb search runs", st == 200 and "hits" in kb)
        st, ks = http_get(port, "/api/kb/stats")
        check("kb stats endpoint (R55)", st == 200 and "rate" in ks, str(ks)[:150])

        st, fdata = http_get(port, "/api/file?dir=wbtest&path=artifacts/note.txt")
        check("file read", st == 200 and "flag{wb_test_flag_001}" in fdata.get("content", ""))

        st, _ = http_get(port, "/api/file?dir=wbtest&path=../../etc/passwd")
        check("path traversal blocked", st == 404)
        st, _ = http_get(port, "/api/competition?dir=%2e%2e%5c%2e%2e")
        check("competition traversal blocked", st == 404)

        print("== 动作 API ==")
        st, r = http_post_json(port, "/api/action", {
            "action": "case.status",
            "params": {"dir": "wbtest", "case_dir": "cases/testc", "status": "in_progress",
                       "reason": "wb test"}})
        check("case.status ok", st == 200 and r.get("ok") is True, str(r)[:300])
        check("status reflected", r.get("case", {}).get("status") == "in_progress")

        st, r = http_post_json(port, "/api/action", {
            "action": "case.candidate",
            "params": {"dir": "wbtest", "case_dir": "cases/testc",
                       "candidate_id": "C0001", "candidate_status": "validated",
                       "note": "wb test"}})
        check("candidate validate", st == 200 and r.get("ok") is True, str(r)[:300])

        st, r = http_post_json(port, "/api/action", {
            "action": "case.hypothesis",
            "params": {"dir": "wbtest", "case_dir": "cases/testc", "title": "T",
                       "rationale": "R", "expected": "E", "minutes": 10}})
        check("hypothesis ok", st == 200 and r.get("ok") is True, str(r)[:300])

        st, r = http_post_json(port, "/api/action", {
            "action": "submit.dryrun",
            "params": {"dir": "wbtest", "challenge": "testc", "flag": "flag{wb_test_flag_001}"}})
        check("submit dryrun responds", st in (200, 400) and "exit" in r, str(r)[:300])

        st, r = http_post_json(port, "/api/action", {
            "action": "submit.live",
            "params": {"dir": "wbtest", "challenge": "testc", "flag": "x"}})
        check("live without confirm rejected", st == 400, str(r)[:200])

        st, r = http_post_json(port, "/api/action", {"action": "nope", "params": {}})
        check("unknown action 400", st == 400)

        st, r = http_post_json(port, "/api/action", {
            "action": "case.status", "params": {"dir": "wbtest", "case_dir": "cases/testc",
                                                "status": "hacker"}})
        check("invalid enum rejected", st == 400)

        print("== 任务 / 概况 / WP ==")
        st, r = http_post_json(port, "/api/task/start", {
            "dir": "wbtest", "slug": "testc",
            "cmd_template": '{python} -u -c "import time; print(\':start\'); time.sleep(3)"'.format(
                python=sys.executable)})
        check("task start", st == 200 and r.get("ok") is True, str(r)[:200])
        tid = r.get("task", {}).get("id", "")
        time.sleep(2.0)  # 等子进程冷启动并写出首行
        st, r = http_get(port, f"/api/task/tail?id={tid}")
        check("task tail has output", st == 200 and ":start" in r.get("output", ""), str(r)[:200])
        st, r = http_post_json(port, "/api/task/stop", {"id": tid})
        check("task stop", st == 200 and r.get("stopped") is True, str(r)[:200])
        st, r = http_get(port, "/api/tasks")
        check("tasks list", st == 200 and any(t["id"] == tid for t in r.get("tasks", [])))
        # R8：服务端过滤与截断
        # R89：轻量轮询——存储未变时只回 rev 不回全量。stop 落盘存在尾随写入，
        # 第一次捕获 rev 可能随即过期（GitHub 3.12 runner 实测偶发），重试至静止。
        rev, st2, r2 = "", 0, {}
        for _ in range(6):
            st, r = http_get(port, "/api/tasks")
            rev = r.get("rev") or ""
            st2, r2 = http_get(port, f"/api/tasks?rev={rev}")
            if st == 200 and rev and st2 == 200 and r2.get("tasks") is None:
                break
            time.sleep(0.3)
        check("tasks rev lightweight poll (R89)", st == 200 and rev
              and st2 == 200 and r2.get("tasks") is None, str(r2)[:120])
        st, r = http_get(port, "/api/tasks?status=running&limit=1")
        check("tasks filter+limit", st == 200
              and all(t["status"] == "running" for t in r.get("tasks", []))
              and len(r.get("tasks", [])) <= 1, str(r)[:150])
        check("demo agent advertised", st == 200 and r.get("demo_agent") is True)
        case_dir_abs = comp / "cases" / "testc"
        check("task log written", any(case_dir_abs.glob("scratch/T*-agent-run.log")))

        print("== 网关链路（mock 上游，R9）==")
        from http.server import BaseHTTPRequestHandler as _BH, HTTPServer as _HS

        class MockUpstream(_BH):
            def log_message(self, *a): pass
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                self.rfile.read(length)
                body = json.dumps({"choices": [{"message": {"content": "mock-ok"}}],
                                   "usage": {"total_tokens": 7}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        upstream = _HS(("127.0.0.1", 0), MockUpstream)
        upstream_port = upstream.server_address[1]
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        sbx_path = wb.ROOT / "workbench-data" / "sandbox.json"
        sbx_path.parent.mkdir(exist_ok=True)
        sbx_path.write_text(json.dumps({
            "upstream_base": f"http://127.0.0.1:{upstream_port}",
            "upstream_key_env": "WB_TEST_UPSTREAM_KEY"}), encoding="utf-8")
        os.environ["WB_TEST_UPSTREAM_KEY"] = "sk-mock-upstream"
        st, r = http_post_json(port, "/gw/bad-token/v1/chat/completions", {"ping": 1})
        check("gateway bad token 401", st == 401, str(r)[:120])
        wb.TASKS.register_token("r9gw-token", "T0000")
        gw_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/gw/r9gw-token/v1/chat/completions",
            data=json.dumps({"model": "mock", "messages": []}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(gw_req, timeout=15) as resp:
                gw_status, gw_body = resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            gw_status, gw_body = e.code, {}
        check("gateway forwards to upstream", gw_status == 200
              and gw_body.get("choices", [{}])[0].get("message", {}).get("content") == "mock-ok",
              f"{gw_status} {str(gw_body)[:150]}")
        gw_info = wb.TASKS._gateway_tokens.get("r9gw-token") or {}
        check("gateway accounting bytes/requests", gw_info.get("bytes", 0) > 0
              and gw_info.get("requests", 0) == 1, str(gw_info))
        # R33：每令牌限速（把上限临时调成 1/min，第二次请求 429）
        sbx = json.loads(sbx_path.read_text(encoding="utf-8"))
        sbx["gateway_rate_per_min"] = 1
        sbx_path.write_text(json.dumps(sbx), encoding="utf-8")
        wb.TASKS.register_token("r33-rate-token", "T0000")
        codes = []
        for _ in range(2):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/gw/r33-rate-token/v1/chat/completions",
                data=json.dumps({"model": "mock", "messages": []}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    codes.append(resp.status)
            except urllib.error.HTTPError as e:
                codes.append(e.code)
        check("gateway per-token rate limit (R33)", codes == [200, 429], str(codes))
        wb.TASKS._gateway_tokens.pop("r33-rate-token", None)
        sbx["gateway_rate_per_min"] = 30
        sbx_path.write_text(json.dumps(sbx), encoding="utf-8")
        wb.TASKS._gateway_tokens.pop("r9gw-token", None)
        upstream.shutdown()

        # Fresh installs have no real Agent command yet.  The bundled demo
        # Agent must still exercise the same prompt → task → tail lifecycle,
        # while remaining explicitly non-submitting.
        st, r = http_post_json(port, "/api/task/start", {
            "dir": "wbtest", "slug": "testc", "demo": True, "agent": "custom-label"})
        check("demo task start without agent command", st == 200 and r.get("ok") is True
              and r.get("demo") is True, str(r)[:200])
        demo_tid = r.get("task", {}).get("id", "")
        demo_tail = {}
        for _ in range(60):        # R213：原为 20×0.5s；机器忙时抓题 / 对接代理 10 秒内跑不完会假红
            time.sleep(0.5)
            st, demo_tail = http_get(port, f"/api/task/tail?id={demo_tid}")
            if demo_tail.get("task", {}).get("status") in {"done", "failed"}:
                break
        check("demo task finished", demo_tail.get("task", {}).get("status") == "done",
              str(demo_tail.get("task", {})))
        check("demo task output", "[solver]" in (demo_tail.get("output") or "")
              and "flag" in (demo_tail.get("output") or ""),
              (demo_tail.get("output") or "")[-180:])
        st, tasks_payload = http_get(port, "/api/tasks")
        demo_item = next((t for t in tasks_payload.get("tasks", []) if t.get("id") == demo_tid), {})
        check("demo task is labelled", demo_item.get("mode") == "demo"
              and demo_item.get("agent") == "demo-agent", str(demo_item))

        st, r = http_post_json(port, "/api/action", {
            "action": "case.writeup", "params": {"dir": "wbtest", "case_dir": "cases/testc"}})
        check("writeup generated", st == 200 and r.get("ok") is True, str(r)[:200])
        check("writeup file exists", (case_dir_abs / "WRITEUP.md").exists())
        st, comp_after_writeup = http_get(port, "/api/competition?dir=wbtest")
        testc_after_writeup = next((c for c in comp_after_writeup.get("challenges", [])
                                    if c.get("slug") == "testc"), {})
        check("case doc count exposed", testc_after_writeup.get("case", {}).get("docs_count", 0) >= 1,
              str(testc_after_writeup.get("case", {})))

        # 健康详情：并发请求撞上首次构建时会得到 {"stale": True}（R86 单飞探测），
        # 重试等构建完成拿到完整形状（GitHub runner 实测偶发）。
        # R151 后构建含 docker_prefix 探测 + 60s docker version 探测——WSL 慢时
        # 构建可 >60s：R173 后无 prefix 线索时健康页立即回「预热中」三态（不再 stale 半天），
        # 窗口仅兜底已知 prefix 的慢探测。预热只在有快路径线索时做，测试进程不陪跑冷探测。
        try:
            import env_builder as _envb
            import shutil as _sh
            if (getattr(_envb, "_DOCKER_PROBED", False)
                    or _envb._prefix_cache_load_any()
                    or _sh.which("docker") or _sh.which("docker.exe")):
                _envb.docker_prefix()
        except Exception:  # noqa: BLE001
            pass
        st, h = http_get(port, "/api/health/detail")
        for _ in range(75):
            if st == 200 and "stats" in h and "docker" in h:
                break
            time.sleep(3.0)
            st, h = http_get(port, "/api/health/detail")
        check("health detail", st == 200 and "stats" in h and "docker" in h, str(h)[:120])
        # R151：docker 探测复用 prefix 发现 + 异常人话化——不允许原始异常类名漏给用户
        docker_detail = (h.get("docker") or {}).get("detail", "")
        check("health docker friendly (R151)",
              "FileNotFoundError" not in docker_detail and "repr(" not in docker_detail,
              docker_detail[:120])

        # R203：系统概况 = 功能在线矩阵（不是能力清单）
        mods = h.get("modules") or []
        need = {"key", "name", "group", "state", "detail", "metrics", "probe"}
        check("health modules present (R203)", len(mods) >= 12, f"modules={len(mods)}")
        check("health modules shape (R203)",
              all(need <= set(m) for m in mods),
              str(next((m for m in mods if not need <= set(m)), {}))[:160])
        check("health modules state enum (R203)",
              all(m.get("state") in ("online", "degraded", "off") for m in mods),
              str(sorted({m.get("state") for m in mods}))[:120])
        check("health modules covered by a group (R203)",
              all(m.get("group") in (h.get("groups") or []) for m in mods))
        summary = h.get("summary") or {}
        check("health summary math (R203)",
              summary.get("total") == len(mods)
              and summary.get("online") == sum(1 for m in mods if m["state"] == "online")
              and summary.get("off") == sum(1 for m in mods if m["state"] == "off"),
              str(summary)[:160])
        check("health overview fields (R203)",
              {"port", "host", "exposed", "uptime", "uptime_seconds"} <= set(h.get("overview") or {}),
              str(h.get("overview"))[:160])
        # 未启用项必须给出下一步（否则用户看到灰卡不知道怎么办）
        check("health off modules carry hint (R203)",
              all(m.get("hint") for m in mods if m["state"] == "off"),
              str([m["key"] for m in mods if m["state"] == "off" and not m.get("hint")])[:160])
        # 明确"在线"的模块不能是空说明
        check("health online modules have detail (R203)",
              all(str(m.get("detail") or "").strip() for m in mods if m["state"] == "online"))

        print("== 看板 / 提示词模板 / help ==")
        st, b = http_get(port, "/api/board?dir=wbtest&hours=24")
        check("board data", st == 200 and "lanes" in b, str(b)[:200])
        check("board agents summary (R72)", isinstance(b.get("agents"), list)
              and all(("running" in a and "slugs" in a) for a in b.get("agents", [])),
              str(b.get("agents"))[:150])
        task_lanes = [l for l in b.get("lanes", []) if l.get("kind") == "task"]
        check("task lanes carry slug (R72)",
              all("slug" in l for l in task_lanes) or not task_lanes,
              str(task_lanes)[:120])
        st, pk = http_get(port, "/api/prompt?dir=wbtest&slug=testc")
        check("R188 prompt ok with KB path", st == 200 and len(pk.get("prompt", "")) > 200,
              str(pk.get("prompt", ""))[:80])   # KB 命中为概率性，主流程不因注入失败（真实目录已人工验证注入）
        st, p1 = http_get(port, "/api/prompt?dir=wbtest&slug=testc&style=submit")
        st2, p2 = http_get(port, "/api/prompt?dir=wbtest&slug=testc&style=review")
        check("prompt styles differ",
              st == 200 and st2 == 200 and p1["prompt"] != p2["prompt"])
        st, h = http_get(port, "/api/help")
        check("api help", st == 200 and "agent_workflow" in h)

        print("== 令牌鉴权 ==")
        _sys.modules["wb_core"].RUNTIME["auth_token"] = "sekrit"  # N-06 拆包后令牌在 wb_http
        st, _ = http_get(port, "/api/action")   # 写入口（POST 路由 GET 探活也须凭证）
        check("401 without token (write path)", st == 401)
        # O-12: ?token= 查询串已废弃
        st, _ = http_get(port, "/api/action?token=sekrit")
        check("401 reject query token on api", st == 401)
        # 裸 Bearer token 在非 exchange 路由已不再接受
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/action",
                                     headers={"Authorization": "Bearer sekrit"})
        try:
            urllib.request.urlopen(req, timeout=10)
            check("401 reject raw bearer on non-exchange", False)
        except urllib.error.HTTPError as e:
            check("401 reject raw bearer on non-exchange", e.code == 401)
        # exchange：错误 token 401
        st, r = http_post_json(port, "/api/auth/exchange", {"token": "wrong"})
        check("401 exchange wrong token", st == 401 and r.get("code") == "E_BAD_TOKEN", str(r)[:200])
        # exchange：正确 token 200 + session
        st, r = http_post_json(port, "/api/auth/exchange", {"token": "sekrit"})
        check("200 exchange issues session", st == 200 and "session" in r
              and r.get("expires_in") == 900, str(r)[:200])
        session = r.get("session", "")
        check("session is base64url.sig format",
              "." in session and len(session.split(".")[1]) == 64, session[:80])
        # Authorization: Bearer <session> 200
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/competitions",
                                     headers={"Authorization": f"Bearer {session}"})
        st = urllib.request.urlopen(req, timeout=10).status
        check("200 with bearer token", st == 200)
        # O-12：?token= 已废弃——先 exchange 换 session，再带 Cookie 调用
        st, r = http_post_json(port, "/api/auth/exchange", {"token": "sekrit"})
        session = r.get("session", "")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/autosubmit",
                                     data=json.dumps({"dir": "wbtest", "enabled": False,
                                                      "max_live": 2}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Cookie": f"wb_session={session}"},
                                     method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            r = json.loads(resp.read())
        check("POST accepts session cookie", r.get("ok") is True or r.get("enabled") is False,
              str(r)[:200])
        _sys.modules["wb_core"].RUNTIME["auth_token"] = ""

        print("== Flag 猎手 / 自动提交配置 ==")
        st, r = http_get(port, "/api/autosubmit?dir=unset-comp")
        check("autosubmit default enabled", st == 200 and r.get("enabled") is True,
              str(r))
        case_art = comp / "cases" / "testc" / "artifacts"
        case_art.mkdir(exist_ok=True)
        (case_art / "more.txt").write_text("second flag{wb_test_flag_002} tail", encoding="utf-8")
        st, r = http_post_json(port, "/api/autosubmit",
                               {"dir": "wbtest", "enabled": False, "max_live": 2})
        check("autosubmit save", st == 200 and r.get("ok") is True and r.get("max_live") == 2)
        st, r = http_get(port, "/api/autosubmit?dir=wbtest")
        check("autosubmit read", st == 200 and r.get("enabled") is False and r.get("max_live") == 2)

        st, r = http_post_json(port, "/api/hunter/start", {"dir": "wbtest"})
        check("hunter start", st == 200 and r.get("ok") is True, str(r)[:200])
        hid = r.get("task", {}).get("id", "")
        for _ in range(30):
            time.sleep(1)
            st, r = http_get(port, f"/api/task/tail?id={hid}")
            if "HUNTER DONE" in (r.get("output") or ""):
                break
        check("hunter finished", "HUNTER DONE" in (r.get("output") or ""), (r.get("output") or "")[-200:])
        check("hunter agent label", r.get("task", {}).get("agent") == "flag-agent")
        st, case = http_get(port, "/api/case?dir=wbtest&case_dir=cases/testc")
        vals = {c["value"]: c["status"] for c in case.get("candidates", [])}
        check("hunter auto-validated C0002", vals.get("flag{wb_test_flag_002}") == "validated", str(vals))

        (comp / "submissions.jsonl").write_text(
            json.dumps({"time": "2026-08-30T00:00:00+00:00", "challenge_slug": "testc", "flag_sha256": "x", "dry_run": False, "outcome": "accepted"}) + '\n' +
            json.dumps({"time": "2026-08-30T00:01:00+00:00", "challenge_slug": "testc", "flag_sha256": "y", "dry_run": True, "outcome": "dry_run"}) + '\n',
            encoding="utf-8")
        st, r = http_get(port, "/api/submissions?dir=wbtest&after=0")
        check("submissions all", st == 200 and r.get("total") == 2 and len(r.get("entries")) == 2)
        st, r = http_get(port, "/api/submissions?dir=wbtest&after=2")
        check("submissions after", r.get("total") == 2 and r.get("entries") == [])

        print("== 开赛自动化代理（对接 + 抓题，mock CTFd）==")
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class MockCTFD(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path == "/api/v1/challenges":
                    body = json.dumps({"success": True, "data": [
                        {"id": "101", "name": "MockWeb", "category": "web", "value": 200},
                        {"id": "102", "name": "MockPwn", "category": "pwn", "value": 300},
                    ]}).encode()
                    ctype = "application/json"
                elif self.path == "/api/v1/challenges/101":
                    # R1：附件自动下载 —— 详情返回文件清单
                    body = json.dumps({"success": True,
                                       "data": {"files": ["/files/101/mock_art.txt"]}}).encode()
                    ctype = "application/json"
                elif self.path.startswith("/files/101/mock_art.txt"):
                    body = b"mock artifact bytes flag{mock_art_001}\n"
                    ctype = "application/octet-stream"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        mock = HTTPServer(("127.0.0.1", 0), MockCTFD)
        mock_port = mock.server_address[1]
        threading.Thread(target=mock.serve_forever, daemon=True).start()

        # 给临时比赛写入门户线索 + 启用环境变量令牌
        cfg_path = comp / "competition.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["platform"]["base_url"] = f"http://127.0.0.1:{mock_port}"
        cfg["platform"]["auth"] = {"header": "Authorization", "value_prefix": "Token ",
                                   "value_env": "WB_TEST_TOKEN"}
        cfg["platform"]["portal"] = {"login_url": f"http://127.0.0.1:{mock_port}/login"}
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        os.environ["WB_TEST_TOKEN"] = "mock-token-abc"

        st, r = http_post_json(port, "/api/agent/start", {"dir": "wbtest", "kind": "platform"})
        check("platform agent start", st == 200 and r.get("ok") is True, str(r)[:200])
        pid_ = r["task"]["id"]
        for _ in range(60):        # R213：原为 20×0.5s；机器忙时抓题 / 对接代理 10 秒内跑不完会假红
            time.sleep(0.5)
            st, r = http_get(port, f"/api/task/tail?id={pid_}")
            if "PLATFORM DONE" in (r.get("output") or ""):
                break
        check("platform agent done", "PLATFORM DONE configured=1" in (r.get("output") or ""),
              (r.get("output") or "")[-200:])
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        check("platform submit written",
              cfg["platform"]["submit"]["path"].endswith("/attempt"),
              json.dumps(cfg["platform"].get("submit", {}))[:120])

        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        # R7：走适配器缺省——不写显式 challenge_detail，由 platform_adapters 提供
        cfg["platform"]["adapter"] = "ctfd"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        check("adapter defaults applied",
              padapters.CTFdAdapter().apply_defaults({"base_url": "x"})["challenge_detail"]
              .get("path") == "/api/v1/challenges/{id}"
              and padapters.get_adapter({"adapter": "buuctf"}) is not None
              and padapters.get_adapter({"adapter": "nope"}) is None)
        st, r = http_post_json(port, "/api/agent/start", {"dir": "wbtest", "kind": "fetch"})
        check("fetch agent start", st == 200 and r.get("ok") is True, str(r)[:200])
        fid = r["task"]["id"]
        for _ in range(60):        # R213：原为 20×0.5s；机器忙时抓题 / 对接代理 10 秒内跑不完会假红
            time.sleep(0.5)
            st, r = http_get(port, f"/api/task/tail?id={fid}")
            if "FETCH DONE" in (r.get("output") or ""):
                break
        check("fetch agent done", "FETCH DONE registered=2" in (r.get("output") or ""),
              (r.get("output") or "")[-200:])
        check("fetch agent downloaded artifacts", "artifacts=1" in (r.get("output") or ""),
              (r.get("output") or "")[-200:])
        # categories 白名单：注入载荷必须被拒（该参数会拼进 shell 命令串）
        st, r = http_post_json(port, "/api/agent/start",
                               {"dir": "wbtest", "kind": "fetch", "categories": "web & calc & "})
        check("categories injection rejected", st == 400 and r.get("ok") is False, str(r)[:200])
        st, r = http_post_json(port, "/api/agent/start",
                               {"dir": "wbtest", "kind": "fetch", "categories": "web,crypto"})
        check("categories whitelist accepted", st == 200 and r.get("ok") is True, str(r)[:200])
        st, comp_view2 = http_get(port, "/api/competition?dir=wbtest")
        check("challenges auto-registered",
              {c["slug"] for c in comp_view2["challenges"]} >= {"c101", "c102"},
              str([c["slug"] for c in comp_view2["challenges"]]))
        fid = r["task"]["id"]
        fetch_out = ""
        for _ in range(60):        # R213：原为 20×0.5s；机器忙时抓题 / 对接代理 10 秒内跑不完会假红
            time.sleep(0.5)
            st, td = http_get(port, f"/api/task/tail?id={fid}")
            fetch_out = td.get("output", "")
            if "FETCH DONE" in fetch_out:
                break
        check("filtered fetch idempotent", "registered=0" in fetch_out
              and "artifacts=0" in fetch_out, fetch_out[-200:])
        import hashlib
        art = comp / "cases" / "c101" / "artifacts" / "mock_art.txt"
        check("artifact file stored", art.is_file()
              and b"flag{mock_art_001}" in art.read_bytes())
        case_data = json.loads((comp / "cases" / "c101" / "case.json").read_text(encoding="utf-8"))
        check("artifact registered with sha256",
              any(a.get("name") == "mock_art.txt"
                  and a.get("sha256") == hashlib.sha256(art.read_bytes()).hexdigest()
                  for a in case_data.get("artifacts", [])),
              str(case_data.get("artifacts"))[:200])

        # 抓题幂等：再跑一次必须全部跳过（按平台 ID / 名称去重），不得重复注册。
        # 原实现只在循环外快照 slug 集合且只按 slug 比对，列表里无平台 ID 时
        # 会用位置计数生成 slug（chall-1/2…），第二次运行必然全部"已存在"或被误建。
        st, r = http_post_json(port, "/api/agent/start", {"dir": "wbtest", "kind": "fetch"})
        check("fetch re-run accepted", st == 200 and r.get("ok") is True, str(r)[:200])
        fid2 = r["task"]["id"]
        for _ in range(60):        # R213：原为 20×0.5s；机器忙时抓题 / 对接代理 10 秒内跑不完会假红
            time.sleep(0.5)
            st, r = http_get(port, f"/api/task/tail?id={fid2}")
            if "FETCH DONE" in (r.get("output") or ""):
                break
        check("fetch is idempotent (registered=0)",
              "FETCH DONE registered=0" in (r.get("output") or ""),
              (r.get("output") or "")[-200:])
        st, comp_view3 = http_get(port, "/api/competition?dir=wbtest")
        check("no duplicate challenges after re-run",
              len(comp_view3["challenges"]) == len(comp_view2["challenges"]),
              f'{len(comp_view2["challenges"])} -> {len(comp_view3["challenges"])}')
        mock.shutdown()

        print("== R16：平台已解状态对账（mock 已解列表）==")
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["platform"]["solved"] = {"path": "/api/v1/users/me/solves",
                                     "items_field": "data",
                                     "map": {"challenge_id": "challenge_id"}}
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        # mock：用户已解 101（MockWeb），本地 case 未结算 → 应写事件
        # 直接改 mock 类源码不可行（已实例化）——改用独立 mock 服务做对账
        class MockSolved(_BH):
            def log_message(self, *a): pass
            def do_GET(self):
                body = json.dumps({"success": True, "data": [
                    {"challenge_id": 101, "solved": True}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        solved_mock = _HS(("127.0.0.1", 0), MockSolved)
        solved_port = solved_mock.server_address[1]
        threading.Thread(target=solved_mock.serve_forever, daemon=True).start()
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["platform"]["base_url"] = f"http://127.0.0.1:{solved_port}"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        r = subprocess.run([sys.executable, str(HERE / "fetch_challs.py"), str(comp), "--reconcile"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        check("reconcile runs", "RECONCILE DONE solved=1 fresh=1" in (r.stdout or ""),
              (r.stdout or r.stderr)[-200:])
        events = (comp / "events.jsonl").read_text(encoding="utf-8")
        check("platform_solved_detected event written", "platform_solved_detected" in events)
        check("challenges_new event written (R32)", "challenges_new" in events)
        solved_mock.shutdown()

        print("== case.init（手工目录补救入口）==")
        (comp / "cases" / "manual").mkdir(exist_ok=True)
        st, r = http_post_json(port, "/api/action", {
            "action": "case.init", "params": {"dir": "wbtest", "case_dir": "cases/manual",
                                              "name": "手工题", "category": "misc"}})
        check("case.init ok", st == 200 and r.get("ok") is True, str(r)[:200])
        check("case.json created", (comp / "cases" / "manual" / "case.json").exists())
        st, r = http_post_json(port, "/api/action", {
            "action": "case.init", "params": {"dir": "wbtest", "case_dir": "cases/manual",
                                              "name": "x", "force": True}})
        check("case.init force re-init", st == 200 and r.get("ok") is True, str(r)[:200])

        print("== R10：沙箱 smoke（Docker 可用才执行，CI 自动跳过）==")
        # CI runner 自带 docker 但没有本地构建的 ctfbox 镜像：以「所需镜像存在」为准，
        # 否则派发只会得到"镜像不存在"错误（GitHub Actions 曾因此连红）。
        smoke_img = wb.wb_sandbox.SANDBOX_DEFAULTS["images"]["misc"]
        if wb.envb.docker_available() and smoke_img in wb.envb.docker_images_set():
            wb.envb.docker_prefix()  # R57：先完成 prefix 探测/缓存（冷探可达 100s，别吃掉 POST 超时）
            st, r = http_post_json(port, "/api/task/start",
                                   {"dir": "wbtest", "slug": "testc", "sandbox": True}, timeout=180)
            check("sandbox dispatch", st == 200 and r.get("ok") is True, str(r)[:200])
            smoke_status, smoke_out = "", ""
            for _ in range(90):
                time.sleep(1)
                st, td = http_get(port, f"/api/task/tail?id={r['task']['id']}")
                smoke_status = td.get("task", {}).get("status", "")
                smoke_out = td.get("output", "")
                if smoke_status in ("done", "failed"):
                    break
            check("sandbox demo run in container", smoke_status == "done"
                  and "[solver] 完成" in smoke_out, f"{smoke_status} {smoke_out[-200:]}")
        else:
            check("sandbox smoke skipped (no docker / image not built)", True)

        print("== 比赛环境（env spec / 四层镜像矩阵）==")
        espec = importlib.util.spec_from_file_location("env_builder", HERE / "env_builder.py")
        envb = importlib.util.module_from_spec(espec)
        espec.loader.exec_module(envb)
        try:
            import yaml as pyyaml
        except ImportError:
            pyyaml = None
        ex_dir = HERE / "docker" / "envs"
        # env 骨架：init 建 comp.yaml，add-challenge 补题目 spec
        check("init created env/comp.yaml", (comp / "env" / "comp.yaml").exists())
        check("add-challenge wrote challenge spec",
              (comp / "env" / "challenges" / "testc.yaml").exists())
        # 双解析器一致性回归：示例 spec 与骨架 spec，mini ↔ PyYAML 必须等价
        yaml_inputs = [ex_dir / "comp.example.yaml",
                       ex_dir / "challenge.pwn-glibc235.example.yaml",
                       ex_dir / "challenge.web-lamp.example.yaml",
                       comp / "env" / "comp.yaml",
                       comp / "env" / "challenges" / "testc.yaml"]
        for y in yaml_inputs:
            if not y.exists():
                continue
            text = y.read_text(encoding="utf-8")
            mini = envb.parse_yaml_text(text)
            check(f"mini parse {y.name}",
                  isinstance(mini, dict) and mini.get("api") == "ctfbox/v1", str(mini)[:120])
            if pyyaml is not None:
                check(f"mini==pyyaml {y.name}", mini == pyyaml.safe_load(text),
                      f"mini={json.dumps(mini, ensure_ascii=False, default=str)[:200]}")
        # 合并语义：题目覆盖比赛、None 不覆盖
        mbase = {"run": {"network": "none", "caps": ["A"]}, "build": {"apt": ["x"]}}
        mres = envb.deep_merge(mbase, {"run": {"caps": ["B"]}, "build": None})
        check("deep_merge override", mres["run"]["caps"] == ["B"]
              and mres["run"]["network"] == "none" and mres["build"] == {"apt": ["x"]}, str(mres))
        # base_for：无显式 base 时题目跟题型层/L2，不继承 comp.yaml 的 base（防 web 题落到 misc 底座）
        check("base_for follows category then L2",
              envb.base_for("t", "x", "web", {}) == "ctfbox-web:0.1.0"
              and envb.base_for("t", "x", "web", {}, {"comp": {"image": "ctf-t:1"}}) == "ctf-t:1"
              and envb.base_for("t", "x", "web", {"base": "custom:1"}, {}) == "custom:1",
              f"{envb.base_for('t', 'x', 'web', {})}")
        # sync-solver：幂等生成 + skill 包 frontmatter + 约束层双写 + ai 层映射 + FLAG 占位校验
        envb.sync_solver_assets()
        sync2 = envb.sync_solver_assets()
        check("sync-solver idempotent", sync2["changed"] == [], str(sync2["changed"]))
        pwn_skill = HERE / "docker" / "base" / "skills" / "pwn" / "SKILL.md"
        check("skill pack generated", pwn_skill.is_file()
              and pwn_skill.read_text(encoding="utf-8").startswith("---\nname: ctf-pwn"),
              pwn_skill.read_text(encoding="utf-8")[:80] if pwn_skill.exists() else "missing")
        check("solver constraints 双写",
              (HERE / "docker" / "base" / "CLAUDE.md").is_file()
              and (HERE / "docker" / "base" / "AGENTS.md").is_file())
        check("ai 题型层映射", envb.CATEGORY_IMAGES.get("ai") == "ctfbox-ai:0.1.0"
              and bool(envb.PROBES.get("ai"))
              and envb.base_for("t", "x", "ai", {}) == "ctfbox-ai:0.1.0")
        bad = envb.compose_dict("t", "x", {"services": {"s": {
            "image": "busybox", "env": {"FLAG": "flag{real_flag_value}"}}}})
        check("FLAG 真值被拒绝", bool(bad[1]) and "占位" in bad[1][0], str(bad[1]))
        good = envb.compose_dict("t", "x", {"services": {"s": {
            "image": "busybox", "env": {"FLAG": "flag{placeholder-x}"}}}})
        check("FLAG 占位通过", not good[1], str(good[1]))
        # tag 规范：中文/空格/下划线归一化
        tag = envb.image_tag("HK 去吧 CTF", "Pwn_EasyHeap", "a" * 64)
        check("image_tag normalized", tag.startswith("ctf-hk-ctf-pwn-easyheap:2"), tag)
        # assets 路径逃逸必须被拒绝
        pwn_spec = envb.parse_yaml_text(
            (ex_dir / "challenge.pwn-glibc235.example.yaml").read_text(encoding="utf-8"))
        evil = dict(pwn_spec)
        evil["assets"] = [dict(pwn_spec["assets"][0], src="../../../etc/shadow")]
        problems = envb.validate_spec(comp, "wbtest", "pwn-easyheap", evil, True)
        check("asset escape rejected", any("逃逸" in p for p in problems), str(problems))
        # 渲染：FROM / USER ctf / heredoc / COPY
        comp_spec = envb.parse_yaml_text((ex_dir / "comp.example.yaml").read_text(encoding="utf-8"))
        merged_pwn = envb.deep_merge(comp_spec, pwn_spec)
        df = envb.render_dockerfile("t", "pwn-easyheap", merged_pwn, "ctfbox-pwn:0.1.0",
                                    merged_pwn.get("mirrors"))
        check("dockerfile rendered", "FROM ctfbox-pwn:0.1.0" in df and "USER ctf" in df
              and "CTFBOX_PRE" in df and "COPY --chmod=755 context/libc" in df, df[:200])
        # compose：internal 网络 + 占位 flag + 双向可解析
        web_spec = envb.parse_yaml_text(
            (ex_dir / "challenge.web-lamp.example.yaml").read_text(encoding="utf-8"))
        cdoc, cprobs = envb.compose_dict("t", "web-blog", web_spec)
        check("compose rendered", not cprobs and cdoc["name"] == "ctf-t-web-blog"
              and cdoc["networks"]["challnet"]["internal"] is True
              and str(cdoc["services"]["web"]["environment"]["FLAG"]).startswith("flag{placeholder"),
              str(cdoc)[:200])
        yml = envb.yaml_dump(cdoc)
        if pyyaml is not None:
            check("yaml_dump roundtrip", pyyaml.safe_load(yml) == cdoc, yml[:200])
        # 镜像选择优先级：.built.json 题目层 > 兜底；显式指定缺失硬失败；files 挂载进结果
        envb.save_built(comp, {"images": {"testc": {"image": "ctf-wbtest-testc:x"}}})
        sel = envb.resolve_image(comp, "testc", "crypto", default_image="default:x",
                                 category_images={}, exists=lambda t: t == "ctf-wbtest-testc:x")
        check("resolve prefers built challenge layer",
              sel["ok"] and sel["source"] == "challenge" and sel["image"] == "ctf-wbtest-testc:x",
              str(sel))
        sel4 = envb.resolve_image(comp, "testc", "crypto", default_image="default:x",
                                  category_images={}, exists=lambda t: False)
        check("explicit missing hard-fails (no silent fallback)",
              not sel4["ok"] and sel4["explicit_missing"] == "challenge"
              and sel4["image"] == "ctf-wbtest-testc:x", str(sel4))
        # files 挂载回归：用独立临时 spec，不污染 testc（后面 API 测试依赖其"空骨架"）
        (comp / "env" / "assets" / "mountcheck").mkdir(parents=True, exist_ok=True)
        (comp / "env" / "assets" / "mountcheck" / "hint.txt").write_text("x", encoding="utf-8")
        (comp / "env" / "challenges" / "mountcheck.yaml").write_text(
            "api: ctfbox/v1\nslug: mountcheck\ncategory: crypto\nbase: ctfbox-crypto:0.1.0\n"
            "files:\n  - src: hint.txt\n    dst: hint.txt\n", encoding="utf-8")
        sel3 = envb.resolve_image(comp, "mountcheck", "crypto", default_image="default:x",
                                  category_images={}, exists=lambda t: True)
        check("resolve_image carries files mounts",
              any(m["container"] == "/workspace/hint.txt" for m in sel3["mounts"]),
              str(sel3.get("mounts")))
        (comp / "env" / "challenges" / "mountcheck.yaml").unlink()
        envb.save_built(comp, {"images": {}})
        sel2 = envb.resolve_image(comp, "testc", "crypto", default_image="default:x",
                                  category_images={}, exists=lambda t: False)
        check("resolve falls back when nothing explicit",
              not sel2["ok"] and sel2["source"] == "fallback" and sel2["image"] == "default:x"
              and sel2["explicit_missing"] == "", str(sel2))
        # API：env/status（timeout 对齐 R10 的 180s：docker_prefix 冷探可达 100s+，
        # 磁盘缓存 1h TTL 过期后的第一轮请求会吃满冷探时间，90s 偶发不够）
        st, body = http_get(port, "/api/env/status?dir=wbtest", timeout=180)
        check("env/status 200", st == 200 and body.get("has_env") is True, str(body)[:200])
        check("env/status lists challenge",
              any(c["slug"] == "testc" for c in body.get("challenges", [])),
              str(body.get("challenges"))[:200])
        # API：env/build —— 空 spec 跳过（不依赖 Docker）；非法输入 400
        st, r = http_post_json(port, "/api/env/build", {"dir": "wbtest", "slug": "testc"})
        check("env/build dispatched", st == 200 and r.get("ok") is True, str(r)[:200])
        task_state, tail_out = "", ""
        deadline = time.time() + 20
        while time.time() < deadline:
            st, td = http_get(port, f"/api/task/tail?id={r['task']['id']}")
            task_state = td.get("task", {}).get("status", "")
            tail_out = td.get("output", "")
            if task_state in ("done", "failed"):
                break
            time.sleep(0.5)
        check("env build skips empty spec", task_state == "done" and "skipped-empty" in tail_out,
              f"status={task_state} out={tail_out[-200:]}")
        st, r = http_post_json(port, "/api/env/build", {"dir": "wbtest"})
        check("env/build without target rejected", st == 400, str(r)[:150])
        st, r = http_post_json(port, "/api/env/build", {"dir": "wbtest", "slug": "bad/../slug"})
        check("env/build bad slug rejected", st == 400, str(r)[:150])

        print("== 安全加固（N-01/N-02/N-03/N-12 回归）==")
        # split_cmd_template：argv 词法（含空格路径、引号、占位符、token 内嵌路径）
        split_cases = [
            ('python -u "C:/Program Files/x/demo.py" --prompt {prompt_file} --tag "a b"',
             {"prompt_file": "C:/tmp/a b/prompt.txt"},
             ["python", "-u", "C:/Program Files/x/demo.py", "--prompt",
              "C:/tmp/a b/prompt.txt", "--tag", "a b"]),
            ('python {solver_dir}/solver.py {prompt_file}',
             {"solver_dir": "C:/sp ace/wb", "prompt_file": "C:/tmp/p.txt"},
             ["python", "C:/sp ace/wb/solver.py", "C:/tmp/p.txt"]),
        ]
        check("split_cmd_template argv lexing",
              all(wb.split_cmd_template(t, **kv) == want for t, kv, want in split_cases),
              str([wb.split_cmd_template(t, **kv) for t, kv, _ in split_cases]))
        # N-03：非回环绑定无令牌必须拒绝（--allow-insecure 才可豁免）
        check("bind security gate",
              wb.validate_bind_security("0.0.0.0", "", False) is not None
              and wb.validate_bind_security("0.0.0.0", "tok", False) is None
              and wb.validate_bind_security("0.0.0.0", "", True) is None
              and wb.validate_bind_security("127.0.0.1", "", False) is None)
        # N-01 回归：categories 注入载荷拒绝，合法值放行
        st, r = http_post_json(port, "/api/agent/start",
                               {"dir": "wbtest", "kind": "fetch", "categories": "web & calc & "})
        check("agent categories injection rejected", st == 400, str(r)[:200])
        st, r = http_post_json(port, "/api/agent/start",
                               {"dir": "wbtest", "kind": "fetch", "categories": "web,crypto"})
        check("agent categories valid dispatched", st == 200 and r.get("ok") is True,
              str(r)[:200])
        # N-12/R46：Origin 白名单在 --token 模式下防 CSRF——evil Origin 403
        _sys.modules["wb_core"].RUNTIME["auth_token"] = "sekrit"
        _sys.modules["wb_routes"]._LOCAL_ORIGINS_CACHE.clear()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/action",
            data=json.dumps({"action": "competition.prioritize",
                             "params": {"dir": "wbtest"}}).encode(),
            headers={"Content-Type": "application/json", "Origin": "http://evil.example"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                origin_code = resp.status
        except urllib.error.HTTPError as e:
            origin_code = e.code
        check("cross-origin POST rejected", origin_code == 403, str(origin_code))
        _sys.modules["wb_core"].RUNTIME["auth_token"] = ""
        # R2：沙箱并发上限
        check("sandbox concurrency gate",
              wb.sandbox_concurrency_reason(3, 4) is None
              and wb.sandbox_concurrency_reason(4, 4) is not None
              and wb.sandbox_concurrency_reason(9, 0) is None
              and "max_concurrent_sandbox" in wb.sandbox_concurrency_reason(4, 4))
        st, r = http_post_json(port, "/api/action",
                               {"action": "competition.prioritize", "params": {"dir": "wbtest"}})
        check("same-origin POST unaffected", st == 200 and r.get("ok") is True, str(r)[:150])

        # R3：网关用量报表（按任务聚合）
        wb.TASKS._gateway_tokens.update({
            "t1": {"task": "T9001", "bytes": 100, "requests": 2, "issued": 1.0},
            "t2": {"task": "T9001", "bytes": 50, "requests": 1, "issued": 2.0},
            "t3": {"task": "T9002", "bytes": 7, "requests": 1, "issued": 3.0}})
        usage = wb.gateway_usage()
        check("gateway usage aggregation", usage["total_bytes"] == 157
              and usage["total_requests"] == 4 and usage["tasks"][0]["task"] == "T9001"
              and usage["tasks"][0]["tokens"] == 2, str(usage))
        for k in ("t1", "t2", "t3"):
            wb.TASKS._gateway_tokens.pop(k, None)
        st, u = http_get(port, "/api/gateway/usage")
        check("gateway usage endpoint", st == 200 and u.get("total_bytes") == 0, str(u)[:150])

        # R4：复盘报告导出（flag 必须脱敏——SKILL.md 红线第 8 条）
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.report", "params": {"dir": "wbtest"}})
        check("report action ok", st == 200 and r.get("ok") is True, str(r)[:200])
        report = comp / "report.md"
        check("report written", report.is_file()
              and "复盘报告" in report.read_text(encoding="utf-8"))
        report_text = report.read_text(encoding="utf-8")
        check("report redacts real flags", "flag{wb_test_flag_001}" not in report_text
              and "sha256:" in report_text, report_text[:200])

        # R5：triage 签名扩充（容器/固件/文件系统/数据库盲区）
        import tempfile as _tmod
        with _tmod.TemporaryDirectory(prefix="triage_r5_") as td:
            tdir = Path(td)
            (tdir / "rootfs.squashfs").write_bytes(b"hsqs" + b"\x00" * 64)
            (tdir / "data.db").write_bytes(b"SQLite format 3\x00" + b"\x00" * 32)
            fw = bytearray(64)
            fw[40:44] = b"_FVH"
            (tdir / "bios.rom").write_bytes(bytes(fw))
            tar = bytearray(512)
            tar[257:262] = b"ustar"
            (tdir / "bundle.tar").write_bytes(bytes(tar))
            tri_json = tdir / "triage.json"
            r = subprocess.run([sys.executable, str(SCRIPTS / "triage.py"), str(tdir),
                                "--json-out", str(tri_json)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            tri = json.loads(tri_json.read_text(encoding="utf-8")) if tri_json.exists() else {}
            magics = " ".join(i.get("magic", "") for i in tri.get("files", []))
            check("triage squashfs/sqlite/uefi/tar magics",
                  all(k in magics for k in ("SquashFS", "SQLite database",
                                            "UEFI firmware volume", "TAR archive")), magics[:160])
            check("triage routes firmware to forensics",
                  (tri.get("classification") or {}).get("primary") == "forensics",
                  str((tri.get("classification") or {}).get("scores"))[:120])

        # R34：并行构建（真实 docker；三个独立 misc 题层并发）
        # 与 R10 同规：CI runner 有 docker 但无本地类别镜像（挑战层 FROM 它），未构建则跳过
        if wb.envb.docker_available() and smoke_img in wb.envb.docker_images_set():
            for slug in ("par-a", "par-b", "par-c"):
                (comp / "env" / "challenges" / (slug + ".yaml")).write_text(
                    f"api: ctfbox/v1\nslug: {slug}\ncategory: misc\nbuild:\n  apt: [jq]\n",
                    encoding="utf-8")
            r2 = subprocess.run([sys.executable, str(HERE / "env_builder.py"), "build",
                                 str(comp), "--slug", "par-a", "--slug", "par-b",
                                 "--slug", "par-c", "--jobs", "3"],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace")
            built2 = wb.envb.read_built(comp)
            ok_count = sum(1 for s in ("par-a", "par-b", "par-c")
                           if (built2.get("images") or {}).get(s, {}).get("status") == "built")
            check("parallel build 3 layers", r2.returncode == 0 and ok_count == 3,
                  (r2.stderr or r2.stdout)[-200:] + " ok={}".format(ok_count))
            for slug in ("par-a", "par-b", "par-c"):
                tag = (built2.get("images") or {}).get(slug, {}).get("image")
                if tag:
                    subprocess.run([*wb.envb.docker_prefix(), "rmi", "-f", tag],
                                   capture_output=True, timeout=120)
                    built2.get("images", {}).pop(slug, None)
            wb.envb.save_built(comp, built2)

        # R12：任务日志轮转（隔离目录，避免真实任务日志干扰 mtime 排序）
        rot_comp = comp.parent / "rotcheck"
        log_dir = rot_comp / "scratch"
        log_dir.mkdir(parents=True, exist_ok=True)
        for i in range(5):
            lp = log_dir / f"rot-{i}.log"
            lp.write_text("x", encoding="utf-8")
            os.utime(lp, (time.time() - (10 - i) * 60, time.time() - (10 - i) * 60))
        removed = wb.prune_task_logs(rot_comp, keep=2)
        remaining = sorted(p.name for p in log_dir.glob("rot-*.log"))
        check("task log rotation keeps newest", removed == 3
              and remaining == ["rot-3.log", "rot-4.log"], f"removed={removed} {remaining}")
        shutil.rmtree(rot_comp, ignore_errors=True)

        # R18：文档一致性——动作白名单 ⊆ /api/help 文档
        help_doc = json.dumps(wb.API_HELP, ensure_ascii=False)
        missing = [name for name in wb.ACTIONS if name not in help_doc]
        check("API help covers all actions", not missing, f"missing: {missing}")

        print("== R112-L4：权限分级 ==")
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "observer-ai", "role": "observer"})
        obs_key = r.get("agent_key", "")
        fp_obs = case_fingerprint(port, "cases/testc")
        st, r = http_post_json(port, "/api/action", {
            "action": "case.status", "params": {"dir": "wbtest", "case_dir": "cases/testc",
                                                "status": "in_progress"}},
                               headers={"X-Agent-Key": obs_key})
        check("gw observer readonly 403 (R112)", st == 403 and r.get("code") == "E_READONLY_ROLE",
              str(r)[:150])
        check("R214 the observer's refused status change is not applied (403 was answered, then it went through)",
              case_fingerprint(port, "cases/testc") == fp_obs,
              f"{fp_obs} -> {case_fingerprint(port, 'cases/testc')}")
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "solver-b", "role": "solver"})
        sv_key = r.get("agent_key", "")
        # solver 写未认领的题 → 自动代为认领并放行（无感 UX）
        (comp / "cases" / "manual").mkdir(exist_ok=True)
        st, r = http_post_json(port, "/api/action", {
            "action": "case.hypothesis", "params": {"dir": "wbtest",
                                                    "case_dir": "cases/manual",
                                                    "title": "L4 probe", "rationale": "r",
                                                    "expected": "e"}},
                               headers={"X-Agent-Key": sv_key})
        check("gw unclaimed write auto-claims (R112)", st == 200 and r.get("ok") is True,
              str(r)[:150])
        d = http_get(port, "/api/agent-gw/directory")[1]
        claimed_by_b = any(c.get("slug") == "manual" and c.get("agent_name") == "solver-b"
                           for c in d.get("claims", []))
        check("gw auto-claim recorded (R112)", claimed_by_b, str(d.get("claims"))[:150])
        # 他人认领后写入 → 403 E_NOT_CLAIMED（防互删的核心守护）
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "solver-c"})
        st, r = http_post_json(port, "/api/action", {
            "action": "case.hypothesis", "params": {"dir": "wbtest",
                                                    "case_dir": "cases/manual",
                                                    "title": "intruder write", "rationale": "r",
                                                    "expected": "e"}},
                               headers={"X-Agent-Key": r.get("agent_key", "")})
        check("gw other-claim write blocked (R112)", st == 403
              and r.get("code") == "E_NOT_CLAIMED", str(r)[:150])

        print("== Agent 协作网关（R104）==")
        # 注册（admin session）→ key 一次性下发
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "claude-main", "capabilities": ["web", "pwn"]})
        agw_key = r.get("agent_key", "")
        check("gw register issues key", st == 200 and agw_key.startswith("agw_")
              and r.get("agent", {}).get("id"), str(r)[:150])
        # agent key 重复注册同名 → 新 key
        st, r2 = http_post_json(port, "/api/agent-gw/register", {"name": "claude-main"})
        check("gw re-register rotates key", st == 200 and r2.get("agent_key") != agw_key)
        agw_key = r2.get("agent_key", "")
        # 心跳 / 认领（X-Agent-Key 凭证）
        st, r = http_post_json(port, "/api/agent-gw/heartbeat",
                               {"status": "working", "current_slug": "testc"},
                               headers={"X-Agent-Key": agw_key})
        check("gw heartbeat", st == 200 and r.get("ok") is True, str(r)[:150])
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "testc"},
                               headers={"X-Agent-Key": agw_key})
        check("gw claim", st == 200 and r.get("ok") is True, str(r)[:150])
        # 用 agent key 调普通 API（鉴权集成）
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/competitions",
                                     headers={"X-Agent-Key": agw_key})
        st2 = urllib.request.urlopen(req, timeout=10).status
        check("gw agent key works on api", st2 == 200)
        # 注册第二个 agent 认领同题 → 409
        st, r3 = http_post_json(port, "/api/agent-gw/register", {"name": "codex-side"})
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "testc"},
                               headers={"X-Agent-Key": r3.get("agent_key", "")})
        check("gw double-claim 409", st == 409 and r.get("code") == "E_ALREADY_CLAIMED",
              str(r)[:150])
        # 释放后可再认领
        st, r = http_post_json(port, "/api/agent-gw/release", {"slug": "testc"},
                               headers={"X-Agent-Key": agw_key})
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "testc"},
                               headers={"X-Agent-Key": r3.get("agent_key", "")})
        check("gw re-claim after release", st == 200, str(r)[:150])
        # R152：active_claims 过滤过期认领（弃坑 agent 不再压住无人认领条）
        gwmod = wb.wb_gateway
        with tempfile.TemporaryDirectory() as td:
            troot = Path(td)
            reg = gwmod.register(troot, "ghost", ["web"])
            st_path = gwmod._store_path(troot)
            store = json.loads(st_path.read_text(encoding="utf-8"))
            store["claims"] = [
                {"slug": "old-chall", "agent_id": reg["agent"]["id"], "agent_name": "ghost",
                 "claimed_at": "2026-01-01T00:00:00",
                 "expires_at": "2026-01-01T00:45:00"},   # 早已过期
                {"slug": "live-chall", "agent_id": reg["agent"]["id"], "agent_name": "ghost",
                 "claimed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                 "expires_at": time.strftime(
                     "%Y-%m-%dT%H:%M:%S",
                     time.localtime(time.time() + 600))},
            ]
            st_path.write_text(json.dumps(store), encoding="utf-8")
            gwmod._dir_cache_clear()
            slugs = {c["slug"] for c in gwmod.active_claims(troot)}
            check("gw active_claims filters expired (R152)",
                  slugs == {"live-chall"}, str(slugs))
        # R111-L3：交接简报
        st, r = http_post_json(port, "/api/agent-gw/handoff",
                               {"slug": "testc", "summary": "已试 union 注入无果",
                                "findings": ["登录页 remember-me 参数可疑"]},
                               headers={"X-Agent-Key": agw_key})
        check("gw handoff records", st == 200 and r.get("ok") is True, str(r)[:150])
        # 交接后 dispatch 应注入简报（新 agent 视角）
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "handoff-taker"})
        st, d = http_get(port, f"/api/agent-gw/dispatch?dir=wbtest&slug=testc",
                         timeout=60) if False else (None, None)
        # 用带 key 的 GET dispatch
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/agent-gw/dispatch?dir=wbtest&slug=testc",
            headers={"X-Agent-Key": r3.get("agent_key", "")})
        d = json.loads(urllib.request.urlopen(req, timeout=60).read())
        prompt = (d.get("assignment") or {}).get("prompt", "")
        check("gw dispatch injects handoff (R111)", "交接简报" in prompt
              and "remember-me" in prompt, prompt[-200:])

        # 目录
        st, d = http_get(port, "/api/agent-gw/directory")
        check("gw directory", st == 200 and len(d.get("agents", [])) >= 2
              and len(d.get("claims", [])) >= 1, str(d)[:150])
        # agent key 不能吊销/注册
        st, r = http_post_json(port, "/api/agent-gw/revoke",
                               {"agent_id": "x"}, headers={"X-Agent-Key": agw_key})
        check("gw revoke admin-only", st == 403, str(r)[:120])
        # admin 吊销 → key 立即失效
        d = http_get(port, "/api/agent-gw/directory")[1]
        target = next(a["id"] for a in d["agents"] if a["name"] == "claude-main")
        st, r = http_post_json(port, "/api/agent-gw/revoke", {"agent_id": target})
        check("gw revoke ok", st == 200, str(r)[:120])

        print("== R168：多 AI 身份（编号 / 自标签 / 自助入网）==")
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "tag-bot", "label": "初版标签"})
        bot_key = r.get("agent_key", "")
        bot_tag = r.get("agent", {}).get("tag", "")
        check("gw register assigns AI tag", st == 200 and str(bot_tag).startswith("AI")
              and str(bot_tag)[2:].isdigit(), f"tag={bot_tag} {str(r)[:120]}")
        # 编号递增且唯一（AI1/AI2… 不重号）
        d = http_get(port, "/api/agent-gw/directory")[1]
        tags = [a.get("tag") for a in d.get("agents", []) if not a.get("revoked")]
        check("gw tags unique & sequential", len(tags) == len(set(tags))
              and all(str(t).startswith("AI") for t in tags), str(tags))
        check("gw directory sorted by seq",
              [int(a.get("seq") or 0) for a in d.get("agents", [])]
              == sorted(int(a.get("seq") or 0) for a in d.get("agents", [])),
              str([a.get("seq") for a in d.get("agents", [])]))
        # 自标签：agent 改自己的展示名/备注/能力，写进名册
        st, r = http_post_json(port, "/api/agent-gw/label",
                               {"label": "逆向专精", "note": "先跑 strings 再看 main",
                                "capabilities": ["re", "pwn"]},
                               headers={"X-Agent-Key": bot_key})
        check("gw label self-update", st == 200
              and r.get("agent", {}).get("label") == "逆向专精"
              and r.get("agent", {}).get("capabilities") == ["re", "pwn"], str(r)[:160])
        d = http_get(port, "/api/agent-gw/directory")[1]
        me = next((a for a in d["agents"] if a.get("name") == "tag-bot"), {})
        check("gw label visible in directory", me.get("label") == "逆向专精"
              and me.get("note", "").startswith("先跑 strings"), str(me)[:160])
        st, r = http_post_json(port, "/api/agent-gw/label", {"label": "x"},
                               headers={"X-Agent-Key": "agw_deadbeef"})
        check("gw label rejects bad key", st == 401, str(r)[:120])
        # 心跳落盘：状态不再被二次 _load 覆盖（旧实现的静默丢写）
        st, r = http_post_json(port, "/api/agent-gw/heartbeat",
                               {"status": "working", "current_slug": "testc"},
                               headers={"X-Agent-Key": bot_key})
        d = http_get(port, "/api/agent-gw/directory")[1]
        me = next((a for a in d["agents"] if a.get("name") == "tag-bot"), {})
        check("gw heartbeat persists status", me.get("status") == "working"
              and me.get("current_slug") == "testc", str(me)[:160])
        # 自助入网：入网码错 → 403；对 → 发新身份；重名 → 409
        join_code = wb.wb_gateway.rotate_join_token(wb.ROOT)
        check("gw join token issued", join_code.startswith("wbj_"), join_code[:12])
        st, r = http_post_json(port, "/api/agent-gw/join", {"name": "outsider"},
                               headers={"X-Join-Token": "wbj_wrong"})
        check("gw join rejects bad code", st == 403 and r.get("code") == "E_BAD_JOIN_TOKEN",
              str(r)[:120])
        st, r = http_post_json(port, "/api/agent-gw/join", {"name": "outsider"},
                               headers={"X-Join-Token": join_code})
        check("gw join issues key", st == 200 and r.get("agent_key", "").startswith("agw_")
              and str(r.get("agent", {}).get("tag", "")).startswith("AI"), str(r)[:160])
        check("gw join returns brief", "agent-gw/dispatch" in r.get("brief", ""),
              r.get("brief", "")[:80])
        # R178：join 响应含 onboarding 自举包（AI 不依赖 brief 文本也知道下一步）
        ob = r.get("onboarding") or {}
        check("gw join embeds onboarding (R178)",
              "agent-gw/join" in (ob.get("join", {}) or {}).get("endpoint", "")
              and isinstance(ob.get("next_steps"), list) and len(ob["next_steps"]) >= 5
              and "X-Agent-Key" in ob.get("auth_after_join", ""),
              str(ob)[:120])
        # R178：零认证发现端点——裸地址即可自举（不带头）
        st, h = http_get(port, "/api/agent-gw/hello")
        check("gw hello discoverable without auth (R178)",
              st == 200 and h.get("server") == "ctf-workbench"
              and "agent-gw/join" in (h.get("join", {}) or {}).get("endpoint", "")
              and any("dispatch" in s for s in h.get("next_steps", [])),
              str(h)[:120])
        # R178b：token 模式（共享开）下 hello 仍须放行——此前放在全局鉴权区，
        # 开共享即 401，自举仅剩本机模式可用（AI_B 全链路实测抓获）
        _sys.modules["wb_core"].RUNTIME["auth_token"] = "sekrit"
        st, h2 = http_get(port, "/api/agent-gw/hello")
        check("gw hello survives token mode (R178b)",
              st == 200 and h2.get("server") == "ctf-workbench",
              str(h2)[:100])
        _sys.modules["wb_core"].RUNTIME["auth_token"] = ""
        # R179：文档-实现一致性门——onboarding/brief 提到的每个 /api/ 端点
        # 必须真实存在于路由处理（防「文档写了但端点改名/删除」的漂移）
        import re as _re2
        doc_eps = sorted(set(_re2.findall(
            r"/api/[a-z\-]+(?:/[a-z\-]+)*",
            json.dumps(h2, ensure_ascii=False)
            + wb.wb_gateway.join_brief("http://x:8787/", "jt_t", dir_name="d"))))
        routes_src = (HERE / "wb_routes.py").read_text(encoding="utf-8")
        wired = [e for e in doc_eps
                 if f'"{e}"' not in routes_src]
        check("onboarding endpoints all wired (R179)", not wired,
              f"文档提到但路由不存在：{wired}")

        # 1m) R180：任务输出搜索转义用标准集（手写集漏 []-：搜索"[" SyntaxError
        #     被 catch 静默吞，输出区永远卡旧内容——R176 kb.js 同源漏网处）
        #     且全仓不得再出现手写转义集模式
        tasks_js = (HERE / "static" / "views" / "tasks.js").read_text(encoding="utf-8")
        hand_rolled = []
        for f in (HERE / "static").rglob("*.js"):
            if "vendor" in f.parts:
                continue
            t = f.read_text(encoding="utf-8", errors="replace")
            if ".includes(ch)" in t and "split(\"\")" in t:
                hand_rolled.append(f.relative_to(HERE).as_posix())
        check("task search escape standard, no hand-rolled sets (R180)",
              ".*+?^" in tasks_js and not hand_rolled,
              f"tasks.js 未用标准集 / 残留手写转义集：{hand_rolled}")
        st, r = http_post_json(port, "/api/agent-gw/join", {"name": "outsider"},
                               headers={"X-Join-Token": join_code})
        check("gw join rejects duplicate name", st == 409, str(r)[:120])
        # 入网信息只给管理员：token 模式下 agent key 读不到
        _sys.modules["wb_core"].RUNTIME["auth_token"] = "sekrit"
        # 浏览器换 session 的路径（api.js 现在先 exchange 再重试，不再拿裸 token 直连）
        st, r = http_post_json(port, "/api/auth/exchange", {"token": "sekrit"})
        sess = r.get("session", "")
        check("auth exchange issues session", st == 200 and len(sess) > 20, str(r)[:120])
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/competitions",
                                     headers={"Cookie": f"wb_session={sess}"})
        st2 = urllib.request.urlopen(req, timeout=10).status
        check("session cookie authorizes api", st2 == 200, str(st2))
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/agent-gw/join-info",
                                     headers={"X-Agent-Key": bot_key})
        try:
            urllib.request.urlopen(req, timeout=10)
            check("gw join-info admin-only", False)
        except urllib.error.HTTPError as e:
            check("gw join-info admin-only", e.code == 403, str(e.code))
        # 共享模式下未带管理员凭证 → 注册被拒（此前 register 绕过鉴权）
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "sneaky"})
        check("gw register requires admin in token mode", st == 401
              and r.get("code") == "E_ADMIN_REQUIRED", str(r)[:140])
        _sys.modules["wb_core"].RUNTIME["auth_token"] = ""
        # 吊销断言需要 --token 模式（开放模式无鉴权，200 是设计行为）
        _sys.modules["wb_core"].RUNTIME["auth_token"] = "sekrit"
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/agent-gw/whoami",
                                     headers={"X-Agent-Key": agw_key})
        try:
            urllib.request.urlopen(req, timeout=10)
            check("gw revoked key 401 (whoami)", False)
        except urllib.error.HTTPError as e:
            check("gw revoked key 401 (whoami)", e.code == 401)
        _sys.modules["wb_core"].RUNTIME["auth_token"] = ""
        # R68：docs.write 白名单 + 路径锁定
        st, r = http_post_json(port, "/api/action", {
            "action": "docs.write", "params": {"dir": "wbtest", "name": "day1.md",
                                               "content": "# Day1\\n内容"}})
        check("docs.write creates file", st == 200 and r.get("ok") is True
              and (comp / "docs" / "day1.md").exists(), str(r)[:150])
        st, r = http_post_json(port, "/api/action", {
            "action": "docs.write", "params": {"dir": "wbtest", "name": "../evil.md",
                                               "content": "x"}})
        check("docs.write rejects traversal", st == 400, str(r)[:150])
        st, r = http_post_json(port, "/api/action", {
            "action": "docs.write", "params": {"dir": "wbtest", "name": "a;b.sh",
                                               "content": "x"}})
        check("docs.write rejects bad ext", st == 400, str(r)[:150])
        # R42：registry 配置读写
        st, r = http_post_json(port, "/api/env/registry",
                               {"registry": "registry.example.com/team"})
        check("registry save", st == 200 and r.get("ok") is True, str(r)[:150])
        st, r = http_get(port, "/api/env/registry")
        check("registry read back", st == 200
              and r.get("registry") == "registry.example.com/team", str(r)[:150])
        st, r = http_post_json(port, "/api/env/registry", {"registry": "bad reg!!"})
        check("registry format rejected", st == 400, str(r)[:150])
        import pathlib as _pl
        reg_path = wb.ROOT / "workbench-data" / "registry.json"
        reg_path.unlink(missing_ok=True)

        print("== R182：题目子看板（per-agent 归属与协作聚合）==")
        # 专属题目，避免与其它协作段的认领状态互相干扰
        st, r = http_post_json(port, "/api/action", {
            "action": "challenge.register",
            "params": {"dir": "wbtest", "name": "CollabBoard", "category": "misc",
                       "slug": "collabc", "flag_patterns": ["flag\\{[^}]+\\}"]}})
        check("collabc registered", st == 200 and r.get("ok") is True, str(r)[:150])

        # 1) CLI --agent 归属直写
        r = subprocess.run([sys.executable, str(SCRIPTS / "case_manager.py"), "attempt",
                            str(comp / "cases" / "collabc"), "--hypothesis", "quick",
                            "--action", "本地手工尝试", "--result", "r", "--outcome",
                            "partial", "--agent", "HUMAN"],
                           capture_output=True, text=True, encoding="utf-8")
        check("cli --agent exit 0", r.returncode == 0, r.stderr[-120:])
        case_json = json.loads((comp / "cases" / "collabc" / "case.json")
                               .read_text(encoding="utf-8"))
        check("cli attempt agent field", case_json["attempts"][-1].get("agent") == "HUMAN",
              str(case_json["attempts"][-1]))

        # 2) agent-gw 全链路：register → claim → 带 key 写过程 → 身份自动落档
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "subboard-ai", "capabilities": ["misc"]})
        sub_key = r.get("agent_key", "")
        sub_tag = r.get("agent", {}).get("tag", "")
        check("sub register", st == 200 and sub_key.startswith("agw_") and sub_tag,
              str(r)[:150])
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc"},
                               headers={"X-Agent-Key": sub_key})
        check("sub claim collabc", st == 200 and r.get("ok") is True, str(r)[:150])
        st, r = http_post_json(port, "/api/action", {
            "action": "case.attempt",
            "params": {"dir": "wbtest", "case_dir": "cases/collabc",
                       "hypothesis": "quick", "action": "路线A：题面分析",
                       "result": "有进展", "outcome": "partial"}},
            headers={"X-Agent-Key": sub_key})
        check("gw write attempt ok", st == 200 and r.get("ok") is True, str(r)[:200])
        case_json = json.loads((comp / "cases" / "collabc" / "case.json")
                               .read_text(encoding="utf-8"))
        check("gw attempt agent auto-tagged",
              case_json["attempts"][-1].get("agent") == sub_tag,
              f'{case_json["attempts"][-1].get("agent")} != {sub_tag}')

        # 3) /api/case 返回 _collab（认领者 + 名册）
        st, r = http_get(port, "/api/case?dir=wbtest&case_dir=cases/collabc")
        collab = r.get("_collab") or {}
        check("collab claim exposed",
              (collab.get("claim") or {}).get("agent_tag") == sub_tag, str(collab)[:150])
        check("collab roster has agent",
              any(a.get("tag") == sub_tag for a in collab.get("agents", [])))

        # 4) /api/competition 的 case_summary 带认领徽标数据
        st, comp_view3 = http_get(port, "/api/competition?dir=wbtest")
        cb = next((c for c in comp_view3.get("challenges", []) if c["slug"] == "collabc"), {})
        check("summary claim_agent", cb.get("case", {}).get("claim_agent") == sub_tag,
              str(cb.get("case", {}))[:150])

        # 5) handoff → 认领释放 + 交接史入档 + 缓存视图同步失效
        st, r = http_post_json(port, "/api/agent-gw/handoff",
                               {"slug": "collabc", "summary": "路线A 阶段结论",
                                "findings": ["题面含 base64"]},
                               headers={"X-Agent-Key": sub_key})
        check("sub handoff", st == 200 and r.get("ok") is True, str(r)[:150])
        st, r = http_get(port, "/api/case?dir=wbtest&case_dir=cases/collabc")
        collab = r.get("_collab") or {}
        check("collab claim released", collab.get("claim") is None, str(collab)[:120])
        check("collab handoff recorded",
              any(h.get("agent_tag") == sub_tag and h.get("findings") == 1
                  for h in collab.get("handoffs", [])), str(collab.get("handoffs"))[:150])
        st, comp_view4 = http_get(port, "/api/competition?dir=wbtest")
        cb4 = next((c for c in comp_view4.get("challenges", []) if c["slug"] == "collabc"), {})
        check("summary claim_agent cleared after handoff (缓存失效)",
              cb4.get("case", {}).get("claim_agent") == "", str(cb4.get("case", {}))[:120])

        print("== R183：共解 / 邀请提示词 / 候选登记 ==")
        # 1) 共解：A 独占认领 → B 不带 co 仍 409（信息提示共解）→ B co:true 加入
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "co-a"})
        ka = r.get("agent_key", ""); tag_a = r.get("agent", {}).get("tag", "")
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "co-b"})
        kb = r.get("agent_key", ""); tag_b = r.get("agent", {}).get("tag", "")
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc"},
                               headers={"X-Agent-Key": ka})
        check("co A solo claim", st == 200 and r.get("co_solving") is False)
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc"},
                               headers={"X-Agent-Key": kb})
        check("co B without co → 409 with hint",
              st == 409 and "co:true" in str(r.get("error", "")), str(r)[:150])
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc", "co": True},
                               headers={"X-Agent-Key": kb})
        check("co B co:true joins", st == 200 and r.get("co_solving") is True
              and set(r.get("holders", [])) == {tag_a, tag_b}, str(r)[:150])
        # B 在共解题上可写
        st, r = http_post_json(port, "/api/action", {
            "action": "case.attempt",
            "params": {"dir": "wbtest", "case_dir": "cases/collabc", "hypothesis": "quick",
                       "action": "B 的共解尝试", "result": "ok", "outcome": "partial"},
            "params_agent_note": None}, headers={"X-Agent-Key": kb})
        check("co B can write", st == 200 and r.get("ok") is True, str(r)[:150])
        # _collab 多持有人
        st, r = http_get(port, "/api/case?dir=wbtest&case_dir=cases/collabc")
        cl = (r.get("_collab") or {})
        check("collab claims array", {c.get("agent_tag") for c in cl.get("claims", [])}
              == {tag_a, tag_b}, str(cl.get("claims"))[:150])
        # A handoff 只释放 A 自己，B 仍持有
        st, r = http_post_json(port, "/api/agent-gw/handoff",
                               {"slug": "collabc", "summary": "A 阶段结论"},
                               headers={"X-Agent-Key": ka})
        check("co A handoff", st == 200)
        st, r = http_get(port, "/api/case?dir=wbtest&case_dir=cases/collabc")
        tags_left = {c.get("agent_tag") for c in (r.get("_collab") or {}).get("claims", [])}
        check("co handoff keeps B", tags_left == {tag_b}, str(tags_left))

        # 2) 邀请提示词：真实地址/入网码/共解说明
        st = 0
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/agent-gw/invite?dir=wbtest")
        with urllib.request.urlopen(req, timeout=10) as resp:
            invite = resp.read().decode("utf-8")
            st = resp.status
        check("invite 200", st == 200)
        for frag in ("/api/agent-gw/join", "X-Join-Token", "dispatch?dir=wbtest",
                     '"co":true', "case.candidate_add", "X-Agent-Key"):
            check(f"invite contains {frag[:26]}", frag in invite)

        # 3) 手动登记 flag 候选
        st, r = http_post_json(port, "/api/action", {
            "action": "case.candidate_add",
            "params": {"dir": "wbtest", "case_dir": "cases/collabc",
                       "flag": "flag{r183_manual}", "source": "手工推导", "agent": "HUMAN"}})
        check("candidate_add ok", st == 200 and r.get("ok") is True
              and r.get("candidate_id"), str(r)[:150])
        case_json = json.loads((comp / "cases" / "collabc" / "case.json")
                               .read_text(encoding="utf-8"))
        added = [x for x in case_json.get("candidates", []) if x.get("value") == "flag{r183_manual}"]
        check("candidate_add persisted unverified+agent",
              added and added[0]["status"] == "unverified" and added[0]["agent"] == "HUMAN")

        print("== R184：老功能回归（variants/breakthrough/participants/team）==")
        r = subprocess.run([sys.executable, str(SCRIPTS / "case_manager.py"), "attempt",
                            str(comp / "cases" / "collabc"), "--hypothesis", "quick",
                            "--action", "爆破进度", "--result", "r", "--outcome", "failure",
                            "--agent", "HUMAN", "--variants", "230456"],
                           capture_output=True, text=True, encoding="utf-8")
        case_json = json.loads((comp / "cases" / "collabc" / "case.json").read_text(encoding="utf-8"))
        check("attempt variants stored", case_json["attempts"][-1].get("variants") == 230456)
        r = subprocess.run([sys.executable, str(SCRIPTS / "case_manager.py"), "finding",
                            str(comp / "cases" / "collabc"), "--claim", "关键突破",
                            "--source", "test", "--kind", "breakthrough"],
                           capture_output=True, text=True, encoding="utf-8")
        check("finding breakthrough kind ok", r.returncode == 0)
        st, cv = http_get(port, "/api/competition?dir=wbtest")
        cb5 = next((c for c in cv.get("challenges", []) if c["slug"] == "collabc"), {})
        check("summary participants", cb5.get("case", {}).get("participants") >= 1,
              str(cb5.get("case", {}))[:120])
        st, lb = http_get(port, "/api/leaderboard?dir=wbtest&mode=team")
        check("leaderboard team mode 200", st == 200, str(lb)[:120])

        print("== R186：agent 网关交互修复（对照 AG 调研验收）==")
        # 段内自持专用 agent（前段测试可能已轮换/吊销同名 key）
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "r186v"})
        agw_key = r.get("agent_key", "")
        me_name = "r186v"

        # AG-03 whoami：三态
        st, r = http_get(port, "/api/agent-gw/whoami")
        check("AG03 whoami no key", st == 401 and r.get("code") == "E_NO_AGENT_KEY", str(r)[:120])
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/agent-gw/whoami",
                                     headers={"X-Agent-Key": "agw_bogus"})
        try:
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as e:
            st, r = e.code, json.loads(e.read())
        check("AG03 whoami bad key", st == 401 and r.get("code") == "E_BAD_AGENT_KEY", str(r)[:120])
        st, r = http_get(port, "/api/agent-gw/whoami", headers={"X-Agent-Key": agw_key})
        check("AG03 whoami ok", st == 200 and r.get("agent", {}).get("tag")
              and "claims" in r and "server_time" in r, str(r)[:150])

        # AG-06 status 白名单
        st, r = http_post_json(port, "/api/agent-gw/heartbeat", {"status": "bogus"},
                               headers={"X-Agent-Key": agw_key})
        check("AG06 bogus status 400", st == 400 and r.get("code") == "E_BAD_STATUS"
              and "working" in str(r.get("allowed", "")), str(r)[:150])
        st, r = http_get(port, "/api/agent-gw/directory", headers={"X-Agent-Key": agw_key})
        me = next((a for a in r.get("agents", []) if a.get("name") == me_name), {})
        check("AG06 roster keeps last valid", me.get("status") != "bogus", str(me)[:100])

        # AG-10 handoff 校验 slug
        st, r = http_post_json(port, "/api/agent-gw/handoff",
                               {"slug": "nope", "summary": "x"}, headers={"X-Agent-Key": agw_key})
        check("AG10 unknown slug 404", st == 404 and r.get("code") == "E_UNKNOWN_SLUG", str(r)[:120])

        # AG-05 handoff 后复位
        http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc", "co": True},
                       headers={"X-Agent-Key": agw_key})
        http_post_json(port, "/api/agent-gw/heartbeat",
                       {"status": "working", "current_slug": "collabc"},
                       headers={"X-Agent-Key": agw_key})
        st, r = http_post_json(port, "/api/agent-gw/handoff",
                               {"slug": "collabc", "summary": "R186 验收交接"},
                               headers={"X-Agent-Key": agw_key})
        check("AG05 handoff ok", st == 200, str(r)[:120])
        st, r = http_get(port, "/api/agent-gw/directory", headers={"X-Agent-Key": agw_key})
        me = next((a for a in r.get("agents", []) if a.get("name") == me_name), {})
        check("AG05 current_slug cleared + idle",
              me.get("current_slug", "") == "" and me.get("status") == "idle",
              str(me)[:130])

        # AG-01 challenges 只读 + dispatch dry_run
        st, before = http_get(port, "/api/agent-gw/challenges?dir=wbtest",
                              headers={"X-Agent-Key": agw_key})
        check("AG01 challenges list", st == 200 and isinstance(before.get("challenges"), list)
              and any(c["slug"] == "collabc" for c in before.get("challenges", [])),
              str(before)[:150])
        st, r = http_get(port, "/api/agent-gw/dispatch?dir=wbtest&dry_run=1",
                         headers={"X-Agent-Key": agw_key})
        check("AG01 dry_run no claim", st == 200 and r.get("dry_run") is True
              and (r.get("assignment") or {}).get("claimed_now") is False, str(r)[:150])
        st, after = http_get(port, "/api/agent-gw/directory", headers={"X-Agent-Key": agw_key})
        my_after = [c for c in after.get("claims", []) if c.get("agent_tag") == me.get("tag")]
        check("AG01 dry_run left roster unchanged", not my_after, str(my_after)[:100])

        # AG-04 heartbeat 回带 TTL
        http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc", "co": True},
                       headers={"X-Agent-Key": agw_key})
        st, r = http_post_json(port, "/api/agent-gw/heartbeat", {},
                               headers={"X-Agent-Key": agw_key})
        check("AG04 heartbeat claims TTL", st == 200
              and any(c.get("slug") == "collabc" and 0 < c.get("remaining_s", 0) <= 2700
                      for c in r.get("claims", [])), str(r)[:150])
        http_post_json(port, "/api/agent-gw/release", {"slug": "collabc"},
                       headers={"X-Agent-Key": agw_key})

        # AG-02 一次报全 missing（candidate_add 已声明 required）
        st, r = http_post_json(port, "/api/action", {
            "action": "case.candidate_add", "params": {"dir": "wbtest"}},
            headers={"X-Agent-Key": agw_key})
        check("AG02 missing batch", st == 400 and r.get("code") == "E_MISSING_PARAMS"
              and "case_dir" in r.get("missing", []) and "flag" in r.get("missing", []),
              str(r)[:150])

        # AG-07 label 超长 400
        st, r = http_post_json(port, "/api/agent-gw/label",
                               {"label": "x" * 30}, headers={"X-Agent-Key": agw_key})
        check("AG07 label too long 400", st == 400 and r.get("code") == "E_LABEL_TOO_LONG",
              str(r)[:120])

        # AG-14 note 打码 flag
        http_post_json(port, "/api/agent-gw/label",
                       {"note": "solved it flag{leak_me_123}"},
                       headers={"X-Agent-Key": agw_key})
        st, r = http_get(port, "/api/agent-gw/directory", headers={"X-Agent-Key": agw_key})
        me = next((a for a in r.get("agents", []) if a.get("name") == me_name), {})
        check("AG14 note flag masked", "leak_me" not in str(me.get("note", ""))
              and "flag{***}" in str(me.get("note", "")), str(me.get("note"))[:100])

        # AG-17/18/13 端点
        st, r = http_get(port, "/api/agent-gw/contract")
        check("AG17 contract", st == 200 and r.get("version") and "endpoints" in r)
        st, r = http_get(port, "/api")
        check("AG18 /api index", st == 200 and "agent_workflow" in r)
        st, r = http_get(port, "/api/agent-gw/events?since=0", headers={"X-Agent-Key": agw_key})
        check("AG13 events stream", st == 200 and isinstance(r.get("events"), list)
              and any(e.get("kind") == "handoff" for e in r.get("events", [])),
              str(r)[:150])

        # AG-11 counts 别名
        st, cv = http_get(port, "/api/competition?dir=wbtest")
        cb7 = next((c for c in cv.get("challenges", []) if c["slug"] == "collabc"), {})
        cs = cb7.get("case", {})
        check("AG11 counts aliases", cs.get("candidates_count") is not None
              and cs.get("attempts_count") is not None, str(cs)[:130])

        st, r = http_get(port, "/api/about")
        check("R189 about payload", st == 200 and r.get("version")
              and len(r.get("features", [])) >= 4 and "changelog_md" in r,
              str(r)[:120])
        # R204：关于页重做——分版本更新记录 / 构建信息 / 运行现状
        secs = r.get("changelog_sections") or []
        has_log = "CHANGELOG.md 未找到" not in (r.get("changelog_md") or "")
        split_ok = (isinstance(secs, list)
                    and all({"title", "body", "latest"} <= set(s) for s in secs))
        if has_log:   # 测试根目录下可能没有 CHANGELOG，此时只校验形状
            split_ok = split_ok and len(secs) >= 3 and secs[0].get("latest") is True
        check("about changelog split (R204)", split_ok,
              f"sections={len(secs)} has_log={has_log}")
        check("about build info (R204)", isinstance(r.get("build"), dict),
              str(r.get("build"))[:120])
        # R209：版本号来源统一——有 tag 用 tag，没有则回落 CHANGELOG 最新版本段（与启动横幅同源）
        import wb_banner as _wb
        import wb_core as _wc
        _cl_ver, _pending = _wc.changelog_version()
        _no_tag = not (r.get("build") or {}).get("tag")
        check("R209 version falls back to CHANGELOG when there is no git tag",
              bool(_cl_ver)
              and (not _no_tag or r.get("version") in (_cl_ver, _cl_ver + "+dev"))
              and _wb._version() == _cl_ver + ("+dev" if _pending else ""),
              f"about={r.get('version')} changelog={_cl_ver} pending={_pending} "
              f"tag={(r.get('build') or {}).get('tag')} banner={_wb._version()!r}")
        stats = r.get("stats") or {}
        check("about stats reuse health (R204)",
              {"online", "total", "competitions", "challenges"} <= set(stats)
              and stats.get("total", 0) > 0
              and 0 <= stats.get("online", -1) <= stats.get("total", 0),
              str(stats)[:140])
        check("about features carry desc (R204)",
              all(f.get("desc") for f in r.get("features", [])),
              str([f.get("group") for f in r.get("features", []) if not f.get("desc")])[:120])

        print("== R192：题目容器环境（fake docker 端到端）==")
        import wb_env as _we
        fake_dir = Path(tempfile.mkdtemp(prefix="fake_docker_"))
        fake = fake_dir / "fake_docker.py"
        fake_src = [
            "import sys, pathlib",
            "args = sys.argv[1:]",
            "log = pathlib.Path(__file__).parent / 'calls.log'",
            "with open(log, 'a') as f: f.write(' '.join(args) + chr(10))",
            "if args and args[0] == 'ps': print('ctfenv-testenv')",
            "elif args and args[0] == 'run': print('container_id_123')",
            "elif args and args[0] == 'exec': print('FAKE_OUTPUT_line1'); print('FAKE_OUTPUT_line2')",
        ]
        fake.write_text(chr(10).join(fake_src), encoding="utf-8")
        _we.DOCKER_BIN = '"%s" "%s"' % (sys.executable, fake)

        tmp_root = Path(tempfile.mkdtemp(prefix="wb_env_root_"))
        (tmp_root / "workbench-data").mkdir()
        case_dir = comp / "cases" / "collabc"
        r = _we.open_env(tmp_root, comp, case_dir, "testenv", "crypto")
        check("env open ok", r.get("ok") is True and r.get("container") == "ctfenv-testenv",
              str(r)[:150])
        # R210：提示词让 AI 往 /workspace/work/ 写产物——真引擎实测这个目录并不存在，
        # AI 第一次写文件就 Directory nonexistent。开环境前必须建好（= case/work/）
        check("env open pre-creates the work dir the prompt tells agents to write to (R210)",
              (case_dir / "work").is_dir(), str(case_dir / "work"))
        r = _we.exec_cmd(tmp_root, "testenv", "echo hi")
        check("env exec output", r.get("ok") is True and "FAKE_OUTPUT_line1" in r.get("output", ""),
              str(r)[:150])
        r = _we.status(tmp_root, "testenv")
        check("env status running+ttl", r.get("testenv", {}).get("running") is True
              and r.get("testenv", {}).get("remaining_s", 0) > 0, str(r)[:120])
        calls = (fake_dir / "calls.log").read_text(encoding="utf-8", errors="replace")
        check("env docker args sane", "run -d --name ctfenv-testenv" in calls
              and "ctfbox-crypto" in calls and "--label wb.root=" in calls
              and ":/workspace/CLAUDE.md:ro" in calls and ":/workspace/AGENTS.md:ro" in calls
              and ":/workspace/.claude/skills:ro" in calls, calls[:150])
        r = _we.close(tmp_root, "testenv")
        check("env close", r.get("ok") is True and r.get("closed") == 1)
        _we.open_env(tmp_root, comp, case_dir, "testenv2", "pwn")
        reg = json.loads((tmp_root / "workbench-data" / "env-registry.json").read_text(encoding="utf-8"))
        reg["envs"]["testenv2"]["expires_ts"] = 1
        (tmp_root / "workbench-data" / "env-registry.json").write_text(json.dumps(reg), encoding="utf-8")
        dead = _we.reap_expired(tmp_root)
        check("env TTL reaped", "testenv2" in dead, str(dead))
        # R210：孤儿容器对账——带 ctfenv- 前缀却不在注册表里的：已退出的删；还在跑的只有
        # 「标签是本数据根 + 超过最长 TTL」才删。别的实例（比如回归套件自己起的临时服务，
        # 注册表是空的）不能把用户正在用的活环境当孤儿清掉。
        mine = _we.root_label(tmp_root)
        fake2 = fake_dir / "fake_docker2.py"
        fake2.write_text(chr(10).join([
            "import sys, pathlib, time",
            "args = sys.argv[1:]",
            "log = pathlib.Path(__file__).parent / 'calls2.log'",
            "with open(log, 'a') as f: f.write(' '.join(args) + chr(10))",
            "if args and args[0] == 'ps' and '-a' in args:",
            "    print('ctfenv-old\\texited\\t2020-01-01 00:00:00 +0800 CST')",
            # 「刚启动」必须真的是现在：用 UTC。此前拿本地墙钟配写死的 +0800，CI（UTC 时区）
            # 上会被算成 8 小时前 → 当成超时孤儿清掉 → 断言失败（v0.6.1 的 CI 因此变红）
            "    print('ctfenv-fresh\\trunning\\t' + time.strftime('%Y-%m-%d %H:%M:%S +0000 UTC', time.gmtime()) + '\\t" + mine + "')",
            "    print('garbage-without-tabs')",
            "    print('ctfenv-unlabelled\\trunning\\t2020-01-01 00:00:00 +0800 CST')",
            "    print('ctfenv-mine\\trunning\\t2020-01-01 00:00:00 +0800 CST\\t" + mine + "')",
            "    print('ctfenv-theirs\\trunning\\t2020-01-01 00:00:00 +0800 CST\\tother-root')",
            "    print('ctfenv-theirs-gone\\texited\\t2026-12-01 00:00:00 +0800 CST\\tother-root')",
        ]), encoding="utf-8")
        _we._SWEEP["at"] = 0.0
        _we.DOCKER_BIN = '"%s" "%s"' % (sys.executable, fake2)
        dead = _we.reap_expired(tmp_root)
        calls2 = (fake_dir / "calls2.log").read_text(encoding="utf-8", errors="replace")
        removed = {ln.split()[-1] for ln in calls2.splitlines() if ln.startswith("rm -f ")}
        check("env orphan sweep removes exited containers and its own over-TTL ones (R210)",
              dead == [] and {"ctfenv-old", "ctfenv-mine", "ctfenv-theirs-gone"} <= removed,
              f"removed={sorted(removed)} log={calls2[:300]}")
        check("env orphan sweep never removes another instance's running environment (R210)",
              not ({"ctfenv-fresh", "ctfenv-unlabelled", "ctfenv-theirs"} & removed),
              f"removed={sorted(removed)} log={calls2[:300]}")
        _we._SWEEP["at"] = 0.0
        _we.DOCKER_BIN = "docker"
        shutil.rmtree(fake_dir, ignore_errors=True)
        shutil.rmtree(tmp_root, ignore_errors=True)

        print("== R195：队员免登录只读（写仍鉴权）==")
        # 令牌模式下：无凭证可读进度端点
        sys.modules["wb_core"].RUNTIME["auth_token"] = "test-lan-token"
        st, r = http_get(port, "/api/competitions")
        check("R195 readonly competitions no-auth", st == 200, str(r)[:80])
        st, r = http_get(port, "/api/competition?dir=wbtest")
        check("R195 readonly competition no-auth", st == 200 and len(r.get("challenges", [])) >= 1,
              str(r)[:80])
        st, r = http_get(port, "/api/agent-gw/directory")
        check("R195 readonly directory no-auth", st == 200)
        # 写仍 401
        st, r = http_post_json(port, "/api/action",
                               {"action": "case.status", "params": {"dir": "wbtest",
                                "case_dir": "cases/collabc", "status": "closed"}})
        check("R195 write still 401", st == 401, str(r)[:80])
        # 静态页可直接打开
        st, _ = http_get(port, "/")
        check("R195 index open", st == 200)
        sys.modules["wb_core"].RUNTIME["auth_token"] = ""

        print("== R209：共享模式鉴权与安全收口 ==")
        _rc = sys.modules["wb_core"]
        _rc.RUNTIME["auth_token"] = "test-lan-token"
        _rc.RUNTIME["no_local_admin"] = False
        # 1) 空/未知 dir 不再回退到进程工作目录（此前共享模式下不登录即可读任意文本文件）
        for path in ("/api/file?dir=&path=workbench-data/lan-token.txt", "/api/tree?dir=",
                     "/api/events?dir=", "/api/case?dir=&case_dir=x",
                     "/api/file?dir=nope&path=x", "/api/submissions?dir=",
                     "/api/file?dir=&path=x&download=1"):
            st, r = http_get(port, path)
            check(f"R209 empty/unknown dir rejected {path.split('?')[0]}",
                  st == 404, f"{st} {str(r)[:80]}")
        # 2) 管理端点无凭证回 401（前端只对 401 自动续期；以前回 403，会话一过期 AI 看板就卡死）
        st, r = http_get(port, "/api/agent-gw/join-info")
        check("R209 join-info no-cred is 401", st == 401 and r.get("code") == "E_AUTH_REQUIRED",
              f"{st} {str(r)[:80]}")
        st, r = http_get(port, "/api/agent-gw/invite?dir=wbtest")
        check("R209 GET invite no-cred is 401", st == 401, f"{st} {str(r)[:80]}")
        st, r = http_post_json(port, "/api/agent-gw/invite", {})
        check("R209 POST invite no-cred is 401 (was an unauthenticated join-token leak)",
              st == 401, f"{st} {str(r)[:80]}")
        st, r = http_post_json(port, "/api/competition/scan-folder", {"name": "wbtest"})
        check("R209 scan-folder no-cred is 401", st == 401 and r.get("code") == "E_AUTH_REQUIRED",
              f"{st} {str(r)[:80]}")
        st, r = http_post_json(port, "/api/share", {"enabled": False})
        check("R209 share toggle no-cred is 401", st == 401 and r.get("code") == "E_AUTH_REQUIRED",
              f"{st} {str(r)[:80]}")
        # 3) 本机免密登录：回环连接即可签发管理员会话
        st, r = http_post_json(port, "/api/auth/local", {})
        sess = r.get("session", "") if isinstance(r, dict) else ""
        check("R209 local login issues admin session",
              st == 200 and sess.startswith("eyJ") and r.get("local") is True, f"{st} {str(r)[:80]}")
        auth = {"Authorization": "Bearer " + sess}
        st, r = http_get(port, "/api/agent-gw/join-info", headers=auth)
        check("R209 join-info works with local session", st == 200 and "join_token" in r,
              f"{st} {str(r)[:80]}")
        # 浏览器跨站请求不能借本机免密登录（CSRF）
        st, r = http_post_json(port, "/api/auth/local", {}, headers={"Origin": "https://evil.example"})
        check("R209 local login rejects cross-site Origin",
              st == 403 and r.get("code") == "E_BAD_ORIGIN", f"{st} {str(r)[:80]}")
        st, r = http_post_json(port, "/api/share/base-url", {"url": "http://127.0.0.1:8787/"},
                               headers={**auth, "Origin": f"http://127.0.0.1:{port}"})
        check("R209 same-origin POST (Origin host == Host) passes origin check",
              st == 400 and r.get("code") == "E_BAD_URL", f"{st} {str(r)[:80]}")  # 过了来源与管理员校验，卡在地址合法性
        st, r = http_post_json(port, "/api/share/base-url", {"url": "http://127.0.0.1:8787/"},
                               headers={**auth, "Origin": "https://evil.example"})
        check("R209 cross-origin POST rejected", st == 403 and r.get("code") == "E_BAD_ORIGIN",
              f"{st} {str(r)[:80]}")
        # 4) --no-local-admin 可关闭本机免密
        _rc.RUNTIME["no_local_admin"] = True
        st, r = http_post_json(port, "/api/auth/local", {})
        check("R209 --no-local-admin disables local login",
              st == 403 and r.get("code") == "E_LOCAL_ADMIN_OFF", f"{st} {str(r)[:80]}")
        _rc.RUNTIME["no_local_admin"] = False
        # 5) 会话滑动续期：剩余不足一半时随响应换发新 cookie
        import wb_routes as _wr
        _old_ttl = _wr._SESSION_TTL
        _wr._SESSION_TTL = 20
        st, r = http_post_json(port, "/api/auth/local", {})
        s2 = r.get("session", "")
        _wr._SESSION_TTL = 60          # 签发时 TTL 20s，现在按 60s 判定 → 剩余不足一半
        _req = urllib.request.Request(f"http://127.0.0.1:{port}/api/competitions",
                                      headers={"Cookie": "wb_session=" + s2})   # 滑动续期看的是 cookie
        with urllib.request.urlopen(_req, timeout=15) as _resp:
            _setc = _resp.headers.get("Set-Cookie", "")
        _wr._SESSION_TTL = _old_ttl
        check("R209 sliding renewal re-issues session cookie",
              "wb_session=" in _setc and s2 not in _setc, _setc[:80])
        st, r = http_get(port, "/api/agent-gw/join-info", headers=auth)
        check("R209 original session still valid after slide", st == 200, str(st))

        print("== R209：agent key 写权限收口 ==")
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "r209-solver", "capabilities": ["web"]}, headers=auth)
        sk = r.get("agent_key", "")
        check("R209 register solver", st == 200 and sk.startswith("agw_"), str(r)[:80])
        st, r = http_post_json(port, "/api/agent-gw/register",
                               {"name": "r209-observer", "role": "observer"}, headers=auth)
        ok_key = r.get("agent_key", "")
        check("R209 register observer", st == 200 and ok_key.startswith("agw_"), str(r)[:80])
        attempt = {"action": "case.attempt", "params": {"dir": "wbtest", "case_dir": "cases/collabc",
                   "hypothesis": "quick", "action": "x", "result": "y", "outcome": "failure"}}
        fp_obs = case_fingerprint(port, "cases/collabc")
        # Bearer 形式的 agent key 也必须校验认领（此前只认 X-Agent-Key 头，换成 Bearer 即可绕过）
        st, r = http_post_json(port, "/api/action", attempt, headers={"Authorization": "Bearer " + sk})
        check("R209 Bearer agw_ cannot bypass claim check",
              st == 403 and r.get("code") == "E_NOT_CLAIMED", f"{st} {str(r)[:80]}")
        for hdr_name, hdr in (("X-Agent-Key", {"X-Agent-Key": ok_key}),
                              ("Bearer", {"Authorization": "Bearer " + ok_key})):
            st, r = http_post_json(port, "/api/action", attempt, headers=hdr)
            check(f"R209 observer write denied via {hdr_name}",
                  st == 403 and r.get("code") == "E_READONLY_ROLE", f"{st} {str(r)[:80]}")
        check("R214 the observer's refused writes leave no attempt behind",
              case_fingerprint(port, "cases/collabc") == fp_obs,
              f"{fp_obs} -> {case_fingerprint(port, 'cases/collabc')}")
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "collabc"}, headers={"X-Agent-Key": ok_key})
        check("R209 observer claim denied", st == 403 and r.get("code") == "E_READONLY_ROLE",
              f"{st} {str(r)[:80]}")
        claims_r214 = http_get(port, "/api/agent-gw/directory")[1].get("claims") or []
        check("R214 the observer's refused claim is not recorded",
              not any(c.get("slug") == "collabc" and "observer" in str(c.get("agent_name") or "")
                      for c in claims_r214), str(claims_r214)[:200])
        st, r = http_post_json(port, "/api/agent-gw/heartbeat", {"status": "working"}, headers={"X-Agent-Key": ok_key})
        check("R209 observer heartbeat allowed", st == 200 and r.get("ok") is True, f"{st} {str(r)[:80]}")
        # solver 的三次拒绝：除了状态码，还要确认真实提交 / 删题 / 启动任务都没有发生
        subs_path = comp / "submissions.jsonl"

        def subs_count() -> int:
            return len(subs_path.read_text(encoding="utf-8").splitlines()) if subs_path.exists() else 0
        fp_solver, n_subs = case_fingerprint(port, "cases/collabc"), subs_count()
        slugs_before = [c.get("slug") for c in (http_get(port, "/api/competition?dir=wbtest")[1].get("challenges") or [])]
        st, r = http_post_json(port, "/api/action", {"action": "submit.live", "params": {
            "dir": "wbtest", "case_dir": "cases/collabc", "candidate_id": "C0001"}},
            headers={"X-Agent-Key": sk})
        check("R209 solver cannot submit.live", st == 403 and r.get("code") == "E_ADMIN_ONLY",
              f"{st} {str(r)[:80]}")
        st, r = http_post_json(port, "/api/action", {"action": "competition.remove_challenge", "params": {
            "dir": "wbtest", "slug": "collabc"}}, headers={"X-Agent-Key": sk})
        check("R209 solver cannot remove challenges", st == 403 and r.get("code") == "E_ADMIN_ONLY",
              f"{st} {str(r)[:80]}")
        n_tasks = len(http_get(port, "/api/tasks")[1].get("tasks") or [])
        st, r = http_post_json(port, "/api/task/start", {"dir": "wbtest", "slug": "collabc"},
                               headers={"X-Agent-Key": sk})
        check("R209 solver cannot start tasks", st == 403 and r.get("code") == "E_ADMIN_ONLY",
              f"{st} {str(r)[:80]}")
        slugs_after = [c.get("slug") for c in (http_get(port, "/api/competition?dir=wbtest")[1].get("challenges") or [])]
        n_tasks_after = len(http_get(port, "/api/tasks")[1].get("tasks") or [])
        check("R214 the solver's refused live submit / challenge removal / task start leave no trace",
              case_fingerprint(port, "cases/collabc") == fp_solver and subs_count() == n_subs
              and slugs_after == slugs_before and n_tasks_after == n_tasks,
              f"case {fp_solver} -> {case_fingerprint(port, 'cases/collabc')}; "
              f"submissions {n_subs} -> {subs_count()}; challenges {slugs_before} -> {slugs_after}; "
              f"tasks {n_tasks} -> {n_tasks_after}")
        st, body = http_get(port, "/api/agent-gw/invite?dir=wbtest", headers={"X-Agent-Key": sk})
        check("R209 agent key cannot read invite (contains join token)",
              st in (401, 403) and not (isinstance(body, (bytes, str)) and b"X-Join-Token" in body),
              f"{st} {str(body)[:80]}")
        st, r = http_post_json(port, "/api/action", attempt, headers=auth)
        check("R209 admin session still allowed to write", st == 200, f"{st} {str(r)[:80]}")

        print("== R209：介入提示词（唯一模板 + 对外地址）==")
        import wb_core as _wc
        _real_local_urls = _wc.local_urls
        _wc.local_urls = lambda port_: ["http://127.0.0.1:8787/", "http://192.168.50.5:8787/",
                                        "http://10.1.2.3:8787/"]
        _old_exposed, _old_base = _rc.RUNTIME.get("exposed"), _rc.RUNTIME.get("base_url")
        _rc.RUNTIME["exposed"] = True
        try:
            st, text = http_get(port, "/api/agent-gw/invite?dir=wbtest", headers=auth)
            text = text.decode("utf-8") if isinstance(text, bytes) else str(text)
            check("R209 invite served to admin", st == 200 and "你是 CTF 工作台的协作 agent" in text,
                  f"{st} {text[:80]}")
            check("R209 invite uses the LAN address, never 127.0.0.1, in commands",
                  "curl -s -X POST http://192.168.50.5:8787/api/agent-gw/join" in text
                  and "http://127.0.0.1:8787/api/" not in text, text[:200])
            check("R209 invite lists other NICs as fallback (no loopback)",
                  "备选地址" in text and "http://10.1.2.3:8787" in text and "127.0.0.1" not in text,
                  text[:260])
            for needle in ('"co":true', "agent-gw/env", '"dir":"wbtest"', "case.candidate_add",
                           "agent-gw/whoami", "agent-gw/handoff", "agent-gw/release", "不抢题"):
                check(f"R209 invite covers {needle}", needle in text, needle)
            check("R209 invite names the competition", "比赛目录：wbtest" in text, text[:200])
        finally:
            _wc.local_urls = _real_local_urls
            _rc.RUNTIME["exposed"] = _old_exposed
            if _old_base is not None:
                _rc.RUNTIME["base_url"] = _old_base
        # hello（零认证）带共享状态，供队员浏览器显示「共享中」
        st, r = http_get(port, "/api/agent-gw/hello")
        check("R209 hello exposes shared flag", st == 200 and "exposed" in r and "base_url" in r,
              str(r)[:80])

        print("== R209：单实例守卫 / 横幅默认比赛 / 工具函数 ==")
        check("R209 existing-instance probe recognises running workbench",
              wb._existing_instance(port).get("workbench") is True)
        import socket as _sock
        _s = _sock.socket(); _s.bind(("127.0.0.1", 0)); _free = _s.getsockname()[1]; _s.close()
        check("R209 existing-instance probe returns {} on a free port",
              wb._existing_instance(_free) == {}, str(wb._existing_instance(_free)))
        import io as _io, contextlib as _ctx
        _buf = _io.StringIO()
        with _ctx.redirect_stdout(_buf):
            wb.print_banner(url="http://127.0.0.1:8787/", root=tmp, comps=[
                {"dir": "aaa-empty", "name": "aaa-empty", "configured": False, "challenges": 0},
                {"dir": "wbtest", "name": "wbtest", "configured": True, "challenges": 3}],
                default="")
        _banner = _buf.getvalue()
        check("R209 banner default matches API rule (first configured, not first dir)",
              "默认 wbtest" in _banner and "aaa-empty" not in _banner, _banner[:200])
        st, r = http_get(port, "/api/competitions")
        check("R209 banner and /api/competitions agree on default", r.get("default") == "wbtest",
              str(r.get("default")))
        ms, nc, cd, sd = _wc.make_slug, _wc.normalize_category, _wc.check_dir_name, _wc.safe_dir_name
        check("R209 make_slug: mixed name → ascii + stable hash",
              re.fullmatch(r"rsa_[0-9a-f]{6}", ms("RSA分析题")) is not None, ms("RSA分析题"))
        check("R209 make_slug: pure CJK → ch_<hash>",
              re.fullmatch(r"ch_[0-9a-f]{6}", ms("栈溢出入门")) is not None, ms("栈溢出入门"))
        check("R209 make_slug: ascii name kept readable", ms("Baby RSA") == "baby_rsa", ms("Baby RSA"))
        check("R209 make_slug: stable across calls", ms("RSA分析题") == ms("RSA分析题"))
        check("R209 make_slug: dedupes against taken set",
              ms("Baby RSA", taken={"baby_rsa"}) == "baby_rsa_2", ms("Baby RSA", taken={"baby_rsa"}))
        for raw, want in (("密码", "crypto"), ("逆向", "reverse"), ("杂项", "misc"), ("取证", "forensics"),
                          ("web-入门", "web"), ("re", "reverse"), ("Crypto", "crypto"), ("区块链", None)):
            check(f"R209 normalize_category({raw}) == {want}", nc(raw) == want, str(nc(raw)))
        for bad in ("a/b", "a\\b", "..", ".hidden", "CON", "x."):
            try:
                cd(bad); _raised = False
            except ValueError:
                _raised = True
            check(f"R209 check_dir_name rejects {bad!r}", _raised)
        check("R209 check_dir_name accepts CJK + spaces", cd("261115 新比赛") == "261115 新比赛")
        check("R209 safe_dir_name strips dangerous chars", sd("2026 决赛/FINAL:x") == "2026 决赛 FINAL x",
              sd("2026 决赛/FINAL:x"))
        check("R209 within(): sibling-prefix dir is outside",
              _wc.within(tmp / "doc", tmp / "doc_secret" / "a.md") is False
              and _wc.within(tmp / "doc", tmp / "doc" / "a.md") is True)

        print("== R209：文件夹导入（中文题名 / 附件入库 / 幂等 / 自动发现）==")
        fc = tmp / "比赛" / "文件夹赛"
        (fc / "密码" / "RSA分析题").mkdir(parents=True)
        (fc / "密码" / "RSA分析题" / "task.py").write_text("print('rsa')", encoding="utf-8")
        (fc / "密码" / "RSA分析题" / "题面.md").write_text("RSA 共模攻击：给了两组 c 和 n", encoding="utf-8")
        (fc / "web" / "SQL 注入题").mkdir(parents=True)
        (fc / "web" / "SQL 注入题" / "app.zip").write_bytes(b"PK\x05\x06" + b"\0" * 18)
        (fc / "misc" / "空题目").mkdir(parents=True)          # 没有附件的题目也要能导入
        (fc / "笔记").mkdir()
        (fc / "笔记" / "notes.txt").write_text("not a challenge", encoding="utf-8")   # 不是分类目录
        st, r = http_get(port, "/api/competition/importable")
        found = next((x for x in r.get("importable", []) if x["dir"] == "文件夹赛"), None)
        check("R209 importable discovers uninitialised folder tree (no auth needed)",
              st == 200 and found and found["initialized"] is False and found["count"] == 3
              and found["categories"] == {"crypto": 1, "web": 1, "misc": 1}, str(r)[:200])
        check("R209 importable ignores archive dirs without category folders",
              all(x["dir"] != "aaa-empty" and x["dir"] != "2606" for x in r.get("importable", [])),
              str([x["dir"] for x in r.get("importable", [])]))
        st, r = http_post_json(port, "/api/competition/scan-folder", {"name": "文件夹赛"}, headers=auth)
        check("R209 scan-folder imports Chinese-named challenges",
              st == 200 and r.get("ok") is True and r.get("registered") == 3 and r.get("skipped") == 0
              and not r.get("errors"), str(r)[:240])
        slugs = [x["slug"] for x in r.get("imported", [])]
        check("R209 scan-folder slugs are ASCII (docker-safe)",
              len(slugs) == 3 and all(re.fullmatch(r"[a-z0-9_]+", s) for s in slugs), str(slugs))
        check("R209 scan-folder returns the competition dir for the UI to open",
              r.get("dir") == "文件夹赛", str(r.get("dir")))
        check("R209 scan-folder registers attachments as artifacts",
              sum(x.get("artifacts", 0) for x in r.get("imported", [])) == 2
              and next(x for x in r["imported"] if x["category"] == "web")["artifacts"] == 1, str(r)[:240])
        st, view = http_get(port, "/api/competition?dir=" + urllib.parse.quote("文件夹赛"))
        by_cat = {c["slug"]: c for c in view.get("challenges", [])}
        rsa = next(c for c in view["challenges"] if c["name"] == "RSA分析题")
        check("R209 scan-folder keeps the Chinese display name and alias category",
              view.get("configured") is True and rsa["category"] == "crypto"
              and rsa.get("description", "").startswith("RSA 共模攻击"), str(rsa)[:200])
        check("R209 imported case has artifacts and README was not swallowed as an attachment",
              rsa["case"].get("artifacts_count") == 1, str(rsa.get("case"))[:200])
        check("R209 original files stay in place after import",
              (fc / "密码" / "RSA分析题" / "task.py").is_file())
        st, r = http_post_json(port, "/api/competition/scan-folder", {"name": "文件夹赛"}, headers=auth)
        check("R209 scan-folder is idempotent (re-scan skips, no errors)",
              r.get("registered") == 0 and r.get("skipped") == 3 and not r.get("errors"), str(r)[:240])
        st, r = http_get(port, "/api/competition/importable")
        check("R209 importable no longer lists a fully imported competition",
              all(x["dir"] != "文件夹赛" for x in r.get("importable", [])),
              str([x["dir"] for x in r.get("importable", [])]))
        (fc / "crypto" / "ECC小题").mkdir(parents=True)
        st, r = http_get(port, "/api/competition/importable")
        found = next((x for x in r.get("importable", []) if x["dir"] == "文件夹赛"), None)
        check("R209 importable reports newly added challenges of an imported competition",
              found and found["initialized"] is True and found["count"] == 1, str(found))
        st, r = http_post_json(port, "/api/competition/scan-folder", {"name": "文件夹赛"}, headers=auth)
        check("R209 incremental import registers only the new challenge",
              r.get("registered") == 1 and r.get("skipped") == 3, str(r)[:200])
        # R210 目录监听的服务端一半：服务运行中新建的一流目录，两个接口都要立刻看得到（无缓存）
        (tmp / "比赛" / "监听测试" / "misc" / "新放的题").mkdir(parents=True)
        (tmp / "比赛" / "监听测试" / "misc" / "新放的题" / "a.txt").write_text("x", encoding="utf-8")
        st, r = http_get(port, "/api/competition/importable")
        seen = next((x for x in r.get("importable", []) if x["dir"] == "监听测试"), None)
        st2, lst = http_get(port, "/api/competitions")
        check("R210 a competition folder created while the server runs shows up at once",
              st == 200 and seen is not None and seen["count"] == 1
              and st2 == 200 and any(c.get("dir") == "监听测试" and not c.get("configured")
                                     for c in lst.get("competitions", [])),
              f"{str(seen)[:120]} dirs={[c.get('dir') for c in lst.get('competitions', [])]}")
        st, r = http_post_json(port, "/api/competition/scan-folder", {"name": "aaa-empty"}, headers=auth)
        check("R209 scan-folder on a dir without category tree explains the structure",
              r.get("ok") is False and r.get("code") == "E_NO_TREE" and "分类" in r.get("hint", ""),
              str(r)[:200])
        check("R209 scan-folder does not initialise a dir that has nothing to import",
              not (tmp / "比赛" / "aaa-empty" / "competition.json").exists())
        # 知识库注入：此前 kb_search 的返回值被当 list 遍历，异常被吞，注入 100% 失效
        st, prompt = http_get(port, f"/api/prompt?dir={urllib.parse.quote('文件夹赛')}&slug={rsa['slug']}")
        prompt_text = prompt if isinstance(prompt, str) else json.dumps(prompt, ensure_ascii=False)
        check("R209 prompt injects knowledge-base hits (was silently broken)",
              st == 200 and "## 知识库命中" in prompt_text, prompt_text[:300])
        # 环境接口不带 dir：按 slug 反查比赛（此前必 500）
        _we.DOCKER_BIN = "docker"
        st, r = http_post_json(port, "/api/agent-gw/env",
                               {"slug": rsa["slug"], "action": "status"}, headers=auth)
        check("R209 env endpoint resolves competition from slug without dir (was HTTP 500)",
              st == 200, f"{st} {str(r)[:160]}")

        print("== R209：Web 建赛 / 纳入已有目录 ==")
        st, r = http_post_json(port, "/api/action",
                               {"action": "competition.init", "params": {"name": "261115 新比赛"}}, headers=auth)
        check("R209 competition.init keeps a CJK + space name as the dir and echoes it",
              r.get("ok") is True and r.get("dir") == "261115 新比赛"
              and (tmp / "比赛" / "261115 新比赛" / "competition.json").is_file(), str(r)[:200])
        arch = tmp / "比赛" / "历史归档"
        (arch / "cases" / "old_one").mkdir(parents=True)
        (arch / "cases" / "old_one" / "case.json").write_text(json.dumps(
            {"challenge": {"name": "Old One", "category": "misc"}, "status": "new",
             "hypotheses": [], "attempts": [], "evidence": [], "candidates": [], "events": []}),
            encoding="utf-8")
        (arch / "README.md").write_text("# 我自己写的复盘索引", encoding="utf-8")
        st, view = http_get(port, "/api/competition?dir=" + urllib.parse.quote("历史归档"))
        check("R209 uninitialised dir exposes setup hints (orphan cases)",
              view.get("configured") is False and view.get("setup", {}).get("orphan_cases") == 1,
              str(view.get("setup")))
        st, r = http_post_json(port, "/api/action", {"action": "competition.init", "params": {
            "name": "历史归档", "dir_name": "历史归档", "adopt": True}}, headers=auth)
        check("R209 adopt initialises an existing dir and registers orphan cases",
              r.get("ok") is True and r.get("synced") is True
              and "registered orphan case: old_one" in r.get("sync_stdout", ""), str(r)[:240])
        check("R209 adopt never clobbers an existing README",
              (arch / "README.md").read_text(encoding="utf-8") == "# 我自己写的复盘索引")
        st, r = http_post_json(port, "/api/action", {"action": "competition.init", "params": {
            "name": "x", "dir_name": "wbtest", "adopt": True}}, headers=auth)
        check("R209 adopt refuses an already initialised competition", st == 400, f"{st} {str(r)[:120]}")
        st, r = http_post_json(port, "/api/action", {"action": "competition.init", "params": {
            "name": "bad", "dir_name": "a/b"}}, headers=auth)
        check("R209 competition.init rejects path separators in dir_name", st == 400, str(r)[:120])

        print("== R209：网关并发安全 / 防清空 / 调度 ==")
        import wb_gateway as _wg
        gw_path = tmp / "workbench-data" / "agent-gateway.json"
        before_agents = len(_wg.directory(tmp).get("agents", []))
        errors_conc, regs = [], []
        _reg_lock = threading.Lock()

        def _join_n(i):
            try:
                out = _wg.register(tmp, f"conc-{i}", ["web"])
                with _reg_lock:
                    regs.append(out["agent"]["name"])
            except Exception as exc:  # noqa: BLE001
                with _reg_lock:
                    errors_conc.append(repr(exc))
        _ths = [threading.Thread(target=_join_n, args=(i,)) for i in range(12)]
        [t.start() for t in _ths]
        [t.join(timeout=30) for t in _ths]
        names_now = {a.get("name") for a in _wg.directory(tmp).get("agents", [])}
        check("R209 12 concurrent registrations all survive (store is locked + atomic)",
              not errors_conc and all(f"conc-{i}" in names_now for i in range(12)),
              f"errs={errors_conc[:2]} missing={[i for i in range(12) if f'conc-{i}' not in names_now]}")
        on_disk = json.loads(gw_path.read_text(encoding="utf-8"))
        check("R209 store on disk is complete after concurrent writes",
              len(on_disk.get("agents", [])) == before_agents + 12
              and not list(gw_path.parent.glob("agent-gateway.json.tmp*")),
              f"disk={len(on_disk.get('agents', []))} expect={before_agents + 12}")
        try:
            _wg._save(tmp, {"agents": [], "claims": []})
            _wipe_blocked = False
        except RuntimeError:
            _wipe_blocked = True
        check("R209 wipe guard refuses to overwrite a populated roster with an empty one", _wipe_blocked)
        good_text = gw_path.read_text(encoding="utf-8")
        gw_path.write_text('{"agents": [ {"name": "x"', encoding="utf-8")   # 写到一半的坏文件
        _wg._dir_cache_clear()
        check("R209 a corrupt store file is never reported as an empty roster",
              len(_wg._load(tmp).get("agents", [])) == before_agents + 12)
        gw_path.write_text(good_text, encoding="utf-8")
        _wg._dir_cache_clear()
        # 调度：续做优先 + 显式接手 = 共解
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "r209-disp-a"}, headers=auth)
        ka = r.get("agent_key", "")
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "r209-disp-b"}, headers=auth)
        kb_ = r.get("agent_key", "")
        ha, hb = {"X-Agent-Key": ka}, {"X-Agent-Key": kb_}
        st, d1 = http_get(port, "/api/agent-gw/dispatch?dir=" + urllib.parse.quote("文件夹赛"), headers=ha)
        st2, d2 = http_get(port, "/api/agent-gw/dispatch?dir=" + urllib.parse.quote("文件夹赛"), headers=ha)
        check("R209 dispatch resumes the agent's own claim first",
              st == 200 and st2 == 200 and d1.get("assignment") and d2.get("assignment")
              and d1["assignment"]["slug"] == d2["assignment"]["slug"], f"{str(d1)[:120]} | {str(d2)[:120]}")
        st, d3 = http_get(port, "/api/agent-gw/dispatch?dir=" + urllib.parse.quote("文件夹赛")
                          + "&slug=" + d1["assignment"]["slug"], headers=hb)
        held = [c.get("agent_name") for c in _wg.active_claims(tmp) if c.get("slug") == d1["assignment"]["slug"]]
        check("R209 explicit dispatch onto a held challenge joins as co-solver instead of stealing",
              st == 200 and d3.get("co_solving") is True and d3["assignment"]["dir"] == "文件夹赛"
              and "r209-disp-a" in held and "r209-disp-b" in held, f"{str(d3)[:160]} held={held}")
        st, dd = http_get(port, "/api/agent-gw/dispatch?dir=" + urllib.parse.quote("文件夹赛")
                          + "&slug=" + d1["assignment"]["slug"] + "&dry_run=1", headers={"X-Agent-Key": sk})
        check("R209 dry_run never claims", st == 200 and dd.get("dry_run") is True
              and not any(c.get("agent_name") == "r209-solver" for c in _wg.active_claims(tmp)),
              str(dd)[:160])
        st, r = http_post_json(port, "/api/agent-gw/env", {"slug": "no-such-slug", "action": "open"},
                               headers=auth)
        check("R209 env endpoint reports unknown slug (no 500)", st == 404, f"{st} {str(r)[:120]}")

        print("== R209：下载响应头 / selftest / 健康卡 ==")
        dl = comp / "docs" / "下载 测试.md"
        dl.parent.mkdir(exist_ok=True)
        dl.write_text("# 下载", encoding="utf-8")
        _req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/file?dir=wbtest&path=" + urllib.parse.quote("docs/下载 测试.md") + "&download=1",
            headers=auth)
        with urllib.request.urlopen(_req, timeout=15) as _resp:
            _cd = _resp.headers.get("Content-Disposition", "")
            _ctype = _resp.headers.get("Content-Type", "")
            _body = _resp.read()
        check("R209 file download route is reachable (was shadowed by the preview branch)",
              _ctype.startswith("application/octet-stream") and _body == "# 下载".encode("utf-8"),
              f"{_ctype} {_body[:40]!r}")
        check("R209 Content-Disposition carries RFC 5987 filename* (was a literal {urllib...} string)",
              "filename*=UTF-8''" in _cd and "%E4%B8%8B%E8%BD%BD" in _cd and "{urllib" not in _cd, _cd[:160])
        st, r = http_post_json(port, "/api/action", {"action": "selftest.run", "params": {}}, headers=auth)
        check("R209 selftest.run reports ok (exit flag was missing → always false)",
              r.get("ok") is True and r.get("running") is True, str(r)[:160])
        st, r = http_get(port, "/api/health/detail")
        _names = [m.get("name") for m in (r.get("modules") or [])]
        check("R209 health no longer advertises the removed achievements page",
              "积分与成就" not in _names and "排行榜数据" in _names, str(_names))
        # candidate_add 写比赛级事件（SSE / AI 看板靠它刷新）并推进状态
        st, r = http_post_json(port, "/api/action", {"action": "case.candidate_add", "params": {
            "dir": "wbtest", "case_dir": "cases/collabc", "flag": "flag{r209_test_candidate}"}}, headers=auth)
        evs = (comp / "events.jsonl").read_text(encoding="utf-8", errors="replace")
        check("R209 candidate_add is mirrored to the competition event stream",
              r.get("ok") is True and "candidate_added" in evs, str(r)[:120])
        # 静态资源 ETag 用纳秒 mtime：同一秒内把文件改写成同样长度后，浏览器带着旧
        # If-None-Match 不能再拿到 304（否则新旧 ES 模块混载，app.js 静默不执行）
        _ti = HERE / "static" / "theme-init.js"
        _st0 = _ti.stat()
        try:
            etag1 = http_headers(port, "/static/theme-init.js").get("etag", "")
            os.utime(_ti, ns=(_st0.st_atime_ns, _st0.st_mtime_ns + 1_000_000))
            etag2 = http_headers(port, "/static/theme-init.js").get("etag", "")
            check("R209 static ETag tracks mtime at nanosecond precision",
                  bool(etag1) and etag1 != etag2 and etag2.startswith('W/"'),
                  f"{etag1!r} vs {etag2!r}")
        finally:
            os.utime(_ti, ns=(_st0.st_atime_ns, _st0.st_mtime_ns))
        _rc.RUNTIME["auth_token"] = ""

        st, _ = http_get(port, "/")
        check("index served", st == 200)
        h = http_headers(port, "/")
        csp = h.get("content-security-policy", "")
        check("CSP header present with script-src 'self'",
              "script-src 'self'" in csp and "unsafe-eval" not in csp, csp[:160])
        check("security headers on static",
              h.get("x-content-type-options") == "nosniff" and "referrer-policy" in h,
              str({k: h.get(k) for k in ("x-content-type-options", "referrer-policy")}))
        st, _ = http_get(port, "/static/app.js")
        check("static served", st == 200)
        # F.5 G4 烟测：vendor petite-vue.es.js 200 + app.js module
        st, vendor_body = http_get(port, "/static/vendor/petite-vue.es.js")
        check("vendor petite-vue served", st == 200, str(st))
        check("vendor is ES module",
              isinstance(vendor_body, bytes) and b"export" in vendor_body,
              str(vendor_body)[:120] if isinstance(vendor_body, bytes) else "")
        # index.html 含 type="module" 且无内联 <script> 内容
        st, idx_body = http_get(port, "/")
        idx_html = idx_body.decode("utf-8") if isinstance(idx_body, bytes) else ""
        check("index uses module script", 'type="module" src="/static/app.js"' in idx_html)
        # CSP 是 script-src 'self'：允许任意数量的外链脚本，但内联脚本必须为 0
        inline_tags = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>', idx_html)
        check("index no inline script",
              not inline_tags and "type=\"module\"" in idx_html,
              f"inline scripts={len(inline_tags)} total={idx_html.count('<script')}")

        # F.12 主题：首屏由 /static/theme-init.js 按「URL > 用户选择 > 系统偏好」决定
        # （CSP 是 script-src 'self'，不能用内联脚本；也不能再硬编码 dark）
        check("index theme bootstrap is external",
              idx_html.count("<script") == 2
              and "/static/theme-init.js" in idx_html
              and 'data-theme="dark"' not in idx_html,
              f"scripts={idx_html.count('<script')}")
        # R209 启动看门狗：app.js 是模块脚本，任一静态请求挂住或模块求值抛错时整页停在
        # 初始 HTML（实测：29 个静态资源挂住 1 个 = 页面死掉且没有任何提示）。
        # theme-init.js 在模块之外兜底；boot() 必须在第一个 await 之前标记「已启动」
        check("index loads theme-init before the module script (R209)",
              idx_html.index("/static/theme-init.js") < idx_html.index("/static/app.js"))
        theme_src = (HERE / "static" / "theme-init.js").read_text(encoding="utf-8")
        check("theme-init has boot watchdog (R209)",
              "wb.bootRetryAt" in theme_src and "wbBooted" in theme_src
              and 'addEventListener("error"' in theme_src and "Date.now() - last > 60000" in theme_src,
              "theme-init.js 缺启动看门狗（自动刷新一次 + 错误条 + 防循环）")
        app_src = (HERE / "static" / "app.js").read_text(encoding="utf-8")
        boot_body = "\n".join(l for l in app_src[app_src.index("async function boot()"):].splitlines()
                              if not l.strip().startswith("//"))
        first_await = re.search(r"\bawait\b", boot_body)
        check("boot marks booted before first await (R209)",
              "dataset.wbBooted = \"1\"" in boot_body
              and first_await is not None
              and boot_body.index("wbBooted") < first_await.start(),
              "boot() 第一个 await 之前没有设置 data-wb-booted，看门狗会误判为未启动而刷新页面")
        # R201 遗留：dEnv 的模板字符串结尾多了一个引号——每道题的「环境」页签底部都渲染出孤立的 "
        detail_src = (HERE / "static" / "views" / "detail.js").read_text(encoding="utf-8")
        check("detail env template has no stray quote (R209)",
              "envImageSection(c)}`;" in detail_src and not re.search(r'\}"`;', detail_src),
              "detail.js 里有模板以 }\"` 结尾，页面会多渲染一个引号")
        # 引擎没运行时镜像一律查不到：要写「未知 + 怎么办」，不能标成红色「未构建」
        env_src = (HERE / "static" / "views" / "env.js").read_text(encoding="utf-8")
        check("image badges distinguish engine-down from not-built (R209)",
              "export function imageBadge" in env_src and "dockerStateLabel" in env_src
              and "imageBadge(st," in detail_src and "dockerStateLabel(st)" in detail_src,
              "env.js/detail.js 缺 imageBadge / dockerStateLabel")
        # R210 目录监听：页面开着时放入新文件夹也要能发现——轮询 importable + 比赛列表，
        # 回到页面立即补一次；横幅内容没变时不重绘；不再额外开 SSE（同主机并发连接有限）
        check("app polls for new folders while open (R210)",
              "setInterval(pollFolderWatch" in app_src and "visibilitychange" in app_src
              and 'window.addEventListener("focus"' in app_src and "folderWatchBusy" in app_src
              and boot_body.count("startFolderWatch()") == 1,
              "app.js 缺目录监听（轮询 / visibilitychange / focus / 忙标志 / boot 启动）")
        check("import banner skips re-render when unchanged (R210)",
              "el.dataset.sig === sig" in app_src and "el.dataset.sig = sig" in app_src,
              "renderImportBanner 没有「内容未变不重绘」的保护，15 秒一次会打断正在点的按钮")

        print("== R211：接口自助说明 / 协作契约 / 约束层挂载 ==")
        import wb_routes as _wr
        import wb_gateway as _wg
        help_doc = json.dumps(_wr.API_HELP, ensure_ascii=False)
        # 此前描述写着「配置 --token 后需带 Authorization: Bearer <token>」——照它调用 /api/action
        # 只会得到 401（裸令牌只在 exchange 接口出现）；容器环境 / dispatch / whoami 也不在清单里
        check("R211 api help describes the real auth model",
              "Bearer <token>" not in _wr.API_HELP["description"]
              and "/api/auth/exchange" in help_doc and "/api/auth/local" in help_doc
              and "auth" in _wr.API_HELP and "agent_workflow" in _wr.API_HELP,
              _wr.API_HELP["description"][:120])
        routes_src = (HERE / "wb_routes.py").read_text(encoding="utf-8")
        gw_routes = sorted(set(re.findall(r'"(/api/agent-gw/[a-z\-]+)', routes_src)))
        undocumented = [p for p in gw_routes if p not in help_doc]
        check("R211 every agent-gw route is documented in /api/help", not undocumented,
              f"未登记: {undocumented}")
        documented = set(re.findall(r"/api/[a-z\-]+(?:/[a-z\-]+)?", help_doc))
        phantom = sorted(p for p in documented if f'"{p}' not in routes_src)
        check("R211 api help does not advertise routes that do not exist", not phantom,
              f"文档里有、路由里没有: {phantom}")
        contract = _wg.contract_payload()
        check("R211 agent contract lists label and the container env endpoint",
              any("agent-gw/env" in k for k in contract["endpoints"])
              and any("agent-gw/label" in k for k in contract["endpoints"])
              and str(contract["version"]) >= "1.2", str(list(contract["endpoints"]))[:160])
        # 约束层：CLAUDE.md / AGENTS.md / .claude/skills 烤在镜像的 /workspace 下，但任务沙箱和
        # 题目容器环境都把 case 目录挂到 /workspace——镜像里那份被整个盖住，红线从来到不了容器。
        import env_builder as _envb3
        mounts = _envb3.constraint_mounts()
        check("R211 constraint layer is mounted at run time (files exist, both names, skills)",
              [c for _, c in mounts] == ["/workspace/CLAUDE.md", "/workspace/AGENTS.md",
                                         "/workspace/.claude/skills"]
              and all(h.exists() for h, _ in mounts), str(mounts)[:200])
        base_dir = HERE / "docker" / "base"
        check("R211 CLAUDE.md and AGENTS.md stay identical",
              (base_dir / "CLAUDE.md").read_bytes() == (base_dir / "AGENTS.md").read_bytes())
        constraint_text = (base_dir / "CLAUDE.md").read_text(encoding="utf-8")
        check("R211 constraint file describes the real workspace layout",
              "attachments/" not in constraint_text and "就是本题的 case 目录" in constraint_text
              and "artifacts/" in constraint_text and "work/" in constraint_text,
              constraint_text[:200])
        check("R211 sandbox mounts constraints after the case mount and before spec mounts",
              0 <= routes_src.index("*envb.constraint_mount_args()") <
              routes_src.index('for m in sel.get("mounts") or []'),
              "挂载顺序：case 挂载 → 约束层 → spec 声明的 mounts（比赛级覆盖优先）")
        st, css_body = http_get(port, "/static/style.css")
        css_text = css_body.decode("utf-8") if isinstance(css_body, bytes) else ""
        check("style has dark theme block", '[data-theme="dark"]' in css_text)
        check("style has light theme block", '[data-theme="light"]' in css_text)
        check("style has prefers-reduced-motion",
              "prefers-reduced-motion" in css_text)
        # F.13 a11y 烟测：modal role=dialog / aria-modal / skip-link / icon-btn aria-label
        check("index has skip-link", 'class="skip-link"' in idx_html)
        check("index modal has dialog role",
              'role="dialog"' in idx_html and 'aria-modal="true"' in idx_html)
        check("index icon buttons have aria-label",
              idx_html.count('aria-label=') >= 6,
              f"aria-label count={idx_html.count('aria-label=')}")
        check("index sidebar has nav groups",
              'nav-group-label' in idx_html and '解题' in idx_html and '监控' in idx_html)
        # 新视图 sections 都已注入
        for tab in ("leaderboard", "resources"):
            check(f"index has view-{tab}", f'id="view-{tab}"' in idx_html)

        print("== 托管层：模式/评分/队伍/难度/排行榜/成就/资源 ==")
        # set_mode team
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.set_mode", "params": {"dir": "wbtest", "mode": "team"}})
        check("set_mode team", st == 200 and r.get("ok") is True
              and r.get("competition", {}).get("config", {}).get("mode") == "team", str(r)[:200])
        # add_team
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.add_team", "params": {"dir": "wbtest", "name": "Alpha", "team_id": "t01"}})
        check("add_team", st == 200 and r.get("ok") is True, str(r)[:200])
        # team.list
        st, r = http_post_json(port, "/api/action", {
            "action": "team.list", "params": {"dir": "wbtest"}})
        check("team.list has Alpha", st == 200 and any(
            t.get("id") == "t01" and t.get("name") == "Alpha"
            for t in json.loads(r.get("stdout", "[]"))), str(r)[:200])
        # /api/teams
        st, r = http_get(port, "/api/teams?dir=wbtest")
        check("GET /api/teams", st == 200 and any(t.get("id") == "t01" for t in r.get("teams", [])),
              str(r)[:200])
        # set_scoring dynamic
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.set_scoring",
            "params": {"dir": "wbtest", "strategy": "dynamic", "decay_type": "linear",
                       "decay_cap": 0.2, "decay_step": 0.1, "first_blood_bonus": 0.1}})
        check("set_scoring dynamic", st == 200 and r.get("ok") is True, str(r)[:200])
        # /api/scoring
        st, r = http_get(port, "/api/scoring?dir=wbtest")
        check("GET /api/scoring", st == 200 and r.get("scoring", {}).get("strategy") == "dynamic",
              str(r)[:200])
        # update_challenge difficulty_grade
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.update_challenge",
            "params": {"dir": "wbtest", "slug": "testc", "difficulty_grade": 4}})
        check("update_challenge grade", st == 200 and r.get("ok") is True, str(r)[:200])
        # case.set_grade
        st, r = http_post_json(port, "/api/action", {
            "action": "case.set_grade", "params": {"dir": "wbtest", "case_dir": "cases/testc", "grade": 5}})
        check("case.set_grade", st == 200 and r.get("ok") is True, str(r)[:200])
        # grade=6 rejected
        st, r = http_post_json(port, "/api/action", {
            "action": "case.set_grade", "params": {"dir": "wbtest", "case_dir": "cases/testc", "grade": 6}})
        check("grade=6 rejected", st == 400, str(r)[:200])
        # /api/leaderboard (无 db 时空)
        st, r = http_get(port, "/api/leaderboard?dir=wbtest&mode=team")
        check("GET /api/leaderboard empty", st == 200 and r.get("rows") == [], str(r)[:200])
        # /api/achievements (无 db 时空)
        st, r = http_get(port, "/api/achievements?dir=wbtest")
        check("GET /api/achievements empty", st == 200 and r.get("achievements") == [], str(r)[:200])
        # /api/resources
        st, r = http_get(port, "/api/resources?q=triage&dir=wbtest")
        check("GET /api/resources", st == 200 and r.get("count", 0) > 0, str(r)[:200])
        # /api/bootstrap
        st, r = http_get(port, "/api/bootstrap?dir=wbtest")
        check("GET /api/bootstrap", st == 200 and "competition" in r
              and "case_summary_map" in r and "resources_stats" in r, str(r)[:200])
        # remove_challenge：先注册一个临时题再移除
        st, r = http_post_json(port, "/api/action", {
            "action": "challenge.register",
            "params": {"dir": "wbtest", "name": "Temp Remove", "category": "misc", "slug": "temprem"}})
        check("register temp for remove", st == 200 and r.get("ok") is True, str(r)[:200])
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.remove_challenge", "params": {"dir": "wbtest", "slug": "temprem"}})
        check("remove_challenge", st == 200 and r.get("ok") is True, str(r)[:200])

        # 新视图模块可被静态服务（app.js 通过 import 引用）
        for view in ("leaderboard", "resources", "ops"):
            st, _ = http_get(port, f"/static/views/{view}.js")
            check(f"/static/views/{view}.js served", st == 200,
                  f"status={st}")
        # achievements.meta.json 可被服务
        st, meta_body = http_get(port, "/static/achievements.meta.json")
        check("__removed_achievements.meta.json served", st == 200 and b"first_blood" in (meta_body or b""),
              f"status={st}")
        # 训练系统定位内容断言（不依赖运行时数据，仅校验静态文件文案）
        st, lb_body = http_get(port, "/static/views/leaderboard.js")
        check("leaderboard.js 含 progress 字段引用",
              st == 200 and b"progress" in (lb_body or b""),
              f"status={st}")
        st, ops_body = http_get(port, "/static/views/ops.js")
        check("ops.js 含 自由练习 / 模拟赛 / 复盘 三档训练模式",
              st == 200 and all(kw.encode("utf-8") in (ops_body or b"") for kw in
                                ("自由练习", "模拟赛", "复盘")),
              f"status={st}")
        check("__removed_achievements.meta.json 含训练激励文案（首次突破 / 连续通关）",
              all(kw.encode("utf-8") in (meta_body or b"") for kw in
                  ("首次突破", "连续通关")),
              "missing training-incentive copy")

        # external_kb 外部知识库接入断言
        # 1. 未配置 KB_EXTERNAL_DIR 时优雅降级（httpd 启动时未设该环境变量）
        st, r = http_get(port, "/api/resources?q=test&kind=external_kb&dir=wbtest")
        check("external_kb 未配置时降级（200 + count==0）",
              st == 200 and r.get("count", -1) == 0, str(r)[:200])
        # 2. 配置 KB_EXTERNAL_DIR 后可检索 + .idx.md 被跳过（直接调 CLI，不走 HTTP）
        kb_tmp = tmp / "external_kb_test"
        kb_tmp.mkdir()
        (kb_tmp / "test_kb.md").write_text("# SQL注入 test\n这是 external_kb 测试内容", encoding="utf-8")
        (kb_tmp / "test_kb.idx.md").write_text("# SQL注入 idx\n这是 idx 索引文件应被跳过", encoding="utf-8")
        env = {**os.environ, "KB_EXTERNAL_DIR": str(kb_tmp)}
        r = run_text(
            [sys.executable, str(SCRIPTS / "kb_search.py"), "resources", "SQL注入",
             "--kind", "external_kb", "--top", "20"], env=env)
        check("external_kb CLI 可检索 + idx 跳过",
              r.returncode == 0 and "test_kb.md" in r.stdout and "test_kb.idx.md" not in r.stdout,
              r.stderr[-300:] if r.stderr else "")
        # 3. 新复制的专题被 reference 类检索（用纯 ASCII 查询词避免 URL 编码问题）
        st, r = http_get(port, "/api/resources?q=SQL&kind=reference&dir=wbtest")
        check("reference 类检索到新复制的专题（SQL.md）",
              st == 200 and r.get("count", 0) > 0, str(r)[:200])

        # 4. 中文名文档必须能通过 /api/kb 返回（KB_LINE 曾用 ASCII-only 字符类，
        #    把 references/ 下 9 份中文名文档的命中全部静默丢弃：
        #    CLI 搜得到、知识库页空白）
        st, r = http_get(port, "/api/kb?q=lsb&top=10")
        files = {h.get("file") for h in (r or {}).get("hits", [])}
        check("KB 接口返回中文名文档命中",
              st == 200 and "图片隐写.md" in files, f"files={sorted(files)}")
        # 5. 索引类文件不得出现在 KB 结果里（会把每篇文档标题复制一份霸榜）
        st, r = http_get(port, "/api/kb?q=" + urllib.parse.quote("反序列化")
                         + "&top=10&category=web")
        files = {h.get("file") for h in (r or {}).get("hits", [])}
        check("KB 结果不含索引文件且含专题正文",
              "AI-SEARCH-INDEX.md" not in files and "PHP反序列化漏洞总结.md" in files,
              f"files={sorted(files)}")

        # F.14 性能预算（轻量回归守护）：/api/bootstrap 响应 < 800ms（50 题预算 250ms，
        # 测试样本仅几题，放宽到 800ms 作为退化告警；本地冷启动 SQLite 也在内）
        t0 = time.time()
        st, _ = http_get(port, "/api/bootstrap?dir=wbtest")
        elapsed_ms = (time.time() - t0) * 1000
        check("bootstrap perf < 800ms",
              st == 200 and elapsed_ms < 800,
              f"elapsed={int(elapsed_ms)}ms status={st}")

        # F.15 R171：交付打包功能测试——writeup+小结收录、真实 flag 脱敏、旧包防堆积
        print("== 交付打包（R171）==")
        (comp / "cases" / "testc" / "WRITEUP.md").write_text(
            "# testc writeup\n\nflag{wbtest_export_secret_flag_x}", encoding="utf-8")
        (comp / "cases" / "testc" / "summary.md").write_text(
            "# testc 小结\n\n尝试后拿到 flag{wbtest_export_secret_flag_x}", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "export_package.py"), comp],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        pkg = {}
        try:
            pkg = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            pass
        check("export package ok", r.returncode == 0 and pkg.get("ok") is True
              and pkg.get("redacted", 0) >= 1, str(pkg)[:150])
        import zipfile as _zf
        zp = Path(pkg.get("zip", ""))
        names = _zf.ZipFile(zp).namelist() if zp.exists() else []
        check("export includes writeup + summary (R171)",
              any("WRITEUP.md" in n for n in names)
              and any(n.endswith("testc-summary.md") for n in names),
              str([n for n in names if "testc" in n]))
        leaked = False
        for n in names:
            if n.endswith((".md", ".json", ".jsonl")):
                if "wbtest_export_secret_flag_x" in _zf.ZipFile(zp).read(n).decode(
                        "utf-8", "replace"):
                    leaked = True
        check("export redacts real flags", not leaked, "真实 flag 泄漏进交付包！")

        # F.16 R173：半接入比赛 inbox 投料口——批量导入 + 幂等
        print("== inbox 半接入导入（R173）==")
        ib = comp / "inbox"
        ib.mkdir()
        (ib / "dump.pcap").write_bytes(b"\xd4\xc3\xb2\xa1fake")
        dch = ib / "BoxCalc"; dch.mkdir()
        (dch / "README.md").write_text("# BoxCalc\n题面：沙箱逃逸", encoding="utf-8")
        (dch / "run.py").write_text("print(1)", encoding="utf-8")
        (ib / "BoxCalc.meta.json").write_text(
            json.dumps({"category": "pwn", "points": 300}), encoding="utf-8")
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.inbox_import", "params": {"dir": "wbtest"}})
        imp = (r or {}).get("import") or {}
        check("inbox import ok", st == 200 and r.get("ok") is True
              and len(imp.get("imported", [])) == 2, str(imp)[:200])
        cfg2 = json.loads((comp / "competition.json").read_text(encoding="utf-8"))
        cats = {c["slug"]: c["category"] for c in cfg2["challenges"]}
        check("inbox import registers + guesses category",
              cats.get("dump") == "forensics" and cats.get("boxcalc") == "pwn",
              str(cats))
        check("inbox import artifacts sha256",
              (comp / "cases" / "dump" / "artifacts" / "dump.pcap").exists()
              and len(json.loads((comp / "cases" / "boxcalc" / "case.json")
                                 .read_text(encoding="utf-8")).get("artifacts", [])) == 2)
        check("inbox import archives originals",
              (ib / ".done" / "dump.pcap").exists() and not (ib / "dump.pcap").exists())
        st, r = http_post_json(port, "/api/action", {
            "action": "competition.inbox_import", "params": {"dir": "wbtest"}})
        imp2 = (r or {}).get("import") or {}
        check("inbox import idempotent", len(imp2.get("imported", [])) == 0,
              str(imp2.get("imported"))[:120])
        st, s = http_get(port, "/api/inbox/status?dir=wbtest")
        check("inbox status endpoint", st == 200 and s.get("exists") is True
              and s.get("pending") == [], str(s)[:100])

        # F.17 R212：Flag 猎手自动提交端到端。此前提交阶段按 3 个字段拆 4 元组名单，只要有
        #      候选通过校验必抛 ValueError——自动提交从未真正发出过；回归一直是绿的，因为只
        #      断言了「任务结束 + 候选被标记」，从没断言过「平台真的收到了」。这里起一个假平台
        #      真收请求，对页面开关的关/开、每轮上限、留待下轮逐条对账。
        #      同时模拟「没开 UTF-8 模式的中文 Windows」：子进程默认按 GBK 写输出，而任务
        #      日志按 UTF-8 解码——此前任务输出页的中文全是乱码。
        print("== R212：Flag 猎手自动提交端到端（mock 平台真的收到）==")
        saved_py_env = {k: os.environ.pop(k, None) for k in ("PYTHONUTF8", "PYTHONIOENCODING")}
        import wb_core as _core_r212
        _core_r212.child_output_utf8()
        check("R212 child output defaults to utf-8 unless the user set it",
              os.environ.get("PYTHONIOENCODING") == "utf-8" and "PYTHONUTF8" not in os.environ,
              str({k: os.environ.get(k) for k in ("PYTHONUTF8", "PYTHONIOENCODING")}))
        os.environ["PYTHONIOENCODING"] = "gbk"           # 用户自己设过的不能被覆盖
        _core_r212.child_output_utf8()
        check("R212 user-set PYTHONIOENCODING is kept", os.environ.get("PYTHONIOENCODING") == "gbk")
        os.environ["PYTHONIOENCODING"] = "utf-8"          # 回到工作台补的默认值
        http_src = (HERE / "wb_http.py").read_text(encoding="utf-8")
        check("R212 server startup applies the child-encoding default",
              "child_output_utf8()" in http_src.split("def main()")[1])

        judge_hits = []

        class MockJudge(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                judge_hits.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": self.rfile.read(n).decode("utf-8", "replace")})
                out = json.dumps({"success": True, "data": {"status": "correct"}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        judge = HTTPServer(("127.0.0.1", 0), MockJudge)
        threading.Thread(target=judge.serve_forever, daemon=True).start()
        live = tmp / "比赛" / "wblive"
        live_flags = {"la": "flag{wb_live_aaa_0001}", "lb": "flag{wb_live_bbb_0002}",
                      "lc": "flag{wb_live_ccc_0003}"}
        setup_cmds = [[SCRIPTS / "competition.py", "init", live, "--name", "WB Live"]]
        for i, (slug, _) in enumerate(live_flags.items()):
            setup_cmds.append([SCRIPTS / "competition.py", "add-challenge", live, "--name", slug,
                               "--category", "misc", "--slug", slug, "--challenge-id", str(901 + i)])
        for argv in setup_cmds:
            r = subprocess.run([sys.executable, *map(str, argv)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            check(f"R212 live setup {argv[3] if len(argv) > 3 else argv[1]}", r.returncode == 0,
                  (r.stderr or "")[-200:])
        lcfg_path = live / "competition.json"
        lcfg = json.loads(lcfg_path.read_text(encoding="utf-8"))
        os.environ["WB_LIVE_TOKEN"] = "wb-live-token"
        lcfg.setdefault("platform", {}).update({
            "base_url": f"http://127.0.0.1:{judge.server_address[1]}",
            "auth": {"header": "Authorization", "value_prefix": "Token ", "value_env": "WB_LIVE_TOKEN"},
            "submit": {"method": "POST", "path": "/api/v1/challenges/{challenge_id}/attempt",
                       "content_type": "application/json",
                       "body_template": '{"challenge_id": "{challenge_id}", "submission": "{flag}"}',
                       "success": {"field": "data.status", "equals": "correct"}}})
        # 比赛默认限速的加强版：两次实提至少隔 5 秒（进程开销盖不住，必须真等）
        lcfg["rate_limit"] = "min_interval_seconds=5,max_per_window=20,window_seconds=300"
        lcfg_path.write_text(json.dumps(lcfg, ensure_ascii=False, indent=1), encoding="utf-8")
        for slug, flag in live_flags.items():
            sc = live / "cases" / slug / "scratch"
            sc.mkdir(parents=True, exist_ok=True)
            (sc / "solve.log").write_text(f"found {flag} done\n", encoding="utf-8")

        def run_hunter(enabled, max_live):
            """经服务端派一次猎手（与页面「启动猎手扫描」同一条路由），返回任务输出。"""
            http_post_json(port, "/api/autosubmit", {"dir": "wblive", "enabled": enabled,
                                                     "max_live": max_live})
            st, r = http_post_json(port, "/api/hunter/start", {"dir": "wblive"})
            out = ""
            if st == 200 and r.get("ok"):
                hid = r["task"]["id"]
                for _ in range(160):
                    time.sleep(0.25)
                    _st, t = http_get(port, f"/api/task/tail?id={hid}")
                    out = t.get("output") or ""
                    if "HUNTER DONE" in out:
                        break
            return out

        def cand_status(slug):
            _st, c = http_get(port, f"/api/case?dir=wblive&case_dir=cases/{slug}")
            return {x["value"]: x["status"] for x in (c.get("candidates") or [])}

        out1 = run_hunter(False, 3)
        check("R212 hunter: switch off is honoured (page wrote enabled=false)",
              "自动提交：关" in out1 and "进入自动提交阶段" not in out1 and not judge_hits,
              out1[-260:])
        check("R212 hunter: every case is validated, not only the last one",
              all(f"✓ {s}/C0001 validated" in out1 for s in live_flags)
              and all(v == "validated" for s in live_flags for v in cand_status(s).values()),
              out1[-260:])
        # 开关关着：3 枚都验证了、都在待提交名单里，但一枚都没提
        check("R212 hunter: task output is readable Chinese on a stock Chinese Windows",
              "本轮结束：新验证 3，待提交 3，实提 0" in out1, out1[-260:])

        out2 = run_hunter(True, 1)
        check("R212 hunter: cap 1 per round submits exactly one and defers the rest",
              "🚀 已提交 la：flag{wb_live_aaa_0001}" in out2 and "已达本轮上限 1" in out2
              and "HUNTER DONE validated=0 live=1" in out2 and len(judge_hits) == 1,
              out2[-300:])
        hit = judge_hits[0] if judge_hits else {}
        check("R212 platform really received the live submission",
              hit.get("path") == "/api/v1/challenges/901/attempt"
              and hit.get("auth") == "Token wb-live-token"
              and '"submission": "flag{wb_live_aaa_0001}"' in hit.get("body", ""), str(hit))
        check("R212 accepted candidate + case state after live submit",
              cand_status("la").get("flag{wb_live_aaa_0001}") == "accepted", str(cand_status("la")))

        out3 = run_hunter(True, 3)
        check("R212 hunter: deferred candidates are submitted in the next round",
              "🚀 已提交 lb：flag{wb_live_bbb_0002}" in out3 and "🚀 已提交 lc：flag{wb_live_ccc_0003}" in out3
              and "HUNTER DONE validated=0 live=2" in out3 and "本轮异常" not in out3
              and [h.get("path") for h in judge_hits] == [
                  f"/api/v1/challenges/{901 + i}/attempt" for i in range(3)],
              out3[-300:])
        recs = [json.loads(x) for x in
                (live / "submissions.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        live_recs = [x for x in recs if not x.get("dry_run", True)]
        check("R212 submissions log has one accepted live record per flag",
              sorted(x["challenge_slug"] for x in live_recs) == ["la", "lb", "lc"]
              and all(x["outcome"] == "accepted" for x in live_recs), str(live_recs)[:200])
        out4 = run_hunter(True, 3)
        check("R212 hunter: nothing left to submit, platform not asked again",
              "没有可提交的候选" in out4 and len(judge_hits) == 3, out4[-200:])

        hunter_py = HERE / "flag_hunter.py"
        empty = tmp / "比赛" / "wbempty"
        (empty / "cases").mkdir(parents=True)

        def hunter_cli(cfg, *extra):
            argv = [sys.executable, str(hunter_py), str(empty)]
            if cfg is not None:
                cfg_file = tmp / "hunter_cfg.json"
                cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
                argv += ["--autosubmit-config", str(cfg_file)]
            return subprocess.run([*argv, *extra], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")

        def banner(cfg, *extra):
            r = hunter_cli(cfg, *extra)
            lines = r.stdout.splitlines()
            return r.returncode, (lines[0] if lines else ""), ("本轮异常" in r.stdout)

        rc, line, err = banner(None)
        check("R212 hunter CLI: no config = auto-submit on; empty competition does not crash",
              rc == 0 and "自动提交：开（每轮上限 3）" in line and not err, line)
        rc, line, err = banner({"wbempty": {"enabled": False, "max_live": 4}})
        check("R212 hunter CLI reads the per-competition switch (off)",
              rc == 0 and "自动提交：关" in line and not err, line)
        rc, line, err = banner({"wbempty": {"enabled": True, "max_live": 2}})
        check("R212 hunter CLI reads the per-competition switch (on, cap 2)",
              "自动提交：开（每轮上限 2）" in line and not err, line)
        rc, line, err = banner({"enabled": False})
        check("R212 hunter CLI still accepts the flat form", "自动提交：关" in line and not err, line)
        rc, line, err = banner({"wbempty": {"enabled": True, "max_live": 2}}, "--no-autosubmit")
        check("R212 --no-autosubmit overrides the config", "自动提交：关" in line and not err, line)
        rc, line, err = banner({"wbempty": {"enabled": False}}, "--autosubmit")
        check("R212 --autosubmit overrides the config", "自动提交：开" in line and not err, line)
        r = hunter_cli(None, "--autosubmit", "--no-autosubmit")
        check("R212 --autosubmit / --no-autosubmit are mutually exclusive", r.returncode == 2)
        r = subprocess.run([sys.executable, str(hunter_py), "--help"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        check("R212 hunter --help tells the truth about the default",
              "缺省视为关闭" not in r.stdout and "默认开启" in r.stdout and "--no-autosubmit" in r.stdout,
              r.stdout[-220:])

        h_spec = importlib.util.spec_from_file_location("flag_hunter_r212", hunter_py)
        hunter_mod = importlib.util.module_from_spec(h_spec)
        h_spec.loader.exec_module(hunter_mod)
        import types as _types_r212

        def _proc(stderr="", stdout=""):
            return _types_r212.SimpleNamespace(stderr=stderr, stdout=stdout, returncode=2)
        check("R212 hunter recognises only the rate-limit rejection as waitable",
              hunter_mod.rate_limit_wait(_proc("rate limit: wait 1.5s since the last live submission")) == 1.5
              and hunter_mod.rate_limit_wait(_proc("duplicate: this flag was already submitted")) is None
              and hunter_mod.rate_limit_wait(_proc("rate limit: 20 live submissions in the last 300s")) is None)

        # 提交阶段的确定性演练（子进程与 sleep 换成假的）：置信高的先提、限速就等、
        # 要等太久的不等、每轮上限把其余留到下轮
        def add_case(slug, status, note=None):
            d = live / "cases" / slug
            d.mkdir(parents=True, exist_ok=True)
            cand = {"id": "C0001", "value": f"flag{{wb_live_{slug}_0009}}", "status": status}
            if note:
                cand["validation"] = [{"time": "2026-12-01T00:00:00+00:00", "status": "validated", "note": note}]
            (d / "case.json").write_text(json.dumps({"slug": slug, "candidates": [cand]}),
                encoding="utf-8")
        add_case("ld", "validated", "flag-agent: 匹配题目 flag 正则")   # 猎手上一轮留下的（rank 2）
        add_case("le", "unverified")                                    # 本轮新验证，只过默认格式（rank 1）
        add_case("lf", "validated", "人工校验")                         # 人工点过「校验通过」——不归猎手管

        def asked(calls, slug):
            """提交器有没有被叫去处理某一题（dry-run 或 --live 都算）。"""
            return any("--challenge" in c and c[c.index("--challenge") + 1] == slug for c in calls)

        def drill(dry_answers, max_live):
            calls, sleeps, state = [], [], {"dry": 0}

            def fake_run(argv):
                argv = [str(a) for a in argv]
                calls.append(argv)
                if "--live" in argv:
                    return _types_r212.SimpleNamespace(returncode=0, stdout="", stderr="")
                if "--candidate" in argv and "submitter.py" in argv[0]:
                    ans = dry_answers[min(state["dry"], len(dry_answers) - 1)]
                    state["dry"] += 1
                    return _types_r212.SimpleNamespace(returncode=0 if ans is None else 2,
                                                       stdout="", stderr=ans or "")
                return _types_r212.SimpleNamespace(returncode=0, stdout="", stderr="")
            real_run, real_sleep = hunter_mod.run, hunter_mod.time.sleep
            hunter_mod.run, hunter_mod.time.sleep = fake_run, lambda s: sleeps.append(s)
            try:
                return hunter_mod.hunt_round(live, True, max_live), calls, sleeps
            finally:
                hunter_mod.run, hunter_mod.time.sleep = real_run, real_sleep

        def live_flags_of(calls):
            return [c[c.index("--flag") + 1] for c in calls if "--live" in c]
        (res, calls, sleeps) = drill(["rate limit: wait 2.0s since the last live submission", None], 1)
        check("R212 higher-confidence candidate first, waits out a short rate limit, cap 1 defers the rest",
              res == (1, 1) and len(sleeps) == 1 and abs(sleeps[0] - 2.3) < 1e-6
              and live_flags_of(calls) == ["flag{wb_live_ld_0009}"],
              f"res={res} sleeps={sleeps} live={live_flags_of(calls)}")
        (res, calls, sleeps) = drill(["rate limit: wait 90.0s since the last live submission", None], 3)
        check("R212 a long rate-limit wait is deferred to the next round, not slept away",
              res == (1, 1) and sleeps == [] and live_flags_of(calls) == ["flag{wb_live_le_0009}"],
              f"res={res} sleeps={sleeps} live={live_flags_of(calls)}")
        (res, calls, sleeps) = drill(["rate limit: 20 live submissions in the last 300s (max 20)", None], 3)
        check("R212 an exhausted window is not mistaken for a short wait",
              res == (1, 1) and sleeps == [] and live_flags_of(calls) == ["flag{wb_live_le_0009}"],
              f"res={res} sleeps={sleeps} live={live_flags_of(calls)}")
        # R213：上届比赛留下的、人工/求解代理验证过的候选——页面开关开着时再点一次猎手，
        # 不该把它们翻出来实提；只有猎手自己验证过、上一轮没提成的才接续
        check("R213 human-validated candidates are never auto-submitted by the hunter",
              not asked(calls, "lf") and asked(calls, "ld") and asked(calls, "le"),
              str([c for c in calls if "--challenge" in c])[:300])
        routes_src = (HERE / "wb_routes.py").read_text(encoding="utf-8")
        check("R212 server passes the page's switch to the hunter explicitly",
              '"--autosubmit" if enabled else "--no-autosubmit"' in routes_src)
        hunter_src = hunter_py.read_text(encoding="utf-8")
        check("R212 hunter unpacks the 4-field list and validates after scanning everything",
              "for slug, cid, val in" not in hunter_src and "for _rank, slug, cid, val in pool" in hunter_src
              and hunter_src.index("scan-flags") < hunter_src.index("pool = []"),
              "提交名单拆包/扫描与校验顺序回退")

        # 文档对齐实现：README 写错的默认值、缺的页签、缺的镜像、过期的断言数与路线图
        readme = (HERE / "README.md").read_text(encoding="utf-8")
        nav_labels = re.findall(r'data-tab="[a-z0-9]+"[^>]*aria-label="([^"]+)"', nav_html)
        missing_tabs = [x for x in nav_labels if x not in readme]
        check("R212 workbench README documents every navigation tab", len(nav_labels) >= 14 and not missing_tabs,
              f"未写进 README 的页签: {missing_tabs}")
        check("R212 workbench README states the real auto-submit default",
              "默认关" not in readme and "默认开" in readme and "--no-autosubmit" in readme)
        missing_builds = [f"{c}/{img}" for c, img in wb.wb_sandbox.SANDBOX_DEFAULTS["images"].items()
                          if f"-t {img} ." not in readme]
        check("R212 README build list covers every category image", not missing_builds, str(missing_builds))
        check("R212 README has no stale assertion counts / roadmap claims",
              "41 项断言" not in readme and "尚未实现" not in readme and "--lan" in readme
              and "启动工作台.py" in readme)
        design_doc = (HERE / "docker" / "COMPETITION_ENV_DESIGN.md").read_text(encoding="utf-8")
        stale_refs = sorted(set(re.findall(r"server\.py:\d+", design_doc)))
        check("R212 env design doc has no dead server.py line references", not stale_refs, str(stale_refs))
        root_readme = (HERE.parent / "README.md").read_text(encoding="utf-8")
        root_readme_zh = (HERE.parent / "README.zh-CN.md").read_text(encoding="utf-8")
        check("R212 root README describes the default and its opt-out in English",
              "auto-submission is ON by default" in root_readme and "--no-autosubmit" in root_readme)
        check("R212 root README describes the default and its opt-out in Chinese",
              "自动提交默认开启" in root_readme_zh and "--no-autosubmit" in root_readme_zh)

        for k, v in saved_py_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        judge.shutdown()

        # F.18 R213：逐页检视后的修复——事件人话化、AI 看板时间窗、资源库浏览、任务页首屏状态
        print("== R213：事件文案 / 看板时间窗 / 资源库浏览 / 任务页首屏 ==")
        sse_src = (HERE / "static" / "sse.js").read_text(encoding="utf-8")
        tl_row = sse_src.split("export function tlItemHtml")[1].split("\n}\n")[0]
        check("R213 timeline row shows kind name + specifics, not the same sentence twice",
              "evLabel(" not in tl_row and "evKindLabel(e.kind)" in tl_row and "evDetail(e)" in tl_row,
              tl_row[:200])
        for name in ("pipeline.js", "board2.js", "timeline.js", "detail.js"):
            src = (HERE / "static" / "views" / name).read_text(encoding="utf-8")
            check(f"R213 {name} uses the shared event vocabulary",
                  'from "../events.js"' in src and "EVENT_LABEL" not in src
                  and "function evLabel(" not in src, name)
        b2_src = (HERE / "static" / "views" / "board2.js").read_text(encoding="utf-8")
        ev_colors = b2_src.split("const EV_COLORS = {")[1].split("};")[0]
        check("R213 AI board colours are keyed by real event kinds",
              'attempt_added: "#4e7cc0"' in ev_colors and "candidate_status_changed" in ev_colors
              and "attempt_logged" not in ev_colors and "candidate_found" not in ev_colors, ev_colors[:200])
        idx_src = (HERE / "static" / "index.html").read_text(encoding="utf-8")
        check("R213 AI board offers an all-time window",
              '<option value="all">全部时间</option>' in idx_src and "hours=all" in b2_src)
        st, r = http_get(port, "/api/board?dir=wbtest&hours=all")
        check("R213 board API: hours=all means no window and reports the activity span",
              st == 200 and r.get("window_hours") == 0 and "oldest" in r and "newest" in r, str(r)[:160])
        st, r = http_get(port, "/api/board?dir=wbtest&hours=notanumber")
        check("R213 board API: bad hours fall back to 24h", st == 200 and r.get("window_hours") == 24)

        # 资源库：没有关键词 = 浏览全部（此前直接返回空，页面空态却写着「点击『全部』浏览」）
        st, r = http_get(port, "/api/resources?dir=wbtest")
        kinds = sorted({h.get("kind") for h in r.get("hits", [])})
        wps = [h for h in r.get("hits", []) if h.get("kind") == "writeup"]
        check("R213 resources API: no query lists everything instead of an empty page",
              st == 200 and r.get("browse") is True and "reference" in kinds and "external" in kinds and bool(wps),
              f"kinds={kinds}")
        check("R213 resources API: per-challenge writeups are listed with a readable path",
              any(h.get("rel") == "cases/testc/WRITEUP.md" for h in wps), str([h.get("rel") for h in wps]))
        r = subprocess.run([sys.executable, str(SCRIPTS / "kb_search.py"), "resources", "writeup",
                            "--kind", "writeup", "--comp-dir", str(comp)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        found = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
        check("R213 resource search reaches per-challenge writeups",
              any(h.get("source") == "WRITEUP.md" for h in found.get("hits", [])), r.stdout[-200:])

        import wb_monitor as _mon_r213
        check("R213 heartbeat ages are human-sized",
              _mon_r213.ago_minutes(55543) == "38 天前" and _mon_r213.ago_minutes(140) == "2 小时前"
              and _mon_r213.ago_minutes(-1) == "?" and _mon_r213.ago_minutes(None) == "?")
        tasks_src = (HERE / "static" / "views" / "tasks.js").read_text(encoding="utf-8")
        check("R213 tasks page fetches full data on first load (button state + readiness were skipped before)",
              "let revReady = false" in tasks_src
              and 'revReady ? (localStorage.getItem("wb.tasksrev")' in tasks_src)
        detail_src = (HERE / "static" / "views" / "detail.js").read_text(encoding="utf-8")
        check("R213 challenge picker shows a placeholder instead of the first challenge",
              "选择一道题进入工作区" in detail_src and "picker-hint" not in detail_src)

        # F.19 R214：cases/ 下有 case.json、却没登记进 competition.json 的目录——
        # 此前不进任何统计也不显示（真实数据里躺着一个把占位词 challenge 当 slug 建出来的空 case）
        print("== R214：游离 case（没登记为题目的 case）==")
        stray_q = urllib.parse.quote("游离赛")
        st, r = http_post_json(port, "/api/action", {"action": "competition.init", "params": {
            "name": "游离赛"}}, headers=auth)
        check("R214 fixture: competition created", r.get("ok") is True, str(r)[:160])
        st, r = http_post_json(port, "/api/action", {"action": "challenge.register", "params": {
            "dir": "游离赛", "name": "真题目", "category": "misc", "slug": "real"}}, headers=auth)
        check("R214 fixture: one challenge registered", r.get("ok") is True, str(r)[:160])
        stray = tmp / "比赛" / "游离赛"
        stub = {"challenge": {"name": "Case challenge", "category": "misc"}, "status": "new",
                "hypotheses": [], "attempts": [], "evidence": [], "candidates": [], "events": []}

        def data_module() -> dict:
            _, hv = http_get(port, "/api/health/detail?fresh=1")
            return next((m for m in hv.get("modules") or [] if m.get("key") == "data"), {})

        def unregistered(mod: dict) -> int:
            # 前面的测试已经在夹具里留下若干状态异常 / 未登记的 case，所以只比差值
            return int(next((m.get("value") for m in mod.get("metrics") or []
                             if m.get("label") == "未登记"), "0"))

        (stray / "cases" / "challenge").mkdir(parents=True)
        (stray / "cases" / "challenge" / "case.json").write_text(json.dumps(stub), encoding="utf-8")
        (stray / "cases" / "only_scratch" / "scratch").mkdir(parents=True)   # 没有 case.json：不算 case
        st, view = http_get(port, f"/api/competition?dir={stray_q}")
        check("R214 competition view lists case dirs that are not registered as challenges",
              view.get("orphan_cases") == ["challenge"] and len(view.get("challenges") or []) == 1,
              str(view.get("orphan_cases")))
        import wb_health as _health_r214
        scan_r214 = _health_r214._scan(force=True)
        data_mod = data_module()
        check("R214 system overview counts unregistered cases instead of silently miscounting",
              "游离赛/challenge" in scan_r214["orphans"] and "未登记" in
              [m.get("label") for m in data_mod.get("metrics") or []]
              and data_mod.get("state") == "degraded" and "个 case 未登记为题目" in str(data_mod.get("detail")),
              str(data_mod)[:260])
        before_r214 = unregistered(data_mod)
        board_src_r214 = (HERE / "static" / "views" / "board.js").read_text(encoding="utf-8")
        check("R214 overview page offers a one-click register action for them",
              'post("competition.sync"' in board_src_r214 and "orphanNoticeHtml(" in board_src_r214
              and "competition.sync" in json.dumps(wb.API_HELP, ensure_ascii=False))
        check("R214 agent keys cannot restructure the competition via sync",
              "competition.sync" in wb.RoutesMixin._AGENT_ACTION_DENY)
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "sync-probe", "role": "solver"})
        st, r = http_post_json(port, "/api/action", {"action": "competition.sync", "params": {
            "dir": "游离赛"}}, headers={"X-Agent-Key": r.get("agent_key", "")})
        check("R214 sync with a solver key is refused", st == 403, f"{st} {str(r)[:140]}")
        # 闸门此前回完 403 还会把动作执行一遍（_error 没有返回值，「denied is not None」永远不成立）：
        # 这条被拒的 sync 每轮都在后台把游离 case 登记掉，下一条断言只是靠并发时序碰巧通过
        time.sleep(0.5)
        st, view = http_get(port, f"/api/competition?dir={stray_q}")
        stray_events = stray / "events.jsonl"
        synced_yet = stray_events.exists() and "cases_synced" in stray_events.read_text(encoding="utf-8")
        check("R214 the refused sync really did nothing (the stray case is still unregistered)",
              view.get("orphan_cases") == ["challenge"] and not synced_yet,
              str(view.get("orphan_cases")))
        st, r = http_post_json(port, "/api/action", {"action": "competition.sync", "params": {
            "dir": "aaa-empty"}}, headers=auth)
        check("R214 sync refuses an uninitialised dir", st == 400, f"{st} {str(r)[:140]}")
        st, r = http_post_json(port, "/api/action", {"action": "competition.sync", "params": {
            "dir": "游离赛"}}, headers=auth)
        synced = [json.loads(ln) for ln in
                  (stray / "events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        check("R214 sync registers the stray case as a challenge and logs it",
              r.get("ok") is True and r.get("registered") == 1
              and "registered orphan case: challenge" in str(r.get("stdout")),
              str(r)[:200])
        check("R214 sync appends a cases_synced event naming the stray case",
              any(e.get("kind") == "cases_synced" and e.get("detail", {}).get("orphans") == ["challenge"]
                  for e in synced), str(synced[-1] if synced else None))
        st, view = http_get(port, f"/api/competition?dir={stray_q}")
        check("R214 after sync the case is a normal challenge",
              view.get("orphan_cases") == [] and [c.get("slug") for c in view.get("challenges") or []] == ["real", "challenge"],
              str(view.get("orphan_cases")))
        st, h = http_get(port, "/api/health/detail?fresh=1")
        after_mod = next((m for m in h.get("modules") or [] if m.get("key") == "data"), {})
        check("R214 system overview drops the case from the unregistered count after sync",
              unregistered(after_mod) == before_r214 - 1, str(after_mod)[:200])
        st, r = http_post_json(port, "/api/action", {"action": "competition.sync", "params": {
            "dir": "游离赛"}}, headers=auth)
        check("R214 sync with nothing to do is a no-op", r.get("ok") is True and r.get("registered") == 0,
              str(r)[:160])
        # 吊销后的密钥：401，且写操作不执行。这里是开放模式——不拦的话，它就按「本机即管理员」执行了
        st, r = http_post_json(port, "/api/agent-gw/register", {"name": "r214-revoked"})
        dead_key = r.get("agent_key", "")
        dead_id = (r.get("agent") or {}).get("id") or next(
            (a.get("id") for a in (http_get(port, "/api/agent-gw/directory")[1].get("agents") or [])
             if a.get("name") == "r214-revoked"), "")
        st, r = http_post_json(port, "/api/agent-gw/revoke", {"agent_id": dead_id})
        fp_dead = case_fingerprint(port, "cases/real", "游离赛")
        st, r = http_post_json(port, "/api/action", {"action": "case.hypothesis", "params": {
            "dir": "游离赛", "case_dir": "cases/real", "title": "written by a revoked key",
            "rationale": "r", "expected": "e"}}, headers={"X-Agent-Key": dead_key})
        check("R214 a revoked key is refused and writes nothing",
              st == 401 and r.get("code") == "E_BAD_AGENT_KEY"
              and case_fingerprint(port, "cases/real", "游离赛") == fp_dead,
              f"{st} {str(r)[:100]} | {fp_dead} -> {case_fingerprint(port, 'cases/real', '游离赛')}")

        # R214：排行榜 / 训练进度——此前只认「平台接受的真实提交」，本地解出的题不算，解了题的
        #       比赛打开排行榜也是一片空白；六维以外的方向（ai）直接不统计。
        print("== R214：排行榜计入本地解出 / 事件总数 / 投料口 / 前端静态检查 ==")
        st, r = http_post_json(port, "/api/action", {"action": "challenge.register", "params": {
            "dir": "游离赛", "name": "AI 题", "category": "ai", "slug": "aichal"}}, headers=auth)
        for case_dir in ("cases/challenge", "cases/aichal"):
            st, r = http_post_json(port, "/api/action", {"action": "case.status", "params": {
                "dir": "游离赛", "case_dir": case_dir, "status": "solved"}}, headers=auth)
        check("R214 fixture: two challenges solved locally (no platform submission)",
              r.get("ok") is True, str(r)[:160])
        st, lb = http_get(port, f"/api/leaderboard?dir={stray_q}&mode=individual")
        prog = lb.get("progress") or {}
        ai_row = next((c for c in prog.get("by_category", []) if c.get("category") == "ai"), {})
        check("R214 leaderboard counts locally solved challenges (was blank without platform-accepted submits)",
              st == 200 and lb.get("rows") == [] and prog.get("coverage", {}).get("solved_challenges") == 2
              and prog.get("coverage", {}).get("total_challenges") == 3
              and prog.get("sources") == {"platform": 0, "local": 2}
              and (prog.get("by_operator") or [{}])[0].get("id") == "(本地)",
              str(prog)[:260])
        check("R214 leaderboard includes directions beyond the fixed six (ai)",
              (prog.get("skill_axes") or [])[-1:] == ["ai"] and ai_row.get("solved") == 1
              and ai_row.get("total") == 1, f"{prog.get('skill_axes')} {ai_row}")
        import leaderboard as _lb_r214
        nodb = _lb_r214._compute_progress(None, "游离赛", stray)
        check("R214 leaderboard progress without a submissions database matches",
              nodb.get("coverage") == prog.get("coverage")
              and nodb.get("sources") == {"platform": 0, "local": 2}, str(nodb.get("coverage")))

        # 事件总数：视图里的 events 只是末尾 300 条，运维操作页此前显示的「事件 N 条」数的是它
        pad = [json.dumps({"time": "2026-12-01T00:00:00+00:00", "kind": "manual_note",
                           "detail": {"text": f"pad {i}"}}) for i in range(300)]
        with (stray / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("\n".join(pad) + "\n")
        st, view = http_get(port, f"/api/competition?dir={stray_q}")
        lines_n = sum(1 for ln in (stray / "events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip())
        check("R214 competition view reports the real event count instead of the cached tail",
              view.get("events_total") == lines_n and len(view.get("events") or []) <= 300,
              f"total={view.get('events_total')} lines={lines_n} tail={len(view.get('events') or [])}")

        # 投料口：页面此前写着「先建目录再放附件」，得自己去文件管理器里建；顶层 README 不能被当成题目
        readme = stray / "inbox" / "README.md"
        st, r = http_post_json(port, "/api/action", {"action": "competition.inbox_prepare", "params": {
            "dir": "游离赛"}}, headers=auth)
        check("R214 inbox/ can be created from the page", r.get("ok") is True and r.get("created") is True
              and readme.is_file(), str(r)[:160])
        st, s = http_get(port, f"/api/inbox/status?dir={stray_q}")
        check("R214 inbox README is not listed as a pending challenge",
              s.get("exists") is True and s.get("pending") == [], str(s))
        (stray / "inbox" / "Box.zip").write_bytes(b"PK\x03\x04fake")
        st, r = http_post_json(port, "/api/action", {"action": "competition.inbox_import", "params": {
            "dir": "游离赛"}}, headers=auth)
        imp = r.get("import") or {}
        check("R214 inbox import skips the README and imports the real attachment",
              r.get("ok") is True and len(imp.get("imported", [])) == 1 and readme.is_file()
              and (stray / "inbox" / ".done" / "Box.zip").is_file(), str(imp)[:200])
        readme_text = readme.read_text(encoding="utf-8")
        st, r = http_post_json(port, "/api/action", {"action": "competition.inbox_prepare", "params": {
            "dir": "游离赛"}}, headers=auth)
        check("R214 inbox prepare is idempotent and never rewrites its README",
              r.get("ok") is True and r.get("created") is False
              and readme.read_text(encoding="utf-8") == readme_text, str(r)[:160])

        # 前端静态检查（行为在浏览器里实测过，这里守住所依赖的代码不被改回去）
        static_js = {p.relative_to(HERE).as_posix(): p.read_text(encoding="utf-8")
                     for p in (HERE / "static").rglob("*.js")}
        inline = [name for name, src in static_js.items()
                  if re.search(r'\son(click|change|input|submit|keydown|load)="', strip_js_comments(src))]
        check("R214 static js has no inline event handlers (CSP script-src 'self' leaves them dead)",
              not inline, str(inline))
        detail_src = static_js["static/views/detail.js"]
        # 徽标的 class（badge b-<原始状态>）本来就该用原始值；这里只查显示出来的文字
        check("R214 workspace tabs translate statuses / outcomes / candidate states / evidence kinds",
              all(tok in detail_src for tok in ("caseStatusLabel(h.status)", "outcomeLabel(a.outcome)",
                                                "candLabel(x.status)", "evidenceKindLabel(e.kind)"))
              and not re.search(r">\$\{esc\((h\.status|a\.outcome|x\.status)\)}<", detail_src))
        ops_src = static_js["static/views/ops.js"]
        check("R214 workspace and ops pages ask for parameters with inline forms, not browser prompts",
              "askInline(" in detail_src and "triagePolicyLabel(" in detail_src
              and "id=\"eventForm\"" in ops_src
              and not re.search(r"(?<![\w.])(prompt|alert)\(", strip_js_comments(detail_src))
              and not re.search(r"(?<![\w.])(prompt|alert)\(", strip_js_comments(ops_src)))
        ops_code = strip_js_comments(ops_src)
        run_body = ops_code[ops_code.index("export function opsRun"):]
        check("R214 ops page binds the docs-path save button in the tab that has the form",
              "bindDocsPath();" in run_body and 'id="docsPathWrap"' in run_body)
        check("R214 grade tab names ungraded challenges honestly and no longer points at a missing tab",
              "模式与评分" not in ops_code and "实算分值" not in ops_code and "未分级" in ops_code
              and "UNGRADED_AS = 3" in ops_code and 'doAction("competition.set_scoring"' in ops_code)
        check("R214 register form offers ai and in-use categories with human labels",
              '"forensics", "ai"' in ops_src and "预期(分钟)" in ops_src and "预估可解率" in ops_src
              and "p_solve<input" not in ops_src and "competition.inbox_prepare" in ops_src)
        lb_src = static_js["static/views/leaderboard.js"]
        check("R214 training-mode switch is read by the leaderboard (was written and never used)",
              'localStorage.removeItem("wb.lbMode")' in ops_src
              and 'S.comp?.config?.mode === "team"' in lb_src and "progress.sources" in lb_src)
        check("R214 timestamps are shown in local time (were the UTC wall clock, hours off outside UTC)",
              'export { fmtTime } from "./timefmt.js";' in static_js["static/ui.js"]
              and "getHours()" in static_js["static/timefmt.js"]
              and not any('replace("T", " ")' in static_js[n] for n in
                          ("static/views/board2.js", "static/views/env.js", "static/views/detail.js")))
        ev_src = static_js["static/events.js"]
        check("R214 events without a detail payload no longer render as 保持 ?",
              'd.old === undefined && d.new === undefined' in ev_src
              and "caseStatusLabel(status)" in static_js["static/views/pipeline.js"])
        flags_src = static_js["static/views/flags.js"]
        check("R214 Flag review page keeps the hunter's last result visible (redraw wiped it before)",
              "refreshLastRun()" in flags_src and "lastRunHtml()" in flags_src
              and "candLabel(r.x.status)" in flags_src)
        # 测试客户端自己：写请求只在「请求还没发出去」时重试（一次 competition.sync 曾被重试成两遍）
        import http.client as _http_client_r214
        check("R214 test client retries a write only when the request never left the client",
              _request_never_sent(urllib.error.URLError(OSError(10048, "address already in use")))
              and _request_never_sent(urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, "refused")))
              and not _request_never_sent(_http_client_r214.RemoteDisconnected())
              and not _request_never_sent(ConnectionResetError(10054, "reset"))
              and not _request_never_sent(TimeoutError()))
        # 服务端：没读请求体就回应的路径要把请求体读完。带着未读数据关闭连接时 TCP 发的是 RST，
        # 客户端偶发「连接被重置」（实测约 1/600）；keep-alive 连接上残留的请求体会被当成下一个请求行。
        import socket as _socket_r214

        def _talk(sock, fh, payload: bytes) -> tuple[int, str, dict]:
            """发一条请求、读一个应答：(状态码, 响应体, 响应头)。连接断了不抛——发送失败、对端
            关闭、被重置都回 (0, "", 已读到的头)，由断言去判断这条连接此刻该不该断。"""
            heads: dict = {}
            try:
                sock.sendall(payload)
                status_line = fh.readline()
                if not status_line:
                    return 0, "", heads
                while True:
                    line = fh.readline()
                    if line in (b"\r\n", b"\n", b""):
                        break
                    k, _, v = line.decode("latin-1").partition(":")
                    heads[k.strip().lower()] = v.strip()
                body = fh.read(int(heads.get("content-length", "0") or 0)).decode("utf-8", "replace")
            except OSError:
                return 0, "", heads
            return int(status_line.split(b" ")[1]), body, heads

        body_r214 = b'{"ping": 1}\n'
        head_r214 = (b"POST /gw/bad-token/v1/x HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                     b"Content-Type: application/json\r\nContent-Length: ")
        next_r214 = b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        with _socket_r214.create_connection(("127.0.0.1", port), timeout=15) as sk:
            fh = sk.makefile("rb")
            rejected = _talk(sk, fh, head_r214 + str(len(body_r214)).encode() + b"\r\n\r\n" + body_r214)
            reused = _talk(sk, fh, next_r214 + b"Connection: close\r\n\r\n")
        check("R214 early-error responses leave the keep-alive connection clean (leftover body was parsed as the next request)",
              rejected[0] == 401 and "网关令牌" in rejected[1] and reused[0] == 200 and '"ok": true' in reused[1],
              f"{rejected[0]} {rejected[1][:50]!r} then {reused[0]} {reused[1][:50]!r}")
        check("R214 a fully sent body keeps the connection reusable, and the response does not claim otherwise",
              rejected[0] == 401 and "close" not in rejected[2].get("connection", "").lower()
              and reused[0] == 200, f"Connection: {rejected[2].get('connection')!r}, next={reused[0]}")
        t0 = time.time()
        with _socket_r214.create_connection(("127.0.0.1", port), timeout=15) as sk:
            fh = sk.makefile("rb")
            stalled = _talk(sk, fh, head_r214 + str(len(body_r214) + 1).encode() + b"\r\n\r\n" + body_r214)
            declared = stalled[2].get("connection", "")
            dropped = _talk(sk, fh, next_r214 + b"\r\n")
        check("R214 a client that never finishes its body still gets the error, then the connection is dropped",
              stalled[0] == 401 and dropped[0] == 0 and 0.5 < time.time() - t0 < 6,
              f"{stalled[0]} after {time.time() - t0:.1f}s, next={dropped[0]}")
        # 这条连接回完 401 服务端就关。应答里不声明的话，复用连接的客户端下一条请求换来的是
        # 重置而不是应答（实测 150 次里 64 次；本脚本自己的裸客户端因此大约每两轮崩一轮）。
        check("R214 a response after which the server hangs up says Connection: close",
              stalled[0] == 401 and declared.lower() == "close", f"Connection: {declared!r}")
        resets = sum(1 for _ in range(60)
                     if http_post_json(port, "/gw/bad-token/v1/chat/completions", {"ping": 1})[0] == 0)
        check("R214 early-rejected POSTs do not reset the connection", resets == 0, f"{resets}/60")
        t0 = time.time()
        st, r = http_post_json(port, "/api/agent-gw/claim", {"slug": "testc"},
                               headers={"X-Agent-Key": "agw_x"})   # 不合法的密钥：只求走完「先读请求体再回 401」
        waited = time.time() - t0
        check("R214 routes that read the body themselves still answer at once (the pre-response drain must not wait again)",
              st == 401 and waited < 0.6, f"{st} after {waited:.2f}s")
        # 陪读必须覆盖所有应答路径，不只是 _send：本机免密登录成功（_send_session）此前带着没读的
        # 请求体关连接——用同款客户端实测约 1/20 被重置，回归脚本大约每三轮崩一轮。
        _rc.RUNTIME["auth_token"] = "r214-test-token"       # 假令牌：只为让免密登录走「签发会话」那条路
        try:
            follow = b"GET /api/agent-gw/hello HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            for label, first in (
                    ("local login", b"POST /api/auth/local HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                                    b"Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"),
                    ("unauthenticated write", b"POST /api/agent-gw/invite HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                                             b"Content-Type: application/json\r\nContent-Length: 11\r\n\r\n{\"ping\": 1}")):
                with _socket_r214.create_connection(("127.0.0.1", port), timeout=15) as sk:
                    fh = sk.makefile("rb")
                    answered = _talk(sk, fh, first)
                    reused = _talk(sk, fh, follow)
                check(f"R214 {label} answers without leaving the request body on the connection",
                      answered[0] in (200, 401) and reused[0] == 200,
                      f"{answered[0]} Connection: {answered[2].get('connection')!r} then "
                      f"{reused[0]} {reused[1][:40]!r}")
            failed = sum(http_post_json(port, path, payload)[0] == 0
                         for _ in range(200)
                         for path, payload in (("/api/auth/local", {}), ("/api/agent-gw/invite", {"ping": 1})))
            check("R214 local login and unauthenticated writes never reset the connection (was about 1 in 20)",
                  failed == 0, f"{failed}/400")
        finally:
            _rc.RUNTIME["auth_token"] = ""
        check("R214 no request failed at the connection layer in the whole run",
              not NETWORK_FAILURES, "; ".join(NETWORK_FAILURES[:4]))

        # R215：第三遍逐页检视（布局 + 壳层 + 功能）。行为在浏览器里实测过（亮 / 暗主题、1440–390 宽），
        # 这里守住所依赖的代码不被改回去
        print("== R215：对比度与字号 / 窄屏表格 / 壳层 / 页面功能 ==")
        st, lite = http_get(port, "/api/about?lite=1")
        st2, full = http_get(port, "/api/about")
        check("R215 about?lite=1 gives the footer version without shipping the whole changelog",
              st == 200 and st2 == 200 and lite.get("version") == full.get("version")
              and "changelog" not in lite and "features" not in lite and "build" in lite,
              f"lite keys={sorted(lite)} full keys={sorted(full)[:8]}")
        static_files = {p.relative_to(HERE).as_posix(): p.read_text(encoding="utf-8")
                        for p in (HERE / "static").glob("*") if p.suffix in (".css", ".html")}
        css_all = static_files["static/style.css"] + static_files["static/workspace.css"]
        css_code = re.sub(r"/\*.*?\*/", "", css_all, flags=re.S)
        index_src = static_files["static/index.html"]
        small_fonts = re.findall(r"font(?:-size)?:\s*(?:9(?:\.\d+)?|10(?:\.\d+)?)px", css_code)
        check("R215 no information text is smaller than 11px (only the decorative brand subtitle may be 9px)",
              len(small_fonts) == 1 and ".brand-sub" in next(
                  (ln for ln in css_code.splitlines() if "font: 9px" in ln), ""),
              str(small_fonts))
        check("R215 secondary text and badge text stay above 4.5:1 contrast in both themes",
              "--muted2: #5c6c79" in css_code and "--badge-tint: 42%" in css_code
              and "--badge-tint: 65%" in css_code
              and "mark.flag-hl" in css_code and "color: #7ee2b8" not in css_code
              and "color-mix(in srgb, var(--green) 70%, var(--fg))" in css_code
              and "rgba(52, 211, 153, .12)" not in css_code      # Flag 横幅的旗标值 / 小标题
              and ".lb-table .rank-cell.top-1 { color: var(--yellow); }" in css_code,
              "tokens")
        ops_code215 = strip_js_comments(ops_src)
        check("R215 difficulty grade stars use theme variables (were dark-only hex colours) and difficulty words are translated",
              'const GRADE_COLORS = [null, "var(--grade-1)"' in ops_code215
              and '"#34d399", "#2dd4bf"' not in ops_src
              and "--grade-5: #a8322a" in css_code and "difficultyLabel(c.difficulty)" in static_js["static/views/board.js"]
              and 'difficultyLabel(c.difficulty)' in detail_src)
        app_code = strip_js_comments(static_js["static/app.js"])
        check("R215 ready-list icons keep their meaning in both themes",
              '[data-theme="dark"] .rdy-ic { color: #10151c; }' in css_code
              and 'data-theme="light"] .rdy-warn .rdy-ic' not in css_code)
        check("R215 wide tables scroll inside their own box instead of widening the page",
              "function wrapTables(" in app_code and 'className = cols >= 5 ? "table-wrap table-wide"' in app_code
              and ".table-wrap { max-width: 100%; overflow-x: auto;" in css_code
              and ".table-wrap.table-wide > table { min-width: 560px; }" in css_code
              and "new window.MutationObserver(" in app_code)
        check("R215 overview mini-timeline fits its side column (was 7px wider than the scroll area at 1024 / 820)",
              ".tl-mini .tl-item { grid-template-columns: 112px minmax(0, 1fr); }" in css_code
              and detail_src.count('class="tl tl-mini"') == 2)
        check("R215 tiny download links get a 24px target",
              "min-width: 24px; min-height: 24px;" in css_code and 'class="dl"' in static_js["static/views/files.js"])
        ui_code = strip_js_comments(static_js["static/ui.js"])
        check("R215 copy works over plain http on the LAN (execCommand fallback when clipboard API is absent)",
              "window.isSecureContext" in ui_code and "document.execCommand(\"copy\")" in ui_code
              and 'copyText(lines.join("\\n"), "协作快照已复制到剪贴板 ✓")' in static_js["static/views/board2.js"]
              and 'navigator.clipboard.writeText' not in strip_js_comments(detail_src))
        check("R215 the busy bar exists and is reference-counted",
              '<div id="globalBusy"' in index_src and "busyCount" in ui_code
              and 'aria-busy' in ui_code)
        check("R215 modal focus lands on a field or the dialog itself, never on the bottom Close button",
              'tabStops(box).find(el => el.matches("input, select, textarea"))' in ui_code
              and 'el.getClientRects().length' in ui_code
              and 'el.matches(":disabled, input[type=hidden]")' in ui_code
              and "(field || box).focus({ preventScroll: true })" in ui_code)
        check("R215 no browser prompt() for the access token; inline input on the AI board",
              'id="gwLoginToken"' in static_js["static/views/board2.js"]
              and not re.search(r"(?<![\w.])(prompt|alert)\(", strip_js_comments(static_js["static/views/board2.js"]))
              and not re.search(r"(?<![\w.])(prompt|alert)\(", strip_js_comments(static_js["static/api.js"])))
        check("R215 browser tab title follows the page and competition",
              "function updateTitle()" in app_code and "document.title = S.dir ?" in app_code
              and "updateTitle();" in app_code)
        check("R215 event stream is not opened without a competition and live items follow the timeline filter",
              "if (!S.dir) return;" in static_js["static/sse.js"] and "setTimelineFilter" in static_js["static/sse.js"]
              and "timelineVisible(e)" in static_js["static/sse.js"])
        check("R215 files page is a collapsible tree that loads one directory at a time",
              "function bindTree()" in static_js["static/views/files.js"] and "listDir(" in static_js["static/views/files.js"]
              and "#fileTree .fkids" in css_code and "aria-expanded" in static_js["static/views/files.js"])
        check("R215 knowledge base zero-hit list moves under the search box (was overflowing the page header)",
              '<div id="kbZero"' in index_src and "kbZero" in static_js["static/views/kb.js"]
              and ".kb-zero .badge {" in css_code)
        check("R215 connections page refreshes itself while it is on screen",
              "REFRESH_MS" in static_js["static/views/connections.js"] and "renderConnections(true)" in static_js["static/views/connections.js"])
        check("R215 python files with no competition selected clear the old competition's lists (docs / tasks / timeline)",
              '还没有可用的比赛' in static_js["static/views/docs.js"] and '还没有可用的比赛' in static_js["static/views/tasks.js"]
              and '还没有可用的比赛' in static_js["static/views/timeline.js"])
        check("R215 task output search and download are disabled until a task is selected",
              'disabled' in index_src
              and '["#taskOutSearch", "#taskOutDownload"].forEach' in static_js["static/views/tasks.js"])

        httpd.shutdown()
        print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
        return 1 if FAIL else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
