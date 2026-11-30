# U02 · Chat surfaces — Bot chat, group chat, repo Bots tab, streaming, stop, history, right panel

- **Milestone** M4 · **Slice** U02 (doc 15 §4 E6) · **Depends on** U01a (rail shell, merged
  `d460c29`), U01b (shell motion, merged `909e3f3`), D04 (RPC core, merged), R03 (turn loop), R06
  (sessions), R07 (interrupt) — all merged.
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-35`
- **User path**: pick a Bot in the rail → its conversation opens with a **centered status pill**
  (live run state, never the Bot's name), the stored transcript, and a composer at the bottom. Type
  a message, press `Enter`: the bubble appears instantly, the control turns into **stop**, tokens
  stream into the assistant message, tool calls appear as a card, and the run ends with the status
  pill saying so. Scroll up mid-stream and the thread stops chasing the bottom and offers **跳到最新**.
  Reload the page: the same transcript comes back. Pick a **group**: the same thread component renders
  the group's messages with each Bot's own name colour, its real members in the info panel. Pick a
  **repository**: its first tab **Bots** is the same thread scoped to that repo. The right panel has
  six tabs showing real data where a frame exists and an honest empty state otherwise.
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` (D29). Every class, duration,
  easing, copy string and geometry below is copied from it; §7 of
  [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) is the gate (rows `U02-S01…S40`).
- **Rulings honoured**: **Q21** — group members come from `group.list`'s real `memberIds`, never a
  hardcoded pair; **Q22** — the Bot status text comes from the run/session state, never from the name.

## 1. Scope, and what this slice deliberately does not do

In scope (40 checklist rows, §7.1–§7.4):

1. **Bot chat** (§2 D2): `.rkb-thread` with the centered `chat-pill` (avatar + name + status), day
   dividers, user bubbles, assistant messages, `.rkb-act` tool cards, `.rkb-diff` diff cards,
   `.rkb-approval` cards and `.rkb-sys` chips — all driven by the D04 event topics.
2. **Streaming** (§2 D5): `thread.message.delta` appends text into one existing node (no re-render of
   the thread, no entry animation), tool cards update in place, scroll pinning with a
   **jump-to-latest** affordance the prototype does not have (U02-S13, `gap`), and the single
   circular control swaps send ↔ stop (§2 D6).
3. **Stop** (§2 D6): the stop control calls `thread.interrupt`, and the UI's run state ends only when
   the kernel says it did (`run.updated` terminal) — the stopping note is appended after that, so the
   status text can never contradict the stream.
4. **Group chat + repo Bots tab** (§2 D3/D4): the same thread renderer and the same composer for all
   three surfaces; group members from real data; a repo's thread resolved with
   `thread.create {kind:"repo", repoId}` / `thread.messages {threadId}`.
5. **Right panel** (§2 D7): six tabs (工作区 / 提交 / 记忆 / 例程 / 应用 / 设置). Real data where a
   frame exists (`worktree.list`, `memory.charter.get`, `repo.list`, `bot.list`, `session.get`),
   honest empty states otherwise. The collapse behaviour is U01b's and is **not** re-implemented.
6. **History + resync** (§2 D8): a reload restores the transcript from `thread.messages` with no
   duplicate day dividers; a reconnect fetches the missed range with `thread.read {afterSeq}` merged
   by `seq` (no duplicates, no gaps).
7. **Composer basics** (§2 D6): send, multiline (`Shift+Enter`), disabled while disconnected.
   Mentions, marker rendering and the interrupt queue are U03.

Out of scope, and where it lands:

