#!/usr/bin/env python3
"""Ranked lexical search over the solve-ai-ctf reference files."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


CATEGORY_FILES = {
    "web": {"playbooks-web-ai.md",
            "SQL.md", "SSTI.md", "SSRF漏洞.md", "JWT.md", "命令执行.md",
            "文件上传漏洞.md", "文件包含.md", "文件包含漏洞.md",
            "PHP反序列化漏洞总结.md", "php代码审计.md"},
    "ai": {"playbooks-web-ai.md", "environment.md"},
    "pwn": {"playbooks-pwn.md"},
    "crypto": {"playbooks-crypto-reverse.md"},
    "reverse": {"playbooks-crypto-reverse.md"},
    "forensics": {"playbooks-forensics-misc.md",
                  "图片隐写.md", "音频隐写.md", "压缩包总结.md"},
    "misc": {"playbooks-forensics-misc.md",
             "压缩包总结.md", "图片隐写.md"},
    "architecture": {"architecture-operations.md", "evaluation-governance.md", "environment.md"},
}

# 所有方向都该检索到的通用文档（分诊路由、案例语料、payload 速查）
COMMON_FILES = {"triage-routing.md", "case-corpus.md", "PAYLOAD-CHEATSHEET.md"}

# 不参与内容检索：索引与署名类文件会把每篇文档的标题都复制一份，
# 一搜就高分霸榜，把真正的正文挤下去（外部库路径用 IDX_SUFFIX 挡同类噪声）。
EXCLUDED_FROM_SEARCH = {"AI-SEARCH-INDEX.md", "KB-ATTRIBUTION.md",
                        "case-corpus-template.md"}  # R35：回填模板非检索语料

# references/links.json：外部学习资源 registry（脱敏，无 token/credential/flag）
LINKS_FILE = Path(__file__).resolve().parent.parent / "references" / "links.json"

REFERENCE_DIR = Path(__file__).resolve().parent.parent / "references"

# 外部知识库目录（用户通过 KB_EXTERNAL_DIR 环境变量指向本地 clone 的知识库）
EXTERNAL_KB_DIR = os.environ.get("KB_EXTERNAL_DIR")
MAX_EXTERNAL_FILES = 200        # 单次扫描文件数上限（防 1156 WP 全扫描拖慢）
MAX_LINES_PER_FILE = 5000       # 单文件行数上限（防 6959 行大文件拖慢）
IDX_SUFFIX = ".idx.md"          # 仓库的 idx 索引文件，跳过避免噪声命中


def allowed_files(category: str | None) -> set[str] | None:
    """按方向返回可检索文档集；未指定方向返回 None（代表全部）。

    注意：这是硬编码白名单，新增 references/*.md 若忘了登记就会被静默排除——
    `test_workbench.py` 有一条"无孤儿文档"断言守着这一点。
    """
    if not category:
        return None
    return CATEGORY_FILES.get(category, set()) | COMMON_FILES


def searchable(path: Path) -> bool:
    """索引/署名类文件不进内容检索。"""
    return path.name not in EXCLUDED_FROM_SEARCH


@dataclass
class Hit:
    score: float
    path: Path
    line_no: int
    line: str
    context: list[str]
    kind: str = "reference"  # reference|writeup|external|external_kb
    source: str = ""  # 文件名或 URL


def tokens(query: str) -> list[str]:
    """R64：CJK 长词（≥4 字）追加 2 字滑窗子词——“反序列化总结”能命中“反序列化”。"""
    found = re.findall(r"[A-Za-z0-9_+.-]+|[一-鿿]{2,}", query.lower())
    out: list[str] = []
    for token in found:
        if len(token) > 1:
            out.append(token)
            if len(token) >= 4 and re.fullmatch(r"[一-鿿]+", token):
                out.extend(token[i:i+2] for i in range(len(token) - 1))
    return list(dict.fromkeys(out))

def score_line(line: str, words: list[str], heading: bool) -> float:
    lowered = line.lower()
    score = 0.0
    for word in words:
        count = lowered.count(word)
        if count:
            score += 2.0 + min(count, 3)
            if heading:
                score += 2.0
    if words and all(word in lowered for word in words):
        score += 5.0
    return score


def search(query: str, category: str | None, context_lines: int) -> list[Hit]:
    """原 search 行为：仅索引 references/*.md。Hit.kind="reference"，source=path.name。"""
    allowed = allowed_files(category)
    words = tokens(query)
    if not words:
        return []
    hits: list[Hit] = []
    for path in sorted(REFERENCE_DIR.glob("*.md")):
        if not searchable(path):
            continue
        if allowed is not None and path.name not in allowed:
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            value = score_line(line, words, line.lstrip().startswith("#"))
            if value <= 0:
                continue
            start = max(0, index - context_lines)
            end = min(len(lines), index + context_lines + 1)
            hits.append(Hit(value, path, index + 1, line, lines[start:end],
                            kind="reference", source=path.name))
    return sorted(hits, key=lambda hit: (-hit.score, hit.path.name, hit.line_no))


def search_resources(query: str, category: str | None, kind: str,
                     comp_dir: Path | None, context_lines: int) -> list[Hit]:
    """资源库搜索：reference + writeup + external 三类。

    kind: "all" | "reference" | "writeup" | "external"
    comp_dir: 比赛目录（用于 docs/*.md writeup 索引），可选
    """
    words = tokens(query)
    if not words:
        return []
    hits: list[Hit] = []

    # 1. references/*.md
    if kind in ("all", "reference"):
        allowed = allowed_files(category)
        for path in sorted(REFERENCE_DIR.glob("*.md")):
            if not searchable(path):
                continue
            if allowed is not None and path.name not in allowed:
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(lines):
                value = score_line(line, words, line.lstrip().startswith("#"))
                if value <= 0:
                    continue
                start = max(0, index - context_lines)
                end = min(len(lines), index + context_lines + 1)
                hits.append(Hit(value, path, index + 1, line, lines[start:end],
                                kind="reference", source=path.name))

    # 2. docs/*.md（writeup）
    if kind in ("all", "writeup") and comp_dir is not None:
        for path in _writeup_files(comp_dir):
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for index, line in enumerate(lines):
                value = score_line(line, words, line.lstrip().startswith("#"))
                if value <= 0:
                    continue
                start = max(0, index - context_lines)
                end = min(len(lines), index + context_lines + 1)
                hits.append(Hit(value, path, index + 1, line, lines[start:end],
                                kind="writeup", source=path.name))

    # 3. links.json（external）
    if kind in ("all", "external") and LINKS_FILE.exists():
        try:
            links = json.loads(LINKS_FILE.read_text(encoding="utf-8"))
            if isinstance(links, dict):
                links = links.get("links", [])
            for link in links:
                title = link.get("title", "")
                note = link.get("note", "")
                link_category = link.get("category", "")
                if category and link_category != category:
                    continue
                # 用 score_line 评 title+note 拼接
                combined = f"{title} {note}"
                value = score_line(combined, words, False)
                if value <= 0:
                    continue
                hits.append(Hit(value, LINKS_FILE, 0, title, [note] if note else [],
                                kind="external", source=link.get("url", "")))
        except Exception:
            pass

    # 4. 外部知识库目录（KB_EXTERNAL_DIR 指向用户本地 clone 的 Markdown 知识库）
    if kind in ("all", "external_kb") and EXTERNAL_KB_DIR and Path(EXTERNAL_KB_DIR).is_dir():
        kb_root = Path(EXTERNAL_KB_DIR)
        file_count = 0
        for path in sorted(kb_root.rglob("*.md")):
            if path.name.endswith(IDX_SUFFIX):
                continue  # 跳过仓库的 idx 索引文件（避免噪声命中）
            if file_count >= MAX_EXTERNAL_FILES:
                break  # 单次扫描文件数上限，防 1156 WP 全扫描拖慢
            file_count += 1
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception:
                continue
            if len(lines) > MAX_LINES_PER_FILE:
                lines = lines[:MAX_LINES_PER_FILE]  # 大文件截断（如 6959 行 PHP 反序列化）
            for index, line in enumerate(lines):
                value = score_line(line, words, line.lstrip().startswith("#"))
                if value <= 0:
                    continue
                start = max(0, index - context_lines)
                end = min(len(lines), index + context_lines + 1)
                hits.append(Hit(value, path, index + 1, line, lines[start:end],
                                kind="external_kb", source=path.name))

    return sorted(hits, key=lambda hit: (-hit.score, hit.kind, hit.source, hit.line_no))

# 当作 writeup 索引的各题文档（R213：此前只索引比赛级 docs/*.md，各题的 writeup 在资源库里搜不到）
WRITEUP_NAMES = ("WRITEUP.md", "writeup-draft.md", "summary.md")


def _writeup_files(comp_dir: Path) -> list[Path]:
    files: list[Path] = []
    docs_dir = comp_dir / "docs"
    if docs_dir.is_dir():
        files += sorted(docs_dir.glob("*.md"))
    cases_dir = comp_dir / "cases"
    if cases_dir.is_dir():
        for name in WRITEUP_NAMES:
            files += sorted(cases_dir.glob(f"*/{name}"))
    return files


