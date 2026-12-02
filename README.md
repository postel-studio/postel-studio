# Postel Studio

**A repository-first Agent workbench.**

Postel Studio is the control plane for repo-resident bots. Humans dispatch work, review diffs and
sign off; bots live inside the repository, claim work from the repository event stream, and produce
branches, checks and pull requests — not chat replies.

- **Repository is the first view**, not a sidebar of an editor.
- **Bots are first-class citizens** of a repo: identity, memory, isolated git worktree, work log.
- **Pluggable agents**: the product is an agent adapter layer, not another agent kernel.
- **Local execution first**, optional remote sandbox. Git platform agnostic.

> Status: **M4 shipped** (`v0.4.2` — schema v13, upgrading in place from `v0.3.0`/v10 and `v0.2.0`/v7 with
> `.vN.bak` snapshots; see [the upgrade guide](docs/upgrade-guide.md)). A local kernel
> serves a web workbench where you can bind a repository, dispatch work to a Bot, review its
> candidate diffs, and approve a candidate — with crash recovery, a permission gate that blocks
> `git push` before it runs, visible context injection, readable empty/error states, and a
> read-only `doctor`.
> One-command acceptance, **offline and credential-free**: `uv run python scripts/accept_m1.py`
> (M1), `scripts/accept_m2.py` (M2), `scripts/accept_m3.py` (M3). Each drives the real kernel over
> real WebSocket frames with an injected fake model provider, so none of them needs a network, a
> credential or an external program. A real-model round is opt-in — `POSTEL_ACCEPT_REAL_MODEL=1` —
> and prints `SKIP 真模型: …` when it is not requested, never a silent pass.
> Dispatch runs on the in-process native runtime (`runner.py` → `runtime/loop.py`); there is no
> subprocess agent.

## Install

No clone needed: `uvx` installs the published package into an ephemeral environment and runs it.

```bash
uvx postel-studio serve
```

Prefer a persistent install? Let `uv` put the same command on your `PATH` once:

```bash
uv tool install postel-studio
postel-studio serve
```

No `uv` on the machine? `pip install postel-studio`, then `postel-studio serve` is the fallback.
(A repository checkout plus `uv sync` is the Development path below — that is for contributing,
not for installing.)

The kernel listens on `127.0.0.1` only and picks a free port by default (`--port 0`; pass
`--port 7777` to pin one). `postel-studio --version` prints the release you installed. On
`v0.4.2` it prints:

```text
Postel Studio 内核 v0.4.2 已启动
  地址     http://127.0.0.1:40905
  健康检查 http://127.0.0.1:40905/api/health
  状态根   /home/you/.postel
Ctrl+C 停止
```

Open the `地址` (address) line in a browser — that is the workbench: bind a repository in the left
column, then dispatch work to a Bot. `Ctrl+C` stops the kernel; state lives in `$POSTEL_HOME`
(default `~/.postel`).

Something looks broken? `postel-studio doctor` prints one line per check (state root, kernel, port,
DB, bound repos, git, agent, logs, `.env`) with a one-line fix, and exits non-zero only when
something is actually broken. It is read-only: it never creates the state root.

Before upgrading, take a verifiable backup — and get it back with one command:

```bash
postel-studio backup                              # verified snapshot + checksummed manifest
postel-studio restore --check ~/.postel.backups/20261130T060000Z
postel-studio restore ~/.postel.backups/20261130T060000Z   # or state.db.v9.bak to roll back
```

The backup holds the database, the message transcripts and the token-free account file; the vault
(where GitHub tokens live) is deliberately **not** copied. A failed migration rolls back to the
previous schema, and a database written by a newer kernel is refused instead of being written to.
Full procedure with real command output: [docs/upgrade-guide.md](docs/upgrade-guide.md).

## Layout

```text
src/postel_studio/
├── __init__.py        # CLI entry point (serve / doctor / version)
├── api/               # kernel: HTTP routes, WebSocket gateway, frame codec, services
├── domain/            # entities and pure functions (Repo, Bot, ids, origin normalisation)
├── gitops/            # the only place that spawns git (read-only probes)
├── storage/           # state root, SQLite schema/migrations, file IO
└── web/               # the single-page workbench (no frontend build chain)
tests/                 # pytest: real git, real SQLite, real WebSocket frames
tools/acceptance/      # real-browser acceptance (Chrome + puppeteer-core, not in CI)
scripts/               # quality gates + M1/M2/M3 end-to-end acceptance
docs/                  # design notes, slice specs, code map
```

