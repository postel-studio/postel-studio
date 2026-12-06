"""R05 · the permission gate, the approval rules and the parking channel (doc 16 §5).

These are the **unit** tests: the gate is evaluated directly (no loop, no tools) and the parking
channel is driven through its one-shot state machine. The end-to-end proof through the real R03 loop
and the real R04 registry lives in ``tests/test_runtime_approvals_loop.py``.

Everything here is the real implementation — the only in-test doubles are the two *seams* the gate
consumes from outside: a recording ``ApprovalStore`` (the persistence side R06/R08 wire) and a
``clock``. Path resolution is R04's real ``resolve_workspace_path`` (through the composition-root
helper), so the glob tests exercise the same confinement the tools use.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import json
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from postel_studio.runtime.approvals import (
    DANGEROUS_EXECUTABLES,
    ApprovalAbortedError,
    ApprovalDecision,
    ApprovalError,
    ApprovalRequest,
    ApprovalTimeoutError,
    InMemoryApprovalPark,
    RuleApprovalGate,
    UnknownApprovalError,
    approval_id_for,
    approval_question,
    executable_name,
    is_dangerous_command,
    is_network_command,
)
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    ApprovalRule,
    RunRequest,
    ToolDescriptor,
)
from postel_studio.runtime.tools import DENIED_EXECUTABLES, approval_path_resolver
from tests.runtime_util import make_request

REPO_ROOT = Path(__file__).resolve().parents[1]
APPROVALS_SOURCE = REPO_ROOT / "src" / "postel_studio" / "runtime" / "approvals.py"

# Descriptors mirroring R04 D3's metadata table exactly; the gate consumes nothing else.
FS_READ = ToolDescriptor(
    name="fs.read",
    description="read",
    input_schema={},
    category="fs",
    risk="low",
    idempotent=True,
    timeout_ms=5000,
    max_output_bytes=65536,
    source="native",
)
FS_WRITE = ToolDescriptor(
    name="fs.write",
    description="write",
    input_schema={},
    category="fs",
    risk="medium",
    idempotent=True,
    timeout_ms=5000,
    max_output_bytes=262144,
    source="native",
)
FS_PATCH = ToolDescriptor(
    name="fs.patch",
    description="patch",
    input_schema={},
    category="fs",
    risk="medium",
    idempotent=False,
    timeout_ms=5000,
    max_output_bytes=262144,
    source="native",
)
EXEC_RUN = ToolDescriptor(
    name="exec.run",
    description="exec",
    input_schema={},
    category="exec",
    risk="high",
    idempotent=False,
    timeout_ms=30000,
    max_output_bytes=65536,
    source="native",
)
GIT_STATUS = ToolDescriptor(
    name="git.status",
    description="status",
    input_schema={},
    category="git",
    risk="low",
    idempotent=True,
    timeout_ms=5000,
    max_output_bytes=65536,
    source="native",
)
ALL_DESCRIPTORS = (FS_READ, FS_WRITE, FS_PATCH, EXEC_RUN, GIT_STATUS)


@dataclass(frozen=True, slots=True, kw_only=True)
class Call:
    """The structural ``ToolCallView`` the gate consumes (R03's ``ToolCall`` satisfies it)."""

    call_id: str
    name: str
    input: dict[str, Any]
    tool: ToolDescriptor | None


def call_for(descriptor: ToolDescriptor, **arguments: Any) -> Call:
    return Call(call_id="call-1", name=descriptor.name, input=dict(arguments), tool=descriptor)


def fs_read_call(**arguments: Any) -> Call:
    return call_for(FS_READ, **arguments)


def fs_write_call(**arguments: Any) -> Call:
    return call_for(FS_WRITE, **arguments)


def exec_call(*argv: str, cwd: str | None = None) -> Call:
    arguments: dict[str, Any] = {"argv": list(argv)}
    if cwd is not None:
        arguments["cwd"] = cwd
    return call_for(EXEC_RUN, **arguments)


def policy(mode: str, *rules: ApprovalRule) -> ApprovalPolicy:
    return ApprovalPolicy(mode=mode, rules=rules)  # type: ignore[arg-type]


def allow(**selectors: Any) -> ApprovalRule:
    return ApprovalRule(effect="always_allow", **selectors)


def require(**selectors: Any) -> ApprovalRule:
    return ApprovalRule(effect="require_approval", **selectors)


def deny_rule(**selectors: Any) -> ApprovalRule:
    return ApprovalRule(effect="deny", **selectors)


def worktree(tmp_path: Path) -> Path:
    """A real directory to bind the R04 path resolver to (files need not exist)."""
    root = tmp_path / "worktree"
    root.mkdir()
    return root


def request_for(
    descriptor: ToolDescriptor,
    *,
    run_id: str = "run-1",
    call_id: str = "call-1",
    subject: str | None = None,
) -> ApprovalRequest:
    return ApprovalRequest(
        approval_id=approval_id_for(run_id, call_id),
        run_id=run_id,
        call_id=call_id,
        tool=descriptor.name,
        risk=descriptor.risk,
        question=approval_question(descriptor.name, descriptor.risk),
        mode="ask",
        subject=subject,
    )


class RecordingStore:
    """A real ``ApprovalStore`` implementation that keeps the decisions for assertions."""

    def __init__(self) -> None:
        self.decisions: list[ApprovalDecision] = []

    async def record(self, decision: ApprovalDecision) -> None:
        self.decisions.append(decision)


class FailingStore:
    """A store whose write fails — the decision must not be granted (R05 D8)."""

    async def record(self, decision: ApprovalDecision) -> None:
        raise RuntimeError("approval store is down")


def run[T](coroutine: Coroutine[Any, Any, T]) -> T:
    """Drive one coroutine to completion (the project has no pytest-asyncio dependency)."""
    return asyncio.run(coroutine)


# ---------------------------------------------------------------------------
# A1/D2/D3 — the three modes
# ---------------------------------------------------------------------------


def test_never_denies_everything_without_an_explicit_allow_rule() -> None:
    """`never` refuses anything not explicitly allowed — read-only tools included (R05-A1)."""
    gate = RuleApprovalGate()
    never = policy("never")
    assert gate.evaluate(fs_read_call(path="README.md"), never) == "deny"
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), never) == "deny"
    assert gate.evaluate(call_for(GIT_STATUS), never) == "deny"
    assert gate.evaluate(exec_call("echo", "hi"), never) == "deny"


