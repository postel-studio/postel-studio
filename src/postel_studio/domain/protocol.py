"""D04 protocol vocabulary: caps, payload builders and parameter validation (pure).

Layer L0 (like `domain.state` / `domain.repos`): no IO, no SQLite, no framework. Two reasons this
module exists instead of scattering the numbers and validators over the D04 handlers:

* **caps are a contract** (doc 18 §5: page size, body size, mention count, tool output). A number
  copied into three handlers is a number that drifts; here it is a constant, asserted by tests and
  quoted by the API contract.
* **validation is the same question everywhere**: "is this a non-empty string id", "is this a page
  size", "is this a settings patch". Returning a `(code, message)` pair through one exception keeps
  the 07 §1.3 mapping in one place: handlers never invent a code, they translate `ProtocolError`.

Payload builders for the *pure* entities (`domain.state.BotIdentity`, `domain.repos.BoundRepo`)
live here too, because both are already pure L0 types; rows that live in `api/protocol_store.py`
(threads/messages/runs) are built there so this module does not know the store.

Nothing here raises `frames.FrameError` (that would import the api layer): the handlers catch
`ProtocolError` and re-raise the same code/message as a frame error.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from postel_studio.domain.models import BOT_PRESETS, Permission, bot_role_parse, ref_name_ok
from postel_studio.domain.providers import REASONING_LEVEL_RE
from postel_studio.domain.repos import BoundRepo
from postel_studio.domain.state import BotIdentity
from postel_studio.security.redact import redact_url

# ---------------------------------------------------------------------------
# Caps (doc 18 §5; the numbers are frozen by the D04 spec §3 D13)
# ---------------------------------------------------------------------------

#: Hard ceiling for a page/limit parameter. Over the cap is `INVALID_PARAMS`, never a clamp: a
#: clamped page would make the caller believe it asked for something it did not.
PAGE_SIZE_MAX: Final = 100
PAGE_SIZE_DEFAULT: Final = 50

#: `thread.send` body cap. **Characters**, matching the JSON-native frame; the 1 MiB frame cap is
#: the outer byte bound (a 200 000-char body is at most ~800 KiB of UTF-8 for 4-byte scalars).
MESSAGE_MAX_CHARS: Final = 200_000

#: Mentions per message (doc 18 §5). Over the cap is `INVALID_PARAMS`.
#: 一条消息最多派给几个 Bot（U18 的群聊广播上限）。10 与提及上限同源：一个群聊的成员
#: 数量级就在这里，超出的广播会让一条消息变成一串互相打断的并发 run。
GROUP_FANOUT_MAX: Final = 10

MENTIONS_MAX: Final = 10

#: Tool output per call, in UTF-8 bytes. R04 already bounds the executor output; the event payload
#: is truncated here as the last line of defence with :data:`TRUNCATION_MARKER`.
TOOL_OUTPUT_MAX_BYTES: Final = 1024 * 1024

#: What one `agent.tool.done` frame may carry as `output` (D04b D2). Smaller than
#: :data:`TOOL_OUTPUT_MAX_BYTES` on purpose: a frame must fit 02b §5's 1 MiB envelope **including**
#: the addressing/result fields, and 64 KiB is already four times R04's default per-call ceiling.
TOOL_OUTPUT_FRAME_MAX_BYTES: Final = 64 * 1024

TRUNCATION_MARKER: Final = "\n[truncated]"

#: `repo.tree` / `repo.readme` caps (doc 11 §273's "caps enforced inside gitops" numbers).
TREE_MAX_ENTRIES: Final = 1000
README_MAX_BYTES: Final = 256 * 1024
COMMITS_PAGE_MAX: Final = 100

#: D07: `repo.file` is a **view**, not a dump (07 §4.14.4 D1). The cap is on the *bytes returned*,
#: and the payload's `size` still reports the real length so the page can say "showing 512 KiB of
#: 30 MiB".
#:
#: Why not 1 MiB, the brief's outer bound: the **frame** envelope is 1 MiB (02b §5,
#: `frames.MAX_FRAME_BYTES`), and a response is the text *plus* JSON escaping plus the other seven
#: fields — so a 1 MiB text cannot be delivered at all. That is the same reasoning that makes
#: `TOOL_OUTPUT_FRAME_MAX_BYTES` (64 KiB) smaller than `TOOL_OUTPUT_MAX_BYTES` (1 MiB), applied to
#: a bigger surface.
FILE_MAX_BYTES: Final = 512 * 1024
#: What the same text may become once JSON-escaped: control characters expand to six bytes
#: (`\u0001`), so a text that is legal UTF-8 and not binary can still overflow the envelope. This
#: is the second, escape-aware bound; :func:`bounded_view_text` enforces both.
FILE_TEXT_ESCAPED_MAX_BYTES: Final = 768 * 1024
#: A repository-relative path: deep enough for any real tree, short enough to bound a frame.
FILE_PATH_MAX_CHARS: Final = 1024

#: D07: the bounded `repo.stats` walk (07 §4.14.4 D2). One `git log --numstat` pass over at most
#: this many commits feeds contributors / the activity chart / per-file counts / last-touch. The
#: payload's `window` says how much of the history that was, so no number is presented as global.
STATS_WINDOW_COMMITS: Final = 200
STATS_FILES_MAX: Final = 100
STATS_LAST_TOUCH_MAX: Final = 500
STATS_WEEKS_MAX: Final = 52
STATS_LANGUAGES_MAX: Final = 12

#: D07: `remote.issue.list` per-item caps. A body is capped with :data:`TRUNCATION_MARKER`; labels
#: are a display list, so the tail is dropped (the payload is still an issue, not a different one).
ISSUE_BODY_MAX_BYTES: Final = 64 * 1024
ISSUES_LABELS_MAX: Final = 50
#: Opaque cursor cap, same value `remote.pr.list` / `repo.commits` already use.
CURSOR_MAX_CHARS: Final = 4096

#: `tasks.state` (D01's `tasks.state` CHECK + the S10 transition table). `interrupted` is the
#: restart bookkeeping state (`TaskStore.mark_interrupted`), not a run outcome.
TASK_STATES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "succeeded", "failed", "cancelled", "interrupted"}
)

#: `issues.state` (PRP D10). Absent means "the platform's default" and is *not* the same as `open`.
ISSUE_STATES: Final[frozenset[str]] = frozenset({"open", "closed"})

#: `threads.kind` (D01's CHECK) — the closed set this protocol validates before the DB sees it.
THREAD_KINDS: Final[frozenset[str]] = frozenset({"bot", "group", "repo"})
_KIND_TARGET_FIELD: Final[Mapping[str, str]] = {
    "bot": "botId",
    "group": "groupId",
    "repo": "repoId",
}

#: `runs.state` (D01's CHECK) and the active subset used for the `RUN_BUSY` pre-check.
RUN_STATES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "waiting_approval", "done", "failed", "cancelled", "interrupted"}
)
RUN_ACTIVE: Final[frozenset[str]] = frozenset({"queued", "running", "waiting_approval"})
RUN_TERMINAL: Final[frozenset[str]] = frozenset({"done", "failed", "cancelled", "interrupted"})

#: Approval vocabulary (doc 16 §1 / D01's `approvals.mode`).
APPROVAL_MODES: Final[frozenset[str]] = frozenset({"never", "auto", "ask"})
APPROVAL_DECISIONS: Final[frozenset[str]] = frozenset({"allow", "deny"})

#: U28: the user-facing custom approval-rule vocabulary (see
#: `docs/design/issues/U28-custom-approval-rules.md`). The gate's own `ApprovalEffect` vocabulary is
#: `always_allow` / `require_approval` / `deny`; settings speaks `allow` / `deny` / `ask` and the
#: composition root (`runner.policy_for`) maps it in one direction. The selectors are the four
#: R05 D4 selectors — no new matcher language is invented here.
APPROVAL_RULE_EFFECTS: Final[frozenset[str]] = frozenset({"allow", "deny", "ask"})
APPROVAL_RULE_CATEGORIES: Final[frozenset[str]] = frozenset({"fs", "exec", "git"})
APPROVAL_RULES_MAX: Final = 50
APPROVAL_RULE_TOOL_MAX_CHARS: Final = 80
APPROVAL_RULE_PATTERN_MAX_CHARS: Final = 240
_APPROVAL_RULE_KEYS: Final[frozenset[str]] = frozenset(
    {"effect", "tool", "category", "pathGlob", "commandPattern"}
)
APPROVAL_RULE_TOOL_RE: Final = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")


class ApprovalRulesInvalidError(ValueError):
    """The persisted `approvalRules` value is invalid; a run must not silently ignore it (U28 D4).

    Raised by :func:`approval_rules_for_run` on the read path. The composition roots turn it into
    a run that fails before any event with the registered `INVALID_PARAMS` code.
    """


@dataclass(frozen=True, slots=True)
class ApprovalRuleSpec:
    """One custom approval rule as stored in `settings.json` (U28 D1).

    Pure L0 data: `runner.policy_for` maps it to the runtime's `ApprovalRule` (`allow` ->
    `always_allow`, `ask` -> `require_approval`, `deny` -> `deny`). The non-`None` selectors are
    AND-ed and evaluated by the R05 gate exactly as the built-in rules are.
    """

    effect: str
    tool: str | None = None
    category: str | None = None
    path_glob: str | None = None
    command_pattern: str | None = None

    def to_payload(self) -> dict[str, object]:
        """The camelCase settings payload shape (`approvalRules[i]`)."""
        return {
            "effect": self.effect,
            "tool": self.tool,
            "category": self.category,
            "pathGlob": self.path_glob,
            "commandPattern": self.command_pattern,
        }


#: Settings vocabulary (D04 spec D17; D04b D11 adds `theme`; D08 adds `defaultReasoning`; U07-S19
#: adds `density` / `locale` / `timezone` / `chatPreferences`; U28 adds `approvalRules`; U27 adds
#: `localIdentity` / `checkoutLimit`). Every key ships with a consumer:
#: `defaultApprovalMode` seeds `bot.create`, `theme` drives the page, `defaultProvider`/
#: `defaultModel` are the middle level of the D08 resolution order (D5), `defaultReasoning` is what
#: D08 maps to the outbound `reasoning_effort` (D7), and the four U07-S19 keys drive the settings
#: page itself (rail density, date/time convention, chat switches) — see
#: `docs/design/issues/U07s19-settings-keys.md`. `approvalRules` is read by the next run's
#: `policy_for` (U28 D2/D3). U27's `localIdentity` is what the 通用 pane's 本机身份 row shows and
#: edits, and `checkoutLimit` is read by every checkout allocation (see
#: `docs/design/issues/U27-local-account-checkout-cap.md`).
SETTINGS_KEYS: Final[frozenset[str]] = frozenset(
    {
        "defaultProvider",
        "defaultModel",
        "defaultApprovalMode",
        "approvalRules",
        "theme",
        "defaultReasoning",
        "density",
        "locale",
        "timezone",
        "chatPreferences",
        "localIdentity",
        "checkoutLimit",
    }
)

#: The closed set of `theme` values (D04b D11). `None` is "not configured" — a user who never chose
#: stays distinguishable from a user who chose "follow the OS".
THEMES: Final[frozenset[str]] = frozenset({"system", "light", "dark"})

#: The closed set of `density` values (U07-S19 D1). `comfortable` is the prototype's rail
#: (`P:867–880`); `compact` is the opt-in 42px row.
DENSITIES: Final[frozenset[str]] = frozenset({"comfortable", "compact"})
DEFAULT_DENSITY: Final = "comfortable"

#: The closed set of `locale` values (U07-S19 D3). It **only** changes date/time formatting — the
#: UI ships one language (doc 15 §1.2) — and the control says so.
LOCALES: Final[frozenset[str]] = frozenset({"zh-CN", "en"})
DEFAULT_LOCALE: Final = "zh-CN"

#: The `timezone` default (U07-S19 D1): a real zone, not `UTC` pretending to be local.
DEFAULT_TIMEZONE: Final = "Asia/Shanghai"
#: `timezone` is not a literal set: the closed set is "what the kernel's `zoneinfo` can resolve".
#: The cap keeps a frame from carrying a novel and the read path from keeping one.
TIMEZONE_MAX_CHARS: Final = 64

#: `chatPreferences` is **one object** (U07-S19 D1) with exactly the four switches that have a
#: consumer. Misspelling or adding a key on the write path is a client bug (`INVALID_PARAMS`), never
#: a silently dropped preference. U29 (issue #167) adds the last two: `streamReplies` (off ⇒ the
#: answer is painted once on `thread.message.done`, see `docs/design/issues/U29-chat-prefs.md`) and
#: `autoLoadImages` (off by default; on ⇒ https public Markdown images become click-to-load
#: placeholders). Both are consumed by the page, not by the kernel.
CHAT_PREFERENCE_KEYS: Final[tuple[str, ...]] = (
    "enterToSend",
    "showToolActivity",
    "streamReplies",
    "autoLoadImages",
)
DEFAULT_CHAT_PREFERENCES: Final[Mapping[str, bool]] = MappingProxyType(
    {
        "enterToSend": True,
        "showToolActivity": True,
        "streamReplies": True,
        "autoLoadImages": False,
    }
)

#: U27: the local account's display identity. It lives only in `settings.json` — there is no remote
#: account and no second store; the page renders the name in `#st-identity` and the colour in a
#: swatch. One object with **exactly** these two keys, like `chatPreferences`.
LOCAL_IDENTITY_KEYS: Final[tuple[str, ...]] = ("name", "color")
DEFAULT_LOCAL_IDENTITY_NAME: Final = "local"
#: The first colour of the shipped Bot avatar palette; the default `#st-identity` sentence started
#: with the text "local", so the default name keeps that sentence coherent. Lowercase because
#: ``<input type="color">`` always normalises its value to lowercase `#rrggbb` — a name-only save
#: must not change the stored colour string's case.
DEFAULT_LOCAL_IDENTITY_COLOR: Final = "#3ec5a8"
#: Characters of the display name (the page's input carries the same `maxlength`).
LOCAL_IDENTITY_NAME_MAX_CHARS: Final = 32
#: The format allowlist for the colour: one six-digit hex colour, either case. The native colour
#: input always yields `#rrggbb`; no named colours, no `rgb()`, no three-digit shorthand.
LOCAL_IDENTITY_COLOR_RE: Final = re.compile(r"^#[0-9A-Fa-f]{6}$")

#: U27: the global upper bound on live managed Bot checkouts in the state root (D4). One JSON
#: integer; out-of-range is refused, never clamped. The default is 8 (not the prototype's literal
#: `2`, which is the per-workstream cap): the conformance flow alone holds five live checkouts.
CHECKOUT_LIMIT_MIN: Final = 1
CHECKOUT_LIMIT_MAX: Final = 64
DEFAULT_CHECKOUT_LIMIT: Final = 8

#: ID fields are opaque strings; a frame id is already capped at 128, business ids are shorter.
ID_MAX_CHARS: Final = 200


# ---------------------------------------------------------------------------
# Protocol errors
# ---------------------------------------------------------------------------

INVALID_PARAMS: Final = "INVALID_PARAMS"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
RUN_BUSY: Final = "RUN_BUSY"
REMOTE_AUTH: Final = "REMOTE_AUTH"
PERMISSION_DENIED: Final = "PERMISSION_DENIED"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"


class ProtocolError(Exception):
    """A validation refusal carrying a 07 §1.3 code; handlers translate it to a frame error.

    Pure data: no formatting of user input happens here (05 §4.2 — a `message` never echoes a path,
    id or body), so every message is a static sentence plus the field name only where useful.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def invalid(message: str) -> ProtocolError:
    """`INVALID_PARAMS` with a static, human-readable sentence."""
    return ProtocolError(INVALID_PARAMS, message)


