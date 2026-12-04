# 17 · Remote compatibility layer: PRP, MCP server, GitHub OAuth (P03)

**Status:** design freeze draft, 2026-11-30. Decisions: GitHub account OAuth tokens live in the local
vault; the app runs a **built-in loopback MCP server exposing git operations**; GitHub is the first
PRP adapter. Slices G01–G07 in [15](15-build-plan-70.md).

## 1. Layers

```
agent runtime ──MCP client──▶ Postel MCP server (127.0.0.1, streamable HTTP)
                                   │
app services ───────────────▶ PRP (normalised domain)
                                   │
                    ┌──────────────┼──────────────┐
                 GitHub adapter  Local adapter   future Gitee/GitCode
                    │
                 GitHub API (OAuth token from vault)
```

- **PRP** (Postel Remote Protocol) is the only thing the app core knows: normalised types and
  operations. It is not a GitHub API mirror.
- **MCP server** exposes PRP git operations as MCP tools to the runtime and to external MCP clients.
  It is a loopback HTTP server; no TLS; bearer token required.
- **GitHub adapter** implements PRP over REST (GraphQL only where it removes N+1). Future platforms
  are new PRP adapters, not new UI paths.

## 2. PRP types

`RepoRef {id, owner, name, defaultBranch, private, capabilities}`,
`Ref {name, sha, kind}`,
`TreeEntry {path, mode, type, size, sha}`,
`Commit {sha, parents, author, message, date}`,
`Readme {path, text}`,
`PullRequest {number, title, body, state, draft, head, base, author, createdAt, updatedAt}`,
`Review {id, state, body, author, submittedAt}`,
`ForkSummary {id, owner, name, url, createdAt}`,
`Issue {number, title, body, state, labels, author}`,
`Comment {id, body, author, createdAt, rawBody}`,
`Actor {platformId, login, displayName}`,
`Page<T> {items, nextCursor}`,
`Capability = read | comment | pull_request | review | forks_read`.

## 3. PRP operations

Read (all adapters): `getRepo`, `listRefs`, `getTree(ref)`, `getFile(ref, path)`, `getReadme(ref)`,
`listCommits(ref, page)`, `listPullRequests(state, page)`, `getPullRequest(number)`,
`listComments(number)`, `listIssues(state, page)`, `getIssue(number)`, `listReviews(number)`.

Read (capability-gated, §4.3): `listForks(page)` — the one **optional read**; requires `forks_read`
and raises `forbidden` when the adapter cannot observe the fork relationship (it must not return an
invented empty page).

Write (capability-gated): `postComment(number, body, markerEnvelope)`,
`createPullRequest({head, base, title, body, draft})`, `submitReview(number, {event, body})`.

Errors normalise to `auth | forbidden | not_found | conflict | rate_limited | network | platform`;
`rate_limited` carries `retry_after`. Pagination is adapter-owned (cursor = opaque string). Reads use
ETag/If-None-Match; the adapter owns the cache keyed by `(repo, op, params)`.

## 4. GitHub adapter

- REST endpoints: `/repos/{owner}/{repo}`, `/git/trees/{sha}?recursive=1`, `/contents/{path}`,
  `/commits`, `/pulls`, `/forks`, `/issues`, `/issues/{n}/comments`, `/pulls/{n}/reviews`,
  `POST /issues/{n}/comments`, `POST /pulls`, `POST /pulls/{n}/reviews`.
- Raw comment bodies are what matter for markers; the adapter never returns platform-rendered HTML.
- Auth: `Authorization: Bearer <oauth access token>`; scopes `repo` (private repos) or `public_repo`;
  token from the vault, never from env at runtime.
- Rate limits: per-adapter budget, `Retry-After`, conditional requests; writes idempotent where
  possible (comment lookup by marker before posting on retry).
- Capabilities: GitHub = `read + comment + pull_request + forks_read`; `review` since G08 (§4.3,
  U31 resolved), which also adds `forks_read`. See §4.3 for why `forks_read` and `review` are
  separate flags and why the forks read is gated rather than empty.
- Local adapter: same PRP, backed by the local repo and local comment store; no network; capability
  `read + comment` (PR/review data only where a remote exists).

### 4.1 Amendment (G06, 2026-11-30): the local adapter ships repository reads only

The local-adapter bullet above is the contract this document intended. **The shipped G06 adapter is
read-only, and that is the deliberate shape for M2**: it implements the repository half of PRP
(`getRepo` / `listRefs` / `getTree` / `getFile` / `getReadme` / `listCommits` with G01 cursors) over
the local git repository, and it advertises `capabilities = {read}` only. `comment`,
`pull_request` and `review` are **off**, so `postComment` / `createPullRequest` / `submitReview`
raise the normalised `forbidden` error (07 §1.3 `PERMISSION_DENIED`) instead of silently succeeding.
The PR/issue/review reads therefore degrade honestly: empty pages where a local repository genuinely
has no such objects, `not_found` for by-number lookups, and no fabricated data. G01 D11's
"not declaring a capability is how an adapter says 'not implemented'" is what makes this safe.

