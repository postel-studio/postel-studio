#!/usr/bin/env node
/*
 * U12 验收：真 Chrome + 真内核 + 真 WS + 真本地 provider，跑「模型选择」这一面。
 *
 * **口径（用户改过一次主意，见规格 §0.1）**：模型选择只住在 Bot 右边的详情面板里。
 * 输入条旁边**一个模型控件都没有**——本脚本专门断言这一点（`composer-has-no-model-control`），
 * 而不是只"没测到"它。
 *
 * 覆盖（规格 docs/design/issues/U12-model-picker.md §2–§5）：
 *   1. 输入条没有任何模型控件（没有触发器、没有标签、没有锚在那里的弹层）；
 *   2. Bot 右栏设置页：`模型 <current> ›` / `推理等级 <current> ›` 两行，打开同一个 popover；
 *   3. popover：搜索框 + 按 provider 分组 + 当前行高亮（`默认`）；
 *   4. 搜索按显示名与 id 过滤（大小写不敏感）；
 *   5. 选择写 `settings.set {defaultProvider, defaultModel}`，面板行同步、刷新后仍在；
 *   6. 档位菜单只列模型登记的档位，写 `settings.defaultReasoning`，**下一跑真的**带
 *      `reasoning_effort`（由本地 stub 捕获请求体证明）；
 *   7. 降级：`keyState:"missing"` / `"unreadable"` 的模型照列但不可选并写明原因；
 *   8. 空态：没有提供商时面板那一行说「还没有模型提供商」并给一条进 设置 → 模型 的路；
 *   9. 键盘：打开即焦点在搜索框、↑/↓、End/Home、Enter、Esc 回那一行；
 *  10. ARIA：combobox + listbox + group + option + aria-activedescendant；
 *  11. 没有「团队协作」这一类入口（用户明确说不要）。
 *
 * **不进项目依赖**（与 s3…s18 / u01a / u01b / u02 / u03 同一裁决）：只需要本机已装的
 * puppeteer-core 与 Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u12_model_picker.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { mkdir } from "node:fs/promises";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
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
const SHOTS = shotsDir("u12");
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
// 内核 + 本地「真 provider」：真子进程 + 独立 POSTEL_HOME（绝不碰真实 ~/.postel）
// ---------------------------------------------------------------------------

async function startProviderStub() {
  const proc = spawn(PYTHON, [join(HERE, "u12_provider_stub.py"), "--port", "0"], {
    cwd: REPO_ROOT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const match = output.match(/^(\d{4,5})\s*$/m);
    if (match) {
      return { proc, port: Number(match[1]), baseUrl: `http://127.0.0.1:${match[1]}/v1` };
    }
    if (proc.exitCode !== null) throw new Error(`provider stub 启动失败：\n${output}`);
    await sleep(50);
  }
  proc.kill("SIGKILL");
  throw new Error(`provider stub 20s 内没打印端口：\n${output}`);
}

function kernelEnv(stateHome) {
  return {
    ...process.env,
    POSTEL_HOME: stateHome,
    HOME: stateHome,
    // 真的 vault（文件密钥，不用 OS keyring）：种子与内核必须用同一把机器绑定的密钥。
    POSTEL_VAULT_KEYRING: "0",
    // **不给**环境凭据：这一跑的 provider/model 只能来自 settings（D08 D5 的 level 2）。
    POSTEL_API_KEY: "",
    POSTEL_PROVIDER: "",
    POSTEL_MODEL: "",
    POSTEL_BASE_URL: "",
    POSTEL_ACCEPT_PLAN: "",
  };
}

async function startKernel(stateHome) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: kernelEnv(stateHome),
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

async function runPython(stateHome, script, args) {
  const { stdout } = await execFileP(PYTHON, [join(HERE, script), stateHome, ...args], {
    cwd: REPO_ROOT,
    env: kernelEnv(stateHome),
    timeout: 120000,
  });
  return stdout.trim();
}

async function seed(stateHome, baseUrl) {
  const line = await runPython(stateHome, "u12_seed.py", [baseUrl]);
  const map = {};
  for (const token of line.split(/\s+/)) {
    const at = token.indexOf("=");
    if (at > 0) map[token.slice(0, at)] = token.slice(at + 1);
  }
  return { line, map };
}

async function probeSettings(stateHome) {
  const raw = await runPython(stateHome, "u12_probe.py", ["settings"]);
  return JSON.parse(raw || "{}");
}

async function lastRequest(port) {
  const response = await fetch(`http://127.0.0.1:${port}/__last`);
  return response.json();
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
async function snap(name) {
  const path = join(SHOTS, `${name}.png`);
  // popIn 是 160ms：截图要等它落地，否则拍到的是半透明的一帧（验收自己踩到过）。
  await sleep(260);
  await page_screenshot(path);
  return path;
}

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 25000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-bots")?.dataset.state),
    { timeout: 25000 });
  await sleep(250);
}

async function openBot(page, name) {
  const picked = await page.evaluate((name) => {
    const rows = Array.from(document.querySelectorAll("#rail-bots-list .cbot"));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === name) || rows[0];
    if (!row) return false;
    row.click();
    return true;
  }, name);
  if (!picked) throw new Error(`左栏里没有 Bot 行（找的是 ${name}）`);
  await page.waitForFunction(
    () => document.getElementById("main-pane")?.dataset.view === "bot", { timeout: 20000 });
  await sleep(250);
}

async function openPanelTab(page, which) {
  await page.evaluate((which) => {
    const tab = Array.from(document.querySelectorAll("#bot-tabs .rkb-tab"))
      .find((item) => item.dataset.rtab === which);
    if (tab) tab.click();
  }, which);
  await page.waitForFunction(
    (which) => {
      const pane = document.querySelector(`#bot-panel .rkb-pane.on`);
      return pane && pane.dataset.rpane === which;
    },
    { timeout: 10000 }, which);
  await sleep(250);
}

async function panelState(page) {
  return page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll(".rkb-rowbtn[data-mp-row]"));
    const add = document.querySelector(".mp-panel-add");
    return {
      rows: rows.map((row) => ({
        kind: row.dataset.mpRow,
        key: (row.querySelector(".k") || {}).textContent,
        value: (row.querySelector(".v") || {}).textContent,
        chev: (row.querySelector(".chev") || {}).textContent,
        team: /团队协作|智能体团队/.test(row.textContent || ""),
      })),
      addVisible: Boolean(add && !add.hidden),
      addText: add ? add.textContent : "",
      note: (document.querySelector(".mp-panel-note") || {}).textContent || "",
      focused: document.activeElement ? document.activeElement.dataset.mpRow || "" : "",
    };
  });
}

async function openPickerFromPanel(page, kind) {
  await page.evaluate((kind) => {
    const row = document.querySelector(`.rkb-rowbtn[data-mp-row="${kind}"]`);
    if (row) row.click();
  }, kind);
  await page.waitForFunction(
    () => !document.getElementById("model-picker").hidden, { timeout: 10000 });
  if (kind === "model") {
    await page.waitForFunction(
      () => document.getElementById("model-picker-search") === document.activeElement,
      { timeout: 5000 });
    await page.waitForFunction(
      () => document.querySelectorAll("#model-picker .mp-group").length > 0
        || document.querySelector("#model-picker .mp-empty"),
      { timeout: 10000 });
  }
  await sleep(150);
}

async function pickerState(page) {
  return page.evaluate(() => {
    const pop = document.getElementById("model-picker");
    if (!pop || pop.hidden) return null;
    const search = document.getElementById("model-picker-search");
    const list = document.getElementById("model-picker-list");
    return {
      hidden: false,
      searchHidden: document.getElementById("model-picker-searchrow")?.hidden,
      active: document.activeElement ? document.activeElement.id || document.activeElement.dataset.mpRow || "" : "",
      expanded: search ? search.getAttribute("aria-expanded") : null,
      activedescendant: document.activeElement
        ? document.activeElement.getAttribute("aria-activedescendant") : null,
      listRole: list ? list.getAttribute("role") : null,
      groups: Array.from(pop.querySelectorAll(".mp-group")).map((group) => ({
        role: group.getAttribute("role"),
        label: group.getAttribute("aria-label"),
        chip: (group.querySelector(".chip") || {}).textContent || "",
        options: Array.from(group.querySelectorAll(".mp-opt")).map((opt) => ({
          name: (opt.querySelector(".nm") || {}).textContent,
          id: (opt.querySelector(".id") || {}).textContent || "",
          modelId: opt.dataset.modelId || "",
          role: opt.getAttribute("role"),
          selected: opt.getAttribute("aria-selected"),
          disabled: opt.getAttribute("aria-disabled"),
          why: (opt.querySelector(".why") || {}).textContent || "",
          tag: (opt.querySelector(".tag") || {}).textContent || "",
          on: opt.classList.contains("active"),
        })),
        note: (group.querySelector(".mp-group-note") || {}).textContent || "",
      })),
      levels: Array.from(list ? list.querySelectorAll(":scope > .mp-opt") : []).map((opt) => ({
        name: (opt.querySelector(".nm") || {}).textContent,
        selected: opt.getAttribute("aria-selected"),
        on: opt.classList.contains("active"),
      })),
      empty: (pop.querySelector(".mp-empty") || {}).textContent || "",
      foot: (document.getElementById("model-picker-foot") || {}).textContent || "",
      links: Array.from(pop.querySelectorAll(".mp-link, .mp-btn")).map((b) => b.textContent),
    };
  });
}

async function typeSearch(page, text) {
  await page.evaluate((value) => {
    const input = document.getElementById("model-picker-search");
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, text);
  await sleep(120);
}

async function press(page, key) {
  await page.keyboard.press(key);
  await sleep(120);
}

/** 关掉之后的两个事实：popover 真的关了、焦点回到哪一行（不靠"看起来没变"）。 */
async function closedState(page) {
  return page.evaluate(() => ({
    pickerHidden: document.getElementById("model-picker").hidden,
    focused: document.activeElement ? document.activeElement.dataset.mpRow || "" : "",
  }));
}

