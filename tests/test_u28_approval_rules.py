"""U28 · custom approval rules: settings-backed rules the next run obeys.

The slice adds one settings key (`approvalRules`), one validator, one composition rule in
`runner.policy_for`, and an add/delete editor in the 审批 pane. These tests exercise the real
objects: the real `SettingsStore` over a temp `settings.json`, the real `merge_settings` /
`settings_from_mapping`, the real `RuleApprovalGate` + `ToolRegistry` + `LoopRuntime` over a real
temp worktree, and the real kernel WebSocket frames for `settings.set` / `settings.get`. The only
in-test double is the R02 scripted provider (already a real implementation, not a mock).

Spec: `docs/design/issues/U28-custom-approval-rules.md`.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import websockets

from postel_studio.api.native_runs import NativeRunFactory
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.api.runs import DEFAULT_LIMITS, RunSpec
from postel_studio.domain import protocol
from postel_studio.domain.protocol import (
    ApprovalRulesInvalidError,
    ApprovalRuleSpec,
    Settings,
    approval_rules_for_run,
    merge_settings,
    settings_from_mapping,
)
from postel_studio.domain.repos import DEFAULT_PROTECTED_PATHS
from postel_studio.domain.submissions import protected_paths_touched
from postel_studio.runner import (
    MSG_APPROVAL_RULES_INVALID,
    NativeSessionFactory,
    ProviderConfig,
    RunAudit,
    policy_for,
)
from postel_studio.runtime.approvals import RuleApprovalGate
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    RunRequest,
    ToolDescriptor,
)
from postel_studio.runtime.events import AgentRuntimeEvent, ToolDoneEvent
from postel_studio.runtime.fake import canonical_script, tool_call_script
from postel_studio.runtime.tools import approval_path_resolver
from tests.d04_util import make_bot, make_thread, new_env
from tests.gateway_util import decode_frame, frame_error_code, frame_result
from tests.runtime_tools_util import ScriptedProvider, git_worktree

# ---------------------------------------------------------------------------
# Helpers: descriptors / calls for the pure gate evaluation
# ---------------------------------------------------------------------------


def _descriptor(name: str, category: str, risk: str) -> ToolDescriptor:
    return ToolDescriptor(
        name=name,
        description="",
        input_schema={},
        category=category,
        risk=risk,  # type: ignore[arg-type]
        idempotent=True,
        timeout_ms=1000,
        max_output_bytes=1024,
        source="native",
    )


FS_READ = _descriptor("fs.read", "fs", "low")
FS_WRITE = _descriptor("fs.write", "fs", "medium")
EXEC_RUN = _descriptor("exec.run", "exec", "high")
GIT_DIFF = _descriptor("git.diff", "git", "low")


@dataclass(frozen=True, slots=True, kw_only=True)
class _Call:
    """The structural `ToolCallView` the gate consumes."""

    call_id: str
    name: str
    input: dict[str, Any]
    tool: ToolDescriptor | None


def _call(descriptor: ToolDescriptor, **arguments: Any) -> _Call:
    return _Call(call_id="call-1", name=descriptor.name, input=dict(arguments), tool=descriptor)


def _rule(effect: str, **matchers: str) -> dict[str, object]:
    return {"effect": effect, **matchers}


def _specs(*raw: dict[str, object]) -> tuple[ApprovalRuleSpec, ...]:
    parsed, problem = protocol.parse_approval_rules(list(raw))
    assert problem is None, problem
    return parsed


# ---------------------------------------------------------------------------
# A1 / A2 · settings key, schema, strict write, readable errors
# ---------------------------------------------------------------------------


def test_settings_approval_rules_round_trip_and_strict_writes() -> None:
    """**U28-A1**：一个合法规则经 `merge_settings` 进 payload/落盘形状，读回来还是同一条。"""
    assert "approvalRules" in protocol.SETTINGS_KEYS
    defaults = Settings()
    assert defaults.to_payload()["approvalRules"] == []
    assert "approvalRulesError" not in defaults.to_payload()
    assert settings_from_mapping({}).approval_rules == ()

    spec = ApprovalRuleSpec(
        effect="allow", tool="fs.write", path_glob="docs/**", command_pattern="^git status"
    )
    merged = merge_settings(Settings(), {"approvalRules": [spec.to_payload()]})
    assert merged.approval_rules == (spec,)
    assert merged.approval_rules_error is None
    assert merged.to_payload()["approvalRules"] == [
        {
            "effect": "allow",
            "tool": "fs.write",
            "category": None,
            "pathGlob": "docs/**",
            "commandPattern": "^git status",
        }
    ]
    # Read path: the stored payload comes back as the same tuple.
    reparsed = settings_from_mapping(merged.to_payload())
    assert reparsed.approval_rules == (spec,)
    assert approval_rules_for_run(reparsed) == (spec,)
    # `[]` clears the list; a category matcher alone is a valid rule.
    cleared = merge_settings(merged, {"approvalRules": []})
    assert cleared.approval_rules == ()
    only_category = merge_settings(Settings(), {"approvalRules": [_rule("deny", category="exec")]})
    assert only_category.approval_rules[0].category == "exec"
    # The derived error key is never part of what settings.json keeps.
    stored = cleared.to_storage()
    assert "approvalRulesError" not in stored
    assert stored["approvalRules"] == []


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ("not-a-list", "approvalRules 必须是一个规则数组"),
        (None, "approvalRules 必须是一个规则数组"),
        ({"effect": "allow", "tool": "fs.write"}, "approvalRules 必须是一个规则数组"),
        ([{"effect": "maybe", "tool": "fs.write"}], "effect 必须是 allow、deny 或 ask"),
        ([{"tool": "fs.write"}], "effect 必须是 allow、deny 或 ask"),
        ([{"effect": "allow"}], "至少要有一个匹配器"),
        (
            [
                {
                    "effect": "allow",
                    "tool": None,
                    "category": None,
                    "pathGlob": None,
                    "commandPattern": None,
                }
            ],
            "至少要有一个匹配器",
        ),
        ([{"effect": "allow", "tool": "fs.write", "extra": True}], "未知的字段"),
        ([{"effect": "allow", "category": "network"}], "category 必须是 fs、exec 或 git"),
        ([{"effect": "allow", "commandPattern": "("}], "不是合法的正则表达式"),
        ([{"effect": "allow", "pathGlob": ""}], "pathGlob 必须是"),
        ([{"effect": "allow", "pathGlob": "   "}], "pathGlob 必须是"),
        ([{"effect": "allow", "commandPattern": "x" * 241}], "commandPattern 必须是"),
        ([{"effect": "allow", "tool": "fs write"}], "tool 必须是工具名"),
        ([{"effect": "allow", "tool": "fs.write\n"}], "tool 必须是工具名"),
        ([{"effect": "allow", "tool": "fs.write"}] * 51, "最多 50 条"),
        ("x", "approvalRules 必须是一个规则数组"),
    ],
)
def test_invalid_approval_rules_are_rejected_with_invalid_params(
    value: object, fragment: str
) -> None:
    """**U28-A2**：坏规则写时拒绝（`INVALID_PARAMS`），文案指明是哪一条的哪个字段。"""
    with pytest.raises(protocol.ProtocolError) as caught:
        merge_settings(Settings(), {"approvalRules": value})
    assert caught.value.code == protocol.INVALID_PARAMS
    assert fragment in caught.value.message, caught.value.message


def test_an_invalid_entry_names_its_index_and_does_not_partially_apply() -> None:
    """一条坏规则使整组无效（all-or-nothing）：不会只应用前一两条合法规则。"""
    raw = [
        _rule("allow", tool="fs.write"),
        _rule("deny", tool="fs.read"),
        {"effect": "maybe", "tool": "exec.run"},
    ]
    parsed, problem = protocol.parse_approval_rules(raw)
    assert parsed == ()
    assert problem is not None and "approvalRules[2]" in problem
    with pytest.raises(protocol.ProtocolError) as caught:
        merge_settings(Settings(), {"approvalRules": raw})
    assert caught.value.code == protocol.INVALID_PARAMS
    assert "approvalRules[2]" in caught.value.message


# ---------------------------------------------------------------------------
# D4 · a malformed persisted value is an explicit error, never "no rules"
# ---------------------------------------------------------------------------


def test_a_malformed_persisted_rule_is_an_explicit_error(tmp_path: Path) -> None:
    """**U28-A3**：盘上手改坏的 `approvalRules` → `approvalRulesError`，不是悄悄当成空列表。"""
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "defaultApprovalMode": "ask",
                "theme": "dark",
                "approvalRules": [
                    {"effect": "allow", "tool": "fs.write"},
                    {"effect": "nope", "tool": "fs.write"},
                ],
            }
        ),
        encoding="utf-8",
    )
    store = SettingsStore(path)
    bad = store.read()
    assert bad.approval_rules == ()
    assert bad.approval_rules_error is not None
    assert "approvalRules[1]" in bad.approval_rules_error
    payload = bad.to_payload()
    assert payload["approvalRules"] == []
    assert payload["approvalRulesError"] == bad.approval_rules_error
    # Other stored values still read normally.
    assert payload["theme"] == "dark"
    # An unrelated write is refused instead of silently erasing the broken value.
    with pytest.raises(protocol.ProtocolError) as caught:
        merge_settings(bad, {"theme": "light"})
    assert caught.value.code == protocol.INVALID_PARAMS
    assert "审批规则无效" in caught.value.message
    # A valid value (even []) replaces it and clears the error.
    fixed = merge_settings(bad, {"approvalRules": []})
    assert fixed.approval_rules_error is None
    assert fixed.approval_rules == ()
    store.write(fixed)
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert "approvalRulesError" not in on_disk
    assert on_disk["approvalRules"] == []
    assert on_disk["theme"] == "dark"
    assert store.read().approval_rules_error is None
    # The runtime read path raises instead of silently ignoring the malformed stored value.
    with pytest.raises(ApprovalRulesInvalidError):
        approval_rules_for_run(bad)
    # Writing a new valid rule through the read-path error also clears it.
    repaired = merge_settings(
        bad, {"approvalRules": [_rule("allow", tool="fs.write", pathGlob="docs/**")]}
    )
    assert repaired.approval_rules_error is None
    assert repaired.approval_rules == _specs(_rule("allow", tool="fs.write", pathGlob="docs/**"))


def test_a_bad_persisted_rule_stops_the_next_run_explicitly(tmp_path: Path) -> None:
    """**U28-A3/A4**：坏规则不是被忽略——`NativeRunFactory.build` 抛带码的 `RunStartError`。"""
    from postel_studio.run_spec import RunStartError

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"approvalRules": [{"effect": "allow", "commandPattern": "("}]}),
        encoding="utf-8",
    )
    store = SettingsStore(settings_path)
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    factory = NativeRunFactory(
        config=ProviderConfig(
            provider="openai_chat", model="u28", base_url="http://127.0.0.1:9/v1", api_key="k"
        ),
        provider_factory=lambda model, cfg: ScriptedProvider([canonical_script()]),
        approval_rules=lambda: approval_rules_for_run(store.read()),
        audit_factory=lambda spec: RunAudit(
            bot_id=spec.bot_id, permission=spec.permission, write_file=False
        ),
    )
    with pytest.raises(RunStartError) as caught:
        factory.build(_chat_spec(workspace, mode="never"))
    assert caught.value.code == "INVALID_PARAMS"
    assert caught.value.message == MSG_APPROVAL_RULES_INVALID


def test_a_bad_persisted_rule_fails_a_real_chat_run_with_invalid_params(state_home: Path) -> None:
    """The chat path (`RunsService.execute`) keeps the factory's explicit code.

    It must not be flattened into the generic "no provider" failure.
    """
    env = new_env(
        factory=NativeRunFactory(
            config=ProviderConfig(
                provider="openai_chat", model="u28", base_url="http://127.0.0.1:9/v1", api_key="k"
            ),
            provider_factory=lambda model, cfg: ScriptedProvider([canonical_script()]),
            approval_rules=lambda: approval_rules_for_run(SettingsStore().read()),
            audit_factory=lambda spec: RunAudit(
                bot_id=spec.bot_id, permission=spec.permission, write_file=False
            ),
        ),
        settings=None,
    )
    try:
        bot_id = make_bot(env, "builder")
        thread_id = make_thread(env, bot_id)
        # Hand-edit the settings file to a malformed rule (the read path of U28 D4).
        SettingsStore().path.write_text(
            json.dumps(
                {
                    "approvalRules": [
                        {"effect": "allow", "tool": "fs.write"},
                        {"effect": "explode", "tool": "x"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        sent = env.runs.send({"threadId": thread_id, "body": "hello"})
        sent_run = sent["run"]
        assert isinstance(sent_run, dict)
        run = env.store.get_run(str(sent_run["runId"]))
        assert run is not None
        assert run.state == "failed"
        assert run.error_code == "INVALID_PARAMS"
        assert "run.started" not in env.publisher.topics()
        errors = env.publisher.payloads("run.updated")
        assert errors, "the failed transition is published"
        assert errors[-1]["state"] == "failed"
        assert errors[-1]["errorCode"] == "INVALID_PARAMS"
        # The stored message is explicit about the rules (not the generic no-provider text).
        rows = [event for event in env.store.list_events(thread_id) if event.type == "run.error"]
        assert rows, "run.error is persisted"
        assert MSG_APPROVAL_RULES_INVALID in json.dumps(rows[0].payload, ensure_ascii=False)
        # Fixing the stored rules lets the next run start: the same settings store, no restart.
        SettingsStore().write(Settings())
        sent2 = env.runs.send({"threadId": thread_id, "body": "hello again"})
        sent2_run = sent2["run"]
        assert isinstance(sent2_run, dict)
        run2 = env.store.get_run(str(sent2_run["runId"]))
        assert run2 is not None
        assert run2.state == "done"
    finally:
        env.close()


# ---------------------------------------------------------------------------
# A4 · the next run uses the rule added in settings (real engine, no restart)
# ---------------------------------------------------------------------------


def _write_script(path: str, content: str = "written\n") -> tuple[Any, ...]:
    return tool_call_script(
        call_id="call_1",
        name="fs.write",
        arguments=json.dumps({"path": path, "content": content}),
    )


def _chat_spec(workspace: Path, *, mode: str, permission: str = "L1") -> RunSpec:
    from postel_studio.runtime.contract import Message

    return RunSpec(
        run_id="run_u28",
        thread_id="thr_u28",
        bot_id="bot_u28",
        bot_name="builder",
        permission=permission,
        approval_mode=mode,
        provider="openai_chat",
        model="u28-stub",
        system_prompt="You are builder.",
        history=(Message(role="user", content="write notes/a.txt"),),
        workspace_path=str(workspace),
        workspace_branch="memory",
    )


async def _drain(runtime: Any, request: RunRequest) -> list[AgentRuntimeEvent]:
    return [event async for event in runtime.run(request)]


def _tool_states(events: list[AgentRuntimeEvent]) -> list[str]:
    return [event.state for event in events if isinstance(event, ToolDoneEvent)]


def test_the_next_run_uses_the_rule_added_in_settings(tmp_path: Path, state_home: Path) -> None:
    """**U28-A4**：同一个 factory，第一次拒绝 → 写设置加规则 → 第二次放行 → 删规则 → 再拒绝。

    真 `SettingsStore`（temp `settings.json`）+ 真 `NativeRunFactory` → 真 `LoopRuntime` +
    真 `RuleApprovalGate` + 真 `ToolRegistry`（temp worktree 里的真文件）。没有任何"重启"：
    改的是设置文件，同一个 factory 实例的下一次 `build()` 就读到。
    """
    workspace = git_worktree(tmp_path)
    settings_path = tmp_path / "state" / "settings.json"
    store = SettingsStore(settings_path)
    provider = ScriptedProvider(
        scripts=[
            _write_script("notes/a.txt", "one\n"),
            canonical_script(),
            _write_script("notes/b.txt", "two\n"),
            canonical_script(),
            _write_script("notes/c.txt", "three\n"),
            canonical_script(),
        ]
    )
    factory = NativeRunFactory(
        config=ProviderConfig(
            provider="openai_chat", model="u28-stub", base_url="http://127.0.0.1:9/v1", api_key="k"
        ),
        provider_factory=lambda model, cfg: provider,
        limits=DEFAULT_LIMITS,
        approval_rules=lambda: approval_rules_for_run(store.read()),
        audit_factory=lambda spec: RunAudit(
            bot_id=spec.bot_id, permission=spec.permission, write_file=False
        ),
    )

    # Run 1: `never`, no custom rule -> the write is denied and no file exists.
    runtime1, request1 = factory.build(_chat_spec(workspace, mode="never"))
    events1 = asyncio.run(_drain(runtime1, request1))
    assert _tool_states(events1) == ["denied"]
    assert request1.approval_policy.rules == ()
    assert not (workspace / "notes" / "a.txt").exists()

    # Add a rule through the same write path `settings.set` uses (merges + persists).
    store.write(
        merge_settings(
            store.read(), {"approvalRules": [_rule("allow", tool="fs.write", pathGlob="notes/**")]}
        )
    )
    assert json.loads(settings_path.read_text(encoding="utf-8"))["approvalRules"] == [
        {
            "effect": "allow",
            "tool": "fs.write",
            "category": None,
            "pathGlob": "notes/**",
            "commandPattern": None,
        }
    ]

    # Run 2 on the SAME factory: the added rule is in this run's policy (no restart).
    runtime2, request2 = factory.build(_chat_spec(workspace, mode="never"))
    assert request2.approval_policy != request1.approval_policy
    assert [
        (rule.tool, rule.path_glob, rule.effect) for rule in request2.approval_policy.rules
    ] == [("fs.write", "notes/**", "always_allow")]
    events2 = asyncio.run(_drain(runtime2, request2))
    assert _tool_states(events2) == ["ok"]
    assert (workspace / "notes" / "b.txt").read_text(encoding="utf-8") == "two\n"

    # Delete the rule (the UI sends the whole next array) -> run 3 is denied again.
    store.write(merge_settings(store.read(), {"approvalRules": []}))
    runtime3, request3 = factory.build(_chat_spec(workspace, mode="never"))
    assert request3.approval_policy.rules == ()
    events3 = asyncio.run(_drain(runtime3, request3))
    assert _tool_states(events3) == ["denied"]
    assert not (workspace / "notes" / "c.txt").exists()


def test_the_task_path_native_session_reads_the_rules_per_run(tmp_path: Path) -> None:
    """**U28-A4**：第二条消费路径 `NativeSessionFactory` 也在**每次 run**读当前规则，不缓存。"""
    import postel_studio.run_spec as run_spec

    workspace = git_worktree(tmp_path)
    store = SettingsStore(tmp_path / "state" / "settings.json")
    provider = ScriptedProvider(
        scripts=[
            _write_script("notes/a.txt"),
            canonical_script(),
            _write_script("notes/b.txt"),
            canonical_script(),
        ]
    )
    factory = NativeSessionFactory(
        ProviderConfig(
            provider="openai_chat", model="u28-stub", base_url="http://127.0.0.1:9/v1", api_key="k"
        ),
        provider_factory=lambda model, cfg: provider,
        approval_rules=lambda: approval_rules_for_run(store.read()),
    )

    def spec() -> run_spec.RunSpec:
        return run_spec.RunSpec(
            run_id="run_u28_task_1",
            thread_id="thr_u28_task_1",
            bot_id="bot_u28_task_1",
            workspace=str(workspace),
            prompt="write notes/a.txt",
            stored_provider=None,
            stored_model=None,
            permission="L1",
            approval_mode="never",
        )

    first = factory(spec())
    try:
        outcome1 = first.prompt()
    finally:
        first.close()
    assert [e.state for e in outcome1.events if isinstance(e, ToolDoneEvent)] == ["denied"]
    assert not (workspace / "notes" / "a.txt").exists()

    store.write(
        merge_settings(
            store.read(), {"approvalRules": [_rule("allow", tool="fs.write", pathGlob="notes/b*")]}
        )
    )
    second = factory(spec())
    try:
        outcome2 = second.prompt()
    finally:
        second.close()
    assert [e.state for e in outcome2.events if isinstance(e, ToolDoneEvent)] == ["ok"]
    assert (workspace / "notes" / "b.txt").exists()


# ---------------------------------------------------------------------------
# A5 · precedence (D2): the composed order, evaluated by the real gate
# ---------------------------------------------------------------------------


@pytest.fixture
def gate(tmp_path: Path) -> RuleApprovalGate:
    root = tmp_path / "worktree"
    root.mkdir()
    return RuleApprovalGate(resolver=approval_path_resolver(root))


def _effect(
    gate: RuleApprovalGate,
    call: _Call,
    mode: str,
    permission: str,
    *raw: dict[str, object],
) -> str:
    policy = policy_for(permission, mode, _specs(*raw))
    return gate.evaluate(call, policy)


def test_custom_rules_precedence_document(gate: RuleApprovalGate) -> None:
    """**U28-A5**：D2 的六条后果，一条一条在真门上求值。"""
    write_doc = _call(FS_WRITE, path="docs/a.md", content="x")
    read_doc = _call(FS_READ, path="docs/a.md")
    write_other = _call(FS_WRITE, path="src/a.py", content="x")
    exec_status = _call(EXEC_RUN, argv=["ls"])
    shallow = _call(FS_WRITE, path="a.txt", content="x")

    # 1. A custom allow can never override an L0 ladder denial (still denied).
    assert _effect(gate, shallow, "ask", "L0", _rule("allow", tool="fs.write")) == "deny"
    assert _effect(gate, exec_status, "ask", "L0", _rule("allow", tool="exec.run")) == "deny"
    # ...and giving L0 a custom ask does not turn the denial into "ask": the ladder deny is first.
    assert _effect(gate, shallow, "ask", "L0", _rule("ask", tool="fs.write")) == "deny"

    # 2. A custom deny tightens a built-in allow: `auto` would allow the fs write.
    assert _effect(gate, write_doc, "auto", "L1") == "always_allow"
    assert (
        _effect(gate, write_doc, "auto", "L1", _rule("deny", tool="fs.write", pathGlob="docs/**"))
        == "deny"
    )
    assert (
        _effect(gate, write_other, "auto", "L1", _rule("deny", tool="fs.write", pathGlob="docs/**"))
        == "always_allow"
    )
    # 3. A custom ask tightens a built-in allow: auto asks (R10 keeps the ask).
    assert (
        _effect(gate, write_doc, "auto", "L1", _rule("ask", tool="fs.write", pathGlob="docs/**"))
        == "require_approval"
    )
    # 4. A custom allow fills the gap left by the built-ins (the ask-mode default).
    assert _effect(gate, write_doc, "ask", "L1") == "require_approval"
    assert (
        _effect(gate, write_doc, "ask", "L1", _rule("allow", tool="fs.write", pathGlob="docs/**"))
        == "always_allow"
    )
    assert (
        _effect(gate, write_other, "ask", "L1", _rule("allow", tool="fs.write", pathGlob="docs/**"))
        == "require_approval"
    )
    # 5. An effect group overrides array order: deny beats allow for the same call.
    assert (
        _effect(
            gate,
            write_doc,
            "ask",
            "L1",
            _rule("allow", tool="fs.write"),
            _rule("deny", tool="fs.write", pathGlob="docs/**"),
        )
        == "deny"
    )
    # 6. The `never` normalisation is unchanged: custom ask becomes deny; custom allow stays grant.
    assert _effect(gate, read_doc, "never", "L1") == "deny"
    assert _effect(gate, read_doc, "never", "L1", _rule("ask", tool="fs.read")) == "deny"
    assert (
        _effect(gate, write_doc, "never", "L1", _rule("allow", tool="fs.write", pathGlob="docs/**"))
        == "always_allow"
    )


def test_custom_deny_and_ask_can_tighten_the_l2_push_allow(gate: RuleApprovalGate) -> None:
    """L2's built-in `git push origin` allow comes after custom deny/ask: tightening works."""
    push = _call(EXEC_RUN, argv=["git", "push", "origin", "main"])
    assert _effect(gate, push, "ask", "L2") == "always_allow"
    assert _effect(gate, push, "auto", "L2") == "always_allow"
    assert (
        _effect(
            gate, push, "ask", "L2", _rule("deny", tool="exec.run", commandPattern="git\\s+push")
        )
        == "deny"
    )
    assert _effect(
        gate, push, "ask", "L2", _rule("ask", tool="exec.run", commandPattern="git\\s+push")
    ) == ("require_approval")
    # A blanket custom allow after the built-in push allow does not shadow it (R05 A6).
    assert _effect(gate, push, "auto", "L2", _rule("allow", tool="exec.run")) == "always_allow"


