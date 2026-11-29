# G02 · GitHub auth + read adapter + local vault

- **Milestone** M3 · **Depends on** G01 ([G01](G01-prp-adapter.md), [17](../17-remote-protocol.md) §2–§4/§6/§8, design frozen) · **Lane** B / remote
- **User path**: this slice has **no user-visible surface of its own** — it has no page and no WS
  method (D04 owns the protocol, U04 owns the views). What the user gets from it is that from G02
  onward a GitHub account can be connected (OAuth PKCE / device flow / PAT escape hatch), the
  token is encrypted at rest and never echoed, and the repo tree / README / commits / branches / PR
  / issue / review data can be read through PRP from a **real** GitHub repository.

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g02-github-auth-read` (09 §1.1), and
`scripts/check-spec-first.py` (extended to wave-1 slice names `G/R/D/V/U/Q`) accepts it:

```bash
python3 scripts/check-spec-first.py; echo "rc=$?"
```

Evidence is refreshed in §7 after the implementation and gate runs (the numbers there are pasted
from real commands, never remembered — 09 §3.4).

## 1. Background

G01 froze the seam: 12 read + 3 write PRP operations, the closed 7-kind error taxonomy, cursor
semantics, and a deterministic offline fake adapter
([G01 D1–D14](G01-prp-adapter.md)). G01 deliberately had **no IO**: `remote/{types,errors,pagination,adapter,fake}.py`
are registered as an IO-free leaf.

G02 is the first slice that touches the outside world. It must deliver three things that are
security-sensitive enough that none of them can be a stub:

1. **A local vault** ([20 §1](../20-design-freeze.md) frozen decision: AES-256-GCM, master key from
   the OS keyring, machine-bound 0600 key-file fallback). A GitHub token on disk in plaintext, or a
   vault that silently re-initialises when the key is wrong, is worse than no feature at all.
2. **GitHub account auth** ([17 §6](../17-remote-protocol.md)): authorization code + PKCE (S256)
   with a loopback callback, device-flow fallback, user-supplied client id override (U30: no
   bundled id in this slice), refresh-token handling, and PAT import as the explicit escape hatch.
3. **A real GitHub adapter** ([17 §4](../17-remote-protocol.md)) implementing G01's
   `RemoteAdapter`, normalising GitHub's HTTP/JSON into PRP, with the 7 error kinds, ETag caching,
   and opaque cursors.

Everything is proven against **real loopback HTTP servers** (a fake OAuth/API server on
`127.0.0.1:0`) and, opt-in, against the operator's existing credentials on a real public repo —
not only against a parser stub.

## 2. Scope

**In scope**

- new leaf package `src/postel_studio/security/`: `redact.py` (pure redaction helper) and
  `vault.py` (AES-256-GCM vault + master-key resolution).
- new package `src/postel_studio/remote/github/`: `transport.py` (one HTTP transport over
  `urllib`), `adapter.py` (GitHub `RemoteAdapter` read implementation), `oauth.py` (PKCE, loopback
  callback server, device flow, token exchange/refresh, PAT validation), `account.py` (account
  state JSON store, never a token), `service.py` (auth + read service surface for later WS/UI
  slices).
- tests (real local HTTP servers + vault/redaction unit tests), 3 new reverse injections (09 §2.1).
- codemap (2 new module pages, README tree, line-count rows, `02-layers.md` edges),
  `scripts/gate-layers.py` registrations.
- `pyproject.toml` / `uv.lock`: **one** new runtime dependency, `cryptography` (09 §2.3, declared
  in the PR body).

**Out of scope** (explicitly not done here)

- Any WS method, HTTP route, page or DOM (D04/U04 own those; D14-style boundary from G01).
- `storage/db.py` changes: remote tables arrive in D03; account state lives in a small JSON file
  until then (D7). No migration, no schema change.
- Write operations against GitHub (`postComment` / `createPullRequest` / `submitReview`): G04/G05.
  The adapter advertises the truth (D8): effective capabilities are `read` only; the write calls
  raise `forbidden` through `require_capability` *before* any network call.
- Marker serialisation/parsing/render (G05). Raw bodies are returned byte-for-byte; nothing here
  renders Markdown or strips markers.
- Bundling a default OAuth App client id (U30: user-supplied id works in G02, bundled at M3).
- Remote token revocation by API: a public OAuth client has no client secret, so GitHub's
  `DELETE /applications/{client_id}/…` cannot be used; disconnect is a local erase, documented in
  the PR as best-effort (17 §6 says "revoke on disconnect (best effort)").

## 3. Acceptance criteria

1. **Vault at rest.** `security.vault.Vault` stores secrets with AES-256-GCM; the on-disk bytes
   contain no plaintext; the file is `0600` and its directory `0700`; a wrong/missing master key
   **fails closed** and never re-initialises over an existing vault; entry ciphertexts are bound to
   their entry name (a ciphertext moved to another entry does not decrypt).
2. **Key resolution.** Master key comes from the OS keyring when available, otherwise from a
   machine-bound `0600` key file (HKDF over a random file secret + machine id, so a copied key file
   fails on another machine). The resolution order is documented and testable.
3. **Redaction.** `security.redact.redact` is applied at every error/token boundary; a token shape
   never survives into a `RemoteError` message, an exception chain, an account file, a log line, a
   `repr`, or a docstring in this slice. There is one redaction implementation, not one per module.
4. **PAT import.** `GitHubService.connect_with_pat(token)` validates the token against the real API
   (`GET /user`), stores it in the vault, persists non-secret account state, reports
   `connected`, and **never** returns/echoes the token. A bad PAT produces `RemoteError(auth)`
   whose message contains no token bytes.
5. **OAuth PKCE + loopback, device flow, refresh.** Authorization-code + PKCE (S256) against a
   fake loopback OAuth server: `state` is random, constant-time compared, single-use; wrong state /
   missing code / provider error / timeout are rejected without storing anything. Device flow
   polls with `authorization_pending` / `slow_down` / `expired_token` / `access_denied`. Refresh:
   expiring access token → one refresh + one retry of the failed read on `401`; refresh failure →
   `needs_reauth`, no partial token state.
6. **Read adapter.** All 12 read operations of the frozen `RemoteAdapter` are implemented over
   `https://api.github.com` (base URL injectable for the fake server): `getRepo`, `listRefs`,
   `getTree` (recursive flat), `getFile`, `getReadme`, `listCommits`, `listPullRequests`,
   `getPullRequest`, `listComments`, `listIssues`, `getIssue`, `listReviews`.
   - Pagination uses G01 cursor semantics (`None` = first page, opaque cursor bound to
     (op, params), foreign/malformed = `conflict`); GitHub's `Link rel="next"` decides "more".
   - Raw bodies are byte-for-byte (`Comment.raw_body`, README/file text); no rendering or
     normalisation.
   - ETag/`If-None-Match`: a `304` returns the cached body instead of re-fetching; the cache is
     bounded.
