"""S3 的**反向验证**固化：注入缺陷 → 断言已有的某条测试真的会红。

**为什么要一个文件专门干这件事**：正着跑测试只能证明"现在的代码是绿的"，
不能证明"测试守得住这条约束"。S3 实施期间我在 `/tmp` 里手跑了 15 条反向验证，
其中一条当场暴露了一个假测试（`assert GIT_TIMEOUT_SECONDS > 0` 把超时改成 0 也还是绿）。
手工跑在 `/tmp` 里 = 不可复现、下一个人不会跑 —— 所以固化进来（06-pitfalls T23 的同一教训）。

## 实现方式（为什么不 monkeypatch）

一条反向验证的语义是「**改掉实现文件的那一行**，然后跑**另一条测试**看它红」。要做到这件事，
候选方案只有两种：

- **同进程 monkeypatch**：那些测试要跑真实 git，拆成可 patch 的形态等于改测试本身；
  也 patch 不到"删掉一行代码"这种缺陷。
- **子进程里跑真实 pytest**（采用）：慢一点，但验证的是真的那条测试，注入的也是真的代码改动。

所以这里：把源码文件复制到 `tmp_path`、文本替换掉关键片段、用 `PYTHONPATH` 指向副本跑
真实 pytest、断言退出码非零（测试变红）、最后校验**副本**是不是真的被改了、**原文件**有没有被动。

## 口径与预算

每条是一个真实 pytest 进程，约 0.2–0.8 秒（实测整套 ~4 秒；`gw` 那条要起内核，约 0.5 秒）。
远低于"不许让运行时间翻倍"的红线。如果将来变慢，先合并断言再考虑加 marker ——
**不要**删条目，删了这条防线就没了。

## 一个必须记住的陷阱（T30）

`tests/gateway_util.py:Kernel` 起的是 `.venv/bin/postel-studio`，它装载的是**已安装**的包、
而且显式 `env.pop("PYTHONPATH", None)`。所以：

- 用 `PYTHONPATH` 指向副本**改不到那个内核**；
- 反过来，任何"改网关 → 端到端测试变红"的想法在这里都不成立。

要让**真内核**也读到副本，得用 `python -m pytest`（`-m` 会把 cwd 放进 `sys.path[0]`）。
第二条注入（`repo.bind` 未注册）因此改成跑**进程内 app** 的测试，而不是端到端那条。

S5 的 5 条注入（D12 表）跨 L0 / L3 / 前端三层：`DIFF_FLAGS` 的两个 flag、`run_git` 的
缺省 `decode_errors`、`resolve_commit` 的 `^{commit}`、以及页面里 diff 行的渲染方式。
S7 的 4 条注入针对**写面与状态机**：路径白名单、复用判定、`--force`、baseRef 形状。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
# 跑被测测试时只给它**一个**测试节点，别让它跑整个套件（会套娃、也会超时）
RUN_TIMEOUT_SECONDS = 120


# (注入点文件, 原始片段, 替换成什么, 应当变红的测试, 缺陷说明)
# C06：元组本体按切片领域拆在 `tests/reverse_checks/` 里；这里取装配好的那一份。
# 新增注入请加到对应 family 模块，不要加在这个文件。
from tests.reverse_checks import INJECTIONS  # noqa: E402
from tests.reverse_checks.common import (  # noqa: E402
    _target_test,
)

# S3.5 · U9 的**组合注入**（一次改两处；结构同 INJECTIONS，只是 patches 允许多项）。
#
# U9 要两处同时存在才复现（实测，见 06-pitfalls T32）：(a) id 依赖 origin（S3 的算法）**且**
# (b) `upsert` 按 path 命中时覆盖 `repo_id`。只注入任一处，验收 2/3 都是**绿的**——只有 (b)
# 时新算法算出的 id 本来就相同；只有 (a) 时规则 1 不覆盖 id。单独两半各写成"必须仍然绿"的
# 用例（`_ONLY_*`）。能红的只有 (a)+(b) = S3 的真实代码形态。
#
# 注意 (b) 的参数元组必须一起改：只改 SQL 会红在 `ProgrammingError` 上，那是"红错原因"
# （见 `_RUNTIME_BREAKAGES`）。
_UPSERT_COVERS_ID: tuple[tuple[str, str, str], ...] = (
    (
        "postel_studio/storage/db.py",
        '                    "UPDATE repos SET origin_url = ?, origin_hash = ?,'
        ' default_branch = ?,"',
        '                    "UPDATE repos SET repo_id = ?, origin_url = ?, origin_hash = ?,"\n'
        '                    " default_branch = ?,"',
    ),
    (
        "postel_studio/storage/db.py",
        '                    " added_at = ? WHERE path = ?",\n                    (\n'
        "                        repo.origin_url,",
        '                    " added_at = ? WHERE path = ?",\n                    (\n'
        "                        repo.repo_id,\n"
        "                        repo.origin_url,",
    ),
)


# V04 #1：`submissions` 的「一个 workstream 只有一条活跃提交」由**两道锁**守：store 的
# `BEGIN IMMEDIATE` 预检查与 D02 的 `submissions_active_per_workstream` 部分唯一索引。只拆预检查
# 时 SQLite 仍然拒绝（测试红在 IntegrityError 上，那不算证明了 store 的职责）；只拆索引时 store
# 仍然先答 BUSY。两处一起拆，才复现「同一个 workstream 出现两条活跃提交」——与 S10 #2 同口径。
_V04_ONE_ACTIVE_UNLOCKED: tuple[tuple[str, str, str], ...] = (
    (
        "postel_studio/storage/submission_store.py",
        """                if self._has_active(workstream_id):
                    raise SubmissionStateError(BUSY, _MSG_ACTIVE_EXISTS)""",
        "                if False:  # V04 注入：活跃提交预检查被拆\n"
        "                    raise SubmissionStateError(BUSY, _MSG_ACTIVE_EXISTS)",
    ),
    (
        "postel_studio/storage/db.py",
        '    "CREATE UNIQUE INDEX submissions_active_per_workstream ON submissions'
        ' (workstream_id)"\n'
        "    \" WHERE state IN ('open', 'in_review', 'changes_requested')\",",
        "    # V04 注入：部分唯一索引被拆（一个 workstream 可以有多条活跃提交）",
    ),
)

# U9(a)：调用方把 `repo_id()` 换回「有 origin 用 URL 哈希」。import + 调用点两段必须一起注入。
_OLD_ID_ALGORITHM: tuple[tuple[str, str, str], ...] = (
    (
        "postel_studio/api/repository.py",
        "from postel_studio.domain.models import Repo, origin_hash, ref_name_ok, repo_id",
        "from postel_studio.domain.models import ("
        "Repo, origin_hash, ref_name_ok, repo_id, repo_id_for_origin)",
    ),
    (
        "postel_studio/api/repository.py",
        "                repo_id=repo_id(str(root)),",
        "                repo_id=repo_id_for_origin(origin) if origin else repo_id(str(root)),",
    ),
)

# S11 #3：两道「无事可做」守卫必须一起拆，单独拆任一道测试仍是绿的（T45）。
_S11_NO_CHANGE_GUARDS: tuple[tuple[str, str, str], ...] = (
    (
        "postel_studio/candidates.py",
        "        if not dirty and head == base_sha:\n            return None",
        "        if False:\n            return None",
    ),
    (
        "postel_studio/candidates.py",
        "        if head == base_sha:\n            return None",
        "        if False:\n            return None",
    ),
    (
        "postel_studio/candidates.py",
        "        if stat is None or stat.files_changed == 0:\n            return None",
        "        if False:\n            return None",
    ),
)

COMPOSITE_INJECTIONS: tuple[tuple[tuple[tuple[str, str, str], ...], str, str], ...] = (
    # ---- D04a #2：账户 JSON 里的凭据形态字段绝不能进 DB ----
    # 迁移只提升白名单里的**非机密**字段。把原始 payload 透传给迁移、并让 `token_ref`
    # 直接取那个字段值，就把"vault 引用"变成了"库里存密钥"——目标测试对 DB 全部列、sqlite_master
    # 与原始字节的搜索必须红。
    (
        (
            (
                "postel_studio/storage/db.py",
                '    return {\n        "login": login,\n',
                '    return {\n        "access_token": payload.get("access_token"),'
                '  # D04a #2 注入\n        "login": login,\n',
            ),
            (
                "postel_studio/storage/db.py",
                "                    scopes_json,\n"
                "                    GITHUB_ACCESS_TOKEN_REF,\n"
                "                    connected_at,\n",
                "                    scopes_json,\n"
                '                    str(account.get("access_token") or GITHUB_ACCESS_TOKEN_REF),\n'
                "                    connected_at,\n",
            ),
            (
                "postel_studio/storage/db.py",
                "                        scopes_json,\n"
                "                        GITHUB_ACCESS_TOKEN_REF,\n"
                "                        connected_at,\n",
                "                        scopes_json,\n"
                '                        str(account.get("access_token")\n'
                "                            or GITHUB_ACCESS_TOKEN_REF),\n"
                "                        connected_at,\n",
            ),
        ),
        _target_test("test_token_never_reaches_the_database", file="test_remote_accounts"),
        "D04a #2：迁移把账户 JSON 里的 token 字段当 token_ref 落库 → 密钥进入数据库",
    ),
    (
        _S11_NO_CHANGE_GUARDS,
        _target_test(
            "test_no_change_task_stays_succeeded_without_candidate", file="test_candidate"
        ),
        "S11 #3（组合）：两道 no-change 守卫一起拆 → 空任务不得仍无候选",
    ),
    (
        _OLD_ID_ALGORITHM + _UPSERT_COVERS_ID,
        _target_test("test_rebinding_after_origin_added_updates_the_row"),
        "U9 完整形态（旧算法 + upsert 覆盖 id）：验收 2 的用例必须红",
    ),
    (
        _OLD_ID_ALGORITHM + _UPSERT_COVERS_ID,
        _target_test("test_unbound_legacy_id_is_still_reachable_after_origin_change"),
        "U9 完整形态：验收 3 的用例必须红",
    ),
    (
        _OLD_ID_ALGORITHM + _UPSERT_COVERS_ID,
        _target_test("test_binding_an_existing_v1_row_keeps_its_legacy_id"),
        "U9 完整形态：v1 老行的 id 在下一次 bind 被覆盖（D3 的留痕被抹掉）",
    ),
    # ---- S10 #2：BUSY 的两道锁一起拆（D5）----
    # 只拆 orchestrator 的检查时，`tasks_active_per_bot` 唯一索引照样拦（上面 S10 #2 注释
    # 里的单条注入已实测：目标测试保持绿——这正是"两道锁互为后备"的证据）。两道一起拆，
    # 第二次 dispatch 必然插进活跃行 → 目标测试必须红。
    (
        (
            (
                "postel_studio/orchestrator.py",
                "        if self._tasks.active_for_bot(bot.bot_id) is not None:",
                "        if False:  # 注入：活跃任务检查跳过",
            ),
            (
                "postel_studio/storage/db.py",
                "    CREATE UNIQUE INDEX tasks_active_per_bot ON tasks (bot_id)"
                " WHERE state IN ('queued', 'running');",
                "    -- 注入：唯一索引拆掉",
            ),
        ),
        _target_test("test_second_dispatch_while_active_is_busy", file="test_dispatch"),
        "S10 #2（组合）：检查 + 唯一索引一起拆 → 第二刀并发派活必须被拒（测试红）",
    ),
    # ---- S15：终态封死由两道锁共同保证，必须两处一起拆才复现（同 S10 #2 的口径）----
    # 只拆 TASK_TERMINAL 守卫时，TASK_TRANSITIONS 里没有 interrupted 这个 key，`allowed`
    # 仍是 None —— 目标测试照样绿。只有「守卫拆掉 + 补一条 interrupted→succeeded 边」
    # 才真正推翻「已中断任务永不撒谎成 succeeded」。
    (
        (
            (
                "postel_studio/domain/models.py",
                "    if current in TASK_TERMINAL:\n        return False",
                "    if False:  # 注入：终态守卫拆掉\n        return False",
            ),
            (
                "postel_studio/domain/models.py",
                '    "running": frozenset({"succeeded", "failed", "cancelled", "interrupted"}),\n}',
                '    "running": frozenset({"succeeded", "failed", "cancelled", "interrupted"}),\n'
                '    "interrupted": frozenset({"succeeded"}),\n}',
            ),
        ),
        _target_test("test_interrupted_cannot_become_succeeded", file="test_recovery"),
        "S15 #2（组合）：终态守卫拆掉 + interrupted→succeeded 放行 → 中断任务被伪装成成功",
    ),
    # ---- V04 #1：一个 workstream 一条活跃提交的两道锁（store 预检查 + D02 部分唯一索引）----
    (
        _V04_ONE_ACTIVE_UNLOCKED,
        _target_test("test_store_refuses_a_second_active_submission", file="test_submissions"),
        "V04 #1（组合）：预检查 + 部分唯一索引一起拆 → 同一个 workstream 出现两条活跃提交",
    ),
    # ---- S17 #5（组合）：符号链接守卫 + 越根 containment 一起拆，才回放审查的泄漏 ----
    (
        (
            (
                "postel_studio/memory/inject.py",
                "    if path.is_symlink():\n"
                '        return ContextSource(path=rel, level=level, bytes=0, skipped="symlink")',
                "    if False:  # injected: 符号链接守卫被拆\n        pass",
            ),
            (
                "postel_studio/memory/inject.py",
                "    if not resolved.is_relative_to(root):\n"
                "        return ContextSource(path=rel, level=level, bytes=0, "
                'skipped="outside-root")',
                "    if False:  # injected: containment 被拆\n        pass",
            ),
        ),
        _target_test("test_symlinks_outside_repo_never_enter_prompt", file="test_injection"),
        "S17 #5（组合）：越根读取守卫被拆 → 仓库外 secret 进入 Agent prompt",
    ),
)


@pytest.fixture(scope="module")
def patched_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """一份可写的 `src` 副本（每次注入都在它上面改，原 `source_root` 只读）。"""
    root = tmp_path_factory.mktemp("reverse-src")
    shutil.copytree(SOURCE_ROOT, root / "src")
    return root / "src"


def _snapshot(source: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(source)): path.read_bytes()
        for path in sorted(source.rglob("*.py"))
        if "__pycache__" not in path.parts
    }


def _run_target_test(source: Path, node: str) -> subprocess.CompletedProcess[str]:
    """用**副本**源码跑一条真实 pytest。`PYTHONPATH` 前置副本，项目根保留在后。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(source), str(REPO_ROOT)])
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # 别往副本里写 __pycache__（会污染快照对比）
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-cov",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            node,
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_SECONDS,
        check=False,
    )


