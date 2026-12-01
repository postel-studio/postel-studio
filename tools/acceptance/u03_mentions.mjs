#!/usr/bin/env node
/*
 * U03 验收：真 Chrome + 真内核 + 真 WS，跑「提及 → marker、排队规则、重试」。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。这个脚本补的是那一层：
 * 起真内核（`postel-studio serve`，**不注入 run factory**，生产接线由 U02 补上）、起一个
 * **真 HTTP + SSE** 的本地假 provider（复用 `u02_provider_stub.py`，内核用自己的
 * `openai_chat` 适配器连它），开真 Chrome、真的敲 `@`、点真 chip、按真停止/重试。
 *
 * 三条关键证据（不是「看起来对」）：
 *   1. **字节**：页面产出的正文（`window.__u03LastSend.body`）与**写死的期望字节**逐字符相等；
 *   2. **round-trip**：同一串字节从 `state.db` 读回来（`u03_probe.py`）再由 `markers.parse`
 *      还原出同一个提及——页面 → 帧 → 库 → 解析器，中间没有 mock；
 *   3. **不许 @**：该正文里一个 `@` 都没有（`@` 只是 chip 的显示）。
 *
 * **不进项目依赖**（与 s3…s18 / u01a / u01b / u02 同一裁决）：只需要本机已装的
 * puppeteer-core 与 Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u03_mentions.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { copyFile, mkdir, mkdtemp, readdir } from "node:fs/promises";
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
const SHOTS = shotsDir("u03");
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
// 内核 + 本地的「真 provider」：真子进程 + 独立 POSTEL_HOME（绝不碰真实 ~/.postel）
// ---------------------------------------------------------------------------

async function startProviderStub(work) {
  // `--slow-delay 0.25`：慢分支是 390 字符 / 每 6 字符一块 = 65 块，0.25s 一块 ≈ 16s 上限。
  // 默认 0.02s 只给 1.3s，而 CI 上一个「等 running → 填第二条 → Enter → 点停止」的
  // CDP 往返链就超过 1.3s，回合先结束、排队被自动发出去 —— 那正是 `{"status":"idle",
  // "queue":[],"sent":true}` 这条假红的来源。停止场景会提前打断它，所以总时长不变。
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0",
    "--chunk-delay", "0.06", "--slow-delay", "0.25"], {
    cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const match = output.match(/^(\d{4,5})\s*$/m);
    if (match) return { proc, port: Number(match[1]) };
    if (proc.exitCode !== null) throw new Error(`provider stub 启动失败：\n${output}`);
    await sleep(50);
  }
  proc.kill("SIGKILL");
  throw new Error(`provider stub 20s 内没打印端口：\n${output}`);
}

async function startKernel(stateHome, providerPort) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      POSTEL_HOME: stateHome,
      HOME: stateHome,
      // 真实内核 + 本地真 HTTP provider：凭据是占位值，base URL 指向本机 stub。
      POSTEL_API_KEY: "sk-u03-acceptance",
      POSTEL_BASE_URL: `http://127.0.0.1:${providerPort}/v1`,
      POSTEL_PROVIDER: "openai_chat",
      POSTEL_MODEL: "u02-stub",
      POSTEL_ACCEPT_PLAN: "",
    },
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

async function makeRepo(base, name) {
  const repo = join(base, name);
  await mkdir(repo, { recursive: true });
  await execFileP("git", ["init", "-q", "--initial-branch=main", repo], { timeout: 30000 });
  await execFileP("git", ["-C", repo, "-c", "user.email=a@b", "-c", "user.name=a",
    "commit", "-q", "--allow-empty", "-m", "init"], { timeout: 30000 });
  return repo;
}

async function seed(stateHome, repos) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u03_seed.py"), stateHome, ...repos],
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

async function probe(stateHome, threadId) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u03_probe.py"), stateHome, threadId],
    { cwd: REPO_ROOT, timeout: 60000 },
  );
  return JSON.parse(stdout);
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
async function snap(name, shots) {
  const path = join(shots, `${name}.png`);
  await page_screenshot(path);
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
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === name) || rows[0];
    if (!row) return false;
    row.click();
    return true;
  }, kind, name);
}

async function focusComposer(page, inputId) {
  // 用 `focus()` 而不是 `click()`：composer 上方可能有 chip 行/toast，点坐标会打到别的元素上
  // （U02 的 `typeAndSend` 也只用 focus）。焦点丢了就等于「敲了字但没进输入框」。
  await page.focus(`#${inputId}`);
  await page.evaluate((id) => document.getElementById(id).focus(), inputId);
  await sleep(40);
}

async function typeText(page, text) {
  await page.keyboard.type(text, { delay: 8 });
  await sleep(60);
}

async function clearComposer(page, inputId) {
  await page.evaluate((id) => {
    const input = document.getElementById(id);
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, inputId);
  await sleep(60);
}

async function setComposerValue(page, inputId, value) {
  await page.evaluate((id, value) => {
    const input = document.getElementById(id);
    input.focus();
    input.value = value;
    input.setSelectionRange(value.length, value.length);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, inputId, value);
  await sleep(80);
}

async function press(page, key) {
  await page.keyboard.press(key);
  await sleep(80);
}

async function waitRunIdle(page, timeout = 30000) {
  await page.waitForFunction(() => {
    const el = document.getElementById("rkc-status");
    const st = el ? el.dataset.state : "";
    return st === "idle" || st === "cancelled" || st === "failed" || st === "interrupted";
  }, { timeout });
  await sleep(150);
}

async function lastSend(page) {
  return page.evaluate(() => window.__u03LastSend || null);
}

async function threadState(page) {
  return page.evaluate(() => ({
    ids: Array.from(document.querySelectorAll("#bot-thread .rkb-msg")).map((m) => m.dataset.messageId),
    bubbles: Array.from(document.querySelectorAll("#bot-thread .rkb-msg.user .rkb-bubble"))
      .map((b) => b.textContent),
    chips: Array.from(document.querySelectorAll("#bot-thread .rkb-mchip")).map((c) => ({
      text: c.textContent, state: c.dataset.state, title: c.title,
      color: getComputedStyle(c).color, role: c.getAttribute("role"),
    })),
    queue: Array.from(document.querySelectorAll("#bot-thread .rkb-queue")).map((q) => ({
      state: q.dataset.state, pos: (q.querySelector(".pos") || {}).textContent,
      text: q.textContent,
    })),
    fails: Array.from(document.querySelectorAll("#bot-thread .rkb-fail")).map((f) => ({
      text: f.textContent, retryDisabled: (f.querySelector(".rkb-retry") || {}).disabled,
    })),
    status: document.getElementById("rkc-status").dataset.state,
    icon: document.getElementById("rkc-send").dataset.icon,
    composer: document.getElementById("rkc-input").value,
    chipsInComposer: Array.from(document.querySelectorAll("#rkc-mentions .rkb-mention"))
      .map((c) => c.textContent),
    picker: (() => {
      const pick = document.getElementById("rkc-pick");
      if (!pick || pick.hidden) return null;
      return {
        items: Array.from(pick.querySelectorAll(".rkb-pick-item"))
          .map((b) => ({ name: (b.querySelector(".nm") || {}).textContent,
            disabled: b.disabled, why: (b.querySelector(".why") || {}).textContent || "" })),
        empty: (pick.querySelector(".rkb-pick-empty") || {}).textContent || "",
        on: pick.querySelectorAll(".rkb-pick-item.on").length,
      };
    })(),
    toast: (document.querySelector(".toast") || {}).textContent || "",
  }));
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

  const work = tmpRoot("postel-u03-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  const repoDemo = await makeRepo(work, "postel-demo");
  const repoEmpty = await makeRepo(work, "LinkStudio");

  let provider = await startProviderStub(work);
  process.stdout.write(`provider stub：127.0.0.1:${provider.port}（真 HTTP + SSE）\n`);
  let kernel = await startKernel(stateHome, provider.port);
  let browser = null;
  const stopAll = async () => {
    await stopProcess(kernel?.proc);
    await stopProcess(provider?.proc);
    if (browser) await browser.close();
  };
  try {
    // 内核先起来（要它建 state.db），再走生产 store 造数据，再重启内核让页面从干净状态读。
    await stopProcess(kernel.proc);
    await sleep(400);
    const seeded = await seed(stateHome, [repoDemo, repoEmpty]);
    process.stdout.write(`种子：${seeded.line}\n`);
    const state = seeded.map;
    const bots = (state.bots || "").split(",");
    const [builderId, reviewerId, maintainerId] = bots;
    const retiredId = state.retired || "";
    const legacyId = state.legacy || "";
    const scoutId = state.scout || "";
    const reviewerUlid = reviewerId.slice(4);
    const retiredUlid = retiredId.slice(4);
    kernel = await startKernel(stateHome, provider.port);

    browser = await puppeteer.launch({
      executablePath: chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 120000,
    });
    const page = await browser.newPage();
    page_screenshot = (path) => page.screenshot({ path });
    await page.setViewport({ width: 1440, height: 900 });
    const consoleErrors = [];
    page.on("pageerror", (err) => {
      const text = String((err && err.stack) || err);
      consoleErrors.push(text);
      process.stdout.write(`PAGEERROR ${text.split("\n")[0]}\n`);
    });
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);

    // =====================================================================
    // 1. 历史里的三种提及状态 + 代码围栏（U03-S05/S06/S08/S09）
    // =====================================================================
    await pickRail(page, "bot", "builder");
    await sleep(900);
    const history = await threadState(page);
    const deletedChip = history.chips.find((c) => c.state === "deleted");
    const unresolvedChip = history.chips.find((c) => c.state === "unresolved");
    const activeChip = history.chips.find((c) => c.state === "active");
    // 墓碑的**身份**来自 marker id → 本地 Bot 行：正文里的快照名字是「老同事」，chip 显示的是
    // 这个 Bot 现在的名字（doc 14 §3「可见名字是快照，marker id 解析改名与删除」）。
    check("U03-S08 deleted-mention：中性 chip 用**墓碑行的名字**（快照名字不作数）、非可点、title 说明已删除",
      Boolean(deletedChip) && deletedChip.text === "@retired"
        && deletedChip.role === null && deletedChip.title.includes("已删除"), deletedChip);
    check("U03-S09 unresolved：未解析 marker：可见名字照抄正文、`未知 Bot` 提示、正文保留",
      Boolean(unresolvedChip) && unresolvedChip.text === "@幽灵"
        && unresolvedChip.title.includes("未知 Bot")
        && history.bubbles.some((bubble) => bubble.includes("看看这条")), unresolvedChip);
    check("U03-S06 chip-identity：应用内提及 chip = `@Name` + 身份色（reviewer 的绿色来自 Bot 行）",
      Boolean(activeChip) && activeChip.text === "@reviewer"
        && activeChip.role === "button" && activeChip.color === "rgb(62, 197, 168)", activeChip);
    const fence = await page.evaluate(() => {
      const block = document.querySelector("#bot-thread pre.rkb-code");
      if (!block) return null;
      const bubbleText = Array.from(
        document.querySelectorAll("#bot-thread .rkb-msg .rkb-bubble, #bot-thread .rkb-msg .rkb-text"))
        .map((node) => node.textContent).join("\n");
      return {
        text: block.textContent,
        chipsInside: block.querySelectorAll(".rkb-mchip").length,
        family: getComputedStyle(block).fontFamily,
        // 围栏**外面**不许有 marker 文字（里面是字面量，那是对的）
        markerOutsideCode: bubbleText.replace(block.textContent, "").includes("postel-m-"),
      };
    });
    check("U03-S05 code-span：围栏代码块里的 marker 是**字面量**；围栏外的 marker 只以 chip 形式出现",
      Boolean(fence) && fence.chipsInside === 0 && fence.text.includes("<postel-m-")
        && fence.markerOutsideCode === false, fence);
    await snap("03-mention-states", shots);

    // =====================================================================
    // 2. 候选面板：作用域 / 过滤 / 键盘 / Esc（U03-S01）
    // =====================================================================
    await focusComposer(page, "rkc-input");
    await setComposerValue(page, "rkc-input", "请 ");
    await typeText(page, "@");
    const opened = await threadState(page);
    const names = (opened.picker ? opened.picker.items : []).map((item) => item.name);
    check("U03-S01 autocomplete：输入 `@` 打开候选面板：列的是这个会话作用域里的 Bot（builder + 同组）",
      Boolean(opened.picker) && names.includes("builder") && names.includes("reviewer")
        && !names.includes("maintainer"), names.slice(0, 6));
    await snap("01-mention-picker", shots);
    await typeText(page, "rev");
    const filtered = await threadState(page);
    check("U03-S01 autocomplete（过滤）：继续输入即过滤（`@rev` → 只剩 reviewer）",
      Boolean(filtered.picker) && filtered.picker.items.length === 1
        && filtered.picker.items[0].name === "reviewer", filtered.picker);
    await press(page, "Escape");
    const dismissed = await threadState(page);
    check("U03-S01 keyboard（Esc）：只关面板、不插入（输入的文字原样留着）",
      dismissed.picker === null && dismissed.composer === "请 @rev"
        && dismissed.chipsInComposer.length === 0, { picker: dismissed.picker, composer: dismissed.composer });
    await clearComposer(page, "rkc-input");
    await setComposerValue(page, "rkc-input", "请 ");
    await typeText(page, "@rev");
    await press(page, "Enter");
    const inserted = await threadState(page);
    check("U03-S01 keyboard（Enter）：↑/↓ + Enter 插入：chip 出现，而 `@rev` 这段从输入框里**消失**了",
      inserted.chipsInComposer.length === 1 && inserted.composer === "请 "
        && !inserted.composer.includes("@"), { composer: inserted.composer, chips: inserted.chipsInComposer });

    // =====================================================================
    // 3. 输入条里的 chip（U03-S02）：头像 + 名字 + ×，整 token 编辑
    // =====================================================================
    const chipShape = await page.evaluate(() => {
      const chip = document.querySelector("#rkc-mentions .rkb-mention");
      if (!chip) return null;
      const cs = getComputedStyle(chip);
      return {
        avatar: Boolean(chip.querySelector(".rkb-av")),
        name: (chip.querySelector(".nm") || {}).textContent,
        close: Boolean(chip.querySelector(".x")),
        closeLabel: (chip.querySelector(".x") || {}).getAttribute("aria-label"),
        height: cs.height, radius: cs.borderRadius,
        avatarColor: getComputedStyle(chip.querySelector(".rkb-av")).getPropertyValue("--av"),
      };
    });
    check("U03-S02 chip：输入条 chip：头像 + 可见名字 + `×`（26px、999 圆角、身份色头像）",
      Boolean(chipShape) && chipShape.avatar && chipShape.name === "reviewer"
        && chipShape.close && chipShape.closeLabel === "移除 @reviewer"
        && chipShape.height === "26px" && chipShape.radius === "999px", chipShape);
    await page.evaluate(() => document.querySelector("#rkc-mentions .rkb-mention .x").click());
    await sleep(120);
    const removedByX = await threadState(page);
    check("U03-S02 chip（×）：点 `×` 移除整个 chip（输入框里的文字不受影响）",
      removedByX.chipsInComposer.length === 0 && removedByX.composer === "请 ", removedByX.chipsInComposer);
    // 重新加一个，然后用 Backspace（空输入框）整 chip 删除
    await setComposerValue(page, "rkc-input", "");
    await typeText(page, "@rev");
    await press(page, "Enter");
    await press(page, "Backspace");
    const removedByBackspace = await threadState(page);
    check("U03-S02 chip（Backspace）：空输入框里 Backspace 删掉最后一个 chip（chip 是一个整 token）",
      removedByBackspace.chipsInComposer.length === 0, removedByBackspace.chipsInComposer);
    await snap("02-composer-chip", shots);

    // =====================================================================
    // 4. 10 个上限（U03-S01/D5、边界 B2）
    // =====================================================================
    await clearComposer(page, "rkc-input");
    for (let index = 1; index <= 10; index += 1) {
      await focusComposer(page, "rkc-input");
      await typeText(page, `@cap${String(index).padStart(2, "0")}`);
      await press(page, "Enter");
    }
    const ten = await threadState(page);
    const beforeCapToast = ten.chipsInComposer.length;
    await focusComposer(page, "rkc-input");
    await typeText(page, "@cap11");
    await press(page, "Enter");
    const capped = await threadState(page);
    check("U03-S01 cap：10 个提及：第 11 个被**如实拒绝**（不截断、不静默丢，草稿保留 10 个）",
      beforeCapToast === 10 && capped.chipsInComposer.length === 10
        && capped.toast.includes("最多提及 10 个"), { before: beforeCapToast, after: capped.chipsInComposer.length, toast: capped.toast });
    await snap("04-mention-cap", shots);
    await clearComposer(page, "rkc-input");
    // 逐个点「第一个 ×」：`querySelectorAll` 是静态表，行会重建，按老表点会点到已分离的按钮
    await page.evaluate(() => {
      for (let guard = 0; guard < 30; guard += 1) {
        const button = document.querySelector("#rkc-mentions .rkb-mention .x");
        if (!button) break;
        button.click();
      }
    });
    await sleep(150);
    const clearedCapChips = await threadState(page);
    check("U03-S01 cap（清空）：清空草稿：10 个 chip 都能移除（`×` 不是装饰）",
      clearedCapChips.chipsInComposer.length === 0, clearedCapChips.chipsInComposer);

    // =====================================================================
    // 5. 字节 round-trip：页面 → 帧 → state.db → markers.parse（任务书要求 2）
    // =====================================================================
    await focusComposer(page, "rkc-input");
    await setComposerValue(page, "rkc-input", "");
    await typeText(page, "请 ");
    await typeText(page, "@rev");
    await press(page, "Enter");
    await typeText(page, " 看一下这个提交。");
    const expectedBody = `请 reviewer<postel-m-${reviewerUlid}> 看一下这个提交。`;
    const draftBeforeSend = await threadState(page);
    await press(page, "Enter");
    await sleep(200);
    const sent = await lastSend(page);
    check("U03-S03 serialize：页面产出的字节 = 可见名字 + `<postel-m-ULID>`，且**没有 `@`**",
      Boolean(sent) && sent.body === expectedBody && !sent.body.includes("@")
        && sent.mentions.length === 1 && sent.mentions[0] === reviewerId,
      { got: sent && sent.body, expected: expectedBody });
    const afterSend = await threadState(page);
    check("U03-S03 serialize（草稿）：发送时草稿里正好一个 chip；发送后输入框与 chip 行都清空",
      draftBeforeSend.chipsInComposer.length === 1 && sent !== null
        && afterSend.composer === "" && afterSend.chipsInComposer.length === 0,
      { before: draftBeforeSend.chipsInComposer, after: afterSend.chipsInComposer });
    await waitRunIdle(page);
    const threadId = state.botThread;
    const readBack = await probe(stateHome, threadId);
    const lastUser = readBack.lastUser;
    check("U03-S03 roundtrip：`thread.send` 落库的正文与页面字节**逐字符相等**",
      Boolean(lastUser) && lastUser.body === (sent && sent.body), {
        page: sent && sent.body, db: lastUser && lastUser.body,
      });
    check("U03-S03 roundtrip（parse）：`markers.parse` 从落库字节还原出同一个提及（id / 名字 / 位置）",
      Boolean(readBack.parsed) && readBack.parsed.mentions.length === 1
        && readBack.parsed.mentions[0].botId === reviewerUlid
        && readBack.parsed.mentions[0].visibleName === "reviewer"
        && readBack.parsed.visibleText === "请 reviewer 看一下这个提交。", readBack.parsed);
    check("U03-S03 roundtrip（content）：`content_json` 里带的是 Bot id 列表（07 §4.14.1）",
      Boolean(lastUser) && JSON.stringify(lastUser.content) === JSON.stringify({ mentions: [reviewerId] }),
      lastUser && lastUser.content);
    const landedBubble = await page.evaluate(() => {
      const messages = Array.from(document.querySelectorAll("#bot-thread .rkb-msg.user"));
      const last = messages[messages.length - 1];
      if (!last) return null;
      return {
        text: (last.querySelector(".rkb-bubble") || {}).textContent,
        chips: Array.from(last.querySelectorAll(".rkb-mchip")).map((c) => c.textContent),
        markerVisible: ((last.querySelector(".rkb-bubble") || {}).textContent || "").includes("postel-m-"),
      };
    });
    check("U03-S03 roundtrip（render）：落库的正文在页面上显示成 `@reviewer` chip，marker 一个字都不显示",
      Boolean(landedBubble) && landedBubble.text === "请 @reviewer 看一下这个提交。"
        && landedBubble.chips.length === 1 && landedBubble.markerVisible === false, landedBubble);
    await snap("05-roundtrip", shots);

    // =====================================================================
    // 6. 排队规则（U03-S11、边界 B6；doc 16 §11 M1 默认：排队而不是丢）
    // =====================================================================
    await clearComposer(page, "rkc-input");
    await focusComposer(page, "rkc-input");
    await setComposerValue(page, "rkc-input", "慢一点说，注意按停止");
    await page.focus("#rkc-input");
    await press(page, "Enter");
    await sleep(400);
    const startedSlow = await threadState(page);
    if (startedSlow.status !== "running") {
      process.stdout.write(`DIAG 慢回合没起来：${JSON.stringify(startedSlow)}\n`);
    }
    await page.waitForFunction(
      () => document.getElementById("rkc-status").dataset.state === "running", { timeout: 20000 });
    const slowSend = await lastSend(page);
    await setComposerValue(page, "rkc-input", "排队第一条");
    await page.focus("#rkc-input");
    await press(page, "Enter");
    const queued = await threadState(page);
    check("U03-S11 queue：回合进行中发送 = 排队：可见 chip 带位置，且没有立刻发帧",
      queued.queue.length === 1 && queued.queue[0].text.includes("第 1 位")
        && queued.queue[0].text.includes("排队第一条")
        && (await lastSend(page)).body === slowSend.body, queued.queue);
    await setComposerValue(page, "rkc-input", "排队第二条");
    await page.focus("#rkc-input");
    await press(page, "Enter");
    const queued2 = await threadState(page);
    check("U03-S11 queue（FIFO）：第二条排队：位置 1、2（FIFO，先来先发）",
      queued2.queue.length === 2 && queued2.queue[1].text.includes("第 2 位"),
      queued2.queue.map((item) => item.text));
    await snap("06-queue", shots);
    await waitRunIdle(page, 40000);
    await page.waitForFunction(
      () => !document.querySelector("#bot-thread .rkb-queue"), { timeout: 40000 }).catch(() => {});
    await sleep(400);
    const dispatched = await threadState(page);
    check("U03-S11 queue（dispatch）：回合结束后按顺序自动发出排队消息（chip 消失、气泡出现）",
      dispatched.queue.length === 0
        && dispatched.bubbles.includes("排队第一条") && dispatched.bubbles.includes("排队第二条"),
      { queue: dispatched.queue.length, bubbles: dispatched.bubbles.slice(-3) });

    // =====================================================================
    // 7. 停止 + 排队保留（U03-S10、边界 B7）
    // =====================================================================
    await waitRunIdle(page, 40000);
    await focusComposer(page, "rkc-input");
    await setComposerValue(page, "rkc-input", "慢一点说，这次要按停止");
    await page.focus("#rkc-input");
    await press(page, "Enter");
    await page.waitForFunction(
      () => document.getElementById("rkc-status").dataset.state === "running", { timeout: 20000 });
    await setComposerValue(page, "rkc-input", "保留这一条");
    await page.focus("#rkc-input");
    await press(page, "Enter");
    // 前提必须成立才按下停止：回合还在跑，否则"停止"什么都没停，排队会被自动发出去。
    // 这里显式等待并给出**可诊断**的失败，而不是让下一条断言拿到 idle 然后归因给产品。
    const stillRunning = await page
      .waitForFunction(
        () => document.getElementById("rkc-status").dataset.state === "running",
        { timeout: 5000 })
      .then(() => true, () => false);
    if (!stillRunning) {
      throw new Error(
        "U03-S10 前提没成立：排队之后回合已经结束（provider stub 太快，或停止场景需要一个仍在进行的回合）。"
        + " 这不是产品缺陷——把 --slow-delay 调大，或检查上面的 running 等待。");
    }
    // 输入框为空时那颗圆钮就是停止
    await page.evaluate(() => document.getElementById("rkc-send").click());
    await page.waitForFunction(() => {
      const st = document.getElementById("rkc-status").dataset.state;
      return st === "cancelled" || st === "failed" || st === "idle";
    }, { timeout: 30000 });
    await sleep(300);
    const stopped = await threadState(page);
    const heldBack = await probe(stateHome, threadId);
    check("U03-S10 interrupt：停止把回合收成 `cancelled`，排队消息**保留**而不是丢/发",
      stopped.status === "cancelled" && stopped.queue.length === 1
        && stopped.queue[0].state === "held"
        && stopped.queue[0].text.includes("已保留")
        && !heldBack.messages.some((message) => message.body === "保留这一条"),
      { status: stopped.status, queue: stopped.queue, sent: heldBack.messages.some((m) => m.body === "保留这一条") });
    await snap("07-stop-held", shots);
    // 空输入条点发送 = 继续发（第 8 条 CHECK 的另一半：保留的消息能发出去）
    await page.evaluate(() => document.getElementById("rkc-send").click());
    await sleep(400);
    const resumed = await probe(stateHome, threadId);
    check("U03-S11 queue（resume）：保留的排队消息点发送就发出去（一条都不会静默消失）",
      resumed.messages.some((message) => message.body === "保留这一条"),
      { bodies: resumed.messages.slice(-2).map((message) => message.body) });
    await waitRunIdle(page, 40000);

    // =====================================================================
    // 8. 重试（U03-S12、边界 B8）：新 run、失败行不动、消息不重复
    // =====================================================================
    await focusComposer(page, "rkc-input");
    await setComposerValue(page, "rkc-input", "错一次看看");
    await page.focus("#rkc-input");
    await press(page, "Enter");
    await page.waitForFunction(
      () => document.getElementById("rkc-status").dataset.state === "failed", { timeout: 30000 });
    await sleep(300);
    const failed = await threadState(page);
    const failedProbe = await probe(stateHome, threadId);
    // 只比**用户消息**：失败/重试的回合会在 DOM 里留下一条流式半成品（U02 D2 的诚实读数），
    // 那不是消息重复；重复指的是用户消息被复制。
    const userIdsBefore = await page.evaluate(() => Array.from(
      document.querySelectorAll("#bot-thread .rkb-msg.user")).map((m) => m.dataset.messageId));
    const userCountBefore = failedProbe.messages.filter((message) => message.role === "user").length;
    check("U03-S12 retry：失败回合带重试控件 + 失败提示 + **重试控件**",
      failed.status === "failed" && failed.fails.length === 1
        && failed.fails[0].text.includes("运行失败") && failed.fails[0].retryDisabled === false,
      failed.fails);
    await page.evaluate(() => document.querySelector("#bot-thread .rkb-retry").click());
    await sleep(150);
    const afterClick = await threadState(page);
    check("U03-S12 retry（禁用）：点重试立刻禁用控件（不能连点出第二个 run），失败行原地保留",
      afterClick.fails.length === 1 && afterClick.fails[0].retryDisabled === true,
      afterClick.fails);
    await page.waitForFunction((count) => {
      return document.querySelectorAll("#bot-thread .rkb-fail").length > count;
    }, { timeout: 40000 }, 1);
    await sleep(300);
    const retried = await threadState(page);
    const retriedProbe = await probe(stateHome, threadId);
    check("U03-S12 retry（新行）：重试产生新的回合行（第二条失败提示），失败那一行没有被重写",
      retried.fails.length === 2 && retried.fails[0].text.includes("运行失败"), retried.fails.length);
    const userIdsAfter = await page.evaluate(() => Array.from(
      document.querySelectorAll("#bot-thread .rkb-msg.user")).map((m) => m.dataset.messageId));
    check("U03-S12 retry（不重复）：重试不复制用户消息：用户消息 id 列表与库里条数一条都没变",
      JSON.stringify(userIdsAfter) === JSON.stringify(userIdsBefore)
        && retriedProbe.messages.filter((message) => message.role === "user").length
          === userCountBefore,
      { before: userIdsBefore.length, after: userIdsAfter.length, userBefore: userCountBefore });
    await snap("08-retry", shots);

    // =====================================================================
    // 9. 作用域边界（B1/B9/B10）：空作用域、group 不含外部 Bot、历史 id 禁用
    // =====================================================================
    await pickRail(page, "repo", "LinkStudio");
    await sleep(900);
    await focusComposer(page, "rp-input");
    await setComposerValue(page, "rp-input", "");
    await typeText(page, "@");
    const emptyScope = await page.evaluate(() => {
      const pick = document.getElementById("rp-pick");
      if (!pick || pick.hidden) return null;
      return {
        empty: (pick.querySelector(".rkb-pick-empty") || {}).textContent || "",
        items: pick.querySelectorAll(".rkb-pick-item").length,
      };
    });
    check("U03-S01 scope-empty/B1：作用域里没有 Bot：面板如实说「没有匹配的 Bot」，不编造候选",
      Boolean(emptyScope) && emptyScope.items === 0 && emptyScope.empty.includes("没有匹配的 Bot"),
      emptyScope);
    await snap("09-scope-empty", shots);

    await pickRail(page, "repo", "postel-demo");
    await sleep(900);
    await focusComposer(page, "rp-input");
    await setComposerValue(page, "rp-input", "");
    await typeText(page, "@");
    const repoScope = await page.evaluate(() => {
      const pick = document.getElementById("rp-pick");
      if (!pick || pick.hidden) return null;
      return Array.from(pick.querySelectorAll(".rkb-pick-item")).map((b) => ({
        name: (b.querySelector(".nm") || {}).textContent,
        disabled: b.disabled,
        why: (b.querySelector(".why") || {}).textContent || "",
      }));
    });
    const legacyRow = (repoScope || []).find((row) => row.name === "legacy-bot");
    check("U03-S01 legacy-bot/B10：历史 id 的 Bot：列出但**禁用**并写明原因（marker 只能编码 ULID）",
      Boolean(legacyRow) && legacyRow.disabled === true
        && legacyRow.why.includes("marker 无法编码"), repoScope);
    await snap("10-legacy-disabled", shots);

    await pickRail(page, "group", "postel 维护组");
    await sleep(900);
    await focusComposer(page, "grp-input");
    await setComposerValue(page, "grp-input", "");
    await typeText(page, "@");
    const groupScope = await page.evaluate(() => {
      const pick = document.getElementById("grp-pick");
      if (!pick || pick.hidden) return null;
      return Array.from(pick.querySelectorAll(".rkb-pick-item"))
        .map((b) => (b.querySelector(".nm") || {}).textContent);
    });
    check("U03-S01 cross-scope/B9：群聊作用域：只有成员（builder/reviewer），没有别的 Bot",
      Array.isArray(groupScope) && groupScope.includes("builder") && groupScope.includes("reviewer")
        && !groupScope.includes("maintainer") && !groupScope.includes("scratch"), groupScope);
    await snap("11-group-scope", shots);
    await press(page, "Escape");

    check("U03 全程无 JS 运行时错误", consoleErrors.length === 0, consoleErrors.slice(0, 5));

    const files = await readdir(shots);
    for (const file of files) {
      if (file.endsWith(".png")) await copyFile(join(shots, file), join(SHOTS, file));
    }
    process.stdout.write(`\n截图归档：${SHOTS}\n`);
  } finally {
    await stopAll();
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ U03 提及验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U03 提及验收全部通过（${checks} 条 CHECK）\n`);
}

main().catch((error) => {
  process.stdout.write(`\n💥 验收脚本自身出错：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});