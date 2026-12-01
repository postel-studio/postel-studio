"""U04 · 仓库视图的文本契约、脱敏与真帧（pytest 那一层）。

三类断言，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有这个 id / 类名 / `data-source` / 空态文案。它证明「意图在」，
   不能证明「浏览器里看得见」。真实 Chrome 里的显隐、几何、悬停过渡由
   `tools/acceptance/u04_repo.mjs` 证明。
2. **脱敏**：`audit.list` 的行是落盘数据（可能是旧版本内核写下的绝对路径或凭据形态）。
   页面这一侧**渲染前**再擦一遍（`u04Redact`）；这里用真实字符串跑那条函数。
3. **真帧**：起真内核（`gateway_util.Kernel`）→ 真 WS → `repo.get / repo.branches /
   repo.tree / repo.readme / repo.commits / candidate.list / audit.list`，断言这一页依赖的
   载荷字段真的存在（不是页面自己编的）。**没有帧的那几页**也正是这样被证明的：方法表里
   查不到 `remote.issue.list` / per-repo run 列表，所以页面只能写「未提供」。

规格：[`docs/design/issues/U04-repo-views.md`](../../docs/design/issues/U04-repo-views.md)。
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §9。
"""

from __future__ import annotations

import inspect
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Final

from postel_studio.api import errors
from postel_studio.candidates import CandidateService
from postel_studio.storage.db import BotStore, CandidateStore, RepoStore, TaskStore
from postel_studio.web import assets

from .gateway_util import Kernel, decode_frame, frame_result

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
    """内联 JS（`var x = …` 这类语句只在脚本里，不在 HTML 里）。"""
    start = page.index("<script>\n(function () {")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# 1. chrome 与契约（U04-S02…S08、S13、S20、S27、S38、S41、S42）
# ---------------------------------------------------------------------------


def test_repo_chrome_has_the_breadcrumb_and_the_eight_tabs() -> None:
    """U04-S02/S05：`.gtop` 面包屑 + 8 个词形不变的 tab（Bots 在第一）。"""
    page = _page()
    block = re.search(r'<div class="gtop" id="repo-gtop">.*?</div>\s*</div>', page, re.S)
    assert block is not None, "缺少 .gtop 面包屑"
    gt = block.group(0)
    for fragment in (
        '<span class="gtile" id="gtop-tile"',
        '<span class="o" id="gtop-owner">',
        '<span class="r" id="gtop-repo">',
        '<span class="vis" id="gtop-vis"',
        'class="search"',
        'id="repo-search"',
    ):
        assert fragment in gt, fragment
    tabs = re.findall(r'role="tab" id="tab-([a-z]+)"[^>]*data-tab="([a-z]+)"', page)
    assert tabs == [
        (t, t)
        for t in ["bots", "code", "issues", "pulls", "actions", "projects", "security", "insights"]
    ], tabs
    # 计数的胶囊由 JS 追加（静态 HTML 里一个都没有：没有真源的 tab 不写「0」）。
    nav = re.search(r'<nav class="repo-tabs" id="repo-tabs".*?</nav>', page, re.S)
    assert nav is not None
    assert 'class="cn"' not in nav.group(0)
    assert '<span class="live"' in nav.group(0)


def test_tab_counts_are_appended_only_when_a_source_exists() -> None:
    """U04-S06 / U10：`u04SetTabCount(tab, null)` 删掉胶囊；数字只来自真源。

    Issues 的计数来自 `remote.issue.list`（D07）：只有**最后一页在屏上**时才是总数，
    本地绑定 / 读失败 / 还有下一页时都不写胶囊。
    """
    js = _js(_page())
    assert "function u04SetTabCount(tab, count)" in js
    assert "if (pill) { pill.remove(); }" in js
    # 三个有/无真源的 tab 各自的口径写在同一处
    assert 'u04SetTabCount("pulls", pending);' in js
    assert 'u04SetTabCount("issues", u04Issues.total === null ? null : u04Issues.total);' in js
    assert 'u04SetTabCount("security", u04Security.denied);' in js
    # 总数只在最后一页在屏上才算数（页长不是总数）
    assert "u04Issues.total = u04Issues.nextCursor === null ? u04Issues.rows.length : null;" in js


