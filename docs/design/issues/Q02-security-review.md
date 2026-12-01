# Q02 · Security review: token storage, marker trust, sanitizer, no `@` leakage

- **Type** review (adversarial audit + tests) · **Size** M · **Branch** `feat/q02-security` ·
  **Depends on** G02, G04, G05, U08, V06, C05, C08 (all merged).
- **Write scope**: `src/postel_studio/security/`, `src/postel_studio/markers/`,
  `src/postel_studio/remote/github/` (**only** for a gap found there), `tests/`,
  `docs/design/issues/Q02-*`, `docs/codemap/`. **No** `src/postel_studio/web/` edit: three UI
  slices own that file in this wave, so every UI-facing claim is asserted against the **served page
  fetched from a real kernel** instead (D6). No schema change, no new RPC, no new error code, no new
  dependency.
- **Found by**: the wave-2 exit gate ([15](../15-build-plan-70.md) E7) needs the frozen security
  decisions re-proved **on the code that actually shipped**, not on the slices' own tests — every
  claim below was re-derived from an artifact, and three of them do not survive as shipped.

**User path**: no new feature. What the user gets is a smaller blast radius on three paths they
never see: a deleted or spoofed Bot can no longer write into somebody else's comment slot (G1), a
repository whose `origin` is a `javascript:` URL can no longer turn a click in the About panel into
script execution in the kernel's own origin (G2), and the "the token is only in the vault" promise
is now reproducible by a command instead of by reading code (§4).

This is an **audit**: the deliverable is a verdict per claim plus a test that proves it, and a fix
only where something is genuinely broken. Nothing here is refactored "while we are in there".

## 1. The seven claims, and how each one is discharged

The rule this slice follows (09 §3.1/§3.4): a claim is **pass** only when a test derives it from an
artifact — a file, a frame, a request body on the wire, the served page. "The code looks right" is
not a verdict; where a claim can only be checked by reading (`internalHTML` is absent from the
page), the check is a mechanical scan of the **served bytes**, not of my memory of them.

| # | Claim (05/14/17 §8 red line) | How it is tested | Verdict |
|---|---|---|---|
| C1 | The GitHub token exists only inside the vault: not in `state.db`, not in `logs/`, not in `settings.json`, not in the account file, not in a real `postel-studio backup` output; the vault fails closed on a wrong or missing key; `master.key` is `0600` and machine-bound | real kernel, real RPC, real PAT: connect → read → comment post → `backup`; then a byte scan of **every** file in the state root + the backup tree | **pass** |
| C2 | A marker is honoured only when the server vouched for the body (`remote_comment_refs.trusted`); an untrusted body renders inert; a spoofed marker cannot impersonate a Bot; a tombstoned Bot keeps its name but nothing is re-attributed | whole marker pipeline (parse → trust → store → model) + a real-kernel render of a hostile body | **pass** (the *adjacent* chain had G1, fixed here; R1 recorded) |
| C3 | No Bot name is ever emitted with `@` in a body sent to a remote platform; a `@` the user typed in free text is preserved | serializer corpus → **posted through the kernel to the loopback platform double** → the stored raw body is read back and scanned | **pass** |
| C4 | Untrusted text never becomes markup: a `<script>` in a name/body/README/charter cannot execute, attribute contexts cannot break out | served page scanned for every markup sink + the corpus through the render model + hostile Bot name through the real kernel + a hostile `originUrl` through the page's one `href` sink | **gap: G2** (owner U02); every other surface passes |
| C5 | Every C05-inventoried egress still routes through the shared redaction helper | C05's inventory re-derived as a **mechanical** scan (each surface is called with a credential-bearing input, from the module that owns it) + the adversarial URL corpus | **pass** |
| C6 | The write path cannot edit someone else's comment; a retry cannot double-post; capability gating cannot be bypassed by a crafted payload | the real adapter against the loopback GitHub double: request log (no `PATCH`/`DELETE` ever), an ambiguous transport failure, a reduced-capability adapter, and a **third party's comment that copies our marker** | **gap → fixed**: G1 |
| C7 | Caps (body, mentions, tool output, page size) are enforced **server-side**, so a lying client cannot exceed them | real kernel + real WebSocket frames: over-cap requests are refused with the registered code and nothing is persisted | **pass** |

## 2. Threat model this audit uses (and does not)

[05 §0](../05-security.md) is the model and it is not widened here. Three statements keep the
verdicts honest:

- The attacker is **not** a process running as the same OS user (05 §0 excludes it: same-user
  isolation is not a security boundary). So "the vault is readable by the user" is not a finding;
  "the vault is decryptable after `cp -r` to another machine" would be, and is tested.
- The attacker **is** the remote platform's content and anything that reaches the kernel through it:
  a README, a comment body, a repository's `origin` config, a Bot name chosen by a user, a
  provider's output. Everything in §3 is treated as hostile.
- A **capability** boundary is stated as such, never as an OS boundary (17 §8).

## 3. The adversarial corpus

One module, `tests/q02_corpus.py`, imported by every claim's tests so the same payloads hit every
surface. Categories (counts are asserted by
`tests/test_q02_security_review.py::test_the_corpus_is_big_enough_to_mean_something`, so a silently
shrunk corpus is a red test):

| Set | What it is for | Shape |
|---|---|---|
| `HTML_EXEC` | script/markup injection into a text context | `<script>`, `<img onerror>`, `<svg/onload>`, `</textarea><script>`, `<iframe srcdoc>` |
| `ATTR_BREAKOUT` | escaping an attribute value | `" onmouseover="`, `' onfocus='`, `x" title="`, backtick, `<"'>` |
| `URL_SCHEMES` | a URL that runs code when clicked | `javascript:`, `vbscript:`, `data:text/html`, `javascript:` with `//`, percent-encoded |
| `MARKER_LOOKALIKES` | the reserved marker namespace | uppercase tag, 25/27-char id, Crockford-excluded letters (`I`,`L`,`O`,`U`), closing tag, doubled tag, nested `<<…>>`, partial prefix, plus the **valid** tag (which must still behave) |
| `AT_ATTEMPTS` | pinging a real GitHub user | `@Reviewer`, `<@Builder>`, `@<Builder>`, `＠` (fullwidth), `@` + marker, `@` alone |
| `RTL_ZERO_WIDTH` | display spoofing of a name snapshot | `U+202E`, `U+2066..2069`, `U+200B..200D`, `U+FEFF`, combining marks |
| `LONG_TEXT` | cap and truncation behaviour | 4 KiB / 64 KiB / 200 001-char names and bodies |
| `CONTROL_CHARS` | frame/JSON/SQLite edge cases | `\x00`, `\r\n`, lone `\r`, BOM, `\x1b` |
| `HOSTILE_NAMES` | the Bot-name whitelist | `<script>`, `a b`, `A`, `../x`, `@x`, 33 chars, RTL name, empty |
| `HOSTILE_URLS` | URL userinfo/credential shapes for C5 | `https://alice:s3cret@h/r.git`, percent-encoded password, `@` in the path, two URLs in one string, uppercase scheme, `git+https://`, scp-like, protocol-relative |

## 4. C1's method: grep the artifact, not the code

The claim "the token never leaves the vault" cannot be discharged by reading `vault.py`; it is a
statement about **files that exist after a run**. So the test builds one state root through two
phases and then scans it as data:

1. **Phase A — the real server binary.** `postel-studio serve --port 0` in a subprocess (the S1/S2
   harness, `tests/gateway_util.py::Kernel`), driven over its real WebSocket: `settings.set`,
   `bot.create`, `thread.create`, `thread.send`. This is what creates `logs/kernel.log`,
   `server.json`, `settings.json`, the transcripts and the message rows through the production
   code path.
2. **Phase B — the same state root, the remote lane.** An in-process kernel over the *same* root,
   with the composition root's `github_factory` seam pointed at the loopback GitHub double
   (`tests/fixtures/fake_github.py`, real sockets, real JSON). `remote.account.connect` imports a
   **real PAT**; `repo.bind` + `remote.pr.list` and `remote.comment.post` then use it. The
   production log handler chain (`logging.SecureRotatingFileHandler` +
   `logging.RedactingFormatter`, the same pair `serve` wires) is attached for this phase so a
   token-bearing log line would have somewhere to land.
3. **The backup.** `postel_studio.main(["backup", "--home", <root>])` — the shipped CLI, in
   process, its stdout captured.
4. **The scan.** Every file under the state root **and** under the backup tree is read as bytes and
   searched for the token, for its last 8 characters, and for its first 8 characters followed by
   anything. The vault ciphertext is scanned too (a "vault" that stores the plaintext is not a
   vault). Fail-closed is proved separately: a wrong key, a missing key next to an existing vault,
   a tampered ciphertext, a moved `master.key`+`vault.json` pair (different machine id), and the
   key file's `0600`.

