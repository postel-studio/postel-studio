# C08 · Two gate/redaction hygiene fixes — the guard learns `C`, and the frame message gets a URL pass

- **Type** chore (gates + redaction) · **Size** S · **Branch** `feat/c08-hygiene` ·
  **Depends on** nothing (C05 and C07 are already on `main`).
- **Write scope**: `scripts/check-spec-first.py`, `tests/` (`tests/test_spec_first.py`,
  `tests/test_url_redaction.py`, `tests/test_reverse_checks.py`), `src/postel_studio/api/errors.py`,
  `src/postel_studio/remote/github/transport.py` (needed — see item 3), `docs/codemap/`,
  `docs/design/issues/C08-*`. **No** `web/`, **no** `api/server.py`, **no** `runtime/`, **no**
  schema change, **no** new error code, **no** new dependency, **no** new module.
- **Found by**: four slices hitting the same gate defect (C01, C02, C03, C04 each recorded it;
  C05 recorded it and C07 recorded it again) and by C05's own §7 note that
  `api/errors.message_safe` is URL-safe **only by accident** of its absolute-path rule.

**User path**: no new user-visible feature. Two things stop being paper cuts. (a) A chore branch
whose spec *is* its first commit no longer gets a red gate result that the author has to explain
away in the spec — which is how C01–C07 all ended up carrying a paragraph about a gate that was
wrong. (b) A frame error message can no longer carry a credential that arrived inside a URL: the
query-parameter half is a real leak today (§1.2), and the userinfo half is one rule-narrowing away
from being one.

## 1. The three items, measured before touching anything

All measurements below are pasted from the branch's base tree (`origin/main` = `12d5cff3f`).

### 1.1 The spec-first guard cannot express a chore slice (`C`)