Why the comment half moved: local review comments are **review-domain data**, not an adapter-owned
store. They live in the submission/review tables (`review_comments` in the D02 schema, doc 18 §3.2)
and are served by the review path (V04), which owns their lifecycle, markers and permissions. When
that path needs a PRP write operation it will be a V04 decision — the adapter is not a second comment
store, and G06 does not create one. Marker parsing/rendering remains G05's job either way (the
adapter returns raw text, never rendered bodies); there is no network in this adapter.

The GitHub rows above are unchanged by this amendment: GitHub still declares
`read + comment + pull_request` and gets `review` only when the M3 write path is stable. The scope
note and acceptance map for this shape are in
[G06-local-adapter](issues/G06-local-adapter.md) (Q2 there points back here).

### 4.2 Amendment (G07, 2026-11-30): the adapter conformance suite is the acceptance gate

Nothing above changes. This amendment records how "a new adapter is done when it passes the same
contract tests" (15 §3.2, §9 row G07) is enforced after G01–G06:

- the reusable suite is `tests/conformance/` (test-level, not shipped): one `AdapterProfile` per
  platform and 12 shared checks (capabilities, read surface, 7-kind error normalisation,
  query-bound cursors, pagination, raw-body preservation on the read and write paths, capability
  gating before any request, write honesty per capability, and write idempotency by marker). The
  runner also fails an unexpected skip and a declared skip that did not happen, so the suite cannot
  silently weaken.
- the **documented exceptions are data**, not prose: the local adapter's read-only shape from §4.1
  (no `comment` / `pull_request` / `review`, and no PR/issue/review/comment objects, so those reads
  degrade to empty pages / `not_found`) and the GitHub adapter's absent `review` capability (U31)
  are declared in the profiles and must be exercised as exceptions. A universal claim that every
  adapter can write or review would be false and is not encoded.
- the suite runs against the fake adapter, the local adapter over a real temporary repository, and
  the GitHub adapter over the real loopback fake GitHub server (reads plus comment/PR writes). The
  fake adapter is the reference: it is fully capable, so it may skip nothing.
- a new platform (Gitee/GitCode) must supply a profile and pass the suite before it ships; the
  implementer-facing contract (what to implement, what is enforced, the ordered steps) is
  [21-prp-adapter-seam](21-prp-adapter-seam.md). The slice acceptance map is in
  [G07-adapter-conformance](issues/G07-adapter-conformance.md).

### 4.3 Amendment (G08, 2026-12-05): `listForks` + the review write — U31 lands

Nothing above is retracted; this amendment adds the two operations M5 needs and settles what
`review` means now that a real implementation exists. Rulings and rejected alternatives:
[G08-adapter-surface](issues/G08-adapter-surface.md).

- **Types.** §2 gains `ForkSummary {id, owner, name, url, createdAt}` (the fork *repository's*
  opaque id, its owner login, its name, a human-openable URL and an ISO-8601 UTC timestamp — the
  PRP shape, not GitHub's fork payload). `ReviewSubmission {event, body}` is an **argument** shape,
  registered like `CreatePullRequestInput` rather than spliced into §2's type list.
- **Operations.** §3 gains `listForks(page) -> Page<ForkSummary>` (cursor-paginated like
  `listPullRequests`) and `submitReview(number, {event, body})`: the review body is the text the
  user typed, with the Bot's invisible marker appended by the **caller** — the adapter sends it
  verbatim and never adds, strips or escapes a marker.
- **One optional read.** `listForks` is the exception to "reads are unconditional", and the reason
  is the difference between an honest empty page and an invented fact: an empty `Page` says "this
  repository has no forks", which a local git repository cannot know (it has no fork relationship
  at all). So the read is gated on `forks_read` and an adapter without it raises `forbidden`
  **before any request or subprocess** — the page then says "this adapter does not expose a fork
  list" instead of showing `0`.
- **Capabilities.** §2's line becomes `read | comment | pull_request | review | forks_read`.
  `forks_read` is new. `review` **is** the review-write capability (it always was; §4's "deferred"
  note is now historical), and the M5 plan's `REVIEW_WRITE` name is an alias of that same value in
  the enum — one bit, two names, so a page and an adapter can never check different flags.
- **GitHub (§4).** Platform set becomes `read + comment + pull_request + review + forks_read`.
  `GET /repos/{owner}/{repo}/forks` (per-page + `Link`, normalised to the cursor contract) and
  `POST /repos/{owner}/{repo}/pulls/{n}/reviews` (event `approve` → `APPROVE`, `request_changes` →
  `REQUEST_CHANGES`, `comment` → `COMMENT`). Both reuse the shipped status→kind table and retry
  budget; a review has no idempotency key on GitHub, so an ambiguous transport failure is
  `network` ("it may have landed") and is never retried automatically.
- **Local (§4.1).** Still `{read}`: both operations raise `forbidden` through the capability, with
  no fake list and no invented review. **The GitHub adapter's last conformance exception (U31) is
  retired**; the local adapter's declared skips grow by the two that its shape makes impossible.

