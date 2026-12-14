# 05 · 改动影响矩阵

> 上游：[README.md](README.md) · 相关：[06-pitfalls](06-pitfalls.md)

**用途**：改 X 之前，一眼看到还要连带检查什么。**这张表比代码本身更容易过时，请随改随更。**

---

## 改这里 → 波及这些

| 我改的 | 必须连带检查 | 会因为不检查而坏掉的东西 |
|---|---|---|
| `frames.py` 的 `MAX_FRAME_BYTES` | `02b §5`、`05 §3.1`、`test_gateway.py::test_oversized_frame_closes_the_connection` | 协议文档与实现对不上 |
| 帧错误码常量 | `07-api-contract §1.3` 表 | 客户端按码分支会失配 |
| 消息载荷的字段集（`api/protocol_payload.py::MESSAGE_FIELDS`）| `07 §4` 的 `message` 图例、`tests/protocol_cases.py::MESSAGE`（`exact=True`）、`tests/test_rpc_threads_runs.py`、`tests/test_url_redaction.py`、U08 规格 D2 | D06 一致性套件会红（`undocumented field`）；客户端的 `exact` 断言会红；页面读不到 `bodyModel` 时退回纯文本、**没有** chip |
| `remote/github/adapter.py::_find_comment_by_marker`（marker 查重）与 `expected_author` | [Q02 规格](../design/issues/Q02-security-review.md) §5 G1、06 T104、`tests/test_q02_security_review.py::test_g1_a_stranger_cannot_satisfy_our_marker_lookup` + `::test_an_unknown_account_cannot_use_the_marker_lookup`、`tests/test_github_write.py` 的幂等用例（现在都传 `expected_author="octo"`） | 只按前缀认「已经发过」→ 第三方抢先发一条以我们 marker 开头的话就能**抑制**我们的评论、并被他那条**顶替返回**；一旦调用方拿这个 id 写 `remote_comment_refs.trusted=1`，他的正文就成了「我们说的」（冒名，doc 14 §4 的证明链被绕开）；把 `expected_author` 默认成「都能匹配」→ 这条修复等于没做（失败必须收紧到「一个都不匹配」） |
| `markers/view.py` 的模型形状 / 信任语义 | U08 规格 §2 D2/D4、`tests/test_markers_view.py`、`tests/test_u08_marker_payload.py`、`tools/acceptance/u08_markers.mjs`、本文件 T101 | 不可信正文开始画 chip（伪装成 Bot）；墓碑降级成 active（历史被改写）；围栏里的 marker 变成 chip（GitHub 上却是字面量） |
| `thread.events` 的条目键集 / 投影表（`api/protocol_events.py`） | D04b D1、`07 §4.14.3`、`tests/test_d04b_events_tools.py::test_event_entry_shape_is_frozen`、反向注入 D04b #1 | 刷新后卡片重建不出来；或投影里出现**落库 payload 里没有**的字段（合成的 `messageId` 就是这一类） |
| `ToolDoneEvent.output` 与 `frame_output()`（`runtime/events.py` / `domain/protocol.py`） | doc 16 §2（additive-only）、`tests/test_runtime_events.py`、D04b 反向注入 #3 | 帧撞上 1 MiB 包络；或被截断的工具输出看起来是完整的（diff 卡画半个补丁） |
| `worktree.reset` 的事实分类顺序（leased → dirty → clean） | D04b D5、`tests/test_d04b_rpc_groups.py`、反向注入 D04b #4 | 租约被占被报成「有未提交改动」→ 用户去确认丢弃一个正在被 run 写的工作区 |
| `submission.integrate` 的拒绝形状（结果 vs 错误帧） | D04b D9/Q2、`07 §4.14.3`、`test_submission_integrate_refusal_is_a_result_with_blockers` | 拒绝时丢 `blockers`/`nextStep` → worker 不知道该 rebase 还是该找人工（06 T84） |
| `bot.create` 的审批模式来源（继承 `settings.defaultApprovalMode`） | D04b D10、`tests/test_d04b_events_tools.py::test_bot_create_inherits_the_approval_default` | 设置里的默认审批模式只存不用（U07 §7.2 的原缺陷） |
| `SETTINGS_KEYS` / `Settings.to_payload()` | `07 §4.14.3`、`tests/test_rpc_caps_errors.py`、`tests/test_u07_settings.py`（落盘键集断言）、D04b D11；U28 的 `approvalRules` / 只读 `approvalRulesError`（`07 §4.14.9`、`tests/test_u28_approval_rules.py`） | 设置文件多/少一个键 → 面板按旧形状渲染；或 `theme` 变成 `"system"` 缺省而丢掉「没选过」这一态；把 `approvalRulesError` 落盘 / 把坏规则的读路径降级成空列表（U28 D4） |
| `dispatch()` 的方法表 | `07-api-contract §2`、`test_gateway.py::test_unknown_method_*` | 未登记方法 / 反例失效 |
| `TicketRegistry` 的 TTL 或语义 | `05-security §1.1.1`、`test_ticket_is_single_use` | 安全声明与实现不符 |
| `gateway_path()` 的派生方式 | `test_ws_path_survives_restart_and_differs_per_state_root` | 旧页面跨重启失效（D7 的初衷） |
| `create_app()` 的签名 | `api/server.py:_run` 的调用、`test_gateway_inprocess.py` | 启动即崩 |
| `Orchestrator.__init__` 的启动期记账（C03：`release_orphans()` → `mark_interrupted()`） | `tests/test_lease_reclaim.py` 全部、`tests/test_recovery.py` 的重启用例、`storage.paths.owns_state_root()` 的判据（只有**拥有内核锁**的进程才许回收）、[C03 规格](../design/issues/C03-lease-reclaim.md) D1、06 T70 | 顺序换过来 → 库里同时出现「活跃租约 + 终态任务」，下一次派活撞 `leases_active_per_bot`，任务永远 `queued`；去掉锁判定 → 回收掉**另一个活内核**正在用的租约（两个 worker 抢同一个工作区） |
| `TASK_TRANSITIONS`（`domain/models.py`） | `docs/design/06-data-model.md` §3.1 的表、`07-api-contract.md` §4.3 的生命周期图、`TaskStore.transition` 的调用方（`_finish` 把 `None` 当「输了竞态」）、`tests/test_dispatch.py` / `tests/test_recovery.py` 的状态用例 | 少一条边 → 该失败的任务静默停在原状态（C03 §1 的第二半：`queued → failed` 少这一条边，任务永远「排队中」）；多一条边 → 06/07 的文档立刻撒谎（T64） |
| `_insert_lease` 的错误翻译 | `tests/test_dispatch.py::test_lease_conflict_is_visible_and_does_not_wedge_the_bot` | `IntegrityError` 漏成 `INTERNAL` → 用户拿到「内核处理失败，请查看终端」，而真相只是「等它结束」（`BUSY`） |
| `app.py` 的 `health()` 字段 | `07-api-contract §2.1`、`test_health_roundtrip_matches_http_health` | HTTP 与 WS 两处答案不一致 |
| `app.py` 的 `API_VERSION` | `07-api-contract §5`（破坏性才改） | 客户端版本门 |
| `server.py` 启动顺序 ①~⑦ | `test_server_boot.py` 全部 21 个（含 C01 的两条就绪顺序用例）；`S1` issue 的竞态故事；C01 规格 | **残留文件、收场被跳过**；或就绪标记早于 `state.db` 迁移 → 下一任内核读到半套 schema（C01 / T60） |
| `server.py` 的信号处理 | `_BUILDING`/`_STOP` 的逻辑、两个信号用例 | 建设期 SIGTERM 会绕过 `finally` |
| `server.py` 的 `log_config()` | `test_server_cleans_up_connection_after_client_disconnect`（读日志） | 日志静默 → 那条验收测不到 |
| `server.py` 的 `_WsQueryRedactor` | `test_ticket_never_reaches_kernel_logs` | **ticket 进日志，违反 05 §4.1** |
| `paths.py` 的 `state_root()` | `tests/conftest.py` 的隔离、全部集成测试 | **测试开始写真实 `~/.postel`** |
| `paths.py` 的 `atomic_write()` | 全部写路径、0600 权限断言 | 读到半截文件 |
| `paths.py` 的 `acquire_lock()` 语义 | `test_refuses_...`、`test_overwrites_stale...`、`test_garbage...` | 单实例保护失效 / 被坏锁锁死 |
| `server.json` 字段 / **发布时机** | `02b §2.1` 字段表、`01-overview §4`、`/api/where`（**不读它**）、C01 规格、`test_readiness_marker_*` | 客户端发现逻辑；发布时机早于迁移会重开 C01 的崩溃窗口（T60） |
| `assets.py` 的 `HEARTBEAT_INTERVAL_MS` / `RECONNECT_DELAY_MS` | `test_frontend_disconnect_budget_constants` | **「≤3 秒变红」承诺破灭** |
| `assets.py` 的占位符 | `REQUIRED_PARAMS` + `render_index` + `app.index()` | 页面渲染出 `%%XXX%%` 原文 或 断言失败 |
| `assets.py` 的 `setState()` | 三态 DOM、`stale` toggle、按钮显示 | 状态机出现第二个出口 → 只加不删 |
| `assets.py` 的 U02 会话面（`makeSurface` / `openChat` / `onChatEvent` / `stopChatRun` / `resyncChat` / 右栏六页签） | `tools/acceptance/u02_chat.mjs`（真 Chrome + 真 SSE provider + 真内核的 56 条 CHECK）、`tests/test_u02_chat.py`、`tests/test_reverse_checks.py` 的 U02 #1/#2、`docs/design/22-ui-parity-checklist.md` §7 的 40 行 | 流式退回整块重渲染（丢节点 / 动画重播）；停止变成"点了就写已停止"（与 `run.updated` 打架）；重连补齐重复插入（同一消息出现两次）；群聊/仓库线程不点名 Bot（`thread.send` 回 `INVALID_PARAMS`）；状态文案退回按名字猜（Q22 违例） |
| `api/native_runs.py`（`NativeRunFactory`）或 `api/app.py` 里注入它的那一行 | `tests/test_u02_chat.py::test_u02_shipped_app_streams_text_and_a_tool_card`（shipped app 真的流）、`…::test_u02_native_run_factory_fails_honestly_without_a_provider`、`tools/acceptance/u02_chat.mjs` | shipped 内核的每一次 `thread.send` 又退回 `failed` + `ADAPTER_UNAVAILABLE`（D04 的 U-D04-2 复现），整个聊天面没有数据源；或者反过来给没有 provider 的 run 编造空回答 |
| `run_factory` 的**第二个**记录器（例如把 R06 `SQLiteRunStore` 也接进来） | D04 的 U-D04-1（`api/protocol_store.py` 的吸收）、`tests/test_rpc_threads_runs.py` 的事件序、`_next_message_seq` | 同一 run 两个记录器：每个事件写两行、`seq` 分配两次、`thread.messages` 出现重复或跳号 |
| `assets.py` 的 U01b 面（拖拽落点 / `bot.update` / 四个弹窗 / 右栏 `side-hidden` / toast） | `tools/acceptance/u01b_shell.mjs`（真鼠标拖拽 + 实测宽度）、`tests/test_u01b_shell.py`、`tests/test_reverse_checks.py` 的 U01b #1/#2、`docs/design/22-ui-parity-checklist.md` §6 的 37 行 | 拖拽退化成只改 DOM（刷新回旧分组）；右栏收起不再撑宽对话列（D21/D29 的验收修正）；弹窗失去居中/退出动画；`导入智能体` 退回占位 toast（D29 禁止） |
| `__init__.py` 的子命令 | `test_smoke.py`、`README.md` 用法段 | 用户文档与 CLI 不符 |
| 版本号 | `pyproject.toml:version` **和** `__init__.py:__version__`、`uv.lock` 的 `[[package]] postel-studio`、`README(.zh).md` 的状态行与启动 banner、`docs/codemap/01-overview.md` 的 `server.json` 样例、`tests/test_q05_version.py` 的槽位表 | 发版时两处不一致，或页面/文档还在说上一个版本（`tests/test_q05_version.py` 机械对账；Q05） |
| 新增依赖 | `pyproject.toml` + `uv.lock` + **CI 的 `uv sync --frozen`** | CI 装不上 |
| `runtime/{store,transcript,compaction,session}.py` / `storage/run_store.py`（R06） | [R06 规格](../design/issues/R06-sessions.md) 的 D1–D14、`tests/test_runtime_run_store.py` / `test_runtime_sessions.py` / `test_runtime_transcript.py` / `test_runtime_compaction.py`、`tests/test_runtime_purity.py`、`scripts/gate-layers.py` 的 `_RUNTIME_STORE_FORBIDDEN` | 把 IO 漏进纯模块 / 给 v8 表加列 / JSONL 行格式漂移 → 「重载 == 存储」与「重启续跑」静默失真 |
| `api/errors.message_safe` 的两道脱敏（C08） | 06 T86、[errors 模块页](03-modules/errors.md) 的「两道脱敏不是可以互换的」、`tests/test_url_redaction.py` 的三条 C08 用例、反向注入 `C08 #1`、`security.redact.redact_url` 的契约（C05 全表） | 把 `redact_url` 那一步删掉 → 帧 message 里的 `access_token=…` 值重新裸奔（**今天就会**，不是假设）；反过来只跑 `redact_url` 而删掉路径规则 → 帧里开始出现 `/home/<user>/…` 与堆栈（05 §4.2 红线）；在 `frames.encode_error` 之外另做一份 → 两个出口再次漂移 |
| `remote/github/transport.py` 的 `TransportError` 翻译（C08 D4） | 它自己的 docstring 承诺、`tests/test_url_redaction.py::test_transport_malformed_url_never_echoes_the_userinfo`、`tests/test_github_transport.py`、adapter 的 `except TransportError` 重试/映射、[github 模块页](03-modules/github.md) | `urllib.request.Request(...)` 移回 `try` 外 → 畸形 URL 以裸 `ValueError` 逃出（调用方只捕 `TransportError`）；不回捕 `http.client.HTTPException` → `InvalidURL` 直接逃出，而它的消息带着 authority（userinfo 就在那里） |
| `security/redact.py` 的 `redact_url` / `strip_url_userinfo`（C05） | 06 T83、05 安全红线 5b/12、`tests/test_url_redaction.py` 全表、反向注入 C05 #1/#2、`remote/github/git_credentials.http_scope`（它也走这条规则）、`logging.redact`（最后一步） | 任何一个出口退回 `redact` → userinfo 密码重新出现在日志/帧/错误/manifest（C05 之前五个出口实测泄漏）；把实现复制第二份 → 两份迟早漂移，`test_the_userinfo_strip_is_implemented_exactly_once` 会红；在**落库**处擦 → 绑定变有损且 `RepoService.update()` 把它写回 |
| `checkpoint` 的新旧判定（`_is_newer`） | `tests/test_runtime_sessions.py::test_restart_resumes_from_the_last_checkpoint`、`tests/test_runtime_run_store.py` 的 checkpoint 材料化用例、06 T62 | 用墙钟比较会让重启后的锚点倒退，续跑把新消息全排除 |
| `docs/design/22-ui-parity-checklist.md` 的行表 / §1 汇总 / §2.1 清单 / §2.3 动效表 / §3 死代码表 | `tools/acceptance/u00_coverage.mjs`（八项覆盖率检查 + `--selftest`）、[U00b 规格](../design/issues/U00b-checklist-coverage.md) §5 | 清单漂成「不能失败的门禁」：行数/状态与 §1 对不上、新原型 surface 没有行、新动效声明没人认领、`P:` 引用漂到空行、死代码没裁决——这些都不会让 ruff/pytest 变红，只会让 D29 的验收说假话 |
| `scripts/gate-codemap.sh` 的判定范围 | 它自己的 `tests/test_gate_codemap.py`、CONTRIBUTING 门禁表 | 门禁悄悄放行（见 06 §门禁） |
| `scripts/gate-docs.py` 的判定范围（链接/行内 `file.py:NNN`/表格符号↔行/模块页符号表/页面 id） | 它自己的 `tests/test_gate_docs.py`、CONTRIBUTING 门禁表、本页门禁表 | 文档里的行号悄悄漂到空行 / 标点行 / 别的符号上，代码地图变成假地图（#35） |
| `scripts/check-spec-first.py` 认的 slice 前缀（`S` + wave-1 的 `R/G/D/V/A/U/Q` + wave-2 的 chore `C`，大小写不敏感）与一**切片后缀**（`D04a` → `[0-9]+[a-z0-9]*`；`U04s44` / `U10` 都是真实写法，U04-S44 实测被旧正则误报） | 它自己的 `tests/test_spec_first.py`、[09 §1.1](../design/09-slice-dod.md)、各切片规格文件命名 | 新前缀/后缀的分支「规格明明在第一个 commit」却被判违规（R01、D04a 各实测一次；chore 的 `C` 更糟：C01–C05 **每个** chore 分支都中）；或放宽时把「第一个 commit 不是规格」一起放行（每条前缀都配了「规格后补仍必须红」的用例） |
| `gitops/repo.py:run_git()` | `GIT_TERMINAL_PROMPT=0` / 超时 / `shell=False`、`test_bind.py::test_bind_uses_git_in_a_way_that_cannot_prompt` | **05 §3.3 违规 / 网关被 git 挂住** |
| `remote/local.py` 的子命令白名单 / 子进程环境 / ref-path 校验 | G06 D5/D6/D13；`tests/test_local_adapter.py`（白名单精确相等、PATH shim 审计、环境不变量）+ `tests/test_bind.py::test_git_subprocess_shell_is_disabled`（已把该文件纳入 AST 断言）+ 反向注入 G06 #1~#5 | **离线适配器能碰网络 / 写仓库**，或 `main~1` / `./README.md` 这类入参静默变成数据；`GIT_TERMINAL_PROMPT` 漂掉会让内核在 git 上挂住 |
| `gitops/repo.py` 的 `root` 参数 | 变成可选 = 放弃 D4 的允许根 | 子进程会跑在 cwd 上 |
| `gitops/repo.py:run_git` 的 `decode_errors` 缺省值 | 06 U15、S5 D3.2；`tests/test_diff.py` 的 D10 第 19/20 行 | 非 UTF-8 refname 又回 `INTERNAL`（U15 复发），或 mangled 名字被回传 git |
| `api/bots.py` 的 `create` **判序**（repoId → 名字 → 权限 → agentKind → 重名 → 写盘） | S8 D6 + `test_create_rejects_illegal_names_and_writes_nothing`、`test_list_on_a_repo_with_no_bots_writes_nothing` | 被拒绝的请求开始留下行或目录（"什么都没创建"变成假话） |
| `Permission` 的四个成员 / `UNASSIGNABLE_PERMISSIONS` | S8 D2、`test_permission_parse_table`、`test_create_rejects_l3_and_l4`、反向注入 S8 #1 | 页面出现第五个选项，或 `L3` 被悄悄接受（**产品红线**：05 §2.3） |
| `BOT_PERMISSION_DEFAULT` | 05 §2.2、`test_create_defaults_to_l1`、反向注入 S8 #3、页面下拉的 `selected` | 新建 Bot 的默认级别变了却不报错 |
| `bot.list` 的**纯读**性质 | S8 D7 / U17、`test_list_on_a_repo_with_no_bots_writes_nothing`、反向注入 S8 #4 | 一个 GET 又开始写库（并行客户端撞 `UNIQUE`、`doctor` 误判） |
| `ALREADY_EXISTS` | 07 §1.3 表 + `botCreateErrorText` + `test_create_duplicate_name_is_already_exists` | 撞名被报成「名字不合法」——页面撒谎 |
| 页面两个权限下拉的选项 | S8 D8、`test_page_permission_select_lists_exactly_four_levels`、`tools/acceptance/s8_create_bot.mjs` | 出现 `L3`/`L4`（哪怕灰掉），或默认值不再是 L1 |
| `bot-create-form` 的 Escape 绑定位置 | 06 T41、`test_page_js_wires_the_form_without_inner_html` | 绑回 `<form>` 就会被 `disabled` 抢走焦点，Esc 静默失效 |
| `gitops/worktrees.py` 的**写面清单**（`add` / `remove` / `prune`） | S7 D5 的允许清单、`api/worktrees.py` 的三个方法、`tests/test_worktree.py` 全部用例 | **内核开始删/改用户仓库里的东西**——S7 之前它是只读的 |
| `remove_worktree` 加 `--force` | S7 D5 的红线；反向注入 S7 #3、`test_release_dirty_worktree_is_conflict_and_keeps_files` | 未提交的工作被静默删掉 |
| `add_worktree` 的两个形态（`-b` vs 检出已有分支） | 06 T40（传 sha 会变成游离 HEAD）；`test_acquire_after_release_keeps_the_workspace_branch_tip` | 分支上的提交"看不见"，`worktree list` 的 `branch` 也消失 |
| `worktree` 载荷的七个字段 | 07 §2.8 / §4.9、`api/worktrees.py:_payload`、页面 `#workspace-*` | 客户端字段错位；`list` 的条目**不该有** `reused` |
| `worktree.acquire` 走的是哪条路径（V07：V02 的 provider，不再是 S7 的 git-only） | V07 spec §2 D1–D6、`worktree_service.py`、`api/worktree_rpc.py` 的 `_acquire_main`、`tests/test_v07_worktree_wiring.py`（真内核 + 真 WS + 真 git）；D06 的 `NO_PRODUCER` 必须**不**再列出 `WORKTREE_BUSY` / `WORKTREE_DIRTY` | 又会回到「服务全绿、用户路径死掉」：`get` 永远 `absent`、`reset` 永远空操作、`submission.create` 永远 `WORKTREE_CONFLICT`（D06 §6 F2） |
| 行的 `branch` 与工作流分支的一致性（V07 D2/D6） | doc 19 §1/§2、V03 的 `acquire_request`、V02 的 `rebranch` + `storage.worktree_store.retarget`、`submission_service._checkout_of` | 两个分支方案重新分叉：提交 squash 到一条 V03 从没记过的 ref，评审看的又是另一条 |
| `worktree.release` 的租约分支（V07 D3） | doc 19 §1 的 release 语义、07 §2.8/§4.14.3、`test_v07_busy_lease_blocks_acquire_and_reset` | 让 `release` 也拒绝被租约持有的行 → **唯一的解锁动作被自己的锁挡住**（死结）；或者反过来在租用时直接删目录 → 删掉正在被 run 写的东西 |
| `WORKTREE_CONFLICT` 的触发条件 | 07 §1.3 的码表 + `ERROR_TEXT` + `tests/test_worktree.py` | 把"正常用户处境"报成 `INTERNAL`（S4 D5 的同一课） |
| `storage/paths.worktree_dir` 的白名单 / 越界断言 | S7 D2；反向注入 S7 #1 | 用户可控的 bot 名进了路径（`..` 恰好 resolve 回根） |
| `gitops/worktree_provider.py` 的 `reset --hard` | V02 D7、doc 19 §1（explicit reset）、doc 11 D11（只在 Bot 自己 checkout）；`tests/test_worktree_provider.py::test_reset_*`、反向注入见下 | **未提交的工作被静默丢弃**——没有 confirm / 没有先 WIP checkpoint / lease 未释放时会变成数据丢失 |
| `_checkout_state()`（dirty 判定） | V02 D5；反向注入 V02 #1、`test_release_keeps_dirty_checkout_and_records_dirty_state` | 脏工作区被报告成 clean（用户以为改动没了，或 release 把状态写错） |
| `_layout_under()` 的包含/解析断言 | V02 D2；反向注入 V02 #2、`test_outside_state_root_paths_are_refused` | symlink 的 `<root>/<repo>` 把 checkout 建到状态根之外（路径红线，05 §3.2） |
| `domain/workstreams.workstream_branch()`（分支名） | doc 19 §2、V03 spec D2、`gitops/worktrees.py` 的 `BRANCH_PREFIX` 副本、V02 的 `_BRANCH_RE`、`tests/test_workstreams.py::test_branch_format_matches_the_documented_policy` | 分支名与 checkout 目录的 token 不再一致 → 同一个 Bot 的「分支」与「工作区」指向两个身份；或拼出 git 拒绝的 ref |
| `WorkstreamStore.insert()` 的 `BEGIN IMMEDIATE` 预检查 | V03 spec D6/Q2、反向注入 V03 #1、`test_store_refuses_a_second_active_workstream`、`test_database_alone_does_not_block_two_active_workstreams`（它记录 **DB 不拦**） | 一个 Bot 在同一仓库持有两条活跃 workstream（两条分支、两套提交），而 v10 的索引拦不住 |
| `WorkstreamService.abandon()` 的「零 git 写」 | doc 19 §2（abandoned 保留分支）、反向注入 V03 #2、`test_abandon_keeps_the_branch_and_the_commits` | 删分支 = 提交变成不可达（`git gc` 后真的没了）；这正是 abandon 与「清理」的边界 |
| `freshness()` 的 `main_moved` / `main_advanced` 定义 | V03 spec D5 的真值表 + Q1、`_is_ancestor`（只看退出码）、V05 的 ff-only 前置条件（doc 19 §5） | 把「主分支前进了」报成「主分支被改写」（或反过来）→ V05 要么拒掉本来能 ff 的集成，要么接受一个 base 已不在 main 上的提交 |
| `allocate()` 的 base 来源（记录的默认分支，不是 HEAD） | V03 spec D3、`test_allocate_uses_the_default_branch_when_head_is_detached`、`test_allocate_requires_a_recorded_default_branch`、`test_allocate_rejects_an_empty_repo` | 游离 HEAD 时把 base 记成别的提交；空仓库编一个 sha → V05 的 ff-only 永远无法证明 |
| `gitops/worktrees.squash_branch()` 的 `commit-tree` + CAS `update-ref` | V04 spec D3/§9、`tests/test_submissions.py::test_submit_squashes_wip_into_one_commit_on_the_base` / `test_full_review_trace`；`update-ref` 必须带 **old 值** | 没有 CAS → 压的过程中别人的提交被静默覆盖（ref 被强行指到旧树）；用 `reset --soft`/`rebase -i` 替掉它 → 动了工作区/索引，Bot 的未提交改动有丢失面 |
| `gitops/branch_advance.advance_branch()` 的 CAS 旧值 + `integration_service._unwind()` | doc 19 §5、V05 spec D3/§8 #2#3、`tests/test_integration.py::test_concurrent_integration_loses_the_compare_and_swap` / `test_store_failure_after_the_ref_update_rolls_main_back` | 去掉旧值 → 输家覆盖赢家的提交（`main` 被强行改写）；去掉回滚 → 写后失败留下半更新的 `main`（提交没 merged 但 main 动了） |
| `domain/integration._protected_gate()` 与「最终 diff」的口径 | doc 19 §4/§5、U05-S17、V05 spec D2、反向注入 **V05 #1**、`test_protected_path_refuses_with_the_matched_paths` / `test_protected_path_via_rename_is_caught` | 短路它 → 受保护路径随 ff-only 进 `main`（CI 配置/`LICENSE`/`.env*`/私钥）；换成「只看提交的 base..head」→ rebase 之后把 main 自己的受保护改动算到提交头上 |
| `integration_store.commit_integration()` 的**一个事务** | doc 19 §5、V05 spec D3/§8、`test_store_refuses_a_state_move_it_cannot_justify` | 拆成两个事务 → 「提交 merged、workstream 还 active」（V03 拒绝 abandon `merged`，所以永久不一致） |
| `submission_store.try_open_round()` 的轮次上限（`ROUND_CAP`） | doc 19 §3、V04 spec D4/§8 #2、反向注入 **V04 #2**、`test_round_cap_rejects_after_ten_rounds`、`test_database_alone_does_not_cap_rounds`（它记录 **DB 不拦** round 11） | 评审循环永不终止：同一提交无限开轮，人的评审被 Bot 的重提淹没 |
| `submission_store.insert()` 的活跃提交预检查 **与** `submissions_active_per_workstream` | V04 spec D3/§8 #1（组合注入）、`test_store_refuses_a_second_active_submission`、`test_database_refuses_a_second_active_submission` | 一个 workstream 出现两条活跃提交 → 两轮评审抢同一分支，U05 的「当前提交」变成随机 |
| `evaluate_review_policy()` 的四条 gate 与降级规则 | doc 19 §4、V04 spec D5/Q4、`test_policy_reports_each_gate` / `test_policy_downgrades_auto_to_assisted`、U05-S17（每种模式都拦受保护路径） | 受保护路径/高权限 worker 被自动接受 → 自动合并进 main 的东西没人看过；或反过来把能自动走的降成人工（流程失效） |
| `protected_path_matches()` 的 glob 语义 | doc 19 §4 的默认列表、V04 spec B44、`test_protected_path_matcher` | 少匹配一条（`.env*`、`**/*.pem`）→ 密钥/CI 配置绕过人工；多匹配 → 正常提交被迫人工 |
| `diff(round_no=N)` 的两点 `prev..head`（`three_dot=False`） | V04 spec D7 与被推翻的方案 #3、`test_changes_requested_opens_the_next_round` | 每轮增量变成全量：评审人每轮重看一遍已经看过的代码（U05 的「相对上次评审的增量」名不副实） |
| 每轮 head 记录在 `audit_log`（`review.round_started:<round_id>`） | V04 spec D6/Q3、`test_round_delta_is_unavailable_without_a_ledger_row` | 台账行缺失时 `diff()` 必须回 `available=False`；换成"按提交链推"→ rebase 后推错轮次的 head |
| `storage/submission_store` 与 `db.ReviewStore` 共用 `domain/state.py` 的闭集 | D04a D6、18 §3.2 amendment、`test_review_vocabulary_parity_with_review_store` | 两个写入口对「合法决策值」给出不同答案 → D04 的 `review.decide` 与 V04 的 `decide` 对同一个请求一真一假 |
| 一个 Bot 一条活跃租约（`worktrees_active_lease_per_bot`） | D02 D4、doc 19 §1；`tests/test_worktree_provider.py::test_one_active_lease_per_bot_across_repositories` / `test_store_claim_on_a_leased_bot_is_refused` | 两个 run 同时写同一个 Bot 的工作区（第二个 acquire 必须 `WORKTREE_BUSY`） |
| provider 的错误码投影（`BUSY` / `WORKTREE_CONFLICT` / `INVALID_PARAMS` / …） | 07 §1.3 已登记集合；V02 D9/Q2：doc-19 的冻结名 `WORKTREE_BUSY` / `WORKTREE_DIRTY` / `WORKTREE_LIMIT` 由 D04b 登记 + `ERROR_TEXT`；`tests/test_states.py::test_no_undocumented_code_is_used` 机械拦未登记码 | 帧里出现 07 表外的码；或把「租约被占」「脏重置未确认」报成 `INTERNAL`（正常用户处境被当故障） |
| `gitops/repo.py:list_branches` 的 `--format` / 解析 | 06 T33（`%(HEAD)` 空格 + 整段 strip）、S4 D1/D2/D3；`tests/test_branches.py` 全部解析用例 | 当前分支标记判反 / 最后一条记录解析失败 / remote-tracking 混进列表 |
| `api/repository.py:branches` 的错误码或文案 | 07 §1.3（**不许新造码**）、S4 D5；`test_branches.py` 的错误码用例 | 空仓库被报成错误 / 删仓库被报成 INTERNAL / 错误文案回显用户路径 |
| `assets.py` 的 `#diff[data-state]` 状态机 / 行分类顺序 / `#diff-patch` 渲染 | S5 D9（DOM 契约）、`node tools/acceptance/s5_diff.mjs`、`test_diff.py` 的页面契约用例 | `+++` 变绿、截断静默丢、断连留旧 diff、XSS（文件名进 innerHTML） |
| `assets.py` 的 `selectBranch` / `submitDiff` / `diffRequestToken` | S5 D9：点分支填两个输入框、默认分支不发请求、过期回包丢弃 | 点默认分支也发请求 / 快速切换时旧对比覆盖新对比 |
| `assets.py` 的 `ERROR_TEXT`（S5 补 `BAD_REF` / `NOT_SUPPORTED`） | 07 §1.3 的码、`test_page_diff_error_text_*`；真浏览器里看一遍 | 差异面板显示码本身或「绑定失败」 |
| `assets.py` 的 `#branches[data-state]` 状态机 / 行内类名 | S4 D6（DOM 契约）、`node tools/acceptance/s4_branches.mjs`、`test_branches.py` 的页面契约用例 | 断连时留旧数据 / 空仓库显示成错误 / 浏览器验收脚本失效 |
| `assets.py` 左栏仓库行的交互（选中 / 键盘） | S4 D6：`click` 与 `Enter`/`Space` 都要能选；`renderRepos` 重建后恢复 `data-selected`；真实浏览器里验一遍 | 选中样式被 `repo.list` 冲掉 / 键盘用户无法选仓库 |
| `api/repository.py:_bindable_root()` | 06 T25 的回归锁、D2 的验收、`test_plain_directory_inside_another_working_tree_*` | **普通目录被"绑定成功"** 或 **子目录校正失效** |
| `api/repository.py` 的错误文案（`MSG_*`） | 05 §4.2、`test_not_a_repo_message_does_not_echo_any_user_path` | **错误回显用户路径** |
| `api/repository.py` 的错误码 | 07 §1.3 表（**不许新造**，S3 D6） | 客户端按码分支失配 |
| `storage/db.py:RepoStore.upsert()` | 06 T26/T32、验收 4、`test_rebinding_*`、**S3.5 D1：规则 1 不许写 `repo_id`**、`test_each_half_of_u9_alone_*` | 重复绑定出现两行 / **仓库加了 remote 就换身份（U9 复发）** |
| `storage/db.py:_MIGRATIONS` / `SCHEMA_VERSION` / `_COLUMNS` | 06 §7（只增不减 + v7 删死列的例外、可重入）、升级路径、**真库迁移测试**（v1 手工建库 → migrate → id 未变；v6→v7 表重建 + 版本落后重开；v7→v8 见 `tests/test_schema_v8.py`） | 老用户的库迁移失败 / **历史 `repo_id` 被重写（D3）** / 重建迁移不可重入（SIGKILL 后起不来）或表重建时外键级联删子行 |
| `storage/db.py:_migrate_to_v8` / `_write_v8_backup` / `_v8_*`（D01） | doc 18 §3.1/§4/§6、`docs/design/issues/D01-schema-v8.md`、`tests/test_schema_v8.py`、反向注入 `D01 #1..#3` | 迁移不再原子（失败留半套 schema，却被 `user_version=8` 标记完成）→ **用户库被毁且无法回退**；备份被重跑覆盖（唯一还原点变成已迁移的库）/ 备份文件权限不是 0600（含全部用户数据）/ 漏建部分唯一索引（并发派活的数据级保险丝）/ 漏建 `threads` 的 exactly-one-target CHECK（孤儿会话） |
| `storage/db.py:_migrate_to_v9` / `_write_v9_backup` / `_v9_*`（D02） | doc 18 §2.1/§2.3/§3.2/§4/§6、doc 19 §1–§5、`docs/design/issues/D02-repo-schema.md`、`tests/test_schema_v9.py`、反向注入 `D02 #1..#3` | 仓库域迁移不再原子（失败留半套 schema 却推进 `user_version=9`）→ **v8 用户库被半迁移且 `.v8.bak` 是唯一还原点**；候选复制丢行/重复（历史消失或提交视图重复）；worktree lease 耦合 CHECK 或活跃提交唯一索引被拆（非法状态/并发双提交进库）；`repos` 远程列默认值丢失（老仓库被当成 `github`） |
| `storage/db.py:_migrate_to_v10` / `_write_v10_backup` / `_v10_*`（D03） | doc 18 §2.2/§3.3/§4/§6、doc 14 §5、`docs/design/issues/D03-bots-remote-schema.md`、`tests/test_schema_v10.py`、反向注入 `D03 #1..#2` | `bots` 重建在有十二张子表的情况下**不在事务外关外键** → `DROP TABLE bots` 级联删掉 `tasks`/`chat_group_members`、或直接外键报错（历史消失）；名字去重不确定/SQL 化 → 升级结果随机器状态漂移、唯一索引炸掉；去重报告丢失 → 改名不可审计；墓碑读路径写反 → 已删除 Bot 回到名册/派活列表，或渲染器找不到历史里的 Bot；远程表引入密钥列或要求 token 本体 → 凭据落进 SQLite（违反 doc 17 §8） |
| `storage/db.py:_migrate_to_v11` / `_write_v11_backup` / `ProviderStore`、`provider_service.ProviderService`、`domain/providers.py`、`api/provider_rpc.py`（D08） | `docs/design/issues/D08-provider-models.md`、07 §1.3/§4.15、doc 18 §6.1、`tests/test_schema_v11.py`、`tests/test_provider_rpc.py`、`tests/test_provider_resolution.py`、`tests/protocol_cases.py` | 给 `providers` 加一个明文密钥列、或让密钥进帧/日志/`repr`/页面 → 凭据落进 SQLite（违反 05 §4 与 issue #124 的机械扫描）；「已配置」改成看行里有没有字符串 → 解不开的 vault 被显示成已登录；probe 把失败吞成空列表 → 面板撒谎；`reasoning` 只存不消费 → Q13 的装饰开关；解析顺序改成 env 优先 → 用户面板里配的 provider 被环境变量悄悄盖掉；删除 provider 不清 vault/默认 settings → 残留密钥与指向死 provider 的默认模型；v11 不是追加步骤（改 v10） → 已升级的库无法回退 |
| `storage/backup.py` 的载荷清单 / `OMITTED` / `FORMAT_VERSION` / `_open_quiet`（D05） | `docs/design/issues/D05-backup-restore.md` 的 §5 与 D4/D6/D7、`docs/upgrade-guide.md`、`tests/test_backup_restore.py`（逐 AC）、反向注入 `D05 #1..#3`、`security/vault.py:_ENTRY_NAME_RE`（条目名形状的防漂测试） | 备份把 vault/主密钥/令牌抄进去（凭据外泄）；`query_only` 换回 `mode=ro` → 只读校验在状态根/备份目录留下 manifest 没列的 `-wal`/`-shm`（「一个字节都不写」变成假话）；manifest 路径校验放松 → 恢复可以把文件写到状态根外（`../` / 绝对路径）；恢复改成「先写后验」或删除被替换的文件 → 一份坏备份就把好状态覆盖掉且不可回退；`.vN.bak` 被自动清理 → 升级再也回不去 |
| `api/bundle.py` 的 `BundleService` / `_extract_bundle` / `_materialize_bundle` / `safe_payload_path`（U26） | `docs/design/issues/U26-data-bundle.md`（D1–D10、边界矩阵）、07 §4.14.11、`storage/backup.py` 的 `verify_backup` / `safe_payload_path`、`api/errors.py` 的四个 `BUNDLE_*`、`tests/test_u26_data_bundle.py`、反向注入 U26 #1–#4、`tools/acceptance/u07_settings.mjs#U26-S01…S05` | 导出不再只认 `create_backup` 的 `manifest.files` → vault/密钥/日志进包；zip 条目名不走 `safe_payload_path` / 不拒符号链接与额外条目 → zip-slip 或夹带清单没声明的载荷；预检先写后验或 `import` 不重跑预检 → 坏包覆盖好状态（「预检失败零字节」变假话）；冲突不等 `confirm:true` 就写暂存 → 用户点一次就被换了数据；在 RPC 里热替换运行中的 `state.db` → 活的 WAL 句柄被另一份库换掉（D05 D1）；`nextCommand` 丢掉 `--force` / 把 `vault_refs` 当值回显 → 恢复被拒或凭据进包 |
| `BotStore.create` 的**判序**（形状 → 权限 → 全局撞名预检查 → 记忆目录 → INSERT）（D04a） | D04a D2、`docs/design/issues/D04a-state-normalization.md`、`tests/test_bot_identity.py`、反向注入 `D04a #1`、D03 Q1 | 被拒绝的创建留下行或记忆目录（"什么都没创建"变成假话）；跨仓库/大小写同名不再是 `ALREADY_EXISTS`；新 Bot 拿不到 `bot_<ULID>` 或 id 被复用 |
| `domain/state.py` 的 id 形状 / `M4_*_PERMISSIONS` / `REVIEW_*` 闭集 | D04a D1/D6/D7、18 §2.2/§3.2 amendments、D04（RPC 词汇表）、V04（评审流程）、`tests/test_permission_write.py` / `test_review_vocabulary.py` | 页面出现第五个权限选项（D29 parity 破）、评审把自由文本写进 `state`/`decision`、marker body 与 `bot_id` 脱节（G05） |
| `BotStore.rename` / `restore` / 墓碑语义（D04a） | D04a D3、doc 14 §5、`tests/test_bot_identity.py::test_rename_*` / `::test_tombstone_*` / `::test_bot_store_exposes_no_hard_delete` | 改名换 id（历史 marker 断链）/ 墓碑被改名（历史里的"当时的样子"被抹掉）/ 出现自动硬删（历史外键级联消失） |
| `storage/paths.bot_memory_dir_for_id` / `worktree_dir_for_bot`（D04a） | D04a D1、D03 Q2、`tests/test_bot_identity.py` 的路径用例 | `Bot.repo_id=""` 拼出 `bots//<name>`（charter 静默搬家）/ 恶意 id 越界（05 §3.2 红线 1）/ legacy 记忆目录被改到别处 |
| `storage/db.py:GITHUB_ACCESS_TOKEN_REF` / `RemoteAccountStore.migrate_legacy_github_account`（D04a） | D04a D5、18 §3.3 amendment、17 §8、`tests/test_remote_accounts.py`、反向注入 `D04a #2` | **token 或任何凭据形态进入 SQLite**（安全红线 5/12）；重复启动重复插行；坏文件被静默重置（用户莫名登出，G02 D7） |
| `ReviewStore` 的写入口（D04a） | D04a D6、18 §3.2 amendment、V04/D04、`tests/test_review_vocabulary.py` | 一轮两次决策 / 已放弃的轮次还能被决策 / 决策行与轮次状态不同步 |

