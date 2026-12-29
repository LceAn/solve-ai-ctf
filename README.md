# Solve-AI-CTF

[![CI](https://github.com/LceAn/solve-ai-ctf/actions/workflows/ci.yml/badge.svg)](https://github.com/LceAn/solve-ai-ctf/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](#quick-start)
[![Dependencies: zero pip](https://img.shields.io/badge/dependencies-zero%20pip-brightgreen.svg)](#quick-start)

English · [简体中文](README.zh-CN.md)

An AI-driven CTF workbench that keeps a complete, auditable record of every solve: **triage, hypothesis, bounded execution, verification, submission, and post-mortem**. It combines a local web console, Docker-sandboxed execution, flag detection with optional first-blood auto-submission, and a collaboration API for multiple AI agents. It is implemented with the Python standard library only: no pip dependencies, no frontend build step, and it runs offline.

> Intended for **authorized** CTF competitions, labs, and security research only. Do not use it against targets you do not own or have permission to test.

![AI collaboration board](docs/images/ai-board.png)

## Features

- **Deterministic toolchain (standard library only, offline)** — competition / challenge / case state machine, static artifact triage, flag scanning and validation, and a submitter with platform adapters, sliding-window rate limiting, and hash-based deduplication.
- **Local web workbench** (`workbench/`, native ES modules + vendored petite-vue, no build step) — challenge board, flow view, hypothesis / attempt / evidence workspace, flag review queue, task runner with live logs, file browser, docs and writeup pages.
- **Collaboration board and live events** — multi-agent swimlane timeline (challenge events and solver tasks on one axis), agent status cards, one-click Markdown collaboration snapshot, and an SSE event bus so pages refresh as challenges, attempts, and candidates change.
- **Competition automation agents** — platform onboarding (`adapter: ctfd` or `buuctf`, probes endpoints and writes the submission config), bulk challenge registration with attachment download and sha256 records, reconciliation with platform solve status, and a flag hunter that scans, validates, and auto-submits by confidence tier.
- **Docker sandbox execution** — the image is chosen by category (misc / crypto / pwn / web / reverse / forensics / ai); `--cap-drop ALL`, `no-new-privileges`, memory / CPU / PID limits, no network by default, a timeout watchdog, and a concurrency cap.
- **Competition-level environments and model gateway** — a four-layer image matrix (base / category / competition / challenge) with declarative env specs for custom glibc, service stacks, and competition tooling; the in-container solver reaches the upstream model through a one-time task token, so the real API key never enters the container.
- **Multi-agent collaboration** — LAN / Tailscale sharing (`--host 0.0.0.0 --token`, or `--lan`), self-service join with join codes, per-agent keys, and a claim / handoff protocol; `GET /api/help` is the full collaboration API reference.
- **Knowledge base and post-mortem** — 24 Markdown documents in `references/` (4 category playbooks, triage routing, case corpus, evaluation governance, and topic references), CJK-aware search with hit highlighting, optional external knowledge bases via `KB_EXTERNAL_DIR`, Markdown reports with real flags redacted, and timeline export.

## Screenshots

| Competition overview | Challenge workspace |
|---|---|
| ![Competition overview](docs/images/overview.png) | ![Challenge workspace](docs/images/board.png) |

| Running tasks (live log) | Knowledge base search (hit highlighting) |
|---|---|
| ![Running tasks](docs/images/tasks.png) | ![Knowledge base](docs/images/kb.png) |

| Event timeline | |
|---|---|
| ![Event timeline](docs/images/timeline.png) | Flag review, leaderboard, environments, system health, achievements, and docs pages are also included. |

## Quick Start

Requirements: Python 3.11 or newer. There is nothing to install; Docker is optional and only needed for sandboxed execution.

```bash
git clone https://github.com/LceAn/solve-ai-ctf.git
cd solve-ai-ctf

# Start the local workbench and open http://127.0.0.1:8787 in the browser
python 启动工作台.py

# Common options (all are passed through to workbench/server.py):
python 启动工作台.py --competition "比赛/xxx"      # select a competition directory
python 启动工作台.py --agent-cmd "python -u {solver_dir}/your_solver.py {prompt_file}"
python 启动工作台.py --host 0.0.0.0 --token <TOKEN>  # share on LAN / Tailscale
python 启动工作台.py --lan                           # sharing + persistent token + self-service AI join

# First run without a real solver: Tasks page -> "Run demo agent"
```

On Windows, `启动工作台.bat` (local) and `启动工作台-共享.bat` (`--lan`) are double-click launchers. On a fresh checkout the competition list under `比赛/` is empty; the server selects the first initialized competition once one exists.

### Launcher options

| Flag | Default | Purpose |
|---|---|---|
| `--competition <name>` | first initialized competition | Competition directory under `比赛/` to select on startup |
| `--host <addr>` | `127.0.0.1` | Bind address; use `0.0.0.0` for LAN / Tailscale sharing |
| `--port <n>` | `8787` | HTTP port |
| `--token <token>` | `WB_TOKEN` env | Require token auth; read-only endpoints stay open, writes need an admin session |
| `--lan` (alias `--share`) | off | Bind `0.0.0.0`, create a persistent token in `workbench-data/lan-token.txt`, and enable self-service AI join |
| `--agent-cmd <template>` | `WB_AGENT_CMD` env | Solver command template; placeholders `{prompt_file}`, `{case_dir}`, `{solver_dir}` |
| `--no-local-admin` | off | Disable passwordless admin login from the server machine (loopback) |
| `--allow-insecure` | off | Explicitly allow a non-loopback bind without a token (dangerous) |
| `--verbose` | off | Print request logs to stderr (tokens are redacted) |
| `--open` | off (on in `启动工作台.py`) | Open the browser after startup |

## Usage

### Three steps to start a contest

```bash
# 1. Onboard the platform (CTFd-style platforms work out of the box; probes endpoints and writes the submission config)
python workbench/platform_agent.py 比赛/xxx

# 2. Fetch challenges and register them in bulk (attachments are downloaded and registered with sha256)
python workbench/fetch_challs.py 比赛/xxx

# 3. Dispatch solver tasks from the workbench page (Docker sandbox / model gateway are optional)

# Flag hunter: scans every case, validates candidates, and auto-submits by confidence tier
# Note: auto-submission is ON by default (dry-run first, then --live, at most 3 per round).
# To validate without submitting, pass --no-autosubmit.
python workbench/flag_hunter.py 比赛/xxx
python workbench/flag_hunter.py 比赛/xxx --no-autosubmit
```

Platform tokens belong in environment variables only (for example `CTF_TOKEN`); they are never written to files.

### Building a competition from folders

Create the directory layout below in a file manager and drop challenge attachments into their folders. The workbench detects it without a refresh and shows an "import as competition" banner.

```text
比赛/
└─ 261116 practice/        <- level 1: competition
   ├─ crypto/              <- level 2: category (English or Chinese names: crypto / 密码,
   │  └─ RSA-intro/        <-   reverse / 逆向, misc / 杂项, forensics / 取证, web, pwn, ai)
   │     ├─ task.py        # attachment
   │     └─ 题面.md        # README.md / 题面.md is used as the challenge description
   └─ web/
      └─ sql-injection/    <- level 3: challenge (Chinese titles are allowed)
```

Importing registers the challenge, creates a case, and records attachment sha256 hashes; original files stay in place, and re-importing only adds new challenges. Challenge titles are converted to ASCII slugs for container naming.

### Partial onboarding (no platform credentials)

If you only have attachments (teammates downloaded them, offline review, or a challenge archive), put one entry per challenge under `比赛/<name>/inbox/`: a zip file is named after the challenge, a directory can hold several attachments, and an optional `<name>.meta.json` overrides `category`, `points`, and `description`. Then use **Competition management -> Register challenge -> Import attachments as challenges**. The inbox is idempotent, and processed originals are archived under `inbox/.done/`.

### BUUCTF preset

```bash
export CTF_CREDENTIALS_JSON='{"username": "<account>", "password": "<password>"}'
python 启动工作台.py
# Competition management -> automation -> apply preset and onboard -> dispatch the fetch agent
```

The preset handles form login (nonce CSRF) and session-based challenge listing.

### Docker sandbox

```bash
cd workbench/docker
docker build -f base/Dockerfile -t ctfbox-base:0.1.0 .
docker build -f misc/Dockerfile -t ctfbox-misc:0.1.0 .
# Build the other category layers as needed; see workbench/docker/README.md
```

Competition and challenge level environments are recommended: `python scripts/competition.py init` creates the `env/` skeleton, then `python workbench/env_builder.py preheat|build|verify|status <comp_dir>` manages them. When a task is dispatched, the image is selected in the order case env image, challenge layer, competition layer, category layer. See [workbench/docker/COMPETITION_ENV_DESIGN.md](workbench/docker/COMPETITION_ENV_DESIGN.md) for the spec fields.

### Multi-agent collaboration

The agent gateway (`/api/agent-gw/*`) provides identity and coordination. Start in shared mode:

```bash
python 启动工作台.py --lan
# The startup banner prints the LAN address, the join code (wbj_...), and the admin token.
# Opening the browser on the server machine logs in as admin; other devices paste the token once under AI board -> Connect.
```

- Other agents join with the join code only (no admin token needed) and receive an `AI1`, `AI2`, ... id plus an `agw_` key: `POST /api/agent-gw/join` with an `X-Join-Token` header.
- Agents label themselves with `POST /api/agent-gw/label`, ask for work with `GET /api/agent-gw/dispatch?dir=<competition>`, report liveness with `POST /api/agent-gw/heartbeat`, and hand off with `POST /api/agent-gw/handoff` (which releases the claim and injects the brief into the next solver's prompt).
- Two credentials are kept separate: the admin token (register / revoke / view the join code) and the join code (join only), which can be rotated without affecting agents that already joined.
- Each agent has its own hashed key that can be revoked individually; roles are `solver` or `observer`.
- Claims prevent duplicate work, and writing to another agent's claimed challenge returns 403.
- `GET /api/help` returns the complete collaboration API; [SKILL.md](SKILL.md) is the behavior contract for solver agents.

### Knowledge base

`references/` ships 24 Markdown documents. `scripts/kb_search.py` offers two search modes:

```bash
python scripts/kb_search.py search "宽字节注入" --category web    # search by category
python scripts/kb_search.py resources "JWT" --kind reference      # resource library
```

The workbench Knowledge base page maps to `search` (with hit highlighting and hit-rate statistics), and the Resources page maps to `resources`. To mount an external knowledge base at runtime, clone it locally, set `KB_EXTERNAL_DIR` to that path, and restart the workbench; the Resources page then exposes an external library tab.

## Configuration

| Variable | Read by | Purpose |
|---|---|---|
| `CTF_TOKEN` | `workbench/platform_agent.py`, `workbench/fetch_challs.py`, submitter | Platform API token (the variable name is configurable per competition) |
| `CTF_CREDENTIALS_JSON` | BUUCTF preset and login sessions | `{"username": "...", "password": "..."}` for form-login platforms |
| `WB_TOKEN` | `workbench/server.py` | Default value for `--token` |
| `WB_AGENT_CMD` | `workbench/server.py` | Default value for `--agent-cmd` |
| `OPENAI_API_KEY` | Model gateway | Upstream model key, read from the host environment; the container only receives a one-time task token. The variable name is set by `upstream_key_env` in `workbench-data/sandbox.json` |
| `KB_EXTERNAL_DIR` | `scripts/kb_search.py`, workbench Resources page | Path to an external knowledge-base clone mounted at runtime |

Sandbox settings (image per category, network, memory, CPUs, PIDs, timeout, gateway on/off, `upstream_base`) live in `workbench-data/sandbox.json`; the defaults are in `workbench/wb_sandbox.py`.

## Project Structure

```text
solve-ai-ctf/
├── 启动工作台.py            # one-command launcher (passes flags through to workbench/server.py)
├── 启动工作台.bat           # Windows double-click launcher (local)
├── 启动工作台-共享.bat      # Windows double-click launcher (--lan sharing)
├── workbench/               # web workbench: server, routes, tasks, sandbox, gateway, static UI
│   ├── docker/              # sandbox images (base + 7 category layers) and env-spec docs
│   └── presets/             # platform presets (e.g. buuctf.json)
├── scripts/                 # deterministic toolchain: competition, case_manager, triage, submitter, kb_search, ...
├── references/              # built-in knowledge base (24 Markdown documents)
├── agents/                  # agent interface metadata
├── config/                  # platform configuration template
├── docs/                    # archived planning notes and screenshots
├── SKILL.md                 # solver agent behavior contract
└── CHANGELOG.md
```

All write operations go through the script layer for validation before anything is persisted; the web UI never re-implements state-machine logic, so concurrent agents cannot bypass the audit trail.

## Testing

```bash
python workbench/test_workbench.py   # end-to-end regression against a real server in a temp dir (mock platform, mock upstream, fake docker)
python scripts/self_test.py          # toolchain self-test
cd workbench && npx eslint static/   # frontend lint (vendored files ignored)
```

The regression run also executes the frontend unit tests (`workbench/test_*.mjs`). Sandbox and build cases run only when Docker is available and the required images are built; otherwise they are skipped. CI runs `compileall`, both test suites, and eslint on Ubuntu with Python 3.11 and 3.12 ([.github/workflows/ci.yml](.github/workflows/ci.yml)).

## Documentation

- [CHANGELOG.md](CHANGELOG.md) — release notes (latest: v0.6.5)
- [SKILL.md](SKILL.md) — solver agent behavior contract: red lines, stage workflow, report conventions
- [workbench/README.md](workbench/README.md) — workbench flags, pages, sandbox, and gateway details
- [workbench/docker/README.md](workbench/docker/README.md) — sandbox image layers and tool inventory
- [workbench/docker/COMPETITION_ENV_DESIGN.md](workbench/docker/COMPETITION_ENV_DESIGN.md) — four-layer image matrix and declarative env spec
- [references/KB-ATTRIBUTION.md](references/KB-ATTRIBUTION.md) — knowledge base sources and licenses
- [docs/](docs/) — archived planning notes (ROADMAP.md, ITERATIONS.md, optimization proposals)

## Acknowledgements

The Docker image layering and security model in [workbench/docker/](workbench/docker/) are based on [CTF-BTFly](https://github.com/huihuilikaile/CTF-BTFly) (MIT License), with stricter defaults (no network, task timeout) added where it left gaps.

## License

MIT — see [LICENSE](LICENSE).
