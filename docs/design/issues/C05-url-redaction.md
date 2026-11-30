# C05 · One shared URL redaction helper — a userinfo password is not a token *shape*

- **Type** chore (security) · **Size** S · **Branch** `feat/c05-url-redaction` · **Depends on** nothing.
- **Write scope**: `src/postel_studio/security/`, `src/postel_studio/remote/`,
  `src/postel_studio/sync_service.py`, `src/postel_studio/repo_service.py`,
  `src/postel_studio/diagnostics.py`, `src/postel_studio/storage/backup.py`, `tests/`,
  `docs/design/issues/C05-*`, `docs/codemap/`, `scripts/gate-layers.py`.
  Plus three files approved by the lead for the egress fix (D2): `src/postel_studio/domain/protocol.py`,
  `src/postel_studio/api/repository.py`, `src/postel_studio/logging.py` — one redaction call each.
  **No** schema change, **no** new error code, **no** new dependency, **no** `web/` edit (U02 owns
  `web/assets.py`), **no** new module (so `scripts/gate-layers.py` needs no new registration).
- **Found by**: reviewing V06's credential handling ([V06](V06-remote-sync.md) §5). V06 added a local
  `sync_service.scrub_remote_url` for its own surface, which made the rule exist in exactly one place
  while the *general* helper stayed shape-only. This chore moves the rule to the shared helper and
  routes every URL egress through it.

**User path**: a user has a remote whose URL carries an embedded password — the shape `git clone
https://alice:s3cret@github.com/o/r.git` leaves behind, and the shape some hosts print when they
hand you a clone URL. That URL is real user data: it lands in `repos.origin_url`, it is read back on
every bind, and from there it flows into the repo payload the page renders, into `doctor`, into the
kernel log, and into any adapter error whose body quotes the request. The generic redactor does not
touch it (a password is not token-shaped), so today the password is printed **as-is** in five of
those places. After this chore the password is gone from all of them, and the rule that removes it
exists once.

## 1. The class of bug (why "shape redaction" cannot cover it)

`security/redact.py` matches credential **shapes**: `ghp_…`, `Bearer …`, `?access_token=…`, a bare
40-hex OAuth token. That is the right design for a *text* redactor: a string is not a URL, and
guessing "this run of characters might be a URL password" would corrupt ordinary prose
(`alice:s3cret@host` is a legitimate thing to write in a sentence, a commit message or a test
fixture).

A URL, by contrast, **does** have userinfo grammar: `scheme://user:password@host/path`. Anything
that knows it is looking at a URL can drop the `user:password@` part without guessing, because the
userinfo is never needed downstream — the host and path are what a human reads, and authentication
comes from the vault, never from the URL (17 §8, V06 D6). Measured on `origin/main` (`8d1288e`):

```text
$ cd <worktree> && PYTHONPATH=src:. python3 /tmp/c05_probe.py     # probe kept in §6
[LEAK] 1 security.redact.redact(URL): redact()='https://alice:s3cret@github.com/o/r.git' contains_secret()=False
[LEAK] 2 adapter error detail: message="GitHub refused this request (403): fatal: unable to access 'https://alice:s3cret@github.com/o/r.git'"
[safe] 3 sync_service.remote_url(): remote_url()='https://github.com/o/r.git'
[safe] 3b sync FetchResult.remote_url: state=unreachable remote_url='https://github.com/o/r.git'
[LEAK] 4 diagnostics line: detail='openai_chat/deepseek-chat（https://alice:s3cret@api.example.invalid/v1）凭据已配置'
[safe] 5 backup manifest: vault_refs=('<invalid reference>',) manifest_has_secret=False
[LEAK] 6 kernel log line: log='2026-11-30 17:50:04,901 INFO postel_studio.sync sync failed for https://alice:s3cret@github.com/o/r.git'
[LEAK] 6b logging.redact directly: redact()='x https://alice:s3cret@github.com/o/r.git y'
[LEAK] 7 protocol.repo_payload originUrl: originUrl='https://alice:s3cret@github.com/o/r.git'
[LEAK] 7b legacy repo.bind payload originUrl: originUrl='https://alice:s3cret@github.com/o/r.git'
[safe] 8 frame error message_safe: message_safe()='failed to fetch https:/<路径>'
```

