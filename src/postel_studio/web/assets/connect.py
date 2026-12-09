"""U25 ·「连接应用」：把链环图标从 `disabled` + `M5` 变成一次真实的读取。

**这个弹窗要回答的问题**：另一个**本机**客户端（桌面外壳、编辑器插件）要接上这个内核，需要什么？
答案是两样东西：网关路径，和一张**一次性**握手票。票由内核签（`app.pair`），60 秒过期、用一次
作废；页面只负责显示、复制和倒计时。

**它说什么、不说什么**（诚实比好看重要）

- 说：回环地址、网关路径、这张票的有效期；
- 说：只接受本机回环，没有 OAuth、没有云端中转（U32 延后，因为**没有非本机客户端**存在）；
- 不说：任何密钥、任何长期令牌；
- 不假装：票过期后按钮回到「重新生成」，不是静默失败。
"""

from __future__ import annotations

from typing import Final

STYLE: Final = """\
<style>
  /* U25：连接应用弹窗。复用 .modal / .nb-panel 的居中语言，只补事实行的排版。 */
  .cxn-rows { display: flex; flex-direction: column; gap: 10px; margin-top: 4px; }
  .cxn-row { display: grid; grid-template-columns: 96px 1fr auto; align-items: center; gap: 10px; }
  .cxn-k { font-size: 12px; color: var(--muted); }
  .cxn-v { font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
    font-size: 12px; word-break: break-all; background: var(--bg-muted); border-radius: 6px;
    padding: 5px 8px; }
  .cxn-copy { height: 26px; padding: 0 10px; border-radius: 999px; border: 1px solid var(--line);
    background: none; font: inherit; font-size: 11.5px; color: var(--muted); cursor: pointer; }
  .cxn-copy:hover { background: var(--bg-muted); color: var(--text); }
  .cxn-note { font-size: 11.5px; color: var(--muted); line-height: 1.6; margin: 14px 0 0; }
  .cxn-note code { font-size: 11px; }
</style>
"""

DIALOGS: Final = """\
<!-- ================= U25 · 连接应用（链环图标） =================
     只显示内核自己签的东西：网关路径 + 一次性配对码（60 秒、用一次作废）。不显示任何密钥，
     也不提供"长期令牌"。事实来自 `app.pair`，页面不自己编。 -->
<div class="modal" id="connect-modal" hidden>
  <div class="modal-mask" data-close-connect></div>
  <div class="modal-panel nb-panel" role="dialog" aria-modal="true" aria-labelledby="connect-title">
    <div class="nb-h" id="connect-title">连接应用
      <button class="modal-x" type="button" data-close-connect title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="nb-body">
      <p class="nb-detect" id="connect-state" role="status" aria-live="polite"
         data-state="idle">把这个内核接给一个本机客户端（桌面外壳 / 编辑器插件）。</p>
      <div class="cxn-rows" id="connect-rows" hidden>
        <div class="cxn-row">
          <span class="cxn-k">回环地址</span>
          <span class="cxn-v" id="connect-origin">—</span>
          <button class="cxn-copy" type="button" data-copy-connect="connect-origin">复制</button>
        </div>
        <div class="cxn-row">
          <span class="cxn-k">网关路径</span>
          <span class="cxn-v" id="connect-wspath">—</span>
          <button class="cxn-copy" type="button" data-copy-connect="connect-wspath">复制</button>
        </div>
        <div class="cxn-row">
          <span class="cxn-k">配对码</span>
          <span class="cxn-v" id="connect-code">—</span>
          <button class="cxn-copy" type="button" data-copy-connect="connect-code">复制</button>
        </div>
        <div class="cxn-row">
          <span class="cxn-k">有效期</span>
          <span class="cxn-v" id="connect-ttl">—</span>
          <button class="cxn-copy" id="connect-renew" type="button">重新生成</button>
        </div>
      </div>
      <p class="cxn-note">配对码<b>一次性</b>：过期或用过之后，下一次调用要重新生成。
        内核只监听 <code>127.0.0.1</code>，没有 OAuth、也没有云端中转——
        外部客户端接入是 <b>U32</b> 的范围（要等到真有非本机客户端）。</p>
      <p class="modal-error" id="connect-error" role="alert" hidden></p>
    </div>
    <div class="nb-foot">
      <button class="rkb-pillbtn primary" type="button" data-close-connect>完成</button>
    </div>
  </div>
</div>
"""