def test_sanity_the_copy_is_really_what_runs(patched_source: Path) -> None:
    """**前提**：副本源码真的会被 import 到（否则下面所有"变红"都可能来自别的原因）。

    验证办法：在副本里把一个模块常量改成一个哨兵值，读回来必须是哨兵。
    这条要是红了，说明 `PYTHONPATH` 没起作用——那么 INJECTIONS 里的"变红"全部不可信。
    """
    module = patched_source / "postel_studio" / "domain" / "models.py"
    original = module.read_text(encoding="utf-8")
    try:
        module.write_text(
            original.replace("REPO_ID_LENGTH: Final = 12", "REPO_ID_LENGTH: Final = 77"),
            encoding="utf-8",
        )
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                "from postel_studio.domain.models import REPO_ID_LENGTH;"
                "print(REPO_ID_LENGTH);"
                "import postel_studio;print(postel_studio.__file__)",
            ],
            cwd=REPO_ROOT,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(patched_source), str(REPO_ROOT)]),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert probe.returncode == 0, probe.stderr
        first, imported = probe.stdout.split()
        assert first == "77", f"副本没生效：读到的是 {first}"
        assert imported.startswith(str(patched_source)), f"import 到的是 {imported}"
    finally:
        module.write_text(original, encoding="utf-8")


