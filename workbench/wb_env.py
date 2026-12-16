#!/usr/bin/env python3
"""题目容器环境（R192）——每题一个长驻 Docker 环境，协作 AI 经网关 exec 进去解题。

模型（参考 CTF-BTFly 的 per-challenge sandbox）：
- 环境 = docker run -d 的长驻容器，挂载 case ↔ /workspace（附件进/产物出）
- AI 经 `POST /api/agent-gw/env {dir, slug, action:"exec", cmd}` 在容器里执行命令，
  输出实时返回；工具链由按题类别的 ctfbox-* 镜像提供，AI 不再自行装环境
- 生命周期：open（建）→ exec（用）→ renew（续）→ close（删）/ TTL 到期自动回收
- 注册表落盘 workbench-data/env-registry.json，服务重启可对账（孤儿容器按名清理）

Docker 调用统一走 env_builder 的前缀发现（含 `wsl --exec docker` 与路径翻译）和
引擎状态探测：此前这里写死 `docker` + 原生 Windows 路径，docker 只装在 WSL 里的
机器直接 500；Docker Desktop 没启动时报的是「镜像是否已构建」而不是「引擎没开」。
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ENV_TTL_SECONDS = 2 * 3600        # 环境默认存活 2h（比认领 45min 长，接手者续用）
EXEC_TIMEOUT = 180
EXEC_OUTPUT_MAX = 120 * 1024      # 单次返回上限 120KB
CONTAINER_PREFIX = "ctfenv-"
LABEL_KEY = "wb.root"           # 容器归属：创建它的 workbench 数据根（多实例 / 测试实例互不误删）

DOCKER_BIN = "docker"             # 非 "docker" 时视为测试注入的假 docker（完整命令前缀）

_PS_CACHE: dict = {"at": 0.0, "names": set(), "ok": False}
_PS_TTL = 5.0
_PS_LOCK = threading.Lock()


def _docker(argv: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    """跑一条 docker 命令。DOCKER_BIN 被改写 = 测试注入；否则用 env_builder 发现的前缀。"""
    import env_builder as envb
    if DOCKER_BIN != "docker":
        # DOCKER_BIN 可为带参前缀（如 '"python" fake_docker.py'），便于测试注入
        import shlex
        prefix = shlex.split(DOCKER_BIN, posix=False) if " " in DOCKER_BIN else [DOCKER_BIN]
        prefix = [str(x).strip('"') for x in prefix]   # Windows：剥引号
    else:
        prefix = envb.docker_prefix()
        if not prefix:
            raise RuntimeError("未找到 docker 命令：请安装 Docker Desktop 或把 docker 加入 PATH")
    return subprocess.run([*prefix, *argv], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def engine_state() -> dict:
    """Docker 引擎状态：{"ok", "state", "detail", "hint"}。短缓存，页面轮询不堆线程。"""
    if DOCKER_BIN != "docker":                 # 测试注入：假 docker 能跑就算可用
        try:
            r = _docker(["version", "--format", "1"], timeout=8)
            ok = r.returncode == 0
            return {"ok": ok, "state": "up" if ok else "down",
                    "detail": "" if ok else (r.stderr or "").strip()[:200], "hint": ""}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "state": "down", "detail": repr(exc)[:200], "hint": ""}
    import env_builder as envb
    st = envb.docker_engine_state()
    return {"ok": bool(st.get("ok")), "state": st.get("state", "down"),
            "detail": st.get("detail", ""), "hint": st.get("hint", "")}


def _docker_down() -> dict:
    """引擎没在运行时的统一应答（可用时返回空 dict）。"""
    st = engine_state()
    if st["ok"]:
        return {}
    return {"ok": False, "code": "E_DOCKER_DOWN",
            "error": "Docker 引擎没有在运行",
            "detail": st.get("detail", ""),
            "hint": st.get("hint") or "先启动 Docker Desktop（等托盘图标变绿）再开环境；"
                                       "若 docker 只装在 WSL 里：wsl -d docker-desktop"}


def _registry_path(root: Path) -> Path:
    return root / "workbench-data" / "env-registry.json"


def _load(root: Path) -> dict:
    try:
        return json.loads(_registry_path(root).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"envs": {}}


def _save(root: Path, data: dict) -> None:
    p = _registry_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)   # 原子替换：写到一半被读到不会得到坏 JSON


def root_label(root: Path) -> str:
    """数据根 → 稳定短标识，写进容器标签。路径统一小写：Windows 下大小写不同的同一目录算同一个。"""
    return hashlib.sha1(str(Path(root).resolve()).lower().encode("utf-8")).hexdigest()[:12]


def container_name(slug: str) -> str:
    """容器名只接受 [A-Za-z0-9][A-Za-z0-9_.-]：ASCII slug 原样沿用，含其他字符时
    去掉非法字符并追加稳定短哈希（旧数据里的中文 slug 也能开环境）。"""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "", slug).strip("._-")[:40]
    if safe == slug:
        return f"{CONTAINER_PREFIX}{slug}"[:60]
    digest = hashlib.sha1(slug.encode("utf-8")).hexdigest()[:8]
    return f"{CONTAINER_PREFIX}{(safe or 'ch')[:40]}-{digest}"


def _running_containers() -> tuple[set[str], bool]:
    """docker ps 的容器名集合（5s 缓存）；返回 (names, docker_ok)。

    引擎没在运行时不再去跑 docker ps（总览每次渲染都会来问一次状态，
    Docker Desktop 没开时每次白等一个报错返回）。
    """
    with _PS_LOCK:
        if time.time() - _PS_CACHE["at"] < _PS_TTL:
            return set(_PS_CACHE["names"]), _PS_CACHE["ok"]
    names: set[str] = set()
    ok = False
    if engine_state()["ok"]:
        try:
            r = _docker(["ps", "--format", "{{.Names}}"], timeout=15)
            ok = r.returncode == 0
            names = {ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()}
        except Exception:  # noqa: BLE001  超时 / 引擎没起：按「都不在运行」处理
            ok = False
    with _PS_LOCK:
        _PS_CACHE.update(at=time.time(), names=names, ok=ok)
    return set(names), ok


def invalidate_ps_cache() -> None:
    with _PS_LOCK:
        _PS_CACHE["at"] = 0.0


def status(root: Path, slug: str = "") -> dict:
    """环境状态（slug 空返回全部）。容器实际存在性以 docker ps 为准（防注册表漂移）。"""
    data = _load(root)
    envs = data.get("envs", {})
    if slug and slug not in envs:
        return {}
    alive, _ = _running_containers()
    now = time.time()
    out = {}
    for s, e in envs.items():
        if slug and s != slug:
            continue
        exp = float(e.get("expires_ts", 0))
        out[s] = {
            "container": e.get("container"),
            "image": e.get("image"),
            "running": e.get("container") in alive,
            "started_at": e.get("started_at"),
            "remaining_s": max(0, int(exp - now)) if e.get("container") in alive else 0,
            "last_cmd": e.get("last_cmd", ""),
            "last_cmd_at": e.get("last_cmd_at", ""),
            "case_dir": e.get("case_dir", ""),
            "category": e.get("category", ""),
        }
    return out


def _pick_image(comp_dir: Path, slug: str, category: str, cfg: dict) -> tuple[str, str, str]:
    """选镜像：case 显式 → 题目层构建产物 → spec 钉的 base → 比赛层 → 题型层 → 兜底。

    返回 (image, source, explicit_missing)。
    """
    import env_builder as envb
    try:
        pick = envb.resolve_image(comp_dir, slug, category,
                                  default_image=cfg.get("image", "ctfbox-misc:0.1.0"),
                                  category_images=cfg.get("images") or None)
        if pick.get("ok"):
            image = str(pick.get("image") or "")
        else:
            # 没有任何候选镜像存在：取优先级最高的那个（题型层），好给出「去构建它」的提示；
            # resolve_image 在这种情况下 image 字段落的是最后的兜底镜像，不是想要的那个
            image = str(pick.get("preferred") or pick.get("image") or "")
        return (image or str(cfg.get("image") or "ctfbox-misc:0.1.0"),
                str(pick.get("source") or ""), str(pick.get("explicit_missing") or ""))
    except Exception:  # noqa: BLE001  spec 坏了不该挡住开环境：退回题型镜像
        return (str((cfg.get("images") or {}).get(str(category or "").lower())
                    or cfg.get("image", "ctfbox-misc:0.1.0")), "category", "")


def open_env(root: Path, comp_dir: Path, case_dir: Path, slug: str,
             category: str, network: str = "") -> dict:
    """开环境（幂等：同题已有活容器直接续期返回）。"""
    down = _docker_down()
    if down:
        return down
    try:
        # 提示词让 AI 把产物写进 /workspace/work/（= case/work/，随挂载落回本机）。
        # 目录要先建好：真引擎实测时它并不存在，AI 第一次写文件就是 Directory nonexistent。
        # 放在复用已有容器之前：续用的环境同样需要它（挂载的是同一个 case 目录）
        (case_dir / "work").mkdir(exist_ok=True)
    except OSError:
        pass
    data = _load(root)
    env = data["envs"].get(slug)
    if env:
        st = status(root, slug).get(slug, {})
        if st.get("running"):
            env["expires_ts"] = time.time() + ENV_TTL_SECONDS
            data["envs"][slug] = env
            _save(root, data)
            return {"ok": True, "slug": slug, "container": env["container"],
                    "renewed": True, "expires_ts": env["expires_ts"]}
        close(root, slug)   # 注册表残留但容器已死 → 清掉重建
        data = _load(root)

    import env_builder as envb
    import wb_sandbox
    cfg = wb_sandbox.sandbox_config()
    image, source, explicit_missing = _pick_image(comp_dir, slug, category, cfg)
    if explicit_missing:
        return {"ok": False, "code": "E_IMAGE_MISSING",
                "error": f"case 指定的镜像不存在：{image}",
                "hint": "先构建该镜像（环境页「构建」），或改掉 case.json 里的 env.image"}
    # 本地没有该镜像就直接说清楚——否则 docker run 会去 Docker Hub 拉一个不存在的名字，
    # 等半天网络超时后报一句难懂的 pull access denied
    if DOCKER_BIN == "docker" and not envb.docker_image_exists(image):
        kind = "标准题型镜像" if source == "category" else "镜像"
        return {"ok": False, "code": "E_IMAGE_MISSING",
                "error": f"{kind} {image} 还没有构建",
                "hint": "到「环境」页的标准环境里构建，或手动："
                        "docker build -t " + image + " solve-ai-ctf/workbench/docker/"
                        + (str(category or "misc").lower() if source == "category" else "<目录>")}
    net = network or cfg.get("network", "none")
    container = container_name(slug)
    workbench_dir = Path(__file__).resolve().parent
    caps = ["--cap-drop", "ALL"]
    if str(category or "").lower() == "pwn":
        caps += ["--cap-add", "SYS_PTRACE"]   # 容器内 gdb 调试需要（与沙箱任务策略一致）
    argv = ["run", "-d", "--name", container,
            "--label", f"{LABEL_KEY}={root_label(root)}",   # 归属标记：孤儿对账据此判断「是不是我的」
            *caps,
            "--security-opt", "no-new-privileges",
            "--memory", cfg.get("memory", "2g"), "--cpus", str(cfg.get("cpus", "2")),
            "--pids-limit", str(cfg.get("pids", 256)),
            "--network", net,
            "-v", f"{envb.docker_path(case_dir)}:/workspace",
            "-v", f"{envb.docker_path(workbench_dir)}:/solver:ro",
            *envb.constraint_mount_args(),   # 约束层盖在 case 挂载之上（镜像里烤的那份被遮住了）
            "-w", "/workspace", image, "sleep", "infinity"]
    try:
        r = _docker(argv, timeout=120)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "E_DOCKER_TIMEOUT",
                "error": "docker run 120 秒无响应（镜像首次拉取或引擎卡住）",
                "hint": f"镜像 {image}；网络受限时可先手动 docker pull"}
    except (RuntimeError, OSError) as exc:
        return {"ok": False, "code": "E_DOCKER_DOWN", "error": str(exc)}
    if r.returncode != 0:
        return {"ok": False,
                "error": f"docker run 失败：{(r.stderr or r.stdout).strip()[-300:]}",
                "hint": f"镜像 {image} 是否已构建？构建方法见 workbench/docker/README.md"}
    now = time.time()
    data["envs"][slug] = {
        "container": container, "image": image, "image_source": source,
        "category": category, "network": net,
        "comp": comp_dir.name, "case_dir": str(case_dir),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "expires_ts": now + ENV_TTL_SECONDS,
    }
    _save(root, data)
    invalidate_ps_cache()
    return {"ok": True, "slug": slug, "container": container, "image": image,
            "workspace": "/workspace", "expires_ts": now + ENV_TTL_SECONDS,
            "hint": "/workspace 就是本题的 case 目录：附件在 /workspace/artifacts/，解题脚本与产物写 "
                   "/workspace/work/，会直接落回本机"}


def exec_cmd(root: Path, slug: str, cmd: str, workdir: str = "/workspace") -> dict:
    """在题目环境里执行命令（输出带回；超时/上限保护）。"""
    if not str(cmd or "").strip():
        return {"ok": False, "error": "cmd 必填"}
    env = _load(root)["envs"].get(slug)
    if not env or not status(root, slug).get(slug, {}).get("running"):
        return {"ok": False, "error": "环境未开启（先 action:open）", "code": "E_ENV_NOT_OPEN"}
    try:
        r = _docker(["exec", "-w", workdir, env["container"], "sh", "-lc", cmd],
                    timeout=EXEC_TIMEOUT)
    except subprocess.TimeoutExpired:
        # 超时只结束了 docker 客户端，容器里的进程可能还在跑——必要时 close 重开
        return {"ok": False, "code": "E_EXEC_TIMEOUT",
                "error": f"命令超过 {EXEC_TIMEOUT}s 未结束，已停止等待",
                "hint": "长任务请放后台（nohup … &）后分次查看输出，或 close 后重开环境"}
    except (RuntimeError, OSError) as exc:
        return {"ok": False, "code": "E_DOCKER_DOWN", "error": str(exc)}
    data = _load(root)
    if slug in data["envs"]:
        data["envs"][slug]["last_cmd"] = str(cmd)[:120]
        data["envs"][slug]["last_cmd_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        # 滑动 TTL：有人在用就一直续，闲置满 TTL 才回收（此前是绝对时限，
        # 连续解题超过 2 小时的环境会被看门狗中途杀掉）
        data["envs"][slug]["expires_ts"] = time.time() + ENV_TTL_SECONDS
        _save(root, data)
    out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    return {"ok": r.returncode == 0, "exit": r.returncode,
            "output": out[-EXEC_OUTPUT_MAX:]}


def renew(root: Path, slug: str, seconds: int = ENV_TTL_SECONDS) -> dict:
    data = _load(root)
    if slug not in data["envs"]:
        return {"ok": False, "error": "环境不存在"}
    data["envs"][slug]["expires_ts"] = time.time() + max(300, min(seconds, 12 * 3600))
    _save(root, data)
    return {"ok": True, "expires_ts": data["envs"][slug]["expires_ts"]}


def close(root: Path, slug: str) -> dict:
    data = _load(root)
    env = data["envs"].pop(slug, None)
    _save(root, data)
    if not env:
        return {"ok": True, "closed": 0}
    try:
        _docker(["rm", "-f", env["container"]], timeout=30)
    except Exception:  # noqa: BLE001
        pass
    invalidate_ps_cache()
    return {"ok": True, "closed": 1}


def _parse_created_at(text: str) -> float:
    """docker ps 的 CreatedAt（如 `2026-11-22 10:00:00.123 +0800 CST`）→ 时间戳；认不出返回 0。"""
    m = re.match(r"\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?\s*([+-]\d{4})", text or "")
    if not m:
        return 0.0
    try:
        from datetime import datetime
        return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S %z").timestamp()
    except ValueError:
        return 0.0


def _orphan_containers(registered: set[str], root: Path) -> list[str]:
    """带 ctfenv- 前缀、却不在注册表里的容器里，可以安全删掉的那些。

    注册表丢失、数据目录迁移、旧版本遗留都会留下这种容器（实测本机躺着一个三周前
    退出的 ctfenv-*）。但「不在我的注册表里」不等于「没主」：同一台引擎上可能有另一个
    工作台实例的活环境（回归套件起的临时服务注册表就是空的）。所以：
      - 已退出 / 已死的 → 谁的都删（退出即不再使用，属主重建即可）
      - 还在跑的 → 只有容器标签写着本数据根、且存活超过最长 TTL 才删
    刚 docker run 完、还没来得及登记的新环境不会误伤（标签是自己的但太年轻）。
    """
    try:
        r = _docker(["ps", "-a", "--filter", f"name={CONTAINER_PREFIX}",
                     "--format", '{{.Names}}\t{{.State}}\t{{.CreatedAt}}\t{{.Label "' + LABEL_KEY + '"}}'],
                    timeout=20)
    except Exception:  # noqa: BLE001  引擎刚关 / 超时：这一轮不动
        return []
    if r.returncode != 0:
        return []
    mine = root_label(root)
    out = []
    for ln in (r.stdout or "").splitlines():
        parts = ln.split("\t")
        name = parts[0].strip()
        if len(parts) < 3 or not name.startswith(CONTAINER_PREFIX) or name in registered:
            continue
        state = parts[1].strip().lower()
        created = _parse_created_at(parts[2])
        owner = parts[3].strip() if len(parts) > 3 else ""
        if state in ("exited", "dead"):
            out.append(name)
        elif (owner == mine and state not in ("created", "paused") and created
              and time.time() - created > ENV_TTL_SECONDS + 600):
            out.append(name)
    return out


_SWEEP = {"at": 0.0}       # 孤儿对账最多每 10 分钟跑一次：不急，没必要每 30 秒多敲一次 docker


def reap_expired(root: Path) -> list[str]:
    """TTL 回收（watchdog 周期调用）+ 孤儿容器对账。返回被回收的 slug。"""
    data = _load(root)
    now = time.time()
    dead = [s for s, e in data.get("envs", {}).items()
            if float(e.get("expires_ts", 0)) < now]
    for s in dead:
        close(root, s)
    if now - _SWEEP["at"] < 600:
        return dead
    _SWEEP["at"] = now
    orphans = _orphan_containers({str(e.get("container") or "") for e in data.get("envs", {}).values()}, root)
    for name in orphans:
        try:
            _docker(["rm", "-f", name], timeout=30)
        except Exception:  # noqa: BLE001
            continue
        print(f"[env] 清理孤儿容器 {name}（不在注册表里）", file=sys.stderr)
    if orphans:
        invalidate_ps_cache()
    return dead
