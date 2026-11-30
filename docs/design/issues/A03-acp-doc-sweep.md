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

### 2.1 Documentation (50 files reviewed, 48 still contain the words; counts = raw `acp|opencode` occurrences today)

| File | hits | class | action taken |
|---|---|---|---|
| `docs/design/07-api-contract.md` | 12 | **b** | `§4.11` rewritten to the native payload (`agentKind: native`, `protocolVersion: "native/1"`, `command: []`, flags from config, no subprocess/network/`POSTEL_ACP_COMMAND`); `§4.11a` keeps the S9 handshake as an explicitly historical sub-section; `§1.3` `ADAPTER_*` rows and `§4.10` cancellation table rewritten in native terms |
| `docs/design/02-architecture.md` | 11 | **b** | header A03 note; `§1` diagram now system → model provider (no `opencode acp` box); `§2` module table drops `agent-acp`/`agent-pi`, adds `runtime`+`runner`; `§3` interface replaced by the `AgentRuntimeEvent` union + `abort`; `§6.1` "native runtime" + `§6.2` "external agent: historical, never landed"; `§9` debt rows re-worded |
| `docs/design/02b-protocol.md` | 7 | **b** | header note; `§1` layer ② row is now "same process, no protocol boundary" and the "must stay ACP over stdio" constraint is replaced by "no invented agent-subprocess protocol"; `§4` retitled "historical (deleted in A01)" with closing paragraph; `§5` streaming wording |
| `docs/design/01-requirements.md` | 27 | **a+b** | header note; D6/D7 struck through with `历史`; `§6` gets a "this whole section is history" banner (the new `opencode` hits come from that banner + the untouched measurement table); `§6.3` channels struck; `§6.5` retitled "Agent 与 Git 的边界"; `§7` MVP bullet rewritten |
| `docs/design/03-ui-spec.md` | 4 | **b** | header note; `§4.5` agent card: `loading` copy, `ready` payload, error table (no `ADAPTER_TIMEOUT`), DOM contract now names `tests/test_agents_native.py`; `§4.5` interaction bullets; `§4.6` cancellation sentence |
| `docs/design/04-task-breakdown.md` | 4 | **b** | header note; `§0` v1 wording neutralised; DAG node + `§4` S9 row annotated; `§6` prohibition (`if agent == "<product>"`) and mock rule re-worded |
| `docs/design/05-security.md` | 5 | **b** | header note; `§3.3` no longer says "ACP 命令" (literal-argv rule, `runtime/tools/process.py` named); `§5` supply-chain row struck + a model-provider row added |
| `docs/design/11-m4-workbench-parity.md` | 6 | **b** | header note; interrupt path is `NativeSession.cancel()`; D16's "M4 keeps ACP-backed behaviour / M5 work" corrected (A01 landed it in the M4 wave); two tables amended |
| `docs/design/README.md` | 8 | **b** | fact-baseline section split into current probes vs "historical probes (A03)"; the design-doc index table keeps its wording |
| `docs/design/12-rakazo-borrowing.md` | 7 | **a** | header A03 note (the `opencode` hits are from that note) + D16 status update |
| `docs/design/13-rakazo-protocol.md` | 5 | **a** | header A03 note; D16 "is implemented as of A01"; the "no ACP" reuse bullet gains the Postel module names |
| `docs/design/15-build-plan-70.md` | 25 | **a** | A03 note in §0; `§3.3` gets a status paragraph (1/2 A01 done, 3 A02, 4/5 A03); E2 A03 row records completion; §11 checklist item points at this spec; `rg` → `grep` (rg is not installed here) |
| `docs/design/15-build-plan-70-epics.drawio` | 1 | **a** | frozen plan diagram, untouched |
| `docs/design/18-schema-v8.md` | 2 | **c** | `agent_kind` fold → `provider='acp-legacy'`; one word qualified ("ACP-era kind") |
| `docs/design/20-design-freeze.md` | 2 | **a** | Runtime row notes A01 landed it + links A01 |
| `docs/design/issues/A01-acp-removal.md` | 73 | **a** | "Historical by nature" note; body untouched (it *is* the removal record) |
| `docs/design/issues/A03-acp-doc-sweep.md` | 96 | **a** | this spec |
| `docs/design/issues/D01-schema-v8.md` | 1 | **a** | one word ("historical ACP agent plumbing") |
| `docs/design/issues/D03-bots-remote-schema.md` | 5 | **c** | `agent_kind = 'opencode'` fixture + `acp-legacy` fold: migration data |
| `docs/design/issues/D04a-state-normalization.md` | 6 | **c** | AC7: the `acp-legacy` review criterion |
| `docs/design/issues/D04-rpc-core.md` | 1 | **a** | ACP removal listed under out-of-scope |
| `docs/design/issues/R08-scheduler.md` | 2 | **a** | "ACP-era" qualifier on the skip ledger |
| `docs/design/issues/S9-agent-detect.md` | 57 | **a** | `A03 历史标记` banner; body untouched |
| `docs/design/issues/S10-dispatch-run.md` | 18 | **a** | banner |
| `docs/design/issues/S11-candidate-emerge.md` | 7 | **a** | banner |
| `docs/design/issues/S14-m2-acceptance.md` | 17 | **a** | banner |
| `docs/design/issues/S15-restart-recovery.md` | 10 | **a** | banner |
| `docs/design/issues/S16-permission-gate.md` | 27 | **a** | banner |
| `docs/design/issues/S17-context-visible.md` | 7 | **a** | banner |
| `docs/design/issues/S19-doctor.md` | 7 | **a** | banner |
| `docs/design/issues/S20-m3-acceptance-release.md` | 12 | **a** | banner |
| `docs/codemap/01-overview.md` | 2 | **a** | both rows already A01-aware; struck-through row re-worded to keep it history |
| `docs/codemap/02-layers.md` | 8 | **a+b** | S9 paragraph marked 历史 + "no agent subprocess, no handshake"; `§6` prohibition example neutralised; the struck `agent/` rows keep their A01 notes |
| `docs/codemap/03-modules/README.md` | 1 | **b** | `permission.py` index row marked "no caller since A01" |
| `docs/codemap/03-modules/agents.md` | 5 | **a** | already A01-native (`acp-stdio` only as "historical row is not parsed") |
| `docs/codemap/03-modules/diagnostics.md` | 1 | **b** | `check_agent()` row + "why static probing" section rewritten to `ProviderConfig.from_env()` |
| `docs/codemap/03-modules/domain.md` | 5 | **b** | `permission.py` row + S16 section marked **retired (no caller since A01)** with the live equivalent named |
| `docs/codemap/03-modules/gateway.md` | 0 | **b** | thread-pool rationale no longer claims a 30 s agent handshake (kept the U20 history) |
| `docs/codemap/03-modules/orchestrator.md` | 4 | **a** | three inline mentions qualified as 历史 |
| `docs/codemap/03-modules/run-spec.md` | 4 | **a** | already A01-aware |
| `docs/codemap/03-modules/runner.md` | 8 | **a** | already A01-aware (the live composition root) |
| `docs/codemap/03-modules/runtime.md` | 1 | **a** | "去 ACP 之后的那条线" → "历史：A01 去掉 ACP 之后的那条线" |
| `docs/codemap/03-modules/state.md` | 7 | **c** | `acp-legacy` data value + read-time mapping (kept) and `permission.py` note |
| `docs/codemap/03-modules/storage-db.md` | 1 | **c** | `provider='acp-legacy'` fold |
| `docs/codemap/04-capabilities.md` | 17 | **b** | C19 already native; M2 card gets an "ACP-era harness, A02 rewrites it" banner + two rows qualified; S9/S16 rows keep their A01 notes |
| `docs/codemap/05-change-impact.md` | 7 | **a** | **additive only**: one A03 row |
| `docs/codemap/06-pitfalls.md` | 42 | **a** | **additive only**: A03 banner over the U-ledger (history stays verbatim) + new entry **T64** (docs drift after a deletion) |
| `docs/codemap/README.md` | 2 | **b** | tree gains `run-spec.md` + `runner.md` leaves; coverage table gains a `run_spec.py`+`runner.py` row |
| `README.md` | 6 | **b** | status note rewritten: the M2/M3 harnesses are ACP-era, the product path never involves `opencode`; the `accept_m2` comment in the gates block qualified |
| `README.zh.md` | 4 | **b** | same note in Chinese |