def unsupported(message: str) -> ProtocolError:
    """`NOT_SUPPORTED`: the kernel knows the operation but this version does not do it."""
    return ProtocolError(NOT_SUPPORTED, message)


# ---------------------------------------------------------------------------
# Parameter validation (shared by every D04 handler)
# ---------------------------------------------------------------------------


def require_id(params: Mapping[str, object], field: str) -> str:
    """A required non-empty opaque id string (`INVALID_PARAMS` otherwise)."""
    value = params.get(field)
    if not isinstance(value, str) or not value or len(value) > ID_MAX_CHARS:
        raise invalid(f"{field} 参数缺失或不是字符串")
    return value


def optional_id(params: Mapping[str, object], field: str) -> str | None:
    """An optional id: absent/`None` → `None`; anything non-string or empty → `INVALID_PARAMS`."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > ID_MAX_CHARS:
        raise invalid(f"{field} 参数不合法")
    return value


def require_text(
    params: Mapping[str, object],
    field: str,
    *,
    max_chars: int,
    allow_empty: bool = False,
) -> str:
    """A required string, length-checked in **characters** (frames are JSON text).

    A lone surrogate is rejected by `encode("utf-8")` failing: it cannot cross the store boundary
    (SQLite text) or the marker layer, and accepting it would create a value that renders nowhere
    (same discipline as `domain.models.ref_name_ok`).
    """
    value = params.get(field)
    if not isinstance(value, str):
        raise invalid(f"{field} 参数缺失或不是字符串")
    if not allow_empty and not value.strip():
        raise invalid(f"{field} 不能为空")
    if len(value) > max_chars:
        raise invalid(f"{field} 超过 {max_chars} 个字符的上限")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise invalid(f"{field} 不是合法的 UTF-8 文本") from None
    return value


def optional_text(params: Mapping[str, object], field: str, *, max_chars: int) -> str | None:
    """An optional string; absent/`None` → `None`, otherwise the same checks as `require_text`."""
    if params.get(field) is None:
        return None
    return require_text(params, field, max_chars=max_chars)


def optional_bool(params: Mapping[str, object], field: str) -> bool | None:
    """An optional boolean; **`bool` only** (`0`/`1` are not accepted, unlike Python truthiness)."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise invalid(f"{field} 必须是布尔值")
    return value