`contains_secret()` answering **False** for that string is not a bug in `contains_secret`; it is the
gap this chore names. Five leaks, four already-safe surfaces — the inventory in §3 keeps them apart
so the next reader does not "fix" a surface that was already covered.

## 2. Rulings (D1–D6, write-once)

**D1 — One helper, two functions.** `security/redact.py` gains:

| function | contract |
|---|---|
| `strip_url_userinfo(text)` | the **only** implementation of "drop the userinfo of every `scheme://authority` run in this string". Leaves a run with no `@` alone. Non-URL strings pass through byte-identical (a local path, an scp-like `git@host:path`, prose). |
| `redact_url(text)` | `strip_url_userinfo(redact(text))`: the shape pass **first** (so `https://x:ghp_…@host` loses its token to `***` before the authority is dropped), then the userinfo drop. |

`redact` itself is **unchanged** — it stays shape-only, because that is its contract (and the reason
it can be called on arbitrary text). Both new functions are pure, `re`-only, no IO, no package
imports: the layer rule for `security/redact.py` (`_SECURITY_REDACT_FORBIDDEN`) is untouched.

**D2 — Redact at egress, never at persistence.** The `user:password@` must be dropped where a URL
*leaves* the kernel (a message, a log line, a payload, a manifest, an event), **not** where it is
stored or read. `gitops.origin_url()` returns what git reports, `repos.origin_url` stores it, and
`RepoService.update()` writes `bound.repo` back to the database: redacting at any of those points
would persist a **lossy** origin URL and quietly corrupt the binding to fix a display problem. The
next person who notices a leak must fix the egress, not move the redaction inward. (Same discipline
as G02 D5: redaction happens at the boundary that builds the message, never at the source of truth.)