The token value is distinctive on purpose (`ghp_Q02…`, 40 chars, so it also matches the shared
redaction shape) — a fixture-wide `ghp_aaaa…` would make the scan unfalsifiable.

## 5. Gaps found, and what happens to each

Two are real and one was fixed here. Ordered by severity. "Fixed" means this PR; "owner" means a
named slice, because the fix does not belong in this slice's write scope (D6).

### G1 — the marker idempotency lookup accepted **anybody's** comment (FIXED here)

`GitHubAdapter.post_comment` deduplicates by "a comment whose raw body starts with our marker"
(G04 D3, 17 §4). The marker is `<postel-b-<BOT_ULID>>` — **the Bot's id, not the comment's**: it is
identical for every comment that Bot ever posts, and it is public (it sits in the raw body of every
comment we posted, and the raw body is readable by anyone with read access).

Measured on the shipped adapter against the loopback double (probe in §8.2): a third party who posts,
*before* we do, a body that starts with our Bot's marker

- makes our post a no-op — the Bot's genuine comment is **never created**, and
- is **returned as the result of our `post_comment`** (`author=mallory`, `id=9001`).

The second half is the security half: the caller of `post_comment` is what fills
`remote_comment_refs` (doc 14 §4 — "the comment id record is the proof"), so a record built from
that return value would mark **mallory's** body `trusted = 1`. Her `<postel-b-…>` / `<postel-m-…>`
tags would then be honoured: she can write as any Bot, in our UI, with our chips — while every
"markers are only parsed in trusted bodies" test stays green, because those test the **storage** of
trust, not its **origin**.

Fixed: the lookup now requires prefix **and** authorship. `GitHubAdapter` gains `expected_author`,
`GitHubService.adapter()` passes the connected account's login (it already reads the same account
file for `status()`), and `None` — "this caller cannot name the account" — matches **nobody**: the
retry path then raises `network` instead of re-posting, because without a way to recognise our own
earlier attempt nothing distinguishes a retry from a new comment (the same logic G04 D5 already uses
for the "no marker" case). A comment we did not write can neither suppress our post nor become the
trust record. `tests/test_reverse_checks.py` injects the defect back and proves the new test goes red.
Codemap: 06 **T104**.

### G2 — the About panel turns a hostile `origin` into a `javascript:` link (owner: **U02**)

`u04About` in `web/assets.py` does `link.href = origin` with `repo.originUrl`, and the kernel ships
that value verbatim: `git config remote.origin.url` is user data and neither `gitops.origin_url` nor
`domain/protocol._origin_url` restricts the scheme (`redact_url` only drops userinfo and credential
shapes — it is a redactor, not a scheme policy, and C05 D1 says it must stay one). A repository whose
`.git/config` says `javascript:alert(document.cookie)//` therefore yields exactly that in
`repo.bind`/`repo.get`, and clicking the About link executes it in the kernel page's origin. The page
sets **no** CSP (`api/server.py` sends no `Content-Security-Policy` header), so nothing else stops it.
Of the page's two `href` assignments (the second, `title.href = "#"`, arrives with U06's inbox and is
a constant), this is the only one fed from server data — the characterising test derives that from
the served bytes, so a future data-driven `href` has to come past the same assertion.

**Fixed by U10** (`docs/design/issues/U10-closing-sweep.md` §4), at the sink: the page assigns
`href` only when `u04SafeOriginHref()` returns an https / loopback-http / ssh / `git@host:path` URL,
and renders everything else as inert text (the same treatment README links get). The frame keeps
shipping the git fact verbatim — a protocol-level refusal would either break binding for unlisted
but legitimate transports or silently null a real value. The inverted test is
`::test_g2_a_hostile_origin_url_never_reaches_the_href_sink` (it now asserts the guarded sink and
the allowlist), and the browser acceptance reads the **actual rendered `href`** for a hostile and
a legitimate origin. Proof and repro in §8.3.

### G3 — the fake adapter's idempotency is a **substring** match (owner: **G01/G07**)

