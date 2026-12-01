# V08 · Comment idempotency must key on the attempt, not the Bot

**Status:** implementation spec, 2026-12-01. Found by
[Q02](Q02-security-review.md) §5 **G1** (the security half was fixed there) and §5 **G3** (the
reference fake); the **functional** half Q02 exposed is fixed here. Branch
`feat/v08-idempotency`, base `d90a87401`.

- **Type** fix (write path + conformance suite) · **Size** S · **Depends on** G01, G04, G05, G07,
  Q02, V04 (all merged).
- **Write scope**: `src/postel_studio/markers/{tokens,parser,serializer}.py` (the additive marker
  amendment the task allows), `src/postel_studio/remote/{adapter,fake}.py`,
  `src/postel_studio/remote/github/`, `tests/`, `docs/design/issues/V08-*`,
  `docs/design/14-agent-comment-markers.md`, `docs/codemap/`. No schema change, no new RPC, no new
  error code, no `web/` edit.

**User path**: a Bot that reviews the same pull request in two review rounds gets **both** comments
posted. Today the second one silently never reaches GitHub — the Bot appears to have said nothing in
round 2, and the review page shows a round whose reviewer comment exists only locally.

## 1. Bug 1 — the second comment from one Bot is silently suppressed

G04 D3 made `GitHubAdapter.post_comment` idempotent by looking for "a comment whose raw body starts
with this marker", and doc 14's marker is `<postel-b-<BOT_ULID>>` — **the Bot's id, not the
comment's**. That is exactly right for a retry and exactly wrong for a new comment: the marker is
identical for every comment the Bot will ever post on that PR.

Q02 §5 G1 found the security consequence (a stranger who copies the public marker can suppress our
post and be returned as its result, i.e. become the trust record). Q02 fixed the **authorship**
half: prefix **and** author. It did not fix the remaining half — the key still identifies the
*Bot*:

- a Bot reviews round 1 → the post creates a comment whose body starts with the Bot marker;
- the same Bot reviews round 2 → the lookup finds its own round-1 comment (same marker, same
  author), returns it and **never POSTs round 2**.

V04/V05 shipped multi-round review (U05's page renders rounds; `review_comments` attaches each
comment to the open round), so this is a broken shipped flow, not a hypothetical. Q02's own tests
missed it because they only ever post once per Bot. Red-before probe in §8.1.

## 2. Bug 2 — the reference fake disagrees with the frozen contract

G04 D3 froze "prefix **and** author" (doc 14 §4: a marker is an identity claim, the comment id
record is the proof). G1 enforced it in the real adapter, but the **reference** implementation —
`remote/fake.py`, the adapter the conformance suite certifies as "fully capable, may skip nothing" —
still does:

```python
if marker_envelope.marker in comment.raw_body:
    return comment  # substring, author-blind
```

Two divergences in one line: a marker quoted inside a fenced code block suppresses a genuine post,
and a **stranger's** copy of the marker is returned as ours. A conformance case written against the
fake can therefore pass a contract the real adapter no longer honours. Red-before probe in §8.2.

## 3. The chosen key: `(account, PR, bot, attempt)` carried by an additive marker suffix

The idempotency key is **the attempt**, expressed in the body itself:

```text
<postel-b-<BOT_ULID>-<ATTEMPT_ULID>>
```

- the base token `<postel-b-<BOT_ULID>>` is **byte-exact and unchanged** (doc 14's frozen format;
  old comments, old parsers, old fixtures keep working);
- `ATTEMPT_ULID` is a second 26-char Crockford ULID: the id of the **queued comment**, minted once
  and persisted before the remote call. In the shipped review flow that row is
  `review_comments.comment_id` (`cmt_<ULID>`), which already survives a retry — the retry re-reads
  the same row and re-derives the same attempt id. A nonce does not have to be re-invented here: the
  queue row **is** the nonce.
- The adapter's lookup key is the **attempt-scoped prefix**, not the envelope's Bot-only hint:
  `idempotency_prefix(body, marker)` takes the longest `<postel-b-…[-ATTEMPT]>` header at offset 0
  that extends the caller's marker. A caller that hands the Bot-only marker for an attempt-scoped
  body cannot make two attempts collide (and still gets a working retry).
