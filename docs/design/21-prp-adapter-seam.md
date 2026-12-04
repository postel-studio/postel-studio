# 21 · PRP adapter seam: adding a Gitee/GitCode adapter

**Status:** design note (G07), 2026-11-30. Authority: [17 §2–§4](17-remote-protocol.md) are the
protocol; this page is the implementer-facing **how** for a new remote platform. No Gitee/GitCode
code is shipped — G07 only makes the seam testable and writes down what "done" means.

The seam already has three implementations and one gate:

| Adapter | Capabilities | Data | Conformance |
|---|---|---|---|
| `remote/fake.py` (G01) | `read + comment + pull_request + review + forks_read` | all four object families + forks | reference profile, all checks green |
| `remote/local.py` (G06) | `read` only | repository only (no PR/issue/review/comment/fork data) | green, seven documented skips (17 §4.1) |
| `remote/github/` (G02/G04/G08) | `read + comment + pull_request + review + forks_read` | all four + forks; the review write is implemented (U31 landed) | green, **no** skip left |
| **future Gitee/GitCode** | decided by the platform | decided by the platform | must be green before it ships |

The gate is `tests/conformance/`: one reusable runner, one `AdapterProfile` per platform. A new
adapter is done when its profile is green — not when its happy path works.

## 1. What a new adapter must implement

Gitee and GitCode are **new PRP adapters, not new UI paths** (17 §1). The UI keeps hiding
unsupported tabs from `RepoRef.capabilities`; it never sees a platform-shaped object.

### 1.1 Operations

The adapter implements `postel_studio.remote.adapter.RemoteAdapter` — **13 reads + 3 writes**
(units of behaviour are defined by 17 §3; the G01 rulings in
[`issues/G01-prp-adapter.md`](issues/G01-prp-adapter.md) freeze the signatures):

| Kind | Operations | Contract |
|---|---|---|
| Read (unconditional) | `getRepo`, `listRefs`, `getTree(ref)`, `getFile(ref, path)`, `getReadme(ref)`, `listCommits(ref, page)`, `listPullRequests(state, page)`, `getPullRequest(number)`, `listComments(number)`, `listIssues(state, page)`, `getIssue(number)`, `listReviews(number)` | return the frozen PRP types of 17 §2, never a platform payload; nullability/honest-empty behaviour is part of the contract |
| Read (**optional**, capability-gated) | `listForks(page)` | requires `forks_read`; an adapter without it raises `forbidden` — **not** an empty page, because "0 forks" is a fact a platform that cannot see forks may not assert (17 §4.3, G08 D5) |
| Write (capability-gated) | `postComment(number, body, markerEnvelope)`, `createPullRequest({head, base, title, body, draft})`, `submitReview(number, {event, body})` | first call `require_capability`; a missing capability is the normalised `forbidden`, never a silent no-op |

Four non-negotiables that are cheap to get wrong:

1. **Raw text stays raw.** `Comment.raw_body` and `Readme.text` are byte-for-byte what the platform
   returned — no Markdown rendering, no HTML escaping, no line-ending normalisation. Markers
   (`<postel-b-…>`, `<postel-m-…>`, doc 14) only exist in raw bodies; rendering belongs to G05.
2. **Ids are opaque strings.** Never parse a platform id; numbers are ints because they are the
   addressing key (PR/issue number); timestamps are ISO-8601 UTC `YYYY-MM-DDTHH:MM:SSZ`.
3. **The adapter owns the platform.** GitLab-style REST differences, HTML bodies, `state` spellings
   and pagination links are normalised inside the adapter; the app core sees only PRP.
4. **Capability flags are static and honest.** `capabilities()` must not fail before auth, and
   `getRepo().capabilities` must agree with it. Not declaring a capability is how an adapter says
   "not implemented" (G01 D11) — there is no other switch.

### 1.2 Capabilities