**D3 — The userinfo rule has exactly one implementation.** `sync_service.scrub_remote_url` keeps its
name and docstring (V06's call sites and tests keep working) but becomes a delegation to
`redact_url(url.strip())`. `logging.redact` — which deliberately keeps its **own** shape set
(`ghp_`/`github_pat_`/`pypi-`/`sk-`/`AKIA` + `Bearer` + assignments, because log lines must keep
paths and stack frames while frames must not, see 05 §4.2) — appends `strip_url_userinfo(...)` as its
last step. Rationale for *not* routing the log through `redact`: `redact` treats a bare 40-hex run as
a token, and the kernel log prints **commit shas**; letting the shared shape pass run over log lines
would start redacting shas. The *rule* is shared; the shape sets stay separate for the documented
reason. A test asserts the userinfo-drop implementation appears exactly once in `src/`.

**D4 — `scrub_remote_url` keeps its behaviour, byte for byte.** Same output for every input V06's
tests cover (plain URL, token in userinfo, local path, `ssh://git@host/…`, scp-like, port, no path),
because `redact_url` reproduces the `partition("://")` → last-`@` semantics while also working
mid-string (which the old implementation could not: it only stripped when the *whole* string was the
URL).

**D5 — The mask is not an option.** The userinfo is dropped **outright**, not rewritten to
`alice:***@`. A masked password still leaks three things to anyone reading a log: that a password
exists, its length, and its position — and "we masked it" invites a reviewer to stop looking. The
result stays a recognisable URL (`scheme://host/path`), which is all any consumer needs.

**D6 — The git credential header is not in this class, and is named here anyway** (lead's question).
The sync path's `GIT_CONFIG_VALUE_0` (`Authorization: Basic base64(user:token)`) *is* a credential
string. It never reaches a result, an event or a payload: `FetchResult`/`PushResult` carry ids, shas,
branch names, counts, a fixed sentence and the scrubbed URL; `_emit` payloads carry ids/branch/sha/
state; `GitCredential.__repr__` prints only the source name and the env **keys**. Two gaps found
while checking, both fixed here rather than recorded: `_Channel` (the private frozen dataclass that
holds the child env) inherited a dataclass `repr` that printed the header value — one `repr()` away
from a log line — so it now defines an explicit safe `__repr__` (URL scrubbed, env reduced to its
**keys**); and a test asserts the base64 header value appears in neither `repr()` of the results nor
any emitted event value.

**D7 — A path-`@` URL is not a userinfo URL** (found while moving the rule, same class). V06's
`git_credentials.http_scope` dropped userinfo with `rest.split("@", 1)[-1]` — the *first* `@` of the
whole tail. For `https://host/o@r.git` (no userinfo; `@` in the **path**) that scopes the header to
`https://r.git/`, i.e. the token would be sent to a scope that never matches and authentication
would fail. Fixing it belongs to this chore because it is the same parse: the scope now uses the
shared `strip_url_userinfo` (authority-only) and partitions the authority at `/`. V06's own A13 test
(scope = `https://github.com/o/r.git` for a userinfo URL) is unchanged and still green. This is the
one behaviour change in the PR beyond "a credential disappears", and it is stated here rather than
smuggled in.

## 3. Inventory — every place a *URL* (not arbitrary text) reaches a message/log/payload

Verdicts: **fixed** (this PR), **already safe** (with the reason), **no site** (nothing to route).

| # | Surface | How a URL gets there | Measured before | Verdict | Proof |
|---|---|---|---|---|---|
| 1 | `security/redact.py::redact` | any text | `redact()` returns the URL unchanged | **fixed**: `redact_url` + `strip_url_userinfo` added, `redact` unchanged (D1) | `test_redact_url_drops_userinfo_*` |
| 2 | GitHub **adapter error detail** (`remote/github/errors.py::error` / `error_message`) | GitHub's error body quotes the request URL | `s3cret` in `RemoteError.message` | **fixed**: `redact_url` at the constructor | `test_adapter_error_detail_never_carries_the_userinfo` |
| 3 | GitHub **service** status/`_redacted` detail (`remote/github/service.py`) | every read/write error crosses this boundary | same string, second funnel | **fixed**: `redact_url` | `test_service_redacted_detail_never_carries_the_userinfo` |
| 4 | GitHub **OAuth** error detail (`oauth.py` → `errors.error`) | token endpoint bodies | same funnel as #2 | **fixed** by #2 (one constructor) | covered by #2's unit + `test_github_oauth.py` (unchanged, still green) |
| 5 | GitHub **transport** failure (`remote/github/transport.py::TransportError`) | timeout / connection failure | message is a fixed sentence + exception **class name**, never the URL | **already safe**: the URL is deliberately not formatted in | `test_transport_failure_message_never_carries_the_url` |
| 6 | **sync result** `FetchResult.remote_url` | `git config remote.origin.url` | scrubbed by V06's local helper | **fixed** (single implementation): `scrub_remote_url` → `redact_url` (D3/D4) | `test_sync_result_remote_url_has_no_userinfo` |
| 7 | **sync** public read `SyncService.remote_url()` | same | same | **already safe**, D3 delegation keeps it | `test_sync_remote_url_read_has_no_userinfo` + `test_scrub_remote_url_...` (V06, unchanged) |
| 8 | **diagnostics** line (`diagnostics.check_agent`) | `POSTEL_BASE_URL` may be `https://user:pw@host/v1` | `s3cret` in the rendered `doctor` line and its log | **fixed**: `redact_url(config.base_url)` | `test_doctor_line_never_carries_the_base_url_userinfo` |
| 9 | **backup manifest** (`storage/backup.py`) | `remote_accounts.token_ref` is user data | `<invalid reference>`: a URL is not a vault entry name | **already safe**: two gates (name shape + `contains_secret`); the manifest never carries `repos.origin_url` at all | `test_backup_manifest_never_carries_a_url_userinfo` |
| 10 | **repo payload** `originUrl` (`domain/protocol.py::repo_payload`) | `repos.origin_url` → every `repo.*` frame | `s3cret` in the payload | **fixed**: `redact_url(...)` (lead-approved egress call) | `test_repo_payload_origin_url_has_no_userinfo` |
| 11 | **legacy repo payload** (`api/repository.py::_split`) | `repo.bind`/`repo.list`/`repo.get` (M3 handlers) | `s3cret` in the payload | **fixed**: `redact_url(...)` (lead-approved egress call) | `test_legacy_repo_payload_origin_url_has_no_userinfo` |
| 12 | **kernel log line** (`logging.RedactingFormatter` / `logging.redact`) | any `logger.info("… %s", url)` | `s3cret` in `logs/kernel.log` | **fixed**: `strip_url_userinfo` as the last step (D3) | `test_kernel_log_line_never_carries_the_userinfo` |
| 13 | **frame error `message`** (`api/errors.message_safe`) | any `FrameError` message | already turned into `https:/<路径>` by the absolute-path rule | **already safe**: a URL with `//` is an absolute-path run; the whole thing is replaced | `test_frame_error_message_never_carries_the_userinfo` |
| 14 | **`repo_service`** error messages | bind/read failures | messages are static `_MESSAGES`; the origin never enters one | **no site** (asserted, not assumed) | `test_repo_service_error_never_echoes_the_origin` |
| 15 | **git credential scope** (`git_credentials.http_scope`) | `http.<url>.extraHeader` config key | drops userinfo by design (V06 A13 test); but a path-`@` URL scoped to its own tail (D7) | **fixed** (shared rule + correct authority split); still not an egress site | `test_credential_environment_...` (V06, unchanged) + `test_http_scope_ignores_an_at_sign_in_the_path` |
| 16 | **`web/` payloads** | render whatever the frames carry | inherits #10/#11 | **no separate site**; `web/assets.py` untouched (U02 owns it) | #10/#11 |
| 17 | **credential header value** (`_Channel.env`) | child env for one git command | not in any result/event; `_Channel` `repr` printed it | **fixed** (D6): `repr=False` + assertions | `test_credential_header_value_never_reaches_a_result_or_event` |

## 4. Acceptance → test mapping (09 §1.2)

The acceptance string is the seeded URL `https://alice:s3cret@github.com/o/r.git`; "cannot appear"
means neither `s3cret` nor the `alice:` userinfo prefix, and never a masked variant either.

| # | Acceptance | Test |
|---|---|---|
| AC1 | The helper drops userinfo outright and leaves non-URL text alone (D1/D5) | `tests/test_url_redaction.py::test_redact_url_drops_userinfo_outright` · `::test_redact_url_leaves_non_url_text_untouched` · `::test_redact_url_is_idempotent_and_keeps_the_shape_of_the_url` |
| AC2 | An **adapter error detail** never carries it | `::test_adapter_error_detail_never_carries_the_userinfo` |
| AC3 | A **sync result** never carries it | `::test_sync_result_remote_url_has_no_userinfo` · `::test_sync_remote_url_read_has_no_userinfo` |
| AC4 | A **diagnostics line** never carries it | `::test_doctor_line_never_carries_the_base_url_userinfo` |
| AC5 | A **backup manifest** never carries it | `::test_backup_manifest_never_carries_a_url_userinfo` |
| AC6 | A **bound-repo payload** never carries it (both payload builders) | `::test_repo_payload_origin_url_has_no_userinfo` · `::test_legacy_repo_payload_origin_url_has_no_userinfo` |
| AC7 | A **kernel log line** never carries it | `::test_kernel_log_line_never_carries_the_userinfo` |
| AC8 | There is **one** implementation of the userinfo rule (D3) | `::test_the_userinfo_strip_is_implemented_exactly_once` |
| AC9 | The credential header value never reaches a result or event (D6) | `::test_credential_header_value_never_reaches_a_result_or_event` |
| AC10 | Surfaces that were already safe stay safe (and are proven, not assumed) | `::test_transport_failure_message_never_carries_the_url` · `::test_frame_error_message_never_carries_the_userinfo` · `::test_repo_service_error_never_echoes_the_origin` |
| AC9b | The credential **scope** keeps the authority only, even when the path contains `@` (D7) | `::test_http_scope_ignores_an_at_sign_in_the_path` |
| AC11 | V06's behaviour is unchanged (D4) | existing `tests/test_sync.py` (unchanged) |
| AC12 | Reverse injection: replacing the strip with plain `redact` turns the userinfo test red (09 §2.1) | `tests/test_reverse_checks.py` — two appended entries: helper unit test + adapter-surface test |

## 5. Boundary matrix (from the URL grammar, not the happy path)

| input | expected |
|---|---|
| `https://alice:s3cret@github.com/o/r.git` | `https://github.com/o/r.git` |
| `https://alice:s3cret@github.com` (no path) | `https://github.com` |
| `http://u:p@127.0.0.1:8080/demo.git` | `http://127.0.0.1:8080/demo.git` (port survives) |
| `ssh://git@host/o/r.git` | `ssh://host/o/r.git` |
| `git@github.com:o/r.git` (scp-like) | unchanged — no `://` grammar, and dropping `git@` would change what the string means |
| `/srv/git/r.git` (local path) | unchanged |
| `https://x:ghp_<36>@host/r.git` | `https://host/r.git` (shape pass first, then userinfo) |
| `https://u:p@host/r.git?access_token=abc` | `https://host/r.git?access_token=***` |
| `https://host/o@r.git` (`@` outside the authority) | unchanged — `@` in the path is not userinfo |
| `HTTPS://A:p@H/x` (uppercase scheme) | `HTTPS://H/x` |
| prose containing `alice:s3cret@host` but no `://` | unchanged (this is why D1 keeps `redact` shape-only) |
| already-redacted text | unchanged (idempotent) |
| `""` | `""` |

## 6. Red-before / green-after evidence

The probe used for red-before is reproduced verbatim below so the numbers in §1 can be re-taken; it
is not committed (it seeds a temporary `POSTEL_HOME`, a real bare remote, a real state DB, a real
loopback GitHub server and the real log handler).

```text
site 1  security.redact.redact              LEAK   redact()='https://alice:s3cret@github.com/o/r.git'
site 2  adapter error detail                LEAK   message="GitHub refused this request (403): … 'https://alice:s3cret@github.com/o/r.git'"
site 3  sync_service.remote_url()           safe   'https://github.com/o/r.git'
site 3b sync FetchResult.remote_url         safe   state=unreachable remote_url='https://github.com/o/r.git'
site 4  diagnostics line                    LEAK   detail='…（https://alice:s3cret@api.example.invalid/v1）凭据已配置'
site 5  backup manifest                     safe   vault_refs=('<invalid reference>',)
site 6  kernel log line                     LEAK   log='… sync failed for https://alice:s3cret@github.com/o/r.git'
site 6b logging.redact                      LEAK   'x https://alice:s3cret@github.com/o/r.git y'
site 7  protocol.repo_payload originUrl     LEAK   'https://alice:s3cret@github.com/o/r.git'
site 7b legacy repo.bind originUrl          LEAK   'https://alice:s3cret@github.com/o/r.git'
site 8  frame message_safe                  safe   'failed to fetch https:/<路径>'
```

Green-after evidence (the same script, re-run on the final commit) and the gate tails are appended
by the evidence commit at the end of this branch, per 09 §3.4 — numbers only from pasted output.

## 7. Not done / not verified (stated, not implied)

- **`web/assets.py` is untouched** (U02 owns the file in this wave). The page's `originUrl` row is
  fed by #10/#11, so the fix lands without touching the frontend; a browser acceptance run for this
  change would be U02's, and this slice does not claim one.
- **The http_scope fix (D7) is a behaviour change** and is listed as such: it only ever affects a
  remote URL whose *path* contains `@` and which carries no userinfo; before, the header was scoped
  uselessly, so the failure mode was "auth does not work", never "token goes somewhere else".
- **No audit-row site.** `audit.jsonl` rows carry `action`/`tool`/`decision`/ids, never a URL; the
  inventory records that as "no site" rather than adding a redaction pass nobody needs.
- **A crash dump of a local variable** (`_Channel` in a traceback frame) is outside this slice: D6
  removes the `repr` foot-gun, but Python tracebacks print locals with `repr`, and proving "no
  credential in any traceback" is a different mechanism (a `sys.excepthook` filter) than a helper.
  Named here so the claim stays honest.
- Two pre-existing reverse injections (G02 #1, G04 #3) anchored on
  `from postel_studio.security.redact import redact` inside `remote/github/errors.py`. That import is
  now `redact_url`, so the anchors were repointed to it — same defect ("the redactor becomes the
  identity function"), same target tests. Without that, those two entries would have become silent
  no-ops (`_apply_patches` fails on a zero-hit anchor rather than passing, which is why this surfaced).
- The `_POSIX_PATH` rule in `api/errors.message_safe` is what makes #13 safe; if that rule is ever
  narrowed to "paths that exist", a URL would stop being redacted there and #13 becomes a leak. Noted
  in the codemap pitfall entry.

## 8. Codemap changes (this PR)

- `05-change-impact.md` — security red line 5 gets the URL-egress row (additive); new pitfall entry
  `T83` (the lesson is general: *shape redaction cannot see URL userinfo; redact at egress and only
  there*).
- `03-modules/security.md` — `strip_url_userinfo` / `redact_url` in the symbol table + the new ruling.
- `03-modules/sync.md` — `scrub_remote_url` now delegates (D3/D4).
- `03-modules/logging.md` — the last step is the shared strip; its own shape set stays.
- `03-modules/diagnostics.md`, `repository.md`, `protocol.md`, `github.md` — the one-line change
  each, where the page names the surface (plus the symbol-line numbers that moved).
- `02-layers.md` — the new downward edges (`security.redact.*` ← domain/protocol, logging,
  api/repository, diagnostics, sync_service, git_credentials, remote/github/*) in the allowed-edge
  table; `03-modules/README.md` line counts.
- `01-overview.md` / `04-capabilities.md` — `protocol.py` line references moved by the docstring
  added in this PR; corrected (the gate caught all of them).
- Not touched, because nothing changed there: `repo-service.md` / `storage-backup.md` / `sync.md`'s
  behaviour sections beyond the delegation note. `repo_service.py` and `storage/backup.py` have **no
  code change** — inventory rows 9 and 14 record them as already safe / no site.

## 9. Evidence (pasted, not remembered — 09 §3.4)

### 9.1 Green-after, same probe as §6 (`/tmp/c05_probe.py`, final commit)

```text
[safe] 1b security.redact.redact_url(URL): redact_url()='https://github.com/o/r.git'
[safe] 2 adapter error detail: message="GitHub refused this request (403): fatal: unable to access 'https://github.com/o/r.git'"
[safe] 3 sync_service.remote_url(): remote_url()='https://github.com/o/r.git'
[safe] 3b sync FetchResult.remote_url: state=unreachable remote_url='https://github.com/o/r.git'
[safe] 4 diagnostics line: detail='openai_chat/deepseek-chat（https://api.example.invalid/v1）凭据已配置'
[safe] 5 backup manifest: vault_refs=('<invalid reference>',) manifest_has_secret=False
[safe] 6 kernel log line: log='2026-11-30 18:21:36,725 INFO postel_studio.sync sync failed for https://github.com/o/r.git'
[safe] 6b logging.redact directly: redact()='x https://github.com/o/r.git y'
[safe] 7 protocol.repo_payload originUrl: originUrl='https://github.com/o/r.git'
[safe] 7b legacy repo.bind payload originUrl: originUrl='https://github.com/o/r.git'
[safe] 8 frame error message_safe: message_safe()='failed to fetch https:/<路径>'
```

Site 1 (`redact`) still prints LEAK on purpose: it is the *gap*, not a surface — D1 keeps it
shape-only, and §1's `contains_secret()=False` is the contract that stays true.

### 9.2 Reverse injection (09 §2.1) — replacing the strip with plain `redact` turns it red

```text
$ REVERSE_SHOW_RED=1 uv run pytest --no-cov -q -s tests/test_reverse_checks.py -k C05
--- injected: C05 #1：redact_url 退回纯 redact（URL userinfo 密码重新出现在每一处出口） ---
___________________ test_redact_url_drops_userinfo_outright ____________________
>       assert cleaned == "https://github.com/o/r.git"
E       AssertionError: assert 'https://alic...b.com/o/r.git' == 'https://github.com/o/r.git'
E         - https://github.com/o/r.git
E         + https://alice:s3cret@github.com/o/r.git
1 failed in 0.12s
```

`C05 #2` is the same injection against `test_adapter_error_detail_never_carries_the_userinfo` and
goes red on the surface assertion (`text = "GitHub refused this request (403): fatal: unable to
access 'https://alice:s3cret@github.com/o/r.git'"`), which proves the *call site* really goes
through the helper — a helper that works but is never wired up would leave #2 green.

### 9.3 `bash scripts/check.sh all` (tail)

```text
=== lint ===   All checks passed!            ✅ lint
=== format ===                             ✅ format
=== types ===                              ✅ types
=== test ===   2470 passed, 1 skipped in 298.44s
               Required test coverage of 60.0% reached. Total coverage: 89.02%   ✅ test
=== docs ===   ✅ 文档门禁通过（md 文件 136 / 内联行号 147 / 内联行号跳过 1 / 模块符号行 1520 /
               模块符号跳过 258 / 符号行 18 / 行数表 101 / 链接 845 / 页面 id 1）
=== layers === ✅ 层依赖门禁通过（113 个模块，113 条登记）
=== codemap == ✅ 代码与代码地图同时改动
=== secrets == ✅ secrets
质量门禁全部通过
```

### 9.4 Diffstat (`git diff --stat origin/main...HEAD`)

```text
 26 files changed, 1251 insertions(+), 147 deletions(-)
  docs/codemap/01-overview.md                        |   8 +-
  docs/codemap/02-layers.md                          |   8 +-
  docs/codemap/03-modules/README.md                  |  18 +-
  docs/codemap/03-modules/diagnostics.md             |  48 +-
  docs/codemap/03-modules/github.md                  |  12 +-
  docs/codemap/03-modules/logging.md                 |  22 +-
  docs/codemap/03-modules/protocol.md                |   4 +-
  docs/codemap/03-modules/repository.md              |  26 +-
  docs/codemap/03-modules/security.md                |  31 +-
  docs/codemap/03-modules/sync.md                    |  34 +-
  docs/codemap/04-capabilities.md                    |   2 +-
  docs/codemap/05-change-impact.md                   |   4 +-
  docs/codemap/06-pitfalls.md                        |  41 +-
  docs/design/issues/C05-url-redaction.md            | 340 ++++
  src/postel_studio/api/repository.py                |   7 +-
  src/postel_studio/diagnostics.py                   |   6 +-
  src/postel_studio/domain/protocol.py               |  16 +-
  src/postel_studio/logging.py                       |  17 +-
  src/postel_studio/remote/github/errors.py          |  21 +-
  src/postel_studio/remote/github/git_credentials.py |   8 +-
  src/postel_studio/remote/github/service.py         |  16 +-
  src/postel_studio/security/__init__.py             |  14 +-
  src/postel_studio/security/redact.py               |  63 +-
  src/postel_studio/sync_service.py                  |  49 +-
  tests/test_reverse_checks.py                       |  32 +-
  tests/test_url_redaction.py                        | 551 ++++++++
```

Note on the codemap edits: the doc gate caught **77** stale `| symbol | line |` rows and inline
`file.py:NNN` references in five pages, all of them pre-existing drift that this PR's small code
edits pushed over the edge. They are corrected mechanically (recomputed from the source) rather
than by guessing — a gate-red branch is not "already broken", and leaving it red would hide the
next real drift.
