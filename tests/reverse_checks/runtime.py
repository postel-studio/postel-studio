"""Reverse injections — native runtime (A01, A02, R01–R08, S15, S17).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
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
    # ---- S15：显式重跑与 interrupted 终态封死（09 §2.1 的注册反向验证）----
    # test_recovery.py 从**实际加载的** assets 模块读源码，所以这里改副本确实能改到断言目标。
    (
        "postel_studio/web/assets/motion.py",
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
        "postel_studio/web/assets/motion.py",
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
)