| Not here | Why, and where it lands |
|---|---|
| Mentions (`@Bot`) → markers, interrupt queue, retry affordance | U03 (rows `U03-*`). The composer is a `<textarea>` so U03 only adds the picker. |
| Submission cards from real submissions | U05. V04 landed a **service**, not frames: there is no `submission.list`/`submission.get` RPC yet. The `.rkb-approval` component is shipped for the **approval ask** the runtime really emits (see §7 D2). |
| Repo Code/Issues/… tab content | U04. This slice only owns `#pg-bots` (the repo's Bots thread). |
| Settings dialog, theme switch | U07. The panel's 设置 tab shows the Bot's permission and the repo's review policy as **read-only** facts, with the controls that U07 will wire marked `M5`. |
| Marker / deleted-Bot rendering | U08 (doc 14 §5.2). A deleted Bot's thread still opens (the thread row keeps the id) and says the Bot is gone; the marker layer is U08's. |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · One thread renderer, three surfaces

`#view-bot`, `#view-group` and `#view-repo[data-tab="bots"]` all render through **one** module-level
renderer (`chatSurface`) parameterised by a *surface descriptor*:

```js
{ key: "bot:<botId>", kind: "bot"|"group"|"repo", threadId: string|null,
  title: string, status: string, members: string[], composerPlaceholder: string }
```

The descriptor is the **only** thing that differs. Consequence, stated as an acceptance item: a fix
to bubble rendering, scrolling or streaming lands on all three surfaces or none (U02-S25/S30 share
`.rkb-msg`, `.rkb-act`, `.rkb-sys`; there is no second implementation to drift).

`#view-group` and `#pg-bots` reuse `.grp-thread` / `.grp-headpill` markup classes exactly as the
prototype does (`P:896–901`, `P:1314–1334`).

### D2 · Message model and the event topics that feed it

The DOM is a projection of one ordered list, `chatSurface.messages` (keyed by `messageId`, ordered by
`seq`). Each entry is one of:

| entry | source topic | DOM |
|---|---|---|
| `user` | `thread.message.created` (and the `thread.send` response, deduped by `messageId`) | `.rkb-msg.user > .rkb-bubble` |
| `assistant` | `thread.message.delta` (accumulate) → `thread.message.done` (replace with the stored row) | `.rkb-msg > .rkb-bname` + `.rkb-text` |
| `tool` | `agent.tool.started` / `agent.tool.updated` / `agent.tool.done` | one `.rkb-act` card per **run**, one `.rkb-act-row` per call |
| `diff` | derived from a finished `git.diff` tool call's own result | `.rkb-diff` |
| `approval` | `approval.requested` → `approval.resolved` | `.rkb-approval` |
| `sys` | client-side, from a **frame response** or a run terminal (`run.updated`) | `.rkb-sys` |

`thread.message.delta` is *not* persisted as a message: the run's assistant text is one message that
is only durable at `thread.message.done` (and at `thread.messages` after a reload). A stream that is
interrupted mid-flight therefore leaves a partial message in the DOM and nothing durable — the
reload is the honest reading (§2 D8).

### D3 · Thread identity: resolve, don't invent

Every surface needs a `threadId` before it can read or send:

```
bot surface   → thread.list {kind:"bot", botId, limit:1}  → thread.create {kind:"bot", botId}
group surface → thread.list {kind:"group", groupId}       → thread.create {kind:"group", groupId}
repo surface  → thread.list {kind:"repo", repoId}         → thread.create {kind:"repo", repoId}
```

`thread.list` is the read; `thread.create` is only called when the list is empty (the first message
creates the thread). Evidence that this is real and not a client-side guess: `thread.messages` on a
repo thread returns only that repo's messages (U02-S31 asserts cross-repo isolation through the
kernel, not through the DOM).

`thread.subscribe {threadId}` replaces the connection's topic set with the thread topics
(`api/protocol_rpc.THREAD_TOPICS`). The client subscribes **after** resolving the thread and
re-subscribes on every reconnect, because subscriptions die with the connection (02b §2.3).

### D4 · The composer is a `<textarea>` (and that is a deliberate deviation)

