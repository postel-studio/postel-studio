"""D04a state decisions deferred by D03: global Bot ids, write vocabularies, provider mapping.

Three groups live here, and they share one property: they are **pure** (no IO, no SQLite, no
framework), so the contract can be asserted in one line and consumed by both `storage/` and the
D04 RPC without a translation table between layers.

1. **Global Bot identity** (D04a D1/D2). New Bots get `bot_` + uppercase ULID; ids written by the
   v10 migration keep the legacy `{repo_id}/{name}` shape verbatim. `bot_id` stays opaque and is
   never reused — `deleted_at` keeps a tombstoned name occupied. The filesystem token is derived
   from the id only, so a Bot with no origin repo never leaks an empty path segment (D03 Q2).

2. **Write vocabularies** (D04a D6/D7). `review_rounds.state` / `review_decisions.decision` are
   closed sets and `permission` has a frozen M4 create/update set. The validators return the
   **already-registered** 07 §1.3 code (or `None`); they never invent a code and never raise on a
   mere shape question. `StateError` is only for the storage write boundary, which needs to abort a
   transaction with the code attached.

3. **Provider migration** (D04a D4). `provider='acp-legacy'` is a *history* value: new runs resolve
   through :func:`provider_for_new_run` to the configured native provider. A01 consumes this and
   removes ACP as a live path; rewriting the stored value would rewrite history, so it is a
   read-time mapping.

Why a separate module instead of extending `models.py`: these are M4-era decisions layered on the
frozen M3 entities, and the slice needs one page whose "what may be written" list is reviewable in
isolation. `models.py` keeps the entities and the M3 state machines untouched (S10/S13 history).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Final

from postel_studio.domain.models import (
    BOT_ROLE_DEFAULT,
    UNASSIGNABLE_PERMISSIONS,
    Permission,
    bot_role_parse,
    ulid,
)

# ---------------------------------------------------------------------------
# 1 · Global Bot identity
# ---------------------------------------------------------------------------

#: Prefix of a global id. The discriminator against the legacy `{repo_id}/{name}` shape: a legacy
#: id starts with 12 lowercase hex characters, never with `bot_` (the M3 repo-id alphabet is hex).
BOT_ID_PREFIX: Final = "bot_"

#: 26-char Crockford base32 ULID body (doc 14 §2). Uppercase is the canonical form; the marker
#: body G05 emits is exactly this suffix, so the two ids are never re-encoded into each other.
ULID_BODY_LENGTH: Final = 26

#: `bot_` + ULID. Kept as one constant so tests and D04 do not re-add the numbers.
GLOBAL_BOT_ID_LENGTH: Final = len(BOT_ID_PREFIX) + ULID_BODY_LENGTH

# Crockford base32 without I/L/O/U (same alphabet as `models.ulid`), uppercased.
_ULID_BODY_RE: Final = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")

# The legacy M3 composite `{repo_id}/{name}`: 12 lowercase hex + one valid Bot name. Anything else
# that is not a global id is "malformed legacy" and is given a hashed path token instead of being
# spliced into a path.
_LEGACY_ID_RE: Final = re.compile(r"^(?P<repo>[0-9a-f]{12})/(?P<name>[a-z][a-z0-9-]{0,31})$")

# 07 §1.3 codes this module is allowed to answer. A new code here is a contract break, so the
# three are named constants rather than literals scattered over the validators.
INVALID_PARAMS: Final = "INVALID_PARAMS"
ALREADY_EXISTS: Final = "ALREADY_EXISTS"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"


class StateError(ValueError):
    """A write refused by a D04a state rule, carrying a 07 §1.3 code.

    `storage/` raises it so the transaction aborts with the code attached; the D04 frame layer
    translates `code` into its own error envelope and never re-derives it from the message.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def new_bot_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """Mint a global Bot id: `bot_` + uppercase ULID (D04a D1).

    Deterministic injection points (`now_ms` / `randomness`) are the same ones `models.ulid`
    exposes, so tests can assert the exact id without freezing time process-wide.
    """
    return BOT_ID_PREFIX + ulid(now_ms, randomness)


def is_global_bot_id(value: object) -> bool:
    """`bot_` + 26 Crockford chars, exactly. Anything else is not a global id."""
    if not isinstance(value, str) or len(value) != GLOBAL_BOT_ID_LENGTH:
        return False
    return value.startswith(BOT_ID_PREFIX) and _ULID_BODY_RE.fullmatch(value[4:]) is not None