## Code map

To change this code, start at [`docs/codemap/`](docs/codemap/). It is indexed top-down:

| Doc | Answers |
|---|---|
| [README](docs/codemap/README.md) | How to read this map; where to jump for a given goal |
| [01-overview](docs/codemap/01-overview.md) | What exists today, and the path of one request, end to end |
| [02-layers](docs/codemap/02-layers.md) | Who may import whom (with an executable check) |
| [03-modules/](docs/codemap/03-modules/README.md) | One page per module: responsibility, decisions, rejected designs |
| [04-capabilities](docs/codemap/04-capabilities.md) | Find code by what the user can do |
| [05-change-impact](docs/codemap/05-change-impact.md) | Change X, then also check Y |
| [06-pitfalls](docs/codemap/06-pitfalls.md) | Everything that looks editable but breaks |

`docs/design/` says what the product *should* be; `docs/codemap/` says what the code *is*
and why it differs from the plan. When they disagree, source docstrings win — and the
code map gets fixed.

**Updating the code map is a gate, not a suggestion.** Any change under `src/` or `tests/`
without a change under `docs/codemap/` fails `bash scripts/check.sh` and CI
([`scripts/gate-codemap.sh`](scripts/gate-codemap.sh)). The repo's code is written mostly by
agents and reviewed by humans; without the map, the next reader has to read all the source
before judging a diff, however small it is.

## Development

```bash
uv sync                 # create .venv, install (editable)
uv run postel-studio    # run the CLI entry point
uv build                # build sdist + wheel into dist/
```

Naming convention: distribution `postel-studio` (hyphen), importable package `postel_studio`
(underscore) — this mirrors the upstream repo layout.

## Quality gates

```bash
bash scripts/check.sh                 # lint + format + types + tests/coverage + secret scan
uv run python scripts/accept_m1.py    # M1 验收：流式对话 + 工具卡 + 停止（离线，exit 0 + M1 OK）
uv run python scripts/accept_m2.py    # M2 验收：派活→候选→批准（离线，exit 0 + M2 OK）
uv run python scripts/accept_m3.py    # M3 验收：重启恢复/越权拦截/上下文/空态/doctor（离线，exit 0 + M3 OK）
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Design

The product is designed before it is built. Everything below lives in [`docs/design/`](docs/design/):

| Doc | Contents |
|---|---|
| [01-requirements](docs/design/01-requirements.md) | Positioning, 15 settled decisions, permission model, memory layers, integration facts |
| [02-architecture](docs/design/02-architecture.md) | Process model, Cordis-style modules, unified Bot runtime interface |
| [02b-protocol](docs/design/02b-protocol.md) | Frontend↔kernel and kernel↔PI frame contracts |
| [03-ui-spec](docs/design/03-ui-spec.md) | GitHub-faithful repository UI spec |
| [04-task-breakdown](docs/design/04-task-breakdown.md) | Milestones M1–M3, 21 vertical slices |
| [issues/](docs/design/issues/) | One file per slice: background, acceptance, files, tests, prohibitions |
| [prototype/](docs/design/prototype/) | Clickable HTML prototypes (open in a browser) |
| [upgrade-guide](docs/upgrade-guide.md) | User-facing backup → upgrade → restore → rollback, with real command output |

For the code side of the same picture, see the [code map](docs/codemap/).

## Links

- Source: https://github.com/postel-studio/postel-studio (private)
- 中文说明: see [README.zh.md](README.zh.md)
- Language policy (English artifacts, migration plan): [docs/LANGUAGE.md](docs/LANGUAGE.md)

## Acknowledgements

The product design language and agent-core architecture draw on [Rakazo](https://github.com/elie222/rakazo)
(Apache-2.0, Copyright 2026 Inbox Zero Inc.). Ideas were reimplemented in this project's Python
stack; no Rakazo source code is bundled. See [NOTICE](NOTICE) and
[docs/design/12-rakazo-borrowing.md](docs/design/12-rakazo-borrowing.md) for what was borrowed and
what stays original.

## License

[MIT](LICENSE) © 2026 MaoZhiqin