def test_never_allows_only_what_an_explicit_rule_allows() -> None:
    """A single `always_allow` rule is the only way a `never` run executes anything."""
    gate = RuleApprovalGate()
    never = policy("never", allow(tool="fs.read"))
    assert gate.evaluate(fs_read_call(path="README.md"), never) == "always_allow"
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), never) == "deny"


def test_auto_allows_read_only_tools_and_asks_for_writes_and_exec() -> None:
    """`auto` = 符合任务的动作直接执行，越界或不可逆时**询问**（R10）。

    原来这里断言 `deny`，理由写在旧注释里：「auto 的 run 没人可问」。那句注释把无人值守的
    调度场景当成了全部，可是 `auto` 是**用户在设置里选的**模式，而设置页写着「越界或不可逆时
    询问」。实测后果是：选了「自动」的 Bot 除只读外什么都做不了，命令被静默拒绝、模型反复重试
    并道歉——用户看到的是"Bot 坏了"。无人值守请用 `never`（明确拒绝），不要借用 `auto` 的名字。
    """
    gate = RuleApprovalGate()
    auto = policy("auto")
    assert gate.evaluate(fs_read_call(path="README.md"), auto) == "always_allow"
    assert gate.evaluate(call_for(GIT_STATUS), auto) == "always_allow"
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), auto) == "require_approval"
    assert gate.evaluate(exec_call("echo", "hi"), auto) == "require_approval"


def test_auto_keeps_an_explicit_require_approval_rule_as_an_ask() -> None:
    """A `require_approval` rule stays an ask in `auto` too (R10; was deny under R05 D2 step 7).

    规则是**人写的**：它说「问我」，那就在 `auto` 里也要问。把人的规则悄悄降级成拒绝，
    等于让规则作者以为自己在设一个问题、实际设了一个禁区。
    """
    gate = RuleApprovalGate()
    auto = policy("auto", require(tool="fs.write"))
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), auto) == "require_approval"


def test_auto_is_not_a_secret_deny_list(tmp_path: Path) -> None:
    """R10 的回归：`auto` 模式下越界动作必须**停下来问**，而不是被拒绝。

    这条用例是从真实体验反推出来的：用户的 Bot 在 `auto` 里想 `ls`，被静默拒绝，于是它反复换
    写法重试、最后给出"我并没有真的运行命令"这类道歉。页面上看起来就是"Bot 傻了"。
    """
    gate = RuleApprovalGate()
    auto = policy("auto", allow(tool="fs.read"))
    effects = {
        "fs.write": gate.evaluate(fs_write_call(path="out.txt", content="x"), auto),
        "exec.run": gate.evaluate(exec_call("echo", "hi"), auto),
    }
    assert effects == {"fs.write": "require_approval", "exec.run": "require_approval"}, effects