def _first_heading(lines: list[str]) -> str:
    for line in lines[:40]:
        text = line.strip()
        if text.startswith("#"):
            return text.lstrip("#").strip()
    return ""


def _lead(lines: list[str]) -> list[str]:
    """正文开头两三行，当卡片摘要（跳过标题行）。"""
    return [x.strip() for x in lines[:15] if x.strip() and not x.startswith("#")][:3]


def list_resources(kind: str, comp_dir: Path | None) -> list[dict]:
    """资源库「浏览」：不带关键词时按文件列出。

    此前没有关键词直接返回空，页面空态却写着「点击『全部』浏览所有资源」——点了也还是空的。
    """
    out: list[dict] = []
    if kind in ("all", "reference"):
        for path in sorted(REFERENCE_DIR.glob("*.md")):
            if not searchable(path):
                continue
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            cats = sorted(cat for cat, names in CATEGORY_FILES.items() if path.name in names)
            out.append({"path": str(path), "line_no": 1, "score": 0, "kind": "reference",
                        "source": path.name, "line": _first_heading(lines) or path.stem,
                        "context": _lead(lines), "category": "/".join(cats)})
    if kind in ("all", "writeup") and comp_dir is not None:
        for path in _writeup_files(comp_dir):
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            where = "比赛级" if path.parent.name == "docs" else path.parent.name
            out.append({"path": str(path), "line_no": 1, "score": 0, "kind": "writeup",
                        "source": path.name, "line": f"{where} · {path.name}",
                        "context": _lead(lines), "category": "",
                        "rel": path.relative_to(comp_dir).as_posix()})
    if kind in ("all", "external") and LINKS_FILE.exists():
        try:
            links = json.loads(LINKS_FILE.read_text(encoding="utf-8"))
            links = links.get("links", []) if isinstance(links, dict) else links
        except (OSError, ValueError):
            links = []
        for link in links:
            if not isinstance(link, dict) or not str(link.get("url", "")).startswith(("http://", "https://")):
                continue
            out.append({"path": str(LINKS_FILE), "line_no": 0, "score": 0, "kind": "external",
                        "source": str(link.get("url")), "line": str(link.get("title") or link.get("url")),
                        "context": [str(link["note"])] if link.get("note") else [],
                        "category": str(link.get("category") or "")})
    if kind in ("all", "external_kb") and EXTERNAL_KB_DIR and Path(EXTERNAL_KB_DIR).is_dir():
        for path in sorted(Path(EXTERNAL_KB_DIR).rglob("*.md"))[:MAX_EXTERNAL_FILES]:
            if path.name.endswith(IDX_SUFFIX):
                continue
            out.append({"path": str(path), "line_no": 1, "score": 0, "kind": "external_kb",
                        "source": path.name, "line": path.relative_to(EXTERNAL_KB_DIR).as_posix(),
                        "context": [], "category": ""})
    return out


