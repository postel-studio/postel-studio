# G01 · PRP types + adapter interface + fake adapter

- **Milestone** M3 · **Depends on** P03 ([17](../17-remote-protocol.md), design frozen) · **Lane** B / remote
- **User path**: this slice has **no user-visible surface** by design — it is the seam, not a screen.
  What the user gets from it is its downstream: from G02 on, the repo tree / README / commits / PR /
  issue views are built against an interface that is *already pinned by contract tests*, instead of
  each adapter inventing the protocol as it goes.

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g01-prp-adapter` (09 §1.1), and the repo's guard now
checks it mechanically: `scripts/check-spec-first.py` was extended to accept wave-1 slice names
(`G/R/D/V/U`) by PR #49, merged on `main` while this slice was in review. Rebase evidence (§7
evidence 1) therefore uses the guard itself instead of the earlier manual `git log` check.

## Background

P03 ([17](../17-remote-protocol.md)) froze PRP: the app core only knows **normalised domain types +
operations**; GitHub is the first adapter and future Gitee/GitCode adapters plug into the same seam.
G01 delivers the *executable shape* of that seam:

1. PRP normalised types — the 12 types of [17 §2](../17-remote-protocol.md), field by field;
2. the `RemoteAdapter` interface — the 12 read + 3 write operations of [17 §3](../17-remote-protocol.md);
3. the normalised error taxonomy ([17 §3](../17-remote-protocol.md): 7 kinds) plus its projection
   onto the error codes that already exist in [07 §1.3](../07-api-contract.md);
4. pagination types + cursor semantics;
5. a **deterministic, offline** in-memory fake adapter with fixtures + contract tests (the starting
   point of G06/G07 conformance).

Explicitly out of scope: talking to GitHub, any network call, persistence, app/WS wiring, marker
parsing/serialisation (G05), caching (G02/G04). G01 only proves "the interface is coherent and can
be proven by a contract suite".

## Acceptance criteria

G01's acceptance is the **precondition of the next slice**, not a UI:

1. `src/postel_studio/remote/` exists and exports the 12 [17 §2](../17-remote-protocol.md) types
   `RepoRef` / `Ref` / `TreeEntry` / `Commit` / `Readme` / `PullRequest` / `Review` / `Issue` /
   `Comment` / `Actor` / `Page` / `Capability`, with **fields identical to the document** (names
   normalised per D1).
2. `RemoteAdapter` declares **all 15 operations** of [17 §3](../17-remote-protocol.md)
   (12 read + 3 write); write operations are capability-gated.
3. The normalised error taxonomy is **exactly** the document's 7 kinds and every kind maps to a code
   that is already in [07 §1.3](../07-api-contract.md) (no invented codes); `rate_limited` always
   carries `retry_after`.
4. Pagination: `Page` + opaque cursors; first / middle / last page / foreign cursor / malformed
   cursor are all defined and tested.
5. Fake adapter: deterministic (two fresh instances produce identical results), offline (`remote/`
   has no IO import), and fault-injectable to produce **every** error kind.
6. Contract tests: every interface operation has a test; every error kind has a fake-adapter
   scenario; pagination is actually exercised; **raw bodies carrying `<postel-…>` markers are
   returned byte for byte** (no rendering, no normalisation).
7. `bash scripts/check.sh all` green; codemap gets a new module page, README tree entry, line-count
   table rows and `02-layers.md` edges; `scripts/gate-layers.py` registers the 5 new source files;
   the 09 §2.1 reverse injections cover three hard constraints: marker pass-through, write-operation
   capability gating, cursor query binding.

## Rulings D1…D14 (frozen; implementers must not change them unilaterally)

### D1 Field naming: Python snake_case, camelCase only at the frame boundary

[17 §2](../17-remote-protocol.md) writes fields in camelCase (`defaultBranch` / `platformId` /
`rawBody` / `nextCursor` / `createdAt`). Python side is snake_case throughout (`default_branch` /
`platform_id` / `raw_body` / `next_cursor` / `created_at`), matching the existing entities
(`Repo.repo_id`, `Bot.bot_id`). camelCase appears only when encoding frames, which later slices
own — **not** G01. The field *sets* match the document exactly; a test parses the 17 §2 code block
and reconciles names.

### D2 The type set follows 17 §2; five shapes 17 does not name but the interface needs are registered

[15 §3.2](../15-build-plan-70.md) says `CommitSummary` / `listBranches`; [17](../17-remote-protocol.md)
froze `Commit` / `listRefs`. **17 wins** wherever the two disagree (17 is the authoritative doc).

Beyond the 12 types of 17 §2, the method signatures need five shapes the document does not name.
They are **registered here**, not hidden in the implementation:

| Type | Why it must exist | Relation to 17 |
|---|---|---|
| `FileContent {path, text}` | `getFile(ref, path)` needs a return type; 17 §2 gives none | same shape as `Readme {path, text}`; G02 may merge them (Q1) |
| `MarkerEnvelope {marker, mentions}` | the `markerEnvelope` argument of `postComment(number, body, markerEnvelope)` | carries **already serialised** marker tokens for retry dedupe only; it does **not** serialise/parse (G05) |
| `CreatePullRequestInput {head, base, title, body, draft}` | the `createPullRequest({head, base, title, body, draft})` argument | the 5 fields are literally 17 §3's brace list |
| `PullRequestState` / `IssueState` (`open` / `closed`) | the legal values of `state`; 17 does not enumerate them | only the pair derivable from the doc |
| `ReviewState` / `ReviewEvent` / `RefKind` / `TreeEntryType` | same: enums instead of bare strings | see D10 |

`Capability` is a `StrEnum` whose values are the document's literals (`read` / `comment` /
`pull_request` / `review`).

### D3 `Comment.body` is identical to `raw_body`, and is never rendered or normalised

[17 §2](../17-remote-protocol.md) lists both `body` and `rawBody`; 17 §4/§8 also say the adapter
**never** returns platform-rendered HTML and that raw bodies are what markers live in. G01 rules:

- the dataclass stores **one** field, `raw_body` (the untouched platform string, markers intact);
- `body` is a read-only property returning `raw_body` — **not** a second writable field (two
  writable fields drift);
- neither the adapter nor the fake may render Markdown, HTML-escape, strip markers or normalise
  line endings; the contract test asserts markers survive byte for byte;
- display layers (G05 rendering, the UI) read `body` and treat it as plain text; that never changes
  `raw_body`.

### D4 Timestamps: ISO-8601 UTC strings, normalised by the adapter

`Commit.date` / `PullRequest.created_at` / `PullRequest.updated_at` / `Comment.created_at` /
`Review.submitted_at` are all `str` shaped `2026-11-30T00:00:00Z` (17 does not fix a format; G01
fixes this one). Not `datetime`: platform offsets/precision differ, a UTC `Z` string is enough, and
frames carry strings anyway. Adapters normalise the platform format into this shape; the fake uses a
fixed clock (D12).

### D5 Identifiers: platform ids are `str`, PR/issue numbers are `int`

`RepoRef.id` / `Comment.id` / `Review.id` / `Actor.platform_id` are **adapter-assigned stable
strings** (GitHub's are numeric but normalised to `str`; a local adapter uses a path/hash). Callers
must not parse them. `PullRequest.number` / `Issue.number` stay `int` and are never rewritten — they
are part of the URL and the addressing key for comments and reviews.

### D6 One meaning per operation: `getTree` is a recursive flat list

`getTree(ref)` returns a flat tuple of *all* entries under that ref (mirroring GitHub's
`/git/trees/{sha}?recursive=1`): no nesting, no trimming, no pagination; callers filter by `path`
prefix. `size` is `None` for `tree`/`commit` entries (git has no directory size).

### D7 Exactly 7 error kinds; `retry_after` only on `rate_limited`

`RemoteErrorKind` is exactly `auth | forbidden | not_found | conflict | rate_limited | network |
platform` (17 §3 verbatim, snake_case). `RemoteError` invariants:

- `rate_limited` **must** carry `retry_after` (positive seconds); the other six **must** carry
  `None`; a violation raises `ValueError` at construction (an interface contract, not a runtime
  error code).
- `message` is short text for logs/debugging. Redaction happens at the frame boundary via
  `api/errors.message_safe` (G01 does not import `api` and never puts tokens into `message`).
- `retryable` is true only for `rate_limited` / `network`. [07 §1.3](../07-api-contract.md) calls
  `INTERNAL` retryable-with-report, but **automatic** retry excludes `platform` (an unknown fault
  must not be silently replayed).

**Projection onto 07 §1.3 (non-injective — this is the slice's most important ruling):**

| PRP kind | 07 §1.3 code | Why | Auto-retry |
|---|---|---|---|
| `auth` | `PERMISSION_DENIED` | expired/missing token needs the user to re-authorise; **not** auto-retryable (mapping it to a 503 would retry forever) | no |
| `forbidden` | `PERMISSION_DENIED` | as above; shares the code with `auth`, the PRP kind keeps "re-authorise vs lacks rights" for the text layer | no |
| `not_found` | `REPO_NOT_BOUND` | the only 404-family code in 07; remote objects all live under a bound repo | no |
| `conflict` | `ALREADY_EXISTS` | the only 409 "target already exists" in 07; duplicate PR is the main case | no |
| `rate_limited` | `BUSY` | the only 429 in 07; `retry_after` rides on `RemoteError` | yes |
| `network` | `ADAPTER_UNAVAILABLE` | 503 "dependency temporarily unavailable", matching 07's retryable semantics | yes |
| `platform` | `INTERNAL` | 500 unexpected; D7 denies automatic retry | no |

The cost must be stated: 07 §1.3 is the **local kernel's** code table and has no remote-specific
codes, so the projection is lossy (`auth`/`forbidden` share a code; `BUSY` / `REPO_NOT_BOUND` /
`ALREADY_EXISTS` texts were written for local scenarios). When G02/G04 wire remotes into WS they
must either add remote codes to 07 §1.3 **in the same PR** (allowed by 09 §2.2, but
`api/errors.ERROR_TEXT` must change too) or generate text from `RemoteError.kind`. G01 only pins the
projection and asserts it as a contract test — it **does not invent codes**.

### D8 Cursors: opaque, query-bound, `None` = first page

- `Cursor = str`. Callers only pass back the `next_cursor` they received; they never parse it.
- `page=None` (or omitted) is the first page; `Page.next_cursor=None` means "no more pages".
- A cursor is bound to **(op, parameter fingerprint)**: using query A's cursor for query B raises
  `RemoteError(conflict)` (a remote would silently treat a different window as the same one — the
  most dangerous class of silent error).
- Malformed / foreign / version-mismatched cursors raise `RemoteError(conflict)` too (same path: the
  client restarts from page one). It is neither a platform fault nor "object missing", hence not
  `not_found`.
- Encoding is **deterministic** (same query + offset → same string) so contract tests are
  repeatable. `pagination.encode_cursor` (base64url over `prp/v1|<query>|<offset>`) is a reusable
  **convention for adapters**, not an external protocol; G02/G06 may use it or roll their own as long
  as the four semantics above hold — the contract suite does not depend on the encoding.

### D9 Which list operations paginate; the two 17 §3 leaves uncursored return everything

`listCommits` / `listPullRequests` / `listIssues` take `page` and return `Page[T]` (D8).
`listComments` / `listReviews` have **no** `page` argument in 17 §3: G01 follows the document and
returns complete tuples (`tuple[Comment, ...]` / `tuple[Review, ...]`). This is a known seam: if G03
finds GitHub truncation, it must add an optional `page` to 17 (additive amendment + contract-test
change) rather than silently looping inside the adapter.

### D10 Enum values

| Enum | Values | Basis |
|---|---|---|
| `RefKind` | `branch` / `tag` | `Ref.kind` is those two in git (17 §2 does not enumerate) |
| `TreeEntryType` | `blob` / `tree` / `commit` | git's three tree-entry mode classes |
| `PullRequestState` | `open` / `closed` | 17 §2 has `state` but no `merged` field |
| `IssueState` | `open` / `closed` | same |
| `ReviewState` | `approved` / `changes_requested` / `commented` / `pending` / `dismissed` | legal `Review.state` values |
| `ReviewEvent` | `approve` / `request_changes` / `comment` | the `submitReview(event)` argument (normalised GitHub review event) |

`state` filter parameters accept `None` = no filter (all states). **No** `merged` state and no merged
field: 17 §2's `PullRequest` has none, so showing "merged" in G03 requires a 17 amendment, not a
quiet addition here (open question Q2).

### D11 Capability gating: missing capability = `forbidden`, never a silent success

- `capabilities()` returns `frozenset[Capability]`; `read` is every adapter's minimum promise.
- The three write operations need `comment` / `pull_request` / `review`; when absent they raise
  `RemoteError(forbidden)` (17 §3 "capability-gated").
- 17 §4 gives GitHub `read + comment + pull_request` (`review` deferred to M5, U31). G04 therefore
  expresses "not implemented" by **not declaring the `review` capability**; there is never
  "returns 200 but did nothing".
- The fake's capabilities are configurable; the contract tests use that to produce `forbidden`.

### D12 Fake adapter: deterministic, offline, fault-injectable

- No network, no files, no real clock: timestamps come from fixed fixture values plus a deterministic
  +1s counter per write; two fresh instances running the same sequence produce **field-for-field
  identical** results.
- Fixtures: `FakeDataset.demo()` (2 branches + 1 tag, a recursive tree, a README, 5 commits enough
  for 3 pages, 2 PRs + 2 issues, marker-bearing comments, one review) and `FakeDataset.empty()`
  (a repository shell only).
- Fault injection: `plan_fault(kind, op=None, retry_after=None, count=1)`, consumed at operation
  entry; `expire_auth()` / `restore_auth()` produce `auth`; `set_capabilities(...)` produces
  `forbidden`. All 7 kinds therefore have reproducible scenarios (the contract test is parameterised
  over the enum).
- `postComment` is idempotent (17 §4): when `MarkerEnvelope.marker` already appears in an existing
  comment, that comment is returned and nothing is added. This is the adapter-side "retry does not
  duplicate" contract that G04 reuses.
- The fake **does not impersonate GitHub**: PR and issue numbers get separate namespaces (real GitHub
  shares them). The divergence is stated in `fake.py`'s docstring; G03's GitHub adapter maps the
  shared namespace.

### D13 `remote/` is an IO-free leaf package in this slice

All 5 new files are registered in `scripts/gate-layers.py`'s `LAYERS`:

| File | Layer | May import | Forbidden |
|---|---|---|---|
| `remote/types.py` | L0 | stdlib | any `postel_studio` package, `fastapi`, `subprocess`, `sqlite3`, `socket` |
| `remote/errors.py` | L0 | stdlib | same |
| `remote/pagination.py` | L0 | stdlib + `remote.errors` | same |
| `remote/adapter.py` | L1 | `remote.{types,errors,pagination}` | any upper package / framework / IO |
| `remote/fake.py` | L1 | `remote.{types,errors,pagination}` | same |

"IO-free" is not a slogan: a contract test AST-scans the 5 source files and fails if `pathlib` /
`socket` / `urllib` / `http` / `requests` / `httpx` / `subprocess` / `sqlite3` is imported. G02 (the
real adapter) will have network access — that table is then re-decided per `02-layers`, it is not
loosened here.

### D14 This slice does not wire the app / WS / storage

`remote/` has no caller: it imports no `api`, is imported by no `api`, and never touches
`state.db`. Wiring starts in G02. Consequently this slice adds **no** WS method (07 untouched), no
new error code (D7 only projects existing ones) and no page.

## Boundary matrix (enumerated from the data model/protocol, not the happy path)

| Dimension | States that must be covered | Assertion covering it |
|---|---|---|
| credential | valid / expired or missing | `auth` scenario + same op succeeds after `restore_auth()` |
| capability | all / read-only / no `review` | each of the 3 write ops gets `forbidden`; reads still work when read-only |
| object existence | present / missing PR number / missing issue number / missing ref / missing path / missing README | each `not_found` (6 scenarios) |
| cursor | first / middle / last page / empty result / foreign cursor / malformed cursor / version mismatch | full iteration neither repeats nor drops; last three `conflict` |
| empty repository | 0 refs / 0 PRs / 0 issues / 0 comments / 0 reviews | empty tuples + `Page(items=(), next_cursor=None)`, no error |
| raw body | plain text / leading bot marker / inline mention marker / **markers inside a fenced code block** / empty body | byte-for-byte equality, markers neither stripped nor rendered |
| write operations | new comment / same-marker retry / new PR / duplicate PR / three review events | retry returns the same comment; duplicate PR = `conflict`; review state mapping |
| timestamps | fixed fixture value / incremented by writes | first read = fixture value; after write +1s; two fresh instances equal |
| error object | each of the 7 kinds / `rate_limited` with and without `retry_after` | all kinds producible; illegal combination raises `ValueError` at construction |

## Acceptance → test mapping

| Acceptance | Test |
|---|---|
| 1 · the 12 types match 17 §2 field by field | `tests/test_remote_types.py::test_doc17_type_fields_match_the_dataclasses` (parses `17-remote-protocol.md` §2), `::test_extra_types_are_registered` |
| 1 · D3 body/raw_body identity | `tests/test_remote_types.py::test_comment_body_is_the_raw_body`, `tests/test_remote_contract.py::test_marker_bodies_pass_through_byte_for_byte` |
| 2 · all 15 operations have tests | `tests/test_remote_contract.py::test_every_adapter_op_has_a_contract_test` (Protocol reflection vs the contract table) + one `test_op_*` per operation |
| 2 · write ops capability-gated | `::test_write_ops_are_capability_gated` (parameterised over the 3 write ops) |
| 3 · 7 kinds have scenarios | `tests/test_remote_errors.py::test_taxonomy_matches_doc17`, `::test_every_kind_maps_to_a_documented_app_code`, `tests/test_remote_contract.py::test_every_error_kind_is_produced_by_a_fake_scenario` |
| 3 · `retry_after` invariant | `tests/test_remote_errors.py::test_retry_after_only_on_rate_limited` |
| 4 · five pagination states | `tests/test_remote_pagination.py::*` + `tests/test_remote_contract.py::test_pagination_visits_every_item_exactly_once` / `::test_foreign_cursor_is_conflict` / `::test_malformed_cursor_is_conflict` |
| 5 · deterministic / offline | `::test_two_fresh_adapters_produce_identical_results`, `::test_remote_package_has_no_io_imports` |
| 6 · marker pass-through (reverse injection) | `::test_marker_bodies_pass_through_byte_for_byte` (09 §2.1 injections: the three G01 rows in `tests/test_reverse_checks.py`) |
| 7 · gates / codemap / layers | `bash scripts/check.sh all` + §7 evidence; the 5 `LAYERS` registrations are enforced by the gate itself and `tests/test_gate_layers.py` |

## Files touched

- new `src/postel_studio/remote/{__init__,types,errors,pagination,adapter,fake}.py`
- new `tests/test_remote_{types,errors,pagination,contract}.py`
- new `docs/codemap/03-modules/remote.md`; edits to `docs/codemap/README.md` (reading tree),
  `docs/codemap/03-modules/README.md` (5 line-count rows), `docs/codemap/02-layers.md` (new package
  and its allowed edges)
- edit `scripts/gate-layers.py` (5 `LAYERS` registrations)
- edit `tests/test_reverse_checks.py` (3 G01 injections)
- new this document

## Prohibitions

- Do not invent error codes (D7) or change 07 §1.3.
- Do not parse/serialise markers and do not render Markdown (D3; that is G05).
- Do not import `api` / `web` / `storage` / `gitops` / `domain`; no IO (D13).
- No network, no persistence, no new WS method, no page changes (D14).
- Do not bring `CommitSummary` / `listBranches` (15 §3.2's old names) into the code (D2).
- Do not add a "merged" state or field (D10; amend 17 first).

## Not done / not verified

- **Not done**: GitHub adapter and real HTTP (G02–G04), local git adapter (G06), marker
  parse/render/trust (G05), cross-adapter conformance runner (G07), ETag caching and retry budgets
  (G02/G04), vault tokens (G02). G01's fake guarantees PRP semantics, not platform quirks.
- **Not verified**: real GitHub behaviour (no network), real UI (no page), the 07 remote-code gap
  (D7 is a projection, left to G02/G04).

## Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | Merge `FileContent` and `Readme` into one `TextFile {path, text}` | G02 | keep both (same shape), merge when 17 is amended |
| Q2 | How should a merged PR be expressed (`PullRequest.state` in 17 §2 has no `merged`) | G03 | only `open`/`closed`; showing "merged" requires amending 17 first |
| Q3 | Should 07 §1.3 gain remote-specific codes (`REMOTE_AUTH_REQUIRED`, `REMOTE_RATE_LIMITED`, …) | G02/G04 | project onto existing codes per D7; the text layer uses `RemoteError.kind` |
| Q4 | 17 §3 gives `listComments` / `listReviews` no cursor, GitHub truncates long lists | G03 | return everything (D9); amend 17 additively if needed |
| U31 | Whether `submitReview` reaches the remote write path before M5 | G04 | interface declares it and the fake implements it; GitHub does not declare the `review` capability |

## 7. Executable evidence

> Every number below is pasted from a real run (09 §3.4), not remembered. Commands are stable; run
> them from the worktree root. The numbers come from the branch rebased onto `main` = `f8be1da`
> (R01 runtime merged), which is the head reviewed for merge.

```bash
# 1) 09 §1.1: the repo's own guard accepts this slice as spec-first (PR #49 added wave-1 names)
python3 scripts/check-spec-first.py; echo "rc=$?"
```

```text
base: f8be1dabccf0ed19c9e63caede18bcbd833a76d3  head: 13c7494818678512402df67aa787ea53d90f4127
first commit: 760a5ffa3c docs(g01): spec for PRP types, adapter interface and fake adapter
spec files in first commit: ['docs/design/issues/G01-prp-adapter.md']
✅ 09 §1.1 spec-first OK
rc=0
```

```bash
# 2) contract tests (the core of this slice)
uv run python -m pytest --no-cov tests/test_remote_types.py tests/test_remote_errors.py \
  tests/test_remote_pagination.py tests/test_remote_contract.py
