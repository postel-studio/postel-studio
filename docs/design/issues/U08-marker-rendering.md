# U08 · Marker and deleted/unresolved Bot rendering across surfaces

**Status:** implementation spec, 2026-12-01. Slice U08 of
[build plan E6](../15-build-plan-70.md#e6--ui). Contract:
[doc 14](../14-agent-comment-markers.md) §2–§5 (authoritative — the prototype draws no chip, so
doc 14 *is* the spec; [checklist](../22-ui-parity-checklist.md) §13 says nine of the ten rows are
`spec-derived` for exactly that reason).

Depends on and **supersedes** two paragraphs of [U03](U03-mentions.md):

| U03 paragraph | What U08 replaces | Why |
|---|---|---|
| §2 **D7** "the page parses message bodies with a JS mirror of `markers.parse`" | the page no longer parses anything: `markers.view` composes the model on the server and the payload carries it (D1) | one parser, one grammar, one place to get the fence rules right ([06-pitfalls](../../codemap/06-pitfalls.md) T31: a second implementation drifts the moment G05 changes) |
| §2 **D10** "the page parses markers only in bodies that come from our own kernel" | trust is now an **explicit per-body flag** in the payload, not an inference from which function produced the body (D4) | U03's rule was honest but unfalsifiable: any body reaching the page was "ours", so the boundary could never be tested from the outside |

Everything else in U03 §2 stays in force — the encoding (D1), the composer model (D2), the cap (D5),
the serializer (D6), the queue (D8), retry (D9) and the copy table (D11) are untouched. The chips
keep U03's DOM (`span.rkb-mchip`, `data-state`, `.at`, `.nm`) and its three `title` strings, so the
U03 browser acceptance keeps passing.

## 1. Scope, and what this slice deliberately does not do

**In scope.** Every surface that shows a Bot-authored (or Bot-mentioning) body renders it through
**one** renderer. Three states per doc 14 §5.2. A payload field that says whether the server
vouches for the body's markers. A tombstone Bot page. Proof that a deleted Bot is excluded from the
roster/pickers while its history stays readable.

**Deliberately out of scope** (each is somebody else's row, and guessing would be a lie):

- **Purge** (U08-S10). `bot.delete` is a *tombstone*
  ([D04a §2](D04a-state-normalization.md)) and D04a froze "explicit hard purge is out of M4". The
  prototype has no purge UI. Row recorded `n/a` with that citation; no purge entry point, no fake
  `M5` label.
- **Rendering remote *comment* bodies.** Today the only remote `body` on the wire is
  `remote.comment.created` — the echo of a comment *we* just posted. No RPC lists a PR/issue/
  review comment body (`remote.pr.list/get` return the PR, not its comments). So there is no
  remote-comment surface to render, and building one is U04/D04b work.
- **Markdown rendering.** Bodies are rendered as text/`code`/chips (U02's rule, unchanged). A
  `bodyModel` is a *marker* model, not an HTML renderer; nothing in it is ever inserted as markup
  (D2.3).
- **New error codes, new RPCs, schema changes.** The trust decision rides on data G05/D03 already
  store (`remote_comment_refs.trusted`, `bots.deleted_at`).

## 2. Decisions (the contract — implementation may change shape, not these names)

### D1 · The render model is composed on the server; the page never parses markers

`src/postel_studio/markers/view.py` (new, pure — same layer as `parser.py`/`render.py`, no storage,
no framework) is the only composer. It calls G05's `parse_body(raw, honoured=trusted)` and
`render(parsed, resolver)` and returns a **JSON-ready** dict. `api/protocol_payload.py` attaches it as
**one** field, `bodyModel`, on `message_payload`. The page deletes `parseBodyParts` (U03's JS
mirror) and paints the model.

**Why the module is in `markers/`, not `web/`** (a deviation from the delegation note, recorded
here because it is load-bearing): `scripts/gate-layers.py` forbids `postel_studio.web` in **three**
modules that would have to reach the composer — `api/protocol_payload.py`, `api/protocol_rpc.py`
and `api/runs.py`. L4 `web/` is imported by the composition root only (`api/app.py` imports
`web.assets`); letting handlers import it to *render* would invert the layer that the gate exists to
protect. `postel_studio.markers` is not forbidden anywhere in `api/`, so a pure composer there needs
**no layer relaxation**. If a future slice wants the composer under `web/`, it must first move the
composition root's seam, not weaken this gate.

Consequences (each asserted somewhere in §5):

1. The page has **no** marker regex. `grep` for `postel-m-` in `web/assets.py` finds only the
   **composer** (which *writes* a marker, U03 D6) and the streaming guard (D9).
2. A body whose `bodyModel` is missing from the payload renders as **plain text** — the fail-closed
   default. It never falls back to parsing.

### D2 · Model shape (exact keys; `tests/test_markers_view.py` pins them)

```jsonc
{
  "trusted": true,                    // did the server honour this body's markers?
  "bot": null,                        // or {"botId", "name", "state"} — `state` decides the label
  "parts": [
    {"kind": "text",    "text": "收到，开始改。"},
    {"kind": "code",    "text": "```…```", "fenced": true},
    {"kind": "mention", "botId": "bot_01J8…", "name": "Reviewer",
     "state": "active",               // active | deleted | unresolved
     "actionable": true,              // only `active`
     "trusted": true}                 // invariant: never false (an untrusted body has no mentions)
  ]
}
```

**D2.1 — `name` is the resolved identity for `active`/`deleted`, and the *visible name from the raw
text* for `unresolved`.** No name is ever guessed (doc 14 §5.2). For `deleted` the name is the
tombstone row's name, because a rename before deletion must still render as the Bot it was.

**D2.2 — No raw marker text can appear in the model.** Not in `text`, not in `code`, not anywhere:
`parse_body` drops the tag in both trust modes (honoured ⇒ it becomes a mention part; not honoured ⇒
it is removed like an unknown HTML tag). `tests/test_markers_view.py` asserts the concatenation of
every `text` field never contains `postel-`.

**D2.3 — The model is data, not markup.** Every field is a string/bool/list. The page builds nodes
with `document.createTextNode` / `textContent` (U02's rule); no `innerHTML` anywhere on this path.

### D3 · Three states, and the copy that goes with them (page copy stays in `web/assets.py`)

| `state` | Model says | Page renders |
|---|---|---|
| `active` | `actionable: true`, resolved `name` | `@Name` chip in the Bot's **identity colour**; `role="button"`, `tabindex="0"`, click/Enter opens that Bot (`title="打开 Name"`) |
| `deleted` | `actionable: false`, tombstone `name` | neutral chip (`var(--rk-muted-fg)`), **not** focusable, `title="这个 Bot 已删除：历史里的提及保留，不能再派活"`; the visible name is kept |
| `unresolved` | `actionable: false`, `name` = visible name from the body | neutral chip, not focusable, `title="未知 Bot：这条提及的目标不在这台机器上"`; **no** name guessing |

The Bot-authored body's **author line** degrades the same way (U08-S03): `deleted` ⇒ the name is
rendered in the neutral colour and followed by the `已删除` label; `active` ⇒ identity colour taken
from the local Bot row (U08-S01), never from the marker text. `unresolved` cannot reach the author
line — an unknown `botId` on a message simply renders no author line, which is what U02 does today.

### D4 · Trust: two provenances and nothing else

| Provenance | Trusted? | Where the decision comes from |
|---|---|---|
| a body **our kernel stored** (`thread.messages`, `thread.read`, `thread.message.created`, `thread.send`, `run.*` assembled bodies) | yes | the kernel wrote it; the row is the proof |
| a body **read from a remote platform** (README today; PR/issue/review comments when a read surface lands) | only if `remote_comment_refs.trusted = 1` for that `(account_id, platform_comment_id)` | `MarkersStore.is_trusted` / `markers.trust.markers_honoured` (G05) |

**D4.1 — The page cannot upgrade trust.** `message_payload(..., trusted=)` is keyword-only and
defaults to `True` **only** for the store-backed message payload; a remote-body payload must pass
`trusted=False` until a trust lookup exists for it. The page renders `parts` verbatim: a body with
`trusted: false` has **no** mention parts, so no code path can paint a chip for it.

**D4.2 — "It came from our adapter" is not trust.** Per the delegation ruling: a remote body
renders inert until `remote_comment_refs` says otherwise, even though the adapter is ours.

**D4.3 — Untrusted ⇒ inert, not literal.** Doc 14 §4: the tag is *dropped* like an unknown HTML
tag, so the reader sees the surrounding prose with a hole where the tag was. That is what
`parse_body(honoured=False)` already does; the page inherits it by rendering `parts`.

### D5 · Code is literal (inherited from G05, not re-decided)

A fenced block or inline code span is one `code` part, byte-identical to the source minus the
delimiters the page draws (`pre > .rkb-code` / `code`). A marker inside it is **text**, in both
trust modes. A fence never needs to be re-detected by the page: the server already decided, which is
the whole point of D1 (U03's JS fence scanner is deleted with `parseBodyParts`).

### D6 · One renderer, called from every surface

`renderBodyModel(host, model)` in `web/assets.py` is the only function that turns a model into DOM.
It replaces `appendBody`'s three call sites (`renderMessage` user bubble, `renderMessage` assistant
text, `finishAssistant`) and is the function a future inbox row calls. Surfaces and their models:

| Surface | Model source | Trusted |
|---|---|---|
| Bot/group/repo-Bots thread — user bubble | `message.bodyModel` | yes |
| Bot/group/repo-Bots thread — assistant text | `message.bodyModel` | yes |
| streaming assistant text (before the message row lands) | D9 guard, then the model on `finishAssistant` | yes |
| repo view — README body | `repo.readme.text` via the untrusted path (D10) | **no** |
| inbox rows (U06, not merged) | row has no body today; the hook is `renderBodyModel` + a `bodyModel` field | — |

**Consistency is the row (U08-S05/§4)**: the same messageId rendered in a Bot thread, a group thread
and a repo thread must produce byte-identical `parts` — asserted by comparing the three DOM
subtrees in the browser harness.

### D7 · Tombstone page (U08-S06)

Opening a deleted Bot is **read-only**, and says so before the history:

- a banner above the thread: `这个 Bot 已删除：只能看历史，不能再派活。`
  (`.rkb-tombstone`, neutral/warning surface, `data-bot-id`);
- the composer is `disabled` with the reason in `title` and the placeholder
  `这个 Bot 已删除，只能看历史`;
- the mention picker refuses to open (`openMentionPicker` returns early) and the send button stays
  disabled — no action is merely *silently* dead (D29's rule);
- history still loads and still renders (that is the point of tombstoning);
- the chat pill's status text becomes `已删除` (`data-state="stopped"`), not a run state it cannot have.

### D8 · Exclusion is proved, not built (U08-S07)

`bot.list` already filters tombstones server-side (D04a §2) and U03's picker filters `deletedAt`.
U08 asserts both from the browser: the deleted Bot has **no** rail row and produces **no** mention
candidate, while its message still renders its tombstone chip. If either assertion ever fails, the
bug is real and this row goes red.

### D9 · Streaming guard (a display guard, not a parser)

`run.delta` arrives as raw text and is appended to a text node before any message row exists. A Bot
that writes a marker-shaped string into its stream would flash it. `streamSurfaceText(buffer)` hides
(a) complete `<(postel-[bm])-ULID>` tags and (b) a **trailing partial** prefix of one
(`<postel-`, `<postel-m-01J8`, …) while the stream is open. It **never** honours anything — it
produces no chip — and it is replaced by the server model the moment `finishAssistant` lands. It is
the *only* marker regex left in the page, and it is asserted to be a strict subset of G05's grammar
by the cross-check in `tools/acceptance/u08_markers.mjs#stream`.

### D10 · Untrusted surfaces drop marker-shaped tags (README)

`repo.readme.text` is third-party Markdown (my repo's README can be a fork of someone else's). The
README renderer runs `dropMarkerText(text)` before Markdown parsing: marker-shaped tags (complete
ones and a trailing partial) are removed, no chip is produced, and the rest of the prose is
untouched. This is doc 14 §4's "dropped like any unknown HTML tag" made executable on the one
remote surface that exists. `u08_markers.mjs#readme` seeds a README containing
`Escaped<postel-m-…>` and asserts the rendered body contains neither the tag nor a chip.

### D11 · No id reuse (U08-S08)

Re-creating a Bot with the same name mints a new ULID (D03); the old markers keep the old id and
therefore keep resolving to the **tombstone** row. Proven at the model layer (`markers.view` with a
store that has both rows) and in the browser (the old message's chip is `deleted` while the
same-named new Bot is `active` elsewhere).

## 3. Surface × state matrix (what "renders identically everywhere" means, concretely)

`A` = active chip (identity colour, actionable) · `T` = tombstone chip (neutral, not actionable) ·
`U` = unresolved chip (neutral, not actionable, visible name kept) · `L` = literal (code, no chip) ·
`–` = no marker in that body.

| Surface | active | deleted | unresolved | in fence | untrusted |
|---|---|---|---|---|---|
| thread · user bubble | `A` | `T` | `U` | `L` | n/a (kernel body) |
| thread · assistant text | `A` | `T` | `U` | `L` | n/a (kernel body) |
| thread · author line | `A` (identity colour) | `T` + `已删除` | – | – | – |
| repo view · README | – (no chip ever) | – | – | `L` | tag dropped, no chip |
| inbox (U06) | hook only | hook only | hook only | `L` | – |

The cross-surface equality claim is U08-S05's: the **same** messageId rendered in the bot/group/repo
threads yields identical `parts` (same JSON, same DOM). The README row is deliberately *not* equal
to the thread row — different provenance, different trust, and the matrix says so out loud rather
than pretending one rule covers both.

## 4. Boundary matrix

| # | Boundary | Expected | Proof |
|---|---|---|---|
| B1 | marker at body **start** (`<postel-b-…>` at offset 0) | `bot` set, the tag is not text; author line takes identity from the Bot row | `test:test_markers_view.py#b1`, `#identity` |
| B2 | marker at offset 0 but **not** a bot tag (`<postel-m-…>`) | mention with an **empty** visible name (no text before it) — chip shows `@` + resolved name, never `@` + `""` | `test:test_markers_view.py#b2` |
| B3 | marker in the **middle** of prose (`请 Reviewer<postel-m-…> 看`) | one mention part; visible name `Reviewer`; prose preserved on both sides | `test:test_markers_view.py#b3` |
| B4 | marker inside a **fence** | one `code` part, fenced, byte-identical; no mention | `test:test_markers_view.py#b4` |
| B5 | marker inside an **inline span** | one `code` part, not fenced; no mention | `test:test_markers_view.py#b5` |
| B6 | **unclosed** fence then a marker | rest of the body is code (CommonMark); no mention | `test:test_markers_view.py#b6` |
| B7 | **unknown id** | `unresolved`, `name` = visible name from the body, `actionable:false` | `test:test_markers_view.py#b7`, `#unresolved` |
| B8 | **tombstoned** Bot | `deleted`, `name` = tombstone row name, `actionable:false` | `test:test_markers_view.py#b8`, `#deleted` |
| B9 | **untrusted** comment (README-shaped) | `trusted:false`, zero mention parts, tag removed from `text` | `test:test_markers_view.py#b9`, `#trust` |
| B10 | **very long** visible name (200 chars, no spaces) | chip renders, `name` not truncated in the model; the page ellipsises via CSS, never by cutting the model | `test:test_markers_view.py#b10`, `#long-name` |
| B11 | marker-shaped **garbage** (short id, uppercase tag, bad Crockford char) | inert in both trust modes; never a mention; never visible | `test:test_markers_view.py#b11` |
| B12 | **marker at end of body** | mention part with the name recovered; nothing after it | `test:test_markers_view.py#b12` |
| B13 | **two mentions, same Bot** | two parts, both `active`; no dedupe (each marker is one chip) | `test:test_markers_view.py#b13` |
| B14 | body is **only** a bot marker | `bot` set, `parts: []`; the page renders the author line and an empty body | `test:test_markers_view.py#b14` |
| B15 | `bodyModel` **missing** from the payload | page renders plain text, no chip, no parse attempt | `test:test_u08_marker_payload.py#fail-closed`, `#no-model` |
| B16 | marker arrives **mid-stream** | hidden by D9 until `finishAssistant`; then the server model decides | `#stream` |
| B17 | **deleted Bot then reload** | chips flip to `T` on the next load (identity is resolved per page, not cached across it) | `#reload` |

## 5. Acceptance → test mapping (the ten gate rows)

| Row | Proof artefact |
|---|---|
| U08-S01 identity | `dom:u08_markers.mjs#identity` |
| U08-S02 active | `dom:u08_markers.mjs#active` |
| U08-S03 deleted | `dom:u08_markers.mjs#deleted` |
| U08-S04 unresolved | `dom:u08_markers.mjs#unresolved` |
| U08-S05 mixed thread / crash-freedom | `run:u08_markers.mjs#mixed` |
| U08-S06 tombstone page | `dom:u08_markers.mjs#tombstone-page` |
| U08-S07 exclusion | `dom:u08_markers.mjs#excluded` |
| U08-S08 no id reuse | `run:u08_markers.mjs#no-reuse` |
| U08-S09 no `@` leakage / no raw marker text | `run:u08_markers.mjs#no-at` |
| U08-S10 purge | `n/a` — D04a §2 froze hard purge out of M4; no UI, no endpoint |

Server-side rows (the contract behind the DOM rows) live in pytest and are cited from §4:
`tests/test_markers_view.py` (model, trust, fences, states) and
`tests/test_u08_marker_payload.py` (the payload field, the fail-closed path, the one-field change).

## 6. Executable evidence

```bash
uv run pytest -q tests/test_markers_view.py tests/test_u08_marker_payload.py
node tools/acceptance/u08_markers.mjs          # real Chrome + real kernel + real WS
node tools/acceptance/u00_coverage.mjs         # the checklist still parses and counts
bash scripts/check.sh fast                     # while iterating
bash scripts/check.sh all                      # once, on the final tree
```

## 7. Reverse injections (appended to `tests/test_reverse_checks.py`, never renumbered)

| Group | Injection | Must go red |
|---|---|---|
| **no raw marker text** | `markers/view.py`: force `parse_body(..., honoured=True)` even for an untrusted body (honour a spoof) | `tests/test_markers_view.py::test_untrusted_body_has_no_mention_parts` |
| | `markers/view.py`: drop the visible-name fallback (`display_name or ""`) | `tests/test_markers_view.py::test_b7_unknown_id_is_unresolved_with_the_visible_name` |
| | `api/protocol_payload.py`: ignore the caller's resolved model | `tests/test_u08_marker_payload.py::test_thread_messages_resolve_active_deleted_and_unresolved` |
| **tombstone renders neutral** | `markers/view.py`: write `state: "active"` for a mention | `tests/test_markers_view.py::test_b8_tombstone_renders_the_deleted_state_with_the_row_name` |
| | `markers/view.py`: write `state: "active"` for the author header | `tests/test_markers_view.py::test_b8_tombstoned_bot_header_degrades_too` |

Implemented as `_U08_INJECTIONS` + `test_u08_injected_defect_turns_the_target_test_red` in
`tests/test_reverse_checks.py`, **appended at the end** (two other slices may be rebasing it) and
reproducible with `uv run pytest -q tests/test_reverse_checks.py -k u08` (5 injections, ~3 s).

Two page-side defects are proven only in the browser, because pytest has no DOM: the streaming
guard (D9) and the README strip (D10) are `dom:` assertions (`#stream`, `#readme`) with no server
counterpart to inject into — there is no server-side line that could be wrong without the page
being wrong too.

## 8. Results

Every number below is pasted from a run on this tree (`feat/u08-markers`, base `1c3d2a350`).

### 8.1 Server model + payload (pytest)

```
$ uv run pytest -q tests/test_markers_view.py tests/test_u08_marker_payload.py
37 passed
```

26 model cases (`test_markers_view.py`, the whole §4 boundary matrix) and 11 payload cases
(`test_u08_marker_payload.py`: the one-field addition, the real `bots` table with a tombstone, the
fail-closed default, cross-thread-kind equality, and "a marker-shaped body never raises").

### 8.2 Browser (real Chrome 157 + real kernel + real WS)

```
$ node tools/acceptance/u08_markers.mjs
✅ U08 验收：合计 18 项检查，失败 0 项
```

| # | CHECK | Row |
|---|---|---|
| 1 | `#identity` author line = local Bot row's name + identity colour | U08-S01 |
| 2 | `#active` chip: `@reviewer`, identity colour, `role=button`, focusable | U08-S02 |
| 3 | `#deleted` chip: tombstone name, neutral, not actionable, `title` explains | U08-S03 |
| 4 | `#deleted` author line: name + `已删除` label, neutral | U08-S03 |
| 5 | `#unresolved`: visible name kept verbatim, neutral, `未知 Bot` | U08-S04 |
| 6 | B4: a fenced marker is literal code (no chip) | §4 B4 |
| 7 | B10: a 200-char visible name survives whole in the chip | §4 B10 |
| 8 | `#mixed`: active + deleted + unresolved in one message; no message dropped | U08-S05 |
| 9 | `#no-at`: no `<postel-…>` in any rendered prose | U08-S09 |
| 10 | `#cross-surface` (group): identical parts/chips to the Bot thread | U08-S05 |
| 11 | `#cross-surface` (repo Bots): identical | U08-S05 |
| 12 | `#readme`: a spoofed marker in an untrusted README is dropped, no chip | D10 / §4 B9 |
| 13 | `#tombstone-page`: banner + disabled composer with reasons + history readable | U08-S06 |
| 14 | `#excluded`: no rail row and no mention candidate for the deleted Bot | U08-S07 |
| 15 | `#stream`: the D9 guard hides complete and half-written markers only | D9 |
| 16 | `#no-reuse`: same-name re-creation refused; old marker still the tombstone | U08-S08 |
| 17 | `#reload`: after deletion + reload the chip flips `active → deleted` | §4 B17 |
| 18 | `#mixed` (no-crash): zero JS runtime errors in the whole run | U08-S05 |

Screenshots (`docs/design/shots/u08/`): `01-thread-states.png` (all three states + fence + long
name in one thread), `02-mixed-message.png` (clipped to the mixed message), `04-group-thread.png`,
`05-untrusted-readme.png`, `06-tombstone-page.png`, `07-after-delete-reload.png`.

**Regressions the same run guards.** U03's browser acceptance was re-run unchanged and stays 32/32
green (`node tools/acceptance/u03_mentions.mjs`) — the chips, the fence literal, the round trip and
the queue all still pass while their *parser* moved to the server.

### 8.3 Gate tails

```
$ bash scripts/check.sh fast
✅ lint  ✅ format  ✅ types  ✅ docs  ✅ layers  ✅ codemap  ✅ secrets

$ node tools/acceptance/u00_coverage.mjs
CHECK counts ✓  260 行 / todo 53 / done 205，§1 与表格一致
u00_coverage: 8/8 checks passed

$ uv run pytest -q tests/test_reverse_checks.py -k u08
5 passed
```

`check.sh all` on the final tree (fast + the full pytest suite) is recorded in the PR body.

### 8.4 What changed in the page (so a reviewer can look at the right diff)

- **Deleted**: `parseBodyParts`, `matchFenceAt`, `fencedBlockEnd`, `inlineCodeEnd`, `markerAt`,
  `markerLikeAt`, `visibleNameStart`, `backtickRunAt`, `lineEndOf`, `MENTION_TOKEN_RE`,
  `MENTION_LIKE_RE`, `FENCE_OPEN_RE`, `mentionBots`/`mentionPending`/`mentionBotFor`/
  `paintMentionChip` — 12 functions and 3 regexes.
- **Added**: `renderBodyModel` (the one renderer), `mentionChipFor` (model-driven), `paintTombstone`
  / `refreshTombstone` (+ the `bot.get` tombstone cache), `streamSurfaceText`, `dropMarkerText`,
  and the `.rkb-tombstone` banner + `.rkb-bname .gone` label.
- **Updated contracts of earlier slices**: `tests/test_u02_chat.py::test_page_streaming_appends_to_
  one_text_node` (still one text node; its content now comes from the D9 buffer) and
  `tests/test_u03_mentions.py::test_page_marker_parser_mirrors_the_python_grammar` → renamed
  `test_page_renders_the_server_marker_model_and_has_no_grammar_of_its_own` (the mirror is gone; the
  same three states and the same copy are still asserted).

### 8.5 Three deviations, recorded rather than hidden

1. **`markers/view.py`, not `web/markers.py`** (§2 D1): the layer gate forbids `postel_studio.web`
   in the three `api/` modules that must call the composer. No layer rule was relaxed for this
   slice; `gate-layers.py` gained exactly one registration (`markers/view.py`).
2. **U08-S10 is `n/a`**, not `done`: hard purge is frozen out of M4 by D04a §2 and the prototype
   has no purge UI. The row says so in its flag column instead of pretending.
3. **U08-S08 is satisfied more strongly than written**: D04a keeps a tombstoned name occupied, so
   "re-creating a Bot with the same name" is **refused** (`ALREADY_EXISTS`) rather than minting a
   new ULID. The property the row cares about — historical markers never silently point at a new
   Bot — holds; the browser check asserts both halves (the seeded refusal + the chip still
   `deleted`).

## 9. Open questions / rulings recorded here

1. **Q1 — where does the composer live?** `markers/view.py`, not `web/markers.py`; the reason is the
   layer gate (D1). Ruling: recorded, no action needed unless the gate's L4 seam moves.
2. **Q2 — does the payload need a `bodyModel` on `remote.comment.*`?** Not today: the only remote
   body on the wire is the echo of a comment we just posted, and the page does not render it. When a
   remote-comment *read* surface lands it must carry `bodyModel` with `trusted` computed from
   `remote_comment_refs`; until then that surface renders inert (D4.2).
3. **Q3 — is the `已删除` label on the author line or on the chip?** Both, per doc 14 §5.2: the
   author line says who wrote it (and that the Bot is gone), the chip says what the mention is. The
   chip's `title` carries the explanation.