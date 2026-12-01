"""U05 · 提交页的文本契约、CSS 度量与真帧（pytest 那一层）。

三类断言，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有的 id / 类名 / 帧调用 / 文案。它证明「意图在」，不能证明
   「浏览器里看得见」；真实 Chrome 里的显隐、几何与整条点击路径由
   `tools/acceptance/u05_submission.mjs` 证明（40+ 项 CHECK + 9 张截图）。
2. **反向注入的两个靶子**（`tests/test_reverse_checks.py` 的 U05 段）：
   `test_delta_and_full_are_distinct_over_real_frames` 与
   `test_refusals_are_rendered_as_data_not_as_a_generic_error` 必须能在注入后变红。
3. **真帧**：起真内核（in-process uvicorn）→ 真 WS → 真 git 仓库，跑
   `worktree.acquire → submission.create → review.comment → review.decide → submission.diff →
   submission.integrate`，断言这一页依赖的载荷字段真的存在，且第 2 轮的增量与全量是两份不同的补丁。

为什么第 2 轮要在这里造：`submission.resubmit` 有服务方法但**没有 RPC 行**（规格 §5 缺口 1），
所以测试像 `u04_seed.py` 一样用生产 service 开新一轮，再从帧上把结果读回来——页面只负责读。

规格：[`docs/design/issues/U05-submission-page.md`](../../docs/design/issues/U05-submission-page.md)。
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §10。
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any, Final

import websockets
from websockets.asyncio.client import ClientConnection

from postel_studio.api import errors
from postel_studio.api.submission_rpc import NoMaintainerRoster
from postel_studio.storage.db import RepoStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import SubmissionService
from postel_studio.web import assets

from .gateway_util import decode_frame, frame_error_code, frame_result, in_process_kernel

REPO_ROOT: Final = Path(__file__).resolve().parents[1]


def _page() -> str:
    return assets.render_index(
        version="0.2.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


def _js(page: str) -> str:
    start = page.index("<script>\n(function () {")
    end = page.index("</script>", start)
    return page[start:end]


def _u05_js(page: str) -> str:
    """The U05 section of the inline script (between its banner and the U02 banner)."""
    js = _js(page)
    start = js.index("// U05 · 提交页")
    end = js.index("// U02 · 会话表面", start)
    return js[start:end]


def _css(page: str) -> str:
    return page[page.index("<style>") : page.index("</style>")]


# ---------------------------------------------------------------------------
# 1. 页面骨架与文案（U05-S01…S05、S07、S11、S15、S16）
# ---------------------------------------------------------------------------


def test_submission_page_markup_carries_the_prototype_classes() -> None:
    page = _page()
    for element_id in (
        "pg-submission",
        "sub-back",
        "sub-state",
        "sub-title",
        "sub-no",
        "sub-meta",
        "sub-branch",
        "sub-base",
        "sub-round",
        "sub-policy",
        "sub-policy-mode",
        "sub-policy-verdict",
        "sub-policy-next",
        "sub-policy-protected",
        "sub-policy-name",
        "sub-diff-box",
        "sub-diff",
        "sub-diff-switch",
        "sub-diff-note",
        "sub-thread",
        "sub-thread-count",
        "sub-rounds",
        "sub-composer",
        "sub-comment",
        "sub-integrate",
        "sub-start",
        "sub-accept",
        "sub-changes",
        "sub-reject",
        "sub-decide-note",
        "sub-check-ci",
        "sub-check-protected",
        "sub-check-worktree",
        "sub-check-base",
        "sub-audit",
        "sub-refusal",
    ):
        assert f'id="{element_id}"' in page, element_id
    # Pull requests 的子页：8 个 tab 按钮里**没有** submission，页面用属性选择器显示。
    assert 'data-tab="submission"' not in page.split('id="repo-tabs"')[1].split("</nav>")[0]
    assert '#view-repo[data-tab="submission"] #pg-submission { display: block; }' in _css(page)
    for copy in (
        "Back to Pull requests",
        "local · not pushed",
        "相对上次评审的增量",
        "全量 diff",
        "集成到 main（ff-only）",
        "要求修改",
        "拒绝",
        "集成是人的动作；main 永不重写（ff-only）。",
        "评审记录",
    ):
        assert copy in page, copy


def test_every_data_bearing_block_declares_its_source() -> None:
    page = _page()
    for source in (
        "submission.get · workstream.get · bot.list",
        "submission.get · repo.get",
        "submission.diff",
        "submission.get",
        "submission.get · worktree.get",
        "audit.list",
    ):
        assert f'data-source="{source}"' in page, source


def test_policy_line_is_computed_from_the_payload_not_hardcoded() -> None:
    page = _page()
    js = _u05_js(page)
    assert 'String(policy.effective || repo.reviewPolicy || "—")' in js
    assert "policy.reviewerBotId" in js
    assert "u05PolicyVerdict" in js and "u05NextActor" in js
    # 原型里的 assisted 句子不是硬编码：评审者名字来自 bot.list，决定来自 round.decision。
    assert "U05_DECISION_TEXT[String(decided.decision)]" in js


def test_checks_card_never_invents_a_ci_success() -> None:
    page = _page()
    js = _u05_js(page)
    assert 'ci.textContent = "—";' in js
    assert "没有 CI 状态帧" in js
    assert '"success"' not in js
    assert (
        'request("worktree.get", { repoId: selectedRepoId, botId: detail.submission.botId }' in js
    )
    assert 'request("audit.list", { botId: String(detail.submission.botId) }' in js


def test_round_cap_is_a_named_constant_and_says_rounds_exceeded() -> None:
    js = _u05_js(_page())
    assert "var U05_ROUND_CAP = 10;" in js
    assert "ROUNDS_EXCEEDED" in js
    assert '" 轮 · "' in js or "轮 · " in js


# ---------------------------------------------------------------------------
# 2. Q7：全量 / 增量开关（U05-S06、S18）—— 反向注入 #1 的靶子
# ---------------------------------------------------------------------------


def test_the_delta_view_requests_a_round_and_the_full_view_does_not() -> None:
    """Q7 的实质在请求参数上：增量必须带 `roundNo`，全量必须不带。

    反向注入 #1（把增量分支的 `params.roundNo` 删掉）会直接让这条断言变红；浏览器侧的
    `u05_submission.mjs#U05-S06` 进一步证明两份补丁在页面上确实不同。
    """
    js = _u05_js(_page())
    assert "var params = { submissionId: u05.id };" in js
    assert 'if (mode === "delta") { params.roundNo = u05.round; }' in js
    # 两个视图都必须有标签，且默认是 delta
    page = _page()
    assert 'data-diff-mode="delta" class="on"' in page
    assert 'data-diff-mode="full"' in page
    assert "u05SetMode(btn.dataset.diffMode)" in js
    assert 'u05Text("sub-diff-title", full ? "全量改动" : ("第 " + u05.round + " 轮改动"))' in js
    # 第 1 轮的诚实说明（V04：没有上一个 head）
    assert "第 1 轮没有上次评审" in js


def test_review_thread_metric_is_the_prototype_value() -> None:
    css = _css(_page())
    for rule in (
        ".diffbox { font-family: var(--mono); font-size: 12px; line-height: 1.6;",
        "max-height: 420px;",
        "padding: 10px 0;",
        ".diffbox .add { background: rgb(63 185 80 / 14%); }",
        ".diffbox .del { background: rgb(248 81 73 / 14%); }",
        ".rv-c.reply { margin-left: 44px; border-top: 0; padding-top: 2px; }",
        ".rv-av { width: 28px; height: 28px;",
        ".rv-c.reply .rv-av { width: 24px; height: 24px; gap: 3px; }",
        ".rv-text { margin-top: 6px; font-size: 13px; line-height: 20px;",
        ".rv-meta b { color: var(--text); font-weight: 600; font-size: 12.5px; }",
        ".decide .btn { width: 100%; margin-bottom: 8px; justify-content: center; }",
        ".check-row { display: flex; align-items: center; gap: 8px; padding: 6px 0;",
    ):
        assert rule in css, rule


# ---------------------------------------------------------------------------
# 3. 集成拒绝是数据（U05-S12、S14、S17）—— 反向注入 #2 的靶子
# ---------------------------------------------------------------------------


def test_refusals_are_rendered_as_data_not_as_a_generic_error() -> None:
    """`integrated:false` + `blockers` + `nextStep` 必须逐条上屏，不能变成一句「集成失败」。

    反向注入 #2（把 `u05RenderOutcome` 换成通用 toast）会让这条断言变红。
    """
    js = _u05_js(_page())
    assert "u05RenderOutcome(u05.outcome);" in js
    for field in (
        "outcome.integrated",
        "outcome.refusalCode",
        "outcome.blockers",
        "outcome.nextStep",
        "outcome.matchedPaths",
        "outcome.integrationSha",
    ):
        assert field in js, field
    for step in ("rebase_and_resubmit", "clean_checkout", "human_review", "none"):
        assert f"{step}:" in js, step
    # 四种拒绝的下一步文案都在页面上（与 kernel 的 next_step_for 同一套键）。
    for sentence in ("rebase 后开新一轮", "清理工作区", "需要人工评审"):
        assert sentence in js, sentence
    # 禁用必带原因（S18 §4）：集成按钮的 title 与同屏 reason 都来自 u05IntegrateReason。
    assert "integrate.title = reason;" in js
    assert "function u05IntegrateReason()" in js
    assert "u05Reason(reason);" in js


def test_review_actions_go_through_real_frames_and_reread_server_state() -> None:
    js = _u05_js(_page())
    assert 'request("review.start", { submissionId: u05.id }' in js
    assert 'request("review.comment", params' in js
    assert 'request("review.decide", params' in js
    assert 'request("submission.integrate", { submissionId: u05.id, integratedBy: U05_ACTOR }' in js
    # 每个写动作之后都重读（服务端是唯一真相）；重读走 get + diff，并刷新 PR 列表的计数。
    assert js.count("u05Reload();") >= 4
    assert "u05LoadPullsQuiet();" in js
    assert 'authorKind: "user"' in js
    assert 'var U05_ACTOR = "human:web-ui";' in js
    # 要求修改 / 拒绝必须有说明（评论或决定说明），否则不允许。
    assert "要求修改 / 拒绝必须" in js


# ---------------------------------------------------------------------------
# 4. 真帧：get / diff / integrate（U05-S12、S18）
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=u05@example.invalid",
            "-c",
            "user.name=U05",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"git {args} 失败：{result.stderr}"
    return result.stdout


def _make_repo(path: Path) -> Path:
    path.mkdir()
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-q", "-m", "base", cwd=path)
    return path


def _commit(checkout: Path, name: str, content: str, message: str) -> str:
    (checkout / name).write_text(content, encoding="utf-8")
    _git("add", "-A", cwd=checkout)
    _git("commit", "-q", "-m", message, cwd=checkout)
    return _git("rev-parse", "HEAD", cwd=checkout).strip()


def _service() -> SubmissionService:
    return SubmissionService(
        SubmissionStore(),
        workstreams=WorkstreamStore(),
        worktrees=WorktreeStore(),
        repos=RepoStore(),
        bindings=RepoBindingStore(),
        reviewers=NoMaintainerRoster(),
    )


class Wire:
    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws
        self._n = 0

    async def frame(self, method: str, params: dict[str, object] | None = None) -> dict[str, Any]:
        self._n += 1
        request_id = f"u05-{self._n}"
        await self._ws.send(
            json.dumps({"type": "req", "id": request_id, "method": method, "params": params or {}})
        )
        while True:
            frame = decode_frame(await asyncio.wait_for(self._ws.recv(), timeout=30))
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame

    async def ok(self, method: str, params: dict[str, object] | None = None) -> dict[str, Any]:
        data = frame_result(await self.frame(method, params))["data"]
        assert isinstance(data, dict), data
        return data

    async def ok_list(
        self, method: str, params: dict[str, object] | None = None
    ) -> list[dict[str, Any]]:
        data = frame_result(await self.frame(method, params))["data"]
        assert isinstance(data, list), data
        return data


def test_delta_and_full_are_distinct_over_real_frames(state_home: Path, tmp_path: Path) -> None:
    """U05-S06/S18 + 规格 §2 D2：第 2 轮的增量 **不等于** 全量，两者都来自 `submission.diff`。"""
    repo = _make_repo(tmp_path / "repo")
    collected: dict[str, Any] = {}

    async def scenario(wire: Wire) -> None:
        bound = await wire.ok("repo.bind", {"path": str(repo)})
        repo_id = str(bound["repoId"])
        bot = await wire.ok("bot.create", {"repoId": repo_id, "name": "builder"})
        bot_id = str(bot["botId"])
        acquired = await wire.ok("worktree.acquire", {"repoId": repo_id, "botId": bot_id})
        checkout = Path(str(acquired["path"]))
        _commit(checkout, "feature.txt", "feature\n", "work: feature")
        workstreams = await wire.ok_list("workstream.list", {"repoId": repo_id})
        created = await wire.ok(
            "submission.create",
            {"workstreamId": str(workstreams[0]["workstreamId"]), "title": "Add the feature"},
        )
        submission_id = str(created["submissionId"])
        reviewer = await wire.ok("bot.create", {"repoId": repo_id, "name": "maint"})
        await wire.ok(
            "review.comment",
            {
                "submissionId": submission_id,
                "body": "`INVALID_PARAMS` 的边界要锁住",
                "authorKind": "bot",
                "botId": str(reviewer["botId"]),
                "path": "README.md",
                "line": 1,
            },
        )
        await wire.ok(
            "review.decide",
            {
                "submissionId": submission_id,
                "decision": "changes_requested",
                "decidedBy": "human:reviewer",
                "body": "再补一轮",
            },
        )
        # 新轮是 Worker 的动作，而 D04b 没有 `submission.resubmit` 帧（规格 §5 缺口 1）：
        # 用生产 service 开第 2 轮，然后回到帧上把结果读回来。
        missing = await wire.frame("submission.resubmit", {"submissionId": submission_id})
        assert frame_error_code(missing) == "UNKNOWN_METHOD"
        _commit(checkout, "round-2.txt", "round 2\n", "work: round 2")
        _service().resubmit(submission_id)

        detail = await wire.ok("submission.get", {"submissionId": submission_id})
        full = await wire.ok("submission.diff", {"submissionId": submission_id})
        delta = await wire.ok("submission.diff", {"submissionId": submission_id, "roundNo": 2})
        collected.update(
            {"detail": detail, "full": full, "delta": delta, "submissionId": submission_id}
        )

    with in_process_kernel("/gateway/u05") as kernel:
        asyncio.run(_connect_and_run(kernel, scenario))

    detail = collected["detail"]
    assert set(detail) >= {"submission", "rounds", "comments", "stat", "policy", "integration"}
    assert detail["integration"] is None
    rounds = detail["rounds"]
    assert [row["roundNo"] for row in rounds] == [1, 2]
    assert rounds[0]["decision"] == "changes_requested"
    grouped = {row["roundNo"]: row["comments"] for row in detail["comments"]}
    assert grouped[1][0]["path"] == "README.md" and grouped[1][0]["line"] == 1
    policy = detail["policy"]
    for field in ("configured", "effective", "autoAllowed", "reviewerBotId", "gates", "blockers"):
        assert field in policy, field
    assert policy["effective"] == "manual" and policy["configured"] == "auto"

    full = collected["full"]
    delta = collected["delta"]
    assert full["roundNo"] is None and delta["roundNo"] == 2
    assert "feature.txt" in str(full["patch"])
    assert "feature.txt" not in str(delta["patch"]), "增量不能等于全量"
    assert "round-2.txt" in str(delta["patch"])
    assert delta["patch"] != full["patch"]


async def _connect_and_run(kernel: Any, scenario: Any) -> None:
    """One real WS connection against the in-process kernel (same envelope as the page)."""
    ticket, ws_path = kernel.fetch_page()
    url = kernel.ws_url(ticket, path=ws_path)
    async with websockets.connect(url) as ws:
        await scenario(Wire(ws))


def test_integration_refusal_is_an_ok_frame_with_actionable_blockers(
    state_home: Path, tmp_path: Path
) -> None:
    """U05-S12/S17：拒绝是 `ok` 应答（refusalCode + blockers + nextStep，不是错误帧）。"""
    repo = _make_repo(tmp_path / "repo")
    collected: dict[str, Any] = {}

    async def scenario(wire: Wire) -> None:
        bound = await wire.ok("repo.bind", {"path": str(repo)})
        repo_id = str(bound["repoId"])
        bot = await wire.ok("bot.create", {"repoId": repo_id, "name": "builder"})
        bot_id = str(bot["botId"])
        acquired = await wire.ok("worktree.acquire", {"repoId": repo_id, "botId": bot_id})
        checkout = Path(str(acquired["path"]))
        (checkout / ".github" / "workflows").mkdir(parents=True)
        (checkout / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
        _commit(checkout, "feature.txt", "feature\n", "work: feature")
        workstreams = await wire.ok_list("workstream.list", {"repoId": repo_id})
        created = await wire.ok(
            "submission.create",
            {"workstreamId": str(workstreams[0]["workstreamId"]), "title": "protected path"},
        )
        submission_id = str(created["submissionId"])
        await wire.ok(
            "review.decide",
            {"submissionId": submission_id, "decision": "accepted", "decidedBy": "human:reviewer"},
        )
        outcome = await wire.ok(
            "submission.integrate",
            {"submissionId": submission_id, "integratedBy": "human:maintainer"},
        )
        collected["outcome"] = outcome
        collected["detail"] = await wire.ok("submission.get", {"submissionId": submission_id})

    with in_process_kernel("/gateway/u05") as kernel:
        asyncio.run(_connect_and_run(kernel, scenario))

    outcome = collected["outcome"]
    assert outcome["integrated"] is False
    assert outcome["refusalCode"] == "INTEGRATION_BLOCKED"
    codes = [blocker["code"] for blocker in outcome["blockers"]]
    assert "PROTECTED_PATH_TOUCHED" in codes, codes
    assert outcome["nextStep"] == "human_review"
    assert ".github/workflows/ci.yml" in outcome["matchedPaths"]
    # 页面在拒绝后重读 get：状态仍是 accepted（没有假装 merged），受保护路径也在策略里。
    detail = collected["detail"]
    assert detail["submission"]["state"] == "accepted"
    protected_gates = [
        gate for gate in detail["policy"]["gates"] if gate["name"] == "protected_paths"
    ]
    assert protected_gates and protected_gates[0]["ok"] is False
    assert ".github/workflows/ci.yml" in protected_gates[0]["detail"]


def test_the_submission_page_is_built_without_inner_html() -> None:
    """用户数据只进 textContent；U05 段里没有 innerHTML（与 U02/U04 同纪律）。"""
    js = _u05_js(_page())
    assert "innerHTML" not in js
    assert "textContent" in js
