# A03 — Docs/codemap sweep: ACP must not be described as the live agent path

**Slice:** A03 (doc [15](../15-build-plan-70.md) §3.3 "ACP removal", §4 E2; doc [20 §1](../20-design-freeze.md)).
**Depends on:** A01 (ACP client/session factory removed, merged `e03152c`; `main` at `4b32a5d` when this
slice branched).
**Branch:** `docs/a03-acp-sweep`.
**Write scope:** `docs/`, `README.md`, `README.zh.md`. **Not in scope:** `src/`, `tests/`,
`tools/`, `scripts/` — A01 already moved the code, A02 owns the acceptance scripts, and this slice
must not weaken a test to make a sentence true.

## 1. User-visible acceptance

A03 is the slice where **the documentation stops lying about how a Bot runs**. A01 deleted
`src/postel_studio/agent/` and routed dispatch through `runner.NativeSessionFactory` →
`LoopRuntime`; the dated design record correctly keeps the history, but several *current-tense*
pages still describe an ACP subprocess handshake, `opencode acp`, `POSTEL_ACP_COMMAND`, a
`test_acp_detect.py` DOM contract and a 30-second handshake. A reader who believes those pages
cannot find the code, and a reviewer cannot tell "removed on purpose" from "forgotten".

> After A03: `grep -i 'acp\|opencode'` over `docs/` returns **only** (i) dated decision records
> carrying a `A03 历史标记` banner or an inline `（历史：A01 已移除）` qualifier, (ii) the
> `acp-legacy` **data** value with its read-time-mapping explanation, and (iii) test/acceptance
> harness files that are explicitly out of this slice's write scope.

| # | Acceptance criterion |
|---|---|
| A03-A1 | **No page describes ACP as the current agent path.** Every `acp`/`opencode` hit in `docs/`, `README.md`, `README.zh.md` is classified in §2 and either rewritten to the native composition (provider registry + OpenAI adapter + `LoopRuntime` + `ToolRegistry` + `RuleApprovalGate`/`InMemoryApprovalPark`, sessions via R06), or marked historical with a link to [A01](A01-acp-removal.md). The §4 command proves it mechanically. |
| A03-A2 | **The interception surface is described as it now is.** `07 §4.11` (`agent.list`/`agent.capabilities`) documents the native payload (`agentKind: "native"`, `protocolVersion: "native/1"`, `elapsedMs` = real elapsed, no subprocess, no network, no `POSTEL_ACP_COMMAND`), and `07 §4.10`/`§1.3` describe cancellation and `ADAPTER_*` codes in native terms. |
| A03-A3 | **The architecture/protocol/UI pages match the tree.** `02 §1/§2/§3/§6`, `02b §1/§4`, `01 §6`, `03-ui-spec §4.5/§4.6`, `05 §3.3/§5` and `04-task-breakdown §4/§6` no longer advertise an `agent-acp` channel, an ACP handshake, or `opencode` as the integration path; they name the in-process runtime and today's real constraint (no agent subprocess at all). |
| A03-A4 | **Historical records stay honest, not deleted.** Dated decision records (`12`, `13`, `15`, `20`, `design/README`, the `S9/S10/S14/S15/S16/S19/S20` slice specs) keep their text and gain a banner/inline qualifier where a reader could mistake it for current behaviour. No history is rewritten and no number changes. |
| A03-A5 | **Codemap truth.** The deleted `agent/` module page stays deleted; `03-modules/runner.md` and `03-modules/run-spec.md` describe the two modules A01 added; the module index and the README tree list no deleted module; `05-change-impact`/`06-pitfalls` changes are **additive only** (one A03 row, one new pitfall entry). |
| A03-A6 | **`acp-legacy` is documented as data, not a path.** `18 §2.2`, `D03`, `D04a`, `state.md`, `storage-db.md` and `runner.md` say the same thing: a stored historical value, mapped at read time by `provider_for_new_run`, never rewritten, never executed as ACP. |

## 2. Classification of every hit

Method: `grep -rin 'acp\|opencode' docs/ src/ tools/ scripts/ README.md README.zh.md` on
`4b32a5d`, then every line read in context. Classes:

| class | meaning |
|---|---|
| **(a) keep-historical** | dated decision record / shipped-slice record / post-mortem. Text stays; a marker or inline qualifier is added where it could be misread as current. |
| **(b) rewritten** | present-tense text that presents ACP as the live path. Rewritten to the native runtime. |
| **(c) legitimate-data** | a *value* (`acp-legacy`), a fixture, or test/acceptance harness that is not documentation prose and is outside this slice's write scope. Kept and explained. |

### 2.1 Documentation (47 files)

| File | hits | class | action |
|---|---|---|---|
| `docs/design/07-api-contract.md` | 9 | **b** | `§4.11` rewritten to the native payload (no subprocess, no `POSTEL_ACP_COMMAND`, `agentKind: native`, `native/1`); `§4.10` cancellation table and `§1.3` `ADAPTER_*` descriptions rewritten in native terms |
| `docs/design/02-architecture.md` | 11 | **b** | `§1` process diagram + `§2` module table drop the `agent-acp` channel; `§3` interface is the in-process runtime contract; `§6.1` becomes "no agent subprocess" with a pointer to `runner.py` |
| `docs/design/02b-protocol.md` | 6 | **b** | `§1` layer ② row and its "must stay ACP over stdio" constraint rewritten (layer ② is now in-process, nothing to standardise); `§4` becomes a historical note on the retired transport |
| `docs/design/01-requirements.md` | 11 | **b** | D6/D7 annotated as superseded by D16/D24 + A01; `§6.1` measurement table and `§6.3` channel table rewritten to the native runtime; `§6.5` keeps its rule with the native event vocabulary |
| `docs/design/03-ui-spec.md` | 2 | **b** | `§4.5` agent card: no 30 s handshake, no `ADAPTER_TIMEOUT` copy, DOM contract names the live test (`tests/test_agents_native.py`) not `test_acp_detect.py`; `§4.6` cancellation no longer claims an ACP measurement |
| `docs/design/04-task-breakdown.md` | 5 | **b** | `§0` v1 note marked historical; S9 row rewritten to "native runtime"; `§6` prohibition re-worded (the `if agent == "opencode"` example is gone with `agent/`) |
| `docs/design/05-security.md` | 2 | **b** | `§3.3` no longer says "ACP 命令"; the literal-argv rule now points at `tools/process.py` (the only process shell); `§5` supply-chain row for an ACP agent marked historical |
| `docs/design/11-m4-workbench-parity.md` | 5 | **b** | D16's "M4 keeps the current ACP-backed behaviour" is false since A01; rewritten to record that the runtime replacement landed in the M4 wave (D24 supersedes D16's timing) |
| `docs/design/README.md` | 5 | **b** | verification section marks the OpenCode/DSH ACP rows as historical probes; the 15-row description is unchanged |
| `README.md` | 2 | **b** | acceptance prerequisite re-worded: the M2/M3 scripts are the ACP-era harness (needs `opencode`), A02 rewrites them onto the fake provider; nothing in the product path needs `opencode` |
| `README.zh.md` | 1 | **b** | same sentence as `README.md` |
| `docs/codemap/02-layers.md` | 7 | **b** | `§2` S9 narrative marked as "appeared then removed"; `§6` prohibition example rewritten (no `if agent == "opencode"` branch exists to copy); the struck-through `agent/` rows keep their A01 notes |
| `docs/codemap/04-capabilities.md` | 7 | **b** | C19 already native; the M2 收口 card now says the script still needs `opencode` **and** that A02 rewrites it; S9/S16 rows keep their A01 rewrite notes |
| `docs/codemap/03-modules/domain.md` | 2 | **b** | `permission.py` row + S16 section: it is the retired opencode rule translator (no caller since A01) — labelled dead path, with the live equivalent (`runner.policy_for`) named |
| `docs/codemap/03-modules/README.md` | 1 | **b** | same `permission.py` row in the index |
| `docs/codemap/01-overview.md` | 2 | **a** | already says A01 deleted the subprocess; the struck-through row gains the word 历史 + A01 link |
| `docs/codemap/03-modules/agents.md` | 4 | **a** | A01-aware; no change needed (verified) |
| `docs/codemap/03-modules/orchestrator.md` | 4 | **a** | A01-aware ("ACP 调用从此不在事件循环上" is history); verified |
| `docs/codemap/03-modules/runner.md` | 5 | **a** | A01-aware, describes the live composition root; verified |
| `docs/codemap/03-modules/run-spec.md` | 4 | **a** | A01-aware ("ACP 时代 `stopReason`" is history); verified |
| `docs/codemap/03-modules/runtime.md` | 1 | **a** | "去 ACP 之后的那条线" is history; verified |
| `docs/codemap/03-modules/state.md` | 6 | **c** | `acp-legacy` data value + read-time mapping; text already says "历史值"; no change |
| `docs/codemap/03-modules/storage-db.md` | 1 | **c** | `provider='acp-legacy'` fold; no change |
| `docs/codemap/README.md` | 1 | **a** | "ACP 在 A01 被删除（`run_spec`/`runner` 取代）"; verified, no change |
| `docs/codemap/05-change-impact.md` | 2 | **a** | both rows already A01-aware; **additive only**: one A03 row (a doc claiming ACP is live) |
| `docs/codemap/06-pitfalls.md` | 15 | **a** | T42 (the `acp-legacy` trap) and T60 (AST proof) stay; the retired `U18/U19/U21/U22` table rows keep their ACP text and gain a 历史 note; **additive only**: one new pitfall (docs drift after a deletion) |
| `docs/design/12-rakazo-borrowing.md` | 2 | **a** | D16 record; inline `（历史：A01 已移除）` |
| `docs/design/13-rakazo-protocol.md` | 3 | **a** | "the boundary the ACP adapter used to be" is already past tense; banner added |
| `docs/design/15-build-plan-70.md` | 18 | **a** | the plan itself; `§3.3` steps ticked with A01/A02/A03 status, `§4 E2` rows get a status column note |
| `docs/design/15-build-plan-70-epics.drawio` | 1 | **a** | the E2 node label; diagram kept as the frozen plan |
| `docs/design/18-schema-v8.md` | 2 | **c** | `agent_kind` fold → `provider='acp-legacy'`; data definition, no change |
| `docs/design/20-design-freeze.md` | 1 | **a** | "no ACP" is the frozen decision; correct as-is |
| `docs/design/issues/A01-acp-removal.md` | 44 | **a** | the record of the removal itself |
| `docs/design/issues/D01-schema-v8.md` | 1 | **a** | one sentence naming the replacement context |
| `docs/design/issues/D03-bots-remote-schema.md` | 4 | **c** | `agent_kind = 'opencode'` fixture + `acp-legacy` fold; migration data |
| `docs/design/issues/D04a-state-normalization.md` | 4 | **c** | AC7: the `acp-legacy` review AC |
| `docs/design/issues/D04-rpc-core.md` | 1 | **a** | ACP removal listed under out-of-scope |
| `docs/design/issues/R08-scheduler.md` | 1 | **c** | skip-reason ledger (real-model/opencode gates of the day) |
| `docs/design/issues/S9-agent-detect.md` | 37 | **a** | banner `A03 历史标记` (this slice); body untouched |
| `docs/design/issues/S10-dispatch-run.md` | 11 | **a** | banner |
| `docs/design/issues/S11-candidate-emerge.md` | 1 | **a** | banner |
| `docs/design/issues/S14-m2-acceptance.md` | 10 | **a** | banner |
| `docs/design/issues/S15-restart-recovery.md` | 2 | **a** | banner |
| `docs/design/issues/S16-permission-gate.md` | 18 | **a** | banner |
| `docs/design/issues/S17-context-visible.md` | 1 | **a** | banner |
| `docs/design/issues/S19-doctor.md` | 1 | **a** | banner |
| `docs/design/issues/S20-m3-acceptance-release.md` | 6 | **a** | banner |