def cmd_search(args) -> int:
    hits = search(args.query, args.category, max(0, args.context))[: max(1, args.top)]
    log_query(args.query, args.category, args.top, hits)  # R6：检索记账
    if not hits:
        print("No matches")
        return 1
    for hit in hits:
        print(f"{hit.path.name}:{hit.line_no} score={hit.score:.1f}")
        for line in hit.context:
            print(f"  {line}")
        print()
    return 0

def _log_path() -> Path:
    # 工作区布局下数据根（wb_core.ROOT）在仓库上一级：由 run_script 经 WB_DATA_DIR 传入；
    # 单独命令行运行时回退到仓库内的 workbench-data/
    base = (Path(os.environ["WB_DATA_DIR"]) if os.environ.get("WB_DATA_DIR")
            else Path(__file__).resolve().parents[1] / "workbench-data")
    return base / "kb_queries.jsonl"


def log_query(query: str, category: str | None, top: int, hits: int) -> None:
    """R6（N-09③）：检索日志——命中数随查询落盘，供 --stats 反哺知识库补洞。"""
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"time": datetime.now(timezone.utc).isoformat(),
                  "query": query, "category": category, "top": top, "hits": len(hits)}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 统计是尽力而为，绝不能影响检索本身


def stats_data(last: int = 500) -> dict:
    """R55-K2：检索命中率统计的结构化数据（供 /api/kb/stats）。"""
    path = _log_path()
    if not path.exists():
        return {"total": 0, "hit": 0, "zero": 0, "zero_queries": []}
    lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
             if line.strip()][-last:]
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    zero = [r for r in records if r.get("hits") == 0]
    counter = Counter(str(r.get("query", "")).strip().lower() for r in zero)
    return {"total": len(records),
            "hit": len(records) - len(zero),
            "zero": len(zero),
            "rate": round((len(records) - len(zero)) * 100 / max(len(records), 1)),
            "zero_queries": [{"query": q, "count": c} for q, c in counter.most_common(10)]}


