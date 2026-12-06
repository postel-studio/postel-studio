"""U05-S20 · 聊天审批卡 →「查看提交」：载荷、卡片三态、导航与「两个决定不是一件事」。

三块证据，各证一件不同的事：

1. **生产者**（真 `RunsService` + 真 store + 真 R05 gate/park，注入假 `RunFactory` 与假
   `submission_link`）：审批发生时载荷只带它真的知道的两个字段——`repoId`（run 的检出）与
   `submissionId`（该 Bot 的活跃工作流上**已经存在**的活跃提交，没有就是 `null`）。记忆目录里
   的 run 连 lookup 都不该调用（没有 repo 就没有工作流可问）。
2. **重放**：同一份事实写进持久化的 `ask` 行，`protocol_events.live_frame` 从行里读回——
   直播帧与重放帧逐字段相等，刷新之后卡片上的入口不会消失。
3. **卡片**（页面文本契约 + 纯函数求值）：`approvalNavTarget` 是唯一决定「进哪一页」的地方，
   用 node 求值三种载荷；`submissionId: null` 永远得不到 `submission` 入口，两者都没有时
   得到 `null`（渲染器因此**不画按钮**）。

浏览器里的真卡片（真 provider + 真提交页）由 `tools/acceptance/u05_submission.mjs` 的
`from-chat` 段证明；这里证的是它的数据与决策面。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from postel_studio.api.protocol_events import event_entry
from postel_studio.api.runs import RunSpec
from postel_studio.domain.models import Repo
from postel_studio.domain.workspaces import WorkspaceSelection
from postel_studio.runtime.approvals import InMemoryApprovalPark, RuleApprovalGate
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    Limits,
    ModelRef,
    RunRequest,
    ToolDescriptor,
    WorkspaceRef,
)
from postel_studio.runtime.fake import canonical_script, tool_call_script
from postel_studio.runtime.loop import LoopRuntime
from postel_studio.runtime.tools import ToolRegistry
from postel_studio.storage.db import RepoStore
from postel_studio.storage.paths import bot_memory_dir_for_id
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.web import assets
from tests.d04_util import D04Env, git_repo, make_bot, make_thread, new_env, wait_until
from tests.runtime_tools_util import RecordingSink, ScriptedProvider

#: 12 lowercase hex: the shape a repo id has. The producer never reads the repo, so the value only
#: has to survive the trip (the lookup fake owns what it returns).
REPO_ID = "a1b2c3d4e5f6"
SUBMISSION_ID = "sub_01J8ZQ4V6M3V9W2K5X8T7Y6B4C"


def _dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


# ---------------------------------------------------------------------------
# 真 R05 的审批门 + 一个脚本化 provider：一次 fs.write 停在 ask 上
# ---------------------------------------------------------------------------


class _ApprovalFactory:
    """The injected `RunFactory` seam: real R05 gate/park, real R04 registry, scripted model."""

    def __init__(self) -> None:
        self.sink = RecordingSink()

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        provider = ScriptedProvider(
            [
                tool_call_script(
                    name="fs.write",
                    arguments='{"path": "out.txt", "content": "approved"}',
                ),
                canonical_script(),
            ]
        )
        registry = ToolRegistry(spec.workspace_path, audit=self.sink)
        runtime = LoopRuntime(provider, executor=registry, gate=RuleApprovalGate(), park=spec.park)
        return runtime, _approval_request_for(spec, registry.descriptors())


def _approval_request_for(spec: RunSpec, tools: tuple[ToolDescriptor, ...]) -> RunRequest:
    return RunRequest(
        run_id=spec.run_id,
        thread_id=spec.thread_id,
        bot_id=spec.bot_id,
        model=ModelRef(provider=spec.provider, model_id=spec.model),
        system_prompt=spec.system_prompt,
        messages=spec.history,
        tools=tools,
        limits=Limits(
            max_turns=10,
            max_tokens=10_000,
            wall_clock_seconds=60.0,
            max_tool_output_bytes=4096,
            max_subagent_depth=1,
        ),
        approval_policy=ApprovalPolicy(mode="ask"),
        workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
    )


def _resolver(repo_id: str | None, world: dict[str, str | None]):
    """`WorkspaceResolver`'s shape; `None` means the Bot stands in its memory root."""

    def resolve(bot_id: str, ladder: str, run_id: str) -> WorkspaceSelection | None:
        if repo_id is None:
            return None
        memory = str(bot_memory_dir_for_id(bot_id))
        return WorkspaceSelection(
            bot_id=bot_id,
            worktree_id=world["worktree_id"],
            repo_id=repo_id,
            path=str(world["repo_path"]),
            branch="bot/builder/ws_u05s20",
            memory_path=memory,
            level=ladder,
        )

    return resolve


