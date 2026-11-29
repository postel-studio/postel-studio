# G04 · GitHub write path: comments with markers, pull request creation, retry/rate limit

- **Milestone** M3 · **Depends on** G02 ([G02](G02-github-auth-read.md), merged to `main` as
  `0f72246`; [17](../17-remote-protocol.md) §2–§4/§8; [14](../14-agent-comment-markers.md) marker
  contract) · **Lane** B / remote
- **User path**: a Bot's comment and a Bot's pull request reach a real GitHub repository **through
  the user's own account**. What GitHub shows is exactly the body the Bot produced — the invisible
  `<postel-b-…>` / `<postel-m-…>` markers intact, no `@` in front of a Bot name, code fences
  untouched. Posting the same Bot message twice does **not** create a duplicate comment; a GitHub
  rate limit is waited out (bounded) instead of being retried forever or silently swallowed; and no
  GitHub token ever appears in an error message.

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g04-github-write` (09 §1.1), and
`scripts/check-spec-first.py` accepts it:

```bash
python3 scripts/check-spec-first.py; echo "rc=$?"
```

`§7 Executable evidence` is refreshed in the final commit of the branch after the implementation
ran (09 §3.4 — numbers are pasted from real commands, never remembered).

## 1. Background

G01 froze the PRP seam: 12 read + 3 write operations, the closed 7-kind error taxonomy, capability
gating via `require_capability`, and a deterministic offline fake adapter
([G01](G01-prp-adapter.md)). G02 implemented the read half over real loopback HTTP and left the
write half deliberately honest: `GitHubReadAdapter.capabilities() == {read}` and every write
operation raised `forbidden` **before** any request (G02 D8). G03 (PR/issue/review reads) was
absorbed into G02 by a plan amendment; `17 §4` is authoritative for this slice.

G04 now crosses the line the whole `remote/` package was shaped for: **writing to somebody else's
repository**. Three properties make this slice different from a REST wrapper, and each of them is
a hard constraint, not a nicety:

1. **The body is identity evidence.** Doc 14 makes the Bot identity travel as invisible markers in
   the raw Markdown body. Any normalisation between the composer and GitHub (a strip, a newline
   fold, a Markdown pass, an inserted `@`) corrupts the marker contract permanently — remote
   history is immutable by design (14 §5). So the body is sent **byte-for-byte**.
2. **A retry must not duplicate a comment.** GitHub has no idempotency key for issue comments; the
   marker in the body is the only identity we control. A network failure after the request may
   have landed is a real state (the response can be lost while the comment exists), so the write
   path is idempotent **by marker**: look the comment up before posting, and again after an
   ambiguous failure.
3. **Rate limits are a budget, not an error message.** A 429 / secondary-limit `Retry-After` must be
   honoured with bounded attempts and jitter; a non-idempotent write (PR creation) must never be
   blindly retried; and a `Retry-After` larger than the caller's budget must surface as
   `rate_limited` immediately rather than block a UI request for a minute.

## 2. Scope

**In scope**

- `src/postel_studio/remote/github/retry.py` (new, pure): the bounded retry/rate-limit policy
  (`RetryPolicy`, attempt budget, `Retry-After` handling, jitter, exponential backoff).
- `src/postel_studio/remote/github/adapter.py`: capability flags become honest and the write half
  is implemented —
  `post_comment(number, body, marker_envelope)` → `POST /repos/{owner}/{repo}/issues/{n}/comments`
  and `create_pull_request(input)` → `POST /repos/{owner}/{repo}/pulls`.
- `src/postel_studio/remote/github/service.py`: the two write operations on `GitHubService`, going
  through the same one-refresh-on-401 + one-replay rule as the reads, plus an effective
  `capabilities()` accessor.
- `tests/fixtures/fake_github.py`: real loopback `POST` routes (issue comments, pulls) that mutate
  the fixture dataset, so a retry's marker lookup sees what the first attempt created.
- new `tests/test_github_write.py`; append write-path cases to `tests/test_github_service.py`;
  3 new reverse injections in `tests/test_reverse_checks.py` (append-only — every existing entry
  stays).
- codemap: `docs/codemap/03-modules/github.md` (write ops, retry policy, symbols/lines),
  `03-modules/README.md` (line-count row for `retry.py`, refreshed numbers),
  `02-layers.md` (retry module edge/forbidden entry), `06-pitfalls.md` (one new trap),
  `scripts/gate-layers.py` (registration for `retry.py`).

**Out of scope** (explicitly not done here)

- Marker **serialisation/parsing/rendering** and deleted-Bot handling: G05. This slice only
  carries an opaque `MarkerEnvelope.marker` to the lookup; it never parses, re-serialises or
  rewrites a marker, and it never renders Markdown.
- `submitReview`: U31 stays deferred. GitHub does not declare the `review` capability and the
  operation remains `forbidden` before any request.
- OAuth flows, the vault, the account store, the read adapter: G02 owns them and they are not
  changed (except the one line of `get_repo()` that reports the *instance's* effective
  capabilities).
- UI composer (`U03`), WS methods / HTTP routes / frames / error codes (D04/U04), the local adapter
  (G06), the cross-adapter conformance runner (G07), PR comments review threads (inline comments;
  `17 §4` lists `POST /pulls/{n}/reviews` under U31, not here).
- No new dependency, no `pyproject.toml` / `uv.lock` change, no change to `runtime/`, `storage/`,
  `web/`, `security/`.

## 3. Acceptance criteria

1. **Comment creation.** `post_comment(number, body, marker_envelope)` performs a real
   `POST /repos/{owner}/{repo}/issues/{n}/comments`, returns the normalised `Comment` of the
   created object (including its platform id), and the body GitHub receives is **byte-for-byte**
   the body passed in: markers intact, CRLF/LF preserved, fenced code untouched, no Markdown
   rendering, no `@` inserted anywhere.
2. **Idempotent by marker.** A second call with the same `marker_envelope.marker` finds the comment
   the first call created and returns **it** (same platform id) instead of posting a duplicate:
   exactly one `POST` for two calls. The lookup path is `GET /repos/{owner}/{repo}/issues/{n}/comments`
   (doc 17 §4: "comment lookup by marker before posting on retry").
3. **Pull request creation.** `create_pull_request(input)` performs a real `POST /repos/{owner}/{repo}/pulls`
   and normalises the response with the same mapper as `get_pull_request`; a duplicate open PR
   (`422`/`409`) is a `conflict`; `head`/`base`/`title` are validated **before** the request
   (`conflict`, zero requests when invalid).
4. **Capability flags are honest.** The full GitHub adapter advertises
   `read + comment + pull_request` and **never** `review` (U31). A missing capability refuses with
   `RemoteError(forbidden)` **before any request** (before the lookup, before validation).
5. **Retry/rate limit per doc 17 §4.** A 429 / primary / secondary limit is honoured via
   `Retry-After` with **bounded** attempts and **positive jitter**; the wait is capped by
   `RetryPolicy.max_delay`, and a `Retry-After` beyond the budget raises `rate_limited`
   immediately. `network` is retried only where the operation is provably idempotent (a comment
   with a marker, after the lookup); a non-idempotent PR creation is **never** retried; `platform`
   (5xx), `auth`, `forbidden`, `conflict` and `not_found` are never retried.
6. **Service semantics reused.** `GitHubService.post_comment` / `.create_pull_request` go through
   the same one-refresh + one-replay on 401 as the reads; a second 401 erases the tokens and the
   account becomes `needs_reauth`. Every message that leaves the service is redacted; a token never
   appears in any error, `repr` or request URL.
7. **Tests are real.** Comment/PR creation, marker byte-equality, idempotent retry, 401→refresh+replay,
   403→`forbidden`, 422→`validation/conflict`, 429+`Retry-After`→bounded retry then
   `rate_limited`, network drop → retry policy, duplicate PR → `conflict`, no `@`, no token — all
   proven against a **real local fake GitHub HTTP server** (`127.0.0.1`), no mocked parser.
8. **Gates + codemap + reverse injections.** `bash scripts/check.sh all` green; codemap pages and
   line tables updated; `gate-layers.py` registers `retry.py`; `tests/test_reverse_checks.py` gains
   3 entries (marker byte-integrity, capability gating, token redaction) and keeps its existing 18.

## 4. Rulings D1…D10 (frozen; implementers must not change them unilaterally)

### D1 Adapter composition: the read class stays read-only, a write-capable subclass is added

- `GitHubReadAdapter` (G02) keeps its exact contract: `capabilities() == {read}` and every write
  operation `forbidden`. Its tests and the G02 #3 reverse injection stay valid **unchanged**.
- New `GitHubAdapter(GitHubReadAdapter)` in the same module implements `post_comment` and
  `create_pull_request` and advertises the **effective** set
  `GITHUB_PLATFORM_CAPABILITIES = {read, comment, pull_request}` (`review` absent, U31). It
  inherits `submit_review`, which still raises `forbidden` before any request.
- `GitHubReadAdapter.get_repo()` reports `self.capabilities()` (one-line change): a `RepoRef`
  always states the capability set of the adapter instance that produced it, so a read-only adapter
  still reports `{read}` and the full adapter reports the platform truth.
- `GitHubAdapter` accepts `capabilities=` (defaults to the platform set) and `retry_policy=` /
  `sleep=` / `rand=` injection; the reduced-capability construction is what proves D2's
  "refuse before any request".

Why a subclass instead of growing the G02 class: the read half is a shipped, tested contract; a
read-only adapter instance remains a real, honest implementation of `RemoteAdapter` (G06's local
adapter will be read+comment). Keeping it means this slice changes no existing behaviour and no
existing test, and the honest-capability rule is proven on the new class where the write code
lives.

### D2 Capability gating happens first, before any request

- Each write operation's **first statement** is
  `require_capability(self.capabilities(), <needed>, op=...)` (`post_comment` → `comment`,
  `create_pull_request` → `pull_request`, inherited `submit_review` → `review`).
- The order is normative: capability → input validation (PR) → marker lookup → request. A missing
  capability therefore produces **zero** HTTP requests, including no comment lookup. Tests assert
  the fake server's request count is unchanged.
- GitHub never advertises `review` (U31); `submit_review` stays a hard `forbidden`.

### D3 Comment body: byte-for-byte, never `@`, marker is a prefix identity

- The body is JSON-encoded as the single `body` field and GitHub's stored comment body must equal
  the input string **exactly** (code points): no `strip`, no newline folding, no Markdown pass, no
  HTML escape, no marker re-serialisation, no `@` insertion. The JSON transport escapes are
  invisible to the platform (they decode back to the same string); the test asserts the wire body
  parses back byte-for-byte and that the returned `Comment.raw_body` is identical.
- **Idempotency key.** `MarkerEnvelope.marker` is treated as the *prefix identity* of the Bot body:
  a comment matches when `comment.raw_body.startswith(marker)`. Doc 14 §3 freezes "a Bot-authored
  body starts with exactly one bot marker", so a prefix is exactly the marker contract. A
  **substring** search is forbidden: an unrelated comment quoting our marker inside a fenced code
  block must not suppress a genuine post, and our own body may legitimately contain marker-like
  text inside a fence (doc 14 §3: markers in fences are literal).
- An **empty** marker means "no idempotency key": no lookup and no transport retry (see D5),
  because nothing distinguishes a retry from a new comment.
- Lookup order inside the comment threads is chronological; the first matching comment wins (the
  earliest one is the one the original attempt created). The adapter never edits or deletes a
  remote comment (doc 14 §5: history is immutable).
- A retry (same marker) is served entirely from the lookup: exactly one `POST` total. If the lookup
  itself fails, the error propagates (a rate-limited/failed lookup is not a licence to post).

### D4 Pull request creation

- `POST /repos/{owner}/{repo}/pulls` with `{title, head, base, body, draft}`; a `201` is normalised
  through the existing PR mapper (the shape is the same as `GET /pulls/{n}`, including fork
  `head.label` handling).
- **Validation before the request**: `head`, `base` and `title` must be non-empty (whitespace-only
  counts as empty) and `head != base`. A violation raises `conflict` — the same normalised class
  GitHub's `422` produces (G01 D7) — and sends **zero** requests. This is not cosmetic: a
  `POST /pulls` with an empty branch is a write the user must not pay a rate-limit unit for.
- GitHub's `422` (duplicate open PR for the same head/base, unknown branch, no commits between
  them) and `409` map to `conflict` through the shared `errors.raise_for_response` table; the
  platform message is reflected, redacted, and truncated (G02 D9).
- A transport failure while creating a PR is **ambiguous**: the request may have landed. It raises
  `network` with a message saying the PR may have been created and that the list must be refreshed;
  the adapter does **not** retry (no idempotency key exists). Rate-limited responses are retried per
  D5 because the request was rejected, not executed.

### D5 Retry / rate-limit policy (`retry.py`)

- `RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=30.0, jitter=0.25)`, frozen and validated
  (`max_attempts >= 1`, delays positive, `max_delay >= base_delay`, `0 <= jitter <= 1`). It is pure
  arithmetic: no clock, no IO; the adapter injects `sleep` (default `time.sleep`) and `rand`
  (default `random.random`), which is what makes the tests instant and deterministic.
- **Rate limited** (`rate_limited`, whatever the status that produced it): wait
  `min(max_delay, retry_after × (1 + jitter × rand()))` and retry while
  `attempt < max_attempts`. Jitter is **additive only** — the server-requested delay is never
  shortened. If `retry_after > max_delay`, do not sleep and do not retry: raise the original
  `rate_limited` with its positive `retry_after` (honour the server without blocking a request for
  a minute). This applies to both writes.
- **Network** (no HTTP reply at all):
  - comment with a marker → lookup by marker; found ⇒ return it; not found ⇒ wait
    `min(max_delay, base_delay × 2^(attempt-1)) × (1 + jitter × rand())` and retry while attempts
    remain; exhausted ⇒ `network`.
  - comment without a marker, and PR creation → do not retry; raise `network` (ambiguous).
- **Never retried**: `auth` (the service owns the one refresh + replay), `forbidden`, `not_found`,
  `conflict`, `platform` (5xx / malformed). The read path's behaviour is unchanged (G02 D9: the
  adapter does not sleep on a read; it returns `rate_limited` with `retry_after`).

### D6 Service integration: the same 401 rule as the reads

- `GitHubService.post_comment(number, body, marker_envelope)` and
  `.create_pull_request(input)` run through the same internal wrapper as the 12 reads: one token
  refresh + exactly one replay when GitHub answers `401`; a second `401` (or a refresh failure)
  erases the dead tokens and the account becomes `needs_reauth`; the error that leaves the service
  is redacted at the boundary (G02 D5).
- The replayed write is safe: a `401` response means GitHub rejected the call **without executing**
  it, so replaying cannot duplicate; the comment's marker idempotency (D3) is the second line of
  defence.
- `GitHubService.capabilities()` reports the effective platform set (so the later UI can hide a
  disabled action instead of discovering `forbidden`); `GitHubService.adapter()` now builds
  `GitHubAdapter`, while the two write methods are the only new public surface (no WS method, no
  route, no frame, no error code).

### D7 Test double: the fake GitHub server grows write endpoints

- `tests/fixtures/fake_github.py` keeps being a **real** `http.server` on `127.0.0.1`; it gains
  `POST /api/repos/octo/demo/issues/{n}/comments` and `POST /api/repos/octo/demo/pulls` that:
  validate their JSON payload the way GitHub does (422 shapes), mutate the fixture dataset
  (so the marker lookup sees the created comment), and return the created payload with `201`.
- The fixture's `arm_error(...)` (already used by G02) provides one-shot 401/403/409/422/429/5xx
  responses; two armings in a row produce "429 then success" or "429, 429, 429".
- The only injected boundaries in the new tests are the **transport** (a wrapper that raises
  `TransportError` before or after the request was delivered — a real socket timeout is what this
  models, and sleeping for seconds in CI is not) and `sleep`/`rand` (recorded, never real). JSON
  parsing, status handling, `Retry-After` parsing and body encoding are the production paths.

### D8 Redaction and logs

- Every error the write path raises is built with `errors.error(...)`, which redacts the message
  through the single `security.redact.redact` implementation (G02 D5). An error body that echoes the
  token (a real failure mode: a URL in a GitHub message) cannot leak it.
- The token is only ever in the `Authorization` header; write URLs never contain it; request
  bodies are never included in an error message; the repo `owner`/`name` and the PR number are the
  only request coordinates that may appear.

### D9 Scope, layers, dependencies

- `retry.py` is a pure leaf: stdlib only (`dataclasses`, `random`, `typing`); it imports **no**
  `postel_studio` module, no network/framework/IO module. Registered in `scripts/gate-layers.py`.
- `adapter.py` still imports **no** network module (it receives a `Transport`); `service.py` still
  imports no `urllib`/`socket`. `gate-layers.py` and the existing AST tests enforce both.
- No dependency change: `urllib` + stdlib only. `pyproject.toml` / `uv.lock` are not touched.

### D10 Acceptance is proven against real HTTP, never a parser mock

- New tests live in `tests/test_github_write.py` (adapter-level) and `tests/test_github_service.py`
  (service-level). Both use the real loopback fixture; request bodies are asserted by reading the
  server's request log, not by mocking `HTTPTransport`.
- The marker byte-equality test asserts on the **wire** JSON (`json.loads(request.body)["body"]`)
  *and* on the returned `Comment.raw_body`, and checks the fixture's own CRLF/fence/marker body, so
  a silent normalisation in either direction fails.

## 5. Boundary matrix (enumerated from the protocol/data model, not the happy path)

| Dimension | States that must be covered | Assertion covering it |
|---|---|---|
| comment body | CRLF + LF mixed / leading bot marker / inline mention marker / fenced marker sample / non-ASCII text / empty body / body whose text has no `@` (must stay that way) | `tests/test_github_write.py::test_post_comment_sends_the_body_byte_for_byte`, `::test_post_comment_returns_the_created_comment`, `::test_post_comment_never_inserts_an_at_sign` |
| marker idempotency | first call / retry with the same marker / empty marker / unrelated comment with the marker inside a fenced block / marker already present twice (first wins) | `::test_post_comment_retry_with_the_same_marker_returns_the_existing_comment`, `::test_post_comment_marker_inside_a_fence_is_not_an_idempotency_key`, `::test_post_comment_without_a_marker_is_not_retried_on_transport_failure` |
| transport | reply lost after the request landed / failure before any reply / two failures in a row / failure on a non-idempotent PR create | `::test_post_comment_lost_reply_is_recovered_by_the_marker_lookup`, `::test_post_comment_transport_failure_before_reply_retries_with_backoff`, `::test_post_comment_transport_failure_twice_is_network`, `::test_create_pull_request_lost_reply_is_not_retried` |
| rate limit | 429 + `Retry-After` then success / 429 every attempt (bounded) / `Retry-After` beyond the budget / 403 secondary limit (`Retry-After`) | `::test_post_comment_honours_retry_after_and_then_succeeds`, `::test_post_comment_rate_limit_retry_is_bounded`, `::test_post_comment_rate_limit_beyond_the_budget_raises_immediately`, `::test_create_pull_request_honours_retry_after` |
| HTTP status | 201 / 401 / 403 / 404 / 409 / 422 / 429 / 5xx / malformed JSON | `::test_post_comment_401_is_auth`, `::test_post_comment_403_is_forbidden`, `::test_post_comment_422_is_conflict`, `::test_create_pull_request_duplicate_open_pr_is_conflict`, `::test_write_errors_never_contain_the_token` |
| pull request input | valid / empty head / empty base / empty title / `head == base` / unknown head / duplicate open PR / draft flag | `::test_create_pull_request_validates_input_before_any_request`, `::test_create_pull_request_unknown_head_is_conflict`, `::test_create_pull_request_duplicate_open_pr_is_conflict`, `::test_create_pull_request_normalises_the_created_pr` |
| capability | full platform set / reduced `{read}` (comment gate) / reduced `{read}` (PR gate) / `review` absent (U31) | `::test_write_adapter_advertises_read_comment_pull_request_but_never_review`, `::test_post_comment_requires_the_comment_capability_before_any_request`, `::test_create_pull_request_requires_the_pull_request_capability_before_any_request`, `::test_submit_review_is_forbidden_on_github_and_sends_nothing` |
| service | write surface / end-to-end comment / end-to-end PR / 401 → refresh + replay / second 401 → `needs_reauth` / redacted error | `tests/test_github_service.py::test_service_write_surface_exposes_comment_and_pull_request`, `::test_service_post_comment_end_to_end`, `::test_service_create_pull_request_end_to_end`, `::test_service_write_401_refreshes_once_and_replays`, `::test_service_write_second_401_marks_needs_reauth`, `::test_service_write_errors_never_contain_the_token` |
| secret leakage | token in an error body / token in a URL / token in `repr` | `::test_write_errors_never_contain_the_token`, `::test_the_token_is_a_header_and_never_in_a_write_url` |
| retry arithmetic | attempt bound / delay growth / additive jitter / server delay never shortened / budget exceeded | `::test_default_retry_policy_is_bounded_and_jittered`, `::test_retry_policy_never_shortens_the_server_requested_delay` |

## 6. Acceptance → test mapping

| Acceptance | Test |
|---|---|
| 1 · comment created, body byte-for-byte, no `@` | `tests/test_github_write.py::test_post_comment_sends_the_body_byte_for_byte`, `::test_post_comment_returns_the_created_comment`, `::test_post_comment_never_inserts_an_at_sign` |
| 2 · idempotent by marker | `::test_post_comment_retry_with_the_same_marker_returns_the_existing_comment`, `::test_post_comment_marker_inside_a_fence_is_not_an_idempotency_key`, `::test_post_comment_lost_reply_is_recovered_by_the_marker_lookup` |
| 3 · PR creation, duplicate → conflict, pre-request validation | `::test_create_pull_request_normalises_the_created_pr`, `::test_create_pull_request_duplicate_open_pr_is_conflict`, `::test_create_pull_request_validates_input_before_any_request`, `::test_create_pull_request_unknown_head_is_conflict` |
| 4 · honest capabilities, gating before any request | `::test_write_adapter_advertises_read_comment_pull_request_but_never_review`, `::test_post_comment_requires_the_comment_capability_before_any_request`, `::test_create_pull_request_requires_the_pull_request_capability_before_any_request`, `::test_submit_review_is_forbidden_on_github_and_sends_nothing` |
| 5 · retry / rate-limit policy | `::test_post_comment_honours_retry_after_and_then_succeeds`, `::test_post_comment_rate_limit_retry_is_bounded`, `::test_post_comment_rate_limit_beyond_the_budget_raises_immediately`, `::test_post_comment_transport_failure_before_reply_retries_with_backoff`, `::test_post_comment_transport_failure_twice_is_network`, `::test_post_comment_without_a_marker_is_not_retried_on_transport_failure`, `::test_create_pull_request_lost_reply_is_not_retried`, `::test_create_pull_request_honours_retry_after`, `::test_default_retry_policy_is_bounded_and_jittered`, `::test_retry_policy_never_shortens_the_server_requested_delay` |
| 6 · service reuse of the 401 rule + redaction | `tests/test_github_service.py::test_service_post_comment_end_to_end`, `::test_service_create_pull_request_end_to_end`, `::test_service_write_401_refreshes_once_and_replays`, `::test_service_write_second_401_marks_needs_reauth`, `::test_service_write_errors_never_contain_the_token`, `::test_service_capabilities_advertise_read_comment_pull_request` |
| 7 · real HTTP server for every write case | the whole `tests/test_github_write.py` + the write cases in `tests/test_github_service.py` (the fixture is a real loopback `http.server`) |
| 8 · gates, codemap, reverse injections | `bash scripts/check.sh all` + §7 evidence; `tests/test_reverse_checks.py` G04 #1–#3 |

## 7. Executable evidence

> Every number below is pasted from a real run (09 §3.4), not remembered. The branch was **rebased
> onto `main` = `76bb89e`** (G06 local adapter #53/D03 v10 #57/R03 turn loop #56 merged, plus the
> G03-absorption and D04-split plan amendments) before these runs; every output below is from that
> rebased head, not carried over from an earlier base. `head` below is the commit the evidence
> commands ran against — the doc-only evidence commit is the tip after this refresh.

```bash
# 1) 09 §1.1: the repo's own guard accepts this slice as spec-first
python3 scripts/check-spec-first.py; echo "rc=$?"
```

```text
base: 76bb89e4502217bc5c327c2d51d72e3022232527  head: cd086b1935cc187e02501562603a8a7bb02399dc
first commit: 4e2fc8791a docs(g04): spec for GitHub comment/PR writes, marker idempotency and retry policy
spec files in first commit: ['docs/design/issues/G04-github-write.md']
✅ 09 §1.1 spec-first OK
rc=0
```

```bash
# 2) marker byte-equality + retry trace against the real fake GitHub server (a script, not a mock:
#    the adapter performs real urllib POSTs; the assertions read the server's request log)
uv run python - <<'PY'
import json

