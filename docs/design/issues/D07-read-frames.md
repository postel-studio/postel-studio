# D07 · The read frames the repo views still lack

- **Milestone** M4 · **Slice** D07 · **Timeline** tree `tree-92eb356242ea5b26`, task `task-56`
- **Branch** `feat/d07-read-frames` · **Base** `main` `e0b5dd7ee`
- **Upstream**: [07-api-contract](../07-api-contract.md) §1.2 (envelope), §1.3 (closed error-code
  table), §4.14 / §4.14.3 (the shipped method groups, caps and payload conventions this slice
  extends), [U04-repo-views](U04-repo-views.md) §5 (the missing-frame table), [U01c](U01c-rail-completeness.md),
  [D06-protocol-conformance](D06-protocol-conformance.md) (the suite this slice extends),
  [11-m4-workbench-parity](../11-m4-workbench-parity.md) (`repo.stats` is "bounded; derived from
  tracked files and commit log"), [18-schema-v8](../18-schema-v8.md) §2.3 (`tasks`), §5 (caps).
- **Downstream consumers**: U04 (Code / Issues / Actions / Security / Insights), U05 (submission
  audit card), U06 (inbox), U09 (the checklist gate). They consume these frames **after** this
  slice merges; `src/postel_studio/web/` is not touched here.

## 0. Why this slice exists

Ten checklist rows are `todo` (or `done` only in the weaker "the page says it cannot read that"
form) because the kernel serves no read frame behind them. D29 — "the frontend is 100 % the
prototype, fully functional" — is not satisfied by an honest empty state on a tab the prototype
populates. This slice adds the **reads**, and nothing else: no schema change beyond one additive
read-only store method, no new error code, no new topic, no UI edit.

The frames come from services that already exist. That fact decides the shape of the slice:

- `RepoService.file` and `RepoService.issues` were shipped by V01/G01 and **never exposed** as
  frames. Only the routing row, the payload and the caps are missing.
- `audit.jsonl` is already the audit surface (S16's permission rows + `runner.RunAudit`'s tool
  rows). Only the scoping and the paging were missing.
- `tasks` rows are already written by S10's orchestrator. Only a list read was missing — which is
  why `task.list` has been sitting in `07 §2.4` as "未实现（`UNKNOWN_METHOD`）" since S10.
- `repo.stats` is the one genuinely new read: there is no service method and no PRP operation, so
  it is derived from local git through `gitops` (no new dependency, the same subprocess discipline
  as every other read there).

## 1. The blocked rows → which frame unblocks each

Honest split, verified against [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) at
`e0b5dd7ee`. "Unblocked" means: the artefact the row names can now be built from real data; the UI
slice that owns the row flips its status, **this slice does not edit the checklist**.

| Row | What the row needs | Frame | After this slice |
|---|---|---|---|
| U04-S16 | Code tab files table: `Last commit message` / `Last commit date` per row | `repo.stats.lastTouched` | **unblocked** (bounded window; a path not touched inside the window is absent, and `window.truncated` says so) |
| U04-S21 | About: Languages block comes from `repo.stats` or is omitted | `repo.stats.languages` | **unblocked** |
| U04-S24 | Issues empty copy is a *result* (`No issues found` + `这个仓库还没有 Issues。`) | `remote.issue.list` | **unblocked**: an empty page now means "the remote answered: no issues" |
| U04-S25 | Issues lists the remote's issues when the read is supported | `remote.issue.list` | **unblocked** (proven against G02's loopback fake server) |
| U04-S35 | Actions run rows: `build · <subject>`, `#n · branch · avatar · time · duration` | `task.list` | **partly unblocked**: real runs, state, bot, `createdAt`/`startedAt`/`endedAt`/`durationMs` and `baseRef` exist. The row's literal title needs a commit subject, which is the **task's candidate/commit**, not the task row — the UI slice must derive it from `candidate.list`/`repo.commits` or render the prompt. Recorded as open question Q1 |
| U04-S38 | Security tab `SECURITY.md` box | `repo.file` | **unblocked** |
| U04-S39 | Quality checklist row `Security policy` | `repo.file` (`SECURITY.md` presence) | **partly unblocked** (`Dependabot enabled` / `Code scanning` / `Secret scanning` need vulnerability-alert reads that G01 does not expose — §7 D6) |
| U04-S40 | Security tab repo-scoped audit (redacted) | `audit.list {repoId}` | **unblocked** (one call instead of the page's `bot.list` join) |
| U04-S43 | Insights commits chart from real per-week counts | `repo.stats.activity` | **unblocked** (≤ 52 buckets, oldest → newest) |
| U05-S16 | Submission page audit card: real audit rows | `audit.list` (paged) | **unblocked** |
| U04-S44 | Forks row: `该仓库还没有被 fork。` | *(none)* | **not unblocked**: G01 froze 15 PRP operations with no `listForks`. Recorded as a documented deviation (§8) |
| U04-S31 | PR row opens the submission page | *(none)* | **not unblocked**: that page is U05, not a frame |

Also improved without flipping a row: U04-S17 (the file *view* behind a Code-tab row never
existed — `repo.file` is what makes it possible), U04-S45/S46 (Insights numbers now come from one
bounded read instead of a page-walk of `repo.commits`).

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · `repo.file {repoId, ref?, path}` — a file view, not an exception

```text
{path, ref, size, text, bytes, truncated, binary, encoding}
```

- `text` is the decoded content, `""` when `binary` is `true`;
- `size` is the blob's byte length at `ref`, or `null` when the adapter cannot report it;
- `bytes` is the number of UTF-8 bytes actually returned in `text`;
- `truncated` is `true` when the content was cut at `FILE_MAX_BYTES` (1 MiB);
- `binary` is `true` when the blob is not UTF-8 text (a NUL byte, or a decode failure);
- `encoding` is `"utf-8"` or `"binary"`.

A binary file is **not** an error frame: the row exists, the file is real, and the UI must be able
to say "binary, N bytes" instead of showing a red block. A missing path at a valid ref and a path
that is a directory **are** `INVALID_PARAMS`; a missing ref is `BAD_REF` (V01's existing
classification, reused unchanged).

### D2 · `repo.stats {repoId, ref?}` — bounded, local-git only

```text
{ref, commits, contributors, firstCommitAt, lastCommitAt,
 window:{commits, truncated},
 activity:[{week, commits}],
 files:[{path, changes, insertions, deletions}], filesTruncated,
 lastTouched:{<path>:{sha, author, at}}, lastTouchedTruncated,
 languages:[{name, files, bytes}], languagesTruncated}
```

- `commits` is **exact** (`git rev-list --count`); `contributors`, `activity`, `files` and
  `lastTouched` come from **one bounded walk** (`--max-count = STATS_WINDOW_COMMITS`, 200), and
  `window` states how many commits that walk read and whether the history is longer.
- `contributors` is the distinct author **identity in the window** — not a claim about the whole
  history. The payload says so through `window`, and the UI's label must match (`Contributors` in
  the window). This is the honest version of a number the prototype shows as a literal.