7. **Error normalisation.** Every failure maps onto the closed 7-kind taxonomy with the right kind
   and, for `rate_limited`, a positive `retry_after`: 401, 403 (rights vs primary/secondary rate
   limit), 404, 409, 422, 429, timeout, connection failure, 5xx, malformed JSON. `platform` is
   never auto-retried.
8. **Capability honesty.** `GITHUB_PLATFORM_CAPABILITIES = {read, comment, pull_request}` (17 §4;
   **never** `review`, U31); the G02 adapter's effective `capabilities()` is `{read}` because the
   write half is G04/G05. Every write operation raises `RemoteError(forbidden)` (never
   `NotImplementedError`, never silent success), and no read operation needs the `comment` flag.
9. **Service surface.** An auth + read service callable by later WS/UI slices: status
   (`disconnected` / `connected` / `needs_reauth`), connect (PAT / OAuth / device), disconnect,
   and the 12 read operations with the 401-refresh-retry path. It adds **no** WS method, route,
   page, or error code.
10. **Gates.** `bash scripts/check.sh all` green; codemap pages + tree + line-count rows +
    `02-layers` edges updated; `gate-layers.py` registers every new source file (network only in
    the modules that need it); the 09 §2.1 reverse injections cover token redaction,
    PKCE/state validation and capability honesty. Tests and CI stay network-free; the live smoke is
    opt-in and skipped without credentials.

## 4. Rulings D1…D14 (frozen; implementers must not change them unilaterally)

### D1 Package placement and layer registrations

| File | Layer | May do | Never imports |
|---|---|---|---|
| `security/redact.py` | L0 | stdlib only, pure functions | **any** `postel_studio` package, frameworks, IO modules |
| `security/vault.py` | L0 | `cryptography`, stdlib file IO, optional `keyring` import | `api` / `web` / `storage` / `gitops` / `domain` / `agent` / `remote` / frameworks / `sqlite3` / network |
| `remote/github/transport.py` | L0 | `urllib`, `socket`, stdlib | any `postel_studio` package except `remote.{types,errors}`, frameworks, `sqlite3` |
| `remote/github/adapter.py` | L1 | `remote.{types,errors,pagination,adapter}`, stdlib json/base64, `security.redact` | **network modules** (`urllib`, `socket`, `http`), any upper package, frameworks |
| `remote/github/oauth.py` | L0 | `http.server`/`socket` (loopback only), `remote/github/transport`, `security.redact` | `api` / `web` / `storage` / `gitops` / `domain` / `agent` / frameworks |
| `remote/github/account.py` | L0 | stdlib file IO, `storage.paths`-free (directory injected) | `api` / `web` / `storage` / `gitops` / `domain` / `agent` / network |
| `remote/github/service.py` | L2 | `security.vault`, `remote/github/*`, `storage.paths` (only in the default factory) | `api` / `web` / `gitops` / `domain` / `agent` / `orchestrator` / `candidates` / `diagnostics` / frameworks |
| `security/__init__.py`, `remote/github/__init__.py` | — | package markers / re-exports | same as the strictest member |

