"""D08（issue #124）：模型提供商的**纯**词汇表与值类型（L0）。

三个组，共用一条理由：它们都要被 storage、api、runner 和页面消费，而每份复制都会漂移。

1. **标识与引用**（D3）。`provider_id` 是用户给的、小写开头的稳定 id；vault 条目名由它**派生**
   （`provider.<id>.api_key`），所以 id 的字符集与长度不是审美问题：它决定这个名字能不能被
   vault 的 64 字符上限接受。这里把两个边界放在一起，测试可以一次断言。
2. **写入口的校验**（D2/D7）。协议闭集、URL 形状、`inputTypes`、`reasoning` 档位映射都在这里
   校验，返回 `INVALID_PARAMS` / `NOT_SUPPORTED`（已登记码），由 api 层翻译成帧错误。storage
   只存字符串，不重复判断。
3. **运行期解析的值类型**（D5）。`ResolvedProvider` 是"一次运行到底打哪个端点、用哪把钥匙、
   带什么推理档位"的答案；`api_key` 是 `repr=False`，因为这是最容易进 traceback 的地方。
   `ProviderUnavailableError` 携带已登记的错误码与一句**不含密钥**的原因。

本模块没有 IO、没有 SQLite、没有网络：`provider_service.py` 负责读库与读 vault。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

# ---------------------------------------------------------------------------
# 1 · Identifiers, protocol vocabulary and the vault reference
# ---------------------------------------------------------------------------

#: 已登记的 07 §1.3 码（本模块只回答这两个；不发明第三个）。
INVALID_PARAMS: Final = "INVALID_PARAMS"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"

#: 运行期解析失败用的码（全部已登记）。
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
ADAPTER_TIMEOUT: Final = "ADAPTER_TIMEOUT"
PROVIDER_AUTH: Final = "PROVIDER_AUTH"

#: The protocols the **runtime can actually speak** (D4). `runner.SUPPORTED_PROVIDERS` imports
#: this set instead of keeping a second copy; the page renders its dropdown from `provider.list`'s
#: `protocols`, so a future adapter changes one place.
PROVIDER_PROTOCOLS: Final[frozenset[str]] = frozenset({"openai_chat"})

#: `provider_id` is lowercase-start and bounded so the derived vault ref stays under 64 chars
#: (`provider.` = 9 + id + `.api_key` = 8; 46 + 17 = 63). It is also the request-level identity, so
#: it must survive being a JSON key and a vault entry name unchanged.
PROVIDER_ID_RE: Final = re.compile(r"^[a-z][a-z0-9._-]{0,46}$")
PROVIDER_ID_MAX_CHARS: Final = 47
VAULT_REF_PREFIX: Final = "provider."
VAULT_REF_SUFFIX: Final = ".api_key"
#: The vault's own limit (security/vault.py `_ENTRY_NAME_RE`); asserted here, not re-derived there.
VAULT_NAME_MAX_CHARS: Final = 64

#: `inputTypes` vocabulary (doc: 文本 / 图片 checkboxes). A chat model must accept text.
INPUT_TYPES: Final[tuple[str, ...]] = ("text", "image")
REQUIRED_INPUT_TYPE: Final = "text"

#: Reasoning level vocabulary: the four defaults plus any lowercase custom level the panel adds.
REASONING_LEVEL_RE: Final = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
REASONING_DEFAULT_LEVELS: Final[tuple[str, ...]] = ("off", "low", "medium", "high")
REASONING_MAX_LEVELS: Final = 16
REASONING_VALUE_MAX_CHARS: Final = 128

#: Settings-level reasoning selection (`settings.defaultReasoning`, D7). `None` = not configured.
SETTINGS_REASONING_KEY: Final = "defaultReasoning"

#: Bound for the numeric capability columns.
CAPABILITY_MAX_TOKENS: Final = 10**12
BASE_URL_MAX_CHARS: Final = 2048
DISPLAY_NAME_MAX_CHARS: Final = 120


class ProviderValidationError(ValueError):
    """A provider write refused by a D08 rule, carrying a registered 07 §1.3 code.

    The api layer catches it and raises the frame envelope with `code`; storage never sees it.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def invalid(message: str) -> ProviderValidationError:
    return ProviderValidationError(INVALID_PARAMS, message)


