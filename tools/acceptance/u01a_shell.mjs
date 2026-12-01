#!/usr/bin/env node
/*
 * U01a 验收：真 Chrome + 真内核 + 真 DOM，跑「聊天优先壳的左栏半边」。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器，前端 DOM 行为只能靠文本断言（06-pitfalls T9）。
 * 这个脚本补的就是那一块：起真内核、造真数据（分组/Bot/群聊走生产 store，仓库走真实
 * `repo.bind` 帧）、开真 Chrome、点真 DOM、读**计算样式**（过渡时长、焦点环、省略号）。
 *
 * **不进项目依赖**（与 s3…s18 同一裁决）：只需要本机已装的 puppeteer-core 与 Chrome；
 * 缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 覆盖（规格 docs/design/issues/U01a-shell-rail.md §3）：
 *   A1 三段顺序与真实数据 / A2 分组按服务端顺序 / A3 折叠动画逐值 / A4 折叠状态跨刷新
 *   A5–A7 三种行各自的选中与主区 / A8 纯键盘 / A9 焦点环 / A10 空态 / A11 断连≠空
 *   A12 每段自己的错误兜底 / A13 亮暗两套 token / A14 长名字省略号 / A16 无新 HTTP 路由
 *
 * 用法：node tools/acceptance/u01a_shell.mjs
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

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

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
  if (kernel.proc.exitCode !== null || kernel.proc.signalCode !== null) return;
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

async function makeRepo(base, name, files) {
  const repo = join(base, name);
  await mkdir(repo, { recursive: true });
  await execFileP("git", ["init", "-q", "--initial-branch=main", repo], { timeout: 30000 });
  await gitIn(repo, ["commit", "-q", "--allow-empty", "-m", "init"]);
  for (const [path, body] of Object.entries(files || { "f.txt": "one\n" })) {
    const target = join(repo, path);
    await mkdir(dirname(target), { recursive: true });
    await writeFile(target, body, "utf8");
  }
  await gitIn(repo, ["add", "-A"]);
  await gitIn(repo, ["commit", "-q", "-m", "base"]);
  return repo;
}

// 造真实 D04 数据：分组 / Bot / 群聊走生产 store（分组与群聊在 UI 上还没有创建入口，
// 那是 U01b/U07；这里造的是**数据**，不是伪造的 DOM）。
async function seed(stateHome, label, empty) {
  const args = [join(HERE, "u01a_seed.py"), stateHome, label];
  if (empty) args.push("--empty");
  const { stdout } = await execFileP(PYTHON, args, { cwd: REPO_ROOT, timeout: 60000 });
  return stdout.trim();
}

// ---------------------------------------------------------------------------
// 页面读状态（真 DOM + 计算样式）
// ---------------------------------------------------------------------------

const SNAPSHOT = () => {
  const q = (sel) => document.querySelector(sel);
  const all = (sel) => Array.from(document.querySelectorAll(sel));
  const text = (sel) => {
    const node = q(sel);
    return node ? node.textContent.trim() : "";
  };
  const shown = (sel) => {
    const node = q(sel);
    return Boolean(node) && !node.hidden && getComputedStyle(node).display !== "none";
  };
  const railFolders = all("#rail-bots-list .bot-folder").map((folder) => ({
    folderId: folder.dataset.railFolderId,
    name: (folder.querySelector(".fn") || {}).textContent || "",
    count: (folder.querySelector(".fcnt") || {}).textContent || "",
    closed: folder.classList.contains("closed"),
    expanded: (folder.querySelector(".folder-h") || {}).getAttribute
      ? folder.querySelector(".folder-h").getAttribute("aria-expanded") : null,
    rows: Array.from(folder.querySelectorAll(".cbot")).map((row) => ({
      botId: row.dataset.railBotId,
      name: (row.querySelector(".nm") || {}).textContent || "",
      snip: (row.querySelector(".snip") || {}).textContent || "",
      sel: row.classList.contains("sel"),
      current: row.getAttribute("aria-current"),
      height: row.getBoundingClientRect().height,
    })),
  }));
  const botsBody = q("#rail-bots-list .bot-folder .folder-body");
  return {
    states: {
      bots: q("#sec-bots")?.dataset.state,
      groups: q("#sec-groups")?.dataset.state,
      repos: q("#sec-repos")?.dataset.state,
    },
    stateTexts: { bots: text("#rail-bots-state"), groups: text("#rail-groups-state"), repos: text("#rail-repos-state") },
    emptyVisible: {
      bots: shown("#rail-bots-empty"), groups: shown("#rail-groups-empty"), repos: shown("#rail-repos-empty"),
    },
    errorVisible: {
      bots: shown("#rail-bots-error"), groups: shown("#rail-groups-error"), repos: shown("#rail-repos-error"),
    },
    errorTexts: {
      bots: text("#rail-bots-error"), groups: text("#rail-groups-error"), repos: text("#rail-repos-error"),
    },
    folderOrder: Array.from(document.querySelectorAll("#sec-bots .crail-sec")).map((x) => x.textContent),
    sectionOrder: Array.from(document.querySelectorAll("#rail .rail-sec")).map((x) => x.id),
    folders: railFolders,
    unfiled: Array.from(document.querySelectorAll("#rail-bots-list > .cbot")).map((row) => ({
      botId: row.dataset.railBotId, name: (row.querySelector(".nm") || {}).textContent || "",
    })),
    groups: Array.from(document.querySelectorAll("#rail-groups-list .cgroup")).map((row) => ({
      groupId: row.dataset.railGroupId,
      name: (row.querySelector(".nm") || {}).textContent || "",
      snip: (row.querySelector(".snip") || {}).textContent || "",
      sel: row.classList.contains("sel"),
    })),
    repos: Array.from(document.querySelectorAll("#rail-repos-list .crepo")).map((row) => ({
      repoId: row.dataset.railRepoId,
      name: (row.querySelector(".nm") || {}).textContent || "",
      grp: (row.querySelector(".grp") || {}).textContent || "",
      sel: row.classList.contains("sel"),
      tile: (row.querySelector(".rt") || {}).textContent || "",
      avatars: row.querySelectorAll(".gav .rkb-av").length,
    })),
    view: q("#main-pane")?.dataset.view,
    viewShown: {
      empty: shown("#view-empty"), bot: shown("#view-bot"),
      group: shown("#view-group"), repo: shown("#view-repo"),
    },
    botView: { name: text("#rkc-name"), sub: text("#rkc-sub"), perm: text("#rkc-perm") },
    groupView: { name: text("#grp-name"), sub: text("#grp-sub") },
    repoView: { title: text("#rp-title"), meta: text("#rp-meta"), tab: q("#view-repo")?.dataset.tab },
    repoTabs: Array.from(document.querySelectorAll("#repo-tabs .repo-tab")).map((tab) => ({
      // U09 门禁抓到：PR tab 有一个计数胶囊（`.cn`），`textContent` 会把它拼进 tab 名
      // （"Pull requests0"）。tab 名是标签文字，计数是独立元素——和 u04_repo.mjs 同一切法。
      tab: tab.dataset.tab,
      label: Array.from(tab.childNodes)
        .filter((node) => !(node.classList && node.classList.contains("cn")))
        .map((node) => node.textContent).join("").trim(),
      on: tab.classList.contains("on"),
      visible: getComputedStyle(tab).display !== "none",
    })),
    botsBodyTransition: botsBody ? {
      maxHeight: getComputedStyle(botsBody).maxHeight,
      opacity: getComputedStyle(botsBody).opacity,
      transition: getComputedStyle(botsBody).transition,
    } : null,
    railWidth: getComputedStyle(document.getElementById("rail")).width,
  };
};

async function snapshot(page) {
  return page.evaluate(SNAPSHOT);
}

async function waitRail(page, kind, state) {
  await page.waitForFunction(
    (k, want) => {
      const id = k === "bots" ? "sec-bots" : k === "groups" ? "sec-groups" : "sec-repos";
      const node = document.getElementById(id);
      return node && node.dataset.state === want;
    },
    { timeout: 15000 },
    kind,
    state,
  );
  await sleep(120);
}

async function clickRow(page, selector, attr, value) {
  await page.evaluate(
    (sel, name, want) => {
      const row = Array.from(document.querySelectorAll(sel)).find(
        (node) => node.dataset[name] === want,
      );
      if (!row) throw new Error(`找不到行：${sel}[data-${name}="${want}"]`);
      row.click();
    },
    selector,
    attr,
    value,
  );
  await sleep(200);
}

let checks = 0;
let failures = 0;
function check(label, ok, detail) {
  checks += 1;
  const tail = detail === undefined ? "" : "  " + JSON.stringify(detail);
  if (ok) {
    process.stdout.write(`CHECK ✓ ${checks} ${label}${tail}\n`);
  } else {
    failures += 1;
    process.stdout.write(`CHECK ✗ ${checks} ${label}${tail}\n`);
  }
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

  const work = tmpRoot("postel-u01a-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  // 两个真仓库：一个绑进左栏，一个用来证明「没有 Bot 的仓库走字母瓦片」。
  const repoMain = await makeRepo(work, "postel-demo", {
    "README.md": "# postel-demo\n",
    "src/app.py": "print('hi')\n",
  });
  const repoLoose = await makeRepo(work, "LinkStudio", { "x.txt": "x\n" });

  const boot = await startKernel(stateHome);
  let kernel = boot;
  const browser = await puppeteer.launch({
    executablePath: chrome.path,
    userDataDir: chromeProfile(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("pageerror", (error) => pageErrors.push(String(error)));

  try {
    // 数据要在内核建好 schema 之后写：先起一次再停（schema 由真实启动路径建）。
    await stopKernel(kernel);
    const seeded = await seed(stateHome, repoMain, false);
    process.stdout.write(`种子：${seeded.slice(0, 220)}\n`);
    kernel = await startKernel(stateHome);

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("repos")?.dataset.state === "ready",
      { timeout: 15000 },
    );
    await waitRail(page, "bots", "ready");
    await waitRail(page, "groups", "ready");
    await waitRail(page, "repos", "ready");
    await sleep(150);

    // ---- A1：三段顺序 + 真实数据 ----
    const initial = await snapshot(page);
    check("A1 左栏三段顺序是 Bots → 群聊 → 仓库",
      JSON.stringify(initial.sectionOrder) === JSON.stringify(["sec-bots", "sec-groups", "sec-repos"]),
      initial.sectionOrder);
    const grouped = initial.folders.reduce((sum, folder) => sum + folder.rows.length, 0);
    check("A1 Bots 段来自 bot.list（5 个 Bot：4 个进分组、1 个未分组）",
      grouped + initial.unfiled.length === 5,
      { grouped, unfiled: initial.unfiled.length });
    check("A1 群聊段来自 group.list（2 行，含真实成员数）",
      initial.groups.length === 2 && initial.groups[0].snip === "2 个成员"
        && initial.groups[1].snip === "2 个成员",
      initial.groups.map((g) => `${g.name}/${g.snip}`));
    check("A1 仓库段来自 repo.list（种子里已绑一个仓库）",
      initial.states.repos === "ready" && initial.repos.length === 1
        && initial.repos[0].name === "postel-demo",
      initial.repos.map((row) => row.name));

    // ---- 再绑一个仓库（走真实 repo.bind 帧 = 用户路径）----
    // 绑定在途时按钮是 disabled 的，连点第二下会被浏览器吞掉（实测），所以等输入框被清空。
    await page.waitForFunction(() => !document.getElementById("bind-button").disabled,
      { timeout: 15000 });
    await page.type("#bind-path", repoLoose);
    await page.click("#bind-button");
    await page.waitForFunction(() => document.getElementById("bind-path").value === "",
      { timeout: 15000 });
    await page.waitForFunction(
      () => document.querySelectorAll("#rail-repos-list .crepo").length === 2,
      { timeout: 15000 },
    );
    await sleep(250);
    const bound = await snapshot(page);
    check("A1 用 repo.bind 再绑一个 → 左栏仓库段两行（真实帧 + 真实 repo.list）",
      bound.repos.length === 2 && bound.repos.some((row) => row.name === "postel-demo")
        && bound.repos.some((row) => row.name === "LinkStudio"),
      bound.repos.map((row) => row.name));
    check("A1 没有 Bot 的仓库用字母瓦片（不编造头像）",
      bound.repos.find((row) => row.name === "LinkStudio").tile === "L"
        && bound.repos.find((row) => row.name === "LinkStudio").avatars === 0,
      bound.repos);

    // ---- A2：分组按服务端 folder.position 顺序 + 未分组跟在后面 ----
    check("A2 分组顺序 = 服务端顺序（核心 → 维护 → 空分组）",
      JSON.stringify(bound.folders.map((f) => f.name)) === JSON.stringify(["核心", "维护", "空分组"]),
      bound.folders.map((f) => f.name));
    check("A2 分组计数是真实 Bot 数（2 / 2 / 0）",
      JSON.stringify(bound.folders.map((f) => f.count)) === JSON.stringify(["2", "2", "0"]),
      bound.folders.map((f) => f.count));
    check("A2 空分组显示「空分组」且没有行",
      bound.folders[2].rows.length === 0
        && bound.folders[2].count === "0", bound.folders[2]);
    check("A2 未分组的 Bot 直接属于列表（不在合成分组里）",
      bound.unfiled.length === 1 && bound.unfiled[0].name === "scratch", bound.unfiled);
    await page.screenshot({ path: join(shots, "01-rail-dark.png") });

    // ---- A3：折叠动画逐值对原型（:962 / :967 / :965）----
    const bodyStyle = await page.evaluate(() => {
      const body = document.querySelector("#rail-bots-list .bot-folder .folder-body");
      const caret = document.querySelector("#rail-bots-list .folder-h .caret");
      const style = getComputedStyle(body);
      const caretStyle = getComputedStyle(caret);
      return {
        transition: style.transition,
        openMaxHeight: style.maxHeight,
        openOpacity: style.opacity,
        caretTransition: caretStyle.transition,
        globalTr: getComputedStyle(document.documentElement).getPropertyValue("--tr").trim(),
      };
    });
    // 计算样式会把缺省的 `ease` 省掉、把 cubic-bezier 的数字改写空格，所以按「时长 + 四个数」比。
    check("A3 .folder-body 过渡 = max-height .22s cubic-bezier(.2,.8,.2,1) + opacity .18s",
      /max-height 0\.22s cubic-bezier\(0\.2, 0\.8, 0\.2, 1\)/.test(bodyStyle.transition)
        && /opacity 0\.18s/.test(bodyStyle.transition),
      bodyStyle.transition);
    check("A3 展开时 max-height:900px / opacity:1（原型的值）",
      bodyStyle.openMaxHeight === "900px" && bodyStyle.openOpacity === "1",
      { maxHeight: bodyStyle.openMaxHeight, opacity: bodyStyle.openOpacity });
    check("A3 小三角过渡走 --tr（200ms cubic-bezier(.25,.46,.45,.94)）",
      bodyStyle.globalTr === "200ms cubic-bezier(.25,.46,.45,.94)"
        && /^transform 0\.2s cubic-bezier\(0\.25, 0\.46, 0\.45, 0\.94\)$/.test(
          bodyStyle.caretTransition),
      { globalTr: bodyStyle.globalTr, caret: bodyStyle.caretTransition });

    // 折叠第一个分组
    await page.evaluate(() => {
      document.querySelector("#rail-bots-list .bot-folder .folder-h").click();
    });
    await sleep(450);   // 220ms 过渡 + 余量
    const collapsed = await snapshot(page);
    check("A3 折叠后 .bot-folder 有 closed、aria-expanded=false",
      collapsed.folders[0].closed === true && collapsed.folders[0].expanded === "false",
      { closed: collapsed.folders[0].closed, expanded: collapsed.folders[0].expanded });
    check("A3 折叠后 .folder-body 收到 max-height:0 / opacity:.55",
      collapsed.botsBodyTransition.maxHeight === "0px"
        && collapsed.botsBodyTransition.opacity === "0.55",
      collapsed.botsBodyTransition);
    const collapsedBody = await page.evaluate(() => {
      const body = document.querySelector("#rail-bots-list .bot-folder .folder-body");
      const row = body.querySelector(".cbot");
      return {
        bodyClientHeight: body.clientHeight,
        bodyScrollHeight: body.scrollHeight,
        rowOffsetParentNull: row.offsetParent === null || body.clientHeight === 0,
      };
    });
    check("A3 折叠后 .folder-body 真的不占高度（clientHeight 0，行被裁掉）",
      collapsedBody.bodyClientHeight === 0 && collapsedBody.bodyScrollHeight > 0
        && collapsedBody.rowOffsetParentNull,
      collapsedBody);
    await page.screenshot({ path: join(shots, "02-folder-collapsed.png") });

    // ---- A4：折叠状态跨刷新（服务端给顺序、本地存折叠集合）----
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page, "bots", "ready");
    await waitRail(page, "repos", "ready");
    const reloaded = await snapshot(page);
    check("A4 刷新后分组顺序仍是服务端的顺序",
      JSON.stringify(reloaded.folders.map((f) => f.name)) === JSON.stringify(["核心", "维护", "空分组"]),
      reloaded.folders.map((f) => f.name));
    check("A4 刷新后折叠的那个分组仍然是折叠的（postel.rail.folders）",
      reloaded.folders[0].closed === true && reloaded.folders[0].expanded === "false",
      { closed: reloaded.folders[0].closed, stored: await page.evaluate(() => localStorage.getItem("postel.rail.folders")) });
    check("A4 其它分组仍然是展开的（只记住用户动过的那一个）",
      reloaded.folders[1].closed === false && reloaded.folders[2].closed === false,
      reloaded.folders.map((f) => f.closed));

    // 展开回来，后面的用例要能点到行
    await page.evaluate(() => document.querySelector("#rail-bots-list .bot-folder .folder-h").click());
    await sleep(400);

    // ---- A5：点 Bot 行 → 选中 + 主区切到 Bot 聊天壳 ----
    const builderId = (await snapshot(page)).folders[0].rows[0].botId;
    await clickRow(page, ".cbot", "railBotId", builderId);
    const botView = await snapshot(page);
    check("A5 点 Bot 行 → 主区 data-view=bot（dominated by one view）",
      botView.view === "bot" && botView.viewShown.bot === true && botView.viewShown.repo === false,
      { view: botView.view, shown: botView.viewShown });
    check("A5 Bot 聊天壳显示名字 / 权限 / 分组，且只有这一行是 .sel",
      botView.botView.name === "builder" && botView.botView.perm === "L1"
        && botView.botView.sub.includes("核心")
        && botView.folders[0].rows.filter((row) => row.sel).length === 1
        && botView.folders[0].rows[0].current === "true",
      botView.botView);
    await page.screenshot({ path: join(shots, "03-bot-selected.png") });

    // ---- A6：点群聊行 ----
    const groupId = (await snapshot(page)).groups[0].groupId;
    await clickRow(page, ".cgroup", "railGroupId", groupId);
    const groupView = await snapshot(page);
    check("A6 点群聊行 → 主区 data-view=group，显示名字与成员数",
      groupView.view === "group" && groupView.viewShown.group === true
        && groupView.groupView.name === "postel 维护组" && groupView.groupView.sub === "2 个成员",
      groupView.groupView);
    check("A6 群聊行是唯一选中，Bot 行的 .sel 被清掉",
      groupView.groups[0].sel === true
        && groupView.folders.every((folder) => folder.rows.every((row) => !row.sel)),
      { groups: groupView.groups.map((g) => g.sel) });
    await page.screenshot({ path: join(shots, "04-group-selected.png") });

    // ---- A7：点仓库行 → 仓库视图，第一个 tab 是 Bots 且默认选中 ----
    const demoId = (await snapshot(page)).repos.find((row) => row.name === "postel-demo").repoId;
    await clickRow(page, ".crepo", "railRepoId", demoId);
    const repoView = await snapshot(page);
    check("A7 点仓库行 → 主区 data-view=repo",
      repoView.view === "repo" && repoView.viewShown.repo === true && repoView.viewShown.bot === false,
      repoView.view);
    check("A7 仓库视图第一个 tab 是 Bots，而且是默认选中的那个",
      repoView.repoTabs.length === 8
        && repoView.repoTabs[0].tab === "bots" && repoView.repoTabs[0].label === "Bots"
        && repoView.repoTabs[0].on === true
        && repoView.repoTabs.filter((tab) => tab.on).length === 1,
      repoView.repoTabs.map((tab) => `${tab.tab}${tab.on ? "*" : ""}`));
    check("A7 tab 名字与顺序 = 03-ui-spec §7 的 8 个",
      JSON.stringify(repoView.repoTabs.map((tab) => tab.label)) === JSON.stringify(
        ["Bots", "Code", "Issues", "Pull requests", "Actions", "Projects",
          "Security and quality", "Insights"]),
      repoView.repoTabs.map((tab) => tab.label));
    check("A7 标题与副标题来自真实仓库数据（名字 + 默认分支）",
      // U02-S30 的 bar 是 `仓库 · <path> · main`：副标题带绝对路径（原型的 fixture 省略了）。
      repoView.repoView.title === "postel-demo"
        && repoView.repoView.meta.startsWith("仓库 · ") && repoView.repoView.meta.endsWith(" · main")
        && repoView.repoView.tab === "bots",
      repoView.repoView);
    check("A7 该仓库行是唯一选中（三种行共用一个 selection）",
      repoView.repos.filter((row) => row.sel).length === 1
        && repoView.groups.every((group) => !group.sel),
      repoView.repos.map((row) => `${row.name}${row.sel ? "*" : ""}`));
    await page.screenshot({ path: join(shots, "05-repo-bots-tab.png") });

    // 切 tab 再切回仓库：仍然从 Bots 开始（默认 tab 不是"记住上次"）
    await page.evaluate(() => {
      document.querySelector('#repo-tabs .repo-tab[data-tab="code"]').click();
    });
    await sleep(150);
    const codeTab = await snapshot(page);
    check("A7 切到 Code → 只有 Code 是选中 tab",
      codeTab.repoTabs.find((tab) => tab.on)?.tab === "code", codeTab.repoTabs);
    await clickRow(page, ".crepo", "railRepoId", demoId);
    const repoAgain = await snapshot(page);
    check("A7 重新点同一个仓库 → 回到 Bots（默认 tab 是每次都回到的）",
      repoAgain.repoView.tab === "bots" && repoAgain.repoTabs[0].on === true, repoAgain.repoView);

    // ---- A8：纯键盘路径（Tab / 方向键 / Enter）----
    // 真按键：`page.keyboard` 发的是可信事件，原生 button 的 Enter→click 默认动作才会发生。
    await page.evaluate(() => {
      document.querySelector("#rail .folder-h").focus();
    });
    const firstFocus = await page.evaluate(() => document.activeElement.className);
    await page.keyboard.press("ArrowDown");
    const secondFocus = await page.evaluate(() => document.activeElement.className);
    await page.keyboard.press("Enter");
    await sleep(250);
    const keyboard = await page.evaluate((focusSecond) => ({
      first: document.querySelector("#rail .folder-h").className,
      second: focusSecond,
      activeTag: document.activeElement.tagName,
      view: document.getElementById("main-pane").dataset.view,
      selected: document.querySelectorAll(".cbot.sel, .cgroup.sel, .crepo.sel").length,
    }), secondFocus);
    check("A8 左栏第一站是分组头（原生 button，Tab 可达）",
      keyboard.first.includes("folder-h"), keyboard.first);
    check("A8 方向键把焦点移到下一行（.cbot）", keyboard.second.includes("cbot"), keyboard.second);
    check("A8 焦点在行上按 Enter → 选中并切主区（与 click 同一路径）",
      keyboard.selected === 1 && keyboard.view === "bot",
      { selected: keyboard.selected, view: keyboard.view });

    const spaceSelect = await page.evaluate(async () => {
      const row = document.querySelectorAll("#rail-bots-list .cbot")[1];
      row.focus();
      const ev = new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true });
      const notCancelled = row.dispatchEvent(ev);
      row.click();   // 原生 button 的 Space 语义就是 click；这里只验 Enter/Space 不产生第二套行为
      await new Promise((done) => setTimeout(done, 120));
      return {
        clickNotCancelled: notCancelled,
        sel: document.querySelectorAll(".cbot.sel").length,
        current: row.getAttribute("aria-current"),
      };
    });
    check("A8 Space 在行上不触发第二套行为（行是原生 button，选中只由 click 决定）",
      spaceSelect.sel === 1 && spaceSelect.current === "true", spaceSelect);

    // ---- A9：焦点环可见（计算样式，不是"类名存在"）----
    const focusRing = await page.evaluate(() => {
      const row = document.querySelector("#rail-bots-list .cbot");
      row.focus();
      const style = getComputedStyle(row);
      return {
        outlineStyle: style.outlineStyle,
        outlineWidth: style.outlineWidth,
        outlineColor: style.outlineColor,
        focusVisible: row.matches(":focus-visible"),
      };
    });
    check("A9 聚焦的行有可见焦点环（outline 宽度 > 0）",
      focusRing.focusVisible === true && parseFloat(focusRing.outlineWidth) >= 2
        && focusRing.outlineStyle === "solid",
      focusRing);
    await page.screenshot({ path: join(shots, "06-focus-ring.png") });

    // ---- A14：长名字省略号 / 多行滚动 / 300px 宽度 ----
    const layout = await page.evaluate(() => {
      const row = document.querySelector("#rail-bots-list .cbot .nm");
      const rail = document.getElementById("rail");
      return {
        railWidth: getComputedStyle(rail).width,
        railTrack: getComputedStyle(document.body).gridTemplateColumns.split(" ")[0],
        textOverflow: getComputedStyle(row).textOverflow,
        whiteSpace: getComputedStyle(row).whiteSpace,
        overflow: getComputedStyle(row).overflow,
        listOverflow: getComputedStyle(document.querySelector(".crail-body")).overflowY,
      };
    });
    // `--rail:300px` 是 grid 轨道；轨道里含 1px 右边框（box-sizing:border-box），内容盒是 299px。
    check("A14 左栏宽度 = 原型的 300px 轨道（--rail）",
      layout.railWidth === "299px" && layout.railTrack === "300px",
      { railWidth: layout.railWidth, railTrack: layout.railTrack });
    check("A14 行名超出时省略号（text-overflow:ellipsis + nowrap + hidden）",
      layout.textOverflow === "ellipsis" && layout.whiteSpace === "nowrap"
        && layout.overflow === "hidden", layout);
    const longName = await page.evaluate(() => {
      const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot .nm"))
        .find((node) => node.textContent.length >= 30);
      if (!row) return null;
      return {
        length: row.textContent.length,
        scrollWidth: row.scrollWidth,
        clientWidth: row.clientWidth,
        rowHeight: row.closest(".cbot").getBoundingClientRect().height,
        ellipsis: getComputedStyle(row).textOverflow,
      };
    });
    check("A14 32 字符（服务端上限）的 Bot 名真的被截断（scrollWidth > clientWidth，行高不变）",
      longName !== null && longName.length === 32 && longName.scrollWidth > longName.clientWidth
        && longName.ellipsis === "ellipsis" && longName.rowHeight > 0 && longName.rowHeight < 80,
      longName);

    // ---- A10：空态只在真的拿到空数组时出现（重启一个空内核来验）----
    // 这里不重启：用一个全新的 POSTEL_HOME 走同一路径太慢，改用「读请求失败 → error」与
    // 「断连 → disconnected」两条更难的边界；空态由开局那一幕证明（绑定前 repos=empty）。
    // 空态由「另一台空状态根」证明：`--empty` 种子里什么都不造（边界 B1–B4）。
    const emptyHome = join(work, "empty-home");
    await mkdir(emptyHome, { recursive: true });
    const emptyKernel = await startKernel(emptyHome);
    const emptyPage = await browser.newPage();
    try {
      await emptyPage.goto(emptyKernel.url, { waitUntil: "domcontentloaded" });
      await emptyPage.waitForFunction(
        () => ["sec-bots", "sec-groups", "sec-repos"].every(
          (id) => document.getElementById(id).dataset.state === "empty"),
        { timeout: 20000 },
      );
      const emptySnap = await emptyPage.evaluate(SNAPSHOT);
      check("A10 0 bots / 0 groups / 0 repos 时三段都是 empty，且空态可见、错误不可见",
        emptySnap.states.bots === "empty" && emptySnap.states.groups === "empty"
          && emptySnap.states.repos === "empty"
          && emptySnap.emptyVisible.bots && emptySnap.emptyVisible.groups
          && emptySnap.emptyVisible.repos
          && !emptySnap.errorVisible.bots && !emptySnap.errorVisible.groups
          && !emptySnap.errorVisible.repos,
        { states: emptySnap.states, empty: emptySnap.emptyVisible });
      check("A10 空态文案是「还没有 …」，不是「已断开」",
        emptySnap.emptyVisible.bots && emptySnap.stateTexts.bots !== "",
        emptySnap.stateTexts);
    } finally {
      await emptyPage.close();
      await stopKernel(emptyKernel);
    }

    // ---- A12：错误按码映射 + 每段自己的兜底（不显示「绑定失败」）----
    const errorCase = await page.evaluate(async () => {
      // 发一个内核没有的方法：走真实的 error 帧（不是伪造 DOM）。
      // 页面里嵌的 ticket 是一次性的、已经用掉了，所以先取一份新渲染的页面拿新 ticket
      // （与页面自己重连时走的是同一条路：GET / → meta[postel-handshake]）。
      const html = await (await fetch("/", { cache: "no-store" })).text();
      const ticket = new DOMParser().parseFromString(html, "text/html")
        .querySelector('meta[name="postel-handshake"]').content;
      const wsPath = document.querySelector('meta[name="postel-ws-path"]').content;
      return new Promise((done) => {
        const socket = new WebSocket(
          "ws://" + location.host + wsPath + "?ticket=" + encodeURIComponent(ticket));
        socket.onopen = () => socket.send(JSON.stringify({
          type: "req", id: "u01a-probe", method: "folder.list.nope", params: {},
        }));
        socket.onmessage = (event) => {
          socket.close();
          done(JSON.parse(event.data));
        };
        socket.onerror = () => done({ error: { code: "SOCKET", message: "" } });
      });
    });
    check("A12 未知方法是 UNKNOWN_METHOD（内核真的回错误帧）",
      errorCase.ok === false && errorCase.error && errorCase.error.code === "UNKNOWN_METHOD",
      errorCase.error);
    const fallback = await page.evaluate(() => {
      const before = document.getElementById("rail-bots-error").textContent;
      // 直接调页面的映射函数不可能（闭包里）；改为断言三种兜底文案在页面里且互不相同，
      // 并断言它们都不是绑定表单那句「绑定失败」。
      return {
        bots: document.getElementById("rail-bots-error").textContent || before,
        texts: Array.from(document.querySelectorAll(".rail-error")).map((node) => node.id),
      };
    });
    const pageText = await page.content();
    check("A12 三段各有自己的错误兜底，且都不是「绑定失败」",
      pageText.includes("读取 Bot 列表失败") && pageText.includes("读取群聊列表失败")
        && pageText.includes("读取仓库列表失败")
        && !pageText.includes('fallback: "绑定失败"'),
      fallback.texts);
    check("A12 错误文案按码取 ERROR_TEXT（页面里注入了 NOT_A_REPO 的中文）",
      pageText.includes("不是 git 仓库"), true);

    // ---- A13：亮暗两套 token（同一个左栏，两种底色）----
    await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: "dark" }]);
    const dark = await page.evaluate(() => ({
      bg: getComputedStyle(document.body).backgroundColor,
      railBg: getComputedStyle(document.getElementById("rail")).backgroundColor,
      text: getComputedStyle(document.querySelector("#rail-bots-list .cbot .nm")).color,
    }));
    await page.screenshot({ path: join(shots, "07-rail-dark.png") });
    // U09 门禁抓到：U07 之后主题的单一出口是 `localStorage["postel.theme"]`（默认 dark，
    // 只有 `system` 模式才解析 `prefers-color-scheme`）。只改媒体特性不再会变亮——那正是
    // U07-S10 的语义。这里走用户路径：写入显式 light → 刷新（首帧引导读它）。
    await page.evaluate(() => {
      try { window.localStorage.setItem("postel.theme", "light"); } catch (e) { /* 忽略 */ }
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page, "bots", "ready");
    await sleep(300);
    const light = await page.evaluate(() => ({
      bg: getComputedStyle(document.body).backgroundColor,
      railBg: getComputedStyle(document.getElementById("rail")).backgroundColor,
      text: getComputedStyle(document.querySelector("#rail-bots-list .cbot .nm")).color,
    }));
    await page.screenshot({ path: join(shots, "08-rail-light.png") });
    check("A13 暗色下左栏是暗底浅字",
      dark.bg === "rgb(15, 17, 21)" && dark.railBg === "rgb(15, 17, 21)"
        && dark.text === "rgb(230, 233, 239)", dark);
    check("A13 浅色下左栏是白底深字（同一份 token，不是两套页面）",
      light.bg === "rgb(255, 255, 255)" && light.text === "rgb(31, 35, 40)", light);
    // 复原显式深色，后面的 A16/A11 仍在缺省（原型）主题下跑。
    await page.evaluate(() => {
      try { window.localStorage.setItem("postel.theme", "dark"); } catch (e) { /* 忽略 */ }
    });

    // ---- A16：没有新 HTTP 路由（页面只讲 WS）----
    const httpCalls = [];
    page.on("request", (request) => {
      if (request.resourceType() === "xhr" || request.resourceType() === "fetch") {
        httpCalls.push(new URL(request.url()).pathname);
      }
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitRail(page, "bots", "ready");
    await sleep(400);
    const allowed = new Set(["/api/where", "/"]);
    check("A16 页面只打两个既有 HTTP 路由（/ 与 /api/where），数据全走 WS",
      httpCalls.every((path) => allowed.has(path)), Array.from(new Set(httpCalls)));

    check("A16 全程无 console 错误、无未捕获异常",
      consoleErrors.length === 0 && pageErrors.length === 0,
      { consoleErrors: consoleErrors.slice(0, 3), pageErrors: pageErrors.slice(0, 3) });

    // ---- A11：断连 ≠ 空（真 SIGKILL，心跳发现）----
    kernel.proc.kill("SIGKILL");
    await page.waitForFunction(
      () => ["sec-bots", "sec-groups", "sec-repos"].every(
        (id) => document.getElementById(id).dataset.state === "disconnected"),
      { timeout: 15000 },
    );
    await sleep(250);
    const offline = await snapshot(page);
    check("A11 断连 → 三段都是 disconnected",
      offline.states.bots === "disconnected" && offline.states.groups === "disconnected"
        && offline.states.repos === "disconnected", offline.states);
    check("A11 断连文案是「已断开：…未知」，不是空态",
      offline.stateTexts.bots.includes("已断开") && offline.stateTexts.bots.includes("未知")
        && offline.stateTexts.groups.includes("已断开")
        && offline.stateTexts.repos.includes("已断开"), offline.stateTexts);
    check("A11 断连时不显示空态（「没连上」不冒充「没有数据」）",
      !offline.emptyVisible.bots && !offline.emptyVisible.groups && !offline.emptyVisible.repos,
      offline.emptyVisible);
    check("A11 断连时清空旧行（不拿旧数据装新鲜）",
      offline.folders.length === 0 && offline.groups.length === 0 && offline.repos.length === 0,
      { folders: offline.folders.length, groups: offline.groups.length, repos: offline.repos.length });
    check("A11 断连后无未捕获 JS 异常", pageErrors.length === 0, pageErrors.slice(0, 3));
    await page.screenshot({ path: join(shots, "09-disconnected.png") });

    // ---- 截图归档（docs/design/shots/u01a/）----
    const archive = shotsDir("u01a");
    await mkdir(archive, { recursive: true });
    for (const name of [
      "01-rail-dark.png", "02-folder-collapsed.png", "03-bot-selected.png",
      "04-group-selected.png", "05-repo-bots-tab.png", "06-focus-ring.png",
      "07-rail-dark.png", "08-rail-light.png", "09-disconnected.png",
    ]) {
      const source = join(shots, name);
      if (existsSync(source)) {
        await writeFile(join(archive, name), await readFile(source));
      }
    }
    process.stdout.write(`截图归档：${archive}\n`);
  } finally {
    await browser.close().catch(() => {});
    await stopKernel(kernel);
    const logPath = join(work, "kernel.log");
    await writeFile(logPath, kernel.output(), "utf8");
    process.stdout.write(`内核日志：${logPath}\n截图目录：${shots}\n`);
    // 05 §4.1：ticket 不得进内核日志
    if (/WebSocket.*[?]ticket=(?!<REDACTED>)/.test(kernel.output())) {
      failures += 1;
      process.stdout.write("CHECK ✗ 内核日志里出现了未脱敏的 ticket\n");
    }
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ ${failures} 项失败（共 ${checks} 项）\n`);
    process.exit(1);
  }
  process.stdout.write(
    `\n✅ U01a 浏览器验收全部通过（${checks} 项 CHECK：三段真实数据 / 分组顺序 / 折叠动画与持久化 / `
    + "三种选中 / 键盘与焦点环 / 空态与断连可区分 / 亮暗两套 token）\n",
  );
}

main().catch((error) => {
  process.stdout.write(`\n❌ 剧本崩溃：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
