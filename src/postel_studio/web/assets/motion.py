"""壳动效与左栏元数据：U01b（拖拽/FLIP、`+` 菜单、弹窗、右栏、toast）与
U01c（状态点/时间戳/计数/搜索/通知）。由 `assets.py` 按原有截面切开，逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

SCRIPT: Final = """\
  // =========================================================================
  // U01b · shell part B（规格 docs/design/issues/U01b-shell-motion.md）
  // -------------------------------------------------------------------------
  // 五块：拖拽 + FLIP / `+` 菜单 / 四个居中弹窗 / 右栏收起 / toast。
  // 三条纪律：
  //   1. 每个写动作都走**真帧**（bot.create / folder.create / group.create +
  //      group.members.add / repo.bind / bot.update），UI 只反映内核的应答。内核**没有**的
  //      帧（同列排序、把 Bot 拖出分组、群聊/仓库排序）不做本地假持久化：还原 + 如实说明
  //      （规格 §2 D3 / §7；PR 里登记为 D04 缺口）。
  //   2. FLIP 逐值抄原型（P:2719–2741）：内联 transform，.18s cubic-bezier(.2,.8,.2,1)，
  //      260ms 清场。**不要**改成 CSS 类，否则同一段动效会有两套实现。
  //   3. 用户数据只进 textContent（不把用户数据拼进 HTML，doc 11 §12）。
  // =========================================================================
  var DRAG_ROW_SELECTOR = ".cbot, .cgroup, .crepo";
  var FLIP_MS = 260;          // 原型：清理内联样式的时间
  var FLIP_EASE = "transform .18s cubic-bezier(.2,.8,.2,1)";   // 原型 P:2733
  var DRAG_CLASS = "dragging";
  var dragItem = null;        // 正在拖的行（FLIP 集合与 drop 判定都用它）
  var dragOrigin = null;      // {parent, next}：drop 被拒时原位还原的锚点
  var suppressClickUntil = 0; // 拖完之后 300ms 内不认 click（U01b-S11）
  var railBusy = false;       // 一次只发一个写帧（防连环拖撞车）
  var railRevertTimer = null; // 不支持持久化的移动：稍后还原（让用户先看见动效）

  function rowKind(row) {
    if (!row || !row.classList) { return ""; }
    if (row.classList.contains("cbot")) { return "bot"; }
    if (row.classList.contains("cgroup")) { return "group"; }
    if (row.classList.contains("crepo")) { return "repo"; }
    return "";
  }

  function rowRenderKind(kind) {
    if (kind === "bot") { renderRailBots(); }
    else if (kind === "group") { renderRailGroups(); }
    else if (kind === "repo") { renderRailRepos(); }
  }

  function clearRevertTimer() {
    if (railRevertTimer) { clearTimeout(railRevertTimer); railRevertTimer = null; }
  }

  // 不支持持久化的移动：先让动效跑完，再把 DOM 还原成内核的真值（+ 一句人话）。
  function scheduleRailRevert(kind, message) {
    clearRevertTimer();
    toast(message);
    railRevertTimer = setTimeout(function () {
      railRevertTimer = null;
      rowRenderKind(kind);
    }, 620);
  }

  // ---- FLIP（原型 P:2713–2741 的逐行移植） ----
  function captureRowPositions() {
    var map = [];
    var rows = railEl.querySelectorAll(DRAG_ROW_SELECTOR);
    for (var i = 0; i < rows.length; i++) {
      map.push({ el: rows[i], rect: rows[i].getBoundingClientRect() });
    }
    return map;
  }

  function playRowFlip(before) {
    var moved = [];
    for (var i = 0; i < before.length; i++) {
      var el = before[i].el;
      if (!el.isConnected || el === dragItem) { continue; }
      var now = el.getBoundingClientRect();
      var dx = before[i].rect.left - now.left;
      var dy = before[i].rect.top - now.top;
      if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) { continue; }
      el.style.transition = "none";
      el.style.transform = "translate(" + dx + "px," + dy + "px)";
      void el.offsetWidth;   // 先把「反位」提交，再把它动画掉
      moved.push(el);
    }
    if (!moved.length) { return; }
    requestAnimationFrame(function () {
      for (var j = 0; j < moved.length; j++) {
        moved[j].style.transition = FLIP_EASE;
        moved[j].style.transform = "";
      }
    });
    setTimeout(function () {
      for (var k = 0; k < moved.length; k++) {
        moved[k].style.transition = "";
        moved[k].style.transform = "";
      }
    }, FLIP_MS);
  }

  // 插入点跟着指针：指针在行中线以上 → 插到它前面（原型 dragAfterElement，P:2704–2711）
  function dragAfterElement(container, y, selector) {
    var els = container.querySelectorAll(":scope > " + selector + ":not(.dragging)");
    var closest = { offset: Number.NEGATIVE_INFINITY, element: null };
    for (var i = 0; i < els.length; i++) {
      var box = els[i].getBoundingClientRect();
      var offset = y - box.top - box.height / 2;
      if (offset < 0 && offset > closest.offset) { closest = { offset: offset, element: els[i] }; }
    }
    return closest.element;
  }

  function clearDropHover() {
    var hits = railEl.querySelectorAll(".drop-hover");
    for (var i = 0; i < hits.length; i++) { hits[i].classList.remove("drop-hover"); }
  }

  // 分组计数跟着 DOM 走（原型 updateFolderCounts，P:2743–2749）：拖完立刻对，不靠重渲染。
  function updateFolderCounts() {
    var folders = railSections.bot.nodes.list.querySelectorAll(".bot-folder");
    for (var i = 0; i < folders.length; i++) {
      var body = folders[i].querySelector(".folder-body");
      var cnt = folders[i].querySelector(".fcnt");
      if (body && cnt) {
        cnt.textContent = String(body.querySelectorAll(".cbot").length);
      }
      var hint = body ? body.querySelector("[data-rail-empty-hint]") : null;
      var n = body ? body.querySelectorAll(".cbot").length : 0;
      if (hint && n > 0) { body.removeChild(hint); }
      else if (!hint && body && n === 0) {
        var fresh = document.createElement("div");
        fresh.className = "grp-hint";
        fresh.dataset.railEmptyHint = "1";
        fresh.textContent = "空分组";       // 原型 :2681
        body.appendChild(fresh);
      }
    }
  }

  function markDropHover(container) {
    clearDropHover();
    container.classList.add("drop-hover");
    var folder = container.closest ? container.closest(".bot-folder") : null;
    if (folder) { folder.classList.add("drop-hover"); }
  }

  // 这个节点能不能当作这一类行的落点（跨类型一律拒绝，原型 P:2796–2805 的类型守门）
  function resolveDropContainer(node, kind) {
    while (node && node !== railEl) {
      if (node.classList) {
        if (kind === "bot" && node.classList.contains("folder-body")) { return node; }
        if (kind === "bot" && node.classList.contains("bot-folder")) {
          var inner = node.querySelector(".folder-body");
          if (inner) { return inner; }
        }
        if (kind === "group" && node.classList.contains("crail-list")
            && node.id === "rail-groups-list") { return node; }
        if (kind === "repo" && node.classList.contains("crail-list")
            && node.id === "rail-repos-list") { return node; }
        if (kind === "bot" && node.id === "rail-bots-list") { return node; }
      }
      node = node.parentNode;
    }
    return null;
  }

  function dragOver(container, selector, y) {
    if (!dragItem) { return; }
    var before = captureRowPositions();
    if (!container.contains(dragItem)) { container.appendChild(dragItem); }
    else {
      var after = dragAfterElement(container, y, selector);
      if (after === null) { container.appendChild(dragItem); }
      else { container.insertBefore(dragItem, after); }
    }
    markDropHover(container);
    playRowFlip(before);
  }

  // 打开一个分组（拖拽经过也要打开：原型 P:2788–2790；折叠状态仍落 localStorage）
  function setFolderOpen(box, open) {
    box.classList.toggle("closed", !open);
    var header = box.querySelector(".folder-h");
    if (header) { header.setAttribute("aria-expanded", open ? "true" : "false"); }
    setRailFolderCollapsed(box.dataset.railFolderId, !open);
  }

  function folderIdOfContainer(container) {
    var folder = container && container.closest ? container.closest(".bot-folder") : null;
    return folder ? String(folder.dataset.railFolderId || "") : "";
  }

  // 落点定了之后的唯一收口：能持久化就发真帧，不能就如实还原。
  function commitRowMove(row, container) {
    var kind = rowKind(row);
    if (kind !== "bot") {
      scheduleRailRevert(kind, "群聊 / 仓库的顺序还没有内核帧，位置已复原");
      return;
    }
    var targetFolderId = folderIdOfContainer(container);
    var currentFolderId = String(row.dataset.railBotFolderId || "");
    if (targetFolderId === currentFolderId) {
      scheduleRailRevert("bot", "同一列表里的顺序还没有内核帧，位置已复原");
      return;
    }
    if (!targetFolderId) {
      scheduleRailRevert("bot", "把 Bot 移出分组还没有内核帧，位置已复原");
      return;
    }
    if (railBusy) { rowRenderKind("bot"); toast("上一个操作还在等内核应答"); return; }
    railBusy = true;
    var botId = String(row.dataset.railBotId || "");
    var id = request("bot.update", { botId: botId, folderId: targetFolderId }, function (err) {
      railBusy = false;
      if (err) {
        rowRenderKind("bot");                       // 还原成内核的真值
        toast(railErrorText("bot", err));
        return;
      }
      // 只信内核：重读名册。等 FLIP 跑完（260ms）再重建，否则动画会被 DOM 重建截断。
      setTimeout(function () { loadRailBots(); }, FLIP_MS + 60);
      updateFolderCounts();
      var folderName = folderNameOf(targetFolderId);
      toast("已移到「" + (folderName || "分组") + "」");
    });
    if (id === null) {
      railBusy = false;
      rowRenderKind("bot");
      toast("连接尚未就绪");
    }
  }

  // ---- 拖拽事件（document + rail 两级，原型同构） ----
  document.addEventListener("dragstart", function (ev) {
    var row = ev.target && ev.target.closest ? ev.target.closest(DRAG_ROW_SELECTOR) : null;
    if (!row || !railEl.contains(row)) { dragItem = null; return; }
    if (railBusy) { ev.preventDefault(); dragItem = null; return; }
    clearRevertTimer();
    dragItem = row;
    dragOrigin = { parent: row.parentNode, next: row.nextSibling };
    row.classList.add(DRAG_CLASS);
    if (ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = "move";
      try { ev.dataTransfer.setData("text/plain", "row"); } catch (e) { /* 某些环境只读 */ }
    }
  });

  railEl.addEventListener("dragover", function (ev) {
    if (!dragItem) { return; }
    var kind = rowKind(dragItem);
    var selector = "." + (kind === "bot" ? "cbot" : (kind === "group" ? "cgroup" : "crepo"));
    var container = resolveDropContainer(ev.target, kind);
    if (!container) { return; }
    if (kind === "bot") {
      var folder = container.closest ? container.closest(".bot-folder") : null;
      if (folder && folder.classList.contains("closed")) { setFolderOpen(folder, true); }
    }
    ev.preventDefault();                            // 不 preventDefault = 这一格不接受 drop
    if (ev.dataTransfer) { try { ev.dataTransfer.dropEffect = "move"; } catch (e) { /* 只读 */ } }
    dragOver(container, selector, ev.clientY);
  });

  railEl.addEventListener("dragleave", function (ev) {
    if (!dragItem) { return; }
    var to = ev.relatedTarget;
    if (to && railEl.contains(to)) { return; }       // 只是从一个落点换到另一个
    clearDropHover();
  });

  railEl.addEventListener("drop", function (ev) {
    if (!dragItem) { return; }
    ev.preventDefault();
    var row = dragItem;
    var kind = rowKind(row);
    var origin = dragOrigin;
    var container = resolveDropContainer(ev.target, kind);
    clearDropHover();
    row.classList.remove(DRAG_CLASS);
    dragItem = null;
    dragOrigin = null;
    suppressClickUntil = Date.now() + 300;
    if (!container) { toast("这里不能放这一类行"); return; }
    // 拖回原位（含"拖到自己身上"）不是一次操作：不动 DOM、不发帧、也不弹提示。
    if (origin && row.parentNode === origin.parent && row.nextSibling === origin.next) { return; }
    commitRowMove(row, container);
  });

  document.addEventListener("dragend", function () {
    clearDropHover();
    if (dragItem) { dragItem.classList.remove(DRAG_CLASS); }
    dragItem = null;
    dragOrigin = null;
    suppressClickUntil = Date.now() + 300;
    updateFolderCounts();
  });

  // ---- 键盘替代路径（U01b-S12，原型没有）：Alt+↑/↓ 列表内，Alt+Shift+↑/↓ 跨分组 ----
  function botContainersInOrder() {
    var out = [];
    for (var i = 0; i < railFolders.length; i++) {
      var folderId = String(railFolders[i].folderId || "");
      var box = railSections.bot.nodes.list.querySelector(
        '.bot-folder[data-rail-folder-id="' + folderId + '"]');
      if (box) {
        var body = box.querySelector(".folder-body");
        if (body) { out.push({ container: body, folderId: folderId, box: box }); }
      }
    }
    out.push({ container: railSections.bot.nodes.list, folderId: "", box: null });
    return out;
  }

  function siblingsOf(row) {
    var out = [];
    var selector = "." + (rowKind(row) === "bot" ? "cbot" : rowKind(row));
    var nodes = row.parentNode.children;
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].classList
          && nodes[i].classList.contains(selector.slice(1))) { out.push(nodes[i]); }
    }
    return out;
  }

  function moveRowWithin(row, dir) {
    var sibs = siblingsOf(row);
    var at = sibs.indexOf(row);
    var target = at + dir;
    if (at < 0 || target < 0 || target >= sibs.length) {
      toast(dir < 0 ? "已经在最上面" : "已经在最下面");
      return;
    }
    var before = captureRowPositions();
    if (dir < 0) { row.parentNode.insertBefore(row, sibs[target]); }
    else { row.parentNode.insertBefore(row, sibs[target].nextSibling); }
    playRowFlip(before);
    commitRowMove(row, row.parentNode);
  }

  function moveRowAcrossFolder(row, dir) {
    var list = botContainersInOrder();
    var current = -1;
    for (var i = 0; i < list.length; i++) {
      if (list[i].container.contains(row)) { current = i; break; }
    }
    var target = current + dir;
    if (current < 0 || target < 0 || target >= list.length) {
      toast(dir < 0 ? "已经是第一个分组" : "已经是最后一个分组");
      return;
    }
    var box = list[target].box;
    if (box && box.classList.contains("closed")) { setFolderOpen(box, true); }
    var before = captureRowPositions();
    if (dir < 0) { list[target].container.insertBefore(row, list[target].container.firstChild); }
    else { list[target].container.appendChild(row); }
    playRowFlip(before);
    commitRowMove(row, list[target].container);
  }

  railEl.addEventListener("keydown", function (ev) {
    if (!ev.altKey || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) { return; }
    var row = document.activeElement;
    if (!row || !row.matches || !row.matches(DRAG_ROW_SELECTOR)) { return; }
    ev.preventDefault();
    ev.stopPropagation();                           // 别让方向键顺手挪焦点
    var dir = ev.key === "ArrowUp" ? -1 : 1;
    if (rowKind(row) !== "bot") {
      toast("群聊 / 仓库的顺序还没有内核帧");
      return;
    }
    if (ev.shiftKey) { moveRowAcrossFolder(row, dir); }
    else { moveRowWithin(row, dir); }
  });

  // 拖完的 click 不选行（U01b-S11）：行自己的 click 处理器统一走这里。
  function railRowClick(kind, id) {
    if (Date.now() < suppressClickUntil) { return; }
    selectRail(kind, id);
  }

  // ---- toast（原型 P:949 / :2552–2557） ----
  function toast(text) {
    var el = document.createElement("div");
    el.className = "toast";
    el.setAttribute("role", "status");
    el.textContent = String(text);                  // 只进 textContent
    document.body.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) { el.parentNode.removeChild(el); }
    }, 2400);                                        // 2400ms 自动消失（逐值）
    return el;
  }

  // ---- `+` 菜单（原型 P:2560–2578；Q4：搜索真的筛；Q12：导入是禁用 + M5） ----
  var newMenuBtn = document.getElementById("new-menu");
  var newMenu = document.getElementById("newmenu");
  var newMenuSearch = document.getElementById("newmenu-search");
  var newMenuEmpty = document.getElementById("newmenu-empty");
  var menuIndex = -1;

  function menuEntries() {
    return Array.prototype.slice.call(newMenu.querySelectorAll(".newmenu-item"));
  }

  function visibleMenuEntries() {
    return menuEntries().filter(function (item) { return !item.hidden; });
  }

  function highlightMenuEntry() {
    var items = visibleMenuEntries();
    for (var i = 0; i < menuEntries().length; i++) {
      menuEntries()[i].classList.remove("on");
      menuEntries()[i].setAttribute("aria-selected", "false");
    }
    if (menuIndex >= 0 && menuIndex < items.length) {
      items[menuIndex].classList.add("on");
      items[menuIndex].setAttribute("aria-selected", "true");
    }
  }

  function filterNewMenu() {
    var query = String(newMenuSearch.value || "").trim().toLowerCase();
    var items = menuEntries();
    var shown = 0;
    for (var i = 0; i < items.length; i++) {
      var text = String(items[i].textContent || "").toLowerCase();
      var match = !query || text.indexOf(query) >= 0;
      items[i].hidden = !match;
      items[i].classList.remove("on");
      if (match) { shown += 1; }
    }
    newMenuEmpty.hidden = shown !== 0;
    menuIndex = -1;
  }

  function openNewMenu() {
    newMenu.hidden = false;
    newMenuBtn.setAttribute("aria-expanded", "true");
    newMenuSearch.value = "";
    filterNewMenu();
    newMenuSearch.focus();
  }

  function closeNewMenu(restoreFocus) {
    if (newMenu.hidden) { return; }
    newMenu.hidden = true;
    newMenuBtn.setAttribute("aria-expanded", "false");
    menuIndex = -1;
    if (restoreFocus) { newMenuBtn.focus(); }
  }

  if (newMenuBtn && newMenu) {
    newMenuBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();                         // 别让 document 的 outside-click 立刻关掉它
      if (newMenu.hidden) { openNewMenu(); } else { closeNewMenu(true); }
    });
    newMenuSearch.addEventListener("input", filterNewMenu);
    newMenuSearch.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        var items = visibleMenuEntries();
        if (!items.length) { return; }
        menuIndex = ev.key === "ArrowDown"
          ? (menuIndex + 1) % items.length
          : (menuIndex <= 0 ? items.length - 1 : menuIndex - 1);
        highlightMenuEntry();
        return;
      }
      if (ev.key === "Enter") {
        var list = visibleMenuEntries();
        if (menuIndex >= 0 && list[menuIndex]) {
          ev.preventDefault();
          list[menuIndex].click();
        }
      }
    });
    newMenu.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { ev.preventDefault(); closeNewMenu(true); }
    });
    newMenu.addEventListener("click", function (ev) {
      var item = ev.target && ev.target.closest ? ev.target.closest(".newmenu-item") : null;
      if (!item || item.disabled) { return; }
      var action = item.dataset.new;
      closeNewMenu(false);
      if (action === "bot") { openNewBotDialog(); }
      else if (action === "group") { openGroupDialog(); }
      else if (action === "folder") { openFolderDialog(); }
      else if (action === "repo") { openRepoDialog(); }
      else if (action === "import") { openImportDialog(); }   // U22：真实导入流程（Q12 已解禁）
    });
    document.addEventListener("click", function (ev) {
      if (newMenu.hidden) { return; }
      if (newMenu.contains(ev.target) || ev.target.closest("#new-menu")) { return; }
      closeNewMenu(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !newMenu.hidden) { closeNewMenu(true); }
    });
  }

  // ---- 居中弹窗的公共骨架（P:717–726 / P:991–992；Q5 补 140ms 退出动画） ----
  var DIALOG_IDS = {
    "data-close-newbot": "newbot-modal",
    "data-close-group": "group-modal",
    "data-close-folder": "folder-modal",
    "data-close-repo": "addrepo-modal",
    "data-close-import": "import-modal",  // U22 · 导入智能体
    "data-close-dispatch": "dispatch-modal",  // U06 · 派活弹窗复用同一套关闭路径
    "data-close-provider": "provider-modal"   // U11 · 添加/编辑模型提供商（在设置面板之上）
  };
  var dialogInvoker = {};
  var DIALOG_EXIT_MS = 140;      // Q5：~140ms 淡出 + 缩小

  function dialogById(id) { return document.getElementById(id); }

  // U01b-S35：原型那条指向 id `side-toggle` 的规则是**死规则**（元素带的是 class），本页不抄；
  // 本页的切换按钮 id 是 `side-toggle-bot` / `side-toggle-code`，样式全挂在 `.side-toggle` 上。
  function openDialog(dlg, field) {
    if (!dlg) { return; }
    if (!dlg.classList.contains("closing") && !dlg.hidden) { return; }
    dlg.classList.remove("closing");
    dlg.hidden = false;
    dialogInvoker[dlg.id] = document.activeElement;
    // 原型：打开后 ~30ms 把焦点放进第一个输入框（P:2254 / :2484 / :2588 / :2664）
    setTimeout(function () {
      if (!dlg.hidden && !dlg.classList.contains("closing") && field) { field.focus(); }
    }, 30);
  }

  function closeDialog(dlg, restoreFocus) {
    if (!dlg || dlg.hidden || dlg.classList.contains("closing")) { return; }
    var instant = false;
    try {
      instant = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (e) { instant = false; }
    var finish = function () {
      dlg.classList.remove("closing");
      dlg.hidden = true;
      var invoker = dialogInvoker[dlg.id];
      delete dialogInvoker[dlg.id];
      // U09 门禁（U01b-S23）：从 `+` 菜单进来的调用者是菜单项，它随菜单一起隐藏；
      // 焦点要回到菜单的触发钮，而不是一个不可见的节点（后者会让焦点掉到 body）。
      if (invoker && invoker.closest && invoker.closest("#newmenu")) {
        invoker = document.getElementById("new-menu");
      }
      if (restoreFocus !== false && invoker && invoker.focus && document.contains(invoker)
          && invoker.getClientRects().length > 0) {
        invoker.focus();
      }
    };
    if (instant) { finish(); return; }
    dlg.classList.add("closing");
    setTimeout(finish, DIALOG_EXIT_MS);
  }

  function openDialogElement() {
    // U11：`provider-modal` 排在最前——它可以从设置面板里弹出来，是**最上面**那一层；
    // Escape / Tab 该先归它，否则键盘用户会一按 Escape 就把底下的设置面板关掉。
    var ids = ["provider-modal", "newbot-modal", "group-modal", "folder-modal",
               "addrepo-modal", "import-modal", "dispatch-modal"];
    for (var i = 0; i < ids.length; i++) {
      var dlg = dialogById(ids[i]);
      if (dlg && !dlg.hidden && !dlg.classList.contains("closing")) { return dlg; }
    }
    return null;
  }

  document.addEventListener("click", function (ev) {
    var target = ev.target;
    for (var attr in DIALOG_IDS) {
      if (!Object.prototype.hasOwnProperty.call(DIALOG_IDS, attr)) { continue; }
      var node = target && target.closest ? target.closest("[" + attr + "]") : null;
      if (node) {
        closeDialog(dialogById(DIALOG_IDS[attr]), true);
        return;
      }
    }
  });

  // Escape 与 Tab 陷阱：只作用于最上面那个开着的弹窗。
  document.addEventListener("keydown", function (ev) {
    var dlg = openDialogElement();
    if (!dlg) { return; }
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeDialog(dlg, true);
      return;
    }
    if (ev.key !== "Tab") { return; }
    // U11：只算**看得见**的节点。同一教训在设置面板上已经踩过一次（见那里 B7 的注释）：
    // 非活动页签 / 收起的模型行是 `hidden`，`querySelectorAll` 照样选中它们，于是 `last`
    // 落在一个看不见的按钮上，Tab 夹取永远不触发、焦点反而从弹窗里溜出去。
    var all = dlg.querySelectorAll(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]),'
      + ' textarea:not([disabled]), [href]');
    var nodes = [];
    for (var k = 0; k < all.length; k++) {
      if (all[k].getClientRects().length > 0) { nodes.push(all[k]); }
    }
    if (!nodes.length) { return; }
    var first = nodes[0];
    var last = nodes[nodes.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  });

  function dialogError(dlg, text) {
    var node = dlg.querySelector(".modal-error");
    if (!node) { return; }
    node.textContent = String(text || "");
    node.hidden = !text;
  }

  function dialogErrorText(code, fallback) {
    return ERROR_TEXT[code] || fallback;
  }

  // ---- 新建 Bot（原型 P:2245–2272；字段与形状逐值） ----
  var newbotModal = document.getElementById("newbot-modal");
  var nbPreview = document.getElementById("nb-preview");
  var nbName = document.getElementById("nb-name");
  var nbShapesBox = document.getElementById("nb-shapes");
  var nbPerm = document.getElementById("nb-perm");
  var nbPermHint = document.getElementById("nb-perm-hint");
  var nbCreate = document.getElementById("nb-create");
  var nbShape = "sh1";
  var nbColor = "#3EC5A8";
  // U10 / U01a-S05：从左栏分组头的 `+` 进来时记住目标分组（D04 的 bot.create 已支持 folderId）。
  var nbFolderId = "";
  // 与 domain.models.BOT_NAME_RE 同一个规则（名字会进分支名与标记，所以只收小写 ASCII）。
  var BOT_NAME_RE = /^[a-z][a-z0-9-]{0,31}$/;
  var nbNameHint = document.getElementById("nb-name-hint");

  function renderNewBot() {
    nbPreview.className = "rkb-av nb-av " + nbShape;
    nbPreview.style.setProperty("--av", nbColor);
    nbShapesBox.style.setProperty("--nb-color", nbColor);
    var shapes = newbotModal.querySelectorAll(".nb-shape");
    for (var i = 0; i < shapes.length; i++) {
      shapes[i].classList.toggle("on", shapes[i].dataset.shape === nbShape);
    }
    var colors = newbotModal.querySelectorAll(".nb-color");
    for (var j = 0; j < colors.length; j++) {
      colors[j].classList.toggle("on", colors[j].dataset.color === nbColor);
    }
  }

  // D09：弹窗的角色选项**只**来自 bot.presets；拿不到表就不给创建（不兜一份写死的映射）。
  function renderNewBotPresets() {
    var previous = String(nbPerm.value || "");
    nbPerm.textContent = "";
    var chosen = null;
    for (var i = 0; i < botPresets.length; i++) {
      var preset = botPresets[i];
      var option = document.createElement("option");
      option.value = String(preset.role || "");
      option.textContent = String(preset.label || preset.role || "");
      option.dataset.permission = String(preset.permission || "");
      if (preset.default) { chosen = option.value; }
      nbPerm.appendChild(option);
    }
    // Re-appending options auto-selects the first one; `else if` is what makes the server's
    // `default: true` win over that browser behaviour (D09 D4: worker is the preselected role).
    if (previous && presetByRole(previous)) { nbPerm.value = previous; }
    else if (chosen) { nbPerm.value = chosen; }
    else if (nbPerm.options.length) { nbPerm.selectedIndex = 0; }
    renderNewBotHint();
    syncNewBotForm();
  }

  function renderNewBotHint() {
    var preset = presetByRole(nbPerm.value);
    var text = preset ? String(preset.hint || "")
      : (botPresetsError ? ("读不到角色预设（" + botPresetsError + "）")
        : "正在读取角色预设…");
    nbPermHint.textContent = text;
    nbPermHint.dataset.error = botPresetsError ? "true" : "false";
  }

  function syncNewBotForm() {
    // 内核的名字规则（BOT_NAME_RE）就是这条按钮的开关：不合规的名字发出去只会换回错误。
    // D09：没有角色预设 = 没有可提交的组合（空 value 发过去只会换回 INVALID_PARAMS）。
    var presetReady = botPresets.length > 0 && String(nbPerm.value || "") !== "";
    var raw = String(nbName.value || "").trim();
    var nameOk = BOT_NAME_RE.test(raw);
    nbCreate.disabled = !presetReady || !nameOk;
    // U16：按钮灰着而**不说为什么**是一种沉默失败。规则要写出来，且只在需要时出现。
    if (nbNameHint) {
      var show = raw !== "" && !nameOk;
      nbNameHint.hidden = !show;
      nbNameHint.dataset.error = show ? "true" : "false";
      nbNameHint.textContent = show
        ? "名字要用英文小写字母开头，其后只能是小写字母、数字或连字符（它会进分支名）"
        : "";
    }
  }

  // U16：从"这个仓库还没有 Bot"进来的入口把仓库带上，建出来的 Bot 就属于这个仓库
  // （`bot.create {repoId}` —— D09 会同时写授权），否则用户绑了一个仓库却永远没法给它配 Bot。
  var nbRepoId = "";
  function openNewBotDialog(folderId, repoId) {
    nbRepoId = repoId ? String(repoId) : "";
    nbName.value = "";
    nbShape = "sh1";
    nbColor = "#3EC5A8";
    nbFolderId = folderId ? String(folderId) : "";
    renderNewBot();
    renderNewBotPresets();
    dialogError(newbotModal, "");
    syncNewBotForm();
    var titleNode = document.getElementById("newbot-title");
    if (titleNode) {
      var folderName = nbFolderId ? folderNameOf(nbFolderId) : "";
      // U09 门禁抓到：整段 textContent 会把标题里的 `.modal-x`（Q6 的关闭按钮）一起抹掉。
      // 只改**首个文本节点**，按钮留在 DOM 里。
      var owner = directoryNameForRepo(nbRepoId);
      var title = folderName ? ("新建 Bot → " + folderName)
        : (owner ? ("新建 Bot → " + owner) : "新建 Bot");
      var titleText = titleNode.firstChild;
      if (titleText && titleText.nodeType === 3) { titleText.nodeValue = title; }
      else { titleNode.insertBefore(document.createTextNode(title), titleNode.firstChild); }
    }
    openDialog(newbotModal, nbName);
  }

  if (newbotModal) {
    newbotModal.addEventListener("click", function (ev) {
      var shapeBtn = ev.target.closest(".nb-shape");
      if (shapeBtn) { nbShape = shapeBtn.dataset.shape; renderNewBot(); return; }
      var colorBtn = ev.target.closest(".nb-color");
      if (colorBtn) { nbColor = colorBtn.dataset.color; renderNewBot(); }
    });
    nbName.addEventListener("input", syncNewBotForm);
    nbPerm.addEventListener("change", function () {
      renderNewBotHint();
      syncNewBotForm();
    });
    nbCreate.addEventListener("click", function () {
      var name = String(nbName.value || "").trim();
      if (!BOT_NAME_RE.test(name)) { return; }
      if (railBusy) { return; }
      railBusy = true;
      nbCreate.disabled = true;
      dialogError(newbotModal, "");
      // D09：只发 `role`；permission 由服务端按预设展开（弹窗不拥有那份映射）。
      var params = {
        name: name, role: String(nbPerm.value || ""),
        color: nbColor, avatarSeed: nbShape
      };
      if (nbFolderId) { params.folderId = nbFolderId; }
      if (nbRepoId) { params.repoId = nbRepoId; }
      var id = request("bot.create", params, function (err, data) {
        railBusy = false;
        if (err) {
          syncNewBotForm();
          dialogError(newbotModal, dialogErrorText(err, "创建 Bot 失败"));
          return;
        }
        syncNewBotForm();
        closeDialog(newbotModal, false);
        nbFolderId = "";
        loadRailBots();
        var createdId = data && data.botId ? String(data.botId) : "";
        if (createdId) { selectRail("bot", createdId); }
        toast("已创建 Bot「" + name + "」");
      });
      if (id === null) {
        railBusy = false;
        syncNewBotForm();
        dialogError(newbotModal, "连接尚未就绪");
      }
    });
  }

  // ---- 成员选择器（群聊 / 仓库两个弹窗共用；原型 P:2452–2476） ----
  function buildMemberPicker(host) {
    host.textContent = "";
    var byFolder = {};
    var unfiled = [];
    for (var i = 0; i < railBots.length; i++) {
      var bot = railBots[i];
      var folderId = bot.folderId ? String(bot.folderId) : "";
      if (folderId && folderNameOf(folderId)) {
        if (!byFolder[folderId]) { byFolder[folderId] = []; }
        byFolder[folderId].push(bot);
      } else {
        unfiled.push(bot);
      }
    }
    var groups = [];
    for (var f = 0; f < railFolders.length; f++) {
      var folder = railFolders[f];
      groups.push({
        id: String(folder.folderId || ""),
        name: String(folder.name || ""),
        bots: byFolder[String(folder.folderId)] || []
      });
    }
    if (unfiled.length) { groups.push({ id: "", name: "未分组", bots: unfiled }); }
    for (var g = 0; g < groups.length; g++) {
      var group = groups[g];
      var frow = document.createElement("label");
      frow.className = "grp-frow";
      frow.dataset.folder = group.id;
      var fcheck = document.createElement("input");
      fcheck.type = "checkbox";
      fcheck.dataset.folder = group.id;
      var fname = document.createElement("span");
      fname.textContent = group.name;
      var fcnt = document.createElement("span");
      fcnt.className = "cnt";
      fcnt.textContent = String(group.bots.length);
      frow.appendChild(fcheck);
      frow.appendChild(fname);
      frow.appendChild(fcnt);
      host.appendChild(frow);
      for (var b = 0; b < group.bots.length; b++) {
        var bot = group.bots[b];
        var mrow = document.createElement("label");
        mrow.className = "grp-mrow";
        mrow.dataset.folder = group.id;
        mrow.dataset.botId = String(bot.botId || "");
        mrow.appendChild(makeBotAvatar(bot, true));
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = String(bot.name || "（未命名）");
        var check = document.createElement("input");
        check.type = "checkbox";
        check.value = String(bot.botId || "");
        mrow.appendChild(nm);
        mrow.appendChild(check);
        host.appendChild(mrow);
      }
    }
  }

  function pickerChecked(host) {
    var out = [];
    var rows = host.querySelectorAll(".grp-mrow input[type=checkbox]");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].checked) { out.push(rows[i].value); }
    }
    return out;
  }

  function syncFolderTriState(host) {
    var frows = host.querySelectorAll(".grp-frow input[data-folder]");
    for (var i = 0; i < frows.length; i++) {
      var folderId = frows[i].dataset.folder;
      var rows = host.querySelectorAll(
        '.grp-mrow[data-folder="' + folderId + '"] input[type=checkbox]');
      var checked = 0;
      for (var j = 0; j < rows.length; j++) { if (rows[j].checked) { checked += 1; } }
      frows[i].checked = rows.length > 0 && checked === rows.length;
      frows[i].indeterminate = checked > 0 && checked < rows.length;
    }
  }

  function wirePicker(host, onChange) {
    host.addEventListener("change", function (ev) {
      var target = ev.target;
      if (!target || target.type !== "checkbox") { return; }
      if (target.dataset.folder !== undefined && target.parentNode.classList.contains("grp-frow")) {
        var folderId = target.dataset.folder;
        var rows = host.querySelectorAll(
          '.grp-mrow[data-folder="' + folderId + '"] input[type=checkbox]');
        for (var i = 0; i < rows.length; i++) { rows[i].checked = target.checked; }
      }
      syncFolderTriState(host);
      onChange();
    });
  }

  // ---- 新建群聊（原型 P:2461–2505 / :2620–2653；Q6：✕ 与「显示已选」都实现） ----
  var groupModal = document.getElementById("group-modal");
  var grpName = document.getElementById("grp-name-input");
  var grpFilter = document.getElementById("grp-filter");
  var grpCount = document.getElementById("grp-count");
  var grpMembers = document.getElementById("grp-members");
  var grpCreate = document.getElementById("grp-create");
  var grpShowSelected = document.getElementById("grp-show-selected");
  var grpOnlySelected = false;

  function applyGroupVisibility() {
    var query = String(grpFilter.value || "").trim().toLowerCase();
    var rows = grpMembers.querySelectorAll(".grp-mrow");
    for (var i = 0; i < rows.length; i++) {
      var name = String((rows[i].querySelector(".nm") || {}).textContent || "").toLowerCase();
      var match = !query || name.indexOf(query) >= 0;
      if (grpOnlySelected) {
        var box = rows[i].querySelector("input[type=checkbox]");
        match = match && !!box && box.checked;
      }
      rows[i].hidden = !match;
    }
    var frows = grpMembers.querySelectorAll(".grp-frow");
    for (var j = 0; j < frows.length; j++) {
      var folderId = frows[j].dataset.folder;
      var inner = grpMembers.querySelectorAll('.grp-mrow[data-folder="' + folderId + '"]');
      var anyShown = false;
      for (var k = 0; k < inner.length; k++) { if (!inner[k].hidden) { anyShown = true; break; } }
      frows[j].hidden = !anyShown;
    }
  }

  function syncGroupForm() {
    var members = pickerChecked(grpMembers);
    grpCount.textContent = "(" + members.length + ")";
    grpCreate.disabled = !(String(grpName.value || "").trim()
      && members.length >= 2 && members.length <= 10);
  }

  function openGroupDialog() {
    buildMemberPicker(grpMembers);
    grpName.value = "";
    grpFilter.value = "";
    grpOnlySelected = false;
    grpShowSelected.classList.remove("on");
    grpShowSelected.setAttribute("aria-pressed", "false");
    var boxes = grpMembers.querySelectorAll("input[type=checkbox]");
    for (var i = 0; i < boxes.length; i++) { boxes[i].checked = false; }
    syncFolderTriState(grpMembers);
    applyGroupVisibility();
    syncGroupForm();
    dialogError(groupModal, "");
    openDialog(groupModal, grpName);
  }

  if (groupModal) {
    wirePicker(grpMembers, syncGroupForm);
    grpName.addEventListener("input", syncGroupForm);
    grpFilter.addEventListener("input", applyGroupVisibility);
    grpShowSelected.addEventListener("click", function () {
      grpOnlySelected = !grpOnlySelected;
      grpShowSelected.classList.toggle("on", grpOnlySelected);
      grpShowSelected.setAttribute("aria-pressed", grpOnlySelected ? "true" : "false");
      applyGroupVisibility();
    });
    document.getElementById("grp-close").addEventListener("click", function () {
      closeDialog(groupModal, true);
    });
    grpCreate.addEventListener("click", function () {
      var name = String(grpName.value || "").trim();
      var members = pickerChecked(grpMembers);
      if (!name || members.length < 2 || members.length > 10) { return; }
      if (railBusy) { return; }
      railBusy = true;
      grpCreate.disabled = true;
      dialogError(groupModal, "");
      var id = request("group.create", { name: name }, function (err, data) {
        if (err) {
          railBusy = false;
          syncGroupForm();
          dialogError(groupModal, dialogErrorText(err, "创建群聊失败"));
          return;
        }
        var groupId = data && data.groupId ? String(data.groupId) : "";
        if (!groupId) {
          railBusy = false;
          syncGroupForm();
          dialogError(groupModal, "创建群聊失败");
          return;
        }
        var addId = request("group.members.add", { groupId: groupId, botIds: members },
          function (addErr) {
            railBusy = false;
            loadRailGroups();                 // 只信内核：群聊行从 group.list 重读
            closeDialog(groupModal, false);
            selectRail("group", groupId);
            if (addErr) {
              // 群聊真的建出来了，成员没加进去：说清楚，别假装成员已加。
              toast("群聊已创建，但成员没加上：" + dialogErrorText(addErr, "群聊成员写入失败"));
              return;
            }
            toast("已创建群聊「" + name + "」");
          });
        if (addId === null) {
          railBusy = false;
          loadRailGroups();
          closeDialog(groupModal, false);
          selectRail("group", groupId);
          toast("群聊已创建，但成员没加上：连接尚未就绪");
        }
      });
      if (id === null) {
        railBusy = false;
        syncGroupForm();
        dialogError(groupModal, "连接尚未就绪");
      }
    });
  }

  // ---- 新建分组（原型 P:2674–2686；空名字是 no-op） ----
  var folderModal = document.getElementById("folder-modal");
  var folderName = document.getElementById("folder-name");
  var folderCreate = document.getElementById("folder-create");

  function nextFolderPosition() {
    var pos = 0;
    for (var i = 0; i < railFolders.length; i++) {
      var value = Number(railFolders[i].position);
      if (isFinite(value) && value >= pos) { pos = value + 10; }   // 追加在最后
    }
    return pos;
  }

  function openFolderDialog() {
    folderName.value = "";
    dialogError(folderModal, "");
    openDialog(folderModal, folderName);
  }

  if (folderModal) {
    folderCreate.addEventListener("click", function () {
      var name = String(folderName.value || "").trim();
      if (!name) { return; }                         // 原型：空名字 no-op
      if (railBusy) { return; }
      railBusy = true;
      folderCreate.disabled = true;
      dialogError(folderModal, "");
      var id = request("folder.create", { name: name, position: nextFolderPosition() },
        function (err) {
          railBusy = false;
          folderCreate.disabled = false;
          if (err) {
            dialogError(folderModal, dialogErrorText(err, "创建分组失败"));
            return;
          }
          closeDialog(folderModal, false);
          loadRailFolders();
          loadRailBots();
          toast("已创建分组「" + name + "」");
        });
      if (id === null) {
        railBusy = false;
        folderCreate.disabled = false;
        dialogError(folderModal, "连接尚未就绪");
      }
    });
  }

  // ---- 添加仓库（原型 P:2593–2618） ----
  var addrepoModal = document.getElementById("addrepo-modal");
  var repoPathInput = document.getElementById("repo-path");
  var repoUpstreamInput = document.getElementById("repo-upstream");
  var repoMembers = document.getElementById("repo-members");
  var repoCount = document.getElementById("repo-count");
  var repoCreate = document.getElementById("repo-create");
  // U15 D2：路径一填就探测，结果显示在输入框下面那行；`inspectSeq` 只认最后一次的答案。
  var repoNameInput = document.getElementById("repo-name");
  var repoBrowse = document.getElementById("repo-browse");
  var repoDetect = document.getElementById("repo-detect");
  var inspectSeq = 0;
  var inspectTimer = null;
  var inspectedPath = "";

  function setDetect(state, text) {
    if (!repoDetect) { return; }
    repoDetect.dataset.state = state;
    repoDetect.textContent = text;
  }

  function applyInspect(outcome, path) {
    if (!outcome) { return; }
    inspectedPath = path;
    if (!outcome.exists || !outcome.isRepo) {
      setDetect("bad", String(outcome.reason || "这个路径不能作为仓库"));
      repoUpstreamInput.value = "";
      return;
    }
    var parts = [];
    parts.push("仓库 " + String(outcome.name || ""));
    if (outcome.defaultBranch) { parts.push("默认分支 " + String(outcome.defaultBranch)); }
    if (outcome.alreadyBound) { parts.push("已绑定，添加会复用这个仓库"); }
    setDetect("ok", parts.join(" · "));
    if (repoNameInput && !String(repoNameInput.value || "").trim()) {
      repoNameInput.value = String(outcome.name || "");
    }
    // 上游 = 这个仓库真实的 origin（探测结果已经是脱敏过的）。没有就明说没有。
    var origin = outcome.originUrl ? String(outcome.originUrl) : "";
    repoUpstreamInput.value = origin;
    repoUpstreamInput.placeholder = origin ? "" : "这个仓库没有 remote origin";
  }

  function inspectPath(path) {
    var text = String(path || "").trim();
    if (!text) { setDetect("idle", ""); repoUpstreamInput.value = ""; return; }
    if (text === inspectedPath) { return; }
    inspectSeq += 1;
    var seq = inspectSeq;
    request("repo.inspect", { path: text }, function (err, data) {
      if (seq !== inspectSeq) { return; }  // 用户又改了路径：旧的答案作废
      if (err) { setDetect("bad", dialogErrorText(err, "探测失败")); return; }
      applyInspect(data, text);
    });
  }

  function scheduleInspect() {
    if (inspectTimer) { clearTimeout(inspectTimer); }
    // 先把上一次的答案撤掉：留着一行"仓库 xxx"等新答案回来，会让用户以为那是对**当前**
    // 路径的结论（U15 验收里就拍到过这一幕）。
    if (String(repoPathInput.value || "").trim() !== inspectedPath) {
      setDetect("idle", "探测中…");
    }
    inspectTimer = setTimeout(function () { inspectPath(repoPathInput.value); }, 250);
  }

  function syncRepoMembers() {
    repoCount.textContent = "(" + pickerChecked(repoMembers).length + ")";
  }

  function openRepoDialog() {
    buildMemberPicker(repoMembers);
    document.getElementById("repo-name").value = "";
    repoPathInput.value = "";
    repoUpstreamInput.value = "";
    syncFolderTriState(repoMembers);
    syncRepoMembers();
    dialogError(addrepoModal, "");
    inspectedPath = "";
    inspectSeq += 1;
    setDetect("idle", "");
    repoUpstreamInput.placeholder = "owner/repo";
    openDialog(addrepoModal, repoPathInput);
  }

  if (addrepoModal) {
    wirePicker(repoMembers, syncRepoMembers);
    if (repoPathInput) {
      repoPathInput.addEventListener("change", scheduleInspect);
      repoPathInput.addEventListener("blur", scheduleInspect);
    }
    if (repoBrowse) {
      repoBrowse.addEventListener("click", function () {
        repoBrowse.disabled = true;
        request("repo.pick", {}, function (err, data) {
          repoBrowse.disabled = false;
          if (err) {
            dialogError(addrepoModal, dialogErrorText(err, "打开文件夹选择器失败"));
            return;
          }
          if (!data || data.cancelled || !data.path) { return; }  // 用户取消：什么都不改
          repoPathInput.value = String(data.path);
          dialogError(addrepoModal, "");
          inspectPath(repoPathInput.value);
        });
      });
    }
    repoCreate.addEventListener("click", function () {
      var path = String(repoPathInput.value || "").trim();
      if (!path) { return; }
      if (railBusy) { return; }
      railBusy = true;
      repoCreate.disabled = true;
      dialogError(addrepoModal, "");
      var upstream = String(repoUpstreamInput.value || "").trim();
      var id = request("repo.bind", { path: path }, function (err, data) {
        railBusy = false;
        repoCreate.disabled = false;
        if (err) {
          dialogError(addrepoModal, dialogErrorText(err, "添加仓库失败"));
          return;
        }
        closeDialog(addrepoModal, false);
        loadRepos();
        var name = data && data.name ? String(data.name) : path;
        var repoId = data && data.repoId ? String(data.repoId) : "";
        if (repoId) { selectRail("repo", repoId, name); }
        toast("已添加仓库「" + name + "」");
        if (upstream) {
          // 诚实：`repo.bind` 没有上游参数（07 §4.14.1），这个字段现在无处可发。
          toast("上游「" + upstream + "」没有内核帧，未发送");
        }
      });
      if (id === null) {
        railBusy = false;
        repoCreate.disabled = false;
        dialogError(addrepoModal, "连接尚未就绪");
      }
    });
  }

  // ---- 右栏收起 / 展开（原型 P:748–753 / :2346–2365） ----
  var SIDE_STORAGE_KEY = "postel.side.hidden";       // 折叠状态是视图偏好（D5 的同一裁决）
  var sideState = { bot: false, code: false };

  function loadSideState() {
    try {
      var raw = window.localStorage.getItem(SIDE_STORAGE_KEY);
      var parsed = raw ? JSON.parse(raw) : null;
      if (parsed && typeof parsed === "object") {
        sideState.bot = parsed.bot === true;
        sideState.code = parsed.code === true;
      }
    } catch (e) { /* 存储不可用：本次会话按内存里的状态走 */ }
    // 原型的演示钩子：?side=hidden（P:2363）
    try {
      if (new URLSearchParams(window.location.search).get("side") === "hidden") {
        sideState.bot = true;
        sideState.code = true;
      }
    } catch (e2) { /* location 异常时忽略 */ }
  }

  function persistSideState() {
    try {
      window.localStorage.setItem(SIDE_STORAGE_KEY, JSON.stringify(sideState));
    } catch (e) { /* 存储不可用：不抛给用户 */ }
  }

  function currentSideSurface() {
    if (mainPane.dataset.view === "repo" && viewRepo.dataset.tab === "code") { return "code"; }
    return "bot";
  }

  function syncSideToggles() {
    var toggles = document.querySelectorAll(".side-toggle");
    for (var i = 0; i < toggles.length; i++) {
      var surface = toggles[i].dataset.side || "bot";
      var hidden = sideState[surface] === true;
      toggles[i].classList.toggle("on", !hidden);
      toggles[i].title = hidden ? "展开右侧栏" : "收起右侧栏";
      toggles[i].setAttribute("aria-label", hidden ? "展开右侧栏" : "收起右侧栏");
      toggles[i].setAttribute("aria-expanded", hidden ? "false" : "true");
    }
  }

  function applySideState() {
    var hidden = sideState[currentSideSurface()] === true;
    document.body.classList.toggle("side-hidden", hidden);
    syncSideToggles();
  }

  document.addEventListener("click", function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest(".side-toggle") : null;
    if (!btn) { return; }
    var surface = btn.dataset.side || "bot";
    sideState[surface] = !sideState[surface];
    persistSideState();
    applySideState();                                // 连点：最后一次动作说了算
  });

  loadSideState();
  applySideState();


  // D09：角色预设只在连上时取一次；弹窗渲染与预选都读它（服务端是唯一事实源）。
  function loadBotPresets() {
    var token = ++botPresetsToken;
    request("bot.presets", {}, function (err, data) {
      if (token !== botPresetsToken) { return; }
      if (err) {
        botPresets = [];
        botPresetsError = err;
        return;
      }
      botPresetsError = null;
      botPresets = data && Array.isArray(data.presets) ? data.presets.slice() : [];
      renderNewBotPresets();
    });
  }

  // 每段的加载器：token 拦旧回包，成功后整份重建（行不累加）。
  function loadRailBots() {
    var token = ++railTokens.bot;
    setRailState("bot", "loading", "正在读取 Bot…");
    request("bot.list", {}, function (err, data) {
      if (token !== railTokens.bot) { return; }
      if (err) { setRailState("bot", "error", railErrorText("bot", err)); return; }
      railBots = Array.isArray(data) ? data : [];
      renderRailBots();
    });
  }

  function loadRailFolders() {
    request("folder.list", {}, function (err, data) {
      railFolders = err ? [] : (Array.isArray(data) ? data : []);
      // 分组先到还是名册先到都行：只要 Bots 段已经渲染过一次，就按新分组重排。
      if (railSections.bot.root.dataset.state === "ready"
          || railSections.bot.root.dataset.state === "empty") {
        renderRailBots();
      }
    });
  }

  function loadRailGroups() {
    var token = ++railTokens.group;
    setRailState("group", "loading", "正在读取群聊…");
    request("group.list", {}, function (err, data) {
      if (token !== railTokens.group) { return; }
      if (err) { setRailState("group", "error", railErrorText("group", err)); return; }
      railGroups = Array.isArray(data) ? data : [];
      renderRailGroups();
    });
  }

  function loadRailRepos() {
    var token = ++railTokens.repo;
    setRailState("repo", "loading", "正在读取仓库…");
    request("repo.list", {}, function (err, data) {
      if (token !== railTokens.repo) { return; }
      if (err) { setRailState("repo", "error", railErrorText("repo", err)); return; }
      railRepos = Array.isArray(data) ? data : [];
      renderRailRepos();
    });
  }

  // 四份数据一起重取（连上 / 重连）。folders 与名册谁先到都能正确分组。
  function loadRail() {
    loadBotPresets();   // D09：连上就取一次（弹窗可能比名册先被打开）
    loadRailFolders();
    loadRailBots();
    loadRailGroups();
    loadRailRepos();
    loadRailMeta();     // U01c：行之外的那一半（状态点 / 时间 / 计数）
  }

  // =========================================================================
  // U01c · 左栏的「元数据」那一半（规格 docs/design/issues/U01c-rail-completeness.md）
  // -------------------------------------------------------------------------
  // 三件事，全部来自真实帧，一个都不从名字推（Q22）：
  //   1. 状态点 + 时间戳（S06/S07）：`thread.list` 给每个 Bot / 群聊的最新会话与 `lastMessageAt`；
  //      `session.get` 给会话状态；`task.latest` 给派活状态；`run.started` / `run.updated`
  //      事件覆盖它们（活数据优先，重连时再按帧重读）。
  //   2. 仓库待审数 `.cnt` 与通知角标（S09/S11）：`candidate.list {repoId, reviewState:
  //      "local_only"}` —— 帧没有全局形式，所以一个仓库一次；读失败就不出数字。
  //   3. 搜索/通知两个面（S11）的显隐与内容。
  // 读不到就说读不到：`null` 不渲染成 0，`pending` 不渲染成「空闲」。
  // =========================================================================
  var railMetaToken = 0;
  var railThreads = { bot: {}, group: {}, repo: {} };   // key → thread 载荷
  var railSessionState = {};      // botId → "active" | "idle"（最近一次读到的会话状态）
  var railTaskState = {};         // botId → task.state（最近一次读到的派活状态）
  var railLiveRun = {};           // botId → {dot, text}：比任何读到的旧值都新
  var railRunBot = {};            // runId → botId（run.updated 不带 botId，用它接上）
  var railPending = {};           // repoId → int（只在读成功时存在）
  var railPendingFailed = {};     // repoId → true（读失败：未知不是 0）
  var railFilter = "";            // 小写搜索串；空 = 不筛
  var railSessionAsked = {};      // botId → 已经问过会话状态（去重，名册/会话先后无序）
  var railTaskAsked = {};         // botId → 已经问过派活状态

  var RAIL_RUN_TEXT = {
    running: { dot: "run", text: "运行中" },
    queued: { dot: "wait", text: "排队中" },
    waiting_approval: { dot: "wait", text: "等待审批" },
    done: { dot: "idle", text: "空闲" },
    failed: { dot: "idle", text: "运行失败" },
    cancelled: { dot: "idle", text: "已停止" },
    interrupted: { dot: "idle", text: "已中断" }
  };

  function railResetMeta() {
    railMetaToken += 1;
    railThreads = { bot: {}, group: {}, repo: {} };
    railSessionState = {};
    railTaskState = {};
    railLiveRun = {};
    railRunBot = {};
    railPending = {};
    railPendingFailed = {};
    railSessionAsked = {};
    railTaskAsked = {};
    setNotifyCount(null);
    applyRailMeta();
  }

  function railBotIdForThread(threadId) {
    var id = String(threadId || "");
    for (var botId in railThreads.bot) {
      if (Object.prototype.hasOwnProperty.call(railThreads.bot, botId)
          && String(railThreads.bot[botId].threadId || "") === id) { return botId; }
    }
    return "";
  }

  // 一个 Bot 的状态：活事件 > 派活任务 > 会话 > 空闲。
  // 「没有会话行」确实是空闲：内核在 run 开始执行之前就 `ensure_session`，所以真有回合在跑时
  // 一定读得到 active。这里不猜、也不看名字。
  function railStatusFor(botId) {
    if (railLiveRun[botId]) { return railLiveRun[botId]; }
    var task = railTaskState[botId];
    if (task === "running") { return RAIL_RUN_TEXT.running; }
    if (task === "queued") { return RAIL_RUN_TEXT.queued; }
    if (railSessionState[botId] === "active") { return RAIL_RUN_TEXT.running; }
    return { dot: "idle", text: "空闲" };
  }

  function railTimeText(epochSeconds) {
    if (!epochSeconds) { return ""; }
    // 复用收件箱那个相对时间（同一个页面里只有一份时间文案）。
    return relativeTime(Number(epochSeconds), Date.now());
  }

  // 把读到的/事件带来的元数据贴到**已经存在的行**上（不重建 DOM，不打断焦点与选中）。
  function applyRailMeta() {
    var rows = railEl.querySelectorAll(".cbot");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var botId = String(row.dataset.railBotId || "");
      var bot = botById(botId);
      var status = railStatusFor(botId);
      var dot = row.querySelector(".rkb-dot");
      if (dot) {
        dot.className = "rkb-dot " + status.dot;
        dot.title = "状态：" + status.text;
      }
      var snip = row.querySelector(".snip");
      if (snip && bot) {
        var folder = bot.folderId ? folderNameOf(String(bot.folderId)) : "";
        // 状态是文字，不只是颜色（U01a-S07）：snippet 第一段就是它。
        // D09：角色徽标也要在这里重建——`textContent = …` 会把 makeRailBotRow 放进去的
        // badge 节点一起抹掉（U01c 的元数据回填晚于名册渲染）。顺序保持 U01c 的契约：
        // **状态文字是第一段**，角色徽标其后，再是权限与分组。
        snip.textContent = "";
        snip.appendChild(document.createTextNode(status.text + " · "));
        snip.appendChild(roleBadge(bot.role));
        snip.appendChild(document.createTextNode(
          " 权限 " + String(bot.permission || "—") + (folder ? " · " + folder : "")));
      }
      var time = row.querySelector(".t");
      var thread = railThreads.bot[botId];
      if (time) {
        time.textContent = thread ? railTimeText(thread.lastMessageAt) : "";
        time.title = thread
          ? (thread.lastMessageAt ? "最近一条消息" : "这个 Bot 还没有消息")
          : "还没有会话";
      }
      row.dataset.railMeta = "ready";
    }
    var groups = railEl.querySelectorAll(".cgroup");
    for (var g = 0; g < groups.length; g++) {
      var groupRow = groups[g];
      var groupId = String(groupRow.dataset.railGroupId || "");
      var groupTime = groupRow.querySelector(".t");
      if (groupTime) {
        var groupThread = railThreads.group[groupId];
        groupTime.textContent = groupThread ? railTimeText(groupThread.lastMessageAt) : "";
      }
    }
    var repos = railEl.querySelectorAll(".crepo");
    for (var r = 0; r < repos.length; r++) {
      applyRepoCount(repos[r], String(repos[r].dataset.railRepoId || ""));
    }
  }

  function applyRepoCount(row, repoId) {
    var count = railPending[repoId];
    var existing = row.querySelector(".cnt");
    if (typeof count !== "number" || count <= 0) {
      if (existing && existing.parentNode) { existing.parentNode.removeChild(existing); }
      row.dataset.railPending = railPendingFailed[repoId] ? "unknown"
        : (typeof count === "number" ? "0" : "");
      return;
    }
    var pill = existing;
    if (!pill) {
      pill = document.createElement("span");
      pill.className = "cnt";
      // U06：收件箱徽标（`.icnt`）如果已经在行里，`.cnt` 要插在它**前面**——两个胶囊的
      // 右对齐由 CSS 的 `.cnt { margin-left:auto }` + `.cnt + .icnt { margin-left:4px }` 决定。
      var inboxPill = row.querySelector(".icnt");
      if (inboxPill) { row.insertBefore(pill, inboxPill); }
      else { row.appendChild(pill); }
    }
    pill.textContent = String(count);
    pill.title = count + " 个待审变更";
    row.dataset.railPending = String(count);
  }

  function railPendingTotal() {
    var total = 0;
    var known = false;
    var failed = false;
    for (var repoId in railPending) {
      if (!Object.prototype.hasOwnProperty.call(railPending, repoId)) { continue; }
      total += railPending[repoId];
      known = true;
    }
    for (var key in railPendingFailed) {
      if (Object.prototype.hasOwnProperty.call(railPendingFailed, key)) { failed = true; }
    }
    return { total: total, known: known, failed: failed };
  }

  function setNotifyCount(total) {
    var badge = document.getElementById("rail-notify-count");
    if (!badge) { return; }
    if (typeof total === "number" && total > 0) {
      badge.textContent = String(total);
      badge.hidden = false;
    } else {
      badge.textContent = "";
      badge.hidden = true;   // 0 或未知都不出数字
    }
  }

  function renderNotifyBody() {
    var body = document.getElementById("rail-notify-body");
    if (!body) { return; }
    body.textContent = "";
    if (railRepos.length === 0) {
      var none = document.createElement("p");
      none.className = "crail-pop-empty";
      none.textContent = "还没有绑定仓库";
      body.appendChild(none);
      return;
    }
    var shown = 0;
    for (var i = 0; i < railRepos.length; i++) {
      var repo = railRepos[i];
      var repoId = String(repo.repoId || "");
      var count = railPending[repoId];
      if (typeof count !== "number" || count <= 0) { continue; }
      shown += 1;
      var item = document.createElement("button");
      item.type = "button";
      item.className = "crail-pop-item";
      var name = document.createElement("span");
      name.className = "n";
      name.textContent = String(repo.name || "（未命名仓库）");
      var c = document.createElement("span");
      c.className = "c";
      c.textContent = count + " 待审";
      item.appendChild(name);
      item.appendChild(c);
      (function (id, repoName) {
        item.addEventListener("click", function () {
          closeRailNotify();
          selectRail("repo", id, repoName);
        });
      }(repoId, String(repo.name || "")));
      body.appendChild(item);
    }
    var failed = false;
    for (var key in railPendingFailed) {
      if (Object.prototype.hasOwnProperty.call(railPendingFailed, key)) { failed = true; }
    }
    if (shown === 0) {
      var empty = document.createElement("p");
      empty.className = "crail-pop-empty";
      empty.textContent = failed ? "读取待审变更失败：数量未知" : "没有待审变更";
      body.appendChild(empty);
    }
  }

  function refreshNotify() {
    var info = railPendingTotal();
    // 有任何一个仓库读失败 → 总数未知，不出数字（未知不渲染成 0）。
    setNotifyCount(info.failed ? null : info.total);
    renderNotifyBody();
  }

  function loadRailMeta() {
    var token = ++railMetaToken;
    request("thread.list", { limit: 100 }, function (err, data) {
      if (token !== railMetaToken) { return; }
      if (!err && Array.isArray(data)) {
        for (var i = 0; i < data.length; i++) {
          var thread = data[i] || {};
          var kind = String(thread.kind || "");
          var key = kind === "bot" ? String(thread.botId || "")
            : kind === "group" ? String(thread.groupId || "")
              : kind === "repo" ? String(thread.repoId || "") : "";
          if (!key) { continue; }
          // thread.list 已按 lastMessageAt desc 排好：每个键的第一条就是最新的。
          if (!railThreads[kind] || railThreads[kind][key]) { continue; }
          railThreads[kind][key] = thread;
        }
      }
      loadRailSessions(token);
      loadRailPending(token);
      applyRailMeta();
    });
  }

  // 会话状态：每个「有会话」的 Bot 一次 `session.get`（帧没有批量形式）。按 botId 去重，
  // 所以名册先到还是会话先到都能补齐；重连时 `railResetMeta` 清空重来。
  function loadRailSessions(token) {
    for (var botId in railThreads.bot) {
      if (!Object.prototype.hasOwnProperty.call(railThreads.bot, botId)) { continue; }
      if (railSessionAsked[botId]) { continue; }
      var thread = railThreads.bot[botId];
      if (!thread || !thread.threadId) { continue; }
      railSessionAsked[botId] = true;
      (function (id, threadId) {
        request("session.get", { threadId: String(threadId), botId: id }, function (err, data) {
          if (token !== railMetaToken) { return; }
          if (!err && data && typeof data.state === "string") {
            railSessionState[id] = data.state;
          }
          applyRailMeta();
        });
      }(botId, thread.threadId));
    }
  }

  // 派活状态：每个 Bot 一次 `task.latest`。同样按 botId 去重（名册到了再补一轮）。
  function railLoadPerBot(token) {
    for (var i = 0; i < railBots.length; i++) {
      var botId = String(railBots[i].botId || "");
      if (!botId || railTaskAsked[botId]) { continue; }
      railTaskAsked[botId] = true;
      (function (id) {
        request("task.latest", { botId: id }, function (err, data) {
          if (token !== railMetaToken) { return; }
          if (!err && data && typeof data.state === "string") {
            railTaskState[id] = data.state;
          }
          applyRailMeta();
        });
      }(botId));
    }
  }

  // 每个仓库的待审计数（也是通知角标的来源）。一个仓库一次，失败单独记账。
  function loadRailPending(token) {
    for (var i = 0; i < railRepos.length; i++) {
      (function (repoId) {
        request("candidate.list", { repoId: repoId, reviewState: "local_only" },
          function (err, data) {
            if (token !== railMetaToken) { return; }
            if (err) {
              delete railPending[repoId];
              railPendingFailed[repoId] = true;
            } else if (Array.isArray(data)) {
              delete railPendingFailed[repoId];
              railPending[repoId] = data.length;
            }
            applyRailMeta();
            refreshNotify();
          });
      }(String(railRepos[i].repoId || "")));
    }
    refreshNotify();
  }

  // 活数据：`run.started` / `run.updated` 一到就改点（不等下一次读帧）。
  // 注意：这两个 topic 也可能被会话渲染器认领（打开的那个会话），所以这个钩子挂在上游，
  // 与认领无关——左栏的状态不该取决于你正开着哪个会话。
  function railNoteRun(topic, data) {
    if (!data) { return; }
    var runId = String(data.runId || "");
    var botId = data.botId ? String(data.botId) : (railRunBot[runId] || "");
    if (!botId && data.threadId) { botId = railBotIdForThread(String(data.threadId)); }
    if (!botId && topic === "run.started") {
      var threadId = String(data.threadId || "");
      if (threadId) {
        for (var b = 0; b < railBots.length; b++) {
          var candidate = railThreads.bot[String(railBots[b].botId || "")];
          if (candidate && String(candidate.threadId || "") === threadId) {
            botId = String(railBots[b].botId || "");
            break;
          }
        }
      }
    }
    if (!botId) { return; }
    if (runId) { railRunBot[runId] = botId; }
    var state = String(data.state || "");
    railLiveRun[botId] = RAIL_RUN_TEXT[state] || { dot: "idle", text: "空闲" };
    applyRailMeta();
  }

  // ---- 搜索（U01c-S11）：筛已经渲染好的行，不发帧（D3） ----
  // `data-state` 仍归「加载/空/错」那一轴；筛选是第二根轴（`#rail[data-filtering]`），
  // 两根轴互不改写，所以「筛不到」永远不会被显示成「没有数据」。
  function railRowHaystack(row) {
    var parts = [];
    var nm = row.querySelector(".nm");
    var sub = row.querySelector(".snip") || row.querySelector(".grp");
    if (nm) { parts.push(nm.textContent || ""); }
    if (sub) { parts.push(sub.textContent || ""); }
    return parts.join(" ").toLowerCase();
  }

  function applyRailFilter() {
    var query = railFilter.toLowerCase();
    var filtering = query !== "";
    if (filtering) { railEl.dataset.filtering = "1"; }
    else { delete railEl.dataset.filtering; }
    var kinds = [
      { section: "sec-bots", rows: "#rail-bots-list .cbot", folders: true },
      { section: "sec-groups", rows: "#rail-groups-list .cgroup", folders: false },
      { section: "sec-repos", rows: "#rail-repos-list .crepo", folders: false }
    ];
    for (var k = 0; k < kinds.length; k++) {
      var spec = kinds[k];
      var section = document.getElementById(spec.section);
      if (!section) { continue; }
      // 第一轮：每行自己是否命中。
      var rows = section.querySelectorAll(spec.rows);
      for (var i = 0; i < rows.length; i++) {
        rows[i].dataset.railHit = (!filtering
          || railRowHaystack(rows[i]).indexOf(query) >= 0) ? "1" : "0";
      }
      // 第二轮：分组。命中分组名 = 命中这个分组的全部行（用户找的是"那个分组里的东西"）；
      // 否则分组只在有命中行时留场。
      if (spec.folders) {
        var folders = section.querySelectorAll(".bot-folder");
        for (var f = 0; f < folders.length; f++) {
          var folderName = folders[f].querySelector(".fn");
          var byName = folderName && filtering
            && String(folderName.textContent || "").toLowerCase().indexOf(query) >= 0;
          var keep = !filtering || byName;
          var kids = folders[f].querySelectorAll(".cbot");
          if (byName) {
            for (var c = 0; c < kids.length; c++) { kids[c].dataset.railHit = "1"; }
          }
          if (!keep) {
            for (var d = 0; d < kids.length; d++) {
              if (kids[d].dataset.railHit === "1") { keep = true; break; }
            }
          }
          folders[f].hidden = !keep;
        }
      }
      // 第三轮：按命中标记真正显隐，并数出可见行。
      var visible = 0;
      for (var r = 0; r < rows.length; r++) {
        var hitRow = rows[r].dataset.railHit !== "0";
        rows[r].hidden = !hitRow;
        if (hitRow) { visible += 1; }
      }
      section.dataset.nomatch = filtering && visible === 0 ? "1" : "0";
    }
  }

  function setRailFilter(value) {
    railFilter = String(value || "").trim();
    applyRailFilter();
  }

  function openRailSearch() {
    var box = document.getElementById("rail-search");
    var input = document.getElementById("rail-search-input");
    var btn = document.getElementById("rail-search-btn");
    if (!box || !input) { return; }
    box.hidden = false;
    if (btn) { btn.setAttribute("aria-expanded", "true"); }
    input.focus();
    input.select();
  }

  function closeRailSearch() {
    var box = document.getElementById("rail-search");
    var input = document.getElementById("rail-search-input");
    var btn = document.getElementById("rail-search-btn");
    if (!box || !input) { return; }
    box.hidden = true;
    input.value = "";
    setRailFilter("");
    if (btn) { btn.setAttribute("aria-expanded", "false"); }
  }

  function closeRailNotify() {
    var pop = document.getElementById("rail-notify-pop");
    var btn = document.getElementById("rail-notify");
    if (!pop) { return; }
    pop.hidden = true;
    if (btn) { btn.setAttribute("aria-expanded", "false"); }
  }

  function toggleRailNotify() {
    var pop = document.getElementById("rail-notify-pop");
    var btn = document.getElementById("rail-notify");
    if (!pop) { return; }
    var open = pop.hidden;
    pop.hidden = !open;
    if (btn) { btn.setAttribute("aria-expanded", open ? "true" : "false"); }
    if (open) {
      renderNotifyBody();
      // 打开时重读一次：角标是连接那一刻的账，用户点开时它应该是最新的。
      loadRailPending(railMetaToken);
    }
  }

  // 左栏外设的接线（U01c）。三个入口共用 U01b 已有的四个弹窗——这里不新建任何创建路径。
  (function wireRailPeripherals() {
    var searchBtn = document.getElementById("rail-search-btn");
    var searchInput = document.getElementById("rail-search-input");
    var notifyBtn = document.getElementById("rail-notify");
    var notifyPop = document.getElementById("rail-notify-pop");
    var offlineRetry = document.getElementById("rail-offline-retry");
    if (offlineRetry) {
      offlineRetry.addEventListener("click", function () {
        if (typeof reconnect === "function") { reconnect(); }
      });
    }
    var newBot = document.getElementById("new-bot");
    var newGroup = document.getElementById("new-group-inline");
    var botsAdd = document.getElementById("rail-bots-add");
    var groupsAdd = document.getElementById("rail-groups-add");
    var reposAdd = document.getElementById("rail-repos-add");

    function open(kind) {
      if (kind === "bot") { openNewBotDialog(); }
      else if (kind === "group") { openGroupDialog(); }
      else if (kind === "repo") { openRepoDialog(); }
    }
    if (newBot) { newBot.addEventListener("click", function () { open("bot"); }); }
    if (newGroup) { newGroup.addEventListener("click", function () { open("group"); }); }
    if (botsAdd) { botsAdd.addEventListener("click", function () { open("bot"); }); }
    if (groupsAdd) { groupsAdd.addEventListener("click", function () { open("group"); }); }
    if (reposAdd) { reposAdd.addEventListener("click", function () { open("repo"); }); }

    if (searchBtn) {
      searchBtn.addEventListener("click", function () {
        var box = document.getElementById("rail-search");
        closeRailNotify();
        if (box && !box.hidden) { closeRailSearch(); } else { openRailSearch(); }
      });
    }
    if (searchInput) {
      searchInput.addEventListener("input", function () { setRailFilter(searchInput.value); });
      searchInput.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") { ev.preventDefault(); closeRailSearch(); }
      });
    }
    if (notifyBtn) {
      notifyBtn.addEventListener("click", function () {
        closeRailSearch();
        toggleRailNotify();
      });
    }
    document.addEventListener("click", function (ev) {
      if (!notifyPop || notifyPop.hidden) { return; }
      var target = ev.target;
      if (notifyPop.contains(target) || (notifyBtn && notifyBtn.contains(target))) { return; }
      closeRailNotify();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && notifyPop && !notifyPop.hidden) { closeRailNotify(); }
    });
  }());

  // S18 D6：`hint` 是「为什么断了 / 下一步做什么」。连上或重连中必须清掉，
  // 否则上一次的「内核不可达」会留在屏幕上给一次成功的连接陪跑。
  function setState(state, text, hint) {
    statusEl.dataset.state = state;
    statusText.textContent = text;
    if (hint) { statusHint.textContent = hint; statusHint.hidden = false; }
    else { statusHint.textContent = ""; statusHint.hidden = true; }
    button.style.display = state === "disconnected" ? "inline-block" : "none";
    button.disabled = false;
    // U10 / U01a-S21：左栏也有一条自己的离线行（原因 + 重连）；连上/重连中就收掉。
    if (typeof setRailOffline === "function") {
      setRailOffline(state === "disconnected", hint || text);
    }
    content.classList.toggle("stale", state !== "connected");
    setRepoState(state, text);
    // U02：断连时输入条如实说「未知」，不假装还能发（规格 D10 / B14）；右栏的读帧失败
    // 各自会显示映射后的错误，这里只保证输入条立刻变成 disabled。
    // U04：断连横幅 + 恢复后只重取**当前**页（不白屏、不重放全部请求）。
    if (typeof u04OnConnection === "function") { u04OnConnection(state); }
    // U06：收件箱的断连横幅与恢复重读（只影响已经打开的收件箱，不影响别的视图）。
    if (typeof ixOnConnection === "function") { ixOnConnection(state); }
    if (typeof syncChatComposer === "function") {
      var chatKeys = ["bot", "group", "repo"];
      for (var ci = 0; ci < chatKeys.length; ci++) {
        syncChatComposer(chatSurfaces[chatKeys[ci]]);
      }
    }
  }

  // 「没连上」≠「没有仓库」（D1）：连接没就绪时只显示状态文案，**不**显示空列表提示。
  // 具体的显隐由 CSS 的 `#repos[data-state=…]` 决定；这里只改一个属性（T8：别逐个 style.display）。
  function setRepoState(state, text) {
    if (state === "loading") { repoState.textContent = "正在加载…"; }
    else if (state === "reconnecting") { repoState.textContent = "正在连接内核…"; }
    else if (state === "connected") { repoState.textContent = "已连接"; }
    else { repoState.textContent = "已断开：内核没有连着，仓库列表未知"; }
    reposEl.dataset.state = state === "connected" ? "ready" : state;
    if (state === "connected") {
      // 连接恢复：差异面板若还停在 idle（断连时已被清空），把「已断开」文案换回提示。
      // **不**自动重发 diff（D9：diff 是查询历史动作，重放会覆盖用户正在看的对比）。
      if (diffEl.dataset.state === "idle") { diffState.textContent = DIFF_HINT; }
      loadRepos();
      loadRail();   // U01a：连上/重连 → 左栏三段一起重取（规格 D6）
      // U07：设置的唯一真值是服务端（settings.get）；连上就取一次，断连时下面会清成未知。
      loadSettings();
      return;
    }
    resetRail();    // U01a：断连 → 三段清空并回「已断开：…未知」，绝不显示空列表
    repoEmpty.hidden = true;
    reposError.hidden = true;
    bindInput.disabled = true;
    bindButton.disabled = true;
    // S4 D6：断连/重连中分支面板回 idle 并**清空列表**——不许留着旧数据装新鲜。
    // 选中仓库保留（不清 selectedRepoId）：重连后 renderRepos 会沿 loadRepos 同一条路径重取。
    resetBranches("idle", state === "disconnected"
      ? "已断开：分支列表未知"
      : "正在连接内核…");
    // S5 D9：差异面板同一纪律——断连回 idle + 「已断开：差异未知」+ 清空，不留旧 diff。
    resetDiff("idle", state === "disconnected" ? "已断开：差异未知" : "正在连接内核…");
    // S6 D8：Bots 与 charter 两个面板一起回 idle 并清空（不留旧 charter）。选中的 Bot
    // 与 repo 强绑定，不清 selectedBotId：重连后由 renderBots 重放（D8）。
    resetBots("idle", state === "disconnected" ? "已断开：Bot 列表未知" : "正在连接内核…");
    resetCharter("idle", state === "disconnected" ? "已断开：charter 未知" : "正在连接内核…");
    // S7 D9：工作区卡片同一纪律——断连回 idle + 「已断开：工作区未知」+ 清空路径/分支。
    resetWorkspace("idle", state === "disconnected" ? "已断开：工作区未知" : "正在连接内核…");
    // S9：Agent 检测结果属于上一次连接，断连后不许留着装新鲜（重连要重新点检测）。
    resetAgent("idle", state === "disconnected"
      ? "已断开：Agent 状态未知"
      : AGENT_HINT);
    // S10：派活卡片同一纪律。任务属于上一次连接——内核重启后它的 worker 已经不在了，
    // 留着「运行中」的灯就是撒谎； taskId 也一并清（evt 只认连接内产生的任务）。
    resetTask("idle", state === "disconnected" ? "已断开：任务状态未知" : TASK_HINT);
    resetAudit("idle", state === "disconnected" ? "已断开：审计未知" : "正在连接内核…");
    resetCandidate("idle", CANDIDATE_HINT);   // S11：候选也属于上一次连接
    resetInbox("idle", INBOX_HINT);           // S12：收件箱也属于上一次连接
    resetContext("idle", state === "disconnected"
      ? "已断开：上下文未知" : "正在连接内核…");  // S17：上下文清单也属于上一次连接
    // U07：设置属于**上一次**连接——不保留、也不假装保存过。面板重开时再取。
    settingsWritable = false;
    currentSettings = null;
    setSettingsBusy(false);
    setSettingsNote(state === "disconnected" ? "已断开：设置未知" : "正在连接内核…",
      state === "disconnected" ? "error" : "");
  }

  // 可读中文错误（07 §1.3 按码映射；表外的码给通用文案，不把服务端 message 贴到页面上）
  function errorText(code) { return ERROR_TEXT[code] || UNKNOWN_CODE_TEXT; }

  function showRepoError(text) { reposError.textContent = text; reposError.hidden = false; }
  function clearRepoError() { reposError.textContent = ""; reposError.hidden = true; }

  // 一行仓库：名称 + 默认分支（验收 1 要求两个都要显示）。
  // S4 起整行可选中（D6）：tabindex + role=button，click 与 Enter/Space 都能选，
  // 选中时 data-selected="true"。文本一律 textContent（仓库名是用户数据）。
  function renderRepos(list) {
    repoList.textContent = "";               // 先清空再重建，避免旧行残留
    for (var i = 0; i < list.length; i++) {
      var repo = list[i] || {};
      var repoId = String(repo.repoId || "");
      var repoName = String(repo.name || "（未命名）");
      // S5 D9：点分支行时 base = 仓库 defaultBranch。存在这里而不是 selectRepo 的参数上，
      // 是为了不改 S4 的既有行结构/回调形状。
      repoDefaultBranches[repoId] = repo.defaultBranch || null;
      var li = document.createElement("li");
      li.dataset.repoId = repoId;
      li.tabIndex = 0;                       // 键盘可达：Tab 能聚焦，Enter/Space 能选
      li.setAttribute("role", "button");
      var name = document.createElement("span");
      name.className = "repo-name";
      name.textContent = repoName;
      var meta = document.createElement("span");
      meta.className = "repo-meta";
      meta.textContent = "默认分支 " + (repo.defaultBranch || "（未知）");
      li.appendChild(name);
      li.appendChild(meta);
      // S12 D1：入口在仓库条目下（不新增第 8 个 tab）。stopPropagation 防止冒泡
      // 触发整行的 selectRepo 两次；入口自己选仓库并展开收件箱。
      var inboxLink = document.createElement("span");
      inboxLink.className = "repo-inbox-link";
      inboxLink.tabIndex = 0;
      inboxLink.setAttribute("role", "button");
      inboxLink.textContent = "变更收件箱";
      (function (rowId, rowName) {
        var openInbox = function (ev) {
          ev.stopPropagation();
          if (ev.preventDefault) { ev.preventDefault(); }
          selectRepo(rowId, rowName);   // 内部已 loadInbox()
          inboxEl.scrollIntoView({ block: "nearest" });
        };
        inboxLink.addEventListener("click", openInbox);
        inboxLink.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            openInbox(ev);
          }
        });
      }(repoId, repoName));
      li.appendChild(inboxLink);
      // 闭包捕获当前行的 id/name：回调里不能用循环变量（var 是函数作用域）
      (function (rowId, rowName) {
        li.addEventListener("click", function () { selectRepo(rowId, rowName); });
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();             // 防 Space 滚动页面
            selectRepo(rowId, rowName);
          }
        });
      }(repoId, repoName));
      repoList.appendChild(li);
    }
    // 只有「真的拿到了一个（可能为空的）列表」时才能说「还没有仓库」
    repoEmpty.hidden = list.length !== 0;
    // U01a：一次 repo.list，两处渲染（规格 D9）。放在 `stillListed` 的早退之前——没选仓库时
    // 这一段也会 return，早退之后再赋值就等于"左栏仓库段永远停在绑定前"。
    railRepos = Array.isArray(list) ? list : [];
    if (railSections.repo.root.dataset.state !== "loading") { renderRailRepos(); }
    // U06：仓库列表一到就补一轮收件箱计数（徽标与 chrome 链接都吃这一份服务端计数）。
    // 放在 `stillListed` 早退**之前**：没有选中仓库时下面会 return，早退之后调用就永远等不到
    // 第一次读（与 U01a D9 的注释同一个坑）。
    if (typeof ixLoadRailCounts === "function") { ixLoadRailCounts(); }
    if (typeof ixApplyDeepLink === "function") { ixApplyDeepLink(); }
    // 列表是整体重建的：**必须恢复选中标记**，否则每次 repo.list 都会把选中样式冲掉（D6）。
    var stillListed = false;
    for (var j = 0; j < list.length; j++) {
      if (String((list[j] || {}).repoId || "") === selectedRepoId) { stillListed = true; break; }
    }
    if (!stillListed) {
      // 选中的仓库从列表里消失（解绑 / 换了库）：回 idle 并清空（D6）
      selectedRepoId = null;
      selectedRepoName = "";
      selectedBotId = null;
      selectedBotName = "";
      resetBranches("idle", "从左侧选择一个仓库");
      resetDiff("idle", DIFF_HINT);   // S5 D9：差异面板一起清空，不留上一个仓库的对比
      resetBots("idle", BOT_HINT);    // S6 D8：Bots 与 charter 一起回 idle（选中的 Bot 随仓库消失）
      resetCharter("idle", CHARTER_HINT);
      resetWorkspace("idle", WORKSPACE_HINT);   // S7 D9：工作区同理
      resetTask("idle", TASK_HINT);   // S10：派活卡片跟着 Bot 走，Bot 作废它就作废
      resetCandidate("idle", CANDIDATE_HINT);  // S11：候选跟着仓库走
      resetInbox("idle", INBOX_HINT);           // S12：收件箱跟着仓库走
      return;
    }
    applyRepoSelection();
    loadBranches();   // 重连且仍有选中仓库 → 与 loadRepos 同一条路径自动重取（D6）
    loadBots();       // S6 D8：重连仍选中仓库 → 重取 bot.list（charter 面板不清空）
    loadWorkspace();  // S7 D9：重连仍选中仓库 → 重取 worktree.list（D4：git 是事实源）
    loadLatestCandidate();  // S11：重连后候选也重取（连接不保存订阅状态）
    loadInbox();            // S12：重连后收件箱也重取（筛选保留，列表重读）
  }

  function loadRepos() {
    bindInput.disabled = false;
    bindButton.disabled = false;
    if (!request("repo.list", {}, function (err, data) {
      if (err) { showRepoError("读取仓库列表失败（" + err + "）"); return; }
      renderRepos(Array.isArray(data) ? data : []);
    })) { showRepoError("连接尚未就绪"); }
  }

  // -------------------------------------------------------------------------
  // 分支面板（S4 D6）。三条纪律：
  //   1. 显隐只由 CSS 的 `#branches[data-state=…]` 决定，这里只改 data-state 与 hidden（T8）；
  //   2. 断连时回 idle 并清空（resetBranches），选中仓库保留给重连自动重取；
  //   3. 快速切仓库时旧回包不能覆盖新结果（branchRequestToken）。
  // -------------------------------------------------------------------------

  function branchErrorText(code) {
    return ERROR_TEXT[code] || BRANCH_ERROR_FALLBACK;   // 表外的码不显示"绑定失败"
  }

  function branchesTitleText() {
    return selectedRepoId ? ("分支 · " + selectedRepoName) : "分支";
  }

  function resetBranches(state, text) {
    branchRequestToken += 1;            // 让在途请求的回包作废
    branchesEl.dataset.state = state;
    branchesTitle.textContent = branchesTitleText();
    branchesState.textContent = text;
    branchList.textContent = "";
    branchesError.textContent = "";
    branchesError.hidden = true;
    branchEmpty.hidden = true;
  }

  function applyRepoSelection() {
    var rows = repoList.querySelectorAll("li[data-repo-id]");
    for (var i = 0; i < rows.length; i++) {
      if (selectedRepoId !== null && rows[i].dataset.repoId === selectedRepoId) {
        rows[i].dataset.selected = "true";
        rows[i].setAttribute("aria-current", "true");
      } else {
        delete rows[i].dataset.selected;
        rows[i].removeAttribute("aria-current");
      }
    }
  }

  // 一行分支：.branch-name / .branch-sha（8 位）/ .branch-current（仅当前，文本「当前」）/
  // .branch-upstream（**有** upstream 才创建；null 时连 span 都不建，不放占位符）。
  function renderBranches(list) {
    branchList.textContent = "";
    for (var i = 0; i < list.length; i++) {
      var branch = list[i] || {};
      var branchName = String(branch.name || "");
      var li = document.createElement("li");
      li.dataset.branchName = branchName;
      // S5 D9：分支行键盘可达（与左栏仓库行一致）；click 与 Enter/Space 走同一条路径。
      li.tabIndex = 0;
      li.setAttribute("role", "button");
      (function (rowName) {
        li.addEventListener("click", function () { selectBranch(rowName); });
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();     // 防 Space 滚动页面
            selectBranch(rowName);
          }
        });
      }(branchName));
      var name = document.createElement("span");
      name.className = "branch-name";
      name.textContent = branchName;
      var sha = document.createElement("span");
      sha.className = "branch-sha";
      sha.textContent = String(branch.sha || "");
      li.appendChild(name);
      li.appendChild(sha);
      if (branch.upstream) {
        var upstream = document.createElement("span");
        upstream.className = "branch-upstream";
        upstream.textContent = "上游 " + String(branch.upstream);
        li.appendChild(upstream);
      }
      if (branch.isCurrent) {
        var current = document.createElement("span");
        current.className = "branch-current";
        current.textContent = "当前";
        li.appendChild(current);
      }
      branchList.appendChild(li);
    }
    applyBranchSelection();   // 列表整体重建：恢复选中标记（同 renderRepos 的纪律）
  }

  function loadBranches() {
    if (selectedRepoId === null) { return; }
    var repoId = selectedRepoId;
    var token = ++branchRequestToken;
    branchesTitle.textContent = branchesTitleText();
    branchesEl.dataset.state = "loading";
    branchesState.textContent = "正在读取分支…";
    branchList.textContent = "";        // 换仓库时先清掉上一个仓库的分支，不混着显示
    branchesError.textContent = "";
    branchesError.hidden = true;
    branchEmpty.hidden = true;
    var id = request("repo.branches", { repoId: repoId }, function (err, data) {
      if (token !== branchRequestToken) { return; }   // 过期回包：切了仓库或已断连
      if (err) {
        branchesEl.dataset.state = "error";
        branchesError.textContent = branchErrorText(err);
        branchesError.hidden = false;
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      renderBranches(rows);
      branchesEl.dataset.state = "ready";
      // 空仓库：ready + 空态（**不是** error、**不是**空白，D6）
      branchEmpty.hidden = rows.length !== 0;
    });
    if (id === null) {                  // 连接没就绪：不装成"这个仓库没有分支"
      if (token === branchRequestToken) { resetBranches("idle", "连接尚未就绪"); }
    }
  }

  // -------------------------------------------------------------------------
  // 差异面板（S5 D9）。三条纪律与分支面板同源：
  //   1. 显隐只由 CSS 的 `#diff[data-state=…]` 与 hidden 属性决定，这里只改这两样（T8）；
  //   2. 断连 / 切仓库回 idle 并清空（resetDiff），不留旧 diff 装新鲜；
  //   3. 快速切换时旧回包不能覆盖新结果（diffRequestToken）。
  // diff 文本一律 textContent：文件名可能是 `<script>`，它是**不可信文本**（05 §4.2 同一精神）。
  // -------------------------------------------------------------------------

  function diffErrorText(code) {
    return ERROR_TEXT[code] || DIFF_ERROR_FALLBACK;   // 表外的码不显示「绑定失败」
  }

  function diffTitleText() {
    return selectedRepoId ? ("差异 · " + selectedRepoName) : "差异";
  }

  // 清内容但**不动**分支行选中：点分支 / 发起请求时用；resetDiff 才连选中一起清。
  function clearDiffContent(state, text) {
    diffRequestToken += 1;            // 让在途请求的回包作废
    diffEl.dataset.state = state;
    diffTitle.textContent = diffTitleText();
    diffState.textContent = text;
    diffError.textContent = "";
    diffError.hidden = true;
    diffTruncated.hidden = true;
    diffStat.textContent = "";
    diffStat.hidden = true;
    diffPatch.textContent = "";
    diffPatch.hidden = true;
  }

  function applyBranchSelection() {
    var rows = branchList.querySelectorAll("li[data-branch-name]");
    for (var i = 0; i < rows.length; i++) {
      if (selectedBranchName !== null && rows[i].dataset.branchName === selectedBranchName) {
        rows[i].dataset.selected = "true";
        rows[i].setAttribute("aria-current", "true");
      } else {
        delete rows[i].dataset.selected;
        rows[i].removeAttribute("aria-current");
      }
    }
  }

  function resetDiff(state, text) {   // 切仓库 / 断连 / 清空：连分支行选中一起清
    selectedBranchName = null;
    clearDiffContent(state, text);
    applyBranchSelection();
  }

  // D9 的行分类顺序**必须照这个顺序判**：`+++ `/`--- ` 是文件头，不能算 add/del；
  // `+`/`-` 前缀不能先判。`\\` 开头是 "\\ No newline at end of file" 这种元信息行。
  function diffLineKind(line) {
    if (line.indexOf("diff --git ") === 0 || line.indexOf("index ") === 0
      || line.indexOf("new file mode ") === 0 || line.indexOf("deleted file mode ") === 0
      || line.indexOf("old mode ") === 0 || line.indexOf("new mode ") === 0
      || line.indexOf("\\\\") === 0) { return "meta"; }
    if (line.indexOf("@@") === 0) { return "hunk"; }
    if (line.indexOf("+++ ") === 0 || line.indexOf("--- ") === 0) { return "meta"; }
    if (line.indexOf("+") === 0) { return "add"; }
    if (line.indexOf("-") === 0) { return "del"; }
    return "ctx";
  }

  function renderDiffPatch(patch) {
    diffPatch.textContent = "";       // 重建前先扔掉旧行
    var lines = patch.split("\\n");
    for (var i = 0; i < lines.length; i++) {
      if (lines[i] === "" && i === lines.length - 1) { continue; }  // 末尾换行不算内容
      var row = document.createElement("div");
      row.className = "diff-line diff-" + diffLineKind(lines[i]);
      row.textContent = lines[i];     // 不可信文本：只进 textContent
      diffPatch.appendChild(row);
    }
  }

  function diffStatText(stat) {
    return String(stat.filesChanged || 0) + " 个文件 · +" + String(stat.insertions || 0)
      + " −" + String(stat.deletions || 0);
  }

  function requestDiff(base, head) {
    if (selectedRepoId === null) { return; }
    var repoId = selectedRepoId;
    var token = ++diffRequestToken;
    diffEl.dataset.state = "loading";
    diffTitle.textContent = diffTitleText();
    diffState.textContent = "正在读取差异…";
    diffError.textContent = "";
    diffError.hidden = true;
    diffTruncated.hidden = true;
    diffStat.textContent = "";
    diffStat.hidden = true;
    diffPatch.textContent = "";
    diffPatch.hidden = true;
    var id = request("repo.diff", { repoId: repoId, base: base, head: head },
      function (err, data) {
        if (token !== diffRequestToken) { return; }   // 过期回包：切了仓库 / 断连 / 换了对比
        if (err) {
          diffEl.dataset.state = "error";
          diffError.textContent = diffErrorText(err);  // 按码映射，不看 message
          diffError.hidden = false;
          return;
        }
        var payload = data || {};
        var stat = payload.stat || {};
        var patch = typeof payload.patch === "string" ? payload.patch : "";
        diffEl.dataset.state = "ready";
        diffStat.textContent = diffStatText(stat);
        diffStat.hidden = false;
        renderDiffPatch(patch);
        diffPatch.hidden = patch === "";               // 空差异只显示统计（D6）
        diffTruncated.hidden = payload.truncated !== true;
      });
    if (id === null) {                                 // 连接没就绪：不装成"正在读"
      if (token === diffRequestToken) { resetDiff("idle", "连接尚未就绪"); }
    }
  }

  // 点分支行（S5 D9）：填两个输入框 → 默认分支本身 / 无默认分支时不发请求。
  function selectBranch(name) {
    if (selectedRepoId === null) { return; }
    var defaultBranch = repoDefaultBranches[selectedRepoId] || null;
    selectedBranchName = name;
    diffBase.value = defaultBranch === null ? "" : defaultBranch;
    diffHead.value = name;
    clearDiffContent("idle", DIFF_HINT);
    applyBranchSelection();
    if (defaultBranch === null) {
      diffState.textContent = "不知道默认分支（HEAD 未指向分支），请在上方填两个 ref";
      return;
    }
    if (defaultBranch === name) {
      diffState.textContent = "这是默认分支，选择其它分支查看差异";
      return;
    }
    requestDiff(defaultBranch, name);
  }

  // 手动提交（S5 D9）：trim 后任一为空 → #diff-error 显示提示、data-state 保持原样。
  function submitDiff() {
    var base = diffBase.value.trim();
    var head = diffHead.value.trim();
    if (!base || !head) {
      diffError.textContent = "请填 base 和 head";
      diffError.hidden = false;
      return;
    }
    if (selectedRepoId === null) {
      diffError.textContent = "先选择一个仓库";
      diffError.hidden = false;
      return;
    }
    requestDiff(base, head);
  }

  // -------------------------------------------------------------------------
  // Bots 与 charter（S6 D8）。三条纪律与分支/差异面板同源：
  //   1. 显隐只由 CSS 的 `#bots[data-state=…]` / `#charter[data-state=…]` 与 hidden 决定；
  //   2. 切仓库 / 断连：两个面板都回 idle 并清空（不留旧 charter 装新鲜）；
  //   3. 快速切换时旧回包不能覆盖新结果（botRequestToken / charterRequestToken）。
  // charter 全文只进 textContent：它是用户可编辑文本，等于不可信输入（05 §4.2 同一精神）。
  // -------------------------------------------------------------------------

  function botErrorText(code) {
    return ERROR_TEXT[code] || BOT_ERROR_FALLBACK;
  }

  // S8 D8：两个面板的码 → 文案。全局 ERROR_TEXT 里 NOT_SUPPORTED 是「仓库含非 UTF-8 的名称」
  // （S5 的语义），在这里显示那句话就是撒谎——所以这几条在面板里各自覆盖。
  function botCreateErrorText(code) {
    if (code === "INVALID_PARAMS") {
      return "名字不合法：1–32 位，小写字母开头，只能用小写字母、数字和连接符";
    }
    if (code === "ALREADY_EXISTS") { return "这个仓库已经有叫这个名字的 Bot"; }
    if (code === "NOT_SUPPORTED") { return "第一版不支持这个权限级别（L3 / L4）"; }
    return ERROR_TEXT[code] || "新建 Bot 失败";
  }

  function permissionErrorText(code) {
    if (code === "INVALID_PARAMS") { return "找不到这个 Bot"; }
    if (code === "NOT_SUPPORTED") { return "第一版不支持这个权限级别（L3 / L4）"; }
    return ERROR_TEXT[code] || "改权限失败";
  }

  function charterErrorText(code) {
    // INVALID_PARAMS 在 charter 场景 = botId 查不到（D6）；不显示 S3 绑定场景的「路径参数不合法」。
    if (code === "INVALID_PARAMS") { return "找不到这个 Bot"; }
    return ERROR_TEXT[code] || CHARTER_ERROR_FALLBACK;
  }

  function charterTitleText() {
    return selectedBotId ? ("Charter · " + selectedBotName) : "Charter";
  }

  function resetBots(state, text) {
    botRequestToken += 1;                 // 让在途请求的回包作废
    botsEl.dataset.state = state;
    botsState.textContent = text;
    botList.textContent = "";
    botsError.textContent = "";
    botsError.hidden = true;
    botEmpty.hidden = true;
    closeBotCreate(true);                 // S8：切仓库 / 断连时收掉半填的表单，别让它悬着
  }

  function applyBotSelection() {
    var rows = botList.querySelectorAll("li[data-bot-id]");
    for (var i = 0; i < rows.length; i++) {
      if (selectedBotId !== null && rows[i].dataset.botId === selectedBotId) {
        rows[i].dataset.selected = "true";
        rows[i].setAttribute("aria-current", "true");
      } else {
        delete rows[i].dataset.selected;
        rows[i].removeAttribute("aria-current");
      }
    }
  }

  // 一行 Bot：名字 + 权限徽标 + 职责摘要（charter 第一段；空 charter 是「尚未填写职责」）。
  // 整行可选中（D8）：tabindex + role=button，click 与 Enter/Space 同一条路径。
  function renderBots(list) {
    botList.textContent = "";
    botPermissions = {};   // 列表是徽标与 charter 下拉的共同事实源：整份重建，不留旧值
    for (var i = 0; i < list.length; i++) {
      var bot = list[i] || {};
      var rowId = String(bot.botId || "");
      var rowName = String(bot.name || "（未命名）");
      var li = document.createElement("li");
      li.dataset.botId = rowId;
      li.tabIndex = 0;
      li.setAttribute("role", "button");
      (function (botId, botName) {
        li.addEventListener("click", function () { selectBot(botId, botName); });
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();           // 防 Space 滚动页面
            selectBot(botId, botName);
          }
        });
      }(rowId, rowName));
      var name = document.createElement("span");
      name.className = "bot-name";
      name.textContent = rowName;
      var badge = document.createElement("span");
      badge.className = "bot-permission";
      badge.textContent = String(bot.permission || "");
      var granted = badge.textContent;
      if (granted !== "L0" && granted !== "L1" && granted !== "L2" && granted !== "L2+") {
        badge.dataset.unavailable = "true";
        badge.textContent += "（不可用）";
      }
      var summary = document.createElement("span");
      summary.className = "bot-charter-summary";
      summary.textContent = String(bot.charterSummary || "");
      // D8：记忆目录来自 bot.list 的 memoryPath（memory.charter.get 只回 content/rev）。
      botMemoryPaths[rowId] = String(bot.memoryPath || "");
      botPermissions[rowId] = String(bot.permission || "");
      li.appendChild(name);
      li.appendChild(badge);
      li.appendChild(summary);
      botList.appendChild(li);
    }
    // 只有「真的拿到了一个（可能为空的）列表」时才能说「这个仓库还没有 Bot」
    botEmpty.hidden = list.length !== 0;
    // S7 D9：工作区卡片作用在这个仓库的**第一个** Bot 上（M1 只有一个 builder）。拿到它才允许
    // 点「分配工作区」——按钮会一直灰着，而不是点了才报「还没有 Bot」。
    workspaceBotId = list.length > 0 ? (String((list[0] || {}).botId || "") || null) : null;
    workspaceBotName = list.length > 0 ? String((list[0] || {}).name || "") : "";
    if (workspaceEl.dataset.state === "ready") {
      workspaceAcquire.disabled = workspaceBotId === null || workspaceBusy;
      workspaceBot.textContent = workspaceBotText(workspaceBotName);
    }
    var stillListed = false;
    for (var j = 0; j < list.length; j++) {
      if (String((list[j] || {}).botId || "") === selectedBotId) { stillListed = true; break; }
    }
    if (!stillListed) {
      // 选中的 Bot 从列表里消失：回 idle 并清空（D8）；不动 repo 层的选中状态
      selectedBotId = null;
      selectedBotName = "";
      resetCharter("idle", CHARTER_HINT);
      return;
    }
    applyBotSelection();
    // 断连重置过面板（选中 Bot 仍与 repo 绑定）：重连后把 charter 重放回来。**不清空**
    // 已显示的 charter——重放只在 idle 时发生（D8 的「不清空」）。
    if (charterEl.dataset.state === "idle" && selectedBotId !== null) {
      loadCharter(selectedBotId, selectedBotName);
    }
  }

  function loadBots() {
    if (selectedRepoId === null) { resetBots("idle", BOT_HINT); return; }
    var repoId = selectedRepoId;
    var token = ++botRequestToken;
    closeBotCreate(true);   // 列表要重读了：半填的表单不该跨过一次加载留着
    botsEl.dataset.state = "loading";
    botsState.textContent = "正在读取 Bot…";
    botList.textContent = "";
    botsError.textContent = "";
    botsError.hidden = true;
    botEmpty.hidden = true;
    request("bot.list", { repoId: repoId }, function (err, data) {
      if (token !== botRequestToken) { return; }   // 过期回包：切了仓库或已断连
      if (err) {
        botsEl.dataset.state = "error";
        botsError.textContent = botErrorText(err);  // 按码映射，不看 message
        botsError.hidden = false;
        return;
      }
      renderBots(Array.isArray(data) ? data : []);
      botsEl.dataset.state = "ready";
    });
  }

  // -------------------------------------------------------------------------
  // 新建 Bot（S8 D8）。三条纪律：
  //   1. 表单开关只看 hidden；按钮只在 ready 出现（CSS 管，不碰 style.display）；
  //   2. 创建成功后**重新拉一次 bot.list**——排序与徽标的事实源在服务端，页面不拼列表；
  //   3. 错误按**码**映射，不把服务端 message 贴到页面上（05 §4.2）。
  // -------------------------------------------------------------------------

  function syncBotCreateButton() {
    botCreateSubmit.disabled = botCreateBusy || botCreateForm.hidden;
  }

  function openBotCreate() {
    botCreateForm.hidden = false;
    botCreateName.value = "";
    botCreatePermission.value = "L1";   // D2：默认级别，改由人
    botCreateError.textContent = "";
    botCreateError.hidden = true;
    syncBotCreateButton();
    botCreateName.focus();
  }

  // `silent`：别抢焦点（切换仓库 / 重读列表时，用户的眼睛不在这个表单上）。
  function closeBotCreate(silent) {
    var wasOpen = !botCreateForm.hidden;
    botCreateForm.hidden = true;
    botCreateName.value = "";
    botCreatePermission.value = "L1";
    botCreateError.textContent = "";
    botCreateError.hidden = true;
    botCreateBusy = false;
    syncBotCreateButton();
    if (wasOpen && silent !== true) { botNew.focus(); }
  }

  function submitBotCreate() {
    if (botCreateBusy || selectedRepoId === null || botCreateForm.hidden) { return; }
    var repoId = selectedRepoId;
    var name = botCreateName.value.trim();   // 只削空白：名字白名单由内核判（D3）
    botCreateBusy = true;
    botCreateError.textContent = "";
    botCreateError.hidden = true;
    syncBotCreateButton();
    request("bot.create", {
      repoId: repoId,
      name: name,
      permission: botCreatePermission.value
    }, function (err, data) {
      botCreateBusy = false;
      syncBotCreateButton();
      if (selectedRepoId !== repoId) { return; }   // 切了仓库：回包作废
      if (err) {
        botCreateError.textContent = botCreateErrorText(err);
        botCreateError.hidden = false;
        botCreateName.focus();   // 失败后光标回到能改的地方（提交按钮此时刚被重新启用）
        return;
      }
      if (!data) {
        botCreateError.textContent = "新建 Bot 失败";
        botCreateError.hidden = false;
        return;
      }
      closeBotCreate();
      loadBots();
      loadRailBots();   // U01a：新建的 Bot 也属于全局名册，左栏一段同步刷新
      loadRailRepos();  // 新 Bot 的 originRepoId 会改变仓库行的头像
    });
  }

  function resetCharter(state, text) {
    charterRequestToken += 1;
    charterEl.dataset.state = state;
    charterTitle.textContent = charterTitleText();
    charterState.textContent = text;
    charterError.textContent = "";
    charterError.hidden = true;
    charterMemory.textContent = "";
    charterMemory.hidden = true;
    charterContent.textContent = "";
    charterContent.hidden = true;
    // 在途的改权限回包也别再把控件解冻到"已重置"的面板上
    charterPermission.disabled = false;
    charterPermission.value = "";
  }

  // S8 D8：权限下拉的值只来自 botPermissions（bot.list 的同一份事实）。
  // 库里若有选项之外的值（手改过 DB），这里落成未选中——不假装认识它。
  function renderCharterPermission(botId) {
    charterPermission.value = String(botPermissions[botId] || "");
  }

  function loadCharter(botId, botName) {
    var token = ++charterRequestToken;
    charterEl.dataset.state = "loading";
    charterTitle.textContent = "Charter · " + botName;
    charterState.textContent = "正在读取 charter…";
    charterError.textContent = "";
    charterError.hidden = true;
    charterMemory.textContent = "";
    charterMemory.hidden = true;
    charterContent.textContent = "";
    charterContent.hidden = true;
    renderCharterPermission(botId);
    request("memory.charter.get", { botId: botId }, function (err, data) {
      if (token !== charterRequestToken) { return; }  // 过期回包：切了仓库/Bot 或已断连
      if (err) {
        charterEl.dataset.state = "error";
        charterError.textContent = charterErrorText(err);
        charterError.hidden = false;
        return;
      }
      var payload = data || {};
      charterEl.dataset.state = "ready";
      // D9：显示绝对路径原样（状态根可被 POSTEL_HOME 覆盖，伪装 ~ 是假话）。
      charterMemory.textContent = "记忆目录：" + String(botMemoryPaths[botId] || "");
      charterMemory.hidden = false;
      charterContent.textContent = String(payload.content == null ? "" : payload.content);
      charterContent.hidden = false;
      renderCharterPermission(botId);   // 回包可能比 renderBots 晚：再对一次
    });
  }

  // S8 D8：人改权限（05 §2.3：Bot 永不能改自己的级别——本方法只挂在人的入口上）。
  // 失败时把下拉**回滚**到服务端仍持有的值：控件不能声称一个内核拒绝了的改动。
  function submitPermissionChange() {
    if (selectedBotId === null || charterPermission.disabled) { return; }
    var botId = selectedBotId;
    var wanted = charterPermission.value;
    var previous = String(botPermissions[botId] || "");
    if (!wanted || wanted === previous) { return; }
    charterPermission.disabled = true;
    charterError.textContent = "";
    charterError.hidden = true;
    request("bot.set_permission", { botId: botId, permission: wanted }, function (err, data) {
      charterPermission.disabled = false;
      if (selectedBotId !== botId) { return; }   // 切了 Bot：回包作废
      if (err) {
        charterPermission.value = previous;
        charterError.textContent = permissionErrorText(err);
        charterError.hidden = false;
        return;
      }
      botPermissions[botId] = String((data || {}).permission || wanted);
      charterPermission.value = botPermissions[botId];
      updateTaskPermissionNote();
      loadBots();   // 左栏徽标由 bot.list 渲染：一处事实源，两处一起更新
      loadRailBots();   // U01a：名册同步（权限文案在左栏行的 .snip 里）
    });
  }

  // -------------------------------------------------------------------------
  // 工作区卡片（S7 D9）。四条纪律：
  //   1. 显隐只由 `#workspace[data-state=…]` 与 hidden 属性决定（T8）；
  //   2. 路径 / 分支 / Bot 名只进 textContent；
  //   3. 选仓库只**读**（worktree.list），分配与回收才是写；
  //   4. 错误按**码**映射（07 §1.3），不把服务端 message 贴到页面上（05 §4.2）。
  // -------------------------------------------------------------------------

  function workspaceErrorText(code) {
    return ERROR_TEXT[code] || WORKSPACE_ERROR_FALLBACK;   // 表外的码不显示"绑定失败"
  }

  // 卡片作用在哪个 Bot 上：**说出来**，别让人猜（D9）。没有 Bot 时指向那个动作（S8 起可建）。
  function workspaceBotText(name) {
    return name ? ("Bot：" + name) : "Bot：（还没有 Bot，先新建一个）";
  }

  // 本地文案（不是服务端 message）：连接没就绪 / 这个仓库还没有 Bot。
  function showWorkspaceNote(text) {
    workspaceEl.dataset.state = "error";
    workspaceError.textContent = text;
    workspaceError.hidden = false;
  }

  function showWorkspaceError(code) {
    showWorkspaceNote(workspaceErrorText(code));
    workspaceAcquire.disabled = workspaceBotId === null;
    workspaceRelease.disabled = false;
  }

  function resetWorkspace(state, text) {
    workspaceRequestToken += 1;      // 让在途请求的回包作废（切仓库 / 断连）
    workspaceBusy = false;
    workspaceEl.dataset.state = state;
    workspaceState.textContent = text;
    workspaceError.textContent = "";
    workspaceError.hidden = true;
    workspaceEmpty.hidden = true;
    workspaceDetails.hidden = true;
    workspaceBot.textContent = "";
    workspacePath.textContent = "";
    workspaceBranch.textContent = "";
    workspaceAcquire.disabled = true;
    workspaceRelease.disabled = false;
  }

  // 有工作区 → 路径 / 分支；没有 → 「还没有分配」。**空不是错误**（D7 第 3 行）。
  function renderWorkspace(entry) {
    workspaceEl.dataset.state = "ready";
    workspaceAcquire.disabled = workspaceBotId === null || workspaceBusy;
    workspaceRelease.disabled = false;
    workspaceBot.textContent = workspaceBotText(entry ? entry.botName : workspaceBotName);
    if (!entry) {
      workspaceDetails.hidden = true;
      workspaceEmpty.hidden = false;
      workspacePath.textContent = "";
      workspaceBranch.textContent = "";
      return;
    }
    workspacePath.textContent = "路径：" + String(entry.path || "");
    workspaceBranch.textContent = "分支：" + String(entry.branch || "");
    workspaceEmpty.hidden = true;
    workspaceDetails.hidden = false;
  }

  function loadWorkspace() {
    if (selectedRepoId === null) { resetWorkspace("idle", WORKSPACE_HINT); return; }
    resetWorkspace("loading", "正在读取工作区…");
    var token = workspaceRequestToken;
    var id = request("worktree.list", { repoId: selectedRepoId }, function (err, data) {
      if (token !== workspaceRequestToken) { return; }   // 过期回包：切了仓库或已断连
      if (err) { showWorkspaceError(err); return; }
      var rows = Array.isArray(data) ? data : [];
      var mine = null;
      for (var i = 0; i < rows.length; i++) {
        // 卡片只关心它自己的 Bot（D9）；别的 Bot 的工作区不属于这张卡。
        if (workspaceBotId !== null && String((rows[i] || {}).botId || "") === workspaceBotId) {
          mine = rows[i];
          break;
        }
      }
      if (mine === null && rows.length > 0) { mine = rows[0]; }
      renderWorkspace(mine);
    });
    if (id === null) { showWorkspaceNote("连接尚未就绪"); }
  }

  function submitWorkspace() {
    if (workspaceBusy || selectedRepoId === null) { return; }
    if (workspaceBotId === null) { showWorkspaceNote("这个仓库还没有 Bot"); return; }
    var params = { repoId: selectedRepoId, botId: workspaceBotId };
    var base = workspaceBase.value.trim();
    if (base) { params.baseRef = base; }   // 空 = 交给内核用默认分支（D8）
    workspaceBusy = true;
    workspaceAcquire.disabled = true;
    workspaceRelease.disabled = true;
    workspaceError.hidden = true;
    var token = workspaceRequestToken;
    var id = request("worktree.acquire", params, function (err, data) {
      if (token !== workspaceRequestToken) { return; }
      workspaceBusy = false;
      if (err) { showWorkspaceError(err); return; }   // 含 BAD_BASE_REF / WORKTREE_CONFLICT
      renderWorkspace(data && typeof data === "object" ? data : null);
    });
    if (id === null) {
      workspaceBusy = false;
      showWorkspaceNote("连接尚未就绪");
    }
  }

  function releaseWorkspace() {
    if (workspaceBusy || selectedRepoId === null || workspaceBotId === null) { return; }
    workspaceBusy = true;
    workspaceAcquire.disabled = true;
    workspaceRelease.disabled = true;
    workspaceError.hidden = true;
    var token = workspaceRequestToken;
    var id = request("worktree.release", { repoId: selectedRepoId, botId: workspaceBotId },
      function (err) {
        if (token !== workspaceRequestToken) { return; }
        workspaceBusy = false;
        if (err) { showWorkspaceError(err); return; }   // 脏工作区 → WORKTREE_CONFLICT
        loadWorkspace();   // 重新读事实：目录与注册记录都没了（D4，不自己编结果）
      });
    if (id === null) {
      workspaceBusy = false;
      showWorkspaceNote("连接尚未就绪");
    }
  }

  // ---- Agent 通道（S9 D9 / D10）----

  // D10：面板**自己的**码 → 文案。全局 ERROR_TEXT 里 `ADAPTER_UNAVAILABLE` 说的是
  // 「内核找不到 git 命令」——那是 S3 的绑定场景，复用会让用户以为自己的 git 坏了。
  function agentErrorText(code) {
    if (code === "ADAPTER_UNAVAILABLE") {
      // A01 之后没有外部 Agent 命令：这个码的含义是"没有可用的模型提供方"。
      return "没有可用的模型提供方：检查设置里的 provider / model";
    }
    if (code === "ADAPTER_TIMEOUT") { return "Agent 握手超时（30 秒），可以重试"; }
    if (code === "NOT_SUPPORTED") { return "第一版不支持这个参数"; }
    return ERROR_TEXT[code] || AGENT_ERROR_FALLBACK;
  }

  // 四态只由 data-state 与 hidden 决定（T8）。错误态**不**禁按钮：它就是重试入口（D9）。
  function resetAgent(state, text) {
    agentEl.dataset.state = state;
    agentState.textContent = text;
    if (state !== "error") { agentError.hidden = true; agentError.textContent = ""; }
    if (state !== "ready") { agentDetail.hidden = true; agentFlags.textContent = ""; }
    agentBusy = state === "loading";
    agentDetect.disabled = agentBusy;
    agentDetect.textContent = state === "error" ? "重试" : "检测 Agent";
  }

  function renderAgent(data) {
    var flags = (data && data.flags) || [];
    var name = data && data.agentName ? String(data.agentName) : "未知";
    var version = data && data.agentVersion ? String(data.agentVersion) : "未知";
    agentKind.textContent = "通道：" + String((data && data.agentKind) || "（未知）");
    agentVersion.textContent = "Agent：" + name + " " + version;
    agentProtocol.textContent = "protocolVersion：" +
      String(data && data.protocolVersion !== undefined ? data.protocolVersion : "未知");
    agentElapsed.textContent = "握手耗时：" + String((data && data.elapsedMs) || 0) + " ms";
    agentFlags.textContent = "";
    for (var i = 0; i < flags.length; i++) {
      var li = document.createElement("li");
      li.textContent = String(flags[i]);   // Agent 报的字符串，只进 textContent
      agentFlags.appendChild(li);
    }
    if (flags.length === 0) {
      var none = document.createElement("li");
      none.textContent = "（这次握手没有声明任何能力）";
      agentFlags.appendChild(none);
    }
    agentDetail.hidden = false;
    agentEl.dataset.state = "ready";
    agentState.textContent = "可用";
    agentBusy = false;
    agentDetect.disabled = false;
    agentDetect.textContent = "重新检测";
    agentError.hidden = true;
  }

  function showAgentError(code) {
    resetAgent("error", "不可用");
    agentError.textContent = agentErrorText(code);
    agentError.hidden = false;
  }

  // 先问 `agent.list` 拿通道 id，再握手：页面**不知道**任何通道名（D1 的禁令同样适用于
  // 前端）。顺带让「一个通道都没登记」和「通道在但握手失败」显示成不同的话。
  function detectAgent() {
    if (agentBusy) { return; }
    resetAgent("loading", "正在读取通道…");
    var id = request("agent.list", {}, function (err, list) {
      if (err) { showAgentError(err); return; }
      var channel = (list && list.length > 0) ? list[0] : null;
      if (channel === null) {
        resetAgent("error", "不可用");
        agentError.textContent = "内核没有登记任何 Agent 通道";
        agentError.hidden = false;
        return;
      }
      resetAgent("loading", "正在握手（最多 30 秒）…");
      var requested = request("agent.capabilities", { agentKind: String(channel.agentKind) },
        function (handshakeError, data) {
          if (handshakeError) { showAgentError(handshakeError); return; }
          renderAgent(data && typeof data === "object" ? data : {});
        });
      if (requested === null) {
        resetAgent("error", "连接尚未就绪");
        agentError.textContent = "连接尚未就绪，先重连内核";
        agentError.hidden = false;
      }
    });
    if (id === null) {
      resetAgent("error", "连接尚未就绪");
      agentError.textContent = "连接尚未就绪，先重连内核";
      agentError.hidden = false;
    }
  }

  function selectBot(botId, botName) {
    if (!botId) { return; }
    selectedBotId = botId;
    selectedBotName = botName;
    applyBotSelection();
    loadCharter(botId, botName);
    // S10：选中的 Bot 变了，卡片跟踪的任务也随之作废——上一个 Bot 的任务不归这个灯管。
    resetTask("ready", TASK_HINT);
    resetCandidate("idle", CANDIDATE_HINT);  // S11：换 Bot 就不跟上一个 Bot 的候选
    // S15：选 Bot 后也查一次（onopen 时可能还没选 Bot）——只有 interrupted 会覆盖 ready。
    restoreInterruptedTask();
    loadAudit(botId);  // S16：选中 Bot 后读该 Bot 的权限裁决
    loadContext(botId);  // S17：选中 Bot 后读本次会注入的上下文清单
  }

  // S17 D8：上下文来源清单。只改 data-state / textContent，安全渲染（契约测试守着）。
  function resetContext(state, text) {
    contextEl.dataset.state = state;
    contextState.textContent = text;
    contextEmpty.hidden = state !== "empty";
    contextList.textContent = "";
  }

  function loadContext(botId) {
    resetContext("loading", "正在读取上下文清单…");
    // request 的回调形状是 (err, data)：err 为 null 才是成功（07 §1.3 按码映射）。
    request("memory.context.preview", { botId: botId }, function (err, data) {
      if (err || !data) {
        resetContext("error", "读取上下文清单失败");
        return;
      }
      var sources = Array.isArray(data.sources) ? data.sources : [];
      contextList.textContent = "";
      if (sources.length === 0) { resetContext("empty", ""); return; }
      contextEmpty.hidden = true;
      for (var i = 0; i < sources.length; i++) {
        var row = sources[i] || {};
        var li = document.createElement("li");
        if (row.truncated === true) { li.dataset.truncated = "true"; }
        li.textContent = String(row.path || "") + " · " + String(row.level || "")
          + " · " + String(row.bytes || 0) + " B"
          + (row.truncated === true ? "（超出预算，未注入）" : "");
        contextList.appendChild(li);
      }
      contextState.textContent = data.conflict === true
        ? "⚠ 规范冲突：派活将被阻断（共 " + sources.length + " 项，注入 "
          + Number(data.totalBytes || 0) + " B）"
        : "共 " + sources.length + " 项，注入 " + Number(data.totalBytes || 0)
          + " B，省略 " + Number(data.omittedBytes || 0) + " B";
      contextEl.dataset.state = "ready";
    });
  }

  // S16 D6：审计里出现 FALLBACK = 该 Bot 的权限在当前 Agent 上无法真正阻断 → 徽标标不可用。
  // 用 data 驱动而不是静态文案：v1 Agent 被拒后，页面下一次读审计就会如实显示。
  function markPermissionUnavailable(botId) {
    var rows = botList.querySelectorAll("li[data-bot-id]");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset.botId !== botId) { continue; }
      var badge = rows[i].querySelector(".bot-permission");
      if (badge && badge.dataset.unavailable !== "true") {
        badge.dataset.unavailable = "true";
        badge.textContent = badge.textContent + "（不可用）";
      }
    }
  }

  // S18 D5：审计面板的显隐只有两种"有内容"态：ready（有记录）/ empty（0 条）。
  // 注意 `request` 的回调形状是 `(err, data)`——S16 曾把它写成 `(frame)`，
  // 于是 `!frame` 永远为真、面板永远显示「审计读取失败」（D9）。
  function resetAudit(state, text) {
    auditEl.dataset.state = state;
    auditState.textContent = text;
    auditEmpty.hidden = state !== "empty";
    auditList.textContent = "";
  }

  function loadAudit(botId) {
    resetAudit("loading", "正在读取审计…");
    request("audit.list", { botId: botId }, function (err, data) {
      if (err) {
        resetAudit("error", "审计读取失败（" + errorText(err) + "）");
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      resetAudit(rows.length === 0 ? "empty" : "ready",
        rows.length === 0 ? "" : "共 " + rows.length + " 条");
      var hasFallback = false;
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i] || {};
        var li = document.createElement("li");
        var effect = String(row.effect || "").toLowerCase();
        if (effect === "fallback") { hasFallback = true; }
        li.dataset.effect = effect;
        li.textContent = String(row.at || "") + " " + String(row.action || "")
          + " " + String(row.resource || "") + " → " + effect;
        auditList.appendChild(li);
      }
      if (hasFallback) { markPermissionUnavailable(botId); }
    });
  }

  // ---- 派活卡片（S10） ------------------------------------------------------
  // 状态灯五种：idle（没选 Bot）/ ready（选了 Bot，没在跟任务）/ running / done / error。
  // 显示什么由 data-state 决定；这里只改属性与文本（T8：别逐个 style.display）。

  // S18 D7：L0 不是静默禁用——同屏告诉用户"为什么不能派、去哪改"。
  // 文案直接取 `ERROR_TEXT.PERMISSION_DENIED`（api/errors.py 注入），不复制第二份。
  function updateTaskPermissionNote() {
    var permission = selectedBotId ? String(botPermissions[selectedBotId] || "") : "";
    var blocked = permission === "L0";
    taskPermissionNote.textContent = blocked ? String(ERROR_TEXT.PERMISSION_DENIED || "") : "";
    taskPermissionNote.hidden = !blocked;
    if (blocked) { taskDispatch.disabled = true; }
    return blocked;
  }

  function resetTask(state, text) {
    taskBusy = false;
    currentTaskId = null;
    taskEl.dataset.state = state;
    taskState.textContent = text;
    taskError.textContent = "";
    taskError.hidden = true;
    taskDetails.hidden = true;
    taskIdLine.textContent = "";
    taskStatusLine.textContent = "";
    taskPrompt.value = "";
    lastTaskPrompt = "";
    taskDispatch.disabled = !selectedBotId;
    if (selectedBotId) { updateTaskPermissionNote(); } else { taskPermissionNote.hidden = true; }
    taskCancel.hidden = true;
    taskRerun.hidden = true;
  }

  function showTaskError(text) { taskError.textContent = text; taskError.hidden = false; }

  // 把一个任务载荷（dispatch 的应答或 evt 的 data）落到卡片上。
  function trackTask(taskId, state, errorCode) {
    currentTaskId = taskId;
    taskDetails.hidden = false;
    taskIdLine.textContent = "任务 " + taskId;
    var label = TASK_STATE_TEXT[state] || state;
    taskStatusLine.textContent = errorCode ? label + "（" + errorCode + "）" : label;
    taskRerun.hidden = true;
    if (state === "running" || state === "queued") {
      taskEl.dataset.state = "running";
      taskCancel.hidden = false;
    } else if (state === "succeeded" || state === "cancelled") {
      taskEl.dataset.state = "done";
      taskCancel.hidden = true;
    } else if (state === "interrupted") {
      // S15：内核重启导致 worker 消失——专用态，显式重跑，绝不自动派。
      taskEl.dataset.state = "interrupted";
      taskCancel.hidden = true;
      taskRerun.hidden = false;
    } else {  // failed / 表外状态：不隐藏 details，用户能看见并重派
      taskEl.dataset.state = "error";
      taskCancel.hidden = true;
    }
  }

  function submitTask() {
    var prompt = taskPrompt.value.trim();
    clearTaskError();
    if (!prompt) { showTaskError("请输入一句话指令"); return; }
    if (!selectedBotId) { showTaskError(TASK_HINT); return; }
    taskBusy = true;
    taskDispatch.disabled = true;
    request("task.dispatch", { botId: selectedBotId, prompt: prompt }, function (err, data) {
      taskBusy = false;
      taskDispatch.disabled = false;
      if (err) {
        // BUSY / PERMISSION_DENIED 按码映射（ERROR_TEXT 注入）；其它的码走卡片自己的兜底。
        showTaskError(err === "BUSY" || err === "PERMISSION_DENIED"
          ? errorText(err) : TASK_ERROR_FALLBACK + "（" + err + "）");
        return;
      }
      lastTaskPrompt = prompt;  // S15：重跑时填回输入框（用户可改写）
      taskPrompt.value = "";
      // 应答只有 {taskId, state, botId}：以它为起点建卡，后续变化由 task.updated 接管。
      trackTask(String(data.taskId), String(data.state || "queued"), null);
    });
  }

  // S15：重跑 = 把原 prompt 填回输入框，交给同一条 submitTask 路径 → 内核生成新 taskId。
  // 只在用户显式点击时调用；页面加载 / interrupted 事件都不会走到这里（禁止事项 #4）。
  function rerunTask() {
    if (!lastTaskPrompt) { showTaskError("没有可重跑的指令，请重新输入"); return; }
    taskPrompt.value = lastTaskPrompt;
    submitTask();
  }

  function cancelTask() {
    if (!currentTaskId) { return; }
    taskCancel.disabled = true;
    request("task.cancel", { taskId: currentTaskId }, function (err, data) {
      taskCancel.disabled = false;
      if (err) {
        showTaskError(err === "INVALID_PARAMS" ? "任务已结束，不能再取消" : TASK_ERROR_FALLBACK);
        return;
      }
      if (data && data.taskId) { trackTask(String(data.taskId), String(data.state), null); }
    });
  }

  function clearTaskError() { taskError.textContent = ""; taskError.hidden = true; }

  // S15：重连后（含页面首次加载）查一次该 Bot 最近任务；只有 interrupted 才落到卡片上。
  // 其它状态不碰——不能把上次 succeeded 的旧任务伪装成"当前在跑"（S10 断连纪律）。
  function restoreInterruptedTask() {
    if (!selectedBotId) { return; }
    request("task.latest", { botId: selectedBotId }, function (err, data) {
      if (err || !data || data.state !== "interrupted") { return; }
      lastTaskPrompt = String(data.prompt || "");
      trackTask(String(data.taskId), "interrupted", data.errorCode ? String(data.errorCode) : null);
    });
  }

  // task.updated 事件（S10 D12：载荷恰为 {taskId, state, errorCode?}）。只认卡片正在
  // 跟踪的任务；失败的码也用 ERROR_TEXT 翻译（ADAPTER_UNAVAILABLE 等在表里）。
  function onTaskUpdated(data) {
    if (!data || String(data.taskId) !== currentTaskId) { return; }
    trackTask(String(data.taskId), String(data.state),
      data.errorCode ? String(data.errorCode) : null);
  }

  // ---- 变更收件箱（S12）----------------------------------------------------
  function relativeTime(epochSeconds, nowMs) {
    var delta = (nowMs / 1000) - Number(epochSeconds || 0);
    if (!isFinite(delta) || delta < 60) { return "刚刚"; }
    if (delta < 3600) { return Math.floor(delta / 60) + " 分钟前"; }
    if (delta < 86400) { return Math.floor(delta / 3600) + " 小时前"; }
    return Math.floor(delta / 86400) + " 天前";
  }
  function reviewLabel(state) {
    var labels = { local_only: "仅本地", pushed: "已推远端", pr_open: "PR 待审",
      approved: "已批准", rejected: "已拒绝" };
    return labels[state] || String(state || "");
  }
  function inboxErrorText(code) {
    return code === "REPO_NOT_BOUND" ? "仓库路径已不存在"
      : code === "INVALID_PARAMS" ? "筛选参数不合法" : INBOX_ERROR_FALLBACK;
  }
  function resetInbox(state, text) {
    inboxRequestToken += 1;
    inboxEl.dataset.state = state;
    inboxState.textContent = text;
    inboxList.textContent = "";
    inboxError.textContent = "";
    inboxError.hidden = true;
  }
  function loadInbox() {
    if (!selectedRepoId) { resetInbox("idle", INBOX_HINT); return; }
    var token = ++inboxRequestToken;
    inboxEl.dataset.state = "loading";
    inboxState.textContent = "正在读取收件箱…";
    var filter = inboxFilter.value;
    var params = { repoId: selectedRepoId };
    if (filter !== "all") { params.reviewState = filter; }
    request("candidate.list", params, function (err, data) {
      if (token !== inboxRequestToken) { return; }
      if (err) {
        inboxEl.dataset.state = "error";
        inboxState.textContent = INBOX_ERROR_FALLBACK;
        inboxError.textContent = inboxErrorText(err);
        inboxError.hidden = false;
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      inboxList.textContent = "";
      if (rows.length === 0) {
        inboxEl.dataset.state = "empty";
        inboxState.textContent = "暂无待审变更";
        return;
      }
      var now = Date.now();
      rows.forEach(function (candidate) {
        var li = document.createElement("li");
        li.tabIndex = 0;
        li.setAttribute("role", "button");
        li.dataset.taskId = String(candidate.taskId || "");
        var title = document.createElement("span");
        title.className = "inbox-title";
        title.textContent = "候选 · " + String(candidate.botName || "");
        var badge = document.createElement("span");
        badge.className = "inbox-state";
        badge.textContent = reviewLabel(candidate.reviewState);
        title.appendChild(badge);
        var meta = document.createElement("span");
        meta.className = "inbox-meta";
        meta.textContent = "+" + String(candidate.insertions || 0) + " −"
          + String(candidate.deletions || 0) + " · "
          + String(candidate.filesChanged || 0) + " 个文件 · "
          + relativeTime(candidate.createdAt, now);
        li.appendChild(title);
        li.appendChild(meta);
        var open = function () {
          var taskId = String(candidate.taskId || "");
          if (!taskId) { return; }
          loadCandidate(taskId);
          candidateEl.scrollIntoView({ block: "nearest" });
        };
        li.addEventListener("click", open);
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();
            open();
          }
        });
        inboxList.appendChild(li);
      });
      inboxEl.dataset.state = "ready";
      inboxState.textContent = "共 " + rows.length + " 条候选";
    });
  }

"""