def stats(last: int = 500) -> int:
    path = _log_path()
    if not path.exists():
        print("No queries logged yet（检索会自动记录到 workbench-data/kb_queries.jsonl）")
        return 0
    lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
             if line.strip()][-last:]
    records = [json.loads(line) for line in lines]
    zero = [r for r in records if r["hits"] == 0]
    hit_count = len(records) - len(zero)
    print(f"检索 {len(records)} 次：有命中 {hit_count}（{hit_count * 100 // max(len(records), 1)}%）· 零命中 {len(zero)}")
    if zero:
        print("\n零命中查询（知识库补洞候选，按出现频次）：")
        counter = Counter(r["query"].strip().lower() for r in zero)
        for query, count in counter.most_common(15):
            print(f"  ×{count}  {query}")
    return 0


def cmd_resources(args) -> int:
    if not (args.query or "").strip():
        # R213：没有关键词 = 浏览全部，不是「还没搜」
        listed = list_resources(args.kind, args.comp_dir)
        print(json.dumps({"hits": listed, "count": len(listed), "browse": True},
                         ensure_ascii=False, indent=2))
        return 0
    hits = search_resources(args.query, args.category, args.kind, args.comp_dir,
                            max(0, args.context))[: max(1, args.top)]
    if not hits:
        print("No matches")
        return 1
    # JSON 输出便于 server.py 转发
    out = [{
        "score": hit.score, "path": str(hit.path), "line_no": hit.line_no,
        "line": hit.line, "context": hit.context,
        "kind": hit.kind, "source": hit.source,
    } for hit in hits]
    print(json.dumps({"hits": out, "count": len(out)}, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    # 向后兼容：argv[1] 不是已知子命令时，走原 positional query 模式
    known_commands = {"search", "resources", "stats"}
    if len(sys.argv) > 1 and sys.argv[1] == "stats":
        parser = argparse.ArgumentParser(description="知识库检索统计")
        parser.add_argument("--last", type=int, default=500, help="统计最近 N 条检索记录")
        return stats(parser.parse_args().last)
    if len(sys.argv) <= 1 or sys.argv[1] not in known_commands:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("query")
        parser.add_argument("--category", choices=sorted(CATEGORY_FILES))
        parser.add_argument("--top", type=int, default=10)
        parser.add_argument("--context", type=int, default=1)
        args = parser.parse_args()
        return cmd_search(args)

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command")

    search_cmd = sub.add_parser("search")
    search_cmd.add_argument("query")
    search_cmd.add_argument("--category", choices=sorted(CATEGORY_FILES))
    search_cmd.add_argument("--top", type=int, default=10)
    search_cmd.add_argument("--context", type=int, default=1)
    search_cmd.set_defaults(func=cmd_search)

    resources_cmd = sub.add_parser("resources")
    resources_cmd.add_argument("query")
    resources_cmd.add_argument("--category", choices=sorted(CATEGORY_FILES))
    resources_cmd.add_argument("--kind",
                              choices=["all", "reference", "writeup", "external", "external_kb"],
                              default="all")
    resources_cmd.add_argument("--comp-dir", type=Path)
    resources_cmd.add_argument("--top", type=int, default=20)
    resources_cmd.add_argument("--context", type=int, default=1)
    resources_cmd.set_defaults(func=cmd_resources)

    args = parser.parse_args()
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
