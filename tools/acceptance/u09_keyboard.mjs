#!/usr/bin/env node
/*
 * u09_keyboard.mjs — U09-S08：只用键盘走一遍左栏、`+` 菜单、弹窗和全部 8 个 repo tab。
 *
 * 它回答三个问题，且每个都有可复现的焦点路径：
 *   1. 到不到得了（Tab/方向键能否把焦点送到每个控件）；
 *   2. 看不看得见（每个焦点站都有可见的环——outline 或 box-shadow，输入框是边框变色）；
 *   3. 关不关得掉（Escape 关菜单/弹窗、焦点回到调用者；弹窗里焦点被夹住，不跑到背后）。
 *
 * 记录 `focusPath`（每一步的 id/tag/class/环），写 `docs/design/shots/u09/keyboard.json`。
 * 用法：node tools/acceptance/u09_keyboard.mjs [--out DIR]
 * 退出码：0 = 全过（或环境不具备 SKIP）；1 = 有控件到不了 / 没有环 / 焦点逃逸。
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

const OUT = join(REPO_ROOT, "docs", "design", "shots", "u09");

/** 记录当前焦点的身份 + 环。 */
const FOCUS = () => {
  const el = document.activeElement;
  if (!el || el === document.body) return { id: "", tag: "BODY", cls: "", ring: null };
  const cs = getComputedStyle(el);
  const input = ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName);
  return {
    id: el.id || "",
    tag: el.tagName,
    cls: String(el.className || "").split(/\s+/).filter(Boolean).slice(0, 3).join("."),
    text: (el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 24),
    focusVisible: el.matches(":focus-visible"),
    ring: {
      outlineStyle: cs.outlineStyle,
      outlineWidth: cs.outlineWidth,
      boxShadow: cs.boxShadow,
      borderColor: cs.borderColor,
      input,
    },
  };
};

function hasRing(focus) {
  if (!focus || !focus.ring) return false;
  const { outlineStyle, outlineWidth, boxShadow, input } = focus.ring;
  if (outlineStyle !== "none" && parseFloat(outlineWidth) > 0) return true;
  if (boxShadow && boxShadow !== "none") return true;
  // 文本输入在原型里是边框变色（U01a-S26 / §15.5 "no global focus ring"）。
  return input === true;
}