def test_never_still_refuses_instead_of_asking() -> None:
    """`never` 是「不要打断我」的表达：它必须仍然拒绝，不能变成"停下来问"。"""
    gate = RuleApprovalGate()
    never = policy("never")
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), never) == "deny"
    assert gate.evaluate(exec_call("echo", "hi"), never) == "deny"


def test_ask_requires_approval_for_writes_and_exec() -> None:
    """`ask` parks writes and dangerous exec — the loop turns this into `ask` + park (R05 A4)."""
    gate = RuleApprovalGate()
    ask = policy("ask")
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), ask) == "require_approval"
    assert gate.evaluate(call_for(FS_PATCH, path="a.txt", old="a", new="b"), ask) == (
        "require_approval"
    )
    assert gate.evaluate(exec_call("echo", "hi"), ask) == "require_approval"


def test_ask_allows_read_only_without_asking() -> None:
    """Read-only tools do not ask in `ask` mode (doc 16 §5: reads allow, writes require)."""
    gate = RuleApprovalGate()
    ask = policy("ask")
    assert gate.evaluate(fs_read_call(path="README.md"), ask) == "always_allow"
    assert gate.evaluate(call_for(GIT_STATUS), ask) == "always_allow"


@pytest.mark.parametrize("mode", ["never", "auto", "ask"])
def test_unknown_tool_is_denied_in_every_mode(mode: str) -> None:
    """A call for a tool the request did not offer is unclassifiable → fail closed (R05-A1)."""
    gate = RuleApprovalGate()
    unknown = Call(call_id="call-9", name="mcp.whatever", input={}, tool=None)
    assert gate.evaluate(unknown, policy(mode)) == "deny"


# ---------------------------------------------------------------------------
# A2/D4 — ordered rules, first match wins, selectors are AND-ed
# ---------------------------------------------------------------------------


def test_no_rules_falls_back_to_the_mode_default() -> None:
    """With no rules the mode default decides (R05 A2)."""
    gate = RuleApprovalGate()
    assert gate.evaluate(fs_read_call(path="README.md"), policy("ask")) == "always_allow"
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), policy("ask")) == (
        "require_approval"
    )
    assert gate.evaluate(exec_call("echo", "hi"), policy("auto")) == "require_approval"


def test_first_matching_rule_wins_not_the_most_specific() -> None:
    """Precedence is positional: a broad earlier rule beats a narrower later one (R05 D4)."""
    gate = RuleApprovalGate()
    broad_first = policy(
        "ask",
        deny_rule(category="fs"),
        allow(tool="fs.read"),
    )
    assert gate.evaluate(fs_read_call(path="README.md"), broad_first) == "deny"
    narrow_first = policy(
        "ask",
        allow(tool="fs.read"),
        deny_rule(category="fs"),
    )
    assert gate.evaluate(fs_read_call(path="README.md"), narrow_first) == "always_allow"


def test_a_narrower_later_rule_only_applies_when_no_earlier_rule_matched() -> None:
    """A later rule covers the calls the earlier rule did not match."""
    gate = RuleApprovalGate()
    ordered = policy(
        "ask",
        allow(tool="fs.write"),
        deny_rule(category="fs"),
    )
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), ordered) == "always_allow"
    assert gate.evaluate(call_for(FS_PATCH, path="a.txt", old="a", new="b"), ordered) == "deny"


def test_rule_conditions_are_anded() -> None:
    """A rule with several selectors matches only when every non-None selector matches (R05 D4)."""
    gate = RuleApprovalGate()
    mismatched_category = policy("ask", deny_rule(tool="fs.write", category="exec"))
    # The tool matches but the category does not: the rule does not match, mode default applies.
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), mismatched_category) == (
        "require_approval"
    )


def test_rule_matches_by_tool_name() -> None:
    gate = RuleApprovalGate()
    assert gate.evaluate(
        fs_read_call(path="README.md"), policy("never", allow(tool="fs.read"))
    ) == ("always_allow")
    assert gate.evaluate(call_for(GIT_STATUS), policy("never", allow(tool="fs.read"))) == "deny"


