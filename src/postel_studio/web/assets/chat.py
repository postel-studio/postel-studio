"""会话表面：Bot 对话页、群聊页、仓库 Bots tab 的 HTML，以及 U02/U03 的脚本。

由 `assets.py` 按原有截面切开，内容逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

#: U24 的两块样式。按 T134 的规矩放在**模块自己**里（不进 `shell.HEAD`——那是一整页 CSS，
#: 每个 UI 切片都撞它），由 `sections.py` 紧跟 `shell.HEAD` 拼进页面；HTML 解析器的
#: "after head" 插入模式会把 `<style>` 按 "in head" 规则收进 head，所以照样生效。
STYLE: Final = """\
<style>
  /* U24 §2 D1 · 三种工具行的第二种颜色。红色是"东西坏了"的通道；被审批策略挡下的调用**没有**
     坏，所以它用琥珀（--rk-warning），取消/中断用灰（--rk-muted-fg）。行本身仍是同一个
     `.rkb-act-row`：拒绝与失败的区别在词、颜色和第二句话，不在多长出一张卡。 */
  .rkb-act-row .res.deny { color: var(--rk-warning); }
  .rkb-act-row .res.mut { color: var(--rk-muted-fg); }
  .rkb-act-row.wrapped { flex-wrap: wrap; }
  .rkb-act-row .rkb-act-note { flex-basis: 100%; padding-left: 24px; font-size: 12px;
    line-height: 17px; color: var(--rk-muted-fg); overflow-wrap: anywhere; }
  /* U24 §2 D3 · 结算过的审批卡：一行（tag · 工具 · 决定/原因 · 时间 · chevron），点开才看到
     原来的正文。活卡一个字节都不变（`14px 16px` / 16px 圆角 / 三个按钮）。 */
  .rkb-approval.compact { padding: 0; border-radius: 12px; opacity: 1; overflow: hidden; }
  .rkb-approval.compact .ctop { display: flex; align-items: center; gap: 8px; width: 100%;
    margin: 0; padding: 8px 12px; border: 0; background: transparent; cursor: pointer;
    font: inherit; font-size: 12.5px; line-height: 18px; color: var(--rk-muted-fg);
    text-align: left; }
  .rkb-approval.compact .ctop:hover { background: var(--rk-secondary); }
  .rkb-approval.compact .ctop:focus-visible { outline: 2px solid var(--input);
    outline-offset: -2px; }
  .rkb-approval.compact .ctop .ctool { font-family: var(--rk-mono); font-size: 12px;
    color: var(--rk-fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rkb-approval.compact .ctop .cmid { overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; min-width: 0; }
  .rkb-approval.compact .ctop .cwhen { margin-left: auto; flex: none; font-size: 11.5px;
    color: var(--rk-faint); }
  .rkb-approval.compact .ctop .chev { flex: none; color: var(--rk-faint);
    transition: transform .12s; }
  .rkb-approval.compact.open .ctop .chev { transform: rotate(90deg); }
  .rkb-approval.compact .cbody { display: none; padding: 0 12px 12px; }
  .rkb-approval.compact.open .cbody { display: block; padding-top: 2px; }
  .rkb-approval.compact .cbody .top { margin-bottom: 4px; }
  /* U29 · Markdown 网络图片的占位符（规格 U29 D4）。默认关：off 是 inert 的 span；开启后
     https 公网地址是「点击加载图片」的 button；blocked / failed 回到 inert 的 span。加载完成才
     把 <img class="rkb-img-loaded"> 换进文档（失败的请求没有可见的破图图标）。颜色全部取 token。 */
  .rkb-img { display: inline-flex; align-items: baseline; flex-wrap: wrap; gap: 4px 8px;
    max-width: 100%; margin: 2px 0; padding: 5px 10px; border: 1px dashed var(--rk-border);
    border-radius: 10px; background: var(--rk-secondary); color: var(--rk-muted-fg);
    font: inherit; font-size: 12px; line-height: 18px; text-align: left; vertical-align: baseline; }
  button.rkb-img { cursor: pointer; }
  button.rkb-img:hover { border-color: var(--rk-faint); }
  button.rkb-img:focus-visible { outline: 2px solid var(--input); outline-offset: 2px; }
  button.rkb-img[disabled] { cursor: progress; opacity: .8; }
  .rkb-img.blocked { border-style: solid; }
  .rkb-img-host { font-family: var(--rk-mono); font-size: 11.5px; color: var(--rk-fg); }
  .rkb-img-alt { color: var(--rk-muted-fg); overflow-wrap: anywhere; }
  .rkb-img-note { color: var(--rk-faint); }
  .rkb-img-loaded { display: block; max-width: 100%; height: auto; margin: 6px 0;
    border-radius: 10px; }
</style>
"""

VIEWS: Final = """\
  <section class="shell-view" id="view-bot">
    <!-- U02 · Bot 对话页：原型 `.rkb` 的网格（对话列 + 344px 右栏，P:890）；右栏收起由 U01b
         的 `body.side-hidden` 规则撑宽对话列，本刀**不重复实现**收起逻辑。
         `#rkc-sub` / `#rkc-perm` 保留（U01a 的壳断言按它们读「分组」与「权限」），但视觉上
         让位给原型那颗居中胶囊：胶囊里只有头像 + 名字 + 状态（P:941–945），这两段文字进
         屏幕阅读器可见、视觉隐藏的节点，信息不丢、版式与原型一致。 -->
    <div class="rkb" id="bot-rkb">
      <div class="rkb-chat">
        <button class="crail-ibtn side-toggle chat-float on" id="side-toggle-bot" data-side="bot"
                type="button" title="收起右侧栏" aria-label="收起右侧栏" aria-expanded="true"
                aria-controls="bot-panel">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
            aria-hidden="true"><path
            d="M1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1 14.25 16H1.75A1.75 1.75 0
              0 1 0 14.25V1.75C0 .784.784 0 1.75 0ZM1.5 1.75v12.5c0
              .138.112.25.25.25H9.5v-13H1.75a.25.25 0 0 0-.25.25Zm9.5-1.25v13h4.25a.25.25 0 0 0
              .25-.25V1.75a.25.25 0 0 0-.25-.25Z"/></svg>
        </button>
        <div class="rkb-thread" id="bot-thread" role="log" aria-live="polite"
             aria-label="对话">
          <div class="chat-pill">
            <span class="rkb-av" id="rkc-av" aria-hidden="true">
              <i class="e"></i><i class="e"></i></span>
            <span class="nm" id="rkc-name"></span>
            <span class="st" id="rkc-status" data-state="idle" title="当前回合状态">空闲</span>
            <span class="sr-only" id="rkc-sub"></span>
            <span class="sr-only" id="rkc-perm"></span>
          </div>
          <div class="rkb-empty-thread" id="bot-thread-empty" hidden>
            <div class="t2" id="bot-empty-title"></div>
            <div id="bot-empty-body"></div>
          </div>
        </div>
        <div class="rkb-jump" id="bot-jump" hidden>
          <button type="button" id="bot-jump-btn">↓ 跳到最新</button>
        </div>
        <!-- U08-S06：墓碑横幅。删除之后这里只剩历史；输入条/发送/提及都带原因地禁用。 -->
        <div class="rkb-tombstone" id="rkc-tombstone" role="status" hidden></div>
        <div class="rkb-composer">
          <!-- U03：已选提及的 chip 行（规格 D2；空时 hidden）与向上弹出的候选面板（D3）。 -->
          <div class="rkb-mentions" id="rkc-mentions" aria-label="已提及的 Bot" hidden></div>
          <div class="rkb-pick" id="rkc-pick" role="listbox" aria-label="提及 Bot" hidden></div>
          <div class="rkb-pill">
            <button class="rkb-plus" id="bot-plus" type="button" disabled
                    title="添加上下文属于 M5：内核还没有附件帧"
                    aria-label="添加内容（M5）">
              <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true"><path d="M7.75 2a.75.75 0 0 1 .75.75V7h4.25a.75.75 0 0 1 0
                  1.5H8.5v4.25a.75.75 0 0 1-1.5 0V8.5H2.75a.75.75 0 0 1 0-1.5H7V2.75A.75.75 0 0 1
                  7.75 2Z"/></svg>
            </button>
            <textarea class="rkb-input" id="rkc-input" rows="1" placeholder="给 Bot 发消息"
                      aria-label="消息输入框" autocomplete="off"></textarea>
            <button class="rkb-send" id="rkc-send" type="button" title="发送" aria-label="发送"
                    data-icon="send">
              <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true" data-icon="send"><path d="M8 13.5a.75.75 0 0 1-.75-.75V5.56L5.03
                  7.78a.75.75 0 0 1-1.06-1.06l3.5-3.5a.75.75 0 0 1 1.06 0l3.5 3.5a.75.75 0 1
                  1-1.06 1.06L8.75 5.56v7.19a.75.75 0 0 1-.75.75Z"/></svg>
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"
                data-icon="stop" hidden><rect x="1" y="1" width="8" height="8" rx="1.5"
                  fill="currentColor"/></svg>
            </button>
          </div>
        </div>
      </div>
      <aside class="rkb-panel" id="bot-panel" aria-label="右侧栏">
        <div class="rkb-tabs" id="bot-tabs" aria-label="右侧栏">
          <button class="rkb-tab on" type="button" data-rtab="ws"
                  aria-current="page">工作区</button>
          <button class="rkb-tab" type="button" data-rtab="subs">提交</button>
          <button class="rkb-tab" type="button" data-rtab="mem">记忆</button>
          <button class="rkb-tab" type="button" data-rtab="routines">例程</button>
          <button class="rkb-tab" type="button" data-rtab="apps">应用</button>
          <button class="rkb-tab" type="button" data-rtab="settings">设置</button>
          <!-- U21b：轨迹是第六个页签，内容在 `web/assets/trace.py`（本文件只留一个空 pane）。 -->
          <button class="rkb-tab" type="button" data-rtab="trace"
                  title="这个 Bot 的回合：看到了什么、想了什么、做了多少">轨迹</button>
        </div>
        <div class="rkb-pane on" role="region" data-rpane="ws" id="rp-ws"></div>
        <div class="rkb-pane" role="region" data-rpane="subs" id="rp-subs"></div>
        <div class="rkb-pane" role="region" data-rpane="mem" id="rp-mem"></div>
        <div class="rkb-pane" role="region" data-rpane="routines" id="rp-routines"></div>
        <div class="rkb-pane" role="region" data-rpane="apps" id="rp-apps"></div>
        <div class="rkb-pane" role="region" data-rpane="settings" id="rp-settings"></div>
        <div class="rkb-pane" role="region" data-rpane="trace" id="rp-trace"></div>
      </aside>
    </div>
  </section>
  <section class="shell-view" id="view-group">
    <!-- U02 · 群聊：同一个 thread 组件（`.grp-thread` + 同一个渲染器），右侧是群聊信息栏。
         `#grp-name` / `#grp-sub` 嵌在胶囊里（U01b 的创建断言按它们读名字与成员数），
         `#gp-meta` 是原型那颗系统 chip（P:1134）。 -->
    <div class="grp-shell">
      <div class="rkb-chat">
        <button class="crail-ibtn side-toggle chat-float on" id="side-toggle-group"
                data-side="bot" type="button" title="收起右侧栏" aria-label="收起右侧栏"
                aria-expanded="true" aria-controls="grp-info">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
            aria-hidden="true"><path
            d="M1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1 14.25 16H1.75A1.75 1.75 0
              0 1 0 14.25V1.75C0 .784.784 0 1.75 0ZM1.5 1.75v12.5c0
              .138.112.25.25.25H9.5v-13H1.75a.25.25 0 0 0-.25.25Zm9.5-1.25v13h4.25a.25.25 0 0 0
              .25-.25V1.75a.25.25 0 0 0-.25-.25Z"/></svg>
        </button>
        <div class="grp-thread" id="grp-thread" role="log" aria-live="polite" aria-label="群聊对话">
          <div class="grp-headpill">
            <span class="gav" id="grp-gav" aria-hidden="true"></span>
            <span class="nm" id="gp-title"><span id="grp-name"></span></span>
            <span class="sr-only" id="grp-sub"></span>
          </div>
          <div class="rkb-empty-thread" id="grp-thread-empty" hidden>
            <div class="t2" id="grp-empty-title"></div>
            <div id="grp-empty-body"></div>
          </div>
        </div>
        <div class="rkb-jump" id="grp-jump" hidden>
          <button type="button" id="grp-jump-btn">↓ 跳到最新</button>
        </div>
        <div class="rkb-composer">
          <!-- U03：已选提及的 chip 行（规格 D2；空时 hidden）与向上弹出的候选面板（D3）。 -->
          <div class="rkb-mentions" id="grp-mentions" aria-label="已提及的 Bot" hidden></div>
          <div class="rkb-pick" id="grp-pick" role="listbox" aria-label="提及 Bot" hidden></div>
          <div class="rkb-pill">
            <span class="rkb-route" id="grp-route" title="这条消息会交给谁"></span>
            <textarea class="rkb-input" id="grp-input" rows="1" placeholder="给群聊发消息"
                      aria-label="消息输入框" autocomplete="off"></textarea>
            <button class="rkb-send" id="grp-send" type="button" title="发送" aria-label="发送"
                    data-icon="send">
              <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true" data-icon="send"><path d="M8 13.5a.75.75 0 0 1-.75-.75V5.56L5.03
                  7.78a.75.75 0 0 1-1.06-1.06l3.5-3.5a.75.75 0 0 1 1.06 0l3.5 3.5a.75.75 0 1
                  1-1.06 1.06L8.75 5.56v7.19a.75.75 0 0 1-.75.75Z"/></svg>
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"
                data-icon="stop" hidden><rect x="1" y="1" width="8" height="8" rx="1.5"
                  fill="currentColor"/></svg>
            </button>
          </div>
        </div>
      </div>
      <aside class="grp-info" id="grp-info" aria-label="群聊信息">
        <div class="grp-fhead">群聊信息</div>
        <div class="grp-fbody">
          <div class="grp-kv"><span>名称</span><b id="gi-name"></b></div>
          <div class="grp-kv"><span>成员</span><b id="gi-members"></b></div>
          <div class="grp-kv"><span>关联仓库</span><b id="gi-repo">未关联仓库</b></div>
          <span class="rkb-sys" id="gp-meta">群聊</span>
        </div>
      </aside>
    </div>
  </section>
  <section class="shell-view" id="view-repo" data-tab="bots">
"""


SCRIPT: Final = """\
  // =========================================================================
  // U02 · 会话表面（规格 docs/design/issues/U02-chat.md）
  // -------------------------------------------------------------------------
  // 一个渲染器、三种表面（Bot / 群聊 / 仓库 Bots tab，规格 D1）：差别只在 surface 描述符。
  // 三条纪律：
  //   1. 数据只走帧：thread.list / thread.create / thread.messages / thread.read /
  //      thread.send / thread.interrupt / thread.subscribe / run.status / run.approve。
  //      DOM 是 `messages` 这个有序列表的**投影**（规格 D2），没有第二份真相。
  //   2. 流式只改一个 Text 节点（`node.data += delta`），不重排整条线程、不触发入场动画
  //      （规格 D5）。工具卡/审批卡出现后**原地更新**，不重建。
  //   3. 状态文案来自 run/session 状态，绝不从 Bot 名字推（Q22 / 规格 D7）。
  // =========================================================================
  var CHAT_JUMP_SLACK = 24;        // 距底部 24px 内算「贴着底」（规格 D5 第 3 条）
  var CHAT_PAGE = 100;             // thread.messages 的一页（caps: page ≤ 100）
  var CHAT_MAX_INPUT = 132;        // 输入框上限（≈5 行 × 21px + padding，规格 D4）
  var RUN_ACTIVE_STATES = { queued: true, running: true, waiting_approval: true };
  // 运行/会话状态 → 胶囊文案（规格 D7）。表外的值按「运行中」显示，绝不猜成空闲。
  var STATUS_TEXT = {
    running: "运行中", queued: "排队中", waiting_approval: "等待评审",
    // U18：群聊广播时同时有好几个回合，状态要说出"几个"而不是假装只有一个。
    running_many: "运行中",
    cancelled: "已停止", failed: "运行失败", idle: "空闲", interrupted: "已中断"
  };
  // run 的 `errorCode` 是 doc 16 §4 的 provider_* 命名空间，**不在** 07 §1.3 的帧错误码表里，
  // 所以它不能走 `ERROR_TEXT`（那会答「未登记的错误码」）。这张表只管 run 终态的展示。
  var RUN_ERROR_TEXT = {
    ADAPTER_UNAVAILABLE: "没有可用的模型提供方：检查设置里的 provider / model",
    provider_auth: "模型提供了错误的凭据",
    provider_rate_limit: "模型提供方限流，稍后再试",
    provider_context: "请求超出模型的上下文长度",
    provider_network: "模型提供方暂时不可用（网络）",
    provider_invalid: "模型提供方拒绝了这次请求",
    INTERNAL: "内核内部错误",
    INVALID_PARAMS: "请求参数不合法",
    RUN_BUSY: "这个 Bot 还有一回合在跑"
  };
  var TOOL_STATE_TEXT = {
    ok: "完成", error: "失败", running: "运行中",
    // U24 §2 D1：**审批策略拒绝**不是失败。它是策略挡下的调用（R05 D7：它从来没开始过），
    // 所以它有自己的词、自己的颜色（琥珀，不是红）和一句原因；「失败」只留给真的跑坏的调用。
    denied: "审批策略拒绝",
    cancelled: "已取消", pending: "排队中",
    // 不是线上的 state：回合终态时还停在「运行中」的行由终态说了算（tool.done 不会来，R07 A1）。
    interrupted: "已中断"
  };
  // U24 §2 D1：一个工具调用有三种终止形态 + 运行中，四种行长得不一样（词 + 颜色 + 原因行）。
  function toolRowKind(state) {
    var s = String(state || "");
    if (s === "denied") { return "denied"; }
    if (s === "cancelled") { return "cancelled"; }
    if (s === "error") { return "error"; }
    if (s === "interrupted") { return "interrupted"; }
    if (s === "running" || s === "pending" || !s) { return "running"; }
    return "ok";
  }
  function toolRowClass(kind) {
    if (kind === "error") { return "res err"; }
    if (kind === "denied") { return "res deny"; }
    if (kind === "cancelled" || kind === "interrupted") { return "res mut"; }
    if (kind === "running") { return "res run"; }
    return "res";
  }
  /** U24 §2 D2：被审批策略拒绝时的**一句话原因**——点名用的是哪个审批模式，并给出下一步。
   *
   * `mode` 来自**这个回合的 Bot 的 `approvalMode`**（`run.started` 给 botId，名册给模式），
   * 也就是 `api/runs.py::_run_spec` 做 `RunRequest.approval_policy.mode` 时读的同一列。
   * 帧里没有模式，所以查不到时**不点任何模式的名字**——未知不等于「询问」。
   */
  function toolDenialNote(mode) {
    var m = String(mode || "");
    if (m === "never") {
      return "这个 Bot 的审批模式是「从不询问」：不问、直接拒绝。要授权这类动作，"
        + "把它的审批模式改成「询问」。";
    }
    if (m === "auto") {
      return "「自动」模式也会拦这条：它撞的是安全底线（危险命令 / 越界路径），"
        + "不是工具坏了；改成「询问」也只能逐次确认。";
    }
    if (m === "ask") {
      return "「询问」模式：这个回合没有人批准这次调用（被拒绝，或等待超时）。";
    }
    return "审批策略拒绝了这次调用，工具本身没有报错。审批模式在 设置 → 审批。";
  }
  // ---- U24 §2 D3：结算过的审批卡收成一行 ----
  /** 相对时间。**没有时间就不写时间**（0 / 非数字 → 空串），不拿「刚刚」冒充。 */
  function approvalWhenText(at, now) {
    var secs = Number(at);
    if (!isFinite(secs) || secs <= 0) { return ""; }
    var current = Number(now);
    if (!isFinite(current) || current <= 0) { current = Date.now() / 1000; }
    var delta = current - secs;
    if (!isFinite(delta) || delta < 0) { delta = 0; }
    if (delta < 60) { return "刚刚"; }
    if (delta < 3600) { return Math.floor(delta / 60) + " 分钟前"; }
    if (delta < 86400) { return Math.floor(delta / 3600) + " 小时前"; }
    return dayLabel(secs);
  }
  // 工具名 → 图标（原型 P:554–556 的 ◷ / ✎ / ▶ 三种）
  function toolGlyph(name) {
    if (/^(fs\\.read|git\\.status|git\\.diff)$/.test(name)) { return "◷"; }
    if (/^(fs\\.write|fs\\.patch)$/.test(name)) { return "✎"; }
    if (name === "exec\\.run") { return "▶"; }
    return "•";
  }
  function toolLabel(name, input) {
    var arg = input && typeof input === "object" ? input : {};
    if (name === "fs.read" || name === "fs.write" || name === "fs.patch") {
      return String(arg.path || "");
    }
    if (name === "git.diff" || name === "git.status") { return String(arg.path || "工作区"); }
    if (name === "exec.run" && Array.isArray(arg.argv)) { return arg.argv.join(" "); }
    return "";
  }

  // ---- surface 描述符（规格 D1）。DOM 引用在这里集中一次，渲染器不再各自 getElementById ----
  function makeSurface(cfg) {
    return {
      key: cfg.key, kind: cfg.kind, targetId: cfg.targetId,
      thread: document.getElementById(cfg.thread),
      empty: document.getElementById(cfg.empty),
      emptyTitle: document.getElementById(cfg.emptyTitle),
      emptyBody: document.getElementById(cfg.emptyBody),
      jump: document.getElementById(cfg.jump),
      input: document.getElementById(cfg.input),
      send: document.getElementById(cfg.send),
      route: cfg.route ? document.getElementById(cfg.route) : null,
      status: cfg.status ? document.getElementById(cfg.status) : null,
      title: cfg.title ? document.getElementById(cfg.title) : null,
      placeholder: cfg.placeholder,
      mentionsEl: cfg.mentions ? document.getElementById(cfg.mentions) : null,
      pick: cfg.pick ? document.getElementById(cfg.pick) : null,
      tombstoneEl: cfg.tombstone ? document.getElementById(cfg.tombstone) : null,
      tombstone: false,        // U08-S06：这个会话的 Bot 已被删除（只读历史）
      messages: [],            // 已渲染的消息（按 seq）；工具卡/审批卡作为条目一起排
      entries: {},             // callId → 工具卡 DOM；approvalId → 审批卡 DOM
      threadId: null,
      lastSeq: 0,
      draft: "",
      running: false,
      runId: null,
      runBots: {},             // U24 §2 D2：runId → 发起它的 botId（拒绝行要查那个 Bot 的审批模式）
      stopping: false,
      pinned: true,
      loading: false,
      historyLoaded: false,
      nodes: {},               // messageId → 消息 DOM（流式原地追加用）
      // ---- U03（规格 D2/D8/D9） ----
      mentions: [],            // 当前草稿的提及：{botId, name, at}（at = 输入框里的插入偏移）
      lastValue: "",           // 上一次的输入框内容（算 caret delta，D2 的 anchor 跟随）
      queued: [],              // 排队消息：{targetId, kind, text, mentions, body, state}
      failedRunId: null        // 失败回合的 runId（重试控件用，D9）
    };
  }
  var chatSurfaces = {
    bot: makeSurface({
      key: "bot", kind: "bot",
      thread: "bot-thread", empty: "bot-thread-empty", emptyTitle: "bot-empty-title",
      emptyBody: "bot-empty-body", jump: "bot-jump", input: "rkc-input", send: "rkc-send",
      status: "rkc-status", title: "rkc-name", placeholder: "给 {name} 发消息",
      mentions: "rkc-mentions", pick: "rkc-pick", tombstone: "rkc-tombstone"
    }),
    group: makeSurface({
      key: "group", kind: "group",
      thread: "grp-thread", empty: "grp-thread-empty", emptyTitle: "grp-empty-title",
      emptyBody: "grp-empty-body", jump: "grp-jump", input: "grp-input", send: "grp-send",
      route: "grp-route", placeholder: "给 {name} 发消息",
      mentions: "grp-mentions", pick: "grp-pick"
    }),
    repo: makeSurface({
      key: "repo", kind: "repo",
      thread: "rp-thread", empty: "rp-thread-empty", emptyTitle: "rp-empty-title",
      emptyBody: "rp-empty-body", jump: "rp-jump", input: "rp-input", send: "rp-send",
      route: "rp-route", title: "rp-title", placeholder: "给这个仓库的 Bot 发消息",
      mentions: "rp-mentions", pick: "rp-pick"
    })
  };
  var chatSurface = null;          // 当前表面（null = 没有选中任何会话）
  var chatIntended = null;         // 「用户想看哪个会话」：断连时也记住，重连后重放

  // ---- 线程解析（规格 D3）：先 thread.list，空则 thread.create ----
  function resolveThread(surface, done) {
    var params = { limit: 1 };
    params.kind = surface.kind;
    if (surface.kind === "bot") { params.botId = surface.targetId; }
    else if (surface.kind === "group") { params.groupId = surface.targetId; }
    else { params.repoId = surface.targetId; }
    request("thread.list", params, function (err, data) {
      if (err) { done(err, null); return; }
      var rows = Array.isArray(data) ? data : [];
      if (rows.length > 0 && rows[0] && rows[0].threadId) {
        done(null, String(rows[0].threadId));
        return;
      }
      // 还没有会话：**不**在建会话这一步就写库（第一条消息来的时候再建），
      // 但为了能订阅/读历史，这里建一个空的 bot/group/repo 线程是 D04 支持的（thread.create）。
      var create = { kind: surface.kind, title: null };
      create[surface.kind === "bot" ? "botId"
        : (surface.kind === "group" ? "groupId" : "repoId")] = surface.targetId;
      request("thread.create", create, function (createErr, created) {
        if (createErr) { done(createErr, null); return; }
        done(null, created && created.threadId ? String(created.threadId) : null);
      });
    });
  }

  // U08-S06：墓碑页。`deleted` 的 Bot 只能看历史：横幅说明原因，输入 / 发送 / 提及全部禁用，
  // 状态位改成「已删除」而不是一个它不可能有的回合状态。（doc 14 §5.3 的 delete 生命周期）
  var TOMBSTONE_TEXT = "这个 Bot 已删除：只能看历史，不能再派活。";
  var TOMBSTONE_INPUT = "这个 Bot 已删除，只能看历史";
  function paintTombstone(surface, bot) {
    var deleted = Boolean(bot && bot.deletedAt);
    // **每一页都要复位**：从墓碑页切回一个活着的 Bot 时，`surface.tombstone` 留着才是 bug。
    surface.tombstone = deleted;
    if (surface.tombstoneEl) {
      surface.tombstoneEl.textContent = deleted ? TOMBSTONE_TEXT : "";
      surface.tombstoneEl.hidden = !deleted;
      surface.tombstoneEl.dataset.botId = deleted ? String(bot.botId || "") : "";
    }
    if (!deleted) {
      if (surface.status) {
        surface.status.dataset.state = "idle";
        surface.status.textContent = "空闲";
        surface.status.title = "当前回合状态";
      }
      surface.input.title = "";
      // 只有 Bot 会话的 placeholder 带 `{name}`。群聊/仓库会话在 `openChat` 里已经按选中项
      // 填好；这里再填一遍会用「这个会话」把它盖掉（U02 的浏览器验收实测：S28 从此一直红）。
      if (surface.kind === "bot") {
        surface.input.placeholder = String(surface.placeholder || "")
          .replace("{name}", (bot && bot.name) || "这个会话");
      }
      return;
    }
    if (surface.status) {
      surface.status.dataset.state = "stopped";
      surface.status.textContent = "已删除";
      surface.status.title = TOMBSTONE_TEXT;
    }
    surface.input.placeholder = TOMBSTONE_INPUT;
    surface.input.title = TOMBSTONE_TEXT;
    closeMentionPicker(surface);
  }

  // 墓碑 Bot **不在名册里**（U08-S07 要求它不出现），所以「打开一个删掉的 Bot」只有两条路：
  // 正文作者行（历史里那条消息）或一个带 id 的入口。两条路都落到 `refreshTombstone`：先看缓存，
  // 再看名册，最后问一次 `bot.get`（D04 的 `bot.get` 有意**包含**墓碑行，doc 14 §5.3）。
  var tombstoneBots = {};      // botId → bot.get 载荷（含 deletedAt）
  var tombstonePending = {};
  function refreshTombstone(surface, botId) {
    var id = String(botId || "");
    if (!surface) { return; }
    var known = id ? (tombstoneBots[id] || botById(id)) : null;
    paintTombstone(surface, known);        // 先复位/上色；未知 id 再问一次
    if (!id || known) { return; }
    if (tombstonePending[id]) { return; }
    tombstonePending[id] = true;
    request("bot.get", { botId: id }, function (err, data) {
      delete tombstonePending[id];
      if (err || !data) { return; }
      tombstoneBots[id] = data;
      if (!data.deletedAt) { return; }
      if (surface.kind === "bot" && surface.targetId === id) {
        paintTombstone(surface, data);
        syncChatComposer(surface);
      }
      if (selection && selection.kind === "bot" && selection.id === id) { renderBotView(id); }
    });
  }

  // ---- 会话切换的唯一入口（rail 选择、断连重放都走这里） ----
  function openChat(kind, targetId, name) {
    chatIntended = { kind: kind, targetId: String(targetId || ""), name: String(name || "") };
    var surface = chatSurfaces[kind];
    if (!surface) { return; }
    chatSurface = surface;
    surface.targetId = String(targetId || "");
    surface.messages = [];
    surface.entries = {};
    surface.nodes = {};
    surface.threadId = null;
    publishThreadHook();
    surface.lastSeq = 0;
    surface.runId = null;
    surface.runBots = {};
    surface.running = false;
    surface.stopping = false;
    surface.historyLoaded = false;
    surface.nodes = {};
    surface.lastDay = null;
    clearThread(surface);
    surface.empty.hidden = true;
    surface.jump.hidden = true;
    if (surface.title) { surface.title.textContent = name; }
    var ph = surface.placeholder.replace("{name}", name || "这个会话");
    surface.input.placeholder = ph;
    surface.input.value = surface.draft || "";
    surface.lastValue = surface.input.value;
    surface.mentions = [];               // U03：chip 属于上一个会话的作用域，不跟过来
    surface.failedRunId = null;
    closeMentionPicker(surface);
    renderMentionChips(surface);
    autosizeInput(surface);
    setChatStatus(surface, "idle", null);
    // U08-S06：删掉的 Bot 只剩历史。横幅 / 状态 / 禁用原因一次画好（在 `setChatStatus` 之后，
    // 否则「已删除」会被「空闲」盖掉），不留「点了没反应」的动作。
    refreshTombstone(surface, kind === "bot" ? surface.targetId : null);
    syncChatComposer(surface);
    updateRouteLabel(surface);
    if (socket && socket.readyState === 1) { loadChat(surface); }
  }

  // 群聊/仓库线程必须点名一个 Bot（D04 的 `thread.send` 要 botId，规格 §8 第 4 条）。
  // 输入条上写明「发给谁」，不让它看起来像私聊。
  function updateRouteLabel(surface) {
    if (!surface.route) { return; }
    var targets = addressedBots(surface, surface.mentions || []);
    if (!targets.length) {
      surface.route.textContent = "";
      surface.route.title = surface.kind === "group"
        ? "这个群聊还没有成员" : "这个会话还没有能接活的 Bot";
      return;
    }
    var names = [];
    for (var i = 0; i < targets.length; i++) { names.push(String(targets[i].name || "")); }
    if (targets.length === 1) {
      surface.route.textContent = "发给 " + names[0];
      surface.route.title = "这条消息会交给 " + names[0];
      return;
    }
    // 群聊里 @ 了谁就只答谁；没 @ 就是全员（Rakazo 语义）——两种都要看得出来。
    // U23：仓库会话的"没 @"是「这个仓库的每个 Bot 各答一条」（M5 §3 的裁决），文案照实说，
    // 不能写成「全员 N 个」（那是群聊的词）或「发给 X」（那是一个人的词）。
    if (surface.kind === "repo" && !(surface.mentions || []).length) {
      surface.route.textContent = "仓库的 " + targets.length + " 个 Bot";
      surface.route.title = "这个仓库的每个 Bot 各答一条：" + names.join("、");
      return;
    }
    var viaMentions = (surface.mentions || []).length > 0;
    surface.route.textContent = (viaMentions ? "@ " : "全员 ") + targets.length + " 个";
    surface.route.title = (viaMentions ? "这条消息只发给：" : "群里的每个人都答一条：")
      + names.join("、");
  }

  // =========================================================================
  // U03 · 提及（mentions）→ marker、排队规则、重试（规格 docs/design/issues/U03-mentions.md）
  // -------------------------------------------------------------------------
  // 四条纪律：
  //   1. 发出的正文里，提及是**可见的纯名字 + 不可见的 `<postel-m-ULID>`**，`@` 永远不进正文
  //      （doc 14 §2 / 冻结决策 D27）。页面上看到的 `@` 只在 chip 里，是显示。
  //   2. marker 的 ULID 就是 Bot id 的 ULID 部分：`bot_<ULID>` → `<postel-m-ULID>`（D1）。
  //      历史 Bot（`{repo}/{name}`）没有 ULID，因此**不可提及**，候选列表里写明原因。
  //   3. 解析必须与 `markers.parse` 同语义：**先跳过围栏与行内代码**，再认 marker，可见名字
  //      取 `<` 前那段连续非空白（doc 14 §4；G05 D4）。围栏里的 marker 是字面量。
  //   4. 回合进行中发送 = **排队**（不是静默丢），排队 chip 带位置；用户停止时保留（D8）。
  // =========================================================================
  var MENTIONS_MAX = 10;           // 07 §4.14 caps（与 protocol.MENTIONS_MAX 同值）
  var MENTION_QUERY_RE = /(^|\\s)@([^\\s@]*)$/;
  var MENTION_UI = {
    pickTitle: "提及 Bot",
    pickEmpty: "没有匹配的 Bot",
    legacy: "历史 Bot（id 不是 ULID），marker 无法编码",
    cap: "一条消息最多提及 10 个 Bot（07 §4.14 的上限）；这一条没有加进去。",
    deleted: "这个 Bot 已删除：历史里的提及保留，不能再派活",
    unresolved: "未知 Bot：这条提及的目标不在这台机器上",
    queue: "排队中 · 第 ",
    held: "已保留 · 点发送继续：",
    requeue: "没有发出去，已放回排队："
  };

  // ---- D1：Bot id ⇄ marker ULID（`bot_` + 26 位 Crockford） ----
  function mentionUlidOf(botId) {
    var value = String(botId || "");
    if (!/^bot_[0-9A-HJKMNP-TV-Z]{26}$/.test(value)) { return null; }
    return value.slice(4);
  }
  function mentionMarkerFor(botId) {
    var ulid = mentionUlidOf(botId);
    return ulid === null ? "" : "<postel-m-" + ulid + ">";
  }

  // ---- D2/D6：草稿序列化（顺序 = `at` 升序；前面没有空白就补一个空格，G05 §9.3） ----
  function serializeDraft(text, mentions) {
    var value = String(text === undefined || text === null ? "" : text);
    var ordered = (mentions || []).slice().sort(function (a, b) { return a.at - b.at; });
    var out = "";
    var cursor = 0;
    for (var i = 0; i < ordered.length; i++) {
      var marker = mentionMarkerFor(ordered[i].botId);
      if (!marker) { continue; }                      // 不可提及的 Bot 不会走到这里（D4）
      var pos = Math.max(cursor, Math.min(Number(ordered[i].at) || 0, value.length));
      var piece = value.slice(cursor, pos);
      var prev = piece ? piece.charAt(piece.length - 1)
        : (out ? out.charAt(out.length - 1) : "");
      if (prev && !/[\\s<>`]/.test(prev)) { piece += " "; }
      out += piece + String(ordered[i].name || "") + marker;
      cursor = pos;
    }
    return out + value.slice(cursor);
  }

  function uniqueMentionIds(mentions) {
    var ids = [];
    for (var i = 0; i < (mentions || []).length; i++) {
      var id = String(mentions[i].botId || "");
      if (id && ids.indexOf(id) < 0 && mentionUlidOf(id)) { ids.push(id); }
    }
    return ids;
  }

  // ---- D4：会话作用域里的候选（墓碑排除；历史 id 列出但禁用） ----
  function mentionCandidates(surface) {
    var out = [];
    var seen = {};
    function push(bot) {
      var id = String(bot && bot.botId ? bot.botId : "");
      if (!id || seen[id]) { return; }
      seen[id] = true;
      out.push(bot);
    }
    if (surface.kind === "bot") {
      var self = botById(surface.targetId);
      if (self) { push(self); }
      var folderId = self && self.folderId ? String(self.folderId) : "";
      if (folderId) {
        for (var i = 0; i < railBots.length; i++) {
          if (String(railBots[i].folderId || "") === folderId) { push(railBots[i]); }
        }
      }
    } else if (surface.kind === "group") {
      var group = null;
      for (var g = 0; g < railGroups.length; g++) {
        if (String(railGroups[g].groupId) === surface.targetId) { group = railGroups[g]; break; }
      }
      var members = group && group.memberIds ? group.memberIds : [];
      for (var m = 0; m < members.length; m++) {
        var member = botById(String(members[m]));
        if (member) { push(member); }
      }
    } else {
      var bots = repoBots(surface.targetId);
      for (var b = 0; b < bots.length; b++) { push(bots[b]); }
    }
    return out;
  }

  function mentionCandidateRows(surface, query) {
    var q = String(query || "").toLowerCase();
    var bots = mentionCandidates(surface);
    var rows = [];
    for (var i = 0; i < bots.length; i++) {
      var name = String(bots[i].name || "");
      if (q && name.toLowerCase().indexOf(q) < 0) { continue; }
      rows.push({ bot: bots[i], name: name, disabled: mentionUlidOf(bots[i].botId) === null });
    }
    return rows;
  }

  // ---- D3：候选面板（`@` 触发；↑/↓ + Enter/Tab 插入；Esc 只关面板） ----
  function pickerRows(surface) {
    if (!surface.pick) { return []; }
    return Array.prototype.slice.call(surface.pick.querySelectorAll(".rkb-pick-item"));
  }
  function pickerVisibleRows(surface) {
    return pickerRows(surface).filter(function (row) { return !row.hidden && !row.disabled; });
  }
  function closeMentionPicker(surface) {
    if (!surface.pick || surface.pick.hidden) { return; }
    surface.pick.hidden = true;
    surface.pick.textContent = "";
    surface.pickIndex = -1;
    surface.pickAt = null;
    surface.pickQuery = null;
  }
  function highlightPickerRow(surface) {
    var rows = pickerRows(surface);
    for (var i = 0; i < rows.length; i++) {
      rows[i].classList.remove("on");
      rows[i].setAttribute("aria-selected", "false");
    }
    var visible = pickerVisibleRows(surface);
    if (surface.pickIndex >= 0 && surface.pickIndex < visible.length) {
      visible[surface.pickIndex].classList.add("on");
      visible[surface.pickIndex].setAttribute("aria-selected", "true");
    }
  }
  function renderMentionPicker(surface, at, query) {
    if (!surface.pick) { return; }
    surface.pickAt = at;
    surface.pickQuery = String(query || "");
    var rows = mentionCandidateRows(surface, surface.pickQuery);
    surface.pick.textContent = "";
    var head = document.createElement("div");
    head.className = "rkb-pick-h";
    head.textContent = MENTION_UI.pickTitle;
    surface.pick.appendChild(head);
    for (var i = 0; i < rows.length; i++) {
      (function (row) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "rkb-pick-item";
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", "false");
        btn.dataset.botId = String(row.bot.botId);
        btn.appendChild(makeBotAvatar(row.bot, true));
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = row.name;
        btn.appendChild(nm);
        if (row.disabled) {
          btn.disabled = true;
          var why = document.createElement("span");
          why.className = "why";
          why.textContent = MENTION_UI.legacy;
          btn.appendChild(why);
        } else {
          btn.addEventListener("click", function () { insertMention(surface, row.bot); });
        }
        surface.pick.appendChild(btn);
      }(rows[i]));
    }
    if (rows.length === 0) {
      var empty = document.createElement("div");
      empty.className = "rkb-pick-empty";
      empty.textContent = MENTION_UI.pickEmpty;
      surface.pick.appendChild(empty);
    }
    surface.pick.hidden = false;
    surface.pickIndex = -1;
    highlightPickerRow(surface);
  }

  // 当前光标前是不是 `@query`（`@` 必须在行首或空白之后，D3）。
  function mentionTriggerAt(surface) {
    var value = surface.input.value;
    var caret = typeof surface.input.selectionStart === "number"
      ? surface.input.selectionStart : value.length;
    var head = value.slice(0, caret);
    var match = MENTION_QUERY_RE.exec(head);
    if (!match) { return null; }
    return { at: head.length - match[2].length - 1, query: match[2] };
  }
  function syncMentionTrigger(surface) {
    if (!surface.pick) { return; }
    if (surface.tombstone || surface.input.disabled) { closeMentionPicker(surface); return; }
    var trigger = mentionTriggerAt(surface);
    if (!trigger) { closeMentionPicker(surface); return; }
    if (!surface.pick.hidden && surface.pickAt === trigger.at
        && surface.pickQuery === trigger.query) { return; }
    renderMentionPicker(surface, trigger.at, trigger.query);
  }

  // 插入：把 `@query` 整段从正文里删掉（**这是「绝不发 @」的可执行保证**），并把 chip 锚在
  // `@` 原来的偏移上。超过 10 个时如实拒绝，不截断也不静默丢（D5）。
  function insertMention(surface, bot) {
    if (!mentionUlidOf(bot && bot.botId)) { return; }
    if (surface.mentions.length >= MENTIONS_MAX) {
      closeMentionPicker(surface);
      toast(MENTION_UI.cap);
      return;
    }
    var at = surface.pickAt;
    if (at === null || at === undefined) {
      var trigger = mentionTriggerAt(surface);
      at = trigger ? trigger.at : surface.input.value.length;
    }
    var value = surface.input.value;
    var caret = typeof surface.input.selectionStart === "number"
      ? surface.input.selectionStart : value.length;
    var query = String(surface.pickQuery || "");
    var end = Number(at) + 1 + query.length;
    if (value.slice(Number(at), end) !== "@" + query) {
      end = Math.max(Number(at) + 1, caret);       // 文本已经变了：退回光标位置
    }
    if (end > value.length) { end = value.length; }
    var removed = end - Number(at);
    surface.input.value = value.slice(0, Number(at)) + value.slice(end);
    for (var i = 0; i < surface.mentions.length; i++) {
      if (surface.mentions[i].at >= end) { surface.mentions[i].at -= removed; }
    }
    var pos = Number(at);
    surface.input.setSelectionRange(pos, pos);
    surface.mentions.push({ botId: String(bot.botId), name: String(bot.name || ""), at: pos });
    surface.lastValue = surface.input.value;
    surface.draft = surface.input.value;
    renderMentionChips(surface);
    updateRouteLabel(surface);          // U18：第一个 @ 就改变"谁答"，标签必须跟着变
    closeMentionPicker(surface);
    autosizeInput(surface);
    syncChatComposer(surface);
    surface.input.focus();
  }

  // ---- D2：chip 行（头像 + 可见名字 + ×；Backspace 在空输入框里删最后一个整 chip） ----
  function renderMentionChips(surface) {
    if (!surface.mentionsEl) { return; }
    surface.mentionsEl.textContent = "";
    for (var i = 0; i < surface.mentions.length; i++) {
      (function (mention, index) {
        var chip = document.createElement("span");
        chip.className = "rkb-mention";
        chip.dataset.botId = mention.botId;
        chip.dataset.at = String(mention.at);
        var bot = botById(mention.botId) || { botId: mention.botId, color: "#6A6BF5" };
        chip.appendChild(makeBotAvatar(bot, true));
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = mention.name;
        chip.appendChild(nm);
        var x = document.createElement("button");
        x.type = "button";
        x.className = "x";
        x.textContent = "×";
        x.setAttribute("aria-label", "移除 @" + mention.name);
        x.title = "移除 @" + mention.name;
        x.addEventListener("click", function () {
          surface.mentions.splice(index, 1);
          renderMentionChips(surface);
          syncChatComposer(surface);
        });
        chip.appendChild(x);
        surface.mentionsEl.appendChild(chip);
      }(surface.mentions[i], i));
    }
    surface.mentionsEl.hidden = surface.mentions.length === 0;
  }

  // D2：anchor 跟随文本编辑（插入/删除都按 caret delta 调整，避免提及漂到别处）。
  function applyCaretDelta(surface) {
    var value = surface.input.value;
    var prev = typeof surface.lastValue === "string" ? surface.lastValue : value;
    var delta = value.length - prev.length;
    if (delta !== 0) {
      var caret = typeof surface.input.selectionStart === "number"
        ? surface.input.selectionStart : value.length;
      var editStart = delta > 0 ? Math.max(0, caret - delta) : caret;
      for (var i = 0; i < surface.mentions.length; i++) {
        var anchor = surface.mentions[i].at;
        if (delta > 0) {
          // 在锚点上**打字**不移动提及（提及仍然插在光标原来的位置）；锚点之后的文字才把它推后。
          if (anchor > editStart) { surface.mentions[i].at = anchor + delta; }
        } else if (anchor >= editStart - delta) {
          surface.mentions[i].at = anchor + delta;
        } else if (anchor > editStart) {
          surface.mentions[i].at = editStart;
        }
        if (surface.mentions[i].at < 0) { surface.mentions[i].at = 0; }
      }
    }
    surface.lastValue = value;
  }

  // ---- U08 D1/D6：正文只渲染**服务端模型**（页面不再解析 marker） ----
  // `message.bodyModel` 由 `markers.view` 在服务端合成：分段（text / code / mention）+ 身份三态
  // （active / deleted / unresolved）+ 是否可信。页面只做三件事：把段变成节点、按身份给 chip 上色、
  // 在**不可信**表面上把 marker 形状的标签丢掉。为什么删掉了 U03 的 JS 镜像：同一份语法两次实现
  // 一定会漂移（U08 规格 D1），而「围栏里是字面量」这类规则只有一份时才对得上 GitHub。
  //
  // 词表外的 `state` 一律按 unresolved 画：服务端多了一个状态、页面还没跟上时，**最坏**是中性的
  // 未知 chip，绝不会是"可点击的 active"。
  var CHIP_STATES = { active: true, deleted: true, unresolved: true };
  // 流式期间的守卫（U08 D9）：完整标签 + **结尾处未写完**的前缀。它只隐藏，从不产生 chip。
  var STREAM_MARKER_RE = /<\\/?postel-[bm]-[^<>]*>|<postel-[bm]?(?:-[0-9A-HJKMNP-TV-Z]*)?$/i;
  // 不可信正文的剥离（U08 D10/D4.3）：像未知 HTML 标签一样丢掉（doc 14 §4），绝不产生 chip。
  var MARKER_TAG_RE = /<\\/?postel-[bm]-[^<>]*>/gi;

  function dropMarkerText(text) {
    return String(text === undefined || text === null ? "" : text).replace(MARKER_TAG_RE, "");
  }

  // D9：一个只用于**流式**的显示守卫。`run.delta` 到的时候还没有 messageId，也没有服务端模型，
  // 所以这里把"看起来像 marker"的尾巴藏起来；`finishAssistant` 一到就整段交给服务端模型。
  function streamSurfaceText(buffer) {
    var text = String(buffer === undefined || buffer === null ? "" : buffer);
    // Q03：守卫正则的每个分支都以 `<` 开头，没有 `<` 就一定没有 marker——跳过整段替换。
    // 这一条把「每帧重跑一次 60 KB 正则」变成「只在这一帧的新文本里出现过 `<` 时才跑」。
    if (text.indexOf("<") < 0) { return text; }
    return text.replace(STREAM_MARKER_RE, "");
  }
  // 验收钩子（与 U03 的 `window.__u03LastSend` 同一纪律）：只读、不改变任何行为，让
  // `u08_markers.mjs#stream` 能直接把边界投进来 —— 否则要为了一个 D9 断言起一个假 provider。
  window.__u08StreamView = streamSurfaceText;

  // D3：chip 的三个状态。**身份来自模型**（服务端解析，含墓碑），颜色来自本地 Bot 行
  // （U08-S01：标识色属于 Bot 行，不属于 marker 文字）。因此这里没有 `bot.get`、没有缓存、
  // 没有 N+1 —— 一页一次的身份批解析已经在服务端做完了（doc 14 §5.4）。
  function mentionChipFor(part) {
    var chip = document.createElement("span");
    chip.className = "rkb-mchip";
    var state = String(part.state || "");
    if (!CHIP_STATES[state]) { state = "unresolved"; }
    chip.dataset.state = state;
    chip.dataset.botId = String(part.botId || "");
    var at = document.createElement("span");
    at.className = "at";
    at.textContent = "@";
    var nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = String(part.name === undefined || part.name === null ? "" : part.name);
    chip.appendChild(at);
    chip.appendChild(nm);
    if (state === "deleted") {
      chip.title = MENTION_UI.deleted;
      return chip;                       // 不可聚焦、不可点击（doc 14 §5.2）
    }
    if (state !== "active" || part.actionable !== true) {
      chip.title = MENTION_UI.unresolved;
      return chip;                       // 可见名字照抄正文，**不猜**（doc 14 §5.2）
    }
    var bot = botById(chip.dataset.botId);
    if (bot) { chip.style.color = botColor(bot); }
    chip.title = "打开 " + nm.textContent;
    chip.setAttribute("role", "button");
    chip.setAttribute("tabindex", "0");
    chip.setAttribute("aria-label", "提及 " + nm.textContent + "（打开）");
    chip.addEventListener("click", function () {
      if (chip.dataset.state !== "active") { return; }
      selectRail("bot", chip.dataset.botId);
    });
    chip.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" && ev.key !== " ") { return; }
      if (chip.dataset.state !== "active") { return; }
      ev.preventDefault();
      selectRail("bot", chip.dataset.botId);
    });
    return chip;
  }
  function inlineCodeContent(text) {
    var lead = String(text).match(/^`+/);
    var run = lead ? lead[0].length : 0;
    var tail = String(text).match(/`+$/);
    var back = tail ? tail[0].length : 0;
    return String(text).slice(run, back ? text.length - back : text.length);
  }
  function fenceContent(text) {
    var lines = String(text).split("\\n");
    lines.shift();                                  // 开围栏那一行（含 info string）
    var end = lines.length;
    while (end > 0 && lines[end - 1] === "") { end--; }   // 行尾换行留下的空串
    if (end > 0 && /^ {0,3}(`{3,}|~{3,})\\s*$/.test(lines[end - 1])) { end--; }
    return lines.slice(0, end).join("\\n");
  }
  // D6：**唯一的正文渲染器**。线程的用户气泡、助手正文、群聊、仓库 Bots 线程，以及将来任何
  // 显示 Bot 正文的表面，都调这一个函数（U08 规格 §3 的 surface × state 矩阵就是它的调用表）。
  //
  // 模型缺失时退回**纯文本**，而且仍然过 `dropMarkerText`：宁可少一个 chip，也不许把 marker
  // 原样显示出来，更不许在这里"补一个解析器"（U08 D1 第 2 条：fail-closed）。
  function renderBodyModel(host, model, raw, options) {
    if (!host) { return; }
    var markdown = Boolean(options && options.markdown);
    if (!model || !Array.isArray(model.parts)) {
      var fallback = dropMarkerText(raw);
      if (markdown) { renderChatMarkdown(host, fallback); return; }
      host.appendChild(document.createTextNode(fallback));
      return;
    }
    var hasMention = false;
    for (var m = 0; m < model.parts.length; m++) {
      if (model.parts[m] && model.parts[m].kind === "mention") { hasMention = true; break; }
    }
    // U20：没有 chip 要插的时候，整条正文一次渲染 —— 逐段渲染会让行内 code 把一句话切成三段
    // （每个 text 段独立成块），看起来像被截断的段落。有 chip 时才走分段路径，因为 chip 的位置
    // 只有分段模型知道。
    if (markdown && !hasMention) {
      renderChatMarkdown(host, dropMarkerText(raw));
      return;
    }
    for (var i = 0; i < model.parts.length; i++) {
      var part = model.parts[i];
      if (!part) { continue; }
      if (part.kind === "mention") { host.appendChild(mentionChipFor(part)); continue; }
      if (part.kind === "code") {
        if (part.fenced === true) {
          var pre = document.createElement("pre");
          pre.className = "rkb-code";
          pre.textContent = fenceContent(String(part.text || ""));
          host.appendChild(pre);
        } else {
          var code = document.createElement("code");
          code.textContent = inlineCodeContent(String(part.text || ""));
          host.appendChild(code);
        }
        continue;
      }
      // 其余一律当文本：服务端已经分好段，页面不再二次解释反引号或任何语法。
      // U17：Bot 的纯文本段按 Markdown 渲染（段落/列表/标题/粗体）；用户的输入永远原样显示
      // —— 用户的字不是文档，替他把 `*` 解释成强调是替他改字。
      var chunk = String(part.text === undefined ? "" : part.text);
      if (markdown) { renderChatMarkdown(host, chunk); }
      else { host.appendChild(document.createTextNode(chunk)); }
    }
  }

  // ---- D8：排队（FIFO + 可见位置 + 用户停止时保留 + 失败放回队头） ----
  function queueItems(surface) {
    var out = [];
    for (var i = 0; i < surface.queued.length; i++) {
      var item = surface.queued[i];
      if (String(item.targetId) === String(surface.targetId)) { out.push(item); }
    }
    return out;
  }
  function queuePreview(text, body) {
    var visible = String(text || "").trim();
    if (!visible) {
      // 只有提及没有文字：预览用 chip 名（正文里是 marker，不能直接显示）
      var names = [];
      var list = body || [];
      for (var i = 0; i < list.length; i++) {
        names.push("@" + String(list[i].name || ""));
      }
      visible = names.join(" ");
    }
    return visible.length > 24 ? visible.slice(0, 24) + "…" : visible;
  }
  function renderQueue(surface) {
    var existing = surface.thread.querySelectorAll(".rkb-queue");
    for (var i = 0; i < existing.length; i++) {
      if (existing[i].parentNode) { existing[i].parentNode.removeChild(existing[i]); }
    }
    var items = queueItems(surface);
    for (var n = 0; n < items.length; n++) {
      (function (item, index) {
        var chip = document.createElement("div");
        chip.className = "rkb-queue";
        chip.dataset.state = item.state === "held" ? "held" : "queued";
        var pos = document.createElement("span");
        pos.className = "pos";
        pos.textContent = item.state === "held" ? "已保留 ·" : "排队中 ·";
        var label = document.createElement("span");
        label.className = "prev";
        label.textContent = (item.state === "held"
          ? "点发送继续："
          : "第 " + (index + 1) + " 位：") + queuePreview(item.text, item.mentions);
        var x = document.createElement("button");
        x.type = "button";
        x.className = "x";
        x.textContent = "×";
        x.setAttribute("aria-label", "移出排队");
        x.title = "移出排队";
        x.addEventListener("click", function () {
          var at = surface.queued.indexOf(item);
          if (at >= 0) { surface.queued.splice(at, 1); }
          renderQueue(surface);
          syncChatComposer(surface);
        });
        chip.appendChild(pos);
        chip.appendChild(label);
        chip.appendChild(x);
        surface.thread.appendChild(chip);
      }(items[n], n));
    }
    scrollToBottomIfPinned(surface, false);
  }
  function enqueueDraft(surface, text, mentions, body) {
    surface.queued.push({
      targetId: surface.targetId, kind: surface.kind, text: String(text || ""),
      mentions: (mentions || []).slice(), body: String(body || ""), state: "queued"
    });
    clearComposerDraft(surface);
    renderQueue(surface);
    syncChatComposer(surface);
  }
  function clearComposerDraft(surface) {
    surface.input.value = "";
    surface.mentions = [];
    surface.lastValue = "";
    surface.draft = "";
    renderMentionChips(surface);
    autosizeInput(surface);
  }
  function markQueueHeld(surface) {
    var items = queueItems(surface);
    for (var i = 0; i < items.length; i++) {
      if (items[i].state === "queued") { items[i].state = "held"; }
    }
    renderQueue(surface);
  }
  // 把队头发出去；成功才移除，失败放回队头（绝不静默丢）。
  // `force` = 用户按了发送（空输入条）：那一刻「已保留」的队头就是他要继续发的消息（D8）。
  function flushQueue(surface, force) {
    if (!surface || surface.running) { return false; }
    if (!socket || socket.readyState !== 1) { return false; }
    if (!surface.threadId) { return false; }
    var items = queueItems(surface);
    if (!items.length) { return false; }
    var head = items[0];
    if (head.state === "held") {
      if (!force) { return false; }
      head.state = "queued";
    }
    if (head.state !== "queued") { return false; }
    head.state = "sending";
    var params = { threadId: surface.threadId, body: head.body };
    var ids = uniqueMentionIds(head.mentions);
    if (ids.length) { params.mentions = ids; }
    if (surface.kind !== "bot") {
      var addr = addressedBot(surface);
      if (!addr) {
        head.state = "queued";
        appendSystemChip(surface, MENTION_UI.requeue + "这个会话没有能接活的 Bot", true);
        return false;
      }
      params.botId = addr.botId;
    }
    surface.running = true;
    surface.stopping = false;
    surface.pinned = true;
    setChatStatus(surface, "running", runOrdinalFor(surface));
    syncChatComposer(surface);
    request("thread.send", params, function (err, data) {
      var at = surface.queued.indexOf(head);
      if (err) {
        surface.running = false;
        head.state = "queued";
        setChatStatus(surface, "idle", null);
        syncChatComposer(surface);
        appendSystemChip(surface, MENTION_UI.requeue + errorText(err), true);
        renderQueue(surface);
        return;
      }
      if (at >= 0) { surface.queued.splice(at, 1); }
      if (data && Array.isArray(data.runs)) {
        for (var r = 0; r < data.runs.length; r++) {
          var runRow = data.runs[r] || {};
          if (runRow.runId) {
            trackRun(surface, String(runRow.runId), String(runRow.state || "queued"));
          }
        }
      } else if (data && data.run && data.run.runId) {
        trackRun(surface, String(data.run.runId), String(data.run.state || "queued"));
      }
      if (data && data.run && data.run.runId) { surface.runId = String(data.run.runId); }
      if (data && data.run && data.run.state && !RUN_ACTIVE_STATES[data.run.state]
          && runningCount(surface) === 0) {
        surface.running = false;
        setChatStatus(surface, "idle", null);
      }
      renderQueue(surface);
      syncChatComposer(surface);
    });
    return true;
  }

  // ---- D9：失败 → 重试（同一 prompt 的新 run；失败那一行不重写） ----
  function renderRunFailure(surface, code, runId) {
    var wrap = document.createElement("div");
    wrap.className = "rkb-fail";
    var chip = document.createElement("span");
    chip.className = "rkb-sys err";
    chip.textContent = "运行失败：" + (RUN_ERROR_TEXT[code]
      || (code ? "错误码 " + code : "未知原因")) + "（可以重试）";
    var retry = document.createElement("button");
    retry.type = "button";
    retry.className = "rkb-pillbtn rkb-retry";
    retry.textContent = "重试";
    retry.title = "用同一个 prompt 重跑这一回合（不会复制你的消息）";
    retry.addEventListener("click", function () { retryRun(surface, runId, retry); });
    wrap.appendChild(chip);
    wrap.appendChild(retry);
    surface.thread.appendChild(wrap);
    scrollToBottomIfPinned(surface, false);
  }
  function retryRun(surface, runId, button) {
    if (!runId || !socket || socket.readyState !== 1) { return; }
    if (button) { button.disabled = true; }
    request("run.retry", { runId: runId }, function (err, data) {
      if (err) {
        if (button) { button.disabled = false; }
        appendSystemChip(surface, "重试没有成功：" + errorText(err), true);
        return;
      }
      surface.failedRunId = null;
      if (data && data.run && data.run.runId) { surface.runId = String(data.run.runId); }
      surface.running = true;
      surface.stopping = false;
      setChatStatus(surface, "running", runOrdinalFor(surface));
      syncChatComposer(surface);
    });
  }

  // 清空**消息**，但保留线程里的头部胶囊与空态块（原型把 `.chat-pill` 放在 `.rkb-thread`
  // 里面，P:1096–1100；整体 textContent="" 会把胶囊一起删掉——真实浏览器第一版就抓到这一点）。
  function clearThread(surface) {
    if (surface.__deltaFrame) { cancelFrame(surface.__deltaFrame); surface.__deltaFrame = 0; }
    surface.__deltaDirty = [];
    var kill = surface.thread.querySelectorAll(
      ".rkb-msg, .rkb-act, .rkb-diff, .rkb-approval, .rkb-sys, .rkb-day, .rkb-more,"
      + " .rkb-queue, .rkb-fail");
    for (var i = 0; i < kill.length; i++) {
      if (kill[i].parentNode) { kill[i].parentNode.removeChild(kill[i]); }
    }
  }

  function loadChat(surface) {
    if (surface.loading) { return; }
    surface.loading = true;
    resolveThread(surface, function (err, threadId) {
      surface.loading = false;
      if (!threadId) {
        // 解析不出会话：不编造一段对话，如实说
        showChatEmpty(surface, "会话还没有建起来",
          err ? errorText(err) : "内核没有返回会话 id，请稍后再试。");
        surface.empty.hidden = false;
        return;
      }
      surface.threadId = threadId;
      publishThreadHook();
      subscribeThread(threadId);
      loadHistory(surface, null);
    });
  }

  function subscribeThread(threadId) {
    // 订阅是**连接级**的：断线即失效，所以每次（重新）解析到会话都重订一次（规格 D3）。
    request("thread.subscribe", { threadId: threadId }, function () { /* 主题集合由内核冻结 */ });
  }

  function loadHistory(surface, beforeSeq) {
    if (!surface.threadId) { return; }
    var params = { threadId: surface.threadId, limit: CHAT_PAGE };
    if (beforeSeq) { params.beforeSeq = beforeSeq; }
    request("thread.messages", params, function (err, data) {
      if (err) {
        showChatEmpty(surface, "读不到历史消息", errorText(err));
        surface.empty.hidden = false;
        return;
      }
      var rows = Array.isArray(data && data.messages) ? data.messages : [];
      if (beforeSeq) {
        // 更早的一页：插到最前面，保持时间顺序
        var keep = scrollAnchor(surface);
        for (var i = rows.length - 1; i >= 0; i--) {
          renderMessage(surface, rows[i], true);
        }
        restoreScrollAnchor(surface, keep);
      } else {
        clearThread(surface);
        surface.messages = [];
        surface.entries = {};
        surface.nodes = {};
        surface.lastDay = null;
        for (var j = 0; j < rows.length; j++) { renderMessage(surface, rows[j], false); }
        surface.lastSeq = rows.length ? Number(rows[rows.length - 1].seq) || 0 : 0;
      }
      surface.historyLoaded = true;
      var more = data && data.hasMore === true
        ? Number(data.nextBefore || (rows.length ? rows[0].seq : 0)) : null;
      updateMoreRow(surface, more);
      renderQueue(surface);                    // U03 D8：排队消息属于这个会话，切回来还在
      surface.empty.hidden = surface.messages.length > 0;
      if (surface.messages.length === 0) {
        showChatEmpty(surface, emptyTitleFor(surface), emptyBodyFor(surface));
        // U16：仓库一个 Bot 都没有时，空态必须给一条**出路**，否则这个仓库永远用不了
        // ——发消息只会弹一句"没有能接活的 Bot"，而界面上没有任何地方能把 Bot 加进来。
        if (surface.kind === "repo" && !repoOwnedBots(surface.targetId).length) {
          offerNewBotForRepo(surface);
        }
      }
      if (!beforeSeq) { replayThreadEvents(surface); }
      scrollToBottomIfPinned(surface, true);
      syncChatComposer(surface);
    });
  }

  // -------------------------------------------------------------------------
  // U10 / U02-S08：刷新后重放 `thread.events`（D04b D1），把工具卡与差异卡按**事件时间**
  // 插回消息流。`git.diff` 的 `tool.done` 带 `output`（D04b），所以差异卡画的是真实补丁；
  // 没有 output 就不画卡（不摆假 diff）。只重放「工具/审批」两类，run 状态由 thread.read 管。
  // -------------------------------------------------------------------------
  var REPLAY_PAGE = 100;
  var REPLAY_MAX_PAGES = 3;

  function replayInsertAt(surface, node, atSeconds) {
    var ms = Number(atSeconds);
    if (!isFinite(ms)) { ms = Date.now() / 1000; }
    var messages = surface.thread.querySelectorAll(".rkb-msg");
    for (var i = 0; i < messages.length; i++) {
      var stamp = Number(messages[i].dataset.at);
      if (isFinite(stamp) && stamp > ms) {
        surface.thread.insertBefore(node, messages[i]);
        return;
      }
    }
    surface.thread.appendChild(node);
  }

  function replayThreadEvents(surface) {
    if (!surface.threadId) { return; }
    var pages = 0;
    var afterSeq = 0;
    function next() {
      pages += 1;
      request("thread.events", { threadId: surface.threadId, afterSeq: afterSeq,
        limit: REPLAY_PAGE }, function (err, data) {
        if (err || !data || surface.threadId === null) { return; }
        var entries = Array.isArray(data.events) ? data.events : [];
        for (var i = 0; i < entries.length; i++) {
          replayEntry(surface, entries[i]);
        }
        if (data.hasMore === true && pages < REPLAY_MAX_PAGES
            && Number(data.nextAfter) > afterSeq) {
          afterSeq = Number(data.nextAfter);
          next();
          return;
        }
        // U17：最后一面重放落地之后才判定——重放到一半就扫会把还没重放出来的活卡片误杀。
        expireOrphanApprovals(surface);
      });
    }
    next();
  }

  /** U17：重放结束后，没人认领的待批卡片是历史残影。
   *
   * 内核重启会把 `waiting_approval` 清扫成 `interrupted`，但卡片是从事件历史重画的 —— 于是
   * 屏幕上留着一张**按钮活着、点了没反应**的审批卡（U16 实测就是这个形态）。重放一结束就
   * 把孤儿卡片标成「已失效」，有活回合认领的卡仍由 `onRunUpdated` 负责。
   */
  function expireOrphanApprovals(surface) {
    // U19：**问内核**，不要用页面自己的临时状态猜。
    // 之前这里拿 `surface.running` 判断"谁还活着"，可是刚刷新时页面还没有任何 run 事件，
    // 于是一个**真的在等审批**的回合会被当成历史残影、当场标成「已失效」——刷新一次就再也
    // 批准不了它（实测过）。现在按 run 的**状态**决定：活跃 → 认领它（输入条保持"停止"、
    // 状态显示等待评审）；终态 → 失效；问不到 → 什么都不做（宁可留一张能点的卡）。
    var open = Array.from(surface.thread.querySelectorAll(".rkb-approval:not(.settled)"));
    open.forEach(function (card) {
      var runId = String(card.dataset.run || "");
      if (!runId) { return; }
      request("run.status", { runId: runId }, function (err, data) {
        if (err || !data) { return; }
        var state = String(data.state || "");
        if (!state) { return; }
        if (RUN_ACTIVE_STATES[state]) {
          trackRun(surface, runId, state);
          setChatStatus(surface, state === "waiting_approval" ? "waiting_approval"
            : (runningCount(surface) > 1 ? "running_many" : "running"),
          runOrdinalFor(surface), runningCount(surface));
          syncChatComposer(surface);
          return;
        }
        expireApprovalsForRun(surface, runId,
          state === "interrupted" ? "内核重启过，这个回合已被中断，这条审批不再有效"
            : "这个回合已经结束，这条审批不再有效");
      });
    });
  }

  function replayEntry(surface, entry) {
    if (!entry || !entry.frame || typeof entry.frame !== "object") { return; }
    var frame = entry.frame;
    var topic = String(entry.topic || "");
    var at = Number(entry.createdAt);
    if (topic === "agent.tool.started" || topic === "agent.tool.updated"
        || topic === "agent.tool.done") {
      onToolEvent(surface, topic, frame);
      var runId = String(frame.runId || "");
      if (topic === "agent.tool.started") {
        var card = findByData(surface.thread, "run", runId, ".rkb-act");
        if (card && card.dataset.replayed !== "1") {
          card.dataset.replayed = "1";
          replayInsertAt(surface, card, at);
        }
        // onToolEvent 可能刚把卡追加到末尾；重放时把它挪到事件时间的位置。
      }
      if (topic === "agent.tool.done" && String(frame.name || "") === "git.diff") {
        var diff = findByData(surface.thread, "run", runId, ".rkb-diff");
        if (diff && diff.dataset.replayed !== "1") {
          diff.dataset.replayed = "1";
          replayInsertAt(surface, diff, at);
        }
      }
      return;
    }
    if (topic === "approval.requested") {
      renderApproval(surface, frame);
      var approval = findByData(surface.thread, "approval", String(frame.approvalId || ""),
        ".rkb-approval");
      if (approval && approval.dataset.replayed !== "1") {
        approval.dataset.replayed = "1";
        // U24 §2 D3：重放出来的卡的"什么时候"只能来自这一行事件的 `createdAt`（ask 的时刻）。
        if (isFinite(at) && at > 0) { approval.dataset.at = String(at); }
        replayInsertAt(surface, approval, at);
      }
    }
  }

  /** U16：这个仓库有没有属于它的 Bot（`bot.create {repoId}` 才有 `originRepoId`）。 */
  function repoOwnedBots(repoId) {
    var out = [];
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].originRepoId || "") === String(repoId)) { out.push(railBots[i]); }
    }
    return out;
  }

  function emptyTitleFor(surface) {
    if (surface.kind === "group") { return "这个群聊还没有消息"; }
    if (surface.kind === "repo") {
      // 「一个 Bot 都没有」和「有 Bot 但没说过话」是两件不同的事，不能共用一句话：
      // 前者发消息只会得到一句"没有能接活的 Bot"，用户却不知道怎么办。
      return repoOwnedBots(surface.targetId).length
        ? "这个仓库的 Bot 还没说过话"
        : "这个仓库还没有 Bot";
    }
    return "和 " + (surface.targetId ? chatNameFor(surface) : "这个 Bot") + " 开始对话";
  }
  function emptyBodyFor(surface) {
    if (surface.kind === "group") {
      return "发第一条消息，群里的 Bot 会在这个会话里回答你。";
    }
    if (surface.kind === "repo") {
      return repoOwnedBots(surface.targetId).length
        ? "发第一条消息，这个仓库的 Bot 会接手；每个 Bot 在各自的 git worktree 里干活。"
        : "先在这个仓库里建一个 Bot：它会拿到这个仓库的检出，在这里干活。";
    }
    return "在下面的输入框里写第一条消息，Bot 的输出会流式出现在这里。";
  }
  function clearEmptyActions(surface) {
    // U16：空态的动作行是**每次重画**的一部分，留着上一轮的按钮会让"已经建好了"的仓库
    // 还在邀请你再建一个（验收里当场看到过一个孤儿按钮）。
    if (!surface.emptyBody || !surface.emptyBody.parentNode) { return; }
    var stale = surface.emptyBody.parentNode.querySelectorAll(".rkb-empty-act");
    for (var i = 0; i < stale.length; i++) { stale[i].parentNode.removeChild(stale[i]); }
  }

  function offerNewBotForRepo(surface) {
    if (!surface.emptyBody || !surface.emptyBody.parentNode) { return; }
    clearEmptyActions(surface);
    var row = document.createElement("div");
    row.className = "rkb-empty-act";
    var button = document.createElement("button");
    button.type = "button";
    button.className = "rkb-pillbtn primary";
    button.textContent = "在这个仓库里新建 Bot";
    button.addEventListener("click", function () {
      openNewBotDialog("", surface.targetId);
    });
    row.appendChild(button);
    surface.emptyBody.parentNode.appendChild(row);
  }

  function showChatEmpty(surface, title, body) {
    clearEmptyActions(surface);
    surface.emptyTitle.textContent = String(title || "");
    surface.emptyBody.textContent = String(body || "");
    surface.empty.hidden = false;
  }
  function chatNameFor(surface) {
    if (chatIntended && chatIntended.kind === surface.kind) { return chatIntended.name; }
    return "Bot";
  }

  function updateMoreRow(surface, nextBefore) {
    var old = surface.thread.querySelector(".rkb-more");
    if (old) { old.parentNode.removeChild(old); }
    if (!nextBefore) { return; }
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "rkb-more";
    btn.textContent = "载入更早的消息";
    btn.addEventListener("click", function () { loadHistory(surface, nextBefore); });
    surface.thread.insertBefore(btn, surface.thread.firstChild);
  }

  // ---- 日期分隔（规格 D8）：按本地日历日，渲染时计算 → 重复渲染也不会多一条 ----
  function dayLabel(seconds) {
    var d = new Date(Number(seconds) * 1000);
    var today = new Date();
    var same = d.getFullYear() === today.getFullYear()
      && d.getMonth() === today.getMonth() && d.getDate() === today.getDate();
    var hh = ("0" + d.getHours()).slice(-2);
    var mm = ("0" + d.getMinutes()).slice(-2);
    return (same ? "今天 " : (d.getMonth() + 1) + " 月 " + d.getDate() + " 日 ") + hh + ":" + mm;
  }

  // ---- 消息渲染（规格 D1/D2/D11：只进 textContent / Text 节点） ----
  function renderMessage(surface, row, atTop) {
    if (!row || !row.messageId) { return null; }
    var known = surface.nodes[row.messageId];
    if (known) { return known; }
    var isUser = row.role === "user";
    var wrap = document.createElement("div");
    wrap.className = "rkb-msg" + (isUser ? " user" : "");
    wrap.dataset.messageId = String(row.messageId);
    wrap.dataset.seq = String(row.seq);
    var rawBody = String(row.body || "");
    var model = row.bodyModel;
    if (isUser) {
      var bubble = document.createElement("div");
      bubble.className = "rkb-bubble";
      renderBodyModel(bubble, model, rawBody);
      wrap.appendChild(bubble);
    } else {
      var who = document.createElement("div");
      who.className = "rkb-bname";
      // U08-S01/S03：作者行的名字与身份色来自**本地 Bot 行**（模型里的 state 说它是不是墓碑）。
      var header = model && model.bot ? model.bot : null;
      var bot = row.botId ? botById(String(row.botId)) : null;
      var authorName = (header && header.name) || (bot && bot.name)
        || (row.authorKind === "user" ? "" : "Bot");
      var authorState = header && header.state ? String(header.state) : "";
      who.appendChild(document.createTextNode(String(authorName)));
      if (authorState === "deleted") {
        // U08-S03/S06：墓碑作者行 —— 名字 + `已删除` 标签，并且是唯一还能**打开**那个只读页的
        // 入口（提及 chip 按 doc 14 §5.2 是不可点的）。删掉的 Bot 不在名册里，所以这条路是必须的。
        who.dataset.state = "deleted";
        var gone = document.createElement("span");
        gone.className = "gone";
        gone.textContent = "已删除";
        gone.title = MENTION_UI.deleted;
        who.appendChild(gone);
        var openId = String(row.botId || "");
        who.setAttribute("role", "button");
        who.setAttribute("tabindex", "0");
        who.title = "打开这个 Bot 的只读页（已删除，历史保留）";
        who.addEventListener("click", function () { selectRail("bot", openId); });
        who.addEventListener("keydown", function (ev) {
          if (ev.key !== "Enter" && ev.key !== " ") { return; }
          ev.preventDefault();
          selectRail("bot", openId);
        });
      } else if (bot) {
        who.style.color = botColor(bot);
      }
      var text = document.createElement("div");
      text.className = "rkb-text";
      // U17：只有 Bot 的话按 Markdown 渲染。`row.role` 是服务端给的，不靠名字猜。
      renderBodyModel(text, model, rawBody,
        { markdown: String(row.role || "") === "assistant" });
      wrap.appendChild(who);
      wrap.appendChild(text);
    }
    var day = new Date(Number(row.createdAt) * 1000).toDateString();
    if (surface.lastDay !== day) {
      var divider = document.createElement("div");
      divider.className = "rkb-day";
      divider.dataset.day = day;
      divider.textContent = dayLabel(row.createdAt);
      if (atTop) {
        var firstNode = surface.thread.querySelector(
          ".rkb-msg, .rkb-act, .rkb-diff, .rkb-approval");
        if (firstNode) { surface.thread.insertBefore(divider, firstNode); }
        else { surface.thread.appendChild(divider); }
      } else {
        surface.thread.appendChild(divider);
      }
      surface.lastDay = day;
    }
    if (row.createdAt !== undefined && row.createdAt !== null) {
      wrap.dataset.at = String(row.createdAt);   // U10：事件重放按时间插卡时用
    }
    insertChatNode(surface, wrap, atTop ? null : surface.thread, atTop);
    surface.nodes[String(row.messageId)] = wrap;
    surface.messages.push({ kind: "message", messageId: String(row.messageId),
      seq: Number(row.seq) || 0 });
    return wrap;
  }

  // 内联代码：把 `code` 段做成 <code>，其余是 Text 节点（用户数据永不拼进 HTML 标记）
  function appendRichText(host, body) {
    var parts = String(body).split(/(`[^`]+`)/g);
    for (var i = 0; i < parts.length; i++) {
      var piece = parts[i];
      if (!piece) { continue; }
      if (piece.length > 2 && piece.charAt(0) === "`" && piece.charAt(piece.length - 1) === "`") {
        var code = document.createElement("code");
        code.textContent = piece.slice(1, -1);
        host.appendChild(code);
      } else {
        host.appendChild(document.createTextNode(piece));
      }
    }
  }

  // 插入点：默认追加到末尾；`atTop` 时插到第一条消息之前（更早的一页）。
  function insertChatNode(surface, node, before, atTop) {
    if (atTop) {
      var first = surface.thread.querySelector(".rkb-msg, .rkb-act, .rkb-diff, .rkb-approval");
      if (first) { surface.thread.insertBefore(node, first); return; }
    }
    surface.thread.appendChild(node);
  }

  // ---- 滚动钉底（规格 D5 第 3 条 / U02-S13） ----
  function isPinned(surface) {
    return surface.thread.scrollHeight - surface.thread.scrollTop
      - surface.thread.clientHeight < CHAT_JUMP_SLACK;
  }
  function scrollToBottomIfPinned(surface, force) {
    if (force || surface.pinned) {
      surface.thread.scrollTop = surface.thread.scrollHeight;
      surface.pinned = true;
      surface.jump.hidden = true;
    } else {
      surface.jump.hidden = false;
    }
  }
  function scrollAnchor(surface) {
    return { height: surface.thread.scrollHeight, top: surface.thread.scrollTop };
  }
  function restoreScrollAnchor(surface, anchor) {
    surface.thread.scrollTop = anchor.top + (surface.thread.scrollHeight - anchor.height);
  }

  // ---- 状态文案（规格 D7；Q22：绝不来自名字） ----
  function setChatStatus(surface, state, runOrdinal, count) {
    if (!surface.status) { return; }
    var text = STATUS_TEXT[state] || STATUS_TEXT.running;
    if (state === "running_many") {
      text = "运行中 · " + (Number(count) || 0) + " 个 Bot";
    } else if (state === "running" && runOrdinal) { text = "运行中 · t" + runOrdinal; }
    if (state === "queued") { text = "排队中"; }
    surface.status.textContent = text;
    surface.status.dataset.state = state;
    if (state === "failed") { surface.status.title = "这次运行失败了，错误见对话里的提示"; }
    else if (state === "running" || state === "queued") {
      surface.status.title = "当前回合状态（来自 run 事件）";
    } else { surface.status.title = "当前回合状态"; }
  }

  // ---- 输入条（规格 D6 / D4）：一圆钮三态 + 自动长高 ----
  // 图标切换不重写标记（U01b-S29 / 规格 D11：页面里零 HTML 注入）：两个 svg 节点常驻，
  // 只切 `hidden`。`data-icon` 让验收能读到"现在是哪一个"。
  function paintSendIcon(button, isStop) {
    var sendSvg = button.querySelector('svg[data-icon="send"]');
    var stopSvg = button.querySelector('svg[data-icon="stop"]');
    if (!sendSvg || !stopSvg) { return; }
    // SVG 元素没有 `hidden` 属性（那是 HTMLElement 的），所以显式增删**属性**让 CSS
    // `svg[hidden]{display:none}` 生效；否则两块图标会同时画出来（真实浏览器抓到过）。
    if (isStop) {
      sendSvg.setAttribute("hidden", "");
      stopSvg.removeAttribute("hidden");
    } else {
      stopSvg.setAttribute("hidden", "");
      sendSvg.removeAttribute("hidden");
    }
    button.dataset.icon = isStop ? "stop" : "send";
  }

  function autosizeInput(surface) {
    var el = surface.input;
    el.style.height = "auto";
    var next = Math.min(CHAT_MAX_INPUT, Math.max(36, el.scrollHeight));
    el.style.height = next + "px";
    el.style.overflowY = el.scrollHeight > CHAT_MAX_INPUT ? "auto" : "hidden";
  }
  function syncChatComposer(surface) {
    if (!surface || !surface.send) { return; }
    if (surface.tombstone) {
      // U08-S06：墓碑会话没有任何可发送的东西 —— 两个控件都禁用，原因写在 title 里。
      surface.send.classList.remove("stop");
      paintSendIcon(surface.send, false);
      surface.send.disabled = true;
      surface.send.title = TOMBSTONE_TEXT;
      surface.send.setAttribute("aria-label", "这个 Bot 已删除，不能发送");
      surface.input.disabled = true;
      surface.input.title = TOMBSTONE_TEXT;
      surface.input.placeholder = TOMBSTONE_INPUT;
      return;
    }
    // U03：chip 里的提及也算「草稿有内容」（空文字 + 有 chip 不该禁用发送）。
    // 排队中的消息**不算**草稿：回合进行中那颗圆钮必须还是「停止」（否则排了队的用户停不下来），
    // 它只让发送钮在**空闲**时可用 —— 那一按就是「继续发送保留的排队消息」（规格 D8）。
    var hasText = surface.input.value.trim().length > 0 || surface.mentions.length > 0;
    var hasQueue = queueItems(surface).length > 0;
    var connected = Boolean(socket && socket.readyState === 1);
    var isStop = !hasText && surface.running;
    surface.send.classList.toggle("stop", isStop);
    paintSendIcon(surface.send, isStop);
    surface.send.title = isStop ? "停止当前回合" : "发送";
    surface.send.setAttribute("aria-label", isStop ? "停止当前回合" : "发送");
    surface.send.disabled = surface.stopping
      || (!hasText && !surface.running && !hasQueue) || !connected;
    surface.input.disabled = !connected;
    if (!connected) {
      surface.input.title = "已断开：内核没有连着";
    } else if (!hasText && surface.running) {
      surface.input.title = "输入文字可以排队（U03 的开源队列），清空时这里是停止按钮";
    } else {
      surface.input.title = "";
    }
  }

  function sendChatMessage(surface) {
    if (!surface || !socket || socket.readyState !== 1) { return; }
    var text = surface.input.value;
    var mentions = surface.mentions.slice();
    var body = serializeDraft(text, mentions);        // D6：字节就是这里产生的
    if (!body) {
      // 空输入条：如果有被保留的排队消息，这一下就是「继续发送」（D8，停止后保留）
      if (flushQueue(surface, true)) { return; }
      return;
    }
    if (!surface.threadId) {
      // 会话还没解析出来：先解析再发，别把消息丢进虚空
      resolveThread(surface, function (err, threadId) {
        if (!threadId) {
          toast("会话还没有建起来：" + (err ? errorText(err) : "未知原因"));
          return;
        }
        surface.threadId = threadId;
        publishThreadHook();
        sendChatMessage(surface);
      });
      return;
    }
    // D8：回合进行中发送 = 排队（可见位置；绝不静默丢）
    if (surface.running) { enqueueDraft(surface, text, mentions, body); return; }
    var params = { threadId: surface.threadId, body: body };
    var ids = uniqueMentionIds(mentions);
    if (ids.length) { params.mentions = ids; }        // 07 §4.14.1：id 列表，正文带 marker 字节
    var targets = addressedBots(surface, mentions);
    if (!targets.length) {
      toast(surface.kind === "group"
        ? "这个群聊还没有成员，先把 Bot 加进来"
        : "这个会话还没有能接活的 Bot");
      return;
    }
    if (surface.kind !== "bot") {
      // U18：`botIds` 是"这一条派给谁"的完整答案。一个成员时它就是老的那个 `botId`
      // （内核仍然接受），多个时就是群聊/仓库会话的广播（U23：内核会核对每个 id 的归属）。
      var targetIds = [];
      for (var t = 0; t < targets.length; t++) { targetIds.push(String(targets[t].botId)); }
      params.botIds = targetIds;
      params.botId = targetIds[0];
    }
    // 验收接缝（只读）：浏览器脚本用它把「页面产出的字节」与内核落库的字节逐字节对照。
    window.__u03LastSend = {
      threadId: params.threadId, body: body, mentions: params.mentions || []
    };
    clearComposerDraft(surface);
    surface.running = true;
    surface.stopping = false;
    surface.pinned = true;
    setChatStatus(surface, "running", runOrdinalFor(surface));
    syncChatComposer(surface);
    request("thread.send", params, function (err, data) {
      if (err) {
        surface.running = false;
        surface.input.value = text;          // 没发出去就把草稿还回去（不吞用户输入）
        surface.mentions = mentions;
        surface.lastValue = text;
        surface.draft = text;
        renderMentionChips(surface);
        autosizeInput(surface);
        setChatStatus(surface, "idle", null);
        syncChatComposer(surface);
        if (err === "RUN_BUSY") {
          appendSystemChip(surface, "这个 Bot 还有一回合在跑，等它结束再发", true);
        } else {
          appendSystemChip(surface, "消息没有发出去：" + errorText(err), true);
        }
        return;
      }
      if (data && data.run && data.run.runId) { surface.runId = String(data.run.runId); }
      if (data && data.run && data.run.state && !RUN_ACTIVE_STATES[data.run.state]) {
        surface.running = false;
        setChatStatus(surface, "idle", null);
      }
      syncChatComposer(surface);
    });
    // 用户消息先由 `thread.message.created` 事件落地；不等它，气泡在事件到达时出现（同一帧内）。
  }

  function groupMembers(groupId) {
    for (var i = 0; i < railGroups.length; i++) {
      if (String(railGroups[i].groupId) === String(groupId)) {
        var ids = railGroups[i].memberIds ? railGroups[i].memberIds : [];
        var out = [];
        for (var m = 0; m < ids.length; m++) {
          var member = botById(String(ids[m]));
          if (member && !member.deletedAt) { out.push(member); }
        }
        return out;
      }
    }
    return [];
  }

  /** U18：这条消息该由谁回答。
   *
   * **@ 了谁 → 只有他们答；一个都没 @ → 群聊/仓库里所有人都答**（Rakazo 的群聊语义）。
   * 之前不管有没有 @ 都只交给第一个成员：一条「你们好」换来一个回答，看起来像私聊。
   * 仓库会话同样是广播（M5 §3 的裁决）：不 @ 时该仓库的每个 Bot 各答一条。U18 的 PR 描述
   * 曾把这里写成"一次一个人"——代码从来不是那样，那句描述是错的。
   */
  function addressedBots(surface, mentions) {
    if (surface.kind === "bot") {
      var own = botById(surface.targetId);
      return own ? [own] : [];
    }
    var mentioned = [];
    var ids = mentions ? uniqueMentionIds(mentions) : [];
    for (var i = 0; i < ids.length; i++) {
      var bot = botById(String(ids[i]));
      if (bot && !bot.deletedAt) { mentioned.push(bot); }
    }
    if (mentioned.length) { return mentioned; }
    if (surface.kind === "group") { return groupMembers(surface.targetId); }
    return repoBots(surface.targetId);
  }

  // 仍保留单数形式给「发给谁」之外的只读调用点（例如状态提示）。
  function addressedBot(surface) {
    var list = addressedBots(surface, null);
    return list.length ? list[0] : null;
  }
  function repoBots(repoId) {
    var out = [];
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].originRepoId || "") === String(repoId)) { out.push(railBots[i]); }
    }
    return out;
  }
  function runOrdinalFor(surface) {
    return 1;
  }

  /** U18：一个群聊可以同时有**多条**回答（广播），所以"在跑"不再是一个布尔量。
   *
   * `surface.activeRuns` 是 runId → state 的表；`surface.running` 由它派生（见 `syncRunning`）。
   * 否则第一个人答完就会把输入条解锁、把停止按钮变回发送，而另外三个人还在路上。
   */
  function trackRun(surface, runId, state) {
    if (!surface || !runId) { return; }
    if (!surface.activeRuns) { surface.activeRuns = {}; }
    if (RUN_ACTIVE_STATES[state]) { surface.activeRuns[String(runId)] = String(state); }
    else { delete surface.activeRuns[String(runId)]; }
    surface.running = Object.keys(surface.activeRuns).length > 0;
  }

  function activeRunIds(surface) {
    if (!surface || !surface.activeRuns) { return []; }
    return Object.keys(surface.activeRuns);
  }

  function runningCount(surface) { return activeRunIds(surface).length; }

  function stopChatRun(surface) {
    if (!surface || !surface.running || !surface.threadId) { return; }
    surface.stopping = true;
    // U18：广播时有几条在跑就停几条。`thread.interrupt` 只认"最新那一个"，所以先让它停掉最新
    // 的，再把**其余的**逐个 `run.cancel`（终态一律由 `run.updated` 收口，UI 不自己宣布"停了"）。
    var extraRunIds = activeRunIds(surface).slice();
    for (var e = 0; e < extraRunIds.length; e++) {
      (function (runId) {
        request("run.cancel", { runId: runId }, function () { /* 终态由 run.updated 收口 */ });
      }(extraRunIds[e]));
    }
    syncChatComposer(surface);
    request("thread.interrupt", { threadId: surface.threadId }, function (err, data) {
      if (err) {
        surface.stopping = false;
        syncChatComposer(surface);
        appendSystemChip(surface, "浏览器没能停掉这次运行：" + errorText(err), true);
        return;
      }
      if (data && data.interrupted === false) {
        // 内核说这个回合已经不在跑了：终态由 run.updated 决定，这里只解除「正在停」的锁。
        surface.stopping = false;
        syncChatComposer(surface);
      }
      if (data && data.runId) { surface.runId = String(data.runId); }
    });
  }

  function appendSystemChip(surface, text, isError) {
    var chip = document.createElement("span");
    chip.className = "rkb-sys" + (isError ? " err" : "");
    chip.textContent = String(text);
    surface.thread.appendChild(chip);
    scrollToBottomIfPinned(surface, false);
    return chip;
  }

  // ---- 事件接入（规格 D2）：thread.message.* / run.* / agent.tool.* / approval.* ----
  function onChatEvent(frame) {
    var data = frame && frame.data ? frame.data : null;
    if (!data || !data.threadId) { return false; }
    var surface = null;
    for (var key in chatSurfaces) {
      if (chatSurfaces[key].threadId === String(data.threadId)) { surface = chatSurfaces[key]; }
    }
    if (!surface) { return false; }
    surface.pinned = isPinned(surface);
    if (frame.topic === "thread.message.created") {
      renderMessage(surface, data.message, false);
      surface.lastSeq = Math.max(surface.lastSeq, Number(data.message && data.message.seq) || 0);
      surface.empty.hidden = true;
      scrollToBottomIfPinned(surface, false);
      return true;
    }
    if (frame.topic === "thread.message.delta") {
      onAssistantDelta(surface, data);
      return true;
    }
    if (frame.topic === "thread.message.done") {
      finishAssistant(surface, data);
      return true;
    }
    if (frame.topic === "agent.tool.started" || frame.topic === "agent.tool.updated"
        || frame.topic === "agent.tool.done") {
      onToolEvent(surface, frame.topic, data);
      return true;
    }
    if (frame.topic === "approval.requested") {
      renderApproval(surface, data);
      return true;
    }
    if (frame.topic === "approval.resolved") {
      settleApproval(surface, data);
      return true;
    }
    if (frame.topic === "run.started") {
      trackRun(surface, String(data.runId || ""), "running");
      surface.runId = String(data.runId || "");
      // U24 §2 D2：这个回合是谁发起的——之后被政策拒绝的行用它查审批模式。
      if (data.runId) {
        surface.runBots[String(data.runId)] = String(data.botId || "");
      }
      setChatStatus(surface, runningCount(surface) > 1 ? "running_many" : "running",
        runOrdinalFor(surface), runningCount(surface));
      syncChatComposer(surface);
      return true;
    }
    if (frame.topic === "run.updated") {
      onRunUpdated(surface, data);
      return true;
    }
    return false;
  }

  // U29 D3：偏好从 `<html data-chat-stream>` 读；只有显式 "off" 才关闭（缺省 = 开，保持旧行为）。
  // 读的是属性而不是某个模块变量：settings.py 的 applyChatPreferences 与首帧的 render_index
  // 写的是同一个属性，chat.py 不需要知道设置模块的存在。
  function chatStreamRepliesEnabled() {
    return document.documentElement.getAttribute("data-chat-stream") !== "off";
  }

  function onAssistantDelta(surface, data) {
    var id = String(data.messageId || "");
    if (!id) { return; }
    // U29 D3：流式回复关闭时，delta 什么都不画（不建节点、不缓冲、不排 frame）。整条回答由
    // `finishAssistant` 在 done 时经 `renderMessage` 一次画出来——不是「晚一点显示半成品」。
    // 偏好从 `<html data-chat-stream>` 读（settings.applyChatPreferences 实时改它；缺省 = 开）。
    if (!chatStreamRepliesEnabled()) { return; }
    var node = surface.nodes[id];
    if (!node) {
      var wrap = document.createElement("div");
      wrap.className = "rkb-msg";
      wrap.dataset.messageId = id;
      var who = document.createElement("div");
      who.className = "rkb-bname";
      var bot = data.botId ? botById(String(data.botId)) : null;
      who.textContent = (bot && bot.name) || chatNameFor(surface);
      if (bot) { who.style.color = botColor(bot); }
      var text = document.createElement("div");
      text.className = "rkb-text";
      text.appendChild(document.createTextNode(""));
      wrap.appendChild(who);
      wrap.appendChild(text);
      if (surface.lastDay !== new Date().toDateString()) {
        var d0 = document.createElement("div");
        d0.className = "rkb-day";
        d0.dataset.day = new Date().toDateString();
        d0.textContent = dayLabel(Date.now() / 1000);
        surface.thread.appendChild(d0);
        surface.lastDay = new Date().toDateString();
      }
      surface.thread.appendChild(wrap);
      surface.nodes[id] = wrap;
      surface.messages.push({ kind: "message", messageId: id, seq: Number.MAX_SAFE_INTEGER,
        streaming: true });
      surface.empty.hidden = true;
      // Q03：新气泡本身就把内容撑高了，而真正的文字要等下一帧才写——所以先按**事件进来时**
      // 的钉底状态滚一次（`onChatEvent` 刚读过）；否则下一帧会把这 60px 算成「用户滚上去了」。
      scrollToBottomIfPinned(surface, false);
      node = wrap;
    }
    var body = node.querySelector(".rkb-text");
    if (!body) { return; }
    // U08 D9：流式到的那一刻还没有服务端模型，所以先把 marker 形状的尾巴藏起来再显示；
    // `finishAssistant` 会用 `message.bodyModel` 整段重画，届时 chip 由服务端决定。
    //
    // Q03：**每个 delta 不再各写一次 DOM**。实测（docs/design/issues/Q03-performance.md）一次
    // 60 KB 的回复里 3 000 个 delta 会产生 8 个 60–70 ms 的主线程任务，并把输入延迟推到
    // 144 ms——因为每个 delta 都重算整段守卫文本、写一次 textContent、再读一次 `scrollHeight`
    // 强制布局。现在只把新文本累进缓冲区，**每帧**（rAF）合并写一次、钉一次底；语义不变：
    // 缓冲的仍是整段文本，`finishAssistant` 仍整段交给服务端模型。
    // 每个 delta 只**入队**，不拼接：`buffer + delta` 是 O(已收文本)，3 000 次就是一串二次方拷贝
    // （Q03 实测剩余的两个 50 ms 级任务就是它）。真正的拼接与守卫每帧一次（`flushStreamDeltas`）。
    // U29：Q03 把「首次 delta 时 `__u08Buffer = buffer`」改成了只入队 chunks，却留下了
    // `flushStreamDeltas` 的 `__u08Buffer === undefined → 跳过` 守卫——于是开启流式时气泡
    // 在 done 之前**一个字都不画**（回归）。首帧在这里初始化空缓冲，守卫恢复成它本来的意思：
    // 「done 已接管（null）就跳过」。`test_u29_chat_prefs.py` 的流式开启用例钉住这一点。
    if (node.__u08Buffer === undefined) { node.__u08Buffer = ""; }
    node.__u08Chunks = node.__u08Chunks || [];
    node.__u08Chunks.push(String(data.delta || ""));
    surface.__deltaDirty = surface.__deltaDirty || [];
    if (surface.__deltaDirty.indexOf(node) < 0) { surface.__deltaDirty.push(node); }
    if (!surface.__deltaFrame) {
      surface.__deltaFrame = requestFrame(function () {
        surface.__deltaFrame = 0;
        flushStreamDeltas(surface);
      });
    }
  }

  // rAF 优先（一帧一次写）；没有 rAF 的环境退回 16 ms 定时器，语义相同。
  var requestFrame = typeof window.requestAnimationFrame === "function"
    ? function (fn) { return window.requestAnimationFrame(fn); }
    : function (fn) { return window.setTimeout(fn, 16); };
  var cancelFrame = typeof window.cancelAnimationFrame === "function"
    ? function (handle) { window.cancelAnimationFrame(handle); }
    : function (handle) { window.clearTimeout(handle); };

  // 把这一帧攒下的 delta 写进各自的气泡，然后**只钉一次底**（每帧一次布局，而不是每个 delta）。
  function flushStreamDeltas(surface) {
    var dirty = surface.__deltaDirty || [];
    surface.__deltaDirty = [];
    // 只处理**还没被 done 接管**的节点（`finishAssistant` 把缓冲区置 null 之后这一帧就没事做了）。
    var live = [];
    for (var i = 0; i < dirty.length; i++) {
      var node = dirty[i];
      if (!node || node.__u08Buffer === undefined || node.__u08Buffer === null) { continue; }
      if (!node.__u08Chunks || !node.__u08Chunks.length) { continue; }
      var body = node.querySelector(".rkb-text");
      if (!body) { continue; }
      live.push([node, body]);
    }
    if (!live.length) { return; }        // 没有新内容就不碰滚动位置（否则会把「不贴底」写成状态）
    // 钉底状态由 `onChatEvent` 在**每个事件进来时**刷新（与 Q03 之前完全一致：那时内容还没长高）。
    // 这里不再二次判定——写在判定之后会把刚长高的距离算进去，永远判定「不贴底」。
    for (var j = 0; j < live.length; j++) {
      var target = live[j][0];
      var host = live[j][1];
      var chunks = target.__u08Chunks || [];
      target.__u08Chunks = [];
      target.__u08Buffer = String(target.__u08Buffer || "") + chunks.join("");
      var last = host.lastChild;
      if (!last || last.nodeType !== 3) {
        last = document.createTextNode("");
        host.appendChild(last);
      }
      last.data = streamSurfaceText(target.__u08Buffer);
    }
    scrollToBottomIfPinned(surface, false);
  }

  function finishAssistant(surface, data) {
    var msg = data.message;
    if (!msg || !msg.messageId) { return; }
    var id = String(msg.messageId);
    var node = surface.nodes[id];
    if (!node) {
      // U29 D3：流式关闭（或错过了 delta）时走这里：done 是这条消息第一次也是唯一一次上屏。
      // 渲染走与历史相同的 `renderMessage` → `renderBodyModel`；同时推进 lastSeq——以前这个
      // 分支不推进，重连后的 thread.read(afterSeq) 会重读已经渲染过的消息。
      renderMessage(surface, msg, false);
      surface.lastSeq = Math.max(surface.lastSeq, Number(msg.seq) || 0);
      scrollToBottomIfPinned(surface, false);
      return;
    }
    node.__u08Buffer = null;             // U08 D9：服务端模型接管，流式缓冲区退休
    node.__u08Chunks = null;             // 同一时刻：排队的 delta 一并丢掉（done 之后不再追加）
    var body = node.querySelector(".rkb-text");
    if (body) {
      body.textContent = "";
      renderBodyModel(body, msg.bodyModel, String(msg.body || ""), { markdown: true });
    }
    for (var i = 0; i < surface.messages.length; i++) {
      if (surface.messages[i].messageId === id) {
        surface.messages[i].seq = Number(msg.seq) || surface.messages[i].seq;
        surface.messages[i].streaming = false;
      }
    }
    surface.lastSeq = Math.max(surface.lastSeq, Number(msg.seq) || 0);
    scrollToBottomIfPinned(surface, false);
  }

  function onToolEvent(surface, topic, data) {
    var callId = String(data.callId || "");
    var name = String(data.name || "");
    if (topic === "agent.tool.started") {
      toolRowFor(surface, data);
    }
    if (topic === "agent.tool.done" || topic === "agent.tool.updated") {
      // U24 §2 D1：#被拒绝的调用**没有** `tool.started`（R05 D7：它从来没开始过），所以行在这里
      // 补出来。以前这里 `if (!entry) return;` —— 于是页面对一次政策拒绝的如实呈现就是
      // "什么都不画"，用户只看到模型在道歉。
      var r = toolRowFor(surface, data);
      if (!r) { return; }
      var result = r.querySelector(".res");
      var state = String(data.state || "ok");
      var kind = toolRowKind(state);
      if (result) {
        result.textContent = TOOL_STATE_TEXT[kind] || state;
        result.className = toolRowClass(kind);
      }
      paintToolRowNote(surface, r, kind, data);
      // 工具输出被内核截断时，行上挂一个明确的标记（U02-S22：不靠"整页自由滚动"表达截断）
      if (topic === "agent.tool.done" && data.result
          && typeof data.result === "object" && data.result.truncated === true) {
        var mark = document.createElement("span");
        mark.className = "rkb-trunc";
        mark.textContent = "已截断";
        r.appendChild(mark);
      }
      if (topic === "agent.tool.done" && name === "git.diff") { renderDiffCard(surface, data); }
    }
    scrollToBottomIfPinned(surface, false);
  }

  /** U24 §2 D1：一次调用的行**只在需要时建一次**，`started` 与 `done` 走同一条路。 */
  function toolRowFor(surface, data) {
    var callId = String(data.callId || "");
    var name = String(data.name || "");
    var entry = surface.entries["tool:" + callId];
    if (entry) {
      for (var ri = 0; ri < entry.body.children.length; ri++) {
        if (entry.body.children[ri].dataset.callId === callId) {
          return entry.body.children[ri];
        }
      }
    }
    var card = toolCardForRun(surface, data.runId);
    var row = document.createElement("div");
    row.className = "rkb-act-row";
    row.dataset.callId = callId;
    var ic = document.createElement("span");
    ic.className = "ic";
    ic.textContent = toolGlyph(name);
    var label = document.createElement("span");
    var code = document.createElement("code");
    code.textContent = name;
    label.appendChild(document.createTextNode(toolLabel(name, data.input) ? "" : "调用 "));
    label.appendChild(code);
    var args = toolLabel(name, data.input);
    if (args) {
      label.appendChild(document.createTextNode(" "));
      var argsCode = document.createElement("code");
      argsCode.textContent = args;
      label.appendChild(argsCode);
    }
    var res = document.createElement("span");
    res.className = "res run";
    res.textContent = TOOL_STATE_TEXT.running;
    row.appendChild(ic);
    row.appendChild(label);
    row.appendChild(res);
    card.body.appendChild(row);
    card.count.textContent = String(card.body.children.length) + " 个";
    surface.entries["tool:" + callId] = card;
    return row;
  }

  /** 行的第二句话：拒绝 → 原因 + 模式 + 下一步；失败 → 工具自己的那行错；其余不占位。 */
  function paintToolRowNote(surface, row, kind, data) {
    var text = "";
    if (kind === "denied") {
      text = "内核的审批门拒绝了这次调用，工具本身没有报错。"
        + " " + toolDenialNote(approvalModeForRun(surface, data.runId));
    } else if (kind === "error") {
      text = toolErrorLine(data);
    }
    var note = row.querySelector(".rkb-act-note");
    if (!text) {
      if (note) { note.parentNode.removeChild(note); }
      row.classList.remove("wrapped");
      return;
    }
    row.classList.add("wrapped");
    if (!note) {
      note = document.createElement("span");
      note.className = "rkb-act-note";
      row.appendChild(note);
    }
    note.textContent = text;
  }

  function toolErrorLine(data) {
    // 工具自己的错误文本：`result.error`（loop 的拒绝/异常路径）或 `output`（执行器的输出）。
    var raw = "";
    if (data && data.result && typeof data.result === "object"
        && typeof data.result.error === "string") { raw = data.result.error; }
    if (!raw && data && typeof data.output === "string") { raw = data.output; }
    var line = String(raw || "").split("\\n")[0].trim();
    if (!line) { return ""; }
    return line.length > 200 ? line.slice(0, 200) + "…" : line;
  }

  /** 这个 run 的 Bot 的审批模式（页面已知的那一份）；查不到返回 `""`，绝不猜。 */
  function approvalModeForRun(surface, runId) {
    var id = String(runId || "");
    var botId = id && surface.runBots ? String(surface.runBots[id] || "") : "";
    if (!botId && surface.kind === "bot") { botId = String(surface.targetId || ""); }
    var bot = botId ? botById(botId) : null;
    return bot ? String(bot.approvalMode || "") : "";
  }

  /** U24 §2 D1：回合没了，还停在「运行中」的行由终态接管（`tool.done` 不会来，R07 A1）。 */
  function settleOpenToolRows(surface, runId, state) {
    var card = findByData(surface.thread, "run", String(runId || ""), ".rkb-act");
    if (!card) { return; }
    var rows = card.querySelectorAll(".rkb-act-row");
    for (var i = 0; i < rows.length; i++) {
      var res = rows[i].querySelector(".res");
      if (!res || !res.classList.contains("run")) { continue; }
      var kind = toolRowKind(state);
      res.textContent = TOOL_STATE_TEXT[kind] || TOOL_STATE_TEXT.cancelled;
      res.className = toolRowClass(kind);
    }
  }

  // 按 `dataset` 找元素：`runId` / `approvalId` 里带 `/`（R05 的 "run/call" 形状），拼进
  // CSS 选择器就得转义；直接扫一遍子节点更稳，也不会因为转义写错而静默返回 null。
  function findByData(host, key, value, selector) {
    var nodes = host.querySelectorAll(selector);
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].dataset && nodes[i].dataset[key] === value) { return nodes[i]; }
    }
    return null;
  }

  function toolCardForRun(surface, runId) {
    var existing = findByData(surface.thread, "run", String(runId || ""), ".rkb-act");
    if (existing) {
      return { root: existing, body: existing.querySelector(".rkb-act-b"),
        count: existing.querySelector(".sp") };
    }
    var root = document.createElement("div");
    root.className = "rkb-act";
    root.dataset.run = String(runId || "");
    var head = document.createElement("div");
    head.className = "rkb-act-h";
    head.textContent = "工具调用";
    var sp = document.createElement("span");
    sp.className = "sp";
    sp.textContent = "0 个";
    head.appendChild(sp);
    var body = document.createElement("div");
    body.className = "rkb-act-b";
    root.appendChild(head);
    root.appendChild(body);
    surface.thread.appendChild(root);
    return { root: root, body: body, count: sp };
  }

  // ---- 差异卡（规格 D2）：只从**真实的** git.diff 工具结果里取补丁 ----
  function renderDiffCard(surface, data) {
    // 补丁文本来自工具结果。D04 现在的 `agent.tool.done` 只带结构化 `result`（`exit_code` /
    // `truncated`），**没有** `output`；07 §4.14.2 的载荷允许 `output`，所以这里先按
    // `output` / `result.content` 两种形状读，缺文本就不画卡（不摆假 diff）——规格 §8 登记了
    // 这个帧缺口（U02-S08 因此仍是 todo）。
    var patch = "";
    if (data && typeof data.output === "string" && data.output) { patch = data.output; }
    var result = data && data.result && typeof data.result === "object" ? data.result : null;
    if (!patch && result && typeof result.content === "string") { patch = result.content; }
    if (!patch) { return; }
    var card = findByData(surface.thread, "run", String(data.runId || ""), ".rkb-diff");
    if (card) { return; }
    var wrap = document.createElement("div");
    wrap.className = "rkb-diff";
    wrap.dataset.run = String(data.runId || "");
    var head = document.createElement("div");
    head.className = "rkb-diff-h";
    head.textContent = diffFileOf(patch);
    var stat = document.createElement("span");
    stat.className = "stat";
    stat.textContent = diffStatOf(patch);
    head.appendChild(stat);
    var pre = document.createElement("pre");
    var lines = patch.split("\\n");
    var cap = Math.min(lines.length, 200);            // 大补丁截断，不把整页拖长
    for (var i = 0; i < cap; i++) {
      var line = lines[i];
      var span = document.createElement("span");
      span.className = "l" + (line.indexOf("@@") === 0 ? " hunk"
        : (line.charAt(0) === "+" ? " add" : (line.charAt(0) === "-" ? " del" : "")));
      span.textContent = line;
      pre.appendChild(span);
    }
    if (lines.length > cap) {
      var more = document.createElement("span");
      more.className = "rkb-trunc";
      more.textContent = "已截断（" + lines.length + " 行中的前 " + cap + " 行）";
      pre.appendChild(more);
    }
    wrap.appendChild(head);
    wrap.appendChild(pre);
    surface.thread.appendChild(wrap);
  }
  function diffFileOf(patch) {
    var lines = String(patch).split("\\n");
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].indexOf("+++ ") === 0) { return lines[i].slice(4).replace(/^b\\//, ""); }
    }
    return "补丁";
  }
  function diffStatOf(patch) {
    var plus = 0, minus = 0;
    var lines = String(patch).split("\\n");
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].charAt(0) === "+" && lines[i].indexOf("+++") !== 0) { plus += 1; }
      if (lines[i].charAt(0) === "-" && lines[i].indexOf("---") !== 0) { minus += 1; }
    }
    return "+" + plus + " −" + minus;
  }

  // ---- 审批卡（规格 §7 D-b）：真实的 approval.requested → run.approve ----
  /** U05-S20 §2：卡片的入口只由载荷里两个**真实**字段决定。
   *
   * 纯函数（不碰 DOM），所以「三种状态选哪个入口」可以被单独钉住：`submissionId` → 那一单；
   * 只有 `repoId` → 仓库的提交列表；两者都没有 → `null`（**不画按钮**，一张带死链接的审批卡
   * 比没有链接更糟）。只有 id 没有 repo 的载荷也不给入口——导航必须先选中仓库，而它不在
   * 载荷里出现时，页面无从知道该选哪个（生产者保证 id 必有 repo，见 U05s20 §1）。
   */
  function approvalNavTarget(data) {
    var submissionId = data && data.submissionId ? String(data.submissionId) : "";
    var repoId = data && data.repoId ? String(data.repoId) : "";
    if (submissionId && repoId) {
      return { kind: "submission", submissionId: submissionId, repoId: repoId };
    }
    if (repoId) { return { kind: "repo", submissionId: "", repoId: repoId }; }
    return null;
  }

  /** U05-S20 §3：从聊天进提交页——只复用页面**已有**的入口，不新增第二套路由。
   *
   * 1) 左栏仓库行 click → `selectRail("repo", id)`：选中仓库、主区切到 `view-repo` 的唯一入口
   *    （`data-rail-repo-id` 是行自己的 id，按值找而不是拼选择器，id 里出现引号也不会拐到别处）；
   * 2) `u05Open(submissionId)`：提交页自己的打开函数（冷启动深链 `?submission=` 用的也是它）；
   * 3) 仓库级入口 = `applyRepoTab("pulls")`：提交行的列表（U05 §2 D1 的 Pull requests 子页）。
   */
  function chatOpenSubmissionTarget(repoId, submissionId) {
    var rows = document.querySelectorAll("#rail-repos-list .crepo");
    var row = null;
    for (var i = 0; i < rows.length; i++) {
      if (String(rows[i].dataset.railRepoId || "") === String(repoId || "")) {
        row = rows[i];
        break;
      }
    }
    if (!row) {
      toast("这个仓库不在左栏名册里，提交页打不开");
      return false;
    }
    row.click();               // 选中仓库 = 切到 view-repo；不做整页跳转，线程状态留在原地
    if (submissionId) { u05Open(String(submissionId)); }
    else { applyRepoTab("pulls"); }
    return true;
  }

  function renderApproval(surface, data) {
    var id = String(data.approvalId || "");
    if (!id) { return; }
    var card = findByData(surface.thread, "approval", id, ".rkb-approval");
    if (card) { return; }
    var wrap = document.createElement("div");
    wrap.className = "rkb-approval";
    wrap.dataset.approval = id;
    wrap.dataset.run = String(data.runId || "");
    var top = document.createElement("div");
    top.className = "top";
    var tag = document.createElement("span");
    tag.className = "rkb-tag wait";
    tag.textContent = "待批";
    top.appendChild(tag);
    top.appendChild(document.createTextNode("运行请求审批"));
    var title = document.createElement("div");
    title.className = "title";
    title.textContent = String(data.tool || "工具调用");
    var meta = document.createElement("div");
    meta.className = "meta";
    var tool = String(data.tool || "工具调用");
    // U16：这一句由**页面**写（中文），因为界面是中文；帧里的 `question` 是给机器看的英文句子
    // （R05 D9 只规定它的内容：工具 + 风险），原样上屏会让一整块中文界面里突然冒出英文。
    if (data.tool) {
      meta.textContent = "这个回合请求执行 " + tool + "，需要你确认"
        + (data.risk ? "（风险：" + String(data.risk) + "）" : "");
    } else {
      meta.textContent = String(data.question || "");
    }
    var acts = document.createElement("div");
    acts.className = "acts";
    var navTarget = approvalNavTarget(data);
    if (navTarget) {
      var link = document.createElement("button");
      link.type = "button";
      link.className = "rkb-pillbtn";
      link.dataset.approvalNav = navTarget.kind;
      if (navTarget.kind === "submission") {
        link.dataset.submissionId = navTarget.submissionId;
      } else {
        link.dataset.repoId = navTarget.repoId;
      }
      link.textContent = navTarget.kind === "submission" ? "查看提交" : "查看提交列表";
      link.title = navTarget.kind === "submission"
        ? "打开提交 " + navTarget.submissionId + " 的评审页"
        : "打开这个仓库的提交列表（Pull requests）";
      link.addEventListener("click", function () {
        chatOpenSubmissionTarget(navTarget.repoId, navTarget.submissionId);
      });
      acts.appendChild(link);
    }
    var allow = document.createElement("button");
    allow.type = "button";
    allow.className = "rkb-pillbtn primary";
    allow.textContent = "允许";
    var spacer = document.createElement("span");
    spacer.className = "spacer";
    var deny = document.createElement("button");
    deny.type = "button";
    deny.className = "rkb-pillbtn";
    deny.textContent = "拒绝";
    // U17：内核**早就**支持 `scope:"run"`（`run_allows`：本回合后续同类调用不再问），
    // 但卡片从来没送过这个字段，于是每一次 exec.run 都要点一遍「允许」。这是"审批太繁琐"的
    // 真正来源——不是规则太严，是界面只给了最啰嗦的那个答案。
    var always = document.createElement("button");
    always.type = "button";
    always.className = "rkb-pillbtn";
    always.textContent = "本回合不再问";
    always.title = data.tool ? ("这个回合里后续的 " + String(data.tool) + " 调用不再询问")
      : "这个回合里后续同类调用不再询问";
    var decide = function (decision, scope) {
      allow.disabled = true;
      deny.disabled = true;
      always.disabled = true;
      var params = { runId: String(data.runId || ""), approvalId: id, decision: decision };
      if (scope) { params.scope = scope; }
      request("run.approve", params, function (err) {
        if (err) {
          allow.disabled = false;
          deny.disabled = false;
          always.disabled = false;
          appendSystemChip(surface, "审批没有送出去：" + errorText(err), true);
        }
      });
    };
    allow.addEventListener("click", function () { decide("allow"); });
    always.addEventListener("click", function () { decide("allow", "run"); });
    deny.addEventListener("click", function () { decide("deny"); });
    acts.appendChild(allow);
    acts.appendChild(always);
    acts.appendChild(spacer);
    acts.appendChild(deny);
    wrap.appendChild(top);
    wrap.appendChild(title);
    wrap.appendChild(meta);
    if (navTarget) {
      // U05-S20 §2.1：审批批的是**这次工具调用**；提交的评审结论是另一张表、另一个动作。
      // 卡片必须说清自己说的是哪件事，不能把两个决定画成同一个。
      var scope = document.createElement("div");
      scope.className = "meta";
      scope.dataset.approvalScope = navTarget.kind;
      scope.textContent = navTarget.kind === "submission"
        ? "这是工具调用的审批；提交 #"
          + navTarget.submissionId.replace(/^sub_/i, "").slice(0, 6)
          + " 的评审结论在提交页。"
        : "这是工具调用的审批；这个仓库的提交列表在 Pull requests。";
      wrap.appendChild(scope);
    }
    wrap.appendChild(acts);
    surface.thread.appendChild(wrap);
    scrollToBottomIfPinned(surface, false);
  }

  /** U05-S20：收走三颗**决策**按钮，保留「查看提交」入口。
   *
   * 决策之后卡片的入口仍然有意义（用户刚批完，正要看这一单的评审），所以结算与「已失效」
   * 都只清决策按钮，不清导航。 */
  function clearApprovalDecisions(card) {
    var acts = card.querySelector(".acts");
    if (!acts) { return; }
    var buttons = acts.querySelectorAll(".rkb-pillbtn");
    for (var i = 0; i < buttons.length; i++) {
      if (!buttons[i].dataset.approvalNav) { buttons[i].parentNode.removeChild(buttons[i]); }
    }
  }

  function settleApproval(surface, data) {
    var id = String(data.approvalId || "");
    var card = findByData(surface.thread, "approval", id, ".rkb-approval");
    if (!card) { return; }
    card.classList.add("settled");
    // U24 §2 D3：决策的那一刻就是这一行的时间（帧里没有时间戳，到达时间是我们知道的最近事实）。
    card.dataset.at = String(Date.now() / 1000);
    var tag = card.querySelector(".rkb-tag");
    if (tag) {
      tag.className = "rkb-tag " + (data.decision === "allow" ? "ok" : "mut");
      tag.textContent = data.decision === "allow" ? "已允许" : "已拒绝";
    }
    clearApprovalDecisions(card);
    var meta = card.querySelector(".meta");
    var decisionText = (data.decision === "allow" ? "允许" : "拒绝")
      + (data.scope === "run" ? "（本回合）" : "（这一次）");
    if (meta) {
      meta.textContent = "决定：" + decisionText;
    }
    collapseApproval(card, {
      tone: data.decision === "allow" ? "ok" : "mut",
      label: data.decision === "allow" ? "已允许" : "已拒绝",
      middle: decisionText,
      at: card.dataset.at
    });
  }

  /** U24 §2 D3：把一张**结算过**的审批卡收成一行（决策与失效走同一条路）。
   *
   * 三件事必须同时成立：
   * 1. **不删**——原卡正文（标题 / meta / 查看提交入口）搬进 `.cbody`，点一行就能展开：
   *    "这里曾经问过 fs.write" 是信息，不是垃圾；
   * 2. **不比活卡大**——一行 `tag · 工具 · 决定/原因 · 时间`，高度按 8px/12px 的内边距算；
   * 3. **不说没有的事**——重放出来的卡拿不到审批结论（`approval.resolved` 不是持久事件），
   *    所以它写「已失效」+ 原因，**不写**「已允许」。
   */
  function collapseApproval(card, view) {
    if (!card || card.classList.contains("compact")) { return; }
    var tool = card.querySelector(".title");
    var toolName = tool ? String(tool.textContent || "") : "";
    var body = document.createElement("div");
    body.className = "cbody";
    while (card.firstChild) { body.appendChild(card.firstChild); }
    var head = document.createElement("button");
    head.type = "button";
    head.className = "ctop";
    head.dataset.approvalToggle = "1";
    head.setAttribute("aria-expanded", "false");
    var tag = document.createElement("span");
    tag.className = "rkb-tag " + String(view.tone || "mut");
    tag.textContent = String(view.label || "");
    var who = document.createElement("span");
    who.className = "ctool";
    who.textContent = toolName || "工具调用";
    var middle = document.createElement("span");
    middle.className = "cmid";
    middle.textContent = String(view.middle || "");
    var when = document.createElement("span");
    when.className = "cwhen";
    when.textContent = approvalWhenText(view.at);
    var chev = document.createElement("span");
    chev.className = "chev";
    chev.textContent = "›";
    chev.setAttribute("aria-hidden", "true");
    head.appendChild(tag);
    head.appendChild(who);
    if (middle.textContent) { head.appendChild(middle); }
    if (when.textContent) { head.appendChild(when); }
    head.appendChild(chev);
    head.title = "点一下展开这条已结算的审批（" + String(view.label || "") + "）";
    head.addEventListener("click", function () {
      var open = card.classList.toggle("open");
      head.setAttribute("aria-expanded", open ? "true" : "false");
    });
    card.appendChild(head);
    card.appendChild(body);
    card.classList.add("settled", "compact");
  }

  /** U17：一个回合结束时，它名下的审批卡就不能再显示「待批」。
   *
   * 内核重启后那条 `waiting_approval` 会被启动清扫标成 `interrupted`，但卡片是从事件历史重画的
   * —— 于是屏幕上留着一张**按钮活着、点了没反应**的审批卡（U16 实测到的正是这一幕）。
   * 回合的终态是权威：卡片的按钮必须跟着它失效。 */
  function expireApprovalsForRun(surface, runId, reason) {
    if (!surface || !runId) { return; }
    var cards = surface.thread.querySelectorAll('.rkb-approval[data-run="' + runId + '"]');
    for (var i = 0; i < cards.length; i++) {
      var card = cards[i];
      if (card.classList.contains("settled") && card.classList.contains("compact")) { continue; }
      card.classList.add("settled");
      var tag = card.querySelector(".rkb-tag");
      if (tag) { tag.className = "rkb-tag mut"; tag.textContent = "已失效"; }
      clearApprovalDecisions(card);
      var meta = card.querySelector(".meta");
      var why = reason || "这个回合已经结束，这条审批不再有效";
      if (meta) { meta.textContent = why; }
      // U24 §2 D3：失效也是结算——同样收成一行。时间用**这张卡的 ask 时刻**（重放给了
      // `createdAt`），没有就留空，不拿"刚刚"冒充。
      collapseApproval(card, {
        tone: "mut", label: "已失效", middle: why, at: card.dataset.at
      });
    }
  }

  function onRunUpdated(surface, data) {
    var state = String(data.state || "");
    if (RUN_ACTIVE_STATES[state]) {
      trackRun(surface, String(data.runId || ""), state);
      if (data.runId) { surface.runId = String(data.runId); }
      var many = runningCount(surface) > 1;
      setChatStatus(surface,
        state === "waiting_approval" ? "waiting_approval" : (many ? "running_many" : "running"),
        runOrdinalFor(surface), runningCount(surface));
      syncChatComposer(surface);
      return;
    }
    // 终态：这个 run 离开活跃集合；**全部**结束才算"停了"（规格 D6：由内核说了算）
    trackRun(surface, String(data.runId || ""), state);
    var wasStopping = surface.stopping;
    if (runningCount(surface) > 0) {
      // 广播里还有别的 Bot 在答：状态跟着剩下的人走，输入条保持"停止"而不是"发送"。
      setChatStatus(surface, "running_many", runOrdinalFor(surface), runningCount(surface));
      syncChatComposer(surface);
      return;
    }
    surface.running = false;
    surface.stopping = false;
    if (state === "failed") {
      setChatStatus(surface, "failed", null);
      settleOpenToolRows(surface, String(data.runId || ""), "interrupted");
      expireApprovalsForRun(surface, String(data.runId || ""), "这个回合失败了，这条审批不再有效");
      var code = data.errorCode ? String(data.errorCode) : "";
      surface.failedRunId = data.runId ? String(data.runId) : null;   // D9：重试控件要它
      renderRunFailure(surface, code, surface.failedRunId);
    } else if (state === "cancelled") {
      setChatStatus(surface, "cancelled", null);
      // U24 §2 D1：被停掉的那次调用不会再有 tool.done（R07 A1），行不能永远停「运行中」。
      settleOpenToolRows(surface, String(data.runId || ""), "cancelled");
      appendSystemChip(surface, "已停止当前回合 · 工作流与排队消息保留", false);
    } else if (state === "interrupted") {
      setChatStatus(surface, "interrupted", null);
      settleOpenToolRows(surface, String(data.runId || ""), "interrupted");
      appendSystemChip(surface, "上次运行被中断（内核重启过）", true);
      expireApprovalsForRun(surface, String(data.runId || ""),
        "内核重启过，这个回合已被中断，这条审批不再有效");
    } else {
      setChatStatus(surface, "idle", null);
    }
    if (wasStopping) { /* 停止请求已被内核以终态确认，不再重复提示 */ }
    // U03 D8：终态后的排队规则。用户主动停止 → 保留（不自动发）；其余终态 → 发队头。
    if (state === "cancelled") { markQueueHeld(surface); }
    else { flushQueue(surface); }
    syncChatComposer(surface);
    scrollToBottomIfPinned(surface, false);
  }

  // ---- 断线重连补齐（规格 D8 / U02-S19 的反面：B7 断连期间漏消息） ----
  function resyncChat(surface) {
    if (!socket || socket.readyState !== 1) { return; }
    if (!surface.threadId) { loadChat(surface); return; }
    subscribeThread(surface.threadId);
    var wall = Date.now() + 15000;
    var pull = function () {
      request("thread.read", { threadId: surface.threadId, afterSeq: surface.lastSeq,
        limit: CHAT_PAGE }, function (err, data) {
        if (err || !data) { return; }
        var rows = Array.isArray(data.messages) ? data.messages : [];
        for (var i = 0; i < rows.length; i++) {
          var row = rows[i];
          var seq = Number(row.seq) || 0;
          if (seq <= surface.lastSeq) { continue; }        // 幂等：重复的一页不重复插入
          if (surface.nodes[String(row.messageId)]) {
            surface.lastSeq = Math.max(surface.lastSeq, seq);
            continue;
          }
          renderMessage(surface, row, false);
          if (surface.nodes[String(row.messageId)]) {
            surface.lastSeq = Math.max(surface.lastSeq, seq);
            continue;
          }
        }
        if (rows.length) {
          surface.empty.hidden = true;
          scrollToBottomIfPinned(surface, false);
          syncChatComposer(surface);
        }
        if (data.hasMore === true && Date.now() < wall) { pull(); }
      });
    };
    pull();
  }

  // ---- 验收接缝（只读/只用于模拟断网，不改产品行为） ----
  // 验收要看「重连按 seq 补齐」就得能在同一个页面里造出断线：点「重连」不会断 WS，所以这里
  // 暴露一个 close 钩子；`__u02ThreadId` 让验收的第二条连接写进**同一个**会话。
  window.__u02Drop = function () {
    if (socket) {
      try { socket.onclose = null; socket.onerror = null; socket.close(); } catch (e) { /* 已关 */ }
      fail();
    }
  };
  function publishThreadHook() {
    window.__u02ThreadId = chatSurface ? chatSurface.threadId : null;
    window.__u02Surface = chatSurface ? chatSurface.kind : null;
  }

  // ---- 表面事件接线（一次，不随会话切换重复绑） ----
  (function wireChatSurfaces() {
    function bindSurface(surface) {
      surface.input.addEventListener("input", function () {
        applyCaretDelta(surface);                 // U03 D2：chip 的锚点跟着文本编辑走
        surface.draft = surface.input.value;
        syncMentionTrigger(surface);              // U03 D3：`@query` → 候选面板
        autosizeInput(surface);
        syncChatComposer(surface);
      });
      // U03 的键盘规则先注册：命中候选面板/空输入框退格时用 stopImmediatePropagation 吃掉事件，
      // 下面的「回车发送」就不会也执行（不然选人同时会把半截消息发出去）。
      surface.input.addEventListener("keydown", function (ev) {
        if (ev.isComposing) { return; }
        var open = surface.pick && !surface.pick.hidden;
        if (ev.key === "Escape" && open) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          closeMentionPicker(surface);           // D3：Esc 只关面板，不插入（已输入的文字保留）
          return;
        }
        if (open && (ev.key === "ArrowDown" || ev.key === "ArrowUp")) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          var rows = pickerVisibleRows(surface);
          if (!rows.length) { return; }
          surface.pickIndex = ev.key === "ArrowDown"
            ? (surface.pickIndex + 1) % rows.length
            : (surface.pickIndex <= 0 ? rows.length - 1 : surface.pickIndex - 1);
          highlightPickerRow(surface);
          return;
        }
        if (open && (ev.key === "Enter" || ev.key === "Tab")) {
          var list = pickerVisibleRows(surface);
          var chosen = surface.pickIndex >= 0 && list[surface.pickIndex]
            ? list[surface.pickIndex] : (list.length ? list[0] : null);
          if (chosen) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            chosen.click();                      // 插入走同一个入口（含 10 个上限的诚实拒绝）
          }
          return;
        }
        if (ev.key === "Backspace" && !surface.input.value && surface.mentions.length
            && (surface.input.selectionStart === 0
              || surface.input.selectionStart === surface.input.selectionEnd)) {
          // D2：chip 是**一个整 token** —— 空输入框里退格删掉最后一个 chip，不partial 编辑
          ev.preventDefault();
          ev.stopImmediatePropagation();
          surface.mentions.pop();
          renderMentionChips(surface);
          syncChatComposer(surface);
          return;
        }
      });
      surface.input.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" || ev.isComposing) { return; }
        if (ev.shiftKey) { return; }                    // Shift+Enter = 换行（U02-S15）
        ev.preventDefault();
        if (surface.running && !surface.input.value.trim()) { stopChatRun(surface); return; }
        sendChatMessage(surface);
      });
      surface.send.addEventListener("click", function () {
        if (surface.send.classList.contains("stop")) { stopChatRun(surface); return; }
        sendChatMessage(surface);
      });
      // U03 D3：面板关闭的三个入口——点外面、输入框失焦、Esc（Esc 在 keydown 里）。
      // `mousedown` 的 preventDefault 让面板内的点击不会先把焦点丢回 body（否则 click 打空）。
      if (surface.pick) {
        surface.pick.addEventListener("mousedown", function (ev) { ev.preventDefault(); });
        document.addEventListener("click", function (ev) {
          if (surface.pick.hidden) { return; }
          if (surface.pick.contains(ev.target) || ev.target === surface.input) { return; }
          closeMentionPicker(surface);
        });
      }
      surface.input.addEventListener("blur", function () { closeMentionPicker(surface); });
      var jumpBtn = surface.jump.querySelector("button");
      if (jumpBtn) {
        jumpBtn.addEventListener("click", function () {
          surface.pinned = true;
          surface.thread.scrollTop = surface.thread.scrollHeight;
          surface.jump.hidden = true;
        });
      }
      surface.thread.addEventListener("scroll", function () {
        var pinned = isPinned(surface);
        if (pinned === surface.pinned) { return; }
        surface.pinned = pinned;
        surface.jump.hidden = pinned;
      });
      syncChatComposer(surface);
    }
    bindSurface(chatSurfaces.bot);
    bindSurface(chatSurfaces.group);
    bindSurface(chatSurfaces.repo);

    // 右栏 tabs：`.on` 是唯一的显隐开关（规格 D9）
    var tabs = document.querySelectorAll("#bot-tabs .rkb-tab");
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].addEventListener("click", function () {
        for (var j = 0; j < tabs.length; j++) {
          var on = tabs[j] === this;
          tabs[j].classList.toggle("on", on);
          if (on) { tabs[j].setAttribute("aria-current", "page"); }
          else { tabs[j].removeAttribute("aria-current"); }
        }
        var panes = document.querySelectorAll("#bot-panel .rkb-pane");
        for (var k = 0; k < panes.length; k++) {
          panes[k].classList.toggle("on", panes[k].dataset.rpane === this.dataset.rtab);
        }
        if (chatSurface && chatSurface.kind === "bot") { renderBotPanel(chatSurface); }
      });
    }
  }());

  // ---- 右栏内容（规格 D9）：有帧就用真数据，没帧就说清楚 ----
  function panelCard(host, title, sub) {
    var card = document.createElement("div");
    card.className = "rkb-card";
    var head = document.createElement("div");
    head.className = "rkb-card-h";
    head.textContent = title;
    if (sub) {
      var s = document.createElement("span");
      s.className = "subc";
      s.textContent = sub;
      head.appendChild(s);
    }
    var body = document.createElement("div");
    body.className = "rkb-card-b";
    card.appendChild(head);
    card.appendChild(body);
    host.appendChild(card);
    return body;
  }
  function kvRow(host, key, value) {
    var row = document.createElement("div");
    row.className = "rkb-kv";
    var k = document.createElement("span");
    k.className = "k";
    k.textContent = key;
    var v = document.createElement("span");
    v.className = "v";
    v.textContent = String(value);
    row.appendChild(k);
    row.appendChild(v);
    host.appendChild(row);
    return row;
  }
  function emptyCard(host, title, body) {
    var box = document.createElement("div");
    box.className = "rkb-empty";
    if (title) {
      var t = document.createElement("div");
      t.className = "t2";
      t.textContent = title;
      box.appendChild(t);
    }
    box.appendChild(document.createTextNode(body));
    host.appendChild(box);
    return box;
  }

  function renderBotPanel(surface) {
    if (!surface || surface.kind !== "bot") { return; }
    var bot = botById(surface.targetId);
    var pane = document.querySelector("#bot-panel .rkb-pane.on");
    var which = pane ? pane.dataset.rpane : "ws";
    // U12：`provider.list` + `settings.get` 是模型那两行的真值；面板出现就取一次。
    if (typeof mpLoad === "function") { mpLoad(); }
    if (which === "ws") { renderWsPane(surface, bot, pane); return; }
    if (which === "mem") { renderMemPane(surface, bot, pane); return; }
    if (which === "settings") { renderSettingsPane(surface, bot, pane); return; }
    // U21b：轨迹面板整个在 `web/assets/trace.py` 里；这里只有这一个分支（别把渲染器搬进来，
    // 这个文件正被 U23 改）。
    if (which === "trace") { renderTracePane(surface, bot, pane); return; }
    // 提交 / 例程 / 应用：没有帧的就说没有，不编行
    var copy = {
      subs: ["提交", "提交属于 U05：内核还没有 submission.list 帧",
        "这里会显示这个工作流的提交、轮次和评审决定。现在没有可读的帧，本页不摆假数据。"],
      routines: ["例程", "例程属于 M5",
        "例程会定时/事件触发这个 Bot 开工，运行历史也记在它名下。内核还没有例程读帧。"],
      apps: ["Apps & integrations", "",
        "内置 Agent 运行时已在用；Git 平台适配器 / MCP 属于 M5 设计线。"]
    }[which] || ["右侧栏", "", "这个页签还没有内容。"];
    pane.textContent = "";
    var body = panelCard(pane, copy[0]);
    emptyCard(body, copy[1], copy[2]);
  }

  function renderWsPane(surface, bot, pane) {
    pane.textContent = "";
    if (!bot) {
      var none = panelCard(pane, "工作区");
      emptyCard(none, "Bot 已不在名册里", "名册里找不到这个 Bot，工作区无法查询。");
      return;
    }
    var mem = panelCard(pane, "工作区 = Bot 的 computer", "memory");
    kvRow(mem, "Bot", bot.name || "");
    kvRow(mem, "角色", roleLabel(bot.role));
    kvRow(mem, "权限", bot.permission || "");
    if (bot.provider) { kvRow(mem, "provider", bot.provider); }
    if (bot.model) { kvRow(mem, "model", bot.model); }
    var repoId = bot.originRepoId ? String(bot.originRepoId) : "";
    if (!repoId) {
      emptyCard(
        mem,
        "",
        "这个 Bot 没有关联仓库：它在自己的记忆工作区里干活，还没有 git worktree。",
      );
    }
    var wt = panelCard(pane, "git worktree", "worktree.list");
    var wtBody = wt;
    if (!repoId) {
      emptyCard(wtBody, "没有仓库", "绑定仓库并新建 Bot 之后，这里会显示它的 worktree。");
      return;
    }
    kvRow(wtBody, "状态", "读取中…");
    request("worktree.list", { repoId: repoId }, function (err, data) {
      wtBody.textContent = "";
      if (err) {
        emptyCard(wtBody, "读不到工作区", errorText(err));
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      var mine = null;
      for (var i = 0; i < rows.length; i++) {
        if (String(rows[i].botId || "") === String(bot.botId)) { mine = rows[i]; }
      }
      if (!mine && rows.length > 0) { mine = rows[0]; }
      if (!mine) {
        emptyCard(wtBody, "还没有分配工作区",
          "派活或发消息之后，内核会为这个 Bot 准备 worktree。");
        return;
      }
      kvRow(wtBody, "分支", mine.branch || "");
      kvRow(wtBody, "路径", mine.path || "");
      kvRow(wtBody, "状态", mine.state || "");
    });
    var outs = panelCard(pane, "本工作流产出");
    var sess = kvRow(outs, "会话", "读取中…");
    if (surface.threadId) {
      request("session.get", { threadId: surface.threadId }, function (err, data) {
        sess.textContent = "";
        var k = document.createElement("span");
        k.className = "k";
        k.textContent = "会话";
        var v = document.createElement("span");
        v.className = "v";
        v.textContent = err ? errorText(err) : (data ? String(data.state || "") : "还没有会话");
        sess.appendChild(k);
        sess.appendChild(v);
      });
    } else {
      sess.textContent = "";
      var k2 = document.createElement("span");
      k2.className = "k";
      k2.textContent = "会话";
      var v2 = document.createElement("span");
      v2.className = "v";
      v2.textContent = "还没有会话";
      sess.appendChild(k2);
      sess.appendChild(v2);
    }
  }

  function renderMemPane(surface, bot, pane) {
    pane.textContent = "";
    if (!bot) {
      var none = panelCard(pane, "记忆");
      emptyCard(none, "Bot 已不在名册里", "没有可读的 charter。");
      return;
    }
    var body = panelCard(pane, "Charter");
    var box = document.createElement("div");
    box.className = "rkb-charter";
    box.textContent = "读取中…";
    body.appendChild(box);
    request("memory.charter.get", { botId: bot.botId }, function (err, data) {
      if (err) {
        box.textContent = "";
        emptyCard(body, "读不到 charter", errorText(err));
        return;
      }
      box.textContent = String(data && data.content ? data.content : "（还没有 charter）");
    });
    var ctx = panelCard(pane, "规范层与上下文");
    emptyCard(
      ctx,
      "",
      "仓库层的 AGENTS.md / README.md 注入属于 U04 的仓库视图；这里只显示 Bot 自己的 charter。",
    );
  }

  var BOT_APPROVAL_TEXT = { never: "从不询问", auto: "自动", ask: "询问" };

  /** U17：Bot 详情里的「审批模式」行——点开就是那三个值，写 `bot.update`。 */
  function botApprovalRow(host, bot) {
    var row = document.createElement("div");
    row.className = "kv rkb-rowbtn";
    row.setAttribute("role", "button");
    row.tabIndex = 0;
    row.dataset.botApproval = String(bot.botId || "");
    var k = document.createElement("span");
    k.className = "k";
    k.textContent = "审批模式";
    var v = document.createElement("span");
    v.className = "v";
    var current = String(bot.approvalMode || "ask");
    v.textContent = (BOT_APPROVAL_TEXT[current] || current) + " ›";
    row.appendChild(k);
    row.appendChild(v);
    var open = function () {
      var next = current === "ask" ? "auto" : (current === "auto" ? "never" : "ask");
      // 三态循环而不是弹菜单：一个 3 值枚举用点击轮换比再开一层弹层更快，也不新增焦点陷阱。
      row.setAttribute("aria-label", "审批模式：" + (BOT_APPROVAL_TEXT[current] || current)
        + "，点一下切到 " + BOT_APPROVAL_TEXT[next]);
      request("bot.update", { botId: String(bot.botId || ""), approvalMode: next },
        function (err) {
          if (err) { toast("改审批模式失败：" + errorText(err)); return; }
          bot.approvalMode = next;
          current = next;
          v.textContent = (BOT_APPROVAL_TEXT[next] || next) + " ›";
          row.setAttribute("aria-label", "审批模式：" + (BOT_APPROVAL_TEXT[next] || next));
        });
    };
    row.addEventListener("click", open);
    row.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); }
    });
    row.setAttribute("aria-label", "审批模式：" + (BOT_APPROVAL_TEXT[current] || current));
    row.title = "点一下切换：从不询问 / 自动 / 询问";
    host.appendChild(row);
  }

  function renderSettingsPane(surface, bot, pane) {
    pane.textContent = "";
    // U12（规格 D2）：右栏的两行 `模型 <current> ›` / `推理等级 <current> ›`。
    // 它们与对话框底行**写同一把键**（settings.defaultProvider/defaultModel/defaultReasoning），
    // 所以两处显示永远一致；这里不引入第二个模型存储。
    var models = panelCard(pane, MP_UI.panelTitle, MP_UI.panelSub);
    mpPanelRow(models, MP_UI.model, "model");
    mpPanelRow(models, MP_UI.reasoning, "reasoning");
    var modelsNote = document.createElement("div");
    modelsNote.className = "mp-panel-note";
    modelsNote.textContent = MP_UI.panelNote;
    models.appendChild(modelsNote);
    // 没有提供商（或全都读不出密钥）时，光有一行「还没有模型提供商」不够：给一条真能走的路。
    var addProvider = document.createElement("button");
    addProvider.type = "button";
    addProvider.className = "mp-link mp-panel-add";
    addProvider.textContent = MP_UI.panelAdd;
    addProvider.hidden = true;
    addProvider.addEventListener("click", function () { mpOpenSettingsModel(); });
    models.appendChild(addProvider);
    mpPaintPanelRows();
    var body = panelCard(pane, "权限与评审");
    if (bot) {
      kvRow(body, "权限", bot.permission || "");
      // U17：这一行以前是**只读**的 kvRow —— 于是每个 Bot 都被永久钉在创建时的那个模式上，
      // 全局「审批模式 = 自动」也只播种新 Bot。用户抱怨"审批太繁琐"的根因之一就在这里：
      // 想要少问，界面上根本没有开关。`bot.update {approvalMode}` 早就支持。
      botApprovalRow(body, bot);
    }
    var repoId = bot && bot.originRepoId ? String(bot.originRepoId) : "";
    var policy = kvRow(body, "本仓库评审策略", repoId ? "读取中…" : "（没有关联仓库）");
    if (repoId) {
      request("repo.get", { repoId: repoId }, function (err, data) {
        policy.textContent = "";
        var k = document.createElement("span");
        k.className = "k";
        k.textContent = "本仓库评审策略";
        var v = document.createElement("span");
        v.className = "v";
        v.textContent = err ? errorText(err) : String((data && data.reviewPolicy) || "—");
        policy.appendChild(k);
        policy.appendChild(v);
      });
    }
    var note = panelCard(pane, "修改设置");
    // U12：模型与推理档位现在就**在**上面那两行里选，这段话不能再写着"只读"（Q13：页面不能
    // 一边让用户点，一边说这里只读）。
    emptyCard(note, "模型在这里选，其余在 设置 里",
      "默认模型与推理档位就是上面那两行；权限、评审策略与提供商本身在 设置 里改。");
  }

  // ---- 兼容层：U01a 的壳断言按这几个 id 读「这个 Bot / 群聊 / 仓库」 ----
  function chatOpenForSelection() {
    if (!selection) { chatSurface = null; return; }
    var name = "";
    if (selection.kind === "bot") {
      var bot = botById(selection.id);
      name = bot ? String(bot.name || "") : "";
      openChat("bot", selection.id, name);
      if (typeof renderBotPanel === "function" && chatSurface) { renderBotPanel(chatSurface); }
    } else if (selection.kind === "group") {
      var group = null;
      for (var i = 0; i < railGroups.length; i++) {
        if (String(railGroups[i].groupId) === selection.id) { group = railGroups[i]; break; }
      }
      name = group ? String(group.name || "") : "";
      var members = group && group.memberIds ? group.memberIds : [];
      renderGroupPill(group, members, name);
      openChat("group", selection.id, name);
      updateRouteLabel(chatSurfaces.group);
    } else if (selection.kind === "repo") {
      var repo = null;
      for (var j = 0; j < railRepos.length; j++) {
        if (String(railRepos[j].repoId) === selection.id) { repo = railRepos[j]; break; }
      }
      openChat("repo", selection.id, repo ? String(repo.name || "") : "仓库");
      updateRouteLabel(chatSurfaces.repo);
    }
  }

  function renderGroupPill(group, members, name) {
    var gav = document.getElementById("grp-gav");
    gav.textContent = "";
    gav.dataset.members = String(members.length);
    for (var i = 0; i < Math.min(2, members.length); i++) {
      gav.appendChild(
        makeBotAvatar(botById(String(members[i])) || { botId: String(members[i]) }, true));
    }
    document.getElementById("gi-name").textContent = name;
    var names = [];
    for (var k = 0; k < members.length; k++) {
      var bot = botById(String(members[k]));
      names.push(bot && bot.name ? String(bot.name) : String(members[k]));
    }
    document.getElementById("gi-members").textContent = names.length
      ? names.join(" · ") : "还没有成员";
    document.getElementById("gp-meta").textContent = "群聊 · " + members.length + " 个成员"
      + (members.length ? "" : " · 未关联仓库");
    if (!members.length) {
      document.getElementById("grp-input").placeholder = "这个群聊还没有成员";
    }
  }

  // 选中的唯一入口（click 与 Enter/Space 走同一条路，规格 D3）。
  function selectRail(kind, id, name) {
    selection = { kind: kind, id: String(id || "") };
    if (kind === "bot") {
      renderBotView(selection.id);
      mainPane.dataset.view = "bot";
    } else if (kind === "group") {
      renderGroupView(selection.id);
      mainPane.dataset.view = "group";
    } else {
      var repo = null;
      for (var i = 0; i < railRepos.length; i++) {
        if (String(railRepos[i].repoId) === selection.id) { repo = railRepos[i]; break; }
      }
      renderRepoView(repo);
      applyRepoTab("bots");   // 规格 D2：仓库视图每次从 Bots 开始（默认 tab）
      mainPane.dataset.view = "repo";
      // 一次选择，两个界面：M3 工作台的面板跟着同一个仓库走（规格 D3）。
      selectRepo(selection.id, name || (repo ? String(repo.name || "") : ""));
      // U04：`applyRepoTab("bots")` 发生在 selectRepo **之前**（那时还没有 selectedRepoId），
      // 所以 chrome 与 Bots 页的读帧在这里补一次；深链（`?page=`）也在选中之后才有效。
      if (typeof u04EnterPage === "function") { u04EnterPage("bots"); }
      // 计数属于 chrome：选中仓库就取一次候选，tab 上的数字不必等用户点进 PR 页。
      if (typeof u04LoadPulls === "function") { u04LoadPulls(); }
      if (typeof u04ApplyDeepLink === "function") { u04ApplyDeepLink(); }
    }
    applyRailSelection();
    if (typeof applySideState === "function") { applySideState(); }
    // U02：选中即打开会话（同一入口也用于断连后的重放）
    if (typeof chatOpenForSelection === "function") { chatOpenForSelection(); }
  }

  function applyRepoTab(tab) {
    var tabs = document.querySelectorAll("#repo-tabs .repo-tab");
    // U05：提交页是 Pull requests 的子页，视觉上保持 Pull requests 选中（不是第 9 个 tab）。
    var visual = tab === "submission" ? "pulls" : tab;
    for (var i = 0; i < tabs.length; i++) {
      var on = tabs[i].dataset.tab === visual;
      tabs[i].classList.toggle("on", on);
      tabs[i].setAttribute("aria-selected", on ? "true" : "false");
    }
    viewRepo.dataset.tab = tab;
    if (typeof u04EnterPage === "function") { u04EnterPage(tab); }
    // U01b：右栏收起是**按界面**记的（Bot 对话 / Code 页各一份，原型 D21 的裁决）。
    if (typeof applySideState === "function") { applySideState(); }
  }

  // 键盘：行是原生 <button>，Enter/Space 由平台给出；这里只加「方向键在左栏里走」。
  // 顺序 = 文档顺序（分组头 → 它的行 → 下一分组 → 群聊 → 仓库），到两端夹住不环绕（规格 D8）。
  function railFocusables() {
    return Array.prototype.slice.call(
      railEl.querySelectorAll(".folder-h, .cbot, .cgroup, .crepo"));
  }

  railEl.addEventListener("keydown", function (ev) {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") { return; }
    // U01b-S12：Alt+↑/↓ 是**排序**手势（见 U01b 段），这里不动焦点，否则一次按键两件事。
    if (ev.altKey) { return; }
    var items = railFocusables();
    var at = items.indexOf(document.activeElement);
    if (at < 0) { return; }
    var next = ev.key === "ArrowDown" ? Math.min(items.length - 1, at + 1)
      : Math.max(0, at - 1);
    if (next === at) { return; }
    ev.preventDefault();
    items[next].focus();
  });

  document.getElementById("repo-tabs").addEventListener("click", function (ev) {
    var target = ev.target;
    while (target && !(target.dataset && target.dataset.tab)) { target = target.parentNode; }
    if (target && target.dataset && target.dataset.tab) { applyRepoTab(target.dataset.tab); }
  });

"""