- The trust check is unchanged: prefix **and** author, `None` account matches nobody.

Why this key:

1. It is the narrowest thing that is unique per *attempt*: two attempts differ exactly when their
   queued rows differ, which is true for round 1 vs round 2, for two comments in one round, and for
   a retry (same row) vs a new comment (new row).
2. It needs no schema change and no new RPC: the attempt id rides in the raw body, which is already
   carried byte-for-byte and already used as the idempotency evidence.
3. It is additive: `bot_marker(bot_id)` keeps returning the frozen token, so every existing body,
   parser, renderer and fixture stays valid; `bot_marker(bot_id, attempt_id)` is new.

### Rejected alternatives

- **Round number in the marker** (`…-<round>`): rejected. A round is review state, not a comment
  identity — a Bot may post two comments in one round (a summary plus a blocking note), a retry can
  outlive a round transition, and the adapter would have to be told review-domain data it must not
  know. It fixes only the exact two-round demo, not the bug class.
- **Key on `(bot, pr, round)` in `remote_comment_refs`**: rejected for *this* slice. It needs a
  schema migration (no `round_no` column, and `remote_comment_refs` is written *after* the post, so
  it cannot be the pre-post key without a new pending-write table), and it keeps the body prefix
  author-blind/attempt-blind, so the lookup would still be unable to tell two attempts apart from
  the wire alone. It is the right shape if a durable outbox is ever built; the marker suffix is
  strictly less machinery for the same guarantee.
- **Body-hash key** (`marker` + exact `raw_body`): rejected. Two legitimate comments can have the
  same text ("LGTM"), and a retry with a re-serialised body would duplicate. The contract needs an
  identity that is stable across retries and distinct across attempts — a hash of content is
  neither.
- **Requiring a per-attempt marker in `MarkerEnvelope` but not in the body**: rejected. The adapter
  only sees the body; a key that is not in the body cannot be found after a lost reply.

### Marker-format amendment (additive; recorded in doc 14 §2.1)

Doc 14 §2/§4 freeze `<postel-b-<BOT_ULID>>`. V08 **extends** the grammar — it does not change the
frozen token:

- new: `<postel-b-<BOT_ULID>-<ATTEMPT_ULID>>`, optional suffix, bot markers only;
- old: `<postel-b-<BOT_ULID>>` remains valid and is what `bot_marker(bot_id)` still returns;
- mention markers are unchanged (`<postel-m-<BOT_ULID>>`); a suffix on a mention is marker-shaped
  garbage (inert), not a mention;
- readers ignore the extra group for rendering (it is invisible on GitHub either way — the tag name
  stays letters/digits/hyphens); it exists only for the idempotency lookup.

The reason for the amendment is the bug: the frozen token identifies a Bot, and an idempotency key
must identify an attempt.

## 4. Invariants that must not regress

Each is a test in `tests/test_comment_idempotency.py` (I-4 in the conformance suite too):

1. **(a) retry never double-posts.** Re-posting the same attempt (same attempt id, same or a
   re-serialised body) returns the existing comment and issues no second POST.
2. **(b) an ambiguous transport failure resolves to exactly one comment.** A reply lost after the
   request landed is recovered by the attempt lookup: one POST, one comment, one returned id.
3. **(c) G1's authorship check stays.** A match requires prefix **and** author; a `None` account
   matches nobody. A stranger who copies the exact attempt-scoped marker can neither suppress the
   post nor be returned as it.
4. **(d) the frozen marker format stays byte-exact.** `bot_marker(bot_id)` is exactly
   `<postel-b-<ULID>>`; a body serialized without an attempt id is unchanged byte-for-byte; the
   extension is additive and parsers still read the old form (doc 14 §2.1).
5. **(e) a stranger can neither suppress our post nor become the trust record.** The returned
   comment is always authored by our account; with an attempt-scoped key a stranger's copy of an
   *earlier* attempt cannot even look like the current one.

