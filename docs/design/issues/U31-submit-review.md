# U31 · Remote PR review — `repo.review.submit` wired to the submission page

- **Milestone** M5 · **Depends on** G08 (`submitReview` + the `review` capability, merged),
  C13 (`web/assets/*` split), U05 (submission page + decision sidebar), D04/D04b (frame shape),
  G05 (marker discipline) · **Lane** B / UI + RPC
- **Timeline**: tree `tree-bc46d358dd66ab7b`, task `w2-u31`
- **User path**: a repository bound to GitHub → a Bot's workstream submits → the human opens the
  submission page → the decision sidebar gains a **远端评审** block → 批准 / 请求修改 / 评论 with a
  text field → the review is really created on the remote PR, and the card says what was created
  (state) or why it failed — with the text still there. A local submission keeps exactly the
  shipped 集成到 main / 要求修改 / 拒绝 flow; no remote control appears at all.
- **Baseline**: G08's adapter surface (`docs/design/issues/G08-adapter-surface.md` D3/D6/D7),
  U05's submission page (`docs/design/issues/U05-submission-page.md` D4/D6).

## 1. Scope and non-goals

In scope:

1. **One frame** `repo.review.submit {repoId, number, event, body?}` returning the created review's
   normalised payload. Registered in `07-api-contract.md` §4.14.1 and in
   `tests/protocol_cases.py` (the conformance suite fails any routed method without a case).
2. **The decision sidebar** for a GitHub-bound repo: 批准 / 请求修改 / 评论, a body field, an
   explicit remote PR number, capability-gated buttons, an honest outcome line and a
   draft-preserving failure path.
3. **Tests**: frame tests over the real service + the reference fake, a node probe that drives the
   page module's real source with a stub DOM, and the source contracts the page keeps.

Not in scope (reported, not faked):

