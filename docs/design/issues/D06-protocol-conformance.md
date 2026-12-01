# D06 · Protocol conformance over the shipped RPC/event surface

> Status: shipped (spec-first commit) · branch `feat/d06-conformance` · base `main` `c9a30f610`
> Upstream: [07-api-contract](../07-api-contract.md) (§1.2 envelope, §1.3 error table, §4.14/§4.14.3),
> [18-schema-v8](../18-schema-v8.md) §5, [09-slice-dod](../09-slice-dod.md), D04 + D04b
> Downstream consumers: every UI slice that speaks the frame protocol (U01–U09), and every future
> slice that adds a method, a cap, a topic or an error code.

## 1. What this slice is

A **conformance suite** — tests only, deliberately, because three UI slices were editing
`web/assets.py` while this ran. It proves, over a real kernel and the real WebSocket envelope, that
the shipped surface behaves the way `07` says it does, and it is built so that it **cannot rot
silently**: the method list, the error-code table and the topic whitelist are *derived* from their
sources of truth (the contract document, and the routing/`publish` call sites in `src/`) rather than
retyped. A method, cap, topic or code that ships without conformance evidence fails a named test.

It is **not** a second copy of the per-group suites: `tests/test_rpc_*.py` and
`tests/test_d04b_*.py` own the per-feature detail (they assert individual fields, state machines and
edge cases). D06 owns the *surface*: is every method routed, documented and exercised; does every
documented invalid case answer its documented code; does every registered topic arrive; does the
replay entry equal the live frame; is every code in the table produced by something.

### Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Coverage is derived by **reflection** (AST over `api/gateway.py`, tables parsed out of `07`), never from a hand-written list | A hand-written list is satisfied by "the file I remembered to edit"; the reflection fails when the *shipped* set changes |
| D2 | One kernel, one connection, one ordered **lifecycle** (106 valid cases) instead of 83 isolated tests | The interesting methods need state built by earlier calls (`repoId`, `botId`, `workstreamId`, a parked approval); a lifecycle makes a real product path the fixture |
| D3 | Each check appends to a **named problem list** (`shape` / `code` / `envelope` / `caps` / `topic` / `replay`) and never raises | One seeded defect must turn exactly one check red, with a readable message — the reverse-check harness needs a single node id to point at |
| D4 | Codes/topics that genuinely have **no producer** are declared with the verification and go **stale-fail** | "Not covered" that nobody can see is how a table rots; a declaration that fails when the world changes is evidence |
| D5 | Three seams are injected, all of them composition-root seams the product defines: `provider_factory` (R02 scripted provider), `provider_registry` (a configured model), `github_factory` (G02's loopback fake server) | Everything else is real: uvicorn, WebSocket, SQLite state root, `git`, `LoopRuntime`, R04 tools, R05 approval park |
| D6 | Findings that need a **behaviour change** are reported here (see §6) instead of fixed | D06 is tests-only; the two real gaps it found are each a frozen decision of an earlier slice |

### Files

| File | What it is |
|---|---|
| `tests/protocol_contract.py` | The derivations (`documented_methods`, `routed_methods`, `connection_level_methods`, `publish_call_sites`, `documented_frame_codes`, `code_literals_in_src`), the payload-shape checker, and the named-observation `Wire` |
| `tests/protocol_cases.py` | The case registry: 106 valid requests in lifecycle order + 81 documented refusals, each with the `07` section that documents it |
| `tests/test_protocol_conformance.py` | The 21 checks (§4) |
| `Scripts` | `scripts/evidence/d06.toml` (one file per slice, no shared edits) |

## 2. The derived surface

| Set | Size | Derivation |
|---|---|---|
| Routed methods (`dispatch()`) | **81** | AST: every `if method == "…"` in `api/gateway.py::dispatch` |
| Connection-level methods | **2** (`subscribe`, `thread.subscribe`) | AST: `SUBSCRIBE_METHOD` / `THREAD_SUBSCRIBE_METHOD`, which the handler special-cases before `dispatch()` |
| → methods with a conformance case | **83 / 83** | 106 valid cases; every routed/connection-level name appears at least once |
| Documented method names in `07` (§2 + §4.14) | **87** | markdown tables of `07`, backticked tokens in the method column |
| Documented **and** served | 80 | |
| Documented, declared **not implemented** | 5 (`task.list`, `permission.check`, `memory.charter.set`, `candidate.push`, `candidate.open_pr`) | they must answer `UNKNOWN_METHOD` — asserted |
| Served, **not** in `07`'s method tables | 1 (`system.echo`) | declared exception `ROUTED_OUTSIDE_07`; it is a channel self-check documented in the code map instead (§6 F1) |
| Frame error codes in `07 §1.3` | **25** | the main table only (the process-start / backup tables are explicitly not frame codes) |
| Codes with a producer exercised | **20** | observed: frame errors, M3 task `errorCode`, `refusalCode`, plus the two edge kernels |
| Codes with no reachable producer | **5**, declared in `NO_PRODUCER` | `ADAPTER_TIMEOUT` (contract says so), `SCOPE_VIOLATION` (no literal in `src/`), `PATH_OUTSIDE_ROOT` (internal invariant), `WORKTREE_BUSY`/`WORKTREE_DIRTY` (§6 F2) |
| Registered topics (`KNOWN_TOPICS`) | **17** | `api/frames.py` |
| Topics received by a live subscriber | **16** | one declared producer-less (`agent.tool.updated`, §6 F3) |
| `publish()` call sites scanned | **24** (17 distinct topic literals) | AST over `src/` |

### Coverage matrix (per group)

| Group | Methods served | Valid cases | Documented refusals |
|---|---|---|---|
| `system.*` + `subscribe` | 3 | 3 | — |
| `repo.*` | 10 | 13 | 12 |
| `bot.*` | 6 | 12 | 5 |
| `folder.*` / `group.*` | 11 | 11 | 2 |
| `thread.*` + `thread.subscribe` | 9 | 12 | 10 |
| `run.*` / `session.get` / `model.list` | 7 | 7 | 3 |
| `settings.*` / `agent.*` / `memory.*` / `audit.list` / `task.*` | 14 | 14 | 13 |
| `worktree.*` / `workstream.*` | 7 | 13 | 15 |
| `submission.*` / `review.*` | 8 | 9 | 7 |
| `candidate.*` | 3 (+2 documented-unimplemented) | 3 | 6 |
| `remote.*` | 7 | 7 | 6 |
| *(no such method / `permission.check`)* | — | — | 2 |

(Counts come from the registry itself: `tests/protocol_cases.py`; the suite fails if the totals
disagree with `dispatch()`.)

## 3. What "documented invalid case" means

Every refusal in the registry carries the code `07` promises **and** the section that promises it.
The set covers, per group, the rows of `07 §4.14.3`'s error table (`thread.events` shape/limit,
`worktree.get/reset/acquire`, `workstream.list` scope, `submission.list/get/diff`,
`review.decide/comment`, `submission.integrate`), §4.14.1's caps (`body ≤ 200 000`,
`mentions ≤ 10`, `page ≤ 100`), the M3 per-method tables (§4.1–§4.13: `BAD_CWD`, `NOT_A_REPO`,
`BAD_REF`, `BAD_BASE_REF`, `REPO_NOT_BOUND`, `PERMISSION_DENIED`, `NOT_SUPPORTED`,
`WORKTREE_CONFLICT`, `ALREADY_EXISTS`, `INVALID_PARAMS`), the state-only codes (`BUSY`,
`RUN_BUSY`, `CONTEXT_CONFLICT`), and `UNKNOWN_METHOD` for both "no such method" and the five
documented-but-unimplemented methods.

## 4. Acceptance → test mapping

All nodes are in `tests/test_protocol_conformance.py` unless stated.