def require_list_of_ids(params: Mapping[str, object], field: str, *, max_items: int) -> list[str]:
    """A required, non-empty list of non-empty strings (mention/member lists)."""
    value = params.get(field)
    if not isinstance(value, list) or not value:
        raise invalid(f"{field} 必须是非空字符串数组")
    if len(value) > max_items:
        raise invalid(f"{field} 最多 {max_items} 项")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > ID_MAX_CHARS:
            raise invalid(f"{field} 里有不合法的 id")
        out.append(item)
    return out


def page_size(
    params: Mapping[str, object], *, field: str = "limit", default: int = PAGE_SIZE_DEFAULT
) -> int:
    """The page-size cap: absent → `default`; a non-int/bool or out-of-range value is refused.

    **Not clamped** (09 §2.2's spirit; 07 §4.6's `maxChars` ruling): the caller asked for a size it
    cannot have, so it must be told instead of silently getting another one.
    """
    value = params.get(field, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise invalid(f"{field} 必须是整数")
    if not 1 <= value <= PAGE_SIZE_MAX:
        raise invalid(f"{field} 必须在 1 到 {PAGE_SIZE_MAX} 之间")
    return value


def require_ref(params: Mapping[str, object], field: str = "ref") -> str | None:
    """An optional ref name; when present it must satisfy the shipped `ref_name_ok` six rules."""
    value = params.get(field)
    if value is None:
        return None
    if not ref_name_ok(value):
        raise invalid(f"{field} 参数不合法")
    assert isinstance(value, str)
    return value


def require_repo_path(params: Mapping[str, object], field: str = "path") -> str:
    """A repository-relative file path (D07 D1) — refused **before** git or an adapter sees it.

    The rules are the ones every git plumbing layer needs and none of them is a guess: relative,
    no `.`/`..` segment, no backslash, no control character, not empty, and under
    :data:`FILE_PATH_MAX_CHARS`. Git's own `cat-file` never receives this string (it receives
    ``<commit>:<path>`` built from a resolved object id), so this is defence in depth, not the
    only defence — see `gitops/repo.py`'s child-process discipline.
    """
    value = params.get(field)
    if not isinstance(value, str) or not value:
        raise invalid(f"{field} 参数缺失或不是字符串")
    if len(value) > FILE_PATH_MAX_CHARS:
        raise invalid(f"{field} 超过 {FILE_PATH_MAX_CHARS} 字符")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise invalid(f"{field} 不能包含控制字符")
    if "\\" in value:
        raise invalid(f"{field} 必须是仓库相对路径（不含反斜杠）")
    if value.startswith("/"):
        raise invalid(f"{field} 必须是仓库相对路径")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise invalid(f"{field} 不能包含空段、`.` 或 `..`")
    return value


def require_issue_state(params: Mapping[str, object], field: str = "state") -> str | None:
    """`remote.issue.list`'s state filter (D07 D3): absent, `open` or `closed` — nothing else."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or value not in ISSUE_STATES:
        raise invalid(f"{field} 必须是 open 或 closed")
    return value


def require_task_state(params: Mapping[str, object], field: str = "state") -> str | None:
    """`task.list`'s state filter (D07 D4): absent or one of :data:`TASK_STATES`."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or value not in TASK_STATES:
        raise invalid(
            f"{field} 必须是 queued、running、succeeded、failed、cancelled 或 interrupted"
        )
    return value


def optional_non_negative_int(params: Mapping[str, object], field: str) -> int | None:
    """An optional non-negative integer cursor position (`audit.list`'s `afterSeq`, D07 D5)."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise invalid(f"{field} 必须是非负整数")
    return value


def require_thread_kind(params: Mapping[str, object], field: str = "kind") -> str:
    """`thread.create`'s kind must be one of `bot|group|repo`."""
    value = params.get(field)
    if not isinstance(value, str) or value not in THREAD_KINDS:
        raise invalid(f"{field} 必须是 bot、group 或 repo")
    return value


def thread_target(params: Mapping[str, object], kind: str) -> tuple[str, str]:
    """`(field, id)` for the exactly-one target of a thread kind, validating the shape."""
    field = _KIND_TARGET_FIELD.get(kind)
    if field is None:
        raise invalid("kind 必须是 bot、group 或 repo")
    target = require_id(params, field)
    foreign = [
        other
        for other, other_field in _KIND_TARGET_FIELD.items()
        if other != kind and params.get(other_field) is not None
    ]
    if foreign:
        raise invalid("线程目标只能有一个（botId / groupId / repoId 三选一）")
    return field, target


def require_review_policy(params: Mapping[str, object], field: str = "reviewPolicy") -> str | None:
    """An optional review policy; the closed set is `domain.repos.ReviewPolicy`."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or value not in {"auto", "assisted", "manual"}:
        raise invalid(f"{field} 必须是 auto、assisted 或 manual")
    assert isinstance(value, str)
    return value


def require_protected_paths(
    params: Mapping[str, object], field: str = "protectedPaths"
) -> list[str] | None:
    """An optional list of path globs (non-empty strings, at most 200 entries)."""
    if params.get(field) is None:
        return None
    value = params.get(field)
    if not isinstance(value, list) or len(value) > 200:
        raise invalid(f"{field} 必须是最多 200 项的字符串数组")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 500:
            raise invalid(f"{field} 里有不合法的路径")
        out.append(item)
    return out


def require_permission(params: Mapping[str, object], field: str = "permission") -> str:
    """A required ladder value; `L3`/`L4` are `NOT_SUPPORTED`, anything else `INVALID_PARAMS`."""
    value = params.get(field)
    if not isinstance(value, str):
        raise invalid(f"{field} 参数缺失或不是字符串")
    if value in {"L3", "L4"}:
        raise unsupported("第一版不支持 L3 / L4")
    if value not in {member.value for member in Permission}:
        raise invalid(f"{field} 不合法")
    return value


def ensure_approval_mode(params: Mapping[str, object], field: str = "approvalMode") -> str | None:
    """An optional `never|auto|ask` value (D01's `bots.approval_mode` CHECK)."""
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or value not in APPROVAL_MODES:
        raise invalid(f"{field} 必须是 never、auto 或 ask")
    return value


def frame_output(text: str) -> tuple[str, bool]:
    """One tool output as a frame carries it, plus "is this the **whole** output?" (D04b D2).

    Two layers can cut a tool result: the run's `max_tool_output_bytes` (`runtime/loop.py` marks its
    cut with the same marker) and this frame cap. `truncated` therefore reports **either** cut — the
    marker is the observable evidence — so a client never presents a shortened tool result as
    complete (doc 18 §5).
    """
    capped, cut = bounded_bytes(text, TOOL_OUTPUT_FRAME_MAX_BYTES)
    return capped, cut or capped.endswith(TRUNCATION_MARKER)


def bounded_view_text(text: str) -> tuple[str, bool]:
    """Cut a `repo.file` text so **both** caps hold: raw bytes and JSON-escaped bytes (D07 D1).

    The raw cap is :data:`FILE_MAX_BYTES`; the escaped cap is
    :data:`FILE_TEXT_ESCAPED_MAX_BYTES`. The second one exists because a text file may be full of
    control characters: `\x01` is legal UTF-8 and not binary by any reasonable reading, yet JSON
    writes it as `\u0001` — six bytes for one. Measuring only the raw size would let such a file
    build a response larger than the 1 MiB frame envelope, which the client library rejects by
    closing the connection (a protocol failure for data that is perfectly readable).

    Returns `(text, truncated)`; the cut is on a code-point boundary. No marker is appended: the
    payload carries `truncated` (the same convention as `repo.readme`).
    """
    encoded = text.encode("utf-8")
    truncated = False
    if len(encoded) > FILE_MAX_BYTES:
        text = encoded[:FILE_MAX_BYTES].decode("utf-8", "ignore")
        truncated = True
    if _escaped_size(text) <= FILE_TEXT_ESCAPED_MAX_BYTES:
        return text, truncated
    # Walk code points, adding each one's escaped width, until the escaped budget is spent.
    costs: dict[str, int] = {}
    kept: list[str] = []
    used = 0
    for character in text:
        cost = costs.get(character)
        if cost is None:
            cost = len(json_escaped_char(character))
            costs[character] = cost
        if used + cost > FILE_TEXT_ESCAPED_MAX_BYTES:
            return "".join(kept), True
        kept.append(character)
        used += cost
    return text, True


def json_escaped_char(character: str) -> str:
    """The JSON escaping of one character **without** the surrounding quotes (D07 D1).

    `json.dumps` is the canonical implementation, so the measurement and the frame agree by
    construction instead of by two hand-written escape tables drifting apart.
    """
    return json.dumps(character)[1:-1]


def _escaped_size(text: str) -> int:
    """How many bytes `json.dumps(text)` would occupy (quotes excluded)."""
    return len(json.dumps(text)) - 2


def bounded_bytes(text: str, limit: int = TOOL_OUTPUT_MAX_BYTES) -> tuple[str, bool]:
    """UTF-8-safe truncation for event payloads: `(text, truncated)`.

    Cut on a character boundary (a split multi-byte scalar would make the JSON invalid), and append
    :data:`TRUNCATION_MARKER` when cut. The marker makes truncation observable to the client instead
    of silently shortening a tool result (doc 18 §5's "tool output ≤ 1 MiB per call").
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    marker = TRUNCATION_MARKER.encode("utf-8")
    if limit <= len(marker):  # the caller's limit cannot even hold the marker
        return encoded[:limit].decode("utf-8", "ignore"), True
    head = encoded[: limit - len(marker)]
    return head.decode("utf-8", "ignore") + TRUNCATION_MARKER, True


# ---------------------------------------------------------------------------
# Payload builders for pure domain entities
# ---------------------------------------------------------------------------

#: The v10 Bot payload's field list, in order. Tests assert the exact set ("no more, no fewer").
#: D09 appends `role` as the **13th** field: payload growth is additive, and the two axes read
#: side by side without renumbering the twelve fields every existing consumer knows.
BOT_PAYLOAD_FIELDS: Final[tuple[str, ...]] = (
    "botId",
    "name",
    "permission",
    "color",
    "avatarSeed",
    "provider",
    "model",
    "approvalMode",
    "folderId",
    "originRepoId",
    "deletedAt",
    "createdAt",
    "role",
)


def bot_payload(identity: BotIdentity) -> dict[str, object]:
    """`BotIdentity` → the v10 frame payload (spec D4: exactly 12 fields, camelCase at the edge)."""
    return {
        "botId": identity.bot_id,
        "name": identity.name,
        "permission": identity.permission,
        "color": identity.color,
        "avatarSeed": identity.avatar_seed,
        "provider": identity.provider,
        "model": identity.model,
        "approvalMode": identity.approval_mode,
        "folderId": identity.folder_id,
        "originRepoId": identity.origin_repo_id,
        "deletedAt": identity.deleted_at,
        "createdAt": identity.created_at,
        "role": identity.role,
    }


#: One `bot.presets` entry, in order. The page renders the dialog from this array; it must not
#: own a copy of the role → permission expansion (D09 D2, same lesson as D08's `protocols`).
BOT_PRESET_FIELDS: Final[tuple[str, ...]] = (
    "role",
    "label",
    "hint",
    "permission",
    "default",
)


def bot_presets_payload() -> dict[str, object]:
    """`bot.presets` result: the server's two role presets, in dialog order.

    One dictionary with a `presets` array (not a bare array) so the frame can grow a sibling
    field later without turning a list into an object at a consumer boundary.
    """
    return {
        "presets": [
            {
                "role": preset.role.value,
                "label": preset.label,
                "hint": preset.hint,
                "permission": preset.permission.value,
                "default": preset.default,
            }
            for preset in BOT_PRESETS
        ]
    }


def optional_bot_role(params: Mapping[str, object], field: str = "role") -> str | None:
    """An optional `manager|worker` value; absent/`null` stays `None`, anything else is invalid.

    There is no `NOT_SUPPORTED` branch: unlike `L3`/`L4`, "manager" and "worker" are the whole
    vocabulary. The caller decides what the default is (`BOT_ROLE_DEFAULT`) so this validator
    never invents policy.
    """
    value = params.get(field)
    if value is None:
        return None
    parsed = bot_role_parse(value)
    if parsed is None:
        raise invalid(f"{field} 必须是 manager 或 worker")
    return parsed.value


#: The D04 repo payload's field list, in order (`repo.get`).
REPO_PAYLOAD_FIELDS: Final[tuple[str, ...]] = (
    "repoId",
    "name",
    "path",
    "originUrl",
    "defaultBranch",
    "remoteKind",
    "remoteOwner",
    "remoteName",
    "remoteId",
    "defaultRemoteBranch",
    "defaultRef",
    "reviewPolicy",
    "protectedPaths",
    "capabilities",
    "addedAt",
    "updatedAt",
)


def _origin_url(url: str | None) -> str | None:
    """The display form of a stored ``origin_url`` (C05): ``None`` stays ``None``."""
    return None if url is None else redact_url(url)


def repo_payload(bound: BoundRepo, capabilities: tuple[str, ...]) -> dict[str, object]:
    """`BoundRepo` → the D04 repo payload (D15). Capabilities come from the adapter/PRP, never a
    hardcoded list: a local repo honestly advertises fewer operations than a GitHub one.

    ``originUrl`` is redacted **here**, at the egress (C05 D2): the stored value is user data read
    from `git config`, and redacting it before the write — or in `gitops.origin_url` — would persist
    a lossy URL and corrupt the binding to fix a display problem. A remote URL can carry a
    `user:password@` userinfo that no shape matcher sees, so the payload the page renders drops it.
    """
    return {
        "repoId": bound.repo.repo_id,
        "name": bound.repo.name,
        "path": bound.repo.path,
        "originUrl": _origin_url(bound.repo.origin_url),
        "defaultBranch": bound.repo.default_branch,
        "remoteKind": bound.binding.remote_kind.value,
        "remoteOwner": bound.binding.remote_owner,
        "remoteName": bound.binding.remote_name,
        "remoteId": bound.binding.remote_id,
        "defaultRemoteBranch": bound.binding.default_remote_branch,
        "defaultRef": bound.default_ref,
        "reviewPolicy": bound.review_policy.value,
        "protectedPaths": list(bound.protected_paths),
        "capabilities": list(capabilities),
        "addedAt": bound.repo.added_at,
        "updatedAt": bound.updated_at,
    }


# ---------------------------------------------------------------------------
# Settings (D17): a pure value + validation/merge; the file IO is the handler's store
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Settings:
    """The effective kernel settings; `None` means "not configured", never `""`.

    `theme` (D04b D11) is the one appearance key with a real consumer; `None` is "the user never
    chose", which the settings dialog distinguishes from an explicit `system`.

    U07-S19 adds the four keys the M4 dialog hard-disabled: `density` (rail row height), `locale`
    (date/time convention only), `timezone` (an IANA name) and the two real chat switches. They all
    have a non-`None` default — unlike theme/provider, "never chosen" and "chose the default" are
    the same thing for these, so a sentinel would be a distinction nobody consumes.
    """

    default_provider: str | None = None
    default_model: str | None = None
    default_approval_mode: str = "ask"
    theme: str | None = None
    #: D08 D7: the level selected from a model's `reasoning` mapping. `None` = never selected.
    default_reasoning: str | None = None
    #: U07-S19: the rail row height (`comfortable` / `compact`).
    density: str = DEFAULT_DENSITY
    #: U07-S19: date/time convention only (`zh-CN` / `en`) — the UI language is fixed.
    locale: str = DEFAULT_LOCALE
    #: U07-S19: IANA zone name, validated against the kernel's `zoneinfo` database.
    timezone: str = DEFAULT_TIMEZONE
    #: U07-S19 / U29: the four chat switches that have a consumer (see `CHAT_PREFERENCE_KEYS`).
    chat_enter_to_send: bool = True
    chat_show_tool_activity: bool = True
    #: U29: on = the shipped delta-by-delta rendering; off = one complete message on `done`.
    chat_stream_replies: bool = True
    #: U29: off by default. On only enables click-to-load for https public Markdown images.
    chat_auto_load_images: bool = False
    #: U28: the custom approval rules, already parsed. An empty tuple is also what an invalid
    #: stored value parses to — `approval_rules_error` then says why (never silently "no rules").
    approval_rules: tuple[ApprovalRuleSpec, ...] = ()
    #: U28: derived read-path diagnosis of a malformed `approvalRules` value (`None` = valid).
    #: Never written to `settings.json`: `to_storage()` strips it, `to_payload()` sends it.
    approval_rules_error: str | None = None
    #: U27: the local account's display identity (settings.json only; no remote account).
    local_identity_name: str = DEFAULT_LOCAL_IDENTITY_NAME
    local_identity_color: str = DEFAULT_LOCAL_IDENTITY_COLOR
    #: U27: the global cap on live managed Bot checkouts in the state root (D4, 1–64).
    checkout_limit: int = DEFAULT_CHECKOUT_LIMIT

    def to_payload(self) -> dict[str, object]:
        """camelCase frame payload (`approvalRulesError` is the additive U28 read-only field)."""
        payload: dict[str, object] = {
            "defaultProvider": self.default_provider,
            "defaultModel": self.default_model,
            "defaultApprovalMode": self.default_approval_mode,
            "theme": self.theme,
            "defaultReasoning": self.default_reasoning,
            "density": self.density,
            "locale": self.locale,
            "timezone": self.timezone,
            "chatPreferences": {
                "enterToSend": self.chat_enter_to_send,
                "showToolActivity": self.chat_show_tool_activity,
                "streamReplies": self.chat_stream_replies,
                "autoLoadImages": self.chat_auto_load_images,
            },
            "approvalRules": [rule.to_payload() for rule in self.approval_rules],
            "localIdentity": {
                "name": self.local_identity_name,
                "color": self.local_identity_color,
            },
            "checkoutLimit": self.checkout_limit,
        }
        if self.approval_rules_error is not None:
            payload["approvalRulesError"] = self.approval_rules_error
        return payload

    def to_storage(self) -> dict[str, object]:
        """What `settings.json` keeps: the payload minus the derived `approvalRulesError`."""
        stored = self.to_payload()
        stored.pop("approvalRulesError", None)
        return stored


DEFAULT_SETTINGS: Final = Settings()


def valid_timezone(name: object) -> bool:
    """Is `name` a zone the kernel's own `zoneinfo` database can resolve?

    The closed set for `timezone` is the tz database, not a hand-written list: a list copied into
    this module would drift from the system the kernel actually formats with. `ZoneInfo` is a
    read-only lookup into the platform's tz data (a stdlib concern, not our IO surface — no db, no
    file we own, no process).
    """
    if not isinstance(name, str) or not name or len(name) > TIMEZONE_MAX_CHARS:
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def _chat_preference(raw: Mapping[str, object], key: str) -> bool:
    """Read-path helper: only a real `bool` counts, anything else falls back to the default."""
    value = raw.get(key)
    return value if isinstance(value, bool) else DEFAULT_CHAT_PREFERENCES[key]


def _read_timezone(raw: object) -> str:
    """Read-path helper: a resolvable name survives, anything else degrades to the default."""
    return raw if valid_timezone(raw) and isinstance(raw, str) else DEFAULT_TIMEZONE


def _rule_text_ok(value: object) -> bool:
    """One pattern text: a non-blank string within the cap and without control characters."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= APPROVAL_RULE_PATTERN_MAX_CHARS
        and not any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    )