| Not here | Why, and where it lands |
|---|---|
| A local submission ↔ remote PR mapping | No frame returns one: `submission.get` carries `submissionId/repoId/workstreamId/botId/headSha/baseSha` and **no** remote number, and `remote.pr.list` lists the remote's PRs without a local id. The page therefore asks for the number explicitly (§2 D6). A `remoteNumber` on the submission row is a schema + service slice of its own. |
| Pushing the Bot's workstream as a remote PR | That is a new remote write (create PR from a local branch); U31 reviews an **existing** remote PR. |
| A new event topic (`remote.review.created`) | No consumer: the page re-reads nothing after a review (the review is not a local object) and no other surface renders remote reviews. Adding a topic costs a frames `KNOWN_TOPICS` entry, a doc-19 event row and three conformance checks for a listener nobody has. |
| Remote review **reads** (`list_reviews`) on the page | G08 exposes `list_reviews` on the adapter but there is no RPC row; the page shows what `repo.review.submit` returned and says so. A review thread from the remote is a later read slice. |
| Auto-approve with the Bot's marker | Rejected outright — see §2 D7. |
| The Pull requests **list** page (`web/assets/pulls.py`) | The page code lives in `submission.py` (C13's split); `pulls.py` is not a module on this tree. |

## 2. Decisions (contract — the implementation may change shape, not these names)

### D1 · The frame is `repo.review.submit`, not `repo.submit-review`

The plan calls it `repo.submit-review` (`M5-release.md` W2). A hyphen cannot be a method name:
07 §1.4's shape is `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`, `tests/protocol_contract.py`'s
`METHOD_NAME` is the executable form of that sentence, and `documented_methods()` would not see a
hyphenated token in the method table at all — the method would route while looking undocumented.

`repo.review.submit` is chosen because it is **already the name the service uses**: G08 wrote
`op="repo.review.submit"` in `RepoService.submit_review`, and the shipped siblings are
`repo.comment.post` and `repo.pr.create`. The frame is therefore `<repo>.<noun>.<verb>`, the same
group as the writes it sits beside. The service's op label and the frame method are one string, so
a log line, an audit row and a conformance case cannot name the operation three ways.

### D2 · Request shape: `{repoId, number, event, body?}` — `comment` is rejected as a duplicate

```jsonc
{"repoId": "…", "number": 12, "event": "request_changes", "body": "…"}
```

- `repoId` — required opaque id (`require_id`); an unknown binding is `REPO_NOT_BOUND`, the same
  answer every `repo.*` method gives.
- `number` — required positive integer (the **remote** PR number). `0`, negative, `true`/`false`
  and strings are `INVALID_PARAMS`; no coercion.
- `event` — closed set `approve` | `request_changes` | `comment` (PRP `ReviewEvent`). Anything else
  is `INVALID_PARAMS`, never a pass-through to the adapter.
- `body` — optional text, ≤ `protocol.MESSAGE_MAX_CHARS` (200 000), same cap and same checks as
  `remote.comment.post` (non-empty when present, valid UTF-8).

The brief's `{…, body?, comment?}` is **reduced to one text field**. There is exactly one body on
the seam (`ReviewSubmission(event, body)`, G08 D3) and exactly one on GitHub's review write. Two
same-typed optional fields would have to be merged by some rule ("comment wins", "join them"?),
and every party would pick a different one: the page would put the text in one field, the handler
would read the other, and the review would post empty **while type-checking**. A field that cannot
be forwarded is not a parameter.

Body rules (the product rule, stricter than GitHub for one event):

| event | body | Why |
|---|---|---|
| `approve` | optional | GitHub accepts an approval with no prose; an approval *is* an act. |
| `request_changes` | **required** | A change request with no text is not actionable — the worker cannot know what to change. GitHub would accept it; the kernel does not send it. |
| `comment` | **required** | GitHub itself answers 422 ("Review body is required") for an empty `COMMENT` review (G08 D7); refusing it here keeps it off the wire, like the adapter's pre-flight. |

`body` is sent **byte-for-byte**: no trimming, no escaping, no marker edit (§2 D4). The wire body
equals the caller's string, including a body that ends in a newline.

### D3 · Response: the normalised review, seven fields, no invented `url`

```json
{"repoId": "…", "number": 12, "reviewId": "4242", "state": "changes_requested",
 "author": "octo", "body": "…", "submittedAt": "2026-11-30T00:00:00Z"}
```

`reviewId` / `state` / `author` / `body` / `submittedAt` are PRP `Review`'s own fields
(`author` is the login, exactly like `pr.author`), plus the request key `repoId` / `number` so the
card can label the outcome without keeping side state. `state` is the **normalised** value
(`approved` | `changes_requested` | `commented` | `pending` | `dismissed`), never GitHub's
`APPROVED` literal.

**No `url` field.** The brief asks for "state + url if present": PRP's `Review` has no url
(G08 D3, 17 §2), and inventing one here would put a field on the frame that no adapter can fill
honestly (a local adapter has no review at all; a future platform may have no web URL). The page
therefore reports `state` + `reviewId`. If a read slice adds `Review.url` to PRP, this payload
gains it additively — no client change.

`body` is the **normalised review's** body as the adapter returned it (GitHub may echo it; that is
the platform's answer, and for the fake it is byte-for-byte the request). Tests assert the
byte-for-byte round trip on the fake and on the real loopback wire (G08 already asserts the wire).

### D4 · Marker discipline: the caller owns the marker; a human review carries **none**

The invisible Bot marker (doc 14 §2) is the **caller's** to append — never the page's, never the
adapter's (G08 D6). `post_comment` shows the shipped rule: the frame handler chooses the marker
envelope, and for a **human** comment it passes `NO_MARKER` (`api/remote_rpc.py`) — the page sends
text, the handler owns identity, the adapter carries the body verbatim.

U31 follows that path exactly:

- the page sends the textarea's value as `body`, unmodified (it does not know the marker grammar,
  U08 D1);
- the frame handler builds `ReviewSubmission(event=…, body=body)` with **no** marker, because the
  reviewer is a human: a Bot marker would claim a Bot made the judgement (the rejected alternative
  in §2 D7);
- the adapter sends the body verbatim (G08 D6 already proves this on the wire);
- marker-shaped text a human types (`<postel-b-…>`, a fenced block, `javascript:` links) is passed
  through unchanged. It is **not** an identity claim: the read side honours markers only on comments
  recorded `trusted = 1` (G05), and a review submitted through the user's own account is not such a
  row. The trust boundary stays where G05 put it; the write path never sanitises.

### D5 · Capability gating: two layers, and the button never lies

The page decides **from data it already has** (`repo.get`'s payload):

| Question | Fact used | Answer |
|---|---|---|
| Is this a remote repository at all? | `remoteKind == "github"` | else: no remote block; U05's local flow untouched (D6) |
| Can this adapter submit a review? | `"review"` ∈ `capabilities` (G08: `REVIEW_WRITE` **is** `REVIEW`) | else: buttons render **disabled with the reason** `这个适配器不暴露远端评审` |

The disabled state is rendered **before** any click; there is no click-then-fail path for a
capability the adapter never declared. The kernel gates anyway — `RepoService.submit_review`
calls `_write_surface(..., capability=Capability.REVIEW_WRITE)` (G08's fact source) — so a client
that ignores the hint gets a typed `PERMISSION_DENIED` **before** any request. Two layers, one
fact source: the page reads `capabilities`, the service reads `require_capability` on the same
enum, and neither has its own table.

`PERMISSION_DENIED` from the write itself (GitHub refused the rights) is also rendered as a mapped
error on the card, not a toast.

### D6 · Remote vs local: `remoteKind` on `repo.get`, and nothing else

`repo.get` (07 §4.14.1) already carries `remoteKind` (`local` | `github`) and `capabilities`; the
page's `u04Repo` is that payload and U05 already reads it for `defaultBranch` / `reviewPolicy`.

- `remoteKind != "github"` → **no remote block is created** (not even a hidden one). A local git
  repository cannot review a remote PR: there is no PR. The existing 集成到 main / 要求修改 /
  拒绝 flow is byte-for-byte unchanged, and a local submission's page DOM gains nothing.
- `remoteKind == "github"` → the block is created lazily, once, inserted before the page's own
  refusal area in the decision card. Later `repo.get` arrivals (chrome can answer after the
  submission frame) **update** the block's disabled/reason state but never rewrite the textarea —
  a late read cannot erase a draft.

The distinction is a field, never a guess: no origin-URL sniffing, no `capabilities` alone (a
GitHub binding always declares more than `review`; a future platform may not be GitHub yet declare
`review`). `remoteKind` answers "is there a remote PR surface"; `capabilities` answers "can this
adapter write a review on it".

### D7 · A review is a human judgement — rejected: auto-approve with the Bot's marker

The page offers **three** remote actions (批准 / 请求修改 / 评论) and never a fourth "let the Bot
approve". The tempting alternative — when the reviewer Bot has already approved the *local*
submission (`policy.effective == "auto"`), mirror that as a remote `APPROVE` carrying the Bot's
marker — is rejected because:

1. **It is not the Bot's act.** A remote review is a judgement about a PR on a shared platform,
   attributed to the account that submitted it. The Bot's runs act in a local worktree; the marker
   says "this Bot said it", and the Bot did not decide anything on the remote.
2. **It manufactures a trusted-looking identity.** The marker is the identity token the read side
   honours on trusted rows (G05); putting one on a review the human's account created is precisely
   the confusion the trust boundary exists to prevent.
3. **Auto integration already exists.** The local `auto` policy integrates the submission; a
   remote approval would be a *second*, weaker opinion on a different object (the PR), with no
   consumer. If the product later wants "push the integration as a remote approval", that slice
   must say so explicitly and own the marker decision; U31 does not invent it.

The remaining rejected alternatives are in §7.

### D8 · Honest outcome, one in-flight review, and the draft survives failure

The card is the only place the result appears (no toast for the substance):

| State | Render |
|---|---|
| idle | three buttons enabled (capability allowing), body placeholder per event |
| in flight | **all** remote buttons disabled, status `正在提交…`; a second click cannot send |
| success | `已提交「请求修改」· changes_requested · #4242` (state + review id; no url, D3); the body field is cleared only **after** success |
| failure | `远端评审没有提交（<errorText(code)>；正文已保留）` on the card, and **the textarea keeps the typed text** |

No optimistic state: nothing is cleared or relabelled until the frame answers `ok`. The body field
is required for `request_changes` / `comment` **on the page too** — clicking with an empty body
shows the reason instead of sending a frame (the kernel would also refuse it, D2).

**Double submit is prevented twice over**: a module `busy` flag checked at the top of the handler,
and every remote button disabled while the frame is in flight. A review has no idempotency key on
GitHub (G08 D7), so the client guard is the only thing between a double-click and two reviews; the
node probe asserts exactly one `request` for two synchronous clicks.

## 3. Boundary matrix

| # | Boundary | How it is exercised | Expected |
|---|---|---|---|
| B1 | local binding | open a local submission | **no** remote block; U05 flow unchanged |
| B2 | GitHub binding, adapter declares `review` | open a GitHub-bound submission | three enabled buttons + number field + body |
| B3 | GitHub binding, adapter does **not** declare `review` | same page with `capabilities: ["read"]` | buttons disabled, same-screen reason `这个适配器不暴露远端评审` |
| B4 | empty body on 请求修改 / 评论 | click | no frame; reason line; no request counted |
| B5 | approve without body | click | frame sent with `body: ""`; GitHub accepts |
| B6 | success | fake adapter | status line names state + review id; body cleared |
| B7 | failure (`PERMISSION_DENIED` / `CONFLICT` / `ADAPTER_UNAVAILABLE` / `REMOTE_AUTH`) | fake adapter raises | mapped text on the card, draft intact |
| B8 | double click | two synchronous clicks | exactly one `request` |
| B9 | hostile body | markers + `javascript:` + CRLF + fence + 4k | frame payload body equals the typed text byte-for-byte |
| B10 | unknown PR number | `not_found` from the adapter | mapped error on the card (`REPO_NOT_BOUND`), draft intact |

## 4. Frame/error table (what the handler answers)

| Situation | Kind → code |
|---|---|
| unknown `repoId` | `REPO_NOT_BOUND` |
| `number` not a positive int, `event` outside the closed set, `body` present but empty / over cap / not text | `INVALID_PARAMS` |
| `request_changes` / `comment` with no body | `INVALID_PARAMS` (product rule, D2) |
| adapter does not declare `review` (local binding, or a GitHub adapter without it) | `PERMISSION_DENIED` — **before** any request (G08 D7) |
| credential rejected (401) | `REMOTE_AUTH` (the same projection `remote.pr.create` uses; next step is "re-connect") |
| PR gone (404) | `REPO_NOT_BOUND` (the PRP `not_found` projection, G01) |
| duplicate / invalid review (409/422), e.g. a comment review with no body slipping past | `ALREADY_EXISTS` (PRP `conflict`) |
| rate limited (429) | `BUSY` (PRP `rate_limited`), the adapter's bounded retry already applied |
| transport failure / no reply | `ADAPTER_UNAVAILABLE` (PRP `network`) — the review **may have landed**; the page's copy says to refresh, never to retry blindly |
| malformed platform payload | `INTERNAL` (PRP `platform`) |

No new code is invented: the table is G08 D7's, projected through the shipped `repo_service`
mapping. The one addition is `auth → REMOTE_AUTH`, which `remote.*` writes already do
(`remote_rpc.project_service_error`) and `repo.*` reads do not; a **remote write** deserves the
"re-connect your account" sentence, so the handler uses the remote projection.

## 5. Acceptance → test map

| # | Evidence |
|---|---|
| 1 | `tests/test_u31_submit_review.py::test_the_payload_…` / `test_each_event_…` / `test_the_hostile_body_…` (real `RepoService` + `remote/fake.py`'s review echo: all three events, payload fields, `body` round trip); `tests/protocol_cases.py` (valid case + five refusals); `tests/test_protocol_conformance.py` (registry ↔ routing ↔ doc coverage, run in `check.sh all`) |
| 2 | `tests/fixtures/u31_remote_probe.mjs` driven by `test_u31_submit_review.py::test_the_remote_block_…` / `test_a_capability_less_…` / `test_a_double_click_…` / `test_a_failure_keeps_…` (the **real** `web/assets/submission.py` source under a stub DOM): three actions, capability gating, one request per double-click, draft kept on failure |
| 3 | `tests/test_u31_submit_review.py::test_the_page_adds_nothing_for_a_local_binding` + `test_a_local_binding_is_refused_by_the_same_capability` + `tools/acceptance/u05_submission.mjs` (a local page gains no remote block) |
| 4 | `test_the_hostile_body_reaches_the_service_byte_for_byte` (the fake dataset's body equals the input, markers and all) + the page probe's `body` equal to the typed text |
| 5 | `docs/design/07-api-contract.md` §4.14.1 row + `docs/design/07-api-contract.md` §4.14.5 error rows; `bash scripts/check.sh fast` (docs/layers/codemap) |

## 6. Deviation

| # | Deviation | Reason |
|---|---|---|
| 1 | The page asks for the **remote PR number** in a small input inside the remote block | There is no frame mapping a local submission to a remote PR (§1). Inventing a number from the submission id or a branch name would be a fabricated fact; a typed number is honest, visible and one field. The frame still validates it like any other parameter (D2). |

## 7. Rejected alternatives

| Alternative | Why not |
|---|---|
| `repo.submit-review` (the plan's literal name) | a hyphen is not a legal method token (07 §1.4); the doc-table parser and the conformance suite would not see it (D1) |
| `remote.review.submit` | it would be the only `remote.*` write that is repo-scoped through `RepoService`; `remote.comment.post` / `remote.pr.create` are the *frame* names for the same service writes, and `repo.*` owns the repo binding. The service's own op label is `repo.review.submit` — one name, not two |
| `{…, body?, comment?}` exactly as briefed | two optional text fields for one seam field: they must be merged by a rule nobody defines, and a caller that picks the wrong one posts an empty review (D2) |
| include `url: null` | a field that can never be filled honestly is worse than its absence; PRP has no `Review.url` (D3) |
| Gate only in the page (no kernel check) | a client that ignores the hint would send a request the adapter refuses; the kernel gate is G08's and is free |
| Gate only in the kernel | the page would offer a click that always fails — the exact "never a click that fails later" rule |
| Auto-approve with the Bot's marker | §2 D7: a review is a human judgement, not a Bot act |
| Clear the textarea before the response (optimistic UI) | a failed call would lose the reviewer's prose, and the page would claim a review that does not exist |
| Retry a `network` failure automatically | GitHub has no idempotency key for a review (G08 D7); a retry can create the second review the brief forbids |
| A `remote.review.created` event | no consumer (§1) |

## 8. Open questions

| # | Question | Default until resolved |
|---|---|---|
| Q1 | Should `Review` gain a `url` (then this payload gains it)? | no: add when a read/page needs it (one field + 17 §2 line) |
| Q2 | Should a local submission carry the remote PR number once G04's "push" exists? | yes, in that slice: a `remoteNumber` on the submission row removes this page's number field |
| Q3 | Should the page read the remote review list after submitting (`list_reviews` has no RPC row)? | not in U31; the success line reports the created review, and a remote-thread read is its own slice |
| Q4 | Should `approve` require a body when the PR touches a protected path? | no: protection is about **integration**, and the remote approve is an opinion, not the merge gate |
## 9. Observed evidence (2026-12-07, `feat/u31-submit-review`)

| Artefact | Result |
|---|---|
| `tests/test_u31_submit_review.py` | **26 passed** (frame over the real service + the reference fake; the page source under the stub DOM) |
| `tests/test_protocol_conformance.py` | **22 passed** — the registry ↔ routing ↔ doc check includes the new case and its five refusals, run through the real loopback GitHub server |
| `node tools/acceptance/u05_submission.mjs` | **45/45 CHECK** standalone, including 「U31 本地绑定不出现远端评审块」 |
| `node tools/acceptance/u02_chat.mjs` | **57/57** standalone (untouched surface; re-run to separate a load flake from a regression) |
| `bash scripts/check.sh fast` | green (lint / format / types / docs / layers / codemap / secrets) |
| `bash scripts/check.sh all` | **3183 passed, 1 skipped** |
| `bash scripts/check.sh parity` | **green (9/9)** on the idle rerun: 27 slice scripts (`u02_chat` 57/57, `u05_submission` 45/45 including the new U31 check), 32 screenshots (worst 0.253%), reduced motion 18/18, keyboard 39 stops. The first run — taken while a sibling worktree's parity run held the machine — timed out on `u02_chat` (a 25 s wait) and `u05_submission` (`worktree.acquire` TIMEOUT); both passed standalone in between, so the red was contention and is recorded here rather than hidden. **Re-run after rebasing onto main with #155 (`repo.forks`) merged: 9/9 green again** — the two frames coexist (§4.14.5 / §4.14.6) and the rebase only had to renumber the codemap rows |
| `python scripts/check-spec-first.py --base origin/main` | ✅ (first commit is this file) |