- `activity` is at most 52 weekly buckets, oldest → newest, bucketed by the **committer/author date
  of each commit in the window** (`week` = that week's Monday, `YYYY-MM-DD`).
- `files` is at most `STATS_FILES_MAX` (100) rows, ordered by `changes` desc then path; `changes`
  is the number of commits in the window that touched the path, `insertions`/`deletions` are
  `--numstat` sums (a binary touch counts as `0`, which is what git reports as `-`).
- `lastTouched` maps a path to the newest commit in the window that touched it
  (`sha` = 8 hex, `author` = the author name, `at` = ISO-8601). At most `STATS_LAST_TOUCH_MAX`
  (500) paths, kept newest-first; a path outside the window or beyond the cap is simply absent.
- `languages` is derived from the tracked files at `ref` (`git ls-tree -r -l`), grouped by the
  extension table in `domain/repo_stats.py`, at most `STATS_LANGUAGES_MAX` (12) entries by bytes
  desc. A file whose extension is unknown is counted under `Other`.
- **Local bindings only.** A GitHub binding answers `NOT_SUPPORTED`: the frame would otherwise
  report a *checkout's* git as the *remote's* stats, which is a different question and a silent
  lie. This is the honest capability split the brief asks for (D6).

### D3 · `remote.issue.list {repoId, state?, cursor?}` — through the adapter, never fabricated

```text
{issues:[{number, title, body, state, labels, author}], nextCursor}
```

- One PRP operation (`listIssues`) — G01's `RepoReadAdapter.list_issues`, implemented by G02 and
  by G06 (an honest empty page). No new adapter surface, no new dependency.
- `state` ∈ {`open`, `closed`}; anything else is `INVALID_PARAMS`. Absent means "the platform's
  default" (`all` for the local adapter's cursor fingerprint).
- `cursor` is opaque, capped at 4096 chars, passed back into the same operation; `nextCursor:null`
  means "this is the last page". A cursor that does not belong to this query/state is
  `INVALID_PARAMS` (G01's `conflict` projection, unchanged).
- Each `body` is capped at `ISSUE_BODY_MAX_BYTES` (64 KiB) with `protocol.TRUNCATION_MARKER`
  appended when cut; `labels` is capped at `ISSUES_LABELS_MAX` (50).
- **A local repository answers an empty page, not an error** (`{issues: [], nextCursor: null}`):
  G06 D11's shipped semantics — a local checkout really has no issue tracker. The UI's honest
  capability signal is `repo.get.remoteKind` (D6), which it already reads.

### D4 · `task.list {repoId?|botId?, state?, cursor?, limit?}` — real runs, paged

```text
{tasks:[{taskId, repoId, botId, state, prompt, baseRef, createdAt, startedAt, endedAt,
         durationMs, errorCode, candidateId}], nextCursor}
```

- **Exactly one** of `repoId` / `botId` (the `workstream.list` convention): neither or both is
  `INVALID_PARAMS`. `repoId` is the repo scope (the Actions tab); `botId` is the Bot scope (the
  rail).
- `state` ∈ the shipped task vocabulary (`queued|running|succeeded|failed|cancelled|interrupted`);
  anything else is `INVALID_PARAMS`.
- Paging is keyset: newest first by `(created_at, task_id)`; `cursor` is opaque (base64url of the
  pair) and `limit` defaults to `PAGE_SIZE_DEFAULT` (50), capped at `PAGE_SIZE_MAX` (100) **without
  clamping** — over the cap is `INVALID_PARAMS`, exactly like every other page in §4.14.
- `durationMs` is `endedAt - startedAt` in milliseconds, `null` until both ends exist. It is
  additive on purpose: the UI needs it for the run row, and deriving it from two floats in the
  page would let two surfaces disagree about rounding.
- `repoId` on a row is the Bot's origin repo (the `tasks` table has no `repo_id` column, doc 18
  §2.3); it is `null` for a Bot with no origin repo (a global chat Bot that never dispatched from a
  repo view).
- No mock rows: the source is `tasks`. An empty result is `{tasks: [], nextCursor: null}` and the
  UI renders the prototype's `0` counts.

### D5 · `audit.list {repoId?, botId?, afterSeq?, limit?}` — the same rows, scoped and paged

Return shape **stays `audit[]`** (S16's shipped frame; changing it to an object would break the
one consumer that exists). Additions:

- Every returned row carries `seq` (int ≥ 1): its **1-based line ordinal** in `<state root>/
  audit.jsonl`. The file is append-only (`paths.append_audit` opens `O_APPEND`), so the ordinal is
  stable and monotonic — that is what makes `afterSeq` a real keyset cursor instead of an offset
  that shifts when the runtime appends a row.
- Rows are returned **oldest → newest** (file order, unchanged). `afterSeq` is exclusive;
  `limit` defaults to `PAGE_SIZE_DEFAULT` (50) and is capped at `PAGE_SIZE_MAX` (100) without
  clamping. A short page is the last page; asking again returns `[]`.
- `repoId` filters on the repo's Bots (`BotStore.list_for_repo`, including tombstones) — the exact
  join U04 used to do in the page with `bot.list {repoId}`. `botId` filters on the row's own
  `botId`. Both given means both filters apply.
- `repoId` that is not bound is `REPO_NOT_BOUND`; a non-string `botId`, a negative/boolean
  `afterSeq`, or a `limit` outside 1..100 is `INVALID_PARAMS`.
- The **stored object stays verbatim** (S16's rule): `runner.RunAudit`'s rows carry more fields
  than the seven documented ones (`tool`, `callId`, `argsHash`, `resultBytes`, `durationMs`), and
  they keep passing through unchanged. `seq` is the only field the frame adds, and it is added at
  the boundary (§5 allows additive fields).
- No redaction happens here: the kernel writes rows without secrets by construction (`argHash`,
  never arguments; `resource` is a tool name or a path). U04-S40's redaction is the *page's*
  denylist for fixture rows and stays where it is.

### D6 · The Security tab's quality checklist — decided, not invented

**Render Security from `repo.file` + `audit.list`. Do not add `repo.advisories`, a dependency read,
or a vulnerability-alert frame.**

| Prototype element | Source | Why |
|---|---|---|
| `SECURITY.md` box | `repo.file {path: "SECURITY.md"}` | real file content, already readable |
| `Security policy` checklist row | `repo.file` (present / absent) | same read |
| `Dependabot enabled` / `Code scanning` / `Secret scanning` | **no frame** | GitHub-only endpoints (`/vulnerability-alerts`, `/code-scanning/…`); G01 froze 15 operations and none of them is this. The row renders the honest "this adapter does not expose it" state — not a faked `—` and not a faked `✓` |
| `Security advisories` box (`0 个 advisory`) | **no frame** | `/security-advisories` is likewise outside G01. The prototype's `0` is fixture data and must not survive as an assertion |
| Repo-scoped audit list | `audit.list {repoId}` | this slice |

A `repo.advisories` frame would have to invent a payload over an adapter operation that does not
exist; the honest answer is "not this slice, and the number is not ours to make up".

## 3. Acceptance → test mapping

All test nodes are new or extended; "extended" means the D06 fixtures the case lives in.

| # | Acceptance (what a user sees) | Test |
|---|---|---|
| 1 | A Code-tab file row opens the file's text at the chosen ref | `tests/test_rpc_read_frames.py::test_repo_file_returns_text_at_a_ref`, and the D06 case `repo.file` (`§4.14.4`) |
| 2 | A binary file reports `binary:true` with its size, never an error | `test_repo_file_reports_binary_content_explicitly` |
| 3 | A file over 1 MiB is cut at the cap and says so | `test_repo_file_truncates_at_the_cap` + D06 caps phase |
| 4 | A missing path is `INVALID_PARAMS`; a missing ref is `BAD_REF`; a directory is `INVALID_PARAMS`; an unbound repo is `REPO_NOT_BOUND` | D06 refusals (`repo.file` × 4) |
| 5 | A traversal-ish path is refused before git sees it | `test_repo_file_refuses_a_path_outside_the_repository` + D06 refusal |
| 6 | Insights shows commit count, contributors, first/last commit dates | `test_repo_stats_returns_the_commit_facts` |
| 7 | The activity chart has ≤ 52 weekly buckets from real dates | `test_repo_stats_buckets_activity_by_week` |
| 8 | Per-file change counts are capped and ordered | `test_repo_stats_caps_the_per_file_table` + D06 caps phase |
| 9 | The Code tab's per-file last commit is real or honestly absent | `test_repo_stats_reports_the_window_and_last_touch` |
| 10 | Languages come from tracked files | `test_repo_stats_derives_languages_from_tracked_files` |
| 11 | An empty repository answers zeroes and nulls, not an error | `test_repo_stats_handles_an_empty_repository` |
| 12 | A GitHub binding answers `NOT_SUPPORTED` for stats | D06 refusal + `test_repo_stats_refuses_a_github_binding` |
| 13 | Issues lists what the remote has | D06 case `remote.issue.list` (G02's loopback fake server) |
| 14 | Issues pages: first page, cursor, last page | `test_remote_issue_list_pages_through_the_adapter` |
| 15 | A local repo's Issues is an empty *result*, not an error | D06 case `remote.issue.list {repoId: local}` |
| 16 | Actions lists this repo's real runs with duration | D06 case `task.list {repoId}` in the task phase |
| 17 | Actions pages and filters by state | `test_task_list_pages_and_filters` |
| 18 | Actions shows nothing rather than mock rows | `test_task_list_returns_an_empty_page_for_an_unused_repo` |
| 19 | The submission audit card lists real rows | D06 case `audit.list {botId}` (shipped) + `audit.list {repoId}` (new scope) |
| 20 | The audit list pages by `afterSeq` and caps `limit` | `test_audit_list_pages_by_sequence` + D06 caps/refusals |
| 21 | A repo-scoped audit read is the same rows a `bot.list` join would produce | `test_audit_list_repo_scope_matches_the_bot_join` |
| 22 | Every new method is enumerated by the conformance suite by construction | `tests/test_protocol_conformance.py::test_every_method_has_a_conformance_case` (routed set now includes the five) |
| 23 | No invented error code | `test_error_code_table_matches_the_contract`, `test_observed_error_codes_are_all_registered` |
| 24 | Caps are enforced at the boundary, not clamped | `test_caps_are_enforced_at_the_contract_limits` (extended) |

## 4. Boundary matrix

Enumerated from the data model and the protocol, not from the happy path (09 §1.3).

| Entity / frame | State | Expected answer | Where |
|---|---|---|---|
| `repo.file` | normal text file | `ok`, `binary:false`, `truncated:false`, `bytes == size` | case |
| | file > 1 MiB | `ok`, `truncated:true`, `bytes ≤ 1 MiB`, `size` is the real size | caps phase |
| | binary blob (NUL bytes) | `ok`, `binary:true`, `text:""`, `size` real | unit |
| | non-UTF-8 text | `ok`, `binary:true` | unit |
| | path is a directory | `INVALID_PARAMS` | unit |
| | path missing at a valid ref | `INVALID_PARAMS` | refusal |
| | ref missing | `BAD_REF` | refusal |
| | empty repository (no refs) | `BAD_REF` | unit |
| | `../` / absolute / backslash path | `INVALID_PARAMS` | unit + refusal |
| | unbound repo | `REPO_NOT_BOUND` | refusal |
| | GitHub binding | reads through the adapter (same payload) | unit (fake transport) |
| `repo.stats` | repo with 1 commit | `commits:1`, `contributors:1`, `firstCommitAt == lastCommitAt` | unit |
| | empty repository | `commits:0`, `contributors:0`, both dates `null`, empty arrays/maps | unit |
| | history longer than the window | `window.truncated:true`, `window.commits == 200` | unit |
| | > 100 changed paths | `filesTruncated:true`, `len(files) == 100` | caps phase |
| | > 500 paths touched | `lastTouchedTruncated:true` | unit |
| | GitHub binding | `NOT_SUPPORTED` | refusal |
| | unbound repo / bad ref | `REPO_NOT_BOUND` / `BAD_REF` | refusal |
| `remote.issue.list` | GitHub, 2-per-page fake | page 1 has `nextCursor`, page 2 has `null` | case + unit |
| | `state:"closed"` filter | only closed issues | unit |
| | local binding | `{issues:[], nextCursor:null}` | case |
| | `state:"banana"` | `INVALID_PARAMS` | refusal |
| | cursor from another query/state | `INVALID_PARAMS` | unit |
| | unbound repo | `REPO_NOT_BOUND` | refusal |
| | disconnected account | `REMOTE_AUTH` | unit |
| `task.list` | repo with runs | newest-first rows, `durationMs` on terminal rows | case |
| | repo with no runs | `{tasks:[], nextCursor:null}` | unit |
| | `state` filter | only that state | unit |
| | both / neither scope | `INVALID_PARAMS` | refusal ×2 |
| | unknown `botId` | `INVALID_PARAMS` | refusal |
| | `limit:101` / `limit:0` | `INVALID_PARAMS` | refusal ×2 |
| | page boundary | two pages, no overlap, no gap | unit |
| | Bot with no origin repo | `repoId:null` on the row | unit |
| `audit.list` | no file | `[]` | unit |
| | rows exist, no filter | all rows oldest-first with `seq` | case |
| | `afterSeq` exclusive | rows with `seq > afterSeq` | unit |
| | `limit` short of the rest | short page; the next call continues | unit |
| | `repoId` scope | exactly the join over that repo's Bots | unit |
| | unknown `repoId` | `REPO_NOT_BOUND` | refusal |
| | `afterSeq:-1`, `limit:101`, `botId:1` | `INVALID_PARAMS` | refusal ×3 |

## 5. Caps (all enforced at the frame boundary, never clamped)

| Cap | Value | Constant |
|---|---|---|
| `repo.file.text` | 1 MiB (`bytes`) | `FILE_MAX_BYTES` |
| `repo.file.path` | 1024 chars, repo-relative only | `FILE_PATH_MAX_CHARS` |
| `repo.stats` window | 200 commits | `STATS_WINDOW_COMMITS` |
| `repo.stats.files` | 100 rows | `STATS_FILES_MAX` |
| `repo.stats.lastTouched` | 500 paths | `STATS_LAST_TOUCH_MAX` |
| `repo.stats.activity` | 52 weeks | `STATS_WEEKS_MAX` |
| `repo.stats.languages` | 12 entries | `STATS_LANGUAGES_MAX` |
| `remote.issue.list` body | 64 KiB per issue (+ marker) | `ISSUE_BODY_MAX_BYTES` |
| `remote.issue.list` labels | 50 per issue | `ISSUES_LABELS_MAX` |
| `remote.issue.list` cursor | 4096 chars | `CURSOR_MAX_CHARS` |
| `task.list` / `audit.list` page | 1..100, default 50 | `protocol.page_size` |

## 6. Error codes — registered only

No new code. The complete set this slice can emit, and where each already lives in `07 §1.3`:
`INVALID_PARAMS`, `REPO_NOT_BOUND`, `BAD_REF`, `NOT_SUPPORTED`, `PERMISSION_DENIED` (adapter
writes, unchanged), `REMOTE_AUTH` (a remote read with no credential, unchanged),
`ADAPTER_UNAVAILABLE` (git missing), `INTERNAL`.

`remote.issue.list` reuses `remote.pr.list`'s projection **verbatim** (`remote_rpc.
project_service_error`): a PRP `auth` failure becomes `REMOTE_AUTH`, everything else is G01's
`app_code`. That is why an unconnected account answers `REMOTE_AUTH` in both reads.

## 7. Scope, and the one addition outside it

Write scope: `src/postel_studio/api/`, `src/postel_studio/domain/`, `src/postel_studio/
repo_service.py` (additive), `src/postel_studio/gitops/` (additive reads), `tests/`,
`docs/design/issues/D07-*`, `docs/design/07-api-contract.md`, `docs/codemap/`,
`scripts/gate-layers.py`.

**One addition, ruled by the lead before it was written** (§9 Q-A): `src/postel_studio/storage/
db.py` gains `TaskStore.list_page` — read-only, no DDL, no change to any existing method. Reason:
the store owns the SQL (the repo's layering rule) and `api/` must not carry its own query against
`tasks`. It is the only file outside the listed scope, and it is called out in the PR body.

`src/postel_studio/web/` is **not** touched: three UI slices are editing it concurrently and they
consume these frames after this merges.

## 8. Documented deviations (reported, not fixed)

1. **Forks** (U04-S44): G01 froze the PRP operation set; there is no `listForks`. Adding one means
   the interface, both adapters and the conformance seam — a post-M4 adapter slice. The page keeps
   an honest "this adapter does not expose forks" state and the row stays `todo`. Owner: the next
   adapter-interface slice (G0x).
2. **Vulnerability alerts** (§2 D6): same reason; `Dependabot` / `Code scanning` /
   `Secret scanning` / `Security advisories` have no PRP operation.
3. **`repo.stats` is local-only** (D2): a GitHub binding answers `NOT_SUPPORTED` rather than
   reporting its checkout's git as the remote's numbers.
4. **`remote.issue.list` does not distinguish "local repo" from "remote with 0 issues"** at the
   payload level — both are an empty page, and both are *true*. The capability distinction is
   `repo.get.remoteKind`, which the page already reads (D3).
5. **`contributors` is a window figure** (D2): 200 commits, labelled by `window`. The exact number
   over the whole history is cheap to compute (`git shortlog -sne`) but it reads every commit on
   every Insights open; the window is the bounded answer and the payload says which one it is.
6. **`U04-S35`'s title needs a commit subject** (open question Q1): the `tasks` row has no commit
   subject; the row's title is the UI's derivation from the task's prompt/candidate.

## 9. Open questions

| # | Question | Current answer |
|---|---|---|
| Q1 | U04-S35's `build · <commit subject>` — whose subject? | The task row has `prompt`/`baseRef`; the branch's head commit is a different read. Ruled: `task.list` ships the real run facts, the UI slice decides the title (prompt, or the candidate's head commit via `candidate.list`). Not a frame gap |
| Q2 | Should `repo.stats` also serve a GitHub binding by reading its checkout? | No (D2): it would answer a different question with the same words. A remote stats read needs contributor/language operations G01 does not have |
| Q3 | Should `audit.list` sort newest-first? | Kept oldest-first (S16's shipped order + `afterSeq` paging composes with it). The page sorts for display |
| Q4 | Should `task.list` allow both scopes | No: exactly one, matching `workstream.list`. A global list is a different frame if a surface ever needs one |
| Q5 | Does the Security tab need a dependency read for the quality checklist? | No (§2 D6): `repo.file` + `audit.list` cover what the prototype can honestly show; the rest is explicitly "this adapter does not expose it" |

## 10. Executable evidence

```bash
bash scripts/check.sh fast                        # while iterating
uv run pytest tests/test_rpc_read_frames.py -q    # the slice's own suite
uv run pytest tests/test_protocol_conformance.py -q   # the extended D06 suite
uv run python scripts/evidence.py d07             # digest, after the slice registers commands
bash scripts/check.sh all                         # once, on the final tree
```

`scripts/evidence/d07.toml` registers the four commands above (one file per slice, no shared edits).
The raw `red-before` output for the reverse injections (§11) is pasted in the PR body, as 09 §3.4
requires.

## 11. Reverse injections (append-only, `tests/test_reverse_checks.py`)

| # | Injected defect | Target test | Why it must go red |
|---|---|---|---|
| D07 #1 | `repo.file` drops the `binary` flag and returns `text` for a NUL-containing blob | `test_repo_file_reports_binary_content_explicitly` | D1: a binary file must be reported as binary, not decoded into mojibake |
| D07 #2 | `repo.stats` reports `window.truncated:false` past the window | `test_repo_stats_reports_the_window_and_last_touch` | D2: an incomplete map must say it is incomplete |
| D07 #3 | `audit.list` derives `seq` from the enumerated index instead of the file line | `test_audit_list_pages_by_sequence` | D5: an offset that shifts when the runtime appends is not a keyset cursor |