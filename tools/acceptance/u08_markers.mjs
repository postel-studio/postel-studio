#!/usr/bin/env node
/*
 * U08 验收：真 Chrome + 真内核 + 真 WS，跑「marker 渲染 / 三个身份状态 / 墓碑页 / 跨表面一致」。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。这个脚本补的是那一层：起真内核
 * （`postel-studio serve`，生产接线）、用**生产 store** 造数据（`u08_seed.py`：三个 Bot、一个
 * 墓碑、一个未知 id、真 git 仓库 + 不可信 README）、开真 Chrome、真的点 chip、真的点作者行。
 *
 * 它证明的是**页面**那一半；模型那一半在 `tests/test_markers_view.py` 与
 * `tests/test_u08_marker_payload.py`（服务端合成 `bodyModel`，页面只渲染）。两者合起来才是
 * `docs/design/issues/U08-marker-rendering.md` §5 的 U08-S01…S09。
 *
 * 十条 CHECK 对十行里的九行（U08-S10 是 `n/a`：D04a §2 冻结了硬删除，本切片不造 purge）。
 * 每条 CHECK 的名字就是清单里的锚点（`#identity` / `#active` / …），失败时能直接对回行。
 *
 * **不进项目依赖**：只需要本机已装的 puppeteer-core 与 Chrome；缺一样的就 SKIP 并 exit 0
 * （跳过不是通过）。用法：`node tools/acceptance/u08_markers.mjs`
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn as spawnFn } from "node:child_process";
import { createRequire } from "node:module";
import { copyFile, mkdir, mkdtemp, readdir } from "node:fs/promises";
import { existsSync } from "node:fs";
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
const SHOTS = shotsDir("u08");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// 环境探测：缺什么就 SKIP 并说清楚原因 —— 绝不静默地"绿"。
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
// 内核 + 种子（独立 POSTEL_HOME，绝不碰真实 ~/.postel）
// ---------------------------------------------------------------------------

async function startKernel(stateHome) {
  const proc = spawnFn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + 40_000;
  while (Date.now() < deadline) {
    const match = output.match(/地址\s+(http:\/\/127\.0\.0\.1:\d+)/);
    if (match) return { proc, url: match[1], output: () => output };
    if (proc.exitCode !== null) {
      throw new Error(`内核启动失败（退出码 ${proc.exitCode}）：\n${output}`);
    }
    await sleep(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`内核 40s 内没打印地址：\n${output}`);
}

async function stopProcess(proc) {
  if (!proc || proc.exitCode !== null || proc.signalCode !== null) return;
  proc.kill("SIGTERM");
  await new Promise((done) => {
    const timer = setTimeout(done, 15000);
    proc.on("exit", () => {
      clearTimeout(timer);
      done();
    });
  });
}

async function seed(stateHome, repoPath) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u08_seed.py"), stateHome, repoPath],
    { cwd: REPO_ROOT, timeout: 120000 },
  );
  const line = stdout.trim().split("\n").pop();
  const map = {};
  for (const token of line.split(/\s+/)) {
    const at = token.indexOf("=");
    if (at > 0) map[token.slice(0, at)] = token.slice(at + 1);
  }
  return { line, map };
}

async function tombstone(stateHome, botId) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u08_seed.py"), stateHome, "--tombstone", botId],
    { cwd: REPO_ROOT, timeout: 60000 },
  );
  return stdout.trim().split("\n").pop();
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

let page_screenshot = async () => {};
let page_clip = null;
async function snap(name, shots) {
  const path = join(shots, `${name}.png`);
  await page_screenshot(path);
  return path;
}

/** 只截一个元素的区域：证据要能一眼看出「这一条消息里有三个 chip」。 */
async function snapClip(name, shots, rect) {
  const path = join(shots, `${name}.png`);
  if (rect && page_clip) await page_clip(path, rect);
  return path;
}

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 25000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-bots")?.dataset.state),
    { timeout: 25000 });
  await sleep(300);
}

async function pickRail(page, kind, name) {
  return page.evaluate((kind, name) => {
    const sel = kind === "bot" ? "#rail-bots-list .cbot"
      : (kind === "group" ? "#rail-groups-list .cgroup" : "#rail-repos-list .crepo");
    const rows = Array.from(document.querySelectorAll(sel));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === name);
    if (!row) return false;
    row.click();
    return true;
  }, kind, name);
}

