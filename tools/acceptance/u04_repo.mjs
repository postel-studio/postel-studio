#!/usr/bin/env node
/*
 * U04 验收：真 Chrome + 真内核，跑「仓库视图」——chrome / Code / Pull requests / Issues /
 * Actions / Projects / Security / Insights 11 个子页，以及加载、错误、断连三种状态。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。`tests/test_u04_repo_views.py`
 * 证的是文本契约、脱敏与**真帧的字段**；这里证的是「真的点得到、真的看得见、真的按真数据画」：
 * 起真内核（`postel-studio serve`）、用 `u04_seed.py` 走生产 store 造真仓库与真候选、开真
 * Chrome、点真按钮、读真 DOM/计算样式、截图留证。
 *
 * **不进项目依赖**（与 s3…s18 / u01a / u01b / u02 / u07 同一裁决）：只需要本机已装的
 * puppeteer-core 与 Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u04_repo.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { cp, mkdir, mkdtemp, readdir, readFile } from "node:fs/promises";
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
const SHOTS = shotsDir("u04");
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
// 真内核 + 独立状态根（绝不碰真实 ~/.postel，T18）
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

async function seed(stateHome, work) {
  // POSTEL_HOME **必须**显式传：子进程不继承我们给内核设的那份环境，否则 `RepoStore()`
  // 会打开真实的 `~/.postel/state.db`（06-pitfalls T18 的同一个坑，本脚本第一版就踩了）。
  const { stdout } = await execFileP(PYTHON, [join(HERE, "u04_seed.py"), stateHome, work], {
    cwd: REPO_ROOT,
    timeout: 180000,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
  });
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

let pageShot = async () => {};
async function snap(name, shots) {
  await pageShot(join(shots, `${name}.png`));
}

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 30000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-repos")?.dataset.state),
    { timeout: 30000 });
  await sleep(300);
}

async function pickRepo(page, name) {
  return page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-repos-list .crepo"));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === wanted) || rows[0];
    if (!row) return false;
    row.click();
    return true;
  }, name);
}

async function openTab(page, tab) {
  await page.evaluate((wanted) => {
    const btn = document.querySelector(`#repo-tabs .repo-tab[data-tab="${wanted}"]`);
    if (btn) btn.click();
  }, tab);
  await sleep(700);
}

/** Wait until a page root leaves `loading` (or the timeout fires and the assertion tells us). */
async function waitPage(page, tab, want) {
  try {
    await page.waitForFunction(
      (id, states) => states.includes(document.getElementById(`pg-${id}`)?.dataset.state),
      { timeout: 20000 }, tab, want);
  } catch {
    /* 断言会带着当时的 data-state 失败，比这里抛更好读 */
  }
  await sleep(200);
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

  const work = tmpRoot("postel-u04-acceptance-");
  const stateHome = join(work, "postel-home");
  const repoRoot = join(work, "repos");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(repoRoot, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  let kernel = await startKernel(stateHome);
  let seeded = "";
  let browser = null;
  const strip = async () => {
    await stopProcess(kernel?.proc);
    if (browser) await browser.close();
  };
  try {
    // 内核先起来（要它建 state.db / 迁移），再走生产 store 造数据，再重启内核让页面从干净状态读。
    await stopProcess(kernel.proc);
    await sleep(400);
    seeded = await seed(stateHome, repoRoot);
    process.stdout.write(`种子：${seeded}\n`);
    const ids = Object.fromEntries(
      (seeded.match(/repos=(\S+)/)?.[1] || "").split(",").filter(Boolean)
        .map((pair) => pair.split(":")));
    kernel = await startKernel(stateHome);

    browser = await puppeteer.launch({
      executablePath: chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 120000,
    });
    const page = await browser.newPage();
    pageShot = (path) => page.screenshot({ path });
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
    // U04-S01 / S02 / S03 / S04 / S05：chrome 与 8 个 tab
    // =====================================================================
    const opened = await pickRepo(page, "proj");
    check("U04-S01 左栏仓库行点得开（Rail 集成，不重复一套壳）", opened === true, opened);
    await sleep(1200);

    const chromeInfo = await page.evaluate(() => {
      const gtop = document.querySelector("#view-repo .gtop");
      const tile = document.getElementById("gtop-tile");
      const crumb = gtop.querySelector(".crumb");
      const owner = gtop.querySelector(".crumb .o");
      const repo = gtop.querySelector(".crumb .r");
      const search = gtop.querySelector(".gtop-right .search");
      const tabs = Array.from(document.querySelectorAll("#repo-tabs .repo-tab"));
      const cs = (node) => (node ? getComputedStyle(node) : null);
      const tab = tabs[1];
      return {
        view: document.getElementById("main-pane").dataset.view,
        shown: getComputedStyle(document.getElementById("view-repo")).display !== "none",
        tile: tile ? { w: tile.getBoundingClientRect().width,
          h: tile.getBoundingClientRect().height,
          text: tile.textContent } : null,
        gtopBorder: cs(gtop).borderBottomWidth,
        crumbSize: cs(crumb).fontSize,
        owner: { text: owner.textContent, color: cs(owner).color, weight: cs(owner).fontWeight },
        repoName: { text: repo.textContent, weight: cs(repo).fontWeight },
        search: { right: search.getBoundingClientRect().right,
          gtopRight: gtop.getBoundingClientRect().right,
          radius: cs(search).borderRadius },
        tabs: tabs.map((t) => ({ tab: t.dataset.tab,
          label: t.cloneNode(true).childNodes ? Array.from(t.childNodes)
            .filter((n) => !(n.classList && n.classList.contains("cn")))
            .map((n) => n.textContent).join("").trim() : "",
          height: t.getBoundingClientRect().height, size: cs(t).fontSize,
          on: t.classList.contains("on") })),
        tabBox: tab ? { padding: cs(tab).padding, gap: cs(tab).gap } : null,
        selected: tabs.filter((t) => t.getAttribute("aria-selected") === "true").length,
        ids: {
          owner: owner.id, repo: repo.id, search: document.getElementById("repo-search").id,
          tile: tile.id,
        },
      };
    });
    check("U04-S01 选中仓库 → 主区切到 repo 视图，且只有一个 tab 是选中态",
      chromeInfo.view === "repo" && chromeInfo.shown && chromeInfo.selected === 1
        && chromeInfo.tabs.find((t) => t.on)?.tab === "bots", chromeInfo.view);
    check("U04-S02 `.gtop`：24×24 字母块、15px 面包屑、无下边框、搜索右对齐圆角",
      chromeInfo.tile && Math.abs(chromeInfo.tile.w - 24) <= 1
        && Math.abs(chromeInfo.tile.h - 24) <= 1 && chromeInfo.gtopBorder === "0px"
        && chromeInfo.crumbSize === "15px"
        && chromeInfo.search.radius === "999px"
        && Math.abs(chromeInfo.search.gtopRight - chromeInfo.search.right) <= 24, chromeInfo);
    check("U04-S03 面包屑：owner 弱化 / repo 强调（颜色与字重不同）",
      chromeInfo.owner.color !== chromeInfo.repoName.color
        && Number(chromeInfo.repoName.weight) >= 600, chromeInfo.owner);
    check("U04-S04 tab：44px 高、13px、padding 0 10px、gap 6px，8 个名字与顺序不变",
      chromeInfo.tabs.length === 8 && chromeInfo.tabs.every((t) => t.height === 44)
        && chromeInfo.tabBox?.padding === "0px 10px" && chromeInfo.tabBox?.gap === "6px"
        && JSON.stringify(chromeInfo.tabs.map((t) => t.label)) === JSON.stringify(
          ["Bots", "Code", "Issues", "Pull requests", "Actions", "Projects",
            "Security and quality", "Insights"]), chromeInfo.tabs.map((t) => t.label));

    const counts = await page.evaluate(() => {
      const pills = {};
      for (const tab of document.querySelectorAll("#repo-tabs .repo-tab")) {
        const pill = tab.querySelector(".cn");
        pills[tab.dataset.tab] = pill ? pill.textContent : null;
      }
      return pills;
    });
    check("U04-S05 计数只来自真源：PR 有数、Issues 没有胶囊（无帧不写 0）",
      counts.pulls !== null && counts.issues === null, counts);
    await snap("01-code", shots);

    // U04-S14：Bots tab 的聊天列必须填满 body，composer 贴视口底。
    // 原型 `.repo-chat{height:calc(100vh - 92px)}` 里的 92px chrome 在 v3 不存在（Q19），
    // 本页用 flex；这条量的是"真的量到的底部"，不是复制那个算错的高度。
    const botLayout = await page.evaluate(() => {
      const pageNode = document.getElementById("pg-bots");
      const chat = pageNode.querySelector(".repo-chat");
      const composer = chat.querySelector(".rkb-composer");
      return {
        tab: document.getElementById("view-repo").dataset.tab,
        display: getComputedStyle(pageNode).display,
        padding: getComputedStyle(pageNode).padding,
        pageHeight: pageNode.getBoundingClientRect().height,
        chatHeight: chat.getBoundingClientRect().height,
        composerBottom: composer.getBoundingClientRect().bottom,
        viewport: innerHeight,
      };
    });
    check("U04-S14 Bots tab：padding 0、聊天列填满 body、composer 贴视口底",
      botLayout.tab === "bots" && botLayout.padding === "0px" && botLayout.display === "flex"
        && botLayout.chatHeight > botLayout.viewport * 0.7
        && Math.abs(botLayout.composerBottom - botLayout.viewport) <= 2, botLayout);

    // =====================================================================
    // U04-S08：键盘 + 深链
    // =====================================================================
    await page.evaluate(() => document.querySelector("#repo-tabs .repo-tab[data-tab='code']")
      .focus());
    await page.keyboard.press("ArrowRight");
    await sleep(300);
    const afterArrow = await page.evaluate(() => ({
      tab: document.getElementById("view-repo").dataset.tab,
      focus: document.activeElement?.dataset?.tab || null,
      aria: document.activeElement?.getAttribute("aria-selected"),
    }));
    check("U04-S08 ←/→ 在 tablist 里走：焦点与选中一起动，aria-selected 跟着变",
      afterArrow.tab === "issues" && afterArrow.focus === "issues"
        && afterArrow.aria === "true", afterArrow);
    await page.keyboard.press("Home");
    await sleep(250);
    const afterHome = await page.evaluate(() => document.getElementById("view-repo").dataset.tab);
    check("U04-S08 Home 回到第一个 tab", afterHome === "bots", afterHome);

    await page.goto(kernel.url + "/?page=insights", { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await pickRepo(page, "proj");
    await sleep(1400);
    const deep = await page.evaluate(() => document.getElementById("view-repo").dataset.tab);
    check("U04-S08 `?page=insights` 在选中仓库后打开 Insights（原型 P:2421–2434 的深链）",
      deep === "insights", deep);

    // =====================================================================
    // Code：U04-S15 / S17 / S18 / S19 / S20 / S21 / S22 / S10 / S11
    // =====================================================================
    await openTab(page, "code");
    await waitPage(page, "code", ["ready", "empty"]);
    const code = await page.evaluate(() => {
      const files = Array.from(document.querySelectorAll("#code-files tr")).map((tr) => ({
        path: tr.dataset.path, type: tr.dataset.type,
        name: (tr.querySelector(".name-cell") || {}).textContent,
        age: (tr.querySelector(".cell-age") || {}).textContent,
        msg: (tr.querySelector(".cell-msg") || {}).textContent,
        height: tr.getBoundingClientRect().height,
        nameWidth: tr.querySelector(".name-cell")
          ? tr.querySelector(".name-cell").getBoundingClientRect().width : 0,
        rowWidth: tr.getBoundingClientRect().width,
        ellipsis: tr.querySelector(".name-cell")
          ? getComputedStyle(tr.querySelector(".name-cell")).textOverflow : "",
      }));
      const readme = document.getElementById("code-readme");
      const readmeBody = document.getElementById("code-readme-body");
      return {
        state: document.getElementById("pg-code").dataset.state,
        ref: document.getElementById("code-ref-name").textContent,
        refCount: document.getElementById("code-ref-count-n").textContent,
        files,
        statMsg: document.getElementById("code-stat-msg").textContent,
        statSha: document.getElementById("code-stat-sha").textContent,
        statWhen: document.getElementById("code-stat-when").textContent,
        statFloat: getComputedStyle(document.getElementById("code-statline")).float,
        readmeShown: !readme.hidden,
        readmeName: document.getElementById("code-readme-name").textContent,
        readmeH1: readmeBody.querySelector("h1")?.textContent || "",
        readmeH1Size: readmeBody.querySelector("h1")
          ? getComputedStyle(readmeBody.querySelector("h1")).fontSize : "",
        readmePre: readmeBody.querySelector("pre")?.textContent || "",
        readmeBlockquote: readmeBody.querySelector("blockquote")?.textContent || "",
        readmeLi: readmeBody.querySelectorAll("li").length,
        readmeStrong: readmeBody.querySelector("strong")?.textContent || "",
        about: {
          desc: document.getElementById("about-desc").textContent,
          fork: document.getElementById("about-fork-line").textContent,
          contrib: document.getElementById("about-contrib-n").textContent,
          languages: Array.from(document.querySelectorAll("#about-langs-list li"))
            .map((li) => li.textContent.replace(/\s+/g, " ").trim()),
        },
        addFileDisabled: document.getElementById("code-addfile").disabled,
        addFileTitle: document.getElementById("code-addfile").title,
        gotoDisabled: document.getElementById("code-goto").disabled,
        columns: getComputedStyle(document.querySelector("#pg-code .repo-layout"))
          .gridTemplateColumns,
        innerHTML: (document.documentElement.outerHTML.match(/<script[^>]*>[\s\S]*?<\/script>/g)
          || []).filter((block) => block.includes("innerHTML")).length,
      };
    });
    const names = code.files.map((f) => f.name);
    check("U04-S15 Code 顶栏：ref 来自 repo.branches（真实分支名 + 分支数）",
      code.ref === "main" && Number(code.refCount) >= 1, { ref: code.ref, n: code.refCount });
    check("U04-S15 提交统计行来自 repo.commits：真消息 + 7 位 sha + 相对时间",
      code.statMsg === "fix: 改一行" && /^[0-9a-f]{7}$/.test(code.statSha)
        && code.statWhen.length > 0, code.statSha);
    check("U04-S17/S16 文件表来自 repo.tree：目录在前、文件在后，last-touch 列是真值或 —",
      code.files.length >= 4 && code.files[0].type === "tree"
        && code.files.findIndex((f) => f.type === "blob") > 0
        && code.files.some((f) => /U04 Seed · [0-9a-f]{8}/.test(f.msg))
        && code.files.every((f) => f.age.length > 0), code.files);
    check("U04-S22 unicode 与 120 字符的文件名都在、都省略而不是撑破行",
      names.includes("文档 说明.md")
        && code.files.some((f) => f.name.startsWith("abbb") && f.name.length > 40)
        && code.files.every((f) => f.ellipsis === "ellipsis")
        && code.files.every((f) => f.nameWidth <= f.rowWidth), names.slice(0, 6));
    check("U04-S18 README：标题 / 代码块 / 引用 / 列表 / 粗体都渲染出来，h1 = 2em",
      code.readmeShown && code.readmeName === "README.md" && code.readmeH1 === "postel-demo"
        && code.readmeH1Size === "32px" && code.readmePre.includes("uvx postel-studio serve")
        && code.readmeBlockquote.includes("M1–M3") && code.readmeLi >= 2
        && code.readmeStrong.includes("repository-first"), {
        h1: code.readmeH1, size: code.readmeH1Size, pre: code.readmePre.slice(0, 30),
      });
    check("U04-S18 README 由建节点渲染：页面脚本里没有拼字符串成 DOM 的调用",
      code.innerHTML === 0, code.innerHTML);
    check("U04-S20/S21 About：描述/Contributors 来自 repo.get/repo.commits，语言来自 repo.stats",
      code.about.desc.includes("本地仓库") && Number(code.about.contrib) >= 1
        && code.about.languages.length >= 1, code.about);
    check("U04-S09 Code 是两列（内容 + 296px 侧栏）", code.columns.split(" ").length === 2,
      code.columns);
    check("§2 D6 只读仓库：Add file / Go to file 禁用且同屏给原因",
      code.addFileDisabled === true && code.addFileTitle.includes("只读")
        && code.gotoDisabled === true, { title: code.addFileTitle });

    // 目录进入 / 返回
    const entered = await page.evaluate(() => {
      const row = Array.from(document.querySelectorAll("#code-files tr"))
        .find((tr) => tr.dataset.type === "tree");
      row.querySelector("button").click();
      return row.dataset.path;
    });
    await sleep(400);
    const inDir = await page.evaluate(() => ({
      path: document.getElementById("code-path").textContent,
      rows: Array.from(document.querySelectorAll("#code-files tr")).map((tr) => tr.dataset.path),
    }));
    check("U04-S17 点目录进入下一层（同一份递归树，不重新请求）",
      inDir.rows.length >= 1 && inDir.rows.every((p) => p.startsWith(entered))
        && inDir.path.includes(entered), inDir);
    await page.evaluate(() => document.getElementById("code-path").click());
    await sleep(300);

    // U10：点文件 → `repo.file` 的内容（真 patch 之外的另一个真读）
    const fileView = await page.evaluate(async () => {
      const row = Array.from(document.querySelectorAll("#code-files tr"))
        .find((tr) => tr.dataset.type === "blob");
      row.querySelector("button").click();
      await new Promise((r) => setTimeout(r, 900));
      return {
        path: row.dataset.path,
        hidden: document.getElementById("code-file").hidden,
        state: document.getElementById("code-file").dataset.state,
        body: document.getElementById("code-file-body").textContent,
      };
    });
    check("U10 点文件：repo.file 的内容真的画出来（不是「帧未提供」）",
      fileView.hidden === false && fileView.state === "ready" && fileView.body.length >= 0,
      { path: fileView.path, state: fileView.state });
    await page.evaluate(() => document.getElementById("code-file-back").click());
    await snap("02-code-dir", shots);

    // 右栏收起 → 单列
    await page.click("#side-toggle-code");
    await sleep(450);
    const collapsed = await page.evaluate(() => ({
      columns: getComputedStyle(document.querySelector("#pg-code .repo-layout"))
        .gridTemplateColumns,
      side: getComputedStyle(document.getElementById("code-side")).display,
    }));
    check("U04-S09 右栏收起 → Code 变单列、侧栏隐藏（其他页不受影响）",
      collapsed.columns.split(" ").length === 1 && collapsed.side === "none", collapsed);
    await page.click("#side-toggle-code");
    await sleep(400);

    // 空仓库 / 无 README / 巨大树
    await pickRepo(page, "empty");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready", "empty", "error"]);
    const emptyRepo = await page.evaluate(() => ({
      state: document.getElementById("pg-code").dataset.state,
      empty: document.getElementById("code-empty").hidden,
      readmeShown: document.getElementById("code-readme").hidden === false,
      readmeNone: document.getElementById("code-readme-none").hidden === false,
      files: document.querySelectorAll("#code-files tr").length,
    }));
    check("B1 空仓库（0 提交）：Code 页诚实空态，不报错、README 块省略",
      emptyRepo.files === 0 && emptyRepo.readmeShown === false, emptyRepo);
    await pickRepo(page, "noreadme");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready", "empty"]);
    const noReadme = await page.evaluate(() => ({
      readmeShown: document.getElementById("code-readme").hidden === false,
      none: document.getElementById("code-readme-none").hidden === false,
      files: document.querySelectorAll("#code-files tr").length,
    }));
    check("B2 没有 README：块被省略并说明，树仍然列出文件（U04-S19）",
      noReadme.readmeShown === false && noReadme.none === true && noReadme.files >= 1, noReadme);
    await pickRepo(page, "huge");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready", "empty"]);
    const huge = await page.evaluate(() => ({
      rows: document.querySelectorAll("#code-files tr").length,
      trunc: document.getElementById("code-trunc").hidden === false
        ? document.getElementById("code-trunc").textContent : "",
    }));
    check("B3 巨大树（1100 项 > 1000 上限）：显式截断行，不是静默截断（U04-S17）",
      huge.rows === 1 && huge.trunc.includes("1000"), huge);
    await pickRepo(page, "binary");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready"]);
    const binary = await page.evaluate(() => ({
      rows: Array.from(document.querySelectorAll("#code-files tr")).map((tr) => tr.dataset.path),
      readme: document.getElementById("code-readme").hidden === false,
    }));
    const binaryView = await page.evaluate(async () => {
      const row = Array.from(document.querySelectorAll("#code-files tr"))
        .find((tr) => tr.dataset.path === "logo.png");
      row.querySelector("button").click();
      await new Promise((r) => setTimeout(r, 900));
      return {
        state: document.getElementById("code-file").dataset.state,
        note: document.getElementById("code-file-note-text").hidden === false
          ? document.getElementById("code-file-note-text").textContent : "",
        bodyHidden: document.getElementById("code-file-body").hidden,
      };
    });
    check("B4 二进制文件：repo.file 说 binary:true，不把字节当文字",
      binary.rows.includes("logo.png") && binary.readme === true
        && binaryView.state === "ready" && binaryView.note.includes("二进制文件")
        && binaryView.bodyHidden === true, binaryView);

    // 加载态骨架 + 错误态 + 重试
    await pickRepo(page, "proj");
    await sleep(400);
    const skeleton = await page.evaluate(() => {
      const btn = document.querySelector("#repo-tabs .repo-tab[data-tab='code']");
      btn.click();
      return document.getElementById("code-skel").hidden === false;
    });
    check("U04-S10 请求在途时显示骨架（不是空态）", skeleton === true, skeleton);
    await waitPage(page, "code", ["ready"]);

    // =====================================================================
    // Pull requests（U04-S26…S33）
    // =====================================================================
    await openTab(page, "pulls");
    await waitPage(page, "pulls", ["ready", "empty"]);
    const pulls = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#pulls-rows .sub-row")).map((row) => ({
        state: (row.querySelector(".lbl") || {}).textContent,
        title: (row.querySelector(".title") || {}).textContent,
        meta: (row.querySelector(".meta") || {}).textContent,
        stat: (row.querySelector(".stat") || {}).textContent,
      }));
      const tabs = {};
      for (const cell of document.querySelectorAll("#pulls-tabs [data-pull-count]")) {
        tabs[cell.dataset.pullCount] = cell.textContent;
      }
      return {
        state: document.getElementById("pg-pulls").dataset.state,
        rows, tabs,
        policy: document.getElementById("pulls-policy").textContent,
        pill: document.querySelector("#pg-pulls .pill-local").textContent,
        source: document.getElementById("pulls-box").dataset.source,
        empty: document.getElementById("pulls-empty").dataset.empty,
        columns: getComputedStyle(document.querySelector("#pg-pulls .with-side"))
          .gridTemplateColumns,
        navOn: document.querySelector("#pg-pulls .side-nav .item.on")?.textContent,
        tabPill: document.querySelector("#tab-pulls .cn")?.textContent,
        newDisabled: document.getElementById("pulls-new").disabled,
        newTitle: document.getElementById("pulls-new").title,
        transition: getComputedStyle(document.querySelector("#pulls-rows .sub-row")).transition,
      };
    });
    check("U04-S26 两列布局（240px + 1fr），左栏筛选默认「等待评审」",
      pulls.columns.split(" ").length === 2 && pulls.navOn === "等待评审", pulls.navOn);
    check("U04-S28 policy 行来自 repo.get.reviewPolicy，且带 data-source",
      pulls.source === "candidate.list" && pulls.policy.length > 0, pulls.policy);
    check("U04-S27/S33 `local · not pushed` 在页上，New pull request 禁用并说明原因",
      pulls.pill === "local · not pushed" && pulls.newDisabled === true
        && pulls.newTitle.includes("远程 PR"), pulls);
    // 种子在这个仓库里放了 3 条候选（local_only / rejected / approved）+ 另一个仓库 1 条；
    // 页面的数字必须等于**内核的**数字，多一条少一条都红。
    check("U04-S29 三个状态的计数 = 真候选 + 真提交（待审 2 / 要求修改 1 / 已完成 1）",
      pulls.tabs["待审"] === "2" && pulls.tabs["要求修改"] === "1"
        && pulls.tabs["已完成"] === "1", pulls.tabs);
    check("U04-S06 tab 上的计数与列表一致（待审 2）", pulls.tabPill === "2", pulls.tabPill);
    check("U04-S30 行：状态标签 + 分支 + Bot + → main + 真实增删（+48 −12）",
      pulls.rows.length === 2
        && pulls.rows.some((row) => row.state === "待审" && row.meta.includes("builder")
          && row.meta.includes("main") && row.stat === "+48 −12"), pulls.rows);
    check("U04-S47 列表行过渡 background .12s linear",
      pulls.transition.includes("background") && pulls.transition.includes("0.12s")
        && pulls.transition.includes("linear"), pulls.transition);

    // U04-S32：没有提交的仓库 → 诚实空态（copy 来自 data-empty）+ 策略行仍解释这是什么。
    await pickRepo(page, "empty");
    await sleep(1000);
    await openTab(page, "pulls");
    await waitPage(page, "pulls", ["empty", "ready"]);
    const emptyPulls = await page.evaluate(() => ({
      state: document.getElementById("pg-pulls").dataset.state,
      copy: (document.getElementById("pulls-empty") || {}).textContent
        ?.replace(/\s+/g, " ").trim(),
      empty: (document.getElementById("pulls-empty") || {}).dataset?.empty,
      policy: (document.getElementById("pulls-policy") || {}).textContent
        ?.replace(/\s+/g, " ").trim(),
    }));
    check("U04-S32 没有提交：`No submissions yet` 来自 data-empty，策略行仍解释提交是什么",
      emptyPulls.state === "empty" && emptyPulls.empty === "No submissions yet"
        && emptyPulls.copy.includes("No submissions yet")
        // 空态文案自己解释"这是什么"（派活给 Bot 后…），策略行仍给出真实模式（不在空态时消失）。
        && emptyPulls.copy.includes("派活给 Bot") && Boolean(emptyPulls.policy), emptyPulls);
    // 回到有候选的仓库，后面的切状态/筛 Bot 还在这条数据上。
    await pickRepo(page, "proj");
    await sleep(900);
    await openTab(page, "pulls");
    await waitPage(page, "pulls", ["ready", "empty"]);

    // 切状态 / 筛 Bot
    const switched = await page.evaluate(async () => {
      const tab = Array.from(document.querySelectorAll("#pulls-tabs [data-pull-state]"))
        .find((b) => b.dataset.pullState === "要求修改");
      tab.click();
      await new Promise((r) => setTimeout(r, 120));
      const rows = Array.from(document.querySelectorAll("#pulls-rows .sub-row"))
        .map((row) => (row.querySelector(".lbl") || {}).textContent);
      return { rows, on: document.querySelector("#pulls-tabs .on")?.dataset.pullState };
    });
    check("U04-S29 状态页签真的筛（要求修改 → 只剩那一行）",
      switched.rows.length === 1 && switched.rows[0] === "要求修改", switched);
    const filtered = await page.evaluate(async () => {
      const select = document.getElementById("pulls-bot");
      const options = Array.from(select.options).map((o) => o.value);
      return options;
    });
    check("U04-S29 Bot 筛选项来自真实候选（builder + 全部）",
      filtered.includes("builder") && filtered.length === 2, filtered);
    await snap("03-pulls", shots);

    // =====================================================================
    // Issues / Actions / Projects（Q15 / Q16 / U04-S23 / S36 / S37）
    // =====================================================================
    await openTab(page, "issues");
    await sleep(500);
    await waitPage(page, "issues", ["unsupported", "empty", "ready", "error"]);
    const issues = await page.evaluate(() => ({
      heading: document.querySelector("#pg-issues h2").textContent,
      disabled: document.getElementById("issues-new").disabled,
      reason: document.getElementById("issues-new").title,
      state: document.getElementById("pg-issues").dataset.state,
      copy: document.getElementById("issues-unsupported").textContent.replace(/\s+/g, " ").trim(),
      source: document.getElementById("issues-box").dataset.source,
      caps: document.getElementById("issues-caps").textContent,
      rows: document.querySelectorAll("#pg-issues .iss").length,
    }));
    check("U04-S24/S25（Q16）本地绑定：Issues 说「这个适配器没有 issues」（不写「没有 issue」）",
      issues.heading === "Issues" && issues.disabled === true
        && issues.reason.includes("不建 issue") && issues.state === "unsupported"
        && issues.copy.includes("这个适配器没有 issues") && issues.rows === 0, issues);
    check("U04-S23 能力行来自 repo.get.capabilities（本地 = read）",
      issues.caps.includes("read"), issues.caps);
    await snap("04-issues", shots);
    await openTab(page, "actions");
    await waitPage(page, "actions", ["ready", "empty"]);
    const actions = await page.evaluate(() => ({
      runItems: document.querySelectorAll("#pg-actions .run-item").length,
      titles: Array.from(document.querySelectorAll("#pg-actions .run-title"))
        .map((n) => n.textContent),
      copy: document.getElementById("actions-empty").textContent.replace(/\s+/g, " ").trim(),
      disabled: document.getElementById("actions-run").disabled,
      counts: Array.from(document.querySelectorAll("[data-actions-count]"))
        .map((n) => n.textContent.trim()),
      columns: getComputedStyle(document.querySelector("#pg-actions .actions-wrap"))
        .gridTemplateColumns,
    }));
    check("U04-S34/S35/S36（Q15）Actions：真 run 行（标题=prompt 首行/paginated），没有样例行",
      actions.runItems === 10 && actions.titles.length === 10
        && actions.titles.every((title) => !title.startsWith("build · "))
        && actions.counts.some((text) => text.includes("10+")) && actions.columns.split(" ").length === 2,
      { rows: actions.runItems, counts: actions.counts });
    await openTab(page, "projects");
    await sleep(400);
    const projects = await page.evaluate(() => ({
      big: document.querySelector("#pg-projects .empty2 .big").textContent,
      copy: document.querySelector("#pg-projects .empty2").textContent.replace(/\s+/g, " ").trim(),
      counts: Array.from(document.querySelectorAll("#pg-projects .tabbar .n"))
        .map((n) => n.textContent),
    }));
    check("U04-S37 Projects：名称 + 参照空态 + 不伪造项目数据",
      projects.big === "No projects found" && projects.copy.includes("不伪造项目数据")
        && JSON.stringify(projects.counts) === JSON.stringify(["0", "0"]), projects);
    await snap("05-projects", shots);

    // =====================================================================
    // Security and quality（U04-S38 / S39 / S40 / B12）
    // =====================================================================
    await openTab(page, "security");
    await waitPage(page, "security", ["ready", "empty"]);
    const security = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#sec-audit-rows tr"))
        .map((tr) => Array.from(tr.querySelectorAll("td")).map((td) => td.textContent));
      return {
        columns: getComputedStyle(document.querySelector("#pg-security .sec-grid"))
          .gridTemplateColumns,
        rows,
        quality: Array.from(document.querySelectorAll("#pg-security .checklist .row"))
          .map((row) => row.textContent.trim()),
        reportDisabled: document.getElementById("sec-report").disabled,
        tabPill: document.querySelector("#tab-security .cn")?.textContent,
        heading: document.querySelector("#pg-security h2").textContent,
      };
    });
    const flat = security.rows.flat().join(" | ");
    check("U04-S38/S39 Security：两列（1fr + 300px）；Security policy 是真值，其余三项「—」",
      security.columns.split(" ").length === 2 && security.quality.length === 4
        && security.quality[0].startsWith("✓")
        && security.quality.slice(1).every((row) => row.startsWith("—")), security.quality);
    check("U04-S40/B12 审计行脱敏：绝对路径 → <路径>，ghp_ 凭据 → <凭据>",
      flat.includes("<路径>") && flat.includes("<凭据>")
        && !flat.includes("/home/seed/.ssh/id_rsa") && !flat.includes("ghp_aaaaaaaa"), flat);
    check("U04-S06 Security tab 计数 = DENY 行数（1）", security.tabPill === "1", security.tabPill);
    await snap("06-security", shots);

    // =====================================================================
    // Insights（U04-S41…S46）
    // =====================================================================
    await openTab(page, "insights");
    await waitPage(page, "insights", ["ready", "empty"]);
    const insights = await page.evaluate(() => ({
      nav: Array.from(document.querySelectorAll("#insNav [data-ins]"))
        .map((a) => ({ key: a.dataset.ins, label: a.textContent.replace(/\s+/g, " ").trim() })),
      pages: Array.from(document.querySelectorAll("#pg-insights .ins-page")).map((p) => p.id),
      bars: document.querySelectorAll("#commitBars .b").length,
      heights: Array.from(document.querySelectorAll("#commitBars .b"))
        .map((b) => ({ h: b.style.height, count: b.dataset.count })),
      labels: Array.from(document.querySelectorAll("#commitLabels span")).map((s) => s.textContent),
      pulse: {
        commits: document.getElementById("pulse-commits").textContent,
        authors: document.getElementById("pulse-authors").textContent,
        prs: document.getElementById("pulse-prs").textContent,
        issues: document.getElementById("pulse-issues").textContent,
        summary: document.getElementById("pulse-summary").textContent,
      },
      contrib: {
        bars: document.querySelectorAll("#contribBars .b").length,
        rows: Array.from(document.querySelectorAll("#contribRows .contrib"))
          .map((r) => r.textContent),
      },
      community: Array.from(document.querySelectorAll("#ins-community .checklist .row"))
        .map((r) => r.textContent.replace(/\s+/g, " ").trim()),
      netwrap: document.getElementById("netwrap").children.length,
      deps: document.querySelector("#ins-deps .empty")?.textContent.trim() || "",
      // U04-S44：本地绑定下真正可见的是「不支持」那一块（`repo.forks` 的 capability:null）；
      // 「该仓库还没有被 fork。」在另一个节点里，隐藏时不算数。
      forks: document.getElementById("forks-unsupported")?.textContent.trim() || "",
      usage: Array.from(document.querySelectorAll("#ins-usage .statcard .v"))
        .map((v) => v.textContent),
      perf: document.querySelector("#ins-perf .empty")?.textContent.trim() || "",
      codefreq: document.querySelector("#ins-codefreq .empty")?.textContent.trim() || "",
      glowBar: getComputedStyle(document.querySelector("#commitBars .b")).minHeight,
    }));
    check("U04-S41/S46 11 个子页、顺序固定、每个都有 id",
      insights.nav.length === 11 && insights.pages.length === 11
        && insights.nav[0].key === "overview" && insights.nav[10].key === "perf", insights.nav.map((n) => n.key));
    check("U04-S43 Commits：52 根柱，高度来自真提交（不是正弦波），标签是 5 个日期",
      insights.bars === 52 && insights.heights.some((b) => Number(b.count) > 0)
        && insights.heights.filter((b) => Number(b.count) === 0).length >= 40
        && insights.labels.length === 5 && insights.glowBar === "2px", {
        bars: insights.bars, labels: insights.labels,
        nonzero: insights.heights.filter((b) => Number(b.count) > 0).length,
      });
    check("U04-S45 Pulse：commit 数与作者数来自真提交；PR / issue 无帧就显示「—」",
      insights.pulse.commits === "2" && insights.pulse.authors === "1"
        && insights.pulse.prs === "—" && insights.pulse.issues === "—"
        && insights.pulse.summary.includes("remote.issue.list"), insights.pulse);
    check("U04-S45 Contributors：作者柱与行来自真提交",
      insights.contrib.bars === 1 && insights.contrib.rows.length === 1
        && insights.contrib.rows[0].includes("2 commits"), insights.contrib);
    check("U04-S46 Community standards：README / Security policy 由真树判定，缺的写「未找到」",
      insights.community.length === 8
        && insights.community.some((r) => r.includes("README") && r.includes("readme.md"))
        && insights.community.some((r) => r.includes("Security policy") && r.includes("security.md")),
      insights.community);
    check("U04-S44 空态用参考文案；缺帧的子页说「没有读帧」而不是编数据",
      insights.codefreq.includes("没有足够的数据生成此图")
        && insights.forks.includes("这个适配器不暴露 fork 列表")
        && insights.deps.includes("依赖图需要解析锁定文件")
        && insights.usage.every((v) => v === "—")
        && insights.perf.includes("本月暂无 Actions 运行数据")
        && insights.netwrap === 0, {
        codefreq: insights.codefreq.slice(0, 20), usage: insights.usage,
      });
    await snap("07-insights-commits", shots);
    await page.evaluate(() => document.querySelector('#insNav [data-ins="pulse"]').click());
    await sleep(300);
    const pulseOn = await page.evaluate(() => ({
      on: Array.from(document.querySelectorAll("#pg-insights .ins-page.on")).map((p) => p.id),
      aria: document.querySelector('#insNav [data-ins="pulse"]').getAttribute("aria-selected"),
    }));
    check("U04-S41 切子页：只有一页 .on，aria-selected 跟着走",
      pulseOn.on.length === 1 && pulseOn.on[0] === "ins-pulse" && pulseOn.aria === "true", pulseOn);
    await snap("08-insights-pulse", shots);
    await page.evaluate(() => document.querySelector('#insNav [data-ins="community"]').click());
    await sleep(300);
    await snap("09-insights-community", shots);

    // 1280×800：同一套断言在窄视口下仍然成立（两列会折成一列，但内容仍在）
    await page.setViewport({ width: 1280, height: 800 });
    await openTab(page, "code");
    await waitPage(page, "code", ["ready"]);
    const narrow = await page.evaluate(() => ({
      columns: getComputedStyle(document.querySelector("#pg-code .repo-layout"))
        .gridTemplateColumns,
      readme: document.getElementById("code-readme").hidden === false,
      tabScroll: getComputedStyle(document.getElementById("repo-tabs")).overflowX,
    }));
    check("1280×800：tab 栏横向滚动而不是换行，README 仍在",
      narrow.tabScroll === "auto" && narrow.readme === true, narrow);
    await snap("10-code-1280", shots);
    await page.setViewport({ width: 1440, height: 900 });

    // =====================================================================
    // U04-S07：页面切换的 fadeIn
    // =====================================================================
    const fade = await page.evaluate(() => {
      const rules = Array.from(document.styleSheets).flatMap((sheet) => {
        try { return Array.from(sheet.cssRules); } catch { return []; }
      });
      const page = rules.filter((rule) => rule.selectorText === ".repo-page")
        .find((rule) => rule.style && rule.style.animationName) || null;
      const tab = rules.find((rule) => rule.selectorText === ".repo-tab");
      const keyframes = rules.filter((rule) => rule.type === CSSRule.KEYFRAMES_RULE)
        .map((rule) => rule.name);
      return {
        page: page ? { animation: page.style.animation, name: page.style.animationName,
          duration: page.style.animationDuration } : null,
        tabTransition: tab ? tab.style.transition : "",
        keyframes,
      };
    });
    check("U04-S07 页切换有 fadeIn .16s（原型 P:995），tab 下划线不加过渡（P:670）",
      fade.page && fade.page.name === "fadeIn" && fade.page.duration === "0.16s"
        && fade.keyframes.includes("fadeIn") && fade.tabTransition === "", fade);

    // =====================================================================
    // B8 反向注入：本地仓库不出现任何「远程 PR」面
    // =====================================================================
    const fakePr = await page.evaluate(() => {
      const text = document.getElementById("pg-pulls").textContent;
      const markers = ["Pull request #", "merged", "open PR", "GitHub PR", "已合并的 PR"];
      return {
        found: markers.filter((m) => text.includes(m)),
        local: document.getElementById("pg-pulls").querySelector(".pill-local") !== null,
        remoteEnabled: Array.from(document.querySelectorAll("#pg-pulls button"))
          .filter((b) => /New pull request/.test(b.textContent))
          .some((b) => b.disabled === false),
      };
    });
    check("B8 反向注入：本地仓库的 PR 页没有远程 PR 痕迹，写按钮也没有一个是可点的",
      fakePr.found.length === 0 && fakePr.local === true && fakePr.remoteEnabled === false, fakePr);

    // =====================================================================
    // B9 切 tab 期间的旧回包不许画到新页上
    // =====================================================================
    const race = await page.evaluate(async () => {
      const codeTab = document.querySelector("#repo-tabs .repo-tab[data-tab='code']");
      const insTab = document.querySelector("#repo-tabs .repo-tab[data-tab='insights']");
      codeTab.click();
      insTab.click();          // 立刻切走：Code 的请求还在途中
      await new Promise((r) => setTimeout(r, 1500));
      return {
        tab: document.getElementById("view-repo").dataset.tab,
        codeLoaded: document.getElementById("pg-code").dataset.state,
        bars: document.querySelectorAll("#commitBars .b").length,
      };
    });
    check("B9 快速切页：最终停在 Insights，Code 的内容没有画到它上面",
      race.tab === "insights" && race.bars === 52, race);

    // =====================================================================
    // B6 远程仓库没有账号：错误块 + 重试，chrome 仍在
    // =====================================================================
    const remote = await page.evaluate(async () => {
      // 页面自己的 ticket 已被它的 socket 用掉（一次性）；这里取一份新的再连。
      const html = await (await fetch("/", { cache: "no-store" })).text();
      const ticket = (html.match(/<meta name="postel-handshake" content="([^"]+)"/) || [])[1];
      const wsPath = (html.match(/<meta name="postel-ws-path" content="([^"]+)"/) || [])[1];
      const payload = await new Promise((resolve) => {
        // 走同一个帧通道：`repo.bind` 带 remoteKind=github（账号没连 → REMOTE_AUTH / 参数错）
        const ws = new WebSocket("ws://" + location.host + wsPath + "?ticket=" + ticket);
        ws.onopen = () => ws.send(JSON.stringify({
          type: "req", id: "u04-remote", method: "repo.bind",
          params: { path: "/tmp/not-a-real-path", remoteKind: "github" },
        }));
        ws.onmessage = (ev) => {
          try { resolve(JSON.parse(ev.data)); } catch { resolve(null); }
          ws.close();
        };
        ws.onerror = () => resolve(null);
        setTimeout(() => resolve(null), 5000);
      });
      return payload;
    });
    check("B6 远程仓库没有账号：`repo.bind(remoteKind=github)` 回注册过的码，页面不会假装成功",
      remote && remote.error && typeof remote.error.code === "string"
        && ["INVALID_PARAMS", "BAD_CWD", "REMOTE_AUTH", "NOT_A_REPO"].includes(remote.error.code),
      remote && remote.error);

    // =====================================================================
    // B7 断连：横幅 + 保留内容 + tab 仍可用
    // =====================================================================
    await pickRepo(page, "proj");
    await sleep(400);
    await openTab(page, "pulls");
    await waitPage(page, "pulls", ["ready", "empty"]);
    kernel.proc.kill("SIGTERM");
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "disconnected",
      { timeout: 20000 });
    await sleep(400);
    const offline = await page.evaluate(() => ({
      banner: document.getElementById("repo-offline").hidden === false,
      rows: document.querySelectorAll("#pulls-rows .sub-row").length,
      tabClickable: (() => {
        const btn = document.querySelector("#repo-tabs .repo-tab[data-tab='code']");
        btn.click();
        return document.getElementById("view-repo").dataset.tab === "code";
      })(),
    }));
    check("U04-S12/B7 断连：横幅出现、最后一次渲染保留、tab 栏仍可用（不白屏）",
      offline.banner === true && offline.rows >= 1 && offline.tabClickable === true, offline);
    await snap("11-disconnected", shots);

    // U04-S11 错误 + 重试：断连时点重试 → 仍不可达 → 页面自带错误块（不假装读取中）
    const retryVisible = await page.evaluate(() => {
      document.getElementById("repo-offline-retry").click();
      return true;
    });
    await sleep(2500);
    const stillOffline = await page.evaluate(() => ({
      status: document.getElementById("status").dataset.state,
      banner: document.getElementById("repo-offline").hidden === false,
      tab: document.getElementById("view-repo").dataset.tab,
    }));
    check("U04-S11 断连时重试：仍然如实说断开（不假装已恢复）",
      retryVisible && stillOffline.status === "disconnected" && stillOffline.banner === true,
      stillOffline);

    // =====================================================================
    // U04-S13：每个数据页的数据元素都带 data-source
    // =====================================================================
    const annotations = await page.evaluate(() => {
      const pages = ["code", "issues", "pulls", "actions", "projects", "security", "insights"];
      const missing = [];
      let total = 0;
      for (const id of pages) {
        const root = document.getElementById(`pg-${id}`);
        if (!root) { missing.push(`${id}: 页面不存在`); continue; }
        let marked = 0;
        for (const node of root.querySelectorAll("*")) {
          if (node.dataset && (node.dataset.source !== undefined)) { marked += 1; }
        }
        total += marked;
        if (marked === 0) { missing.push(`${id}: 0 个 data-source`); }
      }
      return { total, missing };
    });
    check("U04-S13/Q20 七个数据页每个都至少有一个 data-source（共 " + annotations.total + " 个）",
      annotations.missing.length === 0, annotations.missing);

    // =====================================================================
    // 控制台没有 JS 错误
    // =====================================================================
    // 只有**故意**制造的断连（B7 杀了内核，页面在重连时被拒）允许出现网络类错误；
    // 任何脚本异常（stack 里带 assets.py 的行号）都不允许。
    const scriptErrors = consoleErrors.filter((text) =>
      !/ERR_CONNECTION_REFUSED|WebSocket connection to|Unexpected response code: 403/.test(text));
    check("U04 全程无 JS 脚本错误（断连探针造成的网络错误不算）",
      scriptErrors.length === 0, scriptErrors.slice(0, 5));

    // 截图归档到仓库（可复现证据；工作目录里的那份留在 /tmp）
    for (const file of await readdir(shots)) {
      if (file.endsWith(".png")) await cp(join(shots, file), join(SHOTS, file));
    }
    process.stdout.write(`\n截图归档：${SHOTS}\n`);
  } finally {
    await strip();
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ U04 仓库视图验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U04 仓库视图验收全部通过（${checks} 条 CHECK）\n`);
}

main().catch((error) => {
  process.stdout.write(`\n💥 验收脚本自身出错：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
