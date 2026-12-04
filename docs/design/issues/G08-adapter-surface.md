# G08 · Adapter surface extension: `listForks` + `submitReview`

- **Milestone** M5 · **Depends on** G01, G04, G06, G07 · **Lane** B / remote
- **User path**: two repository pages that M5 needs are blocked on the seam, not on the pages.
  `U31` (approve / request changes on a remote PR) needs a **review write** that a real platform
  answers; `U04-S44` (the Insights forks sub-page) needs a **fork read**. Before this slice both pages
  could only say "这个适配器不暴露它" because the interface could not express the operations at all.
  After it, a page asks `RepoRef.capabilities` whether the bound adapter can do the thing and either
  shows the action or says honestly that this adapter does not expose it — no probing, no fake list.

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g08-adapter-surface` (09 §1.1), enforced by
`scripts/check-spec-first.py` (`G` is a wave-1 slice prefix). Evidence (conformance report tail,
red-before output) is pasted in a follow-up `docs(g08):` commit **after** it was produced (09 §3.4).

## Background

Doc 20 §2 deferred `U31` to M5: "`submitReview` in scope → deferred; comments + PR creation only".
The frozen interface (`remote/adapter.py`) already **declares** the operation and G01 froze its
capability — what is missing is (a) an implementation that really talks to GitHub and (b) the honest
capability declaration; today the GitHub adapter refuses `submit_review` because it never declares
`review`. Forks are missing in every direction: no type, no operation, no capability, no fixture.

The slice is therefore small but two-sided:

- **one new read** + its returning type, capability and three implementations (GitHub / local /
  fake), plus the conformance case the G07 suite needs so a fourth adapter cannot skip it;
- **the review write becomes real** on GitHub, keeps refusing honestly on the local adapter, and
  gains a call shape the U31 page can build without positional-argument guessing.

Nothing else changes: 14 of the 15 frozen operations keep their declaration byte for byte, the
7-kind error taxonomy is untouched, and no page, RPC handler or storage code is edited here.

## 1. Decisions

### D1 — `list_forks` is a paginated read, shaped like `list_pull_requests`

```python
def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]: ...
```

`Page[ForkSummary]` rather than `tuple[ForkSummary, ...]` because forks are the one list here that a
popular repository can make long, and GitHub documents `per_page`/`page` + `Link` for it. The
convention is not invented: `list_pull_requests` / `list_issues` / `list_commits` are exactly this
shape (optional `Cursor`, `Page` result, cursor **bound to the query** so a foreign cursor is
`conflict`). `list_comments` / `list_reviews` stay tuples because doc 17 §3 gives them no cursor
(G01 D9); forks are not in that set.

Consequence: `READ_OPS` grows to 13 (12 + `list_forks`), `WRITE_OPS` stays 3, so the interface is
**16 operations**. `tests/test_remote_contract.py` reconciles that count against the Protocol by
reflection — adding the op without a contract entry fails.

### D2 — `ForkSummary` is the PRP shape, not a GitHub fork payload

```python
@dataclass(frozen=True, slots=True)
class ForkSummary:
    id: str  # opaque platform id of the *fork repository* (D5: never parsed)
    owner: str  # the fork owner's login
    name: str  # the fork's repository name
    url: str  # canonical web URL a human can open (the list is a navigation surface)
    created_at: str  # ISO-8601 UTC, YYYY-MM-DDTHH:MM:SSZ (G01 D4)
```

Five fields is the whole of what the forks sub-page renders (who forked, what it is called, when,
and a link to open it). It is deliberately **not** the GitHub object: `node_id`, `forks_count`,
`license`, `parent`, `permissions` are platform payload, and copying them would make two adapters
disagree about a type the app core reads. A field a page needs later is a one-line addition to this
dataclass plus doc 17 §2 — the `ForkSummary` shape is the seam's, not GitHub's.

`url` is a *string* and the adapter does not validate its scheme (GitHub always returns `https`); the
renderer owns presentation, and PRP has never carried protocol knowledge (17 §1).

### D3 — `submit_review` takes a `ReviewSubmission` value object

```python
@dataclass(frozen=True, slots=True)
class ReviewSubmission:
    event: ReviewEvent  # approve | request_changes | comment (G01 D10)
    body: str  # the text the user typed — the marker is the caller's job (D6)