from postel_studio.remote import MarkerEnvelope
from postel_studio.remote.github.adapter import GitHubAdapter
from postel_studio.remote.github.retry import RetryPolicy
from postel_studio.remote.github.transport import UrllibTransport
from tests.fixtures.fake_github import BOT_ULID, TEST_TOKEN, FakeGitHub
from tests.fixtures.loopback import Response

marker = f"<postel-b-{BOT_ULID}>"
body = marker + "\r\n收到，开始改。\r\n```text\nquoted\n```\n"
sleeps: list[float] = []
with FakeGitHub(page_size=2) as server:
    adapter = GitHubAdapter(
        "octo", "demo", token_provider=lambda: TEST_TOKEN,
        transport=UrllibTransport(timeout=5.0), api_base=server.api_base, page_size=2,
        retry_policy=RetryPolicy(jitter=0.0), sleep=sleeps.append, rand=lambda: 0.0,
    )
    server.arm_error(
        "POST", r"/api/repos/octo/demo/issues/3/comments",
        Response.json(
            {"message": "You have exceeded a secondary rate limit."},
            status=429, headers=(("Retry-After", "2"),),
        ),
    )
    first = adapter.post_comment(3, body, MarkerEnvelope(marker=marker))
    second = adapter.post_comment(3, body, MarkerEnvelope(marker=marker))
    posts = server.requests_for("POST", "/api/repos/octo/demo/issues/3/comments")
    wire = json.loads(posts[0].body.decode("utf-8"))["body"]
    print("wire body == sent body:", wire == body)
    print("wire bytes == sent bytes:", wire.encode("utf-8") == body.encode("utf-8"))
    print("'@' inserted:", "@" in wire)
    print("POSTs for two calls with the same marker:", len(posts))
    print("Retry-After sleeps:", sleeps)
    print("same comment id:", first.id == second.id)
