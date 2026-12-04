"""Reverse injections — dispatch, candidates, review, leases (S10, S11, S13, C03, C04).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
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
        "postel_studio/web/assets/shell.py",
        '        <button id="candidate-reject" type="button">拒绝并说明</button>',
        '        <button id="candidate-merge" type="button">合并</button>',
        _target_test("test_no_merge_button_anywhere", file="test_review"),
        "S13 #3：页面出现「合并」按钮（L4 永不开放给 Bot）",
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
)