| `paths.py:STATE_DB_FILE` / `state_db_file()` | `storage/db.py`、`01-overview §4` 的状态根表 | 库落到别处（甚至仓库里） |
| `domain/models.py:normalize_origin` / `repo_id` / `origin_hash` | S3.5 D1/D2、`test_https_and_ssh_origins_share_the_same_repo_id`、**已存在的 repo_id 与 origin_hash** | `repo_id` 一旦依赖 origin 就复发 U9（06 T32）；改 `normalize_origin` 会改 `origin_hash` 但**不该**改 `repo_id` |
| `api/app.py` 里 `RepoStore()` 的构造位置 | 决定 `state.db` 落在哪个状态根；测试靠 `POSTEL_HOME` | 测试写真实 `~/.postel`（06 T18） |
| `gitops/repo.py` 的 `DIFF_FLAGS` / `STAT_FLAGS` / `-c core.quotePath=false` | S5 D4、06 T34（用户配置会改输出）、T36（`--numstat` 不能与 `--unified` 同给）；反向注入 D12 #1/#2；`test_patch_has_no_ansi_*` / `test_patch_ignores_external_diff_driver` | 用户 `color.ui` / `diff.external` / `diff.renames` / `diff.context` 改掉内核输出；`--unified` 混进 numstat 会把 patch 当记录解析 |
| `gitops/repo.py:resolve_commit` 的命令形状（`--verify --end-of-options …^{commit}`） | S5 D2、D3.1；反向注入 D12 #4；`test_bad_refs_are_bad_ref`、`test_ref_*` | tree id 被当 commit 用；`-` 开头的 ref 被 git 当选项；多 rev 喂 `--verify` 直接报错 |
| `api/repository.py:diff` 的错误码 / 顺序 / 文案 | 07 §4.6（**不许新增码**）、S5 D7；`test_diff.py` 的错误码用例 | 仓库被删报成 `BAD_REF`（用户去改 ref）；或码表被悄悄扩 |
| `api/repository.py` 的 `DEFAULT/MIN/MAX_MAX_CHARS` | 07 §4.6（契约值）、S5 D6；`test_max_chars_rejects_*` / `test_truncation_boundary_both_sides` | 截断边界与契约脱节；调用方以为拿到了它要的长度 |
| `api/repository.py:diff` 的 `stat`/`patch` 组装 | S5 D5/D6/D8；`test_stat_exact_numbers`、`test_patch_contains_expected_line_kinds` | 字段名漏 camelCase / `stat` 跟着截断变形（等于撒谎） |
| `gateway.Providers` 的字段（S4 加了 `repo_branches`，S5 加了 `repo_diff`，S6 加了 `bot_list` / `memory_charter_get`） | `app.create_app()`（唯一构造点）+ `test_gateway_inprocess.py` + 07 §2.2/§4.5/§4.7/§4.8 | 启动即崩 / `repo.branches` 回 `UNKNOWN_METHOD` |
| `api/bots.py:BotService` 的播种 / 摘要 / rev / 错误码 | S6 D1–D6、07 §4.7/§4.8、`tests/test_bot_charter.py`、反向注入 D12 #1~#4 | 载荷多/少字段、摘要规则漂移、`botId` 查不到被报成别的码、或把 `charterRev` 改成从 DB 快照读（v7 已没有那一列） |
| `storage/paths.py` 的 Bot 记忆空间（`bot_memory_dir` / `ensure_memory_space` / `read_charter`） | S6 D3、05 §4.1（目录 0700 / 文件 0600）、06 T38、`test_ensure_memory_space_*`、D12 #1~#4 | 权限变松 / 覆盖用户编辑的 charter / 名字穿越写出状态根 |
| `storage/db.py` 的 `bots` 表（v3 → v7 → **v10 全局身份重建**）/ `BotStore` | 06 §2.2、07 §4.7 的 8 字段、doc 18 §2.2、doc 14 §5、真库 v2→v3 / v6→v7 / v9→v10 迁移测试、`tests/test_schema_v10.py` | 老库升级丢 bots 行或子行（重建事务外关外键这一条）/ 载荷与列对不上（`origin_repo_id` 映射）/ 全局重名未去重导致唯一索引炸掉 / 墓碑语义写反（名册与渲染器读同一份数据）/ 派生列又长回来 |
| `assets.py` 的 `#bots[data-state]` / `#charter[data-state]` 状态机与行结构 | S6 D8（DOM 契约）、`node tools/acceptance/s6_bots.mjs`、`test_bot_charter.py` 的页面契约用例 | 断连留旧 charter / 切仓库不清空 / 选中的 Bot 与 repo 脱钩 / charter 进 `innerHTML`（XSS） |
| `markers/` 的标记语法 / 序列化规则 / 信任判定 / 墓碑三态（G05） | [14 §2–§5](../design/14-agent-comment-markers.md)、G04 的 `raw_body.startswith(marker)`、`scripts/gate-layers.py` 的两档登记、`tests/test_markers.py` / `tests/test_markers_store.py`、反向注入 G05 #1~#3 | G04 查重失效（同一评论重复发）/ 伪造 marker 变成真身份 / 围栏里的 marker 变成活的 mention / 已删除 Bot 的历史丢名字 / 纯包把 SQLite 拖进 composer |
| `scripts/accept_m1.py` 的步骤与输出格式 | D10 的契约（`PASS S<n>` / `M1 OK`）+ A02 的 R1/R2、`tests/test_accept_m1.py`、README/CONTRIBUTING 的验收命令 | M1 收口静默失效；改格式会让 `test_accept_m1.py` 红 |
| `scripts/accept_m2.py` 的步骤与输出格式 | S14 的契约（`✓ <step> (<sec>s)` / `M2 OK (10/10 steps)` / `M2 FAILED at <step>` / `SKIP M2:`）、`tests/test_accept_m2.py`、README/CONTRIBUTING 的验收命令 | M2 收口静默失效；改格式会让 `test_accept_m2.py` 红 |
| `scripts/accept_kernel.py` 的**注入点**（只包 `create_app(provider_factory=…)` + 观察 `NativeSession.prompt`）与 plan/trace 形状 | A02 D1/D2、`tests/test_accept_native.py`、反向注入 A02 #1 | 验收内核开始替换产品行为（「验的」不再是产品）；或 plan 坏掉却照样起服务 |
| `scripts/accept_common.py` 的 `offline_env`（移除三个真实凭据 + 关闭端口 base URL） | A02 D3、`tests/test_accept_native.py::test_offline_env_removes_every_real_credential` | 离线验收悄悄用上真实凭据 → 「零凭据通过」变成谎话 |
| `scripts/accept_m3.py` 的五步语义（真 SIGKILL 恢复、按调用的越权拦截） | A02-A4、`tests/test_accept_m3.py`、`tests/test_recovery.py`（同一族语义的单测） | 「重启恢复」退回成种行 → 只证明迁移不证明恢复；越权拦截退回成整轮拒绝 → 门被写死成 fail-closed 也算绿 |
| `assets.py` 的 `#repos[data-state]` 机制 | 06 T8/T27、D1 的验收 | 断连时显示空列表 = 撒谎 |
| `assets.py` 的 `ERROR_TEXT` | 07 §1.3 的码、`error_text_json()`；S4 补了 `REPO_NOT_BOUND`、分支面板另用 `BRANCH_ERROR_FALLBACK` | 错误显示成「绑定失败」或码本身；分支面板答「绑定失败」 |
| `assets.py` 左栏的 DOM 结构 / 数据来源 | **`node tools/acceptance/s3_bind.mjs`**（真实浏览器） | pytest 看不出来（T9） |
| `tests/test_reverse_checks.py` 的注入锚点 | 被改的那段源码一旦变形，锚点就找不到（会红，不是静默）；S5 的 5 条（D12 表）分别钉 `DIFF_FLAGS` 的两个 flag / `run_git` 缺省 `decode_errors` / `resolve_commit` 的 `^{commit}` / diff 行的 `textContent` | 反向验证失效——但**是响的** |
| `runtime/providers.py` 的 `ProviderChunk` 联合 / `assemble_tool_calls` / `ProviderErrorCode` | R02 规格 D2/D4/D5、`tests/test_runtime_providers.py`、反向注入 R02 #3 | tool-call 参数片段被覆盖 → 工具调用坏；错误码与 `PROVIDER_ERROR_CODES` 漂移 → R03 无法按码重试/提示 |
| `runtime/loop.py` 的「唯一终态」纪律（`_turn_loop` 里每条终态 `yield` 后必须 `return`；辅助函数只抛 `ProviderError`） | R03 D6/A4、`tests/test_runtime_loop.py::test_every_scenario_emits_exactly_one_terminal_event`、反向注入 R03 #1 | 运行结束两次（UI 收尾两次、store 两条终态行） |
| `runtime/loop.py` 的 provider 错误分支（保留 `provider_*.code`，绝不降级成 `run.done`） | R03 A3/D7、`tests/test_runtime_loop.py::test_provider_error_before_first_chunk_is_a_normalised_run_error`、反向注入 R03 #2 | 可重试的 rate-limit / 鉴权错误变成「正常结束」，R07 无法重试、UI 不提示 |
| `contract.Message.tool_calls` / `ToolCallRef`（R03 additive）+ `openai_chat._wire_messages` 回放 | R03 D3/A6、`tests/test_runtime_loop.py::test_tool_history_is_replayed_to_the_next_round`、`tests/test_runtime_openai_chat.py::test_assistant_tool_calls_are_mapped_to_the_wire`、反向注入 R03 #3 | 多轮工具调用的第二次请求缺 `tool_calls` → 真实 provider 400；历史丢调用 |
| `runtime/loop.py` 的 `ApprovalGate`/`ToolExecutor` fail-closed 分支 | R03 D4/D5、`tests/test_runtime_loop.py::test_denied_tool_never_executes` 等 | 未获批准的调用被执行；缺 executor 被静默跳过 |
| `runtime/openai_chat.py` 的状态码归一表 / 安全文案 | R02 D5 状态表、`tests/test_runtime_openai_chat.py`、反向注入 R02 #1/#4、05 §4.1 | 401 被并进 `provider_invalid`；响应体（可能回显 api key / prompt）进日志或错误消息 |
| `runtime/registry.py:ModelDescriptor.capabilities` | R02 A3/D6、`tests/test_runtime_registry.py`、反向注入 R02 #2 | 能力位写死 → 声明与实际不符（R03 按错能力注入工具、UI 承诺做不到的事） |
| `runtime/openai_chat.py` 的 finish/usage 顺序不变量 | R02 D3、`test_usage_after_finish_is_allowed_and_kept`、06 「R02」坑位 | 把 finish 当最后一块 → OpenAI 的 trailing usage 被静默丢弃，token 账少记 |
| `scripts/gate-layers.py` 的 runtime 登记（纯模块禁网络、`openai_chat.py` 唯一例外） | R02 D8、`tests/test_runtime_purity.py`、`tests/test_gate_layers.py` | 其他 runtime 文件也能 import 网络（纯数据承诺破）+ 包导入把 HTTP 栈拖进来 |
| **`src/postel_studio/agent/` 已删除（A01）**：任何"恢复 ACP 客户端 / 会话工厂 / 通道登记"的改动 | A01 spec §1（A1/A8）、`tests/test_a01_no_acp.py`（AST + 子进程 `sys.modules`）、反向注入 A01 #1、`gate-layers.py` 的删登记 | **运行路径又出现一条 ACP import**：ACP 的会话工厂会绕过原生 runtime 的审批/审计；而"源码里没有"只靠 grep 是证不出来的 |
| `run_spec.py` 的 `RunSpec` 字段 / `RunOutcome.stop_reason` 闭集 | A01 D1/D5、`Orchestrator._run_spec`、`runner.NativeSessionFactory`、`tests/test_dispatch.py` 的 `RunSpec` 断言、`tests/test_runner.py` | kernel 与 runtime 的契约对不上：新字段没人填 / 终端映射多出一个值；`error` 不带码会让任务落成无码失败 |
| `runner.ProviderConfig` 的环境变量名 / fallback key 顺序 / `available` | A01 D2、`tests/test_runner.py::test_config_*`、`tests/test_agents_native.py`、`diagnostics.check_agent`、`tests/test_doctor.py` | **没有 key 的机器起不来**（把凭据校验放进 boot 就会）；或 `agent.list` 的 `available` 与真实配置不符；secret 进 `repr`/日志（05 §4.1） |
| `runner.policy_for` 的权限 × 审批模式表，以及 **U28 的规则拼接顺序** | A01 D3、`tests/test_runner.py::test_policy_table` + 端到端 cell、R05 A6（网络地板只有显式 command 允许能开）、U28 D2（`tests/test_u28_approval_rules.py::test_custom_rules_precedence_document`、反向注入 U28 #1/#3） | **L0 能写工作区** / `ask` 变成直接执行 / L2 的 `git push origin` 被网络地板压成 deny（或反过来放开任意 push） / 自定义 allow 排到内置拒绝之前 = 只读 Bot 能写；自定义 deny 排到内置放行之后 = 收紧无效 |
| `runner.NativeSession` 的终态映射 / 取消路径 | A01 D5/D6、`tests/test_runner.py`（事件流、park 超时、cancel-before-prompt）、`tests/test_dispatch.py`（cancelled/failed 码） | 未知终态被当成功 / 取消后 worker 挂住 / provider 错误被吞成 `succeeded` |
| `web/assets.py` 里 U04 的七页（`u04EnterPage` / `u04Load*` / `u04RenderMarkdown` / `u04Redact`） | 规格 [U04](../design/issues/U04-repo-views.md) §2 D1–D9、06 T91–T93、`tests/test_u04_repo_views.py`、`tools/acceptance/u04_repo.mjs`（58 条 CHECK）、反向注入 U04 #1/#2/#3 | 页面 ID 由固定词表拼出（`PAGE_ID_PREFIX + tab`），别拿 `u04Tab` 直接拼选择器；README 只建节点（全页 `innerHTML` 计数仍是 0）；缺帧的页面写「未提供」而不是空态文案（T93）；`data-source` 必须有（Q20）；渲染审计行前先 `u04Redact`（U04-S40） |
| **取消的投递点**（`Orchestrator.cancel` 的两条分支、`_request_session_cancel`、`_run` 里读 `_cancel_requested` 的那段） | C04 D1（06 T79）、`tests/test_dispatch.py` 的三条 cancel 用例 + 反向注入 C04 #1/#2 | **应答 `cancelled` 之后 agent 还在跑**（`transition` 的原子性只保护写，不保证调用方读到的那一格没变；queued 分支必须按 `started_at` 把取消投给 worker） |
| `runner.RunAudit` 的审计行形状（`source="runtime"`） | A01 D7、`tests/test_runner.py`（执行/拒绝/文件失败）、`orchestrator.audit_list` + `audit.jsonl` 的读法 | `audit.list` 从此永远为空（S16 的面悄悄失效）/ 审计写失败把 run 杀掉 |
| `api/agents.py` 的 `agentKind` / 载荷字段 | A01 D7、`tests/test_agents_native.py`、页面 `renderAgent()` 读的键（`agentName`/`agentVersion`/`flags`…） | 页面面板显示空白或报错；新增错误码（07 §1.3 不许扩） |
| **`docs/` 里仍有人把 ACP 写成活路径（A03 已扫）**：改 `agent.list`/`agent.capabilities` 的载荷、`runner.ProviderConfig`、或任何「派活怎么跑」的描述时 | A03 spec §4 的三条可重跑 grep（散文/日期化记录/被删模块页）、`07 §4.11` 与 `api/agents.py` 的对读、`docs/codemap/03-modules/runner.md` | **文档把读者引向不存在的代码**：按旧文去实现一次 ACP 握手 / 去找 `agent/` 包 / 相信 30 秒超时；`gate-docs.py` 只查链接与行号，**查不出「说的对不对」**（06 T64） |

