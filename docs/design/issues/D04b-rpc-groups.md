# D04b · Deferred RPC groups, `thread.events`, tool output and the settings consumers

- **Milestone** M4 · **Deps** D04 (RPC core, merged `4b32a5d`), D04a (state, merged), V02–V06 (repo
  domain services, merged), U02 (chat, merged), U07 (settings, merged) · **Priority** P0 ·
  **Lane** C (data/protocol)
- **Plan amendment**: D04 shipped the RPC *core* and deferred four method groups because their
  services did not exist ([D04 §4](D04-rpc-core.md#4-deferred-to-d04b-explicit-list)). V02–V05 have
  since merged, so this slice registers them. It also closes the two protocol gaps U02 and U07
  reported against D04 (`thread.events`, `agent.tool.done.output`) and gives U07's two orphan
  settings keys a real consumer.
- **User path**: reload the page → the conversation restores **messages and tool cards** (the diff
  card keeps its real patch, an approval card keeps its decision); the Inbox/PR tab lists real
  submissions with real per-state counts; opening a submission shows its rounds, comments, diff and
  why auto-integration is or is not allowed; deciding, commenting and integrating are real kernel
  actions; the Workspace panel can read one Bot's worktree row (state, lease, dirty), create the
  workstream's fix checkout, and explicitly discard a dirty checkout with the discarded hash shown;
  the settings dialog's theme and default approval mode are values the **kernel** holds, and a new
  Bot inherits the app's approval default.

This document is the contract. Field names, method names, error codes and payload shapes below are
frozen once this commit lands (09 §1.1). Open questions are in §9.

## 1. Background

Three sources, one slice:

1. **D04's deferred list.** `worktree.get/reset`, `workstream.*`, `submission.*`, `review.*` answered
   `UNKNOWN_METHOD` because V02–V05 did not exist. They exist now (`gitops/worktree_provider.py` +
   `storage/worktree_store.py`, `workstream_service.py`, `submission_service.py`,
   `integration_service.py`), each with a frozen typed surface and each spec explicitly assigning
   the **frames, payload casing, `ERROR_TEXT` and gateway wiring to D04b** (V02 §2/§10, V03 §2/§10,
   V04 §2/§10, V05 §2/§10).
2. **U02 §8.1: no `thread.events`.** `thread.messages` returns messages only, so tool cards, approval
   cards and diff cards are **live-only** after a reload. D04 persists every runtime event to
   `events` *before* publishing it (D19 rule 1), so the rows are already there; the read frame is a
   thin addition.
3. **U02 §7 D-i / U07 §7.1–§7.2:** `agent.tool.done` carries no `output`, so a diff card would have
   to fabricate its patch (U02-S08 stays `todo`); `defaultApprovalMode` and appearance have no
   consumer/key, so U07-S19's "appearance persists server-side" and "the approval default reaches a
   run" are unreachable.

**No schema change.** `events`, `worktrees`, `workstreams`, `submissions`, `review_rounds`,
`review_comments`, `review_decisions`, `approvals` and `tool_calls` all exist in v10 (18 §3.1/§3.2).
V02 Q1 (does the second/fix checkout need a v11 column?) is answered **no** in this slice: the fix
checkout is derivable from git and the `worktree.get` frame reports it (D6), so no column is added
and **v10 stays the final M4 schema** (18 §6.1).

## 2. Acceptance criteria

| # | Acceptance |
|---|---|
| AC1 | **`thread.events` reads the persisted rows.** `thread.events {threadId, afterSeq?, limit?}` returns the thread's `events` rows in `seq` order with the same `{events, hasMore, nextAfter}` pagination shape as `thread.read`; each entry carries the **persisted payload verbatim** (`payload`), the row's `seq`/`type`/`runId`, and the live-frame projection (`topic`, `frame`). An event that was persisted but never published (e.g. `turn.started`, `checkpoint`, an unknown future type) is returned too — with `topic: null`. Deleting a row from `events` makes it disappear from the frame (no synthesis). |
| AC2 | **Reload restores tool cards, not just messages.** After a real run that executed a tool, `thread.events` returns `agent.tool.started`/`agent.tool.done` projections whose `callId`/`name`/`state`/`output` equal what the live subscriber saw, so a client can rebuild the card from the frame alone. The event `seq` space is **independent** of the message `seq` space (two per-thread counters) and the payload says which is which. |
| AC3 | **`agent.tool.done` carries the tool output.** The runtime event gains `output` (the `ToolResult.content` the executor produced), the published topic payload gains `output` **and** `outputTruncated`, and the value is capped at `TOOL_OUTPUT_FRAME_MAX_BYTES` (64 KiB) with `protocol.TRUNCATION_MARKER` appended when cut. The persisted `events` row carries the same `output`, so a reloaded diff card has the same text as the live one. `tool_calls.result_json` and `output_bytes` stay the structured record. |
| AC4 | **A real `git.diff` call yields a drawable patch.** In a run whose tool call is `git.diff`, the `agent.tool.done` frame's `output` starts with `diff --git` (the real patch), so U02-S08 can be closed without a fabricated hunk. |
| AC5 | **`worktree.get`** answers the M4 lifecycle row + git facts for one `(repoId, botId)`: `repoId, botId, worktreeId, path, branch, baseSha, state, leaseRunId, createdAt, updatedAt, dirty, checkouts[{path,branch,headSha,tracked,name}]`. No row is an honest `state:"absent"` + `worktreeId:null` (not an error). |
| AC6 | **`worktree.reset`** is the one destructive frame: `confirm:true` is required; a **leased** checkout is `WORKTREE_BUSY`; a **dirty** checkout without `confirm` is `WORKTREE_DIRTY`; a clean checkout without `confirm` is `INVALID_PARAMS`; with `confirm:true` the provider checkpoints first and the response carries `discardedFiles`, `discardedDiffSha256`, `wipCommit`. `reset:false` is returned when there is no row (idempotent). |
| AC7 | **`worktree.acquire` grows one additive parameter.** `purpose:"fix"` creates the workstream's single fix checkout through V02's provider (the main checkout must already exist) and returns `{repoId, botId, purpose:"fix", path, branch, baseSha, index}`; a second fix checkout is `WORKTREE_LIMIT`. `purpose` absent/`"main"` delegates **byte-identically** to S7's shipped handler (07 §2.8 payload, unchanged). |
| AC8 | **The three deferred codes are registered and produced.** `WORKTREE_BUSY` (429), `WORKTREE_DIRTY` (409) and `WORKTREE_LIMIT` (429) are in `07 §1.3` **and** `api/errors.ERROR_TEXT` in this PR, each with at least one real producer (AC6/AC7) and a test asserting the code (not the message). `tests/test_states.py`'s three-way reconciliation (contract table = `ERROR_TEXT` = source constants) passes. |
| AC9 | **`workstream.list/get/allocate/abandon`** answer the V03 service: `workstream` payload `{workstreamId, repoId, botId, branch, baseSha, state, createdAt, updatedAt, freshness{defaultBranch, headSha, mainMoved, mainAdvanced, checked}}`; `allocate` is idempotent on `workstreamId` and returns `created`/`branchExisted`; `abandon` keeps the branch and reports `changed:false` on a retry. Codes are V03's registered ones verbatim (`BUSY`, `WORKTREE_CONFLICT`, `BAD_BASE_REF`, `REPO_NOT_BOUND`, `INVALID_PARAMS`). |
| AC10 | **`submission.list/get/create/diff`** answer the V04 service: `list {repoId, state?, limit?}` returns `{submissions, counts}` where `counts` is the **unfiltered** per-state count of that repo; `get` returns the submission + rounds + comments + stat snapshot + the review-policy record + the recorded integration (or `null`); `create {workstreamId, title, body?}` squashes and opens round 1; `diff {submissionId, roundNo?, maxBytes?}` returns the delta (`previous..head`) or the whole `base..head` diff with `truncated`/`available`/`reason`. |
| AC11 | **`review.start/comment/decide`** answer the V04 **flow** service: `decide` moves the submission (not only the round: `open → in_review`/`changes_requested`/`accepted`/`rejected`), closes exactly one round and writes one decision row; a `decided_by` distinct from the author is recorded verbatim; V04's `ReviewStore`-only path is **not** used (V04 Q2). Comment validation (body/authorKind/severity/path/line rules) is V04's and surfaces as `INVALID_PARAMS`. |
| AC12 | **`submission.integrate`** answers V05: success returns `{integrated:true, integrationSha, mainBefore, mainAfter, …}` and moves `main` ff-only; a gate refusal returns `integrated:false` with `blockers:[{code,detail}]`, `matchedPaths`, `nextStep` and `refusalCode:"INTEGRATION_BLOCKED"` — a **result**, because 07 §1.2's error envelope cannot carry the blocker data U05 renders (D9). Hard failures (unknown submission, unusable repo, unprovable rollback) are error frames with the registered codes. |
| AC13 | **`defaultApprovalMode` reaches a run.** `bot.create` without `approvalMode` inherits `settings.defaultApprovalMode` (both the `bot.create` response and the row); a run on that Bot builds `RunRequest.approval_policy.mode` from it. The app default is **not** read by `runs.py::_spec_for` as a fallback because `bots.approval_mode` is `NOT NULL … CHECK (… IN ('never','auto','ask'))` — there is no "unset" state; the consumer is create-time inheritance (D10, resolving U07 §7.2). |
| AC14 | **Server-side appearance.** `settings` gains `theme` (`system|light|dark|null`; `null` = not configured) in `SETTINGS_KEYS`, in `settings.get`'s payload and in the 0600 JSON file; `settings.set` validates the closed set, `null` clears it, and a corrupt/edited file degrades to the default (`null`) instead of bricking. Density/language/timezone stay M5 (not added). |
| AC15 | **Backward compatibility.** Every shipped suite stays green (S3–S20, D04, D04a, V01–V06, U02, U07); `worktree.list/acquire/release` payloads are unchanged; `thread.read/messages` unchanged; the `settings` payload grows by exactly one key (the U07 assertion that the file holds "exactly three keys" is updated in this PR and says why). |
| AC16 | **One PR / one branch, spec first**, `bash scripts/check.sh all` green once on the final tree, codemap updated (`01-overview` request paths, `03-modules/README` rows, two new module pages or one combined page), new files registered in `scripts/gate-layers.py`, and four append-only reverse injections (§6). |

## 3. Scope

**In scope**

- `src/postel_studio/api/protocol_events.py` (new): persisted event row → frame projection (one
  mapper, used by the read path; the live path keeps its own store side effects).
- `src/postel_studio/api/worktree_rpc.py` (new): `worktree.get/reset`, the `purpose:"fix"` branch of
  `worktree.acquire`, and `workstream.list/get/allocate/abandon`.
- `src/postel_studio/api/submission_rpc.py` (new): `submission.list/get/create/diff`,
  `review.start/comment/decide`, `submission.integrate`.
- `src/postel_studio/api/protocol_store.py`: `list_events_page` (bounded read over `events`).
- `src/postel_studio/api/protocol_rpc.py`: `thread.events`; `theme`; `bot.create`'s approval default.
- `src/postel_studio/api/runs.py`: the `agent.tool.done` output projection; `RunSpec` approval note.
- `src/postel_studio/runtime/events.py` + `runtime/loop.py`: `ToolDoneEvent.output` (additive).
- `src/postel_studio/domain/protocol.py`: `theme` in `Settings`/`SETTINGS_KEYS`/merge/parse;
  `TOOL_OUTPUT_FRAME_MAX_BYTES`.
- `src/postel_studio/api/frames.py`: no new topic (D12); `Provider`/`dispatch` rows live in
  `api/gateway.py`.
- `src/postel_studio/api/app.py`: the composition root for the four stores + four services.
- `tests/` (three new files + append-only `test_reverse_checks.py`), `docs/codemap/`,
  `docs/design/07-api-contract.md` (additive §4.14.3 + three code rows), `docs/design/18-schema-v8.md`
  (one additive amendment: no v11), `scripts/gate-layers.py`.
- `docs/design/issues/D04b-rpc-groups.md` (this file).

**Out of scope**

- Any UI change: `web/` is untouched. U02/U05/U06 consume these frames; a UI slice owns the wiring.
- Any schema change: **no v11**, no column, no index, no migration (V02 Q1 answered "no").
- The M3 S7 `worktree.list/acquire/release` payloads (frozen by 07 §2.8/§4.9) and the M3
  `api/worktrees.py` handler: unchanged, still the fast path.
- Rebase / WIP-checkpoint orchestration / branch deletion / push (V03/V04/V06 own them; frames are
  absent on purpose), the fix-checkout *removal*, and the review *revert* UI (M5).
- `bot.delete`'s non-task orchestration beyond what D04 shipped, and `session.transcript`/`compact`.
- New WS topics: the doc-19 §7 event names are **not** registered as topics in this slice (D12).

## 4. Decisions (contract)

### D1 — `thread.events` is a read over `events`, with a frame projection beside the raw payload

```
thread.events {threadId, afterSeq?, limit?} → {events, hasMore, nextAfter}
event = {seq, type, runId, topic, payload, frame, createdAt}
```

- `payload` is the persisted `payload_json` object **verbatim** (doc 16 §2's snake_case event dict).
  It is not re-derived, not re-ordered and not filtered by type: an event type this kernel does not
  map (a future runtime, `turn.started`, `checkpoint`, `thinking.delta`) is still returned.
- `topic`/`frame` are a **projection** for clients that render live frames: the same `(topic,
  payload)` a subscriber received, for the four event types that have a 1:1 live topic
  (`run.started`, `tool.started|updated|done`, `ask`) and the three terminals
  (`run.done|error|cancelled` → `run.updated`). Everything else is `topic:null, frame:null`.
  A projection is never an invention: when `frame` is non-null the raw `payload` it came from is in
  the same entry, and §6's injection #1 proves the frame is the persisted row.
- `limit` is `protocol.page_size` (≤ 100, over-cap is `INVALID_PARAMS`, never clamped).
  `afterSeq` is a non-negative integer; the page is ascending and `nextAfter` is the last `seq` of
  the page (or `afterSeq` when empty).
- **Two `seq` spaces.** `messages.seq` and `events.seq` are independent per-thread counters
  (D01's two `UNIQUE(thread_id, seq)` indices). `thread.events` never mixes them; a client that keeps
  `lastSeq` for messages must keep a second one for events.

### D2 — `agent.tool.done` grows `output` (+ `outputTruncated`), capped at 64 KiB

doc 16 §2 is additive-only, so the runtime event gains `output: str = ""` **after** `result`, and the
topic payload gains `output`/`outputTruncated`. The cap is
`domain.protocol.TOOL_OUTPUT_FRAME_MAX_BYTES = 64 KiB`, not the 1 MiB tool cap: a frame must stay
under 02b §5's 1 MiB envelope, and 64 KiB is already 4× the largest tool output R04's registry
produces by default. Truncation appends `protocol.TRUNCATION_MARKER`, so the field is never silently
short (doc 18 §5). The persisted `events` row carries the **capped** text (what was published is what
replays); the uncapped-or-capped-to-1-MiB `tool_calls.result_json`/`output_bytes` remain the audit
record. `state`, `result` and `callId` are unchanged.

### D3 — `thread.events` is registered without a new topic; nothing about the live path changes

`KNOWN_TOPICS` is untouched: an event's *replay* is a method call, not a subscription. The live path
keeps publishing exactly the topics it published before; the read path is additive. That also means
`thread.subscribe`'s topic set (11 topics) does not grow, so U02's shipped client is unaffected.

### D4 — `worktree.get` is the M4 row + git facts; `worktree.list` stays S7's

`worktree.list/acquire/release` are S7's shipped handlers with a **frozen** 7-field payload
(07 §2.8). D04b adds `worktree.get` over V02's `worktrees` row (the M4 lifecycle: `state`,
`leaseRunId`, `baseSha`) plus V02's `checkouts()` (main + fix), because those facts only exist in
V02's store/git registry. The asymmetry is deliberate and documented: *list* answers "which
checkouts of this repo does this kernel own" (git, S7), *get* answers "what is the M4 lifecycle of
this Bot's workspace" (row + git). `state:"absent"` with `worktreeId:null` is the honest answer for a
Bot that has never acquired a workspace — not `INVALID_PARAMS`.

### D5 — `worktree.reset` classifies before it acts (facts, never messages)

The provider's refusals are typed but coarse (`BUSY` covers the lease, `WORKTREE_CONFLICT` covers
both "dirty without confirm" and "target occupied"). The frame layer therefore reads the three facts
it needs **before** the destructive call and answers with the registered code that names the real
situation:

| fact (read first) | answer |
|---|---|
| no row | `ok` `{reset:false, discardedFiles:0, discardedDiffSha256:null, wipCommit:null}` |
| `state == "leased"` | `WORKTREE_BUSY` |
| checkout dirty and `confirm` is not `true` | `WORKTREE_DIRTY` |
| clean checkout and `confirm` is not `true` | `INVALID_PARAMS` |
| `confirm:true` | V02 `reset` (checkpoint first, then hard reset) → `{reset:true, discardedFiles, discardedDiffSha256, wipCommit}` |

`confirm` must be the boolean `true` (`optional_bool`: `1`/`"true"` are refused). The handler never
parses a `message` and never calls `git reset` itself; the one destructive implementation stays
V02's.

### D6 — `worktree.acquire {purpose}`: one additive parameter, one real producer for `WORKTREE_LIMIT`

`purpose` is `"main"` (default) or `"fix"`. `"main"` delegates to S7's handler unchanged — the
existing tests and payload assertions stay valid. `"fix"` calls V02's `acquire_fix_checkout` for the
Bot's **active workstream** (the only place doc 19 §1's second checkout can be created) and returns
`{repoId, botId, purpose:"fix", path, branch, baseSha, index}`. A second fix checkout is refused
**before** the write by counting the existing fix checkouts through `provider.checkouts()` →
`WORKTREE_LIMIT` (doc 19 §1's own name for exactly this condition; V02 could not register it, Q2).
`purpose:"fix"` without an active workstream is `INVALID_PARAMS` with a fixed message (the fix
checkout needs a branch and a base).

### D7 — `workstream.*`: the V03 service, verbatim, plus freshness

`list {repoId}` / `list {botId}` (exactly one of the two, else `INVALID_PARAMS`), `get
{workstreamId}`, `allocate {repoId, botId, workstreamId?}`, `abandon {workstreamId}`. The payload is
the row plus `freshness` (doc 19 §2's "main moved" marker, computed by the service for each entry;
`checked:false` when git cannot answer — the two booleans then mean nothing and the client must not
show a marker). Codes are V03's, forwarded verbatim; `BUSY` on `abandon` while a run holds the lease
is V03's rule, not re-derived here.

### D8 — `submission.*` / `review.*`: the V04 flow service owns the state machine

`review.decide` calls `SubmissionService.decide` (V04 Q2's answer): one transaction closes the round
**and** moves the submission. D04's `ReviewStore`-only path remains for its own D04 contract but is
not reachable through `review.decide`; a test asserts the submission moved (a round-only store would
leave it `in_review`). `submission.list`'s `counts` is computed over the repo's **whole** submission
set before the `state` filter, so U06-S04's four numbers cannot disagree with the rows.
`submission.get`'s `policy` is V04's `AutoAcceptance` (effective mode, four gates, blocker codes) and
`integration` is V05's recorded ledger row or `null` — that is what makes U05's policy line and
checks card renderable without a second call.

### D9 — `submission.integrate`: a refusal is a result, a hard failure is an error

07 §1.2's error envelope is `{code, message}` — it has **no data slot**, so a refusal returned as an
error frame would drop the very `blockers`/`matchedPaths`/`nextStep` that make V05's refusal
actionable (doc 19 §5: the worker must rebase and open a new round). So:

- `integrated:true` → `ok` with the full outcome;
- `integrated:false` (gates blocked / `MAIN_MOVED` / checkout dirty) → `ok` with
  `refusalCode:"INTEGRATION_BLOCKED"` and the data. The code stays registered and is what the client
  maps to its message; `blockers` carry the strategy codes (`MAIN_MOVED`, `NOT_FAST_FORWARD`,
  `PROTECTED_PATH_TOUCHED`, `DISTINCT_MAINTAINER_REQUIRED`, …) which are data, not error codes
  (V05 D4/Q1);
- hard failures (unknown submission, unusable repo, git missing, unprovable rollback) → error frames
  with `INVALID_PARAMS` / `REPO_NOT_BOUND` / `ADAPTER_UNAVAILABLE` / `INTERNAL`.

Recorded as an open question (§9 Q2) because it is the one shape a reviewer might want the other way.

### D10 — `defaultApprovalMode`'s consumer is `bot.create`, not `_spec_for`

`bots.approval_mode` is `TEXT NOT NULL DEFAULT 'ask' CHECK (approval_mode IN ('never','auto','ask'))`
(v10, D03): there is no "unset" value a run could fall back from, and `''` cannot be stored. U07 §7.2
proposed "the settings default applies when the Bot has none" — that state cannot exist, so the honest
consumer is **inheritance at creation**: `bot.create` without `approvalMode` uses
`settings.defaultApprovalMode` instead of the hardcoded `"ask"`. A run then gets the value from the
Bot row (unchanged) and `RunRequest.approval_policy.mode` carries it, which AC13 proves end to end.
The M3 `bot.create` path (with `repoId`) is legacy and keeps the DDL default; `_spec_for` gains no
dead fallback.

### D11 — `theme`: one server-side appearance key, `null` means "not configured"

`SETTINGS_KEYS` grows by `theme` only (density/language/timezone stay M5: they have no consumer and
no UI contract). The closed set is `system|light|dark`; the stored default is `null`, not `"system"`,
so "the user never chose" stays distinguishable from "the user chose follow-OS" (the same reason
`defaultProvider` is `null`, D04 D17). The file stays 0600 JSON with exactly the four documented
keys; a corrupt file degrades to defaults (D17). The UI's precedence between its own
`localStorage["postel.theme"]` and the server value is U07's call when it consumes this — this slice
only makes the value real, server-side.

### D12 — No new topics; the services' emit sinks are not wired to the frame bus

V02–V05 take injected `emit` sinks and each spec records the doc-19 §7 event names. Those names are
**not** in `frames.KNOWN_TOPICS`, so publishing them would create topics nobody can subscribe to
(`subscribe` validates against the whitelist) — a dead surface, not a feature. This slice therefore
injects no sink in production: the actions' outcomes travel in the **response** (integration
outcome, reset result, submission payload), which is what the next UI slice needs. A later slice that
registers `submission.*`/`workspace.*` topics can pass the hub adapter into the same constructors
without touching this code. Documented so the omission is a decision, not an oversight.

## 5. Boundary matrix

Enumerated from the data model (doc 18 §3.1/§3.2) and the protocol, not from the happy path (09 §1.3).

| Entity | States / cases that must be covered |
|---|---|
| `events` row | no events at all; one page; exactly `limit`; `limit+1` (hasMore); `afterSeq` past the end; `afterSeq` = 0/absent; negative/boolean/string `afterSeq`; unknown `type` (future runtime); a row whose `payload_json` is not an object; thread with 0 messages but events |
| event projection | each of the 8 mapped types; each unmapped type (`turn.*`, `text.*`, `usage`, `checkpoint`, `thinking.delta`, `subagent.*`) → `topic:null`; terminal `run.error` carries `errorCode`; `ask` without `approval_id`; `tool.done` with `result:null` and with `output:""` |
| tool output | empty output; exactly 64 KiB; 64 KiB + 1 byte; multibyte cut; `output:""` on a denied call; the runtime event round-trips through `event_from_dict` (additive field) |
| settings | absent file; corrupt file; `theme:null`; `theme:"light"`; `theme:"LIGHT"`/`""`/`42`/`"auto"` → `INVALID_PARAMS`; unknown key; three old keys unchanged; file 0600 |
| approval inheritance | `bot.create` without `approvalMode` × settings `ask|never|auto`; explicit `approvalMode` wins over the setting; a run's `approval_policy.mode` equals the Bot's row |
| worktree | no row; row `ready` clean; row `ready` dirty; row `leased`; row `absent` (directory deleted); bot id malformed; repo unknown; worktree row of another repo; `reset` with `confirm` missing/`false`/`true`/`1`/"true"; `acquire purpose:fix` with no workstream / with one / with a fix checkout already present |
| workstream | repo with 0 workstreams; one `active`; `abandoned`; `merged`; `allocate` retry with the same id; competing `active` for the same `(repo, bot)`; unknown repo; tombstoned Bot; `list` with both `repoId` and `botId`; `list` with neither; freshness with main moved / advanced / unreadable |
| submission | repo with 0 submissions; each of the 7 states; `list` with a `state` filter; invalid `state`; unknown repo; `get` with unknown id; a submission with 0 rounds (legacy mirror); `create` on an inactive workstream / with a competing active submission; `diff` whole; `diff roundNo:1`; `diff` a round whose previous head is missing; `maxBytes` over cap |
| review | `decide` from `open` (no `start`); from `in_review`; a second decision; an illegal decision value; empty `decidedBy`; an abandoned workstream; `comment` with each invalid field; `start` twice (idempotent); `start` after a decision |
| integrate | not `accepted`; `accepted` + main moved; not ff-able; protected path touched; author == integrator; already merged (second click); expected-main mismatch; dirty checkout; bare repo / other-branch checkout; unknown submission |

## 6. Acceptance → test mapping

All tests use real SQLite files under an isolated `POSTEL_HOME` and real git repositories created by
the real `git` executable; no service is mocked.

| Acceptance | Test |
|---|---|
| AC1 | `tests/test_d04b_events_tools.py::test_thread_events_reads_persisted_rows_and_paginates`; `::test_thread_events_returns_unpublished_event_types_without_a_frame`; `::test_thread_events_disappears_when_the_row_is_deleted` |
| AC2 | `::test_thread_events_replays_tool_cards_from_a_real_run` |
| AC3 | `::test_tool_done_output_is_capped_and_marked`; `::test_tool_done_output_survives_the_runtime_codec`; `tests/test_rpc_threads_runs.py` (existing tool round trip, extended) |
| AC4 | `::test_git_diff_tool_output_is_a_real_patch` |
| AC5 | `tests/test_d04b_rpc_groups.py::test_worktree_get_reports_row_and_checkouts`; `::test_worktree_get_without_a_row_is_absent_not_an_error` |
| AC6 | `::test_worktree_reset_requires_confirm_and_classifies_dirty_and_leased`; `::test_worktree_reset_checkpoints_then_discards` |
| AC7 | `::test_worktree_acquire_fix_checkout_and_the_limit`; `::test_worktree_acquire_main_is_byte_identical_to_s7` |
| AC8 | `tests/test_states.py::test_every_documented_code_has_text` + `::test_no_undocumented_code_has_text` + `::test_no_undocumented_code_is_used`; `tests/test_d04b_rpc_groups.py::test_deferred_codes_are_registered_and_produced` |
| AC9 | `::test_workstream_allocate_get_list_abandon`; `::test_workstream_list_requires_exactly_one_scope`; `::test_workstream_freshness_reports_main_moved` |
| AC10 | `::test_submission_list_counts_and_state_filter`; `::test_submission_create_then_get_and_diff`; `::test_submission_diff_of_a_round_is_the_delta` |
| AC11 | `::test_review_decide_moves_the_submission_through_the_flow`; `::test_review_comment_validation_is_v04s`; `::test_review_start_is_idempotent` |
| AC12 | `::test_submission_integrate_moves_main_ff_only`; `::test_submission_integrate_refusal_is_a_result_with_blockers`; `::test_submission_integrate_second_click_reports_the_recorded_sha` |
| AC13 | `tests/test_d04b_events_tools.py::test_bot_create_inherits_the_approval_default`; `::test_the_approval_default_reaches_a_run` |
| AC14 | `::test_settings_theme_round_trips_and_validates`; `::test_corrupt_settings_file_degrades_theme_to_null`; `tests/test_u07_settings.py` (updated payload assertion) |
| AC15 | `bash scripts/check.sh all` (once, on the final tree) |
| AC16 | `python scripts/check-spec-first.py`; `tests/test_reverse_checks.py` injections `D04b #1..#4` |

## 7. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (`INJECTIONS`); every historical entry stays.

| # | Injected defect | Must turn red |
|---|---|---|
| D04b #1 | `api/protocol_events.py` returns a **synthesized** `payload` (`{"type": row.type}`) instead of the persisted dict | `tests/test_d04b_events_tools.py::test_thread_events_reads_persisted_rows_and_paginates` — a persisted `tool.done` payload's `call_id`/`name` vanish |
| D04b #2 | `api/submission_rpc.py`'s `submission.list` answers a placeholder `[]` instead of the service's rows | `tests/test_d04b_rpc_groups.py::test_submission_list_counts_and_state_filter` |
| D04b #3 | `api/runs.py` publishes `event.output` **unbounded** (drops the `bounded_bytes` frame cap) | `tests/test_d04b_events_tools.py::test_tool_done_output_is_capped_and_marked` |
| D04b #4 | `api/worktree_rpc.py` maps the lease refusal to `WORKTREE_CONFLICT` instead of the registered `WORKTREE_BUSY` | `tests/test_d04b_rpc_groups.py::test_worktree_reset_requires_confirm_and_classifies_dirty_and_leased` |

## 8. Executable evidence

C07 replaced pasted gate tails with a re-runnable digest (`scripts/evidence.py`), so this slice cites
one command instead of numbers that a rebase invalidates. Registry: `scripts/evidence/d04b.toml`.

```text
$ uv run python scripts/evidence.py d04b
evidence · d04b — deferred RPC groups, thread.events, tool output and settings consumers
spec: docs/design/issues/D04b-rpc-groups.md
registry: scripts/evidence/d04b.toml

[1/4] events-tools-tests — PASS
      15 passed in <t>
[2/4] rpc-groups-tests — PASS
      23 passed in <t>
[3/4] reverse-injection — PASS
      4 passed in <t>
[4/4] code-registry — PASS
      49 passed in <t>

digest sha256:64b8faa7350c422c · commands 4 · failed 0
```

The four commands are: the slice's two acceptance files (real runtime / real R04 tools / real
`git.diff` / real V02–V05 services / real SQLite / one real WebSocket kernel), the four reverse
injections by name (`-k D04b`), and the three-way code reconciliation (`tests/test_states.py`, which
proves the three new codes are in 07 §1.3 **and** `ERROR_TEXT` **and** the source's code constants).

Full gate on the final rebased tree (`bash scripts/check.sh all`, once):

```text
$ bash scripts/check.sh all
2545 passed, 1 skipped in 136.71s (0:02:16)
Required test coverage of 60.0% reached. Total coverage: 89.17%
质量门禁全部通过
```

**One flaky pair, reported not hidden**: `tests/test_recovery.py::test_rerun_creates_new_task_id` and
`tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker` are worker-thread timing
tests this slice does not touch (`git diff --stat origin/main...HEAD` over `test_recovery.py`,
`test_dispatch.py`, `orchestrator.py` is empty). They failed once in a parallel gate run, pass in
isolation and in the next two full runs — pre-existing flakiness surfaced by `--dist loadfile`
contention, recorded here so the next reviewer does not chase it as a D04b regression.

(`docs` / `layers` / `codemap` / `secrets` all green in the same run; `116` modules registered in the
layer gate, `139` markdown files and `162` inline line references checked by the docs gate.)

## 9. Open questions

| # | Question | Default in this slice |
|---|---|---|
| Q1 | Should `thread.events` also carry the `runs` table's current state (so a reload can show a run that is still live without a second call)? | No: the terminal `run.done/error/cancelled` events are persisted, so run **history** is reconstructible from `events`; a live run's state comes from `session.get`/`run.status` (U02 §8.5's existing path). Adding a second source of truth here would let the two disagree. |
| Q2 | Is `INTEGRATION_BLOCKED` a refusal-as-result (D9) or an error frame with a data slot added to 07 §1.2? | Refusal-as-result: the error envelope has no data slot, and adding one is a frame-level contract change (02b/07 §1.2) that belongs to a slice that needs it for several methods. |
| Q3 | Should `worktree.acquire`'s `purpose` be a parameter at all, or a separate `worktree.fix.acquire` method? | Parameter: doc 18 §5's method list is frozen without a sixth worktree method, and `purpose` is additive on an existing one. Revisit if a second checkout *purpose* ever appears. |
| Q4 | Who is the maintainer Bot for the review policy (`ReviewerSource`) in production? | M4 has no maintainer/reviewer assignment field (doc 19 §9's open question), so the composition root injects a roster that answers "none": the policy reports `NO_REVIEWER` and `effective:"manual"` — never a fabricated `auto`. A later slice that adds the assignment wires the real roster into the same seam. |
| Q5 | Should the doc-19 §7 events (`submission.created`, `workspace.reset`, …) become WS topics now? | No (D12): not registered in `frames.KNOWN_TOPICS`, so a topic would be unsubscribable; responses carry the outcomes. |
| Q6 | `worktree.get`'s payload is not S7's 7-field shape (D4). Is a second worktree shape acceptable? | Yes, and it is documented in 07 §4.14.3: `list` is git-derived (S7, frozen), `get` is the M4 lifecycle row + checkouts. Merging them would break a shipped payload contract. |
| Q7 | S7's `worktree.acquire` (the `purpose:"main"` path) creates a real git checkout but writes **no M4 `worktrees` row** — only V02's provider does, and it is reached by a run, not by this frame. So right after a manual acquire, `worktree.get` honestly says `state:"absent"` while `checkouts` lists the directory it just made. | Reported, not papered over: `get` reports the row it actually has plus git's truth (D4's whole point). The alternative — having the frame write V02's row — would make a manual click look like a leased run workspace, and V02's `acquire` needs a base sha + branch from an **allocated workstream**, which a bare `worktree.acquire` does not have. The Workspace UI (`U06`) reads `get` + `checkouts`; a run's own acquire goes through V02 and writes the row. |
