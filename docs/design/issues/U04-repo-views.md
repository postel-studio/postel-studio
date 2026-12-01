# U04 · Repo views — chrome, Code, Pull requests, Issues, Actions, Projects, Security, Insights

- **Milestone** M4 · **Slice** U04 (doc 15 §4 E6) · **Depends on** U01a (rail shell, merged),
  U01b (shell motion, merged), U02 (chat surfaces, merged), U07 (settings, merged), V01
  (repo service), G02/G04/G06 (adapters), D04 (RPC core) — all merged at `48471f377`.
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-38`
- **User path**: pick a repo row in the rail → the repo view opens on **Bots** (U02). The chrome
  shows the breadcrumb and the eight-tab UnderlineNav. **Code** lists the real tree at a real ref,
  renders the README, and puts the commit statline and About facts beside it. **Pull requests**
  lists this repo's real local submissions (`candidate.list`) with state filters and a live count.
  **Issues / Actions / Projects** are honest: the kernel has no frame for them, so the page says so
  instead of inventing rows. **Security and quality** shows the repo-scoped permission audit
  (redacted) plus the quality rows whose source does not exist, marked as unknown. **Insights**
  computes its numbers from the real commit log (Pulse, Contributors, 52-week Commits) and shows the
  reference empty copy for every subpage whose data source is missing.
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` `#repo-view` (`P:1287–1844`).
  Every class, metric and copy string below is copied from it; §9 of
  [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) is the gate (rows `U04-S01…S47`).
- **Rulings honoured**: **Q15** (Actions shows real runs — the prototype's three sample rows are
  mock and do **not** ship), **Q16** (Issues is a data page, not a static reference page — it lists
  issues when the frame exists), **Q17** (Insights: real where data exists, honest empty otherwise;
  the `Math.sin` bars are deleted), **Q20** (`data-source` on every data-bearing element).

## 1. Scope, and what this slice deliberately does not do

In scope (47 checklist rows):

1. **Chrome** (§2 D1/D2): `.gtop` (24×24 tile, `owner / repo` breadcrumb, right-aligned search),
   the 8-tab UnderlineNav with **Bots first**, and real counts injected only where a source exists.
2. **Code** (§2 D3): ref picker from `repo.branches`, recursive tree from `repo.tree` with
   directories-first ordering and an explicit truncation row, directory navigation, a safe Markdown
   renderer for `repo.readme` (built from DOM nodes; the page keeps `innerHTML` at zero), the
   commit statline from `repo.commits`, and the About sidebar derived from `repo.get`.
3. **Pull requests** (§2 D4): real local submissions from `candidate.list` — state label, branch,
   bot, target, diff stat — with 待审 / 要求修改 / 已完成 counts, a Bot filter and a real policy line
   from `repo.get`.
4. **Issues / Actions / Projects** (§2 D5): headings, disabled write actions **with the reason on
   screen**, and empty states that say "no frame" rather than "no data" where the kernel cannot read.
5. **Security and quality** (§2 D6): repo-scoped `audit.list` (joined through `bot.list`) with path
   and credential redaction, the four quality rows as unknown, and the two boxes that need frames
   the kernel does not have labelled as such.
6. **Insights** (§2 D7): 11 subpages; Pulse / Contributors / Commits are computed from
   `repo.commits`; the rest use the reference copy or an honest "no frame" line.
7. **States** (§2 D8): per-page skeleton, error block with retry, a disconnected banner that keeps
   the last render, and request tokens so a tab switch during a load cannot paint stale data.
8. **Contract** (§2 D9): every data-bearing element carries `data-source`; elements with an empty
   state also carry `data-empty`; a browser check fails when a page has data elements without one.

Not in scope:

| Not here | Why, and where it lands |
|---|---|
| Submission detail page (rounds, comments, decision, integrate) | U05. Rows stay list rows; a click explains that the page is U05 (no silent dead row). |
| Inbox tab / dispatch | U06. `candidate.list` is read here only as "this repo's submissions". |
| Issue reading, per-repo task/run listing, `repo.stats` (languages / releases / packages), `repo.file`, fork/advisory/dependency reads, remote-scoped audit | **Frames missing** (D04b reply, 2026-11-30: all out of scope). §5 records each one; the UI says so instead of faking it. |
| Deep links to a repo (`/r/<id>/code`) | No router exists; `?page=<tab>` is honoured once a repo is selected (prototype `P:2421–2434`). |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · One chrome, one tab bar, eight pages
The repo view keeps the shipped `#view-repo[data-tab]` switch (U01a) and gains `.gtop` above it.
A tab is `<button class="repo-tab" role="tab" data-tab=… aria-selected>`; the pane is
`<div class="repo-page" id="pg-<tab>" role="tabpanel">`. Exactly one tab carries `.on` and
`aria-selected="true"`; the page is shown by the existing attribute selector, never by JS
`style.display` (T8). Counts are `<span class="cn">` **appended by JS** only when a source exists —
the static markup therefore keeps the eight verbatim labels that `tests/test_rail_shell.py` and
`tools/acceptance/u01a_shell.mjs` assert.