SCRIPT: Final = """\
  // =========================================================================
  // U25 · 连接应用（`#rail-connect` → 弹窗）
  //   1. 打开时才发 `app.pair`（读帧，无副作用；票由内核签、一次性、60 秒）。
  //   2. 票只在这一次应答里出现：不写日志、不进事件、不进 server.json。
  //   3. 倒计时到 0 就明说「已过期」，按钮叫「重新生成」——不静默失败。
  // =========================================================================
  var connectModal = document.getElementById("connect-modal");
  var railConnect = document.getElementById("rail-connect");
  var connectState = document.getElementById("connect-state");
  var connectRowsBox = document.getElementById("connect-rows");
  var connectOrigin = document.getElementById("connect-origin");
  var connectWsPath = document.getElementById("connect-wspath");
  var connectCode = document.getElementById("connect-code");
  var connectTtl = document.getElementById("connect-ttl");
  var connectRenew = document.getElementById("connect-renew");
  var connectTtlLeft = 0;
  var connectTimer = null;

  function connectSetText(node, text) {
    if (node) { node.textContent = String(text); }
  }

  function connectRows(data) {
    var wsPath = data && data.wsPath ? String(data.wsPath) : "";
    var code = data && data.pairingCode ? String(data.pairingCode) : "";
    var ttl = data && typeof data.ttlSeconds === "number" ? data.ttlSeconds : 0;
    if (!wsPath || !code) { return false; }
    connectSetText(connectOrigin, location.origin);
    connectSetText(connectWsPath, wsPath);
    connectSetText(connectCode, code);
    connectTtlLeft = ttl;
    renderConnectTtl();
    if (connectRowsBox) { connectRowsBox.hidden = false; }
    connectState.textContent = "把这个内核接给一个本机客户端；配对码用一次就作废。";
    connectState.dataset.state = "ready";
    return true;
  }

  function renderConnectTtl() {
    if (!connectTtl) { return; }
    if (connectTtlLeft <= 0) {
      connectTtl.textContent = "已过期 · 点右边重新生成";
      return;
    }
    connectTtl.textContent = Math.ceil(connectTtlLeft) + " 秒后过期";
  }

  function pairConnectApp() {
    if (!connectModal) { return; }
    dialogError(connectModal, "");
    var id = request("app.pair", {}, function (err, data) {
      if (err) {
        connectState.textContent = "配对码取不到：内核没有应答。";
        connectState.dataset.state = "error";
        if (connectRowsBox) { connectRowsBox.hidden = true; }
        dialogError(connectModal, dialogErrorText(err, "取配对码失败"));
        return;
      }
      if (!connectRows(data)) {
        dialogError(connectModal, "内核回的配对信息不完整");
      }
    });
    if (id === null) { dialogError(connectModal, "连接尚未就绪"); }
  }

  if (connectModal) {
    if (railConnect) {
      railConnect.addEventListener("click", function () {
        openDialog(connectModal, railConnect);
        pairConnectApp();
      });
    }
    if (connectRenew) { connectRenew.addEventListener("click", pairConnectApp); }
    var copyBtns = document.querySelectorAll("[data-copy-connect]");
    for (var ci = 0; ci < copyBtns.length; ci++) {
      copyBtns[ci].addEventListener("click", function (ev) {
        var target = document.getElementById(String(ev.currentTarget.dataset.copyConnect || ""));
        var text = target ? String(target.textContent || "") : "";
        if (!text || text === "—") { return; }
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            toast("已复制");
          }, function () {
            toast("复制失败：请手动选中");
          });
        } else {
          toast("这个浏览器不允许剪贴板；请手动选中复制");
        }
      });
    }
    connectTimer = setInterval(function () {
      if (!connectModal || connectModal.hidden) { return; }
      if (connectTtlLeft <= 0) { return; }
      connectTtlLeft -= 1;
      renderConnectTtl();
    }, 1000);
  }
"""

__all__ = ["DIALOGS", "SCRIPT", "STYLE"]