def test_rule_matches_by_category() -> None:
    gate = RuleApprovalGate()
    fs_only = policy("never", allow(category="fs"))
    assert gate.evaluate(fs_read_call(path="README.md"), fs_only) == "always_allow"
    assert gate.evaluate(fs_write_call(path="out.txt", content="x"), fs_only) == "always_allow"
    assert gate.evaluate(call_for(GIT_STATUS), fs_only) == "deny"


def test_rule_matches_by_resolved_path_glob(tmp_path: Path) -> None:
    """`path_glob` matches the R04-resolved relative path, not the raw argument (R05-A7)."""
    resolver = approval_path_resolver(worktree(tmp_path))
    gate = RuleApprovalGate(resolver=resolver)
    docs = policy("never", allow(path_glob="docs/**"))
    assert gate.evaluate(fs_write_call(path="docs/guide.md", content="x"), docs) == "always_allow"
    assert gate.evaluate(fs_write_call(path="src/main.py", content="x"), docs) == "deny"


def test_rule_matches_by_command_pattern() -> None:
    """`command_pattern` searches the literal argv signature of an exec call (R05 A3)."""
    gate = RuleApprovalGate()
    only_echo = policy("ask", deny_rule(command_pattern=r"^echo\b"))
    assert gate.evaluate(exec_call("echo", "hi"), only_echo) == "deny"
    assert gate.evaluate(exec_call("printf", "hi"), only_echo) == "require_approval"


def test_a_command_pattern_on_a_non_exec_call_never_matches() -> None:
    """A command selector describes exec argv; on a file/git call it can never match (R05 A3)."""
    gate = RuleApprovalGate()
    never = policy("never", allow(command_pattern=".*"))
    assert gate.evaluate(fs_read_call(path="README.md"), never) == "deny"


def test_a_rule_with_an_invalid_pattern_denies() -> None:
    """A malformed user regex fails closed instead of silently weakening the policy (R05 D4)."""
    gate = RuleApprovalGate()
    broken = policy("ask", allow(command_pattern="(unclosed"))
    assert gate.evaluate(exec_call("echo", "hi"), broken) == "deny"


# ---------------------------------------------------------------------------
# A7/D5/D10 — path rules on the resolved path, escapes denied before rules
# ---------------------------------------------------------------------------


def test_path_glob_matches_the_resolved_relative_path(tmp_path: Path) -> None:
    resolver = approval_path_resolver(worktree(tmp_path))
    gate = RuleApprovalGate(resolver=resolver)
    call = fs_write_call(path="./docs//guide.md", content="x")
    assert gate.approval_subject(call) == "docs/guide.md"
    assert gate.evaluate(call, policy("never", allow(path_glob="docs/guide.md"))) == "always_allow"


def test_path_glob_does_not_match_an_absolute_or_escaping_path(tmp_path: Path) -> None:
    gate = RuleApprovalGate(resolver=approval_path_resolver(worktree(tmp_path)))
    permissive = policy("never", allow(path_glob="**"))
    assert gate.evaluate(fs_read_call(path="/etc/passwd"), permissive) == "deny"
    assert gate.evaluate(fs_read_call(path="../outside.txt"), permissive) == "deny"


def test_parent_directory_escape_is_denied_before_any_rule(tmp_path: Path) -> None:
    """No rule — not even a blanket allow — can approve an escaping path (R05-A7)."""
    gate = RuleApprovalGate(resolver=approval_path_resolver(worktree(tmp_path)))
    permissive = policy("ask", allow(tool="fs.read"), allow(path_glob="**"))
    assert gate.evaluate(fs_read_call(path="../secret.txt"), permissive) == "deny"