def test_a_dangerous_command_and_the_network_floor_survive_custom_allow(
    gate: RuleApprovalGate,
) -> None:
    """**U28-A5**：硬底线（危险命令）与网络地板不被自定义 allow 放开；显式 command 允许可以。"""
    sudo = _call(EXEC_RUN, argv=["sudo", "ls"])
    curl = _call(EXEC_RUN, argv=["curl", "https://example.test"])
    ls = _call(EXEC_RUN, argv=["ls"])

    # Dangerous executable: hard floor before any rule, even an explicit command allow.
    assert (
        _effect(gate, sudo, "ask", "L1", _rule("allow", tool="exec.run", commandPattern="sudo"))
        == "deny"
    )
    # A blanket custom allow does not open network egress (R05 A6);
    # only an explicit command allow does.
    assert _effect(gate, curl, "ask", "L1", _rule("allow", tool="exec.run")) == "require_approval"
    assert _effect(gate, curl, "auto", "L1", _rule("allow", tool="exec.run")) == "deny"
    assert _effect(gate, ls, "ask", "L1", _rule("allow", tool="exec.run")) == "always_allow"
    assert (
        _effect(gate, curl, "ask", "L1", _rule("allow", tool="exec.run", commandPattern="curl"))
        == "always_allow"
    )
    assert (
        _effect(gate, curl, "auto", "L1", _rule("allow", tool="exec.run", commandPattern="curl"))
        == "always_allow"
    )
    # Matches without the explicit-command selector never open the floor.
    assert _effect(gate, curl, "ask", "L1", _rule("allow", category="exec")) == "require_approval"