def legacy_bot_id_parts(value: object) -> tuple[str, str] | None:
    """`(repo_id, name)` for a legacy v10 id; `None` for a global or malformed id."""
    if not isinstance(value, str):
        return None
    match = _LEGACY_ID_RE.fullmatch(value)
    if match is None:
        return None
    return match.group("repo"), match.group("name")


def is_legacy_bot_id(value: object) -> bool:
    """True only for the v10-migrated `{12-hex}/{name}` shape (D04a D1)."""
    return legacy_bot_id_parts(value) is not None


def bot_path_token(bot_id: object) -> str:
    """A filesystem-safe, stable directory token derived **only** from the id (D04a D1).

    | input | token |
    |---|---|
    | `bot_<ULID>` | `bot_<ulid lowercased>` (safe on case-insensitive filesystems) |
    | `<12-hex>/<name>` | `<name>` (the caller keeps the legacy `bots/<repo>/<name>` layout) |
    | anything else | `legacy-<sha256(id)[:24]>` — never an empty segment, never a path separator |

    The malformed fallback exists because `Bot.repo_id` is `""` for a Bot whose origin repo was
    deleted (D03 Q2): deriving a path from `repo_id` would create `bots//<name>`, which is not the
    same path as `bots/<name>` on every platform and silently moves the charter.
    """
    if not isinstance(bot_id, str) or not bot_id:
        raise ValueError("bot id 不能为空")
    if is_global_bot_id(bot_id):
        return bot_id.lower()
    parts = legacy_bot_id_parts(bot_id)
    if parts is not None:
        return parts[1]
    digest = hashlib.sha256(bot_id.encode("utf-8", "surrogatepass")).hexdigest()
    return f"legacy-{digest[:24]}"


_MARKER_BODY_RE: Final = _ULID_BODY_RE


def marker_bot_ulid(bot_id: object) -> str | None:
    """The bare ULID G05 puts inside `<postel-b-…>` — `bot_id[4:]`, or `None`.

    `None` means "legacy id": doc 14's marker contract predates the legacy strings, so a legacy
    Bot has no marker id. The caller decides what to render (G05); this module does not invent one.
    """
    if not isinstance(bot_id, str) or not is_global_bot_id(bot_id):
        return None
    body = bot_id[4:]
    return body if _MARKER_BODY_RE.fullmatch(body) is not None else None


@dataclass(frozen=True, slots=True)
class BotIdentity:
    """The v10-shaped identity view of one `bots` row (D04a) — what D04's `bot.get/list` serializes.

    Why not reuse `domain.models.Bot`: that entity is the **frozen M3 shape** (`repo_id` +
    `agent_kind`) that `api/bots.py`, `orchestrator.py` and the memory code keep consuming (D03
    D9). The M4 identity carries the v10 columns (colour/avatar/provider/model/approval mode,
    folder, `origin_repo_id`, `deleted_at`); conflating the two would either break the M3 reads or
    leave half the columns unmapped. D04 maps this dataclass to camelCase at its own boundary.

    `origin_repo_id`/`folder_id`/`avatar_seed`/`deleted_at` are `None` when unset. `provider` is
    the stored value (possibly `'acp-legacy'`): history is preserved, and a **new run** resolves it
    through :func:`provider_for_new_run`.
    """

    bot_id: str
    name: str
    permission: str
    created_at: float
    color: str = "#6A6BF5"
    avatar_seed: str | None = None
    provider: str | None = None
    model: str | None = None
    approval_mode: str = "ask"
    origin_repo_id: str | None = None
    folder_id: str | None = None
    deleted_at: float | None = None
    #: D09 D1: the **second** axis (what the Bot may do to the workbench's entities), orthogonal
    #: to `permission`. Defaulted last so every pre-v12 keyword construction keeps working; the
    #: literal is not written again — `BOT_ROLE_DEFAULT` is the one source.
    role: str = BOT_ROLE_DEFAULT.value

    @property
    def deleted(self) -> bool:
        """Tombstone flag (doc 14 §5): roster excludes it, history lookups include it."""
        return self.deleted_at is not None


# ---------------------------------------------------------------------------
# 2a · Permission write validation (D04a D7)
# ---------------------------------------------------------------------------

