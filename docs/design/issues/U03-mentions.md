# U03 · Composer mentions → markers, queue rules, retry

- **Milestone** M4 · **Slice** U03 (doc 15 §4 E6) · **Depends on** U02 (chat surfaces, merged
  `c9a30f610`), G05 (`markers/`, merged), D04/D04b (`thread.send{mentions}`, `run.retry`, merged).
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-49`
- **User path**: in a conversation, type `@` in the composer → a picker lists the Bots of **this
  conversation's scope**; keep typing to filter, `↑`/`↓` and `Enter`/`Tab` to insert, `Esc` to
  dismiss. The pick becomes a **chip** above the composer (avatar + name + `×`). The message that is
  sent carries the **visible plain name immediately followed by an invisible
  `<postel-m-ULID>`** — never an `@`. While a turn is running, sending **queues** the message and
  the thread shows it as “排队中 · 第 N 位”; the queue dispatches when the turn ends and is
  **preserved** when the user stops the turn. A failed turn shows a **重试** control that calls
  `run.retry` without creating a second copy of the message. A mention of a **tombstoned** Bot
  renders its visible name with a neutral (non-actionable) chip; an **unresolved** marker keeps the
  visible name and gets a `未知 Bot` tooltip, with the body text intact.
- **Baseline**: the prototype has **no** mention chip (`P:1137–1143` renders `Builder` / `Reviewer`
  as plain text; §17 Q10). Every row here is `spec-derived` from
  [`14-agent-comment-markers.md`](../14-agent-comment-markers.md) §2–§6 and
  [`07-api-contract.md`](../07-api-contract.md) §4.14; the chip visual reuses the prototype's
  existing pill/tag language (`.rkb-tag` / `.newmenu-item`, `P:569–576`, `P:931–935`) as Q10
  suggests, so no second chip system is introduced.
- **Gate**: rows `U03-S01…S12` in [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §8.

## 1. Scope, and what this slice deliberately does not do

In scope:

1. **Composer mention autocomplete** (D1–D5): `@` trigger, scope-limited candidate list, filter,
   keyboard, chips, 10-mention cap, `@` never emitted.
2. **Serialization through the real frame** (D6): the composer produces the raw body bytes;
   `thread.send{body, mentions}` persists them; `markers.parse` reconstructs the same segments. The
   round trip is proved against a real kernel + real `state.db`, not assumed (§5).
3. **Queue rule while a run is active** (D8): FIFO client queue with a visible position chip,
   dispatched on turn end, preserved across a user stop, never silently dropped.
4. **Retry** (D9): failed turn → `run.retry{runId}`; the retried turn is a new run, the failed row
   is untouched, the user message is not duplicated (proved by message ids).
5. **Deleted / unresolved mentions** (D7): tombstone chip (visible name, non-actionable, title
   explains), unresolved marker keeps the visible name with a `未知 Bot` tooltip.

Out of scope, and where it lands:

| Not here | Why, and where it lands |
|---|---|
| Bot **message headers** in the transcript (`<postel-b-…>` at offset 0) driven by the frame | The transcript already carries `botId`/`name` per row (U02); the marker header matters for **remote** comments and is proved serialization-side (`run:u03_markers.mjs#bot-prefix`). U08 owns the in-page header rendering. |
| Folder-group mentions | A marker is `<postel-m-BotULID>` only (doc 14 §2/§7: one dialect, no group ids). Group rows in the picker are therefore **disabled with the reason**, not faked. |
| Trusted-comment lookup in the page (`remote_comment_refs`) | The page only ever renders bodies read from our own kernel's `thread.messages` / `thread.read`; the trust boundary for **remote** bodies stays G05/U08 (`markers.trust`). Proved at the marker layer (§5, `#trust`). |
| Marker editing inside the composer text | The marker is never shown to the user; chips are the editable representation (D2). |
| Attachments, M5 context menu | `#bot-plus` stays disabled with its M5 title (U02-S35). |

