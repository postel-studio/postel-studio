# U29 · Streaming replies and click-to-load network images

- **Milestone** M5 · **Slice** U29 (issue [#167](https://github.com/postel-studio/postel-studio/issues/167)) ·
  **Depends on** U02 (chat surface + `thread.message.delta` / `thread.message.done`), U07-S19
  (`chatPreferences`), U17 / U20 (the one Markdown renderer), U08 (server-side `bodyModel`)
- **Timeline**: tree `tree-0d4b93099bf6f5f3`, task `u29-chat`
- **Baseline**: `main = c0749dc` (0.5.0 + U25)
- **User paths**
  1. The user opens 设置 → 通用 → 聊天 and turns 流式回复 off. From then on an answer is **not**
     painted token by token: the answer bubble appears, complete, when the turn's message lands. On
     (the default) the shipped streaming behaviour is what runs — it was broken on the baseline by
     Q03 (see the amendment in D3) and is fixed here. The choice survives a reload.
  2. The user turns 自动加载网络图片 on (it is off by default). A Bot's Markdown answer contains
     `![diagram](https://example.com/a.png)`: the chat shows a placeholder with the image's host
     (`example.com`) and alt text, plus 「点击加载图片」. Nothing is requested from that host until
     the placeholder is clicked. After the click the image loads; if the request fails the
     placeholder says 「图片加载失败」 instead of showing a broken-image icon. With the switch off
     the same Markdown shows a placeholder saying 「网络图片已关闭」 and nothing can be loaded.
  3. Whatever the switch says, `data:`, `javascript:`, `http:` and every loopback / private /
     link-local / intranet address stay inert placeholders. They are never turned into an `<img>`
     and never requested. A placeholder that was rendered while the switch was off becomes
     clickable as soon as it is turned on (no reload).

## 1. Scope

The two remaining M5 switches in 设置 → 通用 → 聊天 were left disabled by U07-S19 with the reason
「the consumer lives in `web/assets/chat.py`」. This slice supplies the consumers and the keys:

| Control | Today | This slice |
|---|---|---|
| 流式回复 | `disabled` `checked` + `M5` tag | **real**: `chatPreferences.streamReplies` (default `true`); off → no delta is painted, the complete message renders on `thread.message.done` |
| 自动加载网络图片 | `disabled` unchecked + `M5` tag | **real**: `chatPreferences.autoLoadImages` (default `false`); off → inert placeholder, on → https-public placeholder with host, click-to-load |

Out of scope (deliberate): a server-side image proxy or cache, image upload, Markdown image titles
(`![alt](url "title")`), reference-style images, resizing/lightbox, auto-loading *any* image without
a click, DNS resolution, and a Content-Security-Policy (the page's existing no-inline-HTML rule is
unchanged).

**Write-scope note.** Issue #167's row names `web/assets/chat.py` and `web/assets/settings.py`
(聊天段). The capability cannot be honest inside those two files alone:

- the persisted key lives in `domain/protocol.py` (`CHAT_PREFERENCE_KEYS` / `Settings` /
  `merge_settings`) and is rendered by `api/app.py` → `web/assets/__init__.py`
  (`ui_prefs_attrs` / `render_index`);
- the one Markdown renderer is `web/assets/repo.py::u04RenderMarkdown` (chat calls it through
  `renderChatMarkdown`; README calls it too). A second Markdown parser in `chat.py` would violate
  U08 D1's「一份语法」rule, so the image token is recognised **there** and the placeholder helpers
  live there;
- tests / acceptance / checklist / codemap changes are the usual companions.

README Markdown therefore gets the same image placeholders: it is rendered by the same function
and an image in a third-party README must not be able to make the page fetch an arbitrary URL
either. It has no separate switch, so it follows the same 自动加载网络图片 preference.

## 2. Decisions

### D1 · `chatPreferences` grows from two keys to four, same object, same rules

`CHAT_PREFERENCE_KEYS` (`domain/protocol.py`) becomes
`("enterToSend", "showToolActivity", "streamReplies", "autoLoadImages")` and
`DEFAULT_CHAT_PREFERENCES` becomes
`{"enterToSend": True, "showToolActivity": True, "streamReplies": True, "autoLoadImages": False}`.
`Settings` gains `chat_stream_replies: bool = True` and `chat_auto_load_images: bool = False`;
`Settings.to_payload()` emits all four under `chatPreferences`.

- **Write path stays strict**: `settings.set {chatPreferences}` must be an object with **exactly**
  the four keys and boolean values, or `INVALID_PARAMS` with a readable message and nothing
  written. The rule (U07-S19 D1) did not change — only the key count. An old two-key object is
  **refused on write** (the page always sends the whole object) but still **reads** (D2 below).
- **Read path stays fail-soft per field**: `settings_from_mapping` keeps only real booleans and
  falls back per key to the default. A `settings.json` written by 0.5.0 (two-key object) reads back
  as `streamReplies: true`, `autoLoadImages: false`; a corrupted value degrades alone and never
  bricks the kernel.
- **Defaults are the product's existing behaviour**: streaming was already on (the switch was
  drawn `checked`); images were never loaded. `streamReplies: true`, `autoLoadImages: false`.
- **Rejected**: two more flat settings keys (`chatStreamReplies` …). U07-S19 rejected splitting the
  object: the four switches are one concept, one consumer (the page), and one atomic write.
- **Rejected**: keeping `autoLoadImages` as pure click-to-load with no "off" state, or auto-loading
  https images when it is on. The issue text says 默认关 / 打开后…点击才加载 / 关闭时显示占位: both
  states must exist and differ in behaviour, and even the on state does not fetch before a click.

### D2 · The page learns the four values on `<html>` before first paint, and live afterwards

`ui_prefs_attrs` / `render_index` gain `stream_replies: bool = True` and
`auto_load_images: bool = False` and write:

```html
<html … data-chat-stream="on|off" data-chat-images="on|off" …>
```

`api/app.py` passes `stored.chat_stream_replies` / `stored.chat_auto_load_images` on every page
render (the same `SettingsStore.read()` as U07-S19). The values are enums, so the server can write
them; a reload can never flash the wrong mode.

`web/assets/settings.py::applyChatPreferences` sets the same two attributes, the two checkboxes,
and keeps `data-chat-enter` / `data-tool-activity` as they are. `currentChatPreferences()` reads all
four from `currentSettings` with the same defaults. Both new switches are ordinary
`data-wired="settings"` controls whose `change` handler calls `toggleChatPreference(key, checked)`;
the write is the whole four-key object, the response is the only truth, and a failed write rolls
back (`renderSettings()` re-applies the server value). `setSettingsBusy` gates the two new inputs
and their `.st-switch` labels exactly like the two existing chat switches.

- Switch ids: `st-stream-replies`, `st-auto-load-images`; labels keep the prototype's copy
  (`流式回复`, `自动加载网络图片`) and each gets a one-line `.st-sub` explaining the real behaviour
  (the old rows had none because they did nothing).
- **Rejected**: a new flat settings key. See D1.

### D3 · Streaming off: the answer is painted once, on `thread.message.done`

`onAssistantDelta(surface, data)` is the only path that paints a delta. It now begins with:

```js
if (!chatStreamRepliesEnabled()) { return; }
```

where `chatStreamRepliesEnabled()` reads `document.documentElement.getAttribute("data-chat-stream")`
and treats anything except `"off"` as on (so a page without the attribute keeps the shipped
behaviour; the server always writes it). With streaming off **no** node, no buffer and no frame is
created by a delta — the thread does not grow a half-empty bubble and no text is written. The
`thread.message.done` frame still reaches `finishAssistant`; the message has no `surface.nodes`
entry, so the existing branch renders it through `renderMessage(surface, msg, false)` — one full
`renderBodyModel` pass, Markdown and mentions included, the same bytes history would render.

Two small consequences, both stated in the diff:

- `finishAssistant`'s no-node branch now also advances `surface.lastSeq` to the done message's
  `seq`. Before this slice that branch left `lastSeq` stale, so a reconnect's `thread.read(afterSeq)`
  gap fetch would re-read an already-rendered message (it was deduplicated by `surface.nodes`, but
  the cursor lied). Streaming off makes this branch the normal path, so it is fixed here.
- With streaming off the bubble is appended **when the run's message is done**; tool cards emitted
  during the turn have already been appended above it. With streaming on the bubble appears at
  first delta and tool cards follow it (the shipped order). This ordering difference is the
  visible meaning of "the answer appears once it is complete", not a bug to hide.

The mode is read **per delta**. Turning the switch off in the middle of a live answer stops further
delta painting; the `done` frame redraws the whole message once. Turning it on mid-answer starts
painting from the next delta and `done` still replaces the bubble with the server's model. No
history is rewritten and `thread.messages` / `thread.read` are untouched: the preference is a
display policy, not a storage format.

**Amendment (found while implementing; the original spec assumed the on path still painted).**
It did not. Q03's "queue chunks per frame" change removed the only line that ever initialized
`node.__u08Buffer` (`node.__u08Buffer = buffer` on first delta) and kept `flushStreamDeltas`'s
`node.__u08Buffer === undefined → continue` guard. So on the baseline, streaming **on** produced an
empty bubble until `done`, exactly like the "off" mode this slice adds. That would have made the
switch a lie in both positions (and U02-S11's "appends token-by-token" row false). This slice fixes
it in `onAssistantDelta` — `if (node.__u08Buffer === undefined) { node.__u08Buffer = ""; }` — and
the on-path test in `tests/test_u29_chat_prefs.py` fails on the baseline for that reason (see §5
red-before). Recorded as pitfall T139. The original contract ("on = the shipped, working streaming
behaviour") is unchanged; the baseline was wrong, not the contract.

### D4 · Image syntax: one token, four placeholder states, one `<img>` at the very end

`u04RenderMarkdown`'s `appendInline` gains an image branch before the link branch:

```text
![alt](url)     alt = anything without "]", url = anything without ")"
```

Alt and URL are plain text; nothing from either is ever inserted as HTML. The URL is validated by
`u29SafeImageUrl` (D5). The branch appends a placeholder node built by `u29ImageNode(alt, href,
host, state)` and never touches the network. Ordinary links (a `[label]` followed by a
parenthesised URL) keep their U10 behaviour: an inert `.readme-link` span.

| `data-img-state` | When | Element | Shows | Click |
|---|---|---|---|---|
| `off` | URL is safe but `data-chat-images != "on"` | `<span class="rkb-img">` | host · alt · 「网络图片已关闭」 | nothing (not a button) |
| `ready` | safe URL + `data-chat-images="on"` | `<button type="button" class="rkb-img">` | host · alt · 「点击加载图片」 | calls `u29LoadImage` |
| `loading` | after the click, before load/error | the same button, disabled | host · alt · 「加载中…」 | — |
| `failed` | the `<img>`'s `error` event | `<span class="rkb-img blocked">` | host · alt · 「图片加载失败」 | nothing |
| `blocked` | URL refused by D5, any setting | `<span class="rkb-img blocked">` | alt (when present) · 「不加载此图片：仅支持 https 公网地址」 | nothing |

The placeholder carries `data-img-href`, `data-img-host`, `data-img-alt` (the first two only for
safe URLs) so it can be rebuilt without re-parsing the message. Child spans are `.rkb-img-host`,
`.rkb-img-alt`, `.rkb-img-note`; all text goes through `textContent`.

`u29LoadImage(button)`:

1. re-checks `u29ImagesEnabled()` and re-validates `data-img-href` with `u29SafeImageUrl` at click
   time (the setting can be turned off after the placeholder was drawn);
2. sets the button to `loading` and disabled;
3. creates a detached `<img class="rkb-img-loaded">`, sets `alt`, `referrerpolicy="no-referrer"`,
   `decoding="async"` and `src = info.href` (the **normalised** `URL#href` that was validated, not
   the raw Markdown text);
4. on `load` replaces the button with the image; on `error` replaces it with the `failed`
   placeholder. The `<img>` is not in the document until it has loaded, so neither a pending nor a
   failed request can show the browser's broken-image icon.

A `MutationObserver` on `<html data-chat-images>` calls `u29SyncImagePlaceholders()`, which rebuilds
every `off`/`ready` placeholder from its own data when the switch changes: off → the buttons become
inert spans, on → the spans become buttons. `loading` / `failed` / `blocked` placeholders and
already-loaded images are left alone (turning the switch off does not unload an image the user
already chose to load; a re-render/reload applies the setting to it again).

- **Rejected**: making every image a normal `<img src=… loading="lazy">` when the switch is on. It
  would fetch before the click and contradicts 「显示域名、点击才加载」.
- **Rejected**: showing the raw URL in the placeholder. The host is the useful, spoof-resistant
  part; the full URL is not a link and is not needed to decide whether to click.

### D5 · URL policy: https only, public hosts only; checked before any DOM sink

`u29SafeImageUrl(raw)` returns `null` or `{href, host}`. It is the only constructor of an image
source; `u29LoadImage` is the only place in the page that assigns `img.src`. Steps, in order:

1. Trim outer whitespace. Refuse the empty string.
2. Refuse any ASCII control / whitespace / backslash / `<` / `>` / `"` **anywhere** in the token
   (browsers strip tabs/newlines and treat `\` as `/`; the validator refuses both instead of
   guessing). A URL percent-encoded (`%20`) is fine.
3. Require the literal prefix `https://` (case-insensitive). This refuses `http:`, `data:`,
   `javascript:`, `blob:`, `file:`, protocol-relative `//host/…` and anything else by allowlist,
   not by a blocklist of schemes.
4. Parse with the browser's own `new URL(text)` (WHATWG). Require `protocol === "https:"` and
   non-empty `hostname`, and refuse a URL carrying `username` or `password` (the
   `https://trusted@evil/` trick). The parsed object is what is returned; raw text is never used
   as a source.
5. Normalise the host: lower-case, strip a trailing dot, strip IPv6 brackets.
6. `u29ImageHostIsPublic(host)`:

   - **IPv4 literal** (the WHATWG parser has already turned `2130706433`, `0x7f.1`, `0177.0.0.1`
     etc. into dotted quads): allowed only when it is globally routable. Refused ranges:
     `0/8`, `10/8`, `100.64/10`, `127/8`, `169.254/16`, `172.16/12`, `192.0.0/24`, `192.0.2/24`,
     `192.168/16`, `198.18/15`, `198.51.100/24`, `203.0.113/24`, `224/4`, `240/4`.
   - **IPv6 literal**: must be in global unicast `2000::/3`; additionally refused: `2001:db8::/32`
     (documentation), `2001::/32` (Teredo), `2002::/16` (6to4), `2001:2::/48`, `2001:10::/28`.
     IPv4-mapped (`::ffff:0:0/96`), IPv4-compatible (`::/96`), NAT64 (`64:ff9b::/96`), ULA
     (`fc00::/7`), link-local (`fe80::/10`), multicast (`ff00::/8`), loopback (`::1`) and
     unspecified (`::`) are all outside `2000::/3` (or explicitly excluded) and therefore refused.
   - **Name**: refuse a single-label name (no dot — `intranet`, `localhost`, `redis`, …), and any
     name equal to or ending in `localhost`, `.local`, `.internal`, `.intranet`, `.lan`, `.home`,
     `.home.arpa`, `.arpa`, `.localhost`, `.test`, `.invalid`, `.example`. Everything else is a
     public DNS name. The check is syntax only: **no DNS lookup happens in the page** (see §7).
7. Return `{href: parsed.href, host}` where `host` is the parsed host (IPv6 in brackets, a
   non-default port included) used only as `textContent`.

Fail-closed: any exception, empty value or unexpected shape yields `null`, which the renderer draws
as the `blocked` placeholder. The same function is exported as `window.__u29SafeImageUrl` (read-only
hook, the same discipline as `window.__u08StreamView`) for acceptance/tests to probe the policy.

### D6 · Where the code lives (and why `repo.py` is touched)

- `web/assets/chat.py`: `chatStreamRepliesEnabled()` and the guard in `onAssistantDelta`; the
  `lastSeq` fix and comments in `finishAssistant`; a short `.rkb-img*` style block appended to
  `chat.STYLE` (tokens only — `--rk-line`, `--rk-secondary`, `--rk-faint`, `--rk-muted-fg`,
  `--rk-fg`, `--rk-mono`, `--input`; no hard-coded colour).
- `web/assets/repo.py`: the `appendInline` image branch + `u29*` image helpers / observer, next to
  `u04RenderMarkdown` (the one parser). `renderChatMarkdown` itself is unchanged.
- `web/assets/settings.py`: the two switches, `applyChatPreferences` / `currentChatPreferences` /
  `setSettingsBusy` / toggle handlers, and §4 of U07-S19's copy adjusted where it said the two
  switches stay disabled.
- `web/assets/__init__.py` + `api/app.py`: the two server-rendered attributes (D2).
- `domain/protocol.py`: the four-key object (D1).
- `tools/acceptance/u07_settings.mjs`: the old assertion that the two switches are disabled is
  replaced by assertions that they are real, enabled, wired and persisted (S19).
- `tools/acceptance/u29_chat_prefs.mjs` (new): real Chrome + real kernel + the U02 local SSE stub,
  which gains one branch that answers with Markdown image syntax. It proves D3–D5 in a real DOM:
  stream off shows no partial text and one complete bubble; stream on still paints partial text;
  images off shows a placeholder and no request; on shows host + click-to-load; one click makes
  exactly one request and one `<img>`; a failed load shows the failed placeholder; data:,
  javascript:, localhost, 127.0.0.1, 10.x, `[::1]`, userinfo and mapped-IPv6 URLs stay `<img>`-free
  and request-free even when the switch is on.
- `docs/design/07-api-contract.md` §4.14.12: the additive settings contract (values, defaults,
  refusal rules) — no new method/topic, so `tests/protocol_cases.py`'s method table is unchanged.
- `docs/design/22-ui-parity-checklist.md`: a new appended §29 with four `spec-derived` rows
  `U29-S01…S04`; U07-S19's "Streaming / auto-load-images stay disabled" sentence is amended to point
  at them. Summary counts updated.
- `docs/codemap/` pages for `assets-chat`, `assets-repo`, `assets-settings`, `domain` / `protocol`
  and `06-pitfalls` (the `maxDepth`/`img.src` lesson and the streaming-off ordering). `docfix`
  regenerates line/row numbers.

### D7 · Tests and evidence

- `tests/test_u29_chat_prefs.py` (new): settings contract (Python + one real `settings.set` /
  `settings.get` round trip + restart), the served `<html>` attributes, the switch markup/wiring,
  node-evaluated URL policy over the adversarial corpus, and node-evaluated **real** JS functions
  (`onAssistantDelta` / `flushStreamDeltas` / `finishAssistant`, `u29ImageNode` / `u04RenderMarkdown`)
  against a small fake DOM — no browser, no network.
- Existing tests amended because their contract was superseded: `tests/test_u07s19_settings_keys.py`
  (`exactly two keys` / `two real switches`), `tests/test_u07_settings.py` (M5 copy/count),
  `tests/test_u10_closing_sweep.py` (M5 still exists), `tests/test_domain_protocol.py` /
  `tests/test_rpc_caps_errors.py` / `tests/test_u07_settings.py` (payload literals now have four
  chat keys).
- Reverse injections (appended `_U29_INJECTIONS` in `tests/test_reverse_checks.py`):
  1. delete the streaming-off guard from `onAssistantDelta` → the stream-off behaviour test goes red;
  2. drop the https-scheme requirement from `u29SafeImageUrl` → the URL-policy test goes red;
  3. drop the `u29ImageHostIsPublic` check from `u29SafeImageUrl` → the URL-policy test goes red;
  4. flip `autoLoadImages`'s default to `True` → the defaults test goes red.
- Browser layer is proved only by `tools/acceptance/u29_chat_prefs.mjs` (＋ u07_settings S19), not
  pretended in pytest. Local Windows has no Chrome/puppeteer-core; the authoritative run is the PR's
  UI lane. This is stated in the PR body.

## 3. Acceptance → test mapping

| # | Acceptance criterion | Proof |
|---|---|---|
| A1 | `chatPreferences` has four keys; defaults `{enterToSend:true, showToolActivity:true, streamReplies:true, autoLoadImages:false}`; write requires exactly four booleans; bad values are `INVALID_PARAMS` with nothing written | `test:tests/test_u29_chat_prefs.py` (settings contract); `test:tests/test_u07s19_settings_keys.py` |
| A2 | Four keys round-trip through a store restart and through a real `settings.set` frame; a 0.5.0 two-key file reads with the new defaults | `test:tests/test_u29_chat_prefs.py` |
| A3 | `<html>` carries `data-chat-stream` / `data-chat-images` from the server before any script, in both modes; `ui_prefs_attrs` defaults are on/off | `test:tests/test_u29_chat_prefs.py` |
| A4 | The two switches are enabled, `data-wired="settings"`, have the new ids, no `M5` tag in the 聊天 card, and the settings module writes the whole four-key object | `test:tests/test_u29_chat_prefs.py`; `test:tests/test_u07_settings.py`; `dom:u07_settings.mjs#U07-S19` |
| A5 | Streaming off: zero DOM nodes / zero painted characters for deltas, then exactly one complete assistant message on `done` (equal to history); `lastSeq` advances; stream on keeps painting deltas and ends with the full body | `test:tests/test_u29_chat_prefs.py` (node fake-DOM harness); `dom:u29_chat_prefs.mjs#U29-S01` |
| A6 | Images off (default): `![alt](https://host/x.png)` renders `.rkb-img[data-img-state="off"]` with host + alt + 「网络图片已关闭」, no `<img>`, no request | `test:tests/test_u29_chat_prefs.py`; `dom:u29_chat_prefs.mjs#U29-S02` |
| A7 | Images on: safe URL → `ready` button showing host + 「点击加载图片」; no `<img>`/request before the click; one click → one normalised `https` request and one `<img>` with `referrerpolicy="no-referrer"`; load error → `failed` placeholder, no broken icon | `test:tests/test_u29_chat_prefs.py`; `dom:u29_chat_prefs.mjs#U29-S03` |
| A8 | Even when on: `data:`, `javascript:`, `http:`, `//`, userinfo, backslash/control-char, `localhost`, `.local`, single-label, loopback/private/link-local/CGNAT/reserved IPv4 (incl. `2130706433` and `0x7f.1` spellings), `[::1]`, `[fc00::1]`, `[fe80::1]`, `[::ffff:127.0.0.1]` are `blocked` placeholders; never an `<img>`, never a request | `test:tests/test_u29_chat_prefs.py` (adversarial corpus); `dom:u29_chat_prefs.mjs#U29-S04` |
| A9 | Turning the switch changes a live placeholder's state without a reload (off ↔ ready); click re-checks the setting at click time | `test:tests/test_u29_chat_prefs.py`; `dom:u29_chat_prefs.mjs#U29-S02/S03` |
| A10 | Alt text and URLs are text-only: hostile alt (`<img onerror=…>`) stays literal text; images inside code spans/fences stay literal; image tokens work in paragraphs, list items and headings; links are unchanged | `test:tests/test_u29_chat_prefs.py` |
| A11 | The page hashes are re-pinned in `tests/test_c13_page_assembly.py` and the comment names this slice | `test:tests/test_c13_page_assembly.py` |
| A12 | Checklist: new §29 rows `U29-S01…S04` are `done` with resolvable proofs; U07-S19 amended; `u00_coverage.mjs` 8/8; parity gate in CI | `run:u00_coverage.mjs`; `dom:u29_chat_prefs.mjs#U29-S01…S04`; `dom:u07_settings.mjs#U07-S19` |

## 4. Boundary matrix

| # | Boundary | Expected |
|---|---|---|
| B1 | Fresh state root, no `settings.json` | stream on, images off; page attrs `on` / `off` |
| B2 | 0.5.0 `settings.json` with the two-key `chatPreferences` | reads with `streamReplies: true`, `autoLoadImages: false`; still persisted after the next write |
| B3 | `settings.set {chatPreferences}` missing a key / extra key / non-boolean | `INVALID_PARAMS`, readable message, nothing written |
| B4 | hand-edited bad value (`streamReplies: "yes"`, `autoLoadImages: 1`) | that field falls back to its default, the other fields survive |
| B5 | streaming off, answer contains Markdown (`**bold**`, code) and markers | nothing until `done`; then the same `renderBodyModel` output history would show |
| B6 | streaming on | unchanged: deltas paint (rAF-batched), final body from `bodyModel` |
| B7 | switch turned off mid-answer | later deltas paint nothing; `done` redraws the full message once |
| B8 | `done` arrives for a message that has no node (missed deltas / streaming off) | `renderMessage` renders it once, `lastSeq` advances |
| B9 | image URL is https + public host | placeholder shows host (+ port), alt; only a click creates the `<img>` |
| B10 | image URL is https + public host + switch off | inert placeholder with host and 「网络图片已关闭」; no `<img>`, no request; turning the switch on makes the same placeholder clickable |
| B11 | any non-https scheme, scheme-relative URL, backslash / control / whitespace / quote, userinfo | `blocked` placeholder; no `<img>`, no request, no different message |
| B12 | host is a private/loopback/link-local/reserved IPv4 literal (decimal / hex / octal / integer spellings), any IPv6 outside global unicast incl. IPv4-mapped, or a local/single-label hostname | `blocked` placeholder; no `<img>`, no request |
| B13 | load fails (offline, 404, non-image) | `failed` placeholder with host and 「图片加载失败」; no broken-image icon |
| B14 | answer reloaded from history (`thread.messages`) | same placeholders/states as the live `done` render (the renderer is the only one) |
| B15 | image in README (same renderer) | same placeholder and policy; never an automatic fetch |
| B16 | alt contains HTML / a marker / quotes; URL has `)` or a space | alt is literal text; the token ends at the first `)`; a URL with whitespace is blocked, not partially used |
| B17 | disconnected while saving a switch | shipped S18 behaviour: controls disabled, 「已断开：设置未知」, server value restored on reconnect |
| B18 | accepted images with the switch on | still no request until click; a second click on `loading`/`failed`/`blocked` does nothing |

## 5. Red-before (09 §3.4)

**Q03 regression (the on path painted nothing before `done`).** With the baseline's missing
`node.__u08Buffer` initialisation restored (i.e. the new line removed), the on-path test fails:

```text
$ uv run pytest tests/test_u29_chat_prefs.py::test_stream_on_still_paints_deltas_and_finishes_with_the_full_body -q
...
>       assert out["first"]["texts"] == ["第一段 "]
E       AssertionError: assert [''] == ['第一段 ']
FAILED tests/test_u29_chat_prefs.py::test_stream_on_still_paints_deltas_and_finishes_with_the_full_body
```

**The four hard constraints** (`REVERSE_SHOW_RED=1 uv run pytest tests/test_reverse_checks.py -q -k U29 -s`):

```text
--- injected: U29 #1：流式关闭不再拦住 delta（半成品逐字上屏） ---
>       assert before["msgs"] == 0
E       assert 1 == 0
FAILED tests/test_u29_chat_prefs.py::test_stream_off_paints_nothing_until_done

--- injected: U29 #2：scheme 白名单放宽（http 等非 https 的图片地址也能通过校验） ---
E       AssertionError: ('https:/example.com/a.png', {'href': 'https://example.com/a.png', 'host': 'example.com'})
FAILED tests/test_u29_chat_prefs.py::test_image_urls_that_are_not_public_https_are_refused

--- injected: U29 #3：公网主机检查被删（127.0.0.1 / localhost / [::1] 也能通过校验） ---
E       AssertionError: ('https://localhost/a.png', {'href': 'https://localhost/a.png', 'host': 'localhost'})
FAILED tests/test_u29_chat_prefs.py::test_image_urls_that_are_not_public_https_are_refused

--- injected: U29 #4：autoLoadImages 的缺省被翻成 true（图片默认开） ---
E       AssertionError: assert {'enterToSend...Images': True} == {...'autoLoadImages': False}
FAILED tests/test_u29_chat_prefs.py::test_chat_preference_defaults_are_four_keys_with_images_off
```

The authoritative gate record is GitHub Actions on the PR: `fast`, `tests` shards, `coverage`,
`injections`, `build`, `ui-static`, `ui-assertions`. This machine had no Chrome/puppeteer-core, so
the local parity run is SKIP; the real-DOM check that was possible locally is an Edge (Chromium)
headless probe of the served page: off → inert `SPAN` with host/alt/「网络图片已关闭」, attribute
flip → the same placeholder became a `BUTTON` via the MutationObserver, blocked → still `SPAN`, no
`<img>` was ever created, and both `data-chat-stream` values were read correctly by
`chatStreamRepliesEnabled`.

## 6. Reverse injections

| # | Claim | Injection | Test that must go red |
|---|---|---|---|
| U29 #1 | "streaming off never paints a delta" | delete the `if (!chatStreamRepliesEnabled()) { return; }` guard from `onAssistantDelta` | `tests/test_u29_chat_prefs.py::test_stream_off_paints_nothing_until_done` |
| U29 #2 | "only https URLs reach an image source" | replace the scheme gate in `u29SafeImageUrl` with a pass-through | `tests/test_u29_chat_prefs.py::test_image_urls_that_are_not_public_https_are_refused` |
| U29 #3 | "a private / intranet host is never loaded" | skip the `u29ImageHostIsPublic` check in `u29SafeImageUrl` | `tests/test_u29_chat_prefs.py::test_image_urls_that_are_not_public_https_are_refused` |
| U29 #4 | "images are off by default" | set `DEFAULT_CHAT_PREFERENCES['autoLoadImages']` (and the `Settings` default) to true | `tests/test_u29_chat_prefs.py::test_chat_preference_defaults_are_four_keys_with_images_off` |

## 7. Not done / limits (stated, not hidden)

1. **No DNS check.** `u29ImageHostIsPublic` decides from the URL's syntax. A public DNS name that
   resolves to a private address (or rebinds between resolution and fetch) is not detected; doing so
   needs a server-side fetch/proxy, which is out of scope. Literal private/loopback/link-local/
   reserved addresses and local/intranet-looking names are refused.
2. **No server proxy / cache.** A loaded image is fetched by the browser directly (no credentials,
   `referrerpolicy="no-referrer"`). There is no size limit or content-type check beyond the
   browser's; a huge image or an SVG is the user's click.
3. **Markdown image titles and reference-style images are not supported.** `![alt](url "title")`
   has whitespace in the captured URL and is drawn as `blocked`; `![alt][ref]` stays literal text.
   Nested brackets in alt or a `)` inside a URL end the token early (same simple inline grammar as
   the existing link rule).
4. **A switch turned off does not unload already-loaded images** and turning streaming off
   mid-answer keeps the partial text already painted until `done`. A reload/re-render applies the
   setting.
5. **Non-streaming answers are appended on `done`**, i.e. after any tool cards emitted during the
   turn, and the in-flight assistant bubble does not exist before then.
6. **README follows the same image preference.** There is no separate README switch; the renderer
   is shared by design.
7. **Local parity is not run on this machine** (no Chrome / puppeteer-core; Windows). CI's UI lane
   is the authoritative browser run; this is written in the PR body.