def _bind_repo(repo_path: str, bot_id: str) -> str:
    """Real `repos` row + real `worktrees` row, so the run's `workspace_worktree_id` FK holds."""
    repos = RepoStore()
    worktrees = WorktreeStore()
    try:
        repos.upsert(
            Repo(
                repo_id=REPO_ID,
                path=repo_path,
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
                origin_hash=None,
            )
        )
        record = worktrees.insert(
            repo_id=REPO_ID,
            bot_id=bot_id,
            path=repo_path,
            branch="bot/builder/ws_u05s20",
            base_sha="0" * 40,
            state="ready",
            lease_run_id=None,
            now=time.time(),
        )
        return record.worktree_id
    finally:
        repos.close()
        worktrees.close()


def _parked(
    state_home: Path,
    *,
    repo_id: str | None,
    link: Callable[[str, str], str | None],
) -> tuple[D04Env, str, str, str, list[tuple[str, str]]]:
    """Start one real run that parks on `ask`; return (env, bot, thread, run, link calls)."""
    calls: list[tuple[str, str]] = []

    def lookup(found_repo: str, found_bot: str) -> str | None:
        calls.append((found_repo, found_bot))
        return link(found_repo, found_bot)

    world: dict[str, str | None] = {
        "repo_path": str(git_repo(state_home / "proj-u05s20")) if repo_id is not None else "",
        "worktree_id": None,
    }
    park = InMemoryApprovalPark()
    environment = new_env(
        scripts=[],
        factory=_ApprovalFactory(),
        sync_spawn=False,
        park=park,
        workspace_resolver=_resolver(repo_id, world),
        submission_link=lookup,
    )
    bot_id = make_bot(environment, "builder")
    if repo_id is not None:
        world["worktree_id"] = _bind_repo(str(world["repo_path"]), bot_id)
    thread_id = make_thread(environment, bot_id)
    run = _dict(environment.runs.send({"threadId": thread_id, "body": "write it"})["run"])
    wait_until(lambda: bool(environment.publisher.payloads("approval.requested")), timeout=5.0)
    return environment, bot_id, thread_id, str(run["runId"]), calls


def _asked(environment: D04Env) -> dict[str, object]:
    return _dict(environment.publisher.payloads("approval.requested")[0])


# ---------------------------------------------------------------------------
# 1 · 生产者：三种情形，字段值与 null
# ---------------------------------------------------------------------------


def test_submission_exists_the_payload_carries_repo_and_submission(state_home: Path) -> None:
    environment, bot_id, _thread_id, _run_id, calls = _parked(
        state_home, repo_id=REPO_ID, link=lambda repo, bot: SUBMISSION_ID
    )
    try:
        asked = _asked(environment)
        assert asked["repoId"] == REPO_ID
        assert asked["submissionId"] == SUBMISSION_ID
        # The lookup is asked about **this run's** repo and Bot, not about anything else.
        assert calls == [(REPO_ID, bot_id)]
    finally:
        environment.close()


def test_repo_without_a_submission_carries_repo_and_null(state_home: Path) -> None:
    environment, _bot_id, _thread_id, _run_id, calls = _parked(
        state_home, repo_id=REPO_ID, link=lambda repo, bot: None
    )
    try:
        asked = _asked(environment)
        # Both keys exist (a client does not have to tell "old kernel" from "nothing there")…
        assert "submissionId" in asked and asked["submissionId"] is None
        assert asked["repoId"] == REPO_ID
        # …and the run really did ask: an empty answer is a fact, not a skipped call.
        assert calls == [(REPO_ID, _bot_id)]
    finally:
        environment.close()


def test_memory_root_run_carries_neither_and_never_asks(state_home: Path) -> None:
    environment, _bot_id, _thread_id, _run_id, calls = _parked(
        state_home, repo_id=None, link=lambda repo, bot: SUBMISSION_ID
    )
    try:
        asked = _asked(environment)
        assert asked["repoId"] is None and asked["submissionId"] is None
        # No repo → no workstream to ask about. A lookup here could only guess.
        assert calls == []
    finally:
        environment.close()


# ---------------------------------------------------------------------------
# 2 · 持久化与重放：直播帧 == thread.events 的帧
# ---------------------------------------------------------------------------


def test_ask_event_persists_the_context_and_replay_matches_the_live_frame(state_home: Path) -> None:
    environment, _bot_id, thread_id, _run_id, _calls = _parked(
        state_home, repo_id=REPO_ID, link=lambda repo, bot: SUBMISSION_ID
    )
    try:
        rows = [row for row in environment.store.list_events(thread_id) if row.type == "ask"]
        assert len(rows) == 1, [row.type for row in environment.store.list_events(thread_id)]
        stored = _dict(rows[0].payload)
        assert stored["repo_id"] == REPO_ID
        assert stored["submission_id"] == SUBMISSION_ID
        # The replay frame is read back from the row and equals what the subscriber received.
        entry = _dict(event_entry(rows[0]))
        frame = _dict(entry["frame"])
        asked = _asked(environment)
        assert frame["repoId"] == asked["repoId"] == REPO_ID
        assert frame["submissionId"] == asked["submissionId"] == SUBMISSION_ID
        assert frame["approvalId"] == asked["approvalId"]
    finally:
        environment.close()