`scripts/check-spec-first.py` compiles `SPEC_SUBJECT = ^docs\([srgdvuaq]\d+[a-z]?\):` and
`SPEC_PATH = ^docs/design/issues/[SRGDVUAQ]\d+[a-z]?-.+\.md$`. A chore branch starts
`docs(c05): …` and lands `docs/design/issues/C05-*.md`, so **both** patterns miss and the guard
reports a violation even though the spec really is the first commit. Measured on the five real
chore specs already on `main` (each one is that branch's first commit):

```text
$ python3 scripts/check-spec-first.py --base <first>^ --head <first>   # five times
first commit: 08d2dbff85 docs(c01): spec for kernel readiness ordering (marker only after DB migration)
spec files in first commit: none
❌ 09 §1.1: the first commit must be `docs(<slice>): …` (S or wave-1 R/G/D/V/A/U/Q) …
exit=1
… same for c02, c03, c04, c05 …
```

`spec files in first commit: none` is the tell: `git diff-tree` *does* list
`docs/design/issues/C05-url-redaction.md` for `bffb0c2b1`; the path regex is what drops it. The
`S` + wave-1 list was already widened twice (`a546e38b6` for R/G/D/V/A/U/Q, `3fb64059d` for the
`D04a` suffix), and each widening needed its own "still fails when the spec is not first" case —
this one gets the same pair.

### 1.2 `api/errors.message_safe` is URL-safe only by accident, and leaks the query half today

`message_safe` erases absolute-path runs. `https://alice:s3cret@host/x` contains `//`, so the
POSIX-path rule eats `//alice:s3cret@host/x` and the password happens to disappear. C05 §7 named
this as an accident: narrow that rule to "paths that exist" and the whole URL survives untouched.
Measured:

```text
message_safe('failed to fetch https://alice:s3cret@host/x')
  -> 'failed to fetch https:/<路径>'                      # safe — because of the PATH rule
same code with the three path rules narrowed to a never-matching regex
  -> 'failed to fetch https://alice:s3cret@host/x'         # the userinfo is back
```

The second half is not hypothetical. `security.redact` already owns the "secret-bearing query
parameter" rule (`access_token=…`, `refresh_token=…`, `client_secret=…`, `code=…`), and
`message_safe` **does not** cover it, because its own `_CREDENTIAL` assignment pattern needs a word
boundary before `token` and `_` is a word character — so `access_token=` never matches. Today a
frame error message carries those values as-is:

```text
message_safe('the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)')
  -> 'the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)'
frame (frames.encode_error → error.message)
  -> 'the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)'
```

So the URL pass is not cosmetic: it fixes a live leak *and* removes the accident dependency.

### 1.3 `remote/github/transport.py` breaks its own promise on a malformed URL

`UrllibTransport`'s docstring says a `TransportError` message is "deliberately free of URLs,
headers and bodies". Two paths violate it: the `urllib.request.Request(...)` construction sits
**outside** the `try` (a bad IPv6 URL escapes as a bare `ValueError`), and `http.client.InvalidURL`
is an `HTTPException` — neither `TimeoutError`/`URLError` nor `(ValueError, OSError)` — so it
escapes untyped *and* quoting the authority:

```text
request('GET', 'https://alice:s3cret@host/x')
  -> http.client.InvalidURL: "nonnumeric port: 's3cret@host'"     # password present: True
request('GET', 'https://alice:s3cret@[bad/x')
  -> ValueError: Invalid IPv6 URL                                  # not a TransportError at all
```

Reachable whenever a caller hands the transport a URL that carries userinfo: a future
configurable `api_base`, a remote URL passed through by a caller, or the next adapter that reuses
this seam. The contract in the docstring is false today; the fix is to make every pre-response
failure a `TransportError` whose message is the **exception class name** only.

## 2. Decisions

> **D1 — the guard learns exactly one prefix, and the negative case lands with it.**
> `SPEC_SUBJECT` gains `c`, `SPEC_PATH` gains `C`, the docstring and the violation message list it,
> and `tests/test_spec_first.py` gains the pair: `docs(c05): …` + `docs/design/issues/C05-*.md`
> as the first commit **passes**; `chore(c05):` first with the spec added later **still fails**.
> The second case is the whole point — every previous widening (`R01`, `D04a`) shipped a
> "relaxing the prefix is not relaxing the judgement" case, and the list of accepted prefixes is
> now `S` + `R/G/D/V/A/U/Q` + `C`. Nothing else about the guard changes: it stays a read-only
> command outside `check.sh` (09 §1.1), and it stays case-insensitive.

> **D2 — `message_safe` keeps both passes, and the URL pass is `security.redact.redact_url`.**
> The order is: traceback tail → `File "…"` frames → `~/`, Windows, POSIX absolute paths →
> `message_safe`'s own credential shapes → **`redact_url` (shape pass + userinfo drop)**.
> Why not "just call `redact_url` at the top and delete the path rules": the path rules must stay —
> they are the only thing that removes **absolute paths and stack frames** from a frame message,
> and `security.redact` explicitly must not (a log line keeps its paths; a frame shown in a
> screenshot must not). Why not "just keep the path rules": the query-parameter leak of §1.2 and
> the accident of §1.2's first half. Both halves are load-bearing, in that order, and the codemap
> says so in the place a future "simplifier" reads (`03-modules/errors.md`, `05-change-impact.md`,
> new pitfall `T86`).

> **D3 — no new placeholder.** `redact_url` is `security.redact`'s function with its own
> placeholders (`***`); `message_safe` keeps `<路径>` / `<凭据>` for its own passes. Two
> vocabularies in one string is intentional: they say different things to a user ("a path was
> hidden" vs "a credential was hidden"). The userinfo is **dropped**, not masked (C05 D5) — the
> remaining string still reads as a URL (`https://host/x`).

> **D4 — the transport makes every pre-response failure a `TransportError`, with a class-name-only
> message.** `urllib.request.Request(...)` moves inside the `try`; `http.client.HTTPException`
> joins `(ValueError, OSError)`. Both branches raise
> `TransportError(f"the request could not be completed ({type(error).__name__})")` — no URL, no
> fragment of one, and `timed_out=False` (a malformed URL is not a timeout). This is a behaviour
> change only for input that used to crash with a stdlib exception; it is also what the adapter
> already assumes (`except TransportError`), so an invalid `api_base` now becomes `network`
> instead of an unhandled exception.

> **D5 — "already safe by construction" gets an assert *and* the reason.** For the six surfaces
> C05 argued in prose (transport messages, sync events, backup manifest/audit rows, diagnostics
> log lines, protocol payloads, `repo.*` frame errors) the test asserts the property **and** the
> comment records why it holds, because the reason is the thing that keeps holding it. Where the
> property holds because a producer writes a fixed key set (audit rows, sync payloads, protocol
> payloads) the test asserts the **key set** as well as the absence of `://` — a new field that
> smuggles a URL then fails the test instead of quietly widening the surface.

## 3. Acceptance → test mapping (09 §1.2)

| # | Acceptance | Test |
|---|---|---|
| AC1 | The guard passes a chore slice whose first commit is its spec | `tests/test_spec_first.py::test_guard_passes_for_a_chore_slice` (+ the `c05` parametrisation of `::test_guard_passes_for_wave1_slice_names` stays green) |
| AC2 | The guard still fails when the first commit is `chore(c05):` and the spec comes later | `::test_chore_guard_still_fails_when_the_first_commit_is_not_the_spec` |
| AC3 | A userinfo URL seeded into a `FrameError` message loses its password | `tests/test_url_redaction.py::test_frame_error_message_never_carries_the_userinfo` (C05, kept) + `::test_frame_error_from_a_git_style_message_never_carries_the_userinfo` |
| AC4 | A secret-bearing query parameter seeded into a frame message is redacted (red before this PR) | `::test_frame_error_message_hides_a_secret_query_parameter` |
| AC5 | `message_safe` keeps both passes, in order, and stays idempotent | `::test_message_safe_keeps_the_path_pass_and_the_url_pass_in_that_order` + `tests/test_states.py::test_message_safe_is_idempotent` (unchanged) |
| AC6 | A malformed URL surfaces as `TransportError`, without the URL or its userinfo | `::test_transport_malformed_url_never_echoes_the_userinfo` |
| AC7 | Transport failures stay `TransportError` for every input (never a stdlib leak) | `tests/test_github_transport.py::test_a_malformed_url_is_a_typed_transport_error` |
| AC8 | `sync.*` events carry no URL at all, by construction | `::test_sync_events_carry_no_url_at_all` |
| AC9 | `audit.jsonl` rows carry no URL, by construction (fixed key set) | `::test_audit_rows_carry_no_url` |
| AC10 | The `doctor` **log** line carries no base-URL userinfo (not only the rendered line) | `::test_doctor_log_line_carries_no_base_url_userinfo` |
| AC11 | Protocol payloads carry a repo **id**, never a URL | `::test_protocol_payloads_carry_no_url` |
| AC12 | `repo.*` frame error detail carries no origin URL | `::test_repo_frame_error_detail_carries_no_userinfo` |
| AC13 | The D04 `repo.get` payload (the `repo.*` egress) drops the userinfo | `::test_repo_rpc_payload_origin_url_has_no_userinfo` |
| AC14 | Removing the new URL pass turns a test red (09 §2.1) | `tests/test_reverse_checks.py` — one appended entry, `C08 #1` |

AC3 is a lock rather than proof: on this tree the path rule already hides that exact shape (that is
the accident D2 removes the dependency on). The load-bearing case for the new pass is **AC4**,
which is why the reverse injection points at it. Said plainly here instead of implying AC3 would
fail without the fix.

## 4. Boundary matrix (states, not the happy path)

| Input shape | Expected |
|---|---|
| `https://alice:s3cret@host/x` (path pass eats it today) | no `s3cret`, no `alice:` |
| the same with the three path rules narrowed (the C05 §7 "if ever narrowed" case) | still no `s3cret` — the URL pass is independent |
| `access_token=…` / `refresh_token=…` / `client_secret=…` / `code=…` in prose | value replaced, key kept |
| a plain sentence with `/` but no URL (`a/b`, `/home/x`) | unchanged by the URL pass (`message_safe`'s own path rule owns it) |
| prose `alice:s3cret@host` with **no** `://` | unchanged (that is a sentence, not a URL — C05 D1) |
| `https://host/o@r.git` (`@` in the path) | unchanged (no userinfo) |
| token-shaped password `https://x:ghp_…@host` | shape pass first (`***`), then the authority |
| url with an uppercase scheme `HTTPS://A:p@H/x` | userinfo dropped, scheme case kept |
| idempotency: `message_safe(message_safe(s))` | equal to `message_safe(s)` |
| `transport.request()` with a userinfo URL / bad port / bad IPv6 | `TransportError`, message = class name only |
| `transport.request()` to a closed loopback port | `TransportError("the connection failed (…)", timed_out=False)` (unchanged) |

## 5. Evidence

### 5.1 The guard after the fix, on the same five real chore specs

Pasted from the fixed script, run against the real commits already on `main` (read-only, no
history rewrite):

```text
$ for c in 08d2dbff8 ccd81c1c5 e0b761de3 6785e1488 bffb0c2b1; do
    python3 scripts/check-spec-first.py --base $c^ --head $c; echo "exit=$?"; done
base: 7ebdf6d02605e7aecda932d9482e136ef86cb55e  head: 08d2dbff85b2bf24bff2c221ab3fd77f8f7f30c6
first commit: 08d2dbff85 docs(c01): spec for kernel readiness ordering (marker only after DB migration)
spec files in first commit: ['docs/design/issues/C01-kernel-readiness-order.md']
✅ 09 §1.1 spec-first OK
exit=0
… c02 / c03 / c04 / c05 likewise: exit=0 …
```

And the guard on **this** branch, whose first commit is the one above (it reported a violation
before the fix — the same defect, on its own fix):

```text
$ python3 scripts/check-spec-first.py --base origin/main --head HEAD
base: 12d5cff3f12978c0148007544564f85192a6c75a  head: <the commit that changes the guard>
first commit: <sha> docs(c08): spec for the chore prefix in the spec-first guard and the …
spec files in first commit: ['docs/design/issues/C08-redaction-and-guard-hygiene.md']
✅ 09 §1.1 spec-first OK
exit=0
```

(`head` is printed as `HEAD`'s sha and therefore changes with every commit on the branch; the
first-commit line is the part that must not change. The negative half is a test, not a
transcript: `test_chore_guard_still_fails_when_the_first_commit_is_not_the_spec` builds a
synthetic repo whose first commit is `chore(c05): …` and whose spec arrives second, and requires
exit 1.)

### 5.2 `message_safe` red-before / green-after

Red-before (base tree, the probe is the transcript in §1.2):

```text
message_safe('the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)')
  -> 'the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)'
```

Green-after (this branch):

```text
message_safe('the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)')
  -> 'the token endpoint rejected access_token=***&refresh_token=*** (GitHub 400)'
```

### 5.3 The reverse injection

`tests/test_reverse_checks.py` gains one entry: replace `text = redact_url(text)` with
`text = text` in `api/errors.py` and require
`test_frame_error_message_hides_a_secret_query_parameter` to go red. Its raw output is pasted in
the PR body (`REVERSE_SHOW_RED=1`), not here — one pasted artefact, not two copies that drift.

### 5.4 Gates

`bash scripts/check.sh all` once on the final tree; the tail and the diffstat are quoted in the PR
body (C07 D8: a spec cites the command and one digest, and the PR body carries the numbers that
change every run).

## 6. Codemap changes

- `03-modules/errors.md` — `message_safe` symbol row, the new "two passes" subsection (with the
  narrowing story), line count.
- `03-modules/github.md` — `transport.py` symbol row + line count, and the "only `TransportError`
  escapes" rule extended to malformed URLs.
- `03-modules/README.md` — the two line counts.
- `02-layers.md` — the new downward edge `api/errors → security.redact.redact_url`, and the
  transport row's note that it now imports `http.client` (allowed: the module is the HTTP leaf).
- `05-change-impact.md` — the `message_safe` / `transport.py` row, and the spec-first prefix row
  now lists `C`.
- `06-pitfalls.md` — new `T86`: *a frame message's two redaction passes are not interchangeable;
  the path pass must not be replaced by the URL pass, and the URL pass must not be dropped
  because the path pass "already covers URLs"*.

## 7. Not done / not verified

- **No `scripts/evidence/c08.toml`.** C07's digest convention would fit this slice, but
  `scripts/` is outside this slice's write scope apart from the guard itself; the red-before
  transcripts above are the failure being fixed (09 §3.4's paste rule applies to those), and the
  gate numbers live in the PR body.
- **The userinfo half of `message_safe` is not red-before-red.** On this tree the path rule
  already hides `https://alice:s3cret@host/x`; the honest statement is "the URL pass removes the
  dependency on that accident", and the query-parameter half (§1.2) is the part that leaks today.
- **The URL pass drags in `redact`'s shape set, including the bare-40-hex rule.** A frame message
  that quotes a commit sha (`integration blocked: main moved to <sha>`) would now print `***`.
  No frame message does that today (checked: every `FrameError` message is either static text or an
  interpolated number/field name), and no test in the suite lost a sha to it, but it is a real
  narrowing of the message's usefulness. `logging.redact` deliberately keeps its own shape set for
  exactly this reason (C05 D3); the frame message is a different audience (a user reading a
  screenshot, not an operator reading a tail), so the trade is taken the other way here. Recorded
  in 06 T86 rather than left for someone to discover.
- **The transport fix is not reachable from a user flow today.** Production constructs
  `UrllibTransport` with the default `api_base`; a userinfo URL can only arrive through a caller
  (a future configurable `api_base`, or a caller that forwards a remote URL). The docstring
  promise was already false for that caller, and the fix is three lines.
- **No browser acceptance run**: nothing in `web/` changed and no frame shape changed (only the
  contents of `message`), so `tools/acceptance/*.mjs` is not applicable; skipping it is stated
  rather than implied.