def _apply_patches(source: Path, patches: tuple[tuple[str, str, str], ...]) -> dict[str, str]:
    """把一组补丁打到**副本**上，返回「文件 → 原始内容」（供 `finally` 复原）。

    两条纪律（S3.5 加的第一条）：

    1. **锚点必须恰好命中一次**：`str.count(old)` 不是 1 就当场失败。S3.5 改 `db.py` 时它当场
       抓到过一条旧锚点静默失配（`UPDATE` 里不再有 `repo_id`，那条注入会退化成空操作而永远绿）。
    2. 同一文件的多段补丁**按顺序叠加**（后一段在前一段的结果上找锚点）。
    """
    pristine: dict[str, str] = {}
    for file, old, new in patches:
        path = source / file
        if file not in pristine:
            pristine[file] = path.read_text(encoding="utf-8")
        text = path.read_text(encoding="utf-8")
        hits = text.count(old)
        assert hits == 1, f"{file} 里锚点命中 {hits} 次（应恰好 1 次）：{old[:60]!r}"
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return pristine


def _restore_patches(source: Path, pristine: dict[str, str]) -> None:
    """复原副本（**必须**在 `finally` 里调：下一个参数化用例还要用同一份副本）。"""
    for file, text in pristine.items():
        (source / file).write_text(text, encoding="utf-8")


# 注入后目标测试"红"的**成因**不能是这些：它们说明"注入把代码弄坏了"，与"这条约束有没有被
# 守住"无关。实测踩过一次：只改 UPDATE 的 SQL 而忘了补参数元组，测试红在
# `sqlite3.ProgrammingError: Incorrect number of bindings supplied` 上——那次"红"什么也没证明。
_RUNTIME_BREAKAGES: tuple[str, ...] = (
    "ProgrammingError",
    "OperationalError",
    "NameError",
    "AttributeError",
    "ImportError",
    "ModuleNotFoundError",
    "TypeError",
)


