# 13 · Rakazo protocol anatomy and the fork plan

**Status:** studied 2026-11-29 at Rakazo commit `fd3075a` (Apache-2.0). Recorded after the decision
to **build Postel on Rakazo** instead of porting it into Python.

> **A03 note:** dated record. Where it says the agent core has "no ACP", read that as the decision
> that A01 later implemented (historical context, not a live path).

**This supersedes D15 (stay Python).** D16 (ACP retired in favour of an in-process runtime) is
already the Rakazo shape and still holds — and as of A01 it is **implemented**, not planned
([A01](issues/A01-acp-removal.md)). D17 (Rakazo-derived visual language) stays.

## Layers

1. **Contracts** — `packages/contracts/src`. One `appContract` composes per-domain RPC maps
   (`account`, `billing`, `spaces`, `server`, `computers`, `models`, `bots`, `threads`, `runs`,
   `meetings`, `calendar`, `routines`, `artifacts`, `skills`, `integrations`). Every procedure is
   `oc.input(zod).output(zod)`; `RpcPath` / `RpcInput` / `RpcOutput` are derived from the map, so
   the client and server cannot drift. IDs are branded `Id`; targets are validated with
   `superRefine` (e.g. `threadTarget` requires exactly one of `botId` / `groupId`).
2. **Transport** — oRPC over fetch at `/rpc/*` (`apps/api/src/http/rpc-route.ts`). Better Auth
   resolves a session to an actor `{ userId, spaceId }`; cross-site cookies are refused; body
   limits apply; a client-build gate rejects stale apps. `eventIterator(...)` outputs
   (`threads.subscribe`, `notifications.subscribe`, `subscribeCalls`) are long-lived HTTP streams
   (SSE-style). Domain errors extend `ClientError` with a kind and a stable code; `handleRpcError`
   translates them once (401/403/404/409/429/503 …), and database outages answer 503 with
   `Retry-After`.
3. **Data** — Postgres + Prisma (`packages/db/prisma/schema.prisma`). Threads own messages and
   events with per-thread `seq`; runs carry `status`, `trigger`, `leaseOwner`, `leaseFence`,
   `leaseExpiresAt`, `wakeAt`, `checkpoint`; `ActionApprovalRule` holds approval policy;
   `ChatGroup` + `ChatGroupMember` is the group chat; `Computer` is the sandbox record.
4. **Realtime** — the server writes `ProductEvent` rows (`events` table) and fans out through
   `PostgresRealtimeFanout` (`LISTEN/NOTIFY`). Clients never poll: they read once, keep
   `threads.subscribe` / `notifications.subscribe` open, and re-read the authorized RPC when a
   signal arrives. Every product event has `{spaceId, threadId, botId, seq, type, runId, payload}`.
5. **Agent runtime** — `AgentRuntime.run(request) -> AsyncIterable<AgentRuntimeEvent>` plus
   `abort(runId)` and `describe()` (`packages/adapter-kit/src/interfaces.ts`). Events are
   `text | thinking | turn | steered | progress | tool | ask | takeover | usage | checkpoint |
   yielded | subagent | done`. `PiAgentRuntime` is the in-process implementation (Pi agent core);
   `docs/run-execution.md` defines dispatch (direct, in-process), atomic run leases/fences,
   draining, recovery and timing. This is the boundary the ACP adapter used to be.
6. **Approvals** — mode `never | auto | ask`; rules with effect `always_allow |
   require_approval | deny` over `tool | connector | category | site`; approval cards are
   non-blocking chat messages; the checker model is optional.
7. **Groups** — native: `CreateGroupInput { name, botIds }` with 2–10 distinct bots, each group
   has a thread, and `@mentions` target bots/groups/routines/connectors.
8. **Computers** — provider-neutral `SandboxProvider` (provision, home revisions/checkout/commit,
   screen/observe/act, takeover, storage); kinds are opaque provider ids resolved through adapter
   descriptors, never branched on in shared code.