The six G01 files are **not** loosened: `remote/types.py`, `remote/errors.py`,
`remote/pagination.py`, `remote/adapter.py`, `remote/fake.py` keep the exact registrations and the
"no IO imports" contract test unchanged. Network lives in **two** files only (the transport and the
OAuth loopback/HTTP module); everything else is pure enough to unit-test without a socket.

### D2 Vault format, crypto and invariant

- File `<vault_dir>/vault.json`, mode `0600`; `<vault_dir>` mode `0700`; written atomically
  (temp file in the same directory → `os.replace` → `chmod`), so a crash never leaves half a vault.
- Envelope: `{"version": 1, "entries": {<name>: {"nonce": <b64 12 bytes>, "ciphertext": <b64>}}}`.
- AES-256-GCM, key = 32 bytes, nonce = fresh 12 random bytes per write, **AAD = `b"postel-vault/v1/" + name.encode()`**.
  The AAD is why a ciphertext cannot be moved between entries: a swapped blob fails the tag check.
- Entry names are `[a-z0-9][a-z0-9._-]*` (validated) so the AAD/name binding is unambiguous.
- Invariant (fail closed, in this order):
  1. If the vault file exists and the master key **cannot be obtained** → `VaultError`, no write.
  2. If the vault exists and the key is wrong (tag failure on any entry) → `VaultError`, no write,
     **never** "start a new empty vault".
  3. If the key file is missing but the vault exists → `VaultError`; a fresh key is only generated
     when there is no vault to protect.
  4. Corrupt JSON / unknown version / bad base64 → `VaultError`.
- `Vault` never logs, prints, or embeds plaintext in exception messages; `__repr__` reports the
  entry count only. `get` returns `None` for an absent name (absent ≠ wrong key); `require` raises
  `SecretNotFound`.
- `Vault` receives its directory and a `MasterKeyProvider` by injection (no `storage.paths`
  import): `logging.py`'s rule — the module does not know where the state root is.

### D3 Master-key resolution order

1. `POSTEL_VAULT_KEYRING=0` disables the keyring step (explicit escape hatch for headless hosts and
   tests; documented).
2. **OS keyring** via the optional `keyring` Python package: service `postel-studio`, username
   `vault-master-key`, value = base64 of 32 random bytes, created on first use. If the package is
   not installed or the backend raises → next step. (`keyring` is **not** a declared dependency in
   G02; the frozen decision allows the fallback, and bundling it is Q1.)
3. **Machine-bound 0600 key file** `<vault_dir>/master.key`: 32 random bytes (base64) created on
   first use with mode `0600`. The effective master key is
   `HKDF-SHA256(ikm=file secret, salt=b"postel-vault-kdf-v1", info=b"postel-vault-master", context=machine_id)`.
   Machine id: `/etc/machine-id` → `/var/lib/dbus/machine-id` → `platform.node()`; injected into
   the provider for tests, so "copy the key file to another machine" is testable.
- `Vault.key_source()` reports `"keyring"` / `"keyfile"` (for doctor/UI later); it never reports
  key material.

### D4 Vault entry names and the token lifecycle

- Fixed names: `github.access_token` and (when GitHub returns expiring tokens) `github.refresh_token`.
  PAT import stores only `github.access_token`.
- Refresh: the service reads `github.access_token`, and when `expires_at - 60s <= now` refreshes
  once with `github.refresh_token`, writes both tokens back (refresh tokens rotate), and retries the
  failed call once. A refresh failure erases nothing silently: the account state becomes
  `needs_reauth` and the failed call raises `RemoteError(auth)` whose message names the remedy.
- Disconnect erases both vault entries and clears the account file (best effort: local erase only,
  see §2).

### D5 Redaction is one helper, applied at the boundary

`security.redact.redact(text)` is the **only** redaction implementation in this slice.

- token shapes: `ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_` + 36+ chars; `github_pat_` + 22+;
  `gh[pousr]_[A-Za-z0-9]{36,}`; generic 40-hex OAuth tokens; `Bearer <token>`;
  `access_token=` / `refresh_token=` / `client_secret=` / `code=` query values.
- The adapter and the service run every `RemoteError.message` through `redact`; vault errors never
  include secret material in the first place.
- The token must never appear in: log lines, account JSON, `repr`/`str` of vault or account objects,
  error messages, tests' assertion output (tests compare against a redacted form or a sentinel), or
  docs. The live smoke asserts this by scanning everything it prints.
- Placeholder is `***` and never contains any prefix/suffix of the secret.

### D6 OAuth flows (authorization code + PKCE, device flow, refresh)

- Public client, no client secret. Redirect `http://127.0.0.1:<ephemeral port>/oauth/github/callback`,
  bound to loopback only (`127.0.0.1`), exact path match, default timeout 180 s.
- `state`: 32 random bytes URL-safe, compared with `secrets.compare_digest`, **single use**; a
  second callback carrying the same state is rejected. Mismatched/missing state or an OAuth
  `error=` response → flow fails, vault untouched, account untouched.
- PKCE: `code_verifier` = 64 random bytes URL-safe (~86 chars); `code_challenge` =
  base64url(sha256(verifier)), `code_challenge_method=S256`. The verifier is never put in a URL,
  never logged, and is discarded after the exchange.