def test_escalating_path_and_unknown_permission_stay_closed(gate: RuleApprovalGate) -> None:
    """Escaping path denied before any rule; an unparsable permission keeps `never` + no rules."""
    escaping = _call(FS_WRITE, path="../outside.txt", content="x")
    assert (
        _effect(gate, escaping, "ask", "L1", _rule("allow", tool="fs.write", pathGlob="*"))
        == "deny"
    )
    # Unknown permission: fail closed; custom rules are not applied (not even a restrictive one).
    assert policy_for("L9", "auto", _specs(_rule("allow", tool="fs.write"))) == ApprovalPolicy(
        mode="never"
    )
    assert (
        _effect(gate, _call(FS_READ, path="a.txt"), "auto", "L9", _rule("allow", tool="fs.read"))
        == "deny"
    )


def test_a_custom_path_glob_matches_the_resolved_relative_path(gate: RuleApprovalGate) -> None:
    """`pathGlob` uses R05's resolved posix subject (not the raw argument)."""
    call = _call(FS_WRITE, path="docs/a.md", content="x")
    assert (
        gate.evaluate(
            call,
            policy_for(
                "L1", "never", _specs(_rule("allow", tool="fs.write", pathGlob="docs/*.md"))
            ),
        )
        == "always_allow"
    )
    assert (
        gate.evaluate(
            call,
            policy_for("L1", "never", _specs(_rule("allow", tool="fs.write", pathGlob="src/**"))),
        )
        == "deny"
    )
    # A path rule and a command rule on the same rule are AND-ed (R05 D4).
    mixed = _specs(_rule("allow", tool="exec.run", commandPattern="ls", pathGlob="docs/**"))
    assert gate.evaluate(
        _call(EXEC_RUN, argv=["ls"], cwd="docs/x"), policy_for("L1", "never", mixed)
    ) == ("always_allow")
    assert gate.evaluate(
        _call(EXEC_RUN, argv=["ls"], cwd="src"), policy_for("L1", "never", mixed)
    ) == ("deny")


