# D04 · RPC core — methods, events, caps, error codes

- **Milestone** M4 · **Deps** D01 (schema v8), D02 (v9), D03 (v10), D04a (normalized state) — all
  merged; R02/R03/R04 (runtime + tools), G01/G02/G04/G05/G06 (remote + markers), V01 (repo read
  service) — all merged, including R05 (approvals/parking). Only R06 (sessions/transcripts) is
  still in flight, see §5 D10/D11.
- **Plan amendment** (2026-11-30, wave 2): D04 was split. `worktree.*` / `workstream.*` /
  `submission.*` / `review.*` are **deferred to D04b** because V02–V05 are not built yet; shipping
  placeholder handlers would put fake success on the protocol. Doc 18 §5 still names both halves;
  the deferral list is frozen in §4.
- **User path**: the workbench pages (U01/U02/U04/U07) can talk to the kernel over the existing WS
  envelope — list/create/rename/delete Bots, folders and chat groups; create a thread, send a
  message and watch the assistant answer stream back as `thread.message.*` / `run.*` /
  `agent.tool.*` events; reopen the thread and get its history; stop a live answer; retry a failed
  one; bind a repo (local or GitHub), browse its tree/README/commits, change its review policy;
  connect/disconnect a GitHub account and list/open PRs and post a comment; read and change
  settings. Unsupported operations answer a **registered** error code — never a silent success.

This document is the contract. Method names, payload field names, event topics, caps and error
codes below are frozen once this commit lands (09 §1.1). Open questions are in §11.

---

## 1. Background and scope decision

D01–D03 shipped the schema (v10) and D04a shipped the state decisions D03 deferred. Doc 18 §5 then
lists ~60 RPC methods for the whole M4 protocol. Only the half whose **services already exist** can
be shipped honestly today:

| Service | Slice | D04 uses it for |
|---|---|---|
| `runtime.LoopRuntime` + R02 provider seam + R04 tools | R02–R04 | running a thread's turn, producing the typed event stream |
| `repo_service.RepoService` (V01) | V01 | `repo.get/tree/readme/commits/update/unbind`, `remote.pr.*` |
| `remote.github.GitHubService` (G02/G04) | G02/G04 | `remote.account.*`, PR create, comment post |
| `storage.db` v10 tables | D01–D03 | bots/folders/groups/threads/messages/runs/events/sessions/remote_accounts |
| `domain.state` (D04a) | D04a | Bot identity, permission write sets, `provider_for_new_run` |
| `storage.db.BotStore` global surface + `RemoteAccountStore` | D04a | bots and the account mirror |

The **worktree / workstream / submission / review** groups need V02–V05. They are **not
registered** in D04: the methods return `UNKNOWN_METHOD` (the registered "no such method" answer),
because doc 18 §5's method list is not a promise that D04 ships every row. D04b adds them with
their services. This is the only honest alternative to fake success.

### 1.1 Where the state binding lives (scope note)

D04's write scope excludes `src/postel_studio/storage/` because R06 (sessions/transcripts) and V02
(worktrees) are editing that layer concurrently. The D01/D03 tables that D04's methods own
(folders, groups, threads, messages, runs, events, sessions, settings, the `remote_accounts`
delete path) therefore get a **D04-local binding** in
`src/postel_studio/api/protocol_store.py`. It uses the same `storage.db.open_state_db` connection
and the same locked-store shape as every other store; it does **not** re-declare schema, and it
does **not** write rows that another service owns (tasks, candidates, worktrees, submissions,
review). R06 replaces/absorbs this binding with its `RunStore` seam; D04's handler-facing protocol
is the part that survives. This is recorded as U-D04-1 (§11).

---

## 2. Acceptance criteria

Each criterion is observable over the real WebSocket envelope against a real kernel/DB; the mapping
to tests is in §7. Test names are the contract, not suggestions.

