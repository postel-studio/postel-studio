# U22 · 导入智能体 — a local directory is the import source

- **Milestone** M5 · **Slice** U22 (issue [#145](https://github.com/postel-studio/postel-studio/issues/145))
- **Depends on** U01b (the `+` menu and its dialog language), D04/D04a (global Bot identity +
  `BotStore.create`), `native_dialog.DirectoryPicker` (U15)
- **Timeline**: tree `tree-bc46d358dd66ab7b`, task `w3-u22`
- **User path**: the user opens `+` → **导入智能体**, picks (or pastes) a folder that holds an
  existing agent's `charter.md`, sees exactly what will be created — file, name, collision suffix,
  size, preview, and the fixed worker/L1 policy — then presses 导入. The Bot appears in the rail
  with that charter, and a second import of the same folder produces `name-2` instead of an error
  or a silent overwrite.
- **Ruling honoured**: [U01b](U01b-shell-motion.md) Q12 / checklist `U01b-S18` left the entry
  `disabled` with an `M5` tag because **no importer, no silent no-op** existed. This slice builds
  the importer and removes both the `aria-disabled` state and the tag.

## 1. Scope

In scope:

1. A **real import source** — one local directory holding a `charter.md` (fallback `AGENTS.md`) in
   the exact format this product already writes.
2. A **preflight frame** (`bot.import.inspect`) that answers what would happen, and a **write
   frame** (`bot.import`) that creates the Bot + charter, all-or-nothing.
3. A **centered dialog** in the existing U01b language: source field (with the system folder
   chooser already used by the add-repo dialog), detected file, the name that will be used (and
   why it differs), charter size, a short preview, the fixed role/permission policy, one readable
   refusal line, and 取消 / 导入.
4. An **enabled menu entry** that opens that dialog; the `M5` tag is gone.
5. Tests: the importer's pure part, the two frames over a real state root, and one cheap browser
   check that the entry is enabled and the dialog opens.

Out of scope, deliberately:

| Not here | Why |
|---|---|
| Importing another product's config file (`~/.claude/agents/*.md`, `config.toml`, …) | **Rejected alternative.** Those formats have no spec in this repository and no stable schema here; guessing three key names from another tool would create a Bot whose identity we cannot explain or migrate. Revisit only when an import format has its own frozen spec. |
| Inferring `manager` / permission level from prose | **No.** The first heading, a "role:" line, or a permission sentence is untrusted prose; a file that says `# manager` must not silently get L2+. The importer always creates `worker` / `L1` and the dialog says so. |
| Importing a zip/URL/git repository | Not a local directory; the size/security story is different. |
| Rewriting the source, or importing its memory/sessions | The source is read-only input; only the charter text is copied. |

## 2. Decisions

### D1 · The source is a **directory**, not a config file

The product's identity fact is `charter.md` inside the Bot's memory directory
(`storage.paths.bot_memory_dir_for_id`), written in the format `CHARTER_TEMPLATE` produces
(`# <name>` + the five headed sections). The honest import unit is therefore **the folder the
agent already is**: `<dir>/charter.md` (fallback `<dir>/AGENTS.md`, the same fallback the repo
context reader already understands).

Chosen:

- `<dir>/charter.md` is preferred; `<dir>/AGENTS.md` is accepted only when `charter.md` is absent.
  Both missing → `INVALID_PARAMS` with a readable line (07 §1.3 has no `NOT_FOUND`; the whole request is unusable).
- The user picks the directory with the existing `native_dialog.DirectoryPicker` through the
  existing `repo.pick` frame — the import dialog does **not** add a second chooser. On a machine
  without a picker (headless Linux) the frame answers `NOT_SUPPORTED` with the reason, and the
  dialog's text field is the same validation path. The field is never a dead click.

Rejected: a single file chosen from a file picker. It loses the directory name that seeds the Bot
name, and the product has no "charter file anywhere" concept; a directory is the unit the user
actually has.

### D2 · Name derivation and collisions — decided **before** anything is created

- Base name = the directory's basename, `NFKC`-normalised and lowercased, with every run of
  characters outside `[a-z0-9]` collapsed to one `-`, leading/trailing `-` stripped, then cut to
  32 characters and trailing `-` stripped again. A leading digit gets the prefix `bot-` because
  `domain.models.BOT_NAME_RE` (the single name rule: `^[a-z][a-z0-9-]{0,31}$`) requires a letter.
  A name that collapses to nothing (e.g. a CJK-only folder name) is **refused** — no invented
  transliteration, no silent `agent-1`.
- Collision: compare case-insensitively against **every** row in `bots`, including tombstones
  (`BotStore.list_global(include_deleted=True)`), because deleted Bots keep their names
  ([doc 14](../14-agent-comment-markers.md) §5.1). Free → the base; taken → `-2`, `-3`, … with
  the base truncated so the whole name still fits 32 characters.
- `inspect` shows the final name **and** whether a suffix was applied. `import` recomputes the
  name at write time under the same rule; if a race changed it, the response carries the name that
  was actually used (the page toasts that name, not the previewed one).

### D3 · The size cap: 256 KiB, refused — never truncated

`MAX_CHARTER_BYTES = 256 * 1024`. `stat` is checked first, then at most cap+1 bytes are read; a
larger file is `INVALID_PARAMS` with the cap in the message. The cap exists because a charter is
injected into every run's system prompt (`runs.py::_system_prompt`): silently truncating it would
make the Bot believe its own identity ends mid-sentence. Non-UTF-8 and empty/whitespace-only files
are also refused with their own readable lines, not coerced.

### D4 · What is created, and in which order (all-or-nothing)

Always `role=worker`, `permission=L1` (the `BOT_ROLE_DEFAULT` / worker preset), and the charter
text written verbatim into the new Bot's memory directory. `defaultApprovalMode` is inherited from
the app settings — the same value `bot.create` uses — and is the only profile write after the row
exists (a profile default, not identity or content).

Write order, chosen so a failure cannot leave a half-imported Bot:

1. Resolve the source and the final name (**no writes**; every refusal happens here).
2. Mint `bot_<ULID>` (`domain.state.new_bot_id`) and create the memory space
   (`storage.paths.ensure_memory_space_for_id`) — this writes the template charter + two dirs.
3. `atomic_write` the imported charter over the template (same atomic writer as the rest of the
   product). If it fails: remove the directory tree created in step 2 and fail.
4. Insert the Bot row **last** (`BotStore.insert`, `role="worker"`). If it fails (a name race →
   `ALREADY_EXISTS`): remove the directory tree from step 2 and fail — **no row, no directory**.
5. Apply `defaultApprovalMode` (profile write). The Bot is already complete (identity + charter);
   a failure here cannot manufacture a half-imported Bot, and the payload reports the stored value.

Rejected: `BotsService.create` first, then write the charter. That path mints the id itself, so the
charter would have to be written *after* the row exists; the public `BotStore` has no hard delete
(only tombstones, which keep the name), so a post-row failure would leave a tombstone occupying
the name and block the honest `name-2` retry. Minting the id first is what makes "row last" true.

### D5 · The frames and their payloads

Added to [`07` §4.14.1](../07-api-contract.md):

| Method | Params | Returns |
|---|---|---|
| `bot.import.inspect` | `path` | `{path, file, name, nameBase, collision, charterBytes, preview, permission, role, maxCharterBytes}` |
| `bot.import` | `path` | `bot` (v10, exactly the `bot.create` payload) |

Both validate the params at the protocol edge (`require_text` + length cap). `inspect` is a read.
`import` is an administrative write and passes the same `require_manager(actor)` gate as
`bot.create`. Error codes are the registered ones: missing/not-a-directory/too-large/not-UTF-8/
empty/unsanitizable name → `INVALID_PARAMS`; no `charter.md` + no `AGENTS.md` → `INVALID_PARAMS`; a name
race → `ALREADY_EXISTS`; an unexpected write failure → `INTERNAL`. No new code is invented.

### D6 · The dialog and the entry

- The menu item keeps its slot, glyph and copy (`⇩` / 导入智能体), loses `disabled` /
  `aria-disabled` / `title="导入智能体属于 M5"` and the `M5` span.
- The dialog reuses the U01b centered-modal language and the `settings.py` add-repo pattern
  (`.modal` / `.modal-mask` / `.nb-panel`, `✕` + mask + Escape, focus to the first field).
- The dialog does nothing on open: no path, no frame, no write. A path change runs
  `bot.import.inspect` after a 250 ms debounce; the last answer wins (`seq` token), so a stale
  answer can never describe the current path.
- The preview is plain text in a `<pre>` (`textContent` only) — a charter is user data.
- 导入 is enabled only while a successful preview is on screen; it calls `bot.import` once
  (single-flight), then closes, reloads the rail roster, selects the new Bot, and toasts the name
  that was actually used.
- Headless fallback: the path field is always editable; 浏览… calls `repo.pick` and shows its
  `NOT_SUPPORTED` sentence inline instead of failing silently.

## 3. Acceptance → evidence

| Acceptance | Evidence |
|---|---|
| Name derivation/sanitising/truncation, collision suffixes, case-insensitivity, tombstones | `tests/test_u22_import_agent.py` (pure) |
| File detection (`charter.md` over `AGENTS.md`), size cap, UTF-8 refusal, preview cap | `tests/test_u22_import_agent.py` (pure) |
| Frame creates a Bot whose charter equals the file, worker/L1, memory path | `tests/test_u22_import_agent.py` (frame) |
| Four bad inputs create nothing (`INVALID_PARAMS`: missing dir, no charter, oversize, non-UTF-8, unsanitizable) | `tests/test_u22_import_agent.py` (frame) |
| Second import → `name-2`; third → `name-3` | `tests/test_u22_import_agent.py` (frame) |
| A failed charter write leaves no Bot row and no memory directory | `tests/test_u22_import_agent.py` (rollback, real temp state root) |
| Both methods routed, documented, and covered by the conformance registry | `tests/test_protocol_conformance.py`, `tests/protocol_cases.py`, `07 §4.14.1` |
| Menu entry enabled, no `M5`, click opens `#import-modal`; preview + import from the page | `tools/acceptance/u01b_shell.mjs` (`U01b-S18`, `U22-S01`) |
| Checklist rows say the truth | `docs/design/22-ui-parity-checklist.md` `U01b-S18`, Q12 |

## 4. Open questions

- The source format's **owner** is this spec. If import from other products becomes a feature, it
  needs its own frozen format spec first; the directory/charter reader here is not extended by
  guessing.
- `AGENTS.md` as a fallback is the same fallback `memory/inject` uses for repo context; if that
  reader ever narrows or widens, this importer must be changed in the same slice (a single
  fallback table would be the fix, not a second copy).