| # | Acceptance | Test |
|---|---|---|
| 1 | The routed list is really 81 methods, each reaching one distinct provider | `test_the_routing_scan_sees_the_whole_table`, `test_every_route_reaches_exactly_one_provider` |
| 2 | Every routed method is documented | `test_every_routed_method_is_documented` |
| 3 | Every documented method is routed or declared unimplemented | `test_every_documented_method_is_routed_or_declared_not_implemented` |
| 4 | A method with no conformance case fails the suite | `test_every_method_has_a_conformance_case` |
| 5 | Connection-level methods are not in the routing table | `test_connection_level_methods_are_not_in_the_routing_table` |
| 6 | Every method answers `ok:true` with its documented payload (106 cases, nested objects included) | `test_method_cases_return_the_documented_payload` |
| 7 | Every documented invalid case answers its documented registered code (81 cases) | `test_documented_invalid_cases_return_their_registered_code` |
| 8 | The five unimplemented methods answer exactly `UNKNOWN_METHOD` | `test_documented_not_implemented_methods_refuse_honestly` |
| 9 | Envelope: `ok` semantics, `result == {data, seq}`, error frames without `result` | `test_envelope_follows_the_contract` |
| 10 | Caps enforced at the boundary: page ≤ 100 (over **and** at the limit), body ≤ 200 000, mentions ≤ 10, tree ≤ 1000 with `truncated`, readme ≤ 256 KiB, tool output ≤ 1 MiB / frame ≤ 64 KiB | `test_caps_are_enforced_at_the_contract_limits` |
| 11 | Every `KNOWN_TOPICS` topic arrives at a live subscriber with its documented fields | `test_every_registered_topic_is_emitted_and_received`, `test_the_topic_expectations_cover_the_whitelist` |
| 12 | No `publish()` call site uses a topic outside the whitelist | `test_no_publish_call_site_uses_an_unregistered_topic` |
| 13 | `thread.events` replay `(topic, payload)` equals the live frame for the same run | `test_thread_events_replay_matches_the_live_subscriber` |
| 14 | Persisted events with no live topic report `topic: null` (not a bug) | `test_persisted_events_without_a_live_topic_report_null` |
| 15 | `07 §1.3` == `api/errors.ERROR_TEXT` | `test_error_code_table_matches_the_contract` |
| 16 | Every observed code is registered | `test_observed_error_codes_are_all_registered` |
| 17 | Every registered code has an exercised producer, or a declared reason | `test_every_documented_code_has_an_exercised_producer` |
| 18 | Frame-level rules: `params` not an object, `type != req`, an unaddressable `id` is ignored not answered, an oversized frame closes with 4002, and a kernel without credentials answers `ADAPTER_UNAVAILABLE` | `test_frame_level_envelope_rules_and_adapter_unavailable` |
| 19 | An unexpected failure becomes `INTERNAL` without leaking path/stack/detail, and the connection survives | `test_unexpected_failure_becomes_internal_without_leaking_details` |
| 20 | The suite can fail: four seeded defects, each red in exactly one check | `tests/test_reverse_checks.py` (four `D06 #N` entries, §7) |

## 5. Caps, envelope and replay — how they are exercised

* **Caps** are checked as behaviour, not as constants: `thread.list` at `PageSizeMax` answers
  `ok`, at `+1` answers `INVALID_PARAMS` (and the literal `101` is asserted too, so a relaxed
  constant cannot pass); `repo.tree` runs against a repository with 1001 entries and answers
  `truncated: true` with exactly 1000; `repo.readme` against a 300 KiB README answers
  `truncated: true` under 256 KiB; `thread.send` with a 200 001-character body and with 11 mentions
  answers `INVALID_PARAMS`; `frame_output` is asserted on a >1 MiB string (marker + ≤ 64 KiB) and
  the live `agent.tool.done` frame is measured against the 64 KiB frame cap.
