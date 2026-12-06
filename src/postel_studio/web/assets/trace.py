"""U21b · 轨迹面板：一个 Bot 的回合列表 + 逐步骤时间线 + JSONL 导出。

由 `sections.py` 拼进页面：`STYLE` 紧跟 `shell.HEAD`（浏览器在 `</head>` 之后遇到 `<style>`
会按 `in head` 规则处理，所以样式**不必**改 `shell.py`），`SCRIPT` 在 `chat.SCRIPT` 之后、
`boot.TAIL` 之前（同一段 IIFE，函数声明提升，顺序不影响调用）。

规格：`docs/design/issues/U21b-trajectory-ui.md`。四条纪律：

1. **数据只走帧**：`trajectory.list` / `trajectory.get` / `trajectory.export`。页面不拼流程、
   不猜步骤、不从会话流偷内容（会话流是另一套投影）。
2. **每个 step 一行，一种 kind 一种画法**（规格 §2）；**表外的 kind 也要出现**，用它自己的
   `type` 当标题（§3）——"不认识就跳过"正是 `thinking.delta` 1 304 行没人看见的原因。
3. **思考默认收起**、回答收起时给前 200 字（§2）。收起/展开用原生 `<details>`，没有第二份
   展开状态。
4. **诚实态**（§7）：没回合、`input: null`、空步骤、帧错误各说各的话；导出被截断时在用户
   看得见的地方说一次，不静默。
"""

from __future__ import annotations

from typing import Final

STYLE: Final = """\
<style>
  /* U21b · 轨迹面板。只加类，不加 id；颜色一律取已有语义 token（规格 §7 / U09-S20 的同一口径）。
     仍然不引入前端构建链：这一段就是页面里第二块样式，收在 `.tr-*` 命名空间里。 */
  .tr-runs { display: flex; flex-direction: column; }
  .tr-run { display: flex; align-items: baseline; gap: 8px; width: 100%; padding: 7px 6px;
    border: 0; border-top: 1px solid var(--rk-border); background: none; color: var(--rk-fg);
    font: inherit; font-size: 12px; line-height: 17px; text-align: left; cursor: pointer; }
  .tr-run:first-child { border-top: 0; }
  .tr-run:hover { background: var(--field); }
  .tr-run[aria-pressed="true"] { background: var(--field-alt); }
  .tr-run .nm { flex: none; font-weight: 500; }
  .tr-run .meta { min-width: 0; flex: 1; color: var(--rk-muted-fg); font-size: 10.5px;
    font-family: var(--rk-mono, var(--mono)); overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .tr-state { flex: none; padding: 0 6px; border-radius: 999px; font-size: 10px; line-height: 16px;
    border: 1px solid var(--rk-border); color: var(--rk-muted-fg); }
  .tr-state[data-state="done"] { color: var(--ok); border-color: var(--ok); }
  .tr-state[data-state="failed"] { color: var(--danger); border-color: var(--danger); }
  .tr-state[data-state="cancelled"], .tr-state[data-state="interrupted"] { color: var(--warn);
    border-color: var(--warn); }
  .tr-state[data-state="running"], .tr-state[data-state="waiting_approval"] { color: var(--link);
    border-color: var(--link); }
  .tr-status { padding: 8px 6px; font-size: 11.5px; color: var(--rk-muted-fg); }
  .tr-status[data-kind="error"] { color: var(--danger-text); }
  .tr-group { margin: 6px 0 10px; }
  .tr-group-h { display: flex; align-items: baseline; gap: 8px; padding: 4px 0;
    border-bottom: 1px dashed var(--rk-border); font-size: 11px; color: var(--rk-muted-fg); }
  .tr-group-h .meta { margin-left: auto; font-family: var(--rk-mono, var(--mono));
    font-size: 10px; }
  .tr-step { border-top: 1px solid var(--rk-border); padding: 3px 0; }
  .tr-step:first-of-type { border-top: 0; }
  .tr-step > summary { display: flex; align-items: baseline; gap: 8px; cursor: pointer;
    font-size: 12px; line-height: 18px; padding: 3px 0; list-style-position: inside; }
  .tr-step > summary::-webkit-details-marker { color: var(--rk-muted-fg); }
  .tr-step-t { flex: none; font-weight: 500; }
  .tr-step-meta { flex: none; color: var(--rk-muted-fg); font-size: 10.5px;
    font-family: var(--rk-mono, var(--mono)); }
  .tr-step-peek { min-width: 0; flex: 1; color: var(--rk-muted-fg); font-size: 11px;
    white-space: pre-wrap; overflow-wrap: anywhere; }
  .tr-pre { margin: 4px 0 8px; padding: 8px 10px; border: 1px solid var(--rk-border);
    border-radius: 8px; background: var(--rk-card-2, var(--field-alt));
    color: var(--rk-fg); font-family: var(--rk-mono, var(--mono)); font-size: 11px;
    line-height: 16px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 280px;
    overflow: auto; }
  /* 思考行**看起来**就是另一种东西：左侧一条强调边 + 斜体标签。不是同一行的换色。 */
  .tr-step[data-step-type="thinking.delta"] { border-left: 2px solid var(--link);
    padding-left: 8px; margin-left: -2px; }
  .tr-step[data-step-type="thinking.delta"] .tr-step-t { font-style: italic; color: var(--link); }
  .tr-step[data-step-type="tool.done"] .tr-step-t[data-ok="0"],
  .tr-step[data-step-type="tool.started"] .tr-step-t[data-ok="0"] { color: var(--danger-text); }
  .tr-badge { flex: none; padding: 0 5px; border-radius: 4px; font-size: 9.5px;
    line-height: 14px; border: 1px solid var(--rk-border); color: var(--rk-muted-fg); }
  .tr-export { flex: none; margin-left: auto; padding: 2px 10px; border-radius: 999px;
    border: 1px solid var(--rk-border); background: none; color: var(--rk-fg);
    font: inherit; font-size: 11px; cursor: pointer; }
  .tr-export:hover { border-color: var(--line-hover); }
  .tr-export:disabled { opacity: .5; cursor: progress; }
</style>
"""