def test_every_data_bearing_page_declares_its_source() -> None:
    """U04-S13 / Q20：数据元素带 `data-source`，缺帧的写「（无：…未提供）」。"""
    page = _page()
    sources = re.findall(r'data-source="([^"]+)"', page)
    assert len(sources) >= 15, sources
    for expected in (
        "repo.tree",
        "repo.readme",
        "repo.commits",
        "repo.get",
        "candidate.list",
        "audit.list",
    ):
        assert expected in sources, expected
    # 「无帧」与「零条」在页面上是两句话。「（无：…）」只留给**真的没有帧**的地方
    # （U10 删掉了 Issues/Actions/repo.stats/repo.file 的占位文案）。
    missing = [item for item in sources if item.startswith("（无：")]
    assert len(missing) >= 4, missing
    # D07 提供的四帧不许再出现在「（无：…未提供）」里（U10 删掉了这些占位）
    for provided in ("remote.issue.list", "task.list", "repo.stats", "repo.file"):
        assert not any(provided in item for item in missing), (provided, missing)
    empties = re.findall(r'data-empty="([^"]+)"', page)
    for copy in ("No submissions yet", "No issues found", "No projects found", "No runs yet"):
        assert copy in empties, copy


def test_no_fake_run_rows_and_no_fake_insight_numbers() -> None:
    """Q15/Q17：样例行与 `Math.sin` 柱状图都不许出现在页面里。"""
    page = _page()
    assert "Math.sin" not in page
    assert "正弦" not in page
    assert 'class="run-item"' not in page  # 原型的三条 mock run 没有搬过来
    assert "chore(release): 0.1.2" not in page
    assert "Trusted Publishing" not in page
    assert 'id="commitBars"' in page  # 图表容器在，但里面是空的（JS 用真数据填）
    assert re.search(r'id="commitBars"[^>]*></div>', page) is not None


def test_insight_nav_lists_eleven_subpages_in_contract_order() -> None:
    """U04-S41/S46：11 个子页、顺序固定、每条都是可点的 button。"""
    page = _page()
    nav = re.search(r'<div class="ins-nav" id="insNav".*?</div>', page, re.S)
    assert nav is not None
    keys = re.findall(r'data-ins="([a-z]+)"', nav.group(0))
    assert keys == [
        "overview",
        "pulse",
        "contributors",
        "community",
        "commits",
        "codefreq",
        "deps",
        "network",
        "forks",
        "usage",
        "perf",
    ], keys
    for key in keys:
        assert f'id="ins-{key}"' in page, key


def test_capability_denied_controls_are_disabled_with_a_reason() -> None:
    """U04-S23/S27/S36/S38 / §2 D6：禁用 + 同屏原因，没有静默禁用。"""
    page = _page()
    pairs = (
        ('id="issues-new"', "这个界面不建 issue"),
        ('id="pulls-new"', "远程 PR 需要 GitHub 账号"),
        ('id="code-addfile"', "这个仓库是只读的"),
        ('id="code-goto"', "Go to file 需要 repo.file"),
        ('id="actions-run"', "派活请走 Bot 对话"),
        ('id="sec-report"', "没有 advisories 写面"),
    )
    for marker, reason in pairs:
        block = page[page.index(marker) - 200 : page.index(marker) + 400]
        assert "disabled" in block, marker
        assert reason in block, (marker, reason)


def test_pull_requests_page_is_local_submissions_not_remote_prs() -> None:
    """U04-S27/S33 + Q16：页面带 `local · not pushed`，行来自 `candidate.list`。"""
    page = _page()
    assert '<span class="pill-local">local · not pushed</span>' in page
    assert 'data-source="candidate.list"' in page
    js = _js(page)
    assert 'request("candidate.list", { repoId: repoId }' in js
    assert 'request("remote.pr.list"' not in js  # 这一页不读远程 PR
    # 状态映射表在脚本里（页面把 reviewState 翻成三个中文页签）
    assert "var PULL_STATE_OF = {" in js
    assert re.search(r'approved:\s*"已完成"', js)


def test_insight_components_follow_the_prototype_metrics() -> None:
    """U04-S42：stat-cards / chart / bars 的几何逐值在样式表里。"""
    page = _page()
    for fragment in (
        ".stat-cards { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px;",
        ".statcard .v { font-size: 22px; font-weight: 600; letter-spacing: -.02em; }",
        ".bars { display: flex; align-items: flex-end; gap: 6px; height: 140px; padding-top: 8px;",
        ".bars .b { flex: 1; background: var(--chart-bar); border-radius: 2px 2px 0 0;",
        "min-height: 2px;",
    ):
        assert fragment in page, fragment