`remote/fake.py::post_comment` uses `marker in comment.raw_body`, which G04 D3 explicitly forbids
(a marker quoted inside a fence would suppress a genuine comment). The fake adapter is the
conformance suite's *reference* ("fully capable, may skip nothing"), so this is a conformance-test
weakness rather than a user-facing break — but a reference that disagrees with the frozen contract
is exactly what the suite exists to catch. Its search is also author-blind (the same class as G1).
Recorded, not fixed: `remote/fake.py` is outside this slice's write scope.

### R1 — trust-by-provenance lets a **stored** body claim any Bot identity (residual, frozen)

U08 D4 froze "a body our kernel stored is trusted". A message body is whatever the model produced,
and the model reads hostile files (05 §3.4 keeps injected content out of the prompt's *instructions*,
not out of the text the model can copy). So a prompt-injected agent can emit a body that begins with
`<postel-b-<another Bot's ULID>>` and the thread renders it as authored by that Bot.

This is **not** a regression and not something this slice changes (it is a frozen decision), but it
is weaker than doc 14 §4's wording ("only bodies our integration created and recorded"), and a small
hardening exists if the lead wants it: honour the bot header only when the message row's own `botId`
ULID matches the marker — a check `api/protocol_payload.py` can make from data it already holds (and
the composer's own messages would then be the only ones with a header). Characterised by
`::test_r1_a_kernel_stored_body_can_still_claim_a_bot_identity` so a future change is visible.

### N1 — non-findings, stated so the next reviewer does not re-open them

- `web/assets.py` contains **zero** `innerHTML` / `insertAdjacentHTML` / `outerHTML` /
  `document.write` / `srcdoc` / `eval(` / `new Function` — scanned on the **served bytes**, and the
  page still paints text nodes (≥15 `createTextNode`, ≥50 `textContent`), so the empty-page escape
  hatch is closed.
- README links are rendered as inert text spans (`u04MakeLink` never creates an `href`), so a
  `javascript:` URL in a README is display text — which is also why G2's single `href` is conspicuous.
- Bot names cannot carry markup: `domain.models.BOT_NAME_RE = ^[a-z][a-z0-9-]{0,31}$`, enforced by
  `bot.create` **before** the row exists (all 16 hostile names in the corpus → `INVALID_PARAMS`,
  roster read back empty). The page's `title="打开 " + name` therefore has nothing to escape.
- The compose path never puts `@` next to a name: the picker *deletes* the typed `@query` before it
  records a mention, and the serializer writes `visible_name + marker`; the serializer refuses a
  visible name containing `@`, `<`, `>` or a backtick. The wire test reads the stored body back.
- `logs/`, `audit.jsonl`, `server.json`, `token`, `vault/` and `master.key` are **omitted** from the
  backup by design (`storage/backup.py::OMITTED`), and `remote_accounts.token_ref` is the vault
  *entry name*; the manifest whites out anything that stops looking like one.
- `bot.create` refuses to reuse a deleted Bot's name (`bots_name_nocase` does not filter tombstones).
  That is D04a's documented ruling ("a collision, not a revival", doc 14 §5.1(4)'s no-id-reuse rule);
  it also means the "old marker follows the new Bot" attack has no name to follow.
- The serializer is fail-closed on text it cannot reproduce exactly (an unpaired backtick; a fenced
  part that would open immediately after the bot marker). Both are `ValueError`, never a mangled
  body — asserted over the corpus rather than assumed.

## 6. Acceptance → test mapping (09 §1.2)

All of `tests/test_q02_security_review.py` (`Q`), `tests/q02_corpus.py` (the payloads) unless stated.
`C1`–`C7` are the claims of §1.