# ---------------------------------------------------------------------------
# A6 · protected paths stay with the repository integration gate (D6)
# ---------------------------------------------------------------------------


def test_protected_paths_stay_with_the_integration_gate() -> None:
    """**U28-A6**：自定义审批规则改不了受保护路径的集成门禁（D6）。"""
    changed = [".github/workflows/ci.yml", "docs/readme.md", "LICENSE"]
    # The default protected path list still matches the protected paths, independently of any rule.
    hits = protected_paths_touched(changed, DEFAULT_PROTECTED_PATHS)
    assert hits == (".github/workflows/ci.yml", "LICENSE")
    # An approval allow for the same path does not mutate the list or the matcher's answer.
    specs = _specs(_rule("allow", tool="fs.write", pathGlob=".github/**"))
    policy = policy_for("L1", "auto", specs)
    assert any(rule.path_glob == ".github/**" for rule in policy.rules)
    assert protected_paths_touched(changed, DEFAULT_PROTECTED_PATHS) == hits
    assert protected_paths_touched(["docs/readme.md"], DEFAULT_PROTECTED_PATHS) == ()


# ---------------------------------------------------------------------------
# A7 · the page editor (contract-level; the browser proof is u07_settings.mjs)
# ---------------------------------------------------------------------------


def _page() -> str:
    from postel_studio.web import assets

    return assets.INDEX_HTML


