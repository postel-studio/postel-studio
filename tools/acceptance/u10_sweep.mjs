#!/usr/bin/env node
/*
 * U10 验收：真 Chrome + 真内核 + 真仓库，跑「收尾波次」的十条行。
 *
 * 为什么不在 tests/ 里：pytest 没有浏览器（06-pitfalls T9）。`tests/test_u10_closing_sweep.py`
 * 证的是文本契约与真帧字段；这里证的是**浏览器里真的看得见**：Issues 的两种诚实状态、
 * Actions 的真 run 与分页、Code 的逐文件 last-touch 与有界窗口、单文件视图（文本/二进制/截断）、
 * About 的语言与 origin 链接（G2 的两半）、左栏收起跨刷新、断连行的原因 + 重连、PR 行 → 提交页。
 *
 * **不是项目依赖**：只需要本机已装的 puppeteer-core 与 Chrome；缺一样的就 SKIP 并 exit 0。
 *
 * 用法：node tools/acceptance/u10_sweep.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（`CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { cp, mkdir, mkdtemp, readdir, writeFile } from "node:fs/promises";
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
const SHOTS = shotsDir("u10");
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
    try { return require(name); } catch { /* 试下一个 */ }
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
    } catch { /* 试下一个 */ }
  }
  return null;
}

