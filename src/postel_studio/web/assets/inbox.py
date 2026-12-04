"""变更收件箱（U06）：HTML 与脚本。由 `assets.py` 按原有截面切开，逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

VIEW: Final = """\
  <!-- ================= U06 · 变更收件箱（原型 pg-inbox，P:1569–1597） =================
       产品区：一单 = 一个本地提交（`submission.list`）。左栏 240px 的 `.with-side` 导航 + 四
       个服务端计数 + 说明块；主列是标题 / 本地胶囊 / `派活给 Bot`、三格 tabbar、行列表。
       入口按 Q11 放在**仓库行计数徽标**与**仓库 chrome 的 收件箱 链接**上：点哪一个都先选中
       那个仓库，再打开它的收件箱（一次只开一个仓库）。显隐只由 `data-state` 决定。 -->
  <section class="shell-view" id="view-inbox" data-state="idle" aria-label="变更收件箱">
    <div class="with-side ix-wrap">
      <nav class="side-nav ix-side" id="ix-side" aria-label="收件箱">
        <h3>收件箱</h3>
        <button class="item on" type="button" data-ix-filter="pending">待审<span class="n"
          id="ix-nav-pending" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="changes">要求修改<span class="n"
          id="ix-nav-changes" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="review">进行中<span class="n"
          id="ix-nav-review" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="done">已完成<span class="n"
          id="ix-nav-done" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="rejected" id="ix-nav-rejected"
                hidden>已拒绝<span class="n" id="ix-nav-rejected-n"
          data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="abandoned" id="ix-nav-abandoned"
                hidden>已放弃<span class="n" id="ix-nav-abandoned-n"
          data-source="submission.list#counts">—</span></button>
        <h3>说明</h3>
        <div class="item note">收件箱是产品区：一单 = 一个本地提交。GitHub 的 Pull requests 是
          参照页，这里的语义不同。</div>
        <div class="item note" id="ix-repo" data-source="repo.list">仓库：—</div>
      </nav>
      <div class="ix-main">
        <div class="ix-toolbar">
          <h2>变更收件箱</h2>
          <div class="grow">
            <span class="pill-local" id="ix-toolbar-pill">local · not pushed</span>
            <button class="btn primary" type="button" id="ix-dispatch" aria-haspopup="dialog"
                    aria-controls="dispatch-modal">派活给 Bot</button>
          </div>
        </div>
        <div class="tabbar" id="ix-tabs">
          <button class="on" type="button" data-ix-tab="pending">待审<span class="n"
            id="ix-tab-pending" data-source="submission.list#counts">—</span></button>
          <button type="button" data-ix-tab="changes">要求修改<span class="n"
            id="ix-tab-changes" data-source="submission.list#counts">—</span></button>
          <button type="button" data-ix-tab="done">已完成<span class="n"
            id="ix-tab-done" data-source="submission.list#counts">—</span></button>
        </div>
        <p class="repo-note ix-note" id="ix-note" data-source="task.dispatch" hidden></p>
        <div class="repo-offline" id="ix-offline" role="status" aria-live="polite" hidden>
          内核不可达：下面显示的是最后一次读到的内容，点这里
          <button type="button" id="ix-offline-retry">重连</button>
        </div>
        <p class="ix-state-text" id="ix-state-text" role="status" aria-live="polite">
          从左侧选一个仓库，打开它的变更收件箱
        </p>
        <p class="repo-skel" id="ix-skel" aria-hidden="true" hidden></p>
        <p class="repo-error" id="ix-error" role="alert" hidden></p>
        <div class="box" id="ix-box" data-source="submission.list"
             data-empty="还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审">
          <div id="ix-rows"></div>
          <div class="repo-empty" id="ix-empty" role="status"
               data-empty="还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审" hidden>
            <b>还没有提交</b> · 派活给 Bot 后，它完成工作会在这里请求评审
          </div>
        </div>
        <p class="repo-trunc" id="ix-trunc" hidden></p>
      </div>
    </div>
  </section>