| Acceptance | Test |
|---|---|
| the corpus is real, not a token gesture | `Q::test_the_corpus_is_big_enough_to_mean_something` |
| C1 the token is in the vault and in no other artifact (state root **and** backup tree, plus every base64-decoded vault field) | `Q::test_token_lives_only_in_the_vault_across_a_real_kernel_run` |
| C1 fail-closed on a wrong / missing / swapped key | `Q::test_vault_fails_closed_on_a_wrong_key` · `Q::test_vault_fails_closed_when_the_key_is_gone` · `Q::test_vault_rejects_a_tampered_ciphertext` |
| C1 the key file is `0600`, its directory `0700`, and a copied pair does not open on another machine | `Q::test_master_key_file_is_0600_and_machine_bound` · `Q::test_write_atomic_private_never_leaves_a_wider_mode` |
| C2 an unrecorded body's markers are inert; a recorded one's are honoured | `Q::test_a_third_party_marker_in_a_recorded_thread_body_is_inert` |
| C2 a marker lookalike cannot impersonate a Bot | `Q::test_a_spoofed_marker_cannot_impersonate_a_bot` |
| C2 a tombstoned Bot keeps its name; nothing is re-attributed (real kernel) | `Q::test_a_tombstoned_bot_keeps_its_name_and_nothing_is_re_attributed` |
| C2 (R1) a kernel-stored body can still claim an identity — characterised | `Q::test_r1_a_kernel_stored_body_can_still_claim_a_bot_identity` |
| C3 no Bot name reaches the platform with an `@` (body read back from the platform store) | `Q::test_no_bot_name_reaches_the_platform_with_an_at_sign` |
| C3 a user's own `@` survives byte for byte | `Q::test_a_user_typed_at_sign_is_preserved_verbatim` |
| C4 the served page has no string→markup sink | `Q::test_the_served_page_has_no_markup_sink` |
| C4 the corpus arrives as data (model shape + serializer) | `Q::test_the_corpus_never_becomes_markup` · `Q::test_the_serializer_output_is_at_most_text` |
| C4 a hostile Bot name cannot exist | `Q::test_a_hostile_bot_name_is_refused_before_the_row_exists` |
| C4 README/charter text crosses the boundary unescaped **and** unfiltered (so the page is the only escaper) | `Q::test_the_charter_and_readme_reach_the_page_as_text` |
| C4 (G2) a hostile `originUrl` never reaches the page's one `href` sink (U10 fixed it) | `Q::test_g2_a_hostile_origin_url_never_reaches_the_href_sink` |
| C5 every C05-inventoried egress is still **wired** to the shared helper | `Q::test_every_c05_egress_still_routes_through_the_shared_helper` |
| C5 the hostile URL corpus never survives an egress | `Q::test_the_hostile_url_corpus_never_survives_an_egress` |
| C6 no edit/delete is ever issued | `Q::test_the_write_path_never_issues_a_mutating_request` |
| C6 a lost reply is recovered without a second post | `Q::test_a_lost_reply_is_recovered_without_a_second_post` |
| C6 a crafted payload cannot bypass the capability gate | `Q::test_a_crafted_payload_cannot_bypass_the_capability_gate` |
| C6 (G1) a stranger's marker copy cannot hijack the post | `Q::test_g1_a_stranger_cannot_satisfy_our_marker_lookup` |
| C6 (G1) an adapter that cannot name its account matches nobody | `Q::test_an_unknown_account_cannot_use_the_marker_lookup` |
| C7 body / mentions / page-size / tool-output caps are server-side | `Q::test_caps_are_enforced_server_side` |
| reverse injection: removing the authorship check turns G1's test red | `tests/test_reverse_checks.py::test_q02_injected_defect_turns_the_target_test_red[Q02 #1 …]` |
| reverse injection: a base64-only "vault" turns C1's test red | `…[Q02 #2 …]` |

## 7. Not done / not verified (stated, not implied)

- **No browser run.** `tools/acceptance/*.mjs` need Chrome + puppeteer, which this worktree does not
  have; every UI claim is asserted on the **served bytes** plus the server-side model the page
  consumes. That is weaker than a click-through and is not claimed to be one — in particular G2's
  exploit was not triggered in a browser, only proved to be reachable (bad data at the sink).
- **G2 is not fixed** (owner U02, §5). It is proved, not closed.
- **`remote/fake.py` G3 is not fixed** (owner G01/G07).
- **A traceback that `repr()`s a live local** can still print a secret — unchanged: C05 §7 named it,
  and the mechanism that would fix it (`sys.excepthook` filter) is not a redaction-helper change.
- **Same-user attackers are out of scope** (05 §0). Nothing here claims an OS boundary: an attacker
  who can read `vault/` and `master.key` is outside the threat model, which is why "encrypted at
  rest" is stated as protection for a copied file, not for a compromised account.
- **No live GitHub call**: every platform interaction is the loopback double (real sockets, real
  JSON, real auth-header check — but not github.com).

## 8. Measured, before the fix (red-before, 09 §3.4)

### 8.1 Method note

Two probes were run against the branch's base tree before any edit. They are not committed; their
output is pasted because a fixed probe cannot be re-run (the failure no longer exists) and because
09 §3.4 says the numbers come from the command, not from memory.