## 2. Decisions (contract — the implementation may change shape, not these names)

### D1 · Encoding: visible plain name + invisible marker, never `@`

Copied from doc 14 §2/§3 (frozen by **D27**). A mention is **exactly**:

```
<visible_plain_name><postel-m-BOTULID>
```

- `BOTULID` is the 26-character Crockford body of the Bot id: `bot_<ULID>` → marker ULID is
  `botId.slice(4)` (`domain/state.py::marker_bot_ulid`). A **legacy** Bot id (`{repo}/{name}`) has no
  ULID and therefore **cannot be mentioned** (marker ids are ULIDs, doc 14 §2; G05 §9.4).
- No `@` is emitted next to a Bot name. The `@` the user types is a **trigger**, removed from the
  text when a candidate is picked (D3). A literal `@` the user typed and left in the text stays
  literal text — it is not part of a mention and creates no marker.
- One marker per mention, no nesting, lowercase tag name (doc 14 §3). The composer emits the
  marker **inline**, at the position where the mention was inserted (D6).

Worked example — Bot `bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3`, name `Reviewer`, the user types
`请 ` then picks the Bot then types ` 看一下这个提交。`:

```text
请 Reviewer<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3> 看一下这个提交。
```

Visible text (`ParsedBody.visible_text()`) is `请 Reviewer 看一下这个提交。`; `markers.parse`
returns `TextSegment("请 ")`, `MentionSegment(bot_id="01J8Z3K4M5N6P7Q8R9S0T1V2W3",
visible_name="Reviewer")`, `TextSegment(" 看一下这个提交。")`.

### D2 · Composer model: the textarea stays; mentions are a structured draft + a chip row

U02's contracts are frozen (a `<textarea class="rkb-input">` autogrowing to 132px, `Shift+Enter`
newline, per-conversation draft). A `<textarea>` cannot hold DOM chips, so U03 keeps the textarea as
the **text** editor and adds:

- `surface.mentions = [{ botId, name, at }]` — the **structured** mentions of the current draft.
  `at` is the caret offset in the textarea value where the mention belongs (a plain number).
- A chip row inside the composer, **above** the pill: `<div class="rkb-mentions">` holding one
  `<span class="rkb-mention">` per mention: 16×16 avatar (`.rkb-av`, identity colour) + the visible
  name + a `×` button (`aria-label="移除 @Name"`). The chip is a **single token**: `×` removes it
  whole, and `Backspace` in an empty composer (caret at 0) removes the **last** chip whole — the
  composer text is never partially edited.
- `.rkb-composer` becomes a column (`flex-direction: column; align-items: stretch; gap: 8px`) while
  keeping the prototype's padding `12px 20px 16px`; `.rkb-pill`'s geometry (`min-height:48px`,
  `radius:999px`, `padding:5px 6px 5px 8px`) is untouched (U02-S34 stays true).
- Anchors follow ordinary text edits with the caret-delta rule: on `input`, `delta = newLen - oldLen`
  is applied to every anchor `>=` the caret, so typing **before** a mention shifts it and typing
  after does not. Out-of-range anchors are clamped at serialization time (D6).

### D3 · Trigger and picker

- Typing `@` (at offset 0 or right after whitespace) in the composer opens
  `<div class="rkb-pick" role="listbox" aria-label="提及 Bot">`, anchored **above** the pill
  (`position:absolute; bottom:calc(100% + 8px); left:20px; width:320px`), reusing the `+`-menu
  language (`.newmenu` values: `background:var(--bg)`, `border:1px solid var(--line)`,
  `border-radius:14px`, `box-shadow:0 16px 40px rgb(0 0 0 / 22%)`, `padding:8px`,
  `animation: popIn .16s cubic-bezier(.2,.8,.2,1)`; item `padding:9px 10px; border-radius:9px;
  font-size:13.5px`; hover/`.on` background `var(--field)`).