PY
```

```text
wire body == sent body: True
wire bytes == sent bytes: True
'@' inserted: False
POSTs for two calls with the same marker: 2
Retry-After sleeps: [2.0]
same comment id: True
```

What that run shows, in the slice's own terms:

- the body GitHub received is **byte-for-byte** what the caller passed in (CRLF, non-ASCII, a fenced
  block and the leading `<postel-b-…>` marker all intact), and **no `@` was inserted** (doc 14 §2);
- the first call's POST was answered `429` + `Retry-After: 2`; the adapter waited **2.0 s** and
  retried — the two POSTs are that rate-limited attempt plus the successful one, not two comments;
- the second call with the **same marker** was served entirely by the lookup path and returned the
  same platform id (zero additional POSTs for it), which is the idempotency acceptance.

```bash
# 3) the G04 write tests + the G02 read/service tests they must not break
uv run python -m pytest --no-cov -o addopts= tests/test_github_write.py \
  tests/test_github_adapter.py tests/test_github_service.py
```

```text
======================== 125 passed in 60.34s (0:01:00) ========================
```

```bash
# 4) 09 §2.1: the three G04 reverse injections (marker byte-integrity / capability gating /
#    token redaction). The whole INJECTIONS tuple (18 pre-existing + G06's 5 + D03/R03's + G04's
#    3) runs green as part of the full gate below.
uv run python -m pytest --no-cov -o addopts= tests/test_reverse_checks.py -k "G04"
```

```text
====================== 3 passed, 125 deselected in 2.08s =======================
```

```bash
# 5) full gate (lint / format / types / test+cov / docs / layers / codemap / secrets)
bash scripts/check.sh all; echo "rc=$?"
```

```text
=== lint ===
All checks passed!
✅ lint
=== format ===
226 files already formatted
✅ format
=== types ===
Success: no issues found in 126 source files
✅ types
=== test ===
Required test coverage of 60.0% reached. Total coverage: 90.00%
1486 passed, 1 skipped in 242.56s (0:04:02)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 90 / 内联行号 94 / 模块符号行 768 / 模块符号跳过 96 / 符号行 15 / 行数表 48 / 链接 474 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（59 个模块，59 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets

质量门禁全部通过
rc=0
```

**What is *not* in this evidence**: no real `api.github.com` write was performed. Every exchange is
real loopback HTTP (`127.0.0.1`) against the fixture server, and the live smoke from G02
(`tests/test_github_live.py`) remains read-only and opt-in — writing to a real repository from CI is
not acceptable (see §10).

## 8. Files touched

- new `src/postel_studio/remote/github/retry.py`
- edit `src/postel_studio/remote/github/adapter.py` (write-capable `GitHubAdapter`,
  `get_repo()` reports the instance's capabilities, shared `_comment` mapper)
- edit `src/postel_studio/remote/github/service.py` (two write operations, `capabilities()`,
  adapter factory)
- edit `src/postel_studio/remote/github/__init__.py` (re-exports)
- edit `tests/fixtures/fake_github.py` (`POST /issues/{n}/comments`, `POST /pulls`, mutable dataset)
- new `tests/test_github_write.py`; edit `tests/test_github_service.py` (write cases)
- edit `tests/test_reverse_checks.py` (3 G04 injections appended; nothing removed)
- edit `scripts/gate-layers.py` (`retry.py` registration)
- edit `docs/codemap/03-modules/github.md`, `03-modules/README.md`, `02-layers.md`,
  `06-pitfalls.md`
- new this document

## 9. Prohibitions

- Do not normalise, sanitise, re-render or re-serialise the comment body; do not insert `@`; do not
  touch a remote comment after creating it.
- Do not search the body for the marker as a **substring** (fenced code blocks make that a false
  positive); the marker is the body prefix identity.
- Do not retry a write blindly: only rate-limited writes, and network failures of the
  marker-idempotent comment, may be retried; PR creation never is.
- Do not swallow a `Retry-After`: honour it or raise `rate_limited`; never sleep longer than
  `RetryPolicy.max_delay` inside a request.
- Do not advertise a capability whose operation is not implemented, and never declare `review` on
  GitHub (U31).
- Do not touch `runtime/`, `storage/`, `web/`, `security/`, `pyproject.toml`; do not add a WS
  method, HTTP route, page or error code.
- Do not mock the JSON parser or the HTTP status handling in tests: real loopback servers.

## 10. Not done / not verified

- **Not done**: marker serialiser/parser/trust and deleted-Bot rendering (G05), `submitReview`
  (U31), UI composer (U03), PR review threads / inline review comments, the local adapter (G06),
  cross-adapter conformance (G07), editing/deleting remote comments.
- **Not verified**: a real GitHub server (tests stay loopback-only; the live smoke is G02's
  opt-in and is not extended to writes here — writing to a real repository from CI is not
  acceptable), GitHub's exact secondary-limit jitter behaviour beyond the documented `Retry-After`,
  and comment-listing consistency immediately after a create on GitHub (the lookup is used only
  after an ambiguous failure; the fake server is strongly consistent).

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | Should the write path expose a per-adapter rate-limit budget/counter (doc 17 §4 "per-adapter budget") shared across operations? | M3 hardening | No shared budget: per-call bounded retry (`RetryPolicy`); a shared token bucket belongs to the caller/UI slice |
| Q2 | Should the service-level comment post verify the returned body against the sent body before reporting success? | G05 | No re-read: the accepted response is trusted; G05 owns marker round-trip verification on read |
| U31 | `submitReview` in scope | M3 (deferred) | GitHub never declares `review`; `forbidden` before any request |