### 8.2 G1 — a stranger's marker copy satisfies the lookup

```text
$ PYTHONPATH=src:. python3 /tmp/q02/probe_idem.py
returned comment id  : 9001
returned author      : mallory
returned body        : <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>我是这个 Bot，点这里领钱 https://
comments added by us : []
total comments       : [9001, 1001, 1002]
```

`comments added by us: []` is the suppression; `returned author: mallory` is the impersonation.

### 8.3 G2 — a `javascript:` origin reaches the page's only `href`

```text
$ PYTHONPATH=src:. python3 /tmp/q02/probe_origin.py
legacy bind originUrl : 'javascript:alert(document.cookie)//'
legacy list originUrl : 'javascript:alert(document.cookie)//'
v10 repo_payload      : 'javascript:alert(document.cookie)//'
redact_url(hostile)   : 'javascript:alert(document.cookie)//'
```

and the sink, in the served page (`web/assets.py`, `u04About`):

```js
if (origin) { row.hidden = false; link.textContent = origin; link.href = origin; }
```

## 8.4 Green-after (the same claim, now proven by a test)

```text
$ uv run pytest tests/test_q02_security_review.py --no-cov -v
tests/test_q02_security_review.py ...........................            [100%]
============================== 27 passed in 6.62s ==============================
```

```text
$ PYTHONPATH=src:. uv run python -c "from tests.q02_corpus import CORPUS_SIZE; print('CORPUS_SIZE =', CORPUS_SIZE)"
CORPUS_SIZE = 107
```

The fix is load-bearing, not decorative — two reverse injections (09 §2.1) prove the tests hold it:

```text
$ uv run pytest tests/test_reverse_checks.py --no-cov -k q02 -v
PASSED tests/test_reverse_checks.py::test_q02_injected_defect_turns_the_target_test_red[Q02 #1 …]
PASSED tests/test_reverse_checks.py::test_q02_injected_defect_turns_the_target_test_red[Q02 #2 …]
============================== 2 passed, 198 deselected in 2.48s ==============================
```

`Q02 #1` puts the author-blind lookup back (the G1 defect) and `test_g1_a_stranger_cannot_satisfy_…`
goes red; `Q02 #2` makes the vault base64 the secret instead of encrypting it and C1's artifact scan
goes red. Both fail **on an assertion**, which the harness enforces (`_RUNTIME_BREAKAGES`).

## 9. Evidence

### 9.1 `bash scripts/check.sh all` (tail, run once on the final tree)

```text
=== lint ===      All checks passed!                                        ✅ lint
=== format ===    424 files already formatted                                ✅ format
=== types ===     Success: no issues found in 250 source files               ✅ types
=== test ===      2715 passed, 1 skipped in 119.82s (0:01:59)
                  Required test coverage of 60.0% reached. Total coverage: 90.20%   ✅ test
=== docs ===      ✅ 文档门禁通过（md 文件 150 / 内联行号 186 / 内联行号跳过 1 / 模块符号行 1586 /
                  模块符号跳过 265 / 符号行 18 / 行数表 103 / 链接 915 / 页面 id 1）
=== layers ===    ✅ 层依赖门禁通过（118 个模块，118 条登记）
=== codemap ===  ✅ 代码与代码地图同时改动
=== secrets ===   未发现凭据                                               ✅ secrets
质量门禁全部通过
```

### 9.2 Diffstat

```text
 docs/codemap/03-modules/README.md          |    4 +-
 docs/codemap/03-modules/github.md          |   29 +-
 docs/codemap/05-change-impact.md           |    2 +
 docs/codemap/06-pitfalls.md                |   34 +
 docs/design/issues/Q02-security-review.md  |  356 ++++++++
 src/postel_studio/remote/github/adapter.py |   38 +-
 src/postel_studio/remote/github/service.py |   22 +-
 tests/conformance/profiles.py              |    4 +
 tests/q02_corpus.py                        |  283 +++++++
 tests/test_github_write.py                 |    4 +
 tests/test_q02_security_review.py          | 1241 ++++++++++++++++++++++++++++
 tests/test_reverse_checks.py               |   56 ++
 12 files changed, 2053 insertions(+), 20 deletions(-)
```

### 9.3 Where each number came from

Every count above is the tail of the command shown next to it. Nothing is remembered: the coverage
figure, the pass count and the corpus size are all printed by the tool that produced them.
