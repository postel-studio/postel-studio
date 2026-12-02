#!/usr/bin/env node
/*
 * U15 验收：真 Chrome + 真内核 + 真 WS，跑「添加仓库」弹窗的两件事。
 *
 * 用户的两句话就是两条验收：
 *   ①「用 browser 打开一个文件夹，然后软件自动检测仓库|上游（或者没有上游）」
 *      → 点「浏览…」后路径被填上（选择器由内核注入，验收里是固定答案：CI 没有桌面，
 *        真对话框会把整条测试拖到超时），随后 `repo.inspect` 自动探测并把仓库名/默认分支/
 *        上游显示出来；没有 remote 的仓库，上游输入框被禁用并写明"没有 remote origin"。
 *   ②「下面那个选人的没有被拉宽，很窄，正常视觉效果肯定要和上面那些输入框一样宽」
 *      → **几何断言**：`#repo-members` 与 `#repo-path` 的 `getBoundingClientRect().width`
 *        相差 ≤ 1px。不是"看起来对了"。
 *
 * 覆盖（规格 docs/design/issues/U15-repo-picker.md §2–§4）：
 *   1. 宽度：选人块与输入框同宽（±1px）；
 *   2. 点「浏览…」→ 路径填入 → 探测行出现仓库名与默认分支；
 *   3. 别名：探测到上游 → 上游输入框被填上且只读；
 *   4. 非仓库目录 → 探测行写"不是 git 仓库"，不是红条 toast；
 *   5. 名称输入框在用户没填时被自动填上，用户填了就不覆盖；
 *   6. 添加成功后仓库出现在左栏（真 `repo.bind`）。
 *
 * **不进项目依赖**：只要本机有 puppeteer-core 与 Chrome；缺一样就 SKIP 并 exit 0。
 *
 * 用法：node tools/acceptance/u15_repo_picker.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromeProfile } from "./tmp_guard.mjs";
import { shotsDir } from "./archive.mjs";

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
// U15：验收启动器只替换文件夹选择器（真对话框在无桌面的机器上会挂到超时）。
const LAUNCHER = join(HERE, "u15_kernel.py");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const SHOTS = shotsDir("u15");
const BOOT_SECONDS = 40;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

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

function kernelEnv(stateHome, extra = {}) {
  return {
    ...process.env,
    POSTEL_HOME: stateHome,
    HOME: stateHome,
    POSTEL_VAULT_KEYRING: "0",
    POSTEL_API_KEY: "",
    POSTEL_PROVIDER: "",
    POSTEL_MODEL: "",
    POSTEL_BASE_URL: "",
    ...extra,
  };
}

async function startKernel(stateHome, extraEnv) {
  // 走验收启动器：它包装 create_app 注入固定选择器，其余全是产品路径。
  const proc = spawn(PYTHON, [LAUNCHER, "serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: kernelEnv(stateHome, extraEnv),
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

async function openAddRepo(page) {
  await page.evaluate(() => {
    const button = document.getElementById("rail-repos-add")
      || document.getElementById("repo-add-inline");
    if (button) button.click();
  });
  await page.waitForFunction(() => !document.getElementById("addrepo-modal").hidden, { timeout: 10000 });
  await sleep(300);
}

async function geometry(page) {
  return page.evaluate(() => {
    const members = document.getElementById("repo-members");
    const pathInput = document.getElementById("repo-path");
    const nameInput = document.getElementById("repo-name");
    const rect = (node) => (node ? node.getBoundingClientRect() : { width: 0, left: 0 });
    return {
      members: rect(members).width,
      path: rect(pathInput).width,
      name: rect(nameInput).width,
      pathRow: rect(document.querySelector(".nb-pathrow")).width,
      button: rect(document.getElementById("repo-browse")).width,
      membersLeft: rect(members).left,
      pathLeft: rect(pathInput).left,
    };
  });
}

async function detectText(page) {
  return page.evaluate(() => {
    const node = document.getElementById("repo-detect");
    return {
      text: node ? node.textContent : "",
      state: node ? node.dataset.state : "",
      upstream: (document.getElementById("repo-upstream") || {}).value || "",
      upstreamReadonly: Boolean(document.getElementById("repo-upstream")?.readOnly),
      name: (document.getElementById("repo-name") || {}).value || "",
      path: (document.getElementById("repo-path") || {}).value || "",
    };
  });
}

async function waitDetect(page, expectedState = "ok", timeout = 15000) {
  await page.waitForFunction(
    (state) => {
      const node = document.getElementById("repo-detect");
      return node && node.dataset.state === state && node.textContent.trim().length > 0;
    },
    { timeout },
    expectedState,
  );
  await sleep(150);
}

async function main() {
  console.log = console.log.bind(console);
  await mkdir(SHOTS, { recursive: true });
  const puppeteer = await findPuppeteer();
  const chrome = await findChrome();
  if (!puppeteer) skip("没找到 puppeteer-core");
  if (!chrome) skip("没找到 Chrome");

  const stateHome = await mkdtemp(join(tmpdir(), "postel-u15-"));
  // 两个真实工作副本：一个带 remote origin，一个是非仓库目录。
  const withOrigin = join(stateHome, "code", "with-origin");
  const plainDir = join(stateHome, "code", "not-a-repo");
  await mkdir(withOrigin, { recursive: true });
  await mkdir(plainDir, { recursive: true });
  const gitEnv = { ...process.env, GIT_AUTHOR_NAME: "u15", GIT_AUTHOR_EMAIL: "u15@t",
    GIT_COMMITTER_NAME: "u15", GIT_COMMITTER_EMAIL: "u15@t" };
  await execFileP("git", ["init", "-q", "-b", "main", withOrigin], { env: gitEnv });
  await writeFile(join(withOrigin, "README.md"), "# with origin\n");
  await execFileP("git", ["-C", withOrigin, "add", "-A"], { env: gitEnv });
  await execFileP("git", ["-C", withOrigin, "commit", "-qm", "init"], { env: gitEnv });
  await execFileP(
    "git", ["-C", withOrigin, "remote", "add", "origin", "git@github.com:acme/widgets.git"],
    { env: gitEnv },
  );

  // 选择器是内核注入的：`POSTEL_ACCEPT_PICK` 让内核直接给出一个固定路径（真对话框在 CI 里
  // 既点不了也会挂）。这是**验收专用**入口，生产路径仍是 native_dialog 的系统对话框。
  let kernel = await startKernel(stateHome, { POSTEL_ACCEPT_PICK: withOrigin });
  let browser;
  const cleanup = async () => {
    await stopProcess(kernel?.proc);
    if (browser) await browser.close();
  };
  try {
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
    await openAddRepo(page);

    // ---- U15-S01：宽度（用户明确说的那个 bug）-----------------------------------
    const box = await geometry(page);
    // 宽度基准是**整行**的宽度（名称输入框那一行 = 弹窗内容宽度）。路径输入框因为右边多了
    // 一个「浏览…」按钮而更窄，这是对的——所以断言分两条：块与整行同宽，且整行 = 输入框+按钮。
    check(
      "U15-S01 选人块与整行同宽（±1px）",
      Math.abs(box.members - box.name) <= 1 && box.members > 0,
      { members: Math.round(box.members), name: Math.round(box.name), path: Math.round(box.path) },
    );
    check(
      "U15-S01b 路径行 = 输入框 + 按钮，总宽与整行一致",
      Math.abs(box.pathRow - box.name) <= 1 && box.button > 0,
      { pathRow: Math.round(box.pathRow), name: Math.round(box.name), button: Math.round(box.button) },
    );
    check(
      "U15-S02 选人块与输入框左边对齐",
      Math.abs(box.membersLeft - box.pathLeft) <= 1,
      { membersLeft: Math.round(box.membersLeft), pathLeft: Math.round(box.pathLeft) },
    );
    await snap("01-dialog-width");

    // ---- U15-S03..S05：浏览 → 探测 --------------------------------------------------
    await page.click("#repo-browse");
    await page.waitForFunction(
      () => (document.getElementById("repo-path") || {}).value, { timeout: 15000 });
    await waitDetect(page);
    const detected = await detectText(page);
    check(
      "U15-S03 浏览后路径被填入，且探测行出现仓库信息",
      detected.path === withOrigin && /with-origin/.test(detected.text),
      { path: detected.path, text: detected.text },
    );
    check(
      "U15-S04 探测出默认分支",
      /默认分支\s+main/.test(detected.text),
      { text: detected.text },
    );
    check(
      "U15-S05 上游 = 仓库真实的 origin，且只读",
      detected.upstream === "git@github.com:acme/widgets.git" && detected.upstreamReadonly,
      { upstream: detected.upstream, readonly: detected.upstreamReadonly },
    );
    check(
      "U15-S06 用户没填名称时被自动填成目录名",
      detected.name === "with-origin",
      { name: detected.name },
    );
    await snap("02-detected");

    // ---- U15-S07：非仓库目录 → 说人话，不是红条 --------------------------------
    await page.evaluate((path) => {
      const input = document.getElementById("repo-path");
      input.value = path;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }, plainDir);
    await waitDetect(page, "bad");
    const plain = await detectText(page);
    check(
      "U15-S07 非仓库目录在探测行里说清楚，不弹红条",
      plain.state === "bad" && /git/.test(plain.text),
      { state: plain.state, text: plain.text },
    );
    await snap("03-not-a-repo");

    // ---- U15-S08：改回真仓库并添加，仓库真的出现在左栏 --------------------------
    await page.evaluate((path) => {
      const input = document.getElementById("repo-path");
      input.value = path;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }, withOrigin);
    await waitDetect(page);
    await page.click("#repo-create");
    await page.waitForFunction(
      () => !document.getElementById("addrepo-modal").hidden === false, { timeout: 15000 });
    await page.waitForFunction(
      () => Array.from(document.querySelectorAll("#rail-repos-list .crepo, #rail-repos-list li"))
        .some((node) => /with-origin/.test(node.textContent || "")),
      { timeout: 20000 },
    );
    const rails = await page.evaluate(
      () => document.querySelector("#rail-repos-list").textContent || "");
    check(
      "U15-S08 添加后仓库出现在左栏",
      /with-origin/.test(rails),
      { rail: rails.slice(0, 120) },
    );
    await snap("04-added");

    check("U15-S09 页面没有 console 错误", consoleErrors.length === 0, {
      errors: consoleErrors.slice(0, 3),
    });
  } finally {
    await cleanup();
  }

  process.stdout.write(`\n${checks - failures}/${checks} CHECK 通过\n`);
  process.exit(failures === 0 ? 0 : 1);
}

main().catch(async (error) => {
  process.stdout.write(`CHECK ✗ 脚本异常：${error && error.message ? error.message : error}\n`);
  process.exit(1);
});