`read | comment | pull_request | review | forks_read` (17 §2; `forks_read` is G08's addition). Rules:

- `read` is mandatory for every adapter.
- `comment` unlocks `postComment`; `pull_request` unlocks `createPullRequest`; `review` unlocks
  `submitReview`; `forks_read` unlocks `listForks`. A capability must have an **observable effect**
  through the read surface, and an absent capability must raise `forbidden` **before the request** —
  the conformance runner asserts both directions.
- **`submitReview` is gated, never always-on**: a review is a state-changing write that can block a
  merge, and the page has to *hide* approve / request-changes from `RepoRef.capabilities` rather than
  show a button that fails. An always-on operation forces the page to probe the adapter (a network
  call on a real platform) or to fail only after the user typed their review; the flag is also what
  makes the local adapter's "no review store" honest instead of an invented review. Note that
  `review` **is** the review-write capability (it always was): the M5 plan's `REVIEW_WRITE` name is
  an alias of that same bit in the enum, so a page and an adapter cannot check different flags.
- **`forks_read` is the one gated read.** The other reads stay unconditional because "the platform
  has no such object" (empty page / `not_found`) is a true statement every adapter can make; a local
  git repository has no fork relationship at all, so an empty fork page would be an invented fact.
- Per-platform exceptions are allowed, but they are data with a reason (see §3). GitHub's `review`
  absence (U31) and the local adapter's read-only shape (17 §4.1) are the shipped precedents.
- Reads have no capability gate **except the optional one above**. A platform that genuinely has no
  issues/PRs must still implement those reads: return an empty `Page` for the lists and `not_found`
  for by-number lookups. Never fabricate objects.

### 1.3 Errors

Every failure is one of exactly seven `RemoteErrorKind` values (17 §3):

`auth | forbidden | not_found | conflict | rate_limited | network | platform`

| Kind | When | Adapter note |
|---|---|---|
| `auth` | credential missing/expired/rejected | one refresh + retry at the **service** layer, not inside the adapter |
| `forbidden` | the platform refuses rights, **or** the adapter lacks the capability | capability refusals must be raised before any request |
| `not_found` | object/ref/path does not exist | also for "the platform has no such object" reads |
| `conflict` | duplicate/unsuccessful state change, **or** a cursor from another query | malformed/foreign cursors are `conflict` (restart from page one) |
| `rate_limited` | HTTP 429 / quota | must carry `retry_after > 0`; bounded retry budget, honour `Retry-After` |
| `network` | no reply at all (timeout, connection reset) | after a write it is ambiguous: look the marker up before retrying a comment |
| `platform` | malformed payload, unexpected status, unrepresentable content | never invent a new kind; the taxonomy is closed |

Rulings: no new error kinds, no 07 §1.3 changes (09 §2.2); `retry_after` is legal only on
`rate_limited`; `auth`/`forbidden`/`not_found`/`conflict`/`platform` are not automatically retried;
`rate_limited`/`network` may be (reads and marker-idempotent writes only — never a PR create).

### 1.4 Cursors

Pagination is adapter-owned (17 §3). The cursor is an **opaque string**; callers only replay it into
the same operation with the same parameters. The hard part is not encoding, it is **binding**:

- the cursor must be bound to the query that produced it (op + parameter fingerprint);
- a foreign cursor (another op, another ref/state filter) and a malformed cursor both raise
  `conflict` — never "serve a different window";
- the cursor codec must be deterministic (same query + offset → same cursor);
- `postel_studio.remote.pagination` offers a ready cursor codec (`query_fingerprint` /
  `encode_cursor` / `resolve_offset` / `page_of`) that satisfies all of this; adapters may roll their
  own format, but not their own behaviour.

A platform cursor (for example a `Link: rel=next` URL) is legal if it is opaque to callers and
rejects a different query: the conformance runner never inspects the cursor's payload, only its
behaviour.

### 1.5 Raw bodies and markers

- `listComments` / `getComment`-style reads return `Comment(raw_body=…)` with the platform's exact
  body text. No trimming, no escaping, no entity decoding, no line-ending conversion. The same holds
for the **review body** a `submitReview` sends and any review read back (G08 D6): the text is the
reviewer's, the Bot marker inside it is the caller's, and the adapter carries both unchanged.
- `postComment` sends the body **verbatim** (JSON `body` field exactly as given) and returns the
  created comment with the raw body read back from the platform.
- The adapter never parses, renders or re-serialises markers. It only uses
  `MarkerEnvelope.marker` as an opaque substring to find its own previous comment on retry.
- HTML/entity differences between platforms are the adapter's job to remove on the read path — a
  prefix match (`raw_body.startswith(marker)`) must work on the returned text.

### 1.6 Write idempotency by marker

Where the platform lets the adapter search comments, `postComment` must be retry-safe (17 §4):

1. before posting, look for an existing comment whose body **starts with** the marker
   (`startswith`, not `in` — a quoted marker inside a fenced code block is literal text, doc 14 §3);
2. return the existing comment unchanged (its original body wins, not the retry body);
3. on an ambiguous `network` failure after the request may have landed, look the marker up again
   before retrying; bounded attempts, honour `Retry-After`;
4. after a successful post, the comment must be readable through `listComments` (fresh read).

`createPullRequest` has no idempotency key: a transport failure is ambiguous and must raise
`network` saying the PR may exist — never retry it. `submitReview` is a state-changing write with
**no** idempotency key either (the frozen interface passes no `MarkerEnvelope`, so the adapter has no
marker to look a previous attempt up by): a lost reply is `network` saying the review may have
landed, and it is never retried automatically. A `rate_limited` answer is the one safe retry, because
it proves nothing landed.

### Q6 — adapter 侧缓存与写后读的一致性要求

G07's conformance report found a real divergence on the GitHub adapter
([G07 Q6](issues/G07-adapter-conformance.md), recorded there with a G02/G04 owner): the read cache is
adapter-owned (17 §3 — reads use `ETag`/`If-None-Match`, the adapter owns the cache keyed by
`(repo, op, params)`), but the conformance runner's write checks observe a write through
`profile.read_back(adapter)` — a **fresh** instance for server-backed adapters — so "write, then read
on the same instance" is **not** covered by the shared checks. A new Gitee/GitCode adapter must prove
it in its own tests and must satisfy the rule below.

**Hard rule:** after a successful write, a subsequent list read on the *same adapter instance* must
not be blocked by a conditional cache. A 304 may prove only that a page's **body** is unchanged; it
may **never** prove that the list ends. On a platform whose 304 does not restate `Link`/pagination
headers (GitHub does not), "cached absence of `rel=next`" is unsound — a cached "last page" verdict
can silently hide objects appended after it.

Implement **at least one** of these (the invariant is what matters, not the technique):

1. **Targeted invalidation** — a successful write drops the cached entries of the list reads it can
   extend (`listComments(number)`, …);
2. **Bypass conditional requests** for lists a write may extend, or for their terminal page;
3. **Revalidate the pagination verdict** — never derive "this is the last page" from cached headers:
   the terminal page is fetched live, and only a live 200 decides whether the list continues.

**Shipped instance fix (GitHub): C02.** The GitHub adapter is fixed by slice C02 (branch
`feat/c02-etag-staleness`, [PR #74](https://github.com/postel-studio/postel-studio/pull/74), ruling
D1): the ETag cache may vouch for a page body, never for the end of a list; non-terminal pages keep
conditional requests and 304 body reuse, the terminal page is always revalidated live, and the
fixture now models GitHub's real 304 (no restated `Link`). Acceptance tests:

- `tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page`
- `tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page`
- `tests/test_github_adapter.py::test_etag_cache_still_revalidates_only_the_terminal_page`
- `tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page`

plus a C02 reverse-injection row in `tests/test_reverse_checks.py`. A future adapter must add the
equivalent same-instance "write then list" tests — the shared runner will not catch this class of bug
for it.

## 2. What the conformance runner enforces

`tests/conformance/` runs the same 12 checks for every profile; a check that does not apply raises a
**declared** skip. A new adapter supplies `AdapterProfile` data, not new checks.

| Check id | What it catches |
|---|---|
| `capabilities` | over/under-advertising; `getRepo().capabilities` drifting from `capabilities()` |
| `read_surface` | reads returning platform shapes; present objects missing; absent objects fabricated or erroring the wrong way |
| `error_normalisation` | a raw exception, a wrong kind, a missing `retry_after`, a kind missing from the profile's reachable/unreachable split |
| `cursor_query_binding` | foreign/malformed cursors silently serving another window |
| `pagination` | repeats, drops, wrong order, non-deterministic chains, cursors that never advance |
| `forks_read` | a declared `forks_read` returning an invented empty page (or one flat page, or the wrong order): the fixture spans pages, so the walk must advance a cursor, and a foreign cursor must be `conflict` |
| `raw_body_preservation` | HTML escaping, stripped markers, normalised line endings, `body != raw_body` |
| `raw_body_preservation:write` | a posted body stored/returned differently from what was sent |
| `raw_body_preservation:review` | a submitted review body that is escaped, trimmed, line-ending-normalised or truncated (markers, `javascript:` links and 4k of prose all have to survive) |
| `capability_gating` | a missing capability succeeding, or a refusal sent after the request — for the review write **and** the optional forks read |
| `write_honesty:post_comment` / `:create_pull_request` / `:submit_review` | claiming a capability and not producing an observable effect ("claims it but never posts") |
| `write_idempotency:post_comment` | retry duplicating a comment, or the retry body overwriting the original |

Plus the runner-level **skip contract**: the set of skipped checks must equal the profile's declared
exceptions exactly. An unexpected skip (the suite silently weakened) and a stale declaration (the
exception list no longer describes reality) both fail the run.

The suite proves itself too: `tests/conformance/doubles.py` contains deliberately lying adapters
(fabricated comment, mutated markers, raw exception, wrong kind, query-ignoring cursor, refused
declared capability) that `tests/test_conformance.py` requires the runner to reject in the named
check. Two 09 §2.1 reverse injections break the real fake adapter in the same ways and require the
conformance run to go red — the checks cannot silently stop running.

## 3. The exception list is part of the deliverable, not a weakness

The runner must not encode a false universal, so every adapter profile states:

- `capabilities` / `gated_capabilities` — what it honestly advertises (including `forks_read` when
  it can answer the fork question at all);
- `object_support` — PR / issue / review / comment presence; absent families must degrade to empty
  pages / `not_found` (the local adapter is the shipped example);
- `error_scenarios` + `unreachable_kinds` — how each of the 7 kinds is produced, or why it is
  impossible for this adapter (for example the offline local adapter can never see `network`);
- `expected_skips` — check id → reason. The runner fails an unexpected skip **and** a declared skip
  that did not happen;
- `marker_idempotency` — whether the platform's comment contract includes retry-by-marker;
- `read_back` — how to observe a write: in-memory adapters reuse the instance, server-backed
  adapters read through a fresh instance so a per-instance read cache cannot mask the platform state.

This is why the local adapter and the GitHub adapter are green for different reasons, both stated
in code: a read-only adapter is not a failed adapter, and a missing `review` write is not a skipped
contract.

## 4. Steps to add a Gitee/GitCode adapter

1. **Read the authority.** 17 §2–§4 (plus §4.3, G08's amendment for `listForks`/`submitReview`) and
   the G01/G08 spec rulings (types, signatures, error mapping).
   Decide the platform's capability set and whether any of the 12 reads must degrade to an honest
   empty state. Write the slice spec first (09 §1.1) with a boundary matrix and acceptance→test map,
   like [`issues/G06-local-adapter.md`](issues/G06-local-adapter.md).
2. **Implement the adapter in its own package**, mirroring `remote/github/`: one adapter module, one
   transport/HTTP module (the only network import), one error-mapping module; the adapter takes an
   injected `Transport` and a `token_provider` callable and never touches the vault (17 §4/§8).
   Do not add a caller or a UI path in the same slice.
3. **Write the profile builder** in `tests/conformance/profiles.py` (or in the new slice's test
   module): construction for the declared and gated shapes, fixture facts (including `forks` when the
   platform advertises `forks_read`, spanning more than one page), object support, the
   reachable error scenarios and the documented unreachable kinds, the expected skips with reasons,
   `marker_idempotency`, `read_back`.
4. **Run the runner**: `run_conformance(profile)` must report `ok`. Do not weaken a check to make it
   green; if the platform genuinely cannot satisfy one, the exception belongs in
   `expected_skips` **with a reason** — and if it is a read-set change, amend 17 first (G07 Q2).
5. **Write the real tests** the conformance runner cannot express: the platform's own wire shapes,
   auth/refresh, transport error mapping, rate-limit budget, header-based idempotency quirks,
   pagination-edge payloads. Conformance is a floor, not the whole test plan.
6. **Add the reverse injection(s)** for the new hard constraints to `tests/test_reverse_checks.py`
   (append-only) and make the conformance test one of the targets when the injection is an adapter
   lie.
7. **Register it**: codemap module page/layer table for the new source modules
   (`scripts/gate-layers.py`), doc 17 §4 amendment if capabilities or the wire contract are amended,
   and the PR evidence: the conformance report plus the per-platform test tail (09 §3.4).

## 5. Gitee/GitCode notes (not verified)

Their REST APIs have **not** been inspected for this note; 17 is the authority. Two known shapes to
verify before writing code:

- both publish a GitHub-like REST/JSON surface with OAuth tokens and per-page pagination, but the
  exact status codes, rate-limit headers, review/approval model and whether a comment body comes
  back HTML or Markdown must be measured, not assumed; the error-mapping module is where that
  measurement lands;
- comments may carry platform-rendered bodies or entity-escaped text; the adapter must return the
  body in the raw form its own `postComment` sends, because markers are matched as a prefix.

The token lives in the vault through a `token_provider`; the adapter never persists it. The platform
must be added as a *new adapter*, not as a second code path in the app core (17 §1).

## 6. Non-goals

- No Gitee/GitCode code in this slice.
- No new error kinds, no change to `RemoteAdapter`, no new reads.
- No platform-specific branches in the app core, the MCP server or the UI: capability flags only.
- No weakening of the conformance checks for a platform; documented exceptions + reasons instead.