---

## 安全红线（改动涉及以下任一，必须逐条过）

来源：[05-security §7](../design/05-security.md) 验收清单 + 本项目的教训。

| # | 检查 | 怎么验 |
|---|---|---|
| 1 | 新路径处理是否 `resolve()` 并在允许根内？ | 05 §3.2 |
| 2 | 新子进程调用是否**列表形式、无 shell**？ | 05 §3.3；禁止 `shell=True` |
| 3 | 新日志是否可能打印凭据/敏感绝对路径？ | 05 §4.1；ticket 的教训见 06 §安全 |
| 4 | 新增权限判定是否在执行**之前**？ | 05 §2.1；哨兵文件测试（S16） |
| 5 | 凭据是否可能进入帧 / UI / 错误消息 / 提交历史？ | 05 §4.1；帧 `message` 走 `api/errors.message_safe` 的**两道**（路径 + URL，C08 D2 / 06 T86） |
| 5b | 这条新出口上会经过**URL** 吗（远端 URL / base URL / 引用了请求 URL 的错误体 / 载荷里的 `originUrl`）？若是，走 `security.redact.redact_url`，**不是** `redact`；userinfo 整体丢掉、不打码；擦在**出口**，不在落库处（否则绑定变有损）。日志走 `logging.redact`（它已含共享的 userinfo 规则） | C05 D1–D6 + 06 T83；`tests/test_url_redaction.py`（六个出口逐个塞 `https://alice:s3cret@…`）、反向注入 C05 #1/#2 |
| 6 | 是否新增了**不需要认证**的 HTTP 路由？ | 本地无认证是**有意的**（05 §1.3），但确认不回显敏感值 |
| 7 | 是否把绑定面从 `127.0.0.1` 放开？ | **禁止**，05 §1.1 |
| 8 | 是否把 ticket / 长期令牌塞进 URL 或页面源码？ | **禁止**；05 §1.1.1 |
| 9 | 新子进程是否**有超时**、环境是否含 `GIT_TERMINAL_PROMPT=0`？ | 05 §3.3 + S3 D5；`test_bind_uses_git_in_a_way_that_cannot_prompt` |
| 10 | 错误 `message` 是否回显了用户输入（路径/分支名）？ | 05 §4.2；`test_not_a_repo_message_does_not_echo_any_user_path` |
| 11 | 新用户数据是否**只**写在状态根？ | S3 禁止事项；`test_bind_writes_nothing_into_the_user_repository` |
| 12 | 新凭据/远程数据是否走 `security.vault` 与**唯一**的脱敏实现（形状 `redact` / URL `redact_url`，见 5b），且 token 不进日志/UI/错误/URL/账户文件/**SQLite**？ | G02 D5/D7 + C05 D3；`test_github_adapter.py::test_error_messages_never_contain_the_token`、`test_github_service.py::test_status_and_errors_never_contain_the_token`、`tests/test_security_vault.py`、`test_url_redaction.py::test_the_userinfo_strip_is_implemented_exactly_once` |
| 14 | 这条新代码是否把**公开的标识**（Bot ULID、marker、评论 id、登录名）当成了**证明**？标识只能用来**查找**，证明必须来自我们自己的记录（`remote_comment_refs`）或我们自己的账号；任何「字符串对上就算数」的判定都要再问一句：这句话别人也能写出来吗？ | [Q02 规格](../design/issues/Q02-security-review.md) §5 G1 + R1；06 T104；`test_g1_a_stranger_cannot_satisfy_our_marker_lookup`、`test_markers_store.py` 的信任五例 |
| 13 | 新落盘的会话数据（transcript JSONL）是否**只**在状态根、目录 0700 / 文件 0600、且错误与日志不回显消息内容？ | R06 D4 + 05 §4.1；`storage/run_store.py` 的 `_ensure_transcript_dir` / `_chmod`、`test_runtime_run_store.py`（路径白名单与报告只带长度） |
| 15 | 新的数据包 / 导出格式是否**复用 D05 的 `omitted` 与校验**，绝不把 vault、`master.key`、token、日志或 `.vN.bak` 装进去；导入是否先预检（版本 / schema / 校验和 / 冲突）并对失败**零字节**？ | U26 D1/D2/D3/D7；`tests/test_u26_data_bundle.py`（vault 泄出 / 归档攻击 / 零字节）、`api/bundle.py::BundleService`、`docs/design/issues/U26-data-bundle.md` |

**这些条不过，PR 不该合并**——即使测试全绿。

---

## 门禁

唯一入口：`bash scripts/check.sh`（本地与 CI 同一份，不允许分叉）。C07 起有两个组合目标：

- `bash scripts/check.sh fast` — 下表的 lint / format / types / docs / layers / codemap / secrets，
  **不跑 pytest**（实测 1.04 s 暖缓存）。迭代时用它。
- `bash scripts/check.sh all` — `fast` + `test`（实测 103.7 s，其中 102 s 是测试门）。收尾前跑一次。

CI 跑的就是这两个目标（`.github/workflows/ci.yml` 不再内联抄命令）；`build` 仍单独跑、不在 `all` 里。

| 门禁 | 工具 | 失败即阻断 | 覆盖什么 |
|---|---|---|---|
| lint | `ruff check .` | 是 | E/W/F/I/N/UP/B/SIM/PTH/RUF |
| format | `ruff format --check .` | 是 | |
| types | `mypy`（strict，`src`+`tests`） | 是 | |
| test | `pytest --cov -n auto --dist loadfile` | 是 | 覆盖率下限 **60%**（S2 时实际 76%）；**`loadfile` 是有意的**，它保证同一文件的用例同 worker——改成 `load` 会打散顺序依赖，见 [09 §3.1](../design/09-slice-dod.md) 与 CONTRIBUTING |
| docs | `scripts/gate-docs.py` | 是 | 相对链接 / 锚点 / `#L` 行号 / 模块行数表 / 页面 id 一致性（S4.5）；行内 `file.py:NNN` 落点 + 表格符号↔行 + 模块页符号表（#35） |
| layers | `scripts/gate-layers.py` | 是 | 只许向下 import；**新模块必须登记层**（S4.5，结掉 U5） |
| codemap | `scripts/gate-codemap.sh` | 是 | `src/`+`tests/` 变了，`docs/codemap/` 也必须变 |
| spec-first（人工，**不进** `check.sh`） | `scripts/check-spec-first.py` | 否（推分支前手动跑，见 09 §1.1） | 分支第一个 commit 必须是规格：`docs(<slice>): …` 且落 `docs/design/issues/<SLICE>-*.md`；slice 前缀为 `S`、wave-1 的 `R/G/D/V/A/U/Q` 与 chore 的 `C`（C08），大小写不敏感 |
| secrets | 正则 + 与 `.env` 逐值比对 | 是 | |

另有 `bash scripts/check.sh build`（`uv build` + 装进干净虚拟环境跑 `postel-studio version`）：
**不在 `all` 里**（慢），CI 与发版跑，本地发版前手动跑。

`pre-commit` 钩子只跑快的几项（lint / format / docs / layers / codemap / secrets）。**完整门禁必须手动跑。**

### 证据：`scripts/evidence.py`（C07）

切片「自报通过」不再贴数字，而是贴命令：`uv run python scripts/evidence.py <slice>` 跑
`scripts/evidence/<slice>.toml` 里声明的命令，打印归一化摘要 + `digest sha256:…`。摘要剔掉计时 /
临时路径 / 端口 / pid / 覆盖率百分比，**同一个树连跑两次逐字节相同**；任一条命令失败退出码非零。
改它必须重跑 `uv run python scripts/evidence.py --selftest`（4 条自检，0.13 s，离线），并跑
`tests/test_gate_codemap.py`（它把 `check.sh` 的每个目标实调一遍）。

钩子本身受版本管理：`scripts/hooks/pre-commit` + `scripts/install-hooks.sh`
（`.git/hooks` 不进 git，换机器/重新 clone 后要重装一次）。

配置全部在 `pyproject.toml`。CI 用 `uv sync --frozen` 保证可复现。

### codemap 门禁怎么判

`src/` 或 `tests/` 有改动、而 `docs/codemap/` 零改动 → 失败。
它取**并集**：相对基准分支的提交 + 暂存区 + 工作区。只看 `main...HEAD` 会漏掉
还没 commit 的改动，而 pre-commit 时改动恰好还在暂存区——这个漏报修过一次，见 06 §门禁。

基准分支缺省取 `main`，依次回退 `origin/main`；都找不到时**提示后仍比对未提交改动**，
不在 git 仓库里时**跳过**（导出 tarball 场景不能误报）。
CI 里 `origin/main` 存在的前提是 `fetch-depth: 0`——浅克隆下它会退化成跳过。

### 门禁的已知盲区（**重要**）

| 盲区 | 后果 |
|---|---|
| **前端 DOM 行为无自动化测试** | 状态灯是否真的变红、按钮是否真的出现，只有人工验证 |
| 真实模型 / 外部 Agent 的集成测试是 skip-gated（A01 起 ACP 已删；M2/M3 验收待 A02 重写到 fake provider） | CI 绿 ≠ 真实模型路径可用 |
| 覆盖率 60% 是很低的下限 | 新模块可以「测一点点就过」——**靠 review 而非门禁守** |
| codemap 门禁只看「动没动」，不看「写得对不对」 | **部分结掉（S4.5）**：链接/锚点/行号/行数表/页面 id 已机械检查；文字内容质量仍靠 review（U8） |
| 文档门禁不判「说的对不对」 | 一段错误的解释（如 S4 的 T33 初版）照样能过门禁；**内容对错只能靠跑它写的复现命令**（[09 §1.1](../design/09-slice-dod.md)） |

---

## 提交前自查（30 秒版）

```bash
git diff --stat -- src/              # 不再有行数/文件数预算（04 §1）；切片按可审查性拆
git diff --stat                      # 全量看一眼：tests/docs 不计入上限，但不该有空 diff 的 src 改动
git diff main -- tests/test_server_boot.py tests/conftest.py   # 不该有改动
bash scripts/check.sh                # 全绿
```

外加：

- [ ] 安全问题过了上面 8 条
- [ ] 新增/改动的模块在 `docs/codemap/` 有对应条目
- [ ] 没有把「已实测」写成「应该是」——**没验证过的就说没验证过**
- [ ] 提交信息正文说了**为什么**，不只说**改了什么**
