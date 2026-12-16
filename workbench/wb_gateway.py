#!/usr/bin/env python3
"""R104：Agent 协作网关——多 AI 协作的身份与协调层。

痛点：此前所有 AI 共享一个 admin token——分不清谁做了什么、不能单独吊销、
没有存活感知、两个 AI 可能重复做同一道题。

网关提供：
  注册    POST /api/agent-gw/register（admin 凭证）→ 发放 agw_ 密钥（只显示一次，存哈希）
  入网    POST /api/agent-gw/join（X-Join-Token）→ 其他 AI 自助拿密钥，无需管理员令牌
  标签    POST /api/agent-gw/label（agent key）→ 自己改名/写备注/报能力
  心跳    POST /api/agent-gw/heartbeat（agent key）→ last_seen + 当前状态
  认领    POST /api/agent-gw/claim（agent key）→ 题目认领（TTL 45min，防死 agent 占坑）
  释放    POST /api/agent-gw/release（agent key）
  名册    GET  /api/agent-gw/directory → 全部 agent + 认领（admin 或 agent key）
  吊销    POST /api/agent-gw/revoke（admin）→ 立即失效

身份：每个 agent 注册时分配递增序号 seq 与固定标牌 tag（AI1、AI2…），
吊销不回收号码——多 AI 混战时"谁是谁"必须稳定。label/note 由 agent 自己维护。

存储：workbench-data/agent-gateway.json（密钥只存 sha256，零明文）。
入网码：workbench-data/join-token.txt（明文，需反复出示给其他 AI；可一键轮换）。
鉴权集成：agent key 经 X-Agent-Key 头或 Bearer agw_… 使用，等同 session 权限
（注册的协作者，仍受动作白名单与提交器约束）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
from pathlib import Path

import shutil
import sys
import threading
import functools

# 名册读改写串行化：ThreadingHTTPServer 下多个 agent 同时心跳/认领/写 case 时，
# 无锁的 load→改→save 会互相覆盖；非原子写被另一线程读到半截会解析失败，
# 旧实现把失败当「空名册」返回，下一次 save 就把全部 AI 与认领清空了。
_STORE_LOCK = threading.RLock()


def _locked(fn):
    """把「加载→修改→落盘」整段临界区包进 _STORE_LOCK（可重入：函数间互相调用）。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _STORE_LOCK:
            return fn(*args, **kwargs)
    return wrapper


AGENT_STATUSES = ("working", "thinking", "idle")   # AG-06：心跳状态白名单
CONTRACT_VERSION = "1.2"                              # AG-17：契约版本（R211：补 label / env，纯新增）
FLAG_MASK_RE = __import__("re").compile("(?i)(flag|ctf|hkcert|dasctf)" + chr(123) + "[^}]{2,120}" + chr(125))


def mask_flag(text: str) -> str:
    """AG-14：公开名册 note 打码 flag，防泄漏。"""
    return FLAG_MASK_RE.sub(lambda m: m.group(1).lower() + "{***}", str(text or ""))


def _slug_exists(root: Path, slug: str) -> bool:
    """AG-10：slug 是否存在于任一比赛的注册题目中。"""
    from wb_core import ROOT as _R
    base = root if root.name else _R
    for comp in (base / "比赛").iterdir() if (base / "比赛").is_dir() else []:
        cj = comp / "competition.json"
        if not cj.exists():
            continue
        try:
            import json as _j
            cfg = _j.loads(cj.read_text(encoding="utf-8"))
            if any(c.get("slug") == slug for c in cfg.get("challenges", [])):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