The prototype uses `<input>` (`P:1149`) and therefore has no `Shift+Enter`. U02-S15
(`question` flag) rules for multiline: the composer is a one-row `<textarea class="rkb-input">` that
autogrows to `max-height: 132px` (≈5 lines at `21px`) and then scrolls internally (U02-S39), and
`Shift+Enter` inserts a newline while bare `Enter` sends. Every other geometry of `.rkb-pill` is
unchanged (`min-height:48px`, `radius:999px`, `padding:5px 6px 5px 8px`).

### D5 · Streaming without layout thrash

Three rules, each with an assertion:

1. **One node per assistant message.** Deltas are appended to `textNode.data` (a `Text` node), not
   re-parsed, not `textContent = accumulated` on a container with children. Appending to a `Text`
   node's `data` keeps every existing child (inline `<code>` etc.) and does not re-create nodes.
2. **No entry animation.** `.rkb-msg`, `.rkb-act`, `.rkb-diff` declare **no** `animation` (the
   prototype defines none, `P:988–1007`); only `.chat-pill` / `.grp-headpill` animate, on
   conversation switch. Asserted by computed style (`animation-name: none`) on a message appended
   while streaming (U02-S12).
3. **Scroll pinning.** `pinned = (scrollHeight - scrollTop - clientHeight) < 24px` is captured
   **before** a mutation; after it, `scrollTop = scrollHeight` only when `pinned`. When it is not
   pinned, `#chat-jump` (a `.rkb-jump` pill) appears and scrolling to the bottom hides it again
   (U02-S13). The threshold is one line of text (21px) plus slack.

### D6 · One circular control: send ↔ stop, and stop is honest

Copied verbatim from the prototype's `syncComposer` (`P:2288–2297`):

| state | icon | `title` | disabled |
|---|---|---|---|
| text present | send arrow | `发送` | no |
| no text, run active | 10×10 `rect` (`.stop`) | `停止当前回合` | no |
| no text, no run | send arrow | `发送` | yes (`opacity:.35`) |

`turnRunning` is a **derived** flag: `true` while the surface's latest known run state is one of
`queued|running|waiting_approval`. It is set by the `thread.send` response (`run.state`) and by
`run.updated`, and it is cleared by a terminal `run.updated` — never by the click. Clicking stop
therefore:

1. sets `stopping = true` (the control shows the stop icon, disabled, so a double click cannot send
   two interrupts),
2. calls `thread.interrupt {threadId}`,
3. on the response: if `interrupted === false` and the run is already terminal, nothing is appended
   (the stream already says so); otherwise waits for the terminal `run.updated`,
4. **then** appends the system chip `已停止当前回合 · 工作流与排队消息保留` and sets the status text to
   `已停止`.

A stop that the kernel refuses (frame error, or a run that finished a millisecond earlier) appends
`浏览器没能停掉这次运行：<mapped error>` instead — the UI never claims a stop it did not get.

### D7 · Status text comes from data (Q22)

`chat-pill .st` is written from the surface's run state, never from the Bot name:

| run state | text | colour |
|---|---|---|
| `queued` / `running` | `运行中 · <n>` (n = this thread's run ordinal, 1-based) | `--rk-working` |
| `waiting_approval` | `等待评审` | `--rk-warning` |
| `failed` | `运行失败` | `--rk-destructive` |
| terminal `cancelled` by the user | `已停止` | `--rk-muted-fg` |
| no active run | `空闲` | `--rk-faint` |

The ordinal is the count of the thread's non-terminal run seen since the last idle, i.e. `t1`, `t2`…
The prototype's `运行中 · t2` is what this reproduces. When the surface has no thread yet the pill
says `空闲` — never a name-derived guess.

### D8 · History and reconnect resync

- **Reload**: for the selected conversation, `thread.messages {threadId, limit:100}` (the newest page)
  renders the transcript; `hasMore` shows a `.rkb-more` "载入更早的消息" row that pages backwards with
  `beforeSeq` (U02-S19 keeps the newest page only, so a reload is O(1) frames).
- **Day dividers** are computed from the messages' `createdAt` (local calendar day), inside the
  renderer, so a second render cannot add a second divider for the same day (asserted by counting
  `.rkb-day` before/after a reload).
- **Reconnect**: the client remembers `lastSeq = max(seq)` per surface; on `ws.onopen` it calls
  `thread.read {threadId, afterSeq: lastSeq}` in a loop until `hasMore` is false, and merges by
  `messageId` **and** `seq` (a message is inserted only if its `seq > lastSeq`, which makes the merge
  idempotent even if the kernel repeats a page). This is the "no duplicates, no gaps" claim and it is
  the target of reverse injection U02 #2.
- The active run state is re-read after a reconnect with `run.status` for the thread's latest run id
  (kept in memory) or, when that id is unknown (a reload happened), `session.get {threadId}`'s
  `state` — `active` means "a run may be live", and the pill says `运行中` until a terminal
  `run.updated` or a `thread.read` shows the done message. Honest about the difference between
  "definitely idle" and "not sure": the latter is `运行中` with a `title` saying it was inferred.

### D9 · Right panel: real data, honest empties

| tab | `<tab>` | data | no data |
|---|---|---|---|
| 工作区 | `ws` | `worktree.list {repoId}` when the Bot has a repo; the Bot's memory workspace path from `memory.charter.get`/bot payload | `这个 Bot 还没有工作区` |
| 提交 | `subs` | **no frame exists** (V04 service only) | `提交属于 U05：内核还没有 submission.list 帧` |
| 记忆 | `mem` | `memory.charter.get {botId}` real charter text + rev | the same honest empty |
| 例程 | `routines` | **no frame exists** (R08 scheduler is not wired to a read frame) | `例程属于 M5` |
| 应用 | `apps` | static: the native runtime in use | — |
| 设置 | `settings` | Bot permission (`bot.list`), repo review policy (`repo.list` → `reviewPolicy` if present) | controls marked `M5` (U07 wires them) |

The 6 tabs are the prototype's `.rkb-tabs` / `.rkb-tab` / `.rkb-pane` (`P:946–960`); `工作区` is
`on` by default, and the pane's `.on` class is the only visibility switch (no `style.display`).

### D10 · Composer drafts and disabled state

Each surface keeps its own draft in memory (`chatSurface.drafts[key]`), restored on switch
(U02-S38). While the socket is not open the textarea and the send control are `disabled` and the pill
carries `title="已断开：内核没有连着"`; the draft is **kept** (a disconnect must not eat text). Sending
while disconnected is impossible by construction (the control is disabled) and also guarded in the
handler (a `request()` returning `null` restores the text and toasts `连接已断开，消息没有发出`).

### D11 · No user data through `innerHTML`

The page already has zero `innerHTML` (U01b-S29). U02 keeps that: messages, tool names, arguments,
diff bodies, approvals and drafts all go through `textContent` / `Text` nodes. A test asserts the
count of `innerHTML` in the rendered page is `0` and that `.rkb-text` children are text or `<code>`
elements created by the renderer.

## 3. Acceptance → test mapping

Every row is a gate item in [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §7. `dom:` /
`run:` / `css:` / `shot:` refer to the artefact named in the row; this slice's artefacts are
`tools/acceptance/u02_chat.mjs` (browser, real Chrome + real kernel; each `CHECK` line carries the row
id), `tests/test_u02_chat.py` (text contract + real frames) and `docs/design/shots/u02/*.png`.

| Checklist row | Acceptance (what the artefact proves) | Proof artefact |
|---|---|---|
| U02-S01 | Chat-first column: thread scrolls, composer fixed, no page padding; measured 1440×900 | `shot:u02/01-bot-chat.png` |
| U02-S02 | `chat-pill`: 22×22 avatar, name, `.st` 11px `--rk-working`, centered, `max-width:82%` | `dom:u02_chat.mjs#U02-S02` |
| U02-S03 | One `.rkb-day` per calendar day of the transcript, in time order | `dom:u02_chat.mjs#U02-S03` |
| U02-S04 | Bot message: `.rkb-bname` 12px/600 above `.rkb-text` 14px/21px, `max-width:620px` | `dom:u02_chat.mjs#U02-S04` |
| U02-S05 | User bubble: right-aligned, `--rk-chat-user` background, radius 16, `10px 14px` | `dom:u02_chat.mjs#U02-S05` |
| U02-S06 | Inline `code`: `--rk-mono`, 12.5px, `--rk-secondary`, radius 5, `1px 5px` | `css:u02_chat.mjs#U02-S06` |
| U02-S07 | Tool card: header count, one row per call, `完成`/`运行中` result colours, radius 12 | `dom:u02_chat.mjs#U02-S07` |
| U02-S08 | Diff card: file name + `+n −m` stat, mono body, hunk/add colouring | `dom:u02_chat.mjs#U02-S08` |
| U02-S09 | Approval card: stage tag, title 15px/600, meta, 查看/批准 actions with spacer | `dom:u02_chat.mjs#U02-S09` |
| U02-S10 | System chip: 11px, `--rk-secondary` pill, centred, `max-width:82%` | `dom:u02_chat.mjs#U02-S10` |
| U02-S11 | Streaming appends to one node (node identity stable), tool card updates in place | `dom:u02_chat.mjs#U02-S11` |
| U02-S12 | No entry animation on messages/cards (`animation-name:none`); pill animates once per switch | `css:u02_chat.mjs#U02-S12` |
| U02-S13 | Pinning when at bottom; scrolled-up is not yanked; `跳到最新` appears and works | `dom:u02_chat.mjs#U02-S13` |
| U02-S14 | `Enter` sends non-empty input, bubble appears, input clears, run starts, thread pins | `dom:u02_chat.mjs#U02-S14` |
| U02-S15 | `Shift+Enter` inserts a newline, does not send | `dom:u02_chat.mjs#U02-S15` |
| U02-S16 | Control swap: send / stop / disabled, titles and `.stop` class | `dom:u02_chat.mjs#U02-S16` |
| U02-S17 | Stop ends the run: `thread.interrupt` sent, note appended, status `已停止` | `run:u02_chat.mjs#U02-S17` |
| U02-S18 | Status text from real run state (Q22): running/waiting/idle/stopped/failed | `dom:u02_chat.mjs#U02-S18` |
| U02-S19 | Reload restores transcript, one divider per day, no duplicates | `run:u02_chat.mjs#U02-S19` |
| U02-S20 | Empty thread names the Bot and offers the first action | `dom:u02_chat.mjs#U02-S20` |
| U02-S21 | Failed run: mapped error text, no stack/path, composer back to send, retry offered | `dom:u02_chat.mjs#U02-S21` |
| U02-S22 | 3000-char message wraps inside 620px; huge tool output is truncated with a marker | `dom:u02_chat.mjs#U02-S22` |
| U02-S23 | `.chat-pill` `popIn .22s cubic-bezier(.2,.8,.2,1)` once per switch | `css:u02_chat.mjs#U02-S23` |
| U02-S24 | `.grp-headpill`: stacked 22×22 at `0,0` and `12px,6px` inside 34×26, `max-width:80%` | `dom:u02_chat.mjs#U02-S24` |
| U02-S25 | Group thread: several Bots, per-Bot name colour, members from `group.list` (Q21) | `dom:u02_chat.mjs#U02-S25` |
| U02-S26 | `群聊 · n 个成员` (n real) and `· 未关联仓库` | `dom:u02_chat.mjs#U02-S26` |
| U02-S27 | Group info panel: name + members, replaces the Bot right panel | `dom:u02_chat.mjs#U02-S27` |
| U02-S28 | Placeholder `给 <名字> 发消息` follows the selection | `dom:u02_chat.mjs#U02-S28` |
| U02-S29 | Group send addresses the group thread (no silent DM); recipient stated | `dom:u02_chat.mjs#U02-S29` |
| U02-S30 | Repo Bots tab: `.repo-chat`, headpill with repo name/path, same thread + composer, geometry | `shot:u02/03-repo-bots.png` |
| U02-S31 | Repo threads are repo-scoped: messages do not leak between repos (kernel round trip) | `dom:u02_chat.mjs#U02-S31` |
| U02-S32 | Repo composer placeholder `给这个仓库的 Bot 发消息`; message attributed to the repo thread | `dom:u02_chat.mjs#U02-S32` |
| U02-S33 | Bots is the default tab whenever a repo opens | `dom:u02_chat.mjs#U02-S33` |
| U02-S34 | Composer pill geometry + `:focus-within` border `--rk-input` | `css:u02_chat.mjs#U02-S34` |
| U02-S35 | `.rkb-plus` 34×34, no border, hover colours; **disabled with a `title`** (Q8: no attachment frame) | `dom:u02_chat.mjs#U02-S35` |
| U02-S36 | `.rkb-send:active` scale `.94` `.12s`; `transition: transform .12s, background .12s` | `css:u02_chat.mjs#U02-S36` |
| U02-S37 | `aria-live="polite"` on the thread | `dom:u02_chat.mjs#U02-S37` |
| U02-S38 | Draft per conversation survives switching | `dom:u02_chat.mjs#U02-S38` |
| U02-S39 | Long input grows to a bounded height then scrolls; send stays reachable | `dom:u02_chat.mjs#U02-S39` |
| U02-S40 | `.grp-headpill` `popIn .22s` once per switch (repo tab included) | `css:u02_chat.mjs#U02-S40` |

## 4. Boundary matrix

Every row is exercised by the browser script unless marked "text contract" or "frames".

| # | Boundary | Expected |
|---|---|---|
| B1 | Empty thread (new Bot) | honest empty state naming the Bot + "发送第一条消息"; composer enabled |
| B2 | Very long message (3000 chars) | wraps inside 620px, no horizontal overflow of the page (`scrollWidth <= clientWidth`) |
| B3 | Many messages (60 × 4, filled thread) | only the newest page renders on open; reload reproduces the same visible set; scroll position pinned |
| B4 | Run error mid-stream | assistant text stays, a `.rkb-sys.err` row carries the mapped code text, status `运行失败`, control back to send, 重试 offered |
| B5 | Abort during a tool call | interrupt → terminal `run.updated{cancelled}` → tool card row settles to `已取消`, note appended once |
| B6 | Reload during a stream | after reload the partial (unpersisted) text is gone, the stored transcript is intact, no duplicate div, no error toast |
| B7 | Reconnect gap (offline, messages written by a second connection) | `thread.read{afterSeq}` fills exactly the missed range: no duplicate `messageId`, no `seq` gap |
| B8 | Deleted-Bot thread | thread still resolves; header says the Bot was deleted; composer **disabled** with a reason; no send attempted |
| B9 | Disconnected send attempt | control disabled; programmatic send re-enables and toasts `连接已断开，消息没有发出`; nothing is persisted |
| B10 | `thread.send` while a run is active | `RUN_BUSY` maps to 中文, the optimistic bubble is removed, the input text is restored |
| B11 | Group with 1 member / 0 members | info panel says the real count; a 1-member group still sends to the group thread |
| B12 | Repo switch while streaming | the previous surface's stream is detached (no cross-write); the new repo's thread renders its own messages |
| B13 | `Escape` / `Enter` in the textarea | `Escape` does nothing (no dialog is open); `Shift+Enter` newline; `Enter` send |
| B14 | Right panel while disconnected | every tab shows `已断开：…未知` rather than an empty state |

## 5. Executable evidence

```bash
# text contract + real frames (CI, no browser)
uv run pytest tests/test_u02_chat.py -q

# the shipped app streams: plain `postel-studio serve` (no injected run factory) + a local
# OpenAI-compatible stub → real text, one tool card, terminal `run.updated{done}`
uv run pytest tests/test_u02_chat.py -q -k "shipped"

# real Chrome + real kernel + real streaming (SKIPs with a reason when unavailable)
node tools/acceptance/u02_chat.mjs

# the two reverse injections that guard this slice's unique claims
uv run pytest tests/test_reverse_checks.py -q -k "u02"

# full gate
bash scripts/check.sh all
```

The browser script prints `CHECK ✓ <n> <U02-Snn> <label>` per assertion, writes screenshots to
`docs/design/shots/u02/`, and exits `0` only when every check passes (or when Chrome/puppeteer/
`uv sync` are unavailable — then `SKIP` + `0`, per `tools/acceptance/README.md`).

## 6. Reverse injections

| # | Claim | Injection | Test that must go red |
|---|---|---|---|
| U02 #1 | "stop ends the run state honestly" | make the stop path append the note and set `已停止` **without** waiting for the terminal `run.updated` (i.e. drop the `stopping`/terminal gate and write the note in the click handler) | `tests/test_u02_chat.py::test_page_stop_waits_for_the_terminal_run_state` |
| U02 #2 | "no duplicate messages on reconnect" | drop the `seq > lastSeq` guard in the merge so a repeated `thread.read` page is appended again | `tests/test_u02_chat.py::test_page_reconnect_merge_is_idempotent` |

Both are text-contract tests (the page's inline JS is the artefact under test); the *behaviour* claims
are proven in the browser script, the injections prove the contract cannot silently disappear.

## 7. Deviations from the prototype (deliberate, each with a reason)

| # | Prototype | Shipped | Why |
|---|---|---|---|
| D-a | composer is `<input>` (`P:1149`): no newline, no growth | one-row `<textarea>` with `Shift+Enter` and bounded autogrow | U02-S15/S39 (multiline prompts are normal for an agent chat); every other pill metric is unchanged. |
| D-b | `.rkb-approval` shows a **submission** (`提交 #12 · 第 2 轮`) | shows the runtime's **approval ask** (`approval.requested`: tool, risk, question) with 允许 / 拒绝 wired to `run.approve` | V04 merged a service, not frames: `submission.*` RPC does not exist. The component, geometry and two-action layout are the prototype's; the data is the data that exists. U05 adds the submission variant. |
| D-c | thread always pins to the bottom (`P:2304`, `P:2327`) | pin only when already at the bottom + `跳到最新` affordance | U02-S13 (`gap`): yanking a reading user is a defect the prototype happens not to have because it never has a real stream. |
| D-d | status text derived from the Bot **name** (`P:2214`) | derived from run/session state | Q22 ruling. |
| D-e | group members hardcoded `['Builder','Reviewer']` (`P:2539`) | `group.list.memberIds` | Q21 ruling. |
| D-f | tool cards are static markup | rendered from `agent.tool.*`; **live only** (see §8.1) | no frame returns a thread's persisted run events, so a reload cannot restore them honestly. |
| D-i | `.rkb-diff` shows a hand-written hunk | the card renders **only** when a finished `git.diff` call carries its patch text (`output` / `result.content`); today `agent.tool.done` ships structured `result` only, so the card does not appear and the checklist row stays `todo` (flag `gap`) | a diff card fed by anything but the real tool result would be a fabricated patch. The CSS, the header/stat/line colouring and the truncation marker are implemented and asserted; the missing piece is the `output` field (07 §4.14.2 already allows it) — reported for the frame owner, not faked here. |
| D-g | `.rkb-plus` opens an attachment menu (no handler in the prototype either) | rendered **disabled** with `title="添加上下文属于 M5：内核还没有附件帧"` | U02-S35 (`question`); Q8 offers exactly this option and a disabled control with a reason is the honest one. |
| D-h | `#pg-bots` height `calc(100vh - 92px)` | `.repo-chat` fills the repo view's remaining height (`flex:1`) | the shell's repo view already reserves the chrome above the page; the prototype's magic 92px hard-codes its own chrome height, which differs here. Measured geometry (padding `0`, thread `16px 26px 8px`) is unchanged. |

## 8. Missing frames / open questions (reported, not faked)

1. **`thread.events` (or `thread.timeline`) does not exist.** `thread.messages` returns messages only,
   so tool cards, approval cards and diff cards are **live-only** after a reload. The `events` table
   already holds every runtime event with a per-thread `seq` (D04 persists before publishing), so the
   read frame is a thin addition. Proposed contract for D04b: `thread.events {threadId, afterSeq?,
   limit?}` → `{events: [{seq, type, runId, payload}], hasMore, nextAfter}` — and the UI reads it
   **when present** (`typeof` guarded), degrading to messages-only when the frame is absent. Assigned
   to D04b by the wave lead; this slice ships the degraded path and asserts it (§4 B6).
2. **No submission/review read frame** (see §7 D-b). U05.
3. **No routine/scheduler read frame** for the 例程 tab. R08 schedules runs but exposes no list frame;
   the tab says so instead of inventing rows.
4. **`thread.send` on a group thread requires an explicit `botId`** (`RunsService._responding_bot`:
   a non-`bot` thread needs `params.botId`), and **`thread.name`/dispatcher selection is U06**
   (`派活给 Bot`). So the group composer picks the addressed Bot from the group's **first member**
   and **states it in the composer** (`发给 <name>`), which satisfies U02-S29's "must expose who will
   receive it, must not silently DM" without inventing a dispatcher. When the group has no members the
   composer is disabled with `这个群聊还没有成员，先在群聊信息里加 Bot` (U06 owns editing).
5. **`run.status` needs a `runId`** the client only knows for runs it saw start. After a reload the
   client uses `session.get {threadId}` → `state` and says `运行中` with an "inferred" `title` rather
   than claiming certainty (§2 D8). A `thread.status` frame would remove the inference.

## 9. Missing production wiring this slice had to fill (reported to the wave lead, approved)

`api/app.py` declares `run_factory: RunFactory | None` and `api/server.py` never passes one, so in the
**shipped** binary every `thread.send` ended as `run.updated {failed, ADAPTER_UNAVAILABLE}` — D04's
documented open item **U-D04-2** ("production run wiring is A01's"), which A01 did not fill in
(A01 wired `provider_factory` into `NativeSessionFactory` for the *task* path, not D04's
`RunFactory`). Verified on `origin/main` with a real kernel before this branch:

```
EVT thread.message.created   (user message persisted)
EVT run.updated {state:"queued"}
EVT workspace.updated
EVT run.updated {state:"failed", errorCode:"ADAPTER_UNAVAILABLE"}   ← no text, no tool events
```

U02 cannot be accepted without it (§1 "streaming text rendering" has no other source), so this slice
adds **`src/postel_studio/api/native_runs.py`** — a `RunFactory` that builds R03's `LoopRuntime` with
R04's `ToolRegistry`, R05's `RuleApprovalGate` + the injected `InMemoryApprovalPark`, and A01's
provider resolution — plus **one** line in `api/app.py` to pass it. It is the composition-root wiring
D04 says is missing, not a new feature: persistence stays D04's (`RunsService` writes the event rows
before publishing, D19 rule 1), and the factory adds no second store.

Bounds the lead set, honoured: no `api/server.py`, `runner.py` or `orchestrator.py` edits; the file is
~120 lines; it does not touch the scheduler; with no provider configured it raises and the run fails
`ADAPTER_UNAVAILABLE` (never fabricated text). Evidence: `tests/test_u02_chat.py -k shipped`.

## 10. Codemap

`docs/codemap/03-modules/native-runs.md` (new page: the module's symbols, line numbers and why the
composition root is the only place that may import the runtime), plus rows in
`01-overview.md` (the layer picture) and `05-change-impact.md` (what breaks if the wiring changes).
`api/native_runs.py` is registered in `scripts/gate-layers.py` as an L3 handler that may import the
L2/L1 runtime and `runner` — the mirror image of the L3 discipline every other handler follows
(only downwards), which is exactly why it lives in `api/`.
