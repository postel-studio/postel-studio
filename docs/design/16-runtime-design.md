# 16 · Native runtime design (P02)

**Status:** design freeze draft, 2026-11-30. Port target of Rakazo's agent runtime, implemented in
Python. Slices R01–R09 in [15](15-build-plan-70.md). Provider decision (2026-11-30): implement
**OpenAI Chat Completions compatible**, **Anthropic Messages**, and **OpenAI Responses** protocol
adapters.

## 1. Contract

```python
class AgentRuntime:
    def run(self, request: RunRequest) -> AsyncIterator[AgentRuntimeEvent]: ...
    async def abort(self, run_id: str) -> None: ...
```

`RunRequest`: `run_id`, `thread_id`, `bot_id`, `model` (provider + model id), `system_prompt`,
`messages` (history slice), `tools` (namespaced descriptors), `limits` (turns, tokens, wall clock,
tool output bytes), `approval_policy` (`never|auto|ask` + rules), `workspace` (worktree path, branch),
`mcp_session` (loopback MCP client), `origin` (`user|routine|review|resume`).

The runtime never touches the network, GitHub, or the DB directly: model calls go through
`ModelProvider`, tools go through `ToolRegistry` (native tools + MCP bridge), persistence through
`RunStore`, approvals through `ApprovalGate`.

## 2. Events

One union, emitted in order and persisted as `events` rows with per-thread `seq`:

| `type` | Fields | Purpose |
|---|---|---|
| `run.started` | run_id, thread_id, bot_id, model | turn begins |
| `text.delta` / `text.done` | delta, text | streamed assistant text |
| `thinking.delta` | delta | reasoning stream (provider-gated) |
| `turn.started` / `turn.done` | index, finish_reason, usage | model round boundary |
| `tool.started` / `tool.updated` / `tool.done` | call_id, name, input, result, state (`running/ok/error/denied`) | tool lifecycle |
| `ask` | call_id, question, tool, risk | approval request (pauses the run) |
| `usage` | prompt_tokens, completion_tokens, cached_tokens, cost_estimate | accounting |
| `checkpoint` | label, worktree_state, commit | resumable state |
| `subagent.started` / `subagent.done` | child_run_id, bot_id, result | delegated bots (M1: stub/limited) |
| `run.done` / `run.error` / `run.cancelled` | reason, code, message | terminal state |

Events are additive-only; consumers ignore unknown fields. `seq` is assigned by the store, not the
runtime.

**Timestamps come from the event row (C11).** An event's persisted `created_at` is the clock a
replay (`thread.events`) reads, so it is also the clock a live frame carries: `run.started`'s
`createdAt` is the timestamp of the persisted `run.started` event row, not the run row's
`created_at` (they differ by the ~1 ms between "the run row exists" and "the first event exists").
One clock, so `thread.events` replays exactly the frame the subscriber saw — D06 F4's skew, closed
without a payload change.

## 3. Turn loop

1. Load bot config + thread history + workspace facts; build provider-neutral message list.
2. Call `ModelProvider.stream()` with tool schemas; relay `text`/`thinking` deltas as they arrive.
3. Accumulate tool calls; on tool call:
   - run `ApprovalGate.check()` → `never` refuses anything the permission ladder did not grant,
     `auto` executes what fits the task and **asks** for what is out of scope or irreversible
     (R10), `ask` asks for everything the ladder did not grant; an `ask` parks the run;
   - execute through `ToolRegistry`, stream `tool.updated` for long-running tools;
     **the shipped loop's one mid-flight state change is a retried attempt** (C11): the tool seam is
     one `await execute(call) -> ToolResult` with no progress callback, so a tool call is
     `started` → (`updated` per retried attempt) → `done`. The retry emits
     `tool.updated {state:"running", output:"tool execution failed; retrying"}` before the jittered
     backoff (0.5 s … 8 s) — the window in which a card would otherwise say `running` with nothing
     behind it. That is what makes `agent.tool.updated` a topic with a producer rather than a
     subscription that waits forever (D06 F3). A tool call that is not retried emits no
     `tool.updated` at all: there is no state to report between start and finish;
   - append tool result and continue.
4. Stop when: no tool calls and finish reason is `stop`, max turns/tokens/wall clock hit, abort
   requested, or a fatal provider/tool error.
5. Persist transcript + usage + checkpoint; emit terminal event.

Interrupt semantics: `abort()` sets a cancellation token; the loop cancels the in-flight model/tool
call, emits `run.cancelled`, and leaves the transcript consistent (no partial tool result). A
cancelled run is restartable from the last checkpoint only; otherwise the user retries.

Retries: provider 429/5xx/timeout retried with jittered backoff (max 3, only before any tool call
executes in that turn); tool calls are never retried automatically unless the tool is idempotent and
declares it.

## 4. Model providers

`ModelProvider.stream(request) -> AsyncIterator[ProviderChunk]`; capabilities:
`tools`, `parallel_tool_calls`, `reasoning`, `images`, `max_context`, `streaming`.
Provider chunks are normalised into text/thinking/tool-call/usage/finish.

