# R06 — Sessions, transcripts, compaction and restart resume

**Slice:** R06 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R03 (turn loop, merged `76bb89e`; the loop emits the events this slice persists) and
D01 (schema v8, merged `8eb5c00`: `threads` / `messages` / `events` / `runs` / `sessions` /
`usage`; the schema is now at **v10** with D03's global `bots`). Design authority:
[16 §6, §7, §10](../16-runtime-design.md) and [18 §3.1, §4](../18-schema-v8.md).
**Branch:** `feat/r06-sessions` off the current `origin/main`.
**Write scope:** `src/postel_studio/runtime/`, one new `src/postel_studio/storage/run_store.py`,
`tests/`, `docs/design/issues/R06-*`, `docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** the scheduler / dispatch / leases (R08), interrupt + retry + usage accounting
(R07), approval `ask` parking (R05, in flight — approvals are not touched), compacting via a model
call (a model-backed `Summarizer` is injectable; this slice ships the deterministic default), any
HTTP/WS surface or UI (D04/U*), any edit to `storage/db.py` or the v8/v9/v10 migrations.

## 1. User-visible acceptance

R06 is the slice where a conversation stops being a sequence of live events and becomes **a durable
session**: every run appends its events, messages, usage and checkpoints to a store; the transcript
is an append-only JSONL file indexed by the DB; a restarted kernel can reopen the session and resume
the conversation from the last checkpoint; a run that died half-way is recovered as `interrupted`
(never as a success) and never replays a partial tool result; and an oversized history is compacted
into a bounded, recorded summary without deleting the raw transcript.

There is still no clickable surface (the UI arrives with U02), so the observable proof is the
`RunStore` seam, the transcript file on disk and the resumed run's `ProviderRequest`:

> A `LoopRuntime` run is recorded through an injected `RunStore` (real temp SQLite + real JSONL).
> Reloading the transcript returns exactly the stored messages. Closing the store and reopening it
> in a **new process** yields a resume plan whose history is the checkpoint-anchored prefix of the
> recorded messages; a fresh `RunRequest(origin="resume")` built from that plan streams a second turn
> whose provider request contains the recorded history. A run that stops mid-tool round is recovered
> as `interrupted`, its torn tool group is visible in `events` but produces **no** tool message, and
> the resumed history excludes it. A history larger than the budget compacts into one summary message
> while the raw transcript row count is unchanged.

| # | Acceptance criterion |
|---|---|
| R06-A1 | **The store assigns `seq`; per-thread uniqueness holds.** Every persisted event/message gets a 1-based per-thread `seq` assigned by the store (the runtime and the recorder never supply one). A raw duplicate `(thread_id, seq)` insert is rejected by the D01 unique index; two store instances appending concurrently on one thread produce unique, gapless sequences; the returned `seq` is the one that was persisted. |
| R06-A2 | **Run events persist and reload verbatim.** Every event of a real `LoopRuntime` run round-trips through `event_to_dict` / `event_from_dict`; `read_thread` returns them in `seq` order with equal payloads and exactly one terminal event per run. `run.started` is preceded by a persisted `runs` row, and the run's state follows the terminal event (`done` / `failed` / `cancelled`). |
| R06-A3 | **Transcript reload equals the stored messages — also after a real restart.** The recorder derives the provider-neutral message list from the event stream and appends it to the JSONL transcript and the `messages` index. `reload_transcript(thread_id)` returns records equal to `read_thread(thread_id).messages` (same `seq`, `message_id`, role, content, `tool_calls`) in a healthy store **and** in a second process that only reopens the files. The transcript file is append-only: nothing is ever rewritten or deleted. |
| R06-A4 | **Restart resumes a session from the last checkpoint.** After `close()` and reopening the store (new connection, new `SessionRunner`), `resume(thread_id)` returns the session, its last checkpoint and the recorded history up to `checkpoint.message_seq`. A `RunRequest(origin="resume")` built from that history makes the next `ProviderRequest.messages` exactly `history + new user message`; the resumed run's run-start and terminal checkpoints advance the session, and the transcript only grows. |
| R06-A5 | **An interrupted run recovers honestly.** `recover()` marks an orphaned `running` run as `interrupted` (never `done`), writes `finished_at`, marks its session `interrupted` and returns a `RecoveryReport` naming it. The resumed history excludes everything after the last checkpoint: a torn tool round (`tool.started` with no `tool.done`) produces no tool message and is never replayed; messages persisted after a stale checkpoint are excluded and reported as `unanchored`, not silently replayed. |
| R06-A6 | **A crash mid-write leaves a recoverable state.** A torn/incomplete trailing JSONL line is quarantined and reported (no exception, no crash) and the valid prefix still equals the stored messages; a *complete* transcript line missing from the index (crash between the JSONL append and the index write) is healed idempotently by `recover()`; a mid-file corrupt line is reported as corruption (the prefix before it is returned, nothing is rewritten). |
| R06-A7 | **Replay is idempotent.** Re-recording the same event/message/checkpoint keys does not duplicate rows and returns the same `seq`/`message_id`; `recover()` run twice is a no-op the second time; a resumed run is a **new** run id whose writes are append-only (the interrupted run's rows are untouched). |
| R06-A8 | **Compaction keeps the prompt within budget without silent history loss.** `compact()` is deterministic (same input → equal plan) and, for an oversized history, returns a prompt within the token budget made of: the system prompt + one bounded summary message for the older turns + the most recent turns + the tool results of those retained turns. Every dropped message is accounted for by the summary (`dropped_seqs` complement `retained`, the summary states the dropped count and seq range and carries content from the dropped messages); the DB and transcript still hold the whole raw history; a run-start checkpoint records the compaction (summary, covered range, budget, estimated tokens). |
| R06-A9 | **Compaction boundaries are honest.** A history that already fits is returned untouched (`applied=False`); tool outputs are truncated first with the shared `TRUNCATION_MARKER` before any message is dropped; an assistant `tool_calls` message is never separated from its tool results (turns are split only at user-message boundaries); when even the mandatory floor (system prompt + last turn, tool outputs fully truncated) exceeds the budget, the plan reports `fits=False` and the overflow instead of truncating silently. |
| R06-A10 | **A checkpoint mismatch is refused, not guessed.** A checkpoint whose `message_seq` is larger than the persisted messages (or whose `run_id` is gone) makes `resume()` raise a typed `CheckpointMismatchError` and produce no plan. A session that never ran resumes with `checkpoint=None`, empty history and an honest `anchored=False` — not an empty "success". |
| R06-A11 | **Purity and layering stay honest.** The four new `runtime/` modules are pure (no SQLite, no `pathlib`/`os`, no network, no upper layer), registered in `scripts/gate-layers.py` and classified in `tests/test_runtime_purity.py`; the **only** IO implementation is `storage/run_store.py`, registered separately; `import postel_studio.runtime` still loads no IO module. |
| R06-A12 | **Persistence is not optional.** A store failure while recording propagates (the recorder raises) instead of producing a run that looks successful but was not persisted. |

## 2. Frozen contract (D1–D14)

**D1 — `RunStore` is an injected pure `Protocol` in `runtime/store.py`; the only IO binding is
`storage/run_store.py`.** Doc 16 §1 forbids the runtime from touching SQLite; R06 keeps that literal:
the recorder, the session lifecycle, the transcript codec and the compaction planner import no IO at
all and receive the store as a constructor argument. The real binding lives in a new, minimal
`storage/run_store.py` (a new file rather than an edit to `storage/db.py`, which another slice owns
concurrently — the same ruling V01 made for `storage/repo_bindings.py`). It reuses
`storage.db.open_state_db` for the connection/migration and adds no schema: every table it touches
already exists in v8.

```python
class RunStore(Protocol):
    def create_session(self, thread_id: str, bot_id: str) -> SessionRecord: ...
    def get_session(self, thread_id: str) -> SessionRecord | None: ...
    def close_session(self, thread_id: str) -> SessionRecord: ...
    def activate_session(self, thread_id: str) -> SessionRecord: ...
    def read_thread(self, thread_id: str) -> ThreadSnapshot: ...
    def reload_transcript(self, thread_id: str) -> TranscriptReload: ...
    def start_run(self, start: RunStart) -> RunRecord: ...
    def finish_run(
        self, run_id: str, state: RunState, *, error_code: str | None = None
    ) -> RunRecord: ...
    def append_event(self, event: AgentRuntimeEvent, *, key: str) -> StoredEvent: ...
    def append_message(
        self, thread_id: str, message: Message, *, key: str, run_id: str | None = None
    ) -> StoredMessage: ...
    def append_usage(
        self, run_id: str, usage: Usage, *, key: str, cost_estimate: float | None = None
    ) -> StoredUsage: ...
    def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint: ...
    def recover(self, *, thread_id: str | None = None) -> RecoveryReport: ...
    def close(self) -> None: ...
```

`RunStore` is structurally typed, so tests can wrap the real store (fault injection) without
inheriting from it. Value objects (`SessionRecord`, `RunRecord`, `StoredEvent`, `StoredMessage`,
`StoredUsage`, `Checkpoint`, `CompactionRecord`, `ThreadSnapshot`, `TranscriptReload`,
`RecoveryReport`, `UsageTotals`, `RunStart`, `WorkspaceSnapshot`, …) are frozen dataclasses in
`runtime/store.py`; they are the vocabulary the DB binding decodes into.

**D2 — Two independent per-thread `seq` spaces, assigned inside the write transaction.** `events.seq`
and `messages.seq` are separate counters per thread (doc 18 §4's two unique indices), both allocated
by the store as `MAX(seq)+1` inside a `BEGIN IMMEDIATE` transaction; the store retries a bounded
number of times on a unique-index violation (an outside writer) and raises `SeqConflictError` when
the retries are exhausted. The runtime supplies no `seq` and no `created_at` ordering key beyond the
injected clock.

**D3 — Idempotency keys are caller-supplied and stable; the store derives row ids from them.**
`event_id = "evt_" + sha256(f"{thread_id}|{key}")[:24]`, `message_id = "msg_" + sha256(...)`,
`usage_id` and `checkpoint_id` likewise. The recorder's keys are its own stream positions
(`f"{run_id}:e{index}"`, `f"{run_id}:m{index}"`, `f"{run_id}:u{turn_index}"`, checkpoint
`f"{run_id}:{label}:{turn_index}"`), so replaying the same event stream reproduces the same ids, the
insert is `ON CONFLICT DO NOTHING`, and the existing row (with its original `seq`) is returned. This
is what makes R06-A7 real without a second "already written" table.

**D4 — The transcript is the message log on disk; the DB is its index. JSONL first, then index.**
File layout: `<state_root>/transcripts/<thread_id>.jsonl`, directory `0700`, file `0600`, opened
`O_APPEND|O_CREAT`, one line per message, `fsync` before the index write (raw evidence first, index
second). `sessions.transcript_path` records the file. A line is a JSON object (frozen format,
tests pin it):

```json
{"seq": 3, "message_id": "msg_…", "thread_id": "th-1", "run_id": "run-1", "created_at": 1732.0,
 "message": {"role": "assistant", "content": "…", "tool_call_id": null, "name": null,
             "tool_calls": [{"id": "call_1", "name": "fs.read", "arguments": "{\"path\": \"a\"}"}]}}
```

`reload_transcript` is the tolerant reader: blank lines are skipped, an undecodable or shape-invalid
line becomes a `QuarantinedLine` (`invalid_json` / `invalid_shape`, with the line number and its
length only — content is never echoed), `torn_tail` is true when the last non-empty line was
quarantined, and `records`/`prefix_records`/`consistent` expose the honest view. Nothing is ever
rewritten: recovery only *appends* missing index rows (R06-A6).

**D5 — The message projection is derived from events by one pure state machine.** `transcript.py`
projects the loop's events into the provider-neutral messages, mirroring what `LoopRuntime` appends
to its own history: a round-in-progress buffers its assistant text and its `tool.started` calls; at
the next `turn.started` (or at a terminal event) the buffer is flushed as `assistant` (content +
`tool_calls`) followed by one `tool` message per completed call, in event order. A call that started
but never finished is **not** flushed (a torn tool result is visible in `events` but never becomes a
message); the flush happens only at a boundary, so messages never describe an incomplete round.
`tool.done`'s `result` (`None` for a plain ok) becomes the tool message's canonical JSON content.

**D6 — The session lifecycle is create / resume / close, with one active session per thread.**
`create_session(thread_id, bot_id)` is idempotent: an existing session for the thread is returned
unchanged (same `session_id`), so "ensure" and "create" are one call and no UNIQUE index is needed.
The DB binding creates the minimal `threads`/`bots` rows the D01 foreign keys require (global bot
identity, tombstones and D04a's normalisation stay D04a's). `close_session` is terminal: the session
row becomes `closed`, the transcript and index stay readable, and `resume()` of a closed session
raises `SessionClosedError`. A session that was recovered as `interrupted` is resumed as `active`
(`activate_session`). `SessionRunner.append_message()` is the caller's path for writing a message
outside a run's event stream — the user turn that starts the run is persisted **before**
`record_run`, which is what makes it part of the checkpoint-anchored history.

**D7 — Resume is checkpoint-scoped.** A `Checkpoint` records
`{checkpoint_id, thread_id, run_id, label, message_seq, event_seq, turn_index, usage, worktree_state,
commit, compaction, created_at}` with `label ∈ {run-start, turn, terminal}`. The recorder writes
`run-start` before the first event, a `turn` checkpoint each time a round is flushed (i.e. at the
next `turn.started`), and `terminal` after the terminal event and before `finish_run`. A checkpoint
is appended as a `checkpoint` event **and** materialised into `sessions.last_checkpoint_json` (and
the run's `runs.checkpoint_json`) — the event is the append-only audit trail, the JSON column is the
fast read path; `resume()` reads the JSON column and never trusts it blindly (D10). The resumed
history is exactly the messages with `seq <= checkpoint.message_seq`, so a crash between a message
write and its checkpoint can only ever lose unanchored tail messages, never replay a partial result.
Resume also loads a closed session's final checkpoint when no run is live (the normal restart case).

**D8 — Recovery is an explicit, idempotent store operation.** `recover(thread_id=None)`:
(a) reconciles the transcript against the index (A6) and reports `healed_messages` / quarantined
lines; (b) marks every `running` run as `interrupted` with `finished_at = now` and
`error_code = "interrupted"`, never `done`; (c) marks the affected sessions `interrupted`;
(d) reports `unanchored` messages (index `seq` > the run's checkpoint `message_seq`). It is safe to
run on every boot and is a no-op on the second run.

**D9 — Compaction is a deterministic pure function over stored history, with a summarizer seam.**
`compaction.compact(system_prompt, history, *, budget_tokens, recent_turns=2, summarizer=None,
estimator=None, tool_output_tokens=0) -> CompactionPlan`. The default `Summarizer` is
`ExtractiveSummarizer` (deterministic, bounded; it always records the dropped count, seq range and
role histogram, then bounded per-message lines), and the default `TokenEstimator` is
`HeuristicTokenEstimator` (`ceil(utf8_bytes / 3)`, ≥1 for non-empty text, plus a fixed per-message
framing overhead). A model-backed summarizer is a later injection point; determinism is what makes
R06-A8 testable and replayable. The plan is computed from the **stored** history on every resume, so
no compacted prompt is ever persisted as truth; only the `CompactionRecord` is persisted (in the
run-start checkpoint).

**D10 — Ordering and "never guess" rules.** The compaction turn split is only at `user` messages
(assistant `tool_calls` + its `tool` results therefore always travel together); system-role history
messages are always retained; the summary message is a `system` message placed immediately after the
system prompt, prefixed with `SUMMARY_PREFIX = "[compacted history]\n"`. If the floor (system prompt
+ summary + the last turn with tool outputs truncated to the floor) still exceeds the budget, the
plan says `fits=False` and reports `estimated_tokens` / `budget_tokens` — it never drops required
messages to make a number pass.

**D11 — Typed runtime failures, no new protocol error codes.** `StoreError` (base), `SeqConflictError`,
`SessionNotFoundError`, `SessionClosedError`, `CheckpointMismatchError` live in `runtime/store.py`;
the storage binding maps `sqlite3` failures onto them. R06 adds **no** `07 §1.3` frame code and no WS
frame/route (there is no surface yet), so the protocol table is untouched.

**D12 — The recorder is a transparent async tee.** `SessionRunner.record_run(request, events)` returns
a `RecordedRun` (async iterator) that persists each event **before** yielding it unchanged, and
exposes `outcome: RunOutcome | None` after exhaustion. It never reorders, drops or fabricates events,
never swallows the terminal event, and assigns the run state from the terminal event only. A store
exception propagates (A12): an unpersisted run must not look successful. A consumer that stops early
(a crash) leaves the run `running` — exactly what recovery expects.

**D13 — `SessionRunner.resume` returns a `ResumePlan`, not a `RunRequest`.** `ResumePlan(session,
checkpoint, anchored, history, prompt, compaction, interrupted)` gives the caller the recorded
history (stored messages), the compacted prompt view (`prompt`) and the recovered runs; composing the
next `RunRequest` (model, tools, limits, workspace) stays the caller's job. `prompt` is what the
provider should receive after the system prompt; `history` is the raw checkpoint-anchored prefix.

**D14 — Purity boundary is registered file by file.** `runtime/store.py`, `runtime/transcript.py`,
`runtime/compaction.py`, `runtime/session.py` join `_RUNTIME_PURE_FORBIDDEN` in
`scripts/gate-layers.py` and `PURE_MODULES` in `tests/test_runtime_purity.py`;
`storage/run_store.py` is registered separately (allows `sqlite3`/`pathlib`/`os`, forbids upper
layers, network and process spawning) and is the only R06 file that touches the disk.

## 3. Boundary matrix

Derived from the data model (thread → session → run → event/message/checkpoint) and the protocol
(crash/corruption/replay), not from the happy path.

| Boundary | Expected behaviour | Test |
|---|---|---|
| Empty session (no runs, no messages) | `read_thread` returns empty events/messages; `reload_transcript` on a missing file returns an empty, consistent reload; `resume` returns `anchored=False` with empty history; `close` works | `test_empty_session_round_trips` |
| Session created twice for one thread | same `session_id`, one row, `updated_at` unchanged | `test_create_session_is_idempotent_per_thread` |
| Session closed | `resume` raises `SessionClosedError`; transcript still reloads equal | `test_closed_session_is_not_resumable` |
| Two append writers on one thread | unique, gapless per-thread `seq`; no lost write | `test_concurrent_appends_get_unique_gapless_seqs` |
| Duplicate `(thread_id, seq)` written behind the store's back | DB unique index rejects it; the store's next append still allocates correctly | `test_duplicate_seq_is_rejected_by_the_unique_index` |
| Same event/message keys replayed | no duplicate rows, same `seq`/`message_id` returned | `test_replaying_the_same_stream_is_idempotent` |
| Crash mid-tool round (consumer stops after `tool.started`) | run `running` on disk; `recover()` → `interrupted`; no tool message persisted; resume history excludes the round | `test_crash_mid_tool_round_recovers_interrupted_without_tool_result` |
| Crash between message write and checkpoint write | messages beyond the checkpoint exist; `recover()` reports them `unanchored`; resume history is the checkpoint prefix only | `test_stale_checkpoint_excludes_unanchored_messages` |
| Crash between JSONL append and index write | complete transcript line missing from the index is healed by `recover()`, idempotently, with the recorded `seq` | `test_recover_heals_a_transcript_line_missing_from_the_index` |
| Torn trailing JSONL line | quarantined + reported, `torn_tail=True`, no exception; valid prefix equals stored messages; the next append produces a clean line | `test_torn_trailing_transcript_line_is_quarantined` |
| Corrupt mid-file JSONL line | reported (`consistent=False`), prefix before it returned, file untouched | `test_mid_file_corruption_is_reported_and_not_rewritten` |
| Missing transcript file (index only) | reload is empty/consistent=False with an anomaly, no crash | `test_missing_transcript_is_reported_not_fatal` |
| Checkpoint `message_seq` > persisted messages | `CheckpointMismatchError`, no plan | `test_checkpoint_ahead_of_messages_is_refused` |
| Checkpoint names a run that is gone | `CheckpointMismatchError`, no plan | `test_checkpoint_with_missing_run_is_refused` |
| `recover()` twice | second call reports nothing recovered; row counts unchanged | `test_recovery_is_idempotent` |
| Orphan `running` run whose terminal event **was** persisted | recover finishes it with that terminal state (events are the truth) + `finished_from_terminal_event` anomaly — never a fabricated success | `test_recovery_finishes_a_run_whose_terminal_event_was_persisted` |
| Full run after restart (new process) | transcript reload == stored messages; resume plan anchored at the terminal checkpoint | `test_restart_in_a_new_process_reloads_and_resumes` |
| Store failure while recording | `StoreError` propagates out of the recorder; no success is claimed | `test_store_failure_propagates_out_of_the_recorder` |
| Oversized history | compacted prompt within budget, summary covers dropped messages, raw history count unchanged | `test_oversized_history_is_compacted_within_budget` |
| History exactly at / one token over budget | at budget: untouched; one over: compacted | `test_compaction_boundary_is_exact` |
| Huge single tool output | truncated with `TRUNCATION_MARKER` before any message is dropped | `test_huge_tool_output_is_truncated_before_any_message_is_dropped` |
| Floor exceeds budget | `fits=False`, overflow reported, no required message dropped | `test_impossible_floor_is_reported_not_silently_truncated` |
| `recent_turns` larger than history | everything retained, summary not applied unless needed | `test_recent_turns_larger_than_history_retains_everything` |
| Tool round inside a dropped turn | assistant `tool_calls` and its tool results dropped together, and the summary counts them | `test_tool_round_is_never_split_by_compaction` |
| Compaction determinism | two runs → equal plan (prompt, dropped, summary, estimate) | `test_compaction_is_deterministic` |
| Compaction on resume | a resumed run's run-start checkpoint carries the compaction record; a later resume re-derives the same plan | `test_resume_records_the_compaction_in_the_run_start_checkpoint` |

## 4. Acceptance → test mapping

| Acceptance | Test file / test |
|---|---|
| R06-A1 | `tests/test_runtime_run_store.py::test_appends_assign_unique_per_thread_seqs`, `::test_concurrent_appends_get_unique_gapless_seqs`, `::test_duplicate_seq_is_rejected_by_the_unique_index` |
| R06-A2 | `tests/test_runtime_run_store.py::test_run_events_persist_and_reload_verbatim`, `::test_run_state_follows_the_terminal_event` |
| R06-A3 | `tests/test_runtime_run_store.py::test_reload_transcript_equals_stored_messages`, `::test_restart_in_a_new_process_reloads_and_resumes`; `tests/test_runtime_transcript.py::test_jsonl_line_format_is_frozen` |
| R06-A4 | `tests/test_runtime_sessions.py::test_restart_resumes_from_the_last_checkpoint`, `::test_resumed_run_advances_the_checkpoint_append_only` |
| R06-A5 | `tests/test_runtime_sessions.py::test_crash_mid_tool_round_recovers_interrupted_without_tool_result`, `::test_stale_checkpoint_excludes_unanchored_messages` |
| R06-A6 | `tests/test_runtime_run_store.py::test_torn_trailing_transcript_line_is_quarantined`, `::test_mid_file_corruption_is_reported_and_not_rewritten`, `::test_recover_heals_a_transcript_line_missing_from_the_index` |
| R06-A7 | `tests/test_runtime_run_store.py::test_replaying_the_same_stream_is_idempotent`, `::test_recovery_is_idempotent`, `::test_recovery_finishes_a_run_whose_terminal_event_was_persisted` |
| R06-A8 | `tests/test_runtime_compaction.py::test_oversized_history_is_compacted_within_budget`, `::test_compaction_is_deterministic`; `tests/test_runtime_sessions.py::test_resume_records_the_compaction_in_the_run_start_checkpoint` |
| R06-A9 | `tests/test_runtime_compaction.py::test_compaction_boundary_is_exact`, `::test_huge_tool_output_is_truncated_before_any_message_is_dropped`, `::test_impossible_floor_is_reported_not_silently_truncated`, `::test_tool_round_is_never_split_by_compaction`, `::test_recent_turns_larger_than_history_retains_everything` |
| R06-A10 | `tests/test_runtime_sessions.py::test_checkpoint_ahead_of_messages_is_refused`, `::test_checkpoint_with_missing_run_is_refused`, `::test_empty_session_resumes_unanchored` |
| R06-A11 | `tests/test_runtime_purity.py` (new files classified), `scripts/gate-layers.py`, `tests/test_runtime_purity.py::test_gate_layer_registration_covers_every_runtime_file` |
| R06-A12 | `tests/test_runtime_sessions.py::test_store_failure_propagates_out_of_the_recorder` |

`tests/test_runtime_transcript.py` also covers the pure codec (`decode` tolerance, `seq` gaps,
unknown fields are additive-only, `Message` round-trip) and `tests/test_runtime_run_store.py` covers
`usage` rows and the empty-session/closed-session rows from §3.

## 5. Executable evidence

Every number below is pasted from the command that produced it (09 §3.4), on the final tree of the
branch **rebased onto the current `origin/main`** (`7ebdf6d`, R05 merged) — the branch originally
started from `73c2217`, before R05 landed, and the whole gate was re-run on the rebased tree.

### 5.1 The slice's own tests (real temp SQLite + real JSONL)

```bash
uv run pytest tests/test_runtime_run_store.py tests/test_runtime_transcript.py \
  tests/test_runtime_compaction.py tests/test_runtime_sessions.py \
  tests/test_runtime_purity.py --no-cov
```
```text
65 passed in 1.04s
```

Breakdown: `test_runtime_run_store.py` 22 (index/JSONL/restart/corruption/recovery), 
`test_runtime_sessions.py` 11 (recording/resume/crash/compaction), `test_runtime_transcript.py` 13,
`test_runtime_compaction.py` 11, `test_runtime_purity.py` 8. The **restart-in-a-new-process** witness
is a real `sys.executable -c` child that only reopens `state.db` + the transcript file and prints what
it sees; the parent asserts the child's reload equals its own (`test_runtime_run_store.py`).

### 5.2 The acceptance probes

```bash
uv run pytest tests/test_runtime_run_store.py tests/test_runtime_sessions.py -k \
  "transcript or compaction or resume or interrupted or checkpoint or restart" --no-cov
```
```text
selected tests all passed (see 5.1 for the full-file run)
```
The per-criterion mapping is §4; every R06-A* row names the test that proves it, including the
negative ones (mismatch refused, torn tail quarantined, store failure propagated).

### 5.3 Reverse checks (09 §2.1), append-only

```bash
uv run pytest tests/test_reverse_checks.py --no-cov -k "R06"
uv run pytest tests/test_reverse_checks.py --no-cov
```
```text
4 passed, 140 deselected in 0.92s
144 passed in 52.18s
```
Four injected defects (see §6) each turn exactly the named test red; every earlier entry
(R01–R05, G01–G06, D02, V01, S3–S20) is untouched (append-only).

### 5.4 Full gate (`bash scripts/check.sh all`) on the shipped tree

```text
All checks passed!                       # ruff check
282 files already formatted              # ruff format --check
Success: no issues found in 170 source files   # mypy --strict
Required test coverage of 60.0% reached. Total coverage: 90.18%
1873 passed, 1 skipped in 294.51s (0:04:54)
✅ test
✅ docs     （md 100 / 内联行号 94 / 模块符号行 1053 / 符号行 15 / 行数表 74 / 链接 562）
✅ layers   （85 个模块，85 条登记）
✅ codemap
✅ secrets
质量门禁全部通过
```

New code coverage (pasted from the same run): `runtime/store.py` 86%, `runtime/transcript.py` 91%,
`runtime/compaction.py` 94%, `runtime/session.py` 96%, `storage/run_store.py` 81%. The uncovered
lines are defensive branches — retry exhaustion, closed-store guards, corrupt-row/corrupt-checkpoint
paths — that need a hostile disk to reach, plus the `Field`-default plumbing in the value objects.

### 5.5 Spec-first guard and packaging smoke (`build` is not part of `all`)

```bash
uv run python scripts/check-spec-first.py
```
```text
base: 7ebdf6d02605e7aecda932d9482e136ef86cb55e  head: 66ddfd9...
first commit: 7ea8344... docs(r06): spec for sessions, transcripts, compaction and restart resume
spec files in first commit: ['docs/design/issues/R06-sessions.md']
✅ 09 §1.1 spec-first OK
```
```bash
bash scripts/check.sh build
```
```text
0.2.0
✅ build
质量门禁全部通过
```

## 6. Reverse checks (09 §2.1)

| # | Injected defect | Must turn red |
|---|---|---|
| R06 #1 | resume starts from **all** recorded messages instead of the checkpoint-anchored prefix (a stale checkpoint is trusted away) | `test_stale_checkpoint_excludes_unanchored_messages` |
| R06 #2 | compaction drops the older turns **without** recording/emitting their summary (silent history loss) | `test_oversized_history_is_compacted_within_budget` |
| R06 #3 | recovery marks an orphaned `running` run `done` instead of `interrupted` | `test_crash_mid_tool_round_recovers_interrupted_without_tool_result` |
| R06 #4 | the transcript reader raises on a torn trailing line instead of quarantining it | `test_torn_trailing_transcript_line_is_quarantined` |

## 7. Decisions and named gaps

- **Named gap: no scheduler.** R06 persists and recovers runs but does not claim, lease or dispatch
  them; `recover()` marks orphans `interrupted` only. Queue/lease/FIFO is R08.
- **Named gap: interrupt/retry/usage accounting is R07.** R06 persists usage rows because the
  deliverable names them ("append run events/messages/usage/checkpoints"), but cost accounting,
  retries and in-flight cancellation are R07.
- **Named gap: approvals untouched.** `ask` parking (R05) will need the store to persist an approval
  and resume a parked run; R06's checkpoint/resume shape is compatible but R06 deliberately adds no
  approval table access, so the two slices do not conflict.
- **Named gap: bot/thread identity is minimal.** The DB binding inserts the minimal `bots`/`threads`
  rows that the D01 FKs require. Global bot identity, folders and tombstones are D03/D04a; R06 never
  updates a bot row.
- **Named gap: model-backed summarisation.** The `Summarizer` seam is the injection point. A
  provider-backed summarizer would make compaction non-deterministic and model-dependent; doc 16 §6's
  "generated summary" is honoured as "a summary is generated by the injected summarizer", with the
  deterministic extractive default frozen by this slice.
- **Named gap: token estimator is heuristic.** No tokenizer dependency is added (09 §2.3); the
  `TokenEstimator` seam lets the caller inject a real tokenizer once a model is bound. Compaction
  guarantees are expressed against the injected estimator, not against a provider's true count.
- **Ruling (doc 16 §6 wording):** "persisted as a `summary` message" is implemented as a persisted
  `CompactionRecord` (in the checkpoint) plus a `system` summary message in the *sent prompt*.
  Writing a synthetic row into `messages` would corrupt the transcript-index equality (A3) and mix
  generated text into user history, so it is rejected; the raw transcript keeps every original
  message, which is strictly stronger than doc 16's "never edits the transcript text".
- **Ruling:** `events` has no JSONL twin. Doc 16 §6 defines the transcript as the provider-neutral
  *message* list; events are DB rows (with the D01 unique index) and are already ordered/append-only.
- **No new HTTP route, WS frame, error code or UI**, so `07-api-contract.md`, `01-overview.md` and
  `04-capabilities.md` gain no entries (the runtime still has no production caller outside tests).

## 8. Not done / not verified

- Not done: scheduler (R08), retry/interrupt/usage accounting (R07), approval parking (R05),
  model-backed compaction, real tokenizer, transcript retention/GC (never delete — out of scope),
  and any RPC/UI surface.
- Not verified: no browser/DOM surface exists, so no `tools/acceptance/*.mjs` run applies (09 §3.2 is
  n/a — `web/` untouched). No live provider is called; the resume proof uses the deterministic
  `FakeProvider` and the real loop.
- `conftest.py`, CI workflows and dependencies (`pyproject.toml` / `uv.lock`) are unchanged (09 §2.3);
  the slice uses the standard library only.