def test_symlink_escape_is_denied_before_any_rule(tmp_path: Path) -> None:
    """R04's realpath confinement feeds the gate: a root-inside symlink to outside is `None`."""
    root = worktree(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (root / "escape").symlink_to(outside)
    gate = RuleApprovalGate(resolver=approval_path_resolver(root))
    permissive = policy("never", allow(tool="fs.read"))
    assert gate.evaluate(fs_read_call(path="escape"), permissive) == "deny"


def test_glob_star_crosses_directories_and_is_case_sensitive(tmp_path: Path) -> None:
    """`fnmatch` semantics are pinned: `*` crosses `/`, matching is case sensitive (R05 D4)."""
    gate = RuleApprovalGate(resolver=approval_path_resolver(worktree(tmp_path)))
    markdown = policy("never", allow(path_glob="docs/*.md"))
    assert gate.evaluate(fs_write_call(path="docs/a.md", content="x"), markdown) == "always_allow"
    assert gate.evaluate(fs_write_call(path="docs/nested/b.md", content="x"), markdown) == (
        "always_allow"
    )
    assert gate.evaluate(fs_write_call(path="Docs/a.md", content="x"), markdown) == "deny"


def test_path_rule_does_not_match_a_call_without_a_path_argument() -> None:
    """A path rule describes file/cwd arguments; `git.status` carries none (R05 D5)."""
    gate = RuleApprovalGate(resolver=lambda raw: "README.md")
    never = policy("never", allow(path_glob="*.md"))
    assert gate.evaluate(call_for(GIT_STATUS), never) == "deny"


def test_path_rule_without_a_resolver_fails_closed() -> None:
    """A policy with a path rule needs a resolver; without one a path call is denied (R05 D5)."""
    gate = RuleApprovalGate()
    ask = policy("ask", allow(path_glob="docs/**"))
    assert gate.evaluate(fs_read_call(path="README.md"), ask) == "deny"


def test_approval_subject_and_confirm_without_a_resolver() -> None:
    """Without a resolver there is no subject to describe or re-validate (R05 D5/D10)."""
    gate = RuleApprovalGate()
    assert gate.approval_subject(fs_read_call(path="README.md")) is None
    ask = request_for(FS_READ, subject="README.md")
    # A subject was approved but the gate cannot re-resolve it: fail closed, never execute.
    assert gate.confirm(ask, fs_read_call(path="README.md")) is False


def test_confirm_is_true_when_no_path_was_approved(tmp_path: Path) -> None:
    """Calls without a path have no TOCTOU surface: `confirm` is trivially true (R05 D10)."""
    gate = RuleApprovalGate(resolver=approval_path_resolver(worktree(tmp_path)))
    assert gate.confirm(request_for(GIT_STATUS), call_for(GIT_STATUS)) is True


def test_path_argument_lookup_ignores_unknown_categories() -> None:
    """Only fs/exec/git descriptors carry a path argument (R05 D5)."""
    custom = ToolDescriptor(
        name="mcp.thing",
        description="custom",
        input_schema={},
        category="mcp",
        risk="low",
        idempotent=True,
        timeout_ms=1000,
        max_output_bytes=1024,
        source="native",
    )
    gate = RuleApprovalGate(resolver=lambda raw: "x")
    call = Call(call_id="call-1", name="mcp.thing", input={"path": "x"}, tool=custom)
    assert gate.approval_subject(call) is None
    unknown = Call(call_id="call-9", name="mcp.other", input={"path": "x"}, tool=None)
    assert gate.approval_subject(unknown) is None


# ---------------------------------------------------------------------------
# A6/D11 — network egress and dangerous command classes
# ---------------------------------------------------------------------------

NETWORK_CASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("curl", ("curl", "https://example.test")),
    ("wget", ("wget", "https://example.test/file")),
    ("nc", ("nc", "-z", "example.test", "443")),
    ("ssh", ("ssh", "git@example.test")),
    ("scp", ("scp", "a.txt", "host:b.txt")),
    ("git-push", ("git", "push", "origin", "main")),
    ("git-fetch", ("git", "fetch", "origin")),
    ("git-clone", ("git", "clone", "https://example.test/repo.git")),
    ("pip-install", ("pip", "install", "requests")),
)


@pytest.mark.parametrize(("label", "argv"), NETWORK_CASES, ids=[case[0] for case in NETWORK_CASES])
def test_network_commands_are_denied_in_never_and_auto(label: str, argv: tuple[str, ...]) -> None:
    """Every network class is denied in `never` and `auto` (R05-A6; R04's named gap)."""
    gate = RuleApprovalGate()
    for mode in ("never", "auto"):
        assert gate.evaluate(exec_call(*argv), policy(mode)) == "deny", (label, mode)


@pytest.mark.parametrize(("label", "argv"), NETWORK_CASES, ids=[case[0] for case in NETWORK_CASES])
def test_network_commands_require_approval_in_ask(label: str, argv: tuple[str, ...]) -> None:
    """In `ask` a network command is asked, not silently allowed (R05-A6)."""
    gate = RuleApprovalGate()
    assert gate.evaluate(exec_call(*argv), policy("ask")) == "require_approval", label


def test_network_deny_is_overridable_only_by_an_explicit_command_allow() -> None:
    """`unless explicitly allowed`: a blanket exec allow does not open the network (R05-A6)."""
    gate = RuleApprovalGate()
    blanket = policy("auto", allow(tool="exec.run"))
    assert gate.evaluate(exec_call("curl", "https://example.test"), blanket) == "deny"
    explicit = policy("auto", allow(tool="exec.run", command_pattern=r"^curl\b"))
    assert gate.evaluate(exec_call("curl", "https://example.test"), explicit) == "always_allow"