def test_page_approval_pane_has_the_rule_editor() -> None:
    """**U28-A7**：审批段有规则列表 / 添加表单 / 无效规则提示，且不再有 `M5` 占位。"""
    page = _page()
    approval = page[page.index('data-stpane="approval"') : page.index('data-stpane="repo"')]
    for marker in (
        'id="st-approval-rules"',
        'id="st-approval-rules-empty"',
        'id="st-approval-rules-error"',
        'id="st-rule-add"',
        'id="st-rule-form"',
        'id="st-rule-effect"',
        'id="st-rule-kind"',
        'id="st-rule-value"',
        'id="st-rule-save"',
        'id="st-rule-cancel"',
        'id="st-rule-clear"',
        'id="st-rule-clear-row"',
    ):
        assert marker in approval, marker
    # The old disabled placeholder is gone from this pane: no M5 tag, no 添加规则属于 M5 title.
    assert "st-tag m5" not in approval
    assert "添加规则属于 M5" not in approval
    assert "永远询问" not in approval
    # Every new control is a `data-wired="approval"` control (the U07-S18 enumeration contract).
    for control_id in (
        "st-rule-add",
        "st-rule-effect",
        "st-rule-kind",
        "st-rule-value",
        "st-rule-save",
        "st-rule-cancel",
        "st-rule-clear",
    ):
        start = approval.index(f'id="{control_id}"')
        window = approval[start : start + 260]
        assert 'data-wired="approval"' in window, control_id
    # The closed UI vocabularies are the same values `merge_settings` accepts.
    assert '<option value="deny">拒绝</option>' in approval
    assert '<option value="ask">询问</option>' in approval
    assert '<option value="allow">允许</option>' in approval
    for kind in ("tool", "category", "pathGlob", "commandPattern"):
        assert f'<option value="{kind}"' in approval, kind
    # The pane names the real protected-path enforcement point (D6), not a gate promise.
    assert "受保护路径" in approval and "集成时人工" in approval
    assert "集成门禁" in approval and "审批规则改不了它" in approval
    # And the old static row is not silently left claiming "永远询问".
    assert "受保护路径" in page

    js = page[
        page.index("// ---- U28：自定义审批规则（设置 → 审批）----") : page.index(
            "把服务端值摊到控件上"
        )
    ]
    for fragment in (
        "function currentApprovalRules() {",
        "function renderApprovalRules() {",
        "function saveApprovalRules(next, done) {",
        "saveSettings({ approvalRules: next }, done);",
        '"data-rule-remove"',
        'remove.setAttribute("data-wired", "approval");',
        "currentSettings.approvalRulesError",
        "已保存的规则无效，未生效：",
        "rule[kind] = value;",
        "rules.slice(0, at).concat(rules.slice(at + 1))",
    ):
        assert fragment in js, fragment
    # Untrusted rule text is rendered through textContent only (never innerHTML).
    assert "innerHTML" not in js
    # The rule controls participate in the same busy gate as the rest of the pane.
    busy = page[
        page.index("function setSettingsBusy(busy) {") : page.index(
            "// ---- U28：自定义审批规则（设置 → 审批）----"
        )
    ]
    for name in (
        "stRuleAdd",
        "stRuleSave",
        "stRuleCancel",
        "stRuleClear",
        "stRuleEffect",
        "stRuleKind",
        "stRuleValue",
    ):
        assert f"{name}.disabled = !ok;" in busy, name
    assert 'querySelectorAll("[data-rule-remove]")' in busy