**Totals (50 doc files reviewed):** 27 **a** (keep-historical) + 2 **a+b** (mostly historical,
one section rewritten) + 16 **b** (rewritten) + 5 **c** (legitimate-data). Of the 30 non-doc files
that still contain the words, **all 30 are `c`** and none is in this slice's write scope.

### 2.2 Code, tests, tooling (30 files — all `c`, none in this slice's write scope)

| File group | hits | class | why it may keep the word |
|---|---|---|---|
| `src/postel_studio/domain/state.py` | 11 | **c** | `PROVIDER_ACP_LEGACY` + `provider_for_new_run` — the read-time mapping this slice documents |
| `src/postel_studio/domain/permission.py` | 5 | **c** | retired opencode rule translator: no caller since A01 (documented as retired in `domain.md`); deleting it is `src/` work |
| `src/postel_studio/run_spec.py` / `runner.py` / `api/agents.py` / `api/app.py` / `orchestrator.py` / `diagnostics.py` / `domain/models.py` / `storage/db.py` | 17 | **c** | docstrings explaining *what was removed and why*; A01's regression guards read them |
| `tests/` | 57 in 10 files | **c** | `test_a01_no_acp.py` (the invariant itself), `test_runner.py`/`test_bot_identity.py` (`acp-legacy` data), `test_agents_native.py` (`acp-stdio` rejected), `test_reverse_checks.py` (injection), `test_accept_m2.py` (`POSTEL_ACP_COMMAND` negative case), `test_recovery.py`/`test_dispatch.py`/`test_schema_v10.py` (historical comments). **Do not touch tests.** |
| `tools/acceptance/` (7 files) | 44 | **c** | browser acceptance scripts of the M2 era; A02 + U lane own them |
| `scripts/accept_m2.py`, `accept_m3.py`, `check-spec-first.py` | 30 | **c** | the ACP-era acceptance harness + the slice-prefix regex that must accept `A`; A02 owns the rewrite |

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

