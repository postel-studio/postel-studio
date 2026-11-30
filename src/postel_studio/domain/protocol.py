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

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from postel_studio.domain.models import Permission, ref_name_ok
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

#: Settings vocabulary (D04 spec D17; D04b D11 adds `theme` and nothing else). `defaultApprovalMode`
#: is the same closed set as a Bot's; `theme` is the one **appearance** key that has a real consumer
#: (the settings dialog), while density/language/timezone stay M5-only because no frame owns them.
SETTINGS_KEYS: Final[frozenset[str]] = frozenset(
    {"defaultProvider", "defaultModel", "defaultApprovalMode", "theme"}
)

#: The closed set of `theme` values (D04b D11). `None` is "not configured" — a user who never chose
#: stays distinguishable from a user who chose "follow the OS".
THEMES: Final[frozenset[str]] = frozenset({"system", "light", "dark"})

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
    }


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
    """

    default_provider: str | None = None
    default_model: str | None = None
    default_approval_mode: str = "ask"
    theme: str | None = None

    def to_payload(self) -> dict[str, object]:
        """camelCase frame payload."""
        return {
            "defaultProvider": self.default_provider,
            "defaultModel": self.default_model,
            "defaultApprovalMode": self.default_approval_mode,
            "theme": self.theme,
        }


DEFAULT_SETTINGS: Final = Settings()


def settings_from_mapping(raw: Mapping[str, object]) -> Settings:
    """Parse a stored settings object **fail-soft**: unknown keys are ignored and every bad value
    degrades to the default. This is the read path of a file a user may have hand-edited; a corrupt
    settings file must never brick the kernel (D17)."""
    provider = raw.get("defaultProvider")
    model = raw.get("defaultModel")
    mode = raw.get("defaultApprovalMode")
    theme = raw.get("theme")
    return Settings(
        default_provider=provider if isinstance(provider, str) and provider.strip() else None,
        default_model=model if isinstance(model, str) and model.strip() else None,
        default_approval_mode=(
            mode
            if isinstance(mode, str) and mode in APPROVAL_MODES
            else DEFAULT_SETTINGS.default_approval_mode
        ),
        theme=theme if isinstance(theme, str) and theme in THEMES else DEFAULT_SETTINGS.theme,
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
    return Settings(
        default_provider=provider,
        default_model=model,
        default_approval_mode=mode,
        theme=theme,
    )


__all__ = [
    "APPROVAL_DECISIONS",
    "APPROVAL_MODES",
    "BOT_PAYLOAD_FIELDS",
    "COMMITS_PAGE_MAX",
    "DEFAULT_SETTINGS",
    "ID_MAX_CHARS",
    "INVALID_PARAMS",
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
    "THEMES",
    "THREAD_KINDS",
    "TOOL_OUTPUT_FRAME_MAX_BYTES",
    "TOOL_OUTPUT_MAX_BYTES",
    "TREE_MAX_ENTRIES",
    "TRUNCATION_MARKER",
    "ProtocolError",
    "Settings",
    "bot_payload",
    "bounded_bytes",
    "ensure_approval_mode",
    "frame_output",
    "invalid",
    "merge_settings",
    "optional_bool",
    "optional_id",
    "optional_text",
    "page_size",
    "repo_payload",
    "require_id",
    "require_list_of_ids",
    "require_permission",
    "require_protected_paths",
    "require_ref",
    "require_review_policy",
    "require_text",
    "require_thread_kind",
    "settings_from_mapping",
    "thread_target",
    "unsupported",
]