/** 等某个线程渲染出至少 `n` 条消息（loadChat 是异步的）。 */
async function waitMessages(page, threadSel, n) {
  await page.waitForFunction(
    (sel, count) => document.querySelectorAll(`${sel} .rkb-msg`).length >= count,
    { timeout: 25000 }, threadSel, n);
  await sleep(250);
}

/** 一个线程里的：每条消息、每个 chip、作者行。 */
async function threadState(page, threadSel) {
  return page.evaluate((sel) => {
    const root = document.querySelector(sel);
    if (!root) return null;
    const msgs = Array.from(root.querySelectorAll(".rkb-msg")).map((m) => {
      const who = m.querySelector(".rkb-bname");
      return {
        id: m.dataset.messageId || "",
        user: m.classList.contains("user"),
        text: (m.querySelector(".rkb-bubble, .rkb-text") || {}).textContent || "",
        author: who ? (who.textContent || "") : "",
        authorState: who ? (who.dataset.state || "") : "",
        authorColor: who ? getComputedStyle(who).color : "",
        chips: Array.from(m.querySelectorAll(".rkb-mchip")).map((c) => ({
          text: c.textContent,
          state: c.dataset.state,
          botId: c.dataset.botId,
          title: c.title,
          role: c.getAttribute("role"),
          tabindex: c.getAttribute("tabindex"),
          color: getComputedStyle(c).color,
        })),
        codes: Array.from(m.querySelectorAll("pre.rkb-code, code")).map((c) => c.textContent),
      };
    });
    return {
      messages: msgs,
      text: root.textContent || "",
      chips: msgs.flatMap((m) => m.chips),
    };
  }, threadSel);
}

async function paletteColor(page, name) {
  return page.evaluate((token) => {
    const probe = document.createElement("span");
    probe.style.color = `var(${token})`;
    document.body.appendChild(probe);
    const value = getComputedStyle(probe).color;
    probe.remove();
    return value;
  }, name);
}