SCRIPT: Final = """\
  // =========================================================================
  // U21b · 轨迹面板（规格 docs/design/issues/U21b-trajectory-ui.md）
  // -------------------------------------------------------------------------
  // 四条纪律见模块 docstring。这里只补两条实现上的：
  //   1. **一个 loader 一个 token**：迟到回包不画到别人的 Bot / 别的回合上（U06 同一条）。
  //   2. **只写 textContent**：模型输出（回答、思考、工具结果）是**不可信文本**，一律不碰
  //      HTML 字符串接口（U02 的同一精神；`tests/test_diff.py` 全页扫那个词）。
  // =========================================================================
  var TRACE_PAGE = 100;              // trajectory.list 的 caps：一页最多 100 个回合
  var TRACE_ANSWER_CHARS = 200;      // 回答行收起时显示的字数（规格 §2）
  var TRACE_LINE_CHARS = 120;        // 工具入参 / 结果第一行的字数
  var TRACE_JSON_CHARS = 400;        // 表外步骤的载荷首行字数
  // 本页认识的步骤种类（规格 §3）。与 `runtime/events.py` 的 EVENT_TYPES + 两个合成种类**对表**：
  // `tests/test_u21b_trajectory.py` 会拿 Python 那张闭表来比，少一种就红——所以这张表不是装饰，
  // 它是"内核加了事件而页面没表态"的报警器。表外的种类仍然会渲染（trGenericRow）。
  var TRACE_STEP_KINDS = [
    "run.started", "text.delta", "text.done", "thinking.delta", "turn.started", "turn.done",
    "tool.started", "tool.updated", "tool.done", "ask", "usage", "checkpoint",
    "subagent.started", "subagent.done", "run.done", "run.error", "run.cancelled",
    "model.request", "model.response"
  ];
  // run 状态 → 胶囊文案（表外的值原样显示，绝不猜成"完成"）。
  var TRACE_RUN_STATE = {
    queued: "排队中", running: "运行中", waiting_approval: "等待评审", done: "完成",
    failed: "失败", cancelled: "已停止", interrupted: "已中断"
  };
  // 步骤种类 → 行标签。没登记的走 trGenericRow，标签就是种类原文。
  var TRACE_KIND_LABEL = {
    "model.request": "输入", "model.response": "输出", "text.delta": "回答", "text.done": "回答",
    "thinking.delta": "思考", "tool.started": "工具", "tool.updated": "工具", "tool.done": "工具",
    ask: "审批", usage: "用量", "turn.done": "回合", checkpoint: "检查点",
    "subagent.started": "子代理", "subagent.done": "子代理", "run.done": "结束",
    "run.error": "错误", "run.cancelled": "已取消"
  };
  // 审批决定 → 行文案（`approvals.decision` 只有 allow / deny，见 R05）。
  var TRACE_DECISION_TEXT = { allow: "已允许", deny: "已拒绝" };

  var trState = {
    botId: "", pane: null, runs: [], nextCursor: null, selected: "", steps: null,
    stepsError: null, input: undefined, runState: "", listToken: 0, stepToken: 0,
    nodes: null, listError: null, loadingMore: false, loading: false
  };

  function renderTracePane(surface, bot, pane) {
    pane.textContent = "";
    if (!bot) {
      var none = panelCard(pane, "轨迹");
      emptyCard(none, "Bot 已不在名册里", "名册里找不到这个 Bot，轨迹无法查询。");
      return;
    }
    if (trState.botId !== String(bot.botId)) {
      // 换了 Bot：旧回合、旧步骤一行都不留（否则会拿 A 的轨迹假装是 B 的）。
      trState = {
        botId: String(bot.botId), pane: pane, runs: [], nextCursor: null, selected: "",
        steps: null, stepsError: null, input: undefined, runState: "", listToken: 0,
        stepToken: 0, nodes: null, listError: null, loadingMore: false, loading: false
      };
    }
    trState.pane = pane;
    var listCard = trCard(pane, "回合", "trajectory.list");
    var exportBtn = document.createElement("button");
    exportBtn.type = "button";
    exportBtn.className = "tr-export";
    exportBtn.textContent = "导出 JSONL";
    exportBtn.title = "导出这个 Bot 的轨迹（最近 20 个回合，含输入快照）";
    exportBtn.addEventListener("click", function () { trExport(bot, exportBtn); });
    listCard.head.appendChild(exportBtn);
    var runsBox = document.createElement("div");
    runsBox.className = "tr-runs";
    listCard.body.appendChild(runsBox);
    var status = document.createElement("div");
    status.className = "tr-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    listCard.body.appendChild(status);
    var moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "rkb-more";
    moreBtn.textContent = "载入更早的回合";
    moreBtn.hidden = true;
    moreBtn.addEventListener("click", function () { trLoadMore(); });
    listCard.body.appendChild(moreBtn);

    var stepCard = trCard(pane, "这次运行看到了什么", "trajectory.get");
    var stepsBox = document.createElement("div");
    stepCard.body.appendChild(stepsBox);

    trState.nodes = {
      runs: runsBox, status: status, more: moreBtn, steps: stepsBox, export: exportBtn
    };
    if (!socket || socket.readyState !== 1) {
      trPaintRuns();
      trPaintSteps();
      trSetStatus("内核未连接：轨迹读不到，导出也不可用", "error");
      exportBtn.disabled = true;
      return;
    }
    trLoadRuns(false);
  }

  // 卡片：与 panelCard 同一套 class，但把 header 也交回去（导出按钮要挂在标题行上）。
  function trCard(host, title, sub) {
    var card = document.createElement("div");
    card.className = "rkb-card";
    var head = document.createElement("div");
    head.className = "rkb-card-h";
    head.textContent = title;
    var subEl = document.createElement("span");
    subEl.className = "subc";
    subEl.textContent = sub || "";
    head.appendChild(subEl);
    var body = document.createElement("div");
    body.className = "rkb-card-b";
    card.appendChild(head);
    card.appendChild(body);
    host.appendChild(card);
    return { card: card, head: head, sub: subEl, body: body };
  }

  function trSetStatus(text, kind) {
    if (!trState.nodes) { return; }
    trState.nodes.status.textContent = text || "";
    trState.nodes.status.dataset.kind = kind || "note";
  }

  function trLoadRuns(append) {
    var token = ++trState.listToken;
    var botId = trState.botId;
    var params = { botId: botId, limit: TRACE_PAGE };
    if (append && trState.nextCursor) { params.cursor = trState.nextCursor; }
    trSetStatus(append ? "载入更早的回合…" : "读取回合…", "note");
    trState.loading = true;
    trPaintRuns();
    request("trajectory.list", params, function (err, data) {
      if (token !== trState.listToken || !trState.nodes) { return; }
      trState.loading = false;
      if (err) {
        trState.listError = err;
        if (!append) { trState.runs = []; trState.nextCursor = null; trState.selected = ""; }
        trSetStatus("读不到轨迹：" + errorText(err), "error");
        trState.nodes.more.hidden = true;
        trState.loadingMore = false;
        trState.nodes.more.textContent = "载入更早的回合";
        trPaintRuns();
        trPaintSteps();
        return;
      }
      var page = Array.isArray(data && data.runs) ? data.runs : [];
      trState.listError = null;
      trState.runs = append ? trState.runs.concat(page) : page;
      trState.nextCursor = (data && data.nextCursor) || null;
      trState.loadingMore = false;
      trState.nodes.more.textContent = "载入更早的回合";
      trState.nodes.more.hidden = !trState.nextCursor;
      trSetStatus("", "note");
      if (!trState.runs.length) {
        trState.selected = "";
        trState.steps = null;
        trState.input = undefined;
      } else {
        // 选中项还在就留着；不在（换了 Bot / 这一页被刷掉）就选最新的一条。
        var keep = false;
        for (var i = 0; i < trState.runs.length; i++) {
          if (String(trState.runs[i].runId) === trState.selected) { keep = true; }
        }
        if (!keep) { trState.selected = String(trState.runs[0].runId); trState.steps = null; }
      }
      trPaintRuns();
      if (trState.selected) { trLoadSteps(trState.selected); } else { trPaintSteps(); }
    });
  }

  function trLoadMore() {
    if (trState.loadingMore || !trState.nextCursor) { return; }
    trState.loadingMore = true;
    trState.nodes.more.textContent = "载入中…";
    trLoadRuns(true);
  }

  function trSelectRun(runId) {
    if (String(runId) === trState.selected && trState.steps) { return; }
    trState.selected = String(runId);
    trState.steps = null;
    trState.stepsError = null;
    trState.input = undefined;
    trPaintRuns();
    trPaintSteps();
    trLoadSteps(trState.selected);
  }

  function trLoadSteps(runId) {
    var token = ++trState.stepToken;
    request("trajectory.get", { runId: runId }, function (err, data) {
      if (token !== trState.stepToken || String(trState.selected) !== String(runId)) { return; }
      if (err) {
        trState.stepsError = err;
        trState.steps = [];
        trState.input = undefined;
        trPaintSteps();
        return;
      }
      trState.stepsError = null;
      trState.steps = Array.isArray(data && data.steps) ? data.steps : [];
      trState.input = data ? data.input : null;
      trState.runState = data ? String(data.state || "") : "";
      trPaintSteps();
    });
  }

  function trPaintRuns() {
    if (!trState.nodes) { return; }
    var host = trState.nodes.runs;
    host.textContent = "";
    if (trState.loading || trState.listError) { return; }
    for (var i = 0; i < trState.runs.length; i++) {
      var run = trState.runs[i];
      var row = document.createElement("button");
      row.type = "button";
      row.className = "tr-run";
      row.dataset.runId = String(run.runId || "");
      row.setAttribute("aria-pressed", String(run.runId) === trState.selected ? "true" : "false");
      var state = document.createElement("span");
      state.className = "tr-state";
      state.dataset.state = String(run.state || "");
      // 表外的状态**原样**显示：不翻译成"完成"是这一页的底线（规格 §7）。
      state.textContent = TRACE_RUN_STATE[run.state] || String(run.state || "未知");
      var name = document.createElement("span");
      name.className = "nm";
      name.textContent = String(run.model || "（没有模型）");
      var meta = document.createElement("span");
      meta.className = "meta";
      meta.textContent = trRunMeta(run);
      row.appendChild(state);
      row.appendChild(name);
      row.appendChild(meta);
      row.addEventListener("click", (function (id) {
        return function () { trSelectRun(id); };
      })(String(run.runId || "")));
      host.appendChild(row);
    }
    if (!trState.runs.length) {
      var empty = document.createElement("div");
      empty.className = "rkb-empty";
      var t = document.createElement("div");
      t.className = "t2";
      t.textContent = "这个 Bot 还没有回合";
      empty.appendChild(t);
      empty.appendChild(document.createTextNode(
        "发一条消息之后，这里会出现它看到了什么、想了什么、做了多少。"));
      host.appendChild(empty);
    }
  }

  function trRunMeta(run) {
    var parts = [];
    var prompt = Number(run.promptTokens || 0);
    var completion = Number(run.completionTokens || 0);
    var cached = Number(run.cachedTokens || 0);
    var tokens = prompt + "+" + completion + " tok";
    if (cached > 0) { tokens += "（缓存 " + cached + "）"; }
    parts.push(tokens);
    parts.push(Number(run.stepCount || 0) + " 步");
    // `startedAt` 可为 null（排队中被取消的 run）：没有时间就**不写**时间，不用 0 假装"刚刚"。
    if (run.startedAt !== null && run.startedAt !== undefined) {
      parts.push(relativeTime(Number(run.startedAt), Date.now()));
    }
    parts.push(String(run.threadKind || "bot"));
    return parts.join(" · ");
  }

  function trPaintSteps() {
    if (!trState.nodes) { return; }
    var host = trState.nodes.steps;
    host.textContent = "";
    if (!trState.selected) {
      emptyCard(host, "", "选一个回合，看它看到了什么、想了什么、做了多少。");
      return;
    }
    if (trState.stepsError) {
      emptyCard(host, "读不到这次运行的步骤", errorText(trState.stepsError));
      return;
    }
    if (trState.steps === null) {
      emptyCard(host, "", "读取步骤…");
      return;
    }
    // 快照缺失要说出来（老 run），而不是给一块空白面板（规格 §7）。
    if (trState.input === null) {
      var note = document.createElement("div");
      note.className = "tr-status";
      note.textContent = "这次运行没有输入快照（v14 之前的运行）：步骤还在，但看不到它收到过什么。";
      host.appendChild(note);
    }
    if (!trState.steps.length) {
      emptyCard(host, "这次运行没有留下步骤",
        "内核没有为这次运行记下任何事件，也没有输入快照；这不是读取失败。");
      return;
    }
    var groups = trGroupSteps(trState.steps);
    for (var g = 0; g < groups.length; g++) {
      host.appendChild(trGroup(groups[g]));
    }
  }

  // 按 `turn.started` 分组（规格 §2）：没有回合的步骤落进"运行开始时"——不是伪造一轮。
  function trGroupSteps(steps) {
    var groups = [{ turn: null, at: steps.length ? steps[0].at : null, steps: [] }];
    for (var i = 0; i < steps.length; i++) {
      var step = steps[i] || {};
      var payload = step.payload || {};
      if (step.type === "turn.started") {
        groups.push({ turn: payload.index, at: step.at, steps: [] });
        continue;
      }
      groups[groups.length - 1].steps.push(step);
    }
    return groups.filter(function (group) {
      return group.steps.length > 0 || group.turn !== null;
    });
  }

  function trGroup(group) {
    var box = document.createElement("div");
    box.className = "tr-group";
    var head = document.createElement("div");
    head.className = "tr-group-h";
    var title = document.createElement("span");
    title.textContent = group.turn === null
      ? "运行开始时" : ("第 " + (Number(group.turn) + 1) + " 轮");
    head.appendChild(title);
    if (group.at) {
      var when = document.createElement("span");
      when.className = "meta";
      when.textContent = dateTime(group.at);
      head.appendChild(when);
    }
    box.appendChild(head);
    // 连续的同种 delta 合成一行（规格 §2）：text.delta → 回答；thinking.delta → 思考。
    var buffer = null;
    var flush = function () {
      if (!buffer) { return; }
      if (buffer.kind === "text") { box.appendChild(trAnswerRow(buffer)); }
      else { box.appendChild(trThinkingRow(buffer)); }
      buffer = null;
    };
    for (var i = 0; i < group.steps.length; i++) {
      var step = group.steps[i] || {};
      var kind = String(step.type || "");
      if (kind === "text.delta" || kind === "text.done") {
        if (!buffer || buffer.kind !== "text") {
          flush();
          buffer = { kind: "text", parts: [], text: "" };
        }
        if (kind === "text.done") { buffer.text = String((step.payload || {}).text || ""); }
        else { buffer.parts.push(String((step.payload || {}).delta || "")); }
        buffer.at = step.at;
        continue;
      }
      if (kind === "thinking.delta") {
        if (!buffer || buffer.kind !== "thinking") {
          flush();
          buffer = { kind: "thinking", parts: [], text: "" };
        }
        buffer.parts.push(String((step.payload || {}).delta || ""));
        buffer.at = step.at;
        continue;
      }
      flush();
      if (kind === "turn.done") {
        box.appendChild(trTurnDoneRow(step));
        continue;
      }
      box.appendChild(trStepRow(step));
    }
    flush();
    return box;
  }

  // 每一种 kind 的画法（规格 §2）。**兜底不是例外**：表外的种类走 trGenericRow（§3）。
  function trStepRow(step) {
    var kind = String((step && step.type) || "");
    var payload = (step && step.payload) || {};
    if (kind === "model.request") { return trModelRequestRow(step); }
    if (kind === "model.response") { return trModelResponseRow(step); }
    if (kind === "tool.started" || kind === "tool.updated" || kind === "tool.done") {
      return trToolRow(step);
    }
    if (kind === "ask") { return trAskRow(step); }
    if (kind === "usage") { return trUsageRow(step); }
    if (kind === "run.error") { return trRunErrorRow(step); }
    // 其余（run.started / run.done / run.cancelled / checkpoint / subagent.* / 表外种类）
    // 一律通用渲染：标题是种类原文，正文是载荷 JSON——不认识也**看得见**。
    return trGenericRow(step, TRACE_KIND_LABEL[kind] || "", payload);
  }

  // 兜底渲染器（规格 §3）：标题就是 `type` 原文，一个字都不翻译——表外的种类也必须出现。
  function trGenericRow(step, gloss, payload) {
    var kind = String((step && step.type) || "（没有 type）");
    var parts = [];
    if (gloss && gloss !== kind) { parts.push(gloss); }
    // 本页没有登记的种类要说出来：它不是"另一种工具"，它是"内核发了、页面还不认识的步骤"。
    if (TRACE_STEP_KINDS.indexOf(kind) < 0) { parts.push("未登记的种类"); }
    var seq = trPayloadMeta(step);
    if (seq) { parts.push(seq); }
    var row = trDetailRow(kind, kind, parts.join(" · "), trJsonText(payload), true);
    var summary = row.querySelector("summary");
    if (step && step.synthetic && summary) {
      summary.appendChild(trBadge("合成"));
    }
    return row;
  }

  function trDetailRow(kind, label, meta, body, open) {
    var row = document.createElement("details");
    row.className = "tr-step";
    row.dataset.stepType = String(kind || "");
    if (open) { row.open = true; }
    var summary = document.createElement("summary");
    var title = document.createElement("span");
    title.className = "tr-step-t";
    title.textContent = label;
    summary.appendChild(title);
    if (meta) {
      var metaEl = document.createElement("span");
      metaEl.className = "tr-step-meta";
      metaEl.textContent = meta;
      summary.appendChild(metaEl);
    }
    row.appendChild(summary);
    if (body) {
      var pre = document.createElement("pre");
      pre.className = "tr-pre";
      pre.textContent = body;
      row.appendChild(pre);
    } else {
      // 没有正文的分支也必须有一个 body：空的 <details> 在收起时看不出可展开。
      var blank = document.createElement("div");
      blank.className = "tr-status";
      blank.textContent = "（这一步没有正文）";
      row.appendChild(blank);
    }
    return row;
  }

  function trBadge(text) {
    var badge = document.createElement("span");
    badge.className = "tr-badge";
    badge.textContent = text;
    return badge;
  }

  function trAnswerRow(buffer) {
    var text = buffer.text || buffer.parts.join("");
    var row = document.createElement("details");
    row.className = "tr-step";
    row.dataset.stepType = "text.delta";
    var summary = document.createElement("summary");
    var title = document.createElement("span");
    title.className = "tr-step-t";
    title.textContent = "回答";
    summary.appendChild(title);
    var meta = document.createElement("span");
    meta.className = "tr-step-meta";
    meta.textContent = (buffer.parts.length ? buffer.parts.length + " 片 · " : "")
      + text.length + " 字";
    summary.appendChild(meta);
    // 收起时给前 200 字（规格 §2）：用户不展开也知道它答了什么。
    var peek = document.createElement("span");
    peek.className = "tr-step-peek";
    peek.textContent = text.length > TRACE_ANSWER_CHARS
      ? text.slice(0, TRACE_ANSWER_CHARS) + "…" : text;
    summary.appendChild(peek);
    row.appendChild(summary);
    var pre = document.createElement("pre");
    pre.className = "tr-pre";
    pre.textContent = text;
    row.appendChild(pre);
    return row;
  }

  function trThinkingRow(buffer) {
    var text = buffer.parts.join("");
    var meta = (buffer.parts.length ? buffer.parts.length + " 片 · " : "")
      + text.length + " 字";
    var row = trDetailRow("thinking.delta", "思考", meta, text, false);
    return row;
  }

  function trModelRequestRow(step) {
    var p = (step && step.payload) || {};
    var parts = [];
    parts.push(String(p.provider || "（未知 provider）"));
    parts.push(String(p.model || "（未知 model）"));
    parts.push("工具 " + Number(p.toolCount || 0));
    parts.push("历史 " + Number(p.historyCount || 0) + " 条");
    var snapshot = trState.input && typeof trState.input === "object" ? trState.input : null;
    var extra = "";
    if (snapshot) {
      var bits = [];
      if (snapshot.reasoning_effort) { bits.push("推理档位 " + String(snapshot.reasoning_effort)); }
      if (snapshot.base_url_host) { bits.push(String(snapshot.base_url_host)); }
      if (snapshot.history && snapshot.history.chars !== undefined) {
        bits.push("历史正文 " + Number(snapshot.history.chars) + " 字");
      }
      if (bits.length) { extra = bits.join(" · "); }
      if (snapshot.truncated) {
        extra += (extra ? " · " : "") + "快照被截断：" + snapshot.truncated.join("、");
      }
    }
    return trDetailRow("model.request", "输入", parts.join(" · "),
      extra || "（快照里没有更多界面上要显示的字段）", true);
  }

  function trModelResponseRow(step) {
    var p = (step && step.payload) || {};
    var usage = p.usage || null;
    var parts = [];
    parts.push("完成 " + Number(p.completionChars || 0) + " 字");
    parts.push("结束原因 " + String(p.finishReason || "—"));
    if (usage) {
      parts.push("用量 " + Number(usage.promptTokens || 0) + "/"
        + Number(usage.completionTokens || 0) + "/" + Number(usage.cachedTokens || 0));
    } else {
      parts.push("用量 —（没有 usage 行）");
    }
    var label = p.turn === null || p.turn === undefined
      ? "输出" : ("第 " + (Number(p.turn) + 1) + " 轮输出");
    return trDetailRow("model.response", label, parts.join(" · "),
      trJsonText(p), true);
  }

  function trToolRow(step) {
    var p = (step && step.payload) || {};
    var state = String(p.state || "");
    var ok = state === "ok";
    var mark = ok ? "✓" : (state === "error" || state === "denied" ? "✗" : "…");
    var row = trDetailRow(String(step.type), String(p.name || "工具") + " " + mark,
      (TOOL_STATE_TEXT[state] || state || "（没有状态）")
        + (p.call_id ? " · " + String(p.call_id) : ""),
      trJsonText(p), true);
    var title = row.querySelector(".tr-step-t");
    if (title) { title.dataset.ok = ok ? "1" : "0"; }
    // 入参 / 结果的第一行放在收起态就能读到（规格 §2：ok/error + 结果第一行）。
    var summary = row.querySelector("summary");
    var first = trToolFirstLine(p);
    if (summary && first) {
      var peek = document.createElement("span");
      peek.className = "tr-step-peek";
      peek.textContent = first;
      summary.appendChild(peek);
    }
    return row;
  }

  function trToolFirstLine(p) {
    if (typeof p.output === "string" && p.output) { return trFirstLine(p.output); }
    if (p.result !== null && p.result !== undefined) { return trFirstLine(trJsonText(p.result)); }
    if (p.input !== null && p.input !== undefined) { return trFirstLine(trJsonText(p.input)); }
    return "";
  }

  function trAskRow(step) {
    var p = (step && step.payload) || {};
    var approval = (step && step.approval) || null;
    var decision = "还没有决定";
    if (approval) {
      if (approval.decision) {
        decision = TRACE_DECISION_TEXT[approval.decision] || String(approval.decision);
        if (approval.decidedBy) { decision += "（" + String(approval.decidedBy) + "）"; }
        if (approval.decidedAt) { decision += " · " + dateTime(approval.decidedAt); }
      } else if (!approval.approvalId) {
        decision = "还没有决定";
      } else {
        decision = "还没有决定（approvalId " + String(approval.approvalId) + "）";
      }
    } else if (p.approval_id) {
      decision = "还没有决定（approvalId " + String(p.approval_id) + "）";
    }
    var parts = ["工具 " + String(p.tool || "—"), "风险 " + String(p.risk || "—")];
    var label = "审批";
    var row = trDetailRow("ask", label, parts.join(" · ") + " · " + decision,
      String(p.question || "（没有问题正文）"), true);
    return row;
  }

  function trUsageRow(step) {
    var p = (step && step.payload) || {};
    var parts = ["prompt " + Number(p.prompt_tokens || 0),
      "completion " + Number(p.completion_tokens || 0),
      "cached " + Number(p.cached_tokens || 0)];
    if (p.cost_estimate !== null && p.cost_estimate !== undefined) {
      parts.push("成本 " + String(p.cost_estimate));
    }
    return trDetailRow("usage", "用量", parts.join(" · "), trJsonText(p), true);
  }

  function trTurnDoneRow(step) {
    var p = (step && step.payload) || {};
    var label = "第 " + (Number(p.index || 0) + 1) + " 轮结束";
    return trDetailRow("turn.done", label, "结束原因 " + String(p.finish_reason || "—"),
      trJsonText(p), true);
  }

  function trRunErrorRow(step) {
    var p = (step && step.payload) || {};
    var code = String(p.code || "");
    var text = RUN_ERROR_TEXT[code] || errorText(code) || code;
    return trDetailRow("run.error", "运行失败", code + " · " + text,
      String(p.message || "") || trJsonText(p), true);
  }

  function trPayloadMeta(step) {
    if (!step) { return ""; }
    if (step.synthetic) { return "合成 · 无行号"; }
    return step.seq === null || step.seq === undefined ? "" : "#" + String(step.seq);
  }

  function trJsonText(value) {
    try {
      return JSON.stringify(value, null, 2);
    } catch (e) {
      return "";   // 循环引用只可能来自页面自己造的对象，绝不吞掉整行
    }
  }

  function trFirstLine(text) {
    var line = String(text || "").split("\\n")[0];
    return line.length > TRACE_LINE_CHARS ? line.slice(0, TRACE_LINE_CHARS) + "…" : line;
  }

  function dateTime(epochSeconds) {
    var ms = Number(epochSeconds || 0) * 1000;
    if (!isFinite(ms) || ms <= 0) { return "—"; }
    try {
      return new Date(ms).toLocaleString();
    } catch (e) {
      return "—";
    }
  }

  // ---- 导出（规格 §5.4）：帧给正文，页面只负责把它交给浏览器的下载 ----
  function trExport(bot, button) {
    if (!socket || socket.readyState !== 1) {
      toast("内核未连接，导出不可用");
      return;
    }
    if (button && button.disabled) { return; }
    if (button) { button.disabled = true; }
    request("trajectory.export", { botId: String(bot.botId) }, function (err, data) {
      if (button) { button.disabled = false; }
      if (err) {
        // 失败就不下载：宁可没有文件，也不要一个看起来成功了的空文件。
        toast("导出失败：" + errorText(err));
        return;
      }
      var text = data && typeof data.jsonl === "string" ? data.jsonl : "";
      if (!text) {
        toast("导出失败：内核没有返回内容");
        return;
      }
      var name = "trajectory-" + trSlug(bot.name || bot.botId)
        + "-" + trStamp(data.from) + "-" + trStamp(data.to) + ".jsonl";
      trDownload(text, name);
      if (data.truncated) {
        var omitted = data.omitted || {};
        var steps = omitted.steps === null || omitted.steps === undefined
          ? "" : String(omitted.steps);
        var message = "导出被截断：省略 " + steps + " 步";
        if (omitted.runs === null || omitted.runs === undefined) {
          message += "；还有更早的回合没进去";
        } else if (Number(omitted.runs) > 0) {
          message += "；" + String(omitted.runs) + " 个回合没进去";
        }
        // 只报**帧给的**数：不在这里写死上限（那是第二份真相，契约在服务端；`omitted` 是它算的，
        // 文件末尾那行 `truncated` 里也有一份同样的账）。
        message += "（单次导出有上限，文件末尾的 truncated 行记着同一笔账）";
        toast(message);
      }
    });
  }

  function trDownload(text, filename) {
    var blob = new Blob([text], { type: "application/x-ndjson" });
    var url = URL.createObjectURL(blob);
    var link = document.createElement("a");
    // `setAttribute` 而不是 `.href =`：值是我们自己刚铸出来的 `blob:` URL（不是帧里的字符串），
    // 但仍走属性——全页**数据驱动**的 `.href` 只有 C05 的 allowlist 那一处，Q02 的扫描别被
    // 这里多开一个口子。
    link.setAttribute("href", url);
    link.download = filename;
    link.style.display = "none";
    document.body.appendChild(link);
    link.click();
    setTimeout(function () {
      if (link.parentNode) { link.parentNode.removeChild(link); }
      URL.revokeObjectURL(url);
    }, 0);
  }

  function trSlug(text) {
    var cleaned = String(text || "bot").replace(/[^A-Za-z0-9._-]+/g, "-");
    return cleaned || "bot";
  }

  function trStamp(value) {
    if (value === null || value === undefined) { return "all"; }
    var number = Number(value);
    return isFinite(number) ? String(Math.round(number)) : "all";
  }

"""

__all__ = ["SCRIPT", "STYLE"]
