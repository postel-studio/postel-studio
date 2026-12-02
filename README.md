<div align="center">

<img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/01-bot-chat.png" alt="Postel Studio: a Bot conversation, Markdown rendering, and the detail panel" width="880">

<h1>Postel Studio</h1>

<p><b>The repository is the surface. The bots are your colleagues.</b><br>
A local kernel plus one web workbench. You hand work to a bot; it works in <b>its own git<br>
checkout</b> and hands back a candidate diff. Protected actions — <code>git push</code> above all —<br>
are stopped <i>before</i> they run.</p>

[![CI](https://github.com/postel-studio/postel-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/postel-studio/postel-studio/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/postel-studio?color=blue)](https://pypi.org/project/postel-studio/)
[![Python](https://img.shields.io/badge/python-3.12-blue)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

</div>

> Status: **M4 shipped** (`v0.4.3` — schema v13, upgrading in place from `v0.3.0`/v10 and `v0.2.0`/v7
> with `.vN.bak` snapshots; see [the upgrade guide](docs/upgrade-guide.md)).

---

## What it is

Not "an agent in a chat box" — a workbench where the **repository** is the first view:

| | |
|---|---|
| **A repository = a group chat + a code view** | Bots live in the repo, not in a sidebar of your editor |
| **Every Bot has its own checkout** | One Bot may own several (across repos); `workspace` is a pointer that decides the tool root for a run |
| **Actions pass a gate before they run** | The L0–L2+ ladder decides whether it may edit files or push; out-of-scope commands never execute |
| **The human decides** | Candidate diffs, per-round review and integration into `main` are human acts — a Bot only submits a candidate |

It is **not** an IDE plugin, a remote sandbox, or a chat-bot framework. The model is pluggable —
any OpenAI-compatible endpoint.

## How it fits together

```mermaid
flowchart LR
  U[Human<br/>browser] -->|WebSocket frames| K[Local kernel<br/>FastAPI + state root]
  K -->|build a run| R[Bot runtime<br/>tool loop + approval gate]
  R -->|scoped tools| W[git checkout<br/>one per Bot]
  W -->|candidate diff| H[Review / integrate<br/>human decides]
  R -->|one HTTP call| M[(Model provider<br/>OpenAI-compatible)]
  K --- DB[(SQLite<br/>schema v13)]
```

The full path of one request, and which layer may import which, live in the
**[code map](docs/codemap/)** — and CI enforces it.

## What it does today

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/03-group-broadcast.png" alt="Group chat broadcast: no mention means everyone answers"></td>
<td width="50%"><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/02-approval.png" alt="Approval card: allow / don't ask again this run / deny"></td>
</tr>
<tr>
<td><b>A group message is a broadcast</b><br>No mention → every Bot in the group answers. Mention someone → only they do. The composer says which: 「全员 3 个」.</td>
<td><b>Actions stop at the gate</b><br>A high-risk tool call parks: allow / don't ask again this run / deny. The card names the tool and the risk.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/04-repo-code.png" alt="Repository view: real file tree, commits, language breakdown"></td>
<td><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/05-models.png" alt="Settings → model: provider list and default model"></td>
</tr>
<tr>
<td><b>The repository view is real</b><br>File tree, commits, contributors and language shares come from local git and the kernel — nothing is painted on.</td>
<td><b>Models are configured here</b><br>A provider plus each model's capabilities; keys go into the vault and are never echoed back.</td>
</tr>
</table>

<img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/06-bot-panel.png" alt="Bot detail panel: workspace, role, permission, model" width="880">

The Bot's right-hand panel is its record: workspace (which checkout it stands in), role
(manager / worker), permission (L2), model and reasoning level, approval mode. Every row is
clickable and every click is persisted.

## Quick start

```bash
uvx postel-studio serve      # run it from an ephemeral environment
# or install it as a command
uv tool install postel-studio && postel-studio serve
```

The kernel listens on `127.0.0.1` only and picks a free port by default:

```text
Postel Studio 内核 v0.4.3 已启动
  地址     http://127.0.0.1:40905
  健康检查 http://127.0.0.1:40905/api/health
  状态根   /home/you/.postel
Ctrl+C 停止
```

Open that `地址` line, then three steps:

1. **Settings → 模型**: an OpenAI-compatible endpoint (URL + key) and at least one model — or hit
   「获取可用模型」 to probe it for real.
2. **Add a repository** in the left column: click 「浏览…」, pick a directory; it detects the repo
   root, the default branch and the upstream itself.
3. **Create a Bot inside that repository** (it is bound to the repo automatically) and give it work.
   It edits in its own checkout and submits a candidate diff.

No `uv`? `pip install postel-studio` and `postel-studio serve` is the same thing.

## Security model

| Level | May do | Typical use |
|---|---|---|
| `L0` | read only | explore, advise |
| `L1` | edit files, cannot push | the default worker |
| `L2` | edit + push a branch (`git push origin <branch>`) | submit candidates itself |
| `L2+` | plus controlled destructive operations | needs an explicit approval |

Two **orthogonal** axes sit beside it:

- **role** `manager` / `worker` — what a Bot may do to the workbench itself (bots, groups, repos,
  members), never to files;
- **per-repository grants** — effective level = `min(the Bot's ladder, the grant for that repo)`, so
  an L2 Bot granted L1 elsewhere cannot push there.

Protected paths (`.github/`, `LICENSE`, `release/` …) always require a human click.

## Quality

The rule in this repository: **a check that cannot fail is not a check.**

| | |
|---|---|
| `bash scripts/check.sh all` | 3071 tests + mypy strict + ruff + secrets + layer gate + docs + code map |
| Reverse injections | every hard constraint has a "break it and the test must go red" case; if it stays green the test is dead |
| Browser acceptance | 30 scripts, real Chrome + real kernel + real WebSocket; screenshot diff threshold 0.5% |
| Coverage | 89.8% (floor 60%, enforced in CI) |
| Schema | v13, migrations leave `.vN.bak` snapshots and a documented rollback |

`postel-studio doctor` checks the state root, kernel, port, database, repos, git, credentials and
logs — read-only, it creates nothing. `postel-studio backup` writes a verifiable snapshot before an
upgrade, and `restore --check` verifies one before touching your state.

## Layout

```text
src/postel_studio/
├── api/               # kernel: HTTP, WebSocket gateway, frames, services
├── domain/            # entities and pure functions (Repo, Bot, ids, origin normalisation)
├── gitops/            # the only place that spawns git
├── runtime/           # tool loop, approval gate, tool registry (one root per run)
├── storage/           # state root, SQLite schema and migrations
└── web/               # the single-page workbench (no frontend build chain)
tests/                 # real git, real SQLite, real WebSocket frames
tools/acceptance/      # real-browser acceptance (Chrome + puppeteer-core)
scripts/               # quality gates and end-to-end acceptance
docs/                  # design, slice specs, code map
```

## Docs

- **[Code map](docs/codemap/)** — start here to change code: who may import whom, why each module
  is shaped the way it is, and what looks editable but breaks.
- **[Design docs](docs/design/)** — what the product *should* be. When they disagree with the code
  map, source docstrings win and the map gets fixed.
- **[Upgrade guide](docs/upgrade-guide.md)** — backup, upgrade, rollback, with real command output.
- **[Acceptance baseline](docs/design/22-ui-parity-checklist.md)** — 310 executable UI rows.

## Status

M4 is shipped: real providers, group broadcast, multi-checkout workspaces, per-repo grants,
Markdown, approval throttling. M5 is next (import/export, density and language, more remote
adapters). Known gaps are the `todo` / `n/a` rows of the
[checklist](docs/design/22-ui-parity-checklist.md) — not hidden anywhere else.