#: The frozen M4 **create** set: the prototype's new-Bot dialog (`#nb-perm`) and doc 11 §5's
#: worker-permission vocabulary. `L0` is a recognised ladder value but is not offered at create.
M4_NEW_BOT_PERMISSIONS: Final[frozenset[str]] = frozenset({"L1", "L2", "L2+"})

#: The frozen M4 **update** set: `L0` stays assignable so existing M3 Bots remain editable.
M4_EDITABLE_PERMISSIONS: Final[frozenset[str]] = frozenset({"L0", "L1", "L2", "L2+"})

# The ladder's own values, taken from the enum (one source of truth: `Permission`). Built with an
# explicit tuple so a future enum member cannot silently join a write set.
_PERMISSION_VALUES: Final[frozenset[str]] = frozenset(
    {Permission.L0.value, Permission.L1.value, Permission.L2.value, Permission.L2_PLUS.value}
)


def permission_write_error_code(value: object, *, creating: bool) -> str | None:
    """07 §1.3 code for an un-writable `permission`, or `None` when it is writable.

    | input | create | update |
    |---|---|---|
    | `L1` / `L2` / `L2+` | ok | ok |
    | `L0` | `NOT_SUPPORTED` | ok |
    | `L3` / `L4` | `NOT_SUPPORTED` | `NOT_SUPPORTED` |
    | anything else | `INVALID_PARAMS` | `INVALID_PARAMS` |

    `NOT_SUPPORTED` vs `INVALID_PARAMS` is the existing S8 distinction: "we know this value but do
    not do it" versus "there is no such value". No new code is introduced.
    """
    if not isinstance(value, str):
        return INVALID_PARAMS
    if value in UNASSIGNABLE_PERMISSIONS:
        return NOT_SUPPORTED
    if value in (M4_NEW_BOT_PERMISSIONS if creating else M4_EDITABLE_PERMISSIONS):
        return None
    if value in _PERMISSION_VALUES:  # e.g. L0 at create: recognised, deliberately not offered
        return NOT_SUPPORTED
    return INVALID_PARAMS


def require_permission(value: object, *, creating: bool) -> str:
    """Validated permission as a plain string; raises :class:`StateError` with the code."""
    code = permission_write_error_code(value, creating=creating)
    if code is not None:
        raise StateError(code, "权限级别不可写")
    assert isinstance(value, str)
    return value


# ---------------------------------------------------------------------------
# 2a-ii · Bot role write validation (D09 D2)
# ---------------------------------------------------------------------------

MSG_BOT_ROLE_INVALID: Final = "Bot role 只能是 manager / worker"


def require_bot_role(value: object) -> str:
    """Validated role as a plain string; unknown values are `INVALID_PARAMS`.

    The storage boundary calls this so no write path can persist a role the domain does not know
    — the same reason `BotStore.set_permission` calls `require_permission`. There is no
    `NOT_SUPPORTED` branch: unlike `L3`/`L4`, "manager" and "worker" are the whole vocabulary.
    """
    parsed = bot_role_parse(value)
    if parsed is None:
        raise StateError(INVALID_PARAMS, MSG_BOT_ROLE_INVALID)
    return parsed.value


# ---------------------------------------------------------------------------
# 2b · Review vocabularies (D04a D6)
# ---------------------------------------------------------------------------

#: `review_rounds.state` closed set (18 §3.2 amendment). `open` is the only non-terminal value.
REVIEW_ROUND_STATES: Final[frozenset[str]] = frozenset({"open", "decided", "abandoned"})

#: Terminal round states: no further transition, and (unlike `open`) a decision may be recorded.
REVIEW_ROUND_TERMINAL: Final[frozenset[str]] = frozenset({"decided", "abandoned"})

#: The one transition table (same shape as `TASK_TRANSITIONS`); a missing edge is impossible.
REVIEW_ROUND_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "open": frozenset({"decided", "abandoned"}),
    "decided": frozenset(),
    "abandoned": frozenset(),
}

#: `review_decisions.decision` closed set. Deliberately the **submission target states** of doc 19
#: §3 (`decide(accept) → accepted`, …): recording the outcome in the vocabulary the submission
#: takes means V04 has no translation table and no second source of truth.
REVIEW_DECISIONS: Final[frozenset[str]] = frozenset({"accepted", "changes_requested", "rejected"})