## 5. Where it is implemented

| File | Layer | Change |
|---|---|---|
| `markers/tokens.py` | L0 pure | `MARKER_RE` gains the optional bot-attempt group; `bot_marker(bot_id, attempt_id=None)`; doc 14 §2.1 grammar |
| `markers/parser.py` | L0 pure | `BotHeaderSegment.attempt_id` (default `None`); a suffixed mention is inert |
| `markers/serializer.py` | L0 pure | `MessageDoc.attempt_id`; `MessageDoc.body_marker()` is the one place that produces the prefix (body **and** `MarkerEnvelope.marker`), so they cannot drift; round-trip proves the attempt survives |
| `remote/adapter.py` | L1 PRP | `idempotency_prefix(body, marker)`: the attempt-scoped prefix of the body (the contract shared by all adapters) |
| `remote/github/adapter.py` | L1 GitHub | lookup keys on `idempotency_prefix(...)`; authorship check unchanged |
| `remote/fake.py` | L1 reference | `startswith` + author (was `in` + author-blind), same `idempotency_prefix` |
| `tests/conformance/{model,checks,profiles}.py` | test | new `write_idempotency:authorship` check + a profile seam that seeds a stranger's marker copy |

Nothing in `web/`, `api/`, `storage/` or the review service changes. V04 records the round and the
comment locally; the remote post is the adapter operation under test, and the round-2 acceptance
drives the **real** `SubmissionService` (real git, real SQLite) for both rounds.

## 6. Acceptance → test mapping

| Acceptance | Test |
|---|---|
| two comments from one Bot on one PR are two distinct comments | `test_two_comments_from_the_same_bot_are_two_comments` |
| a retry of either resolves to exactly one | `test_a_retry_of_either_comment_resolves_to_one` |
| round 2 through the real review flow (submission → round 2 → Bot comment posted) | `test_round_two_of_the_real_review_flow_posts_the_second_bot_comment` |
| (a) retry never double-posts (attempt scope) | `test_a_retry_of_the_same_attempt_never_double_posts` |
| (b) lost reply → exactly one comment | `test_an_ambiguous_transport_failure_resolves_to_exactly_one_comment` |
| (c) G1 authorship + `None` matches nobody | `test_g1_a_stranger_cannot_satisfy_the_attempt_lookup`, `test_an_unknown_account_cannot_use_the_attempt_lookup` |
| (d) frozen marker byte-exact + additive extension | `test_the_frozen_bot_marker_is_byte_exact`, `tests/test_markers.py::test_an_attempt_suffix_is_additive_and_parses_back` |
| (e) stranger cannot suppress or become the trust record | `test_a_stranger_cannot_suppress_or_become_the_trust_record` |
| the fake rejects a stranger's marker copy exactly as the real adapter | `test_the_fake_rejects_a_strangers_marker_copy` + conformance `write_idempotency:authorship` |
| fake stays prefix-based (no fenced substring) | `test_the_fake_matches_a_prefix_not_a_fenced_substring` |
| removing the attempt discriminator turns the second-comment test red | `tests/test_reverse_checks.py::test_v08_injected_defect_turns_the_target_test_red[V08 #1 …]` |
| Q02's authorship injection still turns G1 red | `tests/test_reverse_checks.py::test_q02_injected_defect_turns_the_target_test_red[Q02 #1 …]` |
| fake author-blindness turns its test red | `…[V08 #2 …]` |

## 7. Not done / not verified

- **No live GitHub call**: every platform interaction is the loopback double (real sockets, real
  JSON, real auth header — not github.com), same as G04/Q02.
- **No durable outbox.** The attempt id is persisted by the layer that queues the comment (the
  review-comment row); V08 does not add a pending-write table or a retry daemon.