- The text after the `@` is the **filter**; the list narrows on every keystroke (name substring,
  case-insensitive). Empty result → `.rkb-pick-empty` “没有匹配的 Bot”.
- `↑`/`↓` move the highlight (`.on`, `aria-selected="true"`), `Enter`/`Tab` insert, `Esc` dismisses
  **without inserting** (the typed text, including the `@`, stays as literal user text).
- On insert the whole `@filter` run is **deleted from the text** and the mention is anchored at the
  `@` position; the caret goes to that same text offset. This is what makes “no `@` is emitted” a
  property of the composer rather than a promise (D1, §6 reverse injection #1).
- The picker closes on: insert, `Esc`, blur of the composer, or clicking anywhere outside it.

### D4 · Candidate scope (one resolver, three surfaces)

`mentionCandidates(surface)` — the conversation's participants, **excluding tombstones** (doc 14
§5.1.2):

| surface | scope |
|---|---|
| `bot` | the thread's Bot **plus** the Bots that share its `folderId` (folder-mates are the participants of that Bot's workspace); no folder → just the Bot |
| `group` | `group.memberIds` of that group (real data, Q21 discipline) |
| `repo` | Bots whose `originRepoId` is that repo |

- A Bot with a **legacy** id (no `bot_`+ULID) is listed **disabled** with the reason
  `历史 Bot（id 不是 ULID），marker 无法编码` — it cannot be mentioned, and saying so is the honest
  answer (D1).
- No candidates → the picker shows an honest empty state; the composer is unaffected.
- A Bot from **another** scope is not listed; sending a mention of it anyway (only reachable by a
  hand-crafted frame) is allowed by `thread.send` but has no chip to pick — the boundary is the
  picker, not a server rule (07 §4.14 only caps the count).

### D5 · Cap: 10 mentions per message, honest refusal

`protocol.MENTIONS_MAX = 10` (07 §4.14 caps). Picking an 11th does **not** truncate or silently
drop it: the picker closes with the message “一条消息最多提及 10 个 Bot（07 §4.14 的上限）；这一条没有
加进去。” and the draft keeps its 10 chips. The same sentence is used if a frame refuses
`INVALID_PARAMS` on `mentions`.

### D6 · Serialization (the exact algorithm the page implements)

```js
function serializeDraft(text, mentions) {
  var ordered = mentions.slice().sort(function (a, b) { return a.at - b.at; });
  var out = "", cursor = 0;
  for (var i = 0; i < ordered.length; i++) {
    var pos = Math.max(cursor, Math.min(ordered[i].at, text.length));
    var piece = text.slice(cursor, pos);
    var prev = piece ? piece.charAt(piece.length - 1) : (out ? out.charAt(out.length - 1) : "");
    // G05 §9.3: the parser recovers the visible name as the contiguous non-space run
    // before "<", so a mention glued to text needs one separating space.
    if (prev && !/[\s<>`]/.test(prev)) { piece += " "; }
    out += piece + ordered[i].name + mentionMarker(ordered[i].botId);
    cursor = pos;
  }
  return out + text.slice(cursor);
}
```

`mentionMarker(botId)` is `"<postel-m-" + botId.slice(4) + ">"`, the JS mirror of
`markers.tokens.mention_marker` (ULID validation: `bot_` + 26 Crockford chars, otherwise the Bot is
not mentionable, D4). `text` is the textarea value (no markers in it, no chips). The separator rule
is G05 §9.3's (a rich composer inserts whitespace before a mention that follows text).

`thread.send` params (07 §4.14.1): `{threadId, body, mentions, botId?}` where `mentions` is the
ordered, **de-duplicated** list of Bot ids that appear as markers (≤ 10, omitted when empty) and
`botId` is only set for group/repo threads (U02 §8.4). The body carries the bytes; the list carries
the ids for the kernel's `content_json` (07 §4.14.1).

### D7 · Rendering markers in the transcript (three states)

The page parses message bodies with a JS mirror of `markers.parse` (doc 14 §4 order: **skip fenced
and inline code first**, then match `<(postel-[bm])-([0-9A-HJKMNP-TV-Z]{26})>`, then recover the
visible name as the contiguous non-space run before `<`, with `<`, `>`, `` ` `` as hard boundaries).
Consequences, each asserted in the browser:

