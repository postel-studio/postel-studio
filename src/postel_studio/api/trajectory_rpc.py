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
* **U21b adds one attached fact and one frame.** An ``ask`` step carries the decision recorded on
  the ``approvals`` row as a **step-level** ``approval`` object (U21b §4): the answer is not in
  ``events`` at all (``run.approve`` writes the row and publishes ``approval.resolved``), so the
  alternative was to invent a step the kernel never sent — refused. ``trajectory.export`` renders
  the same steps as bounded JSONL **text** (U21b §5): the header, one line per run, one line per
  step, and an explicit ``truncated`` line instead of a silent cut.
* **Errors**: an unknown `runId` / `botId` is `INVALID_PARAMS` (07 §1.2's unknown-id rule), and a
  malformed or foreign cursor is `INVALID_PARAMS` too (never a silently wrong window).
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import time
from collections.abc import Mapping, Sequence
from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.protocol_store import ApprovalRow, EventRow, ProtocolStore, TrajectoryRow
from postel_studio.domain import protocol
from postel_studio.domain.trajectory import decode_run_snapshot
from postel_studio.storage.db import SCHEMA_VERSION

INVALID_PARAMS: Final = frames.INVALID_PARAMS

MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_RUN_NOT_FOUND: Final = "找不到这次运行"
MSG_INVALID_CURSOR: Final = "cursor 参数不合法"
MSG_INVALID_TIME: Final = "from / to 必须是秒数（可以是小数）"
MSG_INVALID_WINDOW: Final = "from 不能晚于 to"

#: Cursor version + namespace. Bound to the query (`botId`) as well, so a cursor from Bot A can
#: never page Bot B's list (that would be a wrong window, the worst kind of silent error).
_CURSOR_HEAD: Final = "u21a/1"

#: U21b §5: the JSONL export. `schema` is the **file format** (this document), `dbSchema` is the
#: store's schema version — an analysis script can tell "the file I know" from "the rows I know".
EXPORT_SCHEMA: Final = "postel.trajectory/1"
#: 5 MiB of UTF-8. The cap is on the text the frame returns, not on a file: the page turns it into
#: a Blob, so the only thing bounded here is one WebSocket answer.
EXPORT_MAX_BYTES: Final = 5 * 1024 * 1024
#: Default `limit` (runs per export). Deliberately smaller than `trajectory.list`'s 50: every run
#: carries its input snapshot, and a 20-run export of real snapshots is already a few hundred KiB.
EXPORT_DEFAULT_RUNS: Final = 20
#: Room kept free so the header (written after the run/step lines, because it counts them) and the
#: `truncated` marker always fit **inside** the cap. A marker that pushes the text over the limit
#: would be a truncation that breaks the rule it announces.
_EXPORT_MARKER_RESERVE: Final = 1024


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


def _timestamp(params: Mapping[str, object], field: str) -> float | None:
    """An optional epoch-seconds bound (U21b §5.2). Absent → `None`; not a finite number → refused.

    Booleans are excluded on purpose: `True` is an `int` in Python, and "from: true" is not a time.
    """
    value = params.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise protocol.invalid(MSG_INVALID_TIME)
    seconds = float(value)
    if not math.isfinite(seconds):
        raise protocol.invalid(MSG_INVALID_TIME)
    return seconds


def _jsonl_line(payload: Mapping[str, object]) -> bytes:
    """One JSONL line: compact UTF-8 JSON + `\\n` (a half line is not JSON — never emitted)."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def _run_line(
    row: TrajectoryRow, snapshot: Mapping[str, object] | None, *, bot_id: str
) -> dict[str, object]:
    """The `run` line of the export (U21b §5.1): the row's facts + that run's input snapshot."""
    return {
        "kind": "run",
        "runId": row.run_id,
        "botId": bot_id,
        "threadId": row.thread_id,
        "threadKind": row.thread_kind,
        "state": row.state,
        "createdAt": row.created_at,
        "startedAt": row.started_at,
        "provider": row.provider,
        "model": row.model,
        "usage": {
            "promptTokens": row.prompt_tokens,
            "completionTokens": row.completion_tokens,
            "cachedTokens": row.cached_tokens,
        },
        "stepCount": row.step_count,
        "input": None if snapshot is None else dict(snapshot),
    }


def _step_line(run_id: str, step: Mapping[str, object]) -> dict[str, object]:
    """The `step` line: `trajectory.get`'s step + the run it belongs to (U21b §5.1).

    `synthetic` stays **absent** for persisted steps (same rule as `get`: the key marks a
    projection, and a persisted row is not one), so an analysis script can tell a kernel event from
    a frame-made one without reading a second field.
    """
    line: dict[str, object] = {
        "kind": "step",
        "runId": run_id,
        "seq": step.get("seq"),
        "at": step.get("at"),
        "type": step.get("type"),
        "payload": step.get("payload"),
    }
    if "synthetic" in step:
        line["synthetic"] = step["synthetic"]
    if "approval" in step:
        line["approval"] = step["approval"]
    return line


def _export_header(
    *,
    bot_id: str,
    bot_name: object,
    since: float | None,
    until: float | None,
    runs: int,
) -> bytes:
    """The single header line (U21b §5.1): global facts only — every run carries its own snapshot.

    `runs` is the number of runs whose `run` line made it into the file, so the header can be
    checked against the body it introduces. It is serialised **last**, after the body was cut,
    because that count is a result of the cut.
    """
    return _jsonl_line(
        {
            "kind": "header",
            "schema": EXPORT_SCHEMA,
            "dbSchema": SCHEMA_VERSION,
            "botId": bot_id,
            "botName": bot_name if isinstance(bot_name, str) else None,
            "from": since,
            "to": until,
            "exportedAt": time.time(),
            "runs": runs,
        }
    )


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
    approvals: Sequence[ApprovalRow] = (),
) -> list[dict[str, object]]:
    """The ordered `steps` of `trajectory.get` (persisted rows + the two synthetic kinds).

    Ordering is deterministic: ``model.request`` first (the input predates the run), then every
    persisted event in `seq` order, each ``turn.done`` immediately followed by its
    ``model.response``. `text.delta` characters are attributed to the turn most recently opened by
    ``turn.started``; a delta outside any turn (a malformed stream) counts toward no turn rather
    than being invented into one.

    An ``ask`` event with an ``approval_id`` gains a **step-level** ``approval`` object (U21b §4):
    the decision recorded on the `approvals` row, or all-``null`` when nothing has answered it
    yet. The `payload` itself is still the event's own JSON — this is a sibling key, not a rewrite.
    """
    steps: list[dict[str, object]] = []
    if snapshot is not None:
        at = started_at if started_at is not None else created_at
        steps.append(_request_step(snapshot, at=at))
    decisions = {row.approval_id: row for row in approvals}
    counts: dict[int, int] = {}
    current: int | None = None
    for event in events:
        step: dict[str, object] = {
            "seq": event.seq,
            "at": event.created_at,
            "type": event.type,
            "payload": event.payload,
        }
        if event.type == "ask":
            approval_id = event.payload.get("approval_id")
            if isinstance(approval_id, str) and approval_id:
                row = decisions.get(approval_id)
                step["approval"] = {
                    "approvalId": approval_id,
                    "decision": None if row is None else row.decision,
                    "decidedAt": None if row is None else row.decided_at,
                    "decidedBy": None if row is None else row.decided_by,
                }
        steps.append(step)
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
            approvals=self._store.approvals_for_run(run_id),
        )
        return {
            "runId": run.run_id,
            "botId": run.bot_id,
            "threadId": run.thread_id,
            "state": run.state,
            "input": snapshot,
            "steps": steps,
        }

    def export(self, params: dict[str, object]) -> dict[str, object]:
        """`trajectory.export {botId, from?, to?, limit?}` → the JSONL **text** (U21b §5).

        The answer is data, not a path: no directory is chosen, no file is written, no permission
        is asked for. The page turns `jsonl` into a Blob; an analysis script feeds it to
        `json.loads` line by line.

        Truncation is accounted, never silent (U21b §5.3): when the 5 MiB cap or `limit` stops the
        export, `truncated` is `true`, `omitted` says how many steps were left out (`runs` is
        `null` while "more exist but were not counted"), and the text itself ends with a
        `{"kind":"truncated", …}` line carrying the same numbers.
        """
        bot_id = protocol.require_id(params, "botId")
        since = _timestamp(params, "from")
        until = _timestamp(params, "to")
        if since is not None and until is not None and since > until:
            raise _fail(INVALID_PARAMS, MSG_INVALID_WINDOW)
        limit = protocol.page_size(params, default=EXPORT_DEFAULT_RUNS)
        bot = self._bots.get(bot_id)
        if bot is None:
            raise _fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        rows, has_more = self._store.list_trajectory_page(
            bot_id, limit=limit, since=since, until=until
        )
        # (run index, is the run's own line, encoded line) — one flat list so the byte budget is
        # spent in file order and a partial run is a prefix, never a hole.
        candidates: list[tuple[int, bool, bytes]] = []
        step_totals: list[int] = []
        for index, row in enumerate(rows):
            raw = self._store.get_run_input(row.run_id)
            snapshot = None if raw is None else decode_run_snapshot(raw)
            steps = build_steps(
                snapshot,
                self._store.list_events_for_run(row.run_id),
                started_at=row.started_at,
                created_at=row.created_at,
                approvals=self._store.approvals_for_run(row.run_id),
            )
            step_totals.append(len(steps))
            candidates.append((index, True, _jsonl_line(_run_line(row, snapshot, bot_id=bot_id))))
            for step in steps:
                candidates.append((index, False, _jsonl_line(_step_line(row.run_id, step))))

        # Greedy prefix under the cap, then shrink until header + prefix + marker fit. The shrink
        # loop is what makes the promise "never over the cap" true instead of approximately true.
        keep = 0
        used = 0
        for _index, _is_run, line in candidates:
            if used + len(line) > EXPORT_MAX_BYTES - _EXPORT_MARKER_RESERVE:
                break
            used += len(line)
            keep += 1
        written = candidates[:keep]
        header = _export_header(
            bot_id=bot_id,
            bot_name=getattr(bot, "name", None),
            since=since,
            until=until,
            runs=len({index for index, _is_run, _line in written}),
        )
        while keep > 0 and len(header) + used > EXPORT_MAX_BYTES - _EXPORT_MARKER_RESERVE:
            keep -= 1
            # Drop the last written line and charge its bytes back; the header may also get shorter
            # (one fewer run counts as one fewer digit), so the probe is rebuilt every round.
            dropped = candidates[keep][2]
            used -= len(dropped)
            written = candidates[:keep]
            header = _export_header(
                bot_id=bot_id,
                bot_name=getattr(bot, "name", None),
                since=since,
                until=until,
                runs=len({index for index, _is_run, _line in written}),
            )
        written = candidates[:keep]
        written_runs = len({index for index, _is_run, _line in written})
        written_steps = sum(1 for _index, is_run, _line in written if not is_run)
        truncated = keep < len(candidates) or has_more
        # Omission accounting (U21b §5.3): count what the fetched rows already told us; `runs` is
        # `null` (not 0) while the store said "there is another page" — an unknown is not a zero.
        omitted_steps = 0
        last_written_run = max((index for index, _is_run, _line in written), default=-1)
        if last_written_run >= 0:
            steps_of_last = sum(
                1 for index, is_run, _line in written if index == last_written_run and not is_run
            )
            omitted_steps += step_totals[last_written_run] - steps_of_last
        else:
            omitted_steps += step_totals[0] if step_totals else 0
        omitted_steps += sum(step_totals[last_written_run + 1 :])
        omitted_runs: int | None = 0 if not has_more else None

        chunks = [header, *(line for _index, _is_run, line in written)]
        if truncated:
            chunks.append(
                _jsonl_line(
                    {
                        "kind": "truncated",
                        "omitted": {"runs": omitted_runs, "steps": omitted_steps},
                        "maxBytes": EXPORT_MAX_BYTES,
                        "runs": written_runs,
                        "steps": written_steps,
                    }
                )
            )
        text = b"".join(chunks)
        return {
            "jsonl": text.decode("utf-8"),
            "runs": written_runs,
            "bytes": len(text),
            "truncated": truncated,
            "omitted": {"runs": omitted_runs, "steps": omitted_steps},
        }


__all__ = ["TrajectoryService", "build_steps"]
