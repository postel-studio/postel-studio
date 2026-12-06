# U10 · Closing sweep — wire the read frames, rule S21/S23, close U02-S08/U07-S19

- **Milestone** M4 · **Slice** U10 (closing pass before the final parity gate) · **Depends on**
  D07 (`repo.file` / `repo.stats` / `remote.issue.list` / `task.list`), U05 (submission page),
  U06 (inbox), U08 (marker model), V07 (worktree wiring) — all merged on `main` at `d90a87401`.
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-58`
- **Baseline**: the frozen prototype (`docs/design/prototype/postel-studio-proto-v3.html`) and
  §9/§6/§7 of [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md).
- **User path**: open a repo → **Code** now shows per-file last touches from a bounded walk and a
  single-file view; **Issues** reads the adapter and separates "read failed" from "nothing here"
  from "this adapter does not expose issues"; **Actions** lists the repository's real task runs
  (no fixture rows); **Insights → Forks** names the missing adapter operation instead of claiming
  "not forked"; the rail collapses and stays collapsed, and a disconnected kernel shows a
  reconnect control on the rail; the settings dialog's **appearance** is server-persisted; the
  chat renders the diff card again after a reload.

## 1. Scope

In scope: the ten rows this slice closes or rules (below), the Q02 **G2** href-sink fix (the file
is already open in this slice), and the additive `bot.create {folderId}`.

Not in scope: `U05-S20` (the chat-side `approval.requested` producer; U05's row, owner U05),
`U08-S10` (`n/a`, ruled), the twelve `U09-*` gate-mechanics rows (the final parity gate), and a
general URL policy for the page (see §6).

## 2. Row → change → proof

| Row | Change in this slice | Proof artefact | Final status |
|---|---|---|---|
| **U01a-S05** | per-folder `+` opens U01b's new-Bot dialog with a pending `folderId`; `bot.create` accepts `folderId` (global path already did; the repo-scoped path now does too) and the rail re-reads the roster, so `.fcnt` changes without a page reload. Cross-folder move still goes through `bot.update {folderId}` (U01b-S02). *Text amended:* "移出分组" → "跨分组移动（拖到「未分组」没有帧，U01b 如实还原）". | `run:u10_sweep.mjs#U01a-S05` | done |
| **U01a-S21** | rail gets `.rail-offline` row: reason (`内核不可达：…` / `连接断了：…`) + a **重连** button that calls the shipped reconnect path; the three sections stay `data-state="disconnected"` and their rows stay cleared. *Text amended* to the shipped semantics: clear on disconnect (stale data is the S18 lesson) **and** an explicit reconnect control with the reason. | `dom:u10_sweep.mjs#U01a-S21` | done |
| **U01a-S23** | `--rail-min: 64px` + `body.shell.collapsed` grid (`grid-template-columns: var(--rail-min) …`), rail toggle `.rail-toggle` at the rail's right edge (prototype `P:54/62/84–94`), caret rotates `var(--tr)`, state persisted in `localStorage["postel.rail.collapsed"]` (the same place folder-collapse lives: no server key exists for it). *Text amended* from "implement or delete, Q2 undecided" to "implemented; persisted". | `dom:u10_sweep.mjs#U01a-S23` | done |
| **U02-S08** | chat reload now replays `thread.events` (D04b) into the same renderer: tool cards are rebuilt by `(runId, callId)` and inserted in event-time order, and a `git.diff` `output` draws the `.rkb-diff` card with the real patch text. No patch text → no card (unchanged). | `dom:u02_chat.mjs#U02-S08` | done |
| **U04-S16** | files table gains the two last-commit columns from `repo.stats.lastTouched` (files) / the newest descendant (directories); `window.truncated` and `lastTouchedTruncated` are surfaced as explicit rows. *Text amended:* the middle column is `Last commit` (author + 8-hex sha) because the frame has no commit subject; the date column is `150px`. | `dom:u10_sweep.mjs#U04-S16` | done |
| **U04-S24** | Issues page states: `loading` / `ready` (rows from `remote.issue.list`) / `empty` (the remote answered: prototype `No issues found` copy) / `error` (mapped message + retry) / `unsupported` (local adapter: "这个适配器没有 issues"). Copy **and** `data-state` distinguish "read failed" from "nothing here". | `dom:u10_sweep.mjs#U04-S24` | done |
| **U04-S25** | real rows from `remote.issue.list` with `state` filter + `nextCursor` paging ("加载更多"); the tab pill is written only when the whole list is on screen (`nextCursor:null`), otherwise omitted (a page length is not a total). | `dom:u10_sweep.mjs#U04-S25`; `test:tests/test_u04_repo_views.py#test_issues_page_reads_the_server_frame` | done |
| **U04-S31** | verified reachable after U05: a real submission row on the PR tab opens `#pg-submission` (`u05Open`), and `#sub-back` returns to the PR tab; candidate rows remain honest (a candidate is not a submission round). | `dom:u10_sweep.mjs#U04-S31` | done |
| **U04-S35** | Actions run rows from `task.list {repoId}`: status icon + label (`Success`/`Failure`/`Queued`, plus `Cancelled`/`Interrupted` for the honest states the prototype never drew), title = **task prompt first line** (ruled: `tasks` has no commit subject, inventing one would be fabrication), meta `#<taskId8> · baseRef · bot avatar+name · relative time · duration`, `nextCursor` → 「加载更多」; counts are page counts and say so when more pages exist. *Text amended:* title is the prompt line, not `build · <subject>`; left filter box is `All runs` (no workflow names exist). | `dom:u10_sweep.mjs#U04-S35` | done |
| **U04-S44** | forks subpage now says "这个适配器不暴露 fork 列表" and names the owner (**G01 冻结的 `RemoteAdapter` 没有 `listForks`；M4 之后的适配器接口扩展**). The prototype's `该仓库还没有被 fork。` is **not** rendered: it asserts something no frame can prove. Code frequency / network / usage / perf keep the reference copy. | `dom:u10_sweep.mjs#U04-S44` | **todo + gap** (ruled deviation) |
| **U07-S19** | **row split**: appearance/theme → `settings.theme` (server-side, `settings.set {theme}`, reload returns it) is **done**; density / language / timezone / chat prefs are explicitly **M5** (Q13's ruling: no server key, controls stay disabled with the M5 tag). | `run:u07_settings.mjs#U07-S19` | done |

Also closed without a row of its own (behaviour the rows above imply):

- `U04-S21/S38/S39` were already `done` but rendered "frame missing" copy; the placeholder copy is
  deleted: Languages come from `repo.stats.languages` (bar + legend), and a GitHub binding renders
  "语言与提交统计需要本地 checkout" honestly (D07 D2: `repo.stats` is local-git only and answers
  `NOT_SUPPORTED` for GitHub). `SECURITY.md` and the `Security policy` quality row come from
  `repo.file` (`present` → ✓, absent → —), with the other three quality rows kept as honest
  "this adapter does not expose it" (G01 froze 15 operations; no vulnerability-alert read exists).
- `U04-S43/S45` keep their status; the numbers now come from `repo.stats` instead of a
  `repo.commits` page walk (one bounded read, same honesty).
- G2 below.

## 3. Decisions

### D1 · Issues: five states, one sentence each
`data-state` on `#pg-issues` is one of `loading | ready | empty | error | unsupported`:

- `ready` — rows from `remote.issue.list` (number, title, state label, labels, author);
- `empty` — the remote answered `{issues:[], nextCursor:null}` for a **GitHub** binding: the
  prototype copy `No issues found` / `这个仓库还没有 Issues。` is now a *result* (Q16);
- `unsupported` — the binding is local: "这个适配器没有 issues"（本地绑定只有 git）; the adapter's
  honest empty page is still read, but the page must not turn it into "no issues" (ruling A1);
- `error` — the frame failed: `读取失败：<mapped code>` + a retry button; the two cases are
  distinguishable in copy **and** in `data-state` (the row's own bar);
- `loading` — skeleton.

The tab count is written only when the last page is on screen (`nextCursor === null`); a partial
list must not masquerade as a total.

### D2 · Actions: a run is a task
`task.list {repoId, limit}` is the only source. Row: status icon (ok/fail/wait/mut), title =
prompt's first line, meta = `#<first 8 of taskId> · <baseRef> · <bot avatar + name> · <relative
createdAt> · <durationMs as 1.2s/2m>`, right label = `Success/Failure/Queued/Cancelled/
Interrupted`. No `build · <subject>`: `tasks` carries no commit subject and deriving one from a
candidate would be a fabrication (lead ruling). Counts are page counts; when `nextCursor` exists
the total reads `N+` and the meta row says more pages exist.

### D3 · Code: last touch is a bounded fact
`repo.stats.lastTouched` maps file paths to `{sha, author, at}` from the **bounded** walk
(`window.commits`, cap 200). A directory's last touch is the newest descendant (derived, not
guessed). A path absent from the map renders `—` **with** the window note on screen
(`window.truncated` / `lastTouchedTruncated`), never as "no commits". The middle column is
`Last commit` = `author · sha8` because the frame has no subject (deviation from the prototype's
`Last commit message`); the date column is `150px` and right-aligned.

### D4 · Single-file view
A file row calls `repo.file {repoId, ref, path}` and opens a viewer inside the Code page
(`#code-file`, `data-source="repo.file"`, `data-state` ∈ idle/loading/ready/empty/error): header
(path, size, ref), `<pre>` body (textContent only), binary → "二进制文件（N bytes），内核不返回
文本"; `truncated:true` → the 1 MiB cap note; `#code-file-back` returns to the tree. Directory
rows still navigate (no frame).

### D5 · Rail disconnect and rail collapse
- Disconnect: rows clear (S18's lesson) **and** `.rail-offline` states the reason with a
  `#rail-offline-retry` button; sections stay `disconnected`, never `empty`.
- Collapse: `--rail-min:64px`, `body.shell.collapsed` grid, `.rail-toggle` (right edge, caret
  rotates `var(--tr)`); top icons stack vertically to fit 64px, labels/names/counts hide, footer
  centers. Persisted in `localStorage["postel.rail.collapsed"]` — the same place folder collapse
  lives because no server appearance key for it exists (`settings.theme` is the only one).

### D6 · Settings appearance is server-side
`settings.get` returns `theme` (`system|light|dark|null`). The dialog reads it on load, applies
it, and `settings.set {theme}` writes it; `null` means "never chose" and keeps the local default.
Density/language/timezone/chat prefs stay M5 (Q13) in M4: no key, controls disabled with the M5 tag.
**M5 finished them** in [`U07s19-settings-keys.md`](U07s19-settings-keys.md) — four new keys, two
real chat switches, the other two still M5 with the owner named.

### D7 · Chat replay (U02-S08)
`thread.events` is paged (≤ 100 × 3 pages) on first history load; each entry's `frame` is
dispatched through the same handlers as a live event, at event-time position (messages carry
`data-at`). `git.diff` `tool.done` entries carry `output` (D04b) → `.rkb-diff`. Nothing is
synthesized: an event without `output` draws no card.

### D8 · Forks is a ruled deviation (U04-S44)
No `listForks` in the frozen `RemoteAdapter`; the subpage names the owner of the addition
(post-M4 adapter interface) and the row stays `todo` with the `gap` flag. Rendering "not forked"
would be a claim no frame supports.

## 4. Q02 G2 — the About href sink (fixed here; owner U02's file, Q02's finding)

`u04RenderAbout` assigned `link.href = repo.originUrl` verbatim. `originUrl` is
`git config remote.origin.url` — user data, and Q02 measured that a `javascript:` origin crosses
the frame verbatim (`test_g2_…`). The page has no CSP, so the link executed in the kernel origin.

**Fix at the sink, not at the frame boundary.** The frame keeps shipping the git fact verbatim
(it is a fact, and `repo.get` has other consumers); the page assigns `href` only when
`u04SafeOriginHref(origin)` returns a URL for an allowlist — `http://` (loopback hosts only),
`https://`, `ssh://`, `git@host:path` — and otherwise renders the origin as inert text with the
reason in `title`. Why the sink: (a) the Q02 finding is a DOM sink and Q02's own recommendation
is this one-liner; (b) a protocol-level refusal would either break binding for legitimate but
unlisted schemes (`git://`, custom transports) or silently null a real git fact; (c) the
redactor stays a redactor (C05 D1). `file:`/`data:`/`vbscript:`/`javascript:` are never linkable
and a filesystem path renders as text (the only href a path could produce is `file:`, which is
refused). The other href sinks were audited: the served page's `href` assignments are the
constant `"#"` (inbox title link) and static markup `about:blank` / `#`; the characterising test
in `tests/test_q02_security_review.py` now asserts the sink set is exactly
`{ "#", u04SafeOriginHref(origin) }` and that a hostile origin is not linkable.

## 5. Acceptance → artefacts

| Artefact | What it proves |
|---|---|
| `tools/acceptance/u10_sweep.mjs` | real Chrome + real kernel + real repo: Issues (local gap + GitHub-read error), Actions rows/paging, Code last touch + window note + single-file view (text/binary/truncated), forks copy, rail reconnect, rail collapse + persistence, About href for hostile/https/ssh/local origins, PR row → submission → back |
| `tools/acceptance/u04_repo.mjs` | the old rows still hold (its "no frame" checks are updated to the new real behaviour) |
| `tools/acceptance/u02_chat.mjs` | diff card after **reload** (events replay) |
| `tools/acceptance/u07_settings.mjs` | theme survives a reload **through the server** (`settings.get.theme`) |
| `tests/test_u04_repo_views.py` | frame contracts for the four reads + the sink contract + `u10` text contracts |
| `tests/test_u01c_rail.py` / `test_rail_shell.py` | collapse token/toggle/persistence, offline row |
| `tests/test_u02_chat_surfaces.py` | replay dispatch contract |
| `tests/test_q02_security_review.py` | G2 inverted: hostile origin never becomes an href |
| `tests/test_bot_create.py` | additive `folderId` (valid → stored; unknown → `INVALID_PARAMS`) |
| `tests/test_reverse_checks.py` (U10 section, appended) | issues/actions come from the server; rail collapse persists; G2 guard |
| screenshots | `docs/design/shots/u10/` (Issues gap, Actions runs, Code last-touch, file view, forks, collapsed rail, offline rail) |

### 5.1 Observed on the final tree (`feat/u10-closing-sweep`)

| Artefact | Result |
|---|---|
| `tools/acceptance/u10_sweep.mjs` | **33/33 CHECK**, 13 screenshots in `docs/design/shots/u10/` |
| `tools/acceptance/u04_repo.mjs` | 58/58 CHECK (its "no frame" assertions were updated to the real behaviour) |
| `tools/acceptance/u02_chat.mjs` | 56/56 CHECK — `U02-S08` passes **after reload** with the real patch |
| `tools/acceptance/u07_settings.mjs` | 33/33 CHECK — theme survives a reload through `settings.json` |
| `tests/test_u10_closing_sweep.py` | 10 passed (text contracts + `repo.stats`/`repo.file` real frames) |
| `tests/test_reverse_checks.py` (U10 section) | 5 injected defects, each turns its target red |
| `tests/test_q02_security_review.py::test_g2_…` | inverted: the hostile origin never reaches `href` |
| `node tools/acceptance/u00_coverage.mjs` | 8/8 checks; 260 rows / 244 done / 14 todo |

Drive-by fixes recorded rather than hidden:

- `U02-S28` (the group composer's placeholder) was **already red on `main`**: `refreshTombstone`
  re-wrote the `{name}` placeholder from the (absent) Bot even for a group surface, so the group
  chat always read `给 这个会话 发消息`. The browser script is not in CI, which is why nobody saw
  it. U10 guards that write with `surface.kind === "bot"` (pitfall T107) and the U02 run is green.
- `tools/acceptance/u04_seed.py` grew the U10 fixtures (origins, a 205-commit repo, 12 tasks, two
  folders, one real submission). `u04_repo.mjs`'s seeded expectations were updated accordingly
  (PR counts 2/1/1, Security policy ✓, last-touch columns).

## 6. Non-goals, recorded so they are not re-opened

- A general URL policy for every link on the page: only the one data-driven sink Q02 measured is
  fixed; the others are constants (asserted).
- A GitHub fake in the browser acceptance: the kernel's GitHub factory is not injectable through
  the CLI, so the "remote has issues" *rendering* is proven by the frame contract (D07's loopback
  fake) + the page text contract, and the browser proves both honest states it can reach (local
  gap, GitHub read refusal). Recorded as a proof limitation, not hidden.
- `U05-S20` (chat approval card's `查看提交` needs a chat-side submission producer) and the
  `U09-*` gate rows.
