"""wb_core —— 全局状态与配置、通用工具、数据视图、提示词、知识库检索封装（N-06 拆包）。

可变全局（ROOT/COMPETITIONS_DIR/STATIC_DIR 等）由 configure() 就地更新；
其他模块必须以 `_core.X` 属性访问，禁止 from-import 快照。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
REPO_DIR = Path(__file__).resolve().parents[1]          # solve-ai-ctf/

ROOT = DEFAULT_ROOT
# 脚本/静态目录只跟代码走，不跟数据根走（数据根可被测试指到临时目录）
SCRIPTS_DIR = REPO_DIR / "scripts"
STATIC_DIR = Path(__file__).resolve().parent / "static"
COMPETITIONS_DIR = ROOT / "比赛"
# Optional CLI-selected competition.  The browser still receives a sensible
# configured-first fallback when this is empty or points at a missing folder.
_default_competition = ""

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_BODY_BYTES = 1024 * 1024
EVENTS_TAIL = 300


def changelog_version() -> tuple[str, bool]:
    """从 CHANGELOG 取最新版本段，以及 Unreleased 段里是否还有未发版的内容。

    启动横幅与关于页共用：没有 git tag 的环境（本地备份仓、解压包）两边报同一个版本号，
    而不是各写一个会过期的字面量。
    """
    try:
        text = (REPO_DIR / "CHANGELOG.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", False
    latest = re.search(r"^## \[(v[^\]]+)\]", text, re.M)
    if not latest:
        return "", False
    unreleased = re.search(r"^## \[Unreleased\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S)
    return latest.group(1), bool(unreleased and unreleased.group(1).strip())
_DATA_DIR_FROM_ENV = bool(os.environ.get("WB_DATA_DIR"))   # 用户显式指定的数据目录优先
# 运行时状态（wb_http main 启动时写入；wb_routes/wb_sandbox 只读）
RUNTIME: dict = {"port": 8787, "auth_token": "", "verbose": False}

# 枚举与 case_manager.py 保持一致（导入失败时兜底）
CASE_STATUSES = ["abandoned", "blocked", "candidate_found", "closed", "in_progress",
                 "invalid", "new", "solved", "submitted", "triaged"]
HYPOTHESIS_STATUSES = ["parked", "proposed", "rejected", "running", "supported"]
OUTCOMES = ["error", "failure", "partial", "success"]
CANDIDATE_STATUSES = ["accepted", "rejected", "submitted", "unverified", "validated"]


def configure(root: Path | None = None, scripts: Path | None = None,
              static: Path | None = None) -> None:
    """允许测试把数据根指向临时目录，而脚本/静态目录仍用真实资产。"""
    global ROOT, SCRIPTS_DIR, STATIC_DIR, COMPETITIONS_DIR
    global CASE_STATUSES, HYPOTHESIS_STATUSES, OUTCOMES, CANDIDATE_STATUSES
    if root is None and not (ROOT / "比赛").is_dir() and (REPO_DIR / "比赛").is_dir():
        # 独立仓库布局（solve-ai-ctf/ 本身是仓库根，比赛/ 在它里面）且直接跑 server.py：
        # 默认 ROOT 落在仓库上一级，比赛目录找不到——自动纠正到仓库根。
        root = REPO_DIR
    if root is not None:
        ROOT = Path(root)
        COMPETITIONS_DIR = ROOT / "比赛"
        if not _DATA_DIR_FROM_ENV:
            # 让子进程脚本（env_builder / kb_search…）与本进程用同一个数据目录
            os.environ["WB_DATA_DIR"] = str(ROOT / "workbench-data")
    if scripts is not None:
        SCRIPTS_DIR = Path(scripts)
    if static is not None:
        STATIC_DIR = Path(static)
    sys.path.insert(0, str(SCRIPTS_DIR))
    try:
        import case_manager as _cm
        CASE_STATUSES = sorted(_cm.STATUSES)
        HYPOTHESIS_STATUSES = sorted(_cm.HYPOTHESIS_STATUSES)
        OUTCOMES = sorted(_cm.OUTCOMES)
        CANDIDATE_STATUSES = sorted(_cm.CANDIDATE_STATUSES)
    except Exception:
        pass  # 保留上方兜底枚举


configure()


# ---------------------------------------------------------------- utilities


def data_dir() -> Path:
    """运行态数据目录 workbench-data/——全仓唯一口径。

    此前各模块各算各的（wb_* 用 ROOT、env_builder/kb_search 用仓库内路径），工作区
    布局下 ROOT 是仓库上一级，于是 registry.json「网页保存的」和「push 读的」不是同一份。
    环境变量 WB_DATA_DIR 可覆盖；run_script 会把它传给所有子进程脚本。
    """
    env = os.environ.get("WB_DATA_DIR")
    return Path(env) if env else ROOT / "workbench-data"


def child_output_utf8() -> None:
    """让 Python 子进程把输出写成 UTF-8（R212）。

    工作台读子进程输出一律按 UTF-8 解码（任务日志 tail、动作结果、env_builder 的报错），
    但 Python 子进程往文件/管道写输出时默认用系统 ANSI 代码页——中文 Windows 上是 GBK，
    于是任务输出页、猎手实时输出全是乱码（只在没开 UTF-8 模式的机器上暴露）。
    子进程继承本进程环境，补一次默认值就能覆盖任意层级的子进程（猎手 → submitter）；
    用户自己设过 PYTHONIOENCODING 的不动。
    """
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def lan_token(root: Path) -> str:
    """R170：共享模式的常驻管理员令牌（重启不换，浏览器只需粘贴一次）。

    落在 workbench-data/lan-token.txt；--lan 启动与运行时热切换共用同一份。
    """
    import secrets
    p = root / "workbench-data" / "lan-token.txt"
    try:
        tok = p.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    except OSError:
        pass
    tok = "wb_" + secrets.token_urlsafe(18)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(tok + "\n", encoding="utf-8")
    try:  # POSIX 收紧；Windows 交给 ACL
        os.chmod(p, 0o600)
    except OSError:
        pass
    return tok


def within(base: Path, target: Path) -> bool:
    """target 是否位于 base 之内（按路径分量比较，不用字符串前缀——
    `str.startswith` 会被同前缀的兄弟目录绕过：base=/x/doc 可放进 /x/doc_secret）。"""
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def safe_join(base: Path, rel: str) -> Path | None:
    """把相对路径限制在 base 之内，防目录穿越。"""
    if not rel:
        return None
    candidate = (base / rel).resolve()
    try:
        candidate.relative_to(base.resolve())
    except ValueError:
        return None
    return candidate


def run_script(argv: list[str], timeout: int = 180) -> dict:
    """以 list-argv 调 scripts/ 下脚本，绝不经过 shell。"""
    argv = [str(a) for a in argv]
    try:
        proc = subprocess.run(
            [sys.executable, *argv],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, cwd=str(ROOT),
            env={**os.environ, "WB_DATA_DIR": str(data_dir())},
        )
        return {"exit": proc.returncode,
                "stdout": proc.stdout[-20000:],
                "stderr": proc.stderr[-20000:]}
    except subprocess.TimeoutExpired:
        return {"exit": 124, "stdout": "", "stderr": f"timeout after {timeout}s"}
    except Exception as exc:  # pragma: no cover
        return {"exit": 125, "stdout": "", "stderr": repr(exc)}


def looks_textual(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return False
    return True


# ---------------------------------------------------------------- data view


def list_competitions() -> list[dict]:
    items = []
    if COMPETITIONS_DIR.is_dir():
        for d in sorted(COMPETITIONS_DIR.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            cfg = read_json(d / "competition.json", {})
            items.append({
                "dir": d.name,
                "name": cfg.get("name") or d.name,
                "configured": bool(cfg),
                "challenges": len(cfg.get("challenges", [])) if cfg else 0,
            })
    return items


def orphan_cases(comp_dir: Path, cfg: dict | None = None) -> list[str]:
    """cases/ 下有 case.json、却没登记进 competition.json 的目录名（按名称排序）。

    Agent 把占位词 challenge 当成 slug 建了 case、题目改名后旧目录留着……这些 case 不进
    任何题目的统计，总览页与系统概况据此提示；competition.py sync 能把它们登记为题目。
    与 competition.py cmd_sync 的判定保持一致：只认 cases/<slug>/case.json。
    """
    if not isinstance(cfg, dict):
        return []
    cases_dir = comp_dir / "cases"
    if not cases_dir.is_dir():
        return []
    registered = {str(ch.get("slug") or "") for ch in cfg.get("challenges", []) if isinstance(ch, dict)}
    try:
        entries = sorted(cases_dir.iterdir(), key=lambda q: str(q).lower())
    except OSError:
        return []
    return [p.name for p in entries if p.is_dir() and p.name not in registered and (p / "case.json").is_file()]


def select_default_competition(items: list[dict], requested: str = "") -> str:
    """Choose the initial browser selection from a known competition list.

    A CLI request wins when it names an entry in the list.  Otherwise prefer
    the first initialized competition so a fresh checkout does not open an
    empty placeholder directory.  The final fallback keeps the empty-state UI
    useful when every directory is uninitialized (or when ``比赛/`` is empty).
    """
    normalized = str(requested or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if normalized and any(item.get("dir") == normalized for item in items):
        return normalized
    for item in items:
        if item.get("configured"):
            return str(item.get("dir") or "")
    return str(items[0].get("dir") or "") if items else ""


# ---------------------------------------------------------------- 文件夹建赛约定
# 比赛/<比赛>/<分类>/<题目>/  ——一级 = 比赛、二级 = 分类、三级 = 题目。

CATEGORY_ALIASES = {
    "crypto": "crypto", "密码": "crypto", "密码学": "crypto", "cryptography": "crypto",
    "pwn": "pwn", "binary": "pwn", "二进制": "pwn",
    "web": "web", "网站": "web",
    "reverse": "reverse", "re": "reverse", "rev": "reverse", "逆向": "reverse",
    "forensics": "forensics", "forensic": "forensics", "取证": "forensics", "隐写": "forensics",
    "stego": "forensics",
    "misc": "misc", "杂项": "misc",
    "ai": "ai", "ml": "ai", "llm": "ai", "人工智能": "ai",
}
KNOWN_CATEGORIES = ("crypto", "pwn", "web", "reverse", "forensics", "misc", "ai")
# 比赛目录下不是分类的固有子目录
NON_CATEGORY_DIRS = {"cases", "artifacts", "docs", "env", "scratch", "inbox", "交付",
                     "比赛文档", "writeups", "attachments", ".done"}


def normalize_category(name: str) -> str | None:
    """分类目录名 → 标准类别；认不出返回 None（由调用方决定归 misc 还是忽略）。

    精确别名优先；否则接受「别名 + 分隔符/数字」的写法（web-入门、crypto1、reverse_硬核）。
    """
    key = str(name or "").strip().lower()
    if key in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[key]
    for alias in sorted(CATEGORY_ALIASES, key=len, reverse=True):   # 长别名优先（reverse 先于 re）
        if len(key) > len(alias) and key.startswith(alias) and key[len(alias)] in "-_ 0123456789":
            return CATEGORY_ALIASES[alias]
    return None


def make_slug(name: str, taken: set | None = None) -> str:
    """题目 slug：ASCII、稳定、可读、唯一。

    Docker 容器名 / 镜像名 / env spec 只接受 [A-Za-z0-9][A-Za-z0-9_.-]*——中文 slug
    （旧的文件夹导入与 inbox 导入都会产生）会让开环境、构建镜像全线报错。
    规则：名字里的 ASCII 字母数字段用 _ 连接；含非 ASCII 字符时追加名字的稳定短哈希，
    保证唯一且重扫可识别（"RSA分析题" → rsa_3f2a1c，"栈溢出入门" → ch_9be01d）。
    taken 传入已注册 slug 集合时，冲突自动加序号。
    """
    import hashlib
    part = re.sub(r"[^A-Za-z0-9]+", "_", str(name or "")).strip("_").lower()[:32].strip("_")
    if re.search(r"[^\x00-\x7f]", str(name or "")):
        digest = hashlib.sha1(str(name or "").strip().encode("utf-8")).hexdigest()[:6]
        base = f"{part}_{digest}" if part else f"ch_{digest}"
    else:
        base = part or "chall"
    slug = base[:48]
    if taken:
        n = 2
        while slug in taken:
            tail = f"_{n}"
            slug = base[:48 - len(tail)] + tail
            n += 1
    return slug


_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}
_DIR_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_dir_name(name: str) -> str:
    """由比赛名生成目录名：允许中文与空格（与既有 比赛/2608 ISG 等一致），只去危险字符。"""
    cleaned = _DIR_BAD_CHARS.sub(" ", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:60]
    return cleaned


def check_dir_name(dir_name: str) -> str:
    """校验比赛目录名；不合法抛 ValueError，合法返回原值。"""
    d = str(dir_name or "").strip()
    if not d or len(d) > 80:
        raise ValueError("目录名长度须为 1–80 个字符")
    if _DIR_BAD_CHARS.search(d) or d in (".", "..") or d.startswith("."):
        raise ValueError(f"目录名不合法：{d}（不能含 / \\ : * ? \" < > |，不能以 . 开头）")
    if d.split(".")[0].upper() in _WIN_RESERVED:
        raise ValueError(f"目录名是系统保留名：{d}")
    if d.rstrip(".") != d:
        raise ValueError(f"目录名不能以 . 结尾：{d}")
    return d


def is_category_dir(path: Path, strict: bool = True) -> bool:
    """二级目录是否「像分类」：里面至少有一个题目子目录。

    strict=True（自动发现用）：目录名还必须是已知类别——历史归档里的「比赛文档」之类
    不会被误判成分类。strict=False（用户点名导入用）：未知类别名归 misc。
    """
    if not path.is_dir() or path.name.startswith((".", "_")) or path.name in NON_CATEGORY_DIRS:
        return False
    if strict and normalize_category(path.name) is None:
        return False
    return any(p.is_dir() and not p.name.startswith((".", "_")) for p in path.iterdir())


def scan_folder_tree(comp_dir: Path, strict: bool = True) -> list[dict]:
    """只读扫描 比赛/<comp>/ 的「分类/题目」目录树，返回待导入清单。

    每项：{"category", "category_dir", "challenges": [{"name", "path"}]}。
    """
    out: list[dict] = []
    if not comp_dir.is_dir():
        return out
    for cat_dir in sorted(comp_dir.iterdir(), key=lambda p: p.name.lower()):
        if not is_category_dir(cat_dir, strict=strict):
            continue
        items = [{"name": ch.name, "path": ch}
                 for ch in sorted(cat_dir.iterdir(), key=lambda p: p.name.lower())
                 if ch.is_dir() and not ch.name.startswith((".", "_"))]
        if items:
            out.append({"category": normalize_category(cat_dir.name) or "misc",
                        "category_dir": cat_dir.name, "challenges": items})
    return out


def resolve_competition(dir_name: str) -> Path | None:
    if not dir_name:
        return None
    return safe_join(COMPETITIONS_DIR, dir_name)


def find_competition_for_slug(slug: str, prefer: str = "") -> Path | None:
    """按题目 slug 反查所属比赛目录：指定/默认比赛优先，其次逐个已初始化的比赛。

    agent 网关的认领、环境等接口按 slug 工作、不带 dir；多比赛并存时题在哪个比赛
    目录下不该让调用方猜。找不到返回 None。
    """
    slug = str(slug or "").strip()
    if not slug or not COMPETITIONS_DIR.is_dir():
        return None
    ordered: list[Path] = []
    for name in (prefer, str(_default_competition or "")):
        if name:
            p = resolve_competition(name)
            if p and p.is_dir() and p not in ordered:
                ordered.append(p)
    for d in sorted(COMPETITIONS_DIR.iterdir(), key=lambda x: x.name.lower()):
        if d.is_dir() and not d.name.startswith(".") and (d / "competition.json").is_file() \
                and d not in ordered:
            ordered.append(d)
    for comp in ordered:
        if any(c.get("slug") == slug
               for c in (read_json(comp / "competition.json", {}) or {}).get("challenges", [])):
            return comp
    return None


def case_summary(comp_dir: Path, case_dir_rel: str) -> dict:
    case_dir = safe_join(comp_dir, case_dir_rel)
    if not case_dir:
        return {}
    case = read_json(case_dir / "case.json", None)
    if not isinstance(case, dict):
        return {"exists": False, "case_dir": case_dir_rel}
    candidates = case.get("candidates", [])
    events = case.get("events", [])
    last = events[-1] if events else None
    artifacts_count = 0
    docs_count = 0
    try:
        for path in case_dir.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(case_dir).as_posix()
            if rel.lower().startswith("artifacts/"):
                artifacts_count += 1
            if path.suffix.lower() == ".md":
                docs_count += 1
    except OSError:
        pass
    return {
        "exists": True,
        "case_dir": case_dir_rel,
        "description": (case.get("challenge") or {}).get("description", ""),
        "artifacts_count": artifacts_count,
        "docs_count": docs_count,
        "status": case.get("status"),
        "blocked_on": case.get("blocked_on"),
        "hypotheses": len(case.get("hypotheses", [])),
        "attempts": len(case.get("attempts", [])),
        "findings": len(case.get("evidence", [])),
        "candidates": [
            {"id": c.get("id"), "status": c.get("status"), "value": c.get("value"),
             "source": c.get("source"), "note": c.get("note")}
            for c in candidates
        ],
        "claim_agent": _gateway_claims_snapshot().get(Path(case_dir_rel).name, ""),
        # AG-11：机器友好别名（agent 不再解析 stdout / 猜字段名）
        "hypotheses_count": len(case.get("hypotheses", [])),
        "attempts_count": len(case.get("attempts", [])),
        "candidates_count": len(case.get("candidates", [])),
        "findings_count": len(case.get("evidence", [])),
        "participants": len({str(a.get("agent")) for a in case.get("attempts", [])
                             if a.get("agent")}),
        "updated_at": case.get("updated_at"),
        "last_event": {"kind": last.get("kind"), "time": last.get("time")} if last else None,
    }


_TREE_CACHE: dict[str, tuple[tuple, list]] = {}
_TREE_TTL = 3.0


def file_tree(base: Path, limit: int = 400) -> list[dict]:
    """R91：3s TTL 缓存（键=路径+limit+目录 mtime）——文件页/详情页高频轮询下
    免重复遍历；目录内容变化会改 mtime 自动失效。"""
    try:
        sig = (str(base), limit, base.stat().st_mtime)
    except OSError:
        return []
    hit = _TREE_CACHE.get(sig[0] + f"@{limit}")
    import time as _time
    if hit and _time.time() - hit[0] < _TREE_TTL and hit[1][0] == sig[2]:
        return hit[1][1]
    rows = _file_tree_scan(base, limit)
    _TREE_CACHE[sig[0] + f"@{limit}"] = (_time.time(), (sig[2], rows))
    if len(_TREE_CACHE) > 64:
        _TREE_CACHE.clear()
    return rows


def _file_tree_scan(base: Path, limit: int = 400) -> list[dict]:
    rows = []
    if not base.is_dir():
        return rows
    stack = [(base, "")]
    while stack and len(rows) < limit:
        current, rel = stack.pop(0)
        try:
            children = sorted(current.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            continue
        for child in children:
            name = f"{rel}/{child.name}" if rel else child.name
            if child.name.startswith(".") and child.is_file():
                continue
            if child.is_dir():
                if child.name in {".venv", "venv", "__pycache__", "node_modules"}:
                    continue
                rows.append({"path": name, "type": "dir"})
                stack.append((child, name))
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = -1
                rows.append({"path": name, "type": "file", "size": size})
    return rows


_GW_CACHE: dict = {}


def _gateway_claims_snapshot() -> dict:
    """读 agent-gateway.json 的认领表（mtime 单例缓存；core 层不 import gateway 防环）。"""
    path = ROOT / "workbench-data" / "agent-gateway.json"
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return {}
    if _GW_CACHE.get("mtime") != mtime:
        data = read_json(path, {})
        claims = {}
        if isinstance(data, dict):
            import time as _t
            now = _t.time()
            for cl in data.get("claims", []):
                try:
                    import datetime as _dt
                    exp = _dt.datetime.fromisoformat(str(cl.get("expires_at", ""))).timestamp()
                except Exception:  # noqa: BLE001
                    exp = 0.0
                if exp > now and cl.get("slug"):
                    claims[cl["slug"]] = cl.get("agent_tag", "")
        _GW_CACHE.update({"mtime": mtime, "claims": claims})
    return _GW_CACHE.get("claims", {})


_VIEW_CACHE: dict = {}


def competition_view(comp_dir: Path) -> dict:
    # mtime 缓存：数据未变时直接复用上一次聚合结果（题目多时显著省 IO）
    key = str(comp_dir)
    sig = []
    for f in (comp_dir / "competition.json", comp_dir / "events.jsonl"):
        try:
            sig.append(f.stat().st_mtime_ns)
        except OSError:
            sig.append(0)
    cases_dir = comp_dir / "cases"
    if cases_dir.is_dir():
        for cj in sorted(cases_dir.glob("*/case.json")):
            try:
                sig.append(cj.stat().st_mtime_ns)
            except OSError:
                sig.append(0)
    # 目录本身的 mtime：用户在文件管理器里新增/删除「分类/题目」子目录时缓存要失效
    if not (comp_dir / "competition.json").exists():
        for d in [comp_dir, *(p for p in comp_dir.iterdir() if p.is_dir())]:
            try:
                sig.append(d.stat().st_mtime_ns)
            except OSError:
                sig.append(0)
    # R182：协作网关（认领/交接）变化也要反映到缓存的视图里
    try:
        sig.append((ROOT / "workbench-data" / "agent-gateway.json").stat().st_mtime_ns)
    except OSError:
        sig.append(0)
    cached = _VIEW_CACHE.get(key)
    if cached and cached["sig"] == sig:
        return cached["view"]
    cfg = read_json(comp_dir / "competition.json", None)
    events_path = comp_dir / "events.jsonl"
    events = []
    events_total = 0
    if events_path.exists():
        try:
            lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
            # events 只是末尾一段（EVENTS_TAIL）；总数单独给出，页面上的「事件 N 条」此前数的是缓存条数，
            # 比赛一长就永远停在 300（R214）
            events_total = sum(1 for line in lines if line.strip())
            for line in lines[-EVENTS_TAIL:]:
                if line.strip():
                    events.append(read_json_line(line))
        except OSError:
            pass

    challenges = []
    if isinstance(cfg, dict):
        for ch in cfg.get("challenges", []):
            entry = dict(ch)
            entry["case"] = case_summary(comp_dir, ch.get("case_dir", f"cases/{ch.get('slug', '')}"))
            if not entry.get("description"):
                entry["description"] = entry["case"].get("description", "")
            challenges.append(entry)

    # cases/ 下有 case.json、却没登记进 competition.json 的目录：不进任何题目的统计，
    # 页面上此前完全看不出来；总览页据此给出「登记为题目」入口（competition.py sync）。
    orphans = orphan_cases(comp_dir, cfg)

    docs = []
    docs_dir = comp_dir / "docs"
    if docs_dir.is_dir():
        for p in sorted(docs_dir.glob("*.md")):
            try:
                docs.append({"name": p.name, "size": p.stat().st_size})
            except OSError:
                pass

    artifacts = []
    art_dir = comp_dir / "artifacts"
    if art_dir.is_dir():
        for p in sorted(art_dir.iterdir()):
            if p.is_file():
                artifacts.append({"name": p.name, "size": p.stat().st_size})

    if isinstance(cfg, dict) and isinstance(cfg.get("platform"), dict):
        platform = cfg["platform"]
        if "answer_sha256" in platform:
            answers = platform.pop("answer_sha256")
            platform["graded_slugs"] = sorted(answers) if isinstance(answers, dict) else []
    view = {
        "dir": comp_dir.name,
        "name": (cfg or {}).get("name") or comp_dir.name,
        "configured": cfg is not None,
        "config": cfg,
        "challenges": challenges,
        "events": events,
        "events_total": events_total,
        "docs_path": (cfg or {}).get("docs_path", ""), "docs": docs,
        "artifacts": artifacts,
        "orphan_cases": orphans,
        "enums": {
            "statuses": CASE_STATUSES,
            "hypothesis_statuses": HYPOTHESIS_STATUSES,
            "outcomes": OUTCOMES,
            "candidate_statuses": CANDIDATE_STATUSES,
        },
    }
    if cfg is None:
        # 未初始化目录的开局指引：有没有可导入的「分类/题目」目录树、有没有游离的 case
        try:
            cats: dict[str, int] = {}
            for t in scan_folder_tree(comp_dir, strict=False):
                cats[t["category"]] = cats.get(t["category"], 0) + len(t["challenges"])
        except OSError:
            cats = {}
        orphans = 0
        if cases_dir.is_dir():
            orphans = sum(1 for p in cases_dir.iterdir() if (p / "case.json").is_file())
        view["setup"] = {"pending_import": sum(cats.values()), "categories": cats,
                         "orphan_cases": orphans,
                         "inbox": (comp_dir / "inbox").is_dir()}
    _VIEW_CACHE[key] = {"sig": sig, "view": view}
    return view


def read_json_line(line: str):
    try:
        return json.loads(line)
    except Exception:
        return {"time": None, "kind": "unparsable", "detail": {"raw": line[:300]}}



# ---------------------------------------------------------------- prompt


def build_prompt(comp_dir: Path, slug: str, style: str = "continue") -> str:
    view = competition_view(comp_dir)
    entry = next((c for c in view["challenges"] if c.get("slug") == slug), None)
    if not entry:
        raise ValueError("unknown slug")
    case_rel = entry.get("case_dir") or f"cases/{slug}"
    case_dir = safe_join(comp_dir, case_rel)
    case = read_json(case_dir / "case.json", {}) if case_dir else {}

    base = [
        "你是本次 CTF 的解题 Agent，严格按照 solve-ai-ctf/SKILL.md 的流程执行：",
        "分诊 → 假设 → 有界执行 → 验证 → 提交（默认 dry-run）→ 复盘。",
        "所有状态变更用 case_manager.py 登记到本 case，不要绕过审计记录。",
        "",
        f"# 题目：{entry.get('name', slug)}（slug={slug}）",
        f"- 类别：{entry.get('category', '?')}  分值：{entry.get('points', '?')}  难度：{entry.get('difficulty', '?')}",
        f"- case 目录：比赛/{comp_dir.name}/{case_rel}",
    ]
    desc = entry.get("description") or (case.get("challenge") or {}).get("description")
    if desc:
        base += ["- 题面：", "  > " + str(desc).replace("\n", "\n  > ")]
    for pattern in entry.get("flag_pattern") or (case.get("challenge") or {}).get("flag_patterns") or []:
        base.append(f"- flag 格式：`{pattern}`")

    sections = []
    # R188：自动注入知识库检索——类别 playbook 精华 + 题面关键词命中（AI 开工即有方向感）
    try:
        cat = str(entry.get("category") or "").lower()
        # category 枚举为主题词（kb_search argparse choices）：web 题的 playbook 归 ai 主题
        pb = {"crypto": "crypto", "reverse": "reverse", "pwn": "pwn",
              "web": "ai", "misc": "misc", "forensics": "forensics"}.get(cat)
        kb_lines = []

        def _kb_hits(query: str, category: str | None, top: int) -> list:
            # kb_search 返回 {"hits": [...], "exit": n}——此前被当成 list 遍历，拿到的是
            # 键名字符串，h.get() 必抛并被下面的 except 吞掉：知识库注入 100% 静默失效
            res = kb_search(query, category, top)
            return list(res.get("hits") or []) if isinstance(res, dict) else []

        if pb:
            for h in _kb_hits(str(entry.get("name", slug))[:40], pb, 3) or \
                    _kb_hits(str(desc or "")[:40], pb, 3):
                ctx = " / ".join(x.strip() for x in (h.get("context") or []) if x.strip())[:150]
                kb_lines.append(f"- [{h.get('file')}:{h.get('line')}] {ctx}")
        kw_query = (str(desc or "") or str(entry.get("name", slug)))[:40].strip()
        if kw_query:
            for h in _kb_hits(kw_query, None, 2):
                ctx = " / ".join(x.strip() for x in (h.get("context") or []) if x.strip())[:150]
                kb_lines.append(f"- [{h.get('file')}:{h.get('line')}] {ctx}")
        if kb_lines:
            sections.append(["## 知识库命中（自动检索，供开局参考）"] + kb_lines[:5])
    except Exception:  # noqa: BLE001  知识库注入失败不影响提示词主流程
        pass
    triage = read_json((case_dir or comp_dir) / "triage.json", None)
    if triage:
        rows = ["## 分诊摘要（triage.json）"]
        cls = triage.get("classification")
        if cls:
            rows.append(f"- 类别判定：{json.dumps(cls, ensure_ascii=False)[:200]}")
        files = triage.get("files") or []
        for f in files[:12]:
            rows.append(f"- {f.get('path', '?')} ({f.get('size', '?')}B, {f.get('suffix') or '?'}, "
                        f"sha256={str(f.get('sha256'))[:12]})")
        if len(files) > 12:
            rows.append(f"- …共 {len(files)} 项")
        for w in triage.get("warnings") or []:
            rows.append(f"- ⚠ {w}")
        sections.append(rows)

    hyps = case.get("hypotheses") or []
    if hyps:
        rows = ["## 当前假设阶梯"]
        for h in hyps:
            rows.append(f"- [{h.get('status', '?')}] {h.get('title', '')} "
                        f"({h.get('id', '?')}, 优先级 {h.get('priority', '?')})")
        sections.append(rows)
    atts = case.get("attempts") or []
    if atts:
        rows = ["## 最近尝试"]
        for a in atts[-6:]:
            rows.append(f"- [{a.get('outcome', '?')}] {a.get('hypothesis_id', a.get('hypothesis', '?'))}: "
                        f"{a.get('action', '')} → {a.get('result', '')}")
        sections.append(rows)
    cands = case.get("candidates") or []
    if cands:
        rows = ["## Flag 候选"]
        for c in cands:
            rows.append(f"- {c.get('id')}: [{c.get('status')}] {c.get('value')}")
        sections.append(rows)

    tails = {
        "continue": [
            "## 本轮要求",
            "1. 若尚未分诊：先运行 triage.py 对附件做静态分诊，绝不直接执行未知文件。",
            "2. 产出 3–7 条假设并登记，再开始有界执行；每个 attempt 记录结果与假设状态转移。",
            "3. 找到 flag 后用 scan-flags/candidate 登记候选，validate 校验，提交前先 dry-run。",
            "4. 完成后写 WP 到 docs/，并用 case_manager.py summary 生成复盘。",
        ],
        "fresh": [
            "## 本轮要求（开局模式：忽略历史尝试，从头接管）",
            "1. 重新核对分诊结论；对附件建立你自己的清单与怀疑点。",
            "2. 全新登记 3–7 条假设（标注为不同思路，不重复已 rejected 的方向）。",
            "3. 按优先级串行推进，每步登记 attempt；卡住即 park 并换下一假设。",
        ],
        "submit": [
            "## 本轮要求（验证与提交模式）",
            "1. 只做验证：对每个候选 flag 复现推导/本地校验，不合格的标记 rejected。",
            "2. 合格候选推进到 validated，随后调用 submitter.py dry-run 预览请求。",
            "3. 把 dry-run 输出原样贴回，由人工决定是否 --live；你不执行真实提交。",
        ],
        "review": [
            "## 本轮要求（复盘模式）",
            "1. 汇总本 case 全部假设/尝试/证据，区分有效路径与死路。",
            "2. 产出：根因分析、最小复现脚本路径、可复用知识点（写入 docs/）。",
            "3. 调用 case_manager.py summary 生成结构化复盘；给 kb_search 提炼 3–5 个检索标签。",
        ],
    }
    lines = base[:]
    for sec in sections:
        lines += [""] + sec
    lines += [""]
    lines += tails.get(style, tails["continue"])
    return "\n".join(lines)


# ---------------------------------------------------------------- kb search

KB_LINE = re.compile(r"^(.+\.md):(\d+) score=([\d\.]+)$")


def kb_search(query: str, category: str | None, top: int) -> dict:
    """检索知识库；返回 {"hits": [{file, line, score, context[]}], "exit": n}。"""
    argv = [SCRIPTS_DIR / "kb_search.py", query, "--top", str(max(1, min(top, 30)))]
    if category:
        argv += ["--category", category]
    result = run_script(argv, timeout=60)
    hits, current = [], None
    for line in (result["stdout"] or "").splitlines():
        m = KB_LINE.match(line.strip())
        if m:
            current = {"file": m.group(1), "line": int(m.group(2)),
                       "score": float(m.group(3)), "context": []}
            hits.append(current)
        elif current is not None and line.startswith("  "):
            current["context"].append(line[2:])
    return {"hits": hits, "exit": result["exit"]}



def local_urls(port: int) -> list[str]:
    """枚举本机所有 IPv4（含局域网 / Tailscale 100.x），生成可共享的访问地址。"""
    urls = [f"http://127.0.0.1:{port}/"]
    try:
        import socket
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip != "127.0.0.1" and not ip.startswith("169.254.") and f"http://{ip}:{port}/" not in urls:
                urls.append(f"http://{ip}:{port}/")
    except OSError:
        pass
    return urls



def lan_url_pref(root: Path) -> str:
    """R177：用户选定的对外地址（多网卡切换）。存 workbench-data/lan-url.txt 一行。"""
    try:
        return (root / "workbench-data" / "lan-url.txt").read_text(
            encoding="utf-8").strip()
    except OSError:
        return ""


def set_lan_url_pref(root: Path, url: str) -> None:
    p = root / "workbench-data" / "lan-url.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(url).strip() + "\n", encoding="utf-8")


def effective_base_url(urls: list[str], root: Path, fallback: str = "") -> str:
    """R177：对外地址 = 用户偏好（若仍在当前 urls 内）> preferred_url 排序第一。"""
    pref = lan_url_pref(root)
    if pref and pref in urls and not pref.startswith("http://127.0.0.1"):
        return pref
    return preferred_url([u for u in urls if not u.startswith("http://127.0.0.1")]
                         or urls, fallback or (urls[0] if urls else ""))


def preferred_url(urls: list[str], fallback: str = "") -> str:
    """从 local_urls() 里挑最可能被同伴访问到的地址。

    排序偏好：192.168（家用/办公 Wi-Fi）→ 10.x（内网）→ 172.16/12 → 100.x
    （Tailscale，需要同 tailnet）→ 其余。同网段的 AI 走 192.168 成功率最高。
    """
    import re as _re

    def rank(u: str) -> int:
        host = u.split("//", 1)[-1].split(":", 1)[0]
        if host.startswith("192.168."):
            return 0
        if host.startswith("10."):
            return 1
        if _re.match(r"^172\.(1[6-9]|2\d|3[01])\.", host):
            return 2
        if host.startswith("100."):
            return 3
        return 4

    real = [u for u in urls if "127.0.0.1" not in u and "localhost" not in u]
    return sorted(real, key=rank)[0] if real else (fallback or (urls[0] if urls else ""))


def prune_task_logs(comp_dir: Path, keep: int = 200) -> int:
    """R12：任务日志轮转——每场比赛只保留最新 keep 个 .log（scratch/ 与 cases/*/scratch/）。"""
    removed = 0
    scratch_dirs = [comp_dir / "scratch"]
    cases_root = comp_dir / "cases"
    if cases_root.is_dir():
        scratch_dirs += [d for d in cases_root.glob("*/scratch") if d.is_dir()]
    for d in scratch_dirs:
        if not d.is_dir():
            continue
        logs = sorted(d.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in logs[keep:]:
            try:
                old.unlink()
                removed += 1
            except OSError:
                pass
    return removed


