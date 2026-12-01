# 14 · Agent comment markers and deleted-Bot handling

**Status:** design, 2026-11-30. Companion to the GitHub-comment transport decision: bots speak
through the user's own remote account, so their identity has to travel as invisible markers in the
raw comment body. Verified against GitHub's Markdown API on 2026-11-30.

## 1. Why markers

The remote platform (GitHub today) only shows comments authored by the signed-in account. A Bot
cannot post as itself. Our app still needs to show who spoke and which Bot a mention targets, while
**GitHub must render nothing unusual**. GFM strips unknown HTML tags from rendered Markdown, so a
custom tag is the marker.

Measured on GitHub's Markdown API (`POST /markdown`, mode `gfm`):

| Raw text | GitHub rendered |
|---|---|
| `hello <@Builder> world` | visible `<@Builder>` plus a real user-mention link (pings a GitHub user) |
| `hello <Builder> world` | `hello  world` — the tag disappears |
| `hello @<Builder> world` | `hello @ world` — a visible `@` remains |
| `hello <bot:Builder> world` | visible text `bot:Builder` (not a valid tag name) |

Conclusion: use **a valid-but-unknown HTML tag built from letters/digits/hyphens**, never `@<…>`
or `<@…>`.

## 2. Marker format

Bot ids are ULIDs (Crockford base32, 26 chars, `[0-9A-HJKMNP-TV-Z]`), which are valid in an HTML tag
name after a letter prefix.

- **Bot message** — at the start of the body:
  `<postel-b-<BOT_ULID>>`
- **Mention** — a visible plain name followed by the marker, inline where the mention belongs:
  `Reviewer<postel-m-<BOT_ULID>>` (GitHub shows `Reviewer` as text; our app renders `@Reviewer`; no
  `@` is emitted, so GitHub never mentions a real user)

Examples (raw body):

```
<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>收到，开始改。
```

```
请 <postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3> 看一下这个提交。
```

No `@` character is ever emitted next to a Bot name. Names, avatars and colours come from the local
Bot row, not from the marker.

### 2.1 Amendment (V08, 2026-12-01): the bot marker may carry the attempt id

Doc 14 §2's bot token `<postel-b-<BOT_ULID>>` identifies **a Bot**, which is the wrong key for
comment idempotency (G04 D3): a Bot that commented in review round 1 and again in round 2 found its
own round-1 comment and skipped the round-2 post — the functional half of Q02 §5 G1 fixed by
[V08](issues/V08-comment-idempotency.md). The token is therefore **extended additively**:

- `<postel-b-<BOT_ULID>-<ATTEMPT_ULID>>` — the same bot id plus a second 26-character Crockford
  ULID, the id of the **queued comment** (minted once, reused by a retry; in the shipped review flow
  it is the persisted `review_comments.comment_id`);
- `<postel-b-<BOT_ULID>>` remains valid and is still exactly what `bot_marker(bot_id)` returns, byte
  for byte: existing bodies, parsers, renderers, fixtures and the frozen §2 examples are unchanged;
- mention markers are unchanged (`<postel-m-<BOT_ULID>>`); the suffix exists on bot markers only,
  and a suffixed mention is inert marker-shaped text;
- both ids are ULIDs, so the tag name is still letters/digits/hyphens and GitHub still strips it.

Readers keep only `bot_id` for identity and rendering. The attempt id is write-path evidence for the
idempotency lookup (prefix **and** author, §4), never a displayed value. The reason for the
amendment is the bug: the frozen token identifies a Bot, and an idempotency key must identify an
attempt.

## 3. Serialization rules

- The composer serializes a `@Bot` chip into **visible plain text + the marker tag** (e.g.
  `Reviewer<postel-m-…>`). GitHub readers see the plain name; our renderer shows an `@` chip. The
  visible name is a snapshot; the marker id resolves renames and deletions.
- A Bot-authored body starts with exactly one bot marker (optionally carrying the §2.1 attempt id);
  a body without it is a user message.
- Bot names are never `@`-prefixed in the raw body (that would render a real mention on GitHub).
- Markers must not appear inside code spans or fenced code blocks: GitHub shows those literally.
- One marker per mention; no nested angle brackets; lowercase tag names.

## 4. Parsing and rendering pipeline

1. Fetch the **raw** body from the platform API (never the platform-rendered HTML).
2. Skip fenced code blocks and inline code while scanning.
3. Match `<(postel-[bm])-([0-9A-HJKMNP-TV-Z]{26})>`; decode and validate the ULID.
4. Resolve the Bot **in the local store and the current scope** (repo/space); anything unresolved
   becomes an `unresolved` node instead of an error.
5. Replace each marker with a private sentinel, render Markdown, sanitize, then substitute sanitized
   chips (Bot message header, `@Name` chip) at the sentinels.