# ---------------------------------------------------------------------------
# A8 · the settings.set / settings.get frames over the real kernel
# ---------------------------------------------------------------------------


async def _frame_call(
    ws: Any, request_id: str, method: str, params: dict[str, object]
) -> dict[str, object]:
    await ws.send(json.dumps({"type": "req", "id": request_id, "method": method, "params": params}))
    while True:
        frame = decode_frame(await ws.recv())
        if frame.get("type") == "res" and frame.get("id") == request_id:
            return frame


def test_settings_set_frame_rejects_bad_rules_and_persists_good_ones(state_home: Path) -> None:
    """**U28-A1/A2**：真内核的 `settings.set` 收合法规则、拒坏规则、两侧都回显。

    坏规则的错误码是 `INVALID_PARAMS`。
    """
    from tests.gateway_util import in_process_kernel

    with in_process_kernel("/gateway/u28") as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                good = frame_result(
                    await _frame_call(
                        ws,
                        "s1",
                        "settings.set",
                        {
                            "approvalRules": [
                                {"effect": "allow", "tool": "fs.write", "pathGlob": "docs/**"}
                            ]
                        },
                    )
                )["data"]
                assert isinstance(good, dict)
                bad = await _frame_call(
                    ws,
                    "s2",
                    "settings.set",
                    {"approvalRules": [{"effect": "allow", "commandPattern": "("}]},
                )
                got = frame_result(await _frame_call(ws, "g1", "settings.get", {}))["data"]
                assert isinstance(got, dict)
                # A patch on another key still leaves the rules alone.
                other = frame_result(
                    await _frame_call(ws, "s3", "settings.set", {"theme": "light"})
                )["data"]
                assert isinstance(other, dict)
                return good, bad, got

        good, bad, got = asyncio.run(scenario())

    assert good["approvalRules"] == [
        {
            "effect": "allow",
            "tool": "fs.write",
            "category": None,
            "pathGlob": "docs/**",
            "commandPattern": None,
        }
    ]
    assert "approvalRulesError" not in good
    assert "result" not in bad or bad.get("error") is not None
    assert frame_error_code(bad) == "INVALID_PARAMS"
    assert got["approvalRules"] == good["approvalRules"]
    assert "approvalRulesError" not in got
    on_disk = json.loads(SettingsStore(state_home / "settings.json").path.read_text("utf-8"))
    assert on_disk["approvalRules"] == good["approvalRules"]
    assert "approvalRulesError" not in on_disk