- **Code is opaque**: a marker inside a fenced block or an inline code span is rendered **literally**
  (U03-S05), never as a chip.
- **Bot headers**: a `<postel-b-…>` marker at offset 0 is not rendered as text (the transcript row
  already carries the author); a body marker anywhere else is dropped like an unknown HTML tag.
- **Chip**: `<span class="rkb-mchip" data-state="active"><span class="at">@</span>Name</span>` —
  12px/18px, `border-radius:999px`, `border:1px solid currentColor`, `padding:0 7px`,
  `color:<identity colour>`; clicking opens that Bot (`selectRail("bot", botId)`). The `@` here is
  **display only**; it never enters a body (D1).
- **deleted**: `data-state="deleted"`, greyed (`var(--rk-muted-fg)`), not focusable/actionable,
  `title="这个 Bot 已删除：历史里的提及保留，不能再派活"`; the visible name is kept.
- **unresolved**: `data-state="unresolved"`, neutral, not actionable,
  `title="未知 Bot：这条提及的目标不在这台机器上"`; the **visible name from the body** is kept —
  no name is guessed (doc 14 §5.2).
- Identity comes from `bot.list` (active) and `bot.get` (tombstones, `include_deleted`); an id the
  kernel does not know is `unresolved`. One `bot.get` per unknown id per page (cached), never per
  render (doc 14 §5.4 “one batch resolution per page”).

### D8 · Queue rule while a run is active (the chosen rule)

**Chosen: queue with a visible position** (doc 16 §11 M1 default: “queue a user message for the next
turn”). It is the rule U03-S11 names, and it never drops input.

- `surface.queued = [{ text, mentions }]` — a **client-side FIFO** per conversation. Sending while
  the surface has an active run (`surface.running`) enqueues instead of calling `thread.send`; the
  composer clears and the thread gets a `.rkb-queue` chip:
  `排队中 · 第 1 位：<preview>` (`第 N 位` is the item's 1-based position; the preview is the first
  24 characters of the visible text, `…` appended when longer). The chip has a `×`
  (`aria-label="移出排队"`) that removes the item — the only way to drop it is to say so.
- On the active run reaching a **terminal** state: `done` / `failed` / `interrupted` → dispatch the
  head immediately (one at a time, FIFO); the chip disappears as the message is sent.
- **User stop (`cancelled`)**: the queue is **preserved and not auto-dispatched** (doc 11 §6: “the
  workstream, branch, and queued user messages are preserved”). The chip becomes
  `已保留 · 点发送继续：<preview>`; the next `Enter`/send with an **empty** composer flushes the head
  (a non-empty composer sends its own text first, so nothing is reordered by accident).
- If `thread.send` fails when dispatching the head (`RUN_BUSY` from a race, disconnect), the item
  goes back to the **front** of the queue with an honest chip
  `没有发出去，已放回排队：<error text>` — never dropped (U03-S11: “never a silent drop”).
- Queue state is per-surface and **not** persisted across reloads (documented limitation; a reload
  while a run is active shows the run, not a phantom queue).

### D9 · Retry

