"""D04 test scaffolding (not collected: no ``test_`` prefix).

The D04 suites are service-level contract tests over a **real** SQLite file, a real temporary
`POSTEL_HOME`, a real `LoopRuntime` + R02 `FakeProvider`, and the real R04 tool registry where a
tool round trip is exercised. Only two things are in-test doubles:

* :class:`RecordingPublisher` — the other side of the injected `EventPublisher` seam (nothing to
  run; it records what the executor published **and** what was persisted at that moment, which is
  how the persist-before-publish rule is checked);
* :class:`ScriptedRunFactory` — the injected `RunFactory` seam (A01's job in production). It builds
  the real loop with scripted provider data.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from postel_studio.api.bots import BotService
from postel_studio.api.protocol_rpc import (
    BotsService,
    FoldersService,
    GroupsService,
    ThreadsService,
)
from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.api.runs import DEFAULT_LIMITS, RunFactory, RunSpec, RunsService
from postel_studio.domain.protocol import Settings
from postel_studio.runtime.approvals import InMemoryApprovalPark
from postel_studio.runtime.contract import (
    ApprovalEffect,
    ApprovalMode,
    ApprovalPolicy,
    ModelRef,
    RunRequest,
    WorkspaceRef,
)
from postel_studio.runtime.fake import FakeProvider, FakeStep
from postel_studio.runtime.loop import LoopRuntime, ToolCall, ToolExecutor
from postel_studio.storage.db import BotStore, RepoStore, TaskStore


class RecordingPublisher:
    """Records `(topic, data)` and a snapshot of the persisted events **at publish time**."""

    def __init__(self, store: ProtocolStore) -> None:
        self._store = store
        self.frames: list[tuple[str, dict[str, object]]] = []
        self.persisted_at_publish: list[list[str]] = []

    def publish(self, topic: str, data: dict[str, object]) -> None:
        thread_id = data.get("threadId")
        persisted: list[str] = []
        if isinstance(thread_id, str):
            persisted = [event.type for event in self._store.list_events(thread_id)]
        self.frames.append((topic, data))
        self.persisted_at_publish.append(persisted)

    def topics(self) -> list[str]:
        return [topic for topic, _ in self.frames]

    def payloads(self, topic: str) -> list[dict[str, object]]:
        return [data for name, data in self.frames if name == topic]


@dataclass
class AllowAllGate:
    """R03's `ApprovalGate` seam: R05 not merged, so the real gate is not available.

    `always_allow` is the only effect that executes in R03 (D5); a test that wants a **real** R04
    tool round trip has to provide the allow decision the real gate would make.
    """

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        return "always_allow"


@dataclass
class ScriptedRunFactory:
    """Build a real `LoopRuntime` around a scripted provider; one script per run."""

    scripts: list[tuple[FakeStep, ...]]
    executor_factory: Callable[[RunSpec], ToolExecutor | None] | None = None
    gate: object | None = None

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        script = self.scripts.pop(0) if len(self.scripts) > 1 else self.scripts[0]
        executor = None if self.executor_factory is None else self.executor_factory(spec)
        runtime = LoopRuntime(
            FakeProvider(script=script),
            executor=executor,
            gate=cast(Any, self.gate),
        )
        request = RunRequest(
            run_id=spec.run_id,
            thread_id=spec.thread_id,
            bot_id=spec.bot_id,
            model=ModelRef(provider=spec.provider, model_id=spec.model),
            system_prompt=spec.system_prompt,
            messages=spec.history,
            tools=(),
            limits=DEFAULT_LIMITS,
            approval_policy=ApprovalPolicy(mode=cast(ApprovalMode, spec.approval_mode), rules=()),
            workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
        )
        return runtime, request


@dataclass
class D04Env:
    store: ProtocolStore
    bots: BotStore
    repos: RepoStore
    tasks: TaskStore
    settings: SettingsStore
    publisher: RecordingPublisher
    runs: RunsService
    threads: ThreadsService
    bots_rpc: BotsService
    folders: FoldersService
    groups: GroupsService
    legacy_bots: BotService

    def close(self) -> None:
        for item in (self.store, self.bots, self.repos, self.tasks):
            item.close()


def new_env(
    *,
    scripts: list[tuple[FakeStep, ...]] | None = None,
    factory: RunFactory | None = None,
    sync_spawn: bool = True,
    settings: Settings | None = None,
    store: ProtocolStore | None = None,
    park: InMemoryApprovalPark | None = None,
    workspace_resolver: object | None = None,
    workspace_release: object | None = None,
    submission_link: object | None = None,
) -> D04Env:
    """Construct the D04 services over the current `POSTEL_HOME` (real state.db)."""
    protocol_store = store or ProtocolStore()
    bots = BotStore()
    repos = RepoStore()
    tasks = TaskStore()
    settings_store = SettingsStore()
    settings_store.write(
        settings or Settings(default_provider="openai_chat", default_model="test-model")
    )
    publisher = RecordingPublisher(protocol_store)
    run_factory = factory or ScriptedRunFactory(scripts=scripts or [])
    runs = RunsService(
        protocol_store,
        bots,
        settings_store,
        publisher=publisher,
        factory=run_factory,
        spawn=(lambda target: target()) if sync_spawn else None,
        park=park,
        # V09 (issue #127): the pointer read at run construction + the terminal lease release.
        workspace_resolver=workspace_resolver,  # type: ignore[arg-type]
        workspace_release=workspace_release,  # type: ignore[arg-type]
        # U05-S20：审批卡载荷里的提交上下文（组合根在 app.py 里注入；测试注入固定答案）。
        submission_link=submission_link,  # type: ignore[arg-type]
    )
    threads = ThreadsService(protocol_store, bots, repos)
    legacy = BotService(bots, repos)
    bots_rpc = BotsService(protocol_store, bots, repos, legacy, settings=settings_store)
    return D04Env(
        store=protocol_store,
        bots=bots,
        repos=repos,
        tasks=tasks,
        settings=settings_store,
        publisher=publisher,
        runs=runs,
        threads=threads,
        bots_rpc=bots_rpc,
        folders=FoldersService(protocol_store, bots),
        groups=GroupsService(protocol_store, bots),
        legacy_bots=legacy,
    )


def make_bot(env: D04Env, name: str = "builder") -> str:
    """Create a global Bot and return its id (real store + real memory space)."""
    payload = env.bots_rpc.create({"name": name})
    bot_id = payload["botId"]
    assert isinstance(bot_id, str)
    return bot_id


def make_thread(env: D04Env, bot_id: str, *, title: str | None = None) -> str:
    params: dict[str, object] = {"kind": "bot", "botId": bot_id}
    if title is not None:
        params["title"] = title
    thread_id = env.threads.create(params)["threadId"]
    assert isinstance(thread_id, str)
    return thread_id


def git_repo(path: Path, *, filename: str = "README.md", text: str = "# demo\n") -> Path:
    """Create a real git repository with one commit (literal argv, no shell)."""
    git = shutil.which("git")
    assert git is not None, "D04 repo tests need a real git executable"
    path.mkdir(parents=True, exist_ok=True)
    _git(git, path, "init", "-q", "--initial-branch=main")
    (path / filename).write_text(text, encoding="utf-8")
    _git(git, path, "add", filename)
    _git(
        git,
        path,
        "-c",
        "user.name=D04 Test",
        "-c",
        "user.email=d04@example.test",
        "commit",
        "-q",
        "-m",
        "initial",
    )
    return path


def _git(git: str, root: Path, *args: str) -> str:
    result = subprocess.run(
        [git, "-C", str(root), *args],
        shell=False,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    """Poll a synchronous predicate (used for runs on a real worker thread)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not reached before the timeout")


def drain(coroutine: object) -> object:
    """Run one coroutine to completion (no pytest-asyncio dependency in this project)."""
    return asyncio.run(coroutine)  # type: ignore[arg-type]
