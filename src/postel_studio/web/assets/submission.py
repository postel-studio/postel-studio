"""提交页（U05）的脚本。由 `assets.py` 按原有截面切开，逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

SCRIPT: Final = """\
  // =========================================================================
  // U05 · 提交页（规格 docs/design/issues/U05-submission-page.md）
  // -------------------------------------------------------------------------
  // 五条纪律：
  //   1. 一个提交页 = `submission.get` 的一次投影。每个写动作之后都**重读**（get + diff +
  //      submission.list），不做乐观本地状态（规格 D4）。刷新页面也走同一条读路径。
  //   2. 全量 / 增量都来自 `submission.diff`：增量带 `roundNo`，全量不带；第 1 轮的增量**就是**
  //      全量（V04 的语义），页面如实说明，而不是摆两个看起来不同其实相同的视图（Q7 / D2）。
  //   3. 集成拒绝是**数据**不是错误：`integrated:false` + `refusalCode` + `blockers` + `nextStep`，
  //      逐条渲染 blocker 的码与 detail，并且**不**把页面切成 merged（规格 D5）。
  //   4. 进不去的动作一律「禁用 + 同屏原因」（`title` + `#sub-decide-reason`），不静默置灰。
  //   5. 用户数据只进 textContent；补丁按行建节点，绝不拼 HTML（与 U02/U04 同一条纪律）。
  // =========================================================================
  var U05_ACTOR = "human:web-ui";     // M4 没有人的身份帧：如实显示这个字面量（规格 §4 偏差 3）
  var U05_ROUND_CAP = 10;             // doc 19 §3：第 10 轮后拒收（ROUNDS_EXCEEDED）
  var U05_DIFF_LINE_CAP = 400;        // 大补丁的渲染上限（内核另有 8 MiB 的 payload 上限）
  var U05_STATE_LABEL = {
    open: "待审", in_review: "评审中", changes_requested: "要求修改", accepted: "可集成",
    merged: "已集成", rejected: "已拒绝", abandoned: "已放弃"
  };
  var U05_STATE_CLASS = {
    open: "wait", in_review: "wait", changes_requested: "closed", accepted: "open",
    merged: "open", rejected: "closed", abandoned: "closed"
  };
  var U05_PULL_STATE = {
    open: "待审", in_review: "待审", accepted: "待审", changes_requested: "要求修改",
    merged: "已完成", rejected: "已完成", abandoned: "已完成"
  };
  var U05_DECISION_TEXT = {
    accepted: "通过", changes_requested: "要求修改", rejected: "拒绝"
  };
  var U05_NEXT_STEP = {
    rebase_and_resubmit: "让 Worker 在最新 main 上 rebase 后开新一轮",
    clean_checkout: "清理工作区后再试",
    human_review: "需要人工评审（受保护路径 / 自审）",
    none: "这一单不能再集成（状态不允许）"
  };
  // U31：远端评审的动作名与状态名（规格 docs/design/issues/U31-submit-review.md）。
  var U05_REMOTE_ACTIONS = [
    { event: "approve", label: "批准" },
    { event: "request_changes", label: "请求修改" },
    { event: "comment", label: "评论" }
  ];
  var U05_REMOTE_STATE = {
    approved: "已批准", changes_requested: "已要求修改", commented: "已评论",
    pending: "待定", dismissed: "已撤销"
  };
  var U05_REMOTE_NO_CAPABILITY = "这个适配器不暴露远端评审";
  var u05 = {
    id: "", detail: null, diff: null, mode: "delta", round: 1, diffMode: "delta",
    bots: {}, botsLoaded: false, workstream: null, worktree: null, audit: [],
    outcome: null, reply: null, token: 0, diffToken: 0, busy: false, active: false
  };
  // U31：远端评审块的 DOM（懒建，只在 GitHub 绑定时出现）与在途标记。
  var u05Remote = { nodes: null, busy: false };

  function u05El(id) { return document.getElementById(id); }
  function u05PullStateOf(submission) {
    return U05_PULL_STATE[String((submission || {}).state || "")] || "已完成";
  }
  function u05Set(id, hidden) {
    var node = u05El(id);
    if (node) { node.hidden = hidden === true; }
  }
  function u05Text(id, text) {
    var node = u05El(id);
    if (node) { node.textContent = text === undefined || text === null ? "" : String(text); }
  }
  function u05Short(sha) {
    var text = String(sha || "");
    return text ? text.slice(0, 7) : "—";
  }

  function u05PageState(state) {
    var node = u05El("pg-submission");
    if (node) { node.dataset.state = state; }
    u05Set("sub-skel", state !== "loading");
    u05Set("sub-empty", state !== "empty");
    u05Set("sub-layout", state !== "ready");
  }

  function u05BotsMap() {
    if (!u05.detail) { return {}; }
    return u05.bots || {};
  }
  function u05BotName(id) {
    var key = String(id || "");
    if (!key) { return ""; }
    var bot = u05.bots[key];
    return bot && bot.name ? String(bot.name) : key.slice(0, 10);
  }
  function u05BotColor(id) {
    var bot = u05.bots[String(id || "")];
    return bot && bot.color ? String(bot.color) : "#6A6BF5";
  }
  function u05WorkerId() {
    return u05.detail && u05.detail.submission ? String(u05.detail.submission.botId || "") : "";
  }
  function u05CurrentRound() {
    var rounds = u05.detail && Array.isArray(u05.detail.rounds) ? u05.detail.rounds : [];
    var best = 0;
    for (var i = 0; i < rounds.length; i++) {
      best = Math.max(best, u04Number(rounds[i].roundNo));
    }
    return best || 1;
  }
  function u05RoundRecord(no) {
    var rounds = u05.detail && Array.isArray(u05.detail.rounds) ? u05.detail.rounds : [];
    for (var i = 0; i < rounds.length; i++) {
      if (u04Number(rounds[i].roundNo) === u04Number(no)) { return rounds[i]; }
    }
    return null;
  }
  function u05OpenRound() {
    var record = u05RoundRecord(u05CurrentRound());
    return record && String(record.state || "") === "open" ? record : null;
  }
  function u05Comments() {
    var detail = u05.detail || {};
    var groups = Array.isArray(detail.comments) ? detail.comments : [];
    var out = [];
    for (var i = 0; i < groups.length; i++) {
      var rows = groups[i] && Array.isArray(groups[i].comments) ? groups[i].comments : [];
      for (var k = 0; k < rows.length; k++) {
        out.push({ roundNo: u04Number(groups[i].roundNo), comment: rows[k] });
      }
    }
    return out;
  }
  function u05IsReply(comment) {
    return /^回复/.test(String(comment && comment.body || ""));
  }

  // ---- 写动作的公共入口：一个动作期间所有按钮都禁用，避免两次点击两个帧 --------------
  function u05Busy(on) {
    u05.busy = on === true;
    u05RenderDecisions();
  }
  function u05ShowError(code) {
    var node = u05El("sub-error");
    if (!node) { return; }
    node.textContent = "";
    var span = document.createElement("span");
    span.textContent = "读取失败：" + errorText(String(code || "INTERNAL"));
    node.appendChild(span);
    var again = document.createElement("button");
    again.type = "button";
    again.textContent = "重试";
    again.addEventListener("click", function () { u05Load(); });
    node.appendChild(again);
    node.hidden = false;
  }
  function u05ClearError() {
    var node = u05El("sub-error");
    if (node) { node.hidden = true; node.textContent = ""; }
  }
  function u05Hint(text) { u05Text("sub-comment-hint", text || ""); }
  function u05Reason(text) {
    var node = u05El("sub-decide-reason");
    if (!node) { return; }
    node.textContent = text || "";
    node.hidden = !text;
  }

  // ---- 读：get 是主帧，其余四帧是它的补充（任何一个失败都不毁掉整页）-----------------
  function u05LoadBots(done) {
    if (!selectedRepoId) { if (done) { done(); } return; }
    if (u05.botsLoaded) { if (done) { done(); } return; }
    var token = u05.token;
    request("bot.list", { repoId: selectedRepoId }, function (err, rows) {
      if (token !== u05.token) { return; }
      u05.bots = {};
      if (!err && Array.isArray(rows)) {
        for (var i = 0; i < rows.length; i++) {
          var row = rows[i] || {};
          u05.bots[String(row.botId || "")] = {
            name: String(row.name || ""), color: String(row.color || ""),
            permission: String(row.permission || ""), deleted: Boolean(row.deletedAt)
          };
        }
      }
      u05.botsLoaded = !err;
      if (done) { done(); }
    });
  }

  function u05Load() {
    if (!u05.id) { u05PageState("empty"); return; }
    var token = ++u05.token;
    u05PageState("loading");
    u05ClearError();
    // 注意：这里**不**清集成结论块。写动作之后的重读（u05Reload）必须保留刚拿到的
    // 拒绝/成功结论；清它会让「拒绝被渲染」在下一页刷新里消失，看起来像什么都没发生。
    u05.reply = null;
    u05RenderReplyCtx();
    request("submission.get", { submissionId: u05.id }, function (err, data) {
      if (token !== u05.token) { return; }
      if (err) {
        u05.detail = null;
        u05PageState("idle");
        u05ShowError(err);
        return;
      }
      u05.detail = data || null;
      u05.round = u05CurrentRound();
      u05LoadBots(function () {
        if (token !== u05.token) { return; }
        u05RenderHead();
        u05RenderMeta();
        u05RenderPolicy();
        u05RenderThread();
        u05RenderChecks();
        u05RenderDecisions();
        u05PageState("ready");
        u05LoadDiff();
        u05LoadWorkstream(token);
        u05LoadWorktree(token);
        u05LoadAudit(token);
      });
    });
  }

  function u05Reload() {
    var keptReply = u05.reply;
    u05Load();
    u05.reply = keptReply;   // 写动作后的重读不该把正在写的回复上下文弄丢
    u05RenderReplyCtx();
    u05LoadPullsQuiet();
  }

  // PR 列表的计数属于同一个仓库：评审改了状态，列表与 tab 计数要跟着变（U05-S13）。
  function u05LoadPullsQuiet() {
    if (typeof u04LoadPulls === "function" && selectedRepoId) { u04LoadPulls(); }
  }

  function u05LoadWorkstream(token) {
    var detail = u05.detail;
    if (!detail || !detail.submission || !detail.submission.workstreamId) { return; }
    request("workstream.get", { workstreamId: detail.submission.workstreamId },
      function (err, data) {
        if (token !== u05.token) { return; }
        u05.workstream = err ? null : (data || null);
        u05RenderMeta();
      });
  }

  function u05LoadWorktree(token) {
    var detail = u05.detail;
    if (!detail || !detail.submission || !selectedRepoId) { return; }
    request("worktree.get", { repoId: selectedRepoId, botId: detail.submission.botId },
      function (err, data) {
        if (token !== u05.token) { return; }
        u05.worktree = err ? null : (data || null);
        u05RenderChecks();
      });
  }

  function u05LoadAudit(token) {
    var detail = u05.detail;
    if (!detail || !detail.submission || !detail.submission.botId) { return; }
    request("audit.list", { botId: String(detail.submission.botId) }, function (err, rows) {
      if (token !== u05.token) { return; }
      u05.audit = !err && Array.isArray(rows) ? rows : [];
      u05RenderAudit();
    });
  }

  function u05LoadDiff() {
    if (!u05.id) { return; }
    var token = ++u05.diffToken;
    var mode = u05.mode;
    var params = { submissionId: u05.id };
    if (mode === "delta") { params.roundNo = u05.round; }
    request("submission.diff", params, function (err, data) {
      if (token !== u05.diffToken) { return; }
      if (err) {
        u05.diff = null;
        u05.diffMode = mode;
        u05RenderDiff();
        var box = u05El("sub-diff");
        if (box) {
          box.textContent = "";
          var line = document.createElement("div");
          line.className = "l more";
          line.textContent = "读取差异失败：" + errorText(err);
          box.appendChild(line);
        }
        return;
      }
      u05.diff = data || null;
      u05.diffMode = mode;
      u05RenderDiff();
    });
  }

  // ---- 渲染：head / meta / policy ------------------------------------------
  function u05RenderHead() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var state = String(sub.state || "");
    var label = u05El("sub-state");
    if (label) {
      label.textContent = U05_STATE_LABEL[state] || state || "—";
      label.className = "lbl " + (U05_STATE_CLASS[state] || "neutral");
    }
    u05Text("sub-title", String(sub.title || "（无标题）"));
    // `#12` 的形态：短、稳定、可对照；不把整串 ULID 塞进标题。
    u05Text("sub-no", "#" + String(sub.submissionId || "").replace(/^sub_/i, "").slice(0, 6));
    if (u05El("sub-no")) { u05El("sub-no").title = String(sub.submissionId || ""); }
  }

  function u05RenderMeta() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var name = u05BotName(sub.botId) || "Bot";
    u05Text("sub-author", name);
    var av = u05El("sub-av");
    if (av) {
      av.textContent = u04Initial(name);
      av.style.background = u05BotColor(sub.botId);
    }
    var branch = u05.workstream && u05.workstream.branch ? String(u05.workstream.branch) : "";
    u05Text("sub-branch", branch || "（分支未知：workstream 未读到）");
    var repo = u04Repo || {};
    u05Text("sub-base", String(repo.defaultBranch || "main"));
    u05Text("sub-round", String(u05CurrentRound()));
    var botLink = u05El("sub-botpage");
    if (botLink) { botLink.textContent = "打开 " + name + " 的 Bot 页"; }
  }

  function u05ProtectedPaths() {
    var detail = u05.detail || {};
    if (u05.outcome && Array.isArray(u05.outcome.matchedPaths) && u05.outcome.matchedPaths.length) {
      return u05.outcome.matchedPaths.join("、");
    }
    var gates = (detail.policy && Array.isArray(detail.policy.gates)) ? detail.policy.gates : [];
    for (var i = 0; i < gates.length; i++) {
      if (String(gates[i].name || "") === "protected_paths" && gates[i].ok !== true) {
        return String(gates[i].detail || "（有）");
      }
    }
    return "";
  }

  function u05PolicyVerdict() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var rounds = Array.isArray(detail.rounds) ? detail.rounds : [];
    var decided = null;
    for (var i = 0; i < rounds.length; i++) {
      if (rounds[i].decision) { decided = rounds[i]; }
    }
    var reviewer = detail.policy ? String(detail.policy.reviewerBotId || "") : "";
    var actor = reviewer ? u05BotName(reviewer) : "主 Bot";
    if (decided) {
      return (reviewer ? "主 Bot " : "") + "<b>" + actor + "</b> 已评审：<b>"
        + (U05_DECISION_TEXT[String(decided.decision)] || String(decided.decision)) + "</b>";
    }
    if (!reviewer) { return "没有主 Bot 持有评审：人的决定直接生效"; }
    return "主 Bot <b>" + actor + "</b> 等待评审";
  }

  function u05NextActor() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var state = String(sub.state || "");
    var policy = detail.policy || {};
    if (state === "open") { return "你点「开始评审」"; }
    if (state === "in_review") { return "你点「通过评审」或「要求修改」"; }
    if (state === "changes_requested") { return "Worker 修改后开新一轮"; }
    if (state === "accepted") {
      if (String(policy.effective || "") === "auto" && policy.autoAllowed === true) {
        return "主 Bot 自动集成";
      }
      return "你点「集成到 main」";
    }
    if (state === "merged") { return "无（已集成）"; }
    if (state === "rejected") { return "无（已拒绝）"; }
    if (state === "abandoned") { return "无（已放弃）"; }
    return "—";
  }

  function u05RenderPolicy() {
    var detail = u05.detail || {};
    var repo = u04Repo || {};
    var policy = detail.policy || {};
    var mode = String(policy.effective || repo.reviewPolicy || "—");
    u05Text("sub-policy-mode", mode);
    u05Text("sub-policy-name", String(policy.configured || repo.reviewPolicy || mode));
    var verdict = u05El("sub-policy-verdict");
    if (verdict) {
      verdict.textContent = "";
      // verdict 里的粗体由页面自己建：不把服务端文本拼成标记再解析。
      var raw = u05PolicyVerdict();
      var parts = raw.split(/<b>|<\\/b>/);
      for (var i = 0; i < parts.length; i++) {
        if (!parts[i]) { continue; }
        if (i % 2 === 1) {
          var b = document.createElement("b");
          b.textContent = parts[i];
          verdict.appendChild(b);
        } else {
          verdict.appendChild(document.createTextNode(parts[i]));
        }
      }
    }
    u05Text("sub-policy-next", u05NextActor());
    var protectedText = u05ProtectedPaths();
    u05Text("sub-policy-protected", protectedText || "无");
    if (u05El("sub-policy-protected")) {
      u05El("sub-policy-protected").style.color = protectedText ? "var(--warn)" : "";
    }
    // U31：repo.get 可能晚于提交页第一帧到达；到了就补画远端评审块（不重建、不动草稿）。
    u05RenderRemote();
  }

  // ---- 渲染：diff ----------------------------------------------------------
  function u05DiffLineClass(text) {
    if (text.indexOf("@@") === 0) { return "h"; }
    if (text.indexOf("diff --git ") === 0 || text.indexOf("index ") === 0
        || text.indexOf("--- ") === 0 || text.indexOf("+++ ") === 0
        || text.indexOf("new file mode") === 0 || text.indexOf("deleted file mode") === 0
        || text.indexOf("similarity index") === 0 || text.indexOf("rename from") === 0
        || text.indexOf("rename to") === 0) { return "meta"; }
    if (text.indexOf("Binary files") === 0 || text.indexOf("GIT binary patch") === 0) {
      return "meta bin";
    }
    if (text.charAt(0) === "+") { return "add"; }
    if (text.charAt(0) === "-") { return "del"; }
    return "";
  }

  function u05RenderDiff() {
    var box = u05El("sub-diff");
    var detail = u05.detail || {};
    var round = u05RoundRecord(u05.round);
    var data = u05.diff || {};
    var mode = u05.diffMode;
    var full = mode === "full";
    u05Text("sub-diff-title", full ? "全量改动" : ("第 " + u05.round + " 轮改动"));
    var stat = data.stat || null;
    var sub = full ? "base..head" : "相对上次评审的增量";
    if (stat) { sub += " · +" + u04Number(stat.insertions) + " −" + u04Number(stat.deletions); }
    u05Text("sub-diff-sub", sub);
    var buttons = document.querySelectorAll("#sub-diff-switch [data-diff-mode]");
    for (var b = 0; b < buttons.length; b++) {
      var on = buttons[b].dataset.diffMode === mode;
      buttons[b].classList.toggle("on", on);
      buttons[b].setAttribute("aria-pressed", on ? "true" : "false");
    }
    if (!box) { return; }
    box.textContent = "";
    var note = u05El("sub-diff-note");
    var notes = [];
    if (!full && u04Number(u05.round) === 1) {
      notes.push("第 1 轮没有上次评审：增量就是全量（base..head），"
        + "这是 V04 的语义，不是两个视图。");
    }
    if (data.truncated === true) {
      notes.push("补丁被内核按 payload 上限截断（truncated:true）；完整补丁请让 Worker 导出。");
    }
    if (data.available === false) {
      var miss = document.createElement("div");
      miss.className = "l more";
      miss.textContent = "这个差异读不到：" + String(data.reason || "git 没有给出原因");
      box.appendChild(miss);
      if (note) { note.textContent = notes.join(" "); note.hidden = notes.length === 0; }
      return;
    }
    var patch = typeof data.patch === "string" ? data.patch : "";
    if (!patch) {
      var none = document.createElement("div");
      none.className = "l more";
      none.textContent = (full ? "这个提交" : "这一轮") + "没有文本差异（空补丁）。";
      box.appendChild(none);
    } else {
      var lines = patch.split("\\n");
      var cap = Math.min(lines.length, U05_DIFF_LINE_CAP);
      for (var i = 0; i < cap; i++) {
        var text = lines[i];
        var line = document.createElement("div");
        line.className = "l " + u05DiffLineClass(text);
        line.textContent = text;
        box.appendChild(line);
      }
      if (lines.length > cap) {
        notes.push("只显示前 " + cap + " 行（共 " + lines.length + " 行）。");
        var more = document.createElement("div");
        more.className = "l more";
        more.textContent = "已截断：共 " + lines.length + " 行，这里显示前 " + cap + " 行。";
        box.appendChild(more);
      }
    }
    if (note) { note.textContent = notes.join(" "); note.hidden = notes.length === 0; }
    if (round && !full) { u05Text("sub-diff-title", "第 " + round.roundNo + " 轮改动"); }
  }

  // ---- 渲染：评审线程 ------------------------------------------------------
  function u05Inline(host, text) {
    var raw = String(text === undefined || text === null ? "" : text);
    var parts = raw.split("`");
    for (var i = 0; i < parts.length; i++) {
      if (!parts[i]) { continue; }
      if (i % 2 === 1) {
        var code = document.createElement("code");
        code.textContent = parts[i];
        host.appendChild(code);
      } else {
        host.appendChild(document.createTextNode(parts[i]));
      }
    }
  }

  function u05CommentNode(comment, roundRecord, roundNo) {
    var body = String(comment.body || "");
    var reply = u05IsReply(comment);
    var node = document.createElement("div");
    node.className = "rv-c" + (reply ? " reply" : "");
    var kind = String(comment.authorKind || "");
    var botId = String(comment.botId || "");
    var author = kind === "user" ? "你" : (botId ? u05BotName(botId) : "系统");
    var role = kind === "user" ? "人" : (kind === "system" ? "系统"
      : (botId && botId === u05WorkerId() ? "Worker Bot" : "主 Bot"));
    var av = document.createElement("span");
    av.className = "rv-av" + (reply ? " sm" : "");
    av.style.setProperty("--av", kind === "user" ? "#3EC5A8" : u05BotColor(botId));
    av.setAttribute("aria-hidden", "true");
    var e1 = document.createElement("i"); e1.className = "e";
    var e2 = document.createElement("i"); e2.className = "e";
    av.appendChild(e1);
    av.appendChild(e2);
    var wrap = document.createElement("div");
    wrap.className = "rv-body";
    var meta = document.createElement("div");
    meta.className = "rv-meta";
    var who = document.createElement("b");
    who.textContent = author;
    meta.appendChild(who);
    var pill = document.createElement("span");
    pill.className = "rv-role";
    pill.textContent = role;
    meta.appendChild(pill);
    if (comment.path) {
      var anchor = document.createElement("span");
      anchor.className = "rv-anchor";
      anchor.textContent = String(comment.path) + (comment.line ? ":" + comment.line : "");
      // 锚点属于**轮次记录的 sha**（不可变）：分支后来被 force-push 也不会悄悄改锚。
      anchor.title = roundRecord
        ? "第 " + roundNo + " 轮 · " + String(roundRecord.headSha || "").slice(0, 12)
        : "第 " + roundNo + " 轮";
      meta.appendChild(anchor);
    }
    wrap.appendChild(meta);
    var text = document.createElement("div");
    text.className = "rv-text";
    u05Inline(text, body);
    wrap.appendChild(text);
    var acts = document.createElement("div");
    acts.className = "rv-act";
    var replyBtn = document.createElement("button");
    replyBtn.type = "button";
    replyBtn.textContent = "回复";
    replyBtn.disabled = !u05OpenRound();
    replyBtn.title = u05OpenRound() ? "" : "这一轮已结束：等 Worker 开新一轮再评论";
    replyBtn.addEventListener("click", function () {
      u05.reply = {
        roundNo: roundNo, path: comment.path ? String(comment.path) : "",
        line: comment.line || null, author: author
      };
      u05RenderReplyCtx();
      var box = u05El("sub-comment");
      if (box) { box.focus(); }
    });
    acts.appendChild(replyBtn);
    var diffBtn = document.createElement("button");
    diffBtn.type = "button";
    diffBtn.textContent = "查看增量";
    diffBtn.title = "把上方差异切到第 " + roundNo + " 轮的增量";
    diffBtn.addEventListener("click", function () {
      u05.round = roundNo;
      u05.mode = "delta";
      u05RenderThread();
      u05LoadDiff();
      var box2 = u05El("sub-diff-box");
      if (box2) { box2.scrollIntoView({ block: "nearest" }); }
    });
    acts.appendChild(diffBtn);
    wrap.appendChild(acts);
    node.appendChild(av);
    node.appendChild(wrap);
    return node;
  }

  function u05RenderReplyCtx() {
    var node = u05El("sub-reply-ctx");
    var cancel = u05El("sub-reply-cancel");
    if (!node) { return; }
    node.textContent = "";
    var reply = u05.reply;
    if (!reply) {
      node.hidden = true;
      if (cancel) { cancel.hidden = true; }
      return;
    }
    node.hidden = false;
    if (cancel) { cancel.hidden = false; }
    var who = document.createElement("span");
    who.className = "who";
    who.textContent = "回复 " + String(reply.author || "");
    node.appendChild(who);
    node.appendChild(document.createTextNode(" · 第 " + reply.roundNo + " 轮"));
    if (reply.path) {
      var anchor = document.createElement("span");
      anchor.className = "rv-anchor";
      anchor.textContent = reply.path + (reply.line ? ":" + reply.line : "");
      node.appendChild(anchor);
    }
  }

  function u05RenderThread() {
    var host = u05El("sub-rounds");
    var detail = u05.detail || {};
    var rounds = Array.isArray(detail.rounds) ? detail.rounds : [];
    var groups = Array.isArray(detail.comments) ? detail.comments : [];
    var byRound = {};
    for (var g = 0; g < groups.length; g++) {
      byRound[String(u04Number(groups[g].roundNo))] =
        Array.isArray(groups[g].comments) ? groups[g].comments : [];
    }
    var total = 0;
    var replies = 0;
    var anyComment = false;
    if (host) { host.textContent = ""; }
    for (var i = 0; i < rounds.length; i++) {
      var record = rounds[i];
      var roundNo = u04Number(record.roundNo);
      var node = document.createElement("div");
      node.className = "rv-round";
      node.dataset.round = String(roundNo);
      var head = document.createElement("div");
      head.className = "rv-round-h";
      var rn = document.createElement("span");
      rn.className = "rn";
      rn.textContent = "第 " + roundNo + " 轮";
      head.appendChild(rn);
      var tag = document.createElement("span");
      var decision = record.decision ? String(record.decision) : "";
      if (decision === "accepted") { tag.className = "rv-tag ok"; tag.textContent = "通过"; }
      else if (decision === "changes_requested") { tag.className = "rv-tag req";
        tag.textContent = "要求修改"; }
      else if (decision === "rejected") { tag.className = "rv-tag no"; tag.textContent = "拒绝"; }
      else if (String(record.state || "") === "open") { tag.className = "rv-tag neutral";
        tag.textContent = "评审中"; }
      else { tag.className = "rv-tag neutral"; tag.textContent = String(record.state || "—"); }
      head.appendChild(tag);
      var time = document.createElement("span");
      time.className = "rv-time";
      var reviewer = record.reviewerBotId ? u05BotName(record.reviewerBotId) : "";
      time.textContent = (reviewer ? reviewer + " · " : "")
        + u04Relative(record.finishedAt || record.startedAt)
        + (roundNo === u05.round ? " · 上方差异是这一轮" : "");
      head.appendChild(time);
      node.appendChild(head);
      var rows = byRound[String(roundNo)] || [];
      for (var k = 0; k < rows.length; k++) {
        total += 1;
        anyComment = true;
        if (u05IsReply(rows[k])) { replies += 1; }
        node.appendChild(u05CommentNode(rows[k], record, roundNo));
      }
      if (host) { host.appendChild(node); }
    }
    if (host && !anyComment) {
      var empty = document.createElement("p");
      empty.className = "rv-empty";
      empty.textContent = "还没有评论";
      host.appendChild(empty);
    }
    var top = total - replies;
    u05Text("sub-thread-count", rounds.length + " 轮 · " + Math.max(0, top) + " 条评论 · "
      + replies + " 条回复");
    // 轮次上限：到 10 轮且已被驳回时说清楚原因（doc 19 §3 的 ROUNDS_EXCEEDED）。
    var capReached = rounds.length >= U05_ROUND_CAP
      && String((detail.submission || {}).state || "") === "rejected";
    if (capReached && host) {
      var cap = document.createElement("p");
      cap.className = "rv-empty";
      cap.textContent = "已达到 " + U05_ROUND_CAP + " 轮上限（ROUNDS_EXCEEDED）："
        + "这一单被驳回，不能再开新一轮。";
      host.appendChild(cap);
    }
    var composer = u05El("sub-composer");
    if (composer) { composer.hidden = false; }
    var open = u05OpenRound();
    var inp = u05El("sub-comment");
    var send = u05El("sub-comment-send");
    if (inp) { inp.disabled = !open; }
    if (send) { send.disabled = !open; }
    u05Hint(open ? "" : "这一轮已结束：评论发不出去（等 Worker 开新一轮）");
  }

  // ---- 渲染：检查 / 审计 ---------------------------------------------------
  function u05RenderChecks() {
    var detail = u05.detail || {};
    var repo = u04Repo || {};
    var sub = detail.submission || {};
    // CI：这个内核没有 CI 生产者，所以「—」+ 缺帧说明，绝不写 success（规格 §4 偏差 5）。
    var ci = u05El("sub-check-ci");
    if (ci) {
      ci.textContent = "—";
      ci.className = "no";
      ci.title = "没有 CI 状态帧：这个内核不生产 CI 结果，所以不显示 success";
    }
    var protectedText = u05ProtectedPaths();
    var prot = u05El("sub-check-protected");
    if (prot) {
      prot.textContent = protectedText || "无";
      prot.className = protectedText ? "no" : "ok";
    }
    var ws = u05El("sub-check-worktree");
    if (ws) {
      var tree = u05.worktree;
      if (!tree || String(tree.state || "") === "absent") {
        ws.textContent = "—（无工作区行）";
        ws.className = "no";
        ws.title = "worktree.get 没有这个 Bot 在这一仓库的行";
      } else if (tree.dirty === true || String(tree.state || "") === "dirty") {
        ws.textContent = "dirty";
        ws.className = "no";
        ws.title = "工作区有未提交的字节：集成会先被 CHECKOUT_DIRTY 拦住";
      } else {
        ws.textContent = String(tree.state || "ready");
        ws.className = "ok";
        ws.title = "";
      }
    }
    var base = u05El("sub-check-base");
    if (base) {
      base.textContent = String(repo.defaultBranch || "main") + " @ "
        + u05Short(sub.baseSha);
      base.title = String(sub.baseSha || "");
    }
    var integ = detail.integration;
    if (integ && integ.integrationSha && base) {
      base.textContent += " · 已集成 " + u05Short(integ.integrationSha);
      base.title = String(integ.integrationSha || "");
    }
  }

  function u05RenderAudit() {
    var host = u05El("sub-audit");
    if (!host) { return; }
    host.textContent = "";
    var rows = u05.audit.slice(0);
    rows.sort(function (a, b) { return u04Number(b.at) - u04Number(a.at); });
    var shown = 0;
    for (var i = 0; i < rows.length && shown < 3; i++) {
      var row = rows[i] || {};
      var line = document.createElement("div");
      line.className = "audit-row";
      var action = document.createElement("span");
      action.className = "a";
      // 审计行是落盘数据：绝对路径 / 凭据形态按 U04 的口径先脱敏再上屏。
      action.textContent = u04Redact(String(row.action || ""));
      var resource = document.createElement("span");
      resource.textContent = u04Redact(String(row.resource || ""));
      var effect = document.createElement("span");
      effect.className = "w" + (String(row.effect || "") === "DENY" ? " deny" : "");
      effect.textContent = String(row.effect || "");
      line.appendChild(action);
      line.appendChild(resource);
      line.appendChild(effect);
      host.appendChild(line);
      shown += 1;
    }
    if (!rows.length) {
      var none = document.createElement("p");
      none.className = "audit-sentence";
      none.textContent = "这个提交方的 Bot 还没有审计行（audit.list 返回空）。";
      host.appendChild(none);
    }
  }

  // ---- 渲染：决策侧栏（禁用必带原因）--------------------------------------
  function u05IntegrateReason() {
    var detail = u05.detail;
    if (!detail) { return "提交还没读到"; }
    if (u05.busy) { return "正在发送上一帧…"; }
    var sub = detail.submission || {};
    var state = String(sub.state || "");
    if (state === "merged") {
      var sha = detail.integration && detail.integration.integrationSha
        ? u05Short(detail.integration.integrationSha) : "已记录";
      return "已集成（" + sha + "）：没有第二次可点的集成";
    }
    if (state === "rejected") { return "已拒绝：不能再集成"; }
    if (state === "abandoned") { return "已放弃：不能再集成"; }
    if (state !== "accepted") {
      return "提交还不是 accepted（当前 " + (U05_STATE_LABEL[state] || state)
        + "）：先通过评审";
    }
    var policy = detail.policy || {};
    if (String(policy.effective || "") === "auto" && policy.autoAllowed === true) {
      return "策略 auto：主 Bot 自动集成，人不需要点（main 永不重写）";
    }
    return "";
  }

  function u05CanReview() {
    var detail = u05.detail;
    if (!detail) { return false; }
    var state = String((detail.submission || {}).state || "");
    return state === "open" || state === "in_review";
  }
  function u05HasComments() {
    return u05Comments().length > 0;
  }

  function u05RenderDecisions() {
    var detail = u05.detail;
    var stateLabel = detail ? String((detail.submission || {}).state || "") : "";
    var start = u05El("sub-start");
    var accept = u05El("sub-accept");
    var changes = u05El("sub-changes");
    var reject = u05El("sub-reject");
    var integrate = u05El("sub-integrate");
    var note = u05El("sub-decide-note");
    var review = u05CanReview() && !u05.busy;
    if (start) {
      start.hidden = stateLabel !== "open";
      start.disabled = !review;
      start.title = review ? "" : "只有待审（open）的提交需要开始评审";
    }
    if (accept) { accept.disabled = !review; accept.title = review ? "" : "现在不能决定"; }
    var noteNeeded = !u05HasComments();
    if (changes) {
      changes.disabled = !review;
      changes.title = review ? "" : "现在不能决定";
    }
    if (reject) { reject.disabled = !review; reject.title = review ? "" : "现在不能决定"; }
    if (note) {
      note.disabled = !review;
      note.placeholder = noteNeeded
        ? "决定说明（还没有评论：要求修改 / 拒绝必须写在这里）" : "决定说明（可选）";
    }
    var reason = u05IntegrateReason();
    if (integrate) {
      integrate.disabled = reason !== "";
      integrate.title = reason;
    }
    // S18 §4：禁用不能只是灰掉，原因必须同屏。集成按钮的原因就是这里的唯一来源。
    u05Reason(reason);
    // U31：本地动作在途时远端按钮同样禁用（两个写面不能交错）。
    u05RenderRemote();
  }

  function u05ClearOutcome() {
    u05.outcome = null;
    var node = u05El("sub-refusal");
    if (node) { node.hidden = true; node.textContent = ""; node.className = "refusal"; }
  }

  // 集成结果：成功 = 绿色结论 + sha；拒绝 = 逐条 blocker + nextStep（**不是**通用错误 toast）。
  function u05RenderOutcome(outcome) {
    var node = u05El("sub-refusal");
    if (!node || !outcome) { return; }
    node.textContent = "";
    node.hidden = false;
    node.className = "refusal" + (outcome.integrated === true ? " ok" : "");
    var head = document.createElement("div");
    head.className = "rh";
    if (outcome.integrated === true) {
      head.textContent = "已集成到 main · " + String(outcome.integrationSha || "").slice(0, 12);
      node.appendChild(head);
      var detail = document.createElement("div");
      detail.textContent = "main " + u05Short(outcome.mainBefore) + " → "
        + u05Short(outcome.mainAfter);
      node.appendChild(detail);
      return;
    }
    head.textContent = "集成被拒绝（" + String(outcome.refusalCode || "INTEGRATION_BLOCKED") + "）";
    node.appendChild(head);
    var list = document.createElement("ul");
    var blockers = Array.isArray(outcome.blockers) ? outcome.blockers : [];
    for (var i = 0; i < blockers.length; i++) {
      var item = document.createElement("li");
      var code = document.createElement("code");
      code.textContent = String(blockers[i].code || "");
      item.appendChild(code);
      item.appendChild(document.createTextNode("："
        + String(blockers[i].detail || "")));
      list.appendChild(item);
    }
    if (blockers.length) { node.appendChild(list); }
    var matched = Array.isArray(outcome.matchedPaths) ? outcome.matchedPaths : [];
    if (matched.length) {
      var paths = document.createElement("div");
      paths.textContent = "命中的受保护路径：" + matched.join("、");
      node.appendChild(paths);
    }
    var next = document.createElement("div");
    next.className = "next";
    var step = String(outcome.nextStep || "none");
    next.textContent = "下一步：" + (U05_NEXT_STEP[step] || step);
    node.appendChild(next);
  }

  // ---- U31：远端评审（只在 GitHub 绑定时出现；本地提交的既有流程一个字节不动）---------
  // 三条纪律（规格 U31 D4–D8）：
  //   1. 远端 / 本地由 `repo.get.remoteKind` 区分，能力由 `repo.get.capabilities` 回答；
  //      按钮在**点击之前**就禁用并同屏给出原因，绝不「点了才失败」。
  //   2. 正文是用户打的字，页面原样发出：不 trim、不转义、不加 marker（marker 是调用方的）。
  //   3. 在途时全部远端按钮禁用（评审在 GitHub 上没有幂等键），成功后清空草稿，
  //      失败后**保留**草稿并把映射后的错误写在卡片上。
  function u05RemoteRepo() {
    var repo = u04Repo || {};
    return String(repo.remoteKind || "") === "github" ? repo : null;
  }
  function u05RemoteCaps() {
    var repo = u04Repo || {};
    var caps = Array.isArray(repo.capabilities) ? repo.capabilities : [];
    for (var i = 0; i < caps.length; i++) {
      if (String(caps[i]) === "review") { return true; }
    }
    return false;
  }
  function u05RemoteNodes() {
    if (u05Remote.nodes) { return u05Remote.nodes; }
    var anchor = u05El("sub-refusal");
    if (!anchor || !anchor.parentNode) { return null; }
    var box = document.createElement("div");
    box.className = "remote-review";
    box.setAttribute("data-source", "repo.get · repo.review.submit");
    var head = document.createElement("p");
    head.className = "hint";
    head.textContent = "远端评审（GitHub）· 只写远端 PR，不改本地提交状态";
    box.appendChild(head);
    var number = document.createElement("input");
    number.className = "grp-inp";
    number.type = "number";
    number.min = "1";
    number.step = "1";
    number.placeholder = "远端 PR 编号";
    number.setAttribute("aria-label", "远端 PR 编号");
    number.title = "本地提交里没有远端 PR 编号（没有映射帧），按远端 PR 手填";
    box.appendChild(number);
    var numberHint = document.createElement("p");
    numberHint.className = "hint";
    numberHint.textContent = "远端 PR 编号不在本地提交里（没有映射帧），手填。";
    box.appendChild(numberHint);
    var buttons = [];
    for (var i = 0; i < U05_REMOTE_ACTIONS.length; i++) {
      (function (action) {
        var button = document.createElement("button");
        button.type = "button";
        button.className = "btn" + (action.event === "approve" ? " primary" : "");
        button.textContent = action.label;
        button.addEventListener("click", function () { u05RemoteSubmit(action.event); });
        box.appendChild(button);
        buttons.push(button);
      }(U05_REMOTE_ACTIONS[i]));
    }
    var body = document.createElement("textarea");
    body.className = "rv-inp";
    body.rows = 2;
    body.placeholder = "评审正文（请求修改 / 评论必填）";
    body.setAttribute("aria-label", "远端评审正文");
    box.appendChild(body);
    var reason = document.createElement("p");
    reason.className = "reason";
    reason.hidden = true;
    box.appendChild(reason);
    var status = document.createElement("p");
    status.className = "hint";
    status.setAttribute("data-source", "repo.review.submit");
    box.appendChild(status);
    anchor.parentNode.insertBefore(box, anchor);
    u05Remote.nodes = {
      box: box, number: number, buttons: buttons, body: body,
      reason: reason, status: status
    };
    return u05Remote.nodes;
  }
  function u05RemoteStatus(text) {
    if (u05Remote.nodes) { u05Remote.nodes.status.textContent = text || ""; }
  }
  function u05RemoteReason(text) {
    if (!u05Remote.nodes) { return; }
    u05Remote.nodes.reason.textContent = text || "";
    u05Remote.nodes.reason.hidden = !text;
  }
  function u05RenderRemote() {
    if (!u05RemoteRepo()) {
      if (u05Remote.nodes && u05Remote.nodes.box.parentNode) {
        u05Remote.nodes.box.parentNode.removeChild(u05Remote.nodes.box);
      }
      u05Remote.nodes = null;
      u05Remote.busy = false;
      return;
    }
    var nodes = u05RemoteNodes();
    if (!nodes) { return; }
    var canReview = u05RemoteCaps();
    u05RemoteReason(canReview ? "" : U05_REMOTE_NO_CAPABILITY);
    var blocked = !canReview || u05Remote.busy || u05.busy;
    var titles = {
      approve: "在远端 PR 上批准（正文可选）",
      request_changes: "在远端 PR 上要求修改（正文必填）",
      comment: "只在远端 PR 上留一条评审意见（正文必填）"
    };
    for (var i = 0; i < nodes.buttons.length; i++) {
      var event = U05_REMOTE_ACTIONS[i].event;
      nodes.buttons[i].disabled = blocked;
      nodes.buttons[i].title = !canReview ? U05_REMOTE_NO_CAPABILITY
        : (u05Remote.busy ? "正在提交上一帧…" : titles[event]);
    }
    nodes.number.disabled = blocked;
    nodes.body.disabled = blocked;
  }
  function u05RemoteNumber() {
    if (!u05Remote.nodes) { return 0; }
    var raw = u05Remote.nodes.number.value;
    var value = parseInt(String(raw === undefined || raw === null ? "" : raw), 10);
    return isFinite(value) && value > 0 ? value : 0;
  }
  function u05RemoteSubmit(event) {
    if (!u05RemoteRepo() || u05Remote.busy) { return; }
    if (!u05RemoteCaps()) { u05RemoteReason(U05_REMOTE_NO_CAPABILITY); return; }
    var nodes = u05RemoteNodes();
    if (!nodes) { return; }
    var number = u05RemoteNumber();
    if (!number) { u05RemoteStatus("先填远端 PR 编号（正整数）再提交"); return; }
    // 页面的必填规则与内核一致：要求修改 / 评论没有正文就不发帧（内核也会拒绝）。
    var body = String(nodes.body.value === undefined || nodes.body.value === null
      ? "" : nodes.body.value);
    if ((event === "request_changes" || event === "comment") && !body.trim()) {
      u05RemoteStatus("要求修改 / 评论必须写正文：这句话就是评审本身");
      return;
    }
    u05Remote.busy = true;
    u05RemoteReason("");
    u05RemoteStatus("正在提交远端评审…");
    u05RenderRemote();
    // 用提交自己的 repoId（深链接打开时 selectedRepoId 可能还没跟上）；缺省退回当前仓库。
    var repoId = (u05.detail && u05.detail.submission && u05.detail.submission.repoId)
      || selectedRepoId;
    var params = { repoId: repoId, number: number, event: event };
    if (body.trim()) { params.body = body; }   // 原样发送：不 trim、不转义、不加 marker
    request("repo.review.submit", params, function (err, data) {
      u05Remote.busy = false;
      if (err) {
        // 失败不丢草稿：用户打的字还在 textarea 里，错误写在同一张卡片上。
        u05RemoteStatus("远端评审没有提交（" + errorText(err) + "；正文已保留）");
        u05RenderRemote();
        return;
      }
      var created = data || {};
      var state = String(created.state || "");
      var stateText = U05_REMOTE_STATE[state] ? U05_REMOTE_STATE[state] + "（" + state + "）"
        : state || "已创建";
      var label = "评审";
      for (var i = 0; i < U05_REMOTE_ACTIONS.length; i++) {
        if (U05_REMOTE_ACTIONS[i].event === event) { label = U05_REMOTE_ACTIONS[i].label; }
      }
      u05RemoteStatus("已提交「" + label + "」· " + stateText
        + " · #" + String(created.reviewId || "—"));
      nodes.body.value = "";   // 成功之后才清；失败路径不碰它
      u05RenderRemote();
    });
  }

  // ---- 动作 ----------------------------------------------------------------
  function u05ActionError(code, fallback) {
    u05Hint(fallback + "（" + errorText(code) + "）");
  }

  function u05Start() {
    if (!u05.id || !u05CanReview() || u05.busy) { return; }
    u05Busy(true);
    request("review.start", { submissionId: u05.id }, function (err) {
      u05Busy(false);
      if (err) { u05ActionError(err, "开始评审失败"); return; }
      u05Reload();
    });
  }

  function u05SendComment() {
    if (!u05.id || u05.busy) { return; }
    var box = u05El("sub-comment");
    var text = box ? String(box.value || "").trim() : "";
    if (!text) { u05Hint("先写一条意见再提交"); return; }
    var open = u05OpenRound();
    if (!open) { u05Hint("这一轮已结束：等 Worker 开新一轮再评论"); return; }
    var reply = u05.reply;
    var body = text;
    if (reply) {
      body = "回复 " + String(reply.author || "") + "：" + text;
    }
    var params = {
      submissionId: u05.id, body: body, authorKind: "user",
      roundNo: reply ? reply.roundNo : u04Number(open.roundNo)
    };
    if (reply && reply.path) {
      params.path = reply.path;
      if (reply.line) { params.line = reply.line; }
    }
    u05Busy(true);
    request("review.comment", params, function (err) {
      u05Busy(false);
      if (err) { u05ActionError(err, "评论没有发出去"); return; }
      if (box) { box.value = ""; }
      u05.reply = null;
      u05RenderReplyCtx();
      u05Hint("");
      u05Reload();     // 服务端是唯一真相：重读 get，线程里才出现这条
    });
  }

  function u05Decide(decision) {
    if (!u05.id || !u05CanReview() || u05.busy) { return; }
    var note = u05El("sub-decide-note");
    var body = note ? String(note.value || "").trim() : "";
    if ((decision === "changes_requested" || decision === "rejected")
        && !body && !u05HasComments()) {
      u05Reason("要求修改 / 拒绝必须有说明：写一条评论，或在右侧填写决定说明");
      return;
    }
    u05Reason("");
    u05Busy(true);
    var params = { submissionId: u05.id, decision: decision, decidedBy: U05_ACTOR };
    if (body) { params.body = body; }
    request("review.decide", params, function (err) {
      u05Busy(false);
      if (err) {
        // WORKTREE_CONFLICT 是状态机拒绝（例如工作流已放弃），不是网络错误。
        u05Reason(err === "WORKTREE_CONFLICT"
          ? "服务端拒绝了这个决定：提交或工作流已经不在可评审状态"
          : "决定没有记下（" + errorText(err) + "）");
        return;
      }
      if (note) { note.value = ""; }
      u05Reload();
    });
  }

  function u05Integrate() {
    if (!u05.id || u05.busy) { return; }
    var reason = u05IntegrateReason();
    if (reason) { u05Reason(reason); return; }
    u05.IntegrateBusy = true;
    u05Busy(true);
    u05ClearOutcome();
    request("submission.integrate", { submissionId: u05.id, integratedBy: U05_ACTOR },
      function (err, data) {
        u05Busy(false);
        if (err) {
          // 硬失败（未知提交 / 仓库不可用 / git 缺失）才走错误块；策略拒绝是 ok 应答。
          u05Reason("集成没有执行（" + errorText(err) + "）");
          u05ShowError(err);
          return;
        }
        u05.outcome = data || null;
        u05RenderOutcome(u05.outcome);
        u05Reload();
      });
  }

  function u05SetMode(mode) {
    if (mode !== "delta" && mode !== "full") { return; }
    u05.mode = mode;
    u05LoadDiff();
  }

  // ---- 入口 ---------------------------------------------------------------
  function u05Open(id) {
    var want = String(id || "");
    if (!want) { return; }
    u05.id = want;
    u05.round = 1;
    u05.mode = "delta";
    u05.detail = null;
    u05.diff = null;
    u05.active = true;
    // `applyRepoTab` → `u04EnterPage("submission")` → `u05EnterPage()` 已经带着这个 id 读了；
    // 这里不再补一次（两次读只会让先回的那一份被 token 丢掉，白花一帧）。
    applyRepoTab("submission");
  }

  function u05EnterPage() {
    if (!u05.id) {
      u05PageState("empty");
      return;
    }
    u05.active = true;
    u05Load();
  }

  function u05Reset() {
    u05.token += 1;
    u05.diffToken += 1;
    u05.id = "";
    u05.detail = null;
    u05.diff = null;
    u05.workstream = null;
    u05.worktree = null;
    u05.audit = [];
    u05.bots = {};
    u05.botsLoaded = false;
    u05.outcome = null;
    u05.reply = null;
    u05.active = false;
    if (u05Remote.nodes && u05Remote.nodes.box.parentNode) {
      u05Remote.nodes.box.parentNode.removeChild(u05Remote.nodes.box);
    }
    u05Remote.nodes = null;
    u05Remote.busy = false;
    u05PageState("idle");
    u05ClearOutcome();
    u05ClearError();
  }

  function u05OpenBotPage() {
    if (!u05.detail) { return; }
    var botId = String((u05.detail.submission || {}).botId || "");
    var row = document.querySelector('#rail-bots-list .cbot[data-rail-bot-id="'
      + botId.replace(/"/g, "") + '"]');
    if (row) { row.click(); return; }
    toast("这个 Bot 不在左栏名册里（可能属于别的仓库）");
  }

  function u05OpenWorkspace() {
    var botId = String(((u05.detail || {}).submission || {}).botId || "");
    var row = document.querySelector('#rail-bots-list .cbot[data-rail-bot-id="'
      + botId.replace(/"/g, "") + '"]');
    if (!row) { toast("这个 Bot 不在左栏名册里，工作区面板打不开"); return; }
    row.click();
    var tab = document.querySelector('#bot-tabs [data-rtab="ws"]');
    if (tab) { tab.click(); }
    var pane = document.getElementById("rp-ws");
    if (pane) { pane.scrollIntoView({ block: "nearest" }); }
  }

  (function wireSubmission() {
    var back = u05El("sub-back");
    if (back) {
      back.addEventListener("click", function () { applyRepoTab("pulls"); });
    }
    var switcher = u05El("sub-diff-switch");
    if (switcher) {
      switcher.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-diff-mode]") : null;
        if (!btn) { return; }
        u05SetMode(btn.dataset.diffMode);
      });
    }
    var send = u05El("sub-comment-send");
    if (send) { send.addEventListener("click", u05SendComment); }
    var cancel = u05El("sub-reply-cancel");
    if (cancel) {
      cancel.addEventListener("click", function () {
        u05.reply = null;
        u05RenderReplyCtx();
      });
    }
    var start = u05El("sub-start");
    if (start) { start.addEventListener("click", u05Start); }
    var accept = u05El("sub-accept");
    if (accept) { accept.addEventListener("click", function () { u05Decide("accepted"); }); }
    var changes = u05El("sub-changes");
    if (changes) {
      changes.addEventListener("click", function () { u05Decide("changes_requested"); });
    }
    var reject = u05El("sub-reject");
    if (reject) { reject.addEventListener("click", function () { u05Decide("rejected"); }); }
    var integrate = u05El("sub-integrate");
    if (integrate) { integrate.addEventListener("click", u05Integrate); }
    var botLink = u05El("sub-botpage");
    if (botLink) {
      botLink.addEventListener("click", function (ev) { ev.preventDefault(); u05OpenBotPage(); });
      botLink.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); u05OpenBotPage(); }
      });
    }
    var wsLink = u05El("sub-workspace");
    if (wsLink) {
      wsLink.addEventListener("click", function (ev) { ev.preventDefault(); u05OpenWorkspace(); });
      wsLink.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); u05OpenWorkspace(); }
      });
    }
  }());

"""
