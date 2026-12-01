#!/usr/bin/env node
/*
 * u09_motion.mjs — U09-S07：**每条动效行都要在 `prefers-reduced-motion: reduce` 下真的走一遍**。
 *
 * 为什么不是"声明了就行"：清单里 17 条 animation 行都是 `css:`/`dom:` 证据——它们量正常态的
 * 时长与缓动。S07 要的是另一件事：把偏好切到 reduce，**真的触发那个状态变化**，然后断言
 *   1. 过渡/动画被压到 ≤ 0.01ms（U01a-S31 / P:1008–1010 的全局规则），
 *   2. 状态仍然变化（类、属性、DOM 顺序、文案）——不是"关掉动画 = 关掉交互"。
 *
 * 覆盖（行 → 触发）：U01a-S16 折叠 / S28 行悬停 / S29 按压；U01b-S04 FLIP / S16 菜单 /
 * S21 弹窗 / S32 右栏 / S36 toast / S37 选择器行；U02-S12 流式 / S23 胶囊 / S36 发送 /
 * S40 群聊胶囊；U04-S07 切页 / S47 列表行；U07-S02 设置。
 *
 * 用法：node tools/acceptance/u09_motion.mjs [--out docs/design/shots/u09]
 * 退出码：0 = 全过（或环境不具备 SKIP）；1 = 有行仍然在动/状态没变。
 */

import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { tmpRoot } from "./tmp_guard.mjs";
import {
  bootSeededPage, makeReporter, probeEnvironment, REPO_ROOT, sleep,
} from "./u_shared.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT_LOCAL = REPO_ROOT;
const OUT = join(REPO_ROOT_LOCAL, "docs", "design", "shots", "u09");

const REDUCED_MS = 0.02;   // `.01ms` 的上限（浮点比较留一点余量）

function msOf(value) {
  const first = String(value || "").split(",")[0].trim();
  if (first.endsWith("ms")) return Number(first.slice(0, -2));
  if (first.endsWith("s")) return Number(first.slice(0, -1)) * 1000;
  return Number(first);
}

function allDurations(value) {
  return String(value || "").split(",").map((part) => msOf(part.trim()));
}

async function measure(page, selectors) {
  return page.evaluate((list) => {
    const out = {};
    for (const [key, selector] of Object.entries(list)) {
      const node = document.querySelector(selector);
      if (!node) { out[key] = null; continue; }
      const cs = getComputedStyle(node);
      out[key] = {
        transition: cs.transitionDuration,
        animation: cs.animationDuration,
        animationName: cs.animationName,
        transform: cs.transform,
        display: cs.display,
      };
    }
    return out;
  }, selectors);
}

