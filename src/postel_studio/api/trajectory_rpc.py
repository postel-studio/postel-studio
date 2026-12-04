"""U21a · `trajectory.list` / `trajectory.get`: what a run **saw** and what it did, as data.

Two read-only frames over the v14 `run_inputs` row plus the persisted `events`:

* ``trajectory.list {botId, limit?, cursor?}`` — one Bot's runs, newest first, keyset-paged;
* ``trajectory.get {runId}`` — one run's snapshot (or ``null`` for pre-v14 runs) and its ordered
  steps.

Design notes (the contract is ``docs/design/issues/U21a-trajectory.md``):

* **Nothing is invented.** A run without a `run_inputs` row answers ``input: null`` and gets **no**
  ``model.request`` step: the frame cannot know what that run was built from, and a synthesised
  guess would be worse than an honest hole. A persisted event is replayed verbatim (`payload` is the
  row's JSON object, not a re-encoding).
* **Two synthesised step kinds** carry facts the page cannot infer from `events` alone:
  ``model.request`` (from the snapshot: provider/model/tool count/history count) and
  ``model.response`` (one per ``turn.done``: completion characters, finish reason, usage). They are
  marked ``synthetic: true`` with ``seq: null`` — they have no row, and pretending otherwise is the
  lie this slice exists to avoid (U21a §4.2).
* **`thinking` is already a step kind**: ``thinking.delta`` rows pass through with ``type`` and
  ``payload.delta`` intact, so U21b renders reasoning without a second frame (U21a §4.2).
* **Errors**: an unknown `runId` / `botId` is `INVALID_PARAMS` (07 §1.2's unknown-id rule), and a
  malformed or foreign cursor is `INVALID_PARAMS` too (never a silently wrong window).
"""

from __future__ import annotations

import base64
import binascii
import math
from collections.abc import Mapping, Sequence
from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.protocol_store import EventRow, ProtocolStore, TrajectoryRow
from postel_studio.domain import protocol
from postel_studio.domain.trajectory import decode_run_snapshot

INVALID_PARAMS: Final = frames.INVALID_PARAMS

MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_RUN_NOT_FOUND: Final = "找不到这次运行"
MSG_INVALID_CURSOR: Final = "cursor 参数不合法"

#: Cursor version + namespace. Bound to the query (`botId`) as well, so a cursor from Bot A can
#: never page Bot B's list (that would be a wrong window, the worst kind of silent error).
_CURSOR_HEAD: Final = "u21a/1"


class _BotLookup(Protocol):
    """The one `BotStore` read this handler needs (structural: a test can pass the real store)."""

    def get(self, bot_id: str) -> object | None: ...


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


def _encode_cursor(bot_id: str, row: TrajectoryRow) -> str:
    """`(created_at, run_id)` of the last row, bound to `botId`, as an opaque base64url token."""
    raw = f"{_CURSOR_HEAD}|{bot_id}|{row.created_at!r}|{row.run_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str, bot_id: str) -> tuple[float, str] | None:
    """Decode a cursor; anything this codec did not produce for `bot_id` answers ``None``."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    head, separator, rest = raw.partition("|")
    if not separator or head != _CURSOR_HEAD:
        return None
    owner, separator, tail = rest.partition("|")
    if not separator or owner != bot_id:
        return None
    created_text, separator, run_id = tail.partition("|")
    if not separator or not run_id:
        return None
    try:
        created_at = float(created_text)
    except ValueError:
        return None
    if not math.isfinite(created_at):
        return None
    return created_at, run_id


def _run_payload(row: TrajectoryRow) -> dict[str, object]:
    """One `trajectory.list` item. Every field is always present (`null`/`0` carries the state)."""
    return {
        "runId": row.run_id,
        "threadId": row.thread_id,
        "threadKind": row.thread_kind,
        "state": row.state,
        "startedAt": row.started_at,
        "provider": row.provider,
        "model": row.model,
        "promptTokens": row.prompt_tokens,
        "completionTokens": row.completion_tokens,
        "cachedTokens": row.cached_tokens,
        "stepCount": row.step_count,
    }


def _mapping(value: object) -> Mapping[str, object] | None:
    return value if isinstance(value, Mapping) else None


def _integer(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _completion_chars(index: int | None, counts: Mapping[int, int]) -> int:
    return 0 if index is None else counts.get(index, 0)


def _usage_payload(raw: object) -> dict[str, object] | None:
    """`turn.done.usage` in the frame's camelCase; absent usage stays `null`, never zeros."""
    usage = _mapping(raw)
    if usage is None:
        return None
    return {
        "promptTokens": _integer(usage.get("prompt_tokens")),
        "completionTokens": _integer(usage.get("completion_tokens")),
        "cachedTokens": _integer(usage.get("cached_tokens")),
    }


