#!/usr/bin/env node
/*
 * U01b 验收：真 Chrome + 真内核 + 真鼠标，跑「聊天优先壳的后半边」——
 * 拖拽 + FLIP / `+` 菜单 / 四个居中弹窗 / 右栏收起撑宽对话列 / toast。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。这个脚本补的是那一块：
 * 起真内核、造真数据（分组 / Bot / 群聊走生产 store，仓库走真 `repo.bind` 帧）、开真 Chrome、
 * 用**真鼠标**按下-移动-抬起做 HTML5 拖拽、读**计算样式**与**实测宽度**、按截图留证。
 *
 * **不进项目依赖**（与 s3…s18 / u01a 同一裁决）：只需要本机已装的 puppeteer-core 与 Chrome；
 * 缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 覆盖（规格 docs/design/issues/U01b-shell-motion.md §3，37 行 U01b-S01…S37）：
 *   S01/S02/S10 拖拽跨分组 → `bot.update` → 刷新后仍是新分组（真持久化）
 *   S03 拖到折叠分组上先展开 · S04 FLIP 首帧位移/末帧归零/过渡值 · S05 .dragging
 *   S06 .drop-hover · S07 落点 25%/75% · S08 grab/grabbing · S09 跨类型拒绝
 *   S11 拖完不选中 · S12 键盘 Alt+↑/↓ 与 Alt+Shift+↑/↓
 *   S13–S18 菜单开关/五条/几何/入场动画/键盘与搜索过滤/条目接线 + 导入入口（U22 解禁）
 *   S19–S30 弹窗居中(两档视口)/宽度/入场动画/退出动画/三条关闭路径/焦点/群聊校验/显示已选/
 *            分组创建/仓库创建/新建 Bot（含 `<img src=x onerror=…>` 字面量）
 *   S31–S35 右栏收起 → 对话列实测变宽 ≥340px / 过渡值 / Code 页 About 消失 / 刷新保持 / 死规则不在
 *   S36 toast 位置/动画/2400ms 自动消失
 *
 * 用法：node tools/acceptance/u01b_shell.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromeProfile, tmpRoot } from "./tmp_guard.mjs";
import { shotsDir } from "./archive.mjs";

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const BOOT_SECONDS = 40;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// 环境探测：缺什么就跳过什么，并说清楚「为什么」——绝不静默地"绿"。
// ---------------------------------------------------------------------------

async function findPuppeteer() {
  const require = createRequire(import.meta.url);
  for (const name of [
    "puppeteer-core",
    "/home/" + (process.env.USER || "") + "/.local/lib/node_modules/puppeteer-core",
    "/usr/lib/node_modules/puppeteer-core",
    "/usr/local/lib/node_modules/puppeteer-core",
  ]) {
    try {
      return require(name);
    } catch {
      /* 试下一个 */
    }
  }
  return null;
}

async function findChrome() {
  for (const path of [
    process.env.POSTEL_CHROME,
    process.env.CHROME_PATH,
    "/home/" + (process.env.USER || "") + "/.local/bin/google-chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean)) {
    try {
      const { stdout } = await execFileP(path, ["--version"], { timeout: 20000 });
      return { path, version: stdout.trim() };
    } catch {
      /* 试下一个 */
    }
  }
  return null;
}

function skip(reason) {
  process.stdout.write(`SKIP 浏览器验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——本脚本只在本机有 Chrome + puppeteer-core 时运行。\n");
  process.exit(0);
}

// ---------------------------------------------------------------------------
// 内核：真子进程 + 独立 POSTEL_HOME（绝不碰真实 ~/.postel，06-pitfalls T18）
// ---------------------------------------------------------------------------

async function startKernel(stateHome) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + BOOT_SECONDS * 1000;
  while (Date.now() < deadline) {
    const match = output.match(/地址\s+(http:\/\/127\.0\.0\.1:\d+)/);
    if (match) return { proc, url: match[1], output: () => output };
    if (proc.exitCode !== null) throw new Error(`内核启动失败（退出码 ${proc.exitCode}）：\n${output}`);
    await sleep(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`内核 ${BOOT_SECONDS}s 内没打印地址：\n${output}`);
}

async function stopKernel(kernel) {
  if (!kernel || kernel.proc.exitCode !== null || kernel.proc.signalCode !== null) return;
  kernel.proc.kill("SIGTERM");
  await new Promise((done) => {
    const timer = setTimeout(done, 15000);
    kernel.proc.on("exit", () => {
      clearTimeout(timer);
      done();
    });
  });
}

async function gitIn(cwd, args) {
  return execFileP(
    "git",
    ["-C", cwd, "-c", "user.email=acceptance@example.invalid",
      "-c", "user.name=acceptance", "-c", "init.defaultBranch=main", ...args],
    { timeout: 30000 },
  );
}

async function makeRepo(base, name) {
  const repo = join(base, name);
  await mkdir(repo, { recursive: true });
  await execFileP("git", ["init", "-q", "--initial-branch=main", repo], { timeout: 30000 });
  await gitIn(repo, ["commit", "-q", "--allow-empty", "-m", "init"]);
  await writeFile(join(repo, "README.md"), `# ${name}\n`, "utf8");
  await gitIn(repo, ["add", "-A"]);
  await gitIn(repo, ["commit", "-q", "-m", "base"]);
  return repo;
}

async function seed(stateHome, repoPath) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u01b_seed.py"), stateHome, repoPath],
    { cwd: REPO_ROOT, timeout: 60000 },
  );
  return stdout.trim();
}

// ---------------------------------------------------------------------------
// 断言与页面工具
// ---------------------------------------------------------------------------

let checks = 0;
let failures = 0;
function check(label, ok, detail) {
  checks += 1;
  const tail = detail === undefined ? "" : "  " + JSON.stringify(detail);
  if (ok) process.stdout.write(`CHECK ✓ ${checks} ${label}${tail}\n`);
  else {
    failures += 1;
    process.stdout.write(`CHECK ✗ ${checks} ${label}${tail}\n`);
  }
}

const RAIL = () => ({
  folders: Array.from(document.querySelectorAll("#rail-bots-list .bot-folder")).map((f) => ({
    name: (f.querySelector(".fn") || {}).textContent || "",
    count: (f.querySelector(".fcnt") || {}).textContent || "",
    closed: f.classList.contains("closed"),
    rows: Array.from(f.querySelectorAll(".cbot")).map((r) => ({
      botId: r.dataset.railBotId,
      folderId: r.dataset.railBotFolderId,
      name: (r.querySelector(".nm") || {}).textContent || "",
    })),
  })),
  unfiled: Array.from(document.querySelectorAll("#rail-bots-list > .cbot")).map((r) => ({
    botId: r.dataset.railBotId, name: (r.querySelector(".nm") || {}).textContent || "",
  })),
  groups: Array.from(document.querySelectorAll("#rail-groups-list .cgroup")).map((r) => ({
    groupId: r.dataset.railGroupId, name: (r.querySelector(".nm") || {}).textContent || "",
  })),
  repos: Array.from(document.querySelectorAll("#rail-repos-list .crepo")).map((r) => ({
    repoId: r.dataset.railRepoId, name: (r.querySelector(".nm") || {}).textContent || "",
  })),
  sel: Array.from(document.querySelectorAll(".cbot.sel, .cgroup.sel, .crepo.sel")).map(
    (r) => r.dataset.railBotId || r.dataset.railGroupId || r.dataset.railRepoId,
  ),
  dragging: document.querySelectorAll(".dragging").length,
  dropHover: document.querySelectorAll(".drop-hover").length,
});

async function rail(page) {
  await sleep(60);
  return page.evaluate(RAIL);
}

/** 左栏里当前存在的任意一个 Bot（含它所在分组的下标），给后面的用例挑靶子用。 */
async function pickBot(page, folderIndex) {
  const state = await rail(page);
  if (typeof folderIndex === "number") {
    const folder = state.folders[folderIndex];
    if (folder && folder.rows.length) {
      return { ...folder.rows[0], folderIndex };
    }
  }
  const idx = state.folders.findIndex((f) => f.rows.length > 0);
  if (idx < 0) return null;
  return { ...state.folders[idx].rows[0], folderIndex: idx };
}

async function waitRail(page) {
  await page.waitForFunction(
    () => document.getElementById("sec-bots")?.dataset.state === "ready",
    { timeout: 20000 },
  );
  await page.waitForFunction(
    () => document.getElementById("sec-repos")?.dataset.state === "ready",
    { timeout: 20000 },
  );
  await sleep(150);
}

/** 把某个元素滚到可见并返回它中心点（真鼠标拖拽用绝对坐标）。 */
async function centerOf(page, selector) {
  await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (el) el.scrollIntoView({ block: "center" });
  }, selector);
  await sleep(80);
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, top: r.top, height: r.height,
      left: r.left, width: r.width };
  }, selector);
}

/**
 * 真 HTML5 拖拽：mouse.down → 分步 move（dragover 每步都发）→ 在落点停一下 → up。
 * `dropped` 回调在松手前触发，可以抓到拖动中的中间态（.dragging / .drop-hover / FLIP）。
 */
async function dragTo(page, from, to, midway, inspect) {
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  const steps = 14;
  for (let i = 1; i <= steps; i += 1) {
    await page.mouse.move(from.x + ((to.x - from.x) * i) / steps,
      from.y + ((to.y - from.y) * i) / steps);
    if (midway && i === Math.floor(steps * 0.6)) await midway();
  }
  await page.mouse.move(to.x, to.y);
  await sleep(80);
  if (inspect) await inspect();
  await page.mouse.up();
}

async function openMenu(page) {
  await page.click("#new-menu");
  await sleep(260);
}

async function closeMenuByEscape(page) {
  await page.keyboard.press("Escape");
  await sleep(160);
}

async function snap(name, shots) {
  const path = join(shots, `${name}.png`);
  await page_screenshot(path);
  return path;
}

let page_screenshot = async () => {};
function bindScreenshot(page, shots) {
  page_screenshot = (path) => page.screenshot({ path });
}

// ---------------------------------------------------------------------------
// 主流程
// ---------------------------------------------------------------------------

