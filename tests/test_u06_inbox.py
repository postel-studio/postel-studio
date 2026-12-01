"""U06 · 变更收件箱的文本契约 + 真帧（pytest 那一层）。

三类断言，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有这个 id / 类名 / 帧调用 / 空态文案。它证明「意图在」，
   不能证明「浏览器里看得见」。真实 Chrome 里的几何、显隐、点击由
   `tools/acceptance/u06_inbox.mjs` / `u06_dispatch.mjs` 证明。
2. **页面不编数据**：计数只从 `submission.list` 的 `counts` 来（不是从行里数的），派活的 taskId
   只从 `task.dispatch` 的应答来（不是页面自己铸的）。这两条是 U06 的存在理由，也各有反向注入。
3. **真帧**：起真内核（进程内 uvicorn + 真 WS + 真 git）→ `submission.create` →
   `submission.list` → `review.start` → `submission.get`，断言页面依赖的载荷字段真的存在、
   `counts` 真的未过滤、`policy` 真的报 `NO_REVIEWER` / `effective:"manual"`。

规格：[`docs/design/issues/U06-inbox.md`](../../docs/design/issues/U06-inbox.md)。
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §13。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Final

from postel_studio.api import errors
from postel_studio.web import assets as _assets_module

# 反向注入的读取必须指向**实际加载的模块文件**（`PYTHONPATH` 指向副本时，硬编码仓库路径
# 会让注入改不到断言目标，反向验证就永远绿）。
ASSETS: Final = Path(_assets_module.__file__).read_text(encoding="utf-8")
REPO_ROOT: Final = Path(__file__).resolve().parents[1]


def _page() -> str:
    return _assets_module.render_index(
        version="0.2.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


# ---------------------------------------------------------------------------
# 1. 文本契约（U06-S01/S02/S03/S04/S06/S09/S10 的静态那一半）
# ---------------------------------------------------------------------------


def test_inbox_layout_follows_the_prototype() -> None:
    """U06-S01：`.with-side` + 收件箱四个计数 + 说明块 + 三格 tabbar 的静态标记。"""
    page = _page()
    assert 'id="view-inbox"' in page
    assert 'data-view="inbox"' in page
    assert '#main-pane[data-view="inbox"] #view-inbox' in page
    assert 'class="with-side ix-wrap"' in page
    assert ".with-side { display: grid; grid-template-columns: 240px minmax(0, 1fr)" in page
    for fragment in (
        '<div class="item note">收件箱是产品区：一单 = 一个本地提交。',
        'id="ix-nav-pending"',
        'id="ix-nav-changes"',
        'id="ix-nav-review"',
        'id="ix-nav-done"',
        'data-ix-filter="pending"',
        'data-ix-tab="pending"',
    ):
        assert fragment in page, fragment
    # 四个桶的映射是页面的契约：待审 = open + in_review；进行中 = in_review（子集）。
    assert 'pending: ["open", "in_review"]' in ASSETS
    assert 'review: ["in_review"]' in ASSETS
    assert 'done: ["accepted", "merged"]' in ASSETS


def test_inbox_header_copy() -> None:
    """U06-S02：头部标题 / 本地胶囊 / primary 派活按钮。"""
    page = _page()
    assert "<h2>变更收件箱</h2>" in page
    assert 'class="pill-local" id="ix-toolbar-pill">local · not pushed<' in page
    assert 'class="btn primary" type="button" id="ix-dispatch"' in page
    assert ">派活给 Bot</button>" in page
    assert ".ix-toolbar h2 { margin: 0; font-size: 20px; font-weight: 400; }" in page


def test_row_anatomy_and_state_labels() -> None:
    """U06-S03：24×24 头像 / 标题 / Bot+状态 meta / mono 统计，全部由 JS 建节点。"""
    for fragment in (
        'item.className = "ix-item";',
        'row.className = "inbox-row";',
        'avatar.className = "avatar-mini";',
        'title.className = "title";',
        'meta.className = "meta";',
        'stat.className = "stat";',
        'badge.className = "lbl " + label.cls;',
        'open: { text: "待审", cls: "wait" }',
        'in_review: { text: "评审中", cls: "wait" }',
        'changes_requested: { text: "要求修改", cls: "closed" }',
        'accepted: { text: "已接受", cls: "open" }',
        'merged: { text: "已集成", cls: "open" }',
        'rejected: { text: "已拒绝", cls: "closed" }',
        'abandoned: { text: "已放弃", cls: "neutral" }',
    ):
        assert fragment in ASSETS, fragment
    assert ".inbox-row .avatar-mini { width: 24px; height: 24px; font-size: 10px; }" in _page()
    assert ".inbox-row .stat { font-family: var(--mono); font-size: 11.5px;" in _page()
    # 行是 div[role=button]（里面还要放按钮），不是嵌套 <button>。
    assert 'row.setAttribute("role", "button");' in ASSETS
    assert 'row.setAttribute("tabindex", "0");' in ASSETS
    assert 'document.createElement("button")' in ASSETS


def test_counts_come_from_submission_list_not_from_rows() -> None:
    """U06-S04：四个数只从服务端 `counts` 来；页面绝不用行数代替它。"""
    assert 'request("submission.list", { repoId: repoId, limit: IX_LIMIT }' in ASSETS
    assert (
        'ix.counts = payload.counts && typeof payload.counts === "object" ? payload.counts : null;'
    ) in ASSETS
    assert "function ixBucketCount(bucket)" in ASSETS
    assert "function ixRenderCounts()" in ASSETS
    # 计数元素都声明来源。
    page = _page()
    assert page.count('data-source="submission.list#counts"') >= 9
    # 反向注入的靶点：把这一行换成「从 rows 数」之后，上面的断言必须红。
    assert 'ix.rows.length ? "共 " + ix.rows.length + " 条提交"' in ASSETS
    # 计数**不**来自 rows：只有「是否为空 / 截断提示」用 rows.length，数字一律走 counts。
    assert "ixBucketCount(" in ASSETS
    assert "counts.pending" not in ASSETS  # 没有第二套字段名


def test_dispatch_calls_task_dispatch_and_never_fabricates_a_task() -> None:
    """U06-S05 / U06-S08：派活走真帧，taskId 只来自应答；失败不建任务、不建行。"""
    assert 'request("task.dispatch", { botId: botId, prompt: prompt }' in ASSETS
    assert 'request("workstream.allocate", { repoId: ix.repoId, botId: botId }' in ASSETS
    assert 'var taskId = String((data && data.taskId) || "");' in ASSETS
    assert "内核没有返回任务 id" in ASSETS
    # 页面里没有自己铸任务 id 的路径（没有 `tsk_` 字面量、没有 ULID 生成器）。
    assert '"tsk_' not in ASSETS
    assert "function ulid" not in ASSETS
    assert "ulid()" not in ASSETS
    # 失败路径：inline 到弹窗、不碰行与计数。
    assert 'dialogError(dispatchModal, "派活失败：" + errorText(String(err))' in ASSETS
    assert '"分配工作流失败："' in ASSETS
    # 弹窗复用 U01b 的关闭路径（不是第二套 dialog 机制）。
    assert '"data-close-dispatch": "dispatch-modal"' in ASSETS
    assert '"dispatch-modal"];' in ASSETS


def test_empty_state_copy_is_the_prototype_string() -> None:
    """U06-S06：空态文案逐字来自原型的 `data-empty`，且按钮仍可用。"""
    page = _page()
    copy = "还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审"
    assert f'id="ix-box" data-source="submission.list"\n             data-empty="{copy}"' in page
    assert 'id="ix-empty" role="status"\n               data-empty=' in page
    assert "IX_EMPTY_TEXT" in ASSETS
    assert f'var IX_EMPTY_TEXT = "{copy}";' in ASSETS


def test_handoff_uses_review_start_and_surfaces_no_reviewer() -> None:
    """U06-S07：交给评审的动作是 `review.start`；`NO_REVIEWER` / `manual` 从 policy 读。"""
    assert 'request("review.start", { submissionId: submissionId }' in ASSETS
    assert 'handoff.dataset.source = "review.start";' in ASSETS
    assert "NO_REVIEWER" in ASSETS
    assert (
        'return { text: "由你决定（无维护者可指派）", manual: true, noReviewer: true };'
    ) in ASSETS
    assert 'policyLine.dataset.noReviewer = next.noReviewer ? "1" : "0";' in ASSETS
    assert 'policyLine.dataset.manual = next.manual ? "1" : "0";' in ASSETS
    # 已经是评审中的行不能再交一次；终态行给出原因（不静默 disabled）。
    assert "已经在评审中" in ASSETS
    assert "这条提交已经进入终态" in ASSETS
    assert "reviewerBotId" in ASSETS  # 有 reviewer 时显示它（不编造）


def test_dispatch_error_is_inline_and_creates_no_task() -> None:
    """U06-S08：失败只把映射后的错误写进弹窗，行/计数/派活条都不动。"""
    dispatch = ASSETS[ASSETS.index("function ixDispatch()") :]
    dispatch = dispatch[: dispatch.index("// ---- 事件接线")]
    # 错误分支只写 dialogError 并 return，没有 taskId、没有 note、没有行。
    assert 'dialogError(dispatchModal, "派活失败：' in dispatch
    assert '"分配工作流失败："' in dispatch
    assert "ixNoteTask(" not in dispatch.split("if (err) {")[1].split("}")[0]
    assert "ixLoad(" not in dispatch
    assert "ix.rows" not in dispatch
    # 一个 Bot 同时只能有一条活动工作流：有活动工作流时默认选它，不默认 auto（否则撞 BUSY）。
    assert "dispatchWsLoading = true;" in ASSETS
    assert (
        "dispatchSubmit.disabled = dispatchBusy || dispatchWsLoading || !bot || !prompt;"
    ) in ASSETS
    assert '"这条 Bot 已有 " + dispatchWsRows.length' in ASSETS


def test_rail_entry_uses_submission_counts() -> None:
    """U06-S09 / Q11：仓库行 `.icnt[data-inbox]` + 仓库 chrome 链接；一次一个仓库。"""
    assert 'badge.className = "icnt";' in ASSETS
    assert 'badge.dataset.inbox = "";' in ASSETS
    assert 'badge.dataset.source = "submission.list#counts";' in ASSETS
    assert "badge.textContent = String(pending);" in ASSETS
    assert 'id="repo-inbox-link"' in _page()
    assert 'data-inbox\n                data-source="submission.list#counts"' in _page()
    assert 'request("submission.list", { repoId: repoId, limit: 1 }' in ASSETS
    # 未知不是 0：读失败时不画数字。
    assert 'row.dataset.inboxState = "unknown";' in ASSETS
    # 打开收件箱只设置选中仓库 + 切 view，不新增第 9 个 repo tab。
    assert 'mainPane.dataset.view = "inbox";' in ASSETS
    assert 'data-tab="inbox"' not in _page()


def test_no_decorative_action_in_the_inbox() -> None:
    """U06-S10：每个可交互元素都有真实去向（帧调用或已接线的显隐）。"""
    for binding in (
        'if (ixSide) {\n    ixSide.addEventListener("click"',
        'if (ixTabs) {\n    ixTabs.addEventListener("click"',
        'if (ixDispatchBtn) { ixDispatchBtn.addEventListener("click", ixOpenDispatch); }',
        'if (dispatchSubmit) { dispatchSubmit.addEventListener("click", ixDispatch); }',
        'ixChromeLink.addEventListener("click"',
        'row.addEventListener("click", function (ev)',
        'row.addEventListener("keydown", function (ev)',
        'handoff.addEventListener("click", function ()',
    ):
        assert binding in ASSETS, binding
    # 三个动作各自对应的帧。
    assert 'request("submission.get", { submissionId: submissionId }' in ASSETS
    assert 'request("review.start"' in ASSETS
    assert 'request("task.dispatch"' in ASSETS


# ---------------------------------------------------------------------------
# 2. 真帧：提交 → 计数 → 评审 → 策略（真内核 + 真 git）
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> None:
    result = subprocess.run(
        ["git", *args], cwd=cwd, shell=False, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=root)
    (root / "README.md").write_text("# u06\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git("add", ".", cwd=root)
    _git(
        "-c",
        "user.name=U06",
        "-c",
        "user.email=u06@example.test",
        "commit",
        "-q",
        "-m",
        "seed",
        cwd=root,
    )
    return root


def _adopt_checkout(workstream_id: str) -> Path:
    """Ask V02's provider for the workstream's checkout (the row only that path writes)."""
    from postel_studio.gitops.worktree_provider import WorktreeProvider
    from postel_studio.storage import paths
    from postel_studio.storage.db import RepoStore
    from postel_studio.storage.workstream_store import WorkstreamStore
    from postel_studio.storage.worktree_store import WorktreeStore
    from postel_studio.workstream_service import WorkstreamService

    with (
        RepoStore() as repos,
        WorktreeStore() as worktree_store,
        WorkstreamStore() as workstream_store,
    ):
        provider = WorktreeProvider(worktree_store, worktrees_root=paths.worktrees_root())
        service = WorkstreamService(workstream_store, repos, worktrees=worktree_store)
        request = service.acquire_request(workstream_id)
        return Path(provider.acquire(request).record.path)


def _scenario(state_home: Path, tmp_path: Path) -> dict[str, Any]:
    """One real WS connection: bind → bot → workstream → adopt → commit → submit → review."""
    import asyncio

    import websockets

    from tests.gateway_util import decode_frame, frame_result, in_process_kernel

    repo = _make_repo(tmp_path / "proj")

    async def call(
        ws: Any, request_id: str, method: str, params: dict[str, object]
    ) -> dict[str, Any]:
        await ws.send(
            json.dumps({"type": "req", "id": request_id, "method": method, "params": params})
        )
        while True:
            frame = decode_frame(await ws.recv())
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame

    async def data(ws: Any, request_id: str, method: str, params: dict[str, object]) -> Any:
        return frame_result(await call(ws, request_id, method, params))["data"]

    async def run(ws: Any) -> dict[str, Any]:
        bound = await data(ws, "b1", "repo.bind", {"path": str(repo)})
        repo_id = str(bound["repoId"])
        bot = await data(ws, "b2", "bot.create", {"name": "builder", "repoId": repo_id})
        bot_id = str(bot["botId"])
        workstream = await data(
            ws, "w1", "workstream.allocate", {"repoId": repo_id, "botId": bot_id}
        )
        workstream_id = str(workstream["workstreamId"])
        return {
            "repoId": repo_id,
            "botId": bot_id,
            "workstreamId": workstream_id,
            "workstream": workstream,
            "submissions": await data(ws, "s0", "submission.list", {"repoId": repo_id}),
        }

    with in_process_kernel("/gateway/u06") as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> dict[str, Any]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                world = await run(ws)
                checkout = _adopt_checkout(world["workstreamId"])
                (checkout / "feature.txt").write_text("u06\n", encoding="utf-8")
                _git("add", "feature.txt", cwd=checkout)
                _git(
                    "-c",
                    "user.name=U06",
                    "-c",
                    "user.email=u06@example.test",
                    "commit",
                    "-q",
                    "-m",
                    "work: inbox",
                    cwd=checkout,
                )
                created = await data(
                    ws,
                    "s1",
                    "submission.create",
                    {"workstreamId": world["workstreamId"], "title": "t1：收件箱真帧"},
                )
                world["created"] = created
                submission_id = str(created["submissionId"])
                world["submissionId"] = submission_id
                world["list"] = await data(ws, "s2", "submission.list", {"repoId": world["repoId"]})
                world["started"] = await data(
                    ws, "s3", "review.start", {"submissionId": submission_id}
                )
                world["listAfter"] = await data(
                    ws, "s4", "submission.list", {"repoId": world["repoId"]}
                )
                world["detail"] = await data(
                    ws, "s5", "submission.get", {"submissionId": submission_id}
                )
                return world

        return asyncio.run(scenario())


def test_the_frames_this_page_reads_carry_the_fields_it_uses(
    state_home: Path, tmp_path: Path
) -> None:
    """U06-S03/S04/S07：行/计数/策略的每个字段都来自真帧，不是页面猜的。"""
    world = _scenario(state_home, tmp_path)
    created = world["created"]
    for field in (
        "submissionId",
        "repoId",
        "workstreamId",
        "botId",
        "title",
        "state",
        "headSha",
        "baseSha",
        "createdAt",
        "updatedAt",
    ):
        assert field in created, field
    assert created["state"] == "open" and created["squashed"] is True
    assert created["stat"]["insertions"] >= 1  # 列表行没有 stat，详情/创建应答有

    listing = world["list"]
    assert isinstance(listing["submissions"], list) and listing["submissions"]
    row = listing["submissions"][0]
    # 页面画行走的就是这些字段（stat/botName 不在列表载荷里 → 页面用 submission.get 补，
    # 或退回 head→base 短 sha；不编造 +N −M）。
    for field in (
        "submissionId",
        "repoId",
        "workstreamId",
        "botId",
        "title",
        "state",
        "headSha",
        "baseSha",
        "createdAt",
        "updatedAt",
    ):
        assert field in row, field
    for absent in ("stat", "insertions", "deletions", "botName", "branch", "round"):
        assert absent not in row, absent
    counts = world["list"]["counts"]
    assert counts["open"] == 1 and counts["in_review"] == 0
    assert set(counts) == {
        "open",
        "in_review",
        "changes_requested",
        "accepted",
        "merged",
        "rejected",
        "abandoned",
    }
    # review.start 之后：待审（open+in_review）仍是 2 个桶里的同一个数，进行中 0→1。
    after = world["listAfter"]["counts"]
    assert after["open"] == 0 and after["in_review"] == 1
    assert world["started"]["state"] == "in_review"

    detail = world["detail"]
    assert detail["policy"]["effective"] == "manual"
    assert detail["policy"]["configured"] == "auto"
    assert detail["policy"]["reviewerBotId"] is None
    codes = {blocker["code"] for blocker in detail["policy"]["blockers"]}
    assert "NO_REVIEWER" in codes
    assert detail["stat"]["filesChanged"] >= 1
    assert isinstance(detail["rounds"], list) and detail["rounds"]
    assert detail["rounds"][0]["reviewerBotId"] is None  # 没有编造维护者
    assert isinstance(detail["comments"], list)


def test_dispatch_answers_with_the_kernel_task_id(state_home: Path, tmp_path: Path) -> None:
    """U06-S05：`task.dispatch` 立即答 `queued`，taskId 由内核铸；`task.status` 读得回。"""
    import asyncio

    import websockets

    from tests.gateway_util import decode_frame, frame_result, in_process_kernel

    repo = _make_repo(tmp_path / "dispatch")

    async def call(
        ws: Any, request_id: str, method: str, params: dict[str, object]
    ) -> dict[str, Any]:
        await ws.send(
            json.dumps({"type": "req", "id": request_id, "method": method, "params": params})
        )
        while True:
            frame = decode_frame(await ws.recv())
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame

    async def data(ws: Any, request_id: str, method: str, params: dict[str, object]) -> Any:
        return frame_result(await call(ws, request_id, method, params))["data"]

    async def scenario(kernel: Any) -> dict[str, Any]:
        ticket, ws_path = kernel.fetch_page()
        async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
            bound = await data(ws, "b1", "repo.bind", {"path": str(repo)})
            bot = await data(
                ws, "b2", "bot.create", {"name": "runner", "repoId": str(bound["repoId"])}
            )
            dispatched = await data(
                ws, "d1", "task.dispatch", {"botId": str(bot["botId"]), "prompt": "u06 dispatch"}
            )
            task = await data(ws, "d2", "task.status", {"taskId": str(dispatched["taskId"])})
            return {"dispatched": dispatched, "task": task}

    with in_process_kernel("/gateway/u06d") as kernel:
        world = asyncio.run(scenario(kernel))
    assert world["dispatched"]["state"] == "queued"
    assert world["dispatched"]["taskId"]
    assert world["task"]["taskId"] == world["dispatched"]["taskId"]
    # 没有配 provider 时任务会如实失败（ADAPTER_UNAVAILABLE），但**派活本身**已经发生。
    assert world["task"]["state"] in {"queued", "running", "failed", "succeeded", "cancelled"}