## What Postel reuses

- Contracts + oRPC transport + zodiac validation + error mapping + build gate: all of it.
- `threads` / messages / events / realtime fanout / `notifications.subscribe`: the whole
  chat-and-run protocol, including groups and steering.
- `AgentRuntime` + `PiAgentRuntime` + run execution/leases/drain: the agent core, no ACP
  (Postel's version is `runtime/contract.py` + `runtime/loop.py` + `scheduler/runs.py`).
- Approvals and the action gating model: reuse for tool gating and review policy.
- Chat UI (`chat-ui`), design system (`ui-web`, `ui-tokens`), settings/approval cards.
- The `Space` isolation model with a single default space for a loopback single-user install.

## What Postel adds (new domains)

| Domain | Shape |
|---|---|
| **Repo** | entity in the space: path, origin/upstream, default branch, pending-review count; RPC `repos.list / get / tree / readme / commits / branches`; visible only when the user opens the repo list |
| **Worktree** | a new provider family, `worktree`, implementing the workspace operations the tools need (read/edit/run/git) against a local git worktree per `(bot, repo)`; the Computer stays available but is not required. Workspace tab reads this |
| **Workstream** | allocation of a repo branch to a Bot: branch name, base sha, state, tasks; feeds the Bot's Workspace and Submissions panels |
| **Submission** | review request over a branch: base/head, rounds, state (`open → reviewed → approved → integrated`), review comments anchored to file/line, decision; `submission.*` RPC and events |
| **Review policy** | repo-level `manual / assisted / auto`, protected paths always manual; maps to approval rules + submission transitions; maintainer Bot is a capability on a Bot |
| **Repo group** | optional `repoId` on `ChatGroup` (仓库群聊), which injects repo context into the group prompt |
| **Repo view** | client pages under the existing shell: Code / Pull requests (submissions) / Issues (honest empty) / Actions / Projects / Security / Insights; rail stays Bots + groups, repo list is secondary |

## What to strip for the single-user loopback product

Organizations/SCIM, billing/payments, external messaging surfaces, voice/calls, meetings,
pages/artifacts sharing, mobile/desktop clients, `apps/www`, sandbox providers except a local
worktree (optionally a local VM), BYO-cloud features. Auth can stay Better Auth with a local
account or be reduced to a loopback session; either way the kernel stays bound to `127.0.0.1`.

## Consequences and open decisions

- Stack becomes Node 24 + pnpm 12 + Postgres (plus optional Docker) instead of uv/SQLite; local
  install gets heavier — decide whether to ship Postgres (Compose) or embed a Postgres-compatible
  store.
- License: Apache-2.0 + NOTICE; the fork must keep the notice and state modifications. `NOTICE`
  and `docs/design/12-rakazo-borrowing.md` already record this.
- Repository strategy: fork `postel-studio` from Rakazo (keeping history) vs a new repo derived
  from it; the current Python repo becomes legacy.
- The Python prototype (docs/design/prototype v3) is now a **design reference**, not the
  deliverable; the real UI is implemented in `apps/web` on the fork.
- M4's parity scope changes accordingly: implement inside the fork, not in HTML.

## References (files read)

`packages/contracts/src/rpc/app-contract.ts`, `packages/contracts/src/threads/{threads-rpc,events,thread-send}.ts`,
`packages/contracts/src/spaces/{space,groups}.ts`, `packages/contracts/src/bots/bot.ts`,
`packages/contracts/src/integrations/approvals.ts`, `packages/contracts/src/computers/computer.ts`,
`apps/api/src/{http/rpc-route.ts,rpc-errors.ts,router.ts,app.ts}`,
`packages/adapter-kit/src/{interfaces,types}.ts`,
`packages/adapters/src/runtime/pi/pi-runtime.ts`,
`packages/db/prisma/schema.prisma`, `docs/run-execution.md`, `docs/tool-activity.md`.