### D2 · Breadcrumb and tab counts are facts, not decoration
Breadcrumb: owner = `repo.remoteOwner` when the binding is GitHub, else `local`; repo name =
`remoteName` when GitHub, else `repo.name`; the `.vis` pill is rendered only for a GitHub binding and
reads `GitHub`. The tab counts: **Pull requests** = candidates in `local_only`/`pushed`/`pr_open`;
**Security** = `DENY` audit rows for this repo's bots; **Issues** = issues returned by a read frame —
none exists, so the pill is omitted (never a fake `0`).

### D3 · README is rendered, not injected
The kernel returns raw Markdown (`Readme.text`). The page renders a safe subset — headings,
paragraphs, lists, fenced code, blockquotes, `**bold**`, `` `code` `` — by **building nodes** and
setting `textContent`; the page's `innerHTML` count stays 0 (`tests/test_bot_charter.py` pins it).
Links are rendered as text (an `href` from repository content is an egress we have not vetted).
**Deviation from doc 11 §8.2 D3:** the prototype assumed server-side sanitized HTML; no renderer
exists in the kernel, and shipping raw Markdown into `innerHTML` would be an injection. Recorded in
§4.

### D4 · Pull requests = submissions (candidates), never remote PRs
Rows come from `candidate.list {repoId}`; `reviewState` maps
`local_only|pushed|pr_open → 待审`, `rejected → 要求修改`, `approved → 已完成`. Rows are always
labelled local (`local · not pushed` pill on the page and a state label per row), and the tab count
is recomputed on `candidate.updated` — no reload. The GitHub `remote.pr.*` frames are **not** used
here: doc 11 §7.4 says this tab is submissions, and a local repo has no remote PR surface at all.

### D5 · "No frame" is a different sentence from "no data"
Every page whose source frame does not exist states the missing frame and the owner
(`D04b`/`M5`), and carries `data-source="（无：<frame> 未提供）"`. A page whose frame exists and
returned zero rows uses the reference copy (`No submissions yet`, `这个仓库还没有 Projects。`).
This is what keeps Q16/Q17 honest: the user can tell "there is nothing" from "we cannot see".

### D6 · Capability honesty on every write action
`repo.get` returns `capabilities` (local: `read`; GitHub: `read`, `comment`, `pull_request`).
Every write control on these pages is `disabled` **and** carries the reason in its `title` and in a
visible `.cap-note` line: `New issue` / `New pull request` / `Add file` / `Run workflow` /
`Report a vulnerability`. No control is disabled silently, and none claims success it did not have.
`review` is absent on GitHub on purpose (U31) — the note spells that out.

### D7 · Insights is computed, never drawn
`repo.commits` is paged (≤100 per page) up to a documented bound; every number on Pulse,
Contributors and Commits comes from those commit objects. A chart draws one bar per week from real
counts and `min-height:2px` for zero weeks; there is no `Math.sin` and no literal percentage
anywhere. Subpages without a source use the reference empty copy (code frequency, network, forks,
Actions usage/performance) or the "no frame" line (dependency graph, overview throughput).

### D8 · States
Each page root carries `data-state` ∈ `idle | loading | ready | empty | error`. `loading` shows a
skeleton (never an empty state), `error` shows the mapped Chinese message plus a retry button and
leaves the chrome intact, `disconnected` shows one banner above the pages while the last render is
kept (no white screen, tab bar stays usable). Every loader owns a request token; switching tabs or
repos invalidates in-flight responses.

### D9 · `data-source` / `data-empty`
Every data-bearing element declares where its number came from, using the frame names as written in
doc 07 §4.14 (`repo.tree`, `repo.readme`, `repo.commits`, `repo.get`, `candidate.list`,
`bot.list`, `audit.list`, `repo.branches`) or `（无：<frame> 未提供）`. Empty states also declare
`data-empty`. `tools/acceptance/u04_repo.mjs` fails the run when a page has a data element without
an annotation.

## 3. Acceptance → test mapping