def test_replay_of_an_old_ask_row_without_the_keys_yields_nulls() -> None:
    """Rows from before this slice have no keys; replay must not invent one."""
    from postel_studio.api.protocol_store import EventRow

    row = EventRow(
        event_id="evt_1",
        thread_id="thr_1",
        seq=3,
        run_id="run_1",
        type="ask",
        payload={
            "type": "ask",
            "run_id": "run_1",
            "thread_id": "thr_1",
            "call_id": "c1",
            "question": "run fs.write?",
            "tool": "fs.write",
            "risk": "low",
            "approval_id": "apr_1",
        },
        created_at=10.0,
    )
    frame = _dict(_dict(event_entry(row))["frame"])
    assert frame["repoId"] is None and frame["submissionId"] is None


# ---------------------------------------------------------------------------
# 3 · 卡片：纯函数三态 + 渲染器只在有目标时画按钮
# ---------------------------------------------------------------------------


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不在 PATH 上；卡片入口的纯函数求值需要 node≥18")
    return node


def _approval_nav_target(body: str) -> Any:
    """Evaluate the page's real `approvalNavTarget` over three payloads, in node."""
    cases = [
        {"submissionId": SUBMISSION_ID, "repoId": REPO_ID},
        {"submissionId": None, "repoId": REPO_ID},
        {"submissionId": None, "repoId": None},
        {"submissionId": SUBMISSION_ID, "repoId": None},
    ]
    script = "\n".join(
        [
            body,
            "const cases = " + json.dumps(cases) + ";",
            "console.log(JSON.stringify(cases.map((data) => approvalNavTarget(data))));",
        ]
    )
    result = subprocess.run(
        [_node(), "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _page() -> str:
    return assets.INDEX_HTML


def _function_body(source: str, name: str) -> str:
    """`function name(...) { ... }` from the page, including the braces (the JS is hand-written)."""
    match = re.search(rf"\n  function {re.escape(name)}\([^)]*\) \{{.*?\n  \}}\n", source, re.S)
    assert match is not None, f"页面里找不到函数 {name}"
    return match.group(0)


def test_approval_nav_target_is_the_single_three_state_decision() -> None:
    source = _page()
    body = _function_body(source, "approvalNavTarget")
    targets = _approval_nav_target(body)
    assert targets[0] == {
        "kind": "submission",
        "submissionId": SUBMISSION_ID,
        "repoId": REPO_ID,
    }, targets[0]
    assert targets[1] == {"kind": "repo", "submissionId": "", "repoId": REPO_ID}, targets[1]
    # Neither → no target at all: the renderer's `if (navTarget)` is the only gate.
    assert targets[2] is None, targets[2]
    # An id with no repo cannot be navigated to (the first step is "select the repo"): no entry.
    assert targets[3] is None, targets[3]


def test_renderer_draws_the_action_only_when_there_is_a_target() -> None:
    source = _page()
    render = _function_body(source, "renderApproval")
    # The button is created inside `if (navTarget) {` — no branch creates one otherwise.
    assert "var navTarget = approvalNavTarget(data);" in render
    assert "if (navTarget) {" in render
    assert render.count("查看提交") == 2  # the two exact labels, one per kind
    assert "link.dataset.approvalNav = navTarget.kind;" in render
    # After a decision the entry must survive: only decision buttons are removed.
    settle = _function_body(source, "clearApprovalDecisions")
    assert "if (!buttons[i].dataset.approvalNav)" in settle
    assert "clearApprovalDecisions(card);" in _function_body(source, "settleApproval")


def test_navigation_reuses_the_pages_own_entries() -> None:
    source = _page()
    nav = _function_body(source, "chatOpenSubmissionTarget")
    # 1) select the repo through the rail row (the one "select a repo" entry)…
    assert "rows[i].dataset.railRepoId" in nav and "row.click();" in nav
    # 2) …then the submission page's own opener; the repo-level entry is the Pull requests tab.
    assert "u05Open(String(submissionId))" in nav
    assert 'applyRepoTab("pulls")' in nav
    # No second navigation mechanism: no location/hash/history invention.
    assert "location" not in nav and "hash" not in nav and "history." not in nav
    # And the card really calls it.
    assert "chatOpenSubmissionTarget(navTarget.repoId, navTarget.submissionId)" in _function_body(
        source, "renderApproval"
    )


def test_the_card_says_which_decision_it_reports() -> None:
    """U05s20 §2.1/§2.2: the approved thing is the tool call; the review verdict is elsewhere."""
    source = _page()
    render = _function_body(source, "renderApproval")
    assert "这是工具调用的审批；提交 #" in render
    assert "的评审结论在提交页。" in render
    assert "这是工具调用的审批；这个仓库的提交列表在 Pull requests。" in render
    # It never claims the review decision: those strings belong to the submission page.
    assert "通过评审" not in _function_body(source, "renderApproval")