def test_blanket_exec_allow_still_permits_non_network_commands() -> None:
    """The network narrowing only applies to calls the built-in classes matched (R05 A6)."""
    gate = RuleApprovalGate()
    blanket = policy("auto", allow(tool="exec.run"))
    assert gate.evaluate(exec_call("echo", "hi"), blanket) == "always_allow"


DANGEROUS_CASES: tuple[str, ...] = ("sudo", "su", "mount", "shutdown", "systemctl", "chroot")


@pytest.mark.parametrize("executable", DANGEROUS_CASES)
def test_dangerous_commands_are_denied_in_every_mode(executable: str) -> None:
    """Privileged commands are a hard deny floor — even `ask` does not ask (R05-A6)."""
    gate = RuleApprovalGate()
    for mode in ("never", "auto", "ask"):
        assert gate.evaluate(exec_call(executable, "--now"), policy(mode)) == "deny", (
            executable,
            mode,
        )


def test_dangerous_commands_cannot_be_allowed_by_a_rule() -> None:
    """A `command_pattern` allow cannot lift the dangerous floor (unlike the network class)."""
    gate = RuleApprovalGate()
    permissive = policy("ask", allow(tool="exec.run", command_pattern=r"^sudo\b"))
    assert gate.evaluate(exec_call("sudo", "id"), permissive) == "deny"


def test_the_dangerous_class_mirrors_the_r04_deny_list() -> None:
    """The gate's hard floor and R04's backstop must not drift (R05 D11)."""
    assert DANGEROUS_EXECUTABLES == DENIED_EXECUTABLES


def test_non_network_commands_are_not_flagged_by_the_builtin_classes() -> None:
    """The classes are narrow: ordinary commands and read-only git are not network egress."""
    assert is_network_command({"argv": ["echo", "hello"]}) is False
    assert is_network_command({"argv": ["git", "status", "--porcelain"]}) is False
    assert is_network_command({"argv": ["cat", "README.md"]}) is False
    assert is_network_command({"argv": ["curl", "https://example.test"]}) is True
    assert is_network_command({"argv": ["git", "push", "origin", "main"]}) is True
    assert is_network_command({}) is False


def test_executable_name_and_dangerous_floor_are_basename_based() -> None:
    """The dangerous floor is `argv[0]`'s basename (mirroring R04), not any argv token."""
    assert executable_name({"argv": ["/usr/bin/sudo", "id"]}) == "sudo"
    assert is_dangerous_command({"argv": ["sudo", "id"]}) is True
    assert is_dangerous_command({"argv": ["echo", "sudo"]}) is False
    assert is_dangerous_command({"argv": []}) is False
    assert executable_name({"argv": "not-a-list"}) is None
    assert executable_name({"argv": [42]}) is None
    assert executable_name({"argv": [""]}) is None


# ---------------------------------------------------------------------------
# A8/D8 — the frozen decision and the store seam
# ---------------------------------------------------------------------------


def decision(allow: bool = True, scope: str = "once") -> ApprovalDecision:
    return ApprovalDecision(
        approval_id="run-1/call-1",
        run_id="run-1",
        call_id="call-1",
        tool="fs.write",
        mode="ask",
        decision="allow" if allow else "deny",
        scope=scope,  # type: ignore[arg-type]
        rule_id="rule-0",
        requested_at=10.0,
        decided_at=11.0,
    )


def test_approval_decision_is_frozen_and_json_native() -> None:
    """The decision is immutable persistence data (R05-A8)."""
    item = decision()
    with pytest.raises(dataclasses.FrozenInstanceError):
        item.decision = "deny"  # type: ignore[misc]
    payload = dataclasses.asdict(item)
    assert json.loads(json.dumps(payload)) == payload


def test_decision_to_row_matches_the_approvals_columns() -> None:
    """`to_row()` names schema v8's `approvals` columns exactly (doc 18 §3.1; R05-A8)."""
    row = decision().to_row()
    assert set(row) == {
        "approval_id",
        "run_id",
        "tool_call_id",
        "mode",
        "decision",
        "rule_id",
        "requested_at",
        "decided_at",
        "decided_by",
    }
    assert row["tool_call_id"] == "call-1"
    assert row["decision"] == "allow"