def _assert_red_for_the_right_reason(
    result: subprocess.CompletedProcess[str], test_node: str, description: str
) -> None:
    """目标测试必须**红**，且红在断言上（不是注入把代码改坏了）。"""
    assert result.returncode != 0, (
        f"注入「{description}」之后 {test_node} **仍然是绿的**——这条测试守不住这个约束。\n"
        f"stdout:\n{result.stdout[-2000:]}\nstderr:\n{result.stderr[-1000:]}"
    )
    output = result.stdout + result.stderr
    for breakage in _RUNTIME_BREAKAGES:
        assert breakage not in output, (
            f"注入「{description}」之后目标测试红在 {breakage} 上——注入后的代码没跑起来，"
            f"这次变红**不说明**那条约束被守住。\nstdout:\n{result.stdout[-1500:]}"
        )


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    INJECTIONS,
    ids=[item[4] for item in INJECTIONS],
)
def test_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """注入缺陷 → 目标测试**必须**变红；同时断言副本真的被改了、原文件没被动。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
        if os.environ.get("REVERSE_SHOW_RED") == "1":
            # 09 §3.4：自报要能贴原始输出。加 -s 跑即可把「注入后那条测试怎么红的」印出来，
            # 规格与 PR 体里的红输出因此是可复现的，而不是从 /tmp 里抄的。
            print(f"\n--- injected: {description} ---\n{result.stdout[-1200:]}")
    finally:
        _restore_patches(patched_source, pristine)


@pytest.mark.parametrize(
    ("patches", "test_node", "description"),
    COMPOSITE_INJECTIONS,
    ids=[item[2] for item in COMPOSITE_INJECTIONS],
)
def test_composite_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    patches: tuple[tuple[str, str, str], ...],
    test_node: str,
    description: str,
) -> None:
    """一次改两处（U9 必须如此，见 `COMPOSITE_INJECTIONS` 的注释）→ 目标测试**必须**变红。"""
    pristine = _apply_patches(patched_source, patches)
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


@pytest.mark.parametrize(
    ("patches", "label"),
    [
        (_OLD_ID_ALGORITHM, "只有 (a)：算法退回「有 origin 用 URL 哈希」"),
        (_UPSERT_COVERS_ID, "只有 (b)：upsert 按 path 命中时覆盖 repo_id"),
    ],
    ids=["only-old-id-algorithm", "only-upsert-covers-id"],
)
def test_each_half_of_u9_alone_keeps_stability_green(
    patched_source: Path, patches: tuple[tuple[str, str, str], ...], label: str
) -> None:
    """单独注入 U9 的任一半时，验收 2/3 的用例**必须仍然绿**——D1 由两道锁共同保证。

    | 注入状态 | 验收 2/3 | 原因 |
    |---|---|---|
    | (a)+(b)（= S3 真实代码） | **红** | U9 复现，见 `COMPOSITE_INJECTIONS` |
    | 只有 (a) | 绿 | 规则 1 不写 `repo_id` |
    | 只有 (b) | 绿 | 同一路径算出的 id 本来就相同 |

    红了说明"另一半"不再独立兜住 D1，先看 `COMPOSITE_INJECTIONS` 里的条目。
    """
    pristine = _apply_patches(patched_source, patches)
    try:
        for test_node in (
            _target_test("test_rebinding_after_origin_added_updates_the_row"),
            _target_test("test_unbound_legacy_id_is_still_reachable_after_origin_change"),
        ):
            result = _run_target_test(patched_source, test_node)
            assert result.returncode == 0, (
                f"{label} 单独存在就把 {test_node} 弄红了——D1 的两道锁不再各自独立。\n"
                f"stdout:\n{result.stdout[-2000:]}\nstderr:\n{result.stderr[-1000:]}"
            )
    finally:
        _restore_patches(patched_source, pristine)


def test_repository_source_is_never_modified(patched_source: Path) -> None:
    """所有反向验证都只改副本；跑完之后**仓库里的 `src/` 必须逐字节没变**。

    这条是这套机制的安全锁：注入逻辑一旦写错（例如忘了用副本），它会当场抓住。
    """
    before = _snapshot(SOURCE_ROOT)
    assert _snapshot(patched_source) == before, "副本与仓库源码不一致（复原有问题）"
    assert _snapshot(patched_source)  # 非空，别让一个空 dict 蒙过去


# ---------------------------------------------------------------------------
# U08 · marker 渲染：两条不变式各配一组注入（**只在文件末尾追加**，见规格 §7）
# ---------------------------------------------------------------------------
#
# 两条不变式是本切片的全部意义，所以它们各自要有一条反向验证：
#
#   1. **不可信正文不能变成 chip**（doc 14 §4）。注入方式是"假装这条正文可信"——把
#      `markers.view.page_models` 的 `honoured=trusted` 改成 `honoured=True`。这正是把
#      trust 写成 UI 决定时会发生的事。
#   2. **墓碑必须渲染成中性态**（doc 14 §5.2）。注入方式是把模型里的 `state` 直接写成
#      `active`——一个"看起来更友好"的渲染器 bug：历史里的删掉的 Bot 会变成可点击的。
#
# 第三条（`trusted` 的默认值）故意**不**注入：那需要改 `api/`，而 D06 的载荷契约用例会先红，
# 它证明的是另一件事（字段集），放在这里会让"哪条测试守住了 trust"变成两件事。
_U08_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/markers/view.py",
        (
            "        _model(parse_body(raw_body, honoured=trusted), "
            "trusted=trusted, resolver=resolver)"
        ),
        ("        _model(parse_body(raw_body, honoured=True), trusted=trusted, resolver=resolver)"),
        _target_test("test_untrusted_body_has_no_mention_parts", file="test_markers_view"),
        "不可信正文也采信 marker（伪装成 Bot）",
    ),
    (
        "postel_studio/markers/view.py",
        '        "state": mention.state.value,',
        '        "state": "active",',
        _target_test(
            "test_b8_tombstone_renders_the_deleted_state_with_the_row_name",
            file="test_markers_view",
        ),
        "墓碑 chip 渲染成 active（历史里删掉的 Bot 又活过来了）",
    ),
    (
        "postel_studio/markers/view.py",
        '        "state": header.state.value,',
        '        "state": "active",',
        _target_test("test_b8_tombstoned_bot_header_degrades_too", file="test_markers_view"),
        "墓碑作者行渲染成 active（正文作者不显示「已删除」）",
    ),
    (
        "postel_studio/markers/view.py",
        (
            "    name = mention.display_name if mention.display_name is not None "
            "else mention.visible_name"
        ),
        '    name = mention.display_name or ""',
        _target_test(
            "test_b7_unknown_id_is_unresolved_with_the_visible_name", file="test_markers_view"
        ),
        "未解析提及不再保留可见名字（变成猜/空名字）",
    ),
    (
        "postel_studio/api/protocol_payload.py",
        "    model = (\n        body_model\n        if body_model is not None\n"
        "        else markers_view.body_model(row.body, trusted=True, lookup=_unknown_bot)\n    )",
        "    model = markers_view.body_model(row.body, trusted=True, lookup=_unknown_bot)",
        _target_test(
            "test_thread_messages_resolve_active_deleted_and_unresolved",
            file="test_u08_marker_payload",
        ),
        "载荷忽略调用方解析好的模型（一页一次的身份批解析作废，全部退化 unresolved）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U08_INJECTIONS,
    ids=[item[4] for item in _U08_INJECTIONS],
)
def test_u08_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U08 的两条不变式（不可信不画 chip / 墓碑渲染中性）各有一条注入证明测试守得住。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# U06 · 变更收件箱：两条「页面不许编数据」的注入（append-only，写在文件末尾）
#
# C06 可能把 INJECTIONS 拆成 per-slice 模块；本段刻意不夹进上面的元组，读的是本文件里
# 已有的 `_apply_patches` / `_run_target_test` / `_assert_red_for_the_right_reason`，
# 所以拆分后只需把这段整体搬进 `tests/reverse_checks/u06.py`，不与他人抢同一个 hunk。
# ---------------------------------------------------------------------------

U06_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/web/assets/inbox.py",
        (
            '      ix.counts = payload.counts && typeof payload.counts === "object"'
            " ? payload.counts : null;"
        ),
        "      ix.counts = { open: ix.rows.length, in_review: ix.rows.length,"
        " changes_requested: 0, accepted: 0, merged: 0, rejected: 0, abandoned: 0 };",
        _target_test("test_counts_come_from_submission_list_not_from_rows", file="test_u06_inbox"),
        "U06 计数不是服务端的（U06-S04）：把 counts 换成从画出来的行里数",
    ),
    (
        "postel_studio/web/assets/inbox.py",
        '      request("task.dispatch", { botId: botId, prompt: prompt }, function (err, data) {',
        "      (function (err, data) {  // 本地铸一个 taskId，不发帧",
        _target_test(
            "test_dispatch_calls_task_dispatch_and_never_fabricates_a_task", file="test_u06_inbox"
        ),
        "U06 派活没真派（U06-S05）：taskId 由页面自己铸，不发 task.dispatch",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    U06_INJECTIONS,
    ids=[item[4] for item in U06_INJECTIONS],
)
def test_u06_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U06 的两条注入 → 目标测试**必须**变红（口径与 INJECTIONS 完全一致）。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# U05 · 提交页：两条不变式各配一条注入（**只在文件末尾追加**，见规格 §7）
# ---------------------------------------------------------------------------
#
# 这两条不变式是本切片的全部意义：
#
#   1. **增量视图必须真的要求一个轮次**（Q7）。注入方式是把 `params.roundNo` 从 delta 分支里
#      删掉——页面看起来没变，但两个视图从此返回同一份补丁，"全量 / 增量"就成了一个假开关。
#   2. **集成拒绝必须逐条上屏**（规格 §2 D5）。注入方式是把拒绝渲染器塌成一句「集成失败」，
#      这正好是「用通用错误 toast 代替 blocker + nextStep」的那个缺陷。
#
# 第二条注入故意**不动** `u05RenderOutcome` 的调用点：调用还在、函数还在，只是不再读
# `refusalCode` / `blockers`——比"删掉整段"更接近真实的退化（改的人往往只说「统一成一句
# 失败提示」）。payload 的形状由 `test_integration_refusal_is_an_ok_frame_with_actionable_blockers`
# 单独守着，所以这里红的是**渲染**这一层。
_U05_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/web/assets/submission.py",
        '    if (mode === "delta") { params.roundNo = u05.round; }',
        '    if (mode === "delta") { /* injected: 不再要求轮次 */ }',
        _target_test(
            "test_the_delta_view_requests_a_round_and_the_full_view_does_not",
            file="test_u05_submission_page",
        ),
        "delta 视图不再带 roundNo（全量与增量变成同一份补丁，Q7 开关作废）",
    ),
    (
        "postel_studio/web/assets/submission.py",
        (
            '    head.textContent = "集成被拒绝（" + String(outcome.refusalCode '
            '|| "INTEGRATION_BLOCKED") + "）";\n'
            "    node.appendChild(head);\n"
            '    var list = document.createElement("ul");\n'
            "    var blockers = Array.isArray(outcome.blockers) ? outcome.blockers : [];"
        ),
        (
            '    head.textContent = "集成失败";\n'
            "    node.appendChild(head);\n"
            '    var list = document.createElement("ul");\n'
            "    var blockers = [];"
        ),
        _target_test(
            "test_refusals_are_rendered_as_data_not_as_a_generic_error",
            file="test_u05_submission_page",
        ),
        "拒绝被塌成一句「集成失败」（blocker 码与 nextStep 不再上屏）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U05_INJECTIONS,
    ids=[item[4] for item in _U05_INJECTIONS],
)
def test_u05_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U05 的两条不变式（增量真的要求轮次 / 拒绝逐条上屏）各有一条注入证明测试守得住。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# Q02 · marker 查重必须认作者（公开的 marker 不是凭据）
#
# 09 §2.1：这一刀给写面加了一条安全约束（`expected_author`），所以它必须有一条注入证明
# 「目标测试守得住它」。两条注入分别是这条约束的两半：
#   1. 只按前缀认领（陌生人的评论被当成我们的 → 抑制 + 顶替）；
#   2. vault 只 base64 不加密（「唯一的密文副本」变成一份可 decode 的明文）。
# 与 U06 段同一纪律：append-only，不夹进上面的元组，不与别人的 hunk 抢位置。
# ---------------------------------------------------------------------------

_Q02_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/remote/github/adapter.py",
        "            if comment.author.login.casefold() == wanted:\n",
        "            if True:  # 注入：只按前缀认领，不核对作者\n",
        _target_test(
            "test_g1_a_stranger_cannot_satisfy_our_marker_lookup",
            file="test_q02_security_review",
        ),
        "Q02 #1 / G1：marker 查重不再核对作者（陌生人复制 marker 即可抑制并顶替我们的评论）",
    ),
    (
        "postel_studio/security/vault.py",
        '        ciphertext = self._aes.encrypt(nonce, secret.encode("utf-8"), self._aad(name))',
        '        ciphertext = secret.encode("utf-8")  # 注入：只做 base64，不再加密',
        _target_test(
            "test_token_lives_only_in_the_vault_across_a_real_kernel_run",
            file="test_q02_security_review",
        ),
        "Q02 #2 / C1：vault 只 base64 不加密（唯一的密文副本变成可 decode 的明文）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _Q02_INJECTIONS,
    ids=[item[4] for item in _Q02_INJECTIONS],
)
def test_q02_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """Q02's two write-path/vault invariants each have an injection proving a test holds them."""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# V08 · comment idempotency keys on the attempt, not the Bot
#
# 09 §2.1：这一刀把幂等键从「Bot」改成「这一次尝试」，所以必须有注入证明新测试真的守住它。
#   1. 摘掉 marker 里的 attempt 判别符（连同 round-trip 的核对）→「两条评论」测试必须红；
#   2. 参考 fake 退回作者盲 →「陌生人的 marker 副本」测试必须红；
#   3. 参考 fake 退回子串匹配 →「围栏里的引用」测试必须红（Q02 G3）。
# 与 Q02 段同一纪律：append-only，不夹进上面的元组。
# ---------------------------------------------------------------------------