def unsupported(message: str) -> ProviderValidationError:
    return ProviderValidationError(NOT_SUPPORTED, message)


def vault_ref(provider_id: str) -> str:
    """The vault entry name for a provider's API key (D3). Pure and total for a legal id."""
    validate_provider_id(provider_id)
    ref = f"{VAULT_REF_PREFIX}{provider_id}{VAULT_REF_SUFFIX}"
    # Defensive: the regex above already bounds this, but the vault's limit is a hard constraint.
    if len(ref) > VAULT_NAME_MAX_CHARS:  # pragma: no cover - unreachable for a legal id
        raise invalid("provider id 过长，派生的凭据名超出 vault 上限")
    return ref


def validate_provider_id(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        raise invalid("providerId 必须是非空字符串")
    if not PROVIDER_ID_RE.fullmatch(raw):
        raise invalid(
            "providerId 必须以小写字母开头，只含小写字母、数字、点、下划线或连字符（≤47）"
        )
    return raw


def validate_display_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise invalid("displayName 必须是字符串")
    name = raw.strip()
    if not name:
        raise invalid("displayName 不能为空")
    if len(name) > DISPLAY_NAME_MAX_CHARS:
        raise invalid(f"displayName 不能超过 {DISPLAY_NAME_MAX_CHARS} 个字符")
    return name


def validate_protocol(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        raise invalid("protocol 必须是非空字符串")
    if raw not in PROVIDER_PROTOCOLS:
        raise unsupported(f"内核还不支持协议 {raw!r}（当前只有 {sorted(PROVIDER_PROTOCOLS)}）")
    return raw


def validate_base_url(raw: object) -> str:
    """A base URL the adapter can append `/chat/completions` and `/models` to.

    `user:password@` is refused: it is a credential in a database column and would end up in a
    payload/log, which is exactly the leak D3 forbids. Query/fragment are refused for the same
    "what would `+ /models` even mean" reason.
    """
    if not isinstance(raw, str):
        raise invalid("baseUrl 必须是字符串")
    text = raw.strip().rstrip("/")
    if not text:
        raise invalid("baseUrl 不能为空")
    if len(text) > BASE_URL_MAX_CHARS:
        raise invalid(f"baseUrl 不能超过 {BASE_URL_MAX_CHARS} 个字符")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise invalid("baseUrl 必须是绝对 http(s) URL")
    if parts.username or parts.password:
        raise invalid("baseUrl 不能包含用户名或密码（凭据只进 vault）")
    if parts.query or parts.fragment:
        raise invalid("baseUrl 不能带查询串或片段")
    return text


def normalize_input_types(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        raise invalid("inputTypes 必须是数组")
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in INPUT_TYPES:
            raise invalid(f"inputTypes 只能取 {'/'.join(INPUT_TYPES)}")
        if item not in values:
            values.append(item)
    if not values:
        raise invalid("inputTypes 至少要有 text")
    if REQUIRED_INPUT_TYPE not in values:
        raise invalid("inputTypes 必须包含 text（这个运行时只发送文本）")
    return tuple(values)


def normalize_context_window(raw: object) -> int | None:
    return _normalize_capability(raw, "contextWindow")


def normalize_max_output_tokens(raw: object) -> int | None:
    return _normalize_capability(raw, "maxOutputTokens")


def _normalize_capability(raw: object, field: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise invalid(f"{field} 必须是正整数或 null")
    if raw <= 0 or raw > CAPABILITY_MAX_TOKENS:
        raise invalid(f"{field} 必须在 1..{CAPABILITY_MAX_TOKENS} 之间")
    return raw


def normalize_reasoning(raw: object) -> tuple[tuple[str, str], ...] | None:
    """Validate the 档位 → API 参数值 mapping; `None` keeps the toggle off (D7)."""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        raise invalid("reasoning 必须是 [{level, apiValue}] 数组或 null")
    if not raw:
        raise invalid("reasoning 打开时至少要有一个档位")
    if len(raw) > REASONING_MAX_LEVELS:
        raise invalid(f"reasoning 最多 {REASONING_MAX_LEVELS} 个档位")
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise invalid("reasoning 的每一项必须是 {level, apiValue}")
        level = item.get("level")
        value = item.get("apiValue")
        if not isinstance(level, str) or not REASONING_LEVEL_RE.fullmatch(level):
            raise invalid("reasoning.level 必须是小写开头、只含小写字母/数字/下划线/连字符")
        if level in seen:
            raise invalid(f"reasoning.level {level!r} 重复")
        if not isinstance(value, str) or not value.strip():
            raise invalid("reasoning.apiValue 必须是非空字符串")
        if len(value) > REASONING_VALUE_MAX_CHARS:
            raise invalid(f"reasoning.apiValue 不能超过 {REASONING_VALUE_MAX_CHARS} 个字符")
        seen.add(level)
        pairs.append((level, value))
    return tuple(pairs)


#: The level that means "no reasoning parameter" (`off`), shared by the validator, the resolver and
#: the page so nobody has to remember the spelling.
REASONING_OFF_LEVEL = "off"


def reasoning_value(pairs: tuple[tuple[str, str], ...] | None, level: str | None) -> str | None:
    """The outbound `reasoning_effort` value for a selected level, or `None` (D7, U16).

    No mapping, no selected level, or a level the mapping does not define → no parameter at all.
    Never guesses a neighbour level: sending an unexpected effort changes what the model does.

    **`off` never goes on the wire.** It is the level that means "do not ask for extended
    reasoning", and its stored value in the registry is a *label* (`关闭思考`) meant for the panel,
    not an API value — sending it verbatim is how U11's default mapping would have produced
    `reasoning_effort: "关闭思考"` on a real request. The parameter is omitted instead, which is
    also what OpenAI-compatible servers expect for "off".
    """
    if not pairs or level is None:
        return None
    if level.strip().lower() == REASONING_OFF_LEVEL:
        return None
    for candidate, value in pairs:
        if candidate == level:
            return value.strip() or None
    return None


# ---------------------------------------------------------------------------
# 2 · The run-time resolution value types (D5)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedProvider:
    """What one run actually uses: the recorded provider identity + the adapter's endpoint.

    `provider` is the identity the run row records (a `providers.provider_id` or the legacy
    protocol name); `protocol` is what the wire adapter must speak. They are equal today (one
    adapter); the split exists so a second protocol does not have to rewrite history.
    """

    provider: str
    protocol: str
    base_url: str
    model: str
    api_key: str = field(repr=False)
    reasoning_effort: str | None = None
    source: str = "environment"

    @property
    def available(self) -> bool:
        return bool(self.protocol and self.base_url and self.model and self.api_key)


@dataclass(frozen=True, slots=True)
class ProviderAvailability:
    """The kernel-level answer `doctor` and `agent.list` report (D6)."""

    configured: bool
    state: str  # "provider" | "environment" | "unreadable" | "empty"
    provider: str | None = None
    model: str | None = None
    detail: str = ""


class ProviderUnavailableError(RuntimeError):
    """No run can start: the message names the state without ever naming a secret.

    `code` is a registered 07 §1.3 code (`ADAPTER_UNAVAILABLE` for "nothing usable",
    `PROVIDER_AUTH` for "the vault holds a key we cannot read").
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


__all__ = [
    "ADAPTER_TIMEOUT",
    "ADAPTER_UNAVAILABLE",
    "BASE_URL_MAX_CHARS",
    "CAPABILITY_MAX_TOKENS",
    "INPUT_TYPES",
    "INVALID_PARAMS",
    "NOT_SUPPORTED",
    "PROVIDER_AUTH",
    "PROVIDER_ID_MAX_CHARS",
    "PROVIDER_ID_RE",
    "PROVIDER_PROTOCOLS",
    "REASONING_DEFAULT_LEVELS",
    "REASONING_LEVEL_RE",
    "REASONING_MAX_LEVELS",
    "REQUIRED_INPUT_TYPE",
    "SETTINGS_REASONING_KEY",
    "VAULT_NAME_MAX_CHARS",
    "ProviderAvailability",
    "ProviderUnavailableError",
    "ProviderValidationError",
    "ResolvedProvider",
    "invalid",
    "normalize_context_window",
    "normalize_input_types",
    "normalize_max_output_tokens",
    "normalize_reasoning",
    "reasoning_value",
    "unsupported",
    "validate_base_url",
    "validate_display_name",
    "validate_protocol",
    "validate_provider_id",
    "vault_ref",
]
