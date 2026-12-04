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


def _current_runtime_version() -> str:
    """The version this tree claims — read, never written down.

    Q05 #2 injects a disagreement between the runtime number and the wheel's. Pinning the anchor
    to a literal (`0.3.0`) made the injection silently vanish on the next release: the anchor
    matched nothing and the harness reported "0 hits". Reading the value keeps the injection alive
    across bumps, which is what it is for.
    """
    import postel_studio

    return postel_studio.__version__


_RUNTIME_VERSION_LITERAL = f'__version__ = "{_current_runtime_version()}"'


def _target_test(name: str, *, file: str = "test_bind") -> str:
    """被测测试的节点 id。

    缺省在 `tests/test_bind.py`（S3 的验收文件）；S4 的分支列表注入指向
    `tests/test_branches.py`，S7 的工作区注入指向 `tests/test_worktree.py`。
    """
    return f"tests/{file}.py::{name}"


# (注入点文件, 原始片段, 替换成什么, 应当变红的测试, 缺陷说明)
INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- 05 §3.3 / D5：子进程 ----
    (
        "postel_studio/gitops/repo.py",
        'env["GIT_TERMINAL_PROMPT"] = "0"',
        "pass",
        _target_test("test_bind_uses_git_in_a_way_that_cannot_prompt"),
        "去掉 GIT_TERMINAL_PROMPT=0（git 会挂住等密码）",
    ),
    (
        "postel_studio/gitops/repo.py",
        'env["GIT_CONFIG_NOSYSTEM"] = "1"',
        "pass",
        _target_test("test_bind_uses_git_in_a_way_that_cannot_prompt"),
        "去掉 GIT_CONFIG_NOSYSTEM=1（用户机器配置会影响结果）",
    ),
    (
        "postel_studio/gitops/repo.py",
        "GIT_TIMEOUT_SECONDS: Final = 5.0",
        "GIT_TIMEOUT_SECONDS: Final = 0.0",
        _target_test("test_bind_uses_git_in_a_way_that_cannot_prompt"),
        "超时设成 0（等于没有超时）",
    ),
    (
        "postel_studio/gitops/repo.py",
        # S20：repo.py 多了第二个子进程调用（`_run_git_capped` 的 Popen，同样是 12 空格缩进），
        # 所以锚点要带上 `return subprocess.run(`，只命中 run_git 那一处。
        "        return subprocess.run(\n            command,\n            shell=False,\n",
        "        return subprocess.run(\n            command,\n            shell=True,\n",
        _target_test("test_git_subprocess_shell_is_disabled"),
        "把 shell=False 改成 True（05 §3.3 禁止）",
    ),
    # ---- 05 §4.2 / D6：错误不回显用户输入 ----
    (
        "postel_studio/api/repository.py",
        "raise _fail(NOT_A_REPO, MSG_NOT_A_REPO)",
        "raise _fail(NOT_A_REPO, MSG_NOT_A_REPO + str(target))",
        _target_test("test_not_a_repo_message_does_not_echo_any_user_path"),
        "错误 message 里拼上用户路径（05 §4.2 违规）",
    ),
    (
        "postel_studio/api/repository.py",
        "        if not Path(raw).is_absolute():\n            raise _fail(BAD_CWD, MSG_BAD_CWD)",
        "        if False:\n            pass",
        _target_test("test_bind_relative_path_is_bad_cwd"),
        "不拒绝相对路径（D4）",
    ),
    (
        "postel_studio/api/repository.py",
        "    if not target.is_dir():\n        return None",
        "    if not target.is_dir():\n        return target",
        _target_test("test_bind_file_path_is_not_a_repo"),
        "把文件路径当成仓库根",
    ),
    # ---- D2：子目录校正（「用户以为绑了 A 其实绑了 B」）----
    (
        "postel_studio/api/repository.py",
        "        root = next(\n"
        "            (ancestor for ancestor in target.parents"
        " if gitops.is_worktree_root(ancestor)),\n"
        "            None,\n"
        "        )",
        "        root = target",  # 注入：不做校正，直接把子目录当根
        _target_test("test_bind_subdirectory_stores_repo_root_not_the_subdirectory"),
        "去掉子目录校正（D2）",
    ),
    (
        "postel_studio/api/repository.py",
        '    if any(part == ".git" for part in relative.parts):\n        return True',
        '    if target.name == ".git":\n        return True',
        _target_test("test_bind_path_inside_the_git_directory_is_not_a_repo"),
        "T29：只判尾段 .git，`.git/objects` 会逃逸",
    ),
    # ---- D3：repo_id ----
    # T29/T31 是一对孪生缺陷：拒绝得太少 → `.git/objects` 逃逸；拒绝得太多 → 误杀
    # "父目录恰好叫 .git" 的合法仓库。两条都要有锁，只锁一边等于没锁。
    (
        "postel_studio/api/repository.py",
        "    relative = target.relative_to(root)\n"
        '    if any(part == ".git" for part in relative.parts):\n'
        "        return True",
        "    return False",  # 注入：T29 那条判定整体失效（`.git` 内部不再被拒）
        _target_test("test_bind_path_inside_the_git_directory_is_not_a_repo"),
        "T29：删掉 `.git` 判定",
    ),
    (
        "postel_studio/api/repository.py",
        "    relative = target.relative_to(root)\n"
        '    if any(part == ".git" for part in relative.parts):\n'
        "        return True",
        '    return any(part == ".git" for part in target.parts)',  # 注入：看整条绝对路径
        _target_test("test_repo_root_whose_parent_is_named_dot_git_still_binds"),
        "T31：把 `.git` 判定改成「整条绝对路径任意段 = .git」→ 误杀合法仓库",
    ),
    (
        "postel_studio/domain/models.py",
        "REPO_ID_LENGTH: Final = 12",
        "REPO_ID_LENGTH: Final = 16",
        _target_test("test_bind_regular_repo_returns_hex12_id_name_and_main"),
        "repo_id 长度改成 16（06 §2.1 / 07 §4.1 要求 12）",
    ),
    (
        "postel_studio/domain/models.py",
        'return f"{host}/{path}" if path else host',
        "return url",
        _target_test("test_https_and_ssh_origins_share_the_same_repo_id"),
        "origin 不归一化（https 与 ssh 会得不同 id）",
    ),
    # ---- 05 §4.1：state.db 权限 ----
    (
        "postel_studio/storage/db.py",
        "_chmod(path_for_chmod, 0o600)",
        "pass",
        _target_test("test_data_survives_reopening_the_store"),
        "不收紧 state.db 的 0600 权限",
    ),
    # ---- D6：错误码 ----
    (
        "postel_studio/api/repository.py",
        "            # D5：git 不存在**不崩内核**，回 503 类码；S19 的 doctor 负责告诉用户怎么装\n"
        "            raise _fail(ADAPTER_UNAVAILABLE, MSG_ADAPTER_UNAVAILABLE) from None",
        "            raise _fail(frames.INTERNAL, MSG_GIT_TIMEOUT) from None",
        _target_test("test_missing_git_is_adapter_unavailable"),
        "ADAPTER_UNAVAILABLE 翻成 INTERNAL",
    ),
    # ---- D1/S3 方法表：WS 帧 ----
    # 注意跑的是**进程内 app**（`create_app()` + TestClient），不是 `gateway_util.Kernel` 起的
    # 真内核子进程——后者用站点包装载已安装的包、且 `env.pop("PYTHONPATH")`，看不到副本。
    # 见 `test_bind.py::test_kernel_subprocess_ignores_pythonpath_like_gateway_util_does`。
    (
        "postel_studio/api/gateway.py",
        '    if method == "repo.bind":  # 07 §2.2 / 07 §4.1；S3 D1：走帧，不开 HTTP 路由\n'
        "        return providers.repo_bind(params)",
        "    if False:\n        return None",
        _target_test("test_inprocess_dispatch_exposes_repo_bind"),
        "网关不注册 repo.bind",
    ),
    # ---- S4：分支列表（D1/D2/D3/D5 + T33）----
    (
        "postel_studio/api/repository.py",
        "        except gitops.GitUnavailableError:\n"
        "            raise _fail(ADAPTER_UNAVAILABLE, MSG_ADAPTER_UNAVAILABLE) from None",
        "        except gitops.GitUnavailableError:\n"
        "            raise _fail(frames.INTERNAL, MSG_GIT_TIMEOUT) from None",
        _target_test(
            "test_missing_git_executable_maps_to_adapter_unavailable", file="test_branches"
        ),
        "repo.branches 把 ADAPTER_UNAVAILABLE 翻成 INTERNAL",
    ),
    (
        "postel_studio/gitops/repo.py",
        'is_current=marker == "*"',
        "is_current=bool(fields[3])",
        _target_test("test_branch_current_flag_is_only_on_the_head_branch", file="test_branches"),
        "T33：当前判定用未 strip 的 marker 做真值判断（非当前分支的 marker 是空格）",
    ),
    (
        "postel_studio/gitops/repo.py",
        "                upstream=upstream or None,",
        "                upstream=upstream,",
        _target_test(
            "test_branch_upstream_is_short_name_and_none_when_missing", file="test_branches"
        ),
        "D1：没有 upstream 时不再把空串归一成 None",
    ),
    (
        "postel_studio/gitops/repo.py",
        'run_git(["for-each-ref", "refs/heads/", f"--format={BRANCH_FORMAT}"], root=root)',
        'run_git(["for-each-ref", f"--format={BRANCH_FORMAT}"], root=root)',
        _target_test("test_only_local_branches_are_listed_after_push", file="test_branches"),
        "D2：不限定 refs/heads/（remote-tracking 会混进分支列表）",
    ),
    # ---- S5：diff（D4 / D2 / D3.2 / D9）----
    (
        "postel_studio/gitops/repo.py",
        '    "--no-color",\n',
        "",
        _target_test("test_patch_has_no_ansi_when_color_ui_always", file="test_diff"),
        "D12 #1：DIFF_FLAGS 去掉 --no-color（color.ui=always 时 patch 混入 ANSI）",
    ),
    (
        "postel_studio/gitops/repo.py",
        '    "--no-ext-diff",\n',
        "",
        _target_test("test_patch_ignores_external_diff_driver", file="test_diff"),
        "D12 #2：DIFF_FLAGS 去掉 --no-ext-diff（diff.external 会让 patch 失败）",
    ),
    (
        "postel_studio/gitops/repo.py",
        'decode_errors: str = "strict"',
        'decode_errors: str = "replace"',
        _target_test("test_branches_non_utf8_refname_is_not_supported", file="test_diff"),
        "D12 #3：run_git 缺省宽松解码（非 UTF-8 refname 被 mangled 回传而不是 NOT_SUPPORTED）",
    ),
    (
        "postel_studio/gitops/repo.py",
        'run_git(["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"], root=root)',
        'run_git(["rev-parse", "--verify", "--end-of-options", ref], root=root)',
        _target_test("test_bad_refs_are_bad_ref", file="test_diff"),
        "D12 #4：解析 ref 去掉 ^{commit}（tree id 不再被拒）",
    ),
    (
        "postel_studio/web/assets.py",
        "      row.textContent = lines[i];     // 不可信文本：只进 textContent\n",
        "      row.innerHTML = lines[i];\n",
        _target_test("test_page_never_uses_inner_html", file="test_diff"),
        "D12 #5：diff 行渲染 textContent 改成 innerHTML（不可信文本进 HTML）",
    ),
    # ---- S6：Bot 惰性播种 / charter 记忆空间 / 页面渲染（D12 的 5 条）----
    (
        "postel_studio/storage/paths.py",
        "    if not charter.exists():  # D3：已存在就不动，绝不覆盖用户编辑\n"
        '        atomic_write(charter, CHARTER_TEMPLATE.format(name=name).encode("utf-8"))',
        '    atomic_write(charter, CHARTER_TEMPLATE.format(name=name).encode("utf-8"))',
        _target_test(
            "test_ensure_memory_space_never_overwrites_an_existing_charter",
            file="test_bot_charter",
        ),
        "S6 #1：ensure_memory_space 每次都用模板覆盖 charter.md（D2/D3 幂等被破坏）",
    ),
    (
        "postel_studio/storage/paths.py",
        '        atomic_write(charter, CHARTER_TEMPLATE.format(name=name).encode("utf-8"))',
        '        charter.write_text(CHARTER_TEMPLATE.format(name=name), encoding="utf-8")',
        _target_test("test_ensure_memory_space_layout_and_permissions", file="test_bot_charter"),
        "S6 #2：charter 写入不用 atomic_write 而用 write_text（0644，非原子；T38）",
    ),
    (
        "postel_studio/storage/paths.py",
        "        path.mkdir(parents=True, exist_ok=True)\n"
        "        _chmod(path, DIR_MODE)  # 显式收紧：umask 让 mkdir 的默认 mode 变松（T38）",
        "        path.mkdir(parents=True, exist_ok=True)",
        _target_test("test_ensure_memory_space_layout_and_permissions", file="test_bot_charter"),
        "S6 #3：每层建完不 chmod（umask 022 下父级是 0755；T38）",
    ),
    (
        "postel_studio/storage/paths.py",
        "    if not bot_name_ok(name):\n"
        '        raise ValueError(f"bot 名字不合法：{name!r}")\n'
        "    path = bots_root() / repo_id / name",
        "    path = bots_root() / repo_id / name",
        _target_test(
            "test_ensure_memory_space_rejects_names_that_escape_bots_root",
            file="test_bot_charter",
        ),
        "S6 #4：进路径前不校验 bot 名字白名单（`..` 恰好 resolve 回 bots 根，越界断言拦不住）",
    ),
    (
        "postel_studio/web/assets.py",
        "      charterContent.textContent ="
        ' String(payload.content == null ? "" : payload.content);',
        '      charterContent.innerHTML = String(payload.content == null ? "" : payload.content);',
        _target_test("test_page_never_uses_inner_html_in_bot_panels", file="test_bot_charter"),
        "S6 #5：charter 全文从 textContent 改成 innerHTML（用户可编辑文本进 HTML）",
    ),
    # ---- S7：工作区的写面与状态机（D2 / D3 / D5 / D7）----
    (
        "postel_studio/storage/paths.py",
        "    if not bot_name_ok(name):\n"
        '        raise ValueError(f"bot 名字不合法：{name!r}")\n'
        "    if not _REPO_ID_RE.fullmatch(repo_id):",
        "    if not _REPO_ID_RE.fullmatch(repo_id):",
        _target_test(
            "test_worktree_dir_rejects_names_that_escape_worktrees_root", file="test_worktree"
        ),
        "S7 #1：`worktree_dir` 不再校验 bot 名白名单（`../x` 恰好 resolve 回根，越界断言拦不住）",
    ),
    (
        "postel_studio/api/worktrees.py",
        "            if registered is not None and not registered.prunable and target.is_dir():",
        "            if False:  # 注入：不认已有工作区，每次都想新建",
        _target_test("test_acquire_twice_reuses_the_same_worktree", file="test_worktree"),
        "S7 #2：acquire 不再复用已注册的工作区（重复点击会去撞 git 的'路径已存在'）",
    ),
    (
        "postel_studio/gitops/worktrees.py",
        '    _run(["worktree", "remove", str(target)], root=root)',
        '    _run(["worktree", "remove", "--force", str(target)], root=root)',
        _target_test(
            "test_release_dirty_worktree_is_conflict_and_keeps_files", file="test_worktree"
        ),
        "S7 #3：回收加 `--force`（未提交的改动会被删掉，D5 的红线）",
    ),
    (
        "postel_studio/api/worktrees.py",
        "        if not isinstance(value, str) or not ref_name_ok(value):",
        "        if not isinstance(value, str):",
        _target_test("test_acquire_rejects_invalid_base_ref_shape", file="test_worktree"),
        "S7 #4：baseRef 不再过 S5 D3.1 的形状（`-x` 会进 git 的选项位，用户输入直接下传）",
    ),
    # ---- S8：建 Bot 的四条硬约束 + 一条页面契约 ----
    (
        "postel_studio/api/bots.py",
        "        if isinstance(raw, str) and raw in UNASSIGNABLE_PERMISSIONS:\n"
        "            raise _fail(NOT_SUPPORTED, MSG_PERMISSION_UNSUPPORTED)",
        "        pass",
        _target_test("test_create_rejects_l3_and_l4", file="test_bot_create"),
        "S8 #1：`L3`/`L4` 不再被单独拒绝（会掉进 INVALID_PARAMS——码不再说清'有但不给'）",
    ),
    (
        "postel_studio/domain/models.py",
        'BOT_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9-]{0,31}$")',
        'BOT_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9-]{0,99}$")',
        _target_test("test_create_rejects_illegal_names", file="test_bot_create"),
        "S8 #2：名字白名单放宽到 99 字（超长名字被接受并真的建出目录）",
    ),
    (
        "postel_studio/domain/models.py",
        "BOT_PERMISSION_DEFAULT: Final = Permission.L1",
        "BOT_PERMISSION_DEFAULT: Final = Permission.L0",
        _target_test("test_create_defaults_to_l1", file="test_bot_create"),
        "S8 #3：新建 Bot 的默认级别从 L1 掉到 L0（05 §2.2 的默认值被改掉）",
    ),
    (
        "postel_studio/api/bots.py",
        "        repo = self._require_repo(params)\n"
        "        return [self._split(bot) for bot in self._store.list_for_repo(repo.repo_id)]",
        "        repo = self._require_repo(params)\n"
        "        found = self._store.list_for_repo(repo.repo_id)\n"
        "        if not found:\n"
        "            ensure_memory_space(repo.repo_id, 'seeded')\n"
        "            found = [\n"
        "                self._store.insert(\n"
        "                    Bot(\n"
        "                        bot_id=bot_id(repo.repo_id, 'seeded'),\n"
        "                        repo_id=repo.repo_id,\n"
        "                        name='seeded',\n"
        "                        permission='L1',\n"
        "                        agent_kind=None,\n"
        "                        created_at=0.0,\n"
        "                    )\n"
        "                )\n"
        "            ]\n"
        "        return [self._split(bot) for bot in found]",
        _target_test("test_list_on_a_repo_with_no_bots_writes_nothing", file="test_bot_create"),
        "S8 #4：惰性播种复活（一个 GET 又开始落行 + 建目录，U17 第一半被推翻）",
    ),
    (
        "postel_studio/web/assets.py",
        '        <option value="L2+">L2+ · 开本仓库 PR</option>\n'
        "      </select>\n"
        '      <div id="bot-create-actions">',
        '        <option value="L2+">L2+ · 开本仓库 PR</option>\n'
        '        <option value="L3">L3 · 跨仓库 PR</option>\n'
        "      </select>\n"
        '      <div id="bot-create-actions">',
        _target_test(
            "test_page_permission_select_lists_exactly_four_levels", file="test_bot_create"
        ),
        "S8 #5：新建表单的下拉多出 L3（产品红线：第一版永不授予 L3/L4）",
    ),
    # ---- A01 #1：「运行路径里没有 ACP import」不是口号，是可被改坏的 AST 断言 ----
    (
        "postel_studio/runner.py",
        "import asyncio\nimport logging",
        "import asyncio\nimport logging\nimport postel_studio.agent  # 注入：ACP 又回到运行路径",
        _target_test("test_runtime_path_source_has_no_acp_imports", file="test_a01_no_acp"),
        "A01 #1：把 ACP 包重新 import 进运行路径（源码断言必须红）",
    ),
    # ---- A01 #2：`acp-legacy` 必须解析到配置的原生 provider，而不是历史值 ----
    (
        "postel_studio/runner.py",
        "        provider, model = provider_for_new_run(\n"
        "            spec.stored_provider,\n"
        "            spec.stored_model,\n"
        "            configured_provider=self.provider,\n"
        "            configured_model=self.model,\n"
        "        )",
        "        provider, model = (spec.stored_provider, spec.stored_model)  # 注入：绕过迁移",
        _target_test(
            "test_acp_legacy_bot_runs_on_the_configured_native_provider", file="test_runner"
        ),
        "A01 #2：新 run 直接用存储的 acp-legacy（历史值变成活路径）",
    ),
    # ---- A02 #1：验收内核必须**真的**换掉模型 seam，不能只是「起了个内核」----
    # 注入：工厂忽略注入的 provider_factory（退回真 provider）。没有凭据的环境里 run 立刻
    # ADAPTER_UNAVAILABLE，于是 M1 的 R1 断言任务状态时红——证明验收绿**不是**因为没验到东西。
    (
        "postel_studio/runner.py",
        "            provider_factory=self._provider_factory,",
        "            provider_factory=None,  # 注入：验收注入的 provider 被忽略",
        _target_test("test_accept_m1_streams_and_writes_in_the_worktree", file="test_accept_m1"),
        "A02 #1：内核忽略注入的假 provider（验收会变成「真的在打网络」）",
    ),
    # ---- A02 #2：取消必须映射成 cancelled，不许被当成正常结束 ----
    (
        "postel_studio/runner.py",
        "    if isinstance(terminal, RunCancelledEvent):\n"
        "        return RunOutcome(stop_reason=CANCELLED, text=text, events=frozen)",
        "    if isinstance(terminal, RunCancelledEvent):\n"
        "        return RunOutcome(stop_reason=END_TURN, text=text, events=frozen)  # 注入",
        _target_test("test_cancelled_run_ends_the_task_cancelled", file="test_accept_native"),
        "A02 #2：取消被映射成 end_turn（用户的「停止」变成「成功」）",
    ),
    # ---- S10：派活的两道闸（权限判定、BUSY 双锁）----
    (
        "postel_studio/orchestrator.py",
        "        if not permission_covers(bot.permission, DISPATCH_MIN_PERMISSION):"
        "  # D4：先于一切执行",
        "        if False:  # 注入：权限判定整段跳过（L0 也放行）",
        _target_test("test_l0_bot_refused_before_any_execution", file="test_dispatch"),
        "S10 #1：dispatch 跳过权限判定（05 §2.1：判定必须先于执行，且无第二路径）",
    ),
    # S10 #2 是**组合注入**（见下方 COMPOSITE_INJECTIONS）：BUSY 有两道锁（D5），只拆
    # 其中一道时另一道必须独立兜住——所以"单拆检查"的注入**不该**让测试红；两道一起拆才红。
    # ---- S11：候选的四条红线 ----
    (
        "postel_studio/domain/models.py",
        '    safe_name = _BRANCH_SAFE.sub("-", name.lower()) or "unknown"',
        "    safe_name = name.lower() or 'unknown'  # 注入：分支名不再清洗",
        _target_test(
            "test_candidate_branch_name_is_predictable_and_sanitized", file="test_candidate"
        ),
        "S11 #1：候选分支名直接用 Bot 名（坏数据能拼出非法 refname）",
    ),
    (
        "postel_studio/orchestrator.py",
        "            base_sha = self._candidates.snapshot_base(path)"
        "  # S11 D2：会话之前，复用也不串任务",
        '            base_sha = ""  # 注入：会话前不快照 HEAD',
        _target_test("test_second_task_on_reused_worktree_diff_is_isolated", file="test_candidate"),
        "S11 #2：复用工作区时不再隔离每个任务的 diff（D2）",
    ),
    # S11 #3 是组合注入（见 COMPOSITE_INJECTIONS）：no-change 有两道守卫，
    # 只拆一道时另一道兜住——与 S10 #2 的 BUSY 双锁同一个教训（T45）。
    (
        "postel_studio/orchestrator.py",
        "            self._candidates.discard(candidate.candidate_id)",
        "            pass  # 注入：竞态输家不删刚插入的候选",
        _target_test(
            "test_transition_loser_discards_just_inserted_candidate", file="test_candidate"
        ),
        "S11 #4：cancel 赢了竞态还留下指向已取消任务的候选行（D6）",
    ),
    # ---- S12：收件箱的三条红线（页面是 assets.py 里的静态字符串）----
    (
        "postel_studio/web/assets.py",
        (
            '        inboxEl.dataset.state = "empty";\n'
            '        inboxState.textContent = "暂无待审变更";'
        ),
        '        inboxEl.dataset.state = "ready";  # 注入：空白',
        _target_test(
            "test_empty_repo_returns_no_rows_and_page_has_empty_state_text",
            file="test_inbox_list",
        ),
        "S12 #1：0 条候选时不再显示空态文案（空白被误认为页面坏了）",
    ),
    (
        "postel_studio/web/assets.py",
        '      inboxLink.className = "repo-inbox-link";',
        '      inboxLink.className = "repo-inbox-link hidden-tab";  # 注入：入口伪装成 tab',
        _target_test("test_no_new_top_level_tab_and_entry_uses_repo_row", file="test_inbox_list"),
        "S12 #2：收件箱入口不再是仓库条目下的链接（Q1 D1）",
    ),
    (
        "postel_studio/web/assets.py",
        '    if (filter !== "all") { params.reviewState = filter; }',
        "    // 注入：忽略筛选，服务端永远返回全部",
        _target_test("test_review_state_filter_returns_only_matching_rows", file="test_inbox_list"),
        "S12 #3：筛选不再发给 candidate.list（D3：服务端是筛选的唯一事实源）",
    ),
    # ---- S13：审核的三条红线 ----
    (
        "postel_studio/domain/models.py",
        """    allowed = REVIEW_TRANSITIONS.get(current)
    return allowed is not None and target in allowed""",
        """    return True  # 注入：状态机永远放行""",
        _target_test("test_review_transition_matrix", file="test_review"),
        "S13 #1：审核状态机永远放行（rejected→approved 也通过）",
    ),
    (
        "postel_studio/storage/db.py",
        """            cursor = self._conn.execute(
                "UPDATE candidates SET review_state = ?, reject_reason = ?"
                " WHERE candidate_id = ? AND review_state = ?",
                (target, reject_reason, candidate_id, current),
            )""",
        """            cursor = self._conn.execute(
                "UPDATE candidates SET review_state = ? WHERE candidate_id = ?",
                (target, candidate_id),
            )  # 注入：无 WHERE 状态门、理由不写""",
        _target_test("test_transition_loser_does_not_overwrite_reason", file="test_review"),
        "S13 #2：迁移丢了状态 WHERE 与理由（竞态输家覆盖赢家）",
    ),
    (
        "postel_studio/web/assets.py",
        '        <button id="candidate-reject" type="button">拒绝并说明</button>',
        '        <button id="candidate-merge" type="button">合并</button>',
        _target_test("test_no_merge_button_anywhere", file="test_review"),
        "S13 #3：页面出现「合并」按钮（L4 永不开放给 Bot）",
    ),
    # ---- S15：显式重跑与 interrupted 终态封死（09 §2.1 的注册反向验证）----
    # test_recovery.py 从**实际加载的** assets 模块读源码，所以这里改副本确实能改到断言目标。
    (
        "postel_studio/web/assets.py",
        "  function onTaskUpdated(data) {\n"
        "    if (!data || String(data.taskId) !== currentTaskId) { return; }",
        "  function onTaskUpdated(data) {\n"
        "    rerunTask();  // 注入：事件回调自动重跑（S15 禁止）\n"
        "    if (!data || String(data.taskId) !== currentTaskId) { return; }",
        _target_test("test_no_auto_rerun", file="test_recovery"),
        "S15 #1：任务事件回调自动调 rerunTask（推翻「只在显式点击时重跑」）",
    ),
    # S16 的 6 条注入随 ACP 预会话权限门（`agent/gate.py`）一起删除：那条规则翻译层不再是
    # 活路径（A01）。等价的安全约束由 `runner.policy_for` 的表驱动测试 + A01 #2 反向注入
    # （`acp-legacy` 不得成为活路径）守住；S16 的规则语义本身属于历史，见 A01 spec §7。
    # ---- S17：上下文注入的硬约束（S17 spec §2.1）----
    (
        "postel_studio/memory/inject.py",
        "                    truncated=True,",
        "                    truncated=False,",
        _target_test("test_budget_truncation_is_marked", file="test_injection"),
        "S17 #1：超限来源不再标 truncated（静默丢弃）",
    ),
    (
        "postel_studio/memory/inject.py",
        "        conflict=conflict,",
        "        conflict=False,",
        _target_test("test_repo_bot_permission_conflict_blocks_dispatch", file="test_injection"),
        "S17 #2：Bot 放宽权限的冲突不再标记（静默放行）",
    ),
    (
        "postel_studio/web/assets.py",
        "    loadContext(botId);  // S17：选中 Bot 后读本次会注入的上下文清单",
        "    /* injected: 选 Bot 不再拉取上下文清单 */",
        _target_test("test_context_dom_contract", file="test_injection"),
        "S17 #3：选 Bot 不再刷新上下文清单（面板永远空白）",
    ),
    (
        "postel_studio/storage/db.py",
        "                if not already or advanced < version:\n                    raise",
        "                raise  # injected: 对象已在时也直接抛（CI migration flake 回放）",
        _target_test("test_migration_is_idempotent_when_version_lags", file="test_recovery"),
        "S17 #4：migration 幂等修复被拆掉 → SIGKILL 后重开库撞 table already exists",
    ),
    # ---- S18：空态/错误态的五条硬约束（码表单源、脱敏、空态、不可达、审计回调）----
    (
        "postel_studio/api/errors.py",
        '    "FRAME_TOO_LARGE": "请求太大（单帧超过 1 MiB），拆小后再试",\n',
        "",
        _target_test("test_every_documented_code_has_text", file="test_states"),
        "S18 #1：07 表里的码从 ERROR_TEXT 删掉（页面只能答表外兜底）",
    ),
    (
        "postel_studio/api/errors.py",
        "    if _TRACEBACK_MARK in text:\n        text = text.split(_TRACEBACK_MARK, 1)[0]\n",
        "    return text  # 注入：编码层不再脱敏\n",
        _target_test("test_encode_error_frames_carry_the_sanitized_message", file="test_states"),
        "S18 #2：encode_error 不再脱敏（绝对路径/堆栈/凭据进帧）",
    ),
    (
        "postel_studio/web/assets.py",
        '    <p id="audit-empty" hidden>这个 Bot 还没有权限裁决记录。</p>\n',
        "",
        _target_test("test_every_panel_declares_an_empty_state", file="test_states"),
        "S18 #3：审计面板的空态被拿掉（0 条时只剩空白）",
    ),
    (
        "postel_studio/web/assets.py",
        'if (reason === "unreachable") { setState("disconnected", UNREACHABLE_TEXT, '
        "UNREACHABLE_HINT); }",
        'if (reason === "unreachable") { setState("disconnected", "已断开", UNREACHABLE_HINT); }',
        _target_test("test_page_declares_unreachable_hint", file="test_states"),
        "S18 #4：连不上时不再说「内核不可达」（只留一句「已断开」）",
    ),
    (
        "postel_studio/web/assets.py",
        'request("audit.list", { botId: botId }, function (err, data) {',
        'request("audit.list", { botId: botId }, function (frame) {',
        _target_test("test_audit_callback_uses_err_data_shape", file="test_states"),
        "S18 #5：审计回调写回 (frame)（面板永远答「读取审计失败」）",
    ),
    (
        "postel_studio/web/assets.py",
        "  @media (prefers-color-scheme: light) {",
        "  @media (max-width: 1px) {",
        _target_test("test_page_declares_light_theme", file="test_states"),
        "S18 #6：浅色主题被摘掉（只剩暗色一套 token）",
    ),
    # ---- S19：doctor 与日志的六条硬约束 ----
    (
        "postel_studio/logging.py",
        "    text = _TOKEN.sub(REDACTED, text)\n",
        "    text = text  # 注入：令牌形态不再擦\n",
        _target_test("test_credentials_are_redacted", file="test_doctor"),
        "S19 #1：日志里不再擦令牌形态（凭据原样落盘）",
    ),
    (
        "postel_studio/logging.py",
        "        _touch_private(Path(self.baseFilename))\n        return super()._open()\n",
        "        return super()._open()  # 注入：交给父类，权限回到 umask\n",
        _target_test("test_log_file_and_dir_are_private", file="test_doctor"),
        "S19 #2：轮转 handler 不再收紧 0600 → 日志变成全组可读（0664）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    if not root.is_dir():\n        return\n    try:\n",
        "    paths.ensure_state_root()  # 注入：自检顺手建了状态根\n"
        "    if not root.is_dir():\n        return\n    try:\n",
        _target_test("test_doctor_does_not_create_state_root", file="test_doctor"),
        "S19 #3：doctor 建了状态根（「跑一下看看」变成副作用）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    check_git,\n",
        "",
        _target_test("test_every_check_appears_in_output", file="test_doctor"),
        "S19 #4：git 检查从 CHECKS 里掉了（那类故障对 doctor 变成瞎的）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    checks = collect()\n",
        "    paths.state_db_file().touch()  # 注入：自检碰了用户数据库\n    checks = collect()\n",
        _target_test("test_doctor_is_read_only", file="test_doctor"),
        "S19 #5：doctor 碰了 state.db（mtime 变了，只读承诺失效）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    if host not in LOOPBACK_HOSTS:\n",
        "    if False:  # 注入：不再校验回环\n",
        _target_test("test_port_check_only_dials_loopback", file="test_doctor"),
        "S19 #6：按 server.json 的 host 拨号（可被改写文件引去连任意地址）",
    ),
    (
        "postel_studio/diagnostics.py",
        "        with contextlib.closing(_read_only(db_path)) as conn:\n",
        "        with contextlib.closing(state_db.open_state_db(db_path)) as conn:  # 注入\n",
        _target_test("test_repos_check_does_not_migrate", file="test_doctor"),
        "S19 #7：读绑定关系改用 RepoStore 的打开路径（顺手把库迁移了 = 不再只读）",
    ),
    (
        "postel_studio/api/server.py",
        "        return file_log.prepare_file(logs_dir() / KERNEL_LOG_NAME)\n",
        "        return file_log.prepare_dir(logs_dir()) / KERNEL_LOG_NAME  # 注入：只建目录\n",
        _target_test(
            "test_prepare_kernel_log_gives_up_when_the_file_cannot_be_created",
            file="test_doctor",
        ),
        "S19 #8：只建日志目录不建文件 → dictConfig 抛 ValueError，内核起不来（D4 反面）",
    ),
    (
        "postel_studio/diagnostics.py",
        "        if not paths.state_root().is_dir():\n",
        "        if False:  # 注入：两种「不存在」不再区分\n",
        _target_test(
            "test_logs_message_does_not_promise_creation_without_a_state_root",
            file="test_doctor",
        ),
        "S19 #9：状态根不在时也说「这一行写完它就有了」（一个不会发生的承诺）",
    ),
    # ---- S20：三条新硬约束（09 §2.1）——每条指向本刀新增的那条验收测试 ----
    # U16 的 8 MiB 是 `diff_patch` 的**默认**参数，而验收用例显式给了 max_bytes=4096；
    # 所以「把上限改成巨大值」要打在真正传下去的那一行，才能证明那条测试守的是上限本身，
    # 而不是恰好记住了 4096 这个数。打在常量定义上，这条测试仍是绿的（等于没锁）。
    (
        "postel_studio/gitops/repo.py",
        "        max_bytes=max_bytes,\n",
        "        max_bytes=1024 * 1024 * 1024,  # 注入：上限换成 1 GiB\n",
        _target_test("test_huge_patch_is_read_with_a_byte_cap", file="test_diff"),
        "S20 #1 / U16：字节上限改成 1 GiB（几百 MB 的 diff 又整份进内存）",
    ),
    (
        "postel_studio/api/gateway.py",
        (
            "                    data = await asyncio.to_thread("
            "dispatch, frame.method, frame.params, providers)\n"
        ),
        (
            "                    data = dispatch(frame.method, frame.params, providers)"
            "  # 注入：回到事件循环里跑\n"
        ),
        _target_test(
            "test_slow_handler_does_not_freeze_the_event_loop", file="test_gateway_inprocess"
        ),
        "S20 #2 / U20：handler 不再丢进线程池（慢方法把 health 一起冻住）",
    ),
    # ---- #38：两条债务修复各自带一条新硬约束（09 §2.1）----
    (
        "postel_studio/storage/db.py",
        '    foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n'
        '    conn.execute("PRAGMA foreign_keys=OFF")\n',
        '    foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n',
        _target_test(
            "test_v6_database_upgrades_to_v7_and_drops_the_dead_charter_rev_column",
            file="test_bot_charter",
        ),
        "#38 #1 / U17②：v7 表重建不在事务外关外键 → DROP TABLE bots 触发 tasks 的"
        " ON DELETE CASCADE，任务行被删光（数据丢失）",
    ),
    (
        "postel_studio/api/server.py",
        "        # 必须在 bind 之前设置；port=0 时它没有副作用（内核分配的端口本来就不会冲突）。\n"
        "        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n",
        "        pass  # 注入：去掉 SO_REUSEADDR\n",
        _target_test(
            "test_restart_on_same_fixed_port_after_sigkill_with_open_connection",
            file="test_server_boot",
        ),
        "#38 #2 / T3：去掉 listener 的 SO_REUSEADDR → SIGKILL 后同固定端口重启撞 EADDRINUSE",
    ),
    # ---- R01：runtime 契约的三条硬约束 + 事件联合的封闭性（09 §2.1）----
    # 这几条守的不是「stub 能跑」，而是「契约真的在管实现」：
    #   取消会被吞掉 / id 不再传播 / 联合静默少一个变体 / 未知事件被当成已知事件解码。
    (
        "postel_studio/runtime/stub.py",
        "            for event in self._script(request):\n"
        "                yield event\n"
        "                if token.is_set():\n"
        "                    yield _cancelled(request)\n"
        "                    return\n",
        "            for event in self._script(request):\n                yield event\n",
        _target_test("test_abort_terminates_the_iteration", file="test_runtime_stub"),
        "R01 #1：stub 在事件之间不再检查 abort token（取消被吞掉，一路跑到 run.done）",
    ),
    (
        "postel_studio/runtime/stub.py",
        "            RunStartedEvent(\n"
        "                run_id=run_id,\n"
        "                thread_id=thread_id,\n"
        "                bot_id=request.bot_id,\n",
        "            RunStartedEvent(\n"
        "                run_id=run_id,\n"
        '                thread_id="injected-wrong-thread",\n'
        "                bot_id=request.bot_id,\n",
        _target_test("test_ids_are_propagated_to_every_event", file="test_runtime_stub"),
        "R01 #2：run.started 写死错误的 thread_id（id 不再从请求传播到事件）",
    ),
    (
        "postel_studio/runtime/events.py",
        '    "checkpoint": CheckpointEvent,\n',
        "",
        _target_test("test_union_covers_every_documented_event_type", file="test_runtime_events"),
        "R01 #3：checkpoint 从 EVENT_TYPES 里掉出去（联合静默少一个变体，消费者只能答「未知」）",
    ),
    (
        "postel_studio/runtime/events.py",
        '        raise EventDecodeError(f"unknown event type: {kind!r}")\n',
        "        return RunStartedEvent(\n"
        '            run_id=str(payload.get("run_id", "")),\n'
        '            thread_id=str(payload.get("thread_id", "")),\n'
        '            bot_id="",\n'
        '            provider="",\n'
        '            model="",\n'
        "        )\n",
        _target_test("test_unknown_event_type_is_rejected", file="test_runtime_events"),
        "R01 #4：未知 type 静默降级成 run.started（伪造事件进 transcript）",
    ),
    # ---- D01：schema v8 的三条硬约束（09 §2.1）----
    (
        "postel_studio/storage/db.py",
        '    "CREATE UNIQUE INDEX runs_active_per_bot ON runs (bot_id)"\n'
        "    \" WHERE state IN ('queued', 'running', 'waiting_approval')\",\n",
        '    "SELECT 1",  # 注入：v8 不建"每 Bot 一个活跃 run"的部分唯一索引\n',
        _target_test("test_one_active_run_per_bot", file="test_schema_v8"),
        "D01 #1：v8 漏建 runs_active_per_bot → 同一 Bot 可同时有两条活跃 run"
        "（并发派活的数据级保险丝没了）",
    ),
    (
        "postel_studio/storage/db.py",
        "        last_message_at REAL,\n"
        "        CHECK ((bot_id IS NOT NULL) + (group_id IS NOT NULL)"
        " + (repo_id IS NOT NULL) = 1)\n",
        "        last_message_at REAL\n",
        _target_test("test_thread_requires_exactly_one_target", file="test_schema_v8"),
        "D01 #2：去掉 threads 的 exactly-one-target CHECK → 无目标/双目标的会话可以被写进去",
    ),
    (
        "postel_studio/storage/db.py",
        "                if not isinstance(step, str):\n",
        "                if False:  # 注入：函数步骤的失败被吞掉并推进版本\n",
        _target_test("test_failed_v8_step_leaves_the_v7_database_unchanged", file="test_schema_v8"),
        "D01 #3：migrate() 吞掉函数步骤的失败并写 user_version=8 → 半套 schema 被标成迁移完成",
    ),
    # ---- D02：schema v9 的三条仓库域硬约束（09 §2.1）----
    (
        "postel_studio/storage/db.py",
        "        CHECK ((state = 'leased') = (lease_run_id IS NOT NULL))\n",
        "        CHECK (1)  -- 注入：拆掉 worktree 的 lease 状态耦合\n",
        _target_test("test_worktree_states_and_leases_are_constrained", file="test_schema_v9"),
        "D02 #1：拆掉 worktrees 的 lease 耦合 CHECK → 'leased' 可以没有 run、"
        "'ready' 可以留着旧 lease（doc 19 §1 的非法状态被放进来）",
    ),
    (
        "postel_studio/storage/db.py",
        "CREATE UNIQUE INDEX submissions_active_per_workstream ON submissions (workstream_id)",
        "CREATE INDEX submissions_active_per_workstream_off ON submissions (workstream_id)",
        _target_test(
            "test_submission_states_ff_only_data_and_active_uniqueness", file="test_schema_v9"
        ),
        "D02 #2：v9 漏建 submissions_active_per_workstream → 同一 workstream 可以并发两条活跃提交"
        "（doc 19 §3 的数据级保险丝没了）",
    ),
    (
        "postel_studio/storage/db.py",
        "        candidates = _v9_copy_candidates(conn)\n",
        '        candidates = {"copied": 0, "by_state": {}, "unmapped": []}  # 注入：不复制候选\n',
        _target_test(
            "test_candidates_are_copied_into_submissions_with_mapped_states", file="test_schema_v9"
        ),
        "D02 #3：v9 跳过 candidates → submissions 复制 → 历史候选在 v9 的提交视图里全部消失",
    ),
    # ---- D03：schema v10 的两条身份/迁移硬约束（09 §2.1）----
    # 墓碑可见性：名册读路径必须排除 `deleted_at`，身份查询（get）必须包含它。把过滤拆掉 →
    # 已删除的 Bot 又出现在名册/派活列表里（doc 14 §5.4 的反面）。
    (
        "postel_studio/storage/db.py",
        '        if not include_deleted:\n            sql += " AND deleted_at IS NULL"\n',
        "        if False:  # 注入：名册不再排除墓碑\n"
        '            sql += " AND deleted_at IS NULL"\n',
        _target_test(
            "test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history",
            file="test_schema_v10",
        ),
        "D03 #1：bots 名册不再排除 deleted_at → 已删除的 Bot 留在名册/派活读路径里",
    ),
    # FK 存活：`bots` 是十二张子表的父表，重建必须在事务外关外键。把 OFF 那一行拆掉 →
    # DROP TABLE bots 触发 CASCADE/外键失败，子行被删或迁移直接炸掉（历史消失）。
    (
        "postel_studio/storage/db.py",
        '    incoming_foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n'
        '    conn.execute("PRAGMA foreign_keys=OFF")\n',
        '    incoming_foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n',
        _target_test("test_child_rows_survive_the_bots_rebuild", file="test_schema_v10"),
        "D03 #2：bots 重建在强制外键下执行 → DROP TABLE bots 级联/外键失败，子表历史行丢失",
    ),
    # ---- D04a：状态归一化的两条硬约束（09 §2.1）----
    # 全局撞名预检查：它在写锁内、记忆目录之前。拆掉之后同一次创建会先建目录、再由唯一索引
    # 拒绝，错误码从 ALREADY_EXISTS 变成 INTERNAL（约束违规被当成缺陷报）——目标测试断言的
    # 正是「谁拒的」和「有没有副作用」，两者都红。
    (
        "postel_studio/storage/db.py",
        "                if clash is not None:\n"
        "                    raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)\n",
        "                if False:  # D04a #1 注入：全局撞名预检查被拆\n"
        "                    raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)\n",
        _target_test(
            "test_duplicate_global_name_is_refused_before_any_side_effect",
            file="test_bot_identity",
        ),
        "D04a #1：跳过全局撞名预检查 → 同一次创建留下副作用、错误码退化成 INTERNAL",
    ),
    # ---- D05：备份/恢复的三条硬约束（09 §2.1）----
    # 清单是校验的事实源：`restore` 必须拿它逐文件核 sha256。把比较拆掉 → 一份恢复之后才被改过
    # 的备份（或拷坏了一个字节的备份）会被当成好备份写进状态根。
    (
        "postel_studio/storage/backup.py",
        "        if _sha256(path) != item.sha256:\n"
        "            raise BackupError(\n"
        '                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"\n'
        "            )\n",
        "        if False:  # D05 #1 注入：恢复不再核对 manifest 的 sha256\n"
        "            raise BackupError(\n"
        '                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"\n'
        "            )\n",
        _target_test("test_restore_refuses_a_tampered_transcript", file="test_backup_restore"),
        "D05 #1：恢复不再比对 manifest 的 sha256 → 被改过的 transcript 会被静默恢复",
    ),
    # 迁移快照的文件名是回退路径的地址：`.v8.bak` 写错一个字符，用户手里就没有"升级前的库"了。
    (
        "postel_studio/storage/db.py",
        '_V9_BACKUP_SUFFIX: Final = ".v8.bak"',
        '_V9_BACKUP_SUFFIX: Final = ".v8-injected.bak"',
        _target_test(
            "test_a_failed_migration_at_any_version_leaves_a_restorable_snapshot",
            file="test_backup_restore",
        ),
        "D05 #2：v9 迁移快照写错文件名 → 失败的升级没有可恢复的还原点",
    ),
    # 内核在跑时恢复 = 一边写一边被写。把在跑判定拆掉 → 恢复会在活的 WAL 里插进另一份库。
    (
        "postel_studio/storage/backup.py",
        "    pid = paths.read_lock_pid(state_root / LOCK_FILE)\n"
        "    return pid is not None and paths.pid_alive(pid)\n",
        "    return False  # D05 #3 注入：不再判断内核是否在跑\n",
        _target_test(
            "test_restore_refuses_while_the_kernel_is_running", file="test_backup_restore"
        ),
        "D05 #3：恢复不再检查 kernel.lock → 活内核的状态根可以被就地替换",
    ),
    # ---- G01：PRP seam 的三条硬约束（09 §2.1）----
    # 这一刀没有页面、没有网络，能被「改坏却不被发现」的只有三处语义：marker 原样透传、
    # 写操作的 capability 门控、cursor 的查询绑定。各注入一条。
    (
        "postel_studio/remote/types.py",
        "        return self.raw_body\n",
        '        return self.raw_body.replace("<postel-", "")  # 注入：body 开始归一化 marker\n',
        _target_test("test_marker_bodies_pass_through_byte_for_byte", file="test_remote_contract"),
        "G01 #1 / D3：Comment.body 归一化（剥掉 marker）→ 原始 body 不再逐字节透传",
    ),
    (
        "postel_studio/remote/fake.py",
        '        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")\n',
        "        pass  # 注入：评论不再受 capability 门控\n",
        _target_test(
            "test_write_ops_are_capability_gated[post_comment]", file="test_remote_contract"
        ),
        "G01 #2 / D11：post_comment 取消 capability 门控（只读适配器也能发评论）",
    ),
    (
        "postel_studio/remote/pagination.py",
        "    if decoded_query != query:\n",
        "    if False:  # 注入：cursor 不再绑定查询\n",
        _target_test("test_foreign_cursor_is_conflict", file="test_remote_contract"),
        "G01 #3 / D8：cursor 不再校验查询指纹（别人查询的游标静默返回另一段窗口）",
    ),
    # ---- R02：provider seam 的四条硬约束（09 §2.1）----
    # 守的不是「适配器能跑」，而是错误归一 / 能力诚实 / tool-call 组装 / 密钥不外泄。
    (
        "postel_studio/runtime/openai_chat.py",
        '    if status in (401, 403):\n        return "provider_auth"\n',
        '    if status in (401, 403):\n        return "provider_invalid"\n',
        _target_test("test_http_401_maps_to_provider_auth", file="test_runtime_openai_chat"),
        "R02 #1：401/403 归一成 provider_invalid（鉴权失败混进「请求无效」）",
    ),
    (
        "postel_studio/runtime/registry.py",
        "            parallel_tool_calls=self.parallel_tool_calls,\n",
        "            parallel_tool_calls=True,\n",
        _target_test("test_capabilities_come_from_the_descriptor", file="test_runtime_registry"),
        "R02 #2：能力位写死 parallel_tool_calls=True（声明与配置脱钩，能力诚实没了）",
    ),
    (
        "postel_studio/runtime/providers.py",
        "            state.arguments.append(chunk.arguments_delta)\n",
        "            state.arguments = [chunk.arguments_delta]\n",
        _target_test(
            "test_assembled_tool_call_arguments_span_chunks", file="test_runtime_providers"
        ),
        "R02 #3：tool-call 参数片段用覆盖而不是追加（只留最后一段 JSON，工具调用必然坏）",
    ),
    (
        "postel_studio/runtime/openai_chat.py",
        "    detail = _error_detail(payload)\n",
        '    detail = body.decode("utf-8", "replace")[:200]\n',
        _target_test(
            "test_provider_error_never_echoes_the_api_key", file="test_runtime_openai_chat"
        ),
        "R02 #4：把原始响应体塞进归一错误消息（provider 回显的 api key / 请求内容进日志）",
    ),
    (
        "postel_studio/runtime/fake.py",
        "    if not capabilities.reasoning and any("
        "isinstance(step, ThinkingChunk) for step in script):\n"
        '        raise ValueError("script emits thinking but the provider '
        'declares reasoning=False")\n',
        "    pass  # 注入：不再校验能力位\n",
        _target_test(
            "test_fake_provider_rejects_thinking_without_reasoning", file="test_runtime_fake"
        ),
        "R02 #5：fake provider 不再拒绝 reasoning=False 的 thinking 脚本（能力诚实只写在文档里）",
    ),
    # ---- G02：凭据边界的三大硬约束（09 §2.1）----
    # 这一刀碰的是「token 不能泄漏 / OAuth state 不能跳 / capability 不能撒谎」三条安全约束，
    # 每条都必须有一条注入证明测试真的守得住，而不是「写了测试」。
    (
        "postel_studio/remote/github/errors.py",
        # C05 起 errors.py 走 `redact_url`（形状 + URL userinfo）：注入点跟着换成它，
        # 缺陷语义不变——「脱敏函数变成恒等函数」。
        "from postel_studio.security.redact import redact_url\n",
        "def redact_url(text: str) -> str:  # 注入：脱敏函数换成恒等函数\n    return text\n",
        _target_test("test_error_messages_never_contain_the_token", file="test_github_adapter"),
        "G02 #1 / D5：把唯一的 redact 换成恒等函数（错误消息里开始回显真实 token）",
    ),
    (
        "postel_studio/remote/github/oauth.py",
        (
            "        if event.state is None or not secrets.compare_digest("
            "event.state, expected_state):\n"
        ),
        "        if False:  # 注入：loopback 不再校验 state\n",
        _target_test("test_loopback_rejects_a_mismatched_state", file="test_github_oauth"),
        "G02 #2 / D6：loopback 回调不再比对 state（CSRF 回调会被当成合法授权）",
    ),
    (
        "postel_studio/remote/github/adapter.py",
        "        return GITHUB_READ_CAPABILITIES\n",
        "        return GITHUB_PLATFORM_CAPABILITIES  # 注入：capability 撒谎\n",
        _target_test("test_effective_capabilities_are_read_only", file="test_github_adapter"),
        "G02 #3 / D8：capabilities() 改成平台的 {read,comment,pull_request} "
        "（声明了写能力但写操作仍 forbidden）",
    ),
    # ---- G06：本地 git 适配器的四条硬约束（capability 诚实 / ref / path / 只跑本地只读子命令）----
    # 能力门控是「绝不假成功」的唯一一道锁：拆掉它，post_comment 会落到下面那句防御性 platform
    # 上，目标测试断言的 `kind is FORBIDDEN` 变红（不是 TypeError 之类的假红）。
    (
        "postel_studio/remote/local.py",
        "        require_capability(self.capabilities(), capability, op=op)",
        "        pass  # G06 注入：能力门控被拆",
        _target_test(
            "test_write_ops_are_forbidden_with_permission_denied[post_comment]",
            file="test_local_adapter",
        ),
        "G06 #1 / D11：写操作拆掉 capability 门控 → 只读适配器不再 forbidden（可能假成功）",
    ),
    # ref 校验拆掉后 `main~1` 会被 git 当成合法 rev expression 解析成功——PRP 的 ref 变成第二套
    # 查询语言，且拒绝路径消失（返回真实数据而不是 not_found）。
    (
        "postel_studio/remote/local.py",
        "        name = validated_ref(ref, op=op)",
        "        name = ref  # G06 注入：ref 校验被拆",
        _target_test("test_rev_expression_refs_are_refused", file="test_local_adapter"),
        "G06 #2 / D5：不校验 ref → rev expression（main~1 / HEAD^）被当成分支名接受",
    ),
    # 路径校验拆掉后 `./README.md` 在 git 里**真的会解析到内容**（实测），所以这不是纯参数洁癖：
    # 越界形状的入参从 not_found 变成返回数据，目标测试的 pytest.raises 变红。
    (
        "postel_studio/remote/local.py",
        '    if any(segment in ("", ".", "..") for segment in path.split("/")):',
        "    if False:  # G06 注入：路径点段校验被拆",
        _target_test("test_unusual_path_arguments_are_refused", file="test_local_adapter"),
        "G06 #3 / D6：不拒绝 `.` 段 → ./README.md 被 git 解析，非法入参静默变成数据",
    ),
    # 「无网络」的机械形式就是这份白名单：往里加 fetch，无网络声明当场变成一句空话。目标测试
    # 同时断言集合精确相等与和网络子命令不相交。
    (
        "postel_studio/remote/local.py",
        '    {"cat-file", "for-each-ref", "log", "ls-tree", "rev-parse", "symbolic-ref"}',
        '    {"cat-file", "fetch", "for-each-ref", "log", "ls-tree", "rev-parse", "symbolic-ref"}',
        _target_test("test_only_local_git_subcommands_are_allowed", file="test_local_adapter"),
        "G06 #4 / D13：白名单混进 fetch（或任何网络子命令）→ 离线适配器可以碰网络",
    ),
    # 05 §3.3 的三条环境约束在 G06 是第二份实现（PRP 不 import gitops，D1），漂了不会有人发现
    # ——除非这条断言。改成 "1"（缺省会等密码）就是让内核在处理链路上挂住。
    (
        "postel_studio/remote/local.py",
        '    env["GIT_TERMINAL_PROMPT"] = "0"',
        '    env["GIT_TERMINAL_PROMPT"] = "1"',
        _target_test("test_git_environment_is_hardened", file="test_local_adapter"),
        "G06 #5 / D13：去掉 GIT_TERMINAL_PROMPT=0 → git 会在无 tty 时等密码卡住",
    ),
    # ---- R03：turn loop 的三条硬约束（09 §2.1）----
    # 守的不是「循环能跑」，而是「恰好一个终态」「provider 错误不被吞」「tool_calls 历史能回放」。
    (
        "postel_studio/runtime/loop.py",
        '            yield _done(request, "stop")\n            return\n',
        '            yield _done(request, "stop")\n'
        '            yield _done(request, "stop")\n'
        "            return\n",
        _target_test(
            "test_every_scenario_emits_exactly_one_terminal_event[canonical]",
            file="test_runtime_loop",
        ),
        "R03 #1：stop 路径吐两个 run.done（终态重复，消费者会看到两次结束）",
    ),
    (
        "postel_studio/runtime/loop.py",
        "                yield _error(request, error.code, error.message)\n",
        '                yield _done(request, "stop")\n',
        _target_test(
            "test_provider_error_before_first_chunk_is_a_normalised_run_error[provider_auth]",
            file="test_runtime_loop",
        ),
        "R03 #2：ProviderError 被当成正常 stop（归一错误码与安全文案被吞掉）",
    ),
    (
        "postel_studio/runtime/loop.py",
        '                messages.append(Message(role="assistant", '
        "content=text, tool_calls=assistant_calls))\n",
        '                messages.append(Message(role="assistant", content=text))\n',
        _target_test("test_tool_history_is_replayed_to_the_next_round", file="test_runtime_loop"),
        "R03 #3：assistant 历史消息丢掉 tool_calls（下一轮看不到自己发起的调用）",
    ),
    # ---- G04：写面的三条硬约束（09 §2.1）----
    # 这一刀第一次真正往远端写东西，三条约束都必须有注入证明测试守得住：
    # body 逐字节（marker 身份证据）、能力门在**任何请求之前**、token 不进错误消息。
    (
        "postel_studio/remote/github/adapter.py",
        '        payload: dict[str, object] = {"body": body}\n',
        "        payload: dict[str, object] = {"
        '"body": body.replace(chr(13), "")}  # 注入：把 CRLF 归一化（marker 体被改写）\n',
        _target_test("test_post_comment_sends_the_body_byte_for_byte", file="test_github_write"),
        "G04 #1 / D3：POST 前把 body 的 CR 去掉（body 不再逐字节，marker 契约被破坏）",
    ),
    (
        "postel_studio/remote/github/adapter.py",
        '        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")\n'
        "        marker = idempotency_prefix(body, marker_envelope.marker)\n",
        "        marker = idempotency_prefix(body, marker_envelope.marker)  "
        "# 注入：去掉 comment 能力门\n",
        _target_test(
            "test_post_comment_requires_the_comment_capability_before_any_request",
            file="test_github_write",
        ),
        "G04 #2 / D2：post_comment 不再先 require_capability（没有能力也会发请求）",
    ),
    (
        "postel_studio/remote/github/errors.py",
        # C05 起 errors.py 走 `redact_url`（形状 + URL userinfo）：注入点跟着换成它，
        # 缺陷语义不变——「脱敏函数变成恒等函数」。
        "from postel_studio.security.redact import redact_url\n",
        "def redact_url(text: str) -> str:  # 注入：脱敏函数换成恒等函数\n    return text\n",
        _target_test("test_write_errors_never_contain_the_token", file="test_github_write"),
        "G04 #3 / D8：把唯一的 redact 换成恒等函数（写操作的错误消息回显真实 token）",
    ),
    # ---- R04：工具注册表 + worktree confinement 的两条新硬约束（09 §2.1）----
    (
        "postel_studio/runtime/tools/workspace.py",
        "    if not resolved.is_relative_to(root):\n"
        '        raise ToolError("path_outside_workspace", message)\n',
        "    if False:  # 注入：跳过 realpath containment 检查\n"
        '        raise ToolError("path_outside_workspace", message)\n',
        _target_test("test_symlink_escape_is_rejected", file="test_runtime_tools"),
        "R04 #1：resolve() 之后不再做 containment 检查（符号链接逃逸不再被拒）",
    ),
    (
        "postel_studio/runtime/tools/registry.py",
        "            await self._audit.record(entry)\n",
        "            pass  # 注入：审计记录被跳过\n",
        _target_test(
            "test_each_handled_call_emits_exactly_one_audit_record", file="test_runtime_tools"
        ),
        "R04 #2：成功路径不再调用 AuditSink.record（工具调用不留审计痕迹）",
    ),
    # ---- V01：仓库读服务的两条新硬约束（幂等 bind / remote_kind 正确性）----
    # 幂等 bind 不只看「一行」：重绑必须**报告**自己复用了原行（D5）。改成恒 False，第二次
    # bind 的 `assert second.reused is True` 变红——不是靠 rowcount 的偶然。
    (
        "postel_studio/repo_service.py",
        "        return BindOutcome(repo=bound, reused=reused)",
        "        return BindOutcome(repo=bound, reused=False)  # V01 注入：重绑不再报告复用",
        _target_test(
            "test_bind_twice_is_idempotent_and_preserves_policy", file="test_repo_service"
        ),
        "V01 #1：BindOutcome.reused 恒 False（幂等 bind 的结果无法被观察）",
    ),
    # remote_kind 是**显式选择**，读路径必须按存储的 kind 选适配器（D2）。强制走本地适配器后，
    # GitHub 绑定的 readme 会读到本地 checkout 的内容，目标测试的 `== README_TEXT` 变红。
    (
        "postel_studio/repo_service.py",
        "        if bound.binding.remote_kind is RemoteKind.GITHUB:",
        "        if False:  # V01 注入：读路径不按存储的 remote_kind 选适配器",
        _target_test(
            "test_github_reads_come_from_the_adapter_not_the_local_checkout",
            file="test_repo_service",
        ),
        "V01 #2：读路径永远选本地适配器（remote_kind 选择被忽略，GitHub 绑定读到本地数据）",
    ),
    # 持久化的 remote_kind 必须来自调用方的显式选择（D2/D3）；写死 local 后，GitHub 绑定的
    # 落库行变回本地，目标测试对 repos 行的 `remote_kind == 'github'` 断言变红。
    (
        "postel_studio/storage/repo_bindings.py",
        "                        binding.remote_kind.value,",
        "                        RemoteKind.LOCAL.value,  # V01 注入：落库 kind 忽略显式选择",
        _target_test(
            "test_bind_github_persists_remote_identity_from_the_adapter",
            file="test_repo_service",
        ),
        "V01 #3：persisted remote_kind 恒 local（显式适配器选择没有落到 repos 行）",
    ),
    # ---- G05：标记的信任位、围栏字面性、G04 前缀身份 ----
    (
        "postel_studio/markers/trust.py",
        "    return lookup.is_trusted("
        "account_id=account_id, platform_comment_id=platform_comment_id)",
        "    return True  # 注入：信任判定被绕过，任何评论的 marker 都被采信",
        _target_test("test_spoofed_marker_in_an_unrecorded_comment_is_inert", file="test_markers"),
        "G05 #1 / D5：markers_honoured 不问 lookup 恒返回 True（伪造 marker 变成真身份）",
    ),
    (
        "postel_studio/markers/parser.py",
        '    if start != 0 and raw[start - 1] != "\\n":',
        "    if True:  # 注入：围栏识别被拆，代码块里的 marker 会被当成真 marker",
        _target_test("test_a_marker_inside_a_fenced_block_is_literal_text", file="test_markers"),
        "G05 #2 / D4：解析器不再识别围栏（代码块里引用的 marker 变成活的 mention）",
    ),
    (
        "postel_studio/markers/serializer.py",
        "        body = bot_marker(message.bot_id, message.attempt_id) + body",
        "        body = body  # 注入：bot marker 不再是正文前缀（G04 的前缀身份被拆）",
        _target_test(
            "test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds",
            file="test_markers",
        ),
        "G05 #3 / D8：Bot 正文不再以 <postel-b-…> 开头（G04 的 startswith 查重失去身份）",
    ),
    # ---- R05：审批门禁的两条硬约束（09 §2.1；spec §6）----
    # 第 1 条打在 loop 的拒绝分支上：把分支整个短路，`deny` / `require_approval`（无 park）
    # 的调用就会直接走到执行路径 —— 目标测试必须看到「被拒的写文件真的落了盘」而变红。
    (
        "postel_studio/runtime/loop.py",
        '                    if effect != "always_allow":',
        "                    if False:  # 注入：拒绝分支被短路，被拒的工具照样执行",
        _target_test(
            "test_denied_write_never_executes_and_the_loop_continues",
            file="test_runtime_approvals_loop",
        ),
        "R05 #1：拒绝分支失效 → 被审批拒绝的调用真的执行了（denied never executes 失守）",
    ),
    # 第 2 条打在 ask 恢复路径上：allow 决策先多执行一次，然后才走正常执行 —— 目标测试
    # 数审计记录（真实 registry 每执行一次写一条）时看到 2 条而变红。
    (
        "postel_studio/runtime/loop.py",
        (
            "                            if decision is not None and decision.decision"
            ' == "allow":\n'
            "                                if _confirmed(self._gate, ask, tool_call):"
        ),
        (
            "                            if decision is not None and decision.decision"
            ' == "allow":\n'
            # C11 把 `_execute` 改成了 async generator（要在重试时 yield `tool.updated`），
            # 所以注入点跟着变成「多消费一次」，语义仍是"resume 先多执行一次"。
            "                                _probe: list[ToolResult] = []\n"
            "                                async for _extra in self._execute(\n"
            "                                    request, tool_call, cancellation, _probe\n"
            "                                ):\n"
            "                                    pass  # 注入：resume 先多执行一次\n"
            "                                if _confirmed(self._gate, ask, tool_call):"
        ),
        _target_test(
            "test_ask_parks_and_allow_resumes_exactly_once",
            file="test_runtime_approvals_loop",
        ),
        "R05 #2：resume 重复执行已批准的调用 → ask 恢复后工具跑了两次（resume exactly once 失守）",
    ),
    # ---- C01：就绪标记必须晚于 state.db 迁移（05-change-impact「server.py 启动顺序」）----
    # 旧顺序（先写 server.json 再 create_app）不是"风格问题"：客户端拿 server.json 当
    # 「内核可用」的唯一信号，而迁移在 create_app 里。把标记挪回迁移之前，目标用例记录到的
    # 调用顺序会变成 marker 在前 / 发布时 schema 还是 v0 —— 这正是 CI 上
    # `test_recovery.py::test_real_kernel_restart_interrupts_half_done_task` 偶发红的窗口。
    (
        "postel_studio/api/server.py",
        "        app = create_app(ws_path, host=host, port=port)\n        write_server_info(\n",
        "        write_server_info(\n"
        '            {"host": host, "port": port, "pid": os.getpid(), "wsPath": ws_path}\n'
        "        )\n"
        "        app = create_app(ws_path, host=host, port=port)\n"
        "        write_server_info(\n",
        _target_test(
            "test_readiness_marker_is_published_after_create_app", file="test_server_boot"
        ),
        "C01：就绪标记恢复成「先发布、后迁移」（窗口回来：标记已在、schema 还是 v0）",
    ),
    # ---- G07：跨适配器 conformance runner 必须抓得住"适配器说谎" ----
    # 假适配器声称 post_comment 成功，却不再把评论存进 dataset：返回的 Comment 读不回来。
    # conformance 的 write_honesty:post_comment 因此变红（"claims it but never posts"）。
    (
        "postel_studio/remote/fake.py",
        "        existing.append(comment)\n        return comment",
        "        return comment  # G07 注入：声称发帖成功，但从不存储（说谎的适配器）",
        _target_test("test_fake_adapter_passes_the_conformance_suite", file="test_conformance"),
        "G07 #1 / D11：" + "假适配器不再存储它声称创建成功的评论 → conformance runner 必须变红",
    ),
    # 假适配器在读出路径把 marker 转义：raw body 不再是逐字节原文（marker 被改写）。
    # conformance 的 raw_body_preservation 因此变红（marker-mutating adapter）。
    (
        "postel_studio/remote/fake.py",
        "        return tuple(self._dataset.comments.get(number, ()))",
        "        return tuple(\n"
        "            replace(\n"
        "                comment,\n"
        '                raw_body=comment.raw_body.replace("<postel-", "&lt;postel-"),\n'
        "            )\n"
        "            for comment in self._dataset.comments.get(number, ())\n"
        "        )  # G07 注入：raw body 被 HTML 转义（marker-mutating 适配器）",
        _target_test("test_fake_adapter_passes_the_conformance_suite", file="test_conformance"),
        "G07 #2 / D9：list_comments 把 marker 转义后再返回（逐字节原文被破坏）",
    ),
    # ---- V02：worktree provider 的两条新硬约束（09 §2.1）----
    # 一条证明「脏工作区被保住」是真的（不是只写了测试），一条证明「路径不出状态根」是真的。
    (
        "postel_studio/gitops/worktree_provider.py",
        '        return "dirty" if self._status_lines(checkout) else "ready"',
        '        return "ready"  # V02 注入：脏工作区被报告成 clean',
        "tests/test_worktree_provider.py::"
        "test_release_keeps_dirty_checkout_and_records_dirty_state",
        "V02 #1：释放时把脏工作区判成 clean（未提交改动看起来从未存在）",
    ),
    (
        "postel_studio/gitops/worktree_provider.py",
        # V09 renamed the leaf variable (`bot_token` → `leaf`: a checkout may be `<token>-wt-<n>`);
        # the containment check this injection removes is the same one, one line further down the
        # same function (`_layout_leaf`).
        "        if resolved != root / repo_id / leaf or not resolved.is_relative_to(root):",
        "        if False:  # V02 注入：id 派生路径的包含检查被绕过",
        "tests/test_worktree_provider.py::test_outside_state_root_paths_are_refused",
        "V02 #2：去掉路径包含检查（符号链接的 <root>/<repo> 可把 checkout 建到状态根之外）",
    ),
    # ---- R06：会话/transcript/compaction（doc 16 §6）----
    (
        "postel_studio/runtime/session.py",
        """            history = tuple(
                message for message in snapshot.messages if message.seq <= checkpoint.message_seq
            )""",
        """            history = tuple(snapshot.messages)""",
        _target_test(
            "test_stale_checkpoint_excludes_unanchored_messages", file="test_runtime_sessions"
        ),
        "R06 #1：resume 不看 checkpoint，把 checkpoint 之后的 unanchored 尾巴也当成历史重放",
    ),
    (
        "postel_studio/runtime/compaction.py",
        '        summary = summary_writer.summarize(dropped) if dropped else ""',
        '        summary = ""  # 注入：丢掉的旧轮次不再进摘要（静默丢历史）',
        _target_test(
            "test_oversized_history_is_compacted_within_budget", file="test_runtime_compaction"
        ),
        "R06 #2：compaction 丢掉旧轮次却不写摘要 —— 历史被静默丢弃",
    ),
    (
        "postel_studio/storage/run_store.py",
        '                state: RunState = "interrupted"',
        '                state: RunState = "done"  # 注入：中途死掉的 run 被当成成功',
        _target_test(
            "test_crash_mid_tool_round_recovers_interrupted_without_tool_result",
            file="test_runtime_sessions",
        ),
        "R06 #3：recover 把孤儿 running run 标成 done 而不是 interrupted（假成功）",
    ),
    (
        "postel_studio/runtime/transcript.py",
        "    if torn_tail:\n        tail_length = len(data) - complete_prefix_bytes",
        '    if torn_tail:\n        raise ValueError("torn transcript tail")\n'
        "        tail_length = len(data) - complete_prefix_bytes",
        _target_test(
            "test_torn_trailing_transcript_line_is_quarantined", file="test_runtime_run_store"
        ),
        "R06 #4：transcript 读路径对撕裂尾行直接抛异常，而不是隔离并报告",
    ),
    # ---- R07：中断「一个 turn 内结束」与「工具调用后不再重试」两条新硬约束（09 §2.1；spec §6）----
    # 第 1 条打在 in-flight 竞争的原语上：等待到取消事件后不再取消 work task，而是 gather 等它自己
    # 结束（provider 永远阻塞）——「abort 一个 turn 内结束」因此失守，目标测试的 wait_for 超时变红。
    (
        "postel_studio/runtime/loop.py",
        (
            "        if cancellation.requested:\n"
            "            work_task.cancel()\n"
            "            wake_task.cancel()\n"
            "            await asyncio.gather(work_task, wake_task, return_exceptions=True)\n"
            "            raise _AbortedError"
        ),
        (
            "        if cancellation.requested:\n"
            "            await asyncio.gather(work_task, wake_task)"
            "  # 注入：不取消 in-flight，等它自己结束\n"
            "            raise _AbortedError"
        ),
        _target_test(
            "test_interrupt_ends_within_one_turn_with_one_terminal",
            file="test_runtime_interrupt",
        ),
        "R07 #1：abort 不再打断 in-flight provider 调用（要等它自己结束，一个 turn 内结束失守）",
    ),
    # 第 2 条打在 provider 重试的安全护栏上：删掉「本次运行已执行过工具」这条边界后，工具之后的
    # 429 会被重试，目标测试对 provider 请求次数与终态（run.error）的断言变红。
    (
        "postel_studio/runtime/loop.py",
        "        if tools_executed > 0:\n            return False\n",
        "        if False:  # 注入：工具执行之后仍然重试 provider\n            return False\n",
        _target_test(
            "test_retry_is_disabled_after_a_tool_call_executed", file="test_runtime_retry"
        ),
        "R07 #2：工具执行后仍重试 provider 失败（retry after a tool call 失守）",
    ),
    # ---- R08：单进程 run scheduler 的两条硬约束（09 §2.1）----
    # 守的不是「能 claim」，而是「**只能 claim 一次**」：claim 的 CAS 守卫（`state = 'queued'`）
    # 一旦放宽成"queued 或 running 都算"，同一行会被两个 claimer 各匹配一次，派发就会发生两次
    # ——目标测试用 8 个真线程、8 条真连接跑，断言赢家恰好 1 个。
    (
        "postel_studio/storage/run_queue.py",
        "                \"UPDATE runs SET state = 'running', started_at = ?\\n\""
        "\n                \" WHERE run_id = ? AND state = 'queued'\\n\"",
        "                \"UPDATE runs SET state = 'running', started_at = ?\\n\""
        "\n                \" WHERE run_id = ? AND state IN ('queued', 'running')\\n\"",
        _target_test("test_concurrent_claims_have_exactly_one_winner", file="test_scheduler_runs"),
        "R08 #1：claim 丢掉 `state = 'queued'` 守卫（已 running 的行也能被第二个 claimer 认领"
        "→ 双重派发）",
    ),
    # 守的是「重启之后没有假 running」：恢复集合一旦只剩 `running`，停在 `ask` 的
    # `waiting_approval` 行就永远活着（既没有 worker、也不是终态），而目标测试逐状态核对
    # 七种状态的重启映射 + `active()` 只剩 queued。
    (
        "postel_studio/storage/run_queue.py",
        "_IN_FLIGHT_SQL: Final = \"('running', 'waiting_approval')\"",
        "_IN_FLIGHT_SQL: Final = \"('running')\"",
        _target_test("test_restart_marks_every_state_exactly_once", file="test_scheduler_runs"),
        "R08 #2：重启恢复只处理 running（waiting_approval 行变成没有 worker 的活行"
        "→ 重启后留下假 running/parked 状态）",
    ),
    # ---- C02：304 不得让缓存 header 决定「列表到此结束」 ----
    # 恢复旧行为：分页读对已缓存成「最后一页」的页照样发 If-None-Match，304 后拿缓存 header
    # 判「没有下一页」→ 旧页之后追加的评论被静默吞掉（G07 Q6）。
    (
        "postel_studio/remote/github/adapter.py",
        "        if paginated and cached is not None and not _next_link(cached[2]):\n"
        '            # The cached verdict "this is the last page" cannot be'
        " revalidated cheaply: a 304\n"
        "            # proves only that the body is unchanged, and it carries no Link."
        " Pay for a live 200.\n"
        "            etag = None\n",
        "        if False:  # C02 注入：缓存 header 重新决定「这是最后一页」\n"
        "            etag = None\n",
        _target_test(
            "test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page",
            file="test_github_adapter",
        ),
        "C02 / D1：304 + 缓存 header 重新决定「列表结束」→ 追加的评论被隐藏（写入后读不到）",
    ),
    # ---- D04：caps 强制执行 + 事件「先落库后发布」 ----
    (
        "postel_studio/domain/protocol.py",
        "    if len(value) > max_chars:",
        "    if False:  # 注入：正文字符上限被拆（超长 body 静默通过）",
        _target_test("test_caps_are_enforced_not_advertised", file="test_rpc_caps_errors"),
        "D04 #1 / D13：message body 的 200k 字符上限被拆（caps 不再强制执行）",
    ),
    (
        "postel_studio/api/runs.py",
        """                persisted = self._store.append_event(
                    run.thread_id,
                    run_id=run.run_id,
                    event_type=event.type,
                    payload=event_to_dict(event),
                )""",
        # C11 起 `append_event` 的返回值被 `run.started.createdAt` 用到（事件行的时钟），所以注入
        # 不能只是 `pass`：顶一条假行进去，缺陷仍是"门铃先响、事件行不存在"。
        '                persisted = type("_R", (), {"created_at": 0.0})()'
        "  # 注入：发布前不再落库（门铃先响、事件行不存在）",
        _target_test(
            "test_events_are_persisted_before_they_are_published",
            file="test_rpc_threads_runs",
        ),
        "D04 #2 / D19：运行时事件不再先落库再发布（顺序规则被拆）",
    ),
    # ---- V03：workstreams 的两条新硬约束（09 §2.1）----
    # 一条证明「一个 (repo, bot) 只有一个活跃 workstream」是 store 的 BEGIN IMMEDIATE 预检查在守
    # （v10 没有对应的部分唯一索引——spec D6/Q2 的 B24 用原始 SQL 证明了这一点），一条证明
    # 「abandon 不动 git」：分支必须还在，提交不能变成不可达。
    (
        "postel_studio/storage/workstream_store.py",
        """                if self._has_active(repo_id, bot_id):
                    raise WorkstreamStateError(BUSY, _MSG_ACTIVE_EXISTS)""",
        "                if False:  # V03 注入：一个 Bot 一条活跃 workstream 的预检查被拆\n"
        "                    raise WorkstreamStateError(BUSY, _MSG_ACTIVE_EXISTS)",
        _target_test("test_store_refuses_a_second_active_workstream", file="test_workstreams"),
        "V03 #1：store 不再预检查活跃 workstream（同一个 Bot 在同一仓库占两条分支）",
    ),
    (
        "postel_studio/workstream_service.py",
        """        if abandoned.changed:
            self._emit(""",
        """        if abandoned.changed:
            gitops.run_git(
                ["update-ref", "-d", f"refs/heads/{abandoned.record.branch}"],
                root=Path(self._require_repo(abandoned.record.repo_id).path),
            )  # V03 注入：abandon 顺手删分支
            self._emit(""",
        _target_test("test_abandon_keeps_the_branch_and_the_commits", file="test_workstreams"),
        "V03 #2：abandon 删掉分支（提交变成不可达，doc 19 §2 的「abandoned 保留分支」失守）",
    ),
    # ---- V04：submissions 的两条新硬约束（09 §2.1）----
    # 一条证明「一个 workstream 只有一个活跃 submission」是 **store 预检查 + D02 部分唯一索引**
    # 两道锁共同守的（只拆任一道都还有另一道拦：实测下来单拆 store 预检查时 DB 索引照样红在同一条
    # 测试上，所以它是**组合注入**，见 COMPOSITE_INJECTIONS）；一条证明轮次上限只存在于 store 里
    # ——SQLite 没有 round_no 上限，拆掉这个检查提交就会无限循环（spec D4/§8）。
    (
        "postel_studio/storage/submission_store.py",
        """                highest = self._highest_round_no(submission_id)
                next_no = highest + 1
                if next_no > ROUND_CAP and not allow_over_cap:""",
        """                highest = self._highest_round_no(submission_id)
                next_no = highest + 1
                if False:  # V04 注入：轮次上限被拆（提交可以无限循环下去）""",
        _target_test("test_round_cap_rejects_after_ten_rounds", file="test_submissions"),
        "V04 #2：轮次上限被拆（第 11 轮照开，doc 19 §3 的「十轮后 rejected」失守）",
    ),
    # ---- V05：集成的三条硬约束（受保护路径 / 回滚 / CAS；09 §2.1）----
    # 一条证明「受保护路径在集成时被拦」只由**纯 gate**决定：D04b 不重复判定，V04 的策略求值
    # 也不在这条路径上——把那个分支短路，受保护路径就会随 ff-only 一起进 main。
    (
        "postel_studio/domain/integration.py",
        """    if not matched:
        return IntegrationGate("protected_paths", True, ""), None""",
        """    if True:  # V05 注入：受保护路径的 gate 被拆（受保护路径照样集成进 main）
        return IntegrationGate("protected_paths", True, ""), None""",
        _target_test("test_protected_path_refuses_with_the_matched_paths", file="test_integration"),
        "V05 #1：受保护路径不再拦住集成（doc 19 §4/§5、U05-S17 失守）",
    ),
    # 一条证明「写坏了要退回去」不是靠运气：拆掉 unwind，main 就停在提交的 head 上——
    # 半更新（提交没 merged、main 却动了）正是 doc 19 §5 要求绝不允许的状态。
    (
        "postel_studio/integration_service.py",
        """        self._unwind(root, branch, main_before, record.head_sha)
        verdict = self._with_blocker(
            verdict,
            IntegrationBlocker(
                "CHECKOUT_DIRTY",
                "the local checkout refused the update and was left untouched",
            ),
        )""",
        """        # V05 注入：回滚被拆（main 停在提交的 head 上，状态却没 merged）
        verdict = self._with_blocker(
            verdict,
            IntegrationBlocker(
                "CHECKOUT_DIRTY",
                "the local checkout refused the update and was left untouched",
            ),
        )""",
        _target_test("test_checkout_dirtied_after_the_dry_run_is_unwound", file="test_integration"),
        "V05 #2：写后失败不再回滚（main 只更新一半，doc 19 §5 失守）",
    ),
    # 一条证明 CAS 的 expected-old 是并发安全本身：去掉它，输家会把赢家的提交覆盖掉。
    (
        "postel_studio/gitops/branch_advance.py",
        """    result = _run(
        ["update-ref", f"refs/heads/{checked_branch}", new, old],
        root=root,
    )""",
        """    result = _run(
        ["update-ref", f"refs/heads/{checked_branch}", new],  # V05 注入：去掉 CAS 的旧值
        root=root,
    )""",
        _target_test(
            "test_concurrent_integration_loses_the_compare_and_swap", file="test_integration"
        ),
        "V05 #3：update-ref 不再带旧值（并发集成会覆盖赢家）",
    ),
    # ---- U01a：左栏的两条硬约束（折叠持久化 / 断连≠空；09 §2.1）----
    (
        "postel_studio/web/assets.py",
        "      window.localStorage.setItem(RAIL_STORAGE_KEY, JSON.stringify(next));\n",
        "      void next;   // 注入：折叠状态不再落盘\n",
        _target_test("test_page_rail_folders_persist_collapse_state", file="test_rail_shell"),
        "U01a #1：折叠状态不再写 localStorage（刷新后分组全展开，A4 的承诺被拆）",
    ),
    (
        "postel_studio/web/assets.py",
        '      setRailState(kinds[i], "disconnected", "已断开：" + section.name + "未知");\n',
        '      setRailState(kinds[i], "ready", "已断开：" + section.name + "未知");\n',
        _target_test("test_page_rail_disconnected_is_not_empty", file="test_rail_shell"),
        "U01a #2：断连被当成 ready（「没连上」趁机冒充「没有数据」，S3 D1 的老坑）",
    ),
    # ---- U01b：后半边的两条硬约束（拖拽落库 / 右栏收起撑宽对话列；09 §2.1）----
    (
        "postel_studio/web/assets.py",
        '    var id = request("bot.update", { botId: botId, folderId: targetFolderId },'
        " function (err) {\n",
        "    var id = null;   // 注入：拖拽落点不再发 bot.update（只改 DOM，不落库）\n",
        _target_test(
            "test_page_drag_persists_through_the_bot_update_frame", file="test_u01b_shell"
        ),
        "U01b #1：跨分组拖拽不再发 bot.update（刷新后回到旧分组，D20 的「drag persists」被拆）",
    ),
    (
        "postel_studio/web/assets.py",
        "  body.side-hidden #view-bot .rkb { grid-template-columns: minmax(0, 1fr) 0px; }\n",
        "  /* 注入：右栏收起不再把列宽收到 0px（对话列不会变宽） */\n",
        _target_test("test_page_panel_collapse_stretches_the_chat", file="test_u01b_shell"),
        "U01b #2：右栏收起不再收列宽（对话列不变宽 —— D21/D29 的验收修正被拆）",
    ),
    # ---- C03 #1：启动期回收**只**许在拥有内核锁时做（spec D1）----
    # 注入把锁判定换成"恒真"：任何一个进程内构造的编排器都会去回收别人的活跃租约。
    # 目标测试守卫的正是这条——"活着的租约不被回收"是**结构**保证，不是时序凑巧。
    (
        "postel_studio/orchestrator.py",
        "            self._leases.release_orphans() if state_paths.owns_state_root() else []",
        "            self._leases.release_orphans()  # 注入：锁判定拆掉（无条件回收）",
        _target_test(
            "test_a_live_lease_is_not_reclaimed_by_a_process_that_does_not_own_the_root",
            file="test_lease_reclaim",
        ),
        "C03 #1：启动期回收不再看内核锁 → 别人的活跃租约被当成孤儿回收",
    ),
    # ---- C03 #2：`queued → failed` 那条边（spec D2）----
    # 拆掉它，worker 在取工作区阶段失败时 `_finish` 只能回读未变的 queued 行：任务永远悬着、
    # 页面永远"排队中"、这个 Bot 此后每次派活都 BUSY——C03 §1 的第二半。
    (
        "postel_studio/domain/models.py",
        '    "queued": frozenset({"running", "cancelled", "interrupted", "failed"}),',
        '    "queued": frozenset({"running", "cancelled", "interrupted"}),',
        _target_test(
            "test_worktree_failure_before_the_worker_starts_is_visible", file="test_dispatch"
        ),
        "C03 #2：拆掉 queued→failed 边 → 前置失败的任务永远 queued（用户看不出所以然）",
    ),
    # ---- C03 #3：租约冲突要翻成 BUSY（spec D2 的第二条）----
    # 注入把 `_insert_lease` 的错误翻译拆掉：`IntegrityError` 直接冒到 `except Exception`，
    # 任务变成 `failed` + `INTERNAL`——用户看到"内核处理失败，请查看终端"，而真相是"等它结束"。
    (
        "postel_studio/orchestrator.py",
        "        except sqlite3.IntegrityError:\n"
        "            raise self._fail(BUSY, MSG_BUSY) from None",
        "        except ZeroDivisionError:  # 注入：BUSY 翻译拆掉\n"
        "            raise self._fail(BUSY, MSG_BUSY) from None",
        _target_test(
            "test_lease_conflict_is_visible_and_does_not_wedge_the_bot", file="test_dispatch"
        ),
        "C03 #3：租约冲突不再翻成 BUSY → 用户拿到 INTERNAL（去报障而不是去等）",
    ),
    # ---- V06：remote sync 的两条新硬约束（09 §2.1）----
    # 一条守「永不 force-push」：强制推送**会成功**，所以没有任何"行为测试"能抓住它——只有
    # argv 断言能。把 `--force` 加进 PUSH_FLAGS，那条 argv 断言必须红。另一条守「永不推默认
    # 分支」：`git push origin main` 对 git 是 happy path，删掉服务里那道守卫，远程就真的会动。
    #
    # 两条都**不能**用「跑一次真实 push 看结果」的方式验证：前者在干净仓库上 force 与普通 push
    # 没有区别，后者需要一个能接受 main 的远程。argv / 守卫是本刀唯一能机械证明的形态。
    (
        "postel_studio/gitops/sync.py",
        'PUSH_FLAGS: Final[tuple[str, ...]] = ("--porcelain", "--no-follow-tags", '
        '"--no-recurse-submodules")',
        'PUSH_FLAGS: Final[tuple[str, ...]] = ("--porcelain", "--no-follow-tags", '
        '"--no-recurse-submodules", "--force")',
        _target_test("test_push_never_builds_a_force_command", file="test_sync"),
        "V06 #1：PUSH_FLAGS 里加 --force（强制推送会成功，只有 argv 断言拦得住）",
    ),
    (
        "postel_studio/sync_service.py",
        "        return SyncState.DEFAULT_BRANCH if is_default_branch(branch, *defaults) else None",
        "        return None  # V06 注入：默认分支守卫被拆（main 会被推到远程）",
        _target_test("test_push_refuses_the_default_branch", file="test_sync"),
        "V06 #2：拆掉默认分支守卫（`git push origin main` 对 git 是 happy path，远程真的会动）",
    ),
    # ---- U02：会话的两条硬约束（停止必须等终态 / 重连补齐必须幂等；09 §2.1）----
    (
        "postel_studio/web/assets.py",
        # U18 wrapped the interrupt in a fan-out cancel (several Bots may be answering), so the
        # anchor is the *first* thing the stop path does: enter "stopping", then tell the kernel.
        "    surface.stopping = true;\n",
        # 注入：点停止就地写「已停止」+ 系统提示，不等 `run.updated` 的终态
        "    surface.stopping = true;\n"
        '    setChatStatus(surface, "cancelled", null);\n'
        '    appendSystemChip(surface, "已停止当前回合 · 工作流与排队消息保留", false);\n'
        "    surface.running = false;\n",
        _target_test("test_page_stop_waits_for_the_terminal_run_state", file="test_u02_chat"),
        "U02 #1：停止不等终态就写「已停止」（UI 自己的状态与 run.updated 打架，D6 被拆）",
    ),
    (
        "postel_studio/web/assets.py",
        "          if (seq <= surface.lastSeq) { continue; }"
        "        // 幂等：重复的一页不重复插入\n",
        # 注入：去掉 seq 守卫，重复的一页会被再插一遍
        "          void seq;   // 注入：重连补齐不再按 seq 去重（重复页会重复插入）\n",
        _target_test("test_page_reconnect_merge_is_idempotent", file="test_u02_chat"),
        "U02 #2：重连补齐不再按 seq 去重（断线重连后消息重复，D8 被拆）",
    ),
    # ---- C04：queued 取消必须送达（spec D1；09 §2.1）----
    # 注入 ①把「迁移前已被认领」这条判定拆掉：行照样变终态、应答照样 `cancelled`，但 worker
    # 已经过了自己的认领，没有人叫它停下——会话照样被建出来、prompt 照样问模型。目标测试的
    # `session.cancel() 必须送到` 与工作区副作用断言因此变红。
    (
        "postel_studio/orchestrator.py",
        "                if updated.started_at is not None:"
        "  # C04：迁移前已被认领，取消要投给 worker\n"
        "                    self._request_session_cancel(task.task_id)\n",
        "                if False:  # C04 注入：迁移前是否已被认领不再看（取消不投给 worker）\n"
        "                    self._request_session_cancel(task.task_id)\n",
        _target_test("test_cancel_losing_the_claim_still_stops_the_worker", file="test_dispatch"),
        "C04 #1：queued→cancelled 之后不再把取消投给会话（行终态了，prompt 还在跑）",
    ),
    # 注入 ②拆掉 worker 侧那道收口（D10 的「会话建好前到达的 cancel」）：记号留了，没人读。
    (
        "postel_studio/orchestrator.py",
        "            if requested:  # cancel 在会话建好前到达（D10 的窗口收口）\n"
        "                session.cancel()\n",
        "            if False:  # C04 注入：记号读了但没人执行（会话不会收到取消）\n"
        "                session.cancel()\n",
        _target_test("test_cancel_losing_the_claim_still_stops_the_worker", file="test_dispatch"),
        "C04 #2：`_cancel_requested` 只在 worker 里被读、不再被执行（取消静默丢失）",
    ),
    # ---- U07 #1：保存设置必须**穿过帧**（spec §6；checklist U07-S19）----
    # 注入把 `settings.set` 换成纯本地赋值：屏幕上看着"存上了"，设置面板一刷新就回到旧值，
    # 内核里的 `settings.json` 一个字节都没动，新的一跑也不会用新的 provider/model。
    # 目标测试断言的正是"唯一出口是 settings.set + 应答替换真值 + 失败回滚"这三点。
    (
        "postel_studio/web/assets.py",
        '    request("settings.set", patch, function (err, data) {',
        "    var err = null, data = patch;  // 注入：不再发帧，只改本地对象\n"
        "    settingsSaving = false;",
        _target_test("test_page_saves_through_settings_set", file="test_u07_settings"),
        "U07 #1：保存不再走 settings.set（本地赋值冒充持久化）",
    ),
    # ---- U07 #2：M5 项必须**真 disabled**，不是"看着像能点"（spec §6；清单 U07-S18/S22）----
    # 注入把侧栏密度两个按钮的 `disabled` 摘掉、只留 M5 标签：控件仍然"长得像能选"，
    # 但点了没有任何效果——这正是 D29 / Q13 明令禁止的"沉默无效"。
    (
        "postel_studio/web/assets.py",
        '                  <button type="button" disabled aria-disabled="true"\n'
        '                          title="侧栏密度属于 M5（Q13）">舒适</button>',
        '                  <button type="button" aria-disabled="true"\n'
        '                          title="侧栏密度属于 M5（Q13）">舒适</button>',
        _target_test("test_page_m5_controls_are_really_disabled", file="test_u07_settings"),
        "U07 #2：M5 控件摘掉 disabled（沉默无效，不是禁用）",
    ),
    # ---- U04 #1：本地仓库不许出现任何「远程 PR」面（Q16 / 规格 §2 D4）----
    # 注入把 PR 页的**数据源**从本地候选换成远程 PR（原型那三条 mock 行的来处）。页面会立刻
    # 变成一个"远程 PR 列表"，而本地仓库根本没有这个面 —— D29 / Q16 明令禁止。
    (
        "postel_studio/web/assets.py",
        'request("candidate.list", { repoId: repoId }, function (err, rows) {',
        'request("remote.pr.list", { repoId: repoId }, function (err, rows) {',
        _target_test(
            "test_pull_requests_page_is_local_submissions_not_remote_prs",
            file="test_u04_repo_views",
        ),
        "U04 #1：PR 页改读 remote.pr.list（本地仓库显示一个它没有的远程 PR 面）",
    ),
    # ---- U04 #2：Insights 不许出现原型里的假柱子（Q15/Q17）----
    # 注入把周桶的计数换成原型那句 `Math.sin`。图会立刻"好看"，但每个数字都是编的。
    (
        "postel_studio/web/assets.py",
        "      if (index >= 0 && index < INS_WEEKS) { buckets[index] += 1; }",
        "      if (index >= 0 && index < INS_WEEKS) {"
        " buckets[index] += Math.sin(index) > 0 ? 2 : 0; }",
        _target_test(
            "test_no_fake_run_rows_and_no_fake_insight_numbers", file="test_u04_repo_views"
        ),
        "U04 #2：commit 周桶换成 Math.sin 的假数据（Insights 的每个数字都变成编的）",
    ),
    # ---- U04 #3：审计行的脱敏不许被摘掉（U04-S40 / doc 11 §7.4）----
    # 审计文件是落盘数据，旧内核写进去的绝对路径会出现在用户截屏里；注入摘掉渲染层的擦除，
    # 目标测试同时断言「没有原样出现」。
    (
        "postel_studio/web/assets.py",
        "        td.textContent = u04Redact(cells[c]);",
        "        td.textContent = cells[c];  // U04 注入：不再脱敏",
        _target_test("test_audit_rows_are_redacted_before_rendering", file="test_u04_repo_views"),
        "U04 #3：审计行不再脱敏（/home/... 与 ghp_... 原样进 DOM）",
    ),
    # ---- C05：URL userinfo 的唯一剥离实现（09 §2.1）----
    # 把 `redact_url` 退回"只跑形状脱敏"，等价于「这个仓库里没有 URL 规则」——正是 C05 之前
    # 的形态。两个目标测试都必须红：一条证明 helper 的契约，一条证明**调用方真的经过它**
    # （只改 helper 而不接线，第二条仍然是绿的，所以两条都要）。
    (
        "postel_studio/security/redact.py",
        "    return strip_url_userinfo(redact(text))",
        "    return redact(text)  # C05 注入：URL 规则被摘掉，退回纯形状脱敏",
        _target_test("test_redact_url_drops_userinfo_outright", file="test_url_redaction"),
        "C05 #1：redact_url 退回纯 redact（URL userinfo 密码重新出现在每一处出口）",
    ),
    (
        "postel_studio/security/redact.py",
        "    return strip_url_userinfo(redact(text))",
        "    return redact(text)  # C05 注入：URL 规则被摘掉，退回纯形状脱敏",
        _target_test(
            "test_adapter_error_detail_never_carries_the_userinfo", file="test_url_redaction"
        ),
        "C05 #2：同上，但目标换成 adapter 错误详情——证明出口真的经过这个 helper",
    ),
    # ---- C08：帧 message 的**两道**脱敏（09 §2.1）----
    # 把 `message_safe` 的最后一步（URL 规则）摘掉：帧 message 里的查询参数凭据立刻重新出现。
    # 这一条钉的是「这一道真的被调用」，而不是「`redact_url` 本身对不对」——后者由 C05 #1 守。
    (
        "postel_studio/api/errors.py",
        "    text = redact_url(text)",
        "    text = text  # C08 注入：帧 message 的 URL pass 被摘掉",
        _target_test(
            "test_frame_error_message_hides_a_secret_query_parameter", file="test_url_redaction"
        ),
        "C08 #1：message_safe 摘掉 URL pass（帧 message 里的 access_token= 值重新裸奔）",
    ),
    # ---- D04b #1：`thread.events` 返回**落库的**事件，不是现编的（spec §7；AC1）----
    # 注入把持久化的 payload 换成只有 `type` 的合成对象：行还在、seq 还在、`topic` 还看得见，
    # 但工具卡需要的 `call_id`/`name`/`output` 全没了。目标测试逐字段比对"帧 == 存的那一行"，
    # 它变红证明这条读路径真的以 `events` 表为唯一事实源。
    (
        "postel_studio/api/protocol_events.py",
        "    topic = live_topic(row.type)\n"
        "    return {\n"
        '        "seq": row.seq,\n'
        '        "type": row.type,\n'
        '        "runId": row.run_id,\n'
        '        "topic": topic,\n'
        '        "payload": row.payload,\n',
        "    topic = live_topic(row.type)\n"
        "    return {\n"
        '        "seq": row.seq,\n'
        '        "type": row.type,\n'
        '        "runId": row.run_id,\n'
        '        "topic": topic,\n'
        '        "payload": {"type": row.type},  # D04b 注入：payload 现编，不读落库的那份\n',
        _target_test(
            "test_thread_events_reads_persisted_rows_and_paginates", file="test_d04b_events_tools"
        ),
        "D04b #1：thread.events 合成 payload（工具卡在刷新后重建不出来）",
    ),
    # ---- D04b #2：`submission.list` 真的读服务（spec §7；AC10）----
    # 注入让 list 直接回空页：形状合法、`counts` 全 0，界面上就是"这个仓库没有提交"——
    # 一个占位实现最典型的失败方式。目标测试断言真行与真计数，两边同时变红。
    (
        "postel_studio/api/submission_rpc.py",
        "        counts: dict[str, int] = {state: 0 for state in SUBMISSION_STATES}\n"
        "        for record in records:\n"
        "            counts[record.state] = counts.get(record.state, 0) + 1\n",
        "        counts: dict[str, int] = {state: 0 for state in SUBMISSION_STATES}  # D04b 注入\n"
        "        records = []  # D04b 注入：占位实现\n",
        _target_test("test_submission_list_counts_and_state_filter", file="test_d04b_rpc_groups"),
        "D04b #2：submission.list 回占位空页（真实提交在界面上消失）",
    ),
    # ---- D04b #3：工具输出按**帧上限**截断并带标记（spec §7；AC3）----
    # 注入把 `frame_output` 退回"不截断"：一帧就可能撞上 1 MiB 上限，且客户端会把被截断的
    # 补丁当成完整补丁显示。目标测试断言长度与截断标记，两个都红。
    (
        "postel_studio/api/runs.py",
        "                    # (U02 §7 D-i / §8.3).\n"
        "                    output, truncated = protocol.frame_output(event.output)\n"
        "                    self._publish(\n"
        '                        "agent.tool.done",',
        "                    # (U02 §7 D-i / §8.3).\n"
        "                    output, truncated = event.output, False  # 注入：不截断\n"
        "                    self._publish(\n"
        '                        "agent.tool.done",',
        _target_test("test_tool_done_output_is_capped_and_marked", file="test_d04b_events_tools"),
        "D04b #3：agent.tool.done 的 output 不截断（超帧上限、且截断不可见）",
    ),
    # ---- D04b #4：租约拒绝必须是 `WORKTREE_BUSY`（spec §7；AC6/AC8）----
    # 注入把 lease 分支退回粗粒度 `WORKTREE_CONFLICT`：用户看到"有未提交的改动"，而真实原因
    # 是"有个运行正占着"——下一步动作完全不同（等它结束 vs 确认丢弃）。目标测试断言的是码。
    (
        "postel_studio/api/worktree_rpc.py",
        '            if record.state == "leased":\n'
        "                raise _fail(WORKTREE_BUSY, MSG_BUSY)\n",
        '            if record.state == "leased":\n'
        "                raise _fail(WORKTREE_CONFLICT, MSG_BUSY)  # D04b 注入：码退回粗粒度\n",
        _target_test(
            "test_worktree_reset_requires_confirm_and_classifies_dirty_and_leased",
            file="test_d04b_rpc_groups",
        ),
        "D04b #4：worktree.reset 的租约拒绝报成 WORKTREE_CONFLICT（用户拿到错误的下一步）",
    ),
    # ---- U03 #1：mention 的可见名字旁边**绝不出现 `@`**（spec §2 D1；doc 14 §2，冻结 D27）----
    # 注入把 `@` 放回可见名字前面。这正是 doc 14 §1 量过的那件事：`@Name<marker>` 在 GitHub 上
    # 会渲染成一个真正的 user-mention 链接（`fixtures/gfm_postel_markers.json` 的
    # `at_before_marker_would_be_wrong` 就是同一串字节的实测响应），等于替用户 ping 了一个
    # 真人。序列化器的自校验会让它直接拒绝（ValueError），目标测试因此变红——红的成因是
    # 「这条约束被拆」，不是注入把代码改坏了。
    (
        "postel_studio/markers/serializer.py",
        "            output.append(part.visible_name + mention_marker(part.bot_id))",
        '            output.append("@" + part.visible_name + mention_marker(part.bot_id))',
        _target_test("test_serializer_matches_the_documented_bytes", file="test_u03_mentions"),
        "U03 #1：提及的可见名字前被加回 `@`（GitHub 上会 ping 一个真人，D1 被拆）",
    ),
    # ---- U03 #2：marker 必须**真的在正文里**（spec §2 D1/D6；任务书要求 2）----
    # 注入只写可见名字、不写 marker：人眼看上去正文完全正常（`请 Reviewer 看一下`），
    # 但 `markers.parse` 再也认不出这是一个提及——提及的身份（bot_id）在传输里丢了。
    # 目标测试就是那条「写死的字节 → 真帧 → state.db → parse 还原」的 round-trip：
    # 它同时断言 `serialize` 对同一文档产出的字节等于那条写死的串，所以这里变红。
    (
        "postel_studio/markers/serializer.py",
        "            output.append(part.visible_name + mention_marker(part.bot_id))",
        "            output.append(part.visible_name)  # U03 注入：marker 被吞掉",
        _target_test(
            "test_a_mention_round_trips_through_the_real_kernel_frame", file="test_u03_mentions"
        ),
        "U03 #2：marker 不再写进正文（提及的身份在 round-trip 里丢失）",
    ),
    # ---- U01c #1：左栏状态点必须是**真实 run/turn 状态**，不能从 Bot 名字推（Q22）----
    # 原型自己就犯过这个错（`selectRailBot` 按 `data-switch` 名字给状态）。把会话状态分支
    # 换成名字分支，`test_rail_status_dot_comes_from_frame_state` 必须红：它会同时丢掉
    # "读的是 session 状态"这条断言，并撞上"函数体里不许出现 .name"这条。
    (
        "postel_studio/web/assets.py",
        '    if (railSessionState[botId] === "active") { return RAIL_RUN_TEXT.running; }\n',
        "    // U01c 注入：状态点改成按名字推（原型自己的 bug）\n"
        '    var _injectedName = (botById(botId) || {}).name || "";\n'
        '    if (_injectedName === "builder") { return RAIL_RUN_TEXT.running; }\n',
        _target_test("test_rail_status_dot_comes_from_frame_state", file="test_u01c_rail"),
        "U01c #1：状态点按 Bot 名字推（Q22 明令禁止；原型自己犯过的错）",
    ),
    # ---- U01c #2：`--font` / `--cjk` / `--mono` 必须真的定义（U00b F4 / T06）----
    # 删掉 `--font` 的定义：`--cjk` 里那个 `var(--font)` 就回退到继承值，页面字体族悄悄变掉，
    # 而肉眼与字符串 grep 都不一定看得出来。目标测试断言的是定义本身。
    (
        "postel_studio/web/assets.py",
        '    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans",'
        " Helvetica, Arial,\n"
        "      sans-serif;\n",
        "    /* U01c 注入：--font 定义被删（--cjk 的 var(--font) 静默回退） */\n",
        _target_test("test_page_defines_the_type_scale_tokens", file="test_u01c_rail"),
        "U01c #2：`--font` 未定义（T06：页面静默退回另一套字体族）",
    ),
    # ---- D06：协议一致性套件自己的四条反向验证 ----
    # 每一条都只该弄红 D06 的那**一个**检查（目标节点写在第四列）。这正是 D06 声称的
    # "套件能失败"：不是"有测试"，而是"把这处改坏，这条测试就红"。
    (
        "postel_studio/api/gateway.py",
        '    if method == "bot.get":\n        return providers.bot_get(params)',
        '    if method == "bot.get.v2":\n        return providers.bot_get(params)',
        _target_test("test_every_routed_method_is_documented", file="test_protocol_conformance"),
        "D06 #1：路由表里把 bot.get 改名 → 出现 07 方法表外的路由方法",
    ),
    (
        "postel_studio/domain/protocol.py",
        "PAGE_SIZE_MAX: Final = 100",
        "PAGE_SIZE_MAX: Final = 200",
        _target_test(
            "test_caps_are_enforced_at_the_contract_limits", file="test_protocol_conformance"
        ),
        "D06 #2：page 上限放宽到 200（契约写的是 ≤ 100，越界必须报错不夹紧）",
    ),
    (
        "postel_studio/api/runs.py",
        '        self._publish("run.updated", payload)',
        '        self._publish("run.finished", payload)',
        _target_test(
            "test_no_publish_call_site_uses_an_unregistered_topic", file="test_protocol_conformance"
        ),
        "D06 #3：发布一个不在 KNOWN_TOPICS 里的 topic（订阅白名单外的名字没人收得到）",
    ),
    (
        "postel_studio/api/worktree_rpc.py",
        "            raise _fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)",
        '            raise _fail("BOT_ID_INVALID", MSG_BOT_ID_INVALID)  # D06 注入：表外的码',
        _target_test(
            "test_observed_error_codes_are_all_registered", file="test_protocol_conformance"
        ),
        "D06 #4：发出一个 07 §1.3 表外的错误码（客户端拿到一个没有文案的码）",
    ),
    # ---- D07：三个读帧的约束，各一条注入 ----
    (
        "postel_studio/repo_service.py",
        "        text, binary = _decoded_text(data, truncated=truncated)",
        '        text, binary = "", False  # D07 注入：二进制不再被识别',
        _target_test(
            "test_repo_file_reports_binary_content_explicitly", file="test_rpc_read_frames"
        ),
        "D07 #1：`repo.file` 不再按内容识别二进制（NUL 字节的 blob 被当文本解码成乱码）",
    ),
    (
        "postel_studio/repo_service.py",
        "        window_truncated=count > len(commits),",
        "        window_truncated=False,  # D07 注入：有界遍历假装覆盖了全部历史",
        _target_test(
            "test_repo_stats_reports_the_window_and_last_touch", file="test_rpc_read_frames"
        ),
        "D07 #2：`repo.stats` 窗口被截断仍报 `window.truncated:false`（缺失路径被当成没改过）",
    ),
    (
        "postel_studio/api/audit_rpc.py",
        "                for ordinal, row in _rows(lines):",
        "                for _index, (ordinal, row) in enumerate(_rows(lines)):\n"
        "                    ordinal = _index + 1  # D07 注入：seq 改成过滤后的下标",
        _target_test("test_audit_list_pages_by_sequence", file="test_rpc_read_frames"),
        "D07 #3：`audit.list` 的 `seq` 改成过滤后的下标（坏行之后的行号整体前移，游标失效）",
    ),
    # ---- C11：两处「已报未修」的收敛，各一条注入 ----
    (
        "postel_studio/api/audit_rpc.py",
        "                    if len(page) >= limit:\n                        break",
        "                    pass  # C11 注入：不提前停止，回到「整文件扫描再过滤」",
        _target_test("test_audit_list_on_a_large_log_does_not_regress", file="test_perf_budgets"),
        "C11 #1：`audit.list` 读完整个文件才停（Q03-U1 的 442 ms 回归重新出现）",
    ),
    (
        "postel_studio/api/repo_rpc.py",
        "        self._require(params)",
        "        pass  # C11 注入：未知仓库 id 不再回 REPO_NOT_BOUND",
        _target_test(
            "test_documented_invalid_cases_return_their_registered_code",
            file="test_protocol_conformance",
        ),
        "C11 #4：`repo.unbind` 对未知 id 回 ok（D06 F5 的不一致约定回来了）",
    ),
    (
        "postel_studio/api/runs.py",
        '"createdAt": persisted.created_at,',
        '"createdAt": run.created_at,  # C11 注入：直播帧回到 run 行的时钟',
        _target_test(
            "test_thread_events_replay_matches_the_live_subscriber",
            file="test_protocol_conformance",
        ),
        "C11 #5：`run.started` 直播帧用 run 行的时钟（重放与直播差 ~1 ms，D06 F4 回来）",
    ),
    # ---- Q05：版本号只有两个事实源；页面/CLI 都是"槽位" ----
    (
        "postel_studio/web/assets.py",
        '<div class="st-nav-foot" id="st-nav-foot">Postel Studio · %%VERSION%%</div>',
        '<div class="st-nav-foot" id="st-nav-foot">Postel Studio · 0.2.0</div>',
        _target_test(
            "test_the_page_carries_the_runtime_version_and_no_literal", file="test_q05_version"
        ),
        "Q05 #1：页脚退回写死的 0.2.0（下一次 bump 后页面就在撒谎）",
    ),
    (
        "postel_studio/__init__.py",
        _RUNTIME_VERSION_LITERAL,
        '__version__ = "9.9.9"',
        _target_test("test_pyproject_and_runtime_agree", file="test_q05_version"),
        "Q05 #2：只改运行时版本号（bump 半落地：wheel 名与 `--version` 分家）",
    ),
    (
        "postel_studio/__init__.py",
        "        version=__version__,",
        '        version="0.0.0",',
        _target_test("test_cli_reports_the_version_in_both_forms", file="test_q05_version"),
        "Q05 #3：`--version` 打印一个和事实源不一样的号（探针说谎）",
    ),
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
        "postel_studio/web/assets.py",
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
        "postel_studio/web/assets.py",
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
        "postel_studio/web/assets.py",
        '    if (mode === "delta") { params.roundNo = u05.round; }',
        '    if (mode === "delta") { /* injected: 不再要求轮次 */ }',
        _target_test(
            "test_the_delta_view_requests_a_round_and_the_full_view_does_not",
            file="test_u05_submission_page",
        ),
        "delta 视图不再带 roundNo（全量与增量变成同一份补丁，Q7 开关作废）",
    ),
    (
        "postel_studio/web/assets.py",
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
        "postel_studio/web/assets.py",
        '    request("remote.issue.list", params, function (err, data) {',
        "    (function (err, data) { data = { issues: [], nextCursor: null };",
        _target_test(
            "test_issues_page_reads_the_server_frame_and_the_five_states_are_distinct",
            file="test_u10_closing_sweep",
        ),
        "U10 #1 / Issues 不读服务端（remote.issue.list 换成本地空页：U04-S24/S25 作废）",
    ),
    (
        "postel_studio/web/assets.py",
        '    request("task.list", params, function (err, data) {',
        "    (function (err, data) { data = { tasks: [], nextCursor: null };",
        _target_test(
            "test_actions_page_renders_real_task_runs_with_the_prompt_as_the_title",
            file="test_u10_closing_sweep",
        ),
        "U10 #2 / Actions 不读服务端（task.list 换成本地空页：U04-S35 的「真 run」作废）",
    ),
    (
        "postel_studio/web/assets.py",
        '      window.localStorage.setItem(RAIL_COLLAPSE_KEY, collapsed === true ? "1" : "0");',
        "      void 0;  // 注入：收起只改本次 DOM，不落盘",
        _target_test(
            "test_rail_collapse_has_the_prototype_token_a_toggle_and_persisted_state",
            file="test_u10_closing_sweep",
        ),
        "U10 #3 / 左栏收起不持久化（刷新后展开：U01a-S23 的「persist」作废）",
    ),
    (
        "postel_studio/web/assets.py",
        "        if (href) {\n          link.href = href;",
        "        if (true) {\n          link.href = origin;",
        _target_test(
            "test_g2_a_hostile_origin_url_never_reaches_the_href_sink",
            file="test_q02_security_review",
        ),
        "U10 #4 / Q02 G2 复发：originUrl 直接进 href（javascript: 可执行）",
    ),
    (
        "postel_studio/web/assets.py",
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
        "postel_studio/web/assets.py",
        "<title>Postel Studio · 连接状态</title>",
        "<title>Postel Studio · 连接状态 build · chore(release): 0.1.2</title>",
        _target_test("test_static_gate_is_green_on_the_tree", file="test_u09_parity_gate"),
        "U09 #1 / 原型的 Actions 样例行进了被服务字节（U09-S10 作废）",
    ),
    (
        "postel_studio/web/assets.py",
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
        "postel_studio/web/assets.py",
        '    if (pvKey) { pvKey.value = ""; }\n    if (pvKeyHint) {',
        '    if (pvKey) { pvKey.value = (provider && provider.apiKey) || ""; }'
        "\n    if (pvKeyHint) {",
        _target_test("test_page_never_reads_api_key_out_of_a_frame", file="test_u11_model_panel"),
        "U11 #1 / 编辑弹窗把密钥回读到页面上（U11-S07 作废）",
    ),
    (
        "postel_studio/web/assets.py",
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
        "postel_studio/web/assets.py",
        "    mpWrite({ defaultProvider: String(providerId), defaultModel: String(modelId) });",
        "    /* 注入：选择不再落盘 */\n    mpClose(true);",
        _target_test(
            "test_selecting_a_model_writes_the_two_settings_keys_and_never_a_third_store",
            file="test_u12_model_picker",
        ),
        "U12 #1 / 选择不落盘（点完标签变了，下一跑仍是旧模型）",
    ),
    (
        "postel_studio/web/assets.py",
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
