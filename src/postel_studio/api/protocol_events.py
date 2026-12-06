"""D04b: one persisted `events` row → what `thread.events` returns, plus its live-frame projection.

Why this module exists instead of a few lines in `protocol_rpc.py`:

* **The projection is a contract.** A client that replays a thread must be able to render the same
  tool card / approval card / run state it saw live. That only holds if the replay entry carries the
  *same* `(topic, payload)` the subscriber received. One function decides that mapping, so the read
  path cannot drift from `RunsService._drive`'s publish sites; the contract tests assert equality
  between the two for a real run (`test_thread_events_replays_tool_cards_from_a_real_run`).
* **Persisted ≠ published, deliberately.** `events` holds every runtime event (doc 16 §2's union:
  `turn.started`, `thinking.delta`, `usage`, `checkpoint`, …), but only seven of them have a live
  topic (07 §4.14.2). The entry always carries the persisted `payload`; `topic`/`frame` are `null`
  for the rest. That is the honest answer: the event happened, no subscriber was told about it.
* **No synthesis.** Nothing here invents a field that is not in the row: the frame's values are read
  from the persisted payload. Two event types are deliberately **not** projected even though they
  do have a live topic — `text.delta` / `text.done` → `thread.message.*`. Their live payload carries
  the assistant `messageId`, which the runtime event does not contain (the executor mints it), so a
  replay could only guess it. The persisted `text.done` payload still carries the full text, and the
  message itself is read from `thread.messages`/`thread.read`; a fabricated id would be worse than
  the gap. Reverse injection D04b #1 pins the "no synthesis" rule.

Layer: L3 handler helper, same discipline as `api/protocol_payload.py` — no IO, no store import
beyond the row dataclass, no framework. It may import `domain.protocol` (caps) and the row type.
"""

from __future__ import annotations

from typing import Final

from postel_studio.api.protocol_store import EventRow
from postel_studio.domain import protocol

#: The terminal runtime events and the run state each one means (07 §4.14.2's `run.updated`).
_TERMINAL_STATES: Final[dict[str, str]] = {
    "run.done": "done",
    "run.cancelled": "cancelled",
    "run.error": "failed",
}

#: Event type → the live topic a subscriber saw (only the 1:1 mapped ones; see the docstring).
_TOPICS: Final[dict[str, str]] = {
    "run.started": "run.started",
    "tool.started": "agent.tool.started",
    "tool.updated": "agent.tool.updated",
    "tool.done": "agent.tool.done",
    "ask": "approval.requested",
    "run.done": "run.updated",
    "run.cancelled": "run.updated",
    "run.error": "run.updated",
}


def _text(value: object, default: str = "") -> str:
    """A payload value as text; `None`/non-strings degrade to `default` (never `"None"`)."""
    return value if isinstance(value, str) else default


def _optional_text(value: object) -> str | None:
    """A payload value that is genuinely nullable (U05-S20): absent/non-string → `None`.

    Not `""`: the approval card's entry is null-or-id, and an empty string would be a third state
    the wire never intends (U05s20 §1).
    """
    return value if isinstance(value, str) and value else None


def _capped(output: str) -> tuple[str, bool]:
    """The frame's `output` and its truncation flag — the same function the live path uses."""
    return protocol.frame_output(output)


def live_topic(event_type: str) -> str | None:
    """The topic a live subscriber saw for this event type, or `None` when none exists."""
    return _TOPICS.get(event_type)


def live_frame(row: EventRow) -> dict[str, object] | None:
    """The frame payload a subscriber received for this stored event, or `None`.

    Every field is read back from the persisted payload; the two values the executor computed at
    publish time (`state`, `outputTruncated`) are re-derived from it, not remembered, so a replay
    cannot disagree with the row.
    """
    payload = row.payload
    event_type = _TOPICS.get(row.type)
    if event_type is None:
        return None
    thread_id = _text(payload.get("thread_id"))
    run_id = _text(payload.get("run_id")) or (row.run_id or "")
    if row.type == "run.started":
        return {
            "runId": run_id,
            "threadId": thread_id,
            "botId": _text(payload.get("bot_id")),
            "state": "running",
            "provider": _text(payload.get("provider")),
            "model": _text(payload.get("model")),
            "createdAt": row.created_at,
        }
    if row.type in {"tool.started", "tool.updated", "tool.done"}:
        frame: dict[str, object] = {
            "threadId": thread_id,
            "runId": run_id,
            "callId": _text(payload.get("call_id")),
            "name": _text(payload.get("name")),
            "state": _text(payload.get("state"), "running"),
        }
        if row.type == "tool.started":
            tool_input = payload.get("input")
            frame["input"] = tool_input if isinstance(tool_input, dict) else {}
        if row.type in {"tool.updated", "tool.done"}:
            output, truncated = _capped(_text(payload.get("output")))
            frame["output"] = output
            frame["outputTruncated"] = truncated
        if row.type == "tool.done":
            result = payload.get("result")
            frame["result"] = result if isinstance(result, dict) else None
        return frame
    if row.type == "ask":
        return {
            "threadId": thread_id,
            "runId": run_id,
            "approvalId": _text(payload.get("approval_id")),
            "callId": _text(payload.get("call_id")),
            "question": _text(payload.get("question")),
            "tool": _text(payload.get("tool")),
            "risk": _text(payload.get("risk"), "low"),
            # U05-S20: read back from the row, so a replayed card keeps its submission entry.
            # Rows written before this slice have no such keys → `None` → the card shows no entry
            # (never a guessed id, U05s20 §5 #4).
            "repoId": _optional_text(payload.get("repo_id")),
            "submissionId": _optional_text(payload.get("submission_id")),
        }
    # The three terminals: one `run.updated`, exactly like the executor publishes.
    frame = {
        "runId": run_id,
        "threadId": thread_id,
        "state": _TERMINAL_STATES[row.type],
    }
    if row.type == "run.error":
        frame["errorCode"] = _text(payload.get("code"), "INTERNAL")
    return frame


def event_entry(row: EventRow) -> dict[str, object]:
    """One `thread.events` entry: the persisted row plus the live-frame projection (D1)."""
    topic = live_topic(row.type)
    return {
        "seq": row.seq,
        "type": row.type,
        "runId": row.run_id,
        "topic": topic,
        "payload": row.payload,
        "frame": live_frame(row),
        "createdAt": row.created_at,
    }


__all__ = ["event_entry", "live_frame", "live_topic"]