def _approval_rule_problem(raw: object) -> str | None:
    """Why `raw` is not a valid `approvalRules` entry, or ``None`` when it is one (U28 D1)."""
    if not isinstance(raw, Mapping):
        return "每条规则必须是一个 JSON 对象"
    unknown = set(raw) - _APPROVAL_RULE_KEYS
    if unknown:
        return "规则里有未知的字段（只允许 effect、tool、category、pathGlob、commandPattern）"
    effect = raw.get("effect")
    if not isinstance(effect, str) or effect not in APPROVAL_RULE_EFFECTS:
        return "effect 必须是 allow、deny 或 ask"
    matchers = 0
    tool = raw.get("tool")
    if tool is not None:
        if (
            not isinstance(tool, str)
            or len(tool) > APPROVAL_RULE_TOOL_MAX_CHARS
            or not APPROVAL_RULE_TOOL_RE.fullmatch(tool)
        ):
            return "tool 必须是工具名（字母开头，只含字母、数字、_ . -；最长 80 字符）"
        matchers += 1
    category = raw.get("category")
    if category is not None:
        if not isinstance(category, str) or category not in APPROVAL_RULE_CATEGORIES:
            return "category 必须是 fs、exec 或 git"
        matchers += 1
    path_glob = raw.get("pathGlob")
    if path_glob is not None:
        if not _rule_text_ok(path_glob):
            return "pathGlob 必须是 1–240 个字符的非空字符串，且不含控制字符"
        matchers += 1
    command_pattern = raw.get("commandPattern")
    if command_pattern is not None:
        if not _rule_text_ok(command_pattern):
            return "commandPattern 必须是 1–240 个字符的非空字符串，且不含控制字符"
        try:
            re.compile(command_pattern)
        except re.error:
            return "commandPattern 不是合法的正则表达式"
        matchers += 1
    if matchers == 0:
        return "每条规则至少要有一个匹配器（tool、category、pathGlob、commandPattern）"
    return None