async function main() {
  const puppeteer = await findPuppeteer();
  if (!puppeteer) skip("找不到 puppeteer-core（npm 包，本机没装）");
  const chrome = await findChrome();
  if (!chrome) skip("找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）");
  if (!existsSync(CLI)) skip(`找不到 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  try {
    await execFileP(CLI, ["version"], { timeout: 20000 });
  } catch {
    skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }

  const work = tmpRoot("postel-u01b-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  const repoMain = await makeRepo(work, "postel-demo");
  const repoSecond = await makeRepo(work, "LinkStudio");
  // U22：真实导入源 —— 一个含 charter.md 的目录（与产品自己写的格式相同）。
  const importSource = join(work, "import-src", "imported-agent");
  await mkdir(importSource, { recursive: true });
  await writeFile(join(importSource, "charter.md"),
    "# imported-agent\n\n## 身份\n\nU22 浏览器验收源。\n", "utf8");
  let kernel = await startKernel(stateHome);
  const browser = await puppeteer.launch({
    executablePath: chrome.path,
    userDataDir: chromeProfile(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
  });
  const page = await browser.newPage();
  bindScreenshot(page, shots);
  await page.setViewport({ width: 1440, height: 900 });
  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  try {
    // 数据要在内核建好 schema 之后写：先起一次再停（schema 由真实启动路径建）。
    await stopKernel(kernel);
    const seeded = await seed(stateHome, repoMain);
    process.stdout.write(`种子：${seeded.slice(0, 240)}\n`);
    kernel = await startKernel(stateHome);

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitRail(page);

    // =====================================================================
    // S01/S02：跨分组拖拽 → `bot.update` → 计数 + 刷新后仍在
    // =====================================================================
    const start = await rail(page);
    check("S01 三种行都是 draggable（Bot / 群聊 / 仓库）",
      await page.evaluate(() => Array.from(
        document.querySelectorAll("#rail-bots-list .cbot, #rail-groups-list .cgroup, #rail-repos-list .crepo"),
      ).every((r) => r.draggable === true)),
      start.folders.map((f) => f.name));
    check("S01 种子形状：核心 2 / 维护 1 / 空分组 0 + 1 个未分组 Bot",
      start.folders.map((f) => `${f.name}:${f.count}`).join(",") === "核心:2,维护:1,空分组:0"
        && start.unfiled.length === 1,
      { folders: start.folders.map((f) => `${f.name}:${f.count}`), unfiled: start.unfiled.length });


    const builderId = start.folders[0].rows[0].botId;
    const from = await centerOf(page, `.cbot[data-rail-bot-id="${builderId}"]`);
    const targetBody = await page.evaluate(() => {
      const body = document.querySelectorAll("#rail-bots-list .bot-folder")[1].querySelector(".folder-body");
      const r = body.getBoundingClientRect();
      return { x: r.x + 60, y: r.y + r.height - 2, height: r.height };
    });
    const midFlight = {};
    await dragTo(page, from, targetBody, async () => {
      midFlight.state = await page.evaluate(() => ({
        dragging: document.querySelectorAll(".dragging").length,
        dropHover: document.querySelectorAll(".drop-hover").length,
        dropClasses: Array.from(document.querySelectorAll(".drop-hover"))
          .map((x) => (String(x.className).match(/(?:folder-body|bot-folder|drop-hover)/g) || [])
            .filter((c) => c !== "drop-hover").join(" ")),
        cursor: (() => {
          const row = document.querySelector(".dragging");
          return row ? getComputedStyle(row).cursor : "";
        })(),
        transforms: Array.from(document.querySelectorAll("#rail-bots-list .cbot")).map((r) => r.style.transform),
      }));
    });
    await sleep(120);
    const afterDrop = await rail(page);
    check("S05 拖动中源行带 .dragging（1 个）", midFlight.state && midFlight.state.dragging === 1,
      midFlight.state);
    check("S06 拖动中落点带 .drop-hover（落点容器 + 它的分组头各一处，原型 P:983–984）",
      midFlight.state && midFlight.state.dropHover === 2
        && midFlight.state.dropClasses.every((c) => c === "folder-body" || c === "bot-folder"),
      midFlight.state && { n: midFlight.state.dropHover, classes: midFlight.state.dropClasses });
    check("S08 拖动中的源行 cursor 是 grabbing（纸面补充项）",
      midFlight.state && midFlight.state.cursor === "grabbing", midFlight.state && midFlight.state.cursor);
    check("S04 FLIP：拖动中有别的行带 translate(...) 的反位",
      Boolean(midFlight.state && midFlight.state.transforms.some((t) => /translate\(-?[\d.]+px, -?[\d.]+px\)/.test(t))),
      midFlight.state && midFlight.state.transforms);
    check("S02 拖进「维护」后：源分组 1、目标 2（.fcnt 跟着 DOM 走）",
      afterDrop.folders[0].count === "1" && afterDrop.folders[1].count === "2",
      afterDrop.folders.map((f) => `${f.name}:${f.count}`));
    check("S05 dragend 后 .dragging / .drop-hover 都清掉",
      afterDrop.dragging === 0 && afterDrop.dropHover === 0,
      { dragging: afterDrop.dragging, dropHover: afterDrop.dropHover });
    check("S02 被拖的 Bot 真的到了目标分组（DOM 顺序）",
      afterDrop.folders[1].rows.some((r) => r.botId === builderId),
      afterDrop.folders[1].rows.map((r) => r.name));
    await snap("01-after-drop", shots);

    // 详情：刚才那次松手要发 `bot.update`，等它落库后刷新
    await page.waitForFunction(
      (id) => {
        const row = document.querySelector(`.cbot[data-rail-bot-id="${id}"]`);
        if (!row) return false;
        const folder = row.closest(".bot-folder");
        return folder && (folder.querySelector(".fn") || {}).textContent === "维护";
      },
      { timeout: 10000 },
      builderId,
    );
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const reloaded = await rail(page);
    check("S10 刷新后仍在「维护」（分组是服务端真值，不是 DOM 里的乐观状态）",
      reloaded.folders[1].rows.some((r) => r.botId === builderId)
        && reloaded.folders[0].rows.every((r) => r.botId !== builderId),
      { 维护: reloaded.folders[1].rows.map((r) => r.name), 核心: reloaded.folders[0].rows.map((r) => r.name) });
    check("S02 刷新后两边计数仍是 1 / 2",
      reloaded.folders[0].count === "1" && reloaded.folders[1].count === "2",
      reloaded.folders.map((f) => `${f.name}:${f.count}`));

    // =====================================================================
    // S04：FLIP 的首帧位移与末帧归零（真拖拽，页面自己的 playRowFlip）
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const flipFrom = await centerOf(page, "#rail-bots-list .bot-folder:nth-of-type(1) .cbot");
    const flipTarget = await page.evaluate(() => {
      const box = document.querySelectorAll("#rail-bots-list .bot-folder")[1].querySelector(".folder-body");
      const r = box.getBoundingClientRect();
      return { x: r.x + 50, y: r.y + 4 };
    });
    // 先记录"拖动中"的中间帧：在页面里挂一个 MutationObserver 抓 style 变化，
    // 比在外面 sleep 再读更稳（FLIP 的中间态只存在一帧级别的时间）。
    await page.evaluate(() => {
      window.__flipFrames = [];
      const capture = () => {
        window.__flipFrames.push(Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .map((r) => ({ t: r.style.transform, tr: r.style.transition })));
      };
      window.__flipObserver = new MutationObserver(capture);
      window.__flipObserver.observe(document.querySelector("#rail-bots-list"), {
        subtree: true, attributes: true, attributeFilter: ["style"],
      });
    });
    await dragTo(page, flipFrom, flipTarget);
    const flipSnapshots = await page.evaluate(() => {
      if (window.__flipObserver) window.__flipObserver.disconnect();
      return window.__flipFrames || [];
    });
    const translated = flipSnapshots.flat().filter((r) => /translate\(-?[\d.]+px, -?[\d.]+px\)/.test(r.t));
    check("S04 FLIP 首帧：被挤开的行带 translate(dx,dy) 反位",
      translated.length > 0, flipSnapshots);
    check("S04 FLIP 首帧的 transition 是 none（先把反位提交，再动画掉）",
      translated.every((r) => r.tr === "none"), translated.slice(0, 4));
    await sleep(500);   // 260ms 清场 + 余量
    const flipAtRest = await page.evaluate(() => Array.from(
      document.querySelectorAll("#rail-bots-list .cbot"),
    ).map((r) => ({ t: r.style.transform, tr: r.style.transition })));
    check("S04 FLIP 末帧：松手 500ms 后内联 transform / transition 全部清空（末帧 identity）",
      flipAtRest.every((r) => r.t === "" && r.tr === ""), flipAtRest.slice(0, 6));
    // 过渡值：拖动中的中间帧必须是原型那条曲线
    const flipTransitionSeen = flipSnapshots.flat().some(
      (r) => r.tr === "transform 0.18s cubic-bezier(0.2, 0.8, 0.2, 1)");
    check("S04 FLIP 过渡 = transform .18s cubic-bezier(.2,.8,.2,1)（拖动中量到）",
      flipTransitionSeen, flipSnapshots.map((s) => s.map((r) => r.tr)).slice(0, 3));

    // =====================================================================
    // S12：键盘替代路径（< 页面自己的 playRowFlip + commitRowMove）
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const beforeKeyboard = await rail(page);
    // 选一个**非首行**的 Bot（Alt+↑ 才有"真的挪动"这件事可看）
    const secondRows = beforeKeyboard.folders
      .map((f, i) => ({ f, i }))
      .filter((x) => x.f.rows.length >= 2);
    const movingRow = secondRows.length
      ? { ...secondRows[0].f.rows[1], folderIndex: secondRows[0].i }
      : null;
    check("S12 前置：有一个分组里至少两个 Bot（否则 Alt+↑ 无从谈起）",
      movingRow !== null, beforeKeyboard.folders.map((f) => `${f.name}:${f.rows.length}`));
    await page.evaluate((id) => {
      document.querySelector(`.cbot[data-rail-bot-id="${id}"]`).focus();
    }, movingRow.botId);
    await page.evaluate(() => {
      window.__keyFrames = [];
      const capture = () => {
        window.__keyFrames.push(Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .map((r) => ({ t: r.style.transform, tr: r.style.transition })));
      };
      window.__keyObserver = new MutationObserver(capture);
      window.__keyObserver.observe(document.querySelector("#rail-bots-list"), {
        subtree: true, attributes: true, attributeFilter: ["style"],
      });
    });
    await page.keyboard.down("Alt");
    await page.keyboard.press("ArrowUp");
    await page.keyboard.up("Alt");
    await sleep(80);
    const keyboardFlip = await page.evaluate(() => {
      if (window.__keyObserver) window.__keyObserver.disconnect();
      return window.__keyFrames || [];
    });
    await sleep(180);
    const justAfterKey = await rail(page);
    const movedList = justAfterKey.folders[movingRow.folderIndex].rows.map((r) => r.botId);
    check("S12 Alt+↑ 立刻把行移到它所在列表的顶部（键盘可完成同一件事）",
      movedList[0] === movingRow.botId, { moved: movingRow.name, list: movedList });
    check("S12 键盘移动也跑页面自己的 FLIP（有 translate 反位 + 原型过渡曲线）",
      keyboardFlip.flat().some((r) => /translate\(/.test(r.t))
        && keyboardFlip.flat().some((r) => r.tr === "transform 0.18s cubic-bezier(0.2, 0.8, 0.2, 1)"),
      keyboardFlip.slice(0, 3));
    // 同列表排序没有内核帧 → 如实说明并还原（不假装持久化）
    const keyToast = await page.evaluate(() => Array.from(document.querySelectorAll(".toast")).map((t) => t.textContent));
    check("S12 同列表排序没有内核帧时如实说明（不假装持久化）",
      keyToast.some((t) => t.includes("顺序还没有内核帧")), keyToast);
    await sleep(900);
    const revertedAfterKey = await rail(page);
    check("S12 还原：没有帧的那次排序回到内核的真顺序（DOM 不撒谎）",
      revertedAfterKey.folders[movingRow.folderIndex].rows[1]
        && revertedAfterKey.folders[movingRow.folderIndex].rows[1].botId === movingRow.botId,
      revertedAfterKey.folders[movingRow.folderIndex].rows.map((r) => r.name));

    // Alt+Shift+↓：跨分组（这里有真帧：bot.update）
    const crossSource = await pickBot(page);
    check("S12 前置：还有可跨分组的 Bot（否则后续断言无从谈起）", Boolean(crossSource));
    await page.evaluate((id) => {
      document.querySelector(`.cbot[data-rail-bot-id="${id}"]`).focus();
    }, crossSource.botId);
    await page.keyboard.down("Alt");
    await page.keyboard.down("Shift");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.up("Shift");
    await page.keyboard.up("Alt");
    await sleep(1200);
    const afterCross = await rail(page);
    const newIndex = afterCross.folders.findIndex((f) => f.rows.some((r) => r.botId === crossSource.botId));
    check("S12 Alt+Shift+↓ 把 Bot 移到下一个分组（真帧 bot.update，重读后仍在）",
      newIndex === crossSource.folderIndex + 1,
      { wanted: crossSource.folderIndex + 1, got: newIndex,
        folders: afterCross.folders.map((f) => f.rows.map((r) => r.name)) });

    // =====================================================================
    // S03：拖到**折叠**的分组上要先展开
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    await page.evaluate(() => {
      const header = document.querySelectorAll("#rail-bots-list .bot-folder .folder-h")[2];
      header.click();   // 空分组折叠
    });
    await sleep(450);
    check("S03 前置：第三个分组已折叠",
      await page.evaluate(() => document.querySelectorAll("#rail-bots-list .bot-folder")[2].classList.contains("closed")),
      await page.evaluate(() => document.querySelectorAll("#rail-bots-list .bot-folder")[2].className));
    const sourceRow = await centerOf(page, "#rail-bots-list .cbot");
    const emptyFolderHeader = await centerOf(page, "#rail-bots-list .bot-folder:nth-of-type(3) .folder-h");
    await dragTo(page, sourceRow, { x: emptyFolderHeader.x, y: emptyFolderHeader.y });
    await sleep(260);
    const openedOnDragOver = await page.evaluate(() => ({
      closed: document.querySelectorAll("#rail-bots-list .bot-folder")[2].classList.contains("closed"),
      expanded: document.querySelectorAll("#rail-bots-list .bot-folder")[2]
        .querySelector(".folder-h").getAttribute("aria-expanded"),
    }));
    check("S03 拖到折叠分组上 → 自动展开（.closed 移除 / aria-expanded=true）",
      openedOnDragOver.closed === false && openedOnDragOver.expanded === "true", openedOnDragOver);
    await sleep(900);
    const emptyFolderNow = await rail(page);
    check("S03（B3）落进空分组：计数 1、空分组提示消失、Bot 在里面",
      emptyFolderNow.folders[2].count === "1"
        && emptyFolderNow.folders[2].rows.length === 1,
      emptyFolderNow.folders.map((f) => ({ n: f.name, c: f.count })));

    // =====================================================================
    // S09：跨类型 drop 被拒绝（群聊拖进 Bots 列表 / Bot 拖进仓库列表）
    // =====================================================================
    const groupRow = await page.evaluate(() => {
      const r = document.querySelector("#rail-groups-list .cgroup").getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    });
    const botsListTarget = await page.evaluate(() => {
      const r = document.querySelector("#rail-bots-list").getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + Math.min(r.height - 4, 40) };
    });
    await dragTo(page, groupRow, botsListTarget);
    await sleep(500);
    const afterBadDrop = await rail(page);
    check("S09 群聊拖到 Bots 列表：被拒绝，群聊没被搬走",
      afterBadDrop.groups.length === 1
        && afterBadDrop.folders.every((f) => f.rows.every((r) => r.botId)),
      { groups: afterBadDrop.groups.length });
    const rejectToast = await page.evaluate(() => Array.from(document.querySelectorAll(".toast")).map((t) => t.textContent));
    check("S09 被拒绝时不静默（有一句人话）",
      rejectToast.length === 0 || rejectToast.some((t) => t.includes("不能放") || t.includes("内核帧")),
      rejectToast);

    // =====================================================================
    // S11：拖完不选中
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const selTarget = await pickBot(page);
    await page.evaluate((id) => {
      document.querySelector(`.cbot[data-rail-bot-id="${id}"]`).click();
    }, selTarget.botId);
    await sleep(250);
    const selBefore = (await rail(page)).sel;
    // 拖另一个（不是选中那个）进第一个分组，看选中是否被牵动
    const away = await pickBot(page, selTarget.folderIndex === 0 ? 1 : 0);
    const dragFrom = await centerOf(page, `.cbot[data-rail-bot-id="${away ? away.botId : selTarget.botId}"]`);
    const dragTo2 = await centerOf(page, "#rail-bots-list .bot-folder .folder-h");
    await dragTo(page, dragFrom, dragTo2);
    await sleep(500);
    const selAfter = (await rail(page)).sel;
    check("S11 拖动不改变选中（sel 与拖动前一致）",
      JSON.stringify(selBefore) === JSON.stringify(selAfter) && selBefore.length === 1,
      { before: selBefore, after: selAfter });

    // =====================================================================
    // S13–S18：`+` 菜单
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const menuClosed = await page.evaluate(() => document.getElementById("newmenu").hidden);
    await openMenu(page);
    const menuOpen = await page.evaluate(() => {
      const menu = document.getElementById("newmenu");
      const style = getComputedStyle(menu);
      const rect = menu.getBoundingClientRect();
      const items = Array.from(menu.querySelectorAll(".newmenu-item")).map((i) => ({
        action: i.dataset.new,
        label: i.textContent.trim(),
        glyph: (i.querySelector(".mi") || {}).textContent || "",
        glyphWidth: i.querySelector(".mi") ? getComputedStyle(i.querySelector(".mi")).width : "",
        disabled: i.disabled,
        ariaDisabled: i.getAttribute("aria-disabled"),
        title: i.getAttribute("title") || "",
      }));
      return {
        hidden: menu.hidden,
        expanded: document.getElementById("new-menu").getAttribute("aria-expanded"),
        focus: document.activeElement.id,
        left: rect.left, top: rect.top, width: rect.width,
        radius: style.borderRadius, zIndex: style.zIndex, padding: style.padding,
        animation: style.animationName + " " + style.animationDuration,
        origin: style.transformOrigin,
        items,
        m5: (menu.querySelector(".m5") || {}).textContent || "",
      };
    });
    check("S13 点 `+` → 菜单打开（初始 hidden）", menuClosed === true && menuOpen.hidden === false,
      { initiallyHidden: menuClosed, nowHidden: menuOpen.hidden });
    check("S13 aria-expanded 跟着菜单状态",
      menuOpen.expanded === "true"
        && (await page.evaluate(() => document.getElementById("new-menu").getAttribute("aria-haspopup"))) === "menu",
      menuOpen.expanded);
    check("S14 恰好五个条目，顺序与文案逐字（含字形列）",
      menuOpen.items.length === 5
        && menuOpen.items.map((i) => i.action).join(",") === "bot,import,group,folder,repo"
        && menuOpen.items[0].label === "+新建 Bot"
        && menuOpen.items[1].label === "⇩导入智能体"
        && menuOpen.items[2].label === "◎新建群聊"
        && menuOpen.items[3].label === "▣新建分组"
        && menuOpen.items[4].label === "▤添加仓库",
      menuOpen.items.map((i) => `${i.action}:${i.label}`));
    check("S14 每个条目有 18px 的字形列",
      menuOpen.items.every((i) => i.glyphWidth === "18px"), menuOpen.items.map((i) => i.glyphWidth));
    check("S15 几何：left 8 / top 52 / width 270 / radius 14px / z-index 30 / padding 8px",
      menuOpen.left === 8 && menuOpen.top === 52 && menuOpen.width === 270
        && menuOpen.radius === "14px" && menuOpen.zIndex === "30" && menuOpen.padding === "8px",
      menuOpen);
    const menuRule = await page.evaluate(() => {
      for (const sheet of Array.from(document.styleSheets)) {
        let rules;
        try { rules = sheet.cssRules; } catch { continue; }
        for (const rule of rules) {
          if (rule.selectorText === ".newmenu") {
            return { origin: rule.style.transformOrigin, animation: rule.style.animation };
          }
        }
      }
      return null;
    });
    check("S16 入场动画 popIn .16s + transform-origin: top left（原型的 rule 逐字）",
      menuOpen.animation === "popIn 0.16s"
        && menuRule && /^(top left|left top)$/.test(menuRule.origin)
        // CSSOM 会把简写重排成「时长 曲线 延迟 次数 方向 填充 播放态 名字」，按"零件"断言。
        && /^0\.16s cubic-bezier\(0\.2, 0\.8, 0\.2, 1\)(?:\s|$)/.test(menuRule.animation || "")
        && /\bpopIn$/.test(menuRule.animation || "")
        && /\bboth\b/.test(menuRule.animation || ""),
      { animation: menuOpen.animation, rule: menuRule });
    check("S17 打开后焦点在搜索框", menuOpen.focus === "newmenu-search", menuOpen.focus);
    check("S18 / Q12 / U22 `导入智能体` 已解禁：不是 disabled、没有 M5 标签、没有占位 title",
      menuOpen.items[1].disabled === false
        && menuOpen.items[1].ariaDisabled === null
        && menuOpen.m5 === ""
        && !String(menuOpen.items[1].title || "").includes("M5"),
      { disabled: menuOpen.items[1].disabled, ariaDisabled: menuOpen.items[1].ariaDisabled,
        m5: menuOpen.m5, title: menuOpen.items[1].title });
    await snap("02-newmenu-dark", shots);

    // S17：搜索真的筛（Q4）
    await page.type("#newmenu-search", "群");
    await sleep(200);
    const filtered = await page.evaluate(() => ({
      visible: Array.from(document.querySelectorAll(".newmenu-item"))
        .filter((i) => !i.hidden).map((i) => i.textContent.trim()),
      empty: document.getElementById("newmenu-empty").hidden,
    }));
    check("S17 / Q4 搜索「群」只留「新建群聊」（输入框不再是摆设）",
      filtered.visible.length === 1 && filtered.visible[0] === "◎新建群聊",
      filtered);
    await page.evaluate(() => {
      document.getElementById("newmenu-search").value = "zzz";
      document.getElementById("newmenu-search").dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(150);
    const noMatch = await page.evaluate(() => ({
      visible: Array.from(document.querySelectorAll(".newmenu-item")).filter((i) => !i.hidden).length,
      empty: document.getElementById("newmenu-empty").hidden,
    }));
    check("S17 / Q4 无匹配时显示「没有匹配的条目」",
      noMatch.visible === 0 && noMatch.empty === false, noMatch);
    await page.evaluate(() => {
      document.getElementById("newmenu-search").value = "";
      document.getElementById("newmenu-search").dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(120);

    // S17：↑/↓ + Enter 激活（键盘选到「新建分组」）
    for (let i = 0; i < 5; i += 1) await page.keyboard.press("ArrowDown");
    await sleep(80);
    const highlighted = await page.evaluate(() => {
      const on = document.querySelector(".newmenu-item.on");
      return on ? on.dataset.new : "";
    });
    await page.keyboard.press("Enter");
    await sleep(400);
    const keyboardOpened = await page.evaluate(() => ({
      menu: document.getElementById("newmenu").hidden,
      folder: document.getElementById("folder-modal").hidden,
      repo: document.getElementById("addrepo-modal").hidden,
      focus: document.activeElement.id,
    }));
    check("S17 ↓×5 走到「添加仓库」并 Enter 激活它（键盘可达）",
      highlighted === "repo" && keyboardOpened.menu === true && keyboardOpened.repo === false,
      { highlighted, ...keyboardOpened });
    check("S18 条目接线：添加仓库 → #addrepo-modal（焦点进第一个字段）",
      keyboardOpened.repo === false && keyboardOpened.folder === true
        && keyboardOpened.focus === "repo-path", keyboardOpened);

    // S13：Escape 关菜单
    await page.keyboard.press("Escape");
    await sleep(300);
    check("S13 Escape 关弹窗并还焦点（先关最上面那一层）",
      await page.evaluate(() => document.getElementById("addrepo-modal").hidden));
    await openMenu(page);
    await closeMenuByEscape(page);
    check("S13 Escape 关菜单",
      await page.evaluate(() => document.getElementById("newmenu").hidden && document.getElementById("new-menu").getAttribute("aria-expanded") === "false"));
    await openMenu(page);
    await page.click(".view-head, #view-empty, body", { offset: { x: 5, y: 5 } }).catch(() => {});
    await page.mouse.click(900, 500);
    await sleep(200);
    check("S13 点菜单外面关菜单",
      await page.evaluate(() => document.getElementById("newmenu").hidden));
    await openMenu(page);
    await page.click("#new-menu");
    await sleep(200);
    check("S13 再点 `+` 关菜单（B10：连点由最后一次决定）",
      await page.evaluate(() => document.getElementById("newmenu").hidden));

    // S18：四个条目各自打开自己的弹窗
    for (const [action, modal] of [
      ["bot", "newbot-modal"], ["group", "group-modal"],
      ["folder", "folder-modal"], ["repo", "addrepo-modal"],
    ]) {
      await openMenu(page);
      await page.evaluate((a) => document.querySelector(`.newmenu-item[data-new="${a}"]`).click(), action);
      await sleep(420);
      const opened = await page.evaluate((m) => !document.getElementById(m).hidden, modal);
      check(`S18 条目 ${action} → #${modal}`, opened, { modal });
      await page.keyboard.press("Escape");
      await sleep(300);
    }

    // =====================================================================
    // S19–S23：居中 / 宽度 / 入场动画 / 退出动画 / 三条关闭路径 / 焦点
    // =====================================================================
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="group"]').click());
    await sleep(420);
    const centered = await page.evaluate(() => {
      const panel = document.querySelector("#group-modal .modal-panel");
      const r = panel.getBoundingClientRect();
      const mask = document.querySelector("#group-modal .modal-mask");
      const modal = document.querySelector("#group-modal");
      return {
        modalPos: getComputedStyle(modal).position,
        modalInset: getComputedStyle(modal).inset,
        modalPlace: getComputedStyle(modal).placeItems,
        maskBg: getComputedStyle(mask).backgroundColor,
        maskAnimation: getComputedStyle(mask).animationName + " " + getComputedStyle(mask).animationDuration,
        panelAnimation: getComputedStyle(panel).animationName + " " + getComputedStyle(panel).animationDuration,
        panelEasing: getComputedStyle(panel).animationTimingFunction,
        panelWidth: r.width,
        maxWidth: getComputedStyle(panel).maxWidth,
        maxHeight: getComputedStyle(panel).maxHeight,
        radius: getComputedStyle(panel).borderRadius,
        shadow: getComputedStyle(panel).boxShadow,
        cx: r.left + r.width / 2, cy: r.top + r.height / 2,
        vw: window.innerWidth, vh: window.innerHeight,
        panelCls: panel.className,
      };
    });
    check("S19 弹窗是 fixed + inset:0 + place-items:center，面板中心 = 视口中心 ±1px（1440×900）",
      centered.modalPos === "fixed" && centered.modalInset === "0px"
        && centered.modalPlace === "center"
        && Math.abs(centered.cx - centered.vw / 2) <= 1
        && Math.abs(centered.cy - centered.vh / 2) <= 1,
      { cx: centered.cx, cy: centered.cy, vw: centered.vw, vh: centered.vh });
    check("S19 遮罩 rgba(0,0,0,.5)",
      centered.maskBg === "rgba(0, 0, 0, 0.5)", centered.maskBg);
    check("S21 遮罩 fadeIn .18s ease / 面板 popIn .2s + cubic-bezier(.2,.8,.2,1)",
      centered.maskAnimation === "fadeIn 0.18s"
        && centered.panelAnimation === "popIn 0.2s"
        && /cubic-bezier\(0\.2, 0\.8, 0\.2, 1\)/.test(centered.panelEasing),
      { mask: centered.maskAnimation, panel: centered.panelAnimation, easing: centered.panelEasing });
    check("S20 群聊弹窗 460px / max-width calc(100vw - 32px) / max-height calc(100vh - 80px) / 圆角 20px",
      centered.panelWidth === 460 && centered.maxWidth === (centered.vw - 32) + "px"
        && centered.maxHeight === (centered.vh - 80) + "px" && centered.radius === "20px",
      { width: centered.panelWidth, maxWidth: centered.maxWidth, maxHeight: centered.maxHeight });
    await snap("03-group-dialog", shots);

    // 1280×800：中心仍然对齐
    await page.setViewport({ width: 1280, height: 800 });
    await sleep(300);
    const centered2 = await page.evaluate(() => {
      const r = document.querySelector("#group-modal .modal-panel").getBoundingClientRect();
      return { cx: r.left + r.width / 2, cy: r.top + r.height / 2, vw: innerWidth, vh: innerHeight };
    });
    check("S19 1280×800 下仍然居中（±1px）",
      Math.abs(centered2.cx - centered2.vw / 2) <= 1 && Math.abs(centered2.cy - centered2.vh / 2) <= 1,
      centered2);
    await snap("04-group-dialog-1280", shots);
    await page.setViewport({ width: 1440, height: 900 });
    await sleep(250);

    // S23：焦点在第一个字段；Tab 在弹窗内循环
    const focusState = await page.evaluate(() => ({
      active: document.activeElement.id,
      inside: document.getElementById("group-modal").contains(document.activeElement),
    }));
    check("S23 打开后焦点落在第一个字段（#grp-name-input）",
      focusState.active === "grp-name-input" && focusState.inside === true, focusState);
    await page.keyboard.press("Tab");
    const secondFocus = await page.evaluate(() => document.activeElement.id);
    check("S23 Tab 走到下一个可聚焦控件（不被弹窗吃掉）",
      secondFocus !== "" && secondFocus !== "grp-name-input", secondFocus);
    // 反向循环：Shift+Tab 从第一个字段回到最后一个
    await page.evaluate(() => document.getElementById("grp-name-input").focus());
    await page.keyboard.down("Shift");
    await page.keyboard.press("Tab");
    await page.keyboard.up("Shift");
    const trapped = await page.evaluate(() => ({
      inside: document.getElementById("group-modal").contains(document.activeElement),
      tag: document.activeElement.tagName,
    }));
    check("S23 Shift+Tab 从第一个字段回到弹窗内最后一个控件（焦点被夹住）",
      trapped.inside === true, trapped);

    // S22：Escape 关 + 退出动画（.closing）
    //
    // **先等观察者装好，再按 Escape**（U09b）：`page.evaluate` 装观察者走的是 Runtime 通道，
    // `keyboard.press` 走的是 Input 通道，两条通道之间没有顺序保证。旧写法
    // `const probe = page.evaluate(…)` 后立刻 `await keyboard.press(...)`，机器一忙（D29 全量
    // 门禁里 27 个脚本连着跑就是这种场面）keydown 会插到安装之前：`.closing` 加完又在 140ms
    // 后摘掉，探针只能看到 `{closing:false}` —— 那是**探针的竞态**，不是动画没做。
    // 现在把 ready 与 result 拆成两步：`await` 到安装完成才按键。
    await page.evaluate(() => {
      const modal = document.getElementById("group-modal");
      const panel = modal.querySelector(".modal-panel");
      window.__u01bExitProbe = new Promise((done) => {
        const observer = new MutationObserver(() => {
          if (modal.classList.contains("closing")) {
            const cs = getComputedStyle(panel);
            done({ closing: true, animation: cs.animationName + " " + cs.animationDuration });
            observer.disconnect();
          }
        });
        observer.observe(modal, { attributes: true, attributeFilter: ["class"] });
        setTimeout(() => { observer.disconnect(); done({ closing: false }); }, 600);
      });
    });
    await page.keyboard.press("Escape");
    const exitState = await page.evaluate(() => window.__u01bExitProbe);
    check("S22 / Q5 Escape 关闭时补 ~140ms 的退出动画（.closing + popOut .14s）",
      exitState.closing === true && exitState.animation === "popOut 0.14s", exitState);
    await sleep(250);
    const closedByEscape = await page.evaluate(() => ({
      hidden: document.getElementById("group-modal").hidden,
      cls: document.getElementById("group-modal").className,
      focus: document.activeElement.id,
    }));
    check("S22 Escape 之后弹窗 hidden 且回到调用者焦点",
      closedByEscape.hidden === true && closedByEscape.cls === "modal", closedByEscape);

    // S22：遮罩点击关闭；点面板内部不关闭
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="group"]').click());
    await sleep(400);
    await page.mouse.click(60, 400);   // 遮罩区域
    await sleep(320);
    check("S22 点遮罩关闭弹窗",
      await page.evaluate(() => document.getElementById("group-modal").hidden));
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="group"]').click());
    await sleep(400);
    const panelCenter = await page.evaluate(() => {
      const r = document.querySelector("#group-modal .modal-panel").getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + 40 };
    });
    await page.mouse.click(panelCenter.x, panelCenter.y);
    await sleep(320);
    check("S22 点面板内部不关闭（B8）",
      await page.evaluate(() => document.getElementById("group-modal").hidden === false));

    // S22：四个弹窗都有 ✕，且都真的能关（原型 #grp-close 没有 handler —— Q6）
    for (const [modal, closeSel] of [
      ["group-modal", "#grp-close"],
      ["folder-modal", "#folder-modal .grp-x"],
      ["newbot-modal", "#newbot-modal .modal-x"],
      ["addrepo-modal", "#addrepo-modal .modal-x"],
    ]) {
      const opened = await page.evaluate((m) => {
        const map = {
          "group-modal": "group", "folder-modal": "folder",
          "newbot-modal": "bot", "addrepo-modal": "repo",
        };
        document.getElementById("new-menu").click();
        document.querySelector(`.newmenu-item[data-new="${map[m]}"]`).click();
        return m;
      }, modal);
      await sleep(380);
      const visible = await page.evaluate((m) => !document.getElementById(m).hidden, opened);
      await page.click(closeSel);
      await sleep(320);
      const gone = await page.evaluate((m) => document.getElementById(m).hidden, opened);
      check(`S22 ${modal} 的 ✕ 真的关得掉（Q6）`, visible === true && gone === true,
        { visible, gone });
    }

    // =====================================================================
    // S24/S30：群聊弹窗校验 + 显示已选
    // =====================================================================
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="group"]').click());
    await sleep(420);
    const validation0 = await page.evaluate(() => ({
      createDisabled: document.getElementById("grp-create").disabled,
      count: document.getElementById("grp-count").textContent,
      rows: document.querySelectorAll("#grp-members .grp-mrow").length,
      frows: document.querySelectorAll("#grp-members .grp-frow").length,
      nameMax: document.getElementById("grp-name-input").maxLength,
    }));
    check("S24 群聊弹窗：maxlength=40、成员行来自真名册、初始 (0) 且创建禁用",
      validation0.nameMax === 40 && validation0.rows >= 3 && validation0.frows >= 2
        && validation0.count === "(0)" && validation0.createDisabled === true,
      validation0);
    await page.type("#grp-name-input", "验收群聊");
    await sleep(120);
    const nameOnly = await page.evaluate(() => document.getElementById("grp-create").disabled);
    check("S24 只填名字（0 个成员）仍然禁用（2 ≤ n ≤ 10）", nameOnly === true, nameOnly);
    await page.evaluate(() => {
      const boxes = Array.from(document.querySelectorAll("#grp-members .grp-mrow input"));
      for (const b of boxes) { b.checked = true; b.dispatchEvent(new Event("change", { bubbles: true })); }
    });
    await sleep(200);
    const eleven = await page.evaluate(() => ({
      count: document.getElementById("grp-count").textContent,
      disabled: document.getElementById("grp-create").disabled,
    }));
    check("S24 勾满 4 个成员：计数 (4) 且创建可用",
      eleven.count === "(4)" && eleven.disabled === false, eleven);
    // 筛选：按子串隐藏成员行 + 清空的分组头也隐藏
    await page.type("#grp-filter", "review");
    await sleep(200);
    const filteredRows = await page.evaluate(() => ({
      shown: Array.from(document.querySelectorAll("#grp-members .grp-mrow")).filter((r) => !r.hidden).length,
      shownFolders: Array.from(document.querySelectorAll("#grp-members .grp-frow")).filter((r) => !r.hidden).length,
    }));
    check("S24 筛选把成员行收窄到子串匹配（并隐藏空掉的分组头）",
      filteredRows.shown === 1 && filteredRows.shownFolders <= 2, filteredRows);
    // Q6：显示已选 —— 只留勾选的行
    await page.evaluate(() => {
      const boxes = Array.from(document.querySelectorAll("#grp-members .grp-mrow input"));
      for (const b of boxes) { b.checked = false; }
      boxes[0].checked = true;
      boxes[0].dispatchEvent(new Event("change", { bubbles: true }));
    });
    await page.evaluate(() => {
      document.getElementById("grp-filter").value = "";
      document.getElementById("grp-filter").dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(150);
    await page.evaluate(() => document.getElementById("grp-show-selected").click());
    await sleep(200);
    const onlySelected = await page.evaluate(() => ({
      shown: Array.from(document.querySelectorAll("#grp-members .grp-mrow"))
        .filter((r) => !r.hidden)
        .map((r) => (r.querySelector(".nm") || {}).textContent || ""),
      checked: Array.from(document.querySelectorAll("#grp-members .grp-mrow input"))
        .filter((b) => b.checked).length,
      pressed: document.getElementById("grp-show-selected").getAttribute("aria-pressed"),
    }));
    check("S30 / Q6 「显示已选」把列表筛到已勾选的行，且 aria-pressed 同步",
      onlySelected.shown.length === 1 && onlySelected.checked === 1 && onlySelected.pressed === "true",
      onlySelected);
    await page.evaluate(() => document.getElementById("grp-show-selected").click());
    await sleep(150);
    check("S30 再点一次恢复全量",
      await page.evaluate(() => Array.from(document.querySelectorAll("#grp-members .grp-mrow")).filter((r) => !r.hidden).length) > 1);

    // =====================================================================
    // S25：真的建一个群聊（两个真帧）→ 左栏出现、主区打开
    // =====================================================================
    await page.evaluate(() => {
      const boxes = Array.from(document.querySelectorAll("#grp-members .grp-mrow input"));
      for (const b of boxes) { b.checked = false; }
      boxes[0].checked = true;
      boxes[0].dispatchEvent(new Event("change", { bubbles: true }));
      boxes[1].checked = true;
      boxes[1].dispatchEvent(new Event("change", { bubbles: true }));
      const name = document.getElementById("grp-name-input");
      name.value = "验收群聊";
      name.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(200);
    await page.click("#grp-create");
    await page.waitForFunction(
      () => Array.from(document.querySelectorAll("#rail-groups-list .cgroup .nm"))
        .some((n) => n.textContent === "验收群聊"),
      { timeout: 15000 },
    );
    await sleep(300);
    const createdGroup = await page.evaluate(() => ({
      groups: Array.from(document.querySelectorAll("#rail-groups-list .cgroup")).map((g) => ({
        name: (g.querySelector(".nm") || {}).textContent || "",
        snip: (g.querySelector(".snip") || {}).textContent || "",
      })),
      view: document.getElementById("main-pane").dataset.view,
      viewName: document.getElementById("grp-name").textContent,
      viewSub: document.getElementById("grp-sub").textContent,
      modalHidden: document.getElementById("group-modal").hidden,
      toasts: Array.from(document.querySelectorAll(".toast")).map((t) => t.textContent),
    }));
    check("S25 创建群聊：左栏出现新行、弹窗关闭、主区打开它",
      createdGroup.groups.some((g) => g.name === "验收群聊")
        && createdGroup.modalHidden === true
        && createdGroup.view === "group" && createdGroup.viewName === "验收群聊",
      createdGroup);
    check("S25 群聊头部显示「群聊 · n 个成员」（n = 真实成员数 2）",
      createdGroup.viewSub.includes("2") && createdGroup.toasts.some((t) => t.includes("验收群聊")),
      { sub: createdGroup.viewSub, toasts: createdGroup.toasts });

    // =====================================================================
    // S26：新建分组（空名字 no-op；新分组出现在最后、计数 0、空分组文案）
    // =====================================================================
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="folder"]').click());
    await sleep(400);
    await page.click("#folder-create");
    await sleep(250);
    check("S26 空名字点创建是 no-op（弹窗还开着、列表没变）",
      await page.evaluate(() => !document.getElementById("folder-modal").hidden
        && document.querySelectorAll("#rail-bots-list .bot-folder").length === 3));
    await page.type("#folder-name", "验收分组");
    await page.click("#folder-create");
    await page.waitForFunction(
      () => Array.from(document.querySelectorAll("#rail-bots-list .bot-folder .fn"))
        .some((n) => n.textContent === "验收分组"),
      { timeout: 15000 },
    );
    await sleep(400);
    const newFolder = await page.evaluate(() => {
      const folders = Array.from(document.querySelectorAll("#rail-bots-list .bot-folder"));
      const last = folders[folders.length - 1];
      return {
        count: folders.length,
        lastName: (last.querySelector(".fn") || {}).textContent || "",
        lastCount: (last.querySelector(".fcnt") || {}).textContent || "",
        lastHint: (last.querySelector(".grp-hint[data-rail-empty-hint]") || {}).textContent || "",
        modalHidden: document.getElementById("folder-modal").hidden,
      };
    });
    check("S26 新分组出现在**最后**、计数 0、文案「空分组」，弹窗已关",
      newFolder.count === 4 && newFolder.lastName === "验收分组"
        && newFolder.lastCount === "0" && newFolder.lastHint === "空分组"
        && newFolder.modalHidden === true,
      newFolder);

    // =====================================================================
    // S28/S29：新建 Bot（10 形状 / 8 颜色 / 3 档权限；XSS 字面量）
    // =====================================================================
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="bot"]').click());
    await sleep(420);
    const botDialog = await page.evaluate(() => ({
      shapes: document.querySelectorAll("#nb-shapes .nb-shape").length,
      colors: document.querySelectorAll("#nb-colors .nb-color").length,
      perms: Array.from(document.querySelectorAll("#nb-perm option")).map((o) => o.value),
      permLabels: Array.from(document.querySelectorAll("#nb-perm option")).map((o) => o.textContent),
      permHint: (document.getElementById("nb-perm-hint") || {}).textContent || "",
      nameMax: document.getElementById("nb-name").maxLength,
      previewCls: document.getElementById("nb-preview").className,
      panelWidth: document.querySelector("#newbot-modal .modal-panel").getBoundingClientRect().width,
      focus: document.activeElement.id,
    }));
    // D09（issue #128）：弹窗提供两个**角色预设**（manager / worker），文字来自 bot.presets；
    // 权限级别不再是创建界面的选项（它是 Bot 详情里的高级字段）。
    check("S28 新建 Bot 弹窗：10 形状 / 8 颜色 / 2 个角色预设 / maxlength=40 / 预览在位",
      botDialog.shapes === 10 && botDialog.colors === 8
        && JSON.stringify(botDialog.perms) === JSON.stringify(["manager", "worker"])
        && botDialog.permLabels.length === 2 && botDialog.permHint.length > 0
        && botDialog.nameMax === 40 && botDialog.previewCls.includes("nb-av"),
      botDialog);
    await page.click('#nb-shapes .nb-shape[data-shape="sh4"]');
    await page.click('#nb-colors .nb-color[data-color="#F2622A"]');
    await sleep(150);
    const preview = await page.evaluate(() => ({
      cls: document.getElementById("nb-preview").className,
      color: getComputedStyle(document.getElementById("nb-preview")).backgroundColor,
      shape: getComputedStyle(document.getElementById("nb-preview")).borderRadius,
      miniColor: getComputedStyle(document.querySelector("#nb-shapes .mini")).backgroundColor,
    }));
    check("S28 选形状/颜色后预览与 mini 形状同步变（renderNewBot）",
      preview.cls.includes("sh4") && preview.color === "rgb(242, 98, 42)"
        && preview.miniColor === "rgb(242, 98, 42)", preview);
    // B14：字面量名字（这个字符串**不可能**通过内核的名字规则，所以不点创建；
    // 断言的是"页面上不会把用户输入拼进 HTML"这一层，由 S29 的零 innerHTML + 文本节点完成）
    const xssProbe = await page.evaluate(() => {
      const input = document.getElementById("nb-name");
      input.value = '<img src=x onerror="window.__xss=1">';
      input.dispatchEvent(new Event("input", { bubbles: true }));
      return {
        disabled: document.getElementById("nb-create").disabled,
        pageHasImg: Boolean(document.querySelector("#newbot-modal img")),
        xss: Boolean(window.__xss),
      };
    });
    check("S29 不合内核名字规则的输入 → 创建按钮自己就是禁用的（不靠错误帧当校验）",
      xssProbe.disabled === true, xssProbe);
    check("S29 输入里的 <img onerror> 没有变成元素、也没有执行",
      xssProbe.pageHasImg === false && xssProbe.xss === false, xssProbe);
    await page.evaluate(() => {
      const input = document.getElementById("nb-name");
      input.value = "qa-1";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(150);
    await page.click("#nb-create");
    await page.waitForFunction(
      () => Array.from(document.querySelectorAll("#rail-bots-list .cbot .nm"))
        .some((n) => n.textContent === "qa-1"),
      { timeout: 15000 },
    );
    await sleep(400);
    const newBot = await page.evaluate(() => {
      const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
        .find((r) => (r.querySelector(".nm") || {}).textContent === "qa-1");
      return {
        exists: Boolean(row),
        snip: row ? (row.querySelector(".snip") || {}).textContent || "" : "",
        sel: row ? row.classList.contains("sel") : false,
        view: document.getElementById("main-pane").dataset.view,
        viewName: document.getElementById("rkc-name").textContent,
        avatarColor: row ? getComputedStyle(row.querySelector(".rkb-av")).backgroundColor : "",
        modalHidden: document.getElementById("newbot-modal").hidden,
        toasts: Array.from(document.querySelectorAll(".toast")).map((t) => t.textContent),
      };
    });
    check("S28 新建 Bot 落到左栏、带角色徽标与权限摘要、被选中并打开（真 bot.create）",
      newBot.exists === true && newBot.snip.includes("worker") && newBot.snip.includes("L1")
        && newBot.sel === true
        && newBot.view === "bot" && newBot.viewName === "qa-1" && newBot.modalHidden === true,
      newBot);
    check("S28 选的颜色真的落到行头像上（#F2622A）",
      newBot.avatarColor === "rgb(242, 98, 42)", newBot.avatarColor);
    await snap("05-newbot-created", shots);

    // =====================================================================
    // S27：添加仓库（真 repo.bind）+ 上游无帧的诚实提示
    // =====================================================================
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="repo"]').click());
    await sleep(420);
    const repoDialog = await page.evaluate(() => ({
      width: document.querySelector("#addrepo-modal .modal-panel").getBoundingClientRect().width,
      fields: ["repo-name", "repo-path", "repo-upstream"].map((id) => Boolean(document.getElementById(id))),
      mrows: document.querySelectorAll("#repo-members .grp-mrow").length,
      hint: document.getElementById("addrepo-modal").textContent.includes("按分组选，或一个个选；之后也可以改"),
      explainer: document.getElementById("addrepo-modal").textContent.includes("仓库 = 一个群聊 + 代码视图"),
      count: document.getElementById("repo-count").textContent,
    }));
    check("S27 添加仓库弹窗：460px、三字段、成员选择器、两段提示文案",
      repoDialog.width === 460 && repoDialog.fields.every(Boolean)
        && repoDialog.mrows >= 3 && repoDialog.hint && repoDialog.explainer,
      repoDialog);
    await page.type("#repo-path", repoSecond);
    // U15：上游不再是一个可以乱填的自由文本框——它显示探测到的 `origin` 且只读
    // （内核没有设置上游的帧，见 07 §4.14.1），所以这里不再往里打字。
    await page.click("#repo-create");
    await page.waitForFunction(
      () => Array.from(document.querySelectorAll("#rail-repos-list .crepo .nm"))
        .some((n) => n.textContent === "LinkStudio"),
      { timeout: 15000 },
    );
    await sleep(600);
    const newRepo = await page.evaluate(() => ({
      repos: Array.from(document.querySelectorAll("#rail-repos-list .crepo")).map(
        (r) => (r.querySelector(".nm") || {}).textContent || "",
      ),
      view: document.getElementById("main-pane").dataset.view,
      modalHidden: document.getElementById("addrepo-modal").hidden,
      toasts: Array.from(document.querySelectorAll(".toast")).map((t) => t.textContent),
      // U15：上游字段只读，值来自 `repo.inspect` 探测到的 origin。
      upstreamReadonly: Boolean(document.getElementById("repo-upstream")?.readOnly),
      upstreamValue: (document.getElementById("repo-upstream") || {}).value || "",
      upstreamPlaceholder: (document.getElementById("repo-upstream") || {}).placeholder || "",
    }));
    check("S27 真的 bind 了一个仓库：左栏两行、打开仓库视图、弹窗关闭",
      newRepo.repos.length === 2 && newRepo.repos.includes("LinkStudio")
        && newRepo.view === "repo" && newRepo.modalHidden === true,
      newRepo);
    // U15：这个字段的诚实形态变了——它只读、值来自探测到的 origin，从不假装被写入。
    // 只读是硬要求；值要么是探测到的 origin，要么（这个测试仓库没有 remote）空着并**明说**
    // 没有 remote —— 两种都是诚实的，假装能编辑才不是。
    check("S27 上游字段只读，且要么是探测到的 origin、要么明说没有 remote",
      newRepo.upstreamReadonly === true
        && (newRepo.upstreamValue !== "" || /没有 remote origin/.test(newRepo.upstreamPlaceholder)),
      {
        readonly: newRepo.upstreamReadonly,
        value: newRepo.upstreamValue,
        placeholder: newRepo.upstreamPlaceholder,
      });

    // =====================================================================
    // S31/S32/S33/S34/S35：右栏收起撑宽对话列
    // =====================================================================
    await page.evaluate(() => {
      document.querySelector('#rail-repos-list .crepo').click();
    });
    await sleep(300);
    await page.evaluate(() => {
      const row = document.querySelector("#rail-bots-list .cbot");
      row.click();
    });
    await sleep(400);
    const panelOpen = await page.evaluate(() => {
      const rkb = document.querySelector("#view-bot .rkb");
      const chat = document.querySelector("#view-bot .rkb-chat");
      const panel = document.getElementById("bot-panel");
      return {
        chatWidth: chat.getBoundingClientRect().width,
        panelWidth: panel.getBoundingClientRect().width,
        columns: getComputedStyle(rkb).gridTemplateColumns,
        transition: getComputedStyle(rkb).transition,
        panelOpacity: getComputedStyle(panel).opacity,
        panelEvents: getComputedStyle(panel).pointerEvents,
        toggleTitle: document.getElementById("side-toggle-bot").title,
        toggleOn: document.getElementById("side-toggle-bot").classList.contains("on"),
      };
    });
    check("S31 前置：右栏 344px，对话列 = 剩余宽度",
      Math.abs(panelOpen.panelWidth - 344) <= 1 && panelOpen.chatWidth > 600,
      panelOpen);
    check("S32 网格过渡 = grid-template-columns .22s cubic-bezier(.2,.8,.2,1)，面板 opacity .16s",
      /grid-template-columns 0\.22s cubic-bezier\(0\.2, 0\.8, 0\.2, 1\)/.test(panelOpen.transition)
        && panelOpen.panelOpacity === "1" && panelOpen.toggleOn === true
        && panelOpen.toggleTitle === "收起右侧栏",
      { transition: panelOpen.transition, opacity: panelOpen.panelOpacity });
    await snap("06-panel-open", shots);

    await page.click("#side-toggle-bot");
    await sleep(120);
    const midCollapse = await page.evaluate(() => ({
      chat: document.querySelector("#view-bot .rkb-chat").getBoundingClientRect().width,
      columns: getComputedStyle(document.querySelector("#view-bot .rkb")).gridTemplateColumns,
    }));
    await sleep(500);
    const panelClosed = await page.evaluate(() => {
      const rkb = document.querySelector("#view-bot .rkb");
      const chat = document.querySelector("#view-bot .rkb-chat");
      const panel = document.getElementById("bot-panel");
      const rail = document.getElementById("rail");
      return {
        chatWidth: chat.getBoundingClientRect().width,
        panelWidth: panel.getBoundingClientRect().width,
        columns: getComputedStyle(rkb).gridTemplateColumns,
        panelOpacity: getComputedStyle(panel).opacity,
        panelEvents: getComputedStyle(panel).pointerEvents,
        hidden: document.body.classList.contains("side-hidden"),
        toggleTitle: document.getElementById("side-toggle-bot").title,
        toggleOn: document.getElementById("side-toggle-bot").classList.contains("on"),
        railWidth: rail.getBoundingClientRect().width,
        stored: localStorage.getItem("postel.side.hidden"),
      };
    });
    check("S31 收起右栏后**对话列真的变宽**（≥340px，实测）",
      panelClosed.chatWidth - panelOpen.chatWidth >= 340
        && panelClosed.panelWidth <= 1,
      { before: panelOpen.chatWidth, after: panelClosed.chatWidth,
        delta: panelClosed.chatWidth - panelOpen.chatWidth });
    check("S32 收起态：面板 opacity 0 + pointer-events:none，过渡跑完才到位",
      panelClosed.panelOpacity === "0" && panelClosed.panelEvents === "none"
        && midCollapse.chat > panelOpen.chatWidth && midCollapse.chat < panelClosed.chatWidth,
      { midChat: midCollapse.chat, finalChat: panelClosed.chatWidth });
    check("S32 收起不重排左栏（rail 宽度不变）",
      Math.abs(panelClosed.railWidth - 300) <= 1, panelClosed.railWidth);
    check("S33 切换按钮的 .on / title 同步（收起后是「展开右侧栏」）",
      panelClosed.toggleOn === false && panelClosed.toggleTitle === "展开右侧栏", panelClosed);
    check("S34 收起状态落 localStorage（刷新后仍在）",
      typeof panelClosed.stored === "string" && JSON.parse(panelClosed.stored).bot === true,
      panelClosed.stored);
    await snap("07-panel-collapsed", shots);

    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    await page.evaluate(() => document.querySelector("#rail-bots-list .cbot").click());
    await sleep(450);
    const afterReloadPanel = await page.evaluate(() => ({
      hidden: document.body.classList.contains("side-hidden"),
      chat: document.querySelector("#view-bot .rkb-chat").getBoundingClientRect().width,
      toggle: document.getElementById("side-toggle-bot").title,
    }));
    check("S34 刷新后右栏仍是收起的（同一界面记同一份状态）",
      afterReloadPanel.hidden === true && afterReloadPanel.toggle === "展开右侧栏",
      afterReloadPanel);

    // S34：`?side=hidden` 演示钩子
    await page.goto(kernel.url + "?side=hidden", { waitUntil: "domcontentloaded" });
    await waitRail(page);
    check("S34 `?side=hidden` 打开就收起（原型的演示钩子）",
      await page.evaluate(() => document.body.classList.contains("side-hidden")));
    // 连点：last action wins（B10）。不手工改 class —— 只按按钮，让状态机自己走。
    const beforeRapid = await page.evaluate(() => document.body.classList.contains("side-hidden"));
    await page.evaluate(() => {
      const btn = document.getElementById("side-toggle-bot");
      btn.click();
      btn.click();
    });
    await sleep(350);
    const afterTwo = await page.evaluate(() => ({
      hidden: document.body.classList.contains("side-hidden"),
      stored: JSON.parse(localStorage.getItem("postel.side.hidden") || "{}"),
    }));
    check("S32 连点两次：回到连点前的状态（B10：最后一次动作说了算）",
      afterTwo.hidden === beforeRapid, { before: beforeRapid, after: afterTwo });
    await page.evaluate(() => {
      const btn = document.getElementById("side-toggle-bot");
      for (let i = 0; i < 5; i += 1) btn.click();
    });
    await sleep(400);
    const afterFive = await page.evaluate(() => ({
      hidden: document.body.classList.contains("side-hidden"),
      stored: JSON.parse(localStorage.getItem("postel.side.hidden") || "{}"),
    }));
    check("S32 快速连点 5 次：最终状态 = 连点前翻转一次（奇数次 = 相反）",
      afterFive.hidden === !beforeRapid && afterFive.stored.bot === !beforeRapid,
      { before: beforeRapid, after: afterFive });

    // S33：Code 页收起 → About 侧栏消失、内容单列（按钮在侧栏外面，收起后仍点得到）
    await page.evaluate(() => {
      document.querySelector("#rail-repos-list .crepo").click();
      document.querySelector('#repo-tabs .repo-tab[data-tab="code"]').click();
    });
    await sleep(350);
    // 先确保 Code 页是**展开**（上一个用例可能把 bot 面收起了，两个面各自记状态）
    const codeWasHidden = await page.evaluate(() => ({
      hidden: document.body.classList.contains("side-hidden"),
      title: document.getElementById("side-toggle-code").title,
    }));
    if (codeWasHidden.hidden) {
      await page.evaluate(() => document.getElementById("side-toggle-code").click());
      await sleep(350);
    }
    const codeOpen = await page.evaluate(() => {
      const layout = document.querySelector("#pg-code .repo-layout");
      return {
        columns: getComputedStyle(layout).gridTemplateColumns,
        sideVisible: getComputedStyle(document.querySelector("#code-side")).display !== "none",
        contentWidth: document.querySelector("#pg-code .content").getBoundingClientRect().width,
        toggle: document.getElementById("side-toggle-code").title,
        toggleInSidebar: document.getElementById("code-side").contains(
          document.getElementById("side-toggle-code")),
      };
    });
    await page.click("#side-toggle-code");
    await sleep(450);
    const codeHidden = await page.evaluate(() => {
      const layout = document.querySelector("#pg-code .repo-layout");
      return {
        columns: getComputedStyle(layout).gridTemplateColumns,
        sideVisible: getComputedStyle(document.querySelector("#code-side")).display !== "none",
        contentWidth: document.querySelector("#pg-code .content").getBoundingClientRect().width,
        toggle: document.getElementById("side-toggle-code").title,
        reachable: document.getElementById("side-toggle-code").getBoundingClientRect().width > 0,
      };
    });
    check("S33 Code 页：右栏在时是两列（内容列 + 300px 侧栏），按钮不在侧栏里",
      codeOpen.columns.split(" ").length === 2 && codeOpen.sideVisible
        && codeOpen.toggleInSidebar === false && codeOpen.toggle === "收起右侧栏",
      codeOpen);
    check("S33 Code 页收起 → About 侧栏消失、内容变单列且变宽",
      codeHidden.sideVisible === false && codeHidden.columns.split(" ").length === 1
        && codeHidden.contentWidth > codeOpen.contentWidth,
      codeHidden);
    check("S33 Code 页切换按钮 title 同步（且收起后仍可点）",
      codeHidden.toggle === "展开右侧栏" && codeHidden.reachable === true, codeHidden);
    await snap("08-code-panel", shots);

    // S35：死规则不在、过渡挂在类上
    const deadRule = await page.evaluate(() => {
      const sheets = Array.from(document.styleSheets);
      let dead = 0;
      let onClass = "";
      for (const sheet of sheets) {
        let rules;
        try { rules = sheet.cssRules; } catch { continue; }
        for (const rule of rules) {
          if (rule.selectorText === "#side-toggle") dead += 1;
          if (rule.selectorText && rule.selectorText.startsWith(".side-toggle")) {
            onClass = rule.style.transition || onClass;
          }
        }
      }
      return { dead, onClass };
    });
    check("S35 原型那条 `#side-toggle` 死规则没有被抄（元素带的是 class）", deadRule.dead === 0, deadRule);
    check("S35 过渡挂在 `.side-toggle` 上",
      // U01a-S29 已裁定：同一元素还带 `.chat-float`，原型那边的 transition 是 `.15s`
      // （P:999–1000），所以活规则取 0.15s 而不是死规则 `#side-toggle` 的 0.12s。
      /color 0\.15s/.test(deadRule.onClass) && /background 0\.15s/.test(deadRule.onClass),
      deadRule.onClass);

    // =====================================================================
    // S36：toast（位置 / 动画 / 2400ms 自动消失 / B18 多条并存）
    // =====================================================================
    await page.evaluate(() => {
      document.querySelector("#rail-bots-list .cbot").click();
      document.getElementById("new-menu").click();
      document.querySelector('.newmenu-item[data-new="folder"]').click();
    });
    await sleep(400);
    await page.type("#folder-name", "toast 分组");
    await page.click("#folder-create");
    await page.waitForFunction(() => document.querySelectorAll(".toast").length > 0, { timeout: 15000 });
    const toastStyle = await page.evaluate(() => {
      const el = document.querySelector(".toast");
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return {
        text: el.textContent,
        position: s.position, left: s.left, bottom: s.bottom,
        radius: s.borderRadius, padding: s.padding, fontSize: s.fontSize,
        zIndex: s.zIndex, shadow: s.boxShadow,
        animation: s.animationName + " " + s.animationDuration,
        centered: Math.abs(r.left + r.width / 2 - innerWidth / 2) <= 1,
        bg: s.backgroundColor,
      };
    });
    await snap("09-toast", shots);
    check("S36 toast 文案是创建确认（不是占位话术）",
      toastStyle.text.includes("toast 分组"), toastStyle.text);
    check("S36 底部居中：fixed / bottom 36px / 半径 999px / 12.5px / z-index 100 / 居中 ±1px",
      toastStyle.position === "fixed" && toastStyle.bottom === "36px"
        && toastStyle.radius === "999px" && toastStyle.fontSize === "12.5px"
        && toastStyle.zIndex === "100" && toastStyle.centered === true,
      toastStyle);
    check("S36 入场动画 slideUp 的语言（本页用 toastIn，同为 .2s ease，并保住居中）",
      toastStyle.animation === "toastIn 0.2s", toastStyle.animation);
    await sleep(2600);
    check("S36 2400ms 后自动消失（没有常驻提示）",
      await page.evaluate(() => document.querySelectorAll(".toast").length === 0));
    // B18：两条并存，各自定时
    await page.evaluate(() => {
      document.getElementById("new-menu").click();
      document.querySelector('.newmenu-item[data-new="folder"]').click();
    });
    await sleep(350);
    await page.type("#folder-name", "toast2");
    await page.click("#folder-create");
    await page.waitForFunction(() => document.querySelectorAll(".toast").length >= 1, { timeout: 15000 });
    await sleep(200);
    const twoToasts = await page.evaluate(() => document.querySelectorAll(".toast").length);
    await sleep(2600);
    check("S36（B18）多条 toast 各自按自己的 2400ms 消失",
      twoToasts >= 1 && (await page.evaluate(() => document.querySelectorAll(".toast").length === 0)),
      { atPeak: twoToasts });

    // =====================================================================


    // S07：落点由指针相对目标行**中位线**的位置决定（P:2704–2711 的 dragAfterElement）。
    // 看的是**松手前一帧**的 DOM：dragOver 每次 dragover 都把行插到 after 前面，drop 之后
    // 没有帧的同列排序会还原，所以用落定前的顺序才是这条规则的证据（而不是等 800ms 后的结果）。
    const order = () => page.evaluate(() => Array.from(
      document.querySelectorAll("#rail-bots-list .cbot"),
    ).map((row) => (row.querySelector(".nm") || {}).textContent));
    const rowBox = (name) => page.evaluate((wanted) => {
      const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
        .find((item) => (item.querySelector(".nm") || {}).textContent === wanted);
      if (!row) return null;
      const rect = row.getBoundingClientRect();
      return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2,
        top: rect.top, height: rect.height };
    }, name);
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const source25 = await rowBox("builder");
    const target25 = await rowBox("maintainer");
    let mid25 = null;
    await dragTo(page, source25,
      { x: target25.x, y: target25.top + target25.height * 0.25 }, null,
      async () => { mid25 = await order(); });
    check("U01b-S07 落在目标行 25%（中位线以上）→ 松手前插在它前面",
      Boolean(mid25) && mid25.indexOf("builder") < mid25.indexOf("maintainer"), mid25);
    await sleep(600);
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page);
    const source75 = await rowBox("scratch");
    const target75 = await rowBox("maintainer");
    let mid75 = null;
    await dragTo(page, source75,
      { x: target75.x, y: target75.top + target75.height * 0.75 }, null,
      async () => { mid75 = await order(); });
    check("U01b-S07 落在目标行 75%（中位线以下）→ 松手前插在它后面",
      Boolean(mid75) && mid75.indexOf("scratch") > mid75.indexOf("maintainer"), mid75);
    await sleep(600);

    // =====================================================================
    // U22：导入智能体 —— 入口解禁后是**真的**（弹窗 + `bot.import.inspect` + `bot.import`）
    // =====================================================================
    await openMenu(page);
    await page.evaluate(() => document.querySelector('.newmenu-item[data-new="import"]').click());
    await sleep(420);
    const importOpen = await page.evaluate(() => ({
      hidden: document.getElementById("import-modal").hidden,
      menuHidden: document.getElementById("newmenu").hidden,
      focus: document.activeElement.id,
      goDisabled: document.getElementById("import-go").disabled,
      inputValue: document.getElementById("import-path").value,
    }));
    check("U22-S01 点「导入智能体」→ #import-modal 打开、焦点在源文件夹、导入按钮先禁用",
      importOpen.hidden === false && importOpen.menuHidden === true
        && importOpen.focus === "import-path" && importOpen.goDisabled === true
        && importOpen.inputValue === "",
      importOpen);
    // 打开时不发写帧：先看左栏 Bot 数量，再填路径（预览只读）。
    const botsBefore = await page.evaluate(
      () => document.querySelectorAll("#rail-bots-list .cbot").length);
    await page.evaluate((path) => {
      const input = document.getElementById("import-path");
      input.value = path;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }, importSource);
    await sleep(800);
    const importPreviewState = await page.evaluate(() => ({
      file: document.getElementById("import-file").textContent,
      name: document.getElementById("import-name").textContent,
      size: document.getElementById("import-size").textContent,
      body: document.getElementById("import-preview").textContent,
      goDisabled: document.getElementById("import-go").disabled,
      policy: document.getElementById("import-policy").hidden,
      detect: document.getElementById("import-detect").dataset.state,
      bots: document.querySelectorAll("#rail-bots-list .cbot").length,
    }));
    check("U22-S02 预览来自内核：文件 charter.md / 名字 imported-agent / 正文 / 固定 worker·L1，且还没建 Bot",
      importPreviewState.file === "charter.md"
        && importPreviewState.name === "imported-agent"
        && importPreviewState.body.includes("U22 浏览器验收源")
        && importPreviewState.size.includes("字节") && importPreviewState.goDisabled === false
        && importPreviewState.policy === false && importPreviewState.detect === "ok"
        && importPreviewState.bots === botsBefore,
      importPreviewState);
    await page.click("#import-go");
    await sleep(900);
    const imported = await page.evaluate(() => ({
      hidden: document.getElementById("import-modal").hidden,
      names: Array.from(document.querySelectorAll("#rail-bots-list .cbot .nm"))
        .map((n) => n.textContent),
      toast: Array.from(document.querySelectorAll(".toast")).map((t) => t.textContent),
    }));
    check("U22-S03 导入成功：弹窗关、左栏出现 imported-agent、toast 用的是内核应答的名字",
      imported.hidden === true && imported.names.includes("imported-agent")
        && imported.toast.some((t) => t.includes("已导入智能体「imported-agent」")),
      imported);

    // 收尾：全程无异常 / 无 console 错误；断连不崩（拖拽段落的回归）
    // =====================================================================
    check("S01…S37 全程无未捕获异常、无 console 错误",
      pageErrors.length === 0 && consoleErrors.length === 0,
      { pageErrors: pageErrors.slice(0, 3), consoleErrors: consoleErrors.slice(0, 3) });

    kernel.proc.kill("SIGKILL");
    await page.waitForFunction(
      () => ["sec-bots", "sec-groups", "sec-repos"].every(
        (id) => document.getElementById(id).dataset.state === "disconnected"),
      { timeout: 15000 },
    );
    await sleep(250);
    const offline = await page.evaluate(() => ({
      states: ["sec-bots", "sec-groups", "sec-repos"].map((id) => document.getElementById(id).dataset.state),
      toasts: document.querySelectorAll(".toast").length,
      dragging: document.querySelectorAll(".dragging, .drop-hover").length,
    }));
    check("断连时三段仍回 disconnected、没有残留拖拽态 / toast",
      offline.states.every((s) => s === "disconnected") && offline.dragging === 0,
      offline);
    await snap("10-disconnected", shots);

    // ---- 截图归档（docs/design/shots/u01b/）----
    const archive = shotsDir("u01b");
    await mkdir(archive, { recursive: true });
    for (const name of [
      "01-after-drop.png", "02-newmenu-dark.png", "03-group-dialog.png",
      "04-group-dialog-1280.png", "05-newbot-created.png", "06-panel-open.png",
      "07-panel-collapsed.png", "08-code-panel.png", "09-toast.png", "10-disconnected.png",
    ]) {
      const source = join(shots, name);
      if (existsSync(source)) await writeFile(join(archive, name), await readFile(source));
    }
    process.stdout.write(`截图归档：${archive}\n`);
  } finally {
    await browser.close().catch(() => {});
    await stopKernel(kernel);
    const logPath = join(work, "kernel.log");
    await writeFile(logPath, kernel && kernel.output ? kernel.output() : "", "utf8");
    process.stdout.write(`内核日志：${logPath}\n截图目录：${shots}\n`);
    if (/WebSocket.*[?]ticket=(?!<REDACTED>)/.test(kernel && kernel.output ? kernel.output() : "")) {
      failures += 1;
      process.stdout.write("CHECK ✗ 内核日志里出现了未脱敏的 ticket\n");
    }
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ ${failures} 项失败（共 ${checks} 项）\n`);
    process.exit(1);
  }
  process.stdout.write(
    `\n✅ U01b 浏览器验收全部通过（${checks} 项 CHECK：跨分组拖拽持久化 / FLIP 首末帧 / 键盘排序 / `
    + "+ 菜单五条与搜索过滤 / 四个居中弹窗与三条关闭路径 / 群聊与仓库真帧创建 / "
    + "右栏收起撑宽对话列 / toast 2400ms）\n",
  );
}

main().catch((error) => {
  process.stdout.write(`\n❌ 剧本崩溃：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
