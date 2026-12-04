"""U21a · 轨迹快照的**纯**构造与编码（无 IO、无 SQL、无运行时对象）。

一次运行**看到**什么，是这个模块唯一的主题：系统提示词（charter + 静态框）、历史切片、
工具清单与各自的 schema 字节数、解析后的 provider/protocol/model、端点主机、推理档位、
限额、审批策略、工作区与 Bot 身份。它不读文件、不连库、不认识 `RunRequest`——调用方
（`api/native_runs.py::NativeRunFactory.build`）把已解析的值摊成参数传进来，所以：

* **可以在一行断言里验证**（截断规则、脱敏规则、确定性的键序）；
* **不可能顺手存下密钥**：函数签名里没有 `api_key` 这个参数（§2 的"故意不存"由类型强制）。

两条硬规则在这里落地：

1. **端点只留 scheme+host+path**（§1.1）：`base_url_host` 先过 `security.redact.redact_url`
   （掉 userinfo、把凭据参数变 `***`），再用 `urlsplit` 丢掉 query/fragment。兼容端点把
   `?api-version=`、甚至临时 token 放在 query 里是常态，留着就是把一个能力写进证据。
2. **256 KiB 上限，先截 `system_prompt`，并显式标记**（§3）：一个悄悄说自己完整的快照比
   一个承认被截断的快照更糟——分析者会把"模型没看到 charter 后半段"误读成"charter 就这么多"。

序列化是确定的：`ensure_ascii=False, sort_keys=True, separators=(",", ":")`。同一组输入
产生逐字节相同的 JSON，测试因此可以断言 `==`，而不是"大致一样"。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Final
from urllib.parse import urlsplit

from postel_studio.security.redact import REDACTED, redact_url

#: The serialised cap for one snapshot (M5 §7: 256 KiB). UTF-8 bytes of the JSON text.
SNAPSHOT_MAX_BYTES: Final = 256 * 1024

#: What the truncation marker may name. A closed set on purpose: the marker is data a consumer
#: branches on, so an invented token would be a contract change nobody reviewed.
TRUNCATED_SYSTEM_PROMPT: Final = "system_prompt"
TRUNCATED_TOOLS: Final = "tools"

_JSON_SEPARATORS: Final = (",", ":")


def _dumps(snapshot: Mapping[str, object]) -> str:
    """The one serialisation (deterministic key order, no ASCII escaping, no whitespace)."""
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=_JSON_SEPARATORS)


def base_url_host(raw: str) -> str:
    """``scheme://host[:port]/path`` — credentials, query and fragment are dropped.

    ``raw`` is the endpoint a run actually used (``ProviderConfig.base_url``). Non-URL values
    (empty, a bare path, a malformed string) answer ``""``: a "host" that is not a URL is not a
    host, and storing the raw text would reintroduce whatever it contained.

    The redactor runs **first** so a token-shaped userinfo/password never survives to this
    function's own parsing (the same ordering `redact_url` documents), then the URL grammar removes
    the parts a base URL may legitimately carry but a trajectory must not: ``?api-version=…`` is
    fine to know, but ``?token=…`` is not, and telling them apart is a guessing game — so the whole
    query goes.
    """
    if not raw:
        return ""
    cleaned = redact_url(raw.strip())
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    if not parts.scheme or not parts.netloc:
        return ""
    # `redact_url` (called above) is the **one** implementation of the userinfo rule, so an `@`
    # surviving into the authority means the string is malformed: fail closed instead of stripping
    # it a second time (gate: `test_the_userinfo_strip_is_implemented_exactly_once`).
    host = parts.netloc
    if "@" in host or REDACTED in host:
        return ""
    # DNS names are case-insensitive, so the evidence is normalised the same way every time; the
    # path is kept byte-for-byte (some gateways route on it).
    return f"{parts.scheme.lower()}://{host.lower()}{parts.path}"


def build_run_snapshot(
    *,
    system_prompt: str,
    history_count: int,
    history_chars: int,
    tools: Sequence[tuple[str, int]],
    provider: str | None,
    protocol: str,
    model: str,
    base_url: str,
    reasoning_effort: str | None,
    max_turns: int,
    max_tokens: int,
    max_wall_seconds: float,
    max_tool_output_bytes: int,
    approval_mode: str,
    approval_rules: Sequence[Mapping[str, object]],
    workspace_path: str,
    workspace_branch: str,
    workspace_worktree_id: str | None,
    bot_id: str,
    bot_name: str,
    bot_role: str,
    bot_permission: str,
    created_at: float,
) -> dict[str, object]:
    """Build the snapshot dict (§1.1) from already-resolved values. Pure; never raises.

    The parameters are deliberately flat and keyword-only: the caller is the one place that knows
    each value, and a nested "options" bag would let a field go missing without a type error.
    ``tools`` is ``(name, schema_bytes)`` pairs in the registry's stable order — the schema body is
    *not* stored (§2: it lives in code and would go stale inside a historical snapshot).
    """
    return {
        "system_prompt": system_prompt,
        "history": {"count": int(history_count), "chars": int(history_chars)},
        "tools": [
            {"name": str(name), "schema_bytes": int(schema_bytes)} for name, schema_bytes in tools
        ],
        "provider": provider,
        "protocol": protocol,
        "model": model,
        "base_url_host": base_url_host(base_url),
        "reasoning_effort": reasoning_effort,
        "limits": {
            "max_turns": int(max_turns),
            "max_tokens": int(max_tokens),
            "max_wall_seconds": float(max_wall_seconds),
            "max_tool_output_bytes": int(max_tool_output_bytes),
        },
        "approval_policy": {
            "mode": approval_mode,
            "rules": [dict(rule) for rule in approval_rules],
        },
        "workspace": {
            "path": workspace_path,
            "branch": workspace_branch,
            "worktree_id": workspace_worktree_id,
        },
        "bot": {
            "botId": bot_id,
            "name": bot_name,
            "role": bot_role,
            "permission": bot_permission,
        },
        "created_at": float(created_at),
    }


def encode_run_snapshot(
    snapshot: Mapping[str, object], *, max_bytes: int = SNAPSHOT_MAX_BYTES
) -> str:
    """Serialise ``snapshot`` under ``max_bytes`` UTF-8 bytes, truncating honestly (§3).

    Order of cuts (each one marked in ``truncated``):

    1. ``system_prompt`` → the longest prefix that fits (character binary search, so the cut never
       lands inside a scalar value);
    2. ``tools`` → ``[]`` (the residual case; the field names are still there, the list is not);
    3. still over budget → ``ValueError``. Writing a snapshot that claims to be complete but is not
       is worse than failing the bookkeeping call, and the caller can then decide what to do.

    A snapshot that fits is returned **byte-identical** to :func:`_dumps` of the input: no
    ``truncated`` key is added when nothing was cut (§3: "出现即被截").
    """
    if max_bytes < 1024:
        raise ValueError(f"max_bytes must be >= 1024, got {max_bytes}")
    text = _dumps(snapshot)
    if len(text.encode("utf-8")) <= max_bytes:
        return text

    capped: dict[str, object] = dict(snapshot)
    truncated: list[str] = []
    prompt = capped.get("system_prompt")
    prompt_text = prompt if isinstance(prompt, str) else ""
    capped["system_prompt"] = ""
    truncated.append(TRUNCATED_SYSTEM_PROMPT)
    capped["truncated"] = truncated
    if len(_dumps(capped).encode("utf-8")) <= max_bytes:
        # Binary search the longest character prefix that still fits. Monotone: a longer prefix is
        # never smaller in UTF-8 bytes, so the predicate is a step function.
        low, high = 0, len(prompt_text)
        while low < high:
            middle = (low + high + 1) // 2
            capped["system_prompt"] = prompt_text[:middle]
            if len(_dumps(capped).encode("utf-8")) <= max_bytes:
                low = middle
            else:
                high = middle - 1
        capped["system_prompt"] = prompt_text[:low]
    else:
        # The rest of the snapshot alone is over budget. Drop the one remaining unbounded list and
        # say so; the caller's snapshot is still readable, it just has no tool table.
        capped["tools"] = []
        truncated.append(TRUNCATED_TOOLS)
        if len(_dumps(capped).encode("utf-8")) > max_bytes:
            raise ValueError(
                "trajectory snapshot cannot fit in max_bytes even with system_prompt and tools cut"
            )
        capped["system_prompt"] = ""

    encoded = _dumps(capped)
    if len(encoded.encode("utf-8")) > max_bytes:  # pragma: no cover - the loop above guarantees it
        raise ValueError("trajectory snapshot truncation produced an oversized result")
    return encoded


def decode_run_snapshot(snapshot_json: str) -> dict[str, object] | None:
    """Parse a stored snapshot back into a mapping; anything but a JSON object answers ``None``.

    The row is the evidence, so a payload that is not an object is **not** repaired here (no
    synthesis): the frame answers ``input: null`` for "no usable snapshot", exactly like an old run.
    """
    try:
        parsed = json.loads(snapshot_json)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


__all__ = [
    "SNAPSHOT_MAX_BYTES",
    "TRUNCATED_SYSTEM_PROMPT",
    "TRUNCATED_TOOLS",
    "base_url_host",
    "build_run_snapshot",
    "decode_run_snapshot",
    "encode_run_snapshot",
]