| Adapter | Wire format | Tool calls | Notes |
|---|---|---|---|
| `openai_chat` | `POST /chat/completions`, SSE | `tool_calls` deltas | base_url + api_key; covers DeepSeek, OpenRouter, Ollama, LM Studio; `reasoning_content` when present |
| `anthropic_messages` | `POST /v1/messages`, SSE | `tool_use`/`tool_result` blocks | system prompt separate; max_tokens required; thinking blocks when enabled |
| `openai_responses` | `POST /responses`, SSE | response items + function calls | used where a provider exposes only Responses; normalised to the same chunks |

Provider registry: `models` rows (provider, model id, context, tool support, cost). Capability flags
come from config + probe result, never hardcoded per bot. Errors normalise to
`provider_auth | provider_rate_limit | provider_context | provider_network | provider_invalid`.
Secrets are resolved through the local vault at call time; never logged, never put into prompts.

## 5. Tools and approvals

Tool descriptor: `{name, description, input_schema, category, risk, idempotent, timeout_ms,
max_output_bytes, source}`. Namespacing: native `fs.*`, `exec.*`, MCP bridge `git.*` / `repo.*`.

M1 native tools (worktree-confined):

| Tool | Behaviour |
|---|---|
| `fs.list` / `fs.read` | list/read under the worktree root; path traversal rejected |
| `fs.write` / `fs.patch` | write/patch files; size caps; binary refused |
| `exec.run` | run a command with cwd = worktree, scrubbed env, timeout, output cap; deny-list (`sudo`, `rm -rf /`, network unless allowed) |
| `git.status` / `git.diff` / `git.log` | read-only git facts |
| MCP `git.*` | through the loopback MCP server (doc 17): repo read, branches, commits, worktree, commit, push, PR/comment |

`ApprovalGate` modes `never|auto|ask` with rules (`always_allow|require_approval|deny`) matched by
tool, category, path glob, and command pattern. Defaults: read-only tools allow in `auto`; writes
require approval in `ask`; dangerous exec always ask or deny. An approval decision is itself
persisted and auditable.

## 6. Sessions, transcripts, compaction

- Transcript: append-only JSONL under the app home, indexed by `messages`/`events` rows; content is
  the provider-neutral message list, not provider payloads.
- Session: one active session per thread; resume loads from the last checkpoint (transcript + run
  state + worktree state).
- Compaction: when the prompt would exceed the model context, replace the oldest turns with a
  generated summary message (bounded, persisted as a `summary` message); tool outputs are truncated
  first (marker `truncated`). Compaction never edits the transcript text; it only changes what is
  sent next.
- Restart: the scheduler marks orphaned `running` runs as `interrupted` on boot; resumable runs can
  continue from checkpoint.

## 7. Scheduler and run states

Single process, one worker loop. States:
`queued → running → waiting_approval → running → done | failed | cancelled | interrupted`.
Rules: one active run per Bot; thread queue is FIFO; dispatch is transactional (claim + lease row in
SQLite); a run that is `waiting_approval` does not block other Bots; on process exit, `running` runs
become `interrupted` and are resumable from checkpoint. No distributed leases/fences (single-user).

## 8. Security boundaries

- Worktree confinement: all file/exec tools are rooted at the Bot's worktree; the repo checkout and
  app home are out of reach except via explicit git tools.
- Environment scrubbing: no app secrets in the child env; only an allow-list (`PATH`, locale, git
  identity), commands run with a timeout and PTY-less output cap.
- Prompt injection: tool results and remote comments are untrusted content; the system prompt marks
  them as data; approvals are evaluated on the tool call, not on model text.
- Remote writes go only through PRP/MCP tools and are audited; approval rules cannot be bypassed by a
  provider or a bot.

## 9. Port map (from Rakazo)

See [15 §3.1](15-build-plan-70.md). Ported: runtime contracts/events, Pi loop shape, tool schema
conventions, action-approval semantics, transcript storage shape, run states/checkpoints/steering.
Not ported: cloud computers/sandbox providers, Postgres leases/fences, Pi subscription providers,
multi-tenant auth. Verbatim code keeps Apache-2.0 headers + NOTICE.

## 10. Acceptance (R01–R09)

| Slice | Proof |
|---|---|
| R01 | typed events emitted by a stub runtime; schema round-trip |
| R02 | fake provider streams text/thinking/usage; capabilities surfaced |
| R03 | one prompt streams end-to-end; provider errors normalised |
| R04 | tool reads/edits/runs inside a worktree; audit row written; outside path rejected |
| R05 | denied tool never executes; `ask` parks and resumes; `auto` proceeds; rules matched by path/category |
| R06 | restart resumes a session; transcript reload equals stored messages |
| R07 | abort stops within one turn; retry rules; usage recorded |
| R08 | scheduler claims once, survives restart, no double dispatch |
| R09 | fake-provider conformance suite green incl. interrupt/approval/compaction |

## 11. Open questions

- Subagent depth in M1: exposed but limited to one level (default: 1; document cap).
- Steam/steering: Rakazo supports mid-turn steering; M1 = queue a user message for the next turn,
  true mid-turn steering is a follow-on.
