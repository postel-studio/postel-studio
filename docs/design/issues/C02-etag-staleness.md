# C02 · GitHub ETag cache — a 304 must not hide list items newer than the cached last page

- **Type** chore (correctness/reliability) · **Size** S · **Branch** `feat/c02-etag-staleness` ·
  **Depends on** nothing.
- **Write scope**: `src/postel_studio/remote/github/`, `tests/`, `docs/design/issues/C02-*`,
  `docs/codemap/`. No new dependency, no schema/API change, no new error code, no `scripts/` change.
- **Found by**: G07's adapter conformance report, [Q6](G07-adapter-conformance.md) (out of G07's
  write scope; it read writes back through a fresh adapter instance and posted to a thread with
  page-one headroom, so it could not fail the adapter for this).

**User path**: a Bot posts a review comment, the reply is lost, and the retry looks the marker up
before posting again. The lookup must see the comment the first attempt created — otherwise the
retry posts a **duplicate comment** on the user's PR. The same read path is what every comment view
uses, so the fix is a read-cache fix, not a write-path special case.

## 1. Symptom (reproduced against the real loopback fake GitHub server)

`list_comments` on a cache-warm adapter instance can miss a comment appended after the cached page
was read, and `GitHubAdapter._find_comment_by_marker` (G04's retry lookup) can therefore post the
same marker twice. Red-before, today's `origin/main` (`d75dc76`):

```bash
uv run python - <<'PY'
from tests.fixtures.fake_github import FakeGitHub, TEST_TOKEN
from postel_studio.remote.github.adapter import GitHubAdapter, GitHubReadAdapter
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.remote.types import MarkerEnvelope

COMMENTS_1 = "/api/repos/octo/demo/issues/1/comments"

def adapter(server, cls=GitHubReadAdapter):
    return cls("octo", "demo", token_provider=lambda: TEST_TOKEN,
               transport=UrllibTransport(timeout=5.0), api_base=server.api_base, page_size=2)

# A: thread #1 is exactly one full page (1001, 1002); a comment appended after it opens page 2.
with FakeGitHub(page_size=2) as server:
    a = adapter(server)
    before = [c.id for c in a.list_comments(1)]
    server.seed_comment(1, "appended after the cached page")
    after = [c.id for c in a.list_comments(1)]
    print("A", before, "->", after)

# B: two-page thread; page 2's body is unchanged but the list grew past it.
with FakeGitHub(page_size=2) as server:
    a = adapter(server)
    server.seed_comment(1, "page-2 filler")
    server.seed_comment(1, "page-2 filler")
    first = [c.id for c in a.list_comments(1)]
    server.seed_comment(1, "appended after page 2")
    print("B", first, "->", [c.id for c in a.list_comments(1)])

# C: G04's marker lookup after a same-instance post on a page-one-full thread (G07 Q6).
with FakeGitHub(page_size=2) as server:
    a = adapter(server, GitHubAdapter)
    marker = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W4>"
    body = marker + "\r\nopened page 2"
    first = a.post_comment(1, body, MarkerEnvelope(marker=marker))
    retry = a.post_comment(1, body, MarkerEnvelope(marker=marker))
    print("C", first.id, "->", retry.id,
          "POSTs", len(server.requests_for("POST", COMMENTS_1)),
          "thread", [c["id"] for c in server.comments[1]])
PY
```

```text
A ['1001', '1002'] -> ['1001', '1002']                                      # 2001 missing
B ['1001', '1002', '2001', '2002'] -> ['1001', '1002', '2001', '2002']      # 2003 missing
C 2001 -> 2002 POSTs 2 thread [1001, 1002, 2001, 2002]                      # duplicate comment
```

Every line is a real read from one adapter instance whose ETag cache was warmed by the first read:
A and B silently lose the appended comment, C posts it **twice**.

## 2. Root cause (three links, each independently reproducible)

1. `GitHubReadAdapter._json` caches `(etag, payload, response_headers)` per `(op, url)` and, on
   `304 Not Modified`, returns the **cached payload together with the cached headers**.
2. `_json_all` (the aggregate reads: `list_comments`, `list_reviews`, `list_refs`) and `_page`
   (the cursor reads) derive "is there another page?" from those headers via `_next_link()`.
   So the decision to stop paginating is taken from a header snapshot that is exactly as old as the
   cached body.
3. A cached page with **no** `rel="next"` therefore reads as "the list ends here", and a 304 cannot
   correct it: GitHub's 304 responses do not restate `Link` (widely reported — see
   [SO #18489441](https://stackoverflow.com/questions/18489441/conditional-requests-with-paging-when-using-the-github-api),
   [community #24687](https://github.com/orgs/community/discussions/24687), and the qwen-code
   conditional-request design note). A 304 only proves *this page's items* are unchanged; it says
   nothing about whether the list has grown past the page.

Why the appends land exactly in the blind spot: issue comments are ordered **oldest-first**, so a new
comment never changes page 1's body. Appending to a thread with one full page creates a new page 2
(A); appending to a multi-page thread leaves the last cached page's body unchanged and either extends
it or creates page N+1 (B). `_find_comment_by_marker` runs before every post, so on a page-one-full
thread the retry cannot see the comment the first attempt posted → second `POST` (C).

Not a fixture artefact: the fake server's ETag path is production code's counterpart, and C02 also
makes it **faithful** — the fake used to restate response headers (including `Link`) on a 304, which
is friendlier than GitHub and would let a wrong fix pass. §3 D3.

## 3. Invariant and decisions

> **D1 — the cache may vouch for a page's *body*; it may never vouch for the *end of a list*.**
> The next-page decision is read only from a header snapshot whose `Link` can still be trusted:
>
> - a cached `rel="next"` is **safe to follow** — paging forward can reveal extra items, never hide
>   them (the page behind it is validated in turn);
> - a cached **absence** of `rel="next"` is not proof the list ends, because the only cheap
>   revalidation available (a 304) does not carry `Link` on GitHub. The adapter therefore **never
>   sends `If-None-Match` for a page it has cached as the last page**; that page is re-fetched
>   unconditionally, so a live `200` supplies the pagination verdict.

Consequences (all documented in code and in `06-pitfalls T63`):

- **D2 — everything else about caching is unchanged.** Single-object reads (`getRepo`, `getTree`,
  `getFile`, `getPullRequest`, …) still reuse the cached body on a 304; non-terminal pages of a list
  read still reuse their cached body on a 304. Only the "is this the last page?" verdict is never
  taken from the cache.
- **D3 — the fake server becomes faithful.** `tests/fixtures/loopback.py` stops copying response
  headers (notably `Link`) onto a 304; GitHub's own 304s carry `ETag`/rate-limit headers but not
  `Link`. Without this, a "merge fresh 304 headers" fix would look correct in tests while still
  dropping whole pages against real GitHub — the qwen-code note describes exactly that failure
  ("a 304 with its own headers would make paginate stop after page 1 and silently drop the remaining
  pages").
- **D4 — rejected alternatives.**
  - *Merge the live 304 headers over the cached ones*: a no-op on GitHub (there is no `Link` in the
    304), so it relabels the bug instead of fixing it — after D3 it would fail the new tests.
  - *Invalidate the cache on a write*: fixes our own post-then-lookup retry, but not an external
    append (a human comments between the Bot's post and its next read), and the invariant would still
    be false: 304 + cached headers could still hide items.
  - *Disable conditional requests for comment/list reads*: correct but throws away the cached bodies
    of every list page. D1 keeps the cache where its verdict is sound (all non-terminal pages) and
    pays a re-fetch only for the page whose "end of list" claim cannot be revalidated cheaply.
- **D5 — no write-path change.** The G04 marker lookup is fixed by the read path becoming honest;
  `post_comment`'s flow (capability gate → marker lookup → POST → re-lookup on a lost reply) is
  untouched, so the diff stays in the cache/read seam.
- **D6 — the cost is stated, not hidden.** Re-reading an unchanged comment thread now re-fetches its
  last page (a one-page thread is always re-fetched; on a comment thread that fits one page that is
  the common case). That is the minimum price of detecting an append at the end of an oldest-first
  list on a platform whose 304s omit `Link`; the alternative is silently missing comments.

## 4. Acceptance → test map

| # | Acceptance criterion | Test |
|---|---|---|
| 1 | A comment appended after a full cached page is visible on the same adapter instance (single-page list → new page) | `tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page` (red before) |
| 2 | A comment appended past the cached last page of a multi-page list is visible (page 2's body unchanged) | `tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page` (red before) |
| 3 | G04's marker lookup after a post on a page-one-full thread finds the comment it posted: same id, exactly one `POST`, one stored body (no duplicate) | `tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page` (red before) |
| 4 | Unchanged data still avoids re-downloading non-terminal page bodies: the second read of an unchanged two-page list sends `If-None-Match` for page 1 (304) and revalidates only the terminal page live; exactly 2 requests per read | `tests/test_github_adapter.py::test_etag_cache_still_revalidates_only_the_terminal_page` |
| 5 | A single-object read still gets its body from the cache on a 304 (no regression) | existing `tests/test_github_adapter.py::test_etag_304_reuses_the_cached_body` |
| 6 | The reverse-injection harness can turn acceptance 1 red by restoring the old "cached headers decide the end" behaviour | `tests/test_reverse_checks.py` C02 entry → acceptance 1's test |
| 7 | No regression anywhere else | `bash scripts/check.sh all` (§6) |

Boundary matrix (states this slice touches, not the happy path):

| State | Expected | Covered by |
|---|---|---|
| cold cache, single page | 200; list complete | existing reads, acceptance 1 first read |
| warm cache, single page, unchanged | terminal page re-fetched live; list complete | acceptance 4's page-2 assertion / D1 |
| warm cache, single page, append opens a new page | new item visible | acceptance 1 |
| warm cache, multi-page, append extends/reopens the last page | new item visible | acceptance 2 |
| warm cache, multi-page, unchanged | non-terminal page bodies reused (304), terminal page live, count unchanged | acceptance 4 |
| same-instance write then marker lookup (page 1 full) | one `POST`, duplicate impossible | acceptance 3, G04 D3 |
| write then another client appends | new item visible (no write-invalidation dependency) | acceptance 1/2 use `seed_comment`, i.e. an *external* append |
| a server that does **not** restate `Link` on 304 | still correct | fixture now models exactly this (D3), all list tests |
| cursor reads (`listCommits`/`listPullRequests`/`listIssues`) | next-cursor verdict still live for the terminal page | existing pagination tests, acceptance 7 |
| transport failure / retry on a GET | unchanged (one retry, `network` on the second failure) | existing `test_transport_failure_*` |

## 5. Contract summary

- New / changed PRP fields, error codes, DOM ids: **none**.
- New hard constraint (needs a reverse injection per 09 §2.1): *a cached ETag entry may only reuse a
  body; the "no more pages" verdict must come from a live 200, never from cached headers* (D1).
- Behaviour change, stated: a warm terminal page of a list read is re-fetched without
  `If-None-Match`; everything else about the ETag cache is unchanged.

## 6. Evidence (commands actually run; outputs pasted from the terminal)

> Verified on branch tip `d8e4bf2` (after rebasing onto `origin/main` = `f38c03f`, the R08 merge).
> Main moved four times while this branch was in flight (V02 → R06/A01 → R07 → R08), so the branch
> was rebased each time; the C02 pitfall is **T63** because R06's T61/T62 landed first. The docs-only
> commit carrying this section is one commit *after* that tip; it changes no code, no test and no
> fixture, so every number below is unchanged by it.
>
> The union merge of `tests/test_reverse_checks.py` (R08 + C02 injection entries, all kept) left no
> formatting change on this rebase — an earlier R07-era style commit was therefore dropped as
> redundant, and the gate below was run on the rebased tip.

**Red before the fix** — the four new tests, run with the pre-fix `adapter.py` restored (tests and
fixture kept, so the failure is the adapter's, not a missing test):

```text
$ uv run pytest tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page \
    tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page \
    tests/test_github_adapter.py::test_etag_cache_still_revalidates_only_the_terminal_page \
    tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page -q
...
E       AssertionError: assert ['1001', '1002'] == ['1001', '1002', '2001']
tests/test_github_adapter.py:461: AssertionError
E       AssertionError: assert ['1001', '100...2001', '2002'] == ['1001', '100...2002', '2003']
tests/test_github_adapter.py:478: AssertionError
tests/test_github_adapter.py:499: AssertionError
E       AssertionError: assert '2002' == '2001'
tests/test_github_write.py:335: AssertionError
FAILED tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page
FAILED tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page
FAILED tests/test_github_adapter.py::test_etag_cache_still_revalidates_only_the_terminal_page
FAILED tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page
```

**Green after the fix** (the same four tests, then the two touched files):

```text
$ uv run pytest <the four nodes above> -v
tests/test_github_adapter.py ...                                         [ 75%]
tests/test_github_write.py .                                             [100%]

============================== 4 passed in 2.40s ===============================

$ uv run pytest tests/test_github_adapter.py tests/test_github_write.py
98 passed in 43.72s
```

**The §1 reproduction script, after the fix** (same command as §1):

```text
GREEN  A. new page after a cached last page: read ['1001', '1002'] then ['1001', '1002', '2001']
GREEN  B. append to the cached last page: read ['1001', '1002', '2001', '2002'] then ['1001', '1002', '2001', '2002', '2003']
GREEN  C. marker lookup after a post: ids 2001->2001, POSTs 1, thread [1001, 1002, 2001]
GREEN  D. unchanged list caching: ids ['1001', '1002', '2001', '2002'], GETs page=['1', '2'], If-None-Match=[True, False]
```

`D` is the "the cache is still honest" direction: the unchanged non-terminal page is answered with a
304 (body reused, `If-None-Match` sent) while the terminal page is revalidated live (no
`If-None-Match`) — two requests per read, i.e. no extra rounds.

**Reverse injection (09 §2.1)** — restore the pre-fix decision and the named test must go red:

```text
$ REVERSE_SHOW_RED=1 uv run pytest tests/test_reverse_checks.py -k C02 -s
...
E       AssertionError: assert ['1001', '1002'] == ['1001', '1002', '2001']
tests/test_github_adapter.py:461: AssertionError
1 failed in 0.55s

.
1 passed, 145 deselected in 0.72s
```

**Full gate** (`bash scripts/check.sh all`, final tip `d8e4bf2`):

```text
=== lint ===
All checks passed!
✅ lint
=== format ===
310 files already formatted
✅ format
=== types ===
Success: no issues found in 189 source files
✅ types
=== test ===
Required test coverage of 60.0% reached. Total coverage: 89.68%
1989 passed, 5 skipped in 217.44s (0:03:37)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 111 / 内联行号 93 / 模块符号行 1173 / 模块符号跳过 180 / 符号行 15 / 行数表 79 / 链接 619 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（89 个模块，89 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets

质量门禁全部通过
```

**Packaging smoke** (`bash scripts/check.sh build`, not part of `all`):

```text
$ bash scripts/check.sh build
0.2.0
✅ build

质量门禁全部通过
```

## 7. Not done / not verified

- **Not done — G07's conformance suite.** Its `write_honesty` read-back deliberately uses a fresh
  adapter instance and page-one headroom; C02 does not change that, and the runner's shape stays
  valid (it tests platform state, not cache coherence). Q6 in the G07 spec is out of this slice's
  write scope and stays recorded there.
- **Not done — doc 17 §3 wording.** "Reads use ETag/If-None-Match" stays true; C02 narrows *what a
  304 may decide*, which the doc does not spell out. Editing doc 17 is not in this slice's scope.
- **Not done — `scripts/check-spec-first.py` slice prefixes.** Its whitelist is `S` + wave-1
  `R/G/D/V/U/Q` with an optional lowercase suffix; it does not know the chore prefix `C` (same
  limitation C01 reported), so it reports a violation for this branch's `docs(c02):` first commit
  even though the spec *is* the first commit. The guard is a read-before-push command, not part of
  `check.sh all` or CI; widening a gate is not in this slice's write scope.
- **Not verified — real GitHub.** The fix is designed so it does not depend on the 304's headers at
  all; the loopback fake now models GitHub's "no `Link` on 304" behaviour. The opt-in live smoke
  (`tests/test_github_live.py`) reads a public repository but does not exercise comment caching.