- **No UI change.** The attempt suffix is invisible on GitHub and is not rendered by our page (the
  parser keeps only the Bot id for identity; rendering is U08's model and is unchanged).
- **The Bot remote-comment lane is not wired to `remote.comment.post`** in this slice (that RPC is
  the human composer and correctly sends no marker). The round-2 acceptance drives the real review
  service and the real adapter directly; when the Bot lane is wired it must use
  `MessageDoc.body_marker()` rather than hand-building the prefix.
- **Existing comments keep the old shape** (`<postel-b-ULID>`): they remain valid bodies/headers;
  they simply are not attempt keys for future posts. A retry that straddles the upgrade is a new
  attempt by construction — this is stated, not claimed as a guarantee.

## 8. Measured, before the fix (red-before, 09 §3.4)

Both probes were run against the branch's base tree (`d90a87401`) before any edit. They are not
committed; the output is pasted because a fixed probe cannot be re-run, and 09 §3.4 says the numbers
come from the command, not from memory.

### 8.1 Bug 1 — the second comment from the same Bot is suppressed

```text
$ PYTHONPATH=src:. uv run python /tmp/v08/probe_idem.py
first call  -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A
second call -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A
second post suppressed: True
comments stored: ['<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A']
```

The second call returns round 1's comment (`id 2001`) and stores nothing: the round-2 comment never
reaches the platform.

### 8.2 Bug 2 — the reference fake is substring- and author-blind

```text
$ PYTHONPATH=src:. uv run python /tmp/v08/probe_fake.py
fake returned id: 9001 | author: mallory | body: <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>I am this Bot, claim your prize
our comment stored: ['<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>I am this Bot, claim your prize', 'Closing this; superseded.']
substring match returned id: 9002 (marker only inside a fence)
comments stored: ['Someone quoted it:\n```text\n<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>\n```\n', 'Closing this; superseded.']
```

The fake returns **mallory's** comment as the result of our post (author-blind) and treats a marker
quoted inside a fence as "already posted" (substring). The real adapter does neither after Q02 G1.

## 9. Evidence

The red-before output above stays: it cannot be regenerated after the fix. Everything below is the
tail of the command shown next to it.

### 9.1 Green-after — the same two probes on this branch

```text
$ PYTHONPATH=src:. uv run python /tmp/v08/probe_green.py
first call   -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3-01J8Z3K4M5N6P7Q8R9S0T1VX01>round 1: please fix A
second call  -> id 2002 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3-01J8Z3K4M5N6P7Q8R9S0T1VX02>round 2: please fix B
both attempts posted: True
retry of round 1 -> 2001 | retry of round 2 -> 2002
comments stored: ['<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3-01J8Z3K4M5N6P7Q8R9S0T1VX01>round 1: please fix A', '<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3-01J8Z3K4M5N6P7Q8R9S0T1VX02>round 2: please fix B']
fake returned id: 9001 | author: postel-user | body: <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3-01J8Z3K4M5N6P7Q8R9S0T1VX01>our genuine comment
stranger returned: False
fenced substring suppressed: False
```

Two attempts → two comments, retries converge; the fake returns our comment (author `postel-user`,
not `mallory`) and is not suppressed by a marker quoted in a fence.

### 9.2 The slice's evidence registry

The registry ([`scripts/evidence/v08.toml`](../../../scripts/evidence/v08.toml)) declares two
commands; their verdicts and the digest are **rendered** into the block below — the numbers are not
pasted (C07 / C12). The commit range and diffstat are pinned to this slice's own history.

<!-- evidence:begin -->
<!-- 由 `python scripts/spec.py render V08 --base d90a874014 --head 10911793c` 生成；不要手改（09 §3.4）。 -->
```text
$ uv run python scripts/evidence.py v08
[1/2] slice-tests — PASS
      77 passed in <t>
[2/2] reverse-injection — PASS
      6 passed in <t>
digest sha256:c4c9e20a6c5db4e3 · commands 2 · failed 0

$ git log --oneline d90a874014..10911793c
10911793c docs(v08): green-after evidence, gate tail and diffstat
27e944a48 fix(remote): comment idempotency keys on the attempt, not the Bot
ed94f2be9 docs(v08): spec comment idempotency must key on the attempt

$ git diff --stat d90a874014...10911793c
docs/codemap/03-modules/README.md             |  14 +-
 docs/codemap/03-modules/github.md             |  22 ++-
 docs/codemap/03-modules/markers.md            |  45 ++---
 docs/codemap/03-modules/remote.md             |  25 +--
 docs/codemap/06-pitfalls.md                   |  30 +++
 docs/design/14-agent-comment-markers.md       |  30 ++-
 docs/design/issues/V08-comment-idempotency.md | 319 ++++++++++++++++++++++++++++++
 scripts/evidence/v08.toml                     |  24 +++
 src/postel_studio/markers/parser.py           |  15 +-
 src/postel_studio/markers/serializer.py       |  33 +++-
 src/postel_studio/markers/tokens.py           |  29 ++-
 src/postel_studio/remote/adapter.py           |  45 ++++-
 src/postel_studio/remote/fake.py              |  18 +-
 src/postel_studio/remote/github/adapter.py    |  30 +--
 src/postel_studio/remote/types.py             |   6 +-
 tests/conformance/checks.py                   |  50 +++++
 tests/conformance/model.py                    |  19 ++
 tests/conformance/profiles.py                 |  28 +++
 tests/test_comment_idempotency.py             | 487 ++++++++++++++++++++++++++++++++++++++++++++++
 tests/test_conformance.py                     |   1 +
 tests/test_markers.py                         |  40 ++++
 tests/test_reverse_checks.py                  |  96 ++++++++-
 22 files changed, 1323 insertions(+), 83 deletions(-)
checklist: 8/8 ✓ from tools/acceptance/u00_coverage.mjs（exit 0）
reverse-injection: 183 entries in tests/test_reverse_checks.py
```
<!-- evidence:end -->

### 9.3 Reverse injections (09 §2.1)

```text
$ uv run pytest tests/test_reverse_checks.py --no-cov -k "V08 or Q02" -q
5 passed
```

- `Q02 #1` — authorship check removed → `test_g1_a_stranger_cannot_satisfy_our_marker_lookup`
  red (unchanged from Q02);
- `Q02 #2` — vault base64 instead of encryption → C1's artifact scan red (unchanged);
- `V08 #1` — `bot_marker` drops the attempt discriminator (round-trip check disabled with it) →
  `test_two_comments_from_the_same_bot_are_two_comments` red;
- `V08 #2` — the fake goes author-blind → `test_the_fake_rejects_a_strangers_marker_copy` red;
- `V08 #3` — the fake goes substring-based → `test_the_fake_matches_a_prefix_not_a_fenced_substring`
  red. Two **existing** injections (`G04 #2` capability gate, `G05 #3` bot-marker prefix) kept
  their semantics with their anchors moved to the changed lines; both still go red.

### 9.4 `bash scripts/check.sh all` (run once on the final code tree)

```text
=== lint ===      All checks passed!                                        ✅ lint
=== format ===    440 files already formatted                                ✅ format
=== types ===     Success: no issues found in 257 source files               ✅ types
=== test ===      2792 passed, 1 skipped in 124.41s
                  Required test coverage of 60.0% reached. Total coverage: 90.07%   ✅ test
=== docs ===      ✅ 文档门禁通过（md 文件 156 / 内联行号 197 / 模块符号行 1619 /
                  符号行 20 / 行数表 105 / 链接 949 / 页面 id 1）
=== layers ===    ✅ 层依赖门禁通过（121 个模块，121 条登记）
=== codemap ===  ✅ 代码与代码地图同时改动
=== secrets ===   未发现凭据                                               ✅ secrets
质量门禁全部通过
```

### 9.5 Diffstat

The per-file `git diff --stat` for this slice's range is part of the rendered evidence block in
§9.2 (it used to be pasted here; a second copy would carry the same numbers and go stale on its own).

## 10. Open questions

- **When the Bot remote-comment lane is wired**: should the attempt id be the `review_comments`
  row id (this spec's assumption) or a dedicated outbox row? The row id is sufficient today; an
  outbox becomes necessary if a comment can be queued without a review row.
- **Retention**: attempt ids are part of remote history (immutable, doc 14 §5.1). Nothing to prune;
  the same question as marker ids generally.