def test_approval_id_is_derived_from_run_and_call_id() -> None:
    assert approval_id_for("run-1", "call-1") == "run-1/call-1"
    assert approval_id_for("run-2", "call-1") == "run-2/call-1"


# ---------------------------------------------------------------------------
# A4/A5/D6/D7 — the parking channel: one-shot resolution, typed errors
# ---------------------------------------------------------------------------


def test_park_resolves_an_allow_once() -> None:
    """`request` → `decide` → `wait` returns the decision exactly once (R05-A4)."""

    async def scenario() -> tuple[ApprovalDecision, ApprovalDecision]:
        park = InMemoryApprovalPark(clock=lambda: 42.0)
        ask = request_for(FS_WRITE)
        park.request(ask)
        decided = await park.decide("run-1", "call-1", allow=True)
        waited = await park.wait(ask.approval_id)
        return decided, waited

    decided, waited = run(scenario())
    assert decided is waited
    assert waited.decision == "allow"
    assert waited.requested_at == 42.0 and waited.decided_at == 42.0


def test_scope_run_is_carried_on_the_decision() -> None:
    """The "always allow this tool for this run" strength travels on the decision (R05 D7)."""

    async def scenario() -> ApprovalDecision:
        park = InMemoryApprovalPark()
        park.request(request_for(FS_WRITE))
        return await park.decide("run-1", "call-1", allow=True, scope="run")

    decided = run(scenario())
    assert decided.scope == "run"
    assert decided.decision == "allow"


def test_a_second_decision_for_the_same_ask_is_an_explicit_error() -> None:
    """Resolve exactly once: the second answer is a typed error, never a second resume."""

    async def scenario() -> None:
        park = InMemoryApprovalPark()
        ask = request_for(FS_WRITE)
        park.request(ask)
        await park.decide("run-1", "call-1", allow=True)
        with pytest.raises(UnknownApprovalError):
            await park.decide("run-1", "call-1", allow=False)
        await park.wait(ask.approval_id)
        with pytest.raises(UnknownApprovalError):
            await park.decide("run-1", "call-1", allow=True)

    run(scenario())


def test_unknown_approval_id_is_an_explicit_error() -> None:
    """A decision for an unknown ask is a typed error (state: explicit error, not a no-op)."""

    async def scenario() -> None:
        park = InMemoryApprovalPark()
        with pytest.raises(UnknownApprovalError):
            await park.decide("run-1", "call-1", allow=True)
        with pytest.raises(UnknownApprovalError):
            await park.wait("run-1/call-1")

    run(scenario())


def test_a_decision_for_an_expired_ask_is_an_explicit_error() -> None:
    """Once the run closes, its parked asks are expired: a late decision errors (R05-A4)."""

    async def scenario() -> None:
        park = InMemoryApprovalPark()
        ask = request_for(FS_WRITE)
        park.request(ask)
        assert park.pending_ids == (ask.approval_id,)
        park.close_run("run-1")
        assert not park.pending_ids
        with pytest.raises(UnknownApprovalError):
            await park.decide("run-1", "call-1", allow=True)

    run(scenario())


def test_park_timeout_raises_approval_timeout() -> None:
    """An unanswered ask times out with a typed error; the loop ends the run cancelled (R05-A5)."""

    async def scenario() -> None:
        park = InMemoryApprovalPark(timeout_seconds=0.01)
        ask = request_for(FS_WRITE)
        park.request(ask)
        with pytest.raises(ApprovalTimeoutError):
            await park.wait(ask.approval_id)
        # The timed-out ask is consumed, so a later decision cannot resurrect it.
        with pytest.raises(UnknownApprovalError):
            await park.decide("run-1", "call-1", allow=True)

    run(scenario())


def test_abort_run_raises_approval_aborted() -> None:
    """Aborting a parked run wakes the wait with a typed error (R05-A5)."""

    async def scenario() -> None:
        park = InMemoryApprovalPark()
        ask = request_for(FS_WRITE)
        park.request(ask)
        park.cancel_run("run-1")
        with pytest.raises(ApprovalAbortedError):
            await park.wait(ask.approval_id)

    run(scenario())


def test_store_records_the_decision_once() -> None:
    """The decision reaches the injected store exactly once, before the wait resolves (R05-A8)."""

    async def scenario(store: RecordingStore) -> ApprovalDecision:
        park = InMemoryApprovalPark(store=store)
        ask = request_for(FS_WRITE)
        park.request(ask)
        decided = await park.decide("run-1", "call-1", allow=False)
        await park.wait(ask.approval_id)
        return decided

    store = RecordingStore()
    decided = run(scenario(store))
    assert store.decisions == [decided]
    assert store.decisions[0].decision == "deny"