_V08_INJECTIONS: tuple[tuple[tuple[tuple[str, str, str], ...], str, str], ...] = (
    (
        (
            (
                "postel_studio/markers/tokens.py",
                '    if attempt_id is None:\n        return f"{BOT_MARKER_PREFIX}{bot_id}>"\n',
                "    if True:  # V08 注入：attempt 判别符被丢掉（幂等键退回「每个 Bot 一个」）\n"
                '        return f"{BOT_MARKER_PREFIX}{bot_id}>"\n',
            ),
            (
                "postel_studio/markers/serializer.py",
                "    parsed_attempt = None if parsed.bot is None else parsed.bot.attempt_id\n"
                "    if parsed_attempt != message.attempt_id:\n",
                "    parsed_attempt = message.attempt_id  # V08 注入：round-trip 不再核对 attempt\n"
                "    if False:\n",
            ),
        ),
        _target_test(
            "test_two_comments_from_the_same_bot_are_two_comments",
            file="test_comment_idempotency",
        ),
        "V08 #1：marker 丢掉 attempt 判别符（同一 Bot 的新评论被上一条挡住）",
    ),
    (
        (
            (
                "postel_studio/remote/fake.py",
                "            if comment.author.login.casefold() == account:\n"
                "                return comment  # idempotent retry (17 §4): our attempt "
                "already landed\n",
                "            if True:  # V08 注入：参考 fake 退回作者盲\n"
                "                return comment\n",
            ),
        ),
        _target_test(
            "test_the_fake_rejects_a_strangers_marker_copy",
            file="test_comment_idempotency",
        ),
        "V08 #2：参考 fake 不再核对作者（陌生人的 marker 副本被当成本次尝试）",
    ),
    (
        (
            (
                "postel_studio/remote/fake.py",
                "            if not comment.raw_body.startswith(marker):\n"
                "                continue\n",
                "            if marker not in comment.raw_body:  # V08 注入：退回子串匹配\n"
                "                continue\n",
            ),
        ),
        _target_test(
            "test_the_fake_matches_a_prefix_not_a_fenced_substring",
            file="test_comment_idempotency",
        ),
        "V08 #3 / Q02 G3：参考 fake 退回子串匹配（围栏里引用的 marker 也算已发）",
    ),
)