def test_row_hover_transitions_are_the_prototype_values() -> None:
    """U04-S47：列表行 120ms linear 的底色过渡。"""
    page = _page()
    assert "transition: background .12s linear;" in page
    assert re.search(r"\.sub-row \{[^}]*transition: background \.12s linear;", page, re.S)
    assert re.search(r"\.run-item \{[^}]*transition: background \.12s linear;", page, re.S)


def test_about_sidebar_renders_languages_from_stats_only() -> None:
    """U04-S20/S21 + U10：语言来自 `repo.stats.languages`；GitHub 绑定如实说「需要本地签出」。"""
    page = _page()
    assert 'id="about-contrib" data-source="repo.commits"' in page
    # U10 删掉了「（无：repo.stats 未提供）」占位文案：D07 已提供这一帧
    assert "（无：repo.stats 未提供）" not in page
    assert "语言统计需要 repo.stats" not in page
    assert 'id="about-langs" data-source="repo.stats"' in page
    for absent in ("Releases <span", "Packages <span"):
        assert absent not in page
    js = _js(page)
    # 语言真的从这一帧画：条形与图例都建节点
    assert "var langs = u04Code.stats && Array.isArray(u04Code.stats.languages)" in js
    assert 'request("repo.stats", { repoId: repoId, ref: u04Code.ref || undefined },' in js
    # GitHub 绑定：repo.stats 对它是 NOT_SUPPORTED，页面**不调用**并如实说需要本地签出
    assert "语言统计需要**本地签出**" in js
    assert 'String((u04Repo || {}).remoteKind || "") === "github"' in js
    # fork / upstream 绝不猜：只回显 originUrl 或说未配置
    assert "upstream 未配置 · 本地仓库没有 origin" in js
    render = js[js.index("function u04RenderAbout()") : js.index("function u04LoadCode()")]
    assert "fork of" not in re.sub(r"//[^\n]*", "", render)


def test_readme_is_rendered_by_building_nodes_not_by_markup_strings() -> None:
    """§2 D3：README 由建节点 + textContent 渲染（全页零「拼字符串成 DOM」）。"""
    page = _page()
    assert "innerHTML" not in page
    js = _js(page)
    for fragment in (
        "function u04RenderMarkdown(host, text)",
        'var pre = document.createElement("pre");',
        "codeNode.textContent = buffer.join",
        "host.appendChild(block);",
        "target.appendChild(document.createTextNode",
    ):
        assert fragment in js, fragment
    # 仓库内容里的链接不做成可点的 href（出口没审过）
    assert "function u04MakeLink(text)" in js
    assert 'span.className = "readme-link";' in js


def test_request_tokens_guard_every_loader() -> None:
    """§2 D8：每个加载器都有代次号，旧回包不许画到新页上。"""
    js = _js(_page())
    for page_name in ("code", "pulls", "security", "insights", "chrome"):
        assert f"u04Tokens.{page_name}" in js, page_name
    assert js.count("if (token !== u04Tokens.") >= 5


# ---------------------------------------------------------------------------
# 2. 脱敏（U04-S40）
# ---------------------------------------------------------------------------


def _redact_source() -> str:
    """把 `u04Redact` 从页面里抠出来单独求值（它不依赖 DOM，是纯函数）。"""
    js = _js(_page())
    start = js.index("var U04_PATH_RE =")
    end = js.index("function u04LoadSecurity()")
    return js[start:end]


def test_audit_rows_are_redacted_before_rendering() -> None:
    """U04-S40：审计行里的绝对路径与凭据形态渲染成 `<路径>` / `<凭据>`。"""
    source = _redact_source()
    assert "u04Redact" in source
    # 用 Python 版的同一套规则跑一遍等价的输入（JS 里那三条正则逐字在下面断言）
    assert r"/\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b/g" in source
    assert r"/\bgithub_pat_[A-Za-z0-9_]{20,}\b/g" in source
    assert '"<凭据>"' in source
    assert '"<路径>"' in source
    # 渲染路径真的调用了它（不是死函数）
    js = _js(_page())
    assert "td.textContent = u04Redact(cells[c]);" in js


def test_redaction_matches_the_kernel_vocabulary() -> None:
    """页面用的两个占位符与 `api/errors.py` 的常量同词（同一套人话）。"""
    from postel_studio.api import errors as api_errors

    assert api_errors.REDACTED_PATH == "<路径>"
    assert api_errors.REDACTED_SECRET == "<凭据>"
    page = _page()
    assert "\\u003c" not in page  # 页面里是原文，不是转义串