function skip(reason) {
  process.stdout.write(`SKIP 浏览器验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——本脚本只在本机有 Chrome + puppeteer-core 时运行。\n");
  process.exit(0);
}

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
    proc.on("exit", () => { clearTimeout(timer); done(); });
  });
}

async function seed(stateHome, work) {
  const { stdout } = await execFileP(PYTHON, [join(HERE, "u04_seed.py"), stateHome, work], {
    cwd: REPO_ROOT,
    timeout: 600000,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
  });
  return stdout.trim();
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

async function waitPage(page, tab, want) {
  try {
    await page.waitForFunction(
      (id, states) => states.includes(document.getElementById(`pg-${id}`)?.dataset.state),
      { timeout: 20000 }, tab, want);
  } catch { /* 断言会带着当时的 data-state 失败 */ }
  await sleep(200);
}

async function main() {
  const puppeteer = await findPuppeteer();
  if (!puppeteer) skip("找不到 puppeteer-core（npm 包，本机没装）");
  const chrome = await findChrome();
  if (!chrome) skip("找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）");
  if (!existsSync(CLI)) skip(`找不到 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  try { await execFileP(CLI, ["version"], { timeout: 20000 }); }
  catch { skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`); }

  const work = tmpRoot("postel-u10-acceptance-");
  const stateHome = join(work, "postel-home");
  const repoRoot = join(work, "repos");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(repoRoot, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}\n`);

  let kernel = await startKernel(stateHome);
  let browser = null;
  const strip = async () => {
    await stopProcess(kernel?.proc);
    if (browser) await browser.close();
  };
  try {
    await stopProcess(kernel.proc);
    await sleep(400);
    const seeded = await seed(stateHome, repoRoot);
    process.stdout.write(`种子：${seeded}\n`);
    const ids = Object.fromEntries(
      (seeded.match(/repos=(\S+)/)?.[1] || "").split(",").filter(Boolean)
        .map((pair) => pair.split(":")));
    const submissionId = (seeded.match(/submission=(\S+)/)?.[1] || "");
    kernel = await startKernel(stateHome);

    browser = await puppeteer.launch({
      executablePath: chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 180000,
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
    page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);

    // =====================================================================
    // U01a-S05：分组头的 `+` → bot.create{folderId} → .fcnt 不刷新就变
    // =====================================================================
    await page.evaluate(() => { window.__u10NoReload = true; });
    const folderCreate = await page.evaluate(async () => {
      const folder = document.querySelector(".bot-folder[data-rail-folder-id]");
      if (!folder) return { missing: true };
      const before = (folder.querySelector(".fcnt") || {}).textContent;
      const name = (folder.querySelector(".fn") || {}).textContent;
      folder.querySelector(".folder-add").click();
      await new Promise((r) => setTimeout(r, 400));
      const modal = document.getElementById("newbot-modal");
      const title = document.getElementById("newbot-title").textContent;
      const input = document.getElementById("nb-name");
      input.value = "filed-bot";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      await new Promise((r) => setTimeout(r, 80));
      document.getElementById("nb-create").click();
      await new Promise((r) => setTimeout(r, 1500));
      // 名册重读会**整份重建**左栏：文件夹节点是新的，必须重新按名字查一次。
      const fresh = Array.from(document.querySelectorAll(".bot-folder"))
        .find((box) => ((box.querySelector(".fn") || {}).textContent) === name) || null;
      const after = fresh ? (fresh.querySelector(".fcnt") || {}).textContent : "missing";
      return {
        missing: false,
        before, name, title,
        modalHidden: modal.hidden,
        after,
        rows: fresh ? Array.from(fresh.querySelectorAll(".folder-body .cbot .nm"))
          .map((n) => n.textContent) : [],
        noReload: window.__u10NoReload === true,
      };
    });
    check("U01a-S05 分组 `+` 打开新建弹窗（带目标分组）→ bot.create{folderId} → .fcnt 当场 +1，不刷新",
      folderCreate.missing === false && folderCreate.title.includes("新建 Bot")
        && folderCreate.title.includes(folderCreate.name)
        && folderCreate.modalHidden === true && folderCreate.after === "1"
        && folderCreate.rows.includes("filed-bot") && folderCreate.noReload === true,
      folderCreate);
    await snap("00-folder-create", shots);

    // =====================================================================
    // U04-S24 / S25：Issues 的诚实状态（本地 = 适配器没有；GitHub 无账号 = 读失败）
    // =====================================================================
    await pickRepo(page, "proj");
    await sleep(1200);
    await openTab(page, "issues");
    await waitPage(page, "issues", ["unsupported", "empty", "ready", "error"]);
    const localIssues = await page.evaluate(() => ({
      state: document.getElementById("pg-issues").dataset.state,
      copy: document.getElementById("issues-unsupported").textContent.replace(/\s+/g, " ").trim(),
      emptyHidden: document.getElementById("issues-empty").hidden,
      rows: document.querySelectorAll("#issues-rows .iss").length,
      pill: document.querySelector("#tab-issues .cn")?.textContent || null,
      source: document.getElementById("issues-box").dataset.source,
    }));
    check("U04-S24/S25 本地绑定：Issues 说「这个适配器没有 issues」，不是「没有 issues」",
      localIssues.state === "unsupported" && localIssues.copy.includes("这个适配器没有 issues")
        && localIssues.copy.includes("读不到") && localIssues.emptyHidden === true
        && localIssues.rows === 0, localIssues);
    check("U04-S05 本地 Issues 不写假计数（页长/能力都不是总数）", localIssues.pill === null,
      localIssues.pill);
    check("U04-S24 source 指向 D07 的帧（remote.issue.list）",
      localIssues.source === "remote.issue.list", localIssues.source);
    await snap("01-issues-local", shots);

    await pickRepo(page, "remote");
    await sleep(500);
    await openTab(page, "issues");
    await waitPage(page, "issues", ["error", "empty", "ready", "unsupported"]);
    const remoteIssues = await page.evaluate(() => ({
      state: document.getElementById("pg-issues").dataset.state,
      error: document.getElementById("issues-error").hidden === false
        ? document.getElementById("issues-error").textContent : "",
      retry: Boolean(document.querySelector("#issues-error button")),
      rows: document.querySelectorAll("#issues-rows .iss").length,
      pill: document.querySelector("#tab-issues .cn")?.textContent || null,
    }));
    check("U04-S24 GitHub 绑定无账号：Issues 是**读失败**（data-state=error + 重试），不是空态",
      remoteIssues.state === "error" && remoteIssues.error.includes("读取失败")
        && remoteIssues.retry === true && remoteIssues.rows === 0
        && remoteIssues.pill === null, remoteIssues);
    await snap("02-issues-remote-error", shots);

    // =====================================================================
    // U04-S35：Actions 的真 run（prompt 首行标题 / 状态 / 耗时 / 分页）
    // =====================================================================
    await pickRepo(page, "proj");
    await sleep(400);
    await openTab(page, "actions");
    await waitPage(page, "actions", ["ready", "empty"]);
    const actions = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#actions-rows .run-item")).map((row) => ({
        title: (row.querySelector(".run-title") || {}).textContent,
        meta: (row.querySelector(".run-meta") || {}).textContent.replace(/\s+/g, " ").trim(),
        state: Array.from(row.querySelectorAll(".st")).map((s) => s.textContent),
        dur: (row.querySelector(".dur") || {}).textContent,
      }));
      const counts = {};
      for (const node of document.querySelectorAll("[data-actions-count]")) {
        counts[node.dataset.actionsCount] = node.textContent.trim();
      }
      return {
        state: document.getElementById("pg-actions").dataset.state,
        rows, counts,
        total: document.getElementById("actions-wf-all").textContent,
        more: document.getElementById("actions-more").hidden === false,
        source: document.getElementById("actions-box").dataset.source,
      };
    });
    check("U04-S35 Actions 第一页 10 条真 run，标题 = prompt 首行（不是 build · subject）",
      actions.state === "ready" && actions.rows.length === 10
        && actions.rows[0].title === "seed: 修一行 README"
        && actions.rows.every((row) => !row.title.includes("第二行")
          && !row.title.startsWith("build · ")), actions.rows.slice(0, 2));
    check("U04-S35 行里有状态 / Bot / 时间 / 耗时（meta 四段齐全）",
      actions.rows[0].meta.includes("#u10t") && actions.rows[0].meta.includes("main")
        && actions.rows[0].meta.includes("builder") && /ms|s|m/.test(actions.rows[0].dur),
      actions.rows[0]);
    check("U04-S35 计数来自这一页的真数据：1 成功 / 1 失败 / 10+ 次运行",
      actions.counts.success === "✓ 5 success" && actions.counts.failure === "× 2 failure"
        && actions.counts.total === "10+ 次运行", actions.counts);
    check("U04-S35 还有下一页 → 「加载更多」可见；左栏 All runs 也是 10+",
      actions.more === true && actions.total === "10+", { more: actions.more, total: actions.total });
    check("U04-S35 source = task.list（没有 mock 行）", actions.source === "task.list",
      actions.source);
    await snap("03-actions-runs", shots);
    await page.evaluate(() => document.getElementById("actions-more").click());
    await sleep(900);
    const moreActions = await page.evaluate(() => ({
      rows: document.querySelectorAll("#actions-rows .run-item").length,
      moreHidden: document.getElementById("actions-more").hidden,
      total: Array.from(document.querySelectorAll("[data-actions-count]"))
        .find((n) => n.dataset.actionsCount === "total").textContent.trim(),
    }));
    check("U04-S35 点「加载更多」→ 全部 15 条在屏上、按钮收掉、总数不再是 10+",
      moreActions.rows === 15 && moreActions.moreHidden === true
        && moreActions.total === "15 次运行", moreActions);
    await snap("04-actions-more", shots);

    // =====================================================================
    // U04-S16：Code 的逐文件 last-touch + 有界窗口
    // =====================================================================
    await openTab(page, "code");
    await waitPage(page, "code", ["ready", "empty"]);
    const code = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#code-files tr")).map((tr) => ({
        path: tr.dataset.path, type: tr.dataset.type,
        msg: (tr.querySelector(".cell-msg") || {}).textContent,
        age: (tr.querySelector(".cell-age") || {}).textContent,
      }));
      const header = Array.from(document.querySelectorAll("#code-box thead th"))
        .map((th) => th.textContent.trim());
      return {
        state: document.getElementById("pg-code").dataset.state,
        header, rows,
        windowNote: document.getElementById("code-stats-window").hidden === false
          ? document.getElementById("code-stats-window").textContent : "",
        statsNote: document.getElementById("code-stats-note").hidden === false
          ? document.getElementById("code-stats-note").textContent : "",
        languages: {
          hidden: document.getElementById("about-langs-bar").hidden,
          list: Array.from(document.querySelectorAll("#about-langs-list li"))
            .map((li) => li.textContent.replace(/\s+/g, " ").trim()),
          note: document.getElementById("about-langs-note").hidden === false
            ? document.getElementById("about-langs-note").textContent : "",
        },
      };
    });
    check("U04-S16 三列表头：Name / Last commit / Last commit date（不是编出来的 message 列）",
      JSON.stringify(code.header) === JSON.stringify(["Name", "Last commit", "Last commit date"]),
      code.header);
    const fileRow = code.rows.find((row) => row.path === "README.md");
    check("U04-S16 README 行的 last-touch 来自 repo.stats（作者 + 短 sha + 日期）",
      fileRow && fileRow.msg.includes("U04 Seed") && /[0-9a-f]{8}/.test(fileRow.msg)
        && fileRow.age.length > 0 && fileRow.age !== "—", fileRow);
    check("U04-S21 Languages 来自 repo.stats：条形 + 图例（Python 在）",
      code.languages.hidden === false
        && code.languages.list.some((item) => item.includes("Python"))
        && code.languages.note === "", code.languages);
    check("U04-S16 浅仓库不显示截断窗口（窗口没被截断就不说）", code.windowNote === "",
      code.windowNote);

    // 单文件视图：文本 → 二进制 → 截断
    const opened = await page.evaluate(async () => {
      const row = Array.from(document.querySelectorAll("#code-files tr"))
        .find((tr) => tr.dataset.path === "README.md");
      row.querySelector("button").click();
      await new Promise((r) => setTimeout(r, 900));
      return {
        hidden: document.getElementById("code-file").hidden,
        state: document.getElementById("code-file").dataset.state,
        body: document.getElementById("code-file-body").textContent,
        sub: document.getElementById("code-file-sub").textContent,
      };
    });
    check("U10 单文件视图：点 README.md → repo.file 的内容真的画出来（不是说明文字）",
      opened.hidden === false && opened.state === "ready"
        && opened.body.includes("# postel-demo") && /B|KiB/.test(opened.sub),
      opened);
    await snap("05-file-view", shots);
    await page.evaluate(() => document.getElementById("code-file-back").click());
    await sleep(300);
    const backed = await page.evaluate(() => document.getElementById("code-file").hidden);
    check("U10 单文件视图：返回按钮回到文件列表", backed === true, backed);

    await pickRepo(page, "binary");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready"]);
    const binaryFile = await page.evaluate(async () => {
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
    check("U04-S44 单文件视图：二进制文件说 binary（不把字节当文字）",
      binaryFile.state === "ready" && binaryFile.note.includes("二进制文件")
        && binaryFile.bodyHidden === true, binaryFile);

    await pickRepo(page, "big");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready"]);
    const bigFile = await page.evaluate(async () => {
      const row = Array.from(document.querySelectorAll("#code-files tr"))
        .find((tr) => tr.dataset.path === "big.txt");
      row.querySelector("button").click();
      await new Promise((r) => setTimeout(r, 1400));
      return {
        state: document.getElementById("code-file").dataset.state,
        note: document.getElementById("code-file-note-text").hidden === false
          ? document.getElementById("code-file-note-text").textContent : "",
        bodyLen: document.getElementById("code-file-body").textContent.length,
      };
    });
    check("U04-S44 单文件视图：超过 1 MiB 截断并说明（truncated:true）",
      bigFile.state === "ready" && bigFile.note.includes("1 MiB")
        && bigFile.note.includes("truncated:true") && bigFile.bodyLen > 0, bigFile);

    // 有界窗口：deep 仓库 205 个提交，窗口 200 → 页面说出来
    await pickRepo(page, "deep");
    await sleep(500);
    await openTab(page, "code");
    await waitPage(page, "code", ["ready"]);
    const deep = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#code-files tr")).map((tr) => ({
        path: tr.dataset.path,
        msg: (tr.querySelector(".cell-msg") || {}).textContent,
      }));
      return {
        windowNote: document.getElementById("code-stats-window").hidden === false
          ? document.getElementById("code-stats-window").textContent : "",
        oldOnly: rows.find((row) => row.path === "old-only.txt"),
        readme: rows.find((row) => row.path === "README.md"),
      };
    });
    check("U04-S16 有界窗口被截断时如实写出窗口（200 / window.truncated:true）",
      deep.windowNote.includes("200") && deep.windowNote.includes("window.truncated:true"),
      deep.windowNote);
    check("U04-S16 窗口外的路径显示 —（不是「没有改动」）",
      deep.oldOnly && deep.oldOnly.msg === "—" && deep.readme
        && deep.readme.msg.includes("U04 Seed"), { old: deep.oldOnly, readme: deep.readme });
    await snap("06-code-last-touch", shots);

    // =====================================================================
    // G2 / Q02：origin 链接只对有 scheme 的地址成立
    // =====================================================================
    const origins = {};
    for (const [repoName, key] of [["hostile", "hostile"], ["https", "https"],
      ["localpath", "localpath"]]) {
      await pickRepo(page, repoName);
      await sleep(400);
      await openTab(page, "code");
      await waitPage(page, "code", ["ready", "empty"]);
      origins[key] = await page.evaluate(() => {
        const link = document.getElementById("about-link");
        const row = document.getElementById("about-link-row");
        return {
          hidden: row.hidden,
          text: link.textContent,
          href: link.getAttribute("href"),
          title: link.title,
        };
      });
    }
    check("G2 javascript: origin 永远不是可点的 href（纯文本 + 说明）",
      origins.hostile.href === null && origins.hostile.text.includes("javascript:")
        && origins.hostile.title.includes("不是可打开的地址"), origins.hostile);
    check("G2 合法 https origin 仍然是链接（href 原样）",
      origins.https.href === "https://github.com/octo/demo.git", origins.https);
    check("G2 本地路径 origin 不生成 href（只认可打开的 scheme），但文字还在",
      origins.localpath.href === null && origins.localpath.text.includes("/tmp/postel-origin"),
      origins.localpath);
    await snap("07-origin-sinks", shots);

    // =====================================================================
    // U04-S38/S39：SECURITY.md 与 Security policy 来自 repo.file
    // =====================================================================
    await pickRepo(page, "proj");
    await sleep(500);
    await openTab(page, "security");
    await waitPage(page, "security", ["ready", "empty"]);
    const security = await page.evaluate(() => ({
      policy: document.getElementById("sec-policy-body").textContent,
      noteHidden: document.getElementById("sec-policy-note").hidden,
      quality: document.getElementById("sec-q-policy").textContent,
      qualityClass: document.getElementById("sec-q-policy").className,
    }));
    check("U04-S38 SECURITY.md 真的从 repo.file 渲染（policy 正文 + 质量行 ✓）",
      security.policy.includes("security@example.invalid") && security.noteHidden === true
        && security.quality === "✓" && security.qualityClass === "ok", security);
    await snap("08-security-policy", shots);

    // =====================================================================
    // U04-S44：forks 的三种状态。这里选的是**本地**绑定：`capability: null`，
    // 所以页面只能说「这个适配器不暴露 fork 列表」，绝不能说「该仓库还没有被 fork」。
    // =====================================================================
    await openTab(page, "insights");
    await waitPage(page, "insights", ["ready", "empty"]);
    await page.evaluate(() => document.querySelector('#insNav [data-ins="forks"]').click());
    // `repo.forks` 是独立的一次读：等它落地（data-state 离开 idle），不靠固定 sleep。
    await page.waitForFunction(
      () => document.getElementById("forks-box").dataset.state !== "idle",
      { timeout: 10000 });
    const forks = await page.evaluate(() => {
      const box = document.getElementById("forks-box");
      return {
        state: box.dataset.state,
        text: box.textContent.replace(/\s+/g, " ").trim(),
        emptyHidden: document.getElementById("forks-empty").hidden,
        unsupportedHidden: document.getElementById("forks-unsupported").hidden,
        rows: document.querySelectorAll("#fork-rows .sub-row").length,
        sub: document.getElementById("forks-sub").textContent,
      };
    });
    check("U04-S44 Forks：本地绑定说「这个适配器不暴露 fork 列表」并指名 G08 / forks_read",
      forks.state === "unsupported"
        && forks.text.includes("这个适配器不暴露 fork 列表")
        && forks.text.includes("G08") && forks.text.includes("forks_read")
        && forks.text.includes("listForks")
        && forks.unsupportedHidden === false && forks.emptyHidden === true
        && forks.rows === 0, forks);
    await snap("09-forks", shots);

    // =====================================================================
    // U04-S31：PR 行 → 提交页 → 返回
    // =====================================================================
    await openTab(page, "pulls");
    await waitPage(page, "pulls", ["ready", "empty"]);
    const entry = await page.evaluate(async () => {
      const row = document.querySelector("#pulls-rows .sub-row[data-submission]");
      if (!row) return { missing: true };
      row.click();
      await new Promise((r) => setTimeout(r, 1200));
      return {
        missing: false,
        tab: document.getElementById("view-repo").dataset.tab,
        shown: getComputedStyle(document.getElementById("pg-submission")).display !== "none",
        title: document.getElementById("sub-title").textContent,
        no: document.getElementById("sub-no").textContent,
      };
    });
    check("U04-S31 PR 列表的真实提交行打开提交页（U05 的页面，不是死行）",
      entry.missing === false && entry.shown === true && entry.tab === "submission"
        && entry.title.length > 0, entry);
    await snap("10-submission-entry", shots);
    const back = await page.evaluate(async () => {
      document.getElementById("sub-back").click();
      await new Promise((r) => setTimeout(r, 500));
      return document.getElementById("view-repo").dataset.tab;
    });
    check("U04-S31 返回链接回到 Pull requests（PR tab 是 back target）", back === "pulls", back);

    // =====================================================================
    // U01a-S21：断连行（原因 + 重连）；U01a-S23：左栏收起跨刷新
    // =====================================================================
    // 收起 / 持久化先做（断连会清空行，收起检查不依赖行）
    const collapse = await page.evaluate(async () => {
      const toggle = document.getElementById("rail-collapse");
      const before = {
        collapsed: document.body.classList.contains("collapsed"),
        width: document.getElementById("rail").getBoundingClientRect().width,
        expanded: toggle.getAttribute("aria-expanded"),
        stored: window.localStorage.getItem("postel.rail.collapsed"),
      };
      toggle.click();
      await new Promise((r) => setTimeout(r, 400));
      return {
        before,
        after: {
          collapsed: document.body.classList.contains("collapsed"),
          width: document.getElementById("rail").getBoundingClientRect().width,
          expanded: toggle.getAttribute("aria-expanded"),
          stored: window.localStorage.getItem("postel.rail.collapsed"),
          label: toggle.getAttribute("aria-label"),
        },
      };
    });
    check("U01a-S23 收起左栏 → --rail-min 64px、aria-expanded 翻转、状态落 localStorage",
      collapse.before.collapsed === false && collapse.after.collapsed === true
        && Math.abs(collapse.after.width - 64) <= 1 && collapse.after.expanded === "false"
        && collapse.after.stored === "1" && collapse.after.label === "展开左栏",
      collapse.after);
    await snap("11-rail-collapsed", shots);
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitConnected(page);
    const collapsedAfterReload = await page.evaluate(() => ({
      collapsed: document.body.classList.contains("collapsed"),
      width: document.getElementById("rail").getBoundingClientRect().width,
      expanded: document.getElementById("rail-collapse").getAttribute("aria-expanded"),
    }));
    check("U01a-S23 刷新后仍然收起（持久化真的生效）",
      collapsedAfterReload.collapsed === true
        && Math.abs(collapsedAfterReload.width - 64) <= 1
        && collapsedAfterReload.expanded === "false", collapsedAfterReload);
    // 展开回去（后续断连检查要有行）
    await page.evaluate(() => document.getElementById("rail-collapse").click());
    await sleep(400);

    await pickRepo(page, "proj");
    await sleep(600);
    kernel.proc.kill("SIGKILL");
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "disconnected",
      { timeout: 20000 });
    await sleep(400);
    const offline = await page.evaluate(() => ({
      railRow: document.getElementById("rail-offline").hidden === false,
      why: document.getElementById("rail-offline-why").textContent,
      retry: Boolean(document.getElementById("rail-offline-retry")),
      rows: document.querySelectorAll("#rail-bots-list .cbot").length,
      state: document.getElementById("sec-bots").dataset.state,
      emptyVisible: getComputedStyle(document.getElementById("rail-bots-empty")).display
        !== "none",
    }));
    check("U01a-S21 断连：左栏出现带原因的离线行 + 重连控件（行已清空、不是空态）",
      offline.railRow === true && offline.why.length > 0 && offline.retry === true
        && offline.rows === 0 && offline.state === "disconnected"
        && offline.emptyVisible === false, offline);
    await snap("12-rail-offline", shots);
    const retried = await page.evaluate(async () => {
      document.getElementById("rail-offline-retry").click();
      await new Promise((r) => setTimeout(r, 1200));
      return {
        state: document.getElementById("status").dataset.state,
        railRow: document.getElementById("rail-offline").hidden === false,
      };
    });
    check("U01a-S21 重连控件真的走重连路径（内核已死 → 仍如实说断开）",
      retried.state === "disconnected" && retried.railRow === true, retried);

    void submissionId;
    void ids;

    // =====================================================================
    // 控制台错误
    // =====================================================================
    const scriptErrors = consoleErrors.filter((text) =>
      !/ERR_CONNECTION_REFUSED|WebSocket connection to|Unexpected response code: 403/.test(text));
    check("U10 全程无 JS 脚本错误（断连探针造成的网络错误不算）",
      scriptErrors.length === 0, scriptErrors.slice(0, 5));

    for (const file of await readdir(shots)) {
      if (file.endsWith(".png")) await cp(join(shots, file), join(SHOTS, file));
    }
    process.stdout.write(`\n截图归档：${SHOTS}\n`);
  } finally {
    await strip();
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ U10 收尾验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U10 收尾验收全部通过（${checks} 条 CHECK）\n`);
}

main().catch((error) => {
  process.stdout.write(`\n💥 验收脚本自身出错：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
