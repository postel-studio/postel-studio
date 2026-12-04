"""Reverse injections — repo domain (S3/S4/S5/S7/S20, V01–V06).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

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
    # ---- D6：错误码 ----
    (
        "postel_studio/api/repository.py",
        "            # D5：git 不存在**不崩内核**，回 503 类码；S19 的 doctor 负责告诉用户怎么装\n"
        "            raise _fail(ADAPTER_UNAVAILABLE, MSG_ADAPTER_UNAVAILABLE) from None",
        "            raise _fail(frames.INTERNAL, MSG_GIT_TIMEOUT) from None",
        _target_test("test_missing_git_is_adapter_unavailable"),
        "ADAPTER_UNAVAILABLE 翻成 INTERNAL",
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
        "postel_studio/web/assets/motion.py",
        "      row.textContent = lines[i];     // 不可信文本：只进 textContent\n",
        "      row.innerHTML = lines[i];\n",
        _target_test("test_page_never_uses_inner_html", file="test_diff"),
        "D12 #5：diff 行渲染 textContent 改成 innerHTML（不可信文本进 HTML）",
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
)
