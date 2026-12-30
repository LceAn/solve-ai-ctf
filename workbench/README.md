# CTF Workbench

参考 [CTF-BTFly](https://github.com/huihuilikaile/CTF-BTFly)（本地源码存档见 `tools/CTF-BTFly-1.3.1-source/`）的工作台形态：题目看板、事件时间线、Flag 人工审核、任务派发与实时输出、系统概况。**纯 Python 标准库 + 原生 JS，零新依赖，离线可用，默认仅绑定 127.0.0.1。**

## 启动

```bash
# 最省事：一键启动（自动选第一个已初始化的比赛并打开浏览器；Windows 也可双击 启动工作台.bat）
python solve-ai-ctf/启动工作台.py

# 或者直接起服务：
python solve-ai-ctf/workbench/server.py            # http://127.0.0.1:8787（仅本机）
python solve-ai-ctf/workbench/server.py --open     # 启动后自动开浏览器
python solve-ai-ctf/workbench/server.py --port 9000 \
  --agent-cmd "python -u {solver_dir}/demo_solver.py {prompt_file}"   # 启用任务派发
```

- 一键启动器把参数原样透传给服务端（`--lan`、`--competition "比赛/xxx"`、`--agent-cmd …`）；单独一个位置参数当作比赛目录：`python solve-ai-ctf/启动工作台.py "比赛/xxx"`。在 `solve-ai-ctf/` 目录里运行时去掉路径前缀即可。
- 端口上已经有工作台在跑时不会再叠一个（多个进程叠占同一端口会让请求落到旧进程，表现为「改了没生效」）——先关掉原来的启动窗口再启动。
- `--agent-cmd`：真实求解命令模板，占位符 `{prompt_file}`（生成的提示词文件）、`{case_dir}`（题目工作区）、`{solver_dir}`（workbench 目录，含空格路径已自动加引号）。未配置时真实启动按钮保持禁用，但仍可运行内置演示 Agent 验证任务链路。
- 首次体验：即使未配置真实 Agent，任务页也可点击「运行演示 Agent」。它只读取生成的提示词并输出三阶段日志，不产生 flag、不调用提交接口；用于验收“派发 → tail → 完成”链路。
- 服务自动扫描 `比赛/*/`（未初始化的目录显示空态）；顶部「当前比赛」下拉切换比赛。页面开着时每 15 秒自动发现 `比赛/` 下新建的文件夹：已初始化的直接进下拉，没初始化的出一条横幅，点一下即可「按文件夹建赛」。

### 多机共享（局域网 / Tailscale，多 AI 协作）

```bash
python solve-ai-ctf/workbench/server.py --lan                            # 一键共享（= 双击 启动工作台-共享.bat）
python solve-ai-ctf/workbench/server.py --host 0.0.0.0 --token <自定义口令>
```

- `--lan` 是最省事的共享方式：绑定 `0.0.0.0`、自动生成**常驻访问令牌**（落在 `workbench-data/lan-token.txt`，重启不换，队员粘贴一次即可），并开启**其他 AI 自助入网**——入网码（`wbj_…`）在「AI 看板」里查看或重置，其他 AI 凭它自助加入，不需要管理员令牌，重置后旧码立即作废。已经是仅本机模式开着时，也可以在「AI 看板」里一键开/关共享，不用重启。
- `--host 0.0.0.0` 时启动横幅**自动列出所有网卡地址**（局域网 192.168.x、Tailscale/WSL 虚拟网卡等），其它机器的 Agent/浏览器直接访问对应地址。
- `--token`（或环境变量 `WB_TOKEN`）开启令牌鉴权：只读接口免登录（队员浏览模式，数据照常看），
  写操作需要管理员会话。**在跑 server 的那台机器上打开页面会自动登录**（`POST /api/auth/local`，只认回环连接；
  `--no-local-admin` 可关闭）；其他设备在「AI 看板 → 接入」里粘贴一次令牌，换成 HttpOnly cookie，
  随用随自动续期——不会再隔 15 分钟集体失效，也不会反复弹窗要口令。
- **多 Agent 协作入口**：`GET /api/help` 返回完整 API 清单与建议协作流程（取提示词 → 登记 attempt/假设 → candidate 推进 → dry-run 由人工放行）。写操作全部经脚本层校验，多 Agent 并发也不绕过审计。
- ⚠ 不设令牌对局域网开放时，同网段可读取全部比赛数据（submit.live 仍需 confirm），启动日志会显著警告。

## 功能页（对照 CTF-BTFly 与老 warroom 面板）

| 页签（侧边栏顺序） | 内容 | 来源 |
|---|---|---|
| 比赛总览 | 切换卡片或紧凑列表，查看进度、分值和尝试记录。点击「待处理」「推进中」「已阻塞」筛选全场。默认待处理优先，也能按分值或题型排序，分组时在组内排序。搜索词、题型和状态按比赛保存。`cases/` 下有 case.json 但未登记的目录单独列出，可一键登记 | BTFly 全部题目 |
| 流程看板 | 每道题当前所处的环节（从新题到已关闭）；点卡片直接进题目工作区 | — |
| 题目工作区 | **10 个子页签**：概览（状态流条 + 题面 + 分诊摘要 + 工作区统计）/ 🤝 协作看板 / 假设阶梯 / 尝试记录（带执行者标签）/ 证据线索 / **排除·失败**（rejected 假设 + 失败尝试，防重复踩坑）/ Flag 历史 / 🖥️ 环境（一键开本题的容器环境）/ **提示词**（continue/fresh/submit/review 四模板 + 一键复制）/ **守则**（SKILL.md 精华） | BTFly 题目工作区 + 老 warroom 七页签 |
| AI 看板 | **多泳道时间线 SVG**：题目事件按类型着色、求解任务为跨度条并带 **Agent 彩色标签**；时间窗 6 小时～30 天，另有「全部时间」。所选窗口里没有活动、但比赛有过活动时，自动切到全部时间并说明最近活动在多久前 | 老 warroom 泳道时间线 |
| Flag 审核 | **🚩 Flag 猎手**（专职代理：一键派发，自主扫描全部 case → 对照 flag 正则校验 → 误报黑名单过滤 → 高置信自动 validated）→ **✅ 可用标志** 区即时展示，每枚带一键提交；**自动提交开关**（默认开）：dry-run 通过即 `--live`，「每轮上限」限制一轮最多实提几枚（默认 3），其余留到下一轮；按比赛分别保存 | BTFly 人工审核门的自动化延伸 |
| 运行任务 | 按命令模板派发求解任务（带**执行者标签**），输出实时 tail、可停止；任务记录持久化于 `workbench-data/`。派发面板里是一张**就绪清单**（求解命令 / Docker 沙箱 / 模型网关），哪项没就绪、要不要处理一眼看清 | BTFly 任务生命周期 + Pi RPC 输出 |
| 时间线 | `events.jsonl` 事件流，**SSE 实时推送**（断线自动重连） | BTFly WebSocket 推送 |
| 排行榜 | 训练仪表盘：技能雷达 / 各方向覆盖率 / 近 7 天活跃。平台已接受的提交**和本地解出的题**都计入——没走自动提交的比赛不再是空白；固定六方向之外、这场比赛里出现的方向（如 ai）同样纳入。默认跟随「比赛管理 → 训练模式」按个人或小组统计，页内也能切换；另有 AI 协作榜（SSE 自动刷新） | — |
| 资源库 | references、writeup 与外部链接的一站式检索：打开即列出全部，输入关键词检索正文；各题目录里的 writeup 也能搜到并直接阅读 | — |
| 知识库 | `kb_search.py` 检索 `references/*.md`；按 case 上下文生成 Agent 提示词 | BTFly 提示词模板 |
| 文档 / WP | `docs/*.md` 渲染（迷你 markdown，支持表格/代码块）；题目页可生成 WRITEUP 草稿；附件（压缩包等二进制）直接下载 | BTFly 解题报告 |
| 文件 / 日志 | case 或整个比赛根目录的只读文件树（按目录逐层展开、可下载）+ 内容查看（二进制给出下载入口，单文件 2MB） | BTFly 文件浏览 |
| 环境 | 比赛环境：四层镜像矩阵 · env spec · Docker 运行态（构建 / 校验 / 预热 / 导出） | — |
| 系统概况 | 执行链路图 + 健康卡（服务/脚本层/self_test/Docker/命令模板/数据统计——数据卡会列出没登记为题目的 case，30s 缓存） | BTFly 系统概况 |
| 连接监控 | 设备连接 · AI 活跃 · 来源 IP（在本页时每 20 秒自动刷新） | — |
| 比赛管理 | **开赛自动化代理**：🔌 自动对接平台（探测 CTFd 系 API → 自动写入提交脚本配置）+ 📥 自动抓题注册（拉列表逐题建 case）——进度均在「运行任务」页实时可见。另有 **注册题目**（常用字段表单 + 附件投料口，`inbox/` 可直接从页面建好）、**训练模式**（自由练习 / 模拟赛 / 复盘，决定排行榜默认按个人还是小组统计）、**难度分级**（逐题 1–5 星，基础分值可直接改）、**运维操作**（重算优先级、重生成看板、导出复盘报告、页内追加比赛事件、本地文档路径） | — |

## Docker 沙箱执行（参考 CTF-BTFly 落地）

派发任务时勾选「Docker 沙箱执行」，求解器不再跑在宿主机，而是进容器：

- **镜像分层全家桶**（`workbench/docker/`，改编自 BTFly 的 MIT 镜像，工具版本沿用其验证清单）：
  `ctfbox-base`（python-slim + 通用 CLI）→ 按题目类别自动选择：`ctfbox-crypto`（john/gmpy2/z3）、
  `ctfbox-pwn`（pwntools/gdb/qemu，运行时自动 `--cap-add SYS_PTRACE`）、`ctfbox-web`（nmap/sqlmap/gobuster）、
  `ctfbox-reverse`（angr/apktool/strace）、`ctfbox-forensics`（volatility3/tshark/yara）、`ctfbox-ai`（AI 安全题型）、`ctfbox-misc`（通用兜底）。
  类别镜像未构建时自动回落默认镜像；题目或比赛 spec 显式指定的镜像缺失则拒绝派发并提示构建（pwn 换 glibc 是灾难，不静默替换）。
- **安全模型**（对齐 BTFly `internal/sandbox/manager.go` 并补上其留白）：
  `--cap-drop ALL` + `--security-opt no-new-privileges` + `--memory/--cpus/--pids-limit` 三限 + 容器名 `ctfwb-sbx-*` 便于对账；**默认 `--network none`**（BTFly 实际用 bridge，我们加严）；**服务端看门狗**超时强制 `docker stop`（BTFly 无任务级超时）。
- **文件交换**：单一 bind mount 双向读写——`case 目录 ↔ /workspace`（附件在 `artifacts/`，产物落回 case 目录）、`workbench 只读 ↔ /solver`；命令模板占位符在沙箱下映射为容器内路径（`{prompt_file}`→`/workspace/scratch/agent-prompt.txt`）。容器 `--rm` 用完即清，无需 docker cp/exec。
- **约束层运行时挂载**：`CLAUDE.md` / `AGENTS.md`（工作区约定 + 红线）与 `.claude/skills/`（题型方法论）从宿主**只读**挂到 `/workspace` 下。
  它们虽然也烤在镜像里，但 case 目录的挂载会把镜像里的 `/workspace` 整个盖住——不挂回去，容器里的 AI 就看不到这套约束。
  好处是改约束文件不用重建镜像；任务沙箱与「题目容器环境」两种模式都生效。
  容器里的 `/workspace` 就是 case 目录：`artifacts/` 附件原件（保持原样）、`scratch/`（沙箱）/ `work/`（题目容器环境）工作区、`WRITEUP.md` 产出。
- **构建**（首次使用前执行一次，走清华源；全家桶约 6.5GB 磁盘）：
  ```bash
  cd solve-ai-ctf/workbench/docker
  docker build -f base/Dockerfile -t ctfbox-base:0.1.0 .
  docker build -f misc/Dockerfile -t ctfbox-misc:0.1.0 .
  docker build -f crypto/Dockerfile -t ctfbox-crypto:0.1.0 .
  docker build -f pwn/Dockerfile -t ctfbox-pwn:0.1.0 .
  docker build -f web/Dockerfile -t ctfbox-web:0.1.0 .
  docker build -f reverse/Dockerfile -t ctfbox-reverse:0.1.0 .
  docker build -f forensics/Dockerfile -t ctfbox-forensics:0.1.0 .
  docker build -f ai/Dockerfile -t ctfbox-ai:0.1.0 .
  ```
  也可以用 `python solve-ai-ctf/workbench/env_builder.py preheat "比赛/xxx"` 按题目的题型预热。
- **配置**：`POST /api/sandbox`（enabled/image/images/network/memory/cpus/pids/timeout_min/cmd/gateway/upstream_base），任务页勾选框旁实时显示 Docker 与镜像状态。

### 模型网关（API key 不下容器，沿用 BTFly modelgateway 思路）

容器内 AI 求解器需要调模型时，勾选「模型网关」派发任务：

1. server 生成**一次性任务令牌**，经 `-e OPENAI_API_KEY=<token>` 注入容器（真实上游 key 只在宿主环境变量）；
2. 容器内 `OPENAI_BASE_URL` 指向 `http://host.docker.internal:<port>/gw/<token>/v1`（此时沙箱自动切 `bridge` 网络）；
3. server 的 `/gw/<token>/…` 路由校验令牌后**流式转发**到上游（`sandbox.json` 的 `upstream_base` + 环境变量密钥），并按令牌记账（请求数/字节数）；
4. 任务结束（done/failed/lost）令牌自动撤销。

```bash
# 网关所需环境变量
export WB_UPSTREAM_BASE="https://api.openai.com"     # 或自建中转
export OPENAI_API_KEY="sk-..."                        # 真实 key 只存宿主
```

- 停止沙箱任务 = `docker stop`（区别于宿主任务的信号终止）。

## Flag 自主闭环（猎手 → 可用标志 → 提交）

```
比赛开始 → 点「启动猎手扫描」（或经任务系统定时派发）
  → flag_hunter.py：扫描全部 case → 对照题目 flag 正则自主校验（误报黑名单兜底）
  → 高置信候选自动 validated → 前端「✅ 可用标志」即时展示
  → 人工点「提交…」走 dry-run 预览后放行；或开启「自动提交」由猎手直接 dry-run→--live（每轮上限）
```

- **自动提交默认开启**（按比赛分别保存，「Flag 审核」页的开关可关）。每枚候选先 dry-run，通过才 `--live`；一轮最多实提「每轮上限」枚（默认 3），其余留到下一轮。猎手自己验证、但上一轮因超出上限或平台限速没提成的候选，下一轮会继续提；遇到平台限速会等够间隔再提。人工或求解代理点过「校验通过」的候选不归猎手管，仍由人在页面上逐枚放行。
- 提交脚本即 `scripts/submitter.py`：平台适配器（`config/platform.template.json`）+ 滑动窗口限速 + flag 哈希去重，猎手只是它的调用方。
- 猎手是确定性脚本（`workbench/flag_hunter.py`，零依赖可独立运行）；需要真正"读题解题"的 AI 智能体，用题目页「提示词」的 submit 模板派发任务即可，产出的候选同样汇入本闭环。命令行单独跑时同样是默认实提——只想扫描校验、不提交，加 `--no-autosubmit`：
  ```bash
  python solve-ai-ctf/workbench/flag_hunter.py "比赛/xxx" --no-autosubmit   # 只校验
  python solve-ai-ctf/workbench/flag_hunter.py "比赛/xxx" --max-live 3       # 默认：自动提交
  ```
- 安全层级：误报黑名单 → 正则校验 → dry-run 预览 → 每轮上限（默认 3）→ submitter 限速与去重。每层都可独立拦截。

## 开赛自动化（对接 → 抓题 → 解题 → 提交 全链路）

比赛开始后的标准节奏，每一步都有专职代理与实时进度（「运行任务」页看输出流）：

```
① 🔌 自动对接平台（platform-agent）
   探测 CTFd 系 API → 写入 platform 段（列表/提交端点）→ 提交脚本即就绪
② 📥 自动抓题（chall-agent）
   拉取题目列表 → 逐题自动注册 case；配好题目详情端点时附件自动下载并登记 sha256，
   否则提醒手动放入 artifacts/
③ ⚡ 派发求解（solver 任务，可选 Docker 沙箱 + 模型网关）
④ 🚩 Flag 猎手（自动提交默认开启）→ 🎉 全局 toast 报喜
```

- 前置：环境变量设置平台令牌（如 `CTF_TOKEN`，见比赛管理页显示的变量名）
- 代理均为确定性脚本：`workbench/platform_agent.py`、`workbench/fetch_challs.py`，可独立 CLI 运行
- 平台形态由 `workbench/platform_adapters.py` 的适配器提供：`competition.json` 的 `platform.adapter` 写 `"ctfd"` 或 `"buuctf"` 即可用各自的缺省端点（BUUCTF 预设见 `workbench/presets/buuctf.json`，凭据只走环境变量 `CTF_CREDENTIALS_JSON`）。其它平台对照 `config/platform.template.json` 填列表端点后，抓题代理即可工作

## 架构约定

- **server.py 只做两件事**：读 JSON 数据文件渲染 API；把写操作以 list-argv 子进程转发给 `solve-ai-ctf/scripts/` 既有脚本。校验、状态机、限速、去重都在脚本里，UI 不重写。逻辑按模块拆在 `wb_*.py`（路由 / 任务 / 动作 / 沙箱 / 网关 / 容器环境），`server.py` 只是入口。
- **子进程输出统一 UTF-8**：工作台按 UTF-8 读任务日志和动作结果，启动时给 Python 子进程补 `PYTHONIOENCODING=utf-8`（用户自己设过的不动），任务输出页的中文在中文 Windows 上不再乱码。
- **时间按本地时区显示**：`case.json` / `events.jsonl` / `submissions.jsonl` 里存的是 UTC（`…+00:00`），页面统一经 `static/timefmt.js` 转成浏览器本地时间再显示；不带时区的时间串（任务启动时间等按本地时间写的）原样显示。
- **安全**：默认仅 127.0.0.1；路径防目录穿越；动作白名单 + 枚举二次校验；`submit.live` 需显式 `confirm:true`；凭证只走环境变量；共享模式务必配 `--token`。
- **数据不变**：artifacts 不可变；UI 写操作全部经脚本落盘。

## 测试

```bash
python solve-ai-ctf/workbench/test_workbench.py   # 临时目录起真实服务跑全量回归（含 mock 平台、mock 上游、fake docker；装了 Docker 时多跑沙箱冒烟）
python solve-ai-ctf/scripts/self_test.py          # 既有脚本回归
```

回归同时会跑前端单测（`workbench/test_*.mjs`）和 eslint，并核对 README 与实现是否一致（页签、镜像清单、默认值）。

## 路线图（对照 CTF-BTFly 还没做的）

- Windows 原生沙箱（BTFly 2.7.2 的 sandbox-broker/runner 方案）——目前没有 Docker 的机器只能宿主直跑
- MCP Server 绑定与 Tool Pack 管理
- 按 token 计的模型用量统计（网关目前只按任务令牌记请求数与字节数）