## 5. Built-in MCP server

- Transport: **Streamable HTTP**, MCP protocol version pinned; endpoint `/mcp` on
  `127.0.0.1:<ephemeral port>`; the port is recorded in app settings and shown in the UI.
- Auth: per-launch bearer token (`mcp.<random>`), stored in the vault/session; every request must
  present it. Binding is loopback only; no TLS. **External access is off by default**: the runtime
  always uses an internal session; a settings toggle enables external MCP clients (Claude Desktop,
  IDE agents) and then shows/rotates the bearer token. Turning it off rejects all non-internal
  sessions immediately.
- Tools (namespaced, schemas derived from PRP):
  `repo_get`, `repo_tree`, `repo_file`, `repo_readme`, `commits_list`, `branches_list`,
  `pr_list`, `pr_get`, `pr_comment`, `pr_create`, `review_list`,
  `worktree_acquire`, `worktree_release`, `worktree_status`, `git_commit`, `git_push`.
- Every tool maps to one PRP operation or worktree service call; no tool bypasses approvals when
  called from the runtime (MCP tool metadata carries `category`, `risk`, `idempotent`).
- Audit: each call records client id, tool, args hash, result code, duration; secrets and file
  contents are redacted.
- Limits: request body cap, tools/list cache, per-client rate limit, tool timeout; streaming progress
  notifications for long worktree operations.
- MCP server OAuth is **not** implemented for M3: local token auth only (GitHub OAuth is separate).
  This keeps the seam if external OAuth is added later.

## 6. GitHub OAuth

- Client: **OAuth 2.0 authorization code + PKCE (S256)**, public client (no secret stored in the
  app); loopback redirect `http://127.0.0.1:<port>/oauth/github/callback`.
- Flow: `/authorize?client_id=…&redirect_uri=…&scope=repo&state=…&code_challenge=…` → user approves →
  callback validates state → exchange code with `code_verifier` → store access token (and refresh
  token if GitHub returns expiring tokens) in the vault.
- UX: "连接 GitHub" opens the system browser; the app waits for the loopback callback; cancel/timeout
  returns to the settings dialog. Device flow is the fallback when the browser/loopback is
  unavailable (still OAuth; no PAT required).
- Client id: **built-in default + user override**. The release ships with a public OAuth App client
  id; advanced/self-hosted users can override it in settings (`POSTEL_GITHUB_CLIENT_ID`), and PAT
  import remains an explicit escape hatch. Registering the public default app is an M3 deployment
  task (U30).
- Token lifecycle: refresh before expiry when possible; 401 → one refresh + retry; revoke on
  disconnect (best effort); redacted in logs/UI/errors.
- Scopes: `repo` for private+public, `public_repo` only if the user chooses; no org/admin scopes.

## 7. Comment markers (updated per review)

- Bot body marker: `<postel-b-<BOT_ULID>>` at the start of the body (invisible on GitHub).
- Mention: **visible plain name + invisible marker**, e.g. `Reviewer<postel-m-<BOT_ULID>>`. GitHub
  renders `Reviewer` as text (no `@`, no ping); our renderer parses the marker and renders an
  `@Reviewer` chip. The visible name is a snapshot at post time; the marker id wins when the Bot is
  renamed or deleted.
- No `@` is ever emitted next to a Bot name. Markers inside code spans/fences are not parsed. Only
  comments recorded by the integration are trusted; README and arbitrary Markdown treat markers as
  unknown tags.
- Deleted bots: tombstone identity; unresolved ids render a neutral chip without dropping text
  (doc [14](14-agent-comment-markers.md)).

## 8. Security and redaction

- Tokens live only in the vault; PRP/MCP layers receive a short-lived accessor, never the raw secret
  in logs. Redaction runs on every adapter error and audit row.
- MCP server is loopback-only and bearer-protected; a local attacker with the token already has the
  user's session — the token is a capability boundary, not an OS boundary. Document this honestly.
- Marker spoofing: markers are identity claims; trust derives from the recorded integration comment
  id, not from the tag itself.
- Remote content is untrusted: markdown rendered through our sanitizer; raw bodies never injected as
  HTML; approval decisions are made on tool calls.

## 9. Acceptance (G01–G07)

| Slice | Proof |
|---|---|
| G01 | fake adapter passes PRP contract tests; capability flags surfaced |
| G02 | GitHub read repo/tree/readme/commits/branches with ETag caching |
| G03 | PRs/issues/reviews/comments read; raw body preserved |
| G04 | comment + PR creation with markers; retry does not duplicate; rate-limit handled |
| G05 | marker round-trip; visible name + invisible marker; spoofed marker ignored; deleted/unresolved chips |
| G06 | local adapter passes the same contract; no network |
| G07 | adapter conformance suite runs for fake/local/GitHub; Gitee/GitCode seam documented |

## 10. Open questions (tracked in doc 20)

- U30 default OAuth App registration/deployment; U31 `submitReview` deferred; U32 external MCP OAuth.
