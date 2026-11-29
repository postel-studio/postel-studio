"""R06 · deterministic compaction over the stored history (D9/D10).

Everything here is the pure planner: real ``StoredMessage`` history in, a ``CompactionPlan`` out.
The assertions are about *what survives* (system prompt, recent turns, tool results, accounting) and
about the budget being honest — not about wording.
"""

from __future__ import annotations

from typing import Final

from postel_studio.runtime.compaction import (
    SUMMARY_PREFIX,
    ExtractiveSummarizer,
    HeuristicTokenEstimator,
    compact,
    turn_groups,
)
from postel_studio.runtime.loop import TRUNCATION_MARKER
from postel_studio.runtime.store import StoredMessage
from tests.session_util import stored_message

ESTIMATOR: Final = HeuristicTokenEstimator()


def history_with_turns(turns: int, *, body: str = "x" * 200) -> tuple[StoredMessage, ...]:
    """A history of ``turns`` user turns, each with an assistant reply and a tool result."""
    messages: list[StoredMessage] = []
    seq = 1
    for turn in range(turns):
        messages.append(stored_message(seq, "user", f"question {turn}: {body}"))
        seq += 1
        messages.append(
            stored_message(
                seq,
                "assistant",
                f"working {turn}",
                tool_calls=((f"call_{turn}", "fs.read", '{"path":"a"}'),),
            )
        )
        seq += 1
        messages.append(
            stored_message(
                seq,
                "tool",
                f"tool result {turn}: {'y' * 200}",
                name="fs.read",
                tool_call_id=f"call_{turn}",
            )
        )
        seq += 1
    return tuple(messages)


def total_tokens(system_prompt: str, messages: tuple[StoredMessage, ...]) -> int:
    return ESTIMATOR.estimate(system_prompt) + sum(
        ESTIMATOR.estimate_message(message.message) for message in messages
    )


def test_history_that_fits_is_untouched() -> None:
    history = history_with_turns(3)
    plan = compact("system prompt", history, budget_tokens=total_tokens("system prompt", history))
    assert plan.applied is False
    assert plan.fits is True
    assert plan.dropped == ()
    assert plan.retained == history
    assert plan.prompt == tuple(message.message for message in history)
    assert plan.reasons == ("fits",)


def test_compaction_boundary_is_exact() -> None:
    """At the budget: untouched. One token over: compacted. No off-by-one either way."""
    history = history_with_turns(3)
    exact = total_tokens("system prompt", history)
    at_budget = compact("system prompt", history, budget_tokens=exact, recent_turns=1)
    assert at_budget.applied is False
    over = compact("system prompt", history, budget_tokens=exact - 1, recent_turns=1)
    assert over.applied is True
    assert over.fits is True
    assert over.estimated_tokens <= exact - 1


def test_oversized_history_is_compacted_within_budget() -> None:
    """The acceptance test: bounded prompt, summary covering every dropped message, raw kept."""
    history = history_with_turns(6, body="z" * 300)
    recent = history[-6:]  # the last two turns, which must survive
    budget = total_tokens("system prompt", recent) + 300
    plan = compact("system prompt", history, budget_tokens=budget, recent_turns=2)
    assert plan.applied is True
    assert plan.fits is True
    assert plan.estimated_tokens <= budget
    assert plan.summary is not None
    assert plan.summary_message is not None
    assert plan.summary_message.role == "system"
    assert plan.summary_message.content.startswith(SUMMARY_PREFIX)
    # Accounting: every stored message is either retained or dropped exactly once.
    assert sorted(plan.retained_seqs + plan.dropped_seqs) == [message.seq for message in history]
    assert plan.dropped_seqs and plan.retained_seqs
    # The summary records the dropped range/roles and carries real content from the dropped turns.
    assert "compacted" in plan.summary
    assert f"seq 1-{plan.dropped_seqs[-1]}" in plan.summary
    assert "question 0" in plan.summary
    # The prompt starts with the summary, then the retained turns in order.
    assert plan.prompt[0] == plan.summary_message
    assert [message.role for message in plan.prompt[1:]] == [
        message.message.role for message in plan.retained
    ]
    assert plan.prompt[1:] == tuple(message.message for message in plan.retained)
    # The most recent turn survives with its tool result.
    assert any(message.message.role == "tool" for message in plan.retained)
    assert all(message.seq > plan.dropped_seqs[-1] for message in plan.retained)