def submit_review(self, number: int, review: ReviewSubmission) -> Review: ...
```

The frozen declaration was `submit_review(number, event, body)`. It changes shape here, and that is
the one non-additive edit in the slice; the reason is not taste:

- it makes the operation consistent with its sibling `create_pull_request(params)`, which already
  takes a frozen params object (G04 D4) — one write op taking a value object and another taking two
  positionals is a trap for the next adapter author;
- `event` and `body` are both strings, so positional order is silently swappable at every call site
  (`submit_review(1, "note", ReviewEvent.COMMENT)` type-checks after a cast and posts garbage);
- the U31 page builds this object once from its dialog state (`approve` / `request_changes` /
  `comment` + the textarea), and the RPC layer will forward one field, not a packed pair.

`ReviewEvent` values are unchanged; `ReviewSubmission` is registered as an **extra type** the way
`CreatePullRequestInput` is (G01 D2) — doc 17 §2 names types the interface *returns*; this one is an
argument shape, so it is registered in `EXTRA_TYPES` and exported from the package root instead of
being spliced into the doc's type list.

### D4 — Capabilities: `FORKS_READ` (new literal) and `REVIEW_WRITE` (an alias, not a second bit)

```python
class Capability(StrEnum):
    READ = "read"
    COMMENT = "comment"
    PULL_REQUEST = "pull_request"
    REVIEW = "review"
    REVIEW_WRITE = "review"  # alias of REVIEW: the M5 plan's name for the same flag
    FORKS_READ = "forks_read"
