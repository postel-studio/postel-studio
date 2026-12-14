# U30 · 检查更新 — one explicit release check, honest about the unknown

- **Milestone** M5 wrap-up (issue #167) · **Branch** `feat/u30-check-update` · **Lane** C / UI +
  one RPC frame · **Depends on** U25 (the frame wiring pattern), U07 (the settings update pane),
  Q05 (the version slot), C13 (`web/assets/settings.py`).
- **Write scope**: `src/postel_studio/api/update_rpc.py` (new), `api/gateway.py`,
  `api/app.py`, `web/assets/settings.py` (update pane + its script), protocol docs / cases,
  parity checklist, codemap, tests, and the acceptance checks that pinned the old dead control.
- **User path**: 设置 → 更新 shows the version from the page's single meta source and one real
  「检查更新」 button. Clicking it once asks the kernel once; the kernel makes exactly one HTTPS
  GET to PyPI. The result is one of three honest answers: **有新版 x.y.z** plus the upgrade
  command, **已是最新**, or **查不到** with a reason. Nothing is checked on page load and nothing
  polls. There is no auto-update and no auto-install.
- **Baseline**: `main = c0749dc` (`0.5.0`), after U25 wired the connection pill and the 0.5.0
  release notes closed M5.

## 1. The problem

After `0.5.0` the settings → 更新 pane still shows the prototype's dead control: a `disabled`
button labelled 「已是最新」 with the subtitle 「自动更新属于 M5。」. M5 is closed, so the label
is both a dead control and a false statement about the future.

Worse, the label is a claim nobody checked: the page has never asked any source what the latest
version is. A real update check cannot simply take the button's word either — an offline machine,
a blocked network, a timeout, an HTTP error and a malformed answer are all **not** evidence that
the running build is the newest one. They must read 「查不到」, not 「已是最新」.

## 2. Decisions (contract — the implementation may change shape, not these names)

### D1 · One frame: `app.update.check`; no params; no event; no timer

```jsonc
// request
{"method": "app.update.check", "params": {}}
// response data (exactly five fields, every one present — null when it has nothing to say)
{
  "state": "update-available",            // | "up-to-date" | "unknown"
  "currentVersion": "0.5.0",
  "latestVersion": "0.6.0",               // | null when unknown
  "upgradeCommand": "uv tool install --upgrade postel-studio", // | null
  "reason": null                          // | "offline" | "timeout" | "blocked" | "http-error" | "malformed"
}
```

- **No parameters.** Like `app.pair`, extra keys are ignored (the frame never reads them). No
  `url`, no `channel`, no `force`: the page cannot aim the kernel at another host and there is
  no second source of truth to choose between.
- **No event topic.** Nothing subscribes to update state, so no `update.*` topic is added and the
  event whitelist is unchanged. The answer lives in this one response.
- **One invocation = one HTTP request.** The handler makes exactly one GET (no retry, no
  redirect-following loop of its own — urllib's default redirect handling for the fixed source is
  not a second check). The page sends the frame only from the button's click handler: no timer,
  no `setInterval`, no load hook, no fetch while opening settings or switching panes. While a
  check is in flight the button is disabled and a module flag drops further clicks, so a
  double-click produces one frame and one request.
- **No mutation.** The check writes no settings, no database rows, no cache and no file. There is
  nothing to persist: the next click is allowed to ask again.
- Registered in [`07-api-contract.md`](../07-api-contract.md) §4.14.8 and in
  `tests/protocol_cases.py` (the conformance suite fails any routed method without a case).

### D2 · The source of truth is PyPI's published version; the hint is the documented upgrade command

The check reads exactly one endpoint:

```text
https://pypi.org/pypi/postel-studio/json
```

It accepts a JSON object with `info.name == "postel-studio"` and takes `info.version` as the
published latest version. **Why PyPI and not GitHub Releases**: the command the user is told to
run installs from PyPI (README's `uv tool install postel-studio`, and
[`upgrade-guide.md`](../../upgrade-guide.md) §2's `uv tool install --upgrade postel-studio`).
GitHub Releases is a separate publication that can lag or be absent; naming a version that the
documented install command would not fetch would be a second truth. PyPI is the index that
command reads.

The hint is the literal command from the upgrade guide:

```text
uv tool install --upgrade postel-studio
```

It is a **constant**, carried on the frame only in the `update-available` state. The kernel never
runs it; there is no auto-install in this slice.

For tests and for a mirror, the kernel process may set `POSTEL_UPDATE_URL` to another URL. It is
read from the kernel's own environment at check time — never from frame params, never from the
page — so the page cannot choose a target. A non-default URL is still logged only as its
sanitised target (D5).

**Current version** is the package's own runtime version, `postel_studio.__version__` (Q05 D1:
the single runtime source; the page's meta is rendered from it and is not a second source). No
version literal is written into `update_rpc.py`.

### D3 · Version comparison is SemVer 2.0.0, including prerelease precedence

`update_rpc.py` carries a tiny parser (no new dependency): `MAJOR.MINOR.PATCH`, optional
`-PRERELEASE` (dot-separated identifiers), optional `+BUILD` metadata, optional leading `v`/`V`.
Comparison follows SemVer 2.0.0:

- numeric core is compared numerically (`0.10.0 > 0.9.9`);
- a prerelease has **lower** precedence than the release with the same core
  (`0.6.0-rc.1 < 0.6.0`), and a prerelease is ordered by its identifiers
  (numeric < alphanumeric; numeric identifiers numerically; alphanumeric lexically; a longer
  identifier list wins when its prefix is equal: `0.6.0-alpha < 0.6.0-alpha.1`);
- build metadata is ignored for ordering (`0.6.0+build.9 == 0.6.0`).

`latest > current` → `update-available`; `latest <= current` → `up-to-date` (running a newer
build than the published release is not "an update available"). A tag or current version that
does not parse is `unknown` with reason `malformed` — never a guess. PEP 440-only spellings
(`0.6.0.post1`, `0.6.0.dev1`, four-part versions) are out of scope and also answer
`malformed` (known limit, §6).

### D4 · Truthful states: `unknown` has a reason, and only a confirmed answer may say `已是最新`

| Backend situation | `state` | `reason` | Page copy (must contain) |
|---|---|---|---|
| well-formed latest version, `latest > current` | `update-available` | `null` | 「有新版 &lt;latest&gt;」 + the upgrade command (shown; not run) |
| well-formed latest version, `latest <= current` | `up-to-date` | `null` | 「已是最新」 |
| DNS failure, connection refused, other transport error | `unknown` | `offline` | 「查不到」+ offline wording |
| no answer within the timeout | `unknown` | `timeout` | 「查不到」+ timeout wording |
| HTTP 403/407/429/451, connection reset/aborted, TLS error, HTTP protocol error | `unknown` | `blocked` | 「查不到」+ blocked wording |
| any other HTTP status | `unknown` | `http-error` | 「查不到」+ HTTP-error wording |
| not JSON / wrong shape / wrong package name / unparseable or missing version / oversized body | `unknown` | `malformed` | 「查不到」+ malformed wording |

**Only `up-to-date` carries 「已是最新」.** The unknown copy never contains that phrase, so a
reader cannot mistake "I could not check" for "you are current". A frame-level error or a
disconnected kernel is also rendered as 「查不到：…」 (never as up to date). The unknown reply is
still a successful frame (`ok: true`): a failed check is a state of the check, not a broken RPC.
No new error code is invented for it.

The five reason values are a closed set on the frame; the page maps each to its own sentence. An
unknown reason string or a payload with an unknown `state` renders the generic
「查不到：内核返回了无法识别的结果。」.

The page also re-checks the field, not just the state string: an `up-to-date` payload whose
`latestVersion` is missing or empty is not confirmation and renders as
「查不到：内核没有给出发布版本。」.

### D5 · Logs name the target, never its query string

The fetcher logs the target before the request and one outcome line after it. The logged target
is built from the URL's **scheme, host (with port) and path only**: query, fragment and userinfo
are dropped by a small `safe_target()` helper (never the raw URL, never `urllib`'s error text).
A query string can carry a token or a signature; it must never reach `kernel.log`. The default
PyPI URL has no query, so the rule is tested with an override URL carrying a sentinel query and
userinfo, in `caplog` and in the browser acceptance run's captured kernel output.

The response body is never logged. Failure lines carry the reason code only (not the exception
text, not the URL). The frame itself returns no URL and no free-form message.

### D6 · The pane: a real button, one live result, no M5

Markup in the `更新` pane (`web/assets/settings.py`):

- `#st-version` shows `%%VERSION%%` — the stale ` · M4` suffix is removed, and the JS renderer
  no longer appends it. The version still comes only from `<meta name="postel-version">`.
- The release-source row reads `PyPI · postel-studio` (the source the check actually reads).
- The dead `disabled` 「已是最新」 button is replaced by
  `<button id="st-update-check" data-wired="update">检查更新</button>`; it is enabled and is in
  the panel's Tab order. The old title `自动更新属于 M5` and subtitle `自动更新属于 M5。` are
  gone, and the update pane contains no `M5` text or tag.
- The result is `#st-update-result` with `role="status" aria-live="polite"` and a
  `data-state` attribute (`idle` → `checking` → one of the three backend states). Its initial
  copy is: 「点「检查更新」时才会联网查一次；不后台轮询，也不自动安装。」 — no 「已是最新」.
- The upgrade command lives in its own line `#st-update-command` (hidden unless
  `update-available`; the result line keeps the 「有新版 x.y.z」 answer).

Click behaviour:

| Moment | Page |
|---|---|
| click | button disabled, `aria-busy="true"`, result `正在检查更新…`; exactly one `app.update.check` frame |
| frame error | result 「查不到：内核没有回答（&lt;mapped error text&gt;）。」, button re-enabled |
| request could not be sent (not connected) | result 「查不到：内核尚未就绪。」, button re-enabled |
| `update-available` | 「有新版 &lt;version&gt;。」+ `#st-update-command` visible with the command |
| `up-to-date` | 「已是最新（&lt;version&gt;）。」, command hidden — only when `latestVersion` is a non-empty string; missing/empty falls back to 「查不到」 |
| `unknown` | 「查不到：…」 with the reason's sentence, command hidden |
| a second click while in flight | no frame; the button is disabled and the handler has a guard |

No toast is used: the result line is the only surface. Nothing is cleared or reworded until the
frame answers. The page never runs the command.

### D7 · Existing pins that encoded the dead control are flipped with their reason

The slice amends, not silently deletes, the assertions that pinned the old state:

- `tests/test_u07_settings.py` (update pane + M5 test) and `tests/test_q05_version.py` (version
  slot text) now pin the live control, the meta-only version and the absence of "已是最新" from
  the initial pane;
- `tools/acceptance/u07_settings.mjs` S17 / S18 / Tab / M5 checks now click the real button
  (against a local release stub through `POSTEL_UPDATE_URL`), read the three states and the
  command, and assert that the old disabled control is gone;
- `docs/design/22-ui-parity-checklist.md` gets the U07-S17 row rewritten and a new `U30-S01`
  row (spec-derived) with a `dom:` artefact label printed by `u07_settings.mjs`;
- the C13 page pins in `tests/test_c13_page_assembly.py` are recomputed for this intentional
  page change (the comment names U30).

## 3. Boundary matrix

| # | Boundary | How it is exercised | Expected |
|---|---|---|---|
| B1 | page load / opening settings / switching to the update pane | in-process kernel with a counting fetcher; node probe after script load | fetcher calls = 0; no frame sent; `data-state="idle"` |
| B2 | one click | in-process kernel over real WS; node probe | exactly one frame, exactly one fetcher call; button disabled while pending |
| B3 | double click while in flight | node probe (two synchronous clicks) | one frame |
| B4 | latest > current (release) | real local HTTP server, `0.6.0` vs `0.5.0` | `update-available`, command present, page 「有新版 0.6.0」 + command |
| B5 | latest == current | local HTTP server | `up-to-date`, command null, page 「已是最新」 |
| B6 | latest < current | injected fetcher `0.4.4` vs `0.5.0` | `up-to-date` (no downgrade prompt) |
| B7 | prerelease ordering | injected fetcher matrix (rc / alpha / numeric / build) | SemVer 2.0.0 order, no lexical bug |
| B8 | offline (connection refused) | closed loopback port | `unknown` / `offline`; page 「查不到」, no 「已是最新」 |
| B9 | timeout | local server that stalls past a 0.15 s timeout | `unknown` / `timeout` |
| B10 | blocked | local server answering 403 / 451 | `unknown` / `blocked` |
| B11 | HTTP error | local server answering 500 / 404 | `unknown` / `http-error` |
| B12 | malformed | local server: non-JSON, wrong name, missing version, bad version, array, oversized | `unknown` / `malformed` |
| B13 | unknown reason / unknown state / missing command / up-to-date with an empty latestVersion on the page | node probe replies | generic 「查不到」, never 「已是最新」 |
| B14 | frame error (e.g. INTERNAL) / disconnected (request returns null) | node probe | 「查不到」, button re-enabled, no command |
| B15 | URL with a sentinel query and userinfo | local server + `caplog`; browser acceptance reading the kernel log | the sentinel never appears; scheme/host/path do |
| B16 | `POSTEL_UPDATE_URL` set in the kernel env | local stub URL overridden per test | the check reads the override; the page cannot set it |
| B17 | static page / M5 audit | page-text scan | update pane has no `M5`, no `disabled` check button, no initial 「已是最新」; `st-tag m5` count elsewhere is unchanged (this pane never had one; other slices own those tags) |

## 4. Acceptance → test map

| # | Evidence |
|---|---|
| 1 | `tests/test_u30_update_check.py::test_an_available_update_answers_the_latest_version_and_the_documented_command` / `test_semver_precedence_decides_whether_an_update_is_available` / `test_a_fetch_failure_is_unknown_with_its_reason_and_never_claims_to_be_current` — `UpdateService` states, the exact five-field payload, the upgrade-command constant is in `docs/upgrade-guide.md`, the SemVer precedence matrix, malformed current/latest, each `UpdateFetchError` reason mapped to `unknown`; the fetcher is not called by construction. |
| 2 | `tests/test_u30_update_check.py::test_the_real_http_fetcher_*` — a `ThreadingHTTPServer` on `127.0.0.1:0` serves real responses: available, current, 403/451 blocked, 500/404 http-error, non-JSON / wrong package / missing version / bad version / oversized malformed, a stalled response for timeout, a closed port for offline; `fetch_latest_release` is exercised over real urllib sockets. |
| 3 | `tests/test_u30_update_check.py::test_the_log_never_contains_a_query_string_fragment_or_userinfo` + `test_safe_target_keeps_only_scheme_host_port_and_path` — `caplog` for a real request whose URL carries `?token=…` / `#frag`, and `safe_target` for a URL carrying `user:pass@`; the sentinels are absent and the target is reduced to scheme/host/path. |
| 4 | `tests/test_u30_update_check.py::test_the_kernel_never_checks_until_the_frame_arrives_and_then_once_per_call` + `test_one_check_is_one_fetcher_call_and_constructing_the_service_calls_none` — real in-process kernel + real WebSocket: page fetch and `settings.get` call the fetcher zero times; one `app.update.check` frame calls it once; two frames call it twice; extra params cannot aim the check. |
| 5 | `tests/test_u30_update_check.py::test_the_shipped_update_script_is_opt_in_one_request_per_click_and_truthful` + `tests/fixtures/u30_update_probe.mjs` — the **real** `settings.UPDATE_SCRIPT` under a stub DOM: no request on load, one request per click, in-flight double click dropped, three state copies incl. the command, `查不到` never contains `已是最新`, frame error and null request handle honestly, button re-enabled. |
| 6 | `tests/test_u30_update_check.py::test_the_update_pane_is_the_real_control_and_has_no_m5_left` + `test_the_page_has_one_opt_in_call_site_and_no_timer` + `test_the_unknown_copy_never_contains_the_up_to_date_phrase` — the update pane has the new button, the result element, no `M5`, no old title/subtitle, no initial 「已是最新」, the meta-only version, and exactly one `app.update.check` call site (the click handler). |
| 7 | `tests/protocol_cases.py` (`APP_UPDATE_CHECK` valid case) + `tests/test_protocol_conformance.py` — the conformance fixture injects a deterministic `update_fetcher`, so no test reaches the real network; routing ↔ doc ↔ case coverage is bidirectional. |
| 8 | `tests/test_c13_page_assembly.py` — both page hashes recomputed with a comment naming U30; `tests/test_u07_settings.py` / `tests/test_q05_version.py` old pins flipped; `docs/design/22-ui-parity-checklist.md` U07-S17 rewritten + `U30-S01` added. |
| 9 | `tools/acceptance/u07_settings.mjs` U30-S01 + rewritten S17: browser clicks against the local stub (`POSTEL_UPDATE_URL`), three states, command line, no auto-check before the click, no query sentinel in the kernel log. |
| 10 | `bash scripts/check.sh fast` / `all` (local + CI), `node tools/acceptance/u00_coverage.mjs` (8/8), and CI's `parity-once` / `parity-shard` UI lane. |

## 5. Not in this slice (reported, not faked)

| Not here | Why / where it lands |
|---|---|
| Downloading, verifying or installing an update | The slice only reports the version and the command; auto-update was never built and is not implied by the button. |
| Background polling / a notification badge / checking on page load | The issue requires opt-in network: a click is the only trigger. A resident poller would be a separate, visible product decision. |
| GitHub Releases, a channel selector, mirrors in the UI | One source (PyPI, D2) and one command. `POSTEL_UPDATE_URL` exists only as a kernel-side test/mirror seam; the page cannot set it. |
| Prerelease channels / PEP 440 spellings | SemVer 2.0.0 precedence is implemented; selecting prereleases or comparing `.post1`/`.dev1` is not. |
| Rate-limit handling / retries | One click = one request. A 429 is `blocked` (the user can retry by clicking again); no automatic retry. |
| Persisting the last result | Reloading the page returns to the idle line. Storing it would add a settings key for a transient read. |
| A new error code | A failed check is `ok` + `state: "unknown"`; the frame error path (INTERNAL) already has a registered code. |

## 6. Known limits

- **Network is real.** The shipped button asks PyPI; a machine that is offline or behind a
  blocking network gets 「查不到」, which is the point. CI's browser acceptance points
  `POSTEL_UPDATE_URL` at a local stub so its result is deterministic.
- **The hint command is plain.** Prereleases still compare by SemVer; if PyPI's `info.version`
  were a prerelease, the plain upgrade command might not select it without a prerelease flag.
  This slice names what PyPI publishes and does not invent an install flag.
- **A check is not free.** Each click makes one outbound HTTPS request to PyPI. There is no
  cache and no throttle beyond the in-flight button disable; the request is opt-in and leaves no
  trace beyond the normal access log of the remote.
- **`POSTEL_UPDATE_URL` trusts the kernel environment.** Whoever can set the kernel's
  environment can already change what the kernel executes; the page and remote frames cannot set
  it.
- **No signature on the answer.** The version is read over HTTPS from PyPI; the slice does not
  verify release signatures or a TUF metadata chain.