### 2.2 Code, tests, tooling (30 files — outside this slice's write scope)

| File group | hits | class | why it may keep the word |
|---|---|---|---|
| `src/postel_studio/domain/state.py` | 9 | **c** | `PROVIDER_ACP_LEGACY` + `provider_for_new_run` — the read-time mapping A03 documents |
| `src/postel_studio/domain/permission.py` | 5 | **c** | retired rule translator; dead path (no caller) but deleting it is `src/` work, not this slice |
| `src/postel_studio/runner.py`, `run_spec.py`, `orchestrator.py`, `api/agents.py`, `api/app.py`, `diagnostics.py`, `domain/models.py`, `storage/db.py` | 16 | **c** | docstrings explaining *what was removed and why*; A01's own regression guards read them |
| `tests/` (9 files) | 21 | **c** | `test_a01_no_acp.py` (the invariant itself), `test_runner.py`/`test_bot_identity.py` (`acp-legacy` data), `test_agents_native.py` (`acp-stdio` is rejected), `test_reverse_checks.py` (injection), `test_accept_m2.py` (`POSTEL_ACP_COMMAND` negative case), `test_recovery.py`/`test_dispatch.py`/`test_schema_v10.py` (historical comments). **Do not touch tests.** |
| `tools/acceptance/` (8 `.mjs`/`.py`) | 37 | **c** | browser acceptance scripts of the M2 era; A02/U lane own them |
| `scripts/accept_m2.py`, `accept_m3.py`, `check-spec-first.py` | 29 | **c** | the ACP-era acceptance harness + the slice-prefix regex that must accept `A`; A02 owns the rewrite |