def _request_step(snapshot: Mapping[str, object], *, at: float) -> dict[str, object]:
    """The `model.request` projection of the snapshot (U21a §4.2)."""
    tools = snapshot.get("tools")
    history = _mapping(snapshot.get("history"))
    return {
        "seq": None,
        "at": at,
        "type": "model.request",
        "synthetic": True,
        "payload": {
            "provider": snapshot.get("provider"),
            "model": snapshot.get("model"),
            "toolCount": len(tools) if isinstance(tools, list) else 0,
            "historyCount": 0 if history is None else _integer(history.get("count")) or 0,
        },
    }


def _response_step(
    payload: Mapping[str, object], *, index: int | None, chars: int, at: float
) -> dict[str, object]:
    """The `model.response` step for one `turn.done` row (U21a §4.2)."""
    return {
        "seq": None,
        "at": at,
        "type": "model.response",
        "synthetic": True,
        "payload": {
            "turn": index,
            "completionChars": chars,
            "finishReason": payload.get("finish_reason"),
            "usage": _usage_payload(payload.get("usage")),
        },
    }


def build_steps(
    snapshot: Mapping[str, object] | None,
    events: Sequence[EventRow],
    *,
    started_at: float | None,
    created_at: float,
) -> list[dict[str, object]]:
    """The ordered `steps` of `trajectory.get` (persisted rows + the two synthetic kinds).

    Ordering is deterministic: ``model.request`` first (the input predates the run), then every
    persisted event in `seq` order, each ``turn.done`` immediately followed by its
    ``model.response``. `text.delta` characters are attributed to the turn most recently opened by
    ``turn.started``; a delta outside any turn (a malformed stream) counts toward no turn rather
    than being invented into one.
    """
    steps: list[dict[str, object]] = []
    if snapshot is not None:
        at = started_at if started_at is not None else created_at
        steps.append(_request_step(snapshot, at=at))
    counts: dict[int, int] = {}
    current: int | None = None
    for event in events:
        steps.append(
            {
                "seq": event.seq,
                "at": event.created_at,
                "type": event.type,
                "payload": event.payload,
            }
        )
        if event.type == "turn.started":
            current = _integer(event.payload.get("index"))
            if current is not None:
                counts.setdefault(current, 0)
        elif event.type == "text.delta":
            delta = event.payload.get("delta")
            if current is not None and isinstance(delta, str):
                counts[current] = counts.get(current, 0) + len(delta)
        elif event.type == "turn.done":
            index = _integer(event.payload.get("index"))
            steps.append(
                _response_step(
                    event.payload,
                    index=index,
                    chars=_completion_chars(index, counts),
                    at=event.created_at,
                )
            )
            current = None
    return steps


@guarded
class TrajectoryService:
    """`trajectory.list` / `trajectory.get` over `run_inputs` + `runs` + `events` (U21a)."""

    def __init__(self, store: ProtocolStore, bots: _BotLookup) -> None:
        self._store = store
        self._bots = bots

    def list(self, params: dict[str, object]) -> dict[str, object]:
        """`trajectory.list {botId, limit?, cursor?}` → `{runs, nextCursor}` (newest first)."""
        bot_id = protocol.require_id(params, "botId")
        limit = protocol.page_size(params)
        cursor = protocol.optional_text(params, "cursor", max_chars=protocol.CURSOR_MAX_CHARS)
        # Tombstones included: a deleted Bot's history is still its history (`task.list`'s rule).
        if self._bots.get(bot_id) is None:
            raise _fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        before = None if cursor is None else _decode_cursor(cursor, bot_id)
        if cursor is not None and before is None:
            raise _fail(INVALID_PARAMS, MSG_INVALID_CURSOR)
        rows, has_more = self._store.list_trajectory_page(bot_id, before=before, limit=limit)
        return {
            "runs": [_run_payload(row) for row in rows],
            "nextCursor": _encode_cursor(bot_id, rows[-1]) if has_more and rows else None,
        }

    def get(self, params: dict[str, object]) -> dict[str, object]:
        """`trajectory.get {runId}` → one run's snapshot (or `null`) and its ordered steps."""
        run_id = protocol.require_id(params, "runId")
        run = self._store.get_run(run_id)
        if run is None:
            raise _fail(INVALID_PARAMS, MSG_RUN_NOT_FOUND)
        raw = self._store.get_run_input(run_id)
        snapshot = None if raw is None else decode_run_snapshot(raw)
        steps = build_steps(
            snapshot,
            self._store.list_events_for_run(run_id),
            started_at=run.started_at,
            created_at=run.created_at,
        )
        return {
            "runId": run.run_id,
            "botId": run.bot_id,
            "threadId": run.thread_id,
            "state": run.state,
            "input": snapshot,
            "steps": steps,
        }


__all__ = ["TrajectoryService", "build_steps"]