def _approval_rule_spec(raw: Mapping[str, object]) -> ApprovalRuleSpec:
    """Build the value from a mapping :func:`_approval_rule_problem` already accepted."""
    return ApprovalRuleSpec(
        effect=cast(str, raw.get("effect")),
        tool=cast(str | None, raw.get("tool")),
        category=cast(str | None, raw.get("category")),
        path_glob=cast(str | None, raw.get("pathGlob")),
        command_pattern=cast(str | None, raw.get("commandPattern")),
    )


def parse_approval_rules(raw: object) -> tuple[tuple[ApprovalRuleSpec, ...], str | None]:
    """Validate an `approvalRules` value (read path and write path share this one parser).

    Returns ``(rules, None)`` for a valid array or ``((), problem)`` for an invalid one. It is
    **all-or-nothing**: one bad entry invalidates the whole list, so a bad persisted value can
    never be partially applied (U28 D4).
    """
    if not isinstance(raw, (list, tuple)):
        return (), "approvalRules 必须是一个规则数组"
    if len(raw) > APPROVAL_RULES_MAX:
        return (), f"approvalRules 最多 {APPROVAL_RULES_MAX} 条"
    rules: list[ApprovalRuleSpec] = []
    for index, item in enumerate(raw):
        problem = _approval_rule_problem(item)
        if problem is not None:
            return (), f"approvalRules[{index}]：{problem}"
        assert isinstance(item, Mapping)  # proved by _approval_rule_problem
        rules.append(_approval_rule_spec(item))
    return tuple(rules), None