| # | Acceptance |
|---|---|
| A1 | **Bot methods.** `bot.list` with `repoId` keeps the M3 repo-scoped payload; without `repoId` it returns the global roster with the v10 payload. `bot.get` / `bot.create` (without `repoId`) / `bot.update` / `bot.delete` work over the v10 identity: create mints `bot_<ULID>`, update renames/changes colour/permission/provider/model/approval mode, delete tombstones (roster excludes it, `bot.get` still resolves it because history must render). |
| A2 | **Folder / group methods.** Folders and chat groups can be listed/created/renamed/deleted; group members can be added/removed; deleting a folder un-files its Bots (does not delete them); deleting a group with live threads is refused with `INVALID_PARAMS` (the v8 schema CHECK makes target-less threads impossible — recorded in §11 U-D04-3). |
| A3 | **Thread / message methods.** A thread can be created for a bot, a group or a repo; `thread.list` is scoped and ordered by `lastMessageAt`; `thread.messages` pages backwards and `thread.read` pages forward; both are capped at 100; `thread.get` returns the thread payload. |
| A4 | **`thread.send` is asynchronous and observable.** It persists the user message + a `queued` run and answers **immediately**; the run then executes through an injected `RunFactory`; the same bot cannot have two active runs (`RUN_BUSY`); body > 200 000 chars / > 10 mentions are `INVALID_PARAMS`; sending to a tombstoned bot is `INVALID_PARAMS`. |
| A5 | **A real run drives the event topics.** With a real `LoopRuntime` + R02 fake provider (and the real R04 tool registry in a confined workspace) the kernel emits, over the same WS envelope, in order: `thread.message.created` → `run.started` → `thread.message.delta`… → `thread.message.done` → `run.updated` (terminal); a tool round trip emits `agent.tool.started`/`agent.tool.done`; **a real R05 `RuleApprovalGate` + `InMemoryApprovalPark` parks the run, persists and publishes `approval.requested` from the loop's own `ask` event, then publishes `approval.resolved` on the decision and resumes the tool exactly once (or feeds the denial back); aborting while parked ends with `run.cancelled` and leaves no answerable ask**; `workspace.updated` is emitted when the run resolves its workspace. Every runtime event is persisted to the `events` table **before** it is published, with per-thread `seq` strictly increasing (reverse injection D04 #2). |
| A6 | **Run methods.** `run.status` / `run.cancel` / `run.retry` work over the run rows: `queued` cancels synchronously, `running` cancels cooperatively (abort the iterator; the state changes when the terminal event lands), a terminal run cannot be cancelled (`INVALID_PARAMS`), retry starts a **new** run from the thread's last user message at/before the original run (`RUN_BUSY` while one is active). |
| A7 | **`run.approve` really decides a parked ask.** It validates `runId`/`approvalId`/`decision` (allow/deny) and optional `scope` (once/run), routes the answer to R05's one-shot `InMemoryApprovalPark` on the executor's event loop (cross-thread future safety), persists the decision on the `approvals` row, publishes `approval.resolved`, moves the run `waiting_approval → running`, and lets the loop resume exactly once. Unknown / expired / consumed / wrong-run approvals are `INVALID_PARAMS` (no new code); a second decision is refused by the park's one-shot semantics. Aborting while parked leaves no answerable ask. |
| A8 | **`session.get` / `model.list`.** A session row is created lazily when a run starts; `session.get` returns it (or `null` when absent — no fabricated row). `model.list` returns the configured provider/model descriptors with their capability flags; an empty configuration returns `[]` (never an invented default model). |
| A9 | **Repo methods.** `repo.list`/`repo.branches` keep their M3 payloads; `repo.get` returns the v10 binding payload (remote kind/owner/name, default ref, review policy, effective protected paths, adapter capabilities); `repo.tree`/`repo.readme`/`repo.commits` go through V01's service (pure read, no caching, honest empty/`null` states, caps below); `repo.bind` accepts the explicit `remoteKind` (default `local`, preserving the M3 path) and `reviewPolicy`; `repo.update` writes review policy / protected paths (explicit values only — a rebind never resets them); `repo.unbind` deletes the row only and refuses while dependent rows exist (`WORKTREE_CONFLICT`). |
| A10 | **Remote methods.** `remote.account.list` reads the D04a `remote_accounts` store (the app mirrors G02's token-free `account.json` into it at startup); `remote.account.connect` validates a PAT through G02's `GitHubService.connect_with_pat` (no re-implementation), mirrors the row, never echoes the token, and answers `REMOTE_AUTH` (new code) for a bad/expired credential; `remote.account.disconnect` erases vault+account file through G02 and removes the DB row. `remote.pr.list`/`get`/`create` and `remote.comment.post` go through V01's PRP path; a local repo's PR list is an honest empty page, its writes are `PERMISSION_DENIED`, and a write never runs when the adapter lacks the capability. |
| A11 | **Settings.** `settings.get` returns the effective settings (defaults when the file is absent); `settings.set` accepts a partial patch, validates keys/types, persists atomically (`0600`), and returns the full settings. An unknown key or a wrong type is `INVALID_PARAMS`; a corrupt file degrades to defaults rather than crashing the kernel. |
| A12 | **Caps are enforced, not advertised.** `PAGE_SIZE_MAX`/`MESSAGE_MAX_CHARS`/`MENTIONS_MAX`/tool-output caps are enforced by the handlers (over-limit → `INVALID_PARAMS` for input, truncation *with a flag/marker* for read payloads); the payload caps for tree/README are honoured; a capability the adapter does not advertise is answered with the registered error, never a silent success (reverse injection D04 #1). |
| A13 | **Unknown / deferred methods.** `worktree.*`, `workstream.*`, `submission.*`, `review.*` are `UNKNOWN_METHOD` (they are **not** registered in D04). An unknown method name is `UNKNOWN_METHOD`; missing/ill-typed params are `INVALID_PARAMS`; the new codes `RUN_BUSY` and `REMOTE_AUTH` are in 07 §1.3 **and** `api/errors.ERROR_TEXT`, and no unregistered code appears anywhere in `src/`. |
| A14 | **`thread.subscribe` is connection-level**, like `subscribe` (02b §2.3): it replaces this connection's topic set with the thread's topic list and answers `{threadId, topics}`; an unknown thread is `INVALID_PARAMS`. Subscriptions still die with the connection (no server-side state). |
| A15 | **Backward compatibility.** Every shipped M3 suite (dispatch, gateway, bot, repo, worktree, candidate, runtime) stays green; the M3 payloads are unchanged where D04 does not own the method. Only additive fields/keys appear in existing payloads. |
| A16 | `bash scripts/check.sh all` is green; the code map is updated (new pages + symbol line numbers + capability index); 07/18 are amended **additively**; the reverse-check list grows by two append-only entries. |

---

## 3. Decisions (contract)

### D1 — One method table, no new HTTP routes

Every method goes through `api/gateway.py::dispatch` (S2 D1/S10 D14: WS frames only). Handler
objects are constructed in `api/app.py` and injected through `Providers`; they never import the
gateway or the app (T14). Payload keys are **camelCase at the boundary only**; storage and runtime
stay `snake_case` (07 §4.2). One method = one callable; the callable validates, calls a service or
the store, and returns a JSON-native payload or raises `frames.FrameError` with a registered code.

### D2 — Deferred method groups are absent, not stubbed

The following are **not** in the D04 dispatch table: `worktree.*`, `workstream.*`, `submission.*`,
`review.*`. They answer `UNKNOWN_METHOD` because V02–V05 do not exist yet. D04b registers them.
No handler, capability flag or event topic is added for them.

### D3 — Bot methods and the M3 compatibility rule

`bot.list` is overloaded **additively**:

| params | result |
|---|---|
| `{repoId}` | the shipped M3 payload (8 fields, repo-scoped) — unchanged |
| `{}` (no `repoId`) | the global roster (v10 payload), tombstones excluded |

This keeps S6/S8's contract while giving the chat-first UI its roster. `bot.create` follows the
same split: `repoId` present → the shipped M3 path (repo-scoped legacy id, 8-field payload);
`repoId` absent → `BotStore.create` (global `bot_<ULID>`, v10 payload). `bot.get`/`bot.update`
always use the v10 identity. `bot.delete` is the **tombstone** path (`BotStore.tombstone`); it
also cancels the Bot's active M3 tasks (`TaskStore` rows) because a deleted Bot must not keep
running work, and returns `{removed, botId, cancelledTaskIds}`. The rest of doc 14 §5.3's
orchestration (cancel a native run, abandon submissions, release the workspace, write audit)
needs R06/V02–V05 and is listed as deferred in §4 — D04 does not pretend it happened.

### D4 — `bot` payload (v10 identity, 12 fields)

`botId, name, permission, color, avatarSeed, provider, model, approvalMode, folderId,
originRepoId, deletedAt, createdAt`. `null` is used for unknown values; `deletedAt` is present (and
non-null) so the renderer can show a tombstone chip. No `memoryPath`/`charterRev` in this payload
(that is the repo-scoped M3 payload; the chat UI reads the charter through the shipped
`memory.charter.get`).

### D5 — Folder / group payloads and semantics

`folder`: `{folderId, name, position, createdAt}`. `group`: `{groupId, name, memberIds, createdAt,
updatedAt}` (`memberIds` ordered by position then bot id). Group names are 1–64 characters after
trim, non-empty, no control characters (`INVALID_PARAMS` otherwise); folder names likewise.
`folder.delete` is allowed with Bots in it: the FK is `ON DELETE SET NULL`, so they simply render
at the rail root; messages/history are untouched. `group.delete` with live threads is
`INVALID_PARAMS`: a group thread's target would be gone while the v8 CHECK requires exactly one
target, so deleting it would either orphan or cascade history. The schema fix (nullable target or a
`SET NULL` + CHECK relaxation) belongs to a later schema step; D04 does not invent one (§11
U-D04-3).

### D6 — Thread / message payloads, kinds, ordering

`thread`: `{threadId, kind, botId, groupId, repoId, title, createdAt, updatedAt, lastMessageAt,
lastSeq}`; exactly one of `botId`/`groupId`/`repoId` is non-null and it matches `kind`
(`bot`/`group`/`repo`). `message`: `{messageId, threadId, seq, role, authorKind, botId, body,
content, createdAt}` where `content` is the optional structured JSON (R06 will populate it for tool
payloads; D04 writes `null`).

`threadId`/`messageId` are `thr_`/`msg_` + uppercase ULID (`domain.models.ulid`), minted at the
store boundary like every other opaque id. Ordering: `thread.list` = `last_message_at DESC NULLS
LAST, created_at DESC`; `thread.messages` pages **backwards** from `beforeSeq` (exclusive) and
returns messages in ascending `seq`; `thread.read` pages **forwards** from `afterSeq` (exclusive).
The store assigns `messages.seq` and `events.seq` inside one transaction (per-thread `MAX+1`,
backed by the `messages_thread_seq`/`events_thread_seq` unique indices). The WS `evt.seq` stays the
connection-level counter of 02b — the two are different sequences and are documented as such.

### D7 — `thread.send` is async; one active run per Bot

`thread.send` persists the user message, inserts a `queued` run, emits `thread.message.created` and
`run.updated(queued)`, starts the injected `RunFactory` in a background executor thread, and
answers `{message, run}` immediately. The store's `runs_active_per_bot` partial unique index is the
**authority** for "one active run per Bot": a second send for a busy Bot is `RUN_BUSY` (new code,
429) — the handler checks first (cheap) and the index is the data-level backstop, exactly like M3's
`BUSY`. Caps: `body` ≤ `MESSAGE_MAX_CHARS` (200 000 **characters**, JSON-native), `mentions` ≤
`MENTIONS_MAX` (10) and a list of non-empty strings; the target Bot of a `bot` thread must exist
and not be tombstoned. For `group`/`repo` threads the request names the responding `botId`, which
must be a member of the group (group threads) and exist.

The run's workspace is the Bot's memory space (`storage.paths.bot_memory_dir_for_id`) with branch
`"memory"` — a chat run has no repo worktree; `workspace.updated` publishes that fact. Repo-bound
runs will move to V02's worktree provider (D04b).

### D8 — Run payload, states, cancel and retry

`run`: `{runId, threadId, botId, state, origin, provider, model, errorCode, createdAt, startedAt,
finishedAt, usage}`; optional fields are omitted when unset (07 §4.3's convention), `usage` is
`{promptTokens, completionTokens, cachedTokens, costMicros}` when the run reported usage.
States are D01's CHECK set: `queued | running | waiting_approval | done | failed | cancelled |
interrupted`. `run.done` maps to `done`; `run.error` to `failed` + a normalised runtime code
(`provider_*` from doc 16 §4, or `INTERNAL`); `run.cancelled` to `cancelled`.

`run.cancel`: `queued` → `cancelled` synchronously (the executor observes the terminal state and
exits without side effects); `running` → cooperative abort of the runtime iterator, the answer is
the **current** `running` payload and the terminal state lands when the iterator ends (M3's
`task.cancel` semantics); terminal → `INVALID_PARAMS` ("the run has already ended").
`run.retry`: starts a new run from the thread's **last user message** with `created_at <=` the
original run's `created_at`; a run without such a message is `INVALID_PARAMS`; an active run for the
Bot is `RUN_BUSY`. No prompt column is added (the transcript is the source of truth, R06 owns
transcript/compaction).

### D9 — `run.approve` decides R05's parked asks (R05 is merged)

R05 (permission gate + one-shot ask parking) is an ancestor of this branch. D04 owns the **channel
between the frame layer and the park**, and does not re-implement any gate logic:

- `api/app.py` creates **one** `InMemoryApprovalPark` for the kernel, passes it to `RunsService`
  (the deciding side) and to the loop through `RunSpec.park` (the waiting side). One channel, two
  directions; the production `RunFactory` (A01) only has to build the `RuleApprovalGate` and pass
  `spec.park` through.
- `run.approve {runId, approvalId, decision, scope?}`: validates the shape (`decision` ∈
  `allow|deny`, `scope` ∈ `once|run`); refuses a terminal/queued run, an unknown/expired/consumed
  approval and an approval that belongs to a **different** run with `INVALID_PARAMS` (registered;
  the park's `UnknownApprovalError` is the authority for "one-shot"); schedules
  `park.decide_by_id(...)` on the loop that is awaiting it (`call_soon_threadsafe` + a
  `concurrent.futures.Future` — setting an asyncio future from the gateway thread would be a
  cross-thread loop mutation); persists decision/decided_at/decided_by on the `approvals` row;
  publishes `approval.resolved`; moves the run `waiting_approval → running`; returns the decision
  payload.
- On the loop side, `ask` is persisted (`approvals` row, `events` row) and published as
  `approval.requested`; the run transitions to `waiting_approval`; the loop resumes the tool exactly
  once on `allow` (with R05's TOCTOU re-confirmation) or feeds the denial back and continues on
  `deny`. `run.cancel` / `thread.interrupt` on a parked run aborts through `runtime.abort`, which
  makes the park fail the pending ask; the run ends `cancelled`, a late `run.approve` is refused and
  the `approvals` row stays undecided.
- `api/app.py` accepts an injected park (`approval_park=`) so tests can observe/replace it; the
  default is a fresh one.

### D10 — Sessions and models

A session row (`sess_` + ULID) is created lazily when a run starts for `(thread, bot)`: state
`active` while a run is live, `idle` otherwise; `transcript_path`/`last_checkpoint_json` stay
`NULL` (R06 owns transcripts/compaction). `session.get` takes `{threadId, botId?}` and returns the
newest session row for the thread (optionally pinned to the Bot) or `null`. `model.list` returns
the injected `ProviderRegistry.descriptors` as `{provider, modelId, maxContext, tools,
parallelToolCalls, reasoning, images, streaming, cost?}`; an unconfigured registry returns `[]`, and
the protocol never invents a default model.

### D11 — Run execution seam (A01/R06 wire the rest; R05 merged)

`api/app.py` gains an optional `run_factory: RunFactory | None` (tests inject it; production is
`None` until A01 routes the native provider) and an optional `approval_park` (R05's channel; a fresh
`InMemoryApprovalPark` by default). When `None`, a send still persists the message + run
and then the executor fails the run honestly with `ADAPTER_UNAVAILABLE` ("no model provider is
configured") — no fabricated answer, no silent success. `RunFactory.build(spec) ->
(AgentRuntime, RunRequest)` receives the resolved bot/model/workspace and returns the runtime plus
its request; tests build `LoopRuntime(provider=FakeProvider(...))` (one test adds R04's real
`ToolRegistry` with `fs.read` confined to a temp workspace). The executor is one background thread
per run: iterate the runtime, persist each event, publish the mapped topic, update the run row,
and finish exactly once.

### D12 — Frozen event topics (additive to 07 §3)

| topic | trigger | payload |
|---|---|---|
| `run.started` | a run begins executing | `{runId, threadId, botId, state, provider, model, createdAt}` |
| `run.updated` | any run state transition (incl. terminal) | `{runId, threadId, state, errorCode?}` |
| `thread.message.created` | **user** message persisted | `{threadId, message}` |
| `thread.message.delta` | streamed assistant text chunk | `{threadId, runId, messageId, delta}` |
| `thread.message.done` | assistant message completed and persisted | `{threadId, runId, message}` |
| `agent.tool.started` | runtime `tool.started` | `{threadId, runId, callId, name, state, input}` |
| `agent.tool.updated` | runtime `tool.updated` | `{threadId, runId, callId, name, state, output}` |
| `agent.tool.done` | runtime `tool.done` | `{threadId, runId, callId, name, state, result?}` |
| `approval.requested` | runtime `ask` | `{threadId, runId, approvalId, callId, question, tool, risk}` |
| `approval.resolved` | a parked ask was decided | `{threadId, runId, approvalId, decision, scope}` |
| `workspace.updated` | a run resolves its workspace | `{threadId, runId, path, branch}` |
| `remote.account.updated` | connect/disconnect | `{platform, login, connected}` |
| `remote.pr.created` | a PR was opened | `{repoId, number, url?}` |
| `remote.comment.created` | a comment was posted | `{repoId, number, commentId}` |

Existing `task.*` / `candidate.*` topics are unchanged. `thread.subscribe` (A14) subscribes a
connection to the thread-scoped subset: `thread.message.*`, `run.*`, `agent.tool.*`, `approval.*`,
`workspace.updated`.

### D13 — Caps (frozen numbers)

| cap | value | enforcement |
|---|---|---|
| page size | ≤ 100 (default 50) | request over the cap → `INVALID_PARAMS`; no clamping |
| message body | ≤ 200 000 chars | `thread.send` / `remote.comment.post` → `INVALID_PARAMS` |
| mentions per message | ≤ 10 | `thread.send` → `INVALID_PARAMS` |
| tool output per call | ≤ 1 048 576 bytes (UTF-8) | event payload truncated with `TRUNCATION_MARKER`; R04 already bounds `tool.done.result` |
| repo tree entries | ≤ 1000 | `repo.tree` returns at most 1000 with `truncated: true` |
| README bytes | ≤ 262 144 | `repo.readme` returns `truncated: true` when cut |
| commits per page | ≤ 100 | V01/G01 page size; a request over the cap is `INVALID_PARAMS` |

"Unsupported operation" is always a registered error: a local repo's PR write is
`PERMISSION_DENIED` (PRP `forbidden` projection), a disconnected account's remote read is
`REMOTE_AUTH`, a missing adapter capability is `PERMISSION_DENIED` — never an empty success.

### D14 — New error codes: exactly two

| code | HTTP analogue | meaning |
|---|---|---|
| `RUN_BUSY` | 429 | this Bot already has an active run (queued/running/waiting_approval); retry later |
| `REMOTE_AUTH` | 401 | the remote account is missing/expired/invalid (connect failed, or a remote op needs re-authorisation) |

Both are added to 07 §1.3, `api/errors.ERROR_TEXT`, and the doc/config consistency test in the same
PR. `remote.*` handlers project PRP `auth` onto `REMOTE_AUTH`; the shipped M3 `repo.*`/`agent.*`
paths keep their existing projections (this is additive; G01's table is not rewritten).
No code is invented for deferred slices (`WORKTREE_DIRTY`, `PROTECTED_PATH`, `REVIEW_PENDING` stay
unregistered until the slices that need them land).

### D15 — Repo methods

- `repo.list` / `repo.branches` / `repo.bind` (local, no `remoteKind`) / `repo.diff` keep the
  shipped M3 payloads and behaviour; only `repo.bind` gains **optional** `remoteKind`
  (`local`|`github`, default `local`) and `reviewPolicy`.
- `repo.get` = v10 binding payload: `{repoId, name, path, originUrl, defaultBranch, remoteKind,
  remoteOwner, remoteName, remoteId, defaultRemoteBranch, defaultRef, reviewPolicy,
  protectedPaths, capabilities, addedAt, updatedAt}` (`capabilities` = the adapter's PRP
  capability strings, read without network for GitHub: the declared platform capabilities).
- `repo.tree` `{repoId, ref?}` → `{entries: [{path, type, sha, size?}], truncated}`;
  `repo.readme` `{repoId, ref?}` → `{path, text, truncated}` or `null`; `repo.commits`
  `{repoId, ref?, cursor?}` → `{commits: [{sha, message, author, date, parents}], nextCursor}`.
- `repo.update` `{repoId, reviewPolicy?, protectedPaths?}` writes **explicitly given** values only
  (reuses V01's `RepoBindingStore.bind`, which preserves user columns unless passed) and returns
  the `repo.get` payload. Unknown review policy / malformed path list is `INVALID_PARAMS`.
- `repo.unbind` `{repoId}` → `{removed, path}` (V01's `UnbindOutcome`; `WORKTREE_CONFLICT` when
  dependent rows exist).
- `repo.get`/`tree`/`readme`/`commits`/`update`/`unbind` go through V01's `RepoService`; V01 gains
  **one additive method** `get_pull_request(repo_id, number)` because `remote.pr.get` needs one PR
  and re-listing pages to find it would be both slow and wrong. That is the only edit outside
  `api/` (`repo_service.py` is the layer-correct owner of "one PRP op = one method").

### D16 — Remote methods

- Account state has **one read path**: the D04a `remote_accounts` store. At app construction the
  kernel runs the D04a mirror migration (`migrate_legacy_github_account`) once, idempotently, so
  the shipped G02 `account.json` shows up without a reconnect. `remote.account.list` reads the DB;
  `connect` runs G02's `connect_with_pat` (validation + vault + account file — not re-implemented),
  then mirrors the token-free file into the DB and emits `remote.account.updated`; `disconnect`
  runs G02's `disconnect` and deletes the DB row.
- The token enters through `remote.account.connect` only; it is never echoed, never logged, never
  in any event or `message`. The 1 MiB frame cap is the outer bound.
- `remote.pr.list {repoId, state?, cursor?}` → `{pullRequests: [...], nextCursor}`;
  `remote.pr.get {repoId, number}` → PR payload; `remote.pr.create {repoId, head, base, title,
  body?, draft?}` → PR payload; `remote.comment.post {repoId, number, body}` → comment payload
  (body posted **verbatim**; a human comment carries no bot marker — markers are U03/G05's
  composer, D04 does not rewrite bodies). PR payload:
  `{repoId, number, title, state, author, head, base, body, draft, createdAt, updatedAt}`
  (PRP cannot express "merged" — G01 D10/Q2 — so no such field is invented); comment payload: `{commentId, number, author, body, createdAt,
  url}`.
- Writes are capability-gated inside PRP/adapter (G04); D04 adds no second gate and does not
  pre-check it — the adapter's `forbidden` is the honest answer.

### D17 — Settings

`settings.get` (no params) → `{defaultProvider, defaultModel, defaultApprovalMode}`.
`settings.set` takes a partial object and returns the full one. Storage is
`<state root>/settings.json`, `0600`, atomic write (`storage.paths.atomic_write`), so no schema
change and no `storage/` edit. Absent/corrupt file → defaults (fail-safe; a corrupt settings file
must not brick the kernel). Unknown keys or wrong types → `INVALID_PARAMS`. `defaultApprovalMode`
is `never|auto|ask`; provider/model are strings or `null`; empty strings are refused (a model id is
never `""`).

### D18 — `thread.subscribe` (connection-level)

Handled in `api/gateway.py` next to `subscribe` (it needs the connection's subscription handle):
`{threadId}` → validates through the injected provider, replaces this connection's topic set with
the thread topic list (D12's subset), and answers `{threadId, topics}`. Unknown thread is
`INVALID_PARAMS`; no hub configured → `UNKNOWN_METHOD` (the historical behaviour of `subscribe`,
kept for tests/old clients).

### D19 — Ordering and failure discipline

The executor is the **only** writer of a run's events: it persists an event row (assigning
`events.seq`) and only then publishes the mapped topic. Therefore (a) `events.seq` is strictly
increasing per thread, and (b) a client that receives a topic can always read the persisted event
(S10 D11's "evt is the doorbell, the method is the detail"). A terminal runtime event maps to
exactly one terminal run state (fail-closed: unknown terminal → `failed` + `INTERNAL`); no event is
published after the terminal one (reverse injection D04 #2). Every handler catches only its own
typed errors; unexpected exceptions become `INTERNAL` at the gateway (unchanged).

---

## 4. Deferred to D04b (explicit list)

| group | reason |
|---|---|
| `worktree.get` / `worktree.reset` (`acquire`/`list`/`release` are S7's and stay unchanged) | V02 (worktree provider) not built |
| `workstream.list/get/allocate/abandon` | V03 not built |
| `submission.list/get/create`, `submission.diff` | V03/V04 not built |
| `review.start/comment/decide`, `submission.integrate` | V04/V05 not built |
| doc 14 §5.3's non-task orchestration of `bot.delete` (native run cancel, submissions, workspace release, audit) | depends on R06/V02–V05 |
| _(none — R05 merged; `run.approve` is wired in this slice)_ | — |
| transcript/compaction payloads (`session.transcript`, `session.compact`) | R06 not merged |

These are **not registered** → `UNKNOWN_METHOD`. Registering them and answering "not supported yet"
would put a method on the protocol that no service can honour; `UNKNOWN_METHOD` is the registered
answer for "this kernel has no such operation".

## 5. Boundary matrix (enumerated from the data model / protocol)

| Entity | States that must be covered |
|---|---|
| Frame | missing params / wrong types / unknown method / unknown topic / oversized frame (unchanged) / unknown id |
| Bot | valid global id / legacy id / tombstoned id / missing id / duplicate name / case-only duplicate / invalid name / L0 at create / L3-L4 / bad permission string / folder that does not exist |
| Folder | empty / with bots / duplicate name (allowed — names are not unique in the schema) / rename to empty / delete with bots |
| Group | empty / with bots / with live threads on delete / add non-existent bot / remove non-member (idempotent) / duplicate member (idempotent) |
| Thread | bot / group / repo kinds; exactly-one-target violation; target deleted / tombstoned bot; empty thread; >100 threads listed |
| Message | empty body / >200k body / >10 mentions / seq paging at both ends / thread with no messages |
| Run | queued / running / terminal; cancel queued; cancel running; cancel terminal; retry with no user message; retry while busy; run not found; provider unconfigured; provider error mid-stream; abort mid-stream |
| Repo | local / github; empty repo; missing README; detached HEAD; unbind with dependent rows; update with bad policy; unknown id; `repo.branches` unchanged |
| Remote account | no rows (disconnected) / connected PAT / invalid token / expired token / connect twice / disconnect when absent / corrupt account file |
| Remote PR | local repo (empty list, write refused) / github list / get missing number / create duplicate (conflict) / create without capability |
| Settings | absent file / valid / partial patch / unknown key / wrong type / corrupt JSON / empty string |
| Events | ordering per thread / persisted-before-published / exactly one terminal / topic not subscribed / subscription dies with connection |

## 6. Reverse injections (09 §2.1)

| # | Injected defect | Must turn red |
|---|---|---|
| D04 #1 | remove the message-body cap check in `domain.protocol.require_text` (`if len(value) > max_chars` → `if False`) — caps stop being enforced and an over-limit body is accepted | `tests/test_rpc_caps_errors.py::test_caps_are_enforced_not_advertised` (the 200k-char cap must refuse, not pass) |
| D04 #2 | stop persisting the runtime event before publishing it (the append call is dropped, so the doorbell rings before/without the row) | `tests/test_rpc_threads_runs.py::test_events_are_persisted_before_they_are_published` (the event row must exist when the topic arrives) |

Both are append-only additions to `tests/test_reverse_checks.py` (135 today).

## 7. Acceptance → test mapping

All tests use a real SQLite file under a temporary `POSTEL_HOME` (the shipped `state_home`
fixture), the real kernel assembly (`create_app` / `in_process_kernel`), real git repositories for
repo methods, and real G02 transports against `tests/fixtures/fake_github.py` for remote methods.
Nothing is mocked at the service boundary; the runtime is a real `LoopRuntime` with R02's fake
provider (a first-class R02 adapter), except where the test explicitly says it uses the R01 stub to
exercise the approval channel (the real R05 gate + park path is the primary test).

| Acceptance | Test |
|---|---|
| A1 | `tests/test_rpc_bots_folders_groups.py::test_bot_list_with_repo_id_keeps_the_m3_payload`; `::test_global_bot_roster_uses_the_v10_payload`; `::test_bot_create_without_repo_mints_a_global_ulid`; `::test_bot_get_update_and_tombstone`; `::test_bot_delete_cancels_the_bots_active_work`; `::test_bot_create_refusals_use_registered_codes` |
| A2 | `::test_folder_crud_and_bots_unfile_on_delete`; `::test_group_crud_and_members`; `::test_group_delete_with_live_thread_is_refused`; `::test_group_members_refuse_unknown_bots` |
| A3 | `tests/test_rpc_threads_runs.py::test_thread_create_list_get_for_all_three_kinds`; `::test_thread_messages_pages_backwards_and_read_pages_forwards`; `::test_thread_create_enforces_exactly_one_existing_target`; `::test_unknown_thread_is_invalid_params` |
| A4 | `::test_thread_send_persists_messages_and_a_terminal_run`; `::test_second_active_run_is_run_busy`; `::test_send_caps_and_tombstoned_bot` |
| A5 | `::test_real_run_emits_the_documented_event_sequence`; `::test_tool_round_trip_emits_agent_tool_topics_and_persists_tool_calls`; `::test_park_approve_resumes_the_tool_exactly_once` (real R05 gate + park, `approval.requested`/`approval.resolved`); `::test_park_deny_feeds_the_denial_back_and_continues`; `::test_abort_while_parked_ends_cancelled_and_leaves_no_answerable_ask`; `::test_events_are_persisted_before_they_are_published`; `tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps` (real kernel over a real WS) |
| A6 | `::test_run_cancel_queued_and_terminal`; `::test_cancel_running_run_is_cooperative_and_terminal_once`; `::test_provider_errors_are_normalised_and_retry_reuses_the_user_message`; `::test_run_retry_without_a_user_message_is_invalid_params`; `::test_run_retry_while_busy_is_run_busy`; `::test_thread_interrupt_cancels_the_active_run` |
| A7 | `::test_park_approve_resumes_the_tool_exactly_once`; `::test_park_deny_feeds_the_denial_back_and_continues`; `::test_run_approve_refuses_unknown_expired_wrong_run_and_second_decisions`; `::test_abort_while_parked_ends_cancelled_and_leaves_no_answerable_ask` |
| A8 | `::test_session_is_created_on_run_start_and_returned_by_session_get`; `::test_model_list_returns_descriptors_and_empty_when_unconfigured`; `::test_unconfigured_provider_fails_the_run_honestly` |
| A9 | `tests/test_rpc_repo_remote.py::test_repo_get_payload_has_binding_and_capabilities`; `::test_repo_tree_readme_commits_over_a_real_local_repo`; `::test_repo_readme_cap_truncates_with_a_flag`; `::test_repo_tree_cap_truncates_with_a_flag`; `::test_repo_bind_remote_kind_is_explicit`; `::test_repo_update_writes_policy_and_protected_paths_and_rebind_preserves_them`; `::test_repo_unbind_is_row_only_and_refuses_dependents` |
| A10 | `::test_remote_account_list_connect_disconnect`; `::test_remote_pr_list_get_create_over_the_fake_github_server`; `::test_remote_comment_posts_the_body_verbatim`; `::test_local_repo_remote_writes_are_refused_with_a_registered_code`; `tests/test_rpc_caps_errors.py::test_declared_remote_errors_keep_the_gateway_contract` |
| A11 | `tests/test_rpc_caps_errors.py::test_settings_get_defaults_set_and_validation`; `::test_settings_corrupt_file_degrades_to_defaults`; `tests/test_domain_protocol.py::test_settings_parse_fails_soft_and_merge_is_strict` |
| A12 | `tests/test_rpc_caps_errors.py::test_caps_are_enforced_not_advertised`; `tests/test_domain_protocol.py` (caps page-size / body / mention / bounded bytes); `tests/test_rpc_repo_remote.py::test_local_repo_remote_writes_are_refused_with_a_registered_code` |
| A13 | `tests/test_rpc_caps_errors.py::test_deferred_method_groups_are_unknown_method`; `::test_new_error_codes_are_registered_in_the_contract_and_error_text`; `::test_every_code_literal_used_in_src_is_registered` |
| A14 | `::test_thread_subscribe_replaces_the_connection_topics`; `tests/test_rpc_threads_runs.py::test_thread_subscribe_returns_the_thread_topic_set`; `::test_unknown_thread_is_invalid_params` |
| A15 | `bash scripts/check.sh test` — the whole shipped suite stays green (see §8) |
| A16 | `bash scripts/check.sh all`; `python scripts/check-spec-first.py` (see §8) |

## 8. Executable evidence

Filled in by the implementation commit of this branch (09 §3.4: every number is pasted from the
command that produced it, never remembered).

```text
# The slice's own suites (real SQLite, real temp POSTEL_HOME, real git, real loopback GitHub,
# real LoopRuntime + R02 fake provider, real R05 gate+park; the tool round trip uses the real R04
# registry).
$ uv run pytest --collect-only -q --no-cov \
      tests/test_domain_protocol.py tests/test_rpc_bots_folders_groups.py \
      tests/test_rpc_threads_runs.py tests/test_rpc_repo_remote.py tests/test_rpc_caps_errors.py
tests/test_domain_protocol.py: 11
tests/test_rpc_bots_folders_groups.py: 12
tests/test_rpc_caps_errors.py: 9
tests/test_rpc_repo_remote.py: 11
tests/test_rpc_threads_runs.py: 25
$ uv run pytest -q --no-cov <same files>
68 passed

# The approval channel (A5/A7/D9): real R05 gate + one-shot park, no R01 stub.
$ uv run pytest --no-cov -o addopts="" -v tests/test_rpc_threads_runs.py \
      -k "park or approve or abort_while"
tests/test_rpc_threads_runs.py::test_park_approve_resumes_the_tool_exactly_once PASSED [ 25%]
tests/test_rpc_threads_runs.py::test_park_deny_feeds_the_denial_back_and_continues PASSED [ 50%]
tests/test_rpc_threads_runs.py::test_run_approve_refuses_unknown_expired_wrong_run_and_second_decisions PASSED [ 75%]
tests/test_rpc_threads_runs.py::test_abort_while_parked_ends_cancelled_and_leaves_no_answerable_ask PASSED [100%]
4 passed, 21 deselected in 0.19s

# Every reverse lock, including the two new D04 entries (append-only; main carried 145 after
# R08/C02 when this branch was rebased).
$ uv run pytest -q tests/test_reverse_checks.py
........................................................................ [100%]
148 passed

# Quality gates (identical script locally and in CI), on the rebased tree
# (origin/main f2ea7c8, after R05/C01/G07/V02/R06/A01/R07/R08/C02 merged).
$ bash scripts/check.sh all
2061 passed, 5 skipped in 224.01s (0:03:44)
Required test coverage of 60.0% reached. Total coverage: 89.16%
✅ lint / ✅ format / ✅ types / ✅ test
✅ docs
✅ layers
✅ codemap
✅ secrets
质量门禁全部通过

$ bash scripts/check.sh docs   → md 113 / 链接 637 / 模块符号行 1241 / 行数表 87 → ✅
$ bash scripts/check.sh layers → 97 个模块，97 条登记 → ✅

# 09 §1.1 spec-first: the branch's first commit is this document.
$ uv run python scripts/check-spec-first.py
first commit: a1953e7 docs(d04): spec for the RPC core — methods, events, caps, error codes
spec files in first commit: ['docs/design/issues/D04-rpc-core.md']
✅ 09 §1.1 spec-first OK
```

The two D04 injections (§6) were also run in isolation while developing, and each turned its
**named** test red for an assertion reason before the fix was reverted:
`test_caps_are_enforced_not_advertised` (caps check removed) and
`test_events_are_persisted_before_they_are_published` (persistence-before-publish dropped).

## 9. DoD checklist (09)

- [x] Spec is the **first commit** (`docs(d04): …`), branch `feat/d04-rpc-core`, one PR.
- [x] Acceptance → test mapping filled (§7); boundary matrix enumerated (§5).
- [x] `bash scripts/check.sh all` green; tail pasted in §8 and the PR body.
- [x] Two reverse injections (D04 #1/#2) added append-only; historical locks untouched.
- [x] Code map updated: new module page(s), module index, symbol line numbers, request path table,
      capability index, change-impact, pitfalls if needed.
- [x] 07 §1.3 + `errors.ERROR_TEXT` + tests change together; no unregistered code in `src/`.
- [x] 07 / 18 / codemap 04 are **additive only**; original text preserved.
- [x] No new dependency; no `storage/`, `runtime/`, `remote/`, `web/` edits except the documented
      additive `repo_service.get_pull_request` / `update` (D15) and the layer registration.
- [x] Deferred groups are absent from dispatch and listed in §4.
- [x] `python scripts/check-spec-first.py` → ✅.

## 10. Out of scope

- The D04b method groups (§4), transcripts/compaction (R06), ACP removal (A01),
  UI pages (U01/U02/U04/U07), schema changes (v10 stays final), worktree/PR review state machines.
- Repo caching: every `repo.*` read goes to the adapter/git (06 §8), no cache is introduced.
- Provider configuration loading and API-key resolution (A01): D04 ships the `RunFactory` seam and
  the honest "no provider configured" failure.

## 11. Open questions / notes for the wave-1 lead

1. **U-D04-1 — the D04-local state binding.** `api/protocol_store.py` binds the D01/D03 tables
   directly because R06's `RunStore` seam is in flight and `storage/` is outside this slice's write
   scope. R06 should absorb it (move to `storage/`, keep the handler protocol). Mitigation: the
   binding shares `open_state_db`, never writes tables another service owns, and is one file.
2. **U-D04-2 — production run wiring is A01's.** With `run_factory=None` (today) a send persists
   the message/run and fails the run with `ADAPTER_UNAVAILABLE`; A01 injects the real provider
   factory. This is honest but means U02 cannot show a live answer until A01 lands — call out in
   the M4 sequencing.
3. **U-D04-3 — group delete with live threads.** The v8 `threads` CHECK requires exactly one
   target and `threads.group_id` has no `ON DELETE`; "delete a group but keep its messages" needs a
   schema amendment (v11 or a target snapshot). D04 refuses the delete instead of silently
   cascading; expiry slice: the one that owns migrations after M4.
4. **U-D04-4 — `REMOTE_AUTH` projection is local to `remote.*`.** G01's `APP_ERROR_CODE` keeps
   `auth → PERMISSION_DENIED` because changing it would re-label the shipped M3 paths. A later
   slice may unify the projection (07 §1.3 already has both codes).
5. **U-D04-5 — `repo.bind` dual path.** With `remoteKind` absent the M3 local path runs unchanged;
   with `remoteKind=github` V01's validate-first path runs. Two implementations of "bind a local
   repo" now coexist (M3's `api/repository.py` and G06 via V01). Unifying them needs a migration of
   the shipped M3 payload/behaviour — recorded, not done here.