- Token endpoint JSON: `access_token`, `token_type`, `scope`, optional `refresh_token`/`expires_in`.
  Successful exchange is validated by one `GET /user` before anything is stored (same validation
  as PAT), so a broken token cannot become "connected".
- Device flow: `POST /login/device/code` → `device_code`, `user_code`, `verification_uri`,
  `interval`, `expires_in`; then poll `POST /login/oauth/access_token` with
  `grant_type=urn:ietf:params:oauth:grant-type:device_code`; `authorization_pending` continue,
  `slow_down` adds 5 s to the interval, `expired_token` / `access_denied` fail, `access_token`
  succeeds. Sleep and clock are injected so the tests do not wait.
- Client id resolution: explicit argument → `POSTEL_GITHUB_CLIENT_ID` → **none**. No built-in id in
  G02 (U30). "None" raises `RemoteError(auth)` with a message naming both escapes
  (`POSTEL_GITHUB_CLIENT_ID` and PAT import) — it is a local configuration gap, not a remote fault,
  and `auth` is the only kind whose remedy is "the user must authorise/config first" (D7 of G01).
- Refresh: `grant_type=refresh_token`, `client_id`, `refresh_token`. Refresh response replaces both
  tokens (GitHub rotates refresh tokens); failure → `needs_reauth`.

### D7 Account state: a small JSON file until D03 lands the remote tables

- `<state_root>/github/account.json`, mode `0600`, atomic write, **no token, no token prefix, no
  header**. Fields: `login` / `platform_id` / `display_name` / `scopes` (list) / `auth_kind`
  (`oauth` / `pat`) / `connected_at` / `expires_at` (`null` when unknown) / `version`.
- What lives in `storage/db.py` stays untouched: `src/postel_studio/storage/db.py` is not edited in
  this slice (`git diff --stat -- src/postel_studio/storage/` is empty; see §7 evidence).
- Status is tri-state: `disconnected` (no account, no token), `connected` (account + token both
  present), `needs_reauth` (account present but token missing/expired without refresh) — the UI
  slice can render the difference without inventing a fourth state.
- A corrupt account file is an error (`AccountStoreError`), **never** a silent reset: silently
  logging the user out because of a parse bug is the kind of failure that is impossible to explain.
- `AccountStore` takes its path by injection; the default factory in `service.py` is the only place
  that reads `storage.paths.state_root()`.

### D8 Adapter scope: the full read half, honest capabilities

- G02 implements all **12 read operations** — the frozen `RemoteAdapter` is one interface, and a
  half-implemented adapter would force G03 to edit G02's module. The PR/issue/review read ops are
  data plumbing only: G03 still owns the user-visible list/detail surfaces and the raw-body
  rendering path, and nothing consumes these ops in the app yet.
- `GITHUB_PLATFORM_CAPABILITIES = frozenset({read, comment, pull_request})` records 17 §4's platform
  fact (and **never** `review`, U31). The G02 adapter's `capabilities()` returns the intersection
  with what it implements: `{read}`. G04 adds the write implementation and the effective set grows
  without touching the platform constant.
- All three write operations call `require_capability(capabilities(), needed, op=…)` first, so they
  raise `RemoteError(forbidden)` before any network call; the tests assert exactly that (never
  `NotImplementedError`, never a 200-shaped lie).

### D9 GitHub HTTP → PRP mapping (the contract this slice pins)

- Base URL default `https://api.github.com`, injectable (`GitHubEndpoints`), so the tests run
  against a real loopback server; no test leaves `127.0.0.1`.
- Request headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
  `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: postel-studio/<version>`, JSON body when a body
  is present. The token is never placed in a URL.
- Status → kind (closed table; nothing else is invented):

  | GitHub response | PRP kind | Notes |
  |---|---|---|
  | 304 | reuse cached body | ETag cache hit, not an error |
  | 401 | `auth` | service may refresh once + retry |
  | 403 with rate-limit signal (`X-RateLimit-Remaining: 0`, `Retry-After`, or message "rate limit") | `rate_limited` | primary or secondary limit; `retry_after` = header seconds / date delta / `X-RateLimit-Reset` − now, min 1, else 60 |
  | 403 otherwise | `forbidden` | rights, not credentials |
  | 404 | `not_found` | includes "README/file/tree/PR/issue missing" |
  | 409 | `conflict` | |
  | 422 | `conflict` | duplicate PR/comment validation; the only 409-family mapping 07 has (G01 D7) |
  | 429 | `rate_limited` | as above |
  | 5xx | `platform` | never auto-retried |
  | other 4xx | `platform` | |
  | timeout / connection reset | `network` | one retry for idempotent GETs, then raise |
  | malformed / undecodable JSON | `platform` | |

- `retry_after` is always positive (`RemoteError` enforces it). 429/403-limit without any header
  falls back to 60 s; the value is never used to sleep inside the adapter.