6. Write nothing back to the remote.

**Trust boundary:** markers are parsed only in bodies of comments/PRs that our integration created
and recorded (comment id + thread). README, issue descriptions and arbitrary pasted Markdown are
untrusted: their `<postel-…>` tags are dropped like any unknown tag. A marker is an identity claim,
not proof; the comment id record is the proof.

## 5. Deleted Bots

Deleting a Bot must not break history: remote comments keep their markers, and those bodies may be
read years later, after a reinstall, or after the Bot is gone.

### 5.1 Principles

1. **History is immutable.** Never rewrite or delete remote comments to clean markers.
2. **Identity survives deletion.** Soft-delete the Bot row (`deleted_at`); keep its name, colour and
   avatar set so history renders as the Bot it was. Roster, dispatch, mentions and pickers exclude
   it.
3. **Degrade, never crash.** An unresolved marker (id unknown locally, wrong scope, or purged) must
   not drop the message text. Render a neutral chip and keep the body.
4. **No id reuse.** Re-creating a Bot with the same name mints a new ULID; old markers stay old and
   never silently point at the new Bot.
5. **No new work.** Deletion stops in-flight runs, releases worktrees, and closes open
   workstreams/submissions as abandoned. Audit records the deletion.

### 5.2 Rendering states

| State | Condition | Rendering |
|---|---|---|
| `active` | Bot exists and is not deleted | normal avatar/name/colour; mention chip clickable |
| `deleted` | soft-deleted Bot row still present | greyed avatar, name + `已删除` label; message text unchanged; mention chip non-actionable with a title explaining it was deleted |
| `unresolved` | marker id unknown, out of scope, or purged | the visible plain name is kept, with a neutral `未知 Bot` tooltip; body text preserved; no guessing of a name |

The remote view is unchanged in every state: GitHub still shows only the plain body, because the
markers are stripped there.

### 5.3 Lifecycle

- **Delete** (user action): set `deleted_at`, cancel the active run (interrupt), mark the Bot's open
  workstreams/submissions `abandoned`, release its workspace checkout, remove it from roster and
  pickers, leave every comment untouched. A Bot page link still resolves to a read-only tombstone.
- **In-flight comment post**: if the Bot is deleted before the platform call, the post is cancelled;
  no marker is written. If it already posted, the tombstone rule applies.
- **Mentions of a deleted Bot**: resolved to the tombstone chip; they do not re-create or undead the
  Bot and cannot dispatch work.
- **Purge** (hard delete, separate explicit action): allowed only after a local reference scan. If
  tombstones are purged, historical markers become `unresolved`; the scanner reports how many
  remote comments would be affected before the user confirms. Purging never touches remote content.
- **Re-create**: a new Bot is a new identity; nothing links it to the old markers.

### 5.4 Data and API notes

- `bots` gains `deleted_at` (and optionally `deleted_reason`); all list/roster/dispatch queries
  filter it. Lookups used by the renderer intentionally include deleted rows.
- The renderer needs one batch resolution per page (`bot identity by ids`) to avoid N+1.
- Audit events: `bot.deleted`, `bot.marker.unresolved` (throttled, aggregated per page load),
  `submission.abandoned`.
- Doctor: report orphan markers (unresolved ids) and tombstoned Bots with open work as warnings.

## 6. Tests

- Serializer: a mention produces exactly `<postel-m-<ULID>>` and the body contains no `@` next to a
  Bot name; a bot body starts with exactly one `<postel-b-<ULID>>`. With an attempt id the same
  serializer emits `<postel-b-<ULID>-<ATTEMPT_ULID>>` and the body parses back to that id (V08).
- Parser: markers inside fenced code and inline code are ignored; malformed/uppercase ids are
  ignored; unknown tags behave like plain Markdown; a suffixed **mention** is inert, while a
  suffixed **bot** marker yields the same bot id plus its attempt id (V08).
- Trust: a marker in a README or a comment not created by the integration is dropped.
- Deleted: soft-deleted Bot renders the tombstone state; purged/unknown id renders `unresolved`
  with the text intact; mention chip cannot dispatch.
- No-op remote test: a composed body with a mention, rendered through the GitHub Markdown API, must
  contain no user-mention link and no visible marker (recorded fixtures; not a live CI dependency).
- Lifecycle: deletion interrupts the run, releases the checkout, abandons submissions, and leaves
  remote comments byte-identical.

## 7. Non-goals

- Hiding markers from raw views, diffs, search or the API — Markdown comments and tags are not a
  secrecy mechanism.
- Per-platform marker dialects beyond one adapter seam (the parser takes a platform capability:
  "unknown tags are stripped" vs other behaviour).
- Editing or deleting remote history on Bot deletion.
- Rendering Bot identity for untrusted third-party content.