* **Envelope** is asserted on *every* frame the scenario sees (`id` echo, exactly `{data, seq}` or
  `{code, message[, field]}`, `seq` monotonic), plus the four frame-level rules that no method case
  can express (§4 #18).
* **Replay** compares, generically, for every replayed entry with a topic: the entry's `frame` must
  equal one live payload received for the same topic in the same run (JSON-equal after dropping the
  one declared exception, `run.started.createdAt`, §6 F4). It never branches on an event type; the
  only type knowledge is the *two* rule sets derived from `07 §4.14.3`: which event types map to a
  live topic (`PUBLISHED_EVENT_TYPES`) and which two are deliberately not projected
  (`text.delta`/`text.done`).

## 6. Findings — reported, **not** fixed in this slice

Each of these is a real deviation between a frozen contract and the shipped code. None is fixed
here: two are behaviour changes to a frozen decision (D04b D6, doc 16's event payload), and one is a
document outside this slice's write scope. The suite pins each one so that fixing it is visible.

### F1 · `system.echo` is served but absent from `07 §2.1` *(doc gap)*

`api/gateway.py::dispatch` routes `system.echo` (the channel heartbeat/self-check) and the code map
documents it (`docs/codemap/01-overview.md` §2.3, `04-capabilities.md` C7), but `07`'s method tables
do not list it. The suite declares exactly this one exception (`ROUTED_OUTSIDE_07`) so a *second*
undocumented route still fails the check. Fix is one row in `07 §2.1` — outside this slice's write
scope, so it is reported instead.

### F2 · The M4 worktree lifecycle row is unreachable from the RPC surface *(behaviour gap)*

`WorktreeProvider.acquire` (the only writer of a `worktrees` row, v10) is **never called in the
shipped kernel**: the only two call sites of any worktree acquisition are the orchestrator's
(`WorktreeService.acquire`, git-only, no row) and `WorktreeRpc.acquire`, which delegates `main` to
S7 (`D04b D6`) and `purpose:"fix"` creates a git checkout without a row. Consequences, all verified
by this suite and by D04b's own reachability test:

1. `worktree.get` answers `state:"absent"`, `worktreeId:null` after a normal `worktree.acquire`
   (the suite asserts this WS answer before any row exists).
2. `worktree.reset` answers `reset:false` and touches nothing, because it returns before reading
   dirtiness — so `WORKTREE_DIRTY` and `WORKTREE_BUSY` have no reachable producer.
3. `submission.create` answers `WORKTREE_CONFLICT`: `SubmissionService._checkout_of` needs that row.
   With a row, it would still refuse, because the row's branch (S7: `bot/<bot>/workspace`) is not
   the workstream's branch (V03: `bot/<bot>/<workstream-ulid>`). The whole V04/V05 write path
   (`submission.create/get/diff`, `review.start/comment/decide`, `submission.integrate`) therefore
   has no reachable happy path through the RPC surface.

To keep those nine methods under conformance, the suite creates the row **the way a real workstream
acquisition would** (the same `WorktreeProvider.acquire(WorkstreamService.acquire_request(...))`
call the app wiring would make) and then drives everything over the real frame layer. The fix is
routing `worktree.acquire {purpose:"main"}` (or the workstream allocation) through the provider —
a change to D04b D6's frozen decision, so it is reported, not made here.

### F3 · `agent.tool.updated` is registered but never published *(dead topic)*

`07 §4.14.2` and `frames.KNOWN_TOPICS` both carry it; `ToolUpdatedEvent` exists in doc 16 §3's
union, but only `runtime/stub.py` ever constructs one. The R03 loop publishes `agent.tool.started`
and `agent.tool.done` and no progress event, so the topic is subscribable and never arrives. The
suite declares it producer-less (`NO_PRODUCER_TOPICS`) and fails if it starts arriving (stale
declaration). Fixing it means adding a progress event to the loop (R03), not a conformance fix.

### F4 · `thread.events` replay of `run.started` differs from the live frame in `createdAt` *(contract nibble)*

`api/runs.py` publishes `run.started.createdAt` from the **run row's** `created_at`, while
`api/protocol_events.live_frame` re-derives it from the **events row's** `created_at`. Two clocks,
~1 ms apart (measured: live `1796120706.6592722` vs replay `1796120706.6607773`), so "the frame the
subscriber saw" is not byte-identical on replay. Fixing it means persisting the run row's timestamp
inside the event payload — a doc 16 schema change owned by R01/A01 — so D06 declares the one field
(`REPLAY_FRAME_EXCEPTIONS`) and keeps the rest of the comparison strict. The declaration
stale-fails in both directions (field gone → red; any other field drifting → red).

### F5 · Two asymmetric "unknown entity" answers *(ambiguity, not a bug)*

`repo.unbind {repoId: unknown}` answers `ok` with `{removed:false}`, and `session.get {threadId:
unknown}` answers `ok` with `null`, while `repo.get` answers `REPO_NOT_BOUND` and `thread.get`
answers `INVALID_PARAMS`. Both are consistent with each method's documented payload, but `07` does
not say so in one place. The suite asserts the payload (not an error) and this note records why.

## 7. The four seeded defects (proof the suite can fail)

`tests/test_reverse_checks.py` — appended (`D06 #1`–`#4`), each an injection that must turn exactly
its own check red. Raw output (`REVERSE_SHOW_RED=1 uv run pytest tests/test_reverse_checks.py -k D06 -s`):

```text
--- injected: D06 #1：路由表里把 bot.get 改名 → 出现 07 方法表外的路由方法 ---
E       AssertionError: routed methods missing from 07's method tables: ['bot.get.v2']
E         (declared exceptions: ['system.echo'])
FAILED tests/test_protocol_conformance.py::test_every_routed_method_is_documented
1 failed in 0.25s

--- injected: D06 #2：page 上限放宽到 200（契约写的是 ≤ 100，越界必须报错不夹紧） ---
E       AssertionError: thread.messages page ≤ 100: expected INVALID_PARAMS, got None
E         submission.list page ≤ 100: expected INVALID_PARAMS, got None
FAILED tests/test_protocol_conformance.py::test_caps_are_enforced_at_the_contract_limits
1 failed in 1.78s

--- injected: D06 #3：发布一个不在 KNOWN_TOPICS 里的 topic（订阅白名单外的名字没人收得到） ---
E       AssertionError: publish() call sites outside KNOWN_TOPICS: [('api/runs.py', 718, 'run.finished')]
FAILED tests/test_protocol_conformance.py::test_no_publish_call_site_uses_an_unregistered_topic
1 failed in 0.63s

--- injected: D06 #4：发出一个 07 §1.3 表外的错误码（客户端拿到一个没有文案的码） ---
E       AssertionError: the kernel emitted codes outside 07 §1.3: ['BOT_ID_INVALID']
FAILED tests/test_protocol_conformance.py::test_observed_error_codes_are_all_registered
1 failed in 1.82s

4 passed, 182 deselected in 5.35s
```

Two of the four only work because the static derivations read the **imported** package
(`postel_studio.__file__`), not a hard-coded `REPO_ROOT/src` — the harness runs the target test
against a copy of `src/` through `PYTHONPATH`, and a scan pointed at the original tree would have
reported a clean tree while the injected copy was what ran. That was found by the first run of
`-k D06` (two entries stayed green) and is why `protocol_contract._source_root()` exists.

## 8. Executable evidence

```bash
uv run python scripts/evidence.py d06     # digest sha256:… · commands 4 · failed 0
bash scripts/check.sh fast                # lint / format / types / docs / layers / codemap / secrets
bash scripts/check.sh all                 # once, on the final tree (xdist, --dist loadfile)
```

The registry (`scripts/evidence/d06.toml`) runs: the conformance suite, the four seeded defects,
the error-code registry test (07 §1.3 == `ERROR_TEXT`, shared with `test_states`), and the existing
per-group D04/D04b suites that D06 must not break.

## 9. Open questions

| # | Question | Current answer |
|---|---|---|
| Q1 | Should the conformance suite live in `tests/` or in a `scripts/` gate? | `tests/` — it needs a real kernel, real git and real sockets; a gate would be a second, slower CI job for no gain |
| Q2 | `candidate.proposed` is proven on the `EventHub` (real producer, real subscriber) rather than over the WS pump. Is that enough? | Yes for now, and it is stated: a repo-scoped Bot cannot be given `approvalMode:"auto"` over the RPC, so no task run can get a write tool past the approval gate; the WS pump itself is proven by the other 12 topics. When F2 is fixed (row + `auto` reachable), move this topic into the WS scenario |
| Q3 | Do we want the derivation to fail when `07` gains a method row that the kernel does not serve? | It already does: `test_every_documented_method_is_routed_or_declared_not_implemented`. Adding a row without a route or a `NOT_IMPLEMENTED` entry is red |
| Q4 | Should `system.echo` be added to `07 §2.1` (F1)? | Yes, one row; deferred to whoever owns `07` next (this slice must not edit it) |