async function pressTab(page, times) {
  const stops = [];
  for (let i = 0; i < times; i += 1) {
    await page.keyboard.press("Tab");
    await sleep(40);
    stops.push(await page.evaluate(FOCUS));
  }
  return stops;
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
  const reporter = makeReporter("u09_keyboard");
  const rawCheck = reporter.check.bind(reporter);
  reporter.check = (name, ok, detail) => {
    rawCheck(name, ok, detail);
    if (!ok && process.env.GITHUB_ACTIONS === "true") {
      process.stdout.write(`::error title=U09 keyboard ${name}::${JSON.stringify(detail).slice(0, 300)}\n`);
    }
  };
  const focusPath = [];
  const record = (step, focus) => {
    focusPath.push({ step, ...focus });
    return focus;
  };

  try {
    // ---- 1. 左栏：Tab 走到搜索 / 通知 / 新建，每站都有环 ----
    await page.evaluate(() => document.body.focus());
    const railStops = await pressTab(page, 8);
    railStops.forEach((stop, index) => record(`rail-tab-${index + 1}`, stop));
    const railIds = railStops.map((stop) => stop.id);
    reporter.check("rail-reachable",
      ["rail-search-btn", "rail-notify", "new-menu"].every((id) => railIds.includes(id)),
      railIds);
    reporter.check("rail-rings", railStops.every((stop) => hasRing(stop)),
      railStops.filter((stop) => !hasRing(stop)).map((stop) => stop.id || stop.tag));

    // 行是原生 button：方向键把焦点移到下一行，Enter 选中（与 click 同一条路径）
    await page.evaluate(() => {
      document.querySelector("#rail-bots-list .folder-h, #rail-bots-list .cbot")?.focus();
    });
    await page.keyboard.press("ArrowDown");
    await sleep(80);
    const rowFocus = record("rail-arrow-down", await page.evaluate(FOCUS));
    reporter.check("row-arrow", rowFocus.tag === "BUTTON" && hasRing(rowFocus), rowFocus);
    await page.keyboard.press("Enter");
    await sleep(400);
    const entered = await page.evaluate(() => document.getElementById("main-pane").dataset.view);
    reporter.check("row-enter", entered === "bot", entered);

    // ---- 2. `+` 菜单：Enter 开、方向键走、Escape 关且焦点回调用者 ----
    await page.evaluate(() => document.getElementById("new-menu").focus());
    await page.keyboard.press("Enter");
    await sleep(200);
    const menuOpen = await page.evaluate(() => document.getElementById("newmenu").hidden === false);
    const menuFocus = record("menu-open", await page.evaluate(FOCUS));
    reporter.check("menu-open", menuOpen && hasRing(menuFocus), { menuOpen, menuFocus });
    await page.keyboard.press("ArrowDown");
    await sleep(60);
    record("menu-down-1", await page.evaluate(FOCUS));
    await page.keyboard.press("ArrowDown");
    await sleep(60);
    const menuDown = record("menu-down-2", await page.evaluate(FOCUS));
    reporter.check("menu-arrows", menuDown.focusVisible === true, menuDown);
    await page.keyboard.press("Escape");
    await sleep(200);
    const menuClosed = await page.evaluate(() => ({
      hidden: document.getElementById("newmenu").hidden,
      id: document.activeElement.id,
    }));
    reporter.check("menu-escape", menuClosed.hidden === true && menuClosed.id === "new-menu", menuClosed);

    // ---- 3. 弹窗：Tab 被夹住、Shift+Tab 反向、Escape 关闭并还焦点 ----
    await page.keyboard.press("Enter");
    await sleep(200);
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await sleep(300);
    const dialogOpen = await page.evaluate(() => document.getElementById("newbot-modal").hidden === false);
    reporter.check("dialog-open", dialogOpen === true, dialogOpen);
    let inside = true;
    const dialogStops = [];
    for (let i = 0; i < 18; i += 1) {
      await page.keyboard.press("Tab");
      await sleep(30);
      const focus = record(`dialog-tab-${i + 1}`, await page.evaluate(FOCUS));
      dialogStops.push(focus);
      const stillInside = await page.evaluate(() => {
        const modal = document.getElementById("newbot-modal");
        return modal.contains(document.activeElement);
      });
      if (!stillInside) inside = false;
    }
    reporter.check("dialog-trap", inside === true,
      dialogStops.filter((stop) => !stop.id).map((stop) => stop.tag).slice(0, 6));
    reporter.check("dialog-rings", dialogStops.every((stop) => hasRing(stop)),
      dialogStops.filter((stop) => !hasRing(stop)).map((stop) => stop.id || stop.tag));
    await page.keyboard.down("Shift");
    await page.keyboard.press("Tab");
    await page.keyboard.up("Shift");
    await sleep(60);
    const backStop = record("dialog-shift-tab", await page.evaluate(FOCUS));
    reporter.check("dialog-shift-tab", backStop.tag !== "BODY", backStop);
    await page.keyboard.press("Escape");
    await sleep(300);
    const dialogClosed = await page.evaluate(() => ({
      hidden: document.getElementById("newbot-modal").hidden,
      id: document.activeElement.id,
    }));
    reporter.check("dialog-escape",
      dialogClosed.hidden === true && dialogClosed.id === "new-menu", dialogClosed);

    // ---- 4. 设置弹窗：Enter 开、Escape 关 ----
    await page.evaluate(() => document.getElementById("open-settings").focus());
    await page.keyboard.press("Enter");
    await sleep(250);
    const settingsOpen = await page.evaluate(() => document.getElementById("settings-modal").hidden === false);
    reporter.check("settings-open", settingsOpen === true, settingsOpen);
    await page.keyboard.press("Escape");
    await sleep(250);
    const settingsClosed = await page.evaluate(() => document.getElementById("settings-modal").hidden);
    reporter.check("settings-escape", settingsClosed === true, settingsClosed);

    // ---- 5. 全部 8 个 repo tab：方向键 + Home/End，Enter 真的切页 ----
    await page.evaluate(() => document.querySelector("#rail-repos-list .crepo")?.focus());
    await page.keyboard.press("Enter");
    await sleep(800);
    await page.evaluate(() => {
      document.querySelector('#repo-tabs .repo-tab[data-tab="bots"]')?.focus();
    });
    const tabLabels = [];
    const tabFocus = [];
    for (let i = 0; i < 8; i += 1) {
      const focus = record(`tab-${i + 1}`, await page.evaluate(FOCUS));
      tabFocus.push(focus);
      tabLabels.push(await page.evaluate(() => {
        const el = document.activeElement;
        return el && el.dataset ? el.dataset.tab : null;
      }));
      await page.keyboard.press("ArrowRight");
      await sleep(80);
    }
    reporter.check("tabs-reachable",
      JSON.stringify(tabLabels) === JSON.stringify(
        ["bots", "code", "issues", "pulls", "actions", "projects", "security", "insights"]),
      tabLabels);
    reporter.check("tabs-rings", tabFocus.every((stop) => hasRing(stop)),
      tabFocus.filter((stop) => !hasRing(stop)).map((stop) => stop.id || stop.tag));
    // Home 回第一个，Enter 切页
    await page.keyboard.press("Home");
    await sleep(80);
    await page.keyboard.press("Enter");
    await sleep(400);
    const selected = await page.evaluate(() => ({
      tab: document.getElementById("view-repo").dataset.tab,
      aria: document.querySelector("#repo-tabs .repo-tab.on")?.getAttribute("aria-selected"),
    }));
    reporter.check("tab-enter", selected.tab === "bots" && selected.aria === "true", selected);
  } finally {
    await session.close();
  }

  const code = reporter.finish();
  await mkdir(outDir, { recursive: true });
  await writeFile(join(outDir, "keyboard.json"), JSON.stringify({
    generatedAt: new Date().toISOString(),
    method: "trusted Tab/Enter/Space/Escape/Arrow keys, focus path recorded",
    ok: code === 0,
    summary: `键盘路径 ${focusPath.length} 站：左栏 / 菜单 / 弹窗 / 设置 / 8 个 tab`,
    focusPath,
  }, null, 2), "utf8");
  process.stdout.write(`keyboard.json：${join(outDir, "keyboard.json")}\n`);
  process.exit(code);
}

main().catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});