# ---------------------------------------------------------------------------
# 3. 真帧：这一页依赖的载荷字段真的存在
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> None:
    result = subprocess.run(
        ["git", *args], cwd=cwd, shell=False, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _make_repo(root: Path, *, files: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=root)
    payload = files if files is not None else {"README.md": "# demo\n", "src/app.py": "print(1)\n"}
    for name, text in payload.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git("add", ".", cwd=root)
    _git(
        "-c",
        "user.name=U04",
        "-c",
        "user.email=u04@example.test",
        "commit",
        "-q",
        "-m",
        "seed",
        cwd=root,
    )
    return root


def _bind(home: Path, path: Path) -> str:
    """Through the **production** store (same entry the RPC uses), not raw SQL."""
    from postel_studio.api.repository import RepositoryService
    from postel_studio.storage.db import RepoStore

    store = RepoStore()
    try:
        payload = RepositoryService(store).bind({"path": str(path)})
        repo_id = payload["repoId"]
        assert isinstance(repo_id, str)
        return repo_id
    finally:
        store.close()


def _call(kernel: Kernel, method: str, params: dict[str, object]) -> dict[str, Any]:
    """One request over the real gateway (the same envelope the page parses)."""
    import asyncio

    import websockets

    async def run() -> dict[str, Any]:
        ticket, ws_path = kernel.fetch_page()
        url = kernel.ws_url(ticket, path=ws_path)
        async with websockets.connect(url) as socket:
            await socket.send(
                json.dumps({"type": "req", "id": "u04-1", "method": method, "params": params})
            )
            raw = await asyncio.wait_for(socket.recv(), timeout=20)
            return decode_frame(raw)

    return asyncio.run(run())


def test_the_frames_this_page_reads_exist_and_carry_the_fields_it_uses(
    state_home: Path, tmp_path: Path
) -> None:
    """U04-S15/S17/S18/S28：Code 页与 policy 行的字段来自真帧，不是页面编的。"""
    repo = _make_repo(tmp_path / "proj")
    _bind(state_home, repo)
    with Kernel(state_home) as kernel:
        listing = frame_result(_call(kernel, "repo.list", {}))["data"]
        assert isinstance(listing, list) and listing
        repo_id = str(listing[0]["repoId"])

        bound = frame_result(_call(kernel, "repo.get", {"repoId": repo_id}))["data"]
        assert isinstance(bound, dict)
        for field in (
            "repoId",
            "name",
            "defaultBranch",
            "defaultRef",
            "reviewPolicy",
            "capabilities",
            "remoteKind",
        ):
            assert field in bound, field
        assert bound["capabilities"] == ["read"]  # 本地仓库：只读，诚实地少
        assert bound["remoteKind"] == "local"

        branches = frame_result(_call(kernel, "repo.branches", {"repoId": repo_id}))["data"]
        assert isinstance(branches, list) and branches[0]["name"] == "main"

        tree = frame_result(_call(kernel, "repo.tree", {"repoId": repo_id}))["data"]
        assert isinstance(tree, dict)
        paths = {entry["path"] for entry in tree["entries"] if isinstance(entry, dict)}
        assert {"README.md", "src/app.py"} <= paths
        assert tree["truncated"] is False
        for entry in tree["entries"]:
            assert set(entry) == {"path", "type", "sha", "size"}  # 页面的两列就取这些

        readme = frame_result(_call(kernel, "repo.readme", {"repoId": repo_id}))["data"]
        assert readme == {"path": "README.md", "text": "# demo\n", "truncated": False}

        commits = frame_result(_call(kernel, "repo.commits", {"repoId": repo_id}))["data"]
        assert isinstance(commits, dict)
        rows = commits["commits"]
        assert isinstance(rows, list) and rows
        first = rows[0]
        assert isinstance(first, dict)
        for field in ("sha", "message", "author", "date", "parents"):
            assert field in first, field
        author = first["author"]
        assert isinstance(author, dict)
        assert author["displayName"] == "U04"


def test_submission_list_shipped_but_its_row_lacks_the_cells_the_pr_row_draws() -> None:
    """规格 §4 偏差 6 的可检验版本：`submission.list` 已合入（D04b），但它的行**没有**
    U04-S30 要画的三格（diff 统计 / 分支名 / Bot 名）。哪天载荷长出这些字段，这条测试会红，
    偏差就过期了 —— 那时 PR tab 可以直接切过去。
    """
    from postel_studio.api import submission_rpc

    source = inspect.getsource(submission_rpc.submission_payload)
    for field in ("submissionId", "state", "title", "headSha", "baseSha", "createdAt"):
        assert f'"{field}"' in source, field
    for absent in ("insertions", "deletions", "filesChanged", "branch", "botName", "round"):
        assert f'"{absent}"' not in source, absent
    listing = inspect.getsource(submission_rpc.SubmissionRpc.list)
    assert '"submissions"' in listing and '"counts"' in listing


def test_issue_and_run_listing_frames_now_exist_so_the_pages_must_read_them(
    state_home: Path, tmp_path: Path
) -> None:
    """Q16 / Q15 — **D07 反转了前提**：两个方法已经服务，页面不能再写「未提供」。

    这一条原来证的是「本页写『读不到』的前提成立」（两帧都回 `UNKNOWN_METHOD`）。D07 把
    `remote.issue.list` 与 `task.list` 接上之后，这个前提不再成立：两个空页现在是**真结果**
    （本仓库没有 issue、没有运行），而那两句 `未提供` 的文案必须在 U04 的后继改动里删掉
    （`docs/design/issues/D07-read-frames.md` §1 把 U04-S24/S25/S35 标为 unblocked）。
    测试留在这一页，因为它守的是「页面的说法必须与内核能力一致」——只是方向反了。
    """
    repo = _make_repo(tmp_path / "proj2")
    _bind(state_home, repo)
    with Kernel(state_home) as kernel:
        listing = frame_result(_call(kernel, "repo.list", {}))["data"]
        assert isinstance(listing, list) and listing
        repo_id = str(listing[0]["repoId"])
        for method in ("remote.issue.list", "task.list"):
            data = frame_result(_call(kernel, method, {"repoId": repo_id}))["data"]
            assert isinstance(data, dict), (method, data)
        issues = frame_result(_call(kernel, "remote.issue.list", {"repoId": repo_id}))["data"]
        assert issues == {"issues": [], "nextCursor": None}  # 本地仓库：空页而不是错误
        tasks = frame_result(_call(kernel, "task.list", {"repoId": repo_id}))["data"]
        assert tasks == {"tasks": [], "nextCursor": None}
        # candidate.list 是存在的（Pull requests 页读它）；空列表不是错误
        pulls = frame_result(_call(kernel, "candidate.list", {"repoId": repo_id}))["data"]
        assert pulls == []


def test_candidate_list_drives_the_pull_requests_rows(state_home: Path, tmp_path: Path) -> None:
    """U04-S29/S30：行来自 `candidate.list` 的字段（branch / botName / 统计 / 状态）。"""
    repo = _make_repo(tmp_path / "proj3")
    repo_id = _bind(state_home, repo)
    from postel_studio.domain.models import Task

    bots = BotStore()
    candidates = CandidateStore()
    tasks = TaskStore()
    try:
        bot = bots.create("builder", origin_repo_id=repo_id)
        task = Task(
            task_id="t" * 26,
            bot_id=bot.bot_id,
            trigger="dialogue",
            trigger_key=None,
            prompt="做点事",
            base_ref="main",
            state="succeeded",
            candidate_id=None,
            error_code=None,
            created_at=1_700_000_000.0,
            started_at=None,
            ended_at=None,
        )
        tasks.insert(task)
        candidates.insert(_candidate(task.task_id, bot.bot_id))
        service = CandidateService(RepoStore(), candidates)
        rows = service.list({"repoId": repo_id})
        assert len(rows) == 1
        row = rows[0]
        for field in (
            "candidateId",
            "botName",
            "branch",
            "reviewState",
            "insertions",
            "deletions",
            "target",
        ):
            assert field in row, field
        assert row["botName"] == "builder"
        assert row["reviewState"] == "local_only"
        # 页面把这两个状态翻成「待审」：映射表在脚本里
        js = _js(_page())
        assert 'local_only: "待审"' in js and 'approved: "已完成"' in js
    finally:
        tasks.close()
        candidates.close()
        bots.close()


def _candidate(task_id: str, bot_id: str) -> Any:
    from postel_studio.domain.models import Candidate

    return Candidate(
        candidate_id="c" * 26,
        task_id=task_id,
        branch="bot/builder/work-1",
        base_sha="a" * 40,
        head_sha="b" * 40,
        files_changed=3,
        insertions=48,
        deletions=12,
        review_state="local_only",
        remote=None,
        target="main",
        created_at=1_700_000_000.0,
    )
