"""U22 · 导入智能体的弹窗（规格 `docs/design/issues/U22-import-agent.md` §2 D6）。

页面这一侧只做三件事：问内核「这个文件夹导入会怎样」（`bot.import.inspect`）、把那几个答案
**原样**画出来（文件 / 名字 / 体积 / 预览 / 固定的 worker·L1）、用户点「导入」时发
`bot.import`。它不自己推导名字、不自己判撞名、不自己读文件——那些都在内核里只有一份实现。

三条纪律（与 `settings.py` 的添加仓库弹窗同源）：

1. **打开时不发任何写帧**：`resetImportDialog()` 只清 DOM；`inspect` 要等用户选了路径才发。
2. **answer 只认最后一次**：`importSeq` 令牌丢弃过期回包，避免「上一个文件夹的预览」被当成
   当前路径的结论（U15 验收里拍到过同款）。
3. **用户数据只进 textContent**：charter 是用户文本，预览只写 `#import-preview.textContent`。

没有可用的系统文件夹选择器时（headless Linux），「浏览…」会把 `repo.pick` 的
`NOT_SUPPORTED` 原话写进弹窗；路径输入框本身一直可用，判定与图形界面无关。
"""

from __future__ import annotations

from typing import Final

# 只需要几条排版规则：弹窗骨架、按钮、输入框都复用 shell/settings 已有的 `.modal` / `.nb-*`。
STYLE: Final = """\
<style>
  .imp-summary { align-self: stretch; width: 100%; box-sizing: border-box; margin: 6px 0 0;
    display: flex; flex-direction: column; gap: 4px; }
  .imp-summary[hidden] { display: none; }
  .imp-row { display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 8px;
    font-size: 12.5px; line-height: 1.5; }
  .imp-k { color: var(--muted); }
  .imp-v { color: var(--text); overflow-wrap: anywhere; }
  .imp-pre { align-self: stretch; width: 100%; box-sizing: border-box; margin: 8px 0 0;
    padding: 10px 12px; border: 1px solid var(--line); border-radius: 10px;
    background: var(--field); color: var(--text); font-size: 12px; line-height: 1.55;
    max-height: 132px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
  .imp-pre[hidden] { display: none; }
  .imp-policy { align-self: stretch; width: 100%; box-sizing: border-box; margin: 8px 0 0;
    font-size: 11.5px; line-height: 1.5; color: var(--muted); }
  .imp-policy[hidden] { display: none; }
  .imp-policy b { color: var(--muted-2); font-weight: 600; }
</style>
"""

DIALOGS: Final = """\
<!-- ================= U22 · 导入智能体（Q12 的"真实导入流程"那一半） =================
     复用 U01b 的居中弹窗语言（.modal / .modal-mask / .nb-panel / ✕ / 遮罩 / Escape），
     不另起一套。字段表见 07 §4.14.1 的 `bot.import.inspect`：名字、撞名后缀、文件、字节数、
     预览全部来自内核，页面不自己算。打开时不发写帧。 -->
<div class="modal" id="import-modal" hidden>
  <div class="modal-mask" data-close-import></div>
  <div class="modal-panel nb-panel" role="dialog" aria-modal="true" aria-labelledby="import-title">
    <div class="nb-h" id="import-title">导入智能体
      <button class="modal-x" type="button" data-close-import title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="nb-body">
      <div class="grp-l">源文件夹</div>
      <div class="nb-pathrow">
        <input class="grp-inp" id="import-path" type="text"
               placeholder="~/agents/my-agent 或点「浏览…」"
               aria-label="源文件夹" autocomplete="off" spellcheck="false">
        <button class="nb-browse" id="import-browse" type="button"
                title="用系统的文件夹选择器挑一个目录">浏览…</button>
      </div>
      <p class="nb-detect" id="import-detect" role="status" aria-live="polite"
         data-state="idle">选择一个含 charter.md 的文件夹；没有图形界面就直接粘贴路径。</p>
      <div class="imp-summary" id="import-summary" hidden>
        <div class="imp-row"><span class="imp-k">文件</span>
          <span class="imp-v" id="import-file"></span></div>
        <div class="imp-row"><span class="imp-k">名字</span>
          <span class="imp-v" id="import-name"></span></div>
        <div class="imp-row"><span class="imp-k">charter</span>
          <span class="imp-v" id="import-size"></span></div>
      </div>
      <pre class="imp-pre" id="import-preview" hidden aria-label="charter 预览"></pre>
      <p class="imp-policy" id="import-policy" hidden>以 <b>worker · L1</b> 导入：
        角色和权限不从 charter 文本推断，导入后可以在设置里改。</p>
      <p class="modal-error" id="import-error" role="alert" hidden></p>
    </div>
    <div class="nb-foot">
      <button class="rkb-pillbtn" type="button" data-close-import>取消</button>
      <button class="rkb-pillbtn primary" id="import-go" type="button" disabled>导入</button>
    </div>
  </div>
</div>
"""