A `run.updated` terminal with `state=failed` renders the failure as
`<div class="rkb-fail"><span class="rkb-sys err">运行失败：<code text>（可以重试）</span>
<button class="rkb-pillbtn rkb-retry">重试</button></div>` and remembers `surface.failedRunId`.
`重试` calls `run.retry{runId}` (07 §4.14.1). The failed row is **never** rewritten: the retry starts
a **new** run whose assistant message is a new `messageId`; no new user message is created (the
kernel reuses the thread's newest user message, `api/runs.py::retry`). The control disables while the
request is in flight; `RUN_BUSY` / other codes re-enable it and append the mapped error chip.
`surface.failedRunId` is cleared once a retry is accepted.

### D10 · Trust boundary in the page

The page parses markers only in bodies that come from **our own kernel** (`thread.message.created`,
`thread.messages`, `thread.read`) — those are bodies we persisted. README/issue/any other Markdown
is rendered as plain text (doc 14 §4 trust paragraph; U03-S07). The remote-body trust decision stays
with `markers.trust`/`MarkersStore` (G05), which the page does not duplicate.

### D11 · Copy (single table, per S18/U02 D7 discipline)

| key | 文案 |
|---|---|
| picker title | `提及 Bot` |
| picker empty | `没有匹配的 Bot` |
| picker disabled (legacy) | `历史 Bot（id 不是 ULID），marker 无法编码` |
| cap | `一条消息最多提及 10 个 Bot（07 §4.14 的上限）；这一条没有加进去。` |
| chip remove | `移除 @{name}` |
| queue chip | `排队中 · 第 {n} 位：{preview}` |
| queue held | `已保留 · 点发送继续：{preview}` |
| queue remove | `移出排队` |
| queue requeue | `没有发出去，已放回排队：{error}` |
| retry | `重试` |
| deleted chip title | `这个 Bot 已删除：历史里的提及保留，不能再派活` |
| unresolved chip title | `未知 Bot：这条提及的目标不在这台机器上` |

## 3. Boundary matrix (from the data model / protocol, not the happy path)

| # | State | Expected | Where |
|---|---|---|---|
| B1 | no Bots in the conversation's scope (repo with no Bots) | picker shows `没有匹配的 Bot`, composer still usable, nothing invented | `dom:u03_mentions.mjs#scope-empty` |
| B2 | 10 mentions, then an 11th | 10 chips kept, honest cap message, 11th not added, no truncation | `dom:u03_mentions.mjs#cap` |
| B3 | marker inside a fenced code block (and inline code) | rendered literally, no chip, body unchanged | `dom:u03_mentions.mjs#code-span` |
| B4 | deleted (tombstoned) Bot mention | visible name + `data-state="deleted"` chip, non-actionable, title explains; sending still allowed (the marker is just bytes) | `dom:u03_mentions.mjs#deleted-mention` |
| B5 | unresolved marker (id unknown locally) | visible name kept, `data-state="unresolved"`, `未知 Bot` title, body text intact | `dom:u03_mentions.mjs#unresolved` |
| B6 | run active → send | queued chip with position, no `thread.send` yet; dispatched when the turn ends | `dom:u03_mentions.mjs#queue` |
| B7 | run active → send → user stops | queue preserved as `已保留`, stop ends with `cancelled`, nothing silently dropped | `run:u03_mentions.mjs#interrupt` |
| B8 | retry twice (second click while the first retry is running) | second attempt gets `RUN_BUSY`, honest chip, **no duplicate user message** (ids + seq unchanged) | `dom:u03_mentions.mjs#retry` |
| B9 | mention from **another** scope | not offered by the picker; a hand-crafted frame with that id still round-trips (07 §4.14 caps only the count) | `dom:u03_mentions.mjs#cross-scope` |
| B10 | legacy Bot id (`{repo}/{name}`) | listed disabled with the reason; never produces a marker | `dom:u03_mentions.mjs#legacy-bot` |
| B11 | mention followed immediately by text | one separator space inserted, visible name recovered exactly | `run:u03_markers.mjs#serialize` |
| B12 | 10-mention message sent through the real frame | body bytes = composer output = persisted row; `markers.parse` returns 10 mentions in order | `test:tests/test_u03_mentions.py#test_a_ten_mention_body_round_trips_through_the_real_frame` |
| B13 | marker in an untrusted body (README-shaped) | inert, plain text (G05 `parse_comment`) | `run:u03_markers.mjs#trust` |
| B14 | Bot-authored body | starts with exactly one `<postel-b-ULID>`; not at offset 0 → not a header | `run:u03_markers.mjs#bot-prefix` |

## 4. Acceptance → test mapping (the twelve gate rows)

| Row | What it demands | Test / artefact |
|---|---|---|
| U03-S01 | `@` opens a scope picker; filter; `↑/↓` + `Enter`/`Tab` insert; `Esc` dismisses without inserting | `dom:u03_mentions.mjs#autocomplete`, `#keyboard` |
| U03-S02 | chip in the composer (avatar + name + `×`); single token (Backspace removes it whole) | `dom:u03_mentions.mjs#chip` |
| U03-S03 | serialization is `Name<postel-m-ULID>`, no `@` anywhere next to a name | `run:u03_markers.mjs#serialize` + `test:tests/test_u03_mentions.py::test_serializer_matches_the_documented_bytes` |
| U03-S04 | Bot body = exactly one leading `<postel-b-ULID>`; no marker = user message | `run:u03_markers.mjs#bot-prefix` |
| U03-S05 | markers in code spans/fences are literal; renderer shows them literally | `dom:u03_mentions.mjs#code-span` |
| U03-S06 | in-app chip is `@Name` in the identity colour; the same body on GitHub has no user-mention link (recorded fixture) | `dom:u03_mentions.mjs#chip` (in-app) + `run:u03_markers.mjs#github-noop` (fixture `tools/acceptance/fixtures/gfm_postel_markers.json`) |
| U03-S07 | `<postel-…>` in an untrusted body is dropped like unknown HTML | `run:u03_markers.mjs#trust` |
| U03-S08 | deleted-Bot mention renders the tombstone chip (greyed, `已删除`, non-actionable) | `dom:u03_mentions.mjs#deleted-mention` |
| U03-S09 | unresolved marker keeps the visible name + `未知 Bot` tooltip, body intact | `dom:u03_mentions.mjs#unresolved` |
| U03-S10 | stop cancels server-side (`cancelled`) and the queued message is preserved | `run:u03_mentions.mjs#interrupt` |
| U03-S11 | a message typed during a turn is queued (visible), dispatched on turn end, survives a stop | `dom:u03_mentions.mjs#queue`, `#interrupt` |
| U03-S12 | a failed turn offers retry with the same prompt; new turn row, failed row untouched | `dom:u03_mentions.mjs#retry` |

Byte-level round trip through the **real frame** (the task's requirement 2) is
`test:tests/test_u03_mentions.py::test_a_mention_round_trips_through_the_real_kernel_frame` (in-process
kernel, real WS, real `state.db`) and the browser script's `#roundtrip` check (page params ==
persisted body == `markers.parse` output, read back with `tools/acceptance/u03_probe.py`).

## 5. Executable evidence

Each command is self-contained; the author ran them on the final tree (§7).

```text
uv run pytest tests/test_u03_mentions.py -q                  # page contract + real frame round trip
node tools/acceptance/u03_markers.mjs                        # serialize / bot-prefix / github-noop / trust
node tools/acceptance/u03_mentions.mjs                       # real Chrome + real kernel: 15 CHECK lines
node tools/acceptance/u00_coverage.mjs                       # checklist counts after the status flip
bash scripts/check.sh fast                                   # lint / format / types / docs / layers / codemap / secrets
bash scripts/check.sh all                                    # + pytest (once, on the final tree)
```

`u03_mentions.mjs` SKIPs (exit 0, printed reason) when Chrome or `puppeteer-core` is absent, exactly
like every other `tools/acceptance/*.mjs`; it never silently “passes”.

## 6. Reverse injections (appended to `tests/test_reverse_checks.py`, never renumbered)

| # | Long-lived constraint | Injection | Target test that must go red |
|---|---|---|---|
| 1 | no `@` is ever emitted next to a Bot name | drop `mentionMarker`'s marker and emit `"@" + name` in `serializeDraft`… — the page is JS, so the injected **Python** contract is the serializer's `@`-free guarantee: make `mention_marker` return `"@" + bot_id` | `tests/test_u03_mentions.py::test_serializer_matches_the_documented_bytes` |
| 2 | a marker survives the round trip (bytes are the payload) | `serialize` emits the visible name but **not** the marker (`part.visible_name + ""`) | `tests/test_u03_mentions.py::test_a_mention_round_trips_through_the_real_kernel_frame` |

Both are *behavioural* injections in the Python marker layer (the layer whose output the page
mirrors byte-for-byte, §D6), because `tests/test_reverse_checks.py` injects into `src/**.py`; the
JS side of the same two constraints is asserted by the browser script's `#serialize` / `#roundtrip`
checks (and the page's serializer is compared to the Python output on the same corpus, so a
divergence fails either way).

## 7. Results (pasted from the commands; the author ran them on this tree)

```text
$ uv run pytest tests/test_u03_mentions.py -q --no-cov
...............                                                          [100%]

$ node tools/acceptance/u03_markers.mjs
✅ U03 marker 验收全部通过（12 条 CHECK）

$ node tools/acceptance/u03_mentions.mjs
✅ U03 提及验收全部通过（32 条 CHECK）

$ node tools/acceptance/u00_coverage.mjs
CHECK counts ✓  260 行 / todo 125 / done 135，§1 与表格一致
u00_coverage: 8/8 checks passed

$ bash scripts/check.sh fast
✅ lint ✅ format ✅ types ✅ docs ✅ layers ✅ codemap ✅ secrets
质量门禁全部通过
```

The exact body a mention produces (Bot `Reviewer`, id `bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3`), pasted
from the browser run's `window.__u03LastSend.body` **and** from `state.db` (they are equal):

```text
请 reviewer<postel-m-01M8RHQ3G7H3K6MB0GWSD648FT> 看一下这个提交。
```

(`reviewer` is that run's real Bot name; the fixture/§2 D1 example uses the same shape with the
fixed ULID above. `markers.parse` on the persisted bytes returns `TextSegment("请 ")`,
`MentionSegment(visible_name="reviewer")`, `TextSegment(" 看一下这个提交。")`, and `visible_text()`
is `请 reviewer 看一下这个提交。` — no `@` anywhere in the body.)

Screenshots: `docs/design/shots/u03/` (picker, composer chip, three marker states + code fence,
cap, round-trip, queue, stop-held, retry, empty scope, legacy disabled, group scope).

## 8. Open questions / rulings recorded here

1. **Group/folder mentions are not implementable without a new marker dialect.** Doc 14 §2 fixes the
   mention marker to a Bot ULID; a group id (`grp_…`) has no ULID encoding. The picker lists group
   rows only when a group surface would otherwise be empty? — no: they are simply not offered.
   Recorded as the reason U03-S01's “Bots + folder groups” is satisfied for Bots and **explicitly
   not** for folder groups (no fake chip). If the product wants group mentions, doc 14 needs a
   `<postel-g-ULID>` amendment (U08/U09 territory).
2. **Anchor drift on edits** is handled with the caret-delta rule (D2); dragging a selection over a
   mention's anchor can leave the name a few characters away from where the user meant it. The
   marker id still identifies the Bot, so nothing is mis-attributed; it only affects where the
   visible name lands in the prose.
3. **Queue is client-side and in-memory** (D8). It survives a stop, not a reload; the kernel's
   `RUN_BUSY` is the only durable truth about “one active run per Bot”. Making the queue durable is
   a kernel feature (R08/D04), not a UI one.