def test_compaction_is_deterministic() -> None:
    history = history_with_turns(5)
    budget = total_tokens("system prompt", history) // 2
    first = compact("system prompt", history, budget_tokens=budget, recent_turns=2)
    second = compact("system prompt", history, budget_tokens=budget, recent_turns=2)
    assert first == second


def test_huge_tool_output_is_truncated_before_any_message_is_dropped() -> None:
    """Tool outputs shrink first (doc 16 §6); no message is dropped for a too-long tool result."""
    big = "B" * 20_000
    history = (
        stored_message(1, "user", "read the big file"),
        stored_message(2, "assistant", "", tool_calls=(("call_1", "fs.read", "{}"),)),
        stored_message(3, "tool", big, name="fs.read", tool_call_id="call_1"),
    )
    full = total_tokens("system", history)
    plan = compact("system", history, budget_tokens=full // 4, recent_turns=1)
    assert plan.dropped == ()
    assert plan.applied is True
    assert plan.fits is True
    assert plan.tool_truncations == 1
    tool_message = plan.prompt[2]
    assert tool_message.content.endswith(TRUNCATION_MARKER)
    assert len(tool_message.content) < len(big)
    # The stored history is untouched — compaction changes the prompt only.
    assert history[2].message.content == big


def test_impossible_floor_is_reported_not_silently_truncated() -> None:
    history = history_with_turns(2, body="z" * 2_000)
    plan = compact("very long system prompt " * 100, history, budget_tokens=10, recent_turns=1)
    assert plan.fits is False
    assert plan.estimated_tokens > plan.budget_tokens
    # The required content is still there: the last turn is retained, nothing vanished silently.
    assert plan.retained
    assert plan.retained_seqs == tuple(message.seq for message in plan.retained)
    assert sorted(plan.retained_seqs + plan.dropped_seqs) == [message.seq for message in history]
    assert "floor_tool_truncation" in plan.reasons


def test_tool_round_is_never_split_by_compaction() -> None:
    """An assistant `tool_calls` message and its tool result always travel together (D10)."""
    history = history_with_turns(4)
    budget = total_tokens("system prompt", history) // 2
    plan = compact("system prompt", history, budget_tokens=budget, recent_turns=1)
    assert plan.applied is True
    retained_ids = {message.seq for message in plan.retained}
    for assistant in plan.retained:
        if assistant.message.tool_calls:
            for call in assistant.message.tool_calls:
                tool = next(
                    message for message in history if message.message.tool_call_id == call.id
                )
                assert tool.seq in retained_ids
    # And no dropped turn leaves half a pair behind.
    dropped_ids = {message.seq for message in plan.dropped}
    for assistant in plan.dropped:
        if assistant.message.tool_calls:
            for call in assistant.message.tool_calls:
                tool = next(
                    message for message in history if message.message.tool_call_id == call.id
                )
                assert tool.seq in dropped_ids


def test_recent_turns_larger_than_history_retains_everything() -> None:
    history = history_with_turns(2)
    plan = compact(
        "system", history, budget_tokens=total_tokens("system", history), recent_turns=99
    )
    assert plan.retained == history
    assert plan.dropped == ()
    assert plan.applied is False


def test_system_history_messages_are_always_retained() -> None:
    history = (
        stored_message(1, "system", "the first instruction must survive"),
        *history_with_turns(4)[:12],
    )
    budget = total_tokens("system", history) // 3
    plan = compact("system", history, budget_tokens=budget, recent_turns=1)
    assert plan.applied is True
    assert plan.retained[0].seq == 1
    assert plan.prompt[1].content == "the first instruction must survive"


def test_summary_is_bounded_for_a_large_dropped_history() -> None:
    history = history_with_turns(40)
    summarizer = ExtractiveSummarizer(max_chars=500, max_lines=5)
    plan = compact(
        "system",
        history,
        budget_tokens=total_tokens("system", history) // 5,
        recent_turns=1,
        summarizer=summarizer,
    )
    assert plan.summary is not None
    assert len(plan.summary) <= 500
    # Even when the per-message lines are capped, the header still accounts for every dropped one.
    assert f"compacted {plan.dropped_count} messages" in plan.summary


def test_turns_split_only_at_user_messages() -> None:
    history = history_with_turns(2)
    groups = turn_groups(history)
    assert len(groups) == 2
    assert all(group[0].message.role == "user" for group in groups)