def review_round_state_ok(value: object) -> bool:
    """Pure predicate: is this a `review_rounds.state` value? Fail-closed on unknown states."""
    return isinstance(value, str) and value in REVIEW_ROUND_STATES


def review_decision_ok(value: object) -> bool:
    """Pure predicate: is this a `review_decisions.decision` value? Fail-closed."""
    return isinstance(value, str) and value in REVIEW_DECISIONS


def review_round_transition_ok(current: object, target: object) -> bool:
    """Is `current → target` a legal round transition (unknown states are illegal, fail-closed)."""
    if not isinstance(current, str) or not isinstance(target, str):
        return False
    allowed = REVIEW_ROUND_TRANSITIONS.get(current)
    return allowed is not None and target in allowed


def review_round_state_error_code(value: object) -> str | None:
    """`INVALID_PARAMS` for an illegal round state, `None` when legal (no new code)."""
    return None if review_round_state_ok(value) else INVALID_PARAMS


def review_decision_error_code(value: object) -> str | None:
    """`INVALID_PARAMS` for an illegal decision, `None` when legal (no new code)."""
    return None if review_decision_ok(value) else INVALID_PARAMS


def review_round_consistency_error_code(state: object, decision: object) -> str | None:
    """Cross-column invariant of one `review_rounds` row (18 §3.2 amendment).

    `decided` requires a legal decision (and a `finished_at`; the store writes it); `open` and
    `abandoned` must carry no decision. A DB CHECK cannot see both values across a lifecycle, so
    the write path calls this before it inserts/updates.
    """
    state_code = review_round_state_error_code(state)
    if state_code is not None:
        return state_code
    assert isinstance(state, str)
    if state == "decided":
        return review_decision_error_code(decision)
    return None if decision is None else INVALID_PARAMS


# ---------------------------------------------------------------------------
# 3 · Provider migration for new runs (D04a D4)
# ---------------------------------------------------------------------------

#: The folded M3 ACP channel (18 §2.2). A **history** value after A01: never a live path.
PROVIDER_ACP_LEGACY: Final = "acp-legacy"


def provider_for_new_run(
    stored_provider: object,
    stored_model: object,
    *,
    configured_provider: str,
    configured_model: str | None,
) -> tuple[str, str | None]:
    """Resolve the `(provider, model)` a **new run** uses (D04a D4; A01 consumes this).

    - `None` / `"acp-legacy"` → the configured native provider/model (ACP is not a live path).
    - any other stored provider → kept verbatim (a native provider id is the user's declaration).
    - a non-string stored model is `None` — a model id is never coerced out of an arbitrary type.

    Rows are **not** rewritten: a historical run rendered from the DB must keep saying
    `acp-legacy`. A reader that wants the historical value calls `BotStore` and looks at the row,
    not at this function.
    """
    if not isinstance(configured_provider, str) or not configured_provider.strip():
        raise ValueError("configured provider 不能为空")
    if stored_provider is None or stored_provider == PROVIDER_ACP_LEGACY:
        return configured_provider, configured_model
    model = stored_model if isinstance(stored_model, str) and stored_model else None
    return str(stored_provider), model


__all__ = [
    "ALREADY_EXISTS",
    "BOT_ID_PREFIX",
    "GLOBAL_BOT_ID_LENGTH",
    "INVALID_PARAMS",
    "M4_EDITABLE_PERMISSIONS",
    "M4_NEW_BOT_PERMISSIONS",
    "NOT_SUPPORTED",
    "PROVIDER_ACP_LEGACY",
    "REVIEW_DECISIONS",
    "REVIEW_ROUND_STATES",
    "REVIEW_ROUND_TERMINAL",
    "REVIEW_ROUND_TRANSITIONS",
    "ULID_BODY_LENGTH",
    "BotIdentity",
    "StateError",
    "bot_path_token",
    "is_global_bot_id",
    "is_legacy_bot_id",
    "legacy_bot_id_parts",
    "marker_bot_ulid",
    "new_bot_id",
    "permission_write_error_code",
    "provider_for_new_run",
    "require_permission",
    "review_decision_error_code",
    "review_decision_ok",
    "review_round_consistency_error_code",
    "review_round_state_error_code",
    "review_round_state_ok",
    "review_round_transition_ok",
]