function tokenFor(threadSel) {
  return threadSel === "#bot-thread" ? "rkc" : (threadSel === "#grp-thread" ? "grp" : "rp");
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

  const work = tmpRoot("postel-u08-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  const repoPath = join(work, "u08-repo");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  let kernel = await startKernel(stateHome);
  let browser = null;
  try {
    // 内核先起来建 state.db，再走生产 store 造数据，再重启让页面从干净状态读。
    await stopProcess(kernel.proc);
    await sleep(400);
    const seeded = await seed(stateHome, repoPath);
    process.stdout.write(`种子：${seeded.line}\n`);
    const state = seeded.map;
    kernel = await startKernel(stateHome);

    browser = await puppeteer.launch({
      executablePath: chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 120000,
    });
    const page = await browser.newPage();
    page_screenshot = (path) => page.screenshot({ path });
    page_clip = (path, rect) => page.screenshot({ path, clip: rect });
    await page.setViewport({ width: 1440, height: 900 });
    const consoleErrors = [];
    page.on("pageerror", (err) => consoleErrors.push(String(err)));
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);

    const builderId = state.builder;
    const reviewerId = state.reviewer;
    const retiredId = state.retired;
    const unresolvedId = `bot_${state.unresolved}`;
    const expectedMessages = Number(state.messages);

    // =====================================================================
    // 1. 线程表面：三态 + 围栏 + 长名字 + 混合（U08-S01/S02/S03/S04/S05/S09）
    // =====================================================================
    if (!(await pickRail(page, "bot", "builder"))) {
      throw new Error("左栏里找不到 builder（种子没生效）");
    }
    await waitMessages(page, "#bot-thread", expectedMessages);
    let botThread = await threadState(page, "#bot-thread");
    const muted = await paletteColor(page, "--rk-muted-fg");

    // --- U08-S01 identity：作者行来自本地 Bot 行，不来自 marker 文字
    const authored = botThread.messages.filter((m) => !m.user && m.author);
    const builderMsg = authored.find((m) => m.author === "builder");
    check("U08-S01 #identity：Bot 消息的作者行 = 本地 Bot 行的名字 + 身份色，不是 marker 文字",
      Boolean(builderMsg) && builderMsg.author === "builder"
        && builderMsg.authorColor !== "rgb(0, 0, 0)"
        && !builderMsg.text.includes("postel-")
        && builderMsg.text === "收到，开始改。",
      builderMsg && { author: builderMsg.author, color: builderMsg.authorColor,
        text: builderMsg.text });

    // --- U08-S02 active：可点、身份色、点开那个 Bot
    const activeChip = botThread.chips.find((c) => c.state === "active");
    check("U08-S02 #active：`active` chip：`@reviewer`、身份色、role=button、可聚焦",
      Boolean(activeChip) && activeChip.text === "@reviewer"
        && activeChip.role === "button" && activeChip.tabindex === "0"
        && activeChip.color !== muted && activeChip.title === "打开 reviewer",
      activeChip);
    await snap("01-thread-states", shots);

    // --- U08-S03 deleted：中性色、不可点、title 说明、正文一个字不差
    const deletedChip = botThread.chips.find((c) => c.state === "deleted");
    // 正文的可见文字：chip 显示成 `@name`，所以整段 textContent 里就是它（marker 不在）。
    const deletedText = "老同事 @retired 以前 review 过这里。";
    const deletedMsg = botThread.messages.find((m) => m.chips.some((c) => c.state === "deleted"));
    check("U08-S03 #deleted：`deleted` chip：墓碑名字、中性色、不可点不可聚焦、title 说明已删除",
      Boolean(deletedChip) && deletedChip.text === "@retired"
        && deletedChip.color === muted && deletedChip.role === null
        && deletedChip.tabindex === null
        && deletedChip.title.includes("这个 Bot 已删除")
        && Boolean(deletedMsg) && deletedMsg.text === deletedText,
      { chip: deletedChip, text: deletedMsg && deletedMsg.text, expected: deletedText });

    // --- 作者行的墓碑态（同一个 deleted 状态，落在正文作者上）
    const retiredMsg = authored.find((m) => m.authorState === "deleted");
    check("U08-S03 #deleted（作者行）：删掉的 Bot 自己的历史消息：名字 + `已删除` 标签、中性色",
      Boolean(retiredMsg) && retiredMsg.author === "retired已删除"
        && retiredMsg.authorColor === muted && retiredMsg.text === "历史消息：我当时 review 过。",
      retiredMsg && { author: retiredMsg.author, color: retiredMsg.authorColor });

    // --- U08-S04 unresolved：可见名字照抄、中性、`未知 Bot`
    const unresolvedChip = botThread.chips.find((c) => c.state === "unresolved");
    const unresolvedMsg = botThread.messages.find(
      (m) => m.chips.some((c) => c.state === "unresolved" && c.text === "@Ghost"));
    check("U08-S04 #unresolved：可见名字照抄正文（`Ghost`）、中性色、`未知 Bot` 提示、正文保留",
      Boolean(unresolvedChip) && unresolvedChip.text === "@Ghost"
        && unresolvedChip.color === muted && unresolvedChip.role === null
        && unresolvedChip.title.includes("未知 Bot")
        && Boolean(unresolvedMsg) && unresolvedMsg.text === "@Ghost 是谁？",
      { chip: unresolvedChip, text: unresolvedMsg && unresolvedMsg.text });

    // --- 围栏：代码块里是字面量，没有 chip（B4）
    const fenceMsg = botThread.messages.find((m) => m.codes.length > 0);
    check("U08 B4：围栏里的 marker 是**字面量代码**（没有 chip、逐字保留）",
      Boolean(fenceMsg) && fenceMsg.chips.length === 0
        && fenceMsg.codes.some((c) => c.includes("postel-m-")),
      fenceMsg && { codes: fenceMsg.codes, chips: fenceMsg.chips.length });

    // --- 长名字：chip 显示整段可见名字（B10）
    const longChip = botThread.chips.find((c) => c.text.length > 100);
    check("U08 B10：200 字符的可见名字：chip 保留全部（截断是 CSS 的事，不是模型丢字）",
      Boolean(longChip) && longChip.text.length === 200 + 1,
      longChip && { length: longChip.text.length });

    // --- U08-S05 mixed + 崩溃自由：一条消息里三种状态同时在
    const mixed = botThread.messages.find((m) => m.chips.length >= 3);
    check("U08-S05 #mixed：一条消息里同时渲染 active / deleted / unresolved 三个 chip，全线程无丢消息",
      Boolean(mixed) && mixed.chips.length === 3
        && new Set(mixed.chips.map((c) => c.state)).size === 3
        && botThread.messages.length === expectedMessages,
      mixed && { chips: mixed.chips.map((c) => `${c.state}:${c.text}`),
        messages: botThread.messages.length, expected: expectedMessages });
    const mixedRect = await page.evaluate(() => {
      const node = Array.from(document.querySelectorAll("#bot-thread .rkb-msg"))
        .find((m) => m.querySelectorAll(".rkb-mchip").length === 3);
      if (!node) return null;
      const box = node.getBoundingClientRect();
      return { x: Math.max(0, box.x - 8), y: Math.max(0, box.y - 8),
        width: Math.min(1400, box.width + 16), height: Math.min(880, box.height + 16) };
    });
    await snapClip("02-mixed-message", shots, mixedRect);

    // --- U08-S09 no-at / no raw marker：整个页面正文里没有 `<postel-…>`
    const leakage = await page.evaluate(() => {
      // 只扫**正文文字**：围栏 / 行内代码里的 marker 是字面量（doc 14 §3，U03-S05），
      // 它们不在本行的射程内 —— 本行说的是「页面把 marker 当身份显示」的那些地方。
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const hits = [];
      let node = walker.nextNode();
      while (node) {
        const parent = node.parentElement;
        // 不可见的东西不算「页面上看得见」：代码块是字面量（doc 14 §3），脚本/样式根本不渲染。
        const skip = parent && parent.closest("pre, code, script, style, template");
        const text = node.data || "";
        if (!skip && /postel-[bm]-/.test(text)) hits.push(text.slice(0, 60));
        node = walker.nextNode();
      }
      return { hits, count: hits.length };
    });
    check("U08-S09 #no-at：页面正文里没有任何 `<postel-…>` 字样（一处在围栏代码里就够红）",
      leakage.count === 0, leakage);

    // =====================================================================
    // 2. 跨表面一致（U08-S05 的「同一个渲染器」）
    // =====================================================================
    const chipSignature = (state) => state.messages.map((m) =>
      `${m.user ? "u" : "a"}|${m.text}|${m.chips.map((c) => `${c.state}:${c.text}`).join(",")}`);

    if (!(await pickRail(page, "group", "core"))) { throw new Error("左栏里找不到群聊 core"); }
    await waitMessages(page, "#grp-thread", expectedMessages);
    const groupThread = await threadState(page, "#grp-thread");
    const sameGroup = JSON.stringify(chipSignature(groupThread)) === JSON.stringify(chipSignature(botThread));
    check("U08-S05 #cross-surface（群聊）：同一批正文在群聊里渲染出**同样**的分段与 chip 状态",
      sameGroup,
      { bot: chipSignature(botThread).length, group: chipSignature(groupThread).length });
    await snap("04-group-thread", shots);

    if (!(await pickRail(page, "repo", "u08-repo"))) { throw new Error("左栏里找不到仓库 u08-repo"); }
    await waitMessages(page, "#rp-thread", expectedMessages);
    const repoThread = await threadState(page, "#rp-thread");
    const sameRepo = JSON.stringify(chipSignature(repoThread)) === JSON.stringify(chipSignature(botThread));
    check("U08-S05 #cross-surface（仓库 Bots）：仓库 Bots 线程与 Bot 线程逐条一致（同一个渲染器）",
      sameRepo, { bot: chipSignature(botThread).length, repo: chipSignature(repoThread).length });

    // =====================================================================
    // 3. 不可信表面：README 里的 marker 是未知标签（U08 D10 / 信任边界）
    // =====================================================================
    await page.evaluate(() => {
      const tab = Array.from(document.querySelectorAll("#repo-tabs .repo-tab"))
        .find((t) => t.dataset.tab === "code");
      if (tab) tab.click();
    });
    await page.waitForFunction(
      () => (document.getElementById("code-readme-body") || {}).textContent?.includes("Escaped"),
      { timeout: 25000 });
    const readme = await page.evaluate(() => {
      const body = document.getElementById("code-readme-body");
      return {
        text: body ? body.textContent : "",
        chips: body ? body.querySelectorAll(".rkb-mchip").length : -1,
      };
    });
    check("U08 D10 #readme（不可信）：README 里的伪造 marker 像未知标签一样消失：没有 chip、没有字样",
      readme.chips === 0 && !readme.text.includes("postel-")
        && readme.text.includes("Escaped marker here: Hidden"),
      readme);
    await snap("05-untrusted-readme", shots);

    // =====================================================================
    // 4. 墓碑页（U08-S06）：点作者行打开只读页
    // =====================================================================
    await pickRail(page, "bot", "builder");
    await waitMessages(page, "#bot-thread", expectedMessages);
    const clicked = await page.evaluate(() => {
      const who = document.querySelector('#bot-thread .rkb-bname[data-state="deleted"]');
      if (!who) return false;
      who.click();
      return true;
    });
    await sleep(600);
    const tombstonePage = await page.evaluate(() => {
      const banner = document.getElementById("rkc-tombstone");
      const input = document.getElementById("rkc-input");
      const send = document.getElementById("rkc-send");
      return {
        clicked: true,
        view: document.getElementById("main-pane").dataset.view,
        bannerHidden: banner ? banner.hidden : null,
        bannerText: banner ? banner.textContent : "",
        inputDisabled: input ? input.disabled : null,
        inputTitle: input ? input.title : "",
        inputPlaceholder: input ? input.placeholder : "",
        sendDisabled: send ? send.disabled : null,
        status: document.getElementById("rkc-status").dataset.state,
        statusText: document.getElementById("rkc-status").textContent,
        name: document.getElementById("rkc-name").textContent,
        messages: document.querySelectorAll("#bot-thread .rkb-msg").length,
      };
    });
    check("U08-S06 #tombstone-page：删掉的 Bot 打开成只读页：横幅 + 输入/发送禁用且带原因 + 历史仍可读",
      clicked && tombstonePage.view === "bot" && tombstonePage.bannerHidden === false
        && tombstonePage.bannerText.includes("已删除")
        && tombstonePage.inputDisabled === true && tombstonePage.sendDisabled === true
        && tombstonePage.inputTitle.includes("已删除")
        && tombstonePage.status === "stopped" && tombstonePage.statusText === "已删除"
        && tombstonePage.name === "retired" && tombstonePage.messages === Number(state.retiredMessages),
      tombstonePage);
    await snap("06-tombstone-page", shots);

    // =====================================================================
    // 5. 排除（U08-S07）：名册与提及候选里都没有删掉的 Bot
    // =====================================================================
    const excluded = await page.evaluate((retired) => {
      const rows = Array.from(document.querySelectorAll("#rail-bots-list .cbot"));
      const railNames = rows.map((r) => ((r.querySelector(".nm") || {}).textContent || "").trim());
      const railIds = rows.map((r) => r.dataset.railBotId || "");
      return { railNames, hasRetired: railNames.includes("retired") || railIds.includes(retired) };
    }, retiredId);
    // 提及候选：回到 builder 的会话，敲一个 `@` 看候选
    await pickRail(page, "bot", "builder");
    await waitMessages(page, "#bot-thread", expectedMessages);
    await page.evaluate(() => {
      const input = document.getElementById("rkc-input");
      input.focus();
      input.value = "@";
      input.setSelectionRange(1, 1);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(300);
    const picker = await page.evaluate(() => {
      const pick = document.getElementById("rkc-pick");
      const items = Array.from(document.querySelectorAll("#rkc-pick .rkb-pick-item"))
        .map((i) => (i.querySelector(".nm") || {}).textContent || i.textContent);
      const empty = (pick?.querySelector(".rkb-pick-empty") || {}).textContent || "";
      return { hidden: pick ? pick.hidden : null, items, empty,
        inputDisabled: document.getElementById("rkc-input").disabled,
        tombstone: document.getElementById("rkc-tombstone").hidden };
    });
    await page.evaluate(() => {
      const input = document.getElementById("rkc-input");
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    check("U08-S07 #excluded：删掉的 Bot 不在名册、也不在提及候选里（历史里仍然读得到）",
      excluded.hasRetired === false && picker.hidden === false
        && picker.items.length >= 2 && picker.items.includes("builder")
        && picker.items.includes("reviewer") && !picker.items.includes("retired")
        && picker.tombstone === true && picker.inputDisabled === false,
      { rail: excluded.railNames, picker: picker.items, empty: picker.empty,
        inputDisabled: picker.inputDisabled, tombstoneHidden: picker.tombstone });

    // =====================================================================
    // 6. 流式守卫（U08 D9）：完整的 + 写到一半的 marker 都不显示
    // =====================================================================
    const stream = await page.evaluate(() => {
      const view = window.__u08StreamView;
      if (typeof view !== "function") return { hook: false };
      return {
        hook: true,
        complete: view("好，我看一下。<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3>然后继续"),
        partialTag: view("好，我看一下。<postel-m-01J8Z"),
        partialPrefix: view("好，我看一下。<postel-"),
        plain: view("普通文字，没有 marker"),
        closing: view("</postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>尾"),
      };
    });
    check("U08 D9 #stream：流式守卫只隐藏 marker（完整 + 写到一半），普通文字原样",
      stream.hook === true
        && stream.complete === "好，我看一下。然后继续"
        && stream.partialTag === "好，我看一下。"
        && stream.partialPrefix === "好，我看一下。"
        && stream.plain === "普通文字，没有 marker"
        && stream.closing === "尾",
      stream);

    // =====================================================================
    // 7. 不重用 id（U08-S08）：墓碑名字仍占位，旧 marker 仍指向旧身份
    // =====================================================================
    check("U08-S08 #no-reuse：同名重建被拒（墓碑名字仍占位），旧 marker 仍解析到墓碑身份",
      state.noReuse === "refused" && deletedChip.text === "@retired"
        && excluded.hasRetired === false,
      { seed: state.noReuse, chip: deletedChip.text });

    // =====================================================================
    // 8. 删除后刷新（B17）：chip 从 active 翻成 deleted
    // =====================================================================
    const beforeDelete = await threadState(page, "#bot-thread");
    const reviewerActive = beforeDelete.chips.find((c) => c.botId === reviewerId);
    const probeLine = await tombstone(stateHome, reviewerId);
    process.stdout.write(`探针：${probeLine}\n`);
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await pickRail(page, "bot", "builder");
    await waitMessages(page, "#bot-thread", expectedMessages);
    const afterDelete = await threadState(page, "#bot-thread");
    const reviewerAfter = afterDelete.chips.find((c) => c.botId === reviewerId);
    check("U08 B17 #reload：Bot 删除后刷新，它的 chip 从 active 翻成 deleted（身份按页解析，不缓存）",
      Boolean(reviewerActive) && reviewerActive.state === "active"
        && Boolean(reviewerAfter) && reviewerAfter.state === "deleted"
        && reviewerAfter.color === muted,
      { before: reviewerActive && reviewerActive.state, after: reviewerAfter && reviewerAfter.state });
    await snap("07-after-delete-reload", shots);

    // =====================================================================
    // 9. 全程没有 JS 运行时错误（U08-S05 的 crash-freedom）
    // =====================================================================
    check("U08-S05 #mixed（no-crash）：全程无 JS 运行时错误", consoleErrors.length === 0,
      consoleErrors.slice(0, 4));

    // 截图归档
    for (const name of await readdir(shots)) {
      if (name.endsWith(".png")) {
        await copyFile(join(shots, name), join(SHOTS, name));
      }
    }
    process.stdout.write(`截图归档：${SHOTS}\n`);
  } finally {
    if (browser) await browser.close().catch(() => {});
    await stopProcess(kernel?.proc);
  }

  process.stdout.write(`\n${failures === 0 ? "✅" : "❌"} U08 验收：合计 ${checks} 项检查，失败 ${failures} 项\n`);
  return failures === 0 ? 0 : 1;
}

process.exitCode = await main();