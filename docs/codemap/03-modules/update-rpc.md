# 03 · update-rpc — `src/postel_studio/api/update_rpc.py`

> Layer L3 · upstream [module index](README.md) · contract
> [07 §4.14.8](../../design/07-api-contract.md) · spec
> [U30](../../design/issues/U30-check-update.md) · related [app](app.md) · [gateway](gateway.md)

## What it is

`app.update.check` (U30): the one explicit, opt-in release check behind
设置 → 更新 → 「检查更新」. One call reads PyPI's JSON projection of `postel-studio`
(`https://pypi.org/pypi/postel-studio/json`, `info.name == "postel-studio"`,
`info.version`) **once** and compares it with `postel_studio.__version__` using SemVer 2.0.0
precedence (prereleases included; build metadata ignored).

The answer is exactly five fields: `state` (`update-available` | `up-to-date` | `unknown`),
`currentVersion`, `latestVersion`, `upgradeCommand`, `reason`. Only a well-formed answer with
`latest <= current` says `up-to-date`; every failure is `unknown` with one of the closed reasons
`offline` / `timeout` / `blocked` / `http-error` / `malformed`. The upgrade command is the
literal `uv tool install --upgrade postel-studio` from `docs/upgrade-guide.md` §2 — returned as
text, never executed.

It does **not** poll, check on load, retry, download, install, or persist anything. It logs the
target as scheme/host/port/path only (query, fragment and userinfo are dropped); a failure line
carries the reason code and never the URL or exception text. `POSTEL_UPDATE_URL` is a
kernel-process override for tests / mirrors — never a frame parameter.

## 符号表（`src/postel_studio/api/update_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `UPDATE_RELEASE_URL` | 69 | the default PyPI JSON URL (one source of truth) | `fetch_latest_release` default, tests |
| `UPDATE_URL_ENV` | 72 | name of the kernel-process-only URL override | `release_url` |
| `UPGRADE_COMMAND` | 74 | the literal upgrade-guide command carried on `update-available` | `UpdateService.check`, page `#st-update-command` |
| `UPDATE_TIMEOUT_SECONDS` | 77 | 8 s bound; a stalled server becomes `timeout` | `fetch_latest_release` |
| `UPDATE_MAX_BYTES` | 80 | 2 MiB body cap; larger is `malformed` | `fetch_latest_release` |
| `UPDATE_AVAILABLE` | 83 | the `state` value when `latest > current` | `UpdateService.check`, page, protocol cases |
| `UP_TO_DATE` | 84 | the only state that may say 「已是最新」 (`latest <= current`) | `UpdateService.check`, page |
| `UNKNOWN` | 85 | the state for every failure (`reason` is set) | `UpdateService.check`, page |
| `OFFLINE` | 88 | `unknown` reason: DNS / connect / other transport failure | `fetch_latest_release`, tests |
| `TIMEOUT` | 89 | `unknown` reason: no answer within the bound | `fetch_latest_release`, tests |
| `BLOCKED` | 90 | `unknown` reason: HTTP 403/407/429/451, reset, TLS or HTTP protocol error | `fetch_latest_release`, tests |
| `HTTP_ERROR` | 91 | `unknown` reason: any other non-2xx status | `fetch_latest_release`, tests |
| `MALFORMED` | 92 | `unknown` reason: bad JSON / wrong package / bad version / oversized body | `fetch_latest_release`, `UpdateService.check` |
| `UpdateFetchError` | 119 | carries one reason, no URL | `fetch_latest_release` → `UpdateService.check` |
| `version_key(text)` | 127 | SemVer 2.0.0 → comparable key (`None` when unparseable) | `normalise_version`, `UpdateService.check` |
| `normalise_version(text)` | 150 | validate + drop an optional leading `v` | fetcher, tests |
| `safe_target(url)` | 158 | log-safe URL: scheme/host/port/path only | `fetch_latest_release` logging |
| `release_url()` | 183 | default URL, or the process's `POSTEL_UPDATE_URL` | default fetcher |
| `fetch_latest_release(url, timeout)` | 207 | one urllib GET + JSON/package/version validation → bare version | `UpdateService` default fetcher, tests |
| `UpdateService` | 288 | holds the injected fetcher + current version; `check(params)` → five-field dict | `api/app.py`, `test_u30_update_check.py` |

## 改这里的纪律

- **One invocation = one fetch.** Do not add a retry loop or a timer here; the page disables the
  button while a check is in flight and has its own in-flight guard, but the kernel contract is
  still one call → one GET.
- **Never let a failure look like `up-to-date`.** `UpdateFetchError` reasons map to `unknown`;
  only a validated `latest <= current` produces `up-to-date`. The reverse injections U30 #1/#3
  pin the two halves.
- **Do not log raw URLs.** `safe_target` is the only path from a URL to a log line; the default
  URL has no query, but `POSTEL_UPDATE_URL` may. Query/secret leak is pinned by U30 #2.
- **Current version is `postel_studio.__version__`** (Q05 D1) — do not write a version literal
  here (a test scans `src/` for it). SemVer-only: PEP 440 spellings answer `malformed`.
- **No page control or frame parameter may choose the URL.** `POSTEL_UPDATE_URL` is read from
  the kernel process environment only.
- Changes to the payload shape need [07 §4.14.8](../../design/07-api-contract.md), the
  `APP_UPDATE_CHECK` shape in `tests/protocol_cases.py`, and the page's `updateShowResult`.

## 测试

`tests/test_u30_update_check.py` (service states + SemVer matrix; real local HTTP stub for
available/current/blocked/http-error/malformed/timeout/offline; caplog query-sentinel; real
in-process kernel opt-in/one-call; node probe over the shipped `settings.UPDATE_SCRIPT` with
`tests/fixtures/u30_update_probe.mjs`) · `tests/test_u07_settings.py` · `tests/test_q05_version.py`
· `tests/test_c13_page_assembly.py` (page hashes) · `tests/test_protocol_conformance.py` ·
`tools/acceptance/u07_settings.mjs` (`U07-S17`, `U30-S01`, with a local release stub through
`POSTEL_UPDATE_URL`). Reverse injections: `tests/reverse_checks/web_ui.py` U30 #1–#4.