SCRIPT: Final = """\
  // =========================================================================
  // U22 · 导入智能体（规格 docs/design/issues/U22-import-agent.md §2 D6）
  //   1. 打开不发写帧；用户给了路径才 `bot.import.inspect`（250ms 去抖）。
  //   2. 只认最后一次答案：`importSeq` 丢弃过期回包。
  //   3. 用户数据只进 textContent（预览是 charter 原文）。
  //   4. 没有图形界面时「浏览…」把 repo.pick 的 NOT_SUPPORTED 原话写在这里，路径框照常能用。
  // =========================================================================
  var importModal = document.getElementById("import-modal");
  var importPathInput = document.getElementById("import-path");
  var importBrowse = document.getElementById("import-browse");
  var importDetect = document.getElementById("import-detect");
  var importSummary = document.getElementById("import-summary");
  var importFile = document.getElementById("import-file");
  var importName = document.getElementById("import-name");
  var importSize = document.getElementById("import-size");
  var importPreview = document.getElementById("import-preview");
  var importPolicy = document.getElementById("import-policy");
  var importGo = document.getElementById("import-go");
  var importSeq = 0;
  var importTimer = null;
  var importReady = false;
  var importBusy = false;

  function setImportDetect(state, text) {
    if (!importDetect) { return; }
    importDetect.dataset.state = state;
    importDetect.textContent = String(text || "");
  }

  function hideImportPreview() {
    importSummary.hidden = true;
    importPreview.hidden = true;
    importPolicy.hidden = true;
    importPreview.textContent = "";
    importFile.textContent = "";
    importName.textContent = "";
    importSize.textContent = "";
  }

  function resetImportDialog() {
    if (importTimer) { clearTimeout(importTimer); importTimer = null; }
    importSeq += 1;
    importReady = false;
    importBusy = false;
    if (importPathInput) { importPathInput.value = ""; }
    if (importGo) { importGo.disabled = true; }
    hideImportPreview();
    setImportDetect("idle", "选择一个含 charter.md 的文件夹；没有图形界面就直接粘贴路径。");
    dialogError(importModal, "");
  }

  function applyImportPreview(data) {
    importReady = true;
    importFile.textContent = String(data.file || "");
    var note = String(data.name || "");
    if (data.collision) {
      note += "（" + String(data.nameBase || "") + " 已被占用，自动加后缀）";
    }
    importName.textContent = note;
    importSize.textContent = String(data.charterBytes || 0) + " 字节（上限 "
      + Math.round(Number(data.maxCharterBytes || 0) / 1024) + " KiB）";
    importSummary.hidden = false;
    importPreview.textContent = String(data.preview || "");
    importPreview.hidden = false;
    importPolicy.hidden = false;
    importGo.disabled = false;
    setImportDetect("ok", "可以导入：" + String(data.file || "")
      + " → " + String(data.name || ""));
  }

  function inspectImportPath(path) {
    var text = String(path || "").trim();
    importReady = false;
    importGo.disabled = true;
    hideImportPreview();
    dialogError(importModal, "");
    if (!text) {
      setImportDetect("idle", "选择一个含 charter.md 的文件夹；没有图形界面就直接粘贴路径。");
      return;
    }
    importSeq += 1;
    var seq = importSeq;
    setImportDetect("idle", "正在读取这个文件夹…");
    var id = request("bot.import.inspect", { path: text }, function (err, data) {
      if (seq !== importSeq) { return; }            // 用户又改了路径：旧答案作废
      if (err) {
        setImportDetect("bad", "这个文件夹现在不能导入");
        dialogError(importModal, dialogErrorText(err, "读取这个文件夹失败"));
        return;
      }
      applyImportPreview(data || {});
    });
    if (id === null) {
      setImportDetect("bad", "连接尚未就绪");
      dialogError(importModal, "连接尚未就绪");
    }
  }

  function scheduleImportInspect() {
    if (importTimer) { clearTimeout(importTimer); }
    importTimer = setTimeout(function () {
      importTimer = null;
      inspectImportPath(importPathInput.value);
    }, 250);
  }

  function openImportDialog() {
    if (!importModal) { return; }
    resetImportDialog();
    openDialog(importModal, importPathInput);
  }

  if (importModal) {
    if (importPathInput) {
      importPathInput.addEventListener("input", scheduleImportInspect);
      importPathInput.addEventListener("change", scheduleImportInspect);
      importPathInput.addEventListener("blur", scheduleImportInspect);
    }
    if (importBrowse) {
      importBrowse.addEventListener("click", function () {
        importBrowse.disabled = true;
        request("repo.pick", {}, function (err, data) {
          importBrowse.disabled = false;
          if (err) {
            dialogError(importModal, dialogErrorText(err, "打开文件夹选择器失败"));
            return;
          }
          if (!data || data.cancelled || !data.path) { return; }   // 取消：什么都不改
          importPathInput.value = String(data.path);
          dialogError(importModal, "");
          inspectImportPath(importPathInput.value);
        });
      });
    }
    importGo.addEventListener("click", function () {
      if (!importReady || importBusy) { return; }
      var path = String(importPathInput.value || "").trim();
      if (!path) { return; }
      importBusy = true;
      importGo.disabled = true;
      dialogError(importModal, "");
      var id = request("bot.import", { path: path }, function (err, data) {
        importBusy = false;
        if (err) {
          importGo.disabled = !importReady;
          dialogError(importModal, dialogErrorText(err, "导入智能体失败"));
          return;
        }
        var name = data && data.name ? String(data.name) : "";
        var botId = data && data.botId ? String(data.botId) : "";
        closeDialog(importModal, false);
        loadRailBots();
        if (botId) { selectRail("bot", botId); }
        toast("已导入智能体「" + name + "」");
      });
      if (id === null) {
        importBusy = false;
        importGo.disabled = !importReady;
        dialogError(importModal, "连接尚未就绪");
      }
    });
  }
"""

__all__ = ["DIALOGS", "SCRIPT", "STYLE"]
