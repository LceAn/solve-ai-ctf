# Solve-AI-CTF

[![CI](https://github.com/LceAn/solve-ai-ctf/actions/workflows/ci.yml/badge.svg)](https://github.com/LceAn/solve-ai-ctf/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](#快速开始)
[![Dependencies: zero pip](https://img.shields.io/badge/dependencies-zero%20pip-brightgreen.svg)](#快速开始)

[English](README.md) · 简体中文

AI 驱动的 CTF 解题工作台，把每一道题的解题过程完整留痕：**分诊、假设、有界执行、验证、提交、复盘**。它集成了本地 Web 控制台、Docker 沙箱执行、Flag 识别与可选的抢一血式自动提交，以及面向多个 AI Agent 的协作接口。整个项目只用 Python 标准库实现：零 pip 依赖、前端免构建，可离线运行。

> 仅用于**已授权**的 CTF 比赛、靶场与安全研究。请勿用于未获授权的目标。

![AI 协作看板](docs/images/ai-board.png)

## 功能特性

- **确定性工具链（纯标准库，可离线）**：比赛 / 题目 / case 状态机、附件静态分诊、flag 扫描与校验，以及带平台适配器、滑动窗口限速和 flag 哈希去重的提交器。
- **本地 Web 工作台**（`workbench/`，原生 ES module + 内置 petite-vue，无需构建）：题目看板、流程视图、假设 / 尝试 / 证据工作区、Flag 审核流水线、带实时日志的任务派发、文件浏览、文档与 WP 页面。
- **协作看板与实时事件**：多 Agent 泳道时间线（题目事件与求解任务同轴）、Agent 态势卡、一键生成 Markdown 协作快照，以及 SSE 事件总线——题目新增、状态变更、尝试与候选登记时页面即时刷新。
- **开赛自动化代理**：自动对接平台（`adapter: ctfd` 或 `buuctf`，探测端点并写入提交配置）、批量抓题注册（附件自动下载并登记 sha256）、与平台已解状态对账，以及按置信分层扫描、校验并自动提交的 Flag 猎手。
- **Docker 沙箱执行**：按题目类别自动选镜像（misc / crypto / pwn / web / reverse / forensics / ai）；`--cap-drop ALL`、`no-new-privileges`、内存 / CPU / Pids 三限、默认断网、超时看门狗强停、并发上限保护。
- **比赛级环境与模型网关**：四层镜像矩阵（底座 / 题型 / 比赛 / 题目）配合声明式 env spec，可定制 glibc、服务栈与比赛工具；容器内求解器通过一次性任务令牌调用上游模型，真实 API key 不下容器。
- **多 Agent 协作**：局域网 / Tailscale 共享（`--host 0.0.0.0 --token` 或 `--lan`）、凭入网码自助加入、每个 Agent 独立密钥、认领与交接协议；`GET /api/help` 即完整协作 API 文档。
- **知识库与复盘**：`references/` 内置 24 份 Markdown（4 份题型 Playbook、分诊路由、案例语料、评测治理与专项参考资料），中文检索优化（CJK 滑窗子词）并高亮命中词，可用 `KB_EXTERNAL_DIR` 运行时挂载外部知识库；支持导出脱敏的 Markdown 复盘报告与时间线。

## 界面预览

| 比赛总览 | 题目工作区 |
|---|---|
| ![比赛总览](docs/images/overview.png) | ![题目工作区](docs/images/board.png) |

| 运行任务（实时日志） | 知识库检索（命中高亮） |
|---|---|
| ![运行任务](docs/images/tasks.png) | ![知识库](docs/images/kb.png) |

| 事件时间线 | |
|---|---|
| ![时间线](docs/images/timeline.png) | 另有 Flag 审核、排行榜、环境、系统概况、成就、文档等页面。 |

## 快速开始

环境要求：Python 3.11 及以上。无需安装任何依赖；Docker 为可选项，只在需要沙箱执行时才用到。

```bash
git clone https://github.com/LceAn/solve-ai-ctf.git
cd solve-ai-ctf

# 启动本地工作台，并在浏览器打开 http://127.0.0.1:8787
python 启动工作台.py

# 常用参数（全部原样透传给 workbench/server.py）：
python 启动工作台.py --competition "比赛/xxx"      # 指定比赛目录
python 启动工作台.py --agent-cmd "python -u {solver_dir}/your_solver.py {prompt_file}"
python 启动工作台.py --host 0.0.0.0 --token <TOKEN>  # 局域网 / Tailscale 共享
python 启动工作台.py --lan                           # 共享 + 常驻令牌 + 其他 AI 自助入网

# 还没接真实求解器时：运行任务页 -> 「运行演示 Agent」
```

Windows 下另有 `启动工作台.bat`（本机）和 `启动工作台-共享.bat`（`--lan`）两个双击启动脚本。全新克隆时 `比赛/` 下没有任何比赛，列表为空；一旦出现已初始化的比赛，服务端会自动选中第一个。

### 启动参数

| 参数 | 默认值 | 作用 |
|---|---|---|
| `--competition <name>` | 第一个已初始化的比赛 | 启动时选中的 `比赛/` 下比赛目录 |
| `--host <addr>` | `127.0.0.1` | 绑定地址；局域网 / Tailscale 共享用 `0.0.0.0` |
| `--port <n>` | `8787` | HTTP 端口 |
| `--token <token>` | 环境变量 `WB_TOKEN` | 开启令牌鉴权；只读接口免登录，写操作需要管理员会话 |
| `--lan`（别名 `--share`） | 关 | 绑定 `0.0.0.0`，在 `workbench-data/lan-token.txt` 生成常驻令牌，并开启其他 AI 自助入网 |
| `--agent-cmd <template>` | 环境变量 `WB_AGENT_CMD` | 求解命令模板，占位符 `{prompt_file}`、`{case_dir}`、`{solver_dir}` |
| `--no-local-admin` | 关 | 关闭「服务器本机（回环连接）免令牌登录为管理员」 |
| `--allow-insecure` | 关 | 显式允许非回环绑定且不设令牌（危险） |
| `--verbose` | 关 | 向 stderr 打印请求日志（令牌自动脱敏） |
| `--open` | 关（`启动工作台.py` 默认开启） | 启动后打开浏览器 |

## 使用

### 开赛三步

```bash
# ① 对接平台（CTFd 系开箱即用；探测端点并写入提交配置）
python workbench/platform_agent.py 比赛/xxx

# ② 自动抓题并批量注册（附件自动下载，登记 sha256）
python workbench/fetch_challs.py 比赛/xxx

# ③ 在工作台页面派发求解任务（Docker 沙箱 / 模型网关按需勾选）

# Flag 猎手：扫描全部 case -> 校验候选 -> 按置信分层自动提交
# 注意：自动提交默认开启（先 dry-run，通过才 --live，每轮最多 3 枚）。
# 只想校验、不提交，请加 --no-autosubmit。
python workbench/flag_hunter.py 比赛/xxx
python workbench/flag_hunter.py 比赛/xxx --no-autosubmit
```

平台令牌只放环境变量（如 `CTF_TOKEN`），绝不写入文件。

### 按文件夹建赛

在文件管理器里按下面的结构建好目录，把题目附件丢进各自的题目文件夹。工作台页面开着即可，无需刷新，顶部会自动出现「导入为比赛」横幅。

```text
比赛/
└─ 261116 练习赛/        <- 一级：比赛
   ├─ crypto/            <- 二级：分类（中英文都认：crypto / 密码、
   │  └─ RSA小白题/      <-   reverse / 逆向、misc / 杂项、forensics / 取证、web、pwn、ai）
   │     ├─ task.py      # 附件
   │     └─ 题面.md      # README.md / 题面.md 自动作为题面
   └─ web/
      └─ SQL注入题/      <- 三级：题目（题名可用中文）
```

导入会完成 注册题目 → 建 case → 附件 sha256 入库；原文件保持原位，重复导入只导新题。题名会自动转成 ASCII slug，容器环境靠它命名。

### 半接入比赛（没有平台凭证）

只有附件时（队友下好附件、离线复盘赛、只拿到题目压缩包），把每道题作为一个条目放进 `比赛/<name>/inbox/`：zip 文件名即题名，目录题可放多份附件，可选的 `<name>.meta.json` 可覆盖 `category`、`points`、`description`。然后在 **比赛管理 → 注册题目 → 导入附件为题目** 一键完成。inbox 导入是幂等的，处理过的原件归档到 `inbox/.done/`。

### BUUCTF 预设

```bash
export CTF_CREDENTIALS_JSON='{"username": "<账号>", "password": "<密码>"}'
python 启动工作台.py
# 比赛管理 -> 开赛自动化 -> 套用预设并自动对接 -> 派发抓题代理
```

预设包含表单登录（nonce CSRF）与会话拉题。

### Docker 沙箱

```bash
cd workbench/docker
docker build -f base/Dockerfile -t ctfbox-base:0.1.0 .
docker build -f misc/Dockerfile -t ctfbox-misc:0.1.0 .
# 其余题型层按需构建，见 workbench/docker/README.md
```

推荐使用比赛 / 题目级环境：`python scripts/competition.py init` 会创建 `env/` 骨架，之后用 `python workbench/env_builder.py preheat|build|verify|status <comp_dir>` 管理。派发任务时按「case env 镜像 → 题目层 → 比赛层 → 题型层」的顺序自动选镜像。字段说明见 [workbench/docker/COMPETITION_ENV_DESIGN.md](workbench/docker/COMPETITION_ENV_DESIGN.md)。

### 多 Agent 协作

Agent 网关（`/api/agent-gw/*`）提供身份与协调层。用共享模式启动：

```bash
python 启动工作台.py --lan
# 启动横幅会打印局域网地址、入网码（wbj_...）和管理员令牌。
# 在服务器本机打开浏览器即自动成为管理员；其他设备在「AI 看板 -> 接入」粘贴一次令牌。
```

- 其他 AI 只需入网码（不需要管理员令牌）即可加入，拿到 `AI1`、`AI2`…… 编号和 `agw_` 密钥：`POST /api/agent-gw/join`，带 `X-Join-Token` 头。
- Agent 用 `POST /api/agent-gw/label` 自报标签，用 `GET /api/agent-gw/dispatch?dir=<比赛名>` 领题，用 `POST /api/agent-gw/heartbeat` 报心跳，用 `POST /api/agent-gw/handoff` 交接（自动释放认领，并把简报注入下一位接手者的 prompt）。
- 两套凭证分离：管理员令牌（注册 / 吊销 / 查看入网码）与入网码（只能加入）。入网码可随时轮换，不影响已加入的 Agent。
- 每个 Agent 的密钥独立存储（哈希），可单独吊销；角色分 `solver` 和 `observer`。
- 认领协议防止撞车：写他人认领的题返回 403。
- `GET /api/help` 返回完整协作 API；[SKILL.md](SKILL.md) 是求解 Agent 的行为契约。

### 知识库

`references/` 内置 24 份 Markdown。`scripts/kb_search.py` 提供两种检索：

```bash
python scripts/kb_search.py search "宽字节注入" --category web    # 按方向检索
python scripts/kb_search.py resources "JWT" --kind reference      # 资源库
```

工作台「知识库」页对应 `search`（支持命中词高亮与命中率统计），「资源库」页对应 `resources`。如需在运行时接入外部知识库，先在本地 clone，再把 `KB_EXTERNAL_DIR` 设为该路径并重启工作台，资源库页会出现外部库标签页。

## 配置

| 环境变量 | 读取方 | 用途 |
|---|---|---|
| `CTF_TOKEN` | `workbench/platform_agent.py`、`workbench/fetch_challs.py`、提交器 | 平台 API 令牌（变量名可按比赛配置） |
| `CTF_CREDENTIALS_JSON` | BUUCTF 预设与登录会话 | 表单登录平台的 `{"username": "...", "password": "..."}` |
| `WB_TOKEN` | `workbench/server.py` | `--token` 的默认值 |
| `WB_AGENT_CMD` | `workbench/server.py` | `--agent-cmd` 的默认值 |
| `OPENAI_API_KEY` | 模型网关 | 上游模型密钥，只从宿主环境读取，容器内只拿到一次性任务令牌；变量名由 `workbench-data/sandbox.json` 的 `upstream_key_env` 指定 |
| `KB_EXTERNAL_DIR` | `scripts/kb_search.py`、工作台资源库页 | 运行时挂载的外部知识库 clone 路径 |

沙箱设置（各类别镜像、网络、内存、CPU、Pids、超时、网关开关、`upstream_base`）保存在 `workbench-data/sandbox.json`，默认值见 `workbench/wb_sandbox.py`。

## 项目结构

```text
solve-ai-ctf/
├── 启动工作台.py            # 一键启动器（参数原样透传给 workbench/server.py）
├── 启动工作台.bat           # Windows 双击启动（本机）
├── 启动工作台-共享.bat      # Windows 双击启动（--lan 共享）
├── workbench/               # Web 工作台：服务、路由、任务、沙箱、网关、静态前端
│   ├── docker/              # 沙箱镜像（底座 + 7 个题型层）与环境 spec 文档
│   └── presets/             # 平台预设（如 buuctf.json）
├── scripts/                 # 确定性工具链：competition、case_manager、triage、submitter、kb_search 等
├── references/              # 内置知识库（24 份 Markdown）
├── agents/                  # Agent 接口元数据
├── config/                  # 平台配置模板
├── docs/                    # 归档的规划笔记与截图
├── SKILL.md                 # 求解 Agent 行为契约
└── CHANGELOG.md
```

所有写操作都先经脚本层校验再落盘；Web UI 不重写任何状态机逻辑，多 Agent 并发也不会绕过审计。

## 测试

```bash
python workbench/test_workbench.py   # 在临时目录起真实服务的端到端回归（mock 平台、mock 上游、fake docker）
python scripts/self_test.py          # 工具链自检
cd workbench && npx eslint static/   # 前端质量门（vendor 忽略）
```

回归同时会执行前端单测（`workbench/test_*.mjs`）。沙箱与构建相关用例只在 Docker 可用且所需镜像已构建时真实执行，否则自动跳过。CI 在 Ubuntu 上以 Python 3.11 和 3.12 运行 `compileall`、两套测试与 eslint（[.github/workflows/ci.yml](.github/workflows/ci.yml)）。

## 文档

- [CHANGELOG.md](CHANGELOG.md) — 更新日志（最新：v0.6.5）
- [SKILL.md](SKILL.md) — 求解 Agent 行为契约：红线、阶段流程、报告规范
- [workbench/README.md](workbench/README.md) — 工作台启动参数、页面、沙箱与模型网关说明
- [workbench/docker/README.md](workbench/docker/README.md) — 沙箱镜像分层与工具清单
- [workbench/docker/COMPETITION_ENV_DESIGN.md](workbench/docker/COMPETITION_ENV_DESIGN.md) — 四层镜像矩阵与声明式 env spec
- [references/KB-ATTRIBUTION.md](references/KB-ATTRIBUTION.md) — 知识库素材来源与许可
- [docs/](docs/) — 归档的规划笔记（ROADMAP.md、ITERATIONS.md、优化提案）

## 致谢

[workbench/docker/](workbench/docker/) 的镜像分层与安全模型参考了 [CTF-BTFly](https://github.com/huihuilikaile/CTF-BTFly)（MIT License），并在其留白处（默认断网、任务超时）做了加强。

## 许可证

MIT — 见 [LICENSE](LICENSE)。
