"""A01：原生 runtime 组合根（`postel_studio.runner`）与 kernel 接缝的验收。

这一层是 A01 新增的**唯一**生产代码路径：A01 之前，派活由 ACP 子进程执行；现在由
`runner.NativeSession` 把 `RunSpec` 变成 `LoopRuntime` 的一次运行，并把事件流折成 kernel 的
`RunOutcome`。因此这里的证据分两类：

1. **纯映射**（配置解析、D04a provider 迁移、权限 × 审批模式 → `ApprovalPolicy`）：表驱动。
2. **真 runtime**（FakeProvider + 真 `ToolRegistry` + 真 `RuleApprovalGate` + 真
   `InMemoryApprovalPark`，工作区是临时目录）：事件流、工具执行/拒绝、审计行、park 超时。

不联网、不需要凭据：需要 provider 的地方注入 R02 的脚本体（`R02 D7` 的确定性 seam）。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from postel_studio import run_spec
from postel_studio.domain.state import PROVIDER_ACP_LEGACY
from postel_studio.runner import (
    API_KEY_FALLBACKS,
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_MODEL,
    ENV_PROVIDER,
    NativeSession,
    NativeSessionFactory,
    ProviderConfig,
    RunAudit,
    build_provider,
    policy_for,
)
from postel_studio.runtime.approvals import RuleApprovalGate
from postel_studio.runtime.contract import ApprovalPolicy
from postel_studio.runtime.events import AskEvent, RunCancelledEvent, RunDoneEvent, ToolDoneEvent
from postel_studio.runtime.fake import (
    DEFAULT_CAPABILITIES,
    FakeStep,
    canonical_script,
    tool_call_script,
)
from postel_studio.runtime.loop import LoopRuntime, ToolCall
from postel_studio.runtime.providers import (
    ProviderCapabilities,
    ProviderChunk,
    ProviderError,
    ProviderRequest,
)
from postel_studio.storage.paths import read_audit

# ---------------------------------------------------------------------------
# 脚本化 provider / 夹具
# ---------------------------------------------------------------------------


class _ScriptedProvider:
    """每轮取一个脚本；记录 provider request（断言工具面与模型来自组合根）。"""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self, scripts: Sequence[Sequence[FakeStep]]) -> None:
        self._scripts: list[tuple[FakeStep, ...]] = [tuple(script) for script in scripts]
        self.calls: list[ProviderRequest] = []

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.calls.append(request)
        script = self._scripts.pop(0) if self._scripts else canonical_script()
        return _iterate(script)


async def _iterate(script: tuple[FakeStep, ...]) -> AsyncIterator[ProviderChunk]:
    for step in script:
        if isinstance(step, ProviderError):
            raise step
        yield step


def _config(*, api_key: str = "", model: str = "test-model") -> ProviderConfig:
    return ProviderConfig(
        provider="openai_chat",
        model=model,
        base_url="http://127.0.0.1:9/v1",
        api_key=api_key,
    )


def _spec(
    workspace: Path,
    *,
    stored_provider: str | None = None,
    stored_model: object = None,
    permission: str = "L1",
    approval_mode: str = "auto",
    prompt: str = "写一个 hello.txt",
) -> run_spec.RunSpec:
    return run_spec.RunSpec(
        run_id="run_" + "a" * 20,
        thread_id="bot_" + "b" * 24,
        bot_id="bot_" + "b" * 24,
        workspace=str(workspace),
        prompt=prompt,
        stored_provider=stored_provider,
        stored_model=stored_model,  # type: ignore[arg-type]
        permission=permission,
        approval_mode=approval_mode,
    )


def _write_script(path: str = "hello.txt", content: str = "hi") -> tuple[FakeStep, ...]:
    arguments = json.dumps({"path": path, "content": content})
    return tool_call_script(name="fs.write", arguments=arguments)


def _session(
    workspace: Path,
    scripts: Sequence[Sequence[FakeStep]],
    *,
    config: ProviderConfig | None = None,
    approval_mode: str = "auto",
    permission: str = "L1",
    approval_timeout_seconds: float = 5.0,
    provider: object | None = None,
) -> tuple[NativeSession, _ScriptedProvider]:
    scripted = provider if isinstance(provider, _ScriptedProvider) else _ScriptedProvider(scripts)
    session = NativeSession(
        _spec(
            workspace,
            permission=permission,
            approval_mode=approval_mode,
        ),
        config=config if config is not None else _config(),
        provider_factory=lambda model, cfg: scripted,
        approval_timeout_seconds=approval_timeout_seconds,
    )
    return session, scripted


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "worktree"
    root.mkdir()
    return root


# ---------------------------------------------------------------------------
# A01-A2 / D2：配置解析永不因缺 key 失败
# ---------------------------------------------------------------------------


def test_config_from_env_never_requires_a_key() -> None:
    config = ProviderConfig.from_env({})
    assert config.provider == "openai_chat"
    assert config.model == "deepseek-chat"
    assert config.base_url == "https://api.deepseek.com"
    assert config.api_key == ""
    assert config.available is False


def test_config_reads_the_documented_env_names() -> None:
    config = ProviderConfig.from_env(
        {
            ENV_PROVIDER: "openai_chat",
            ENV_MODEL: "some-model",
            ENV_BASE_URL: "http://127.0.0.1:1234/v1",
            ENV_API_KEY: "placeholder-secret",
        }
    )
    assert config.provider == "openai_chat"
    assert config.model == "some-model"
    assert config.base_url == "http://127.0.0.1:1234/v1"
    assert config.available is True
    # S2 D9 的纪律：秘密不能是 repr() 的一步之遥。
    assert "placeholder-secret" not in repr(config)


def test_config_falls_back_to_the_documented_key_names() -> None:
    for name in API_KEY_FALLBACKS:
        config = ProviderConfig.from_env({name: "placeholder-secret"})
        assert config.api_key == "placeholder-secret", name
        assert config.available is True


def test_blank_env_values_fall_back_to_defaults() -> None:
    config = ProviderConfig.from_env({ENV_MODEL: "   ", ENV_BASE_URL: ""})
    assert config.model == "deepseek-chat"
    assert config.base_url == "https://api.deepseek.com"


# ---------------------------------------------------------------------------
# A01-A5 / D5：D04a provider 迁移
# ---------------------------------------------------------------------------


def test_acp_legacy_bot_runs_on_the_configured_native_provider() -> None:
    """`acp-legacy` 是历史值：新 run 解析到配置的 native provider，存储值不被改写。"""
    config = ProviderConfig.from_env({})
    spec = _spec(Path("/tmp"), stored_provider=PROVIDER_ACP_LEGACY)
    model = config.model_for_new_run(spec)
    assert (model.provider, model.model_id) == ("openai_chat", "deepseek-chat")
    assert spec.stored_provider == PROVIDER_ACP_LEGACY, "历史值只读，绝不被运行改写"


def test_null_provider_row_also_resolves_to_the_configured_native_provider() -> None:
    config = ProviderConfig.from_env({})
    model = config.model_for_new_run(_spec(Path("/tmp")))
    assert (model.provider, model.model_id) == ("openai_chat", "deepseek-chat")


def test_stored_native_provider_is_kept_verbatim() -> None:
    config = ProviderConfig.from_env({})
    spec = _spec(Path("/tmp"), stored_provider="openai_chat", stored_model="declared-model")
    model = config.model_for_new_run(spec)
    assert (model.provider, model.model_id) == ("openai_chat", "declared-model")


def test_invalid_stored_model_fails_the_run_not_the_boot() -> None:
    """非字符串 model 不被强转：`provider_for_new_run` 回 None → 组合根拒绝启动该 run。"""
    config = ProviderConfig.from_env({})
    spec = _spec(Path("/tmp"), stored_provider="openai_chat", stored_model=42)
    with pytest.raises(run_spec.RunStartError) as excinfo:
        config.model_for_new_run(spec)
    assert excinfo.value.code == "ADAPTER_UNAVAILABLE"


# ---------------------------------------------------------------------------
# A01-A2 / B4/B5：缺配置失败在 run，不在 boot
# ---------------------------------------------------------------------------


def test_missing_credentials_fail_the_run_not_the_boot(workspace: Path) -> None:
    session = NativeSession(
        _spec(workspace),
        config=_config(api_key=""),
        provider_factory=build_provider,
    )
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.ERROR
    assert outcome.error_code == "ADAPTER_UNAVAILABLE"
    assert outcome.events == (), "预检失败不产生事件流（没有连上任何模型）"


def test_unsupported_provider_fails_the_run(workspace: Path) -> None:
    session = NativeSession(
        _spec(workspace, stored_provider="anthropic_messages", stored_model="claude"),
        config=_config(api_key="placeholder"),
        provider_factory=build_provider,
    )
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.ERROR
    assert outcome.error_code == "ADAPTER_UNAVAILABLE"


def test_workspace_that_is_not_a_directory_fails_closed(tmp_path: Path) -> None:
    session = NativeSession(
        _spec(tmp_path / "does-not-exist"),
        config=_config(),
        provider_factory=lambda m, c: _ScriptedProvider([]),
    )
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.ERROR
    assert outcome.error_code == "INTERNAL"


# ---------------------------------------------------------------------------
# A01-A6 / D3：权限 × 审批模式 → 策略表
# ---------------------------------------------------------------------------


def _describe(
    policy: ApprovalPolicy,
) -> tuple[str, list[tuple[str | None, str | None, str | None, str]]]:
    return (
        policy.mode,
        [(rule.tool, rule.category, rule.command_pattern, rule.effect) for rule in policy.rules],
    )


def test_policy_table() -> None:
    """D3 的可执行真值表（顺序也是契约：L2 的 push-origin 允许排在兜底允许之前）。"""
    deny_l0 = [
        ("fs.write", None, None, "deny"),
        ("fs.patch", None, None, "deny"),
        ("exec.run", None, None, "deny"),
    ]
    assert _describe(policy_for("L0", "ask")) == ("ask", deny_l0)
    assert _describe(policy_for("L0", "auto")) == ("auto", deny_l0)
    assert _describe(policy_for("L0", "never")) == ("never", deny_l0)

    for mode in ("never", "ask"):
        assert _describe(policy_for("L1", mode)) == (mode, [])
    assert _describe(policy_for("L1", "auto")) == (
        "auto",
        [(None, "fs", None, "always_allow"), ("exec.run", None, None, "always_allow")],
    )

    push = ("exec.run", None, r"(?:^|\s)git\s+push\s+origin(?:\s|$)", "always_allow")
    assert _describe(policy_for("L2", "ask")) == ("ask", [push])
    assert _describe(policy_for("L2", "never")) == ("never", [push])
    assert _describe(policy_for("L2", "auto")) == (
        "auto",
        [
            push,
            (None, "fs", None, "always_allow"),
            ("exec.run", None, None, "always_allow"),
        ],
    )
    assert _describe(policy_for("L2+", "auto")) == (
        "auto",
        [(None, "fs", None, "always_allow"), ("exec.run", None, None, "always_allow")],
    )


def test_unknown_permission_and_mode_fail_closed() -> None:
    """表外的权限级别 → `never` 且无规则（R05 的 never 连只读也拒）。"""
    assert _describe(policy_for("L3", "auto")) == ("never", [])
    assert _describe(policy_for(None, "auto")) == ("never", [])
    # 表外的审批模式退回 ask（DDL 默认），而不是 auto。
    assert policy_for("L1", "sometimes").mode == "ask"


def _tool_call(name: str, arguments: dict[str, Any], descriptor_provider: Any) -> ToolCall:
    descriptor = next(d for d in descriptor_provider.descriptors() if d.name == name)
    return ToolCall(
        call_id="call_1",
        name=name,
        arguments=json.dumps(arguments),
        input=arguments,
        tool=descriptor,
    )


def _gate_decision(
    policy: ApprovalPolicy, name: str, arguments: dict[str, Any], workspace: Path
) -> str:
    from postel_studio.runtime.tools.registry import ToolRegistry
    from postel_studio.runtime.tools.workspace import approval_path_resolver

    async def sink(entry: object) -> None:
        return None

    registry = ToolRegistry(workspace, audit=sink)  # type: ignore[arg-type]
    gate = RuleApprovalGate(resolver=approval_path_resolver(workspace))
    return gate.evaluate(_tool_call(name, arguments, registry), policy)


def test_l0_bot_cannot_write_end_to_end(workspace: Path) -> None:
    """L0 = 只读：即使 `auto`，写入也被拒绝，文件绝不出现。"""
    session, _provider = _session(
        workspace,
        [_write_script(), canonical_script()],
        permission="L0",
    )
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.END_TURN, "被拒绝的工具调用不终止 run（模型可恢复）"
    assert not (workspace / "hello.txt").exists(), "L0 的写调用绝不能落地"
    denials = [e for e in outcome.events if isinstance(e, ToolDoneEvent) and e.state == "denied"]
    assert len(denials) == 1


def test_auto_mode_writes_the_worktree(workspace: Path) -> None:
    """L1 + auto：写入真的落到**本 run 的**工作区，并被审计。"""
    session, provider = _session(workspace, [_write_script(), canonical_script()])
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.END_TURN
    assert (workspace / "hello.txt").read_text(encoding="utf-8") == "hi"
    # provider 收到了注册表描述的工具面，模型来自组合根（不是 Bot 的 acp-legacy）。
    first = provider.calls[0]
    assert first.model.provider == "openai_chat"
    assert {tool.name for tool in first.tools} >= {"fs.read", "fs.write", "exec.run"}


def test_l2_origin_push_is_explicitly_allowed_but_other_networks_are_not(workspace: Path) -> None:
    """R05 A6：只有显式 command 允许才开网；`git push origin` 是 L2 的那一条。"""
    allowed = _gate_decision(
        policy_for("L2", "auto"), "exec.run", {"argv": ["git", "push", "origin", "main"]}, workspace
    )
    assert allowed == "always_allow"
    foreign = _gate_decision(
        policy_for("L2", "auto"), "exec.run", {"argv": ["git", "push", "evil", "main"]}, workspace
    )
    assert foreign == "deny"


def test_ask_mode_parks_and_times_out_cancelled(workspace: Path) -> None:
    """`ask` 没有消费者 → park 超时 → run cancelled；工具绝不执行（A01 B8 / R05 A5）。"""
    session, _provider = _session(
        workspace,
        [_write_script(), canonical_script()],
        permission="L1",
        approval_mode="ask",
        approval_timeout_seconds=0.05,
    )
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.CANCELLED
    assert any(isinstance(event, AskEvent) for event in outcome.events)
    assert not (workspace / "hello.txt").exists()


# ---------------------------------------------------------------------------
# A01-A3：事件流 → RunOutcome，以及取消语义
# ---------------------------------------------------------------------------


def test_fake_provider_run_streams_events_end_to_end(workspace: Path) -> None:
    """一条 prompt 的事件流顺序：run.started → 文本 → 工具 → 恰好一个 terminal。"""
    session, _provider = _session(workspace, [_write_script(), canonical_script()])
    outcome = session.prompt()
    kinds = [type(event).__name__ for event in outcome.events]
    assert kinds[0] == "RunStartedEvent"
    assert "TextDeltaEvent" in kinds
    assert "ToolStartedEvent" in kinds
    assert "ToolDoneEvent" in kinds
    assert kinds[-1] == "RunDoneEvent"
    assert kinds.count("RunDoneEvent") == 1, "恰好一个 terminal（R03 的硬约束）"
    assert outcome.text == "fake reply"
    assert outcome.error_code is None


def test_tool_calls_and_denials_reach_the_audit_sink(workspace: Path, state_home: Path) -> None:
    """R04 的 AuditSink 与 gate 拒绝都写审计；`audit.list` 读得到（source=runtime）。"""
    session, _provider = _session(workspace, [_write_script(), canonical_script()], permission="L0")
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.END_TURN
    rows = [row for row in read_audit() if row.get("source") == "runtime"]
    assert {row["effect"] for row in rows} == {"DENY"}, rows
    assert all(row["tool"] == "fs.write" for row in rows)


def test_audit_file_failure_does_not_kill_the_run(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计文件写不进去：内存 seam 仍记录，run 照常成功（A01 B12 / D7）。"""

    def broken(_record: dict[str, object]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("postel_studio.runner.state_paths.append_audit", broken)
    session, _provider = _session(workspace, [_write_script(), canonical_script()])
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.END_TURN
    assert (workspace / "hello.txt").exists()


def test_cancel_before_prompt_never_calls_provider(workspace: Path) -> None:
    provider = _ScriptedProvider([canonical_script()])
    session, _ = _session(workspace, [], provider=provider)
    session.cancel()
    outcome = session.prompt()
    assert outcome.stop_reason == run_spec.CANCELLED
    assert provider.calls == [], "取消发生在开始前：绝不联系模型"


# ---------------------------------------------------------------------------
# A01-A4 / B7：缺 executor/park 时 R03 的 fail-closed（A01 依赖的既有语义）
# ---------------------------------------------------------------------------


def test_missing_executor_and_park_fail_closed(workspace: Path) -> None:
    """没有 executor/park 的 runtime：工具被拒（denied），run 仍以恰好一个 terminal 收场。"""
    import asyncio

    provider = _ScriptedProvider([_write_script(), canonical_script()])
    runtime = LoopRuntime(provider)  # 无 executor / gate / park

    async def collect() -> list[object]:
        request = _run_request(workspace)
        return [event async for event in runtime.run(request)]

    events = asyncio.run(collect())
    denials = [e for e in events if isinstance(e, ToolDoneEvent) and e.state == "denied"]
    assert len(denials) == 1
    assert not (workspace / "hello.txt").exists()
    assert sum(isinstance(e, (RunDoneEvent, RunCancelledEvent)) for e in events) == 1


def _run_request(workspace: Path) -> Any:
    from postel_studio.runtime.contract import Limits, Message, ModelRef, RunRequest, WorkspaceRef

    return RunRequest(
        run_id="run_x",
        thread_id="thread_x",
        bot_id="bot_x",
        model=ModelRef(provider="openai_chat", model_id="test-model"),
        system_prompt="",
        messages=(Message(role="user", content="go"),),
        tools=(),
        limits=Limits(
            max_turns=3, max_tokens=10_000, wall_clock_seconds=30.0, max_tool_output_bytes=4096
        ),
        approval_policy=ApprovalPolicy(mode="ask"),
        workspace=WorkspaceRef(path=str(workspace), branch=""),
    )


# ---------------------------------------------------------------------------
# kernel 路径：dispatch → NativeSession → 真工作区（不经过 HTTP）
# ---------------------------------------------------------------------------


def test_kernel_dispatch_runs_through_the_native_session(state_home: Path, tmp_path: Path) -> None:
    """`Orchestrator.dispatch` + 真 `NativeSessionFactory`：任务成功、文件落盘、会话是原生的。"""
    from postel_studio.api.bots import BotService
    from postel_studio.api.repository import RepositoryService
    from postel_studio.orchestrator import EventHub, Orchestrator
    from postel_studio.storage.db import BotStore, LeaseStore, RepoStore, TaskStore
    from tests.test_dispatch import FakeAcquirer, NoCandidateMaker

    with RepoStore() as repos, BotStore() as bots, TaskStore() as tasks, LeaseStore() as leases:
        from tests.test_dispatch import _init_repo

        repo = _init_repo(tmp_path / "repo")
        repo_id = RepositoryService(repos).bind({"path": str(repo)})["repoId"]
        assert isinstance(repo_id, str)
        BotService(bots, repos).create({"repoId": repo_id, "name": "builder"})
        bot_id = f"{repo_id}/builder"
        # D04 的 update RPC（settings/U lane）还没落地：这里直接改 v10 行，模拟用户把审批模式
        # 设为 auto——否则默认的 ask 会让工具调用 park 到超时（那是 B8 的用例，不是这条）。
        with bots._conn:
            bots._conn.execute("UPDATE bots SET approval_mode='auto' WHERE bot_id=?", (bot_id,))
        acquirer = FakeAcquirer(tmp_path / "worktrees")
        scripted = _ScriptedProvider([_write_script(), canonical_script()])
        factory = NativeSessionFactory(_config(), provider_factory=lambda model, config: scripted)
        orchestrator = Orchestrator(
            bots,
            tasks,
            leases,
            acquirer,
            NoCandidateMaker(),
            EventHub(),
            session_factory=factory,
        )
        payload = orchestrator.dispatch({"botId": bot_id, "prompt": "写一个 hello.txt"})
        task_id = str(payload["taskId"])
        try:
            import time

            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                task = tasks.get(task_id)
                if task is not None and task.state in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.01)
            assert task is not None
            assert task.state == "succeeded", task.error_code
            raw_path = acquirer.calls[0]["path"]
            assert isinstance(raw_path, str)
            worktree = Path(raw_path)
            assert (worktree / "hello.txt").read_text(encoding="utf-8") == "hi"
        finally:
            assert orchestrator.wait_idle(timeout=10.0)


def test_gate_decisions_for_read_only_tools_are_low_risk(workspace: Path) -> None:
    """`auto` 下只读工具直接放行（R05 的 risk=low 代理），不需要任何规则。"""
    allowed = _gate_decision(policy_for("L1", "auto"), "fs.read", {"path": "README.md"}, workspace)
    assert allowed == "always_allow"
    never = _gate_decision(policy_for("L1", "never"), "fs.read", {"path": "README.md"}, workspace)
    assert never == "deny", "R05：never 连只读也要显式允许"


def test_run_audit_keeps_entries_in_memory() -> None:
    """RunAudit 同时是 R04 的 AuditSink（内存条目）与 S16 的 audit.jsonl 写入方。"""

    import asyncio

    from postel_studio.runtime.tools.types import AuditEntry

    audit = RunAudit(bot_id="b", permission="L1", write_file=False)
    entry = AuditEntry(
        kind="tool_call",
        tool="fs.read",
        call_id="c1",
        args_hash="h",
        state="ok",
        result_bytes=1,
        truncated=False,
        duration_ms=1,
    )
    asyncio.run(audit.record(entry))
    assert audit.entries == [entry]
    assert audit.denials == []


__all__: Final = []