async function clickOption(page, name) {
  return page.evaluate((name) => {
    const pop = document.getElementById("model-picker");
    const row = Array.from(pop.querySelectorAll(".mp-opt"))
      .find((opt) => (opt.querySelector(".nm") || {}).textContent === name);
    if (!row) return false;
    row.click();
    return true;
  }, name);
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

  const work = tmpRoot("postel-u12-acceptance-");
  const stateHome = join(work, "postel-home");
  await mkdir(stateHome, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  const provider = await startProviderStub();
  process.stdout.write(`provider stub：127.0.0.1:${provider.port}（真 HTTP + SSE）\n`);
  let kernel = await startKernel(stateHome);
  let browser = null;
  const stopAll = async () => {
    await stopProcess(kernel?.proc);
    await stopProcess(provider.proc);
    if (browser) await browser.close();
  };
  try {
    // 内核先起一次（它建 state.db / 做迁移），再走生产 service 造数据，再重启内核读干净状态。
    await stopProcess(kernel.proc);
    await sleep(400);
    const seeded = await seed(stateHome, provider.baseUrl);
    process.stdout.write(`种子：${seeded.line}\n`);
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
    await page.setViewport({ width: 1440, height: 900 });
    const consoleErrors = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    page.on("pageerror", (error) => consoleErrors.push(String(error)));

    await page.goto(kernel.url, { waitUntil: "domcontentloaded", timeout: 30000 });
    await waitConnected(page);
    await openBot(page, "builder");

    // ---- U12-S01：输入条旁边**没有**模型控件（用户改过口径，这是可断言的） ----------
    const composer = await page.evaluate(() => {
      const composer = document.querySelector("#view-bot .rkb-composer");
      const modelish = composer
        ? Array.from(composer.querySelectorAll("*")).filter((node) => {
          const text = (node.textContent || "").trim();
          return node.getAttribute("aria-controls") === "model-picker"
            || (node.className || "").toString().indexOf("rkb-model") >= 0
            || (node.className || "").toString().indexOf("mp-") >= 0
            || text === "模型" || text.indexOf("Default") >= 0;
        }).map((node) => node.tagName + "." + String(node.className))
        : null;
      return {
        exists: Boolean(composer),
        modelish,
        text: composer ? (composer.textContent || "").replace(/\s+/g, " ").trim() : "",
        triggers: composer
          ? composer.querySelectorAll('[aria-haspopup="listbox"][aria-controls="model-picker"]').length
          : null,
        pickerNearby: Boolean(document.querySelector(".rkb-composer #model-picker, .rkb-composer .mp-pop")),
      };
    });
    check("composer-has-no-model-control", composer.exists === true
      && composer.modelish.length === 0
      && composer.triggers === 0
      && composer.pickerNearby === false
      && composer.text.indexOf("模型") < 0,
      composer);

    // ---- U12-S02：右栏设置页的两行 ------------------------------------------
    await openPanelTab(page, "settings");
    await page.waitForFunction(
      () => document.querySelectorAll(".rkb-rowbtn[data-mp-row]").length === 2, { timeout: 10000 });
    await page.waitForFunction(
      () => (document.querySelector('.rkb-rowbtn[data-mp-row="model"] .v') || {}).textContent
        === "DeepSeek V4.1 Flash", { timeout: 10000 });
    const panel = await panelState(page);
    check("panel-rows", panel.rows.length === 2
      && panel.rows[0].kind === "model" && panel.rows[0].key === "模型"
      && panel.rows[0].value === "DeepSeek V4.1 Flash" && panel.rows[0].chev === "›"
      && panel.rows[1].kind === "reasoning" && panel.rows[1].key === "推理等级"
      && panel.rows[1].value === "默认" && panel.rows[1].chev === "›"
      && panel.rows.every((row) => row.team === false)
      && panel.addVisible === false
      && panel.note.indexOf("新一跑的默认模型") >= 0, panel);
    await snap("01-panel-rows");

    // ---- U12-S03/S12：popover 的分组、当前高亮与 ARIA ------------------------
    await openPickerFromPanel(page, "model");
    const opened = await pickerState(page);
    const groupLabels = opened ? opened.groups.map((group) => group.label).join("|") : "";
    const optionNames = opened
      ? opened.groups.flatMap((group) => group.options.map((opt) => opt.name)).sort().join("|") : "";
    const optionCounts = opened ? opened.groups.map((group) => group.options.length).join(",") : "";
    const currentRow = opened
      ? opened.groups.flatMap((group) => group.options)
        .find((opt) => opt.selected === "true") : null;
    check("picker-groups", Boolean(opened)
      && opened.groups.length === 3
      && groupLabels === "DeepSeek 账号|commandcode|Broken 账号"
      && optionNames === "Broken Model|Command R+|DeepSeek Reasoner|DeepSeek V4.1 Flash"
      && optionCounts === "2,1,1"
      && Boolean(currentRow) && currentRow.name === "DeepSeek V4.1 Flash"
      && currentRow.tag === "默认" && currentRow.on === true,
      { groupLabels, optionNames, optionCounts, current: currentRow });
    check("picker-aria", Boolean(opened)
      && opened.listRole === "listbox"
      && opened.groups.every((group) => group.role === "group"
        && group.options.every((opt) => opt.role === "option"))
      && opened.active === "model-picker-search"
      && opened.expanded === "true"
      && typeof opened.activedescendant === "string" && opened.activedescendant.length > 0
      && opened.activedescendant.startsWith("model-opt-"));
    await snap("02-picker-open");

    // ---- U12-S04：搜索（显示名 + id，大小写不敏感） --------------------------
    await typeSearch(page, "FLASH");
    const byName = await pickerState(page);
    await typeSearch(page, "REASONER");
    const byId = await pickerState(page);
    await typeSearch(page, "zzz-nothing");
    const noMatch = await pickerState(page);
    const nameHits = byName ? byName.groups.flatMap((g) => g.options.map((o) => o.modelId)) : [];
    const idHits = byId ? byId.groups.flatMap((g) => g.options.map((o) => o.name)) : [];
    check("picker-search", nameHits.length === 1
      && nameHits[0] === "deepseek-v4.1-flash-1017"
      && idHits.length === 1 && idHits[0] === "DeepSeek Reasoner"
      && Boolean(noMatch) && noMatch.empty.indexOf("没有匹配的模型") >= 0);
    await typeSearch(page, "flash");
    await snap("03-picker-search");

    // ---- U12-S08：降级（missing / unreadable 照列、不可选、有原因） -----------
    await typeSearch(page, "");
    const all = await pickerState(page);
    const missing = all ? all.groups.find((group) => group.label === "commandcode") : null;
    const broken = all ? all.groups.find((group) => group.label === "Broken 账号") : null;
    check("degraded-keys", Boolean(missing) && Boolean(broken)
      && missing.chip.indexOf("密钥缺失") >= 0
      && missing.options.every((opt) => opt.disabled === "true")
      && missing.options.every((opt) => opt.why.indexOf("密钥缺失") >= 0)
      && broken.chip.indexOf("密钥不可读") >= 0
      && broken.options.every((opt) => opt.disabled === "true")
      && broken.options.every((opt) => opt.why.indexOf("密钥不可读") >= 0)
      && all.foot.indexOf("当前：DeepSeek 账号") >= 0);
    await page.evaluate(() => {
      const opt = document.querySelector('#model-picker .mp-opt[data-provider-id="commandcode"]');
      if (opt) opt.click();
    });
    await sleep(200);
    const afterDisabledClick = await pickerState(page);
    check("degraded-click-explains", Boolean(afterDisabledClick)
      && afterDisabledClick.foot.indexOf("补这个提供商的密钥") >= 0);

    // ---- U12-S10：键盘（End/↑/Enter/Escape + 焦点回落 + 面板行同步） ----------
    await press(page, "End");
    const atEnd = await pickerState(page);
    await press(page, "ArrowUp");
    const atUp = await pickerState(page);
    const enterTarget = atUp
      ? atUp.groups.flatMap((g) => g.options).find((opt) => opt.on) : null;
    await press(page, "Enter");
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await page.waitForFunction(
      (name) => (document.querySelector('.rkb-rowbtn[data-mp-row="model"] .v') || {}).textContent
        === name,
      { timeout: 10000 }, enterTarget ? enterTarget.name : "");
    const afterKeyboard = await panelState(page);
    const settingsAfterKeyboard = await probeSettings(stateHome);
    check("picker-keyboard", Boolean(atEnd) && atEnd.activedescendant !== null
      && Boolean(enterTarget)
      && afterKeyboard.rows[0].value === enterTarget.name
      && afterKeyboard.focused === "model"
      && settingsAfterKeyboard.defaultProvider === "deepseek-account"
      && settingsAfterKeyboard.defaultModel === enterTarget.modelId,
      {
        enterTarget: enterTarget ? enterTarget.name : null,
        panel: afterKeyboard.rows[0].value, focused: afterKeyboard.focused,
        activedescendant: atEnd ? atEnd.activedescendant : null,
      });

    // 再验一次 Esc：不写、关掉、焦点回那一行。
    const beforeEscape = await probeSettings(stateHome);
    await openPickerFromPanel(page, "model");
    await press(page, "Escape");
    const afterEscape = await closedState(page);
    const settingsAfterEscape = await probeSettings(stateHome);
    check("picker-escape-returns-focus", afterEscape.pickerHidden === true
      && afterEscape.focused === "model"
      && settingsAfterEscape.defaultModel === beforeEscape.defaultModel,
      { afterEscape, settings: settingsAfterEscape });

    // ---- U12-S05：选择持久化（点击另一行 → 面板行更新 + 服务端两把键） ----
    await openPickerFromPanel(page, "model");
    const beforeSelect = await probeSettings(stateHome);
    const chosen = await page.evaluate((currentModel) => {
      const pop = document.getElementById("model-picker");
      const rows = Array.from(pop.querySelectorAll(".mp-opt"))
        .filter((opt) => opt.getAttribute("aria-disabled") !== "true");
      const target = rows.find((opt) => opt.dataset.modelId !== currentModel) || rows[0];
      if (!target) return null;
      const picked = {
        name: (target.querySelector(".nm") || {}).textContent,
        modelId: target.dataset.modelId,
      };
      target.click();
      return picked;
    }, beforeSelect.defaultModel);
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await page.waitForFunction(
      (name) => (document.querySelector('.rkb-rowbtn[data-mp-row="model"] .v') || {}).textContent
        === name,
      { timeout: 10000 }, chosen ? chosen.name : "");
    const persisted = await probeSettings(stateHome);
    await openPickerFromPanel(page, "model");
    const selectedRow = await page.evaluate((modelId) => {
      const row = Array.from(document.querySelectorAll("#model-picker .mp-opt"))
        .find((opt) => opt.dataset.modelId === modelId);
      return row ? {
        selected: row.getAttribute("aria-selected"),
        tag: (row.querySelector(".tag") || {}).textContent || "",
      } : null;
    }, chosen ? chosen.modelId : "");
    await press(page, "Escape");
    check("picker-select-persists", Boolean(chosen)
      && persisted.defaultProvider === "deepseek-account"
      && persisted.defaultModel === chosen.modelId
      && Boolean(selectedRow) && selectedRow.selected === "true" && selectedRow.tag === "默认",
      { chosen, settings: persisted, selectedRow });

    // ---- U12-S06：刷新后仍在（服务端真值，不是页面内存） --------------------
    await page.reload({ waitUntil: "domcontentloaded", timeout: 30000 });
    await waitConnected(page);
    await openBot(page, "builder");
    await openPanelTab(page, "settings");
    await page.waitForFunction(
      (name) => (document.querySelector('.rkb-rowbtn[data-mp-row="model"] .v') || {}).textContent
        === name,
      { timeout: 10000 }, chosen ? chosen.name : "");
    const afterReload = await panelState(page);
    check("picker-persists-reload", Boolean(chosen)
      && afterReload.rows[0].value === chosen.name
      && afterReload.rows[1].value === "默认", { afterReload });

    // ---- U12-S07：推理档位 → 下一跑真的发 reasoning_effort --------------------
    // 先显式选回没有 reasoning 映射的 reasoner：菜单必须**诚实**（只有「默认」+ 一句实话）。
    await openPickerFromPanel(page, "model");
    await clickOption(page, "DeepSeek Reasoner");
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await openPickerFromPanel(page, "reasoning");
    const reasonerMenu = await pickerState(page);
    const reasonerLevels = reasonerMenu
      ? reasonerMenu.levels.map((opt) => opt.name).join("|") : "";
    const reasonerMenuHonest = reasonerMenu !== null
      && reasonerMenu.searchHidden === true && reasonerLevels === "默认（不选）"
      && reasonerMenu.foot.indexOf("没有登记推理档位") >= 0;
    await press(page, "Escape");

    // 换回带映射的模型，再设档位 —— 这才是「设了会发出去」的那条路。
    await openPickerFromPanel(page, "model");
    await clickOption(page, "DeepSeek V4.1 Flash");
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await openPickerFromPanel(page, "reasoning");
    const flashMenu = await pickerState(page);
    const flashLevels = flashMenu ? flashMenu.levels.map((opt) => opt.name).join("|") : "";
    await snap("04-reasoning-menu");
    await clickOption(page, "中");
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await page.waitForFunction(
      () => (document.querySelector('.rkb-rowbtn[data-mp-row="reasoning"] .v') || {}).textContent
        === "中",
      { timeout: 10000 });
    const withLevel = await probeSettings(stateHome);
    check("reasoning-menu-levels", Boolean(flashMenu)
      && flashLevels === "默认（不选）|关闭|低|中|高"
      && reasonerMenuHonest
      && withLevel.defaultReasoning === "medium",
      { flashLevels, reasonerLevels, reasonerMenuHonest, settings: withLevel });

    // 真的发一条消息（输入条只负责发消息，不承载模型选择）：stub 捕获的请求体里必须有
    // `reasoning_effort=medium` 和选中的模型。
    await page.focus("#rkc-input");
    await page.evaluate(() => document.getElementById("rkc-input").focus());
    await page.keyboard.type("模型与档位验收", { delay: 8 });
    await page.keyboard.press("Enter");
    await page.waitForFunction(
      () => document.querySelectorAll("#bot-thread .rkb-msg").length >= 2, { timeout: 40000 });
    await sleep(400);
    const wire = await lastRequest(provider.port);
    check("reasoning-wire", wire.model === "deepseek-v4.1-flash-1017"
      && wire.reasoningEffort === "medium"
      && wire.hasReasoningKey === true
      && wire.messageCount >= 1, wire);

    // ---- U12-S12：没有团队协作入口（整页文本 + 面板行都查过） -----------------
    const teamScan = await page.evaluate(() => ({
      teamWords: /团队协作|智能体团队|团队成员|邀请成员/.test(document.body.innerText || ""),
      rows: document.querySelectorAll(".rkb-rowbtn").length,
    }));
    check("no-team-row", teamScan.teamWords === false, teamScan);

    // ---- U12-S09：没有提供商 → 面板行说清楚 + 一条进 设置 → 模型 的路 ----------
    const removed = await runPython(stateHome, "u12_probe.py", ["delete-providers"]);
    process.stdout.write(`清空提供商：${removed}\n`);
    await page.reload({ waitUntil: "domcontentloaded", timeout: 30000 });
    await waitConnected(page);
    await openBot(page, "builder");
    await openPanelTab(page, "settings");
    await page.waitForFunction(
      () => (document.querySelector('.rkb-rowbtn[data-mp-row="model"] .v') || {}).textContent
        === "还没有模型提供商",
      { timeout: 10000 });
    const emptyPanel = await panelState(page);
    await snap("05-empty-panel");
    check("empty-state-panel-row", emptyPanel.rows[0].value === "还没有模型提供商"
      && emptyPanel.addVisible === true
      && emptyPanel.addText.indexOf("打开 设置") >= 0,
      emptyPanel);

    // 那一行仍然打开选择器（里面是同一句实话 + 一个进设置的按钮），不是"点了没反应"。
    await openPickerFromPanel(page, "model");
    await page.waitForFunction(
      () => {
        const empty = document.querySelector("#model-picker .mp-empty");
        return empty && empty.textContent.indexOf("还没有模型提供商") >= 0;
      },
      { timeout: 10000 });
    const emptyState = await pickerState(page);
    const affordance = emptyState
      ? emptyState.links.find((text) => text.indexOf("打开 设置") >= 0) : undefined;
    check("empty-state", Boolean(emptyState)
      && emptyState.empty.indexOf("还没有模型提供商") >= 0
      && emptyState.empty.indexOf("先去设置里添加一个模型提供商") >= 0
      && typeof affordance === "string");
    await snap("06-empty-picker");

    await page.evaluate(() => {
      const pop = document.getElementById("model-picker");
      const button = Array.from(pop.querySelectorAll(".mp-btn"))
        .find((item) => item.textContent.indexOf("打开 设置") >= 0);
      if (button) button.click();
    });
    await page.waitForFunction(
      () => {
        const modal = document.getElementById("settings-modal");
        return modal && !modal.hidden;
      },
      { timeout: 10000 });
    const modelPane = await page.evaluate(() => {
      const item = document.querySelector('.st-nav-item[data-st="model"]');
      const pane = document.querySelector('#settings-modal .st-pane[data-stpane="model"]');
      return {
        itemOn: item ? item.classList.contains("on") : false,
        paneOn: pane ? pane.classList.contains("on") : false,
        title: (document.getElementById("st-title") || {}).textContent || "",
        pickerClosed: document.getElementById("model-picker").hidden,
      };
    });
    await snap("07-settings-model-pane");
    check("empty-state-opens-settings", modelPane.itemOn && modelPane.paneOn
      && modelPane.title === "模型" && modelPane.pickerClosed === true, modelPane);

    check("no-console-errors", consoleErrors.length === 0, consoleErrors.slice(0, 4));
    process.stdout.write(`截图：${join(SHOTS, "01-panel-rows.png")} 等 ${SHOTS}\n`);
  } finally {
    await stopAll();
  }

  process.stdout.write(`\nU12：${checks} 项 CHECK，${failures} 项失败\n`);
  if (failures) {
    process.stdout.write("U12 验收未通过\n");
    process.exit(1);
  }
  process.stdout.write("U12 验收通过\n");
}

main().catch((error) => {
  process.stdout.write(`U12 验收异常：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});