```

`FORKS_READ = "forks_read"` is a genuinely new flag and is added to doc 17 §2's capability line.

`REVIEW_WRITE` is the name the M5 plan uses for "this adapter can submit a review". The bit it gates
already exists: doc 17 §2 froze `review` as the review-write capability, and G01 D11 built
`WRITE_OP_CAPABILITY` on it. So `REVIEW_WRITE` is declared as an **enum alias of the same value**
(`Capability.REVIEW_WRITE is Capability.REVIEW`): the name the plan asked for exists, the wire
literal stays `review`, `list(Capability)` and the doc-17 value set gain exactly one member
(`forks_read`), and a page cannot end up checking one flag while an adapter guards the other. A test
pins the identity so a later rename cannot split them.

**Why capabilities instead of a boolean on the adapter.** A page must answer "can this adapter do
it" *from data it already has*, before showing a button: `RepoRef.capabilities` already travels to
the UI (17 §1, G02), is what hides unsupported tabs today, and is static (never fails). A
`supports_forks: bool` property would be a second switch beside the enum with no place in that
payload — the page would have to probe the adapter (an extra call, and for a real adapter a network
round trip) to learn something that is a property of the platform. Two switches also invite the
classic split: the boolean says yes, the gate guards on the enum.

**Why not probe with `try: list_forks() except forbidden`.** Asking the question would *do work*:
on a real adapter that is a request (and a failure to log), on the local adapter it must not touch
git at all. The refusal has to be answerable without calling, which is exactly what a flag is.

### D5 — Forks is the first **capability-gated read**, and that asymmetry is deliberate

Doc 21 §1.2 says reads have no capability gate: every adapter returns an honest empty page when the
platform has no such object. Forks break that rule on purpose, and the distinction is the reason:

- an empty page means **"this repository has no forks"** — a true statement about a platform object
  the adapter can see (a local repository really has no pull requests; `Page.empty()` is honest);
- a local git repository has **no fork relationship at all**. Returning `[]` would be a claim it
  cannot make ("0 forks"), and on any page that renders it, an invented zero reads as a fact.

So the honest answer is "this adapter does not expose a fork list", and that answer is a typed
refusal: `list_forks` calls `require_capability(..., FORKS_READ)` first and raises
`RemoteError(forbidden)` — the same `PERMISSION_DENIED` projection the writes use — **before** any
git subprocess or HTTP request. The 12 universal reads are unchanged and keep their empty/`not_found`
degradation.

`OPTIONAL_READ_OPS` in `remote/adapter.py` is the fact source for this class of operation (op →
capability), mirroring `WRITE_OP_CAPABILITY`, so a future optional read cannot ship ungated by
accident and the conformance runner can enumerate it.

### D6 — Marker discipline: the adapter carries the body, it never edits it

The body of a review is **the text the user typed**. The Bot's invisible marker is appended by the
caller (G05's serialiser owns markers, doc 14 §2) before the body reaches the adapter; the adapter
sends the body verbatim and normalises nothing on the way back. Concretely:

- no marker is added, stripped, moved or re-serialised by the adapter;
- the JSON encoding is the transport's, not a rewrite: after decoding, the wire `body` field equals
  the caller's string byte for byte;
- a hostile body — `<postel-…>` markers, a `javascript:` link, CRLFs, a fenced block, a 4000+
  character text — is the *normal* case for this seam, not an edge: the adapter's contract is that it
  changes nothing, so escaping (`&lt;`, `&amp;`, entity encoding) is a defect, and the conformance
  case below proves it reaches the wire and returns unchanged.

### D7 — Error mapping: the frozen 7 kinds, nothing invented

| Operation | Situation | Kind |
|---|---|---|
| `list_forks` | adapter does not advertise `forks_read` | `forbidden` (before any request) |
| `list_forks` | repository gone / token cannot see it (404) | `not_found` |
| `list_forks` | credential rejected (401) | `auth` |
| `list_forks` | rights refused (403), 429 / secondary limit | `forbidden`, `rate_limited` (+`retry_after`) |
| `list_forks` | no reply after one retry; malformed payload | `network`, `platform` |
| `submit_review` | adapter does not advertise `review` | `forbidden` (before any request) |
| `submit_review` | PR does not exist (404) | `not_found` |
| `submit_review` | duplicate refusal / invalid review (409/422) | `conflict` |
| `submit_review` | 429 | `rate_limited` (+`retry_after`, honoured, bounded) |
| `submit_review` | no reply at all | `network` — the review **may have landed**; no automatic retry |

The GitHub adapter reuses `github/errors.py` (`raise_for_response`) and the existing retry budget
(`github/retry.py`) for both: there is no second error vocabulary in this slice. A review has no
idempotency key on GitHub (there is no "look up my review by marker" pre-flight in the frozen
interface — no `MarkerEnvelope` argument), so an ambiguous transport failure is reported as
`network` and the caller must refresh the review list, exactly like `create_pull_request`
(doc 21 §1.6). `list_forks` is a GET: it is retried once at the transport boundary like every other
read.

## 2. Platform truth after this slice

| Adapter | Capabilities | `list_forks` | `submit_review` | Conformance skips |
|---|---|---|---|---|
| `remote/fake.py` | `read + comment + pull_request + review + forks_read` | deterministic 3-fork fixture | echoes the submission | none |
| `remote/local.py` | `read` | `forbidden` (no git, no network) | `forbidden` | as before + 2 (forks, review read-back) |
| `remote/github/` | `read + comment + pull_request + review + forks_read` | `GET /repos/{o}/{r}/forks` | `POST /repos/{o}/{r}/pulls/{n}/reviews` | **none** (U31's skip disappears) |

The GitHub adapter's `expected_skips` becomes empty: this slice is what retires the last documented
exception of the M3 suite. The local adapter keeps its shape and gains two more *declared* skips
with reasons — the suite still refuses an undeclared skip and a stale one (G07 D4).

## 3. Boundary matrix (what this slice does **not** touch)

| Area | Why not |
|---|---|
| `web/**` | U31 and U04-S44 are separate slices (M5 plan §2); this slice has no page code |
| `api/runs.py`, RPC handlers | U31 owns the RPC surface; `RepoService.submit_review` keeps its existing signature and builds the value object internally |
| `storage/**`, schema v14 | U21a owns the migration; nothing here is persisted |
| the 14 other operations, the 7 error kinds, the cursor codec | frozen; G08 is additive there and a rename would be a protocol change |
| the conformance **checks** for existing families | extended, never weakened; the skip contract still fails both ways |

`RepoService` gains the value-object construction at its existing call site (three lines) so the
adapter protocol and the app-facing service do not disagree about what `submit_review` takes.

## 4. Acceptance criteria

1. **Two operations on the interface.** `list_forks(page) -> Page[ForkSummary]` and
   `submit_review(number, ReviewSubmission) -> Review` exist on `RemoteAdapter`, are in `READ_OPS` /
   `WRITE_OPS`, and have a contract test each (the reflection test proves no op can be added
   silently).
2. **Capabilities.** `Capability.FORKS_READ` and `Capability.REVIEW_WRITE` exist;
   `REVIEW_WRITE is REVIEW` (one bit, pinned by a test); doc 17 §2's capability line lists
   `forks_read`; `GITHUB_PLATFORM_CAPABILITIES` and `ALL_CAPABILITIES` declare both;
   `LocalGitAdapter` declares neither and its `RepoRef.capabilities` agrees.
3. **GitHub implements both** over the real loopback server: `GET /repos/{o}/{r}/forks` (paginated,
   `Page` + cursor) and `POST /repos/{o}/{r}/pulls/{n}/reviews` (event mapping, JSON body, the
   shared status→kind table, the shared retry budget). Wire-level tests assert the exact request
   path, method, and body.
4. **Local refuses through the capability, not through fake data.** `list_forks` raises
   `forbidden` and never runs `git` (proven by the subcommand allowlist plus a "no process is
   spawned" test); `submit_review` likewise. No `Page.empty()`, no invented review.
5. **Fake returns deterministic data** (three forks, fixed timestamps/ids, paginated at the fixture
   page size) and echoes a submitted review, so the two page slices can be tested offline.
6. **Conformance cases**: a `forks_read` check (positive walk + pagination when the page fills +
   determinism), the `write_honesty:submit_review` check now running on GitHub, a
   `raw_body_preservation:review` check with the hostile body, and a capability-gating extension
   that proves the unsupported adapter refuses **without a request** (counting transport) and
   **without a subprocess**. A deliberately lying double ("advertises `forks_read`, returns an
   invented empty page") must fail the named check.
7. **Docs**: doc 17 §3/§4 amended (operation list, endpoints, capability literals); doc 21's operation
   table, capability paragraph and one line on why the review write is gated; the codemap page,
   and one append to `docs/codemap/06-pitfalls.md` for the trap this slice hit.
8. `bash scripts/check.sh all` green; `parity` not needed (no `web/` change); no page code touched.

## 5. Acceptance → test map

| # | Evidence |
|---|---|
| 1 | `tests/test_remote_contract.py` (op table + reflection), `tests/test_local_contract.py` (same table, local adapter) |
| 2 | `tests/test_remote_types.py` (enum + doc-17 reconciliation), `tests/test_github_adapter.py` (platform set), `tests/test_local_contract.py` (local declares neither), `tests/test_g08_adapter_surface.py` (alias identity) |
| 3 | `tests/test_g08_adapter_surface.py` (wire shape, event mapping, error mapping, pagination) |
| 4 | `tests/test_g08_adapter_surface.py` (local: `forbidden`, no subprocess), `tests/test_local_adapter.py` |
| 5 | `tests/test_g08_adapter_surface.py` (fake determinism + echo), `tests/conformance/profiles.py` facts |
| 6 | `tests/conformance/checks.py` (`forks_read`, `raw_body_preservation:review`, gating), `tests/test_conformance.py` (registry parity, skip contract, lying double), `tests/test_reverse_checks.py` (append-only injections) |
| 7 | `docs/design/17-remote-protocol.md`, `docs/design/21-prp-adapter-seam.md`, `docs/codemap/03-modules/{remote,github}.md`, `docs/codemap/06-pitfalls.md` |

## 6. Rejected alternatives

| Alternative | Why not |
|---|---|
| `supports_forks: bool` on the adapter instead of a capability | a second switch beside the frozen enum; it cannot travel to the page through `RepoRef.capabilities` (the payload the UI already reads), so the page would have to probe — the thing the capability exists to avoid |
| Overload `list_pull_requests` with a `kind="forks"` argument | two objects with nothing in common behind one signature: different type, different endpoint, different pagination semantics. The next platform would answer it wrongly for one of the two |
| `list_forks() -> tuple[ForkSummary, ...]` | GitHub paginates forks; a tuple forces the adapter to fetch-all internally (an unbounded loop, capped by `max_pages` and then an error — the thing G01 D8's cursor exists to avoid) |
| A distinct `review_write` literal beside `review` | two literals for one gate: an adapter guarding `review` and a page checking `review_write` disagree in the one direction that matters (the page shows the button, the adapter refuses) |
| Keep `submit_review(number, event, body)` | see D3: two same-typed positionals, inconsistent with `create_pull_request(params)` |
| `list_forks` returns `Page.empty()` on the local adapter | an invented "0 forks" is exactly the silent-fake-data class the seam exists to prevent (G01 D11); `forbidden` is the honest answer, and it is what the page's copy says |
| Make `submit_review` marker-idempotent on GitHub | no pre-flight lookup exists in the interface (no `MarkerEnvelope` argument = no marker to look for); adding one would change the frozen declaration and blur "the caller owns markers" (D6) |
| Let the adapter escape or sanitise the review body | markers are identity evidence and a review body is user text; escaping it breaks the prefix rule the read side depends on, and `javascript:` links are the renderer's problem (G05), not the seam's |

## 7. Open questions

| # | Question | Default until resolved |
|---|---|---|
| Q1 | Should `ForkSummary` carry a `clone_url` / `pushed_at` for U04-S44's table? | no; add when the page needs it (one field + doc 17 §2 line) |
| Q2 | Does U31 need a same-instance "write then list" test (doc 21 Q6)? | this slice does not claim it — reviews are append-only and `list_reviews` is uncached by the ETag path; U31 should still add the test if it reads on the same instance |
| Q3 | Should the local adapter ever expose a fork list from `git remote -v`? | no: a remote name is not a fork; that would be invented data |
| Q4 | Who exposes `list_forks` to the pages (U04-S44)? | **not this slice**: `RepoService` has no fork read yet. U04-S44 owns the read path (one `RepoService.list_forks` + its RPC frame) the same way U31 owns the review RPC; the adapter, its capability and the fake are ready behind it |
| Q5 | Should `RepoService.submit_review` forward `ReviewSubmission` instead of building it? | no for now: the app-facing `(number, event, body)` signature is what the U31 RPC will wire, and changing it here would move a shape another slice owns. Recorded so the next slice can decide with the page in hand |