def approval_rules_for_run(settings: Settings) -> tuple[ApprovalRuleSpec, ...]:
    """The custom rules the **next run** must apply (U28 D3/D4).

    Raises :class:`ApprovalRulesInvalidError` when the persisted value was invalid. Silently
    returning ``()`` would turn a broken rule into "no rule", i.e. a policy the user never chose.
    """
    if settings.approval_rules_error is not None:
        raise ApprovalRulesInvalidError(settings.approval_rules_error)
    return settings.approval_rules


def valid_local_identity_name(name: object) -> bool:
    """U27: is this a display name the local-account row may show?

    Non-empty after trimming, at most :data:`LOCAL_IDENTITY_NAME_MAX_CHARS` characters, no leading
    or trailing whitespace (never silently trimmed on the write path) and no Unicode control
    characters (``Cc``: C0, DEL, C1 — newlines and tabs included). Pure; no IO.
    """
    if not isinstance(name, str) or not name or len(name) > LOCAL_IDENTITY_NAME_MAX_CHARS:
        return False
    if name.strip() != name or not name.strip():
        return False
    return not any(unicodedata.category(char) == "Cc" for char in name)


def valid_local_identity_color(color: object) -> bool:
    """U27: is this a six-digit ``#RRGGBB`` hex colour? Format allowlist, both hex cases."""
    return isinstance(color, str) and LOCAL_IDENTITY_COLOR_RE.fullmatch(color) is not None


