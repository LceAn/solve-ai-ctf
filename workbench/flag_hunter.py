#!/usr/bin/env python3
"""Flag 猎手 —— 内建的专职 Flag 求解代理（确定性，无 LLM 依赖）。

自主流程：扫描全部 case → 对照 flag 正则自主校验 → 高置信候选自动 validated
→ （可选）自动提交：dry-run 通过即 --live，受每轮限额与 submitter 限速/去重保护。
   猎手自己验证但还没提成的候选（上一轮超出上限/被限速）下一轮继续提；
   人工或求解代理验证过的不自动提，仍由人在页面上逐枚放行。

用法：
    python flag_hunter.py <comp_dir> [--autosubmit-config cfg.json] [--max-live 3] [--no-autosubmit]

自动提交默认开启（抢一血设计）；只扫描校验、不提交，加 --no-autosubmit。
输出以 HUNTER DONE validated=N live=M 收尾（N=本轮新验证，M=本轮实提），供任务系统/前端判别。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
DEFAULT_PATTERN = re.compile(r"(?:flag|hkcert|ctf|DASCTF)\{[^}\n]{4,120}\}")
DENYLIST = ("flag{test", "flag{xxx", "flag{fake", "flag{example", "flag{flag",
            "flag{xxx}", "flag{this", "flag{your")


RATE_WAIT_RE = re.compile(r"rate limit: wait ([0-9.]+)s")
MAX_RATE_WAIT = 60.0     # 限速等待上限（秒）：要等更久的留待下轮，不在一轮里干等
HUNTER_NOTE = "flag-agent:"   # 猎手验证候选时写进 validation 备注的前缀（ hunter_validated 据此识别）


def log(msg: str) -> None:
    """Write progress even when Windows stdout uses a narrow code page."""
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        line = (msg + "\n").encode(encoding)
    except (LookupError, UnicodeEncodeError):
        encoding = "utf-8"
        line = (msg + "\n").encode("utf-8", errors="replace")
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        buffer.write(line)
        buffer.flush()
    else:
        stream.write(line.decode(encoding, errors="replace"))
        stream.flush()


def run(argv: list) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *[str(a) for a in argv]],
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)


def load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def dry_run(comp: Path, slug: str, cid: str, val: str):
    return run([SCRIPTS / "submitter.py", "submit", comp,
                "--challenge", slug, "--flag", val, "--candidate", cid])


def rate_limit_wait(proc) -> float | None:
    """dry-run 仅因「距上次实提间隔不够」被拒时，返回还需等的秒数；其它失败返回 None。"""
    m = RATE_WAIT_RE.search(f"{proc.stderr or ''}\n{proc.stdout or ''}")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _tail(proc) -> str:
    """子进程的报错原文：submitter 的拒绝理由都在 stderr，stdout 非空也不该盖住它。"""
    return ((proc.stderr or "").strip() or (proc.stdout or "").strip())


def hunter_validated(cand: dict) -> bool:
    """这条候选的「可提交」是不是猎手自己给的（最近一条验证记录的备注以 HUNTER_NOTE 开头）。"""
    notes = [str(v.get("note") or "") for v in cand.get("validation") or []
             if isinstance(v, dict) and v.get("status") == "validated"]
    return bool(notes) and notes[-1].startswith(HUNTER_NOTE)


def collect_cases(comp: Path) -> list[tuple[Path, dict]]:
    cases = []
    cases_dir = comp / "cases"
    if cases_dir.is_dir():
        for d in sorted(cases_dir.iterdir()):
            cj = d / "case.json"
            if cj.exists():
                cases.append((d, load(cj, {})))
    return cases


def hunt_round(comp: Path, auto: bool, max_live: int) -> tuple[int, int]:
    """R31：单轮 扫描→校验→提交。每轮重新收集 case/读取配置（新题自动进入）。"""
    # 1) 全量扫描：每个 case 目录内的脚本/日志/文本都可能藏着 flag
    cases = collect_cases(comp)
    log(f"[flag-agent] 发现 {len(cases)} 个 case，开始自主扫描…")
    for d, _ in cases:
        r = run([SCRIPTS / "case_manager.py", "scan-flags", d, d, "--store"])
        if r.returncode != 0:
            log(f"[flag-agent]   scan {d.name}: 无新增")

    # 2) 自主校验：对照题目 flag 正则（无正则时用默认格式 + 黑名单去误报）
    #    R14：按置信分层——命中题目专属正则的候选优先提交（rank=2 > 默认格式 rank=1）；
    #    整场已有 accepted/submitted 候选的 case 直接跳过，省限额。
    #    R212：全部扫完再校验、只做一遍。此前这段缩在扫描循环里，每扫一题就把提交名单
    #    重置一次——除最后一题外，新验证的候选全被丢掉。
    comp_cfg = load(comp / "competition.json", {})
    comp_patterns = {c.get("slug"): c.get("flag_pattern") or [] for c in comp_cfg.get("challenges", [])}
    pool = []      # 待提交名单：(置信 rank, slug, candidate_id, value)，均为 validated 状态
    fresh = 0      # 本轮新验证的候选数
    for d, _ in cases:
        case = load(d / "case.json", {})
        slug = d.name
        if any(c.get("status") in ("submitted", "accepted") for c in case.get("candidates", [])):
            log(f"[flag-agent]   跳过整场 {slug}：已有已提交/接受的候选")
            continue
        patterns = case.get("challenge", {}).get("flag_patterns") or comp_patterns.get(slug) or []
        for cand in case.get("candidates", []):
            val = str(cand.get("value", ""))
            if cand.get("status") == "validated":
                # R212：此前已验证但还没提成的（上一轮受每轮上限/限速所限）照常进名单——
                # 否则「留待下轮」是空话。
                # R213：只接续猎手自己验证过的。人工 / 求解代理点过「校验通过」不等于同意
                # 自动实提（上届比赛留下的旧候选更不该在下一次扫描时被翻出来提交）
                if hunter_validated(cand):
                    pool.append((2, slug, cand.get("id", ""), val))
                continue
            if cand.get("status") != "unverified":
                continue
            low = val.lower()
            if any(x in low for x in DENYLIST):
                log(f"[flag-agent]   跳过 {slug}/{cand.get('id')}：命中误报黑名单")
                continue
            rank = 1
            if patterns:
                ok = any(re.fullmatch(str(p), val) for p in patterns if p)
                rank = 2
                why = "匹配题目 flag 正则" if ok else "不匹配题目 flag 正则"
            else:
                ok = bool(DEFAULT_PATTERN.fullmatch(val)) and len(val) <= 120
                why = "默认格式校验通过" if ok else "默认格式不符"
            if not ok:
                log(f"[flag-agent]   跳过 {slug}/{cand.get('id')}：{why}")
                continue
            r = run([SCRIPTS / "case_manager.py", "candidate", d, cand["id"],
                     "validated", "--note", f"{HUNTER_NOTE} {why}"])
            if r.returncode == 0:
                log(f"[flag-agent] ✓ {slug}/{cand['id']} validated：{val}（{why}）")
                pool.append((rank, slug, cand["id"], val))
                fresh += 1
            else:
                log(f"[flag-agent]   状态推进失败 {slug}/{cand['id']}：{(r.stderr or r.stdout).strip()[-120]}")

    # 3) 自动提交：默认开启（抢一血设计，与 /api/autosubmit 默认一致，由 max_live 限流）；
    #    每个候选先跑一次 dry-run，通过才 --live，即"dry-run 通过即 live"。
    #    R212：名单每项是 (rank, slug, id, value) 四元组，此前按三个拆包——只要有候选
    #    通过校验，提交阶段必抛 ValueError，自动提交从来没真正发出过。
    #    R212：按置信从高到低（R14 的分层此前只打分没排序），同分保持发现顺序。
    pool.sort(key=lambda item: -item[0])
    live = 0
    if auto and pool:
        log(f"[flag-agent] 进入自动提交阶段（dry-run 通过才 --live）：{len(pool)} 枚待提交")
        for _rank, slug, cid, val in pool:
            if live >= max_live:
                log(f"[flag-agent] 已达本轮上限 {max_live}，其余候选留待下轮")
                break
            dry = dry_run(comp, slug, cid, val)
            wait = rate_limit_wait(dry)
            if wait is not None and wait <= MAX_RATE_WAIT:
                # 平台限速（比赛默认：两次实提间隔 2 秒）——干等一回再试。
                # 不等的话每轮实际只能提一枚，其余全靠用户再点一次
                log(f"[flag-agent]   平台限速：等 {wait:.1f}s 再提 {slug}/{cid}")
                time.sleep(wait + 0.3)
                dry = dry_run(comp, slug, cid, val)
            if dry.returncode != 0:
                log(f"[flag-agent]   dry-run 未通过 {slug}/{cid}：{_tail(dry)[-140:]}")
                continue
            r = run([SCRIPTS / "submitter.py", "submit", comp, "--challenge", slug,
                     "--flag", val, "--candidate", cid, "--live", "--update-case"])
            if r.returncode == 0:
                live += 1
                log(f"[flag-agent] 🚀 已提交 {slug}：{val}")
            else:
                log(f"[flag-agent]   提交失败 {slug}：{_tail(r)[-140:]}")
    elif auto:
        log("[flag-agent] 自动提交已开启，但本轮没有可提交的候选")

    log(f"[flag-agent] 本轮结束：新验证 {fresh}，待提交 {len(pool)}，实提 {live}")
    print(f"HUNTER ROUND validated={fresh} live={live}", flush=True)
    return live, fresh


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("comp_dir", type=Path)
    ap.add_argument("--autosubmit-config", type=Path, dest="autosubmit_config",
                    help="JSON：{enabled, max_live}，或工作台 autosubmit.json 那种按比赛目录名"
                         "分键的 {比赛目录名: {enabled, max_live}}；不带本参数 = 默认开启")
    switch = ap.add_mutually_exclusive_group()
    switch.add_argument("--autosubmit", dest="autosubmit", action="store_true", default=None,
                        help="强制开启自动提交（优先于 --autosubmit-config）")
    switch.add_argument("--no-autosubmit", dest="autosubmit", action="store_false",
                        help="只扫描校验、不提交（优先于 --autosubmit-config）")
    ap.add_argument("--max-live", type=int, default=3, help="每轮最多实提几枚（默认 3）")
    ap.add_argument("--loop", type=int, default=0, metavar="MIN",
                    help="R31：轮询模式——每 MIN 分钟一轮持续监控（0=单轮）")
    ap.add_argument("--rounds", type=int, default=0, help="轮询模式最大轮数（0=不限，Ctrl+C 停止）")
    args = ap.parse_args()

    comp = args.comp_dir.resolve()
    raw = load(args.autosubmit_config, {}) if args.autosubmit_config else {}
    # R212：工作台的 autosubmit.json 按比赛目录名分键，这里此前只认顶层 {enabled}，
    # 页面上关掉的开关传过来被当成「没配置」→ 猎手仍按默认开启实提。
    cfg = raw.get(comp.name) if isinstance(raw, dict) and isinstance(raw.get(comp.name), dict) else raw
    cfg = cfg if isinstance(cfg, dict) else {}
    auto = args.autosubmit if args.autosubmit is not None else bool(cfg.get("enabled", True))
    try:
        max_live = max(1, int(cfg.get("max_live", args.max_live)))
    except (TypeError, ValueError):
        max_live = max(1, args.max_live)
    log(f"[flag-agent] 目标比赛：{comp.name} · 自动提交：{'开（每轮上限 %d）' % max_live if auto else '关'}"
        + (f" · 轮询 {args.loop} 分钟" if args.loop else ""))

    round_no = 0
    while True:
        round_no += 1
        if args.loop:
            log(f"[flag-agent] ── 第 {round_no} 轮 ──")
        try:
            live, validated = hunt_round(comp, auto, max_live)
        except Exception as exc:  # noqa: BLE001  # 轮询模式下单轮异常不应终止常驻监控
            log(f"[flag-agent] 本轮异常 {type(exc).__name__}：{exc}")
            live = validated = 0
        print(f"HUNTER DONE validated={validated} live={live} round={round_no}", flush=True)
        if not args.loop:
            return 0
        if args.rounds and round_no >= args.rounds:
            log(f"[flag-agent] 已达 --rounds {args.rounds}，退出")
            return 0
        time.sleep(max(1, args.loop) * 60)


if __name__ == "__main__":
    raise SystemExit(main())