@pytest.mark.parametrize(
    ("patches", "test_node", "description"),
    _V08_INJECTIONS,
    ids=[item[2] for item in _V08_INJECTIONS],
)
def test_v08_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    patches: tuple[tuple[str, str, str], ...],
    test_node: str,
    description: str,
) -> None:
    """V08's attempt-scoped key and the fake alignment each have an injection proving a test."""
    pristine = _apply_patches(patched_source, patches)
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# U10 · 收尾波次：四条「页面不许自己造」的注入（append-only，写在文件末尾）
#
# 这一段刻意不夹进上面的元组，读的是本文件里已有的
# `_apply_patches` / `_run_target_test` / `_assert_red_for_the_right_reason`，所以将来把注入
# 拆成 `tests/reverse_checks/u10.py` 时只需整体搬走，不与他人抢同一个 hunk。
#
# 四条不变式：
#   1. Issues 的行来自 `remote.issue.list`（不是页面上摆一个空态就完事）。
#   2. Actions 的行来自 `task.list`（不是 mock 行、不是本地造的）。
#   3. 左栏收起**持久化**（刷新后还在；不是只改一次 DOM）。
#   4. Q02 的 G2：`repo.originUrl` 永不直接写进 `href`（javascript: 不能变成可点的链接）。
#   5. U02-S08：刷新后差异卡靠 `thread.events` 重放（不是只在流式那一刻存在）。
# ---------------------------------------------------------------------------

_U10_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/web/assets/repo.py",
        '    request("remote.issue.list", params, function (err, data) {',
        "    (function (err, data) { data = { issues: [], nextCursor: null };",
        _target_test(
            "test_issues_page_reads_the_server_frame_and_the_five_states_are_distinct",
            file="test_u10_closing_sweep",
        ),
        "U10 #1 / Issues 不读服务端（remote.issue.list 换成本地空页：U04-S24/S25 作废）",
    ),
    (
        "postel_studio/web/assets/repo.py",
        '    request("task.list", params, function (err, data) {',
        "    (function (err, data) { data = { tasks: [], nextCursor: null };",
        _target_test(
            "test_actions_page_renders_real_task_runs_with_the_prompt_as_the_title",
            file="test_u10_closing_sweep",
        ),
        "U10 #2 / Actions 不读服务端（task.list 换成本地空页：U04-S35 的「真 run」作废）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        '      window.localStorage.setItem(RAIL_COLLAPSE_KEY, collapsed === true ? "1" : "0");',
        "      void 0;  // 注入：收起只改本次 DOM，不落盘",
        _target_test(
            "test_rail_collapse_has_the_prototype_token_a_toggle_and_persisted_state",
            file="test_u10_closing_sweep",
        ),
        "U10 #3 / 左栏收起不持久化（刷新后展开：U01a-S23 的「persist」作废）",
    ),
    (
        "postel_studio/web/assets/repo.py",
        "        if (href) {\n          link.href = href;",
        "        if (true) {\n          link.href = origin;",
        _target_test(
            "test_g2_a_hostile_origin_url_never_reaches_the_href_sink",
            file="test_q02_security_review",
        ),
        "U10 #4 / Q02 G2 复发：originUrl 直接进 href（javascript: 可执行）",
    ),
    (
        "postel_studio/web/assets/chat.py",
        "      if (!beforeSeq) { replayThreadEvents(surface); }",
        "      /* 注入：不重放 thread.events */",
        _target_test(
            "test_chat_replays_thread_events_so_the_diff_card_survives_a_reload",
            file="test_u10_closing_sweep",
        ),
        "U10 #5 / U02-S08 复发：刷新后不重放工具/差异卡（只在流式那一刻存在）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U10_INJECTIONS,
    ids=[item[4] for item in _U10_INJECTIONS],
)
def test_u10_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U10 的五条不变式（两个 tab 接真帧 / 收起落盘 / G2 / 重放）各有一条注入证明。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# U09 · D29 门禁：被服务字节里的一句话，能不能把「静态门禁是绿的」这件事打红
#
# 这一节只证明一件事：`tests/test_u09_parity_gate.py::test_static_gate_is_green_on_the_tree`
# 不是一个只会打印 OK 的装饰品 —— 往**真** `assets.py` 的副本的 `INDEX_HTML` 里塞一句
# 原型 mock / 占位话术，目标测试必须变红。JSON 清单与截图删除的种子在 pytest 文件里
# （`test_row_flipped...` / `test_deleted_shot...`）；这里补的是"被服务字节"这一半。
# ---------------------------------------------------------------------------

_U09_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/web/assets/shell.py",
        "<title>Postel Studio · 连接状态</title>",
        "<title>Postel Studio · 连接状态 build · chore(release): 0.1.2</title>",
        _target_test("test_static_gate_is_green_on_the_tree", file="test_u09_parity_gate"),
        "U09 #1 / 原型的 Actions 样例行进了被服务字节（U09-S10 作废）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        "<title>Postel Studio · 连接状态</title>",
        "<title>Postel Studio · 连接状态 TODO: 待补</title>",
        _target_test("test_static_gate_is_green_on_the_tree", file="test_u09_parity_gate"),
        "U09 #2 / 占位话术进了被服务字节（U09-S09 作废）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U09_INJECTIONS,
    ids=[item[4] for item in _U09_INJECTIONS],
)
def test_u09_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U09 的两条不变式（mock / 占位话术）各有一条对**真** assets.py 副本的注入。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# D08 · issue #124：密钥状态三态 / 探针不说谎 / 推理档位有消费者
#
# 三条都是"删掉一个 if 就静默退化"的约束：把 unreadable 当 missing、把失败吞成空列表、
# 把 reasoning_effort 丢掉。每一条都必须让**具名**测试红，且红在断言上（不是异常）。
# ---------------------------------------------------------------------------

