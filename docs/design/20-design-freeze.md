# 20 · E0 design freeze: decisions closed, checklist, change control (P06)

**Status:** **design frozen 2026-11-30 (signed off by the user); amendment A1 (UI parity 100% + execution model) same day; wave 1 authorized.**

This is the gate for E0 (P01–P06). Once signed off,
runtime/schema/protocol/domain shapes are frozen; changes require an amendment to this document.

## 1. Frozen decisions

| Topic | Decision | Where |
|---|---|---|
| Runtime | Python port of Rakazo's runtime design; no ACP (A01 landed it: `runner.py` + `runtime/loop.py`) | D24, doc 16, [A01](issues/A01-acp-removal.md) |
| Providers | OpenAI Chat Completions compatible + Anthropic Messages + OpenAI Responses | doc 16 §4 |
| Secrets | local vault: AES-256-GCM, master key from OS keyring, fallback machine-bound key file 0600; GitHub token in vault | doc 17 §6, Rakazo `content-keys`/`safeStorage` patterns |
| Remote seam | GitHub adapter → PRP → app; future Gitee/GitCode adapters | D25, doc 17 |
| MCP | built-in loopback Streamable-HTTP MCP server exposing git tools; **external access off by default**, enabled in settings with a bearer token; runtime always uses the internal session | doc 17 §5 |
| GitHub auth | account OAuth: authorization code + PKCE, loopback callback; device-flow fallback; **built-in default client id + user override**; PAT import as escape hatch | doc 17 §6 |
| Tokens | access/refresh tokens only in vault; never in logs/UI/docs; redaction everywhere | doc 17 §8 |
| Markers | bot body `<postel-b-ULID>`; mention = visible plain name + invisible `<postel-m-ULID>`; no `@` emitted | D27, doc 14 |
| Deleted bots | soft delete tombstone; unresolved markers keep visible name + neutral chip; no remote rewrite | doc 14 §5 |
| Review | **default `auto`**, gated by capability, worker permission ≤ L1, protected paths, reviews, main unchanged | doc 19 §4 |
| Protected paths | `.github/workflows/**`, `.github/actions/**`, `LICENSE*`, `NOTICE`, `release/**`, `scripts/release*`, `migrations/**`, `**/*.pem`, `**/*.key`, `**/secrets/**`, `.env*` | doc 19 §4 |
| Dirty worktree | keep dirty + WIP checkpoint; explicit reset only; WIP commits local, squashed before submission (D10) | doc 19 §1 |
| Local adapter | mandatory in M2; full local closed loop without a remote account | doc 17 §4 |
| Budget | `src/` line/file budget retired; reviewability is the size rule | D26, 04 §1 |
| UI parity | **the prototype is the UI acceptance baseline at 100% parity** (D29): every screen, state, dialog, menu, empty/error state, animation and interaction must work on real data | D29, doc 15 §1.1/§6 |
| Execution model | lead reviews/merges, never implements; one slice = one agent + own worktree + own branch + own PR; agents never push `main` | doc 15 §7 |

## 2. Open questions (non-blocking for E0, resolve before the owning slice)

| # | Question | Owner slice | Default until resolved |
|---|---|---|---|
| U30 | Registering/bundling the default GitHub OAuth App | G02/G04 | user-supplied client id works; bundled id added at M3 |
| U31 | `submitReview` (PR review/approve) in scope | G04 | deferred to M5; comments + PR creation only |
| U32 | External MCP OAuth (for non-local clients) | G07 | local bearer token only |
| U33 | Subagent depth | **R01 — resolved 2026-11-30** | **Closed by R01:** cap = 1 level, expressed as `Limits.max_subagent_depth` (default `1`) in `contract.py`; the stub honours it, and scheduler enforcement lands in R08 ([R01 spec](issues/R01-runtime-contracts.md) D6). |
| U34 | Mid-turn steering | **R03 — resolved 2026-11-30** | **Closed by R03:** mid-turn steering is **not** a runtime API — `AgentRuntime` stays `run` + `abort`, and the caller queues the user message for the next turn (the thread/scheduler owns that queue; doc 16 §11's M1 default). True mid-turn steering is a follow-on ([R03 spec](issues/R03-turn-loop.md) D12). |
| U35 | Auto-integration when author = reviewer Bot | V05 | not allowed; distinct maintainer required |

## 3. E0 acceptance checklist

- [x] P01 budget retirement (04/09/PR template/codemap updated; docs green)
- [x] P02 runtime design (doc 16) — contract, events, providers, tools, approvals, sessions, scheduler, acceptance
- [x] P03 PRP/MCP/GitHub OAuth design (doc 17) — types/ops/errors, adapter, MCP server, OAuth, markers
- [x] P04 schema v8 + protocol addendum (doc 18) — migration, tables, indices, RPC caps
- [x] P05 repo/worktree/workstream/submission/review state machines (doc 19)
- [x] P06 decisions closed + change control (this doc)
- [x] Sign-off (user, 2026-11-30): design freeze accepted. Wave 1 is **not started yet** — the user is
  arranging execution; slices start only when the user schedules them.

## 4. Change control

After sign-off:

1. Any change to a frozen decision opens an amendment PR that updates the owning doc **and** this
   table (new row or a revision note), with the affected slices listed.
2. Schema changes after E0 are additive migrations only until M2; destructive changes require a new
   design decision and a backup/rollback test.
3. Protocol changes require a `07` contract update in the same slice and a conformance test update.
4. New slices that are not in [15](15-build-plan-70.md) need a plan amendment first; "small enough to
   sneak in" is not a criterion.
5. The freeze is about *shapes*, not about stopping iteration on copy, spacing or empty states.

### Amendment A1 — 2026-11-30 (user directive, after sign-off)

- **UI parity is a hard gate (D29):** the finished frontend must be 100% like the design prototype,
  fully functional. The prototype is the acceptance baseline, not a reference.
- **Execution model fixed:** the lead reviews/merges and replies on PRs; agents each work in their own
  worktree, own branch and own PR, and notify the lead.
- Affected slices: U01–U09 (acceptance text), Q01/Q05 (clean-install parity re-run), doc 15 §1.1/§6/§7.
- Owner docs updated: [15](15-build-plan-70.md) §1.1, §2 (D29), §6, §7, §9. No schema/protocol shape changed.

## 5. Next after sign-off

Wave 1 (authorized 2026-11-30): R01 first on the runtime lane, D01 on the data lane, G01 on the remote
lane — three disjoint write scopes started in parallel; each next slice starts when its dependencies
are merged. A01 follows R03+R05; D04 follows D01–D03.