## 4. Re-runnable acceptance commands

Part 1 — **no unqualified mention of ACP survives outside a file that is marked historical.**
This is the honest form of "no page presents ACP as the live path": a line may mention ACP only if
it also carries a qualifier (`历史`/`historical`/`A01`/`acp-legacy`/`ACP-era`/`removed`/`不再`/`没有`…),
or if it lives in a file that carries an `A03` banner / `Historical by nature` note (the dated
records: this page, [A01](A01-acp-removal.md), the S9/S10/S11/S14/S15/S16/S17/S19/S20 slice specs,
`12`/`13`/`15`/`README.md`).

```bash
set -u
QUAL='acp-legacy|acp-stdio|ACP-era|ACP 时代|A01|A02|A03|历史|historical|已删|已移除|移除|删除|退役|removed|retire|不再|没有|取代|replaced|legacy|既往|曾|时代|原稿|no ACP|不含|test_a01_no_acp|never|不需要'
MARK='A03 历史标记|A03 历史标注|A03 note|A03 说明|A03 标注|Historical by nature|历史'
fail=0
for f in $(grep -rliE '\b(acp|opencode)\b' docs/ README.md README.zh.md \
             --exclude='15-build-plan-70-epics.drawio'); do
  if grep -niE '\b(acp|opencode)\b' "$f" | grep -vE "$QUAL" | grep -q .; then
    if ! grep -qE "$MARK" "$f"; then
      echo "FAIL 未标注历史的 ACP 提及：$f"
      grep -niE '\b(acp|opencode)\b' "$f" | grep -vE "$QUAL" | head -3 | sed 's/^/       /'
      fail=1
    fi
  fi
done
[ "$fail" = 0 ] && echo "A03 OK: every unqualified ACP mention lives in a file marked historical"
```

Expected today: `A03 OK: every unqualified ACP mention lives in a file marked historical`.

Part 2 — **every ACP-heavy dated record carries the supersession banner**:

```bash
for f in S9-agent-detect S10-dispatch-run S11-candidate-emerge S14-m2-acceptance \
         S15-restart-recovery S16-permission-gate S17-context-visible S19-doctor \
         S20-m3-acceptance-release; do
  grep -q 'A03 历史标记' "docs/design/issues/$f.md" || { echo "missing banner: $f"; exit 1; }
done && echo "A03 OK: dated records carry the banner"
```

Part 3 — **the removed module is still absent from the map** (no page, no index row, no tree leaf):

```bash
! grep -rn '03-modules/agent\.md\|\[agent\](agent\.md)' docs/ --exclude='A03-acp-doc-sweep.md' \
  && test ! -e docs/codemap/03-modules/agent.md \
  && echo "A03 OK: the deleted agent/ page is not in the map"
```

Part 4 — **the docs gate** (links, anchors, `#L` refs, module line tables, inline `file.py:NNN`):

```bash
bash scripts/check.sh docs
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
