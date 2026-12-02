"""U16 · two defects dogfooding found with a real model, both of which "worked" on the surface.

1. A run that succeeded recorded `provider`/`model` as NULL: the contract (D08 D5) says the row
   carries the level that won, but the write happened at `insert_run` time from the Bot's
   (usually empty) columns, while the resolution happened later in `NativeRunFactory.build`.
2. U11's default reasoning mapping is `off → 关闭思考`, and D08 D7 sends a selected level's value
   **verbatim** — so choosing "off" would put the Chinese label on the wire as
   `reasoning_effort: "关闭思考"`. `off` means "do not ask for extended reasoning": omit it.
"""

from __future__ import annotations

from typing import Any

from postel_studio.domain.providers import REASONING_OFF_LEVEL, reasoning_value

# ---------------------------------------------------------------------------
# 1 · `off` never reaches the wire
# ---------------------------------------------------------------------------


def test_off_omits_the_parameter_even_though_the_mapping_has_a_label() -> None:
    """The stored value is a *label* for the panel; the wire must not carry it."""
    pairs = (("off", "关闭思考"), ("low", "low"), ("medium", "medium"), ("high", "high"))
    assert reasoning_value(pairs, "off") is None


def test_off_is_case_and_space_insensitive() -> None:
    """A hand-edited registry should not be able to sneak the label back onto the wire."""
    pairs = (("off", "关闭思考"),)
    for spelling in ("OFF", " Off ", "off"):
        assert reasoning_value(pairs, spelling) is None


def test_other_levels_still_send_their_value_verbatim() -> None:
    pairs = (("off", "关闭思考"), ("medium", "medium"), ("custom", "balanced"))
    assert reasoning_value(pairs, "medium") == "medium"
    assert reasoning_value(pairs, "custom") == "balanced"


def test_an_unmapped_level_still_sends_nothing() -> None:
    pairs = (("low", "low"),)
    assert reasoning_value(pairs, "high") is None


def test_the_off_constant_is_the_spelling_the_page_and_resolver_share() -> None:
    assert REASONING_OFF_LEVEL == "off"


# ---------------------------------------------------------------------------
# 2 · the resolved model lands on the run row
# ---------------------------------------------------------------------------


class _Store:
    """Stands in for `ProtocolStore.set_run_model`; records what the factory wrote."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, str, str]] = []

    def __call__(self, run_id: str, provider: str, model: str) -> None:
        self.writes.append((run_id, provider, model))


def _factory(store: _Store | None, resolved: Any) -> Any:
    from postel_studio.api.native_runs import NativeRunFactory

    class _Resolver:
        def resolve(self, provider: object, model: object) -> Any:
            return resolved

    return NativeRunFactory(resolver=_Resolver(), record_model=store)  # type: ignore[arg-type]


def test_a_resolved_run_records_the_provider_and_model_it_actually_used() -> None:
    """The write happens at build time, which is the only place that knows the answer."""
    from postel_studio.domain.providers import ResolvedProvider

    store = _Store()
    resolved = ResolvedProvider(
        provider="deepseek",
        protocol="openai_chat",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-flash",
        api_key="sk-test",
        reasoning_effort="medium",
        source="default",
    )
    factory = _factory(store, resolved)
    spec = _spec("run_x")
    factory.build(spec)
    assert store.writes == [("run_x", "deepseek", "deepseek-flash")], (
        "the run row must name the provider id that won (not the protocol) and the model"
    )


def test_recording_is_optional_so_embedded_use_needs_no_store() -> None:
    from postel_studio.domain.providers import ResolvedProvider

    resolved = ResolvedProvider(
        provider="deepseek",
        protocol="openai_chat",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-flash",
        api_key="sk-test",
        reasoning_effort=None,
        source="default",
    )
    _factory(None, resolved).build(_spec("run_y"))  # must not raise


def test_the_recording_survives_on_the_real_store(state_home: Any) -> None:
    """The seam's other half: the store method writes the columns and ignores unknown ids."""
    from postel_studio.api.protocol_store import ProtocolStore
    from postel_studio.storage.db import BotStore

    store = ProtocolStore(state_home / "state.db")
    bot = BotStore().create(name="u16-builder", permission="L2")
    thread = store.create_thread(kind="bot", title=None, bot_id=bot.bot_id)
    run = store.insert_run(
        thread_id=thread.thread_id, bot_id=bot.bot_id, origin="human", provider=None, model=None
    )
    assert run.provider is None and run.model is None

    store.set_run_model(run.run_id, "deepseek", "deepseek-flash")
    refreshed = store.get_run(run.run_id)
    assert refreshed is not None
    assert refreshed.provider == "deepseek"
    assert refreshed.model == "deepseek-flash"

    store.set_run_model("run_does_not_exist", "x", "y")  # a no-op, never an exception


def _spec(run_id: str) -> Any:
    """A minimal but real `RunSpec` — only the fields the factory reads before the provider call."""
    from postel_studio.api.runs import RunSpec

    return RunSpec(
        run_id=run_id,
        thread_id="t1",
        bot_id="b1",
        bot_name="builder",
        permission="L2",
        approval_mode="auto",
        provider="",
        model="",
        system_prompt="",
        history=(),
        workspace_path="/tmp",
        workspace_branch="",
    )


# ---------------------------------------------------------------------------
# 3 · a run cannot survive the kernel that was executing it
# ---------------------------------------------------------------------------


def test_a_restart_interrupts_orphan_runs_and_frees_the_thread(state_home: Any) -> None:
    """F-10: after a restart nothing can advance a queued/running/waiting_approval row.

    Left active it keeps the thread's `RUN_BUSY` pre-check busy forever — the user cannot start a
    new turn in that thread, and a stale 待批 card's buttons do nothing.
    """
    from postel_studio.api.protocol_store import ProtocolStore
    from postel_studio.storage.db import BotStore

    store = ProtocolStore(state_home / "state.db")
    bot = BotStore().create(name="u16-orphan", permission="L2")
    thread = store.create_thread(kind="bot", title=None, bot_id=bot.bot_id)
    run = store.insert_run(
        thread_id=thread.thread_id, bot_id=bot.bot_id, origin="human", provider=None, model=None
    )

    orphans = store.interrupt_orphan_runs()
    assert [run_id for run_id, _ in orphans] == [run.run_id]

    refreshed = store.get_run(run.run_id)
    assert refreshed is not None and refreshed.state == "interrupted"

    events = store.list_events(thread.thread_id)
    errors = [e for e in events if e.type == "run.error"]
    assert len(errors) == 1, "the thread must say what happened, not show a card that lies"
    assert "中断" in str(errors[0].payload.get("message", ""))

    # idempotent: a second boot finds nothing to do
    assert store.interrupt_orphan_runs() == []