def test_settings_get_exposes_a_malformed_persisted_rule_over_the_real_frame(
    state_home: Path,
) -> None:
    """**U28-A3**：盘上坏规则 → `settings.get` 带 `approvalRulesError`，不是空列表；别的写被拒。"""
    from tests.gateway_util import in_process_kernel

    state_home.mkdir(parents=True, exist_ok=True)
    SettingsStore(state_home / "settings.json").path.write_text(
        json.dumps({"approvalRules": [{"effect": "allow", "tool": "fs.write"}, 7]}),
        encoding="utf-8",
    )
    with in_process_kernel("/gateway/u28") as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                got = frame_result(await _frame_call(ws, "g1", "settings.get", {}))["data"]
                assert isinstance(got, dict)
                other = await _frame_call(ws, "s1", "settings.set", {"theme": "light"})
                cleared = frame_result(
                    await _frame_call(ws, "s2", "settings.set", {"approvalRules": []})
                )["data"]
                assert isinstance(cleared, dict)
                return got, other, cleared

        got, other, cleared = asyncio.run(scenario())

    assert got["approvalRules"] == []
    assert isinstance(got["approvalRulesError"], str)
    assert "approvalRules[1]" in got["approvalRulesError"]
    assert frame_error_code(other) == "INVALID_PARAMS"
    assert cleared["approvalRules"] == []
    assert "approvalRulesError" not in cleared
    on_disk = json.loads(SettingsStore(state_home / "settings.json").path.read_text("utf-8"))
    assert on_disk["approvalRules"] == []
    assert "approvalRulesError" not in on_disk


def test_parse_approval_rules_accepts_the_documented_matcher_combinations() -> None:
    """Every documented matcher shape parses; `tool` is a name, `pathGlob` is fnmatch text."""
    raw = [
        _rule("allow", tool="fs.write"),
        _rule("deny", category="exec"),
        _rule("ask", pathGlob="docs/**"),
        _rule("deny", commandPattern=r"^git\s+push"),
        _rule("allow", tool="exec.run", commandPattern="ls", pathGlob="**"),
    ]
    specs = _specs(*raw)
    assert [spec.effect for spec in specs] == ["allow", "deny", "ask", "deny", "allow"]
    assert specs[4].tool == "exec.run" and specs[4].command_pattern == "ls"
    # The gate's resolver returns the resolved relative posix path (or None for an escape).
    root = Path(__file__).resolve().parent
    resolver = approval_path_resolver(root)
    assert resolver("README.md") == "README.md"
    assert resolver("../escape") is None
    # The empty default is valid and equals no rules.
    assert protocol.parse_approval_rules([]) == ((), None)