@_locked
def claim_ttl_of(root: Path, agent_id: str) -> list[dict]:
    """AG-04：某 agent 全部活跃认领的 TTL 视图（含剩余秒）。"""
    data = _load(root)
    _expire_claims(data)
    now = time.time()
    out = []
    for c in data.get("claims", []):
        if c.get("agent_id") != agent_id:
            continue
        try:
            exp = time.mktime(time.strptime(str(c.get("expires_at", ""))[:19],
                                            "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, TypeError):
            exp = 0.0
        out.append({"slug": c.get("slug"), "claimed_at": c.get("claimed_at"),
                    "expires_at": c.get("expires_at"),
                    "remaining_s": max(0, int(exp - now))})
    return out


@_locked
def whoami(root: Path, key: str) -> dict:
    """AG-03：agent 自检——身份 + 有效认领（TTL）+ 服务器时间。

    失败语义（供路由转 401）：raise PermissionError(msg, code)。
    """
    if not key or not key.startswith(KEY_PREFIX):
        raise PermissionError(("未携带 agent key", "E_NO_AGENT_KEY"))
    data = _load(root)
    agent = _find_agent(data, key)
    if agent is None:
        raise PermissionError(("agent key 无效或已轮换", "E_BAD_AGENT_KEY"))
    if agent.get("revoked"):
        raise PermissionError(("该 agent 已被吊销，认领已释放", "E_REVOKED"))
    return {"agent": {k: agent.get(k) for k in
                      ("tag", "name", "label", "status", "role", "current_slug",
                       "capabilities", "registered_at", "last_seen")},
            "claims": claim_ttl_of(root, agent["id"]),
            "contract_version": CONTRACT_VERSION,
            "server_time": time.strftime("%Y-%m-%dT%H:%M:%S")}


@_locked
def gw_events(root: Path, since: int = 0) -> dict:
    """AG-13：网关事件流（增量）。事件在关键协作动作里追加。"""
    data = _load(root)
    evs = [e for e in data.get("events", []) if int(e.get("seq", 0)) > since]
    return {"events": evs, "latest_seq":
            max((int(e.get("seq", 0)) for e in data.get("events", [])), default=0)}


def _emit(data: dict, tag: str, kind: str, slug: str = "", detail: str = "") -> None:
    """AG-13：追加协作事件（调用方随后 _save）。"""
    seq = max((int(e.get("seq", 0)) for e in data.get("events", [])), default=0) + 1
    data.setdefault("events", []).append({
        "seq": seq, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tag": tag, "kind": kind, "slug": slug, "detail": str(detail)[:200]})


@_locked
def challenges_readonly(root: Path, comp_dir: Path) -> list[dict]:
    """AG-01：只读题目列表（绝不触发认领）——给"先看看有什么"的场景。"""
    from wb_core import competition_view
    data = _load(root)
    _expire_claims(data)
    claim_by = {}
    for c in data.get("claims", []):
        claim_by[c["slug"]] = c
    out = []
    for e in competition_view(comp_dir).get("challenges", []):
        slug = e["slug"]
        case = e.get("case") or {}
        holder = claim_by.get(slug)
        out.append({"slug": slug, "name": e.get("name", ""),
                    "category": e.get("category", ""), "points": e.get("points"),
                    "status": case.get("status", "new"),
                    "claimed_by": (holder or {}).get("agent_tag", ""),
                    "expires_at": (holder or {}).get("expires_at", ""),
                    "candidates": len(case.get("candidates", [])),
                    "attempts": case.get("attempts", 0)})
    return out


CLAIM_TTL_SECONDS = 45 * 60
KEY_PREFIX = "agw_"
JOIN_PREFIX = "wbj_"
GATEWAY_FILE = "agent-gateway.json"
JOIN_FILE = "join-token.txt"

_UNSET = object()


def _store_path(root: Path) -> Path:
    return root / "workbench-data" / GATEWAY_FILE


_DIR_CACHE: dict[str, tuple[float, dict]] = {}
_DIR_TTL = 2.0  # R137：读缓存 2s——写路径（register/claim/revoke 等）都直接落盘并清缓存
_LAST_GOOD: dict[str, dict] = {}   # 最后一次成功读到的数据：磁盘文件写坏时的兜底


def _dir_cache_clear() -> None:
    _DIR_CACHE.clear()


def _fresh() -> dict:
    return {"agents": [], "claims": []}


def _file_sig(st) -> str:
    return f"{int(st.st_mtime * 1000)}-{st.st_size}"


@_locked
def _load(root: Path) -> dict:
    """mtime 签名缓存（写路径直接落盘并刷新缓存），面板高频刷新免重复读盘解析。"""
    p = _store_path(root)
    key = str(p)
    try:
        sig = _file_sig(p.stat())
    except OSError:
        return _fresh()            # 文件不存在：首次运行的空名册
    hit = _DIR_CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    data = _read_store(p)
    if data is None:
        # 读到坏文件绝不能当成空名册——那会让下一次 _save 把全部 AI 与认领清空。
        # 优先用内存里最后一次正确数据（比磁盘备份新）；冷启动没有内存数据时退回备份；
        # 两者都没有才明确报错，绝不返回空名册。
        if key in _LAST_GOOD:
            print(f"[gateway] {p.name} 无法解析，沿用内存中最后一次正确数据", file=sys.stderr)
            return _LAST_GOOD[key]
        data = _read_store(_bak_path(p))
        if data is not None:
            print(f"[gateway] {p.name} 无法解析，已回退到 {p.name}.bak", file=sys.stderr)
    if data is None:
        raise RuntimeError(f"{p.name} 无法解析且没有可用的备份，已拒绝继续以免清空名册")
    if not isinstance(data, dict):
        data = _fresh()
    data.setdefault("agents", [])
    data.setdefault("claims", [])
    _LAST_GOOD[key] = data
    _DIR_CACHE[key] = (sig, data)
    return data


def _bak_path(p: Path) -> Path:
    return p.with_name(p.name + ".bak")


def _read_store(p: Path) -> dict | None:
    """读一份名册 JSON；不存在/损坏返回 None（外部进程写到一半时稍等重读）。"""
    data, last_err = None, None
    for _ in range(3):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            break
        except (OSError, json.JSONDecodeError) as exc:
            last_err = exc
            time.sleep(0.05)
    return data if isinstance(data, dict) else None


@_locked
def _save(root: Path, data: dict) -> None:
    p = _store_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    _assert_not_wiping(p, data)
    if p.exists():
        try:                       # 覆盖前留一份：主文件损坏时可回退
            shutil.copy2(p, _bak_path(p))
        except OSError:
            pass
    tmp = p.with_name(f"{p.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for attempt in range(5):       # Windows：目标被杀软/编辑器短暂占用时 os.replace 会 PermissionError
        try:
            os.replace(tmp, p)
            break
        except PermissionError:
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05 * (attempt + 1))
    try:
        _DIR_CACHE[str(p)] = (_file_sig(p.stat()), data)   # 写后即缓存，同对象
    except OSError:
        _DIR_CACHE.pop(str(p), None)


def _assert_not_wiping(p: Path, data: dict) -> None:
    """防清空护栏：没有任何接口会删光 agent，空数据落盘只可能是加载出错。"""
    if any(data.get(k) for k in ("agents", "claims", "handoffs", "events")):
        return
    on_disk = _read_store(p)
    if on_disk and (on_disk.get("agents") or on_disk.get("handoffs")):
        raise RuntimeError("拒绝写入：新数据为空而磁盘上有名册（防止把全部 AI 与认领清空）")


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 入网码
#
# 为什么入网码是明文文件：协作场景里人需要反复把同一串码贴给多个 AI，
# 只显示一次的设计在这里是负担。文件本身在本机 workbench-data/ 下；
# 唯一的权限边界是"能读这台机器的人"。可随时 POST join-token 轮换，
# 旧码立即作废（已发出去的 agent key 不受影响，需单独 revoke）。

def _join_path(root: Path) -> Path:
    return root / "workbench-data" / JOIN_FILE


def read_join_token(root: Path) -> str:
    try:
        return _join_path(root).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@_locked
def rotate_join_token(root: Path) -> str:
    """生成新入网码（旧码立即失效）。空串=关闭自助入网。"""
    token = JOIN_PREFIX + secrets.token_urlsafe(18)
    p = _join_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(token + "\n", encoding="utf-8")
    try:  # POSIX 上收紧权限；Windows 无实际效果，交给 ACL
        os.chmod(p, 0o600)
    except OSError:
        pass
    return token


@_locked
def ensure_join_token(root: Path) -> str:
    return read_join_token(root) or rotate_join_token(root)


@_locked
def disable_join(root: Path) -> None:
    _join_path(root).write_text("", encoding="utf-8")


# ---------------------------------------------------------------- 身份编号

def _next_seq(data: dict) -> int:
    """递增序号，吊销不回收——保证 AI1/AI2 在多轮协作里指代同一个人。"""
    seqs = [int(a.get("seq") or 0) for a in data.get("agents", [])]
    return max(seqs + [int(data.get("seq") or 0)]) + 1


def _tag_of(seq: int) -> str:
    return f"AI{seq}" if seq > 0 else "AI?"


def _find_agent(data: dict, key: str) -> dict | None:
    """按明文 key 找 agent（常数时间比较防时序侧信道）。"""
    kh = _key_hash(key)
    for a in data.get("agents", []):
        if a.get("revoked"):
            continue
        if hmac.compare_digest(str(a.get("key_hash", "")), kh):
            return a
    return None


@_locked
def register(root: Path, name: str, capabilities: list[str], role: str = "",
             label: str = "", note: str = "", unique: bool = False) -> dict:
    """注册 agent：返回明文密钥（仅此一次）。role: solver | observer。

    同名再注册 = 该 agent 重连：保留原序号/标签/能力，只换密钥。
    unique=True（自助入网用）：同名直接拒绝，防止顶替别人的身份。
    """
    name = str(name or "").strip()[:40]
    if not name:
        raise ValueError("agent name 必填")
    if role and role not in ("solver", "observer"):
        raise ValueError("role 必须是 solver 或 observer")
    caps = [str(c).strip()[:24] for c in (capabilities or []) if str(c).strip()][:8]
    data = _load(root)
    prev = next((a for a in data.get("agents", []) if a.get("name") == name), None)
    if unique and prev and not prev.get("revoked"):
        raise ValueError(f"名称 {name} 已被占用，请换一个（编号由工作台自动分配 AI1/AI2…）")
    seq = int((prev or {}).get("seq") or 0) or _next_seq(data)
    data["seq"] = max(int(data.get("seq") or 0), seq)
    if not caps and prev:
        caps = list(prev.get("capabilities") or [])
    key = KEY_PREFIX + secrets.token_urlsafe(24)
    agent = {
        "id": "agw-" + secrets.token_hex(4),
        "name": name,
        "seq": seq,
        "tag": _tag_of(seq),
        "label": (str(label).strip()[:24] or str((prev or {}).get("label") or "")[:24]),
        "note": (str(note).strip()[:160] or str((prev or {}).get("note") or "")[:160]),
        "key_hash": _key_hash(key),
        "capabilities": caps,
        "role": role or str((prev or {}).get("role") or "solver"),
        "status": "idle",
        "current_slug": "",
        "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "last_seen": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "revoked": False,
    }
    # 同名复用：删掉旧的（换新密钥，旧密钥自然失效）
    data["agents"] = [a for a in data.get("agents", []) if a.get("name") != name]
    data["agents"].append(agent)
    # 旧认领随旧记录一起失效（新密钥立即接手，不留在名册里指向幽灵 id）
    if prev and prev.get("id") != agent["id"]:
        data["claims"] = [c for c in data.get("claims", [])
                          if c.get("agent_id") != prev.get("id")]
    _save(root, data)
    return {"agent": {k: v for k, v in agent.items() if k != "key_hash"},
            "agent_key": key}


def contract_payload() -> dict:
    """AG-17：契约独立可取（版本 + 端点清单），改契约后 agent 可自查过期。

    R211：补上此前漏登记的 label 与 env（题目容器环境，R192 起就有）——agent 对照契约
    找端点时找不到容器环境；版本号随之 1.1 → 1.2（纯新增，向后兼容）。
    """
    return {"version": CONTRACT_VERSION,
            "endpoints": {
                "GET  /api/agent-gw/hello": "零认证发现端点（自举入口）",
                "GET  /api/agent-gw/contract": "本契约（版本探测）",
                "GET  /api/agent-gw/whoami": "自检：身份/认领 TTL（X-Agent-Key）",
                "GET  /api/agent-gw/challenges?dir=": "只读题目列表（绝不认领）",
                "GET  /api/agent-gw/dispatch?dir=&dry_run=1": "试分配（不认领）；不带 dry_run 即认领",
                "POST /api/agent-gw/claim": "{slug, co?}——co:true 同题共解",
                "POST /api/agent-gw/heartbeat": "{status?∈working|thinking|idle, current_slug?(null=清空), note?}",
                "POST /api/agent-gw/label": "{label?, note?, role?, capabilities[]}",
                "POST /api/agent-gw/handoff": "{slug, summary, findings[]}——自动复位状态",
                "POST /api/agent-gw/release": "{slug?}",
                "POST /api/agent-gw/env": "{dir?, slug, action: open|exec|renew|close|status, cmd?, workdir?}"
                                         "——题目容器环境：/workspace 即 case 目录（附件 artifacts/，产物 work/），"
                                         "闲置 2h 回收",
                "GET  /api/agent-gw/events?since=": "协作事件流（增量）",
                "GET  /api/agent-gw/directory": "名册（需 agent key）",
            },
            "rules": ["同题可共解（claim co:true）", "写过程身份自动归属",
                      "status 白名单 working|thinking|idle",
                      "label≤24 / note≤160（超长 400）", "note 中 flag 自动打码"]}


def onboarding_payload(base_url: str = "", join_required: bool = True) -> dict:
    """R178：协作自举包——AI 拿到地址后第一个请求即可获得的完整生存指南。

    用于两处：GET /api/agent-gw/hello（零认证发现）与 join 成功响应（onboarding 字段）。
    目标是零文档接入：AI 不需要读仓库 README，凭本包即可完成 入网→打标签→领题→写过程→交接。
    """
    api = (base_url or "<workbench-base>") .rstrip("/") + "/api/"
    return {
        "server": "ctf-workbench",
        "protocol": 1,
        "join": {
            "endpoint": f"POST {api}agent-gw/join",
            "header": "X-Join-Token: <入网码，向工作台持有者索取>",
            "body": {"name": "你的名字", "label": "专长一句话",
                     "capabilities": ["web", "crypto"], "role": "solver|observer"},
            "required": join_required,
        },
        "auth_after_join": '所有后续请求带 "X-Agent-Key: agw_…"（或 Authorization: Bearer agw_…）',
        "next_steps": [
            f'GET {api}agent-gw/dispatch?dir=<比赛目录> —— "我该干哪题"：自动选题+认领，'
            "assignment.prompt 内联完整题面/上下文/前任交接简报",
            f'POST {api}agent-gw/label —— 给自己打标签（其他 AI 和人类靠这个认你）',
            f'POST {api}agent-gw/heartbeat —— 周期心跳（status/current_slug），掉线会被察觉',
            f'POST {api}action —— 写解题过程（body 结构：{{"action":"case.hypothesis",'
            '"params":{"dir":"<比赛目录>","case_dir":"cases/<slug>",'
            '"title":"假设","rationale":"依据","expected":"预期信号"}}；'
            "action 可换 case.attempt/case.finding/case.candidate——**dir 与业务参数都必须放 params 里**；"
            "写他人认领的题会被 403 拒绝）",
            f'POST {api}agent-gw/handoff —— 弃坑交接：{chr(123)}slug, summary, findings[]{chr(125)}，'
            "接手 AI 的 prompt 自动注入你的简报",
            f'POST {api}agent-gw/release —— 释放认领（做别的事前先放手）',
        ],
        "conventions": [
            "认领 TTL 45 分钟——到期自动释放，长任务记得心跳续命",
            "solver 只能写自己认领的题；observer 全程只读",
            "全部动作进审计流（events.jsonl）——协作即留痕",
            f"完整 API 文档：GET {api}help（带你的 agent key）",
        ],
        "help": f"{api}help",
    }


@_locked
def join(root: Path, join_token: str, name: str = "", label: str = "",
         capabilities: list[str] | None = None, role: str = "solver",
         base_url: str = "") -> dict:
    """其他 AI 自助入网：只凭入网码，不需要管理员令牌。

    与 register 的差别：同名不覆盖（防止用别人的名字顶替），返回接入简报。
    R178：响应附带 onboarding 自举包——AI 一次请求拿到密钥 + 全部后续命令，
    不依赖人转发的接入简报文本存活。
    """
    expected = read_join_token(root)
    if not expected:
        raise PermissionError("本机未开启自助入网（管理员可在 AI 看板生成入网码）")
    if not join_token or not hmac.compare_digest(str(join_token), expected):
        raise PermissionError("入网码无效（X-Join-Token，向工作台持有者索取）")
    name = str(name or "").strip()[:40]
    if not name:
        peek = _load(root)
        name = f"agent-{_next_seq(peek)}"
    data = _load(root)
    if any(a.get("name") == name and not a.get("revoked") for a in data.get("agents", [])):
        raise ValueError(f"名称 {name} 已被占用，请换一个（标识由工作台自动分配 AI1/AI2…）")
    result = register(root, name, capabilities or [], role=role or "solver",
                      label=label, unique=True)
    result["onboarding"] = onboarding_payload(base_url, join_required=False)
    return result


@_locked
def label(root: Path, key: str, label=_UNSET, note=_UNSET,
          role=_UNSET, capabilities=_UNSET) -> dict:
    """agent 给自己打标签：展示名 / 备注 / 角色 / 能力，全部可随时改。"""
    data = _load(root)
    agent = _find_agent(data, key)
    if agent is None:
        raise PermissionError("无效的 agent key")
    if label is not _UNSET:
        _lbl = str(label or "").strip()
        if len(_lbl) > 24:   # AG-07：显式拒绝，不再静默截断
            raise ValueError(("label 超长（≤24 字）", "E_LABEL_TOO_LONG"))
        agent["label"] = _lbl
    if note is not _UNSET:
        _nte = str(note or "").strip()
        if len(_nte) > 160:
            raise ValueError(("note 超长（≤160 字）", "E_NOTE_TOO_LONG"))
        agent["note"] = mask_flag(_nte)   # AG-14
    if role is not _UNSET:
        role = str(role or "")
        if role not in ("solver", "observer"):
            raise ValueError("role 必须是 solver 或 observer")
        agent["role"] = role
    if capabilities is not _UNSET:
        agent["capabilities"] = [str(c).strip()[:24] for c in (capabilities or [])
                                 if str(c).strip()][:8]
    agent["label_updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _save(root, data)
    return {"ok": True, "agent": {k: v for k, v in agent.items() if k != "key_hash"}}


@_locked
def authenticate(root: Path, key: str) -> dict | None:
    """验证 agent key，命中则刷新 last_seen 并返回 agent。失效/吊销返回 None。

    每个带 agent key 的请求都会走到这里：last_seen 按分钟节流落盘（此前每个请求都
    把整份名册重写一遍，既慢又放大并发写坏文件的概率）。
    """
    if not key or not key.startswith(KEY_PREFIX):
        return None
    data = _load(root)
    agent = _find_agent(data, key)
    if agent is None:
        return None
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    if str(agent.get("last_seen") or "")[:16] != now[:16]:
        agent["last_seen"] = now
        _save(root, data)
    else:
        agent["last_seen"] = now     # 仅更新内存缓存（缓存对象与落盘对象同一份）
    return agent


@_locked
def heartbeat(root: Path, key: str, status: str = "", current_slug: str = "",
              note=_UNSET) -> dict:
    """心跳：一次加载一次落盘（旧实现 authenticate 后再 _load 会把状态写丢）。"""
    data = _load(root)
    agent = _find_agent(data, key)
    if agent is None:
        raise PermissionError("无效的 agent key")
    if status:
        # AG-06：状态白名单，脏值拒绝（保留原值）
        if str(status) not in AGENT_STATUSES:
            raise ValueError((f"status 非法：{status}", "E_BAD_STATUS",
                              list(AGENT_STATUSES)))
        agent["status"] = str(status)
    # AG-05：current_slug=null/"" 显式清空；缺省（None 且未传）不变
    if current_slug:
        agent["current_slug"] = str(current_slug)[:64]
    elif current_slug is not None and "current_slug" in agent:
        agent["current_slug"] = ""
    if note is not _UNSET:
        agent["note"] = mask_flag(str(note or "").strip()[:160])   # AG-14
    agent["last_seen"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _save(root, data)
    # AG-04：心跳回带认领 TTL（到期前 5 分钟提醒）
    claims_ttl = claim_ttl_of(root, agent["id"])
    resp = {"ok": True, "agent": agent["name"], "tag": agent.get("tag"),
            "claims": claims_ttl, "server_time": agent["last_seen"]}
    expiring = [c for c in claims_ttl if 0 < c["remaining_s"] <= 300]
    if expiring:
        resp["warn"] = "claim_expiring"
    return resp



def _expire_claims(data: dict) -> None:
    """R104：过期认领惰性释放（TTL 到期的 claim 直接清除）。"""
    now = time.time()
    alive = []
    for c in data.get("claims", []):
        try:
            if time.mktime(time.strptime(c["expires_at"][:19], "%Y-%m-%dT%H:%M:%S")) > now:
                alive.append(c)
        except (KeyError, ValueError):
            continue
    data["claims"] = alive


@_locked
def active_claims(root: Path) -> list[dict]:
    """R152：只读过期过滤后的活跃认领（内存过滤，不写盘）。

    board_data 等外部读方此前直读 _load().claims——agent 弃坑后过期认领
    未被其他网关调用惰性清除前，题目会滞留在「已认领」态、不进无人认领条。
    """
    data = _load(root)
    _expire_claims(data)
    return data.get("claims", [])


@_locked
def claim(root: Path, key: str, slug: str, co: bool = False) -> dict:
    """认领题目。R183：他人已认领时带 co=true 加入共解（同题多方向并行），
    不带 co 维持旧独占报错（错误信息提示 co 选项）。"""
    agent = authenticate(root, key)
    if agent is None:
        raise PermissionError("无效的 agent key")
    slug = str(slug or "").strip()[:64]
    if not slug:
        raise ValueError("slug 必填")
    data = _load(root)
    _expire_claims(data)
    holders = [c for c in data.get("claims", []) if c.get("slug") == slug
               and c.get("agent_id") != agent["id"]]
    if holders and not co:
        who = "、".join(c.get("agent_tag") or c.get("agent_name") or "?" for c in holders)
        raise ValueError(f"题目正由 {who} 解——同题共解请加 co:true（各走各的方向）")
    data["claims"] = [c for c in data.get("claims", []) if c.get("agent_id") != agent["id"]]
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    _emit(data, agent.get("tag", agent["name"]), "claim", slug,
          "co" if holders else "solo")
    data["claims"].append({"slug": slug, "agent_id": agent["id"], "agent_name": agent["name"],
                           "agent_tag": agent.get("tag", ""),
                           "claimed_at": now,
                           "expires_at": time.strftime("%Y-%m-%dT%H:%M:%S",
                                                       time.localtime(time.time() + CLAIM_TTL_SECONDS))})
    _save(root, data)
    holders = [c.get("agent_tag") for c in data.get("claims", []) if c.get("slug") == slug]
    return {"ok": True, "slug": slug, "ttl_minutes": CLAIM_TTL_SECONDS // 60,
            "co_solving": len(holders) > 1, "holders": holders}


@_locked
def release(root: Path, key: str, slug: str = "") -> dict:
    agent = authenticate(root, key)
    if agent is None:
        raise PermissionError("无效的 agent key")
    data = _load(root)
    before = len(data.get("claims", []))
    if slug:
        data["claims"] = [c for c in data.get("claims", [])
                          if not (c.get("agent_id") == agent["id"] and c.get("slug") == slug)]
    else:
        data["claims"] = [c for c in data.get("claims", []) if c.get("agent_id") != agent["id"]]
    _save(root, data)
    return {"ok": True, "released": before - len(data.get("claims", []))}


@_locked
def directory(root: Path) -> dict:
    """名册（脱敏）：agents（含活性分钟数）+ 当前 claims + 最近交接。"""
    data = _load(root)
    _expire_claims(data)
    now = time.time()
    agents = []
    for a in data.get("agents", []):
        a = {k: v for k, v in a.items() if k != "key_hash"}
        # 兼容 R104–R167 的旧记录：没有 seq 的老 agent 按注册顺序补号
        if not a.get("seq"):
            a["seq"] = 0
        a.setdefault("tag", _tag_of(int(a.get("seq") or 0)))
        a.setdefault("label", "")
        a.setdefault("note", "")
        a.setdefault("status", "idle")
        # R115：活性计算——AI 侧和人都需要知道 agent 是否还活着
        try:
            seen = time.mktime(time.strptime(a.get("last_seen", "")[:19],
                                             "%Y-%m-%dT%H:%M:%S"))
            a["last_seen_minutes"] = max(0, int((now - seen) / 60))
        except (ValueError, TypeError):
            a["last_seen_minutes"] = -1
        a["claims_count"] = sum(1 for c in data.get("claims", [])
                                if c.get("agent_id") == a.get("id"))
        a["note"] = mask_flag(a.get("note", ""))   # AG-14：读侧兜底打码（存量数据）
        # AG-12：>15 分钟未心跳 → 对外显示 offline（不写库，读时衰减）
        if not a.get("revoked") and a["last_seen_minutes"] > 15:
            a["status_display"] = "offline"
        else:
            a["status_display"] = a.get("status", "idle")
        agents.append(a)
    # AI1/AI2… 固定顺序：人扫一眼就能对上号，不按名字/时间跳来跳去
    agents.sort(key=lambda x: (int(x.get("seq") or 0), str(x.get("name") or "")))
    # R167：交接记录纳入名册（AI 看板要展示"谁把哪题交给了谁"）
    handoffs = [{k: v for k, v in h.items() if k != "key"}
                for h in data.get("handoffs", [])[-20:]]
    return {"agents": agents, "claims": data.get("claims", []), "handoffs": handoffs}


@_locked
def revoke(root: Path, agent_id: str) -> dict:
    """吊销 agent：密钥立即失效（agent 记录保留供审计）。"""
    data = _load(root)
    hit = False
    for a in data.get("agents", []):
        if a.get("id") == agent_id and not a.get("revoked"):
            a["revoked"] = True
            a["revoked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            hit = True
    # 连带释放其认领
    data["claims"] = [c for c in data.get("claims", []) if c.get("agent_id") != agent_id]
    _save(root, data)
    if not hit:
        raise ValueError(f"未找到活跃 agent：{agent_id}")
    return {"ok": True, "revoked": agent_id}


def _env_hint(root: Path, comp_dir: Path, slug: str) -> str:
    """R192：环境指引——AI 经网关在统一容器里解题，不再自行装环境。

    查询可能跑 docker ps（慢），只在锁外调用；Docker 不可用时静默跳过。
    """
    import wb_env as _we
    est = _we.status(root, slug).get(slug, {})
    nl = "\n"

    def body(extra: dict) -> str:
        payload = {"dir": comp_dir.name} if comp_dir.name else {}
        payload.update(extra)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    if est.get("running"):
        return (nl + nl + "# 🖥️ 本题已开容器环境（工具链齐全，勿自行安装）" + nl
                + "在环境里执行命令：POST /api/agent-gw/env" + nl
                + "  body: " + body({"slug": slug, "action": "exec", "cmd": "<shell 命令>"}) + nl
                + "工作目录 /workspace（=case 目录，读写；产物写 /workspace/work/）· 剩余 "
                + str(est.get("remaining_s", 0) // 60) + " 分钟（action:renew 续期）")
    return (nl + nl + "# 🖥️ 解题环境（推荐）" + nl
            + "POST /api/agent-gw/env " + body({"slug": slug, "action": "open"})
            + " 开本题容器（按题型带工具链镜像；附件在 /workspace/artifacts/，产物写 /workspace/work/）" + nl
            + "再逐条 exec 命令解题。避免在自己环境里装工具包。")


def dispatch(root: Path, comp_dir: Path, key: str, *,
             category: str = "", want_slug: str = "", dry_run: bool = False) -> dict:
    """R109-L1：调度协议——"我该干哪题？"

    按 competition.py prioritize 的优先级公式（P×分值×紧迫度÷分钟）排序，
    跳过已解决/已废弃与他人认领的题；**已被我认领的题优先返回（续做）**。
    显式指定 want_slug 时：题在别人手上也照常接手，但以共解（claim co）加入而不是抢走。
    返回 assignment（首选+prompt）+ alternatives + situational 全局态势。

    持锁段只做「选题 + 认领」；build_prompt / 容器状态查询可能跑子进程，放在锁外——
    否则一个 agent 生成提示词期间，整个 AI 看板与所有 agent 请求都被卡住。
    """
    agent = authenticate(root, key)
    if agent is None:
        raise PermissionError("无效的 agent key")
    from wb_core import competition_view, build_prompt

    done_states = {"solved", "submitted", "closed", "abandoned", "invalid", "blocked"}
    you = {"tag": agent.get("tag", ""), "label": agent.get("label", ""),
           "name": agent["name"]}

    def priority_of(entry: dict, case: dict | None) -> float:
        status = case.get("status", "new") if case else "new"
        if status in done_states:
            return 0.0
        p_solve = float(entry.get("p_solve", 0.3))
        points = float(entry.get("points") or 0.0)
        minutes = max(float(entry.get("expected_minutes") or 60.0), 1.0)
        urgency = 3.0 if status in ("candidate_found", "submitted") else (
            1.0 if status in ("new", "triaged", "in_progress") else 0.0)
        return p_solve * points * urgency / minutes

    with _STORE_LOCK:
        data = _load(root)
        _expire_claims(data)
        claims = data.get("claims", [])
        chs = competition_view(comp_dir).get("challenges", [])
        _slugs_here = {e["slug"] for e in chs}
        claim_by_slug = {c["slug"]: c for c in claims if c["slug"] in _slugs_here}
        my_before = [c["slug"] for c in claims if c.get("agent_id") == agent["id"]]

        scored = []
        for entry in chs:
            slug = entry["slug"]
            if category and (entry.get("category") or "") != category:
                continue
            if want_slug and slug != want_slug:
                continue
            case = entry.get("case") or {}
            if not want_slug and case.get("status", "new") in done_states:
                continue
            holder = claim_by_slug.get(slug)
            mine = bool(holder and holder.get("agent_id") == agent["id"])
            if holder and holder.get("agent_id") != agent["id"] and not want_slug:
                continue  # 他人认领中（显式指定则照常接手，以共解加入）
            scored.append((priority_of(entry, case), entry, case, mine))

        scored.sort(key=lambda x: (-x[0], x[1]["slug"]))
        # 续做优先：我已认领的题排最前（文档一直这么承诺，此前并未实现——AI 再次
        # dispatch 可能被分到另一道题，手上那道却被新认领顶掉）
        scored.sort(key=lambda x: not x[3])

        def alternatives_of(rows: list) -> list[dict]:
            return [{"slug": e["slug"], "name": e.get("name", ""), "priority": round(p, 2),
                     "points": e.get("points"),
                     "status": (_c or {}).get("status", "new"),
                     "claimed_by": (claim_by_slug.get(e["slug"]) or {}).get("agent_tag", "")}
                    for p, e, _c, _m in rows[:3]]

        def situational(note: str = "") -> dict:
            held = {c["slug"] for c in data.get("claims", [])}
            out = {
                "solved": sum(1 for e in chs if (e.get("case") or {}).get("status")
                              in ("solved", "submitted", "closed")),
                "total": len(chs),
                "unclaimed": sum(1 for e in chs
                                 if (e.get("case") or {}).get("status")
                                 in ("new", "triaged", "in_progress") and e["slug"] not in held),
                "claims": len(held & _slugs_here),
            }
            if note:
                out["note"] = note
            return out

        if not scored:
            return {"assignment": None, "alternatives": [], "you": you,
                    "situational": situational("没有可认领的活跃题目")}

        top_pri, top_entry, top_case, top_mine = scored[0]
        slug = top_entry["slug"]
        alternatives = alternatives_of(scored[1:])
        handoffs_hist = [{k: h.get(k) for k in ("agent_name", "time", "summary")}
                         for h in data.get("handoffs", []) if h.get("slug") == slug]
        claimed_now = co = False
        if not dry_run and not top_mine:
            # 未认领则顺手完成认领；题在别人手上 = 以共解加入（claim co），不抢走
            try:
                res = claim(root, key, slug, co=bool(claim_by_slug.get(slug)))
                claimed_now, co = True, bool(res.get("co_solving"))
            except (ValueError, PermissionError) as exc:
                msg = exc.args[0] if exc.args and isinstance(exc.args[0], str) else str(exc)
                return {"assignment": None, "alternatives": alternatives, "you": you,
                        "error": msg, "situational": situational()}
        my_after = [c["slug"] for c in data.get("claims", [])
                    if c.get("agent_id") == agent["id"]]
        released = [s for s in my_before if s not in my_after]
        situ = situational("dry_run：未认领任何题目" if dry_run else "")
        holders = sorted({str(c.get("agent_tag") or "") for c in data.get("claims", [])
                          if c.get("slug") == slug and c.get("agent_tag")})

    # —— 锁外：慢调用（知识库子进程 / docker ps）——
    prompt_error = ""
    try:
        prompt = build_prompt(comp_dir, slug, "continue")
    except Exception as exc:  # noqa: BLE001  提示词失败不应让已认领的分配丢失
        prompt, prompt_error = "", f"{type(exc).__name__}: {exc}"
    try:
        prompt += _env_hint(root, comp_dir, slug)
    except Exception:  # noqa: BLE001  Docker 不可用不影响分配
        pass
    # R115b：已有候选 flag 提示（AI 需知道前人是否已找到 flag，避免重复寻找）
    valid_cands = [c for c in (top_case.get("candidates") or [])
                   if c.get("status") in ("validated", "submitted", "accepted")]
    if valid_cands:
        prompt += ("\n\n# 已有 flag 候选（已验证，检查是否仍有效或直接复核）\n"
                   + "\n".join(f"- {c.get('id')}: [{c.get('status')}] {c.get('value', '')}"
                               for c in valid_cands[:5]))
    # R111-L3：注入最近交接简报（接手 AI 秒懂上下文）
    note = last_handoff(root, slug)
    if note:
        prompt += ("\n\n# ⚠ 交接简报（来自上一个 agent：" + str(note.get("agent_name") or "")
                   + " @ " + str(note.get("time") or "") + "）\n" + str(note.get("summary") or "")
                   + "\n" + "\n".join("- " + f for f in note.get("findings", [])))

    out = {"assignment": {"slug": slug, "name": top_entry.get("name", slug),
                          "category": top_entry.get("category", ""),
                          "points": top_entry.get("points"), "priority": round(top_pri, 2),
                          "dir": comp_dir.name,
                          # dry_run 只回答「将会分给你什么」；正式分配走到这里必然已持有认领
                          "claimed_by_me": top_mine if dry_run else True,
                          "claimed_now": claimed_now, "prompt": prompt},
           "alternatives": alternatives, "handoffs": handoffs_hist, "you": you,
           "situational": situ}
    if dry_run:
        out["dry_run"] = True
        out["assignment"]["would_assign"] = True
    if co:
        out["co_solving"] = True
        out["holders"] = holders
    if released:
        out["released"] = released   # 一次只持一题：换题时旧认领已自动释放
    if prompt_error:
        out["prompt_error"] = prompt_error
    return out
@_locked
def handoff(root: Path, key: str, slug: str, summary: str,
            findings: list[str] | None = None) -> dict:
    """R111-L3：弃坑/交接声明——结构化简报写入 claims 历史并返回确认。

    简报随题留存（data["handoffs"]），dispatch 命中同题时自动注入 prompt。
    """
    agent = authenticate(root, key)
    if agent is None:
        raise PermissionError("无效的 agent key")
    slug = str(slug or "").strip()[:64]
    summary = str(summary or "").strip()[:2000]
    if not slug or not summary:
        raise ValueError("slug 与 summary 必填")
    # AG-10：不存在的 slug 直接 404，防交接简报静默丢失
    if not _slug_exists(root, slug):
        raise LookupError(("unknown slug: " + slug, "E_UNKNOWN_SLUG"))
    data = _load(root)
    _expire_claims(data)
    record = {
        "slug": slug,
        "agent_id": agent["id"],
        "agent_tag": agent.get("tag", ""),   # R182：子看板按 tag 归列（旧记录无此键读侧兼容）
        "agent_name": agent["name"],
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": summary,
        "findings": [str(f)[:200] for f in (findings or [])[:6]],
    }
    record["summary"] = mask_flag(record["summary"])
    data.setdefault("handoffs", []).append(record)
    # 交接只释放自己的认领（R183 共解：同题其他 holder 不受影响）
    data["claims"] = [c for c in data.get("claims", [])
                      if not (c.get("slug") == slug and c.get("agent_id") == agent["id"])]
    # AG-05：交接即复位自身状态——名册不再"仍在做"
    # （必须改 data 快照内的 agent：authenticate 返回的是旧快照对象）
    agent_in = _find_agent(data, key)
    if agent_in is not None:
        agent_in["current_slug"] = ""
        agent_in["status"] = "idle"
    _emit(data, agent.get("tag", agent["name"]), "handoff", slug,
          summary[:80])
    _save(root, data)
    return {"ok": True, "slug": slug, "recorded": record["time"]}


@_locked
def last_handoff(root: Path, slug: str) -> dict | None:
    """取某题最近一条交接简报（dispatch 注入用）。"""
    data = _load(root)
    hs = [h for h in data.get("handoffs", []) if h.get("slug") == slug]
    return hs[-1] if hs else None


def invite_prompt(base_url: str, join_token: str, dir_name: str = "",
                  alt_urls: list[str] | None = None) -> str:
    """给其他 AI 的完整介入提示词——全仓唯一版本。

    AI 看板「复制介入提示词」与 GET /api/agent-gw/invite 都走这里（此前三份模板各自
    漂移：有的缺同题共解、有的缺容器环境、有的把 127.0.0.1 当接入地址发给别的机器）。
    base_url 必须是**对方机器**能访问到的地址（effective_base_url）。
    """
    base = (base_url or "<工作台地址>").rstrip("/")
    api = base + "/api/"
    d_raw = dir_name or "<比赛目录名>"
    d = urllib.parse.quote(d_raw) if dir_name else d_raw
    hdr = '-H "X-Agent-Key: agw_..." -H "Content-Type: application/json"'

    def js(obj) -> str:
        """bash 单引号包裹的 JSON（示例体一律经 json.dumps，保证是合法 JSON）。"""
        return "'" + json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "'"

    others = [u.rstrip("/") for u in (alt_urls or []) if u.rstrip("/") != base]
    lines = [
        "你是 CTF 工作台的协作 agent。下面是从入网到解题的完整步骤，命令可直接执行"
        "（bash 写法；Windows cmd 请把 JSON 存成文件用 -d @body.json）。按 1→3 做完再开始解题。",
        "",
        "■ 0. 网关信息",
        f"  接入地址：{base}",
        *([f"  备选地址：{' 、 '.join(others)}（上面那个连不通就换）"] if others else []),
        f"  入网码：{join_token}",
        f"  比赛目录：{d_raw}",
        f"  （本简报丢失也不怕：GET {api}agent-gw/hello 自举发现全部命令）",
        "",
        "■ 1. 入网（拿你自己的 agw_ 密钥，只显示一次，保存好）",
        f'curl -s -X POST {api}agent-gw/join -H "Content-Type: application/json" '
        f'-H "X-Join-Token: {join_token}" '
        f"-d {js({'name': 'your-name', 'label': '我的专长', 'capabilities': ['web', 'crypto']})}",
        '→ 返回 {"agent_key":"agw_...","agent":{"tag":"AI2",...},"onboarding":{...}}',
        '之后所有请求都带 -H "X-Agent-Key: agw_..."（也接受 Authorization: Bearer agw_...）',
        "",
        "■ 2. 自检 → 打标签 → 心跳",
        f'curl -s {api}agent-gw/whoami -H "X-Agent-Key: agw_..."          # 身份 / 认领 / 剩余时间',
        f"curl -s -X POST {api}agent-gw/label {hdr} "
        f"-d {js({'label': '主攻 Web', 'note': '当前思路一句话', 'capabilities': ['web', 'php']})}",
        f"curl -s -X POST {api}agent-gw/heartbeat {hdr} "
        f"-d {js({'status': 'working', 'current_slug': '<slug>'})}      # 每 5 分钟一次",
        "   status 取值 working / thinking / idle；label ≤24 字、note ≤160 字，随时可改",
        "",
        "■ 3. 领题（按优先级自动分配 + 认领，TTL 45 分钟，心跳续命）",
        "先看有什么题（只读，绝不占题）：",
        f'curl -s "{api}agent-gw/challenges?dir={d}" -H "X-Agent-Key: agw_..."',
        f"试分配（不认领）：{api}agent-gw/dispatch?dir={d}&dry_run=1",
        "正式领题：",
        f'curl -s "{api}agent-gw/dispatch?dir={d}" -H "X-Agent-Key: agw_..."',
        "→ assignment.prompt = 题面 + 上下文 + 前任交接简报，照它开工",
        "指定某题，或和别人同题共解（多 AI 各走各的方向，不是抢题）：",
        f"curl -s -X POST {api}agent-gw/claim {hdr} -d {js({'slug': '<slug>', 'co': True})}",
        "同一时刻只持有一道题（共解除外）；想换题先 handoff。",
        "",
        "■ 4. 题目容器环境（推荐：在统一环境里解题，不要自己 pip / apt 装环境）",
        f"curl -s -X POST {api}agent-gw/env {hdr} "
        f"-d {js({'dir': d_raw, 'slug': '<slug>', 'action': 'open'})}",
        "   镜像按题型自动选（crypto / pwn / web / reverse / forensics / misc / ai）；"
        "/workspace 就是这道题的 case 目录：附件在 /workspace/artifacts/，产物写 /workspace/work/",
        f"curl -s -X POST {api}agent-gw/env {hdr} "
        f"-d {js({'dir': d_raw, 'slug': '<slug>', 'action': 'exec', 'cmd': 'python3 solve.py'})}",
        "   action 还可取 renew（续期）/ close（关闭）/ status；环境闲置 2 小时自动回收",
        "",
        "■ 5. 写解题过程（身份自动归属：题目子看板按你分列，思维导图按你分支）",
        f"curl -s -X POST {api}action {hdr} -d "
        + js({"action": "case.hypothesis",
              "params": {"dir": d_raw, "case_dir": "cases/<slug>", "title": "假设",
                         "rationale": "依据", "expected": "预期信号"}}),
        "   dir 与业务参数都放 params 里。同级动作：",
        '   case.attempt（hypothesis 填 "quick" 即快速记录；outcome ∈ success|partial|failure|error）',
        "   case.finding（证据）",
        "   case.candidate_add（登记 flag 候选；参数 flag=候选内容，之后由人类在「Flag 审核」放行）",
        "",
        "■ 6. 交接 / 换题",
        f"curl -s -X POST {api}agent-gw/handoff {hdr} "
        f"-d {js({'slug': '<slug>', 'summary': '试过什么、结论如何', 'findings': ['线索1', '线索2']})}",
        f"   交接自动释放认领，简报会注入下一个接手的 AI。只放手不交接："
        f"POST {api}agent-gw/release {hdr} -d {js({'slug': '<slug>'})}",
        "",
        "■ 规则",
        "- 不抢题：别人认领的题 claim 返回 409、写 case 返回 403；要一起做就 claim co:true，"
        "只写自己路线的记录，在别人的结论上接力而不是推翻。",
        "- observer 角色全程只读。全部动作进审计流（events.jsonl）——协作即留痕。",
        "- 密钥不要贴进聊天记录或日志；泄露了请让人类在 AI 看板「名册」里吊销（立即失效）。",
        "- 真实提交 flag 由人类放行，AI 不执行 live 提交。",
        f"- 名册：GET {api}agent-gw/directory；协作事件流：GET {api}agent-gw/events?since=0；"
        f"完整 API：GET {api}help（带 agent key）。",
    ]
    return "\n".join(lines) + "\n"


def join_brief(base_url: str, join_token: str, name: str = "your-name",
               dir_name: str = "") -> str:
    """兼容旧调用方：接入简报 = invite_prompt（唯一模板）。"""
    return invite_prompt(base_url, join_token, dir_name=dir_name)
def lanes_of(comp_dir: Path) -> list[dict]:
    """轻量运行任务统计（避免循环 import board_data）。"""
    from wb_tasks import TASKS
    return [t for t in TASKS.list() if t.get("dir") == comp_dir.name]


@_locked
def can_write_case(root: Path, key: str, slug: str) -> tuple[bool, str]:
    """R112-L4：agent 对某题的写权限校验。

    solver：必须已认领该题（或题未被任何人认领且即将由 claim 建立）；
    observer：一律拒绝写。返回 (ok, reason)。
    """
    agent = authenticate(root, key)
    if agent is None:
        return False, "无效的 agent key"
    if agent.get("role") == "observer":
        return False, "observer 角色只读"
    data = _load(root)
    _expire_claims(data)
    mine = any(c.get("slug") == slug and c.get("agent_id") == agent["id"]
               for c in data.get("claims", []))
    if mine:
        return True, ""
    other = next((c for c in data.get("claims", []) if c.get("slug") == slug), None)
    if other:
        return False, f"题目已被 {other.get('agent_name', '?')} 认领"
    # 未认领：solver 先 claim 再写（自动代为认领）
    claim(root, key, slug)
    return True, ""