"""


SCRIPT: Final = """\
  // =========================================================================
  // U06 · 变更收件箱（规格 docs/design/issues/U06-inbox.md）
  // -------------------------------------------------------------------------
  // 五条纪律：
  //   1. 行与计数只来自服务端：`submission.list` 的 `submissions` + `counts`（未过滤）。
  //      四个数**绝不**由页面从画好的行里数出来（U06-S04）——反向注入就钉在这一条上。
  //   2. `派活给 Bot` 真的派：`task.dispatch` 的应答是 taskId 的唯一来源（U06-S05）；
  //      失败只映射进弹窗，不建行、不建任务（U06-S08）。
  //   3. 交给评审的唯一动作是 `review.start`；M4 没有维护者（NO_REVIEWER / manual），
  //      行上如实写出来，不编造 reviewer（U06-S07）。
  //   4. 入口按 Q11：仓库行计数徽标 + 仓库 chrome 链接；一次只开一个仓库的收件箱。
  //   5. 显隐只由 `data-state` 决定（T8）；每个 loader 一个 token（迟到的回包不画旧仓库）。
  // =========================================================================
  var IX_LIMIT = 100;          // submission.list 的 caps：一页最多 100 行
  var IX_ENRICH_MAX = 12;      // 一页最多补几次 submission.get（列表行没有 diff 统计）
  var IX_FALLBACK = "读取收件箱失败";
  var IX_IDLE_HINT = "从左侧选一个仓库，打开它的变更收件箱";
  var IX_EMPTY_TEXT = "还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审";
  var IX_FILTER_EMPTY = "这个筛选下没有提交";
  // 状态 → 行上的标签（颜色用 U04 已按原型落地的 .lbl 变体）。
  var IX_STATE_LABEL = {
    open: { text: "待审", cls: "wait" },
    in_review: { text: "评审中", cls: "wait" },
    changes_requested: { text: "要求修改", cls: "closed" },
    accepted: { text: "已接受", cls: "open" },
    merged: { text: "已集成", cls: "open" },
    rejected: { text: "已拒绝", cls: "closed" },
    abandoned: { text: "已放弃", cls: "neutral" }
  };
  // 桶 → 状态集合。进行中（in_review）是待审的**子集**：交叉计数，不是第五个桶。
  var IX_BUCKET = {
    pending: ["open", "in_review"],
    changes: ["changes_requested"],
    review: ["in_review"],
    done: ["accepted", "merged"],
    rejected: ["rejected"],
    abandoned: ["abandoned"]
  };
  var IX_TAB_FOR = { pending: "pending", changes: "changes", done: "done", review: "pending" };
  var IX_COUNT_NODES = [
    ["ix-nav-pending", "pending"], ["ix-nav-changes", "changes"],
    ["ix-nav-review", "review"], ["ix-nav-done", "done"],
    ["ix-tab-pending", "pending"], ["ix-tab-changes", "changes"], ["ix-tab-done", "done"],
    ["ix-nav-rejected-n", "rejected"], ["ix-nav-abandoned-n", "abandoned"]
  ];
  var IX_TASK_TEXT = {
    queued: "排队中", running: "运行中", succeeded: "已完成", failed: "失败",
    cancelled: "已停止", interrupted: "被打断"
  };
  var ixEl = document.getElementById("view-inbox");
  var ixSide = document.getElementById("ix-side");
  var ixTabs = document.getElementById("ix-tabs");
  var ixStateText = document.getElementById("ix-state-text");
  var ixSkel = document.getElementById("ix-skel");
  var ixError = document.getElementById("ix-error");
  var ixBox = document.getElementById("ix-box");
  var ixRows = document.getElementById("ix-rows");
  var ixEmpty = document.getElementById("ix-empty");
  var ixTrunc = document.getElementById("ix-trunc");
  var ixNote = document.getElementById("ix-note");
  var ixOffline = document.getElementById("ix-offline");
  var ixRepoLabel = document.getElementById("ix-repo");
  var ixDispatchBtn = document.getElementById("ix-dispatch");
  var ixChromeLink = document.getElementById("repo-inbox-link");
  var ixChromeCount = document.getElementById("repo-inbox-count");
  var ix = {
    repoId: "", repoName: "", filter: "pending", token: 0,
    rows: [], counts: null, details: {}, enrichTokens: {}, detailSeq: 0,
    bots: {}, botAsked: {}, loaded: false,
    noteTask: "", noteBotId: "", noteBranch: "", deepLinkDone: false, openId: ""
  };
  var ixRailCounts = {};       // repoId → counts 对象（只在读成功时存在）
  var ixRailFailed = {};       // repoId → true（未知不是 0）
  var ixRailToken = 0;

  function ixShortSha(value) {
    var text = String(value || "");
    return text ? text.slice(0, 7) : "—";
  }

  // 一个桶的数只从服务端 counts 里加出来；任何一个键缺失都算「未知」而不是 0。
  function ixSumCounts(counts, states) {
    if (!counts || typeof counts !== "object") { return null; }
    var total = 0;
    for (var i = 0; i < states.length; i++) {
      var value = counts[states[i]];
      if (typeof value !== "number") { return null; }
      total += value;
    }
    return total;
  }
  function ixBucketCount(bucket) { return ixSumCounts(ix.counts, IX_BUCKET[bucket] || []); }
  function ixTotalCount() {
    if (!ix.counts || typeof ix.counts !== "object") { return null; }
    var total = 0;
    for (var key in ix.counts) {
      if (!Object.prototype.hasOwnProperty.call(ix.counts, key)) { continue; }
      if (typeof ix.counts[key] !== "number") { return null; }
      total += ix.counts[key];
    }
    return total;
  }
  function ixPendingCount(counts) { return ixSumCounts(counts, IX_BUCKET.pending); }

  function ixRenderCounts() {
    for (var i = 0; i < IX_COUNT_NODES.length; i++) {
      var node = document.getElementById(IX_COUNT_NODES[i][0]);
      if (!node) { continue; }
      var count = ixBucketCount(IX_COUNT_NODES[i][1]);
      node.textContent = count === null ? "—" : String(count);
      node.dataset.known = count === null ? "0" : "1";
    }
    var rejected = ixBucketCount("rejected");
    var abandoned = ixBucketCount("abandoned");
    var rejectedRow = document.getElementById("ix-nav-rejected");
    var abandonedRow = document.getElementById("ix-nav-abandoned");
    if (rejectedRow) { rejectedRow.hidden = !(typeof rejected === "number" && rejected > 0); }
    if (abandonedRow) { abandonedRow.hidden = !(typeof abandoned === "number" && abandoned > 0); }
  }

  function ixApplyFilterUi() {
    var navs = ixSide ? ixSide.querySelectorAll("[data-ix-filter]") : [];
    for (var i = 0; i < navs.length; i++) {
      navs[i].classList.toggle("on", navs[i].dataset.ixFilter === ix.filter);
    }
    var tabOn = IX_TAB_FOR[ix.filter] || "";
    var tabs = ixTabs ? ixTabs.querySelectorAll("[data-ix-tab]") : [];
    for (var t = 0; t < tabs.length; t++) {
      tabs[t].classList.toggle("on", tabOn !== "" && tabs[t].dataset.ixTab === tabOn);
    }
  }

  function ixSetState(state, text) {
    ixEl.dataset.state = state;
    ixStateText.textContent = text;
    ixEl.dataset.filter = ix.filter;
  }
  function ixClearError() {
    ixError.textContent = "";
    ixError.hidden = true;
  }
  function ixShowError(code) {
    ixError.textContent = "";
    var text = document.createElement("span");
    text.textContent = IX_FALLBACK + "：" + errorText(String(code || "INTERNAL"));
    ixError.appendChild(text);
    var again = document.createElement("button");
    again.type = "button";
    again.textContent = "重试";
    again.addEventListener("click", function () { ixLoad(); });
    ixError.appendChild(again);
    ixError.hidden = false;
  }

  // ---- Bot 名字：先看仓库名册，再退到 bot.get（墓碑/外仓库的 Bot 也画得出名字） --------
  function ixBotLabel(botId) {
    var id = String(botId || "");
    if (!id) { return "（Bot 未知）"; }
    var known = ix.bots[id];
    if (known) {
      if (known.deleted) { return "已删除的 Bot"; }
      if (known.name) { return known.name; }
      return "未知 Bot（" + id.slice(-6) + "）";
    }
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].botId) === id) {
        var live = { name: String(railBots[i].name || ""), deleted: false };
        ix.bots[id] = live;
        return live.name || "（未命名 Bot）";
      }
    }
    ixAskBot(id);
    return "Bot " + id.slice(-6);
  }
  function ixBotInitial(botId) {
    var label = ixBotLabel(botId);
    return label.replace(/^（|Bot /g, "").slice(0, 1).toUpperCase() || "B";
  }
  function ixAskBot(botId) {
    var id = String(botId || "");
    if (!id || ix.botAsked[id]) { return; }
    ix.botAsked[id] = true;
    request("bot.get", { botId: id }, function (err, data) {
      if (err || !data) { ix.bots[id] = { name: "", deleted: false, unknown: true }; }
      else {
        ix.bots[id] = {
          name: String(data.name || ""),
          deleted: data.deletedAt !== null && data.deletedAt !== undefined
            && String(data.deletedAt) !== ""
        };
      }
      var nodes = ixEl.querySelectorAll('[data-bot-id="' + id + '"]');
      for (var i = 0; i < nodes.length; i++) { nodes[i].textContent = ixBotLabel(id); }
      var avatars = ixEl.querySelectorAll('.inbox-row[data-bot-id="' + id + '"] .avatar-mini');
      for (var a = 0; a < avatars.length; a++) { avatars[a].textContent = ixBotInitial(id); }
    });
  }
  function ixLoadBots() {
    if (!ix.repoId) { return; }
    var repoId = ix.repoId;
    request("bot.list", { repoId: repoId }, function (err, data) {
      if (err || !Array.isArray(data) || ix.repoId !== repoId) { return; }
      for (var i = 0; i < data.length; i++) {
        var bot = data[i] || {};
        ix.bots[String(bot.botId || "")] = { name: String(bot.name || ""), deleted: false };
      }
      ixRenderRows();
    });
  }

  // ---- 行 --------------------------------------------------------------------
  function ixRowsForFilter() {
    var states = IX_BUCKET[ix.filter] || [];
    var out = [];
    for (var i = 0; i < ix.rows.length; i++) {
      var state = String(ix.rows[i].state || "");
      if (states.indexOf(state) >= 0) { out.push(ix.rows[i]); }
    }
    return out;
  }
  function ixRowFor(submissionId) {
    for (var i = 0; i < ix.rows.length; i++) {
      if (String(ix.rows[i].submissionId || "") === submissionId) { return ix.rows[i]; }
    }
    return null;
  }
  function ixStatText(sub, detail) {
    var when = relativeTime(ixNumber(sub.createdAt), Date.now());
    var stat = detail && detail.stat ? detail.stat : null;
    if (stat) {
      return "+" + ixNumber(stat.insertions) + " −" + ixNumber(stat.deletions) + " · " + when;
    }
    return ixShortSha(sub.headSha) + " → " + ixShortSha(sub.baseSha) + " · " + when;
  }
  function ixNumber(value) {
    var number = Number(value);
    return isFinite(number) ? number : 0;
  }
  function ixCommentCount(detail) {
    var total = 0;
    var groups = detail && Array.isArray(detail.comments) ? detail.comments : [];
    for (var i = 0; i < groups.length; i++) {
      var comments = groups[i] && Array.isArray(groups[i].comments) ? groups[i].comments : [];
      total += comments.length;
    }
    return total;
  }
  function ixRoundNo(detail) {
    var rounds = detail && Array.isArray(detail.rounds) ? detail.rounds : [];
    var max = 0;
    for (var i = 0; i < rounds.length; i++) {
      max = Math.max(max, ixNumber(rounds[i].roundNo));
    }
    return max;
  }
  function ixPolicyCodes(policy) {
    var out = [];
    var blockers = policy && Array.isArray(policy.blockers) ? policy.blockers : [];
    for (var i = 0; i < blockers.length; i++) {
      out.push(String((blockers[i] && blockers[i].code) || ""));
    }
    return out;
  }
  function ixNextActor(policy) {
    var codes = ixPolicyCodes(policy);
    var effective = String((policy && policy.effective) || "");
    if (codes.indexOf("NO_REVIEWER") >= 0) {
      return { text: "由你决定（无维护者可指派）", manual: true, noReviewer: true };
    }
    var reviewer = policy && policy.reviewerBotId ? String(policy.reviewerBotId) : "";
    if (reviewer) {
      return {
        text: "等待 " + ixBotLabel(reviewer),
        manual: effective === "manual", noReviewer: false
      };
    }
    if (effective === "manual") {
      return { text: "由你决定（manual）", manual: true, noReviewer: false };
    }
    return { text: "等待评审", manual: false, noReviewer: false };
  }
  function ixMetaExtra(detail) {
    if (!detail) { return ""; }
    var parts = [];
    var round = ixRoundNo(detail);
    if (round > 0) { parts.push("第 " + round + " 轮"); }
    var comments = ixCommentCount(detail);
    parts.push(comments + " 条评论");
    var next = ixNextActor(detail.policy || {});
    parts.push(next.text);
    return parts.join(" · ");
  }

  function ixBuildRow(sub) {
    var submissionId = String(sub.submissionId || "");
    var state = String(sub.state || "");
    var label = IX_STATE_LABEL[state] || { text: state || "未知", cls: "neutral" };
    var botId = String(sub.botId || "");
    var item = document.createElement("div");
    item.className = "ix-item";
    item.dataset.submission = submissionId;
    var row = document.createElement("div");
    row.className = "inbox-row";
    row.dataset.submission = submissionId;
    row.dataset.state = state;
    row.dataset.source = "submission.list";
    row.dataset.botId = botId;
    row.setAttribute("role", "button");
    row.setAttribute("tabindex", "0");
    row.setAttribute("aria-expanded", "false");
    var avatar = document.createElement("span");
    avatar.className = "avatar-mini";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = ixBotInitial(botId);
    var mid = document.createElement("div");
    mid.className = "mid";
    var title = document.createElement("a");
    title.className = "title";
    title.href = "#";
    title.textContent = String(sub.title || "（无标题提交）");
    var meta = document.createElement("div");
    meta.className = "meta";
    var who = document.createElement("span");
    who.className = "who";
    who.dataset.botId = botId;
    who.textContent = ixBotLabel(botId);
    meta.appendChild(who);
    meta.appendChild(document.createTextNode(" · "));
    var badge = document.createElement("span");
    badge.className = "lbl " + label.cls;
    badge.dataset.state = state;
    badge.textContent = label.text;
    meta.appendChild(badge);
    var extra = document.createElement("span");
    extra.className = "ix-meta-extra";
    extra.dataset.source = "submission.get";
    extra.textContent = " · " + ixShortSha(sub.headSha) + " → " + ixShortSha(sub.baseSha);
    meta.appendChild(extra);
    mid.appendChild(title);
    mid.appendChild(meta);
    var stat = document.createElement("span");
    stat.className = "stat";
    stat.dataset.source = "submission.get";
    stat.textContent = ixStatText(sub, null);
    // 已经补过的行在**重画**（切筛选 / 行动后重读）时立刻带上真统计，不等第二次回包。
    var cached = ix.details[submissionId];
    if (cached) {
      stat.textContent = ixStatText(sub, cached);
      extra.textContent = " · " + ixMetaExtra(cached);
    }
    row.appendChild(avatar);
    row.appendChild(mid);
    row.appendChild(stat);
    var detail = document.createElement("div");
    detail.className = "ix-detail";
    detail.dataset.source = "submission.get";
    detail.hidden = true;
    item.appendChild(row);
    item.appendChild(detail);
    row.addEventListener("click", function (ev) {
      if (ev.target && ev.target.closest && ev.target.closest("a")) { ev.preventDefault(); }
      ixToggleRow(submissionId);
    });
    row.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
        ev.preventDefault();
        ixToggleRow(submissionId);
      }
    });
    return item;
  }

  function ixRenderRows() {
    if (!ixRows) { return; }
    var rows = ixRowsForFilter();
    ixRows.textContent = "";
    ixEmpty.dataset.empty = IX_EMPTY_TEXT;
    if (!ix.rows.length) {
      ixEmpty.hidden = false;
      ixEmpty.textContent = "";
      var strong = document.createElement("b");
      strong.textContent = "还没有提交";
      ixEmpty.appendChild(strong);
      ixEmpty.appendChild(document.createTextNode(
        " · 派活给 Bot 后，它完成工作会在这里请求评审"));
      return;
    }
    ixEmpty.hidden = rows.length !== 0;
    if (!rows.length) {
      ixEmpty.textContent = IX_FILTER_EMPTY;
      return;
    }
    for (var i = 0; i < rows.length; i++) {
      ixRows.appendChild(ixBuildRow(rows[i]));
    }
    ixEnrichVisible(rows);
    if (ix.openId) { ixExpand(ix.openId, true); }
  }

  function ixEnrichVisible(rows) {
    var limit = Math.min(rows.length, IX_ENRICH_MAX);
    for (var i = 0; i < limit; i++) { ixEnrichRow(rows[i]); }
  }
  function ixEnrichRow(sub, force) {
    var submissionId = String((sub && sub.submissionId) || "");
    if (!submissionId) { return; }
    if (!force && (ix.details[submissionId] || ix.enrichTokens[submissionId])) { return; }
    var token = ++ix.detailSeq;
    ix.enrichTokens[submissionId] = token;
    request("submission.get", { submissionId: submissionId }, function (err, data) {
      if (ix.enrichTokens[submissionId] !== token) { return; }
      delete ix.enrichTokens[submissionId];
      // 补不成就**不补**：行上留着 head→base 的短 sha，不编造 +N −M。
      if (err || !data || !data.submission) { return; }
      ix.details[submissionId] = data;
      ixApplyDetail(submissionId);
    });
  }
  function ixApplyDetail(submissionId) {
    var detail = ix.details[submissionId];
    var item = ixEl.querySelector('.ix-item[data-submission="' + submissionId + '"]');
    if (!detail || !item) { return; }
    var sub = ixRowFor(submissionId) || detail.submission || {};
    var stat = item.querySelector(".inbox-row .stat");
    if (stat) { stat.textContent = ixStatText(sub, detail); }
    var extra = item.querySelector(".inbox-row .ix-meta-extra");
    if (extra) {
      extra.textContent = " · " + ixMetaExtra(detail);
      if (detail.policy) { extra.dataset.policy = String(detail.policy.effective || ""); }
    }
    var host = item.querySelector(".ix-detail");
    if (host && host.hidden === false) { ixRenderDetail(host, submissionId); }
  }

  function ixToggleRow(submissionId) {
    var item = ixEl.querySelector('.ix-item[data-submission="' + submissionId + '"]');
    if (!item) { return; }
    var row = item.querySelector(".inbox-row");
    var open = row && row.getAttribute("aria-expanded") === "true";
    ixExpand(submissionId, !open);
  }
  function ixExpand(submissionId, open) {
    var item = ixEl.querySelector('.ix-item[data-submission="' + submissionId + '"]');
    if (!item) { return; }
    var row = item.querySelector(".inbox-row");
    var host = item.querySelector(".ix-detail");
    if (!row || !host) { return; }
    if (!open) {
      row.setAttribute("aria-expanded", "false");
      host.hidden = true;
      host.textContent = "";
      if (ix.openId === submissionId) { ix.openId = ""; }
      return;
    }
    ix.openId = submissionId;
    row.setAttribute("aria-expanded", "true");
    host.hidden = false;
    if (ix.details[submissionId]) { ixRenderDetail(host, submissionId); return; }
    host.textContent = "正在读取提交详情…";
    var sub = ixRowFor(submissionId);
    if (sub) { ixEnrichRow(sub, true); }
  }

  function ixRenderDetail(host, submissionId) {
    var detail = ix.details[submissionId];
    if (!detail || !detail.submission) { return; }
    var sub = detail.submission;
    var state = String(sub.state || "");
    var label = IX_STATE_LABEL[state] || { text: state || "未知", cls: "neutral" };
    host.textContent = "";
    var head = document.createElement("div");
    head.className = "ix-detail-h";
    var stateLabel = document.createElement("span");
    stateLabel.className = "lbl " + label.cls;
    stateLabel.textContent = label.text;
    head.appendChild(stateLabel);
    var roundNo = ixRoundNo(detail);
    var stats = document.createElement("span");
    stats.textContent = (roundNo > 0 ? "第 " + roundNo + " 轮" : "还没有轮次")
      + " · " + ixCommentCount(detail) + " 条评论";
    head.appendChild(stats);
    var shas = document.createElement("code");
    shas.textContent = ixShortSha(sub.headSha) + " → " + ixShortSha(sub.baseSha);
    head.appendChild(shas);
    host.appendChild(head);
    var policy = detail.policy || {};
    var next = ixNextActor(policy);
    var policyLine = document.createElement("p");
    policyLine.className = "ix-policy";
    policyLine.dataset.source = "submission.get#policy";
    var modeLabel = document.createElement("span");
    modeLabel.className = "lbl neutral";
    modeLabel.textContent = "策略 " + String(policy.effective || "—")
      + "（配置 " + String(policy.configured || "—") + "）";
    policyLine.appendChild(modeLabel);
    var codes = ixPolicyCodes(policy);
    var nextText = document.createTextNode(
      "下一步：" + next.text + (codes.length ? " · 阻塞：" + codes.join(" / ") : ""));
    policyLine.appendChild(nextText);
    policyLine.dataset.noReviewer = next.noReviewer ? "1" : "0";
    policyLine.dataset.manual = next.manual ? "1" : "0";
    host.appendChild(policyLine);
    if (sub.body) {
      var body = document.createElement("p");
      body.className = "ix-body";
      body.textContent = String(sub.body);
      host.appendChild(body);
    }
    var acts = document.createElement("div");
    acts.className = "ix-acts";
    var handoff = document.createElement("button");
    handoff.type = "button";
    handoff.className = "btn";
    handoff.dataset.source = "review.start";
    handoff.textContent = "交给维护者评审";
    handoff.title = "调用 review.start：把这条提交交给评审";
    var disabledReason = "";
    if (state === "in_review") {
      disabledReason = next.noReviewer
        ? "已经在评审中；M4 没有可指派的维护者（NO_REVIEWER），由你决定"
        : "已经在评审中";
    } else if (state !== "open") {
      disabledReason = "这条提交已经进入终态（" + (label.text || state) + "），不能再交给评审";
    }
    if (disabledReason) {
      handoff.disabled = true;
      handoff.title = disabledReason;
      handoff.dataset.disabledReason = disabledReason;
    }
    handoff.addEventListener("click", function () {
      ixHandoff(submissionId, handoff, host);
    });
    acts.appendChild(handoff);
    var note = document.createElement("span");
    note.className = "note";
    note.textContent = "完整的提交页（轮次 / 评论 / 决定 / 集成）属于 U05。";
    acts.appendChild(note);
    host.appendChild(acts);
    var report = document.createElement("p");
    report.className = "ix-report";
    report.setAttribute("role", "alert");
    report.hidden = true;
    host.appendChild(report);
  }

  // 交给评审：唯一动作是 `review.start`；应答是行状态的第一来源，随后从服务端重读。
  function ixHandoff(submissionId, button, host) {
    if (!submissionId || !button || button.disabled) { return; }
    var report = host.querySelector(".ix-report");
    button.disabled = true;
    if (report) { report.textContent = ""; report.hidden = true; }
    request("review.start", { submissionId: submissionId }, function (err, data) {
      if (err) {
        button.disabled = false;
        if (report) {
          report.hidden = false;
          report.textContent = "交给评审失败：" + errorText(String(err)) + "（" + err + "）";
        }
        return;
      }
      var state = String((data && data.state) || "in_review");
      var sub = ixRowFor(submissionId);
      if (sub) { sub.state = state; }
      delete ix.details[submissionId];
      ixLoad(submissionId);
      toast("已交给评审");
    });
  }

  // ---- 读：列表 + 计数（服务端才是唯一真相） ----------------------------------
  function ixLoad(expandId) {
    if (!ix.repoId) { ixSetState("idle", IX_IDLE_HINT); return; }
    var repoId = ix.repoId;
    var token = ++ix.token;
    ix.openId = String(expandId || "");
    ixSkel.hidden = false;
    ixClearError();
    ixSetState("loading", "正在读取收件箱…");
    ixLoadBots();
    request("submission.list", { repoId: repoId, limit: IX_LIMIT }, function (err, data) {
      if (token !== ix.token) { return; }
      ixSkel.hidden = true;
      if (err) {
        ixSetState("error", IX_FALLBACK);
        ixShowError(err);
        return;
      }
      var payload = data || {};
      ix.counts = payload.counts && typeof payload.counts === "object" ? payload.counts : null;
      ix.rows = Array.isArray(payload.submissions) ? payload.submissions : [];
      ix.details = {};
      ix.enrichTokens = {};
      ix.loaded = true;
      ixRenderCounts();
      ixRenderRows();
      ixUpdateTruncation();
      ixSetState(ix.rows.length ? "ready" : "empty",
        ix.rows.length ? "共 " + ix.rows.length + " 条提交" : IX_EMPTY_TEXT);
      ixApplyFilterUi();
      ixSyncDispatch();
      ixRailCounts[repoId] = ix.counts;
      delete ixRailFailed[repoId];
      ixApplyRailBadge(repoId);
    });
  }

  function ixUpdateTruncation() {
    var total = ixTotalCount();
    if (total !== null && total > ix.rows.length) {
      ixTrunc.hidden = false;
      ixTrunc.textContent = "显示前 " + ix.rows.length + " 条（共 " + total + " 条）";
    } else {
      ixTrunc.hidden = true;
      ixTrunc.textContent = "";
    }
  }

  // ---- 状态机文案 + 入口同步 --------------------------------------------------
  function ixSyncDispatch() {
    if (!ixDispatchBtn) { return; }
    var ready = ix.repoId !== "";
    ixDispatchBtn.disabled = !ready;
    ixDispatchBtn.title = ready ? "派活给这个仓库的 Bot" : "先选一个仓库";
  }
  function ixSyncOffline() {
    if (!ixOffline || !ix) { return; }
    var offline = statusEl.dataset.state !== "connected";
    ixOffline.hidden = !(offline && ix.repoId !== "");
  }
  function ixOnConnection(state) {
    if (!ix) { return; }
    ixSyncOffline();
    if (state !== "connected") { return; }
    if (ix.repoId) { ixLoad(); }
    ixLoadRailCounts();
  }

  // ---- Q11 入口：仓库行徽标 + 仓库 chrome 链接 -------------------------------
  function ixRepoNameOf(repoId) {
    for (var i = 0; i < railRepos.length; i++) {
      if (String(railRepos[i].repoId || "") === String(repoId)) {
        return String(railRepos[i].name || "（未命名仓库）");
      }
    }
    return "";
  }
  function ixBadgeRepoId(badge) {
    var row = badge && badge.closest ? badge.closest(".crepo") : null;
    return row ? String(row.dataset.railRepoId || "") : "";
  }
  function ixBindBadge(badge) {
    if (badge.dataset.bound === "1") { return; }
    badge.dataset.bound = "1";
    var open = function (ev) {
      if (ev && ev.stopPropagation) { ev.stopPropagation(); }
      if (ev && ev.preventDefault) { ev.preventDefault(); }
      var repoId = ixBadgeRepoId(badge);
      if (repoId) { ixOpen(repoId, ixRepoNameOf(repoId)); }
    };
    badge.addEventListener("click", open);
    badge.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") { open(ev); }
    });
  }
  function ixApplyRailBadge(repoId) {
    var id = String(repoId || "");
    if (!id) { return; }
    var rows = railEl.querySelectorAll(".crepo");
    var row = null;
    for (var r = 0; r < rows.length; r++) {
      if (String(rows[r].dataset.railRepoId || "") === id) { row = rows[r]; break; }
    }
    if (!row) { return; }
    var counts = ixRailCounts[id];
    var pending = ixPendingCount(counts);
    var badge = row.querySelector(".icnt");
    if (pending === null) {
      // 未知不是 0：读失败不画数字，但行上留下「未知」的痕迹（title 说清楚）。
      if (badge) { badge.hidden = true; }
      row.dataset.inboxState = "unknown";
      row.title = "收件箱数量读取失败：未知";
      return;
    }
    if (pending <= 0) {
      if (badge) { badge.hidden = true; }
      row.dataset.inboxState = "0";
      row.removeAttribute("title");
      if (selectedRepoId === id) { ixSetChromeCount(counts); }
      return;
    }
    if (!badge) {
      badge = document.createElement("span");
      badge.className = "icnt";
      badge.setAttribute("role", "button");
      badge.setAttribute("tabindex", "0");
      badge.dataset.inbox = "";
      badge.dataset.source = "submission.list#counts";
      var countPill = row.querySelector(".cnt");
      if (countPill && countPill.nextSibling) { row.insertBefore(badge, countPill.nextSibling); }
      else { row.appendChild(badge); }
    }
    badge.hidden = false;
    badge.textContent = String(pending);
    badge.title = pending + " 条待审提交 · 点击打开变更收件箱";
    badge.setAttribute("aria-label", pending + " 条待审提交，打开变更收件箱");
    ixBindBadge(badge);
    row.dataset.inboxState = String(pending);
    row.removeAttribute("title");
    if (selectedRepoId === id) { ixSetChromeCount(counts); }
  }
  function ixApplyAllRailBadges() {
    for (var i = 0; i < railRepos.length; i++) {
      ixApplyRailBadge(String(railRepos[i].repoId || ""));
    }
  }
  function ixLoadRailCounts() {
    var token = ++ixRailToken;
    for (var i = 0; i < railRepos.length; i++) {
      (function (repoId) {
        request("submission.list", { repoId: repoId, limit: 1 }, function (err, data) {
          if (token !== ixRailToken) { return; }
          if (err || !data || !data.counts) {
            delete ixRailCounts[repoId];
            ixRailFailed[repoId] = true;
          } else {
            delete ixRailFailed[repoId];
            ixRailCounts[repoId] = data.counts;
          }
          ixApplyRailBadge(repoId);
        });
      }(String(railRepos[i].repoId || "")));
    }
  }
  function ixSetChromeCount(counts) {
    if (!ixChromeCount) { return; }
    var pending = ixPendingCount(counts);
    if (pending === null || pending <= 0) {
      ixChromeCount.hidden = true;
      ixChromeCount.textContent = "";
      return;
    }
    ixChromeCount.hidden = false;
    ixChromeCount.textContent = String(pending);
  }
  function ixOpen(repoId, name) {
    var id = String(repoId || "");
    if (!id) { return; }
    ix.repoId = id;
    ix.repoName = name || ixRepoNameOf(id);
    selection = { kind: "repo", id: id };
    applyRailSelection();
    selectRepo(id, ix.repoName);
    ix.filter = "pending";
    ix.details = {};
    ix.enrichTokens = {};
    ix.loaded = false;
    ix.openId = "";
    mainPane.dataset.view = "inbox";
    if (typeof applySideState === "function") { applySideState(); }
    if (ixRepoLabel) { ixRepoLabel.textContent = "仓库：" + (ix.repoName || "—"); }
    if (ixChromeCount) { ixSetChromeCount(ixRailCounts[id] || null); }
    ixRenderCounts();
    ixApplyFilterUi();
    ixSyncDispatch();
    ixSyncOffline();
    ixSetState("loading", "正在读取收件箱…");
    ixLoad();
  }

  // ---- Q9 弹窗：Bot + 工作流 + prompt → task.dispatch ------------------------
  var dispatchModal = document.getElementById("dispatch-modal");
  var dispatchRepo = document.getElementById("dispatch-repo");
  var dispatchBotSelect = document.getElementById("dispatch-bot");
  var dispatchWsSelect = document.getElementById("dispatch-ws");
  var dispatchWsHint = document.getElementById("dispatch-ws-hint");
  var dispatchPrompt = document.getElementById("dispatch-prompt");
  var dispatchSubmit = document.getElementById("dispatch-submit");
  var dispatchBusy = false;
  var dispatchWsLoading = false;   // 工作流列表没读完之前不许派（否则会拿 auto 撞 BUSY）
  var dispatchWsRows = [];
  var dispatchWsToken = 0;

  function ixWsById(workstreamId) {
    for (var i = 0; i < dispatchWsRows.length; i++) {
      if (String(dispatchWsRows[i].workstreamId || "") === String(workstreamId)) {
        return dispatchWsRows[i];
      }
    }
    return null;
  }
  function ixSyncDispatchSubmit() {
    if (!dispatchSubmit) { return; }
    var bot = String(dispatchBotSelect.value || "");
    var prompt = String(dispatchPrompt.value || "").trim();
    dispatchSubmit.disabled = dispatchBusy || dispatchWsLoading || !bot || !prompt;
  }
  function ixLoadDispatchBots() {
    if (!dispatchBotSelect) { return; }
    var repoId = ix.repoId;
    dispatchBotSelect.textContent = "";
    var waiting = document.createElement("option");
    waiting.value = "";
    waiting.textContent = "正在读取 Bot…";
    dispatchBotSelect.appendChild(waiting);
    request("bot.list", { repoId: repoId }, function (err, data) {
      if (ix.repoId !== repoId) { return; }
      dispatchBotSelect.textContent = "";
      var bots = !err && Array.isArray(data) ? data : [];
      if (!bots.length) {
        var none = document.createElement("option");
        none.value = "";
        none.textContent = "（这个仓库还没有 Bot）";
        dispatchBotSelect.appendChild(none);
        dispatchWsHint.textContent = "这个仓库还没有 Bot：先用「新建 Bot」建一个，再派活。";
        ixSyncDispatchSubmit();
        return;
      }
      for (var i = 0; i < bots.length; i++) {
        var bot = bots[i] || {};
        var option = document.createElement("option");
        option.value = String(bot.botId || "");
        option.textContent = String(bot.name || "（未命名 Bot）")
          + " · " + String(bot.permission || "—");
        dispatchBotSelect.appendChild(option);
      }
      ixSyncDispatchSubmit();
      ixLoadDispatchWs(String(dispatchBotSelect.value || ""));
    });
  }
  function ixLoadDispatchWs(botId) {
    if (!dispatchWsSelect) { return; }
    var repoId = ix.repoId;
    var token = ++dispatchWsToken;
    dispatchWsSelect.textContent = "";
    var auto = document.createElement("option");
    auto.value = "auto";
    auto.textContent = "自动分配新工作流";
    dispatchWsSelect.appendChild(auto);
    dispatchWsRows = [];
    dispatchWsLoading = true;
    ixSyncDispatchSubmit();
    if (!botId) {
      dispatchWsLoading = false;
      dispatchWsHint.textContent = "先选一个 Bot。";
      ixSyncDispatchSubmit();
      return;
    }
    dispatchWsHint.textContent = "正在读取工作流…";
    request("workstream.list", { repoId: repoId }, function (err, data) {
      if (token !== dispatchWsToken) { return; }
      dispatchWsLoading = false;
      if (err) {
        dispatchWsHint.textContent = "读取工作流失败：" + errorText(String(err))
          + "；只能自动分配（派活时新建一条）。";
        ixSyncDispatchSubmit();
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      for (var i = 0; i < rows.length; i++) {
        var ws = rows[i] || {};
        if (String(ws.botId || "") !== botId) { continue; }
        if (String(ws.state || "") !== "active") { continue; }
        dispatchWsRows.push(ws);
        var option = document.createElement("option");
        option.value = String(ws.workstreamId || "");
        option.textContent = String(ws.branch || ws.workstreamId || "（工作流）") + "（已分配）";
        dispatchWsSelect.appendChild(option);
      }
      dispatchWsHint.textContent = dispatchWsRows.length
        ? "这条 Bot 已有 " + dispatchWsRows.length + " 条活动工作流；默认选第一条。"
        : "这个 Bot 还没有活动工作流；派活时自动分配一条。";
      // 有活动工作流时默认选它：选「自动分配」会再申请一条新的，内核会以 BUSY 拒绝
      // （一个 Bot 同时只能有一条活动工作流）——默认值不该是那条更差的路。
      if (dispatchWsRows.length) {
        dispatchWsSelect.value = String(dispatchWsRows[0].workstreamId || "auto");
      }
      ixSyncDispatchSubmit();
    });
  }
  function ixOpenDispatch() {
    if (!ix.repoId || !dispatchModal) { return; }
    dispatchBusy = false;
    dispatchPrompt.value = "";
    dispatchRepo.textContent = " · " + (ix.repoName || "—");
    dialogError(dispatchModal, "");
    dispatchSubmit.textContent = "派活";
    dispatchSubmit.disabled = true;
    openDialog(dispatchModal, dispatchBotSelect);
    ixLoadDispatchBots();
  }
  function ixTaskNoteText() {
    var state = ixNote.dataset.state || "";
    return "已派活 · 任务 " + ix.noteTask
      + (ix.noteBotId ? " · " + ixBotLabel(ix.noteBotId) : "")
      + (ix.noteBranch ? " · 工作流 " + ix.noteBranch : "")
      + " · 状态 " + (IX_TASK_TEXT[state] || state || "queued");
  }
  function ixNoteTask(taskId, state, botId, workstream) {
    ix.noteTask = String(taskId || "");
    ix.noteBotId = String(botId || "");
    ix.noteBranch = workstream ? String(workstream.branch || "") : "";
    ixNote.dataset.taskId = ix.noteTask;
    ixNote.dataset.state = String(state || "queued");
    ixNote.textContent = ixTaskNoteText();
    ixNote.hidden = false;
  }
  function ixOnTaskEvent(data) {
    if (!data || !ix.noteTask) { return; }
    if (String(data.taskId || "") !== ix.noteTask) { return; }
    ixNote.dataset.state = String(data.state || "");
    ixNote.textContent = ixTaskNoteText()
      + (data.errorCode ? " · " + errorText(String(data.errorCode)) : "");
  }
  function ixDispatch() {
    if (dispatchBusy || !ix.repoId) { return; }
    var botId = String(dispatchBotSelect.value || "");
    var prompt = String(dispatchPrompt.value || "").trim();
    dialogError(dispatchModal, "");
    if (!botId) { dialogError(dispatchModal, "先选一个 Bot"); return; }
    if (!prompt) { dialogError(dispatchModal, "写一句要它做什么"); return; }
    dispatchBusy = true;
    dispatchSubmit.disabled = true;
    dispatchSubmit.textContent = "派活中…";
    var choice = String(dispatchWsSelect.value || "auto");
    var finish = function () {
      dispatchBusy = false;
      dispatchSubmit.textContent = "派活";
      ixSyncDispatchSubmit();
    };
    var sendTask = function (workstream) {
      request("task.dispatch", { botId: botId, prompt: prompt }, function (err, data) {
        finish();
        if (err) {
          dialogError(dispatchModal, "派活失败：" + errorText(String(err)) + "（" + err + "）"
            + (workstream ? "；工作流 " + String(workstream.branch || "") + " 已分配" : ""));
          return;
        }
        var taskId = String((data && data.taskId) || "");
        if (!taskId) {
          // 内核没给 taskId 就不许自己编一个（U06-S05 的反向注入钉在这里）。
          dialogError(dispatchModal, "派活失败：内核没有返回任务 id");
          return;
        }
        ixNoteTask(taskId, String((data && data.state) || "queued"), botId, workstream);
        closeDialog(dispatchModal, false);
        toast("已派活给 " + ixBotLabel(botId));
      });
    };
    if (choice === "auto") {
      request("workstream.allocate", { repoId: ix.repoId, botId: botId }, function (err, ws) {
        if (err) {
          finish();
          dialogError(dispatchModal,
            "分配工作流失败：" + errorText(String(err)) + "（" + err + "）");
          return;
        }
        sendTask(ws || null);
      });
    } else {
      sendTask(ixWsById(choice));
    }
  }

  // ---- 事件接线（只在这里加监听；不改 U01a/U04 的行语义） ---------------------
  if (ixSide) {
    ixSide.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-ix-filter]") : null;
      if (!node) { return; }
      ix.filter = String(node.dataset.ixFilter || "pending");
      ixApplyFilterUi();
      ixRenderRows();
      ixEl.dataset.filter = ix.filter;
    });
  }
  if (ixTabs) {
    ixTabs.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-ix-tab]") : null;
      if (!node) { return; }
      ix.filter = String(node.dataset.ixTab || "pending");
      ixApplyFilterUi();
      ixRenderRows();
      ixEl.dataset.filter = ix.filter;
    });
  }
  if (ixDispatchBtn) { ixDispatchBtn.addEventListener("click", ixOpenDispatch); }
  if (dispatchBotSelect) {
    dispatchBotSelect.addEventListener("change", function () {
      ixSyncDispatchSubmit();
      ixLoadDispatchWs(String(dispatchBotSelect.value || ""));
    });
  }
  if (dispatchPrompt) {
    dispatchPrompt.addEventListener("input", ixSyncDispatchSubmit);
    dispatchPrompt.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) {
        ev.preventDefault();
        ixDispatch();
      }
    });
  }
  if (dispatchSubmit) { dispatchSubmit.addEventListener("click", ixDispatch); }
  if (ixChromeLink) {
    ixChromeLink.addEventListener("click", function (ev) {
      ev.preventDefault();
      if (selectedRepoId) { ixOpen(selectedRepoId, selectedRepoName); }
    });
  }
  var ixOfflineRetry = document.getElementById("ix-offline-retry");
  if (ixOfflineRetry) {
    ixOfflineRetry.addEventListener("click", function () {
      if (typeof reconnect === "function") { reconnect(); }
    });
  }
  function ixApplyDeepLink() {
    if (ix.deepLinkDone) { return; }
    var wanted = null;
    try {
      wanted = new URLSearchParams(window.location.search).get("page");
    } catch (e) { wanted = null; }
    if (wanted !== "inbox" || !railRepos.length) { return; }
    ix.deepLinkDone = true;
    ixOpen(String(railRepos[0].repoId || ""), String(railRepos[0].name || ""));
  }
  ixSyncDispatch();
  ixSetState("idle", IX_IDLE_HINT);

  // ---- 候选详情卡（S11）----------------------------------------------------
  function resetCandidate(state, text) {
    currentCandidate = null;
    candidateEl.dataset.state = state;
    candidateState.textContent = text;
    candidateEmpty.hidden = state !== "empty";
    candidateError.textContent = "";
    candidateError.hidden = true;
    candidateBranch.textContent = "";
    candidateStat.textContent = "";
    candidateReason.value = "";
    candidateReasonNote.textContent = "";
    candidateRejectReason.textContent = "";
    candidateRejectReason.hidden = true;
  }

  function showCandidateError(text) {
    candidateError.textContent = text;
    candidateError.hidden = false;
    candidateEl.dataset.state = "error";
  }

  function reviewLabelFor(state) {
    var labels = { local_only: "仅本地", pushed: "已推远端", pr_open: "PR 待审",
      approved: "已批准", rejected: "已拒绝" };
    return labels[state] || String(state || "");
  }
  function permissionHint() {
    var ids = Object.keys(botPermissions);
    var perm = selectedBotId ? String(botPermissions[selectedBotId] || "")
      : (ids.length === 1 ? String(botPermissions[ids[0]] || "") : "");
    var enough = perm === "L1" || perm === "L2" || perm === "L2+";
    candidateApprove.disabled = !enough;
    candidateReject.disabled = !enough;
    candidateReasonNote.textContent = enough ? "" : "需要 L1 以上，当前 " + (perm || "未知");
  }
  function trackCandidate(candidate) {
    currentCandidate = candidate;
    candidateEl.dataset.state = String(candidate.reviewState || "done");
    candidateState.textContent = "候选 · " + reviewLabelFor(candidate.reviewState);
    candidateBranch.textContent = "分支 " + String(candidate.branch || "");
    candidateStat.textContent = "变更 +" + String(candidate.insertions || 0)
      + " −" + String(candidate.deletions || 0) + " · " + String(candidate.filesChanged || 0)
      + " 个文件";
    candidateReason.value = "";
    candidateReasonNote.textContent = "";
    candidateRejectReason.textContent = candidate.rejectReason
      ? "拒绝理由：" + String(candidate.rejectReason) : "";
    candidateRejectReason.hidden = !candidate.rejectReason;
    permissionHint();
    candidateError.textContent = "";
    candidateError.hidden = true;
  }

  // S13：审核动作。服务端判状态机；页面只按当前 Bot 的权限给提示（D4）。
  function submitReview(kind) {
    if (!currentCandidate) { return; }
    var id = String(currentCandidate.candidateId || "");
    if (!id) { return; }
    var params = { candidateId: id };
    if (kind === "reject") {
      var reason = candidateReason.value.trim();
      if (reason) { params.reason = reason; }
    }
    candidateApprove.disabled = true;
    candidateReject.disabled = true;
    request("candidate." + kind, params, function (err, data) {
      if (err) {
        candidateApprove.disabled = false;
        candidateReject.disabled = false;
        showCandidateError(kind === "approve"
          ? "批准失败（" + err + "）" : "拒绝失败（" + err + "）");
        return;
      }
      if (data) { trackCandidate(data); }
      loadInbox();   // 默认列表隐藏 rejected（D7）
    });
  }

  // 事件只带 {candidateId, taskId}（07 §3）：细节走 candidate.list 取，不塞进事件载荷。
  function loadCandidate(taskId) {
    if (!selectedRepoId || !taskId) { return; }
    request("candidate.list", { repoId: selectedRepoId, taskId: taskId }, function (err, data) {
      if (err) { showCandidateError("读取候选失败（" + errorText(err) + "）"); return; }
      if (Array.isArray(data) && data.length > 0) { trackCandidate(data[0]); return; }
      resetCandidate("empty", "");   // S18 D5：这个仓库/任务真的没有候选
    });
  }

  // 刷新后没有在途事件：选仓库时取该仓库最近一条候选（列表按 createdAt DESC）。
  function loadLatestCandidate() {
    if (!selectedRepoId) { return; }
    request("candidate.list", { repoId: selectedRepoId }, function (err, data) {
      if (err) { return; }  // 列表页的空态/错误由 S12 管，这里静默留 idle
      if (Array.isArray(data) && data.length > 0) { trackCandidate(data[0]); return; }
      resetCandidate("empty", "");   // S18 D5：选中的仓库确实还没有候选
    });
  }

  function openCandidateDiff() {
    if (!currentCandidate) { return; }
    // 复用 S5 的渲染件：SHAs 是 git 产出的 40 位 hex，通过 ref_name_ok 的入站校验。
    requestDiff(String(currentCandidate.baseSha), String(currentCandidate.headSha));
  }

  function onCandidateProposed(data) {
    if (!data || String(data.taskId) !== currentTaskId) { return; }
    candidateEl.dataset.state = "loading";
    candidateState.textContent = "正在读取候选…";
    loadCandidate(String(data.taskId));
    loadInbox();   // S12：新候选也要立即出现在收件箱（同一个 repo，筛选保留）
  }

  function subscribeTopics() {
    // 02b §2.3：重连后必须重新订阅（内核不保存订阅状态，订阅随连接死）。
    // U01c：`run.started` / `run.updated` 也订阅——左栏的状态点必须对**任何** Bot 的回合有反应，
    // 不只是你正开着的那个会话（会话渲染器只认自己那一个 surface）。
    send("subscribe", { topics: ["task.updated", "candidate.proposed", "candidate.updated",
      "run.started", "run.updated"] });
  }

  function selectRepo(repoId, name) {
    if (!repoId) { return; }
    selectedRepoId = repoId;
    selectedRepoName = name;
    applyRepoSelection();
    // S7 D9：基础分支输入框预填这个仓库的默认分支（用户可以改；游离 HEAD 时留空）。
    workspaceBase.value = repoDefaultBranches[repoId] || "";
    // S5 D9：切仓库 → 差异面板回 idle 并清空 patch/stat/error/选中行，标题跟着仓库名变。
    // 显式重选同一个仓库也会清空（用户正在看的对比就此结束，不静默留着旧结果）。
    resetDiff("idle", DIFF_HINT);
    // S6 D8：切仓库 → 选中的 Bot 作废，charter 面板回 idle 并清空；Bots 区按新仓库重取。
    selectedBotId = null;
    selectedBotName = "";
    resetCharter("idle", CHARTER_HINT);
    loadBots();
    loadBranches();
    // S7 D9：切仓库 → 工作区卡片按新仓库重读（清空旧的路径与分支，不留上一个仓库的结果）。
    loadWorkspace();
    // S11：刷新/换仓库后取这个仓库最近一条候选，详情不会因为刷新就消失。
    resetCandidate("idle", CANDIDATE_HINT);
    loadLatestCandidate();
    loadInbox();            // S12：收件箱跟着仓库走（点整行选仓库也会加载）
    // U05：切仓库 → 上一个仓库的提交页作废（深链在选中之后才重开，见 u04ApplyDeepLink）。
    if (typeof u05Reset === "function") { u05Reset(); }
  }

  function submitBind() {
    var path = bindInput.value.trim();
    clearRepoError();
    if (!path) { showRepoError("请输入仓库路径"); return; }
    if (bindPending) { return; }
    bindPending = true;
    bindButton.disabled = true;
    var id = request("repo.bind", { path: path }, function (err, data) {
      bindPending = false;
      bindButton.disabled = reposEl.dataset.state !== "ready";
      if (err) { showRepoError(errorText(err)); return; }   // 可读中文，不是 console.warn
      bindInput.value = "";
      if (data && typeof data.name === "string") { repoEmpty.hidden = true; }
      loadRepos();                                          // 重读列表：重复绑定靠它去重
    });
    if (id === null) {
      bindPending = false;
      bindButton.disabled = false;
      showRepoError("连接尚未就绪");
    }
  }

"""