_D08_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/provider_service.py",
        "        except VaultError as exc:\n"
        "            return KEY_UNREADABLE, None, exc.__class__.__name__",
        "        except VaultError:\n            return KEY_MISSING, None, None",
        _target_test(
            "test_provider_list_distinguishes_missing_from_unreadable_keys",
            file="test_provider_rpc",
        ),
        "D08 #1 / 把「vault 解不开」降级成「没配」（两种不可用状态被合并）",
    ),
    (
        "postel_studio/provider_service.py",
        "        raise vocab.ProviderUnavailableError(\n"
        '            vocab.ADAPTER_UNAVAILABLE, f"GET /models 失败：HTTP {exc.code}"\n'
        "        ) from None",
        "        return []",
        _target_test("test_probe_surfaces_the_real_code_and_reason", file="test_provider_rpc"),
        "D08 #2 / probe 把 500 吞成空列表（页面会显示「没有模型」，而不是内核的真实原因）",
    ),
    (
        "postel_studio/runtime/openai_chat.py",
        "    if request.reasoning_effort:",
        "    if False:",
        _target_test(
            "test_a_real_run_succeeds_from_a_vaulted_provider_with_empty_env",
            file="test_provider_resolution",
        ),
        "D08 #3 / 推理档位不再写进出站请求（Q13：开关没有消费者）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _D08_INJECTIONS,
    ids=[item[4].split(" / ")[0] for item in _D08_INJECTIONS],
)
def test_d08_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """D08 的三条硬约束各有一条对**真**源码副本的注入。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# U11 · 模型面板：两条"这段代码最容易被写错、而错法都长得很合理"的不变式
#
# 注入的是**真** `assets.py` 的副本（与 U09 同一手法）：页面脚本是字符串，改一行就是改行为，
# 不需要起内核。目标测试在 `tests/test_u11_model_panel.py`（文本契约层）。
# ---------------------------------------------------------------------------

_U11_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/web/assets/settings.py",
        '    if (pvKey) { pvKey.value = ""; }\n    if (pvKeyHint) {',
        '    if (pvKey) { pvKey.value = (provider && provider.apiKey) || ""; }'
        "\n    if (pvKeyHint) {",
        _target_test("test_page_never_reads_api_key_out_of_a_frame", file="test_u11_model_panel"),
        "U11 #1 / 编辑弹窗把密钥回读到页面上（U11-S07 作废）",
    ),
    (
        "postel_studio/web/assets/settings.py",
        "      if (err) { pvProbeFail(err, target || baseUrl); return; }",
        "      if (err) { pvProbeSuccess({ models: [], count: 0 }); return; }",
        _target_test(
            "test_probe_failure_never_renders_the_success_list", file="test_u11_model_panel"
        ),
        "U11 #2 / 探测失败被渲染成一个空列表（U11-S11 作废）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U11_INJECTIONS,
    ids=[item[4] for item in _U11_INJECTIONS],
)
def test_u11_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U11 的两条不变式（密钥只写出站 / 探测失败不冒充空列表）各有一条注入证明。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# U12 · issue #124 后续：选择必须真的落盘 / 选择器不许凭空造一个模型
#
# 两条都是「页面看起来没坏、内核看到的世界却变了」的退化：
#   1. **选择不落盘**：点完标签与高亮都会动，但 `settings.set` 没发出去，下一跑还是旧模型
#      （Q13 的典型形态：一个装成开关的装饰）；
#   2. **选择器给出一个提供商没有的模型**：缺 id 的行被补成 `default`，页面上多出一行
#      内核解析不了的模型 ——「列表里有的东西一定来自 `provider.list`」这条契约就没了。
# 目标测试是 `tests/test_u12_model_picker.py` 的两条文本契约；行为本身由
# `dom:u12_model_picker.mjs#picker-select-persists` / `#picker-groups` 在真 Chrome 里证明。
# ---------------------------------------------------------------------------

_U12_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/web/assets/settings.py",
        "    mpWrite({ defaultProvider: String(providerId), defaultModel: String(modelId) });",
        "    /* 注入：选择不再落盘 */\n    mpClose(true);",
        _target_test(
            "test_selecting_a_model_writes_the_two_settings_keys_and_never_a_third_store",
            file="test_u12_model_picker",
        ),
        "U12 #1 / 选择不落盘（点完标签变了，下一跑仍是旧模型）",
    ),
    (
        "postel_studio/web/assets/settings.py",
        '          var id = String(model.modelId || "");\n          if (!id) { continue; }',
        '          var id = String(model.modelId || "default");',
        _target_test(
            "test_the_picker_never_invents_a_model_id_the_provider_does_not_have",
            file="test_u12_model_picker",
        ),
        "U12 #2 / 选择器摆出一个提供商没有的模型（缺 id 的行被补成占位 id）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U12_INJECTIONS,
    ids=[item[4].split(" / ")[0] for item in _U12_INJECTIONS],
)
def test_u12_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U12 的两条硬约束（选择落盘 / 只列清单里的模型）各有一条注入证明测试守得住。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# G08 · 适配器面扩展：两个新操作各一条注入（append-only）
#
# 这一刀没有页面，能被「改坏却不被发现」的是两条语义：
#   1. **可选读返回空页**：`list_forks` 改成 `Page.empty()`，能力位还声明着 —— 页面会渲染
#      「0 个 fork」，一句适配器无法证实的话。守它的就是 conformance 的 `forks_read`（夹具跨页，
#      所以空页走不完）。
#   2. **评审正文被转义**：发到线之前把 `<postel-` 换成 `&lt;postel-` —— marker 是身份证据，
#      转义之后每次都查不到自己上一轮，评审正文也不再逐字节。守它的是 G08 的线级测试。
# ---------------------------------------------------------------------------

_G08_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/remote/fake.py",
        "        return page_of(self._dataset.forks, query=query, offset=offset, "
        "page_size=self._page_size)\n",
        "        return Page.empty()  # 注入：可选读返回空页（能力位仍然声明着）\n",
        _target_test("test_fake_adapter_passes_the_conformance_suite", file="test_conformance"),
        "G08 #1 / D5：list_forks 声明了 forks_read 却返回空页（页面渲染成「0 个 fork」）",
    ),
    (
        "postel_studio/remote/github/adapter.py",
        '            "event": _REVIEW_EVENTS[review.event],\n            "body": review.body,\n',
        '            "event": _REVIEW_EVENTS[review.event],\n'
        '            "body": review.body.replace("<postel-", "&lt;postel-"),  # 注入：正文被转义\n',
        _target_test(
            "test_submit_review_sends_a_hostile_body_byte_for_byte",
            file="test_g08_adapter_surface",
        ),
        "G08 #2 / D6：评审正文发到线之前被 HTML 转义（marker 与原文都不再逐字节）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _G08_INJECTIONS,
    ids=[item[4].split(" / ")[0] for item in _G08_INJECTIONS],
)
def test_g08_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """G08 的两条硬约束（可选读不能编造空页 / 评审正文逐字节）各有一条注入证明测试守得住。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# U21a · issue #145：轨迹快照的两条硬约束
#
# 这一刀的证据是"一次运行看到了什么"，所以两条约束的失效方式都是**静默**的：
#   1. **端点脱敏被删**：`base_url_host` 直接返回原始 URL，query 里的临时 token / userinfo
#      就跟着快照进库 —— 页面上一切正常，证据里却多了一把钥匙；
#   2. **截断标记被删**：超长 system_prompt 仍被截断（体积对），但快照不再承认自己缺了后半段，
#      分析者会把"模型没看到 charter 后半段"读成"charter 就这么多"。
# 两条都由 `tests/test_u21a_trajectory.py` 的纯函数测试守着；这里证明它们真的会红。
# ---------------------------------------------------------------------------

