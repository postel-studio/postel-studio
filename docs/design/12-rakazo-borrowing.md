# 12 · Rakazo borrowing record (what we studied, what we adopt, what stays ours)

**Status:** recorded 2026-11-29, on the M4 design branch. This is an attribution and scope record,
not a code import. Read it together with [`11-m4-workbench-parity.md`](11-m4-workbench-parity.md).

> **A03 note (2026-11-30):** this is a dated decision record. D16's "retire ACP" is now **history
> that happened** — A01 removed the ACP client/session factory ([A01](issues/A01-acp-removal.md)),
> so the paragraphs below that describe ACP as the current boundary are describing the state the
> record reacted to, not today's tree.

Source studied: [Rakazo](https://github.com/elie222/rakazo), Apache-2.0, Copyright 2026 Inbox Zero
Inc., at commit `fd3075a1619f0d8ad4d093d7643bd613205d2d93` (2026-11-29). The repository is a
TypeScript monorepo (~1.26M lines of `.ts`/`.tsx`, 154 Prisma models, seven apps, twelve packages).
It was cloned and read locally; it was not run during this study (the machine had no Docker or
Postgres at the time, and it requires Node 24 + pnpm 12 + Postgres).

## Why this record exists

Postel Studio keeps its Python/uv/SQLite stack. The point of studying Rakazo is to **reimplement**
its product design language and agent-core architecture in our own stack, then add what Rakazo does
not have: the git workbench (worktrees, workstreams, submissions, review policy, maintainer Bot,
fork/main/upstream, loopback-only single user). No Rakazo source is vendored.

Keeping this record explicit matters for three reasons: attribution (Apache-2.0), clean ownership
of what is ours, and a reviewable boundary if someone later copies actual code.

## What we studied

**Design system.** `DESIGN.md` is the normative visual contract: calm, monochrome, primary is ink,
colour only means status or bot identity; semantic tokens rather than values; one token source
(`packages/ui-tokens`), one component layer (`packages/ui-web`, shadcn/Base UI), one chat layer
(`packages/chat-ui`); dark is the default theme; bot identity colours are the only hues in chrome.

**Product model.** Spaces (isolated workspaces with their own bots, chats, memory and computer),
bots with one continuous thread, runs and turns with tool activity, routines, subagents,
approvals (Ask / Auto / Never ask) with non-blocking approval cards, an Activity view, audit, and
provider-neutral computers (Docker, Kubernetes, E2B, local VM, none, …).

**Agent core.** `packages/core` owns bots, threads, runs, routines, messages, memory, skills,
approvals and computers. The agent loop itself lives in `packages/adapters/src/runtime/pi` and
embeds Pi agent core (`@earendil-works/pi-agent-core`) in-process. There is no external agent
protocol hop; the computer is an interface with pluggable providers.

## What Postel adopts (reimplemented, not copied)

| Rakazo idea | Postel adaptation |
|---|---|
| Space as an isolated workspace with bots/chats/memory | **Repo** as the workspace; Bots are repo members |
| Computer (sandbox desktop/browser) | **Git worktree** as the Bot's computer; capabilities are files, git, tests, not a desktop |
| One continuous thread per bot; runs and turns; tool activity | Bot surface conversation: persistent thread, streamed turns, tool cards |
| Approval modes and non-blocking approval cards | **Review policy** (manual / assisted / auto) and **submission review cards** |
| Activity view | **Change inbox** (local submissions), not a second chat list |
| Routines, subagents, memory, skills, MCP | Portable as M5+ ideas: scheduled dispatch, worker/maintainer delegation, charter/memory |
| Monochrome + bot identity colours, semantic tokens, calm density | Visual language for **product surfaces** (Bot tab, inbox, submission, settings) |

A deliberate split still follows from the product's own §3 distinction, but only at the level of
**structure**: the GitHub-shaped reference area keeps GitHub's layout, tab names, component
structure and information architecture (its purpose is parity of behavior and content), while the
**visual language — palette, radii, type rhythm and control sizes — is Rakazo-derived across the
whole prototype**. One shell, one visual system; the clone is recognizable by shape, not by colour.

## What stays original to Postel

- Repo-first shell: the global rail lists repos only; the repo's first tab is Bot; spaces/search/
  chat-list-first navigation is not adopted.
- Git-native work model: workstream branches from `main`, fix branches, submissions (not tasks) as
  the review/integration unit, fast-forward-only integration, maintainer Bot, review policy tied to
  permissions and protected paths.
- Fork/upstream topology and the rule that only `main` can reach upstream.
- Loopback-only single user, SQLite storage, Python kernel, the existing gates and slice DoD.
- The "workspace = the Bot's computer" wording is adopted; the sandbox providers are not.

## First ported surface (prototype)

The whole prototype now runs on this language: `--rk-*`-style values replaced the GitHub/Primer
palette under the existing component vocabulary (`.btn`, `.box`, `.tab`, labels, charts), the
default theme is dark, and bot identity colours are the only hues in chrome. The Bot tab was the
first surface rebuilt from scratch in it: monochrome ink with per-bot identity colours, Rakazo web palette values (dark default),
12–16px radii, the calm type scale, blob-shaped bot avatars, a continuous conversation with tool
activity and approval-style cards, and a right panel of quiet cards. The tokens are implemented as
`--rk-*` CSS variables scoped to the product area of the prototype; the reference area (Code,
Issues, Pull requests, …) keeps its GitHub/Primer tokens. Nothing here is Rakazo source code. The submission page's review thread follows the same language: rounds separated by quiet rules, comment cards with identity avatars, role labels, file-anchor chips and subdued actions.

## Implementation discipline

1. No Rakazo source code is copied. UI is written in our Python-served HTML/CSS/JS; the agent core
   is written in Python.
2. If a future change copies code, text or assets, that material carries Apache-2.0 obligations:
   keep the license and NOTICE, keep per-file headers, and extend this record. Re-derive design
   values rather than copying whole token tables close enough to constitute a copy.
3. Attribution is part of the deliverable: `NOTICE` at the repository root, the README
   acknowledgements, and this document.
4. Rakazo is a design and architecture reference, not a dependency. Nothing in the product may
   require cloning or running Rakazo.

## New decisions recorded here

- **D15 — stay Python, reimplement in our stack.** No TypeScript/Node/Postgres pivot, no fork of
  the Rakazo repository. The studied design and architecture are ported into Python/HTML/CSS.
- **D16 — retire ACP as the agent boundary.** The embedded-runtime model studied in Rakazo (core
  owns threads/runs/tools/approvals; the agent loop runs in-process) replaces the ACP adapter
  layer. M4 keeps rendering the current behavior; the runtime replacement is M5 work, planned in
  issue #43 (impact list, slices, risks and open questions).
  **Update (A03):** the replacement landed earlier than this record assumed — A01 (2026-11-30)
  deleted the ACP client/session factory and routed dispatch to `runner.py` + `runtime/loop.py`
  inside the M4 wave; doc [15](15-build-plan-70.md) is the plan that superseded the M5 timing.

## Facts that could change this record

- Rakazo's licence changed, or the studied commit is superseded in a way that changes the ideas
  above.
- A copy of actual Rakazo code becomes necessary (then the discipline in §Implementation applies).
- The Python reimplementation needs a design value that only exists in Rakazo's code (then derive
  or document, do not copy a source file).
