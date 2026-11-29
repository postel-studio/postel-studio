# G05 · Marker serializer/parser, trust boundary and deleted-Bot rendering

- **Milestone** M4 · **Depends on** G02 ([G02](G02-github-auth-read.md), merged), D03
  ([D03](D03-bots-remote-schema.md), merged — `bots.deleted_at`, `remote_comment_refs.trusted`),
  G04 ([G04](G04-github-write.md), merged — byte-exact write path with
  `raw_body.startswith(marker)` as the comment identity) · **Lane** B / remote
- **User path**: what a user eventually sees (rendered by U03/U08) is that a Bot's messages carry a
  chip with the Bot's **current** name even if the Bot was renamed; a marker pasted into a comment
  our integration did **not** create does nothing (no chip, no identity claim); a deleted Bot's
  history still renders with the name it had plus a neutral "deleted" state; and GitHub itself sees
  only plain text — the body has no visible marker and no `@`.

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g05-markers` (09 §1.1), and
`scripts/check-spec-first.py` accepts it:

```bash
python3 scripts/check-spec-first.py; echo "rc=$?"
```

§7 Executable evidence is refreshed in the final commit of the branch after the implementation ran
(09 §3.4 — numbers are pasted from real commands, never remembered).

## 1. Background

Doc [14](../14-agent-comment-markers.md) is the authoritative marker contract. It exists because the
remote platform only shows comments authored by the signed-in account: a Bot cannot post as itself,
so its identity travels as invisible HTML tags inside the raw Markdown body. GitHub's GFM renderer
strips unknown tags, so `<postel-b-ULID>` / `<postel-m-ULID>` are invisible there; our app is the
only reader that gives them meaning.

Three merged slices constrain this one:

1. **G04 made the body identity evidence.** `post_comment` sends the body byte-for-byte, and the
   comment is idempotent **by prefix**: a second attempt finds the existing comment by
   `raw_body.startswith(marker)` (G04 D3). Therefore the serializer's bot marker must be the
   **first bytes** of the body — not "somewhere near the start".
2. **D03 created the trust bit and the tombstone.** `remote_comment_refs.trusted INTEGER NOT NULL
   DEFAULT 0 CHECK (trusted IN (0,1))` records "this comment was created by our integration", and
   `bots.deleted_at` is a soft-delete tombstone; the renderer's identity lookup must include
   tombstoned rows while every roster/dispatch read filters them (D03 D9, doc 14 §5.4).
3. **G02/G04 never parse a body.** The adapter returns `Comment.raw_body` verbatim (`remote/types.py`
   `Comment.body` is a read-only alias). Parsing and rendering are G05's job, and G05 must not
   become a second write path: this slice reads remote bodies, never rewrites them.

Two facts make this slice more than "a regex over a string":

- **A marker is an identity claim, not proof** (doc 14 §4, doc 17 §8). Anyone can type
  `<postel-m-…>` into a README, an issue description or a pasted comment. If the parser honoured
  every well-formed tag it found, any third party could impersonate a Bot. Trust is therefore scoped
  to *recorded comments*: only a body whose `(account_id, platform_comment_id)` is present in
  `remote_comment_refs` **with `trusted = 1`** has its markers honoured. Everything else renders as
  plain text — the tag disappears (exactly like any unknown tag on GitHub), the surrounding prose
  does not.
- **Markdown code is literal.** Doc 14 §3: markers inside code spans and fenced blocks are literal
  text. A parser that scans the whole body without knowing fences would turn a quoted example into a
  live mention; a serializer that "cleans" fences would corrupt a body G04 must send byte-for-byte.

## 2. Scope

**In scope**

- new pure package `src/postel_studio/markers/`:
  - `tokens.py` — ULID primitives (Crockford base32 encode/decode/validate, process-monotonic
    generation) and the marker tag grammar of doc 14 §2;
  - `serializer.py` — `MessageDoc` + `serialize()`: bot body marker as the **first bytes**, mention =
    visible plain name immediately followed by the invisible marker, no `@`, code parts byte-exact;
  - `parser.py` — `parse_body(raw_body, honoured=…)` → ordered segments (text / mention /
    code included verbatim), fenced and inline code opaque, malformed tags tolerated, marker offsets
    recorded;
  - `trust.py` — `TrustedCommentLookup` Protocol, `CommentRef`, `markers_honoured`, `parse_comment`
    (the trust decision happens **before** parsing; the protocol is the only seam);
  - `render.py` — `BotState` (`active` / `deleted` / `unresolved`), `BotResolver` Protocol,
    `render()` → a pure render model (bot header + text/code/mention chips). No user-facing copy:
    the page layer owns strings (`web/assets.py` is the only L4 module allowed user copy).
  - `store.py` — **the storage boundary of this package**: a thin, tested binding to the D03 tables
    (`remote_comment_refs` trust lookup + `bots` identity lookup including tombstones), implementing
    the two Protocols above. Only this file may import `postel_studio.storage`.
- `tests/test_markers.py` (pure: ULID, serializer, parser, trust, render) and
  `tests/test_markers_store.py` (real temp SQLite, D03 tables).
- 3 new reverse injections in `tests/test_reverse_checks.py` (append-only: the 126 existing entries
  stay byte-identical).
- `scripts/gate-layers.py` registration for every new file; codemap page + module index + layer
  edges; one pitfall entry.

**Out of scope** (owned elsewhere, explicitly not done here)

- Any page/JS, WS method, HTTP route, frame or error code: U03 (composer mentions), U08 (rendering
  across pages) and D04 (RPC surface). G05 has **no** user-visible surface of its own; it is the
  contract those slices consume.
- Writing comments / recording `remote_comment_refs` rows as part of the post path: G04 posts,
  G07/D04 owns the service layer that records refs. G05's store offers `record_comment_ref` as a
  tested read/write binding so the trust rule is provable; the production call site is not added
  here.
- Markdown → HTML rendering and sanitisation (the page/sanitiser layer), `@`-chip styling, avatars.
- Rewriting, editing or deleting remote comments (doc 14 §5.1: history is immutable). G05 has no
  remote write API at all.
- Purge/undelete semantics (doc 14 §5.3); `MarkersStore` only *reads* `bots.deleted_at`.
- `remote/types.py`, `remote/github/*`, `storage/db.py`, `runtime/`, `web/`, `api/`: untouched.

## 3. Acceptance criteria

1. **ULID validity.** Every id the serializer accepts and every marker the parser honours is a valid
   26-character Crockford-base32 ULID (`[0-9A-HJKMNP-TV-Z]`); the generator encodes the millisecond
   timestamp in the first 10 characters and is strictly increasing within a process; invalid ids are
   rejected/ignored, never "fixed up".
2. **Bot body marker is the first bytes (G04 invariant).** `serialize(MessageDoc(bot_id=…, …))`
   starts with `<postel-b-ULID>` with nothing before it (no space, no BOM, no newline), and exactly
   one bot marker exists in a bot body. The same token function produces the `marker` a caller puts
   in G04's `MarkerEnvelope`, so `raw_body.startswith(marker)` holds for every serialized bot body.
3. **Mention encoding / no `@`.** A mention serializes as visible plain text immediately followed by
   the invisible `<postel-m-ULID>`; the serializer never inserts `@` (doc 14 §2), and a visible name
   that could smuggle one (or a marker-shaped token) is refused outright, so over the corpus the
   serialized output contains no `@`.
4. **Code is never rewritten.** Text/mentions are emitted around code parts without touching them:
   a fenced or inline code part is byte-identical in the output, and its content is not
   reinterpreted. A marker-shaped token is allowed *inside* code and only there.
5. **Parse round-trip.** For every document the serializer accepts, `parse_body(serialize(doc),
   honoured=True)` preserves the visible text exactly (text + code literal + mention visible names),
   yields exactly the same mentions in the same order with the same bot ids and visible names, and
   records marker offsets that index the raw body exactly (`raw[marker_start:marker_end] == marker`).
   A body with no markers is exactly **one** text segment; an empty body has no segments.
6. **Code-fence markers are literal.** A marker inside a fenced block or an inline code span never
   becomes a mention (it stays literal code text), including an unclosed fence (rest of body is
   literal) and a fence that merely *quotes* a marker next to a real mention outside it.
7. **Trust boundary.** Markers are honoured only when the injected `TrustedCommentLookup` says the
   `(account_id, platform_comment_id)` pair is trusted. Otherwise the body parses to plain text with
   **no** mentions and **no** bot header (spoofed marker visually inert); the tag is dropped from the
   visible text exactly as GFM drops unknown tags, while the surrounding prose survives. The parser
   itself is storage-free; the lookup is the only seam.
8. **Deleted / unresolved rendering.** `render()` resolves identity by marker id: an active Bot
   renders an actionable chip with its **current** display name (rename resolution); a tombstoned Bot
   (`bots.deleted_at`) renders the `deleted` state with the tombstone name and a **non-actionable**
   chip, keeping every word of the body; an unknown/purged id renders `unresolved` keeping the
   visible name and no guessed name. A body's bot header degrades the same way. Rendering never
   writes anything.
9. **No new surface, no new dependency.** `bash scripts/check.sh all` green; every new module
   registered in `scripts/gate-layers.py` (the pure files forbid storage/network/framework imports);
   codemap updated; no `pyproject.toml`/`uv.lock`, no `runtime/`, `web/`, `api/`, `remote/` or
   `storage/db.py` change; 3 reverse injections appended.

## 4. Rulings D1…D13 (frozen; implementers must not change them unilaterally)

### D1 — Layer home: a pure leaf package with exactly one storage boundary

`src/postel_studio/markers/` is an **L0 pure leaf**: `tokens.py`, `serializer.py`, `parser.py`,
`trust.py`, `render.py` import stdlib only and **no** other `postel_studio` package (same-package
imports are the only package imports allowed). `store.py` is the package's one L1 file: it may import
`postel_studio.storage.db` (`open_state_db`, `sqlite3` typing) and nothing else from the kernel;
it does not import `remote/`, `api/`, `web/`, `domain/`, `agent/` or frameworks. `__init__.py`
re-exports the pure surface only — importing `postel_studio.markers` must not drag SQLite in, so the
store is an explicit import (same discipline as `remote/github/service.py`'s default factory).
`scripts/gate-layers.py` encodes both forbiddin lists; `02-layers.md` gets the edges.

**Why not put the parser in `remote/`:** PRP types return `raw_body` and must stay byte-transparent
(G01/G02/G04); marker semantics are app-domain (doc 14 is app behaviour), and the parser needs no
network. Keeping `markers/` a leaf means the composer (U03) and the renderer (U08) can both consume it
without importing the remote stack.

### D2 — Marker grammar is doc 14 §2 verbatim; uppercase is inert

- bot tag name `postel-b`, mention tag name `postel-m`; tag name is lowercase.
- a marker is exactly `<postel-b-ULID>` / `<postel-m-ULID>`: 26 Crockford chars
  (`[0-9A-HJKMNP-TV-Z]`, i.e. no `I`, `L`, `O`, `U`).
- `MARKER_RE` is case-sensitive (doc 14 §3 "lowercase tag names"); `MARKER_LIKE_RE`
  (case-insensitive, `<postel-[bm]-…>`) exists only to recognise **inert** tag-shaped text.
- Anything marker-shaped that is not an exact marker is treated like an unknown HTML tag: dropped
  from the visible text, never a chip, never an error. Other HTML (`<span>`) is ordinary text here —
  sanitisation is the page layer's job.

### D3 — Serializer is fail-closed: reserved text is refused, never "escaped"

`serialize()` raises `ValueError` (no silent repair, no escaping, no rewriting) when the document
would be ambiguous or unsafe:

- the bot id / any mention bot id is not a valid ULID;
- a plain `TextPart` contains a marker-shaped token (`<postel-[bm]-…>`): the tag namespace is
  reserved. Allowing it would either render a chip the author did not create or make
  serialize→parse lossy. Inside `CodePart` it is fine (code is literal);
- a `visible_name` is not the snapshot of a Bot name we can recover: names must be non-empty
  (empty is allowed and means "no snapshot"), contain no whitespace, no `<`, `>`, `` ` ``, no `@`
  and no newline — a name with `@` would render a real GitHub mention, a name with `<`/`>`/backtick
  would make the marker boundary ambiguous;
- a mention with a visible name is glued to preceding **plain text** whose last character is not
  whitespace (e.g. `Text("请")` + `Mention("Reviewer")`). The parser recovers a visible name as the
  contiguous non-whitespace run immediately before `<`, so the serializer must not emit a document
  the parser cannot recover. Previous parts may be code or another mention (both are hard
  boundaries); an empty visible name has no such constraint.

Rationale: doc 14 §3 already says the raw body is what GitHub shows — a "clever" escaping scheme
(HTML entities, zero-width characters) would make the *remote* body diverge from what the user sees
and break G04's byte-for-byte contract. Refusing the document is honest and testable.

After rendering, the serializer also **re-parses its own output**
(``parse_body(rendered, honoured=True)``) and compares the text/code/mention segments in order; a
document that does not reproduce itself is refused with ``ValueError``. That makes the round-trip
property structural (a change that would corrupt it fails at serialization, not only in the test
suite) and it is the safety net for residual ambiguities the explicit checks cannot enumerate
(unbalanced backticks around a mention, for example).

### D4 — Parser output is positional, lossless for accepted documents

`parse_body(raw_body, *, honoured: bool)` (keyword-only, **required** — a caller cannot forget the
trust flag; D5) returns `ParsedBody(bot, segments)`:

- `segments` is an ordered tuple of `TextSegment(text)`, `CodeSegment(text, fenced)`,
  `MentionSegment(marker, bot_id, visible_name, marker_start, marker_end)`;
- code is segmented **verbatim** (fence lines and backticks included) so visible text and the raw
  body stay comparable;
- the visible name of a mention is the contiguous run of non-whitespace characters immediately
  before the `<` (the serializer guarantees this is exactly the snapshot: D3). Empty run → empty
  name (chip only; renderer falls back to the resolved name);
- a bot marker is a `BotHeaderSegment` **only at offset 0**; the same tag elsewhere is inert
  (dropped) — doc 14 §3 "a Bot-authored body starts with exactly one bot marker";
- `ParsedBody.visible_text()` is the concatenation a reader sees when a chip renders as its visible
  text (mentions contribute their visible name, the bot header contributes nothing).

### D5 — Trust is decided before parsing, through one injected Protocol

```python
class TrustedCommentLookup(Protocol):
    def is_trusted(self, *, account_id: str, platform_comment_id: str) -> bool: ...

def markers_honoured(lookup, comment: CommentRef) -> bool
def parse_comment(lookup, comment, raw_body) -> ParsedBody
```

- The decision key is **the recorded comment**: account id + platform comment id (doc 14 §4). The
  marker tag is never evidence by itself (doc 17 §8).
- `honoured=False` means "untrusted": every marker-shaped tag is dropped (inert), no mention and no
  bot header is produced, and the visible text is the prose that remains. The parser cannot tell
  why it was not honoured (not recorded / recorded untrusted / other account) — a boolean seam is
  enough for the rendering contract.
- `parse_comment` calls the lookup **exactly once** per body before parsing; the lookup is the only
  injection point, so a storage-free test can prove both paths with a dict.
- Missing/blank account or comment id → not trusted (fail-closed, no exception): a malformed ref is
  not a licence to honour markers.

### D6 — Deleted / unresolved is a rendering state, not an error, and carries no user copy

`BotState = active | deleted | unresolved`. `render(parsed, resolver)` returns:

- `RenderedBotHeader(bot_id, state, display_name | None)` when the parsed trusted body starts with a
  bot marker;
- `RenderedMention(bot_id, visible_name, state, display_name | None, actionable)`;
- text/code parts pass through unchanged.

Rules (doc 14 §5.2): `active` → `display_name` is the **resolved** (possibly renamed) name,
`actionable=True`; `deleted` (resolver returns a tombstone) → `display_name` is the tombstone name,
`actionable=False`, body text/visible names preserved; `unresolved` (resolver returns `None`) →
`display_name=None`, `visible_name` kept verbatim, `actionable=False`, no name guessing. The
`BotResolver` Protocol is the injected identity seam (`resolve(bot_id) -> BotIdentity | None`), and
its store implementation intentionally **includes** tombstoned rows (D03 D9).

No Chinese/English labels (`已删除`, "unknown bot", tooltips) live in this package: user-visible
copy belongs to the page layer (`web/assets.py` is the only L4 module allowed user strings, doc
02-layers §6). U08 maps the three states to copy; G05 only guarantees the states and flags.

### D7 — ULID: stdlib, Crockford, process-monotonic, independent of `domain.models.ulid`

`markers/tokens.py` owns the marker dialect's ULID primitives (encode/decode/validate/generate) with
stdlib only (`time`, `threading`, `secrets`). It does **not** import `domain.models` (the pure
package stays free of kernel packages, D1). `domain.models.ulid` remains the kernel's task-id
generator; a test cross-checks the two encoders on the same `(timestamp_ms, randomness)` pair so the
formats cannot drift. Generation is strictly increasing within one process (same-millisecond
collisions bump the previous value; doc 14 needs ids for markers, ordering is a plus). `now_ms` /
`randomness` are test seams: when injected the value is encoded literally (determinism), production
(`None`) uses the monotonic path.

### D8 — The G04 invariant is asserted, not assumed

`serialize(MessageDoc(bot_id=…))`'s output is the string G04 posts, and its first `len(marker)`
characters are exactly the marker a caller passes to `MarkerEnvelope(marker=…)`. The test asserts
`body.startswith(marker)` on the serialized body, so a later serializer change that moved the marker
(or prefixed whitespace) turns red even though G04's own tests use hand-written bodies.

### D9 — Errors are `ValueError`/`TypeError`; no frame codes

This package is not a protocol boundary: invalid input raises `ValueError` (invalid ULID, reserved
text, ambiguous name/glue) or `TypeError` (unknown part type). No `07 §1.3` code is invented or
projected here (09 §2.2); the caller (U03/U08/D04) owns translation.

### D10 — Store binding: read-only on `bots`, one explicit ref write for testability

`MarkersStore` opens the real `state.db` through `storage.db.open_state_db` (D03's v10 tables are the
only fact sources). It exposes:

- `is_trusted(*, account_id, platform_comment_id)` — `SELECT trusted` from `remote_comment_refs` for
  the exact pair (`UNIQUE(account_id, platform_comment_id)` means at most one row); `trusted = 1`
  is the only true value;
- `resolve(bot_id)` — `SELECT bot_id, name, deleted_at FROM bots`; tombstoned rows **are** returned
  as `deleted` (D03 D9), missing rows → `None` (renderer → `unresolved`);
- `record_comment_ref(...)` — inserts a `remote_comment_refs` row (`trusted` defaults to 0), used by
  the test suite and by the future post path; `ref_id` defaults to a monotonic ULID. It never writes
  `bots`, never updates/deletes remote content, and never touches the network.
- A `close()`/context-manager surface mirroring the other stores.

The store is the package's only IO; that single file is the pure/storage boundary and the codemap
page says so.

### D11 — Reverse injections (09 §2.1)

| # | Injected defect | Must turn red |
|---|---|---|
| G05 #1 | `markers_honoured` returns `True` without asking the lookup (trust bypass) | `test_spoofed_marker_in_an_unrecorded_comment_is_inert` |
| G05 #2 | fence recognition always reports "not a fence" (parser scans markers inside fenced blocks) | `test_a_marker_inside_a_fenced_block_is_literal_text` |
| G05 #3 | bot marker no longer prefixes the bot body | `test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds` |

Each must turn red for the intended reason: the target test's own assertion, or — for G05 #3 — the
serializer's documented fail-closed ``ValueError``, which is the invariant refusing to emit a body
G04 could not dedupe. The harness in `tests/test_reverse_checks.py` rejects crash-type failures
(``NameError`` / ``TypeError`` / import errors / …), so a red caused by broken code does not count.

### D12 — No new dependency, no widened surface

Stdlib only (`re`, `time`, `threading`, `secrets`, `dataclasses`, `enum`, `typing`,
`collections.abc`, `sqlite3` typing in the store). `pyproject.toml` / `uv.lock` unchanged; no
`runtime/`, `web/`, `api/`, `remote/` or `storage/db.py` edit; no WS method, route, frame, event or
error code.

### D13 — Acceptance proves the properties, not the implementation

Every acceptance item maps to a test (§6); the round-trip and no-`@` claims are asserted over a
**corpus** (unicode, CRLF, fences, empty mention names, marker-shaped code), not one happy-path
string. The code-fence and spoofing claims have reverse injections (D11), so "a test exists" is not
mistaken for "a test holds".

## 5. Boundary matrix (enumerated from the data model and doc 14, not the happy path)

| Dimension | States that must be covered | Assertion |
|---|---|---|
| body shape | empty / no marker / only bot marker / bot marker + text / mention at offset 0 / mention after whitespace / CRLF / non-ASCII / unclosed structure | `tests/test_markers.py::test_empty_body_has_no_segments`, `::test_a_body_without_markers_is_one_text_segment`, `::test_parser_keeps_crlf_and_unicode_text_exactly`, `::test_round_trip_preserves_visible_text_segments_and_marker_positions` |
| mention name | normal / unicode / empty / with whitespace / with `@` / with `<` `>` or backtick / marker-shaped / glued to text | `::test_serializer_emits_visible_name_immediately_before_the_mention_marker`, `::test_serializer_refuses_an_ambiguous_visible_name`, `::test_serializer_refuses_a_mention_glued_to_plain_text`, `::test_serializer_refuses_a_marker_shaped_token_in_plain_text`, `::test_mention_without_a_visible_name_parses_with_an_empty_name` |
| code | fenced marker / inline-code marker / unclosed fence / fence quoting a marker next to a real mention outside / code part with marker-shaped text | `::test_a_marker_inside_a_fenced_block_is_literal_text`, `::test_an_unclosed_fence_makes_the_rest_literal`, `::test_a_marker_inside_inline_code_is_literal_text`, `::test_serializer_leaves_code_fences_byte_for_byte` |
| marker syntax | exact bot / exact mention / short id / invalid Crockford char / uppercase tag / trailing junk / unknown tag / bot marker not at offset 0 | `::test_malformed_and_uppercase_marker_tags_are_inert`, `::test_a_bot_marker_is_a_header_only_at_the_start_of_the_body`, `::test_parser_tolerates_unknown_html_tags_as_text` |
| trust | recorded & trusted / recorded & untrusted / not recorded / same comment id other account / other comment id / blank ids | `::test_markers_are_honoured_only_when_the_lookup_says_trusted`, `::test_spoofed_marker_in_an_unrecorded_comment_is_inert`, `::test_a_recorded_untrusted_comment_renders_as_plain_text`, `tests/test_markers_store.py::test_trust_is_scoped_to_the_account_and_the_comment_id`, `::test_trust_comes_from_the_recorded_remote_comment_ref` |
| bot identity | active / renamed (marker id wins over visible name) / tombstoned / unknown / purged id | `::test_active_mention_resolves_renames_by_marker_id`, `::test_deleted_bot_renders_a_tombstone_chip_without_dropping_text`, `::test_unresolved_bot_keeps_the_visible_name_and_is_not_actionable`, `tests/test_markers_store.py::test_tombstoned_bots_resolve_as_deleted_and_unknown_ids_unresolved` |
| bot header | active header with text / deleted header / unresolved header / untrusted body's header inert | `::test_a_deleted_bot_message_header_degrades_but_keeps_its_text`, `::test_rendering_an_untrusted_body_has_no_chips`, `::test_a_bot_marker_is_a_header_only_at_the_start_of_the_body` |
| ULID | valid 26 Crockford / timestamp encoding / monotonic generation / injected determinism / invalid length / invalid alphabet / cross-check with `domain.models.ulid` | `::test_ulid_is_26_crockford_characters_and_encodes_its_timestamp`, `::test_ulid_is_monotonic_within_a_process`, `::test_ulid_matches_the_kernel_ulid_for_the_same_parts`, `::test_ulid_rejects_invalid_lengths_and_alphabet` |
| G04 invariant | serialized bot body prefix / exactly one bot marker / marker passed as `MarkerEnvelope.marker` | `::test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds`, `::test_serializer_never_emits_an_at_sign` |
| storage | ref round-trip / tombstone read includes deleted / no remote history rewrite | `tests/test_markers_store.py::test_record_comment_ref_round_trips`, `::test_the_service_never_rewrites_bots_or_remote_history` |

## 6. Acceptance → test mapping

| Acceptance | Tests |
|---|---|
| 1 · ULID validity / monotonic | `tests/test_markers.py::test_ulid_is_26_crockford_characters_and_encodes_its_timestamp`, `::test_ulid_is_monotonic_within_a_process`, `::test_ulid_matches_the_kernel_ulid_for_the_same_parts`, `::test_ulid_rejects_invalid_lengths_and_alphabet` |
| 2 · bot marker is the first bytes (G04) | `::test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds` |
| 3 · mention encoding / no `@` | `::test_serializer_emits_visible_name_immediately_before_the_mention_marker`, `::test_serializer_never_emits_an_at_sign`, `::test_serializer_refuses_an_ambiguous_visible_name` |
| 4 · code never rewritten | `::test_serializer_leaves_code_fences_byte_for_byte`, `::test_a_marker_inside_a_fenced_block_is_literal_text`, `::test_a_marker_inside_inline_code_is_literal_text` |
| 5 · parse round-trip | `::test_round_trip_preserves_visible_text_segments_and_marker_positions`, `::test_a_body_without_markers_is_one_text_segment`, `::test_empty_body_has_no_segments`, `::test_reserializing_a_parsed_trusted_body_is_byte_identical` |
| 6 · fence markers literal | `::test_a_marker_inside_a_fenced_block_is_literal_text`, `::test_an_unclosed_fence_makes_the_rest_literal` |
| 7 · trust boundary | `::test_markers_are_honoured_only_when_the_lookup_says_trusted`, `::test_spoofed_marker_in_an_unrecorded_comment_is_inert`, `::test_a_recorded_untrusted_comment_renders_as_plain_text`, `tests/test_markers_store.py::test_trust_comes_from_the_recorded_remote_comment_ref`, `::test_trust_is_scoped_to_the_account_and_the_comment_id` |
| 8 · deleted / unresolved rendering | `::test_active_mention_resolves_renames_by_marker_id`, `::test_deleted_bot_renders_a_tombstone_chip_without_dropping_text`, `::test_unresolved_bot_keeps_the_visible_name_and_is_not_actionable`, `::test_a_deleted_bot_message_header_degrades_but_keeps_its_text`, `tests/test_markers_store.py::test_tombstoned_bots_resolve_as_deleted_and_unknown_ids_unresolved` |
| 9 · gates / codemap / no surface | `bash scripts/check.sh all` + §7 evidence; `tests/test_reverse_checks.py` G05 #1–#3 |

## 7. Executable evidence

> Every number below is pasted from a real run (09 §3.4), not remembered. The branch was **rebased
> onto `origin/main = c01c1b3`** (G04 #59 + R04 tool registry #62 + V01 repo service #60) before these
> runs; every output below is from that rebased head, not carried over from an earlier base. The
> `head` quoted by the spec-first command is the branch tip at run time — this doc-only evidence
> refresh is the commit after it.

```bash
# 1) 09 §1.1: the repo's own guard accepts this slice as spec-first
python3 scripts/check-spec-first.py; echo "rc=$?"
```

```text
base: c01c1b39ee452b09aa3524fa244d530e32fc7712  head: efd14a4f06eec5b0424729c815c693f65b92189c
first commit: ccc4234d21 docs(g05): spec for marker serializer/parser, trust boundary and deleted-Bot rendering
spec files in first commit: ['docs/design/issues/G05-markers.md']
✅ 09 §1.1 spec-first OK
rc=0
```

```bash
# 2) round-trip, spoofed marker, fenced marker and deleted chip, from one pure pipeline
#    (no mock: real serializer, real parser, real render model)
uv run python - <<'PY'
... serialize(MessageDoc(bot_id=BOT, parts=(Text, Mention, Text, fenced CodePart))) ...
PY
```

```text
serialized body: '<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>收到 Reviewer<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W4> 看一下。\n```text\n<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W4>\n```\n'
starts with bot marker (G04 prefix): True
no '@' inserted: True
round-trip visible text == doc: True
round-trip recompose == body: True
spoofed/unrecorded comment chips: 0
spoofed visible text keeps prose, drops tags: '收到 Reviewer 看一下。\n```text\n<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W4>\n```\n'
marker inside a fence is a mention: False
deleted chip: deleted gone-bot actionable= False
```

What that run shows, in the slice's own terms:

- the Bot body is **prefixed** by exactly the marker G04 treats as the comment's identity, and the
  serializer inserts **no `@`**;
- serialize → parse reproduces the **visible text** and, recomposed, the **byte-identical body**
  (marker positions included);
- a marker in a body the trust lookup does **not** record produces **zero chips** while the prose
  survives — the spoof is visually inert;
- the same marker inside a fenced block is **not** a mention (it stays literal code text);
- a tombstoned Bot renders the `deleted` state with the tombstone name and `actionable=False`.

```bash
# 3) the slice's own acceptance tests
uv run python -m pytest --no-cov -o addopts= tests/test_markers.py tests/test_markers_store.py
```

```text
................................................                         [100%]
48 passed in 0.10s
```

```bash
# 4) 09 §2.1: the three G05 reverse injections (trust bypass, fence parsing, G04 prefix identity)
uv run python -m pytest --no-cov -o addopts= tests/test_reverse_checks.py -k "G05"
```

```text
...                                                                      [100%]
3 passed, 133 deselected in 0.60s
```

```bash
# 5) the G04/G02 suites the prefix invariant must not break
uv run python -m pytest --no-cov -o addopts= tests/test_github_write.py tests/test_github_adapter.py tests/test_github_service.py
```

```text
125 passed in 60.34s (0:01:00)
```

```bash
# 6) quality gates (single source of truth, same script as CI)
bash scripts/check.sh all
```

```text
✅ lint
✅ format
✅ types
Required test coverage of 60.0% reached. Total coverage: 90.39%
1654 passed, 1 skipped in 333.82s (0:05:33)
✅ test
✅ docs
✅ layers
✅ codemap
✅ secrets
质量门禁全部通过
```

```bash
# 7) packaging smoke (not part of `all`, run separately per 09 §3.1)
bash scripts/check.sh build
```

```text
✅ build
质量门禁全部通过
```

## 8. DoD checklist (09)

- [x] Spec is the **first commit** of the branch (`docs(g05): …`), branch `feat/g05-markers`, one PR.
- [x] Every acceptance criterion has a test (§6) and the boundary matrix enumerates the data-model
      states (§5).
- [x] New hard constraints have reverse injections (D11 #1–#3); the 126 pre-existing entries plus
      R04's two and V01's three are untouched (append-only; 134 injections total).
- [x] Code map updated: new `03-modules/markers.md`, module index rows + tree, `02-layers.md` edges,
      one `06-pitfalls.md` entry, `05-change-impact.md` row.
- [x] `bash scripts/check.sh all` green; tail quoted in the PR body; `build` note.
- [x] No new dependency, no protocol surface, no `07 §1.3` error code; `runtime/`, `web/`, `api/`,
      `remote/` and `storage/db.py` untouched.
- [x] Every number in §7 / the PR body pasted from a command.

## 9. Open questions / notes for the wave-1 lead

1. **Who records `remote_comment_refs` rows in production?** G04 posts comments but does not write
   the ref row (D03 created the table; G05 reads it). This slice provides `MarkersStore.record_comment_ref`
   as a tested seam; the service-level call belongs to the post path (G07/D04) and is not wired here.
   Until it is wired, every remote comment is untrusted — which is the **safe** failure (inert
   markers), not a spoofing window.
2. **Trust is a boolean seam, not a reason.** The parser cannot distinguish "not recorded" from
   "recorded untrusted" from "another account"; doc 14 §5.2 only needs the rendered consequence.
   If an audit/doctor view needs the reason later, extend `TrustedCommentLookup` with an optional
   richer method rather than changing the rendered contract.
3. **Visible-name extraction is positional.** The contract is "visible name = the contiguous
   non-whitespace run immediately before `<`", and the serializer refuses documents that would not
   round-trip (D3). A rich composer must insert whitespace before a mention that follows text (or
   use an empty visible name, which renders the resolved name). U03 owns that composer behaviour.
4. **Bot ids in history may be legacy (`{repo_id}/{name}`), not ULIDs** (D03 Q3): D04 mints ULIDs for
   new Bots, but old Bots keep M3 ids. Only *markers* require ULIDs; a marker id that is not a
   valid ULID is malformed → inert. The marker of an old Bot may therefore be unresolved until D04's
   id migration story exists; history still renders (visible name preserved).
5. **Scope filtering (repo/space)** is the resolver's job (doc 14 §4.4). `MarkersStore.resolve`
   resolves globally because the v10 `bots` table is global (D03); a future page-level scope filter
   is a resolver wrapper, not a parser change.
6. **No user-facing copy in G05** (D6): U08 should not expect Chinese labels from this package.