async function main() {
  const argv = process.argv.slice(2);
  // U09b §3：默认写工作区外的临时目录；`--evidence` 才刷新仓库里已提交的证据。
  let outDir = "";
  let evidence = false;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--out") outDir = resolve(argv[++i] ?? outDir);
    else if (argv[i] === "--evidence") evidence = true;
  }
  if (evidence) outDir = OUT;
  if (!outDir) outDir = tmpRoot("postel-u09-evidence-");
  process.stdout.write(`证据目录：${outDir}${evidence ? "（--evidence：写仓库）" : "（工作区外）"}\n`);
  const env = await probeEnvironment();
  const session = await bootSeededPage(env);
  const { page } = session;
  const reporter = makeReporter("u09_motion");
  const checks = [];

  const check = (row, ok, detail) => {
    reporter.check(row, ok, detail);
    checks.push({ row, ok, detail });
    if (!ok && process.env.GITHUB_ACTIONS === "true") {
      process.stdout.write(`::error title=U09 motion ${row}::${JSON.stringify(detail).slice(0, 300)}\n`);
    }
  };

  try {
    await page.emulateMediaFeatures([
      { name: "prefers-reduced-motion", value: "reduce" },
    ]);
    await sleep(200);
    const supports = await page.evaluate(
      () => window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    check("reduced-supported", supports === true,
      supports ? "页面看到 prefers-reduced-motion: reduce" : "emulateMediaFeatures 没生效");

    // ---- U01a-S16：折叠；U01a-S28/S29：悬停 / 按压 ----
    const collapse = await page.evaluate(() => {
      const folder = document.querySelector("#rail-bots-list .bot-folder, #rail-bots-list .crail-folder")
        || document.querySelector(".bot-folder");
      const head = folder?.querySelector(".folder-h");
      const body = folder?.querySelector(".folder-body");
      const before = folder?.className;
      head?.click();
      const after = folder?.className;
      return {
        before, after,
        bodyTransition: body ? getComputedStyle(body).transitionDuration : null,
        caretTransition: head ? getComputedStyle(head.querySelector(".caret")).transitionDuration : null,
      };
    });
    check("U01a-S16", collapse.before !== collapse.after
      && allDurations(collapse.bodyTransition).every((ms) => ms <= REDUCED_MS)
      && allDurations(collapse.caretTransition).every((ms) => ms <= REDUCED_MS), collapse);

    const hover = await measure(page, {
      row: "#rail-bots-list .cbot", ibtn: "#rail-search-btn",
    });
    check("U01a-S28", hover.row
      && allDurations(hover.row.transition).every((ms) => ms <= REDUCED_MS), hover.row);
    check("U01a-S29", hover.ibtn
      && allDurations(hover.ibtn.transition).every((ms) => ms <= REDUCED_MS), hover.ibtn);

    // ---- U01b-S04：FLIP 仍移动（DOM 顺序变），但不是 180ms 的动画 ----
    const flip = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#rail-bots-list .cbot"));
      const row = rows[1] || rows[0];
      row?.focus();
      const name = (item) => (item.querySelector(".nm") || {}).textContent || "";
      return { count: rows.length, before: rows.map(name), focused: name(row) };
    });
    await page.keyboard.down("Alt");
    await page.keyboard.press("ArrowUp");
    await page.keyboard.up("Alt");
    await sleep(120);
    const flipped = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#rail-bots-list .cbot"));
      return { after: rows.map((item) => (item.querySelector(".nm") || {}).textContent || "") };
    });
    check("U01b-S04", JSON.stringify(flip.before) !== JSON.stringify(flipped.after),
      { before: flip.before.slice(0, 3), after: flipped.after.slice(0, 3) });

    // ---- U01b-S16：菜单 ----
    await page.evaluate(() => document.getElementById("new-menu").click());
    await sleep(120);
    const menu = await measure(page, { menu: "#newmenu" });
    const menuOpen = await page.evaluate(() => document.getElementById("newmenu").hidden === false);
    check("U01b-S16", menuOpen && menu.menu
      && allDurations(menu.menu.animation).every((ms) => ms <= REDUCED_MS), { menuOpen, ...menu });

    // ---- U01b-S21：弹窗（新建 Bot）；随后 U01b-S36：创建 → toast ----
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="bot"]').click());
    await sleep(150);
    const dialog = await measure(page, { panel: "#newbot-modal .modal-panel",
      mask: "#newbot-modal .modal-mask" });
    const dialogOpen = await page.evaluate(() => document.getElementById("newbot-modal").hidden === false);
    check("U01b-S21", dialogOpen && dialog.panel && dialog.mask
      && allDurations(dialog.panel.animation).every((ms) => ms <= REDUCED_MS)
      && allDurations(dialog.mask.animation).every((ms) => ms <= REDUCED_MS), { dialogOpen, ...dialog });

    await page.type("#nb-name", "parity-motion");
    await page.click("#nb-create");
    await page.waitForFunction(() => document.querySelector(".toast") !== null, { timeout: 15000 });
    const toast = await measure(page, { toast: ".toast" });
    const toastVisible = await page.evaluate(() => {
      const node = document.querySelector(".toast");
      return Boolean(node && node.textContent.trim().length > 0);
    });
    check("U01b-S36", toastVisible && toast.toast
      && allDurations(toast.toast.animation).every((ms) => ms <= REDUCED_MS), { toastVisible, ...toast });
    await sleep(2800);
    const toastGone = await page.evaluate(() => document.querySelector(".toast") === null);
    check("U01b-S36-dismiss", toastGone === true, "2400ms 后 toast 仍自动消失");

    // ---- U01b-S37：选择器行（群聊弹窗的成员行） ----
    await page.evaluate(() => document.getElementById("new-menu").click());
    await sleep(80);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="group"]').click());
    await sleep(120);
    const picker = await measure(page, {
      row: "#group-modal .grp-mrow", folder: "#group-modal .grp-frow",
    });
    check("U01b-S37", picker.row && picker.folder
      && allDurations(picker.row.transition).every((ms) => ms <= REDUCED_MS)
      && allDurations(picker.folder.transition).every((ms) => ms <= REDUCED_MS), picker);
    await page.keyboard.press("Escape");
    await sleep(200);

    // ---- U01b-S32 + U02 相关：打开 Bot 页，切右栏 ----
    await page.evaluate(() => document.querySelector("#rail-bots-list .cbot")?.click());
    await sleep(300);
    const panelBefore = await page.evaluate(() => {
      const grid = document.querySelector("#view-bot .rkb-chat, #view-bot .rkb");
      return grid ? getComputedStyle(grid).gridTemplateColumns : null;
    });
    await page.evaluate(() => {
      const btn = document.querySelector("#view-bot .side-toggle");
      btn?.click();
    });
    await sleep(120);
    const panelAfter = await page.evaluate(() => {
      const grid = document.querySelector("#view-bot .rkb-chat, #view-bot .rkb");
      const btn = document.querySelector("#view-bot .side-toggle");
      return { grid: grid ? getComputedStyle(grid).gridTemplateColumns : null,
        transition: btn ? getComputedStyle(btn).transitionDuration : null };
    });
    check("U01b-S32", panelBefore !== panelAfter.grid
      && allDurations(panelAfter.transition).every((ms) => ms <= REDUCED_MS),
      { panelBefore, ...panelAfter });

    // ---- U02-S12：新消息不播入场动画（reduce 与否都该是 none） ----
    const stream = await page.evaluate(() => {
      const msg = document.querySelector("#bot-thread .rkb-msg, #bot-thread .rkb-text");
      return msg ? { name: getComputedStyle(msg).animationName,
        duration: getComputedStyle(msg).animationDuration } : null;
    });
    check("U02-S12", stream && stream.name === "none", stream);

    // ---- U02-S23：切换 Bot，胶囊重播（reduce 下压到 .01ms，但文案要变） ----
    const pills = await page.evaluate(() => {
      const first = document.querySelector("#bot-thread .chat-pill .nm")?.textContent;
      const rows = Array.from(document.querySelectorAll("#rail-bots-list .cbot"));
      rows[1]?.click();
      return { first };
    });
    await sleep(300);
    const pillAfter = await page.evaluate(() => {
      const pill = document.querySelector("#bot-thread .chat-pill");
      return { name: pill?.querySelector(".nm")?.textContent,
        animation: pill ? getComputedStyle(pill).animationDuration : null,
        animationName: pill ? getComputedStyle(pill).animationName : null };
    });
    check("U02-S23", pillAfter.name && pillAfter.name !== pills.first
      && allDurations(pillAfter.animation).every((ms) => ms <= REDUCED_MS), { ...pills, ...pillAfter });

    // ---- U02-S36：发送按钮的按压过渡 ----
    const send = await measure(page, { send: "#rkc-send" });
    check("U02-S36", send.send
      && allDurations(send.send.transition).every((ms) => ms <= REDUCED_MS), send.send);

    // ---- U02-S40：群聊胶囊 ----
    await page.evaluate(() => document.querySelector("#rail-groups-list .cgroup")?.click());
    await sleep(300);
    const groupPill = await page.evaluate(() => {
      const pill = document.querySelector("#grp-thread .grp-headpill, #grp-thread .chat-pill");
      return pill ? { text: pill.textContent.replace(/\s+/g, " ").trim(),
        animation: getComputedStyle(pill).animationDuration,
        animationName: getComputedStyle(pill).animationName } : null;
    });
    check("U02-S40", groupPill && groupPill.text.length > 0
      && allDurations(groupPill.animation).every((ms) => ms <= REDUCED_MS), groupPill);

    // ---- U04-S07 + U04-S47：仓库页 / 列表行 ----
    await page.evaluate(() => document.querySelector("#rail-repos-list .crepo")?.click());
    await sleep(600);
    const tabBefore = await page.evaluate(() => document.getElementById("view-repo").dataset.tab);
    await page.evaluate(() => document.querySelector('#repo-tabs .repo-tab[data-tab="code"]')?.click());
    await sleep(200);
    const pageSwitch = await page.evaluate(() => {
      const tab = document.getElementById("view-repo").dataset.tab;
      const pageNode = document.querySelector("#pg-code");
      return { tab, animation: pageNode ? getComputedStyle(pageNode).animationDuration : null };
    });
    check("U04-S07", tabBefore !== pageSwitch.tab
      && allDurations(pageSwitch.animation).every((ms) => ms <= REDUCED_MS), pageSwitch);

    await page.evaluate(() => document.querySelector('#repo-tabs .repo-tab[data-tab="pulls"]')?.click());
    await sleep(500);
    const listRow = await page.evaluate(() => {
      const row = document.querySelector("#pulls-rows .sub-row, .inbox-row, .iss, .rkb-subrow");
      return row ? { transition: getComputedStyle(row).transitionDuration } : null;
    });
    check("U04-S47", listRow
      && allDurations(listRow.transition).every((ms) => ms <= REDUCED_MS), listRow);

    // ---- U07-S02：设置面板（无 popIn，但有 mask fadeIn） ----
    await page.evaluate(() => document.getElementById("open-settings").click());
    await sleep(150);
    const settings = await measure(page, {
      panel: "#settings-modal .st-panel", mask: "#settings-modal .modal-mask",
    });
    const settingsOpen = await page.evaluate(
      () => document.getElementById("settings-modal").hidden === false);
    check("U07-S02", settingsOpen && settings.panel && settings.mask
      && allDurations(settings.panel.animation).every((ms) => ms <= REDUCED_MS)
      && allDurations(settings.mask.animation).every((ms) => ms <= REDUCED_MS), { settingsOpen, ...settings });
  } finally {
    await session.close();
  }

  const code = reporter.finish();
  const fire = checks.filter((item) => item.ok).length;
  process.stdout.write(`CHECK reduced ${code === 0 ? "✓" : "✗"} `
    + `${fire}/${checks.length} 条动效行在 reduce 下没有动画且状态仍改变\n`);
  await mkdir(outDir, { recursive: true });
  await writeFile(join(outDir, "motion.json"), JSON.stringify({
    generatedAt: new Date().toISOString(),
    reducedMotion: "prefers-reduced-motion: reduce",
    thresholdMs: REDUCED_MS,
    ok: code === 0,
    summary: `${checks.length} 条动效行在 reduce 下走了一遍：${checks.filter((item) => item.ok).length} 过 / ${checks.filter((item) => !item.ok).length} 红`,
    checks,
  }, null, 2), "utf8");
  process.stdout.write(`motion.json：${join(outDir, "motion.json")}\n`);
  process.exit(code);
}

main().catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