def valid_checkout_limit(limit: object) -> bool:
    """U27: a real JSON integer in ``CHECKOUT_LIMIT_MIN..CHECKOUT_LIMIT_MAX``.

    ``bool`` is refused explicitly (Python's ``bool`` is an ``int``); floats, strings, ``None``
    and containers are refused too. Never clamps (D3).
    """
    return (
        isinstance(limit, int)
        and not isinstance(limit, bool)
        and CHECKOUT_LIMIT_MIN <= limit <= CHECKOUT_LIMIT_MAX
    )


def _read_checkout_limit(raw: object) -> int:
    """Read-path helper: a valid integer survives, anything else degrades to the default."""
    return raw if valid_checkout_limit(raw) and isinstance(raw, int) else DEFAULT_CHECKOUT_LIMIT


def settings_from_mapping(raw: Mapping[str, object]) -> Settings:
    """Parse a stored settings object **fail-soft**: unknown keys are ignored and every bad value
    degrades to the default. This is the read path of a file a user may have hand-edited; a corrupt
    settings file must never brick the kernel (D17)."""
    provider = raw.get("defaultProvider")
    model = raw.get("defaultModel")
    mode = raw.get("defaultApprovalMode")
    theme = raw.get("theme")
    reasoning = raw.get("defaultReasoning")
    density = raw.get("density")
    locale = raw.get("locale")
    timezone = raw.get("timezone")
    chat = raw.get("chatPreferences")
    chat_map: Mapping[str, object] = chat if isinstance(chat, Mapping) else {}
    if "approvalRules" in raw:
        approval_rules, approval_rules_error = parse_approval_rules(raw.get("approvalRules"))
    else:
        approval_rules, approval_rules_error = (), None
    identity = raw.get("localIdentity")
    identity_map: Mapping[str, object] = identity if isinstance(identity, Mapping) else {}
    identity_name = identity_map.get("name")
    identity_color = identity_map.get("color")
    return Settings(
        default_provider=provider if isinstance(provider, str) and provider.strip() else None,
        default_model=model if isinstance(model, str) and model.strip() else None,
        default_approval_mode=(
            mode
            if isinstance(mode, str) and mode in APPROVAL_MODES
            else DEFAULT_SETTINGS.default_approval_mode
        ),
        theme=theme if isinstance(theme, str) and theme in THEMES else DEFAULT_SETTINGS.theme,
        # Fail-soft (this is a read path): an unknown level degrades to "not selected", exactly like
        # an unknown theme. A hand-edited file must never brick the kernel (D17).
        default_reasoning=(
            reasoning
            if isinstance(reasoning, str) and REASONING_LEVEL_RE.fullmatch(reasoning)
            else DEFAULT_SETTINGS.default_reasoning
        ),
        density=density if isinstance(density, str) and density in DENSITIES else DEFAULT_DENSITY,
        locale=locale if isinstance(locale, str) and locale in LOCALES else DEFAULT_LOCALE,
        timezone=_read_timezone(timezone),
        chat_enter_to_send=_chat_preference(chat_map, "enterToSend"),
        chat_show_tool_activity=_chat_preference(chat_map, "showToolActivity"),
        approval_rules=approval_rules,
        approval_rules_error=approval_rules_error,
        local_identity_name=(
            identity_name
            if valid_local_identity_name(identity_name) and isinstance(identity_name, str)
            else DEFAULT_LOCAL_IDENTITY_NAME
        ),
        local_identity_color=(
            identity_color
            if valid_local_identity_color(identity_color) and isinstance(identity_color, str)
            else DEFAULT_LOCAL_IDENTITY_COLOR
        ),
        checkout_limit=_read_checkout_limit(raw.get("checkoutLimit")),
        chat_stream_replies=_chat_preference(chat_map, "streamReplies"),
        chat_auto_load_images=_chat_preference(chat_map, "autoLoadImages"),
    )