`dom:` = `tools/acceptance/u04_repo.mjs` (real Chrome + real kernel; SKIPs when either is absent).
`test:` = `tests/test_u04_repo_views.py`. The row results are in §8.

| Row | Proof artefact | What the artefact actually asserts |
|---|---|---|
| U04-S01 | `dom:…mjs#U04-S01` | Opening a repo shows `#view-repo` only; exactly one `.repo-tab.on` |
| U04-S02 | `dom:…mjs#U04-S02` + `shot:u04/01-code.png` | `.gtop` tile 24×24, crumb 15px, no bottom border, search right-aligned |
| U04-S03 | `test:…#test_breadcrumb_classes_are_the_contract` | `.o` muted/400, `.r` fg/600, `.sep` muted, hover → link colour |
| U04-S04 | `dom:…mjs#U04-S04` | tab height 44, padding 0 10, gap 6, 13px, underline 2px on `.on` |
| U04-S05 | `dom:…mjs#U04-S05` | 8 verbatim labels in order; counts present only where a source exists |
| U04-S06 | `dom:…mjs#U04-S06` | `/` count follows `candidate.list`; a zero-row source shows `0` |
| U04-S07 | `dom:…mjs#U04-S07` | `animation-name` on the visible page is the `.16s` fade |
| U04-S08 | `dom:…mjs#U04-S08` | Arrow/Home/End move selection; `?page=code` opens Code without a click |
| U04-S09 | `dom:…mjs#U04-S09` | Code two columns → one column on collapse; other pages keep their grid |
| U04-S10 | `dom:…mjs#U04-S10` | A visible skeleton while `repo.tree` is in flight |
| U04-S11 | `dom:…mjs#U04-S11` | Failed read → error block + retry, breadcrumb and tabs intact |
| U04-S12 | `dom:…mjs#U04-S12` | Kernel killed mid-tab → banner visible, last content kept, tabs clickable |
| U04-S13 | `dom:…mjs#U04-S13` | Every data element on every page carries `data-source` |
| U04-S14 | `dom:…mjs#U04-S14` | Repo Bots composer sits on the viewport bottom (`#pg-bots` padding 0) |
| U04-S15 | `dom:…mjs#U04-S15` | Branch picker lists real branches; statline shows real message + 7-hex sha |
| U04-S16 | — | **Not done**: `TreeEntry` has no per-file last-commit field (§5). |
| U04-S17 | `dom:…mjs#U04-S17` | Real tree rows, dirs first, truncation row when `truncated:true` |
| U04-S18 | `dom:…mjs#U04-S18` | README block exists with prototype typography; rendered nodes, `innerHTML` 0 |
| U04-S19 | `dom:…mjs#U04-S19` | No README → block omitted with the honest line; >256 KiB → notice |
| U04-S20 | `test:…#test_about_sidebar_omits_blocks_without_a_frame` | About shows only derived facts; no invented languages/releases/packages |
| U04-S21 | `dom:…mjs#U04-S21` | `upstream 未配置` shown when the frame cannot prove an upstream |
| U04-S22 | `dom:…mjs#U04-S22` | A 120-char and a unicode path ellipsize and keep the row height |
| U04-S23 | `dom:…mjs#U04-S23` | Issues heading + disabled `New issue` with a visible reason |
| U04-S24 | `dom:…mjs#U04-S23` | **Not done**: the honest sentence is 「Issues 读不到」, not the prototype's 「这个仓库还没有 Issues。」 — the latter asserts something about a remote this kernel cannot read (§5). |
| U04-S25 | — | **Not done**: blocked on `remote.issue.list` (D04b out of scope). |
| U04-S26 | `dom:…mjs#U04-S26` | `.with-side` 240px + 1fr and the side-nav filters switch the list |
| U04-S27 | `dom:…mjs#U04-S27` | `Pull requests` + `local · not pushed` + disabled `New pull request` |
| U04-S28 | `dom:…mjs#U04-S28` | Policy line shows `repo.get.reviewPolicy` with `data-source` |
| U04-S29 | `dom:…mjs#U04-S29` | 待审/要求修改/已完成 counts equal the real rows; Bot filter + Sort real |
| U04-S30 | `dom:…mjs#U04-S30` | A row shows state label, branch, bot, target, `+N −M` from the candidate |
| U04-S31 | — | **Not done**: the submission page is U05; a click explains that. |
| U04-S32 | `dom:…mjs#U04-S32` | Zero rows → `No submissions yet` from `data-empty`, policy line kept |
| U04-S33 | `dom:…mjs#U04-S33` | Rows never carry a remote-PR label; local pill always present |
| U04-S34 | `dom:…mjs#U04-S34` | `.actions-wrap` 280px + 1fr; the workflow box lists only real data |
| U04-S35 | `dom:…mjs#U04-S34` | **Not done**: no per-repo run listing frame, so there are no rows to style (§5, Q15). |
| U04-S36 | `dom:…mjs#U04-S36` | No sample run rows: the page says no run frame exists (Q15) |
| U04-S37 | `dom:…mjs#U04-S37` | Projects empty box with the reference copy + the no-frame note |
| U04-S38 | `dom:…mjs#U04-S38` | `.sec-grid` 1fr + 300px, Security heading, the two boxes present |
| U04-S39 | `dom:…mjs#U04-S39` | Four quality rows, each `—` because no frame can prove it |
| U04-S40 | `test:…#test_audit_rows_are_redacted` + `dom:…mjs#U04-S40` | `/home/x/.ssh/id_rsa` and `ghp_…` render as `<路径>` / `<凭据>` |
| U04-S41 | `dom:…mjs#U04-S41` | 11 `#insNav` entries in the contract order; one `.ins-page.on` |
| U04-S42 | `test:…#test_insight_components_css` | stat-card / chart / bars metrics in the stylesheet |
| U04-S43 | `dom:…mjs#U04-S43` | Exactly 52 bars, heights from per-week commit counts |
| U04-S44 | `dom:…mjs#U04-S44` | **Not done**: the usage/perf/code-frequency/network copy is verbatim; the **forks** line says "no fork frame" instead of 「该仓库还没有被 fork。」 (§5). |
| U04-S45 | `dom:…mjs#U04-S45` | Pulse/Contributors/Commits numbers equal the commit log; others empty |
| U04-S46 | `dom:…mjs#U04-S46` | All 11 subpages reachable, each with content or its empty copy |
| U04-S47 | `dom:…mjs#U04-S47` | `transition: background .12s linear` on the four row classes |