- ETag: per `(op, request URL)`; the adapter sends `If-None-Match` for reads and reuses the cached
  body on 304. The cache is bounded (64 entries, insertion-order eviction) so a long session does
  not grow forever.
- Pagination: `per_page=100` (configurable), `page` derived from the consumed-item offset stored in
  the G01 cursor (`pagination.query_fingerprint` + `resolve_offset` + `encode_cursor`); the next
  cursor exists only when GitHub sends `Link rel="next"`; last page → `next_cursor=None`;
  malformed/foreign cursor → `conflict`; `403/429` mid-iteration surfaces as `rate_limited`.
  Non-paginated operations (`listRefs`, `listComments`, `listReviews`, `getTree`) page internally
  (GitHub's Link) and cap at 30 pages / 3000 items; exceeding the cap is `platform`, **not** a
  silent truncation.
- `getTree(ref)` → `GET /git/trees/{ref}?recursive=1`; `truncated: true` is `platform`
  ("tree truncated"), never a partial tree (G01 D6 promises *all* entries).
- `getFile(ref, path)` → `GET /contents/{path}?ref=`; `content` is base64-decoded exactly (strict
  UTF-8; non-UTF-8 is `platform`); a >1 MiB file comes back with no inline content and is read from
  the **Git blob API** (`GET /git/blobs/{sha}`, same host/token) — not from the payload's
  `download_url`, so the token is never sent to a host chosen by a response body. `getReadme` uses
  `GET /readme?ref=` and returns its `path`.
- `listIssues` **excludes** entries carrying a `pull_request` key (GitHub shares the number
  namespace; G01 fake's divergence note), `getIssue` on a PR number is `not_found`.
- `listComments` uses `GET /issues/{n}/comments` (PR conversation comments per 17 §4) — not the
  inline review comments endpoint. Bodies are returned verbatim, markers intact (G01 D3).
- `listReviews` maps GitHub states `APPROVED` / `CHANGES_REQUESTED` / `COMMENTED` / `PENDING` /
  `DISMISSED` onto `ReviewState`; an unknown state is `platform` (closed mapping).
- `PullRequest.state` is `open`/`closed` only (merged = closed, 17 §2 has no merged field, G01
  Q2). `head` is `head.label` when the head repo differs from the base repo (fork: `owner:branch`),
  else `head.ref`; `base` is `base.ref`.
- `Commit.author` uses the linked GitHub user when present; an unlinked commit author is
  `Actor(platform_id="", login=name, display_name=name)` (git identity, documented). `date` is
  normalised to `YYYY-MM-DDTHH:MM:SSZ` (G01 D4).

### D10 Service surface (callable by later WS/UI slices)

`remote/github/service.py` exposes `GitHubService` (+ `open_github_service(...)` default factory):

| Method | Contract |
|---|---|
| `status()` | `AccountStatus(state: disconnected/connected/needs_reauth, login, auth_kind, scopes, expires_at)`; never a token |
| `connect_with_pat(token)` | validate → vault → account file → status; bad token = `RemoteError(auth)`, redacted |
| `begin_oauth(*, client_id=None, scopes=...)` | returns a flow object: `.authorize_url` + `.complete(timeout)`; loopback callback validated per D6 |
| `begin_device_flow(...)` | returns a flow object: `.user_code` / `.verification_uri` + `.wait(timeout)` |
| `disconnect()` | erase vault entries + clear account file; returns `status()` |
| `refresh_if_needed()` | refresh when expiring; `needs_reauth` on failure |
| read operations (`get_repo`, `list_refs`, …) | the 12 PRP reads over the adapter, with one 401-refresh-retry; every error redacted before it leaves the service |

No WS method, no HTTP route, no page, no new error code (D04/U04 own the protocol/views). The app
wiring of this service is a later slice; the factory exists so that wiring is one call.

### D11 Test strategy: real local servers, no mocked parser

- A real `http.server.ThreadingHTTPServer` on `127.0.0.1:0` implements **both** the fake OAuth
  endpoints and the fake GitHub REST endpoints used by the tests. The adapter/OAuth code talks
  real HTTP over loopback; JSON parsing, status handling, `Link` pagination, ETags, `Retry-After`
  and redirects are all the production code paths.
- The only injected boundary is the *timeout* case (a transport that raises the same
  `TransportError(timed_out=True)` a socket timeout produces), because a real hang would make CI
  slow and flaky; the transport itself is covered by real-server tests for every other status.
- Keyring integration is tested through an in-memory keyring-like object injected into
  `KeyringKeyProvider` (the real OS keyring is not available in CI): that proves the provider's
  store/lookup/format logic; the key-file path is tested for real (files on disk, modes, HKDF).
- Tests and CI are network-free: every server is loopback, and the live smoke (D12) is skipped
  unless explicitly enabled.
- 09 §2.1 reverse injections (3 new, appended to `tests/test_reverse_checks.py`; the 7 existing
  entries stay):
  1. **Token redaction**: drop the `redact(...)` call on the adapter's error message *and* embed the
     token in it → the "token never appears in errors/repr" test must go red.
  2. **PKCE/state validation**: make the loopback receiver accept the callback without comparing
     state → the wrong-state test must go red.
  3. **Capability honesty**: make `capabilities()` return the platform set (comment +
     `pull_request`) while the write ops raise `forbidden` → the honesty test must go red.

### D12 Live smoke is opt-in and never prints a token

- A test module reads `POSTEL_GITHUB_LIVE=1`; otherwise it is skipped (tests/CI stay network-free).
  Credentials come from `POSTEL_GITHUB_LIVE_TOKEN`, or `POSTEL_GITHUB_LIVE_CREDENTIALS` (a
  `~/.git-credentials`-shaped file, parsed without printing), against a repo named by
  `POSTEL_GITHUB_LIVE_REPO` (default `postel-studio/postel-studio`).
- It asserts the real repo's metadata, tree, README, commits and branches through the **adapter**
  (not `curl`), asserts every printed/returned string is token-free, and states exactly what was
  run in the spec/PR evidence — never "it works" without the command tail.

### D13 No silent dependency or boundary expansion

- One new runtime dependency: `cryptography` (AES-GCM, HKDF). Declared in the PR body per 09 §2.3,
  `uv.lock` committed, `check.sh`/CI green.
- No new third-party dependency for HTTP (`urllib`), keyring (`optional` import), or the fake
  servers (`http.server`).
- `pyproject.toml` / `uv.lock` changes are limited to that dependency; no new marker, no tool
  config change.

### D14 The vault is a capability boundary, not an OS boundary (honest security statement)

- The vault protects against **offline** disclosure: a copied `vault.json` alone is useless without
  the keyring/key file, and the key file alone is useless on another machine (D3).
- A local attacker running as the same user can read both the vault and the key; this is not
  defended against (17 §8 says the same about the MCP bearer token). Documented in the vault
  module docstring and the PR; no claim of OS-level isolation.

## 5. Boundary matrix (enumerated from the protocol/data model, not the happy path)

| Dimension | States that must be covered | Assertion covering it |
|---|---|---|
| master key | keyring available / keyring absent / keyring raises / keyfile only / keyfile copied to another machine / key file missing while vault exists / wrong key / corrupt vault JSON / tampered ciphertext / ciphertext moved between entries | `tests/test_security_vault.py::*` (one test per row) |
| vault IO | directory 0700 / file 0600 (including after rewrite) / atomic rewrite leaves a valid file / absent entry ≠ wrong key | `tests/test_security_vault.py::*` |
| redaction | `ghp_` / `gho_` / `ghu_` / `ghs_` / `ghr_` / `github_pat_` / 40-hex / `Bearer` / query params / text with no secret (unchanged) / adjacent secrets | `tests/test_security_redact.py::*` |
| credential | no account / PAT valid / PAT invalid / OAuth token valid / token expired with refresh / token expired without refresh / refresh rejected / account file corrupt / token entry deleted while account present | `tests/test_github_service.py::*` |
| OAuth | success / state mismatch / state missing / state replayed / provider `error=` / no `code` / timeout / device pending / slow_down / expired / denied / client id from arg / client id from env / no client id | `tests/test_github_oauth.py::*` + `tests/test_github_service.py::*` |
| HTTP status | 200 / 304 / 401 / 403-rights / 403-primary-limit / 403-secondary-limit / 404 / 409 / 422 / 429 / 500 / 502 / timeout / malformed JSON / non-UTF-8 file | `tests/test_github_adapter.py::*` + `tests/test_github_transport.py::*` |
| pagination | first / middle / last / empty / no `Link` / `Link` malformed / foreign cursor / malformed cursor | `tests/test_github_adapter.py::*` |
| repository shapes | normal / empty (0 refs, 0 commits, no README) / tree truncated / binary file / >1 MiB file via `download_url` / submodule entry / tag vs branch / draft PR / closed (merged) PR / PR number passed to `get_issue` / fork PR head / issues with labels / non-ASCII text | `tests/test_github_adapter.py::*` |
| capability | effective `{read}` / platform `{read,comment,pull_request}` / never `review` / each write op `forbidden` before any request | `tests/test_github_adapter.py::*` |
| account state | absent / connected / needs_reauth / disconnected after erase / no token byte in the JSON | `tests/test_github_service.py::*` |
| secret leakage | token in error message / exception chain / account JSON / `repr` / vault file bytes / test output | `tests/test_security_vault.py::*`, `tests/test_github_service.py::*`, `tests/test_github_adapter.py::*` |

## 6. Acceptance → test mapping

| Acceptance | Test |
|---|---|
| 1 · AES-256-GCM at rest, wrong/missing key fails closed, entry-bound ciphertext, 0600/0700 | `tests/test_security_vault.py::test_roundtrip_encrypts_at_rest`, `::test_file_and_dir_permissions_are_private`, `::test_wrong_key_fails_closed_without_reinitialising`, `::test_missing_key_file_with_existing_vault_fails_closed`, `::test_ciphertext_is_bound_to_its_entry`, `::test_tampered_ciphertext_fails_closed` |
| 2 · keyring → machine-bound keyfile order | `::test_keyring_provider_stores_and_reads_the_key`, `::test_keyfile_is_machine_bound`, `::test_keyring_falls_back_to_keyfile`, `::test_resolution_order_and_env_off_switch` |
| 3 · one redaction helper, applied at the boundary | `tests/test_security_redact.py::*`, `tests/test_github_adapter.py::test_error_messages_never_contain_the_token`, `tests/test_github_service.py::test_status_and_errors_never_contain_the_token` |
| 4 · PAT import end-to-end | `tests/test_github_service.py::test_pat_connect_validates_stores_and_reports_connected`, `::test_bad_pat_is_auth_error_without_token_leak` |
| 5 · OAuth PKCE/loopback/device/refresh | `tests/test_github_oauth.py::*` (real fake OAuth server), `tests/test_github_service.py::test_oauth_flow_stores_tokens_after_callback`, `::test_401_refreshes_once_and_retries`, `::test_refresh_failure_marks_needs_reauth` |
| 6 · 12 read ops + pagination + ETag + raw bodies | `tests/test_github_adapter.py::test_op_*` (one per operation), `::test_pagination_walks_all_pages_without_repeats`, `::test_etag_304_reuses_the_cached_body`, `::test_list_comments_returns_raw_bodies_byte_for_byte`, `::test_get_readme_returns_raw_text_and_path`, `::test_get_file_reads_text_and_large_files_via_the_blob_api` |
| 7 · 7-kind error normalisation | `tests/test_github_adapter.py::*error*` (parameterised over statuses), `::test_status_maps_onto_the_closed_taxonomy` (rate cases assert a positive `retry_after`), `::test_transport_failure_is_retried_once_then_network`, `::test_transport_failure_then_success_is_one_retry`, `::test_malformed_json_is_platform` |
| 8 · capability honesty | `::test_platform_capabilities_match_doc17`, `::test_effective_capabilities_are_read_only`, `::test_write_ops_are_forbidden_before_any_request`, `tests/test_reverse_checks.py` (G02 #3) |
| 9 · service surface, no protocol/page additions | `tests/test_github_service.py::test_service_surface_exposes_the_twelve_reads`, `::test_status_starts_disconnected`, `::test_tokens_deleted_but_account_present_is_needs_reauth`, plus the codemap/`check.sh` evidence that no `api/`/`web/` diff exists |
| 10 · gates, codemap, layers, reverse injections | `bash scripts/check.sh all` + §7 evidence; the `LAYERS` registrations are enforced by `scripts/gate-layers.py`; 3 G02 rows in `tests/test_reverse_checks.py` |
| live smoke (D12) | `tests/test_github_live.py` (opt-in; skipped without `POSTEL_GITHUB_LIVE=1`) |

## 7. Executable evidence

> Every number below is pasted from a real run (09 §3.4), not remembered. Run from the worktree root
> on branch `feat/g02-github-auth-read` **rebased onto `main` = `db8247a` (D02 schema v9 + R02 provider
> seam)** — the numbers were re-collected after that rebase, not carried over from an earlier run.
> `head` below is the commit the evidence commands ran against (the evidence commit itself is the
> tip after this doc-only refresh).

```bash
# 1) 09 §1.1: the repo's own guard accepts this slice as spec-first
python3 scripts/check-spec-first.py; echo "rc=$?"
```

```text
base: db8247aad498e361e900cff9823d1644569e7b9e  head: fc51fcf5844133965c18e4308bb955a6a785da1c
first commit: 049e1008b4 docs(g02): spec for GitHub auth, vault and read adapter
spec files in first commit: ['docs/design/issues/G02-github-auth-read.md']
✅ 09 §1.1 spec-first OK
rc=0
```

```bash
# 2) vault / redaction / transport / adapter / OAuth / service — every HTTP exchange is real
#    loopback HTTP; no test leaves 127.0.0.1
uv run python -m pytest --no-cov tests/test_security_redact.py tests/test_security_vault.py \
  tests/test_github_transport.py tests/test_github_adapter.py tests/test_github_oauth.py \
  tests/test_github_service.py
```

```text
145 passed in 52.05s
```

```bash
# 3) 09 §2.1: the three G02 reverse injections plus every pre-existing R01/G01 one
uv run python -m pytest --no-cov tests/test_reverse_checks.py -k "G02 or G01 or R01"
```

```text
10 passed, 105 deselected in 3.39s
```

```bash
# 4) opt-in live smoke against a real public repo (D12). The token is read from the operator's
#    ~/.git-credentials by the test, used in the Authorization header only, and never printed:
#    no command output above/below contains it.
POSTEL_GITHUB_LIVE=1 POSTEL_GITHUB_LIVE_CREDENTIALS=$HOME/.git-credentials \
  uv run python -m pytest --no-cov tests/test_github_live.py
```

```text
1 passed in 3.72s
```

**What the live run actually did** (default `POSTEL_GITHUB_LIVE_REPO=postel-studio/postel-studio`,
the project's own public repository): `get_repo` (owner/name/default branch), `list_refs`
(branches + tags), `get_tree(default_branch)` (259 entries), `get_readme` (path + text) and
`list_commits` (first page) all through `GitHubReadAdapter` over real `api.github.com` HTTP. The test
asserts the token appears in none of the returned/derived strings and that no value it prints has a
credential shape (`contains_secret`). The run used the operator's existing PAT from
`~/.git-credentials`; no credential was written to the repo, the vault fixture or any output.

```bash
# 5) full gate (lint / format / types / test+cov / docs / layers / codemap / secrets)
bash scripts/check.sh all; echo "rc=$?"
```

```text
=== lint ===
All checks passed!
✅ lint
=== format ===
213 files already formatted
✅ format
=== types ===
Success: no issues found in 117 source files
✅ types
=== test ===
Required test coverage of 60.0% reached. Total coverage: 89.35%
1244 passed, 1 skipped in 238.84s (0:03:58)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 86 / 内联行号 94 / 模块符号行 668 / 模块符号跳过 93 / 符号行 15 / 行数表 45 / 链接 447 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（56 个模块，56 条登记）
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

```bash
# 6) layer gate alone (the 10 new G02 registrations next to G01's 5 and R02's)
uv run python scripts/gate-layers.py
```

```text
✅ 层依赖门禁通过（56 个模块，56 条登记）
```

```bash
# 7) packaging smoke (same wheel path as CI; not part of `all`)
bash scripts/check.sh build; echo "rc=$?"
```

```text
0.2.0
✅ build

质量门禁全部通过
rc=0
```

## 8. Files touched

- new `src/postel_studio/security/{__init__,redact,vault}.py`
- new `src/postel_studio/remote/github/{__init__,transport,adapter,oauth,account,service}.py`
- new `tests/test_{security_redact,security_vault,github_transport,github_adapter,github_oauth,github_service,github_live}.py`
- new `tests/fixtures/{loopback,fake_github,fake_oauth}.py` (real loopback GitHub/OAuth servers, test-only)
- edit `tests/test_reverse_checks.py` (3 G02 injections appended; nothing removed)
- new `docs/codemap/03-modules/security.md` and `docs/codemap/03-modules/github.md`; edits to
  `docs/codemap/README.md` (reading tree/coverage), `docs/codemap/03-modules/README.md` (8 line-count
  rows), `docs/codemap/02-layers.md` (package layers, import edges, forbidden table),
  `docs/codemap/05-change-impact.md` (credential red line #12) and
  `docs/codemap/06-pitfalls.md` (T52–T55)
- edit `scripts/gate-layers.py` (9 `LAYERS` registrations + the network/http/server constants)
- edit `pyproject.toml` + `uv.lock` (only `cryptography`)
- new this document

## 9. Prohibitions

- Do not store, return, log or print a token anywhere outside the vault; do not put a token in a URL.
- Do not loosen the G01 layer registrations (`remote/types|errors|pagination|adapter|fake` stay
  IO-free) — network goes in the new modules with their own registrations.
- Do not touch `api/`, `web/`, `storage/` (`storage/db.py` included), `runtime/`, `gitops/`,
  `domain/`; no new WS method, HTTP route, page or error code.
- Do not use `requests`/`httpx`/`aiohttp` at runtime (not dependencies; stdlib `urllib` only).
- Do not mock the JSON parser or the HTTP status handling in tests: real loopback servers.
- Do not re-initialise a vault over an existing one, and do not "repair" a corrupt account file by
  silently logging the user out.
- Do not advertise a capability whose operation is not implemented (D8), and do not declare
  `review` on GitHub (U31).
- Do not add a bundled OAuth client id (U30): the user-supplied override is the G02 path.

## 10. Not done / not verified

- **Not done**: write operations (G04/G05), markers (G05), local adapter (G06), conformance runner
  across adapters (G07), remote-token revocation (public client has no secret), bundling the
  `keyring` dependency (Q1), the OAuth App registration/bundled client id (U30), app/WS wiring and
  pages (D04/U04/V01), `storage/db.py` remote tables (D03).
- **Not verified**: a real OS keyring backend in CI (the provider is tested with an injected
  keyring object; the key-file fallback is tested for real); GitHub's expiring-token mode against
  the real service (the fake OAuth server exercises the refresh path; the live smoke uses the
  operator's non-expiring PAT); very large repositories beyond the 30-page internal cap.

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | Bundle `keyring` as a declared dependency (or use `secret-tool`) so the primary key source works on a stock install | M3 hardening | optional import + machine-bound key-file fallback; documented in D3 |
| Q2 | Where should remote account/token metadata live once D03 lands the remote tables | D03 | JSON account file in the state root (D7); no `storage/db.py` change |
| Q3 | Should `GitHubService` be constructed in `api/app.py` (assembly) or lazily by the WS handler | V01/D04 | `open_github_service(...)` factory now; wiring slice decides |
| U30 | Registering/bundling the default GitHub OAuth App | M3 deployment | user-supplied client id works; bundled id deferred |
| U31 | `submitReview` in scope | G04 | GitHub never declares `review`; the adapter raises `forbidden` |