```

```text
149 passed in 0.24s
```

```bash
# 3) every operation / every error kind is covered (reflection + parametrised scenarios)
uv run python -m pytest --no-cov tests/test_remote_contract.py \
  -k "every_adapter_op or every_error_kind or every_kind_has"
```

```text
9 passed, 72 deselected in 0.03s
```

```bash
# 4) offline and deterministic
uv run python -m pytest --no-cov tests/test_remote_contract.py \
  -k "no_io_imports or identical_results or nothing_outside or import_nothing"
```

```text
4 passed, 77 deselected in 0.04s
```

```bash
# 5) 09 §2.1: the 7 reverse injections that touch PRP-adjacent code (4 from R01 + 3 from G01)
uv run python -m pytest --no-cov tests/test_reverse_checks.py -k "R01 or G01"
```

```text
7 passed, 97 deselected in 1.26s
```

```bash
# 6) full gate
bash scripts/check.sh all; echo "rc=$?"
```

```text
=== lint ===
✅ lint
=== format ===
✅ format
=== types ===
✅ types
=== test ===
Required test coverage of 60.0% reached. Total coverage: 89.11%
954 passed in 134.27s (0:02:14)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 81 / 内联行号 92 / 模块符号行 495 / 模块符号跳过 60 / 符号行 15 / 行数表 34 / 链接 399 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（43 个模块，43 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
✅ secrets

质量门禁全部通过
rc=0
```

```bash
# 7) layer gate alone (the 5 G01 registrations next to R01's runtime registrations)
uv run python scripts/gate-layers.py
```

```text
✅ 层依赖门禁通过（43 个模块，43 条登记）
```

## Budget

`src/` gains 5 files (no cap, D26; reviewability is the rule). Tests and docs do not count. The full
`git diff --stat` is pasted in the PR body.