## 4. Deviations (and why they are not silently absorbed)

| # | Deviation | Reason |
|---|---|---|
| 1 | README is rendered by a client-side safe subset renderer, not server-side HTML | No server renderer exists; `innerHTML` is banned; raw Markdown into the DOM would be injection (§2 D3). |
| 2 | Files table has **two** columns (`Name`, `大小`), not three | `TreeEntry` (doc 17 §2 / V01) has no per-file last commit; the column would have to be a guess. §5 records the frame request. |
| 3 | Issues / Actions / Projects copy differs from the prototype | The prototype is a mock of a remote that has these surfaces. This kernel cannot read them, so the honest sentence is "no frame", not "empty" (§2 D5, Q15/Q16). |
| 4 | About omits Languages / Releases / Packages | No `repo.stats` frame (D04b out of scope); Contributors is shown from the real commit log with the page bound stated. |
| 5 | Insights: overview throughput, forks, dependency graph, Actions usage/perf show no-frame lines | No submission/issue/fork/dependency/run frames. Code frequency and network keep the reference copy because "nothing to draw" is true there. |
| 6 | PR tab reads `candidate.list`, not `submission.list`; rows have no round number | `submission.list` **is** on `main` now (D04b) and was D04b's own recommendation for this tab, but its payload has no `stats` / `branch` / `botName` / round — the four things U04-S30's row draws (title, state, bot, branch, `+N −M`). Reading it would trade a complete row for an incomplete one, plus a seven-state → three-tab mapping (`open/in_review/changes_requested/accepted/merged/rejected/abandoned`) that the prototype never drew. Kept as a one-line change behind U05: when the submission page lands, the tab switches to `submission.list` and the stat cell comes from `submission.get`'s `stat`. |
| 7 | `.cn` counts are injected by JS, not in the static HTML | Keeps the eight verbatim labels that U01a's assertions pin, and lets a count exist only when a source does (§2 D1). |

## 5. Missing frames (reported, not faked)

Confirmed missing by `d04b-rpc` (2026-11-30, D04b scope reply) and by reading `api/gateway.py` at
`48471f377`:

| Frame the UI needs | State on this tree | What the page does instead |
|---|---|---|
| `repo.file {repoId, path, ref}` | service method exists (`repo_service.file`), **no RPC row** | a file row explains the frame is missing; no content is invented |
| `submission.list {repoId, state?}` | **landed** (D04b, `c9a30f610`): returns `{submissions[], counts}` where each row is `submissionId, repoId, workstreamId, botId, title, body, state, headSha, baseSha, createdAt, updatedAt` — **no diff stat, no branch name, no round, no bot name** | PR tab keeps `candidate.list`: it is the shipped local-submission read and the only one carrying the three cells U04-S30 draws (`branch`, `botName`, `insertions/deletions`). Switching would regress that row, so it waits for U05's submission page (see §4 deviation 6) |
| `remote.issue.list` | adapter has `list_issues`, no RPC row | Issues says "no frame" |
| per-repo run/task listing (`task.list {repoId}`) | not planned in D04b | Actions says "no frame"; no mock rows (Q15) |
| `repo.stats` / tags (languages, releases, packages) | no service method | About omits those blocks |
| fork list, advisories, dependency graph | no adapter surface | honest empty / no-frame copy |
| repo-scoped `audit.list` | `audit.list` is bot-scoped | page joins `bot.list {repoId}` and reads each bot's audit rows |

## 6. Boundary matrix

| # | Boundary | How it is exercised | Expected |
|---|---|---|---|
| B1 | Empty repo (0 commits) | browser: `git init` only, bind, open Code | tree/README/commits say empty honestly; no error block |
| B2 | No README | browser: repo with files but no README | README block omitted + honest line; tree still lists files |
| B3 | Huge tree (>1000 entries) | browser: repo with 1100 files | explicit "first 1000" row, no silent cut |
| B4 | Binary file | browser: file row click | "no `repo.file` frame" notice, no mojibake, no crash |
| B5 | Unicode + 120-char paths | browser: seeded names | ellipsis inside the cell, row height kept, text intact |
| B6 | Unreachable remote (GitHub binding, no account) | browser: bind `remoteKind=github` through a frame with no account | error block with `REMOTE_AUTH` text + retry; breadcrumb intact |
| B7 | Disconnected mid-tab | browser: SIGTERM the kernel while Code is open | banner; last content kept; tab bar still switches |
| B8 | Local repo, no PR surface | browser: local repo, zero candidates | PR page: empty copy + policy line + local badge; **no** remote PR row anywhere (reverse injection #1) |
| B9 | Tab switch during load | browser: click Code then Insights immediately | final state is Insights; no Code content painted into it |
| B10 | Capability-denied action | browser: local repo → `New pull request` / `Add file` | disabled with a visible reason; no frame is sent |
| B11 | Insight with no data | browser: repo with 2 commits | 52 bars exist, most `min-height:2px`; Pulse numbers = commit counts |
| B12 | Audit row carrying a path/credential | pytest fixture + browser seed | `<路径>` / `<凭据>`, never the raw string (reverse injection #2) |

## 7. Executable evidence

```bash
bash scripts/check.sh docs                      # links, anchors, line refs, id consistency
uv run pytest -q tests/test_u04_repo_views.py   # text contract + redaction + real frames
node tools/acceptance/u00_coverage.mjs          # checklist counts must agree with the rows
node tools/acceptance/u04_repo.mjs              # real Chrome + real kernel; SKIP if absent
bash scripts/check.sh all                       # once, on the final tree
```

Observed on the final tree (`feat/u04-repo-views`):

| Artefact | Result |
|---|---|
| `u04_repo.mjs` | **58/58 CHECK**, 11 screenshots archived to `docs/design/shots/u04/` |
| `tests/test_u04_repo_views.py` | 17 passed (text contract, redaction, real WS frames, missing-frame proof) |
| `u00_coverage.mjs` | 8/8 checks; `--selftest` 8/8 seeded violations caught |
| `bash scripts/check.sh all` | lint / format / types / test / docs / layers / codemap / secrets all green |
| reverse injections | `test_reverse_checks.py` U04 #1/#2/#3 red on their target tests; the rest of the table unchanged |

Screenshots land in `docs/design/shots/u04/` (Code, PRs, Issues/Actions/Projects, Security, three
Insights subpages, 1280×800 Code, disconnected banner).

## 8. Row results

See §9 of [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) — this slice flips every row
whose artefact exists to `done` and leaves the six rows whose data source does not exist at `todo`
with the reason in this document. The summary counts are recomputed there and asserted by
`tools/acceptance/u00_coverage.mjs#counts`.

## 9. Split decision

The task allowed U04a/U04b. This slice ships as **one PR**: the eight tabs share one chrome, one
request-token discipline and one `data-source` contract, and splitting them would duplicate the
chrome twice in review while the second PR could not be tested without the first. The review entry
point is this document plus §9 of the checklist; the diff is ordered chrome → Code → lists →
Insights → states so it can be read in that order.