def merge_settings(current: Settings, patch: Mapping[str, object]) -> Settings:
    """Validate a `settings.set` patch and return the merged value.

    Strict on purpose (this is a **write**): a key outside :data:`SETTINGS_KEYS` is a client bug and
    must be reported, not silently dropped; `null` clears a provider/model; an empty string is
    refused (a model id is never `""`).
    """
    unknown = set(patch) - SETTINGS_KEYS
    if unknown:
        raise invalid("settings.set 里有未知的键")
    provider = current.default_provider
    model = current.default_model
    mode = current.default_approval_mode
    theme = current.theme
    reasoning = current.default_reasoning
    density = current.density
    locale = current.locale
    timezone = current.timezone
    enter_to_send = current.chat_enter_to_send
    show_tool_activity = current.chat_show_tool_activity
    approval_rules = current.approval_rules
    approval_rules_error = current.approval_rules_error
    if "approvalRules" in patch:
        parsed_rules, problem = parse_approval_rules(patch["approvalRules"])
        if problem is not None:
            raise invalid(problem)
        approval_rules, approval_rules_error = parsed_rules, None
    elif current.approval_rules_error is not None:
        # A broken persisted rule must not be silently erased by an unrelated settings write; the
        # only way past it is a valid `approvalRules` value (an empty array is valid).
        raise invalid(
            "已保存的审批规则无效，请先修正或传 approvalRules: [] 清空："
            + current.approval_rules_error
        )
    identity_name = current.local_identity_name
    identity_color = current.local_identity_color
    checkout_limit = current.checkout_limit
    stream_replies = current.chat_stream_replies
    auto_load_images = current.chat_auto_load_images
    if "defaultProvider" in patch:
        raw = patch["defaultProvider"]
        if raw is None:
            provider = None
        elif isinstance(raw, str) and raw.strip():
            provider = raw
        else:
            raise invalid("defaultProvider 必须是非空字符串或 null")
    if "defaultModel" in patch:
        raw = patch["defaultModel"]
        if raw is None:
            model = None
        elif isinstance(raw, str) and raw.strip():
            model = raw
        else:
            raise invalid("defaultModel 必须是非空字符串或 null")
    if "defaultApprovalMode" in patch:
        raw = patch["defaultApprovalMode"]
        if not isinstance(raw, str) or raw not in APPROVAL_MODES:
            raise invalid("defaultApprovalMode 必须是 never、auto 或 ask")
        mode = raw
    if "theme" in patch:
        raw = patch["theme"]
        if raw is None:
            theme = None
        elif isinstance(raw, str) and raw in THEMES:
            theme = raw
        else:
            raise invalid("theme 必须是 system、light、dark 或 null")
    if "defaultReasoning" in patch:
        raw = patch["defaultReasoning"]
        if raw is None:
            reasoning = None
        elif isinstance(raw, str) and REASONING_LEVEL_RE.fullmatch(raw):
            reasoning = raw
        else:
            raise invalid("defaultReasoning 必须是档位名（小写开头）或 null")
    if "density" in patch:
        raw = patch["density"]
        if not isinstance(raw, str) or raw not in DENSITIES:
            raise invalid("density 必须是 comfortable 或 compact")
        density = raw
    if "locale" in patch:
        raw = patch["locale"]
        if not isinstance(raw, str) or raw not in LOCALES:
            raise invalid("locale 必须是 zh-CN 或 en")
        locale = raw
    if "timezone" in patch:
        raw = patch["timezone"]
        if not valid_timezone(raw):
            raise invalid("timezone 必须是内核时区库里的 IANA 名称")
        timezone = cast(str, raw)
    if "chatPreferences" in patch:
        raw = patch["chatPreferences"]
        if not isinstance(raw, Mapping):
            raise invalid("chatPreferences 必须是一个对象")
        if set(raw) != set(CHAT_PREFERENCE_KEYS):
            raise invalid(
                "chatPreferences 必须恰好包含 enterToSend、showToolActivity、streamReplies 与"
                " autoLoadImages 四个键"
            )
        if not all(isinstance(raw[key], bool) for key in CHAT_PREFERENCE_KEYS):
            raise invalid("chatPreferences 的每个值都必须是布尔值")
        enter_to_send = cast(bool, raw["enterToSend"])
        show_tool_activity = cast(bool, raw["showToolActivity"])
        stream_replies = cast(bool, raw["streamReplies"])
        auto_load_images = cast(bool, raw["autoLoadImages"])
    if "localIdentity" in patch:
        raw = patch["localIdentity"]
        if not isinstance(raw, Mapping):
            raise invalid("localIdentity 必须是一个对象")
        if set(raw) != set(LOCAL_IDENTITY_KEYS):
            raise invalid("localIdentity 必须恰好包含 name 与 color 两个键")
        raw_name = raw["name"]
        raw_color = raw["color"]
        if not valid_local_identity_name(raw_name):
            raise invalid(
                "localIdentity.name 必须是 1 到 32 个字符的非空名称，不含控制字符且没有首尾空白"
            )
        if not valid_local_identity_color(raw_color):
            raise invalid("localIdentity.color 必须是 #RRGGBB 形式的十六进制颜色")
        identity_name = cast(str, raw_name)
        identity_color = cast(str, raw_color)
    if "checkoutLimit" in patch:
        raw = patch["checkoutLimit"]
        if not valid_checkout_limit(raw):
            raise invalid("checkoutLimit 必须是 1 到 64 之间的整数")
        checkout_limit = cast(int, raw)
    return Settings(
        default_provider=provider,
        default_model=model,
        default_approval_mode=mode,
        theme=theme,
        default_reasoning=reasoning,
        density=density,
        locale=locale,
        timezone=timezone,
        chat_enter_to_send=enter_to_send,
        chat_show_tool_activity=show_tool_activity,
        approval_rules=approval_rules,
        approval_rules_error=approval_rules_error,
        local_identity_name=identity_name,
        local_identity_color=identity_color,
        checkout_limit=checkout_limit,
        chat_stream_replies=stream_replies,
        chat_auto_load_images=auto_load_images,
    )


__all__ = [
    "APPROVAL_DECISIONS",
    "APPROVAL_MODES",
    "APPROVAL_RULES_MAX",
    "APPROVAL_RULE_CATEGORIES",
    "APPROVAL_RULE_EFFECTS",
    "APPROVAL_RULE_PATTERN_MAX_CHARS",
    "APPROVAL_RULE_TOOL_MAX_CHARS",
    "APPROVAL_RULE_TOOL_RE",
    "BOT_PAYLOAD_FIELDS",
    "BOT_PRESET_FIELDS",
    "CHAT_PREFERENCE_KEYS",
    "CHECKOUT_LIMIT_MAX",
    "CHECKOUT_LIMIT_MIN",
    "COMMITS_PAGE_MAX",
    "CURSOR_MAX_CHARS",
    "DEFAULT_CHAT_PREFERENCES",
    "DEFAULT_CHECKOUT_LIMIT",
    "DEFAULT_DENSITY",
    "DEFAULT_LOCALE",
    "DEFAULT_LOCAL_IDENTITY_COLOR",
    "DEFAULT_LOCAL_IDENTITY_NAME",
    "DEFAULT_SETTINGS",
    "DEFAULT_TIMEZONE",
    "DENSITIES",
    "FILE_MAX_BYTES",
    "FILE_PATH_MAX_CHARS",
    "FILE_TEXT_ESCAPED_MAX_BYTES",
    "GROUP_FANOUT_MAX",
    "ID_MAX_CHARS",
    "INVALID_PARAMS",
    "ISSUES_LABELS_MAX",
    "ISSUE_BODY_MAX_BYTES",
    "ISSUE_STATES",
    "LOCALES",
    "LOCAL_IDENTITY_COLOR_RE",
    "LOCAL_IDENTITY_KEYS",
    "LOCAL_IDENTITY_NAME_MAX_CHARS",
    "MENTIONS_MAX",
    "MESSAGE_MAX_CHARS",
    "NOT_SUPPORTED",
    "PAGE_SIZE_DEFAULT",
    "PAGE_SIZE_MAX",
    "PERMISSION_DENIED",
    "README_MAX_BYTES",
    "REMOTE_AUTH",
    "REPO_NOT_BOUND",
    "REPO_PAYLOAD_FIELDS",
    "RUN_ACTIVE",
    "RUN_BUSY",
    "RUN_STATES",
    "RUN_TERMINAL",
    "SETTINGS_KEYS",
    "STATS_FILES_MAX",
    "STATS_LANGUAGES_MAX",
    "STATS_LAST_TOUCH_MAX",
    "STATS_WEEKS_MAX",
    "STATS_WINDOW_COMMITS",
    "TASK_STATES",
    "THEMES",
    "THREAD_KINDS",
    "TIMEZONE_MAX_CHARS",
    "TOOL_OUTPUT_FRAME_MAX_BYTES",
    "TOOL_OUTPUT_MAX_BYTES",
    "TREE_MAX_ENTRIES",
    "TRUNCATION_MARKER",
    "ApprovalRuleSpec",
    "ApprovalRulesInvalidError",
    "ProtocolError",
    "Settings",
    "approval_rules_for_run",
    "bot_payload",
    "bot_presets_payload",
    "bounded_bytes",
    "bounded_view_text",
    "ensure_approval_mode",
    "frame_output",
    "invalid",
    "json_escaped_char",
    "merge_settings",
    "optional_bool",
    "optional_bot_role",
    "optional_id",
    "optional_non_negative_int",
    "optional_text",
    "page_size",
    "parse_approval_rules",
    "repo_payload",
    "require_id",
    "require_issue_state",
    "require_list_of_ids",
    "require_permission",
    "require_protected_paths",
    "require_ref",
    "require_repo_path",
    "require_review_policy",
    "require_task_state",
    "require_text",
    "require_thread_kind",
    "settings_from_mapping",
    "thread_target",
    "unsupported",
    "valid_checkout_limit",
    "valid_local_identity_color",
    "valid_local_identity_name",
    "valid_timezone",
]