def test_store_failure_does_not_grant_the_decision() -> None:
    """A decision that cannot be recorded is not granted (fail closed, R05 D8)."""

    async def scenario() -> None:
        park = InMemoryApprovalPark(store=FailingStore())
        ask = request_for(FS_WRITE)
        park.request(ask)
        with pytest.raises(RuntimeError):
            await park.decide("run-1", "call-1", allow=True)
        assert park.pending_ids == (ask.approval_id,)
        park.close_run("run-1")
        assert not park.pending_ids

    run(scenario())


def test_park_rejects_a_duplicate_request_and_a_bad_scope() -> None:
    """A registered ask cannot be overwritten; an unknown decision scope is an error."""

    async def scenario() -> None:
        park = InMemoryApprovalPark()
        ask = request_for(FS_WRITE)
        park.request(ask)
        with pytest.raises(ApprovalError):
            park.request(ask)
        with pytest.raises(ValueError):
            await park.decide("run-1", "call-1", allow=True, scope="forever")  # type: ignore[arg-type]

    run(scenario())


def test_park_rejects_a_non_positive_timeout() -> None:
    """A zero/negative approval timeout would already be expired; reject it at construction."""
    with pytest.raises(ValueError):
        InMemoryApprovalPark(timeout_seconds=0)
    with pytest.raises(ValueError):
        InMemoryApprovalPark(timeout_seconds=-1.0)


def test_abort_after_the_decision_does_not_revoke_it() -> None:
    """Once resolved, an abort cannot flip the decision (the call may already be running)."""

    async def scenario() -> ApprovalDecision:
        park = InMemoryApprovalPark()
        ask = request_for(FS_WRITE)
        park.request(ask)
        await park.decide("run-1", "call-1", allow=True)
        park.cancel_run("run-1")  # too late: the future is already resolved
        return await park.wait(ask.approval_id)

    assert run(scenario()).decision == "allow"


def test_close_run_only_drops_the_asks_of_that_run() -> None:
    """`close_run` is scoped: another run's parked ask stays answerable."""

    async def scenario() -> ApprovalDecision:
        park = InMemoryApprovalPark()
        ask_one = request_for(FS_WRITE, run_id="run-1", call_id="call-1")
        ask_two = request_for(FS_WRITE, run_id="run-2", call_id="call-2")
        park.request(ask_one)
        park.request(ask_two)
        park.close_run("run-1")
        assert park.pending_ids == (ask_two.approval_id,)
        return await park.decide("run-2", "call-2", allow=False)

    assert run(scenario()).decision == "deny"


# ---------------------------------------------------------------------------
# A9/D1 — purity: no storage, no network, no tools capability in approvals.py
# ---------------------------------------------------------------------------


def test_approvals_module_is_pure_and_does_not_import_the_tools_package() -> None:
    """`approvals.py` decides and parks, but imports no storage/network/IO/tools module (R05 D1)."""
    tree = ast.parse(APPROVALS_SOURCE.read_text(encoding="utf-8"), filename=str(APPROVALS_SOURCE))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    runtime_imports = [module for module in imported if module.startswith("postel_studio")]
    allowed = {
        "postel_studio.runtime.contract",
        "postel_studio.runtime.events",
    }
    assert set(runtime_imports) == allowed
    forbidden = {
        "socket",
        "ssl",
        "http",
        "urllib",
        "subprocess",
        "sqlite3",
        "os",
        "pathlib",
    }
    assert not [module for module in imported if module.split(".")[0] in forbidden]


def test_package_import_exposes_the_r05_surface_without_the_tools_package() -> None:
    """The public runtime package re-exports R05's names, still without the tools package (D1)."""
    import postel_studio.runtime as runtime

    assert runtime.RuleApprovalGate is RuleApprovalGate
    assert runtime.InMemoryApprovalPark is InMemoryApprovalPark
    assert runtime.ApprovalDecision is ApprovalDecision
    request: RunRequest = make_request()
    assert request.approval_policy.mode == "ask"
    # The loop's constructor accepts the real park seam (structural conformance at type-check time).
    from postel_studio.runtime import LoopRuntime
    from postel_studio.runtime.fake import FakeProvider, canonical_script

    runtime_instance = LoopRuntime(
        FakeProvider(script=canonical_script()), park=InMemoryApprovalPark()
    )
    assert isinstance(runtime_instance, LoopRuntime)