_U21A_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/domain/trajectory.py",
        "    cleaned = redact_url(raw.strip())",
        "    return raw.strip()  # 注入：端点原样返回（不脱敏、丢 query）",
        _target_test(
            "test_snapshot_never_carries_a_secret",
            file="test_u21a_trajectory",
        ),
        "U21a #1 / 端点脱敏被删（query/userinfo 里的凭据进入快照）",
    ),
    (
        "postel_studio/domain/trajectory.py",
        '    capped["truncated"] = truncated',
        "    pass  # 注入：截断不再标记",
        _target_test(
            "test_an_oversized_system_prompt_is_truncated_and_marked",
            file="test_u21a_trajectory",
        ),
        "U21a #2 / 截断标记被删（快照悄悄说自己完整）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U21A_INJECTIONS,
    ids=[item[4].split(" / ")[0] for item in _U21A_INJECTIONS],
)
def test_u21a_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """脱敏与截断标记各有一条注入证明测试守得住（U21a §2/§3）。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# U28 · issue #167：自定义审批规则的四条硬约束
#
# 这一刀的失效方式也都是**静默**的：规则没被拼进下一个 run 的 policy、坏规则在读取时被当成
# "空规则"、写入时接受坏规则、或者自定义 allow 排到了 L0 的梯子拒绝之前。四条都由
# `tests/test_u28_approval_rules.py` 的真引擎 / 真门测试守着；这里证明去掉实现里的那一段，
# 目标测试真的会红（09 §2.1）。
# ---------------------------------------------------------------------------

_U28_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/runner.py",
        "        rules=(\n"
        "            *builtin_deny,\n"
        "            *custom_deny,\n"
        "            *custom_ask,\n"
        "            *explicit_allow,\n"
        "            *builtin_allow,\n"
        "            *blanket_allow,\n"
        "        ),\n",
        "        rules=(\n"
        "            *builtin_deny,\n"
        "            *builtin_allow,\n"
        "        ),  # 注入：自定义规则没有进入下一个 run 的 policy\n",
        _target_test(
            "test_the_next_run_uses_the_rule_added_in_settings",
            file="test_u28_approval_rules",
        ),
        "U28 #1 / 自定义规则没有进入下一个 run 的 policy（rules 拼接被删）",
    ),
    (
        "postel_studio/domain/protocol.py",
        '    if "approvalRules" in raw:\n'
        "        approval_rules, approval_rules_error = parse_approval_rules("
        'raw.get("approvalRules"))\n'
        "    else:\n",
        '    if "approvalRules" in raw:\n'
        "        approval_rules, approval_rules_error = parse_approval_rules("
        'raw.get("approvalRules"))\n'
        "        approval_rules_error = None  # 注入：坏规则在读取时被静默当成空列表\n"
        "    else:\n",
        _target_test(
            "test_a_malformed_persisted_rule_is_an_explicit_error",
            file="test_u28_approval_rules",
        ),
        "U28 #2 / 坏规则在读取时被静默当成空列表（approvalRulesError 被抹掉）",
    ),
    (
        "postel_studio/runner.py",
        "        rules=(\n"
        "            *builtin_deny,\n"
        "            *custom_deny,\n"
        "            *custom_ask,\n"
        "            *explicit_allow,\n"
        "            *builtin_allow,\n"
        "            *blanket_allow,\n"
        "        ),\n",
        "        rules=(\n"
        "            *blanket_allow,\n"
        "            *builtin_deny,\n"
        "            *custom_deny,\n"
        "            *custom_ask,\n"
        "            *explicit_allow,\n"
        "            *builtin_allow,\n"
        "        ),  # 注入：自定义 allow 排到 L0 梯子拒绝之前（只读 Bot 能写）\n",
        _target_test(
            "test_custom_rules_precedence_document",
            file="test_u28_approval_rules",
        ),
        "U28 #3 / 自定义 allow 覆盖 L0 梯子拒绝（只读 Bot 能写工作区）",
    ),
    (
        "postel_studio/domain/protocol.py",
        '        parsed_rules, problem = parse_approval_rules(patch["approvalRules"])\n'
        "        if problem is not None:\n"
        "            raise invalid(problem)\n",
        '        parsed_rules, problem = parse_approval_rules(patch["approvalRules"])\n'
        "        if problem is not None:\n"
        "            parsed_rules = ()  # 注入：坏规则在写入时被静默接受成空列表\n",
        _target_test(
            "test_invalid_approval_rules_are_rejected_with_invalid_params",
            file="test_u28_approval_rules",
        ),
        "U28 #4 / 坏规则写入时被静默接受（没有 INVALID_PARAMS）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U28_INJECTIONS,
    ids=[item[4].split(" / ")[0] for item in _U28_INJECTIONS],
)
def test_u28_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U28 的四条硬约束各有一条注入证明测试守得住（U28 spec §3 A9）。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)


# ---------------------------------------------------------------------------
# U27 · issue #167：本机账户 + checkout 上限的两条硬约束
#
# 两条失效方式都是**静默**的：
#   1. **`_add_checkout` 里的上限闸被删**：设置能存能读、页面也显示，但下一次分配照样铸出
#      第 N+1 个 checkout，`WORKTREE_LIMIT` 从不出现 —— 上限成了装饰品；
#   2. **`valid_local_identity_color` 放松成恒真**：`settings.set {localIdentity:{color:"red"}}`
#      会被写进 settings.json，页面把 `background-color: red` 当真值 —— 格式白名单没守住；
#   3. **`valid_checkout_limit` 去掉上界**：`checkoutLimit: 65` 会被接受，范围成了单向的。
# 三条都由 `tests/test_u27_local_account_checkout_cap.py` 的信号守着；这里证明它们真的会红。
# ---------------------------------------------------------------------------

_U27_INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postel_studio/gitops/worktree_provider.py",
        "        self._check_checkout_limit()\n"
        "        if _branch_checked_out_elsewhere(entries, branch, path):",
        "        if _branch_checked_out_elsewhere(entries, branch, path):",
        _target_test(
            "test_provider_checkout_limit_refuses_the_mint_before_any_write",
            file="test_u27_local_account_checkout_cap",
        ),
        "U27 #1 / _add_checkout 的上限闸被删（checkoutLimit 变成装饰品）",
    ),
    (
        "postel_studio/domain/protocol.py",
        "    return isinstance(color, str) and LOCAL_IDENTITY_COLOR_RE.fullmatch(color) "
        "is not None",
        "    return True  # 注入：颜色格式白名单恒真",
        _target_test(
            "test_bad_identity_or_limit_is_refused_and_nothing_is_written",
            file="test_u27_local_account_checkout_cap",
        ),
        "U27 #2 / 颜色格式白名单被放松（red / #abc 会被写进 settings.json）",
    ),
    (
        "postel_studio/domain/protocol.py",
        "        and CHECKOUT_LIMIT_MIN <= limit <= CHECKOUT_LIMIT_MAX",
        "        and CHECKOUT_LIMIT_MIN <= limit  # 注入：上界被去掉",
        _target_test(
            "test_bad_identity_or_limit_is_refused_and_nothing_is_written",
            file="test_u27_local_account_checkout_cap",
        ),
        "U27 #3 / checkoutLimit 的上界被去掉（65 会被接受，范围成了单向）",
    ),
)


@pytest.mark.parametrize(
    ("file", "old", "new", "test_node", "description"),
    _U27_INJECTIONS,
    ids=[item[4].split(" / ")[0] for item in _U27_INJECTIONS],
)
def test_u27_injected_defect_turns_the_target_test_red(
    patched_source: Path,
    file: str,
    old: str,
    new: str,
    test_node: str,
    description: str,
) -> None:
    """U27 的上限/格式/范围约束各有一条注入证明测试守得住（U27 §2 D2/D3/D5）。"""
    pristine = _apply_patches(patched_source, ((file, old, new),))
    try:
        result = _run_target_test(patched_source, test_node)
        _assert_red_for_the_right_reason(result, test_node, description)
    finally:
        _restore_patches(patched_source, pristine)