## 3. What "rewritten" means (the vocabulary to use)

A stale sentence is replaced by the **actual composition** A01 shipped — never by a vaguer
sentence. The facts a rewritten paragraph may assert:

- A dispatched task builds a `RunSpec`; the injected `SessionFactory` (`runner.NativeSessionFactory`)
  turns it into a `NativeSession` that feeds `RunRequest` into `postel_studio.runtime.loop.LoopRuntime`.
- The provider comes from the registry-selected `(provider, model)`; `runner.ProviderConfig.from_env()`
  reads `POSTEL_PROVIDER`/`POSTEL_MODEL`/`POSTEL_BASE_URL`/`POSTEL_API_KEY` (fallbacks
  `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`) **at run time, not at boot**; the only adapter is
  `runtime/openai_chat.py`.
- Tool surface: `ToolRegistry` rooted at that run's worktree; approval: `RuleApprovalGate` +
  `InMemoryApprovalPark`; audit: `runner.RunAudit` → existing `audit.jsonl` (`source="runtime"`).
- Sessions/transcripts: R06 (`runtime/session.py`, `runtime/store.py`, `storage/run_store.py`).
- Stored `provider='acp-legacy'` / `NULL` **history** is mapped by
  `domain.state.provider_for_new_run` for new runs and never rewritten.
- The app boots with **no** model credentials and **no** network; a run without credentials fails
  `ADAPTER_UNAVAILABLE` (07 §1.3, no new code).
- There is **no** agent subprocess: no `opencode`, no `POSTEL_ACP_COMMAND`, no handshake, no
  30-second deadline. `agent.capabilities` answers locally in microseconds.

## 4. Re-runnable acceptance command

Part 1 — **no documentation prose presents ACP as the live path** (dated slice records are checked
by Part 2 instead of by this filter):

```bash
cd "$(git rev-parse --show-toplevel)" && \
! grep -rniE '\b(acp|opencode)\b' docs/ README.md README.zh.md \
    --exclude='15-build-plan-70-epics.drawio' \
  | grep -vE 'acp-legacy|acp-stdio|A01|A02|A03|历史|historical|已删|已移除|移除|删除|退役|removed|retire|不再|取代|replaced|legacy|既往|曾' \
  | grep -vE '^docs/design/issues/(S9|S10|S11|S14|S15|S16|S17|S19|S20)-' \
  && echo "A03 OK: no page describes ACP as the current agent path"
```

Expected: prints `A03 OK: …`. A hit printed instead is a sentence to fix (or to qualify inline).

Part 2 — **every ACP-heavy dated record carries the supersession banner**:

```bash
for f in S9-agent-detect S10-dispatch-run S14-m2-acceptance S16-permission-gate \
         S20-m3-acceptance-release; do
  grep -q 'A03 历史标记' "docs/design/issues/$f.md" || { echo "missing banner: $f"; exit 1; }
done && echo "A03 OK: dated records carry the banner"
```

Part 3 — **the removed module is still removed from the map** (no page, no index row, no tree leaf):

```bash
! grep -rn '03-modules/agent\.md\|\[agent\](agent\.md)' docs/ && \
test ! -e docs/codemap/03-modules/agent.md && \
echo "A03 OK: the deleted agent/ page is not in the map"
```

## 5. Acceptance → test mapping

| Acceptance | Proof |
|---|---|
| A03-A1 | §4 Part 1 + Part 2 commands (run and pasted in §8); `bash scripts/check.sh docs` |
| A03-A2 | read-back of `07 §4.11` against `src/postel_studio/api/agents.py` (payload keys, `native/1`, no subprocess) |
| A03-A3 | read-back of `02 §1`, `02b §1/§4` against `src/postel_studio/api/app.py` composition and `runner.py`; `bash scripts/check.sh docs` |
| A03-A4 | §4 Part 2; `git diff --stat` shows no deletion of history (only additions of banners and in-place rewrites) |
| A03-A5 | §4 Part 3; `03-modules/runner.md` / `run-spec.md` symbol tables read back against `runner.py` / `run_spec.py` (`bash scripts/check.sh docs` validates the line numbers) |
| A03-A6 | `grep -rn 'acp-legacy' docs/` — every hit names `provider_for_new_run` and says 历史/读时映射 |
| all | `bash scripts/check.sh all` green (docs gate, codemap gate: this branch changes no `src/`/`tests/`, so the codemap gate must still pass by "no code change") |

## 6. Boundary matrix (where a reader could be misled)

| # | Boundary | Expected after A03 |
|---|---|---|
| B1 | a reviewer greps for `opencode` to find the agent integration | only historical records, the acceptance harness (pending A02) and the `acp-legacy` data value |
| B2 | a reader implements "the ACP channel" from `02b §4` | §4 says the transport is retired and names the in-process seam instead |
| B3 | a reader copies the `agent.list` JSON from `07 §4.11` | the example is the native payload (`agentKind: "native"`, `protocolVersion: "native/1"`) |
| B4 | a UI dev re-implements the "30 秒握手" copy from `03-ui-spec §4.5` | §4.5 says the answer is instant and the timeout code is no longer produced |
| B5 | a reader takes `D16` ("M5 work") as the schedule | D16 is marked superseded-in-timing by D24 + A01 |
| B6 | a reader takes `acp-legacy` as a provider to re-enable | every mention says it is a stored historical value mapped at read time |
| B7 | a reader looks for the `agent/` module page | it does not exist; `runner.md`/`run-spec.md` are the pages |
| B8 | a reader runs the M2 acceptance and sees `opencode` | `README` says that is the ACP-era harness, and A02 rewrites it |

## 7. Open questions

1. **`domain/permission.py` is unreferenced after A01** (the S16 rule translator; the native gate is
   `runner.policy_for`). Deleting it is a `src/` change with test/codemap consequences, so A03 only
   documents it as a retired path. Follow-up: a cleanup slice should delete it (and its index row)
   or re-point it — either way `gate-layers.py` loses an entry.
2. **`tools/acceptance/*.mjs` and `scripts/accept_m2.py`/`accept_m3.py` still drive `opencode`.**
   They are the A02 slice's deliverable; A03 documents the state instead of half-editing scripts.
3. **`03-ui-spec §4.5` and the page copy** (`assets.py` still says "正在握手（最多 30 秒）…",
   `ADAPTER_TIMEOUT` copy). A01 spec §7 assigned that to the U lane; A03 records it as a known
   inaccuracy with an owner instead of silently describing the page as correct.
4. **`docs/design/15-build-plan-70-epics.drawio`** is a checked-in diagram; its E2 node keeps the
   frozen plan wording (a diagram edit is not a doc sweep and would churn a binary-ish file).

## 8. Evidence

Filled in before the final commit.
