#!/usr/bin/env python3
"""一键启动本地工作台（ROOT 固定为本仓库，比赛数据在 比赛/ 下）。

用法：
    python 启动工作台.py                    # 自动选第一个已初始化的比赛（比赛/*/competition.json）
    python 启动工作台.py "比赛/xxx"          # 位置参数指定比赛
    python 启动工作台.py --lan               # 局域网共享：其他 AI 可用入网码自助接入
    python 启动工作台.py --competition "比赛/xxx" --agent-cmd "..."   # 服务端旗标原样透传
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
HERE = REPO / "workbench"
# 数据根兼容两种布局：
#   ① 仓库内置数据：solve-ai-ctf/比赛/
#   ② 工作区布局：CTF/比赛/ + CTF/solve-ai-ctf/（当前机器）
DATA_ROOT = REPO
if not (REPO / "比赛").is_dir() and (REPO.parent / "比赛").is_dir():
    DATA_ROOT = REPO.parent
spec = importlib.util.spec_from_file_location("wb_server", HERE / "server.py")
wb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wb)
wb.configure(root=DATA_ROOT, scripts=REPO / "scripts", static=HERE / "static")

user = sys.argv[1:]
argv = ["server.py", "--port", "8787", "--open"]
if user and not user[0].startswith("--"):          # 旧用法：首个位置参数 = 比赛目录
    argv += ["--competition", user[0]]
    user = user[1:]
# 不再替服务端挑默认比赛：server 自己按「第一个已初始化的比赛」选，启动横幅、
# /api/competitions 与页面三处才是同一个答案（此前各挑各的，互相矛盾）。
sys.argv = argv + user                              # wb_http.main() 直接解析 sys.argv
raise SystemExit(wb.main())
