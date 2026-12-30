#!/usr/bin/env python3
"""Dedicated flag submitter with dry-run default, deduplication, rate limits, and response parsing.

Configured entirely through the competition's competition.json platform section. Secrets come
from environment variables, never from config files or command lines. All submissions append
to submissions.jsonl as the durable history.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
WORKBENCH_DIR = HERE.parent / "workbench"
if str(WORKBENCH_DIR) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_DIR))

import ctf_session

SUBMISSIONS_FILE = "submissions.jsonl"
RETRYABLE_DEFAULT = {429, 500, 502, 503}
MAX_FLAG_LENGTH = 1024
# 这些结局说明请求没有被平台正常受理，不构成"已提交"：
# retryable=429/5xx 被限流或上游故障；error=网络中断/HTTP 0，响应丢失。
# 若把这类记录也当成"已提交"，一次网络抖动就会把该 flag 永久锁死（现场无法自救）。
NON_BLOCKING_OUTCOMES = {"retryable", "error"}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def timestamp_now() -> float:
    return datetime.now(timezone.utc).timestamp()


def load_comp(comp_dir: Path) -> dict[str, Any]:
    path = comp_dir / "competition.json"
    if not path.exists():
        raise FileNotFoundError(f"competition file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def find_entry(data: dict[str, Any], challenge_ref: str) -> dict[str, Any]:
    for entry in data.get("challenges", []):
        if entry["slug"] == challenge_ref or entry.get("name") == challenge_ref:
            return entry
    raise KeyError(f"challenge not registered in competition.json: {challenge_ref}")


def read_case(comp_dir: Path, slug: str) -> dict[str, Any] | None:
    path = comp_dir / "cases" / slug / "case.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def read_submissions(comp_dir: Path) -> list[dict[str, Any]]:
    path = comp_dir / SUBMISSIONS_FILE
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def append_submission(comp_dir: Path, record: dict[str, Any]) -> None:
    with (comp_dir / SUBMISSIONS_FILE).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _post_submit_hooks(comp_dir: Path, record: dict[str, Any]) -> None:
    """提交后增量更新排行榜+成就缓存（派生层，失败不影响 submitter 主流程）。

    G2.3：调用 leaderboard.py on-submission + achievements.py check。
    设计为 best-effort：子进程失败只记 stderr，不抛异常，保持 submitter.py 原有
    退出码语义（live accepted 返回 0，rejected 返回 1）。
    """
    try:
        comp_name = comp_dir.name
        db_path = comp_dir.parent.parent / "workbench-data" / "leaderboard.db"
        if not db_path.exists():
            return  # 派生缓存未启用，跳过
        record_json = json.dumps(record, ensure_ascii=False)
        subprocess.run(
            [sys.executable, str(HERE / "leaderboard.py"), "on-submission", str(db_path),
             "--competition", comp_name, "--record", record_json,
             "--comp-dir", str(comp_dir)],
            capture_output=True, text=True, timeout=10,
        )
        subprocess.run(
            [sys.executable, str(HERE / "achievements.py"), "check", str(db_path),
             "--competition", comp_name, "--comp-dir", str(comp_dir)],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:  # noqa: BLE001
        pass  # 派生缓存失败不影响 submitter 主流程


def parse_rate_limit(raw: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for pair in raw.split(","):
        key, _, value = pair.partition("=")
        if key.strip() and value.strip():
            values[key.strip()] = float(value.strip())
    return values


def rate_limit_status(records: list[dict[str, Any]], limits: dict[str, float], now: float) -> dict[str, Any]:
    live = [r for r in records if not r.get("dry_run", True)]
    min_interval = limits.get("min_interval_seconds", 0.0)
    window = limits.get("window_seconds", 300.0)
    max_per_window = limits.get("max_per_window", 20.0)
    last_time = max((r.get("epoch") or 0.0 for r in live), default=0.0)
    windowed = [r for r in live if (r.get("epoch") or 0.0) > now - window]
    status = {
        "live_total": len(live),
        "live_in_window": len(windowed),
        "min_interval_seconds": min_interval,
        "max_per_window": max_per_window,
        "window_seconds": window,
        "wait_seconds": max(0.0, min_interval - (now - last_time)) if last_time else 0.0,
        "window_exhausted": len(windowed) >= max_per_window,
    }
    return status


def resolve_token(platform: dict[str, Any]) -> str:
    auth = platform.get("auth", {})
    env_name = auth.get("value_env") or "CTF_TOKEN"
    token = os.environ.get(env_name, "")
    if not token and auth.get("value"):
        token = str(auth["value"])
    return token


def resolve_live_opener(platform: dict[str, Any], token: str):
    """Build an authenticated session transport when the platform uses form login."""
    login_cfg = platform.get("login") or {}
    if not login_cfg.get("path"):
        if platform.get("auth") and not token:
            raise ValueError("live submission requires authentication token")
        return None
    credentials_env = login_cfg.get("credentials_env") or "CTF_CREDENTIALS_JSON"
    if os.environ.get(credentials_env):
        base = str(platform.get("base_url") or "").rstrip("/")
        if not base:
            raise ValueError("platform.base_url is required for form login")
        opener = ctf_session.build_opener()
        ctf_session.login(opener, base, login_cfg)
        return opener
    if token:
        return None
    raise ValueError(
        f"live submission requires {credentials_env} for form login or an authentication token"
    )


def build_request(data: dict[str, Any], entry: dict[str, Any], flag: str, token: str) -> dict[str, Any]:
    platform = data.get("platform", {})
    submit = platform.get("submit", {})
    base = platform.get("base_url", "").rstrip("/")
    path = submit.get("path", "")
    competition_id = data.get("competition_id", "")
    challenge_id = entry.get("platform_id", "")
    if not challenge_id:
        raise ValueError(f"challenge {entry['slug']} has no platform_id")
    method = submit.get("method", "POST").upper()
    content_type = submit.get("content_type", "application/x-www-form-urlencoded")
    template = submit.get("body_template", "")
    if not template:
        template = submit.get("json_body_template", "")
    substitutions = {
        "competition_id": competition_id, "challenge_id": challenge_id, "flag": flag,
        "ctfThemeId": challenge_id, "userAnswer": flag,
    }
    for placeholder, value in substitutions.items():
        path = path.replace("{" + placeholder + "}", value)
    if not base and not path.startswith("http"):
        raise ValueError("platform.base_url is not configured")
    url = path if path.startswith("http") else f"{base}{path}"
    body = template
    for placeholder, value in substitutions.items():
        body = body.replace("{" + placeholder + "}", value)
    if not body and content_type == "application/json" and flag:
        body = json.dumps({"flag": flag, "challengeId": challenge_id})
    headers = {"Content-Type": content_type}
    if submit.get("idempotency_header"):
        headers[submit["idempotency_header"]] = hashlib.sha256(
            f"{entry['slug']}:{flag}".encode()
        ).hexdigest()
    auth = platform.get("auth", {})
    if token:
        headers[auth.get("header", "Authorization")] = f"{auth.get('value_prefix', '')}{token}".strip()
    return {"url": url, "method": method, "body": body, "headers": headers}


def mask_headers(headers: dict[str, str]) -> dict[str, str]:
    masked = {}
    for key, value in headers.items():
        lowered = key.lower()
        if lowered in {"authorization", "cookie", "x-api-key"}:
            masked[key] = value[:8] + "..." if len(value) > 8 else "..."
        else:
            masked[key] = value
    return masked


def send(request: dict[str, Any], timeout: float, opener=None,
         retries: int = 2, backoff_seconds: float = 1.5) -> tuple[int, str, str]:
    """R15：网络层重试与退避——只对连接类失败（URLError/超时）重试；
    HTTPError 是平台明确响应（4xx/5xx），交由上层解析，绝不重试以免重复提交。
    """
    data = request["body"].encode("utf-8")
    attempts = max(1, retries + 1)
    last_error = ""
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(request["url"], data=data, method=request["method"])
        for key, value in request["headers"].items():
            req.add_header(key, value)
        try:
            open_request = opener.open if opener is not None else urllib.request.urlopen
            with open_request(req, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", errors="replace"), ""
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace"), str(exc)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = str(exc)
            if attempt < attempts:
                time.sleep(backoff_seconds * attempt)
    return 0, "", last_error


def nested_field(data: Any, field: str) -> tuple[bool, Any]:
    if isinstance(data, dict) and field in data:
        return True, data[field]
    current = data
    for key in field.split("."):
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def parse_response(platform: dict[str, Any], http_status: int, body: str) -> dict[str, Any]:
    submit = platform.get("submit", {})
    parsed: Any = None
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        parsed = None
    outcome = "unknown"
    reason = ""
    if http_status == 0:
        outcome, reason = "error", "network failure"
    elif http_status in submit.get("retryable_http_codes", list(RETRYABLE_DEFAULT)):
        outcome, reason = "retryable", f"HTTP {http_status}"
    elif not 200 <= http_status < 300:
        outcome, reason = "error", f"HTTP {http_status}"
    elif parsed is not None:
        success = submit.get("success", {})
        field = success.get("field", "data")
        expected = success.get("equals", True)
        found, value = nested_field(parsed, field)
        if found and value == expected:
            outcome, reason = "accepted", f"{field}={value!r}"
        elif found:
            outcome, reason = "rejected", f"HTTP {http_status} parsed response"
        else:
            outcome, reason = "unknown", "required result field missing"
    else:
        outcome, reason = "unknown", f"HTTP {http_status} but response not parsed"
    return {"http_status": http_status, "outcome": outcome, "reason": reason, "body_excerpt": body[:300]}


def apply_receipt(comp_dir: Path, slug: str, cid: str, outcome: str, note: str = "") -> None:
    """Transport failures leave the candidate eligible for retry. An ambiguous response needs review."""
    if outcome in NON_BLOCKING_OUTCOMES:
        return
    status = {"accepted": "accepted", "rejected": "rejected"}.get(outcome, "submitted")
    argv = [sys.executable, str(HERE / "case_manager.py"), "candidate",
            str(comp_dir / "cases" / slug), cid, status]
    if note:
        argv.extend(["--note", note])
    if subprocess.run(argv, check=False).returncode:
        raise ValueError("receipt saved but updating candidate failed; check submissions.jsonl before retrying")


def cmd_submit(args: argparse.Namespace) -> int:
    if len(args.flag) > MAX_FLAG_LENGTH:
        print("flag exceeds maximum length", file=sys.stderr)
        return 2
    data = load_comp(args.comp_dir)
    entry = find_entry(data, args.challenge)
    platform = data.get("platform", {})
    local = platform.get("submission_mode") == "local_digest"
    if args.live and (platform.get("submission_mode") == "browser_ui" or
                      (platform.get("migration") or {}).get("status") == "archived"):
        print(
            "platform is browser-ui-only: complete the submission in the authenticated UI "
            "and use `submitter.py record` for the redacted receipt",
            file=sys.stderr,
        )
        return 2
    case = read_case(args.comp_dir, entry["slug"])
    if case is None:
        print(f"no case.json for {entry['slug']}; register the challenge first", file=sys.stderr)
        return 2
    if args.candidate:
        candidate = next(
            (item for item in case.get("candidates", []) if item["id"] == args.candidate), None
        )
        if candidate is None:
            print(f"unknown candidate {args.candidate} in {entry['slug']}", file=sys.stderr)
            return 2
        if candidate["status"] not in {"validated", "submitted"} and not args.allow_unvalidated:
            print(
                f"candidate {args.candidate} is {candidate['status']}; validate it first or use --allow-unvalidated",
                file=sys.stderr,
            )
            return 2
        if candidate["value"] != args.flag:
            print("--flag does not match the stored candidate value", file=sys.stderr)
            return 2

    flag_hash = hashlib.sha256(args.flag.encode()).hexdigest()
    records = read_submissions(args.comp_dir)
    retried = []
    for record in records:
        if record.get("dry_run", True):
            continue
        if record.get("outcome") in NON_BLOCKING_OUTCOMES:
            # 未成功受理的历史记录不阻止重试（见 NON_BLOCKING_OUTCOMES 注释）
            retried.append(record.get("outcome", "?"))
            continue
        if record.get("challenge_slug") == entry["slug"] and record.get("flag_sha256") == flag_hash:
            if args.force:
                print(
                    f"warning: --force 跳过重复检测（此前 {record.get('time')} outcome={record.get('outcome')}）",
                    file=sys.stderr,
                )
                break
            print(
                f"duplicate: this flag was already submitted at {record.get('time')} (outcome={record.get('outcome')})",
                file=sys.stderr,
            )
            return 2
    if retried:
        print(
            f"note: 忽略 {len(retried)} 条未被平台受理的历史记录（{', '.join(sorted(set(retried)))}），本次允许重试",
            file=sys.stderr,
        )

    limits = parse_rate_limit(data.get("rate_limit", ""))
    now = timestamp_now()
    rate = rate_limit_status(records, limits, now)
    if rate["window_exhausted"]:
        print(
            f"rate limit: {rate['live_in_window']} live submissions in the last {rate['window_seconds']:.0f}s (max {rate['max_per_window']:.0f})",
            file=sys.stderr,
        )
        return 2
    if rate["wait_seconds"] > 0:
        print(f"rate limit: wait {rate['wait_seconds']:.1f}s since the last live submission", file=sys.stderr)
        return 2

    if local:
        expected = str((platform.get("answer_sha256") or {}).get(entry["slug"], "")).lower()
        if len(expected) != 64 or not all(ch in "0123456789abcdef" for ch in expected):
            raise ValueError("本题没有有效的本地判题摘要，请先配置正确答案的 SHA-256")
        request = {"url": "local://judge/" + entry["slug"], "method": "LOCAL",
                   "body": "<flag>", "headers": {}}
    else:
        token = resolve_token(platform)
        request = build_request(data, entry, args.flag, token)

    record = {
        "time": utcnow(),
        "epoch": now,
        "challenge_slug": entry["slug"],
        "challenge_id": entry.get("platform_id", ""),
        "candidate_id": args.candidate or "",
        "judge": "local" if local else "platform",
        "flag_sha256": flag_hash,
        "source": args.source or "manual",
        "note": (args.note or "").replace(args.flag, "<flag>"),
        "dry_run": not args.live,
        "team_id": getattr(args, "team_id", "") or os.environ.get("WB_TEAM", ""),
        "operator": getattr(args, "operator", "") or os.environ.get("WB_OPERATOR", ""),
        "request": {
            "url": request["url"].replace(args.flag, "<flag>"),
            "method": request["method"],
            "body": request["body"].replace(args.flag, "<flag>"),
            "headers": mask_headers(request["headers"]),
        },
        "outcome": "dry_run",
        "response": {},
    }

    if not args.live:
        append_submission(args.comp_dir, record)
        _post_submit_hooks(args.comp_dir, record)
        print(json.dumps({
            "mode": "dry-run (no request sent)",
            "challenge": entry["slug"],
            "flag_sha256": flag_hash,
            "request": record["request"],
            "rate_limit": rate,
        }, ensure_ascii=False, indent=2))
        print("use --live to send the real request")
        return 0

    if local:
        accepted = hmac.compare_digest(flag_hash, expected)
        response = {"http_status": None, "outcome": "accepted" if accepted else "rejected",
                    "reason": "本地摘要匹配" if accepted else "本地摘要不匹配", "body_excerpt": ""}
    else:
        timeout = float(platform.get("submit", {}).get("timeout_seconds", 15))
        opener = resolve_live_opener(platform, token)
        http_status, body, _ = send(request, timeout, opener)
        response = parse_response(platform, http_status, body)
        response["body_excerpt"] = body.replace(args.flag, "<flag>")[:300]
        response["reason"] = response["reason"].replace(args.flag, "<flag>")
    record["response"] = response
    record["outcome"] = response["outcome"]
    append_submission(args.comp_dir, record)
    _post_submit_hooks(args.comp_dir, record)

    if args.update_case and args.candidate:
        apply_receipt(args.comp_dir, entry["slug"], args.candidate, response["outcome"])

    print(json.dumps({
        "challenge": entry["slug"],
        "judge": record["judge"],
        "outcome": response["outcome"],
        "reason": response["reason"],
        "http_status": response["http_status"],
    }, ensure_ascii=False, indent=2))
    return 0 if response["outcome"] == "accepted" else 1


def cmd_record(args: argparse.Namespace) -> int:
    """Persist a redacted receipt for a submission completed in an authenticated UI."""
    data = load_comp(args.comp_dir)
    entry = find_entry(data, args.challenge)
    case = read_case(args.comp_dir, entry["slug"])
    if case is None:
        print(f"no case.json for {entry['slug']}; register the challenge first", file=sys.stderr)
        return 2
    candidate = next(
        (item for item in case.get("candidates", []) if item["id"] == args.candidate), None
    )
    if candidate is None:
        print(f"unknown candidate {args.candidate} in {entry['slug']}", file=sys.stderr)
        return 2
    if candidate.get("status") not in {"validated", "submitted", "accepted"}:
        print(f"candidate {args.candidate} is not validated", file=sys.stderr)
        return 2

    flag_hash = hashlib.sha256(candidate["value"].encode()).hexdigest()
    records = read_submissions(args.comp_dir)
    if any(
        not record.get("dry_run", True)
        and record.get("challenge_slug") == entry["slug"]
        and record.get("flag_sha256") == flag_hash
        and record.get("outcome") == args.outcome
        for record in records
    ):
        print("duplicate: matching UI submission receipt already exists", file=sys.stderr)
        return 2

    now = timestamp_now()
    record = {
        "time": utcnow(),
        "epoch": now,
        "challenge_slug": entry["slug"],
        "challenge_id": entry.get("platform_id", ""),
        "candidate_id": args.candidate,
        "judge": "browser",
        "flag_sha256": flag_hash,
        "source": args.source,
        "note": (args.note or "").replace(candidate["value"], "<flag>"),
        "dry_run": False,
        "team_id": getattr(args, "team_id", "") or os.environ.get("WB_TEAM", ""),
        "operator": getattr(args, "operator", "") or os.environ.get("WB_OPERATOR", ""),
        "request": {
            "url": args.url or "",
            "method": "BROWSER_UI",
            "body": "<flag>",
            "headers": {},
        },
        "outcome": args.outcome,
        "response": {
            "http_status": None,
            "outcome": args.outcome,
            "reason": "authenticated browser UI receipt",
            "body_excerpt": args.response_note.replace(candidate["value"], "<flag>")[:300],
        },
    }
    append_submission(args.comp_dir, record)
    _post_submit_hooks(args.comp_dir, record)

    if args.update_case:
        apply_receipt(args.comp_dir, entry["slug"], args.candidate, args.outcome,
                      f"{args.source}: {record['response']['body_excerpt'][:200]}")

    print(json.dumps({
        "challenge": entry["slug"],
        "candidate": args.candidate,
        "outcome": args.outcome,
        "source": args.source,
        "recorded": True,
    }, ensure_ascii=False, indent=2))
    return 0 if args.outcome == "accepted" else 1


def cmd_history(args: argparse.Namespace) -> int:
    records = read_submissions(args.comp_dir)
    for record in records[-args.last:]:
        print(
            f"{record['time']}  {record.get('challenge_slug', '?'):<24} "
            f"{record.get('outcome', '?'):<12} {'DRY' if record.get('dry_run') else 'LIVE'}"
        )
    return 0


def cmd_rate(args: argparse.Namespace) -> int:
    data = load_comp(args.comp_dir)
    limits = parse_rate_limit(data.get("rate_limit", ""))
    status = rate_limit_status(read_submissions(args.comp_dir), limits, timestamp_now())
    print(json.dumps(status, indent=2))
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)

    submit = sub.add_parser("submit")
    submit.add_argument("comp_dir", type=Path)
    submit.add_argument("--challenge", required=True)
    submit.add_argument("--flag", required=True)
    submit.add_argument("--candidate")
    submit.add_argument("--allow-unvalidated", action="store_true")
    submit.add_argument("--source", default="manual")
    submit.add_argument("--note", default="")
    submit.add_argument("--live", action="store_true")
    submit.add_argument("--force", action="store_true",
                        help="跳过重复提交检测（默认同一 flag 已成功受理过会拒绝；仅在确认平台未受理时使用）")
    submit.add_argument("--update-case", action="store_true")
    submit.add_argument("--team-id", default=os.environ.get("WB_TEAM", ""),
                        help="队伍 ID（团队赛用；默认读环境变量 WB_TEAM）")
    submit.add_argument("--operator", default=os.environ.get("WB_OPERATOR", ""),
                        help="操作者标识（个人赛/审计用；默认读环境变量 WB_OPERATOR）")
    submit.set_defaults(func=cmd_submit)

    record = sub.add_parser("record")
    record.add_argument("comp_dir", type=Path)
    record.add_argument("--challenge", required=True)
    record.add_argument("--candidate", required=True)
    record.add_argument("--outcome", choices=("accepted", "rejected", "submitted"), required=True)
    record.add_argument("--source", default="browser-ui")
    record.add_argument("--url", default="")
    record.add_argument("--response-note", required=True)
    record.add_argument("--note", default="")
    record.add_argument("--update-case", action="store_true")
    record.add_argument("--team-id", default=os.environ.get("WB_TEAM", ""),
                        help="队伍 ID（团队赛用；默认读环境变量 WB_TEAM）")
    record.add_argument("--operator", default=os.environ.get("WB_OPERATOR", ""),
                        help="操作者标识（个人赛/审计用；默认读环境变量 WB_OPERATOR）")
    record.set_defaults(func=cmd_record)

    history = sub.add_parser("history")
    history.add_argument("comp_dir", type=Path)
    history.add_argument("--last", type=int, default=20)
    history.set_defaults(func=cmd_history)

    rate = sub.add_parser("rate")
    rate.add_argument("comp_dir", type=Path)
    rate.set_defaults(func=cmd_rate)

    return root


def main() -> int:
    args = parser().parse_args()
    try:
        return args.func(args)
    except (OSError, json.JSONDecodeError, FileNotFoundError, KeyError, ValueError) as exc:
        print(f"submitter error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
