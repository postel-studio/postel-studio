"""脚本的引导段与传输层：常量/状态、`send()` / `request()` / `connect()`、收尾调用。

注意：这些片段在页面上**不相邻**（引导段在脚本头，传输层在中后段，收尾在最后），
由 `sections.py` 按原顺序拼回去。由 `assets.py` 按原有截面切开，逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

OPEN: Final = """\
<script>
(function () {
  "use strict";
  var HEARTBEAT_INTERVAL_MS = %%HEARTBEAT_INTERVAL_MS%%;  // 到点没回包就判死
  var RECONNECT_DELAY_MS = %%RECONNECT_DELAY_MS%%;        // 点「重连」到发起的间隔
  var CONNECT_TIMEOUT_MS = 2000;                         // 握手超时，也算失败
  // 错误码 → 可读中文（07 §1.3；由 render_index 从 ERROR_TEXT 注入，只含静态文案）
  var ERROR_TEXT = %%ERROR_TEXT%%;
  var ERROR_TEXT_FALLBACK = "%%ERROR_TEXT_FALLBACK%%";  // 静态常量，不来自服务端（绑定表单专用）
  var UNKNOWN_CODE_TEXT = "%%UNKNOWN_CODE_TEXT%%";      // S18 D3：表外码的统一兜底

  var metaPath = document.querySelector('meta[name="postel-ws-path"]');
  var metaTicket = document.querySelector('meta[name="postel-handshake"]');
  var content = document.getElementById("content");
  var statusEl = document.getElementById("status");
  var statusText = document.getElementById("status-text");
  var button = document.getElementById("reconnect");

  var socket = null;
  var seq = 0;            // 请求 id 计数，只用于配对 res
  var beatTimer = null;   // 心跳定时器
  var connectTimer = null;
  var awaitingBeatId = null;
  var pending = {};       // 请求 id → 回调（仓库区要拿 res 里的数据 / 错误码）
  var bindPending = false;

  // 仓库区元素
  var reposEl = document.getElementById("repos");
  var bindForm = document.getElementById("bind-form");
  var bindInput = document.getElementById("bind-path");
  var bindButton = document.getElementById("bind-button");
  var reposError = document.getElementById("repos-error");
  var repoState = document.getElementById("repo-state");
  var repoList = document.getElementById("repo-list");
  var repoEmpty = document.getElementById("repo-empty");
  // S18 D6：断线原因（连接尝试失败 vs 连上后掉线）
  var statusHint = document.getElementById("status-hint");

  // 分支面板元素（S4 D6）
  var branchesEl = document.getElementById("branches");
  var branchesTitle = document.getElementById("branches-title");
  var branchesState = document.getElementById("branches-state");
  var branchesError = document.getElementById("branches-error");
  var branchList = document.getElementById("branch-list");
  var branchEmpty = document.getElementById("branch-empty");
  // 分支面板**自己的**兜底：按码映射之外的码显示这句。**不要**用 ERROR_TEXT_FALLBACK——
  // 那是绑定表单的「绑定失败」，在分支面板里答"绑定失败"是错的。
  var BRANCH_ERROR_FALLBACK = "读取分支列表失败";
  var selectedRepoId = null;      // 当前选中的仓库（断连时保留：重连后自动重取，D6）
  var selectedRepoName = "";
  var branchRequestToken = 0;     // 只认最后一次分支请求的回包（切仓库/断连时让旧回包作废）

  // 差异面板元素（S5 D9）
  var diffEl = document.getElementById("diff");
  var diffTitle = document.getElementById("diff-title");
  var diffForm = document.getElementById("diff-form");
  var diffBase = document.getElementById("diff-base");
  var diffHead = document.getElementById("diff-head");
  var diffState = document.getElementById("diff-state");
  var diffError = document.getElementById("diff-error");
  var diffTruncated = document.getElementById("diff-truncated");
  var diffStat = document.getElementById("diff-stat");
  var diffPatch = document.getElementById("diff-patch");
  // 差异面板**自己的**兜底（同分支面板的纪律：不能答"绑定失败"）。
  var DIFF_ERROR_FALLBACK = "读取差异失败";
  var DIFF_HINT = "点左侧分支查看它与默认分支的差异，或在上方填两个 ref";
  var repoDefaultBranches = {};   // repoId → 默认分支（点分支行时 base 的来源；null = HEAD 游离）
  var selectedBranchName = null;  // 当前点选的分支行（分支列表重建后恢复 data-selected）
  var diffRequestToken = 0;       // 只认最后一次 diff 请求的回包（同 branchRequestToken）

  // Bots 区与 charter 面板（S6 D8）
  var botsEl = document.getElementById("bots");
  var botsState = document.getElementById("bots-state");
  var botsError = document.getElementById("bots-error");
  var botList = document.getElementById("bot-list");
  // T65：`#bot-empty` 是 M3 面板的空态（S6/S8/s18 的脚本与 test_states 按它读）；U02 的
  // 会话空态另有 id（`#bot-thread-empty`），两个 id 不能相同，否则 getElementById 永远只
  // 拿到文档里靠前的那一个。
  var botEmpty = document.getElementById("bot-empty");
  var charterEl = document.getElementById("charter");
  var charterTitle = document.getElementById("charter-title");
  var charterState = document.getElementById("charter-state");
  var charterError = document.getElementById("charter-error");
  var charterMemory = document.getElementById("charter-memory");
  var charterContent = document.getElementById("charter-content");
  var charterPermissionRow = document.getElementById("charter-permission-row");
  var charterPermission = document.getElementById("charter-permission");
  var BOT_HINT = "选择一个仓库查看它的 Bot";
  var CHARTER_HINT = "点左侧的 Bot 查看它的 charter";
  // 两个面板**自己的**兜底：表外的码不显示绑定场景的「绑定失败」（同分支/差异面板）。
  var BOT_ERROR_FALLBACK = "读取 Bot 列表失败";
  var CHARTER_ERROR_FALLBACK = "读取 charter 失败";
  var selectedBotId = null;       // 选中的 Bot 与 repo 强绑定（D8）；切仓库/断连时清
  var selectedBotName = "";
  var botMemoryPaths = {};        // botId → memoryPath（来自 bot.list；charter.get 不回它）
  // S8：botId → permission。徽标与 charter 面板的下拉**同源**（都来自 bot.list），
  // 所以改权限成功后只需重拉一次列表，两处一起更新。
  var botPermissions = {};
  var auditEl = document.getElementById("audit");
  var auditList = document.getElementById("audit-list");
  var auditState = document.getElementById("audit-state");
  var auditEmpty = document.getElementById("audit-empty");
  // S17：上下文清单（只读；与 audit 面板同构，改动只走 data-state / textContent）
  var contextEl = document.getElementById("context");
  var contextList = document.getElementById("context-list");
  var contextState = document.getElementById("context-state");
  var contextEmpty = document.getElementById("context-empty");
  var botRequestToken = 0;        // 只认最后一次 bot.list 的回包（快速切仓库）
  var charterRequestToken = 0;    // 只认最后一次 charter 请求的回包

  // 新建 Bot（S8 D8）。表单开关只看 hidden；`botCreateBusy` 防连点。
  var botNew = document.getElementById("bot-new");
  var botCreateForm = document.getElementById("bot-create-form");
  var botCreateName = document.getElementById("bot-create-name");
  var botCreatePermission = document.getElementById("bot-create-permission");
  var botCreateSubmit = document.getElementById("bot-create-submit");
  var botCreateCancel = document.getElementById("bot-create-cancel");
  var botCreateError = document.getElementById("bot-create-error");
  var botCreateBusy = false;

  // 工作区卡片（S7 D9）。三条纪律：显隐只由 data-state / hidden 决定；路径与分支只进
  // textContent；**创建是显式动作**（选仓库只读 worktree.list，不会自动建目录）。
  var workspaceEl = document.getElementById("workspace");
  var workspaceForm = document.getElementById("workspace-form");
  var workspaceBase = document.getElementById("workspace-base");
  var workspaceAcquire = document.getElementById("workspace-acquire");
  var workspaceState = document.getElementById("workspace-state");
  var workspaceError = document.getElementById("workspace-error");
  var workspaceEmpty = document.getElementById("workspace-empty");
  var workspaceDetails = document.getElementById("workspace-details");
  var workspaceBot = document.getElementById("workspace-bot");
  var workspacePath = document.getElementById("workspace-path");
  var workspaceBranch = document.getElementById("workspace-branch");
  var workspaceRelease = document.getElementById("workspace-release");

  // Agent 通道卡片（S9 D9）。检测是**显式动作**：页面加载不动它，不偷偷起进程。
  var agentEl = document.getElementById("agent");
  var agentState = document.getElementById("agent-state");
  var agentDetect = document.getElementById("agent-detect");
  var agentError = document.getElementById("agent-error");
  var agentDetail = document.getElementById("agent-detail");
  var agentKind = document.getElementById("agent-kind");
  var agentVersion = document.getElementById("agent-version");
  var agentProtocol = document.getElementById("agent-protocol");
  var agentElapsed = document.getElementById("agent-elapsed");
  var agentFlags = document.getElementById("agent-flags");
  var agentBusy = false;
  var AGENT_HINT = "点「检测 Agent」看本机有没有可用的 Agent";
  var AGENT_ERROR_FALLBACK = "检测失败";
  var WORKSPACE_HINT = "选择一个仓库后分配工作区";
  // 卡片**自己的**兜底：表外的码不显示绑定场景的「绑定失败」（同分支/差异/Bot 面板）。
  var WORKSPACE_ERROR_FALLBACK = "工作区操作失败";
  var workspaceRequestToken = 0;  // 只认最后一次请求的回包（切仓库 / 断连时让旧回包作废）
  var workspaceBusy = false;      // 分配/回收在进行中：按钮置灰，防连点建两个
  var workspaceBotId = null;      // 卡片作用的 Bot = 这个仓库的第一个 Bot（D9，M1 只有一个）
  var workspaceBotName = "";

  // 派活卡片（S10）。卡片显示的是「选中 Bot 的最近一次任务」：dispatch 的应答与
  // task.updated 事件都往这里写，taskId 不匹配的事件直接忽略（页面只跟一个任务）。
  var taskEl = document.getElementById("task");
  var taskState = document.getElementById("task-state");
  var taskForm = document.getElementById("task-form");
  var taskPrompt = document.getElementById("task-prompt");
  var taskDispatch = document.getElementById("task-dispatch");
  var taskPermissionNote = document.getElementById("task-permission-note");
  var taskCancel = document.getElementById("task-cancel");
  var taskRerun = document.getElementById("task-rerun");  // S15：显式重跑（绝不自动派）
  var lastTaskPrompt = "";  // S15：被中断任务的原 prompt，重跑时填回输入框供用户确认/修改
  var taskError = document.getElementById("task-error");
  var taskDetails = document.getElementById("task-details");
  var taskIdLine = document.getElementById("task-id");
  var taskStatusLine = document.getElementById("task-status-line");
  // 候选详情卡（S11）。用户数据（分支/stat）一律 textContent。
  var candidateEl = document.getElementById("candidate");
  var candidateState = document.getElementById("candidate-state");
  var candidateEmpty = document.getElementById("candidate-empty");  // S18 D5
  var candidateBranch = document.getElementById("candidate-branch");
  var candidateStat = document.getElementById("candidate-stat");
  var candidateError = document.getElementById("candidate-error");
  var candidateOpen = document.getElementById("candidate-open");
  var candidateApprove = document.getElementById("candidate-approve");
  var candidateReject = document.getElementById("candidate-reject");
  var candidateReason = document.getElementById("candidate-reason");
  var candidateReasonNote = document.getElementById("candidate-reason-note");
  var candidateRejectReason = document.getElementById("candidate-reject-reason");
  // 变更收件箱（S12）：所有用户数据仍走 textContent，不使用 HTML 注入。
  var inboxEl = document.getElementById("inbox");
  var inboxState = document.getElementById("inbox-state");
  var inboxFilter = document.getElementById("inbox-filter");
  var inboxList = document.getElementById("inbox-list");
  var inboxError = document.getElementById("inbox-error");
  var INBOX_HINT = "选择一个仓库查看它的待审变更";
  var INBOX_ERROR_FALLBACK = "读取收件箱失败";
  var inboxRequestToken = 0;      // 切仓库/筛选竞态：旧回包一律丢弃
  var CANDIDATE_HINT = "还没有候选";
  var currentCandidate = null;    // 当前展示的候选载荷（candidate.list 的条目）
  var TASK_HINT = "选择一个 Bot 后派活";
  var TASK_ERROR_FALLBACK = "派活失败";
  var currentTaskId = null;       // 卡片正在跟踪的任务（evt 只认这个 id）
  var taskBusy = false;           // 派活请求在途：按钮置灰（回包即恢复）
  // 任务状态 → 状态行文案。evt 与应答共用这一张表；表外状态按原样显示（向前兼容）。
  var TASK_STATE_TEXT = {
    queued: "排队中",
    running: "运行中",
    succeeded: "已完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "被打断（内核重启过，确认后可重跑）"
  };

  // -------------------------------------------------------------------------
  // U01a · chat-first shell：左栏三段 + 选择模型（规格 docs/design/issues/U01a-shell-rail.md）。
  //
  // 四条纪律（改之前先读规格）：
  //   1. **数据只走 WS 帧**：bot.list（无 repoId = 全局名册）/ folder.list /
  //      group.list / repo.list。本段不读 git、不开 HTTP、不编造行。
  //   2. **显隐只由属性决定**：段上 data-state、主区 data-view、仓库视图 data-tab；JS 不碰
  //      style.display（T8）。空态只在真的拿到空数组时出现；断连永远是「已断开：…未知」。
  //   3. **折叠是类开关**：.bot-folder.closed 由 CSS 过渡（220ms / cubic-bezier(.2,.8,.2,1)），
  //      不在 JS 里写 max-height，否则动画就成了两套实现。
  //   4. **折叠状态是视图偏好**：顺序由服务端（folder.position）决定，折叠集合存在本地键
  //      postel.rail.folders 里；localStorage 不可用时降级为「全展开」，绝不抛出去。
  // -------------------------------------------------------------------------
  var RAIL_STORAGE_KEY = "postel.rail.folders";   // 规格 D5
  // U10 / U01a-S23：左栏收起是**视图偏好**，与分组折叠存在同一个地方（localStorage）；
  // 服务端只有 `settings.theme` 一个外观键，没有 rail 键，所以这里不发明一个服务端帧。
  var RAIL_COLLAPSE_KEY = "postel.rail.collapsed";
  var railEl = document.getElementById("rail");
  var railToggle = document.getElementById("rail-collapse");

"""


TRANSPORT: Final = """\
  // 「怎么办」提示：只在需要人工介入时出现（端口变了 / 内核没起来），连上就清掉。
  var noteEl = document.getElementById("note");
  function setNote(text) { noteEl.textContent = text; noteEl.style.display = text ? "" : "none"; }

  function clearTimers() {
    if (beatTimer) { clearInterval(beatTimer); beatTimer = null; }
    if (connectTimer) { clearTimeout(connectTimer); connectTimer = null; }
  }

  // S18 D6：两种断法文案不同。`unreachable` = 连不上（握手超时 / 端口变了 / 内核没起），
  // 其余 = 连上之后掉的。都保留「已断开」字样（S2/S3 的既有断言按它匹配）。
  var UNREACHABLE_TEXT = "已断开 · 内核不可达";
  var UNREACHABLE_HINT = "内核不可达：确认内核进程还在，然后点「重连」。";
  var DROPPED_HINT = "连接断了：内核可能已退出，点「重连」再试。";

  function fail(reason) {    // 唯一的「向下」出口：三态里只有已断开是终态
    clearTimers();
    socket = null;
    pending = {};            // 断连后没人会回这些包了，别让回调永远挂着
    bindPending = false;
    if (reason === "unreachable") { setState("disconnected", UNREACHABLE_TEXT, UNREACHABLE_HINT); }
    else { setState("disconnected", "已断开", DROPPED_HINT); }
  }

  function send(method, params) {
    if (!socket || socket.readyState !== 1) { return null; }
    var id = "c" + (++seq);
    try { socket.send(JSON.stringify({ type: "req", id: id, method: method, params: params })); }
    catch (e) { return null; }
    return id;
  }

  // 一次带回调的请求：成功回调拿 `data`，失败回调拿**错误码**（不拿 message → 07 §1.3）
  function request(method, params, done) {
    var id = send(method, params);
    if (id === null) { return null; }
    pending[id] = done;
    return id;
  }

  function onMessage(ev) {
    var frame;
    try { frame = JSON.parse(ev.data); } catch (e) { return; }
    // U01c：左栏的状态点先吃一口 run 事件（**不 return**）。必须放在会话渲染器之前：
    // 打开着的那一路 `onChatEvent` 会认领并 return，左栏就再也拿不到这个回合了。
    if (frame && frame.type === "evt"
        && (frame.topic === "run.started" || frame.topic === "run.updated")) {
      railNoteRun(frame.topic, frame.data);
    }
    // U02：会话 topic（thread.message.* / run.* / agent.tool.* / approval.* / workspace.updated）
    // 先给会话渲染器，认领了就结束（它只处理**当前**打开的三个会话之一）。
    if (frame && frame.type === "evt" && typeof onChatEvent === "function"
        && onChatEvent(frame)) {
      return;
    }
    // 订阅推送（S10 D11）：evt 不带 id，不进 pending 配对，按 topic 分发。
    if (frame && frame.type === "evt" && frame.topic === "task.updated") {
      onTaskUpdated(frame.data);
      // U06：派活条也吃同一个 topic（它的 task id 是内核应答给的，不是页面造的）。
      if (typeof ixOnTaskEvent === "function") { ixOnTaskEvent(frame.data); }
      return;
    }
    if (frame && frame.type === "evt" && frame.topic === "candidate.proposed") {
      onCandidateProposed(frame.data);
      return;
    }
    // U04-S06：候选状态一变，PR 页与 tab 计数跟着变（不刷新页面、不重放整个仓库）。
    if (frame && frame.type === "evt" && frame.topic === "candidate.updated"
        && typeof u04OnCandidateUpdated === "function") {
      u04OnCandidateUpdated();
    }
    if (frame && frame.type === "evt" && frame.topic === "candidate.updated") {
      if (currentCandidate
          && String(frame.data && frame.data.candidateId)
         === String(currentCandidate.candidateId)) {
        loadCandidate(String(currentCandidate.taskId || ""));
      }
      loadInbox();
      return;
    }
    // 心跳回包：证明内核在做帧往返，而不只是 TCP 还开着
    if (frame && frame.id === awaitingBeatId) {
      awaitingBeatId = null;
      if (statusEl.dataset.state !== "connected") { setState("connected", "已连接"); }
      return;
    }
    if (!frame || frame.type !== "res" || !frame.id || !pending[frame.id]) { return; }
    var done = pending[frame.id];
    delete pending[frame.id];
    if (frame.ok) {
      var result = frame.result || {};
      done(null, result.data);
    } else {
      var code = (frame.error && frame.error.code) || "INTERNAL";
      // U27: the server's static validation sentence is an optional **third** argument. Existing
      // callbacks ignore it; the settings dialog shows it for a refused save (a clear range
      // error instead of the generic code text). The code stays the branch key — never branch on
      // the message. It is kernel-authored and never echoes user input (05 §4.2), rendered with
      // textContent only.
      var detail = frame.error && typeof frame.error.message === "string"
        ? frame.error.message : "";
      done(String(code), null, detail);
    }
  }

  function startHeartbeat() {
    if (beatTimer) { clearInterval(beatTimer); }
    beatTimer = setInterval(function () {
      if (!socket || socket.readyState !== 1) { return; }
      if (awaitingBeatId) { fail(); return; }   // 上一拍没回：判死（内核多半被杀了）
      awaitingBeatId = send("system.echo", { t: Date.now() });
    }, HEARTBEAT_INTERVAL_MS);
  }

  // 页面里内嵌的 ticket 是一次性的：连过一次就作废。重连必须重新拿一个页面（`/` 不需要
  // 凭据，每次渲染签发新 ticket）。取不到说明内核可能还没起来，就保持「已断开」。
  function freshTicket() {
    return fetch("/api/where", { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) { throw new Error("HTTP " + r.status); }
        return r.json();
      })
      .then(function (w) {
        // 这是 HTTP 路由，回**裸对象**（与 `/api/health` 一致，不套帧包络 {data,seq}）
        if (!w || !w.port || !w.wsPath) { throw new Error("where 响应不完整"); }
        // 端口变了 → 现在答话的是**另一个**内核，本页面的旧地址已经没用了。
        // 浏览器没有途径自动发现新端口（那是服务发现的活，S2 不做），所以如实报断。
        if (String(w.port) !== location.port) { throw new Error("PORT_CHANGED"); }
        metaPath.content = w.wsPath;
        return fetch("/", { cache: "no-store" }).then(function (r) {
          if (!r.ok) { throw new Error("HTTP " + r.status); }
          return r.text();
        });
      })
      .then(function (page) {
        var doc = new DOMParser().parseFromString(page, "text/html");
        var t = doc.querySelector('meta[name="postel-handshake"]');
        if (!t || !t.content) { throw new Error("页面缺少 ticket"); }
        return t.content;
      });
  }

  function connect(ticket) {
    clearTimers();
    setState("reconnecting", "重连中");
    // 内核只绑 127.0.0.1 且只讲 ws://（05 §1.1）；https/wss 是将来远程访问隧道的事，
    // 本刀不写那条从未执行过的分支。
    var url = "ws://" + location.host + metaPath.content + "?ticket=" + encodeURIComponent(ticket);
    var ws;
    try { ws = new WebSocket(url); }
    catch (e) { fail("unreachable"); return; }
    socket = ws;
    connectTimer = setTimeout(function () {
      if (socket === ws && ws.readyState === 0) { fail("unreachable"); }
    },
                              CONNECT_TIMEOUT_MS);
    ws.onopen = function () {
      if (connectTimer) { clearTimeout(connectTimer); connectTimer = null; }
      awaitingBeatId = null;
      setNote("");
      setState("connected", "已连接");
      subscribeTopics();  // S10 D11：先订阅再干活，否则第一批 evt 会漏
      startHeartbeat();
      // U02：重连后补齐会话（thread.subscribe + thread.read 按 seq 拉漏掉的那段，规格 D8）；
      // 没有会话就重新解析（thread.list/thread.create）。`selection` 是重放用的唯一键。
      if (selection && chatSurface && chatSurface.threadId) { resyncChat(chatSurface); }
      else if (selection) { chatOpenForSelection(); }
      restoreInterruptedTask();  // S15：内核重启过？把上次被中断的任务找回来明示
    };
    ws.onmessage = onMessage;
    ws.onclose = function () { if (socket === ws) { fail(); } };
    ws.onerror = function () { if (socket === ws) { fail(); } };
  }

  function reconnect() {
    if (socket) { return; }   // 已经在连 / 已连上就忽略
    button.disabled = true;
    setState("reconnecting", "重连中");   // 取新页面要时间，别让灯停在红
    clearTimers();
    setTimeout(function () {
      freshTicket().then(connect).catch(function () {
        // 不重载页面：端口变了的话重载也还是旧地址，只会骗人。
        fail("unreachable");
        setNote("内核已换端口或未启动，请从启动它的终端重新打开地址");
      });
    }, RECONNECT_DELAY_MS);
  }

  button.addEventListener("click", reconnect);
  bindForm.addEventListener("submit", function (ev) { ev.preventDefault(); submitBind(); });
  diffForm.addEventListener("submit", function (ev) { ev.preventDefault(); submitDiff(); });
  // S9：检测是显式按钮（起进程的事不该被回车或页面加载偷偷触发）。
  agentDetect.addEventListener("click", detectAgent);
  // S10：派活走 <form>（回车 = 点「派活」）；取消是显式按钮（打断会话不该被回车触发）。
  taskForm.addEventListener("submit", function (ev) { ev.preventDefault(); submitTask(); });
  taskCancel.addEventListener("click", cancelTask);
  // S15：重跑是显式按钮（读 prompt → 新建任务），绝不绑在加载/事件回调上。
  taskRerun.addEventListener("click", rerunTask);
  // S11：查看差异是显式按钮（不是回车提交）；渲染件复用 S5 的 #diff 面板。
  candidateOpen.addEventListener("click", openCandidateDiff);
  // S13：审核是显式按钮；终态由 CSS 隐藏，服务端是状态机的真正守门人。
  candidateApprove.addEventListener("click", function () { submitReview("approve"); });
  candidateReject.addEventListener("click", function () { submitReview("reject"); });
  // S12：筛选改变 = 重发 candidate.list（服务端筛，不在客户端挑）；竞态靠 token。
  inboxFilter.addEventListener("change", loadInbox);
  // S7：分配走 <form>（回车与点按钮同一条路径）；回收是显式按钮（删目录不该被回车触发）。
  workspaceForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    submitWorkspace();
  });
  workspaceRelease.addEventListener("click", releaseWorkspace);
  // S8：新建走 <form>（回车 = 点「创建」）；Escape 收表单（焦点回到「新建 Bot」）；
  // 改权限挂在下拉的 change 上——选完即提交，没有第二个按钮可以忘点。
  botNew.addEventListener("click", openBotCreate);
  botCreateForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    submitBotCreate();
  });
  botCreateCancel.addEventListener("click", function () { closeBotCreate(); });
  // Escape 绑在 **document** 上，不是绑在 form 上：提交时按钮会被 `disabled`（防连点），
  // 而"正在聚焦的元素被禁用"会把焦点丢回 body —— 绑在 form 上的 keydown 就再也收不到了
  // （真实浏览器验收当场抓到这个，见 06-pitfalls T41）。守卫是"表单开着才管"。
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !botCreateForm.hidden) {
      ev.preventDefault();
      closeBotCreate();
    }
  });
  charterPermission.addEventListener("change", submitPermissionChange);
  // 断连期间**不自动重连**（禁止事项：不得静默重试而不改 UI 状态），只如实显示「已断开」。
"""


TAIL: Final = """\
  connect(metaTicket ? metaTicket.content : "");
}());
</script>
</body>
</html>
"""
