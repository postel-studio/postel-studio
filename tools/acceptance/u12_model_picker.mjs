#!/usr/bin/env node
/*
 * U12 验收：真 Chrome + 真内核 + 真 WS + 真本地 provider，跑「模型选择」这一面。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器。这个脚本补的是那一层——**点击、键盘、焦点、
 * 弹层几何**只能靠真浏览器；文本契约与反向注入在 `tests/test_u12_model_picker.py` /
 * `tests/test_reverse_checks.py`。
 *
 * 覆盖（规格 docs/design/issues/U12-model-picker.md §2–§5）：
 *   1. 对话框底行 `模型 <current> Default ⌄`（真数据：provider.list + settings.get）；
 *   2. popover：搜索框 + 按 provider 分组 + 当前行高亮；
 *   3. 搜索按显示名与 id 过滤（大小写不敏感）；
 *   4. 选择写 `settings.set {defaultProvider, defaultModel}`，标签/面板同步、刷新后仍在；
 *   5. Bot 右栏 `模型 … ›` / `推理等级 … ›`，档位写 `settings.defaultReasoning`，
 *      并且**下一跑真的**带着 `reasoning_effort`（由本地 stub 捕获请求体证明）；
 *   6. 降级：`keyState:"missing"` / `"unreadable"` 的模型照列但不可选并写明原因；
 *   7. 空态：没有提供商时是「还没有模型提供商」+ 一条进 设置 → 模型 的入口，不是空列表；
 *   8. 键盘：打开即焦点在搜索框、↑/↓、End/Home、Enter、Esc 回触发器；
 *   9. ARIA：combobox + listbox + group + option + aria-activedescendant；
 *  10. 没有「团队协作」这一类入口（用户明确说不要）。
 *
 * **不进项目依赖**（与 s3…s18 / u01a / u01b / u02 / u03 同一裁决）：只需要本机已装的
 * puppeteer-core 与 Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u12_model_picker.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { mkdir, readFile } from "node:fs/promises";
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
  await page.waitForFunction(
    () => {
      const name = document.getElementById("bot-model-name");
      return name && name.textContent && name.textContent !== "读取中…";
    },
    { timeout: 20000 });
  await sleep(200);
}

async function triggerState(page) {
  return page.evaluate(() => {
    const trigger = document.getElementById("bot-model-trigger");
    const name = document.getElementById("bot-model-name");
    const tag = document.getElementById("bot-model-tag");
    return {
      label: name ? name.textContent : null,
      tag: tag && !tag.hidden ? tag.textContent : null,
      source: trigger ? trigger.dataset.source : null,
      title: trigger ? trigger.title : null,
      expanded: trigger ? trigger.getAttribute("aria-expanded") : null,
      focused: document.activeElement ? document.activeElement.id : null,
    };
  });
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
      active: document.activeElement ? document.activeElement.id : null,
      expanded: search ? search.getAttribute("aria-expanded") : null,
      activedescendant: document.activeElement
        ? document.activeElement.getAttribute("aria-activedescendant") : null,
      listRole: list ? list.getAttribute("role") : null,
      groups: Array.from(pop.querySelectorAll(".mp-group")).map((group) => ({
        role: group.getAttribute("role"),
        label: group.getAttribute("aria-label"),
        head: (group.querySelector(".mp-group-h") || {}).textContent,
        chip: (group.querySelector(".chip") || {}).textContent || "",
        options: Array.from(group.querySelectorAll(".mp-opt")).map((opt) => ({
          name: (opt.querySelector(".nm") || {}).textContent,
          id: (opt.querySelector(".id") || {}).textContent || "",
          modelId: opt.dataset.modelId || "",
          role: opt.getAttribute("role"),
          selected: opt.getAttribute("aria-selected"),
          disabled: opt.getAttribute("aria-disabled"),
          why: (opt.querySelector(".why") || {}).textContent || "",
          on: opt.classList.contains("active"),
        })),
        note: (group.querySelector(".mp-group-note") || {}).textContent || "",
      })),
      empty: (pop.querySelector(".mp-empty") || {}).textContent || "",
      levels: Array.from(list ? list.querySelectorAll(":scope > .mp-opt") : []).map((opt) => ({
        name: (opt.querySelector(".nm") || {}).textContent,
        selected: opt.getAttribute("aria-selected"),
        on: opt.classList.contains("active"),
      })),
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

async function openPickerFromComposer(page) {
  await page.click("#bot-model-trigger");
  await page.waitForFunction(
    () => {
      const pop = document.getElementById("model-picker");
      return pop && !pop.hidden;
    },
    { timeout: 10000 });
  await page.waitForFunction(
    () => document.getElementById("model-picker-search") === document.activeElement,
    { timeout: 5000 });
  // popover 先画「读取中…」，`provider.list` 回来后才画分组；等它真的有分组再断言
  // （否则断言打在一个正在加载的列表上，测的就不是选择器）。
  await page.waitForFunction(
    () => document.querySelectorAll("#model-picker .mp-group").length > 0
      || document.querySelector("#model-picker .mp-empty"),
    { timeout: 10000 });
  await sleep(120);
}

async function openPanelTab(page, which) {
  await page.evaluate((which) => {
    const tab = Array.from(document.querySelectorAll("#bot-tabs .rkb-tab"))
      .find((item) => item.dataset.rtab === which);
    if (tab) tab.click();
  }, which);
  await sleep(250);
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

    // ---- U12-S01：对话框底行 -------------------------------------------------
    const first = await triggerState(page);
    check("composer-trigger", first.label === "DeepSeek V4.1 Flash"
      && first.tag === "Default" && first.source === "default" && first.expanded === "false");
    const shotTrigger = await snap("01-composer-trigger");

    // ---- U12-S02/S11：popover 的分组与 ARIA ----------------------------------
    await openPickerFromComposer(page);
    const opened = await pickerState(page);
    const groupLabels = opened ? opened.groups.map((group) => group.label).join("|") : "";
    // 行序 = `provider.list` 的帧序（页面不重排服务端事实）；这里断言**集合与分组归属**，
    // 不把 store 的排序当契约。
    const optionNames = opened
      ? opened.groups.flatMap((group) => group.options.map((opt) => opt.name)).sort().join("|") : "";
    const optionCounts = opened ? opened.groups.map((group) => group.options.length).join(",") : "";
    check("picker-groups", Boolean(opened)
      && opened.groups.length === 3
      && groupLabels === "DeepSeek 账号|commandcode|Broken 账号"
      && optionNames === "Broken Model|Command R+|DeepSeek Reasoner|DeepSeek V4.1 Flash"
      && optionCounts === "2,1,1"
      && opened.groups[0].options.some((opt) => opt.selected === "true" && opt.on === true),
      { groupLabels, optionNames, optionCounts });
    check("picker-aria", Boolean(opened)
      && opened.listRole === "listbox"
      && opened.groups.every((group) => group.role === "group" && group.options.every((opt) => opt.role === "option"))
      && opened.active === "model-picker-search"
      && opened.expanded === "true"
      && typeof opened.activedescendant === "string" && opened.activedescendant.length > 0
      && opened.activedescendant.startsWith("model-opt-"));
    await snap("02-picker-open");

    // ---- U12-S03：搜索（显示名 + id，大小写不敏感） --------------------------
    await typeSearch(page, "FLASH");
    const byName = await pickerState(page);
    await typeSearch(page, "REASONER");
    const byId = await pickerState(page);
    await typeSearch(page, "zzz-nothing");
    const noMatch = await pickerState(page);
    const nameHits = byName ? byName.groups.flatMap((g) => g.options.map((o) => o.id)) : [];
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
      // 不可选的行点下去也不许静默：footer 要说原因
      && all.foot.indexOf("当前：DeepSeek 账号") >= 0);

    // 点 disabled 行：不写、不关、footer 说明原因。
    await page.evaluate(() => {
      const pop = document.getElementById("model-picker");
      const opt = pop.querySelector('.mp-opt[data-provider-id="commandcode"]');
      if (opt) opt.click();
    });
    await sleep(200);
    const afterDisabledClick = await pickerState(page);
    check("degraded-click-explains", Boolean(afterDisabledClick)
      && afterDisabledClick.foot.indexOf("补这个提供商的密钥") >= 0);

    // ---- U12-S10：键盘（End/Home/↑/↓/Enter/Escape + 焦点回落） --------------
    await press(page, "End");
    const atEnd = await pickerState(page);
    await press(page, "ArrowUp");
    const atUp = await pickerState(page);
    const enterTarget = atUp ? atUp.groups.flatMap((g) => g.options).find((opt) => opt.on) : null;
    await press(page, "Enter");
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    const afterKeyboard = await triggerState(page);
    const settingsAfterKeyboard = await probeSettings(stateHome);
    check("picker-keyboard", Boolean(atEnd) && atEnd.activedescendant !== null
      && Boolean(enterTarget) && enterTarget !== null
      && afterKeyboard.label === enterTarget.name
      && afterKeyboard.focused === "bot-model-trigger"
      && afterKeyboard.expanded === "false"
      && settingsAfterKeyboard.defaultProvider === "deepseek-account"
      && settingsAfterKeyboard.defaultModel === enterTarget.modelId,
      {
        label: afterKeyboard.label, focused: afterKeyboard.focused,
        enterTarget: enterTarget ? enterTarget.name : null,
        activedescendant: atEnd ? atEnd.activedescendant : null,
        settings: settingsAfterKeyboard,
      });

    // ---- U12-S04：选择持久化（点击**另一行** → 两把键 + 标签 + Default 跟着走） ----
    // 点哪一行取决于键盘那一步留下了什么，所以期望值从 DOM 里取，不写死。
    const beforeSelect = await probeSettings(stateHome);
    await openPickerFromComposer(page);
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
      (name) => (document.getElementById("bot-model-name") || {}).textContent === name,
      { timeout: 10000 }, chosen ? chosen.name : "");
    const afterSelect = await triggerState(page);
    const persisted = await probeSettings(stateHome);
    await openPickerFromComposer(page);
    const selectedRow = await page.evaluate((modelId) => {
      const pop = document.getElementById("model-picker");
      const row = Array.from(pop.querySelectorAll(".mp-opt"))
        .find((opt) => opt.dataset.modelId === modelId);
      return row ? {
        selected: row.getAttribute("aria-selected"),
        tag: (row.querySelector(".tag") || {}).textContent || "",
      } : null;
    }, chosen ? chosen.modelId : "");
    await press(page, "Escape");
    check("picker-select-persists", Boolean(chosen)
      && afterSelect.label === chosen.name
      && afterSelect.tag === "Default"
      && persisted.defaultProvider === "deepseek-account"
      && persisted.defaultModel === chosen.modelId
      && Boolean(selectedRow) && selectedRow.selected === "true" && selectedRow.tag === "Default",
      { chosen, label: afterSelect.label, tag: afterSelect.tag, settings: persisted });

    // ---- U12-S05：刷新后仍在（服务端真值，不是页面内存） --------------------
    await page.reload({ waitUntil: "domcontentloaded", timeout: 30000 });
    await waitConnected(page);
    await openBot(page, "builder");
    const afterReload = await triggerState(page);
    check("picker-persists-reload", Boolean(chosen) && afterReload.label === chosen.name
      && afterReload.tag === "Default" && afterReload.source === "default",
      { label: afterReload.label, expected: chosen ? chosen.name : null });

    // ---- U12-S06：Bot 右栏的两行 ------------------------------------------
    await openPanelTab(page, "settings");
    await page.waitForFunction(
      () => document.querySelectorAll(".rkb-rowbtn[data-mp-row]").length === 2, { timeout: 10000 });
    const panelRows = await page.evaluate(() => Array.from(
      document.querySelectorAll(".rkb-rowbtn[data-mp-row]")).map((row) => ({
      kind: row.dataset.mpRow,
      key: (row.querySelector(".k") || {}).textContent,
      value: (row.querySelector(".v") || {}).textContent,
      chev: (row.querySelector(".chev") || {}).textContent,
      // 用户明确说不要的入口：一行都不许有
      team: /团队协作|智能体团队/.test(row.textContent || ""),
    })));
    const panelText = await page.evaluate(
      () => (document.getElementById("rp-settings") || {}).textContent || "");
    check("panel-rows", panelRows.length === 2
      && panelRows[0].kind === "model" && panelRows[0].key === "模型"
      && panelRows[0].value === (chosen ? chosen.name : panelRows[0].value)
      && panelRows[0].chev === "›"
      && panelRows[1].kind === "reasoning" && panelRows[1].key === "推理等级"
      && panelRows[1].value === "Default" && panelRows[1].chev === "›"
      && panelRows.every((row) => row.team === false)
      && !/团队协作|智能体团队/.test(panelText),
      { rows: panelRows });
    await snap("04-panel-settings");

    // 面板行打开的是**同一个** popover（不是第二套选择器）。
    await page.evaluate(() => {
      document.querySelector('.rkb-rowbtn[data-mp-row="model"]').click();
    });
    await page.waitForFunction(
      () => !document.getElementById("model-picker").hidden, { timeout: 10000 });
    const fromPanel = await pickerState(page);
    check("panel-shares-the-picker", Boolean(fromPanel)
      && fromPanel.groups.length === 3
      && fromPanel.active === "model-picker-search");
    await press(page, "Escape");
    const focusBackFromPanel = await page.evaluate(
      () => document.activeElement ? document.activeElement.dataset.mpRow || document.activeElement.id : null);
    check("panel-focus-returns", focusBackFromPanel === "model",
      { focused: focusBackFromPanel });

    // ---- U12-S07：推理档位 → 下一跑真的发 reasoning_effort --------------------
    // 先显式选回没有 reasoning 映射的 reasoner：菜单必须**诚实**（只有「默认」+ 一句实话），
    // 不能摆一个永远到不了线上的档位（Q13）。
    await openPickerFromComposer(page);
    await page.evaluate(() => {
      const pop = document.getElementById("model-picker");
      const row = Array.from(pop.querySelectorAll(".mp-opt"))
        .find((opt) => (opt.querySelector(".nm") || {}).textContent === "DeepSeek Reasoner");
      if (row) row.click();
    });
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await page.evaluate(() => {
      document.querySelector('.rkb-rowbtn[data-mp-row="reasoning"]').click();
    });
    await page.waitForFunction(
      () => !document.getElementById("model-picker").hidden, { timeout: 10000 });
    const reasoningMenu = await pickerState(page);
    const reasonerLevels = reasoningMenu ? reasoningMenu.levels.map((opt) => opt.name).join("|") : "";
    const reasonerMenuHonest = reasoningMenu !== null
      && reasoningMenu.searchHidden === true && reasonerLevels === "默认（不选）"
      && reasoningMenu.foot.indexOf("没有登记推理档位") >= 0;
    await press(page, "Escape");

    // 换回带映射的模型，再设档位 —— 这才是「设了会发出去」的那条路。
    await openPickerFromComposer(page);
    await page.evaluate(() => {
      const pop = document.getElementById("model-picker");
      const row = Array.from(pop.querySelectorAll(".mp-opt"))
        .find((opt) => (opt.querySelector(".nm") || {}).textContent === "DeepSeek V4.1 Flash");
      if (row) row.click();
    });
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    await page.evaluate(() => {
      document.querySelector('.rkb-rowbtn[data-mp-row="reasoning"]').click();
    });
    await page.waitForFunction(
      () => !document.getElementById("model-picker").hidden, { timeout: 10000 });
    const flashMenu = await pickerState(page);
    const flashLevels = flashMenu ? flashMenu.levels.map((opt) => opt.name).join("|") : "";
    await snap("05-reasoning-menu");
    await page.evaluate(() => {
      const pop = document.getElementById("model-picker");
      const row = Array.from(pop.querySelectorAll(".mp-opt"))
        .find((opt) => (opt.querySelector(".nm") || {}).textContent === "中");
      if (row) row.click();
    });
    await page.waitForFunction(
      () => document.getElementById("model-picker").hidden, { timeout: 10000 });
    const afterLevel = await page.evaluate(() => {
      const row = document.querySelector('.rkb-rowbtn[data-mp-row="reasoning"]');
      return row ? (row.querySelector(".v") || {}).textContent : null;
    });
    const withLevel = await probeSettings(stateHome);
    check("reasoning-menu-levels", Boolean(flashMenu)
      && flashLevels === "默认（不选）|关闭|低|中|高"
      && reasonerMenuHonest
      && afterLevel === "中"
      && withLevel.defaultReasoning === "medium",
      { flashLevels, reasonerLevels, reasonerMenuHonest, afterLevel, settings: withLevel });

    // 真的发一条消息：stub 捕获的请求体里必须有 reasoning_effort=medium 和选中的模型。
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
      && wire.messageCount >= 1);

    // ---- U12-S12：没有任何团队协作入口（整页文本 + 面板行都查过） -------------
    const teamScan = await page.evaluate(() => {
      const html = document.body.innerText || "";
      return {
        teamWords: /团队协作|智能体团队|团队成员|邀请成员/.test(html),
        rows: document.querySelectorAll(".rkb-rowbtn").length,
      };
    });
    check("no-team-row", teamScan.teamWords === false, teamScan);

    // ---- U12-S09：没有提供商 → 不是空列表，而是一条进 设置 → 模型 的入口 -------
    const removed = await runPython(stateHome, "u12_probe.py", ["delete-providers"]);
    process.stdout.write(`清空提供商：${removed}\n`);
    await page.reload({ waitUntil: "domcontentloaded", timeout: 30000 });
    await waitConnected(page);
    await openBot(page, "builder");
    await page.click("#bot-model-trigger");
    await page.waitForFunction(
      () => !document.getElementById("model-picker").hidden, { timeout: 10000 });
    await page.waitForFunction(
      () => {
        const empty = document.querySelector("#model-picker .mp-empty");
        return empty && empty.textContent.indexOf("还没有模型提供商") >= 0;
      },
      { timeout: 10000 });
    const emptyState = await pickerState(page);
    await snap("06-empty-state");
    const affordance = emptyState
      ? emptyState.links.find((text) => text.indexOf("打开 设置") >= 0) : undefined;
    check("empty-state", Boolean(emptyState)
      && emptyState.empty.indexOf("还没有模型提供商") >= 0
      && emptyState.empty.indexOf("先去设置里添加一个模型提供商") >= 0
      && typeof affordance === "string");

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
    process.stdout.write(`截图：${shotTrigger} 等 ${SHOTS}\n`);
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
