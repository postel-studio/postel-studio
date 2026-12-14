#!/usr/bin/env node
/*
 * U07 验收：真 Chrome + 真内核 + 真 DOM，跑「设置弹窗」这一面。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。面板居中/尺寸、7 项导航切换、
 * 控件计算样式、真 `disabled` 的 Tab 跳过、`system` 跟着 OS **当场**变、两套主题的对比度——
 * 只能靠真浏览器。文本契约与内核侧的落盘在 tests/test_u07_settings.py。
 *
 * **不进项目依赖**（与 s3…s18 / u01a / u01b 同一裁决）：只需要本机已装的 puppeteer-core 与
 * Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 覆盖（规格 docs/design/issues/U07-settings.md §2/§3，24 行 U07-S01…S24）：
 *   S01 居中/几何（1440×900 与 1280×800 两档） · S02 入场动画 · S03 7 项导航 · S04 面板切换
 *   S05 行/卡片度量 · S06 分段度量 · S07 开关度量 · S08 通用面板内容与 M5
 *   S09 主题三段 + system 跟着 emulatedMediaFeatures 当场变 · S10 主题跨刷新（首帧）
 *   S11 两套主题的对比度（正文/元数据/焦点环） · S12 模型/提供商可改 + M5 兄弟项
 *   S13 审批三段 → settings.set · S14 每个仓库的评审策略 → repo.update
 *   S15 charter 在面板里打开 + 真预算 · S16 状态根/工作区真事实 · S17 更新面板
 *   S18 每个像控件的要么接线要么真 disabled · S19 刷新后仍在（服务端真值） + 断连=设置未知
 *   S20 遮罩/✕/Escape 关 + 焦点回齿轮 · S21 只有页脚一个入口 · S22 密度 M5
 *   S22 密度真控件（行高变 + 首帧服务端写） · S23 语言/时区真控件（页面按它渲染时间）
 *   S24 导出/导入不再是 M5（U26 接线：真按钮 + 真文案） · U07-S19 四键：密度/时区/语言真存真用
 *   U26-S01…S05 数据段：真导出 .postelbundle → 预检 / 冲突确认 → 暂存暂存目录 + restore 命令
 *
 * 用法：node tools/acceptance/u07_settings.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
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

async function startKernel(stateHome, extraEnv = {}) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome, ...extraEnv },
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

// ---------------------------------------------------------------------------
// U30：本地发布源桩。检查更新只打 POSTEL_UPDATE_URL 指向的本机 HTTP；从不碰真 PyPI。
// `?token=` 是哨兵：它出现在 URL 里，但绝不许出现在内核日志里。
// ---------------------------------------------------------------------------

async function startReleaseStub(currentVersion) {
  const state = { mode: "newer", seen: [] };
  const server = createServer((req, res) => {
    state.seen.push(req.url || "");
    if (state.mode === "blocked") {
      res.writeHead(403, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ message: "the acceptance stub refuses this request" }));
      return;
    }
    const version = state.mode === "current" ? currentVersion : "99.0.0";
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ info: { name: "postel-studio", version } }));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const port = server.address().port;
  return {
    state,
    url: `http://127.0.0.1:${port}/pypi/postel-studio/json?token=u30-acceptance-secret`,
    close: () => new Promise((done) => server.close(done)),
  };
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
  await writeFile(join(repo, "README.md"), `# ${name}\n`, "utf8");
  await gitIn(repo, ["add", "-A"]);
  await gitIn(repo, ["commit", "-q", "-m", "base"]);
  return repo;
}

async function seed(stateHome, ...repoPaths) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u07_seed.py"), stateHome, ...repoPaths],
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

const sleepMs = sleep;

async function openSettings(page) {
  await page.waitForFunction(
    () => document.getElementById("rail-foot") !== null
      && document.getElementById("status")?.dataset.state === "connected",
    { timeout: 20000 },
  );
  await page.click("#open-settings");
  await page.waitForFunction(
    () => {
      const modal = document.getElementById("settings-modal");
      return modal && !modal.hidden && !modal.classList.contains("closing");
    },
    { timeout: 10000 },
  );
  await sleepMs(260);   // 让 popIn 跑完（.2s）
}

/** 真鼠标点击 + 先滚到可见（面板里的行可能在 .st-panes 的滚动区下面）。 */
async function clickIn(page, selector) {
  await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (el) el.scrollIntoView({ block: "center" });
  }, selector);
  await sleepMs(80);
  await page.click(selector);
}

async function geo(page, selector) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return {
      x: r.x, y: r.y, width: r.width, height: r.height,
      top: r.top, left: r.left, right: r.right, bottom: r.bottom,
      radius: cs.borderTopLeftRadius, grid: cs.gridTemplateColumns,
      animation: cs.animationName, transition: cs.transition,
      maxWidth: cs.maxWidth, maxHeight: cs.maxHeight,
    };
  }, selector);
}

/** 相对亮度（WCAG 2.x）与对比度，用来在**渲染后**的颜色上验 4.5:1 / 3:1。 */
function luminance(rgb) {
  const [r, g, b] = rgb.map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function parseRgb(text) {
  const m = String(text).match(/rgba?\(([^)]+)\)/);
  if (!m) return null;
  const parts = m[1].split(/[,/\s]+/).filter(Boolean).map(Number);
  if (parts.length < 3) return null;
  return { rgb: parts.slice(0, 3), alpha: parts.length > 3 ? parts[3] : 1 };
}

/** 元素的实际前景/背景（背景向上找到第一个不透明的祖先）。 */
async function colorsOf(page, selector) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const fg = getComputedStyle(el).color;
    let node = el;
    let bg = "rgba(0, 0, 0, 0)";
    while (node) {
      const c = getComputedStyle(node).backgroundColor;
      if (c && c !== "rgba(0, 0, 0, 0)" && c !== "transparent") { bg = c; break; }
      node = node.parentElement;
    }
    return { fg, bg, focus: getComputedStyle(el).outlineColor,
      focusWidth: getComputedStyle(el).outlineWidth };
  }, selector);
}

function contrast(fgText, bgText) {
  const fg = parseRgb(fgText);
  const bg = parseRgb(bgText);
  if (!fg || !bg) return null;
  const a = luminance(fg.rgb);
  const b = luminance(bg.rgb);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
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
  let currentVersion = "";
  try {
    const versionOut = await execFileP(CLI, ["version"], { timeout: 20000 });
    currentVersion = String(versionOut.stdout).trim();
  } catch {
    skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }

  const work = tmpRoot("postel-u07-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);
  // U30：检查更新只打这个本机桩；?token= 哨兵绝不许出现在内核日志里。
  const release = await startReleaseStub(currentVersion);
  const kernelEnv = { POSTEL_UPDATE_URL: release.url };

  const repoMain = await makeRepo(work, "postel-demo");
  const repoSecond = await makeRepo(work, "LinkStudio");
  let kernel = await startKernel(stateHome, kernelEnv);
  const browser = await puppeteer.launch({
    executablePath: chrome.path,
    userDataDir: chromeProfile(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  const snap = async (name) => {
    // 截图前先落焦：脚本化的 `.focus()` 会被 Chrome 判成 focus-visible，留下一圈蓝框，
    // 让截图看上去像"焦点在另一个导航项上"。焦点行为本身由 S20/B7 单独验。
    await page.evaluate(() => {
      if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    });
    await sleepMs(60);
    await page.screenshot({ path: join(shots, `${name}.png`) });
  };

  try {
    // 数据要在内核建好 schema 之后写：先起一次再停（schema 由真实启动路径建）。
    await stopKernel(kernel);
    const seeded = await seed(stateHome, repoMain, repoSecond);
    process.stdout.write(`种子：${seeded.slice(0, 240)}\n`);
    kernel = await startKernel(stateHome, kernelEnv);

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("sec-bots")?.dataset.state === "ready",
      { timeout: 20000 },
    );

    // =====================================================================
    // U07-S03 / S21：只有页脚一个入口；7 项导航（先开面板看）
    // =====================================================================
    const entries = await page.evaluate(() => ({
      open: document.querySelectorAll("#open-settings").length,
      inFooter: Boolean(document.querySelector("#rail-foot #open-settings")),
      botTab: Boolean(document.querySelector('#settings, [data-st="bot-settings"]')),
      label: document.getElementById("open-settings").getAttribute("aria-label"),
    }));
    check("S21 设置只有页脚这一个入口，Bot 页里没有第二个全局设置面",
      entries.open === 1 && entries.inFooter && !entries.botTab && entries.label === "设置",
      entries);

    await openSettings(page);
    const nav = await page.evaluate(() => {
      const items = Array.from(document.querySelectorAll("#st-nav .st-nav-item"));
      return {
        count: items.length,
        names: items.map((b) => (b.textContent || "").trim()),
        icons: items.filter((b) => b.querySelector("svg")).length,
        titles: items.map((b) => b.dataset.title),
        descriptions: items.map((b) => b.dataset.desc),
        foot: (document.getElementById("st-nav-foot") || {}).textContent || "",
        // Q05 D3：页脚版本号从页面**自己**的 meta 读，而不是在脚本里写死一个字面量。
        // 写死的那个会在每一次发版后静默变红（而这条脚本不在 CI 里，等于没人发现）。
        version: (document.querySelector('meta[name="postel-version"]') || {}).content || "",
        expanded: document.getElementById("open-settings").getAttribute("aria-expanded"),
      };
    });
    check("S03 7 项导航、顺序/文案/图标/页脚版本号都对",
      nav.count === 7 && nav.icons === 7 && nav.version !== ""
        && nav.foot === `Postel Studio · ${nav.version}`
        && nav.names.join(",") === "通用,模型,审批,仓库,记忆,工作区,更新"
        && nav.titles.join(",") === "通用,模型,审批,仓库,记忆,工作区,更新"
        && nav.descriptions.every((d) => d && d.length > 0)
        && nav.expanded === "true",
      { names: nav.names, foot: nav.foot });

    // =====================================================================
    // U07-S01：居中 + 几何（1440×900）
    // =====================================================================
    const panel = await geo(page, "#settings-modal .st-panel");
    const mask = await geo(page, "#settings-modal .modal-mask");
    const centered = Math.abs((panel.left + panel.width / 2) - 1440 / 2) <= 1
      && Math.abs((panel.top + panel.height / 2) - 900 / 2) <= 1;
    // 面板 1040 含左右各 1px 边框 → 内容 1038；232 + 806 = 1038（网格第二列是 minmax(0,1fr)）
    const gridCols = String(panel.grid).split(" ").map((v) => parseFloat(v));
    const gridOk = gridCols.length === 2 && gridCols[0] === 232
      && gridCols[0] + gridCols[1] === panel.width - 2;
    check("S01 面板 1040×700、232px+1fr、20px 圆角、在 1440×900 里居中（±1px）",
      panel.width === 1040 && panel.height === 700 && gridOk
        && panel.radius === "20px" && centered
        && mask.width === 1440 && mask.height === 900,
      { width: panel.width, height: panel.height, grid: panel.grid, radius: panel.radius,
        centered, mask: [mask.width, mask.height] });
    await snap("01-settings-dark-1440");

    // U07-S02：遮罩 fadeIn .18s；面板与四个创建弹窗同一套语言（popIn .2s，规格 §8 D-a）。
    // 入场读计算样式，退场**真的关一次**再读 `.closing` 那一刻的动画（不是读 CSS 文本）。
    const enterAnim = await page.evaluate(() => ({
      mask: getComputedStyle(document.querySelector("#settings-modal .modal-mask")).animation,
      panel: getComputedStyle(document.querySelector("#settings-modal .st-panel")).animation,
    }));
    await page.click("#settings-modal .st-x");
    await sleepMs(40);   // 退出动画进行中（140ms）
    const exitAnim = await page.evaluate(() => {
      const modal = document.getElementById("settings-modal");
      const panel = modal.querySelector(".st-panel");
      return {
        closing: modal.classList.contains("closing"),
        panelName: getComputedStyle(panel).animationName,
        panelDuration: getComputedStyle(panel).animationDuration,
        maskName: getComputedStyle(modal.querySelector(".modal-mask")).animationName,
      };
    });
    await sleepMs(240);   // 等它真的消失，再重开
    await openSettings(page);
    check("S02 入场 fadeIn .18s / popIn .2s；关闭时真的跑 popOut .14s + 遮罩 fadeOut",
      /fadeIn/.test(enterAnim.mask) && /0\.18s/.test(enterAnim.mask)
        && /popIn/.test(enterAnim.panel) && /0\.2s/.test(enterAnim.panel)
        && exitAnim.closing === true && exitAnim.panelName === "popOut"
        && exitAnim.panelDuration === "0.14s" && exitAnim.maskName === "fadeOut",
      { enter: enterAnim, exit: exitAnim });

    // =====================================================================
    // U07-S04：面板切换（导航 .on / 面板 .on / 标题 / 说明）
    // =====================================================================
    const switches = [];
    for (const name of ["model", "approval", "repo", "memory", "workspace", "update", "general"]) {
      await page.click(`#st-nav .st-nav-item[data-st="${name}"]`);
      await sleepMs(60);
      switches.push(await page.evaluate((pane) => {
        const onNav = Array.from(document.querySelectorAll("#st-nav .st-nav-item"))
          .filter((b) => b.classList.contains("on")).map((b) => b.dataset.st);
        const onPane = Array.from(document.querySelectorAll("#settings-modal .st-pane"))
          .filter((s) => s.classList.contains("on")).map((s) => s.dataset.stpane);
        const visible = Array.from(document.querySelectorAll("#settings-modal .st-pane"))
          .filter((s) => getComputedStyle(s).display !== "none").map((s) => s.dataset.stpane);
        return {
          onNav, onPane, visible,
          title: document.getElementById("st-title").textContent,
          desc: document.getElementById("st-desc").textContent,
        };
      }, name));
    }
    check("S04 每次切换：导航 .on 唯一、面板 .on 唯一且可见、标题与说明跟着换",
      switches.every((s, i) => {
        const expected = ["model", "approval", "repo", "memory", "workspace", "update",
          "general"][i];
        return s.onNav.length === 1 && s.onNav[0] === expected
          && s.onPane.length === 1 && s.onPane[0] === expected
          && s.visible.length === 1 && s.visible[0] === expected
          && s.title.length > 0 && s.desc.length > 0;
      }),
      switches.map((s) => [s.onNav, s.title]));

    // =====================================================================
    // U07-S05 / S06 / S07：控件度量（计算样式）
    // =====================================================================
    await page.click('#st-nav .st-nav-item[data-st="general"]');
    await sleepMs(60);
    const metrics = await page.evaluate(() => {
      const row = document.querySelector('#st-panes .st-row, .st-pane.on .st-row');
      const cs = getComputedStyle(row);
      const lab = row.querySelector(".st-lab");
      const sub = row.querySelector(".st-sub");
      const card = row.closest(".st-card");
      const seg = document.querySelector("#st-theme");
      const segBtn = seg.querySelector("button");
      const onBtn = seg.querySelector("button.on");
      const sw = document.querySelector(".st-switch");
      const swTrack = sw.querySelector("i");
      const swKnob = getComputedStyle(swTrack, "::after");
      return {
        rowMinH: cs.minHeight, rowPad: `${cs.paddingTop} ${cs.paddingRight} ${cs.paddingBottom} ${cs.paddingLeft}`,
        labFont: lab ? `${getComputedStyle(lab).fontSize}/${getComputedStyle(lab).lineHeight}` : null,
        subFont: sub ? getComputedStyle(sub).fontSize : null,
        subColor: sub ? getComputedStyle(sub).color : null,
        cardRadius: card ? getComputedStyle(card).borderTopLeftRadius : null,
        segPad: getComputedStyle(seg).padding, segGap: getComputedStyle(seg).gap,
        segBg: getComputedStyle(seg).backgroundColor,
        segBtnH: segBtn ? getComputedStyle(segBtn).height : null,
        segBtnFont: segBtn ? getComputedStyle(segBtn).fontSize : null,
        onBg: onBtn ? getComputedStyle(onBtn).backgroundColor : null,
        onShadow: onBtn ? getComputedStyle(onBtn).boxShadow : null,
        onWeight: onBtn ? getComputedStyle(onBtn).fontWeight : null,
        swW: getComputedStyle(sw).width, swH: getComputedStyle(sw).height,
        swBg: getComputedStyle(swTrack).backgroundColor,
        swBgTransition: getComputedStyle(swTrack).transition,
        knobW: swKnob.width, knobH: swKnob.height, knobTop: swKnob.top, knobLeft: swKnob.left,
        knobTransition: swKnob.transition,
        knobBg: swKnob.backgroundColor,
        knobTransform: getComputedStyle(swTrack, "::after").transform,
      };
    });
    check("S05 行 52px / 12·16 / 13px·19px / 11.5px muted / 卡片 14px",
      metrics.rowMinH === "52px" && metrics.rowPad === "12px 16px 12px 16px"
        && metrics.labFont === "13px/19px" && metrics.subFont === "11.5px"
        && metrics.cardRadius === "14px",
      { row: metrics.rowMinH, pad: metrics.rowPad, lab: metrics.labFont,
        sub: metrics.subFont, card: metrics.cardRadius });
    check("S06 分段：track padding 3/gap 2、按钮 26px·12px、选中 --bg + 1px 2px 阴影 + 500",
      metrics.segPad === "3px" && metrics.segGap === "2px" && metrics.segBtnH === "26px"
        && metrics.segBtnFont === "12px" && metrics.onWeight === "500"
        && /1px 2px/.test(metrics.onShadow),
      { pad: metrics.segPad, gap: metrics.segGap, h: metrics.segBtnH,
        font: metrics.segBtnFont, shadow: metrics.onShadow, weight: metrics.onWeight });
    check("S07 开关 40×24 / 旋钮 20px @2px / 两条 .15s 过渡 / 关态轨道 --bg-emphasis",
      metrics.swW === "40px" && metrics.swH === "24px"
        && metrics.knobW === "20px" && metrics.knobH === "20px"
        && metrics.knobTop === "2px" && metrics.knobLeft === "2px"
        && /0\.15s/.test(metrics.swBgTransition) && /0\.15s/.test(metrics.knobTransition),
      { sw: [metrics.swW, metrics.swH], knob: [metrics.knobW, metrics.knobH],
        top: metrics.knobTop, left: metrics.knobLeft, track: metrics.swBgTransition });

    // =====================================================================
    // U07-S08 / S22 / S23 / S24：通用面板的内容 + M5 纪律
    // =====================================================================
    const general = await page.evaluate(() => {
      const pane = document.querySelector('[data-stpane="general"]');
      const text = pane.textContent;
      const density = Array.from(document.querySelectorAll("#st-density button"));
      const switches = Array.from(document.querySelectorAll(
        '[data-stpane="general"] .st-switch input'));
      return {
        text,
        density: density.map((b) => ({ disabled: b.disabled, label: b.textContent,
          title: b.title, on: b.classList.contains("on") })),
        densityTag: Boolean(document.getElementById("st-density").parentElement
          .querySelector(".st-tag.m5")),
        densityAttr: document.documentElement.getAttribute("data-density"),
        switches: switches.map((i) => ({ disabled: i.disabled, checked: i.checked })),
        localeTag: document.getElementById("st-locale").tagName,
        localeOptions: Array.from(document.getElementById("st-locale").options)
          .map((o) => o.value),
        localeM5: Boolean(document.getElementById("st-locale").closest(".st-row")
          .querySelector(".st-tag.m5")),
        timezoneTag: document.getElementById("st-timezone").tagName,
        timezoneValue: document.getElementById("st-timezone").value,
        timezoneOptions: document.getElementById("st-timezone").options.length,
        preview: (document.getElementById("st-tz-preview") || {}).textContent,
        m5TagInData: (pane.textContent.match(/M5/g) || []).length,
        loopbackTag: Array.from(pane.querySelectorAll(".st-tag"))
          .some((t) => t.textContent.trim() === "已启用"),
        hasDataExport: Boolean(document.getElementById("st-data-export")),
        hasDataImport: Boolean(document.getElementById("st-data-import")),
      };
    });
    check("S08 通用面板五段内容与原型文案逐字（本机账户/偏好/聊天/安全/数据）",
      ["本机账户", "偏好设置", "外观", "侧栏密度", "语言", "时区", "聊天", "安全", "数据",
        "仅本地回环", "已启用", "导出 / 导入"].every((t) => general.text.includes(t)),
      general.text.slice(0, 60));
    check("S23 语言/时区是真控件：语言两档、时区 IANA 下拉、预览按存的值渲染（不是只读值 + M5）",
      general.localeTag === "SELECT" && general.localeOptions.join(",") === "zh-CN,en"
        && !general.localeM5 && general.timezoneTag === "SELECT"
        && general.timezoneOptions > 5 && general.timezoneValue === "Asia/Shanghai"
        && general.preview.includes("Asia/Shanghai") && /年/.test(general.preview),
      { locale: [general.localeTag, general.localeOptions, general.localeM5],
        tz: [general.timezoneTag, general.timezoneValue, general.timezoneOptions],
        preview: general.preview });
    check("S24 导出/导入不再是 M5 标签：U26 把它接成真按钮（旧文案消失）",
      !general.text.includes("本地数据打包与恢复，M5 落地。")
        && general.text.includes("导出 / 导入")
        && general.hasDataExport && general.hasDataImport,
      general.text.match(/导出 \/ 导入[^]{0,100}/)?.[0]);

    // U26：数据段真接线（导出 → 真 .postelbundle；导入 → 预检 → 冲突确认 → 暂存 + restore 命令）
    const dataWiring = await page.evaluate(() => {
      const pane = document.querySelector('[data-stpane="general"]');
      const sec = Array.from(pane.querySelectorAll(".st-sec")).find(
        (s) => ((s.querySelector(".st-sec-h") || {}).textContent || "").trim() === "数据");
      return {
        hasSection: Boolean(sec),
        m5InData: Boolean(sec && sec.querySelector(".st-tag.m5")),
        oldCopy: pane.textContent.includes("本地数据打包与恢复，M5 落地。"),
        exportBtn: Boolean(sec && document.getElementById("st-data-export")
          && !document.getElementById("st-data-export").disabled
          && document.getElementById("st-data-export").dataset.wired === "bundle"),
        importBtn: Boolean(sec && document.getElementById("st-data-import")
          && !document.getElementById("st-data-import").disabled
          && document.getElementById("st-data-import").dataset.wired === "bundle"),
        exportPath: Boolean(document.getElementById("st-data-export-path")
          && document.getElementById("st-data-export-path").dataset.wired === "bundle"),
        importPath: Boolean(document.getElementById("st-data-import-path")
          && document.getElementById("st-data-import-path").dataset.wired === "bundle"),
        note: Boolean(document.getElementById("st-data-note")),
      };
    });
    check("U26-S01 数据段的导出/导入是真控件：两个按钮 + 两个路径输入都接线，旧 M5 标签与旧文案消失",
      dataWiring.hasSection && !dataWiring.m5InData && !dataWiring.oldCopy
        && dataWiring.exportBtn && dataWiring.importBtn
        && dataWiring.exportPath && dataWiring.importPath && dataWiring.note,
      dataWiring);

    await clickIn(page, "#st-data-export");
    await page.waitForFunction(
      () => document.getElementById("st-data-note").dataset.state === "exported"
        && !document.getElementById("st-data-export").disabled,
      { timeout: 30000 });
    const exported = await page.evaluate(() => ({
      state: document.getElementById("st-data-note").dataset.state,
      path: document.getElementById("st-data-note").dataset.path || "",
      note: document.getElementById("st-data-note").textContent,
    }));
    let exportedBytes = 0;
    try { exportedBytes = statSync(exported.path).size; } catch { exportedBytes = 0; }
    check("U26-S02 点「导出数据」→ 磁盘上真的出现非空 .postelbundle；提示带路径、manifest/sha256 与「不含 vault」",
      exported.state === "exported" && exported.path.endsWith(".postelbundle")
        && exportedBytes > 0 && exported.note.includes("已导出：")
        && exported.note.includes("manifest") && exported.note.includes("sha256")
        && exported.note.includes("不含 vault"),
      { path: exported.path, bytes: exportedBytes, note: exported.note.slice(0, 120) });

    await page.evaluate((value) => {
      const el = document.getElementById("st-data-import-path");
      el.value = value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }, exported.path);
    await clickIn(page, "#st-data-import");
    await page.waitForFunction(
      () => document.getElementById("st-data-note").dataset.state === "conflict"
        && !document.getElementById("st-data-import").disabled,
      { timeout: 30000 });
    const conflict = await page.evaluate(() => ({
      state: document.getElementById("st-data-note").dataset.state,
      note: document.getElementById("st-data-note").textContent,
    }));
    check("U26-S03 导入先预检并报冲突：本地已有数据时停下等确认（不写暂存）",
      conflict.state === "conflict" && conflict.note.includes("本地已有数据：")
        && conflict.note.includes("再点一次"),
      conflict.note.slice(0, 140));

    await clickIn(page, "#st-data-import");
    await page.waitForFunction(
      () => document.getElementById("st-data-note").dataset.state === "staged"
        && !document.getElementById("st-data-import").disabled,
      { timeout: 30000 });
    const staged = await page.evaluate(() => ({
      state: document.getElementById("st-data-note").dataset.state,
      path: document.getElementById("st-data-note").dataset.path || "",
      note: document.getElementById("st-data-note").textContent,
    }));
    let stagedManifest = false;
    let stagedDb = false;
    try {
      stagedManifest = existsSync(join(staged.path, "manifest.json"));
      stagedDb = existsSync(join(staged.path, "state.db"));
    } catch { stagedManifest = false; stagedDb = false; }
    check("U26-S04 再点一次确认 → 预检通过后写入暂存目录并给出 postel-studio restore 命令",
      staged.state === "staged" && stagedManifest && stagedDb
        && staged.note.includes("已校验并暂存：") && staged.note.includes("停掉内核后运行：")
        && staged.note.includes("postel-studio restore"),
      { path: staged.path, note: staged.note.slice(0, 160) });

    await page.evaluate((value) => {
      const el = document.getElementById("st-data-import-path");
      el.value = value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }, join(work, "no-such-u26-bundle.postelbundle"));
    await clickIn(page, "#st-data-import");
    await page.waitForFunction(
      () => document.getElementById("st-data-note").dataset.state === "refused"
        && !document.getElementById("st-data-import").disabled,
      { timeout: 30000 });
    const refused = await page.evaluate(() => ({
      state: document.getElementById("st-data-note").dataset.state,
      note: document.getElementById("st-data-note").textContent,
    }));
    check("U26-S05 不存在的包 → 预检失败如实说原因且「没有写入任何文件」",
      refused.state === "refused" && refused.note.includes("预检未通过：")
        && refused.note.includes("没有写入任何文件"),
      refused.note.slice(0, 140));

    // =====================================================================
    // U27 · 本机身份：编辑 → 改名换色 → 保存 → settings.json → 刷新后仍是它；
    // 坏名字由**服务端**拒绝（note 说出 localIdentity.name），草稿留在编辑器里。
    // =====================================================================
    await page.waitForFunction(
      () => {
        const b = document.getElementById("st-identity-edit");
        return b && !b.disabled
          && (document.getElementById("st-identity").textContent || "").startsWith("local");
      },
      { timeout: 15000 },
    );
    const identityBefore = await page.evaluate(() => ({
      text: document.getElementById("st-identity").textContent,
      hidden: document.getElementById("st-identity-form").hidden,
      expanded: document.getElementById("st-identity-edit").getAttribute("aria-expanded"),
      rowM5: Boolean(document.getElementById("st-identity-edit").closest(".st-card")
        .querySelector(".st-tag.m5")),
    }));
    await page.click("#st-identity-edit");
    await page.waitForFunction(
      () => !document.getElementById("st-identity-form").hidden
        && document.activeElement === document.getElementById("st-identity-name"),
      { timeout: 5000 },
    );
    await page.evaluate(() => {
      document.getElementById("st-identity-name").value = "";
      document.getElementById("st-identity-save").click();
    });
    await page.waitForFunction(
      () => document.getElementById("st-note").textContent.includes("localIdentity.name"),
      { timeout: 10000 },
    );
    const identityRefused = await page.evaluate(() => ({
      note: document.getElementById("st-note").textContent,
      tone: document.getElementById("st-note").dataset.tone,
      open: !document.getElementById("st-identity-form").hidden,
      draft: document.getElementById("st-identity-name").value,
      text: document.getElementById("st-identity").textContent,
    }));
    await page.evaluate(() => {
      document.getElementById("st-identity-name").value = "毛 治钦";
      document.getElementById("st-identity-color").value = "#6a6bf5";
      document.getElementById("st-identity-save").click();
    });
    await page.waitForFunction(
      () => (document.getElementById("st-identity").textContent || "").startsWith("毛 治钦")
        && document.getElementById("st-identity-form").hidden
        && !document.getElementById("st-identity-edit").disabled,
      { timeout: 10000 },
    );
    const identityAfter = await page.evaluate(() => ({
      text: document.getElementById("st-identity").textContent,
      dot: getComputedStyle(document.getElementById("st-identity-dot")).backgroundColor,
      expanded: document.getElementById("st-identity-edit").getAttribute("aria-expanded"),
      hidden: document.getElementById("st-identity-form").hidden,
      rowM5: Boolean(document.getElementById("st-identity-edit").closest(".st-card")
        .querySelector(".st-tag.m5")),
    }));
    const identityFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 30000 },
    );
    await openSettings(page);
    await page.waitForFunction(
      () => (document.getElementById("st-identity").textContent || "").startsWith("毛 治钦"),
      { timeout: 15000 },
    );
    const identityReloaded = await page.evaluate(() => ({
      text: document.getElementById("st-identity").textContent,
      dot: getComputedStyle(document.getElementById("st-identity-dot")).backgroundColor,
    }));
    check("U27-identity 本机身份：编辑 → 改名换色 → 落 settings.json → 刷新后仍是它；坏名字由服务端拒绝并说明",
      identityBefore.text.startsWith("local") && identityBefore.hidden === true
        && identityBefore.expanded === "false" && !identityBefore.rowM5
        && identityRefused.tone === "error" && identityRefused.open === true
        && identityRefused.draft === "" && identityRefused.text.startsWith("local")
        && identityRefused.note.includes("localIdentity.name")
        && identityAfter.text === "毛 治钦 · 仅本机回环，没有远端账户。"
        && identityAfter.dot === "rgb(106, 107, 245)"
        && identityAfter.hidden === true && identityAfter.expanded === "false"
        && !identityAfter.rowM5
        && identityFile.localIdentity.name === "毛 治钦"
        && identityFile.localIdentity.color === "#6a6bf5"
        && identityReloaded.text === "毛 治钦 · 仅本机回环，没有远端账户。"
        && identityReloaded.dot === "rgb(106, 107, 245)",
      { before: identityBefore, refused: identityRefused, after: identityAfter,
        file: identityFile.localIdentity, reloaded: identityReloaded });

    // U07-S19 / S22：侧栏密度是**真控件** —— 点「紧凑」后 <html data-density> 变、左栏行高
    // 跟着变、值写进 settings.json；再关掉 JS 取一次页面，证明首帧就是服务端写的这一档。
    const densityBefore = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-density"),
      rows: Array.from(document.querySelectorAll(".crepo")).map(
        (row) => Math.round(row.getBoundingClientRect().height)),
      on: document.querySelector("#st-density button.on")?.dataset.densityChoice,
    }));
    await clickIn(page, '#st-density button[data-density-choice="compact"]');
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-density") === "compact"
        && !document.querySelector('#st-density button[data-density-choice="compact"]').disabled,
      { timeout: 10000 });
    await sleepMs(200);
    const densityAfter = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-density"),
      rows: Array.from(document.querySelectorAll(".crepo")).map(
        (row) => Math.round(row.getBoundingClientRect().height)),
      on: document.querySelector("#st-density button.on")?.dataset.densityChoice,
    }));
    const densityFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("S22 侧栏密度：真控件 —— 紧凑改 html[data-density]、左栏行高变小、写进 settings.json",
      densityBefore.attr === "comfortable" && densityBefore.on === "comfortable"
        && general.density.length === 2 && general.density.every((b) => !b.disabled)
        && !general.densityTag
        && densityAfter.attr === "compact" && densityAfter.on === "compact"
        && densityBefore.rows.length > 0
        && densityBefore.rows[0] > densityAfter.rows[0]
        && densityFile.density === "compact",
      { before: densityBefore, after: densityAfter, file: densityFile.density });

    // 首帧证据：JS 关掉也能看到 compact —— 属性在服务端渲染的 HTML 里，不是脚本补的。
    await page.setJavaScriptEnabled(false);
    await page.reload({ waitUntil: "domcontentloaded" });
    const noJsDensity = await page.evaluate(() =>
      document.documentElement.getAttribute("data-density"));
    await page.setJavaScriptEnabled(true);
    await page.reload({ waitUntil: "domcontentloaded" });
    await openSettings(page);
    await page.click('#st-nav .st-nav-item[data-st="general"]');
    await sleepMs(150);
    check("S22 首帧：关掉 JS 也读到 data-density=compact（服务端写在 <html>，reload 不闪回舒适）",
      noJsDensity === "compact" && general.densityAttr === "comfortable",
      { noJs: noJsDensity, firstPaintAttr: general.densityAttr });

    // U07-S18：每个看起来能点的控件要么接线，要么真 disabled（面板范围内的机械枚举）
    const wired = await page.evaluate(() => {
      const panes = document.getElementById("st-panes");
      const controls = Array.from(panes.querySelectorAll("button, input, select"));
      const offenders = [];
      const wiredList = [];
      for (const el of controls) {
        const isWired = el.dataset.wired || el.dataset.themeChoice;
        if (isWired) { wiredList.push(el.dataset.wired || "theme"); continue; }
        if (el.disabled) continue;
        offenders.push((el.id || el.className || el.tagName) + ":" + (el.textContent || "").trim());
      }
      // Tab 可达集合（禁用控件不该在里面）
      const focusable = Array.from(panes.querySelectorAll(
        "button:not([disabled]), input:not([disabled]), select:not([disabled])"));
      return {
        total: controls.length, wired: wiredList.length, offenders,
        focusable: focusable.length,
        disabled: controls.filter((el) => el.disabled).length,
      };
    });
    // U27：本机身份的「编辑」从 disabled 变成接线；U28 / U30 也各自接线了审批规则与检查更新。
    // 静默无效的判定是 offenders === []（每个未接线的控件必须真 disabled），不再用固定计数。
    check("S18 面板里每个控件要么接线要么真 disabled（0 个静默无效）",
      wired.offenders.length === 0 && wired.wired >= 5,
      wired);

    // =====================================================================
    // U07-S09 / S10：主题（系统 / 浅色 / 深色 + system 跟着 OS 当场变 + 跨刷新）
    // =====================================================================
    await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: "dark" }]);
    await page.click('#st-theme button[data-theme-choice="light"]');
    await sleepMs(80);
    const lightChosen = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-theme"),
      stored: window.localStorage.getItem("postel.theme"),
      bg: getComputedStyle(document.body).backgroundColor,
      text: getComputedStyle(document.body).color,
      on: document.querySelector('#st-theme button.on')?.dataset.themeChoice,
    }));
    check("S09 点「浅色」→ html[data-theme=light]、存 light、立刻白底深字",
      lightChosen.attr === "light" && lightChosen.stored === "light"
        && lightChosen.bg === "rgb(255, 255, 255)" && lightChosen.on === "light",
      lightChosen);
    await snap("02-settings-light-1440");

    // 显式深色在 OS 浅色下仍然是深色（显式选择不被 OS 抢走）
    await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: "light" }]);
    await page.click('#st-theme button[data-theme-choice="dark"]');
    await sleepMs(80);
    const darkExplicit = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-theme"),
      bg: getComputedStyle(document.body).backgroundColor,
      stored: window.localStorage.getItem("postel.theme"),
    }));
    check("S09 显式「深色」在 OS 浅色下仍是深色（显式选择优先于媒体查询）",
      darkExplicit.attr === "dark" && darkExplicit.bg === "rgb(15, 17, 21)"
        && darkExplicit.stored === "dark",
      darkExplicit);

    // Q14：system + OS 翻转 → 面板**开着**的时候当场变（不是只在加载时解析一次）
    await page.click('#st-theme button[data-theme-choice="system"]');
    await sleepMs(80);
    await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: "light" }]);
    await sleepMs(120);
    const sysLight = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-theme"),
      bg: getComputedStyle(document.body).backgroundColor,
      stored: window.localStorage.getItem("postel.theme"),
      on: document.querySelector('#st-theme button.on')?.dataset.themeChoice,
      panelOpen: !document.getElementById("settings-modal").hidden,
    }));
    await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: "dark" }]);
    await sleepMs(120);
    const sysDark = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-theme"),
      bg: getComputedStyle(document.body).backgroundColor,
      panelOpen: !document.getElementById("settings-modal").hidden,
    }));
    check("S09（Q14）system 下 OS 一翻面板当场重画（浅→深→浅，两种都验）",
      sysLight.attr === "light" && sysLight.bg === "rgb(255, 255, 255)"
        && sysLight.stored === "system" && sysLight.on === "system" && sysLight.panelOpen
        && sysDark.attr === "dark" && sysDark.bg === "rgb(15, 17, 21)" && sysDark.panelOpen,
      { light: sysLight, dark: sysDark });
    await snap("03-settings-system-light");

    // S10：跨刷新（首帧就是存的那个主题——引导脚本在 <head> 里）
    await page.click('#st-theme button[data-theme-choice="light"]');
    await sleepMs(80);
    await page.reload({ waitUntil: "domcontentloaded" });
    const firstPaint = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-theme"),
      stored: window.localStorage.getItem("postel.theme"),
      bg: getComputedStyle(document.body).backgroundColor,
      // 第一帧就生效的证据：引导脚本在 <head> 里，且 body 还没解析就已经设好属性
      bootstrapInHead: Array.from(document.head.querySelectorAll("script"))
        .some((s) => String(s.textContent || "").includes("postel.theme")),
    }));
    check("S10 刷新后仍是浅色（主题引导在 <head>，首帧不闪错）",
      firstPaint.attr === "light" && firstPaint.stored === "light"
        && firstPaint.bg === "rgb(255, 255, 255)" && firstPaint.bootstrapInHead,
      firstPaint);
    await openSettings(page);

    // =====================================================================
    // U07-S11：两套主题的对比度（正文 ≥4.5:1 / 11px 元数据 ≥4.5:1 / 焦点环 ≥3:1）
    // =====================================================================
    async function measureContrast() {
      const body = await colorsOf(page, "#st-title");
      const sub = await colorsOf(page, ".st-pane.on .st-sub");
      const navItem = await colorsOf(page, "#st-nav .st-nav-item");
      const focusTarget = await page.evaluate(() => {
        const el = document.getElementById("open-settings");
        const cs = getComputedStyle(el);
        return { outline: cs.outlineColor, width: cs.outlineWidth };
      });
      return {
        title: contrast(body.fg, body.bg),
        sub: contrast(sub.fg, sub.bg),
        nav: contrast(navItem.fg, navItem.bg),
        focusColor: focusTarget.outline,
        panelBg: body.bg,
      };
    }
    await page.click('#st-theme button[data-theme-choice="light"]');
    await sleepMs(100);
    const contrastLight = await measureContrast();
    await page.click('#st-theme button[data-theme-choice="dark"]');
    await sleepMs(100);
    const contrastDark = await measureContrast();
    // 焦点环：把焦点真的放上去，读 :focus-visible 的 outline
    await page.keyboard.press("Escape");
    await sleepMs(200);
    await page.focus("#open-settings");
    await page.keyboard.press("Tab");
    await page.keyboard.down("Shift");
    await page.keyboard.press("Tab");
    await page.keyboard.up("Shift");
    const ring = await page.evaluate(() => {
      const el = document.getElementById("open-settings");
      const cs = getComputedStyle(el);
      // 背景是左栏的 --bg
      const bg = getComputedStyle(document.getElementById("rail")).backgroundColor;
      return { outline: cs.outlineColor, width: cs.outlineWidth, bg };
    });
    const ringContrast = contrast(ring.outline, ring.bg);
    check("S11 两套主题都过：标题/元数据 ≥4.5:1，焦点环 ≥3:1",
      contrastLight.title >= 4.5 && contrastLight.sub >= 4.5 && contrastLight.nav >= 4.5
        && contrastDark.title >= 4.5 && contrastDark.sub >= 4.5 && contrastDark.nav >= 4.5
        && ringContrast !== null && ringContrast >= 3,
      { light: contrastLight, dark: contrastDark, ring: [ringContrast, ring] });

    // =====================================================================
    // U07-S12 / S13：模型与审批 —— 真改、真存、刷新后还在
    // =====================================================================
    await openSettings(page);
    await page.click('#st-nav .st-nav-item[data-st="model"]');
    await sleepMs(80);
    // U11（issue #124）把这块面板整个换掉了：提供商列表 + 添加/编辑弹窗，不再是两个自由
    // 文本框。U07-S12 因此只留它该管的那一半——**面板存在、可切换、里面每个控件都接线**
    // （没有 M5 冒充真控件，也没有删掉的旧 id 还挂在断言里）。面板内容的 20 条断言在
    // `u11_model_panel.mjs`。
    const modelPane = await page.evaluate(() => {
      const pane = document.querySelector('#settings-modal [data-stpane="model"]');
      const host = document.getElementById("st-providers");
      const add = document.getElementById("st-provider-add");
      const controls = Array.from(pane.querySelectorAll("button, input, select"));
      return {
        visible: pane.classList.contains("on"),
        text: pane.textContent,
        hasList: Boolean(host),
        source: host?.dataset.source || "",
        addText: (add?.textContent || "").trim(),
        addWired: add?.dataset.wired || "",
        wired: controls.filter((el) => el.dataset.wired).length,
        silent: controls.filter((el) => !el.dataset.wired && !el.disabled).length,
        legacyIds: ["st-provider", "st-model", "st-provider-tag", "st-model-list"]
          .filter((id) => document.getElementById(id) !== null),
      };
    });
    check("S12 模型面板归 U11：提供商列表 + 虚线添加按钮，每个控件都接线、没有 M5、旧 id 全消失",
      modelPane.visible && modelPane.hasList && modelPane.source === "provider.list"
        && modelPane.addText === "＋ 添加模型提供商"
        && modelPane.addWired === "provider"
        && modelPane.silent === 0 && modelPane.wired >= 2
        && modelPane.legacyIds.length === 0
        && !modelPane.text.includes("M5"),
      modelPane);
    await snap("04-settings-model");

    await page.click('#st-nav .st-nav-item[data-st="approval"]');
    await sleepMs(80);
    const beforeApproval = await page.evaluate(() => ({
      on: document.querySelector("#st-approval button.on")?.dataset.approval,
      mode: document.getElementById("st-approval").dataset.mode,
    }));
    await page.click('#st-approval button[data-approval="never"]');
    await page.waitForFunction(
      () => document.querySelector("#st-approval button.on")?.dataset.approval === "never",
      { timeout: 10000 },
    );
    const afterApproval = await page.evaluate(() => ({
      on: document.querySelector("#st-approval button.on")?.dataset.approval,
      mode: document.getElementById("st-approval").dataset.mode,
      note: document.getElementById("st-note").textContent,
      pressed: document.querySelector('#st-approval button[data-approval="never"]')
        .getAttribute("aria-pressed"),
    }));
    check("S13 审批模式三段 → 点「从不询问」立即写入并成为唯一 .on（aria-pressed 同步）",
      beforeApproval.on === "ask" && beforeApproval.mode === "ask"
        && afterApproval.on === "never" && afterApproval.mode === "never"
        && afterApproval.note === "已保存。" && afterApproval.pressed === "true",
      { before: beforeApproval, after: afterApproval });
    await snap("05-settings-approval");

    // =====================================================================
    // U28：自定义审批规则 —— 表单添加 / 坏规则被服务端拒绝 / 删除 → settings.json
    // （U28 spec §3 A7；审批模式上一段刚设成 never，规则读写与模式无关）
    // =====================================================================
    const ruleBefore = await page.evaluate(() => ({
      rows: document.querySelectorAll("#st-approval-rules .st-rule-row").length,
      addWired: document.getElementById("st-rule-add")?.dataset.wired || "",
      formHidden: document.getElementById("st-rule-form").hidden,
      paneHasPlaceholder: document.querySelector('[data-stpane="approval"]')
        .textContent.includes("属于 M5"),
    }));
    await page.click("#st-rule-add");
    await sleepMs(100);
    const ruleFormOpen = await page.evaluate(() => ({
      hidden: document.getElementById("st-rule-form").hidden,
      focused: document.activeElement?.id || "",
    }));
    await page.select("#st-rule-effect", "allow");
    await page.select("#st-rule-kind", "pathGlob");
    await page.type("#st-rule-value", "docs/**");
    await page.click("#st-rule-save");
    await page.waitForFunction(
      () => document.querySelectorAll("#st-approval-rules .st-rule-row").length === 1,
      { timeout: 10000 });
    await sleepMs(250);
    const ruleAfterAdd = await page.evaluate(() => {
      const row = document.querySelector("#st-approval-rules .st-rule-row");
      return {
        rows: document.querySelectorAll("#st-approval-rules .st-rule-row").length,
        text: row ? row.textContent : "",
        removeWired: row?.querySelector("[data-rule-remove]")?.dataset.wired || "",
        formHidden: document.getElementById("st-rule-form").hidden,
        emptyHidden: document.getElementById("st-approval-rules-empty").hidden,
        note: document.getElementById("st-note").textContent,
      };
    });
    const rulesFile1 = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("U28-S01 审批规则：表单添加 allow + 路径 docs/** → 行出现、落盘 settings.json、表单收起",
      ruleBefore.rows === 0 && ruleBefore.addWired === "approval"
        && ruleBefore.formHidden === true && ruleBefore.paneHasPlaceholder === false
        && ruleFormOpen.hidden === false && ruleFormOpen.focused === "st-rule-value"
        && ruleAfterAdd.rows === 1 && ruleAfterAdd.text.includes("允许")
        && ruleAfterAdd.text.includes("路径 = docs/**")
        && ruleAfterAdd.removeWired === "approval" && ruleAfterAdd.formHidden === true
        && ruleAfterAdd.emptyHidden === true && ruleAfterAdd.note === "已保存。"
        && Array.isArray(rulesFile1.approvalRules) && rulesFile1.approvalRules.length === 1
        && rulesFile1.approvalRules[0].effect === "allow"
        && rulesFile1.approvalRules[0].pathGlob === "docs/**",
      { before: ruleBefore, open: ruleFormOpen, after: ruleAfterAdd,
        file: rulesFile1.approvalRules });

    // 坏规则：命令正则写一个未闭合的 `(` —— 服务端 INVALID_PARAMS，页面说保存失败，文件不动。
    await page.click("#st-rule-add");
    await page.select("#st-rule-effect", "ask");
    await page.select("#st-rule-kind", "commandPattern");
    await page.type("#st-rule-value", "(");
    await page.click("#st-rule-save");
    await page.waitForFunction(
      () => String(document.getElementById("st-note").textContent || "").startsWith("保存失败"),
      { timeout: 10000 });
    await sleepMs(150);
    const badRule = await page.evaluate(() => ({
      rows: document.querySelectorAll("#st-approval-rules .st-rule-row").length,
      note: document.getElementById("st-note").textContent,
      formHidden: document.getElementById("st-rule-form").hidden,
      value: document.getElementById("st-rule-value").value,
    }));
    const rulesFile2 = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("U28-S02 坏规则拒绝：commandPattern 写 `(` → 保存失败提示、行不变、文件不变、表单还开着",
      badRule.rows === 1 && badRule.note.startsWith("保存失败：")
        && badRule.formHidden === false && badRule.value === "("
        && Array.isArray(rulesFile2.approvalRules) && rulesFile2.approvalRules.length === 1
        && rulesFile2.approvalRules[0].pathGlob === "docs/**",
      { bad: badRule, file: rulesFile2.approvalRules });
    await page.click("#st-rule-cancel");
    await sleepMs(80);

    // 删除：点行内「删除」→ 整组下一个数组 [] 写回，行消失、空态回来。
    await page.click("#st-approval-rules [data-rule-remove]");
    await page.waitForFunction(
      () => document.querySelectorAll("#st-approval-rules .st-rule-row").length === 0,
      { timeout: 10000 });
    await sleepMs(250);
    const ruleAfterDelete = await page.evaluate(() => ({
      rows: document.querySelectorAll("#st-approval-rules .st-rule-row").length,
      emptyHidden: document.getElementById("st-approval-rules-empty").hidden,
      note: document.getElementById("st-note").textContent,
    }));
    const rulesFile3 = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("U28-S03 删除规则：点行内「删除」→ 行消失、空态回来、settings.json 的 approvalRules 变回 []",
      ruleAfterDelete.rows === 0 && ruleAfterDelete.emptyHidden === false
        && ruleAfterDelete.note === "已保存。"
        && Array.isArray(rulesFile3.approvalRules) && rulesFile3.approvalRules.length === 0,
      { after: ruleAfterDelete, file: rulesFile3.approvalRules });

    // =====================================================================
    // U07-S14：每个仓库的评审策略（repo.list count + repo.update）
    // =====================================================================
    await page.click('#st-nav .st-nav-item[data-st="repo"]');
    // U09b：行渲染与「当前策略」是两拍——`[data-st-repo-row]` 先出现，每行的 `button.on`
    // 要等该仓库的 `repo.get` 回来（产品按仓库异步取），而且面板**会重画**（每次 repo.list
    // 都会走一遍 renderRepoPolicies），所以"先 await 一个写在外面 waitForFunction、再另发一次
    // evaluate 去读"中间还有被重画清空的口子（CI 上就这样红过一次：两行都在、就是没有 .on）。
    // 正确做法：**等待与读取放在同一次 evaluate 里**——JS 单线程，条件成立后紧接着读，
    // 中间没有任务能插进来。产品真不设 .on 时这里会等到 timeout → 脚本照样红。
    const repoPane = await page.evaluate(async () => {
      const ROWS = "#st-repo-policies [data-st-repo-row]";
      const rowsOf = () => Array.from(document.querySelectorAll(ROWS));
      const policies = ["manual", "assisted", "auto"];
      const settled = () => {
        const rows = rowsOf();
        return rows.length >= 2 && rows.every((row) => {
          const on = row.querySelector("button.on");
          return policies.includes(on && on.dataset ? on.dataset.repoPolicy : undefined);
        });
      };
      const deadline = Date.now() + 15000;
      while (!settled() && Date.now() < deadline) {
        await new Promise((done) => setTimeout(done, 50));
      }
      const rows = rowsOf();
      return {
        count: (document.getElementById("st-repo-count") || {}).textContent,
        rows: rows.map((r) => ({
          repoId: r.dataset.stRepoRow,
          name: r.querySelector(".st-lab")?.childNodes[0]?.textContent?.trim(),
          policy: (r.querySelector("button.on") || {}).dataset?.repoPolicy,
          buttons: Array.from(r.querySelectorAll("[data-repo-policy]")).map((b) => b.textContent),
        })),
      };
    });
    check("S14 已绑定仓库数是真数，每个仓库一行评审策略（manual/assisted/auto，当前值来自 repo.get）",
      repoPane.count === "2 个" && repoPane.rows.length === 2
        && repoPane.rows.every((r) => r.buttons.join(",") === "manual,assisted,auto")
        && repoPane.rows.every((r) => ["manual", "assisted", "auto"].includes(r.policy)),
      repoPane);
    const firstRowId = repoPane.rows[0].repoId;
    await clickIn(page,
      `[data-st-repo-row="${firstRowId}"] button[data-repo-policy="manual"]`);
    await page.waitForFunction(
      (rowId) => {
        const row = document.querySelector(`[data-st-repo-row="${rowId}"]`);
        return row && row.querySelector("button.on")?.dataset.repoPolicy === "manual";
      },
      { timeout: 10000 },
      firstRowId,
    );
    const afterPolicy = await page.evaluate((rowId) => {
      const row = document.querySelector(`[data-st-repo-row="${rowId}"]`);
      return {
        on: row.querySelector("button.on")?.dataset.repoPolicy,
        note: document.getElementById("st-note").textContent,
      };
    }, firstRowId);
    check("S14 改一个仓库的评审策略 → repo.update 成功、该行 .on 变成 manual",
      afterPolicy.on === "manual" && afterPolicy.note === "已保存。", afterPolicy);
    await snap("06-settings-repo");

    // =====================================================================
    // U07-S15 / S16：记忆（真 charter + 真预算）与工作区（真状态根/工作区数）
    // =====================================================================
    await page.click('#st-nav .st-nav-item[data-st="memory"]');
    await page.waitForFunction(
      () => {
        const b = document.getElementById("st-budget")?.textContent || "";
        return /\/ 64 KiB$/.test(b) && b !== "— / 64 KiB";
      },
      { timeout: 15000 },
    );
    const beforeCharter = await page.evaluate(() => ({
      hidden: document.getElementById("st-charter-text").hidden,
      budget: document.getElementById("st-budget").textContent,
      sub: document.getElementById("st-memory-sub").textContent,
      enabled: document.getElementById("st-charter-open").disabled,
    }));
    await page.click("#st-charter-open");
    await page.waitForFunction(
      () => {
        const pre = document.getElementById("st-charter-text");
        return pre && !pre.hidden && pre.textContent.length > 0;
      },
      { timeout: 10000 },
    );
    const afterCharter = await page.evaluate(() => {
      const pre = document.getElementById("st-charter-text");
      return {
        text: pre.textContent,
        hidden: pre.hidden,
        mono: getComputedStyle(pre).fontFamily,
        hasScript: pre.querySelector("script") !== null,
      };
    });
    check("S15 记忆：charter 在面板里打开（真帧内容），预算是真字节数 / 64 KiB",
      beforeCharter.hidden === true && /^\d+\.\d \/ 64 KiB$/.test(beforeCharter.budget)
        && beforeCharter.enabled === false
        && afterCharter.hidden === false
        // 真模板（CHARTER_TEMPLATE）：`# <bot 名>` + 身份/职责/边界/工作方式 四节
        && /^# builder/.test(afterCharter.text) && afterCharter.text.includes("身份")
        && afterCharter.text.includes("工作方式")
        && afterCharter.hasScript === false,
      { budget: beforeCharter.budget, sub: beforeCharter.sub.slice(0, 40),
        textLen: afterCharter.text.length });
    await snap("07-settings-memory");

    await page.click('#st-nav .st-nav-item[data-st="workspace"]');
    await page.waitForFunction(
      () => /^\d+ 个$/.test(document.getElementById("st-worktree-count")?.textContent || "—"),
      { timeout: 15000 },
    );
    const workspace = await page.evaluate(() => {
      const limit = document.getElementById("st-checkout-limit");
      return {
        root: document.getElementById("st-state-root").textContent,
        count: document.getElementById("st-worktree-count").textContent,
        text: document.querySelector('[data-stpane="workspace"]').textContent,
        rootIsAbsolute: document.getElementById("st-state-root").textContent.startsWith("/"),
        limit: {
          value: limit.value, type: limit.type, min: limit.min, max: limit.max,
          disabled: limit.disabled,
          saveDisabled: document.getElementById("st-checkout-limit-save").disabled,
          rowM5: Boolean(limit.closest(".st-row").querySelector(".st-tag.m5")),
        },
      };
    });
    check("S16 工作区：状态根是**真实的绝对路径**、工作区个数来自 worktree.list、checkout 上限是真数字设置",
      workspace.rootIsAbsolute && workspace.root === stateHome
        && /^\d+ 个$/.test(workspace.count)
        && workspace.text.includes("1 个 worktree")
        && workspace.text.includes("仅 Bot 工作区")
        && workspace.limit.type === "number" && workspace.limit.value === "8"
        && workspace.limit.min === "1" && workspace.limit.max === "64"
        && !workspace.limit.disabled && !workspace.limit.saveDisabled && !workspace.limit.rowM5,
      workspace);

    // U27 · checkout 上限：服务端范围校验（99 被拒、note 说出 1 到 64、输入回到服务端的值
    // 8 而不是夹紧成 64），合法值 2 落 settings.json，刷新后输入仍是 2。最后恢复默认 8。
    await page.waitForFunction(
      () => {
        const el = document.getElementById("st-checkout-limit");
        return el && !el.disabled && el.value === "8";
      },
      { timeout: 15000 },
    );
    await page.evaluate(() => {
      document.getElementById("st-checkout-limit").value = "99";
      document.getElementById("st-checkout-limit-save").click();
    });
    await page.waitForFunction(
      () => document.getElementById("st-note").textContent.includes("1 到 64")
        && document.getElementById("st-note").dataset.tone === "error",
      { timeout: 10000 },
    );
    const limitRefused = await page.evaluate(() => ({
      note: document.getElementById("st-note").textContent,
      value: document.getElementById("st-checkout-limit").value,
    }));
    await page.evaluate(() => {
      document.getElementById("st-checkout-limit").value = "2";
      document.getElementById("st-checkout-limit-save").click();
    });
    await page.waitForFunction(
      () => document.getElementById("st-note").textContent === "已保存。"
        && !document.getElementById("st-checkout-limit").disabled,
      { timeout: 10000 },
    );
    const limitFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 30000 },
    );
    await openSettings(page);
    await page.click('#st-nav .st-nav-item[data-st="workspace"]');
    await page.waitForFunction(
      () => document.getElementById("st-checkout-limit").value === "2",
      { timeout: 15000 },
    );
    const limitReloaded = await page.evaluate(() => ({
      value: document.getElementById("st-checkout-limit").value,
      rowM5: Boolean(document.getElementById("st-checkout-limit").closest(".st-row")
        .querySelector(".st-tag.m5")),
    }));
    check("U27-checkout-cap checkout 上限：真数字设置（1–64），服务端拒绝越界并说明范围，保存后刷新仍是它",
      limitRefused.note.includes("1 到 64") && limitRefused.value === "8"
        && limitFile.checkoutLimit === 2 && limitReloaded.value === "2" && !limitReloaded.rowM5,
      { refused: limitRefused, file: limitFile.checkoutLimit, reloaded: limitReloaded });
    await page.evaluate(() => {
      document.getElementById("st-checkout-limit").value = "8";
      document.getElementById("st-checkout-limit-save").click();
    });
    await page.waitForFunction(
      () => document.getElementById("st-note").textContent === "已保存。"
        && document.getElementById("st-checkout-limit").value === "8",
      { timeout: 10000 },
    );

    // =====================================================================
    // U07-S17 / U30-S01：更新面板 —— 活的「检查更新」按钮，三态如实
    // =====================================================================
    await page.click('#st-nav .st-nav-item[data-st="update"]');
    await sleepMs(80);
    const update = await page.evaluate(() => {
      const pane = document.querySelector('[data-stpane="update"]');
      const button = document.getElementById("st-update-check");
      const result = document.getElementById("st-update-result");
      const command = document.getElementById("st-update-command");
      return {
        version: document.getElementById("st-version").textContent,
        // Q05 D3：同样从页面自己的 meta 取版本，不写死一个字面量（每次发版都会变红）
        meta: (document.querySelector('meta[name="postel-version"]') || {}).content || "",
        text: pane.textContent,
        state: result ? result.dataset.state : "",
        resultText: result ? result.textContent : "",
        commandText: command ? command.textContent : "",
        commandHidden: command ? command.hidden : true,
        disabled: button ? button.disabled : true,
        wired: button ? button.dataset.wired : "",
      };
    });
    check("S17 更新：版本只取内核注入的 meta（无 · M4）、发布源 PyPI、活的「检查更新」按钮，初始不冒充已是最新",
      update.meta !== "" && update.version === update.meta
        && !String(update.version).includes("· M4")
        && update.text.includes("PyPI · postel-studio")
        && update.text.includes("检查更新") && update.disabled === false
        && update.wired === "update" && update.state === "idle"
        && !String(update.text).includes("已是最新") && !String(update.text).includes("M5")
        && update.commandHidden === true && release.state.seen.length === 0,
      { ...update, releaseSeen: release.state.seen.length });
    await snap("08-settings-update");

    // 一次点击 = 一次请求：两个同步 click；第二个落在 disabled 的按钮上（外加模块内的在途守卫）。
    await page.evaluate(() => {
      const button = document.getElementById("st-update-check");
      button.click();
      button.click();
    });
    await page.waitForFunction(
      () => document.getElementById("st-update-result")?.dataset.state === "update-available",
      { timeout: 20000 },
    );
    const updateNewer = await page.evaluate(() => {
      const button = document.getElementById("st-update-check");
      const result = document.getElementById("st-update-result");
      const command = document.getElementById("st-update-command");
      return {
        state: result.dataset.state, text: result.textContent,
        command: command.textContent, commandHidden: command.hidden,
        disabled: button.disabled, busy: button.getAttribute("aria-busy") || "",
      };
    });
    release.state.mode = "current";
    await page.click("#st-update-check");
    await page.waitForFunction(
      () => document.getElementById("st-update-result")?.dataset.state === "up-to-date",
      { timeout: 20000 },
    );
    const updateCurrent = await page.evaluate(() => {
      const result = document.getElementById("st-update-result");
      const command = document.getElementById("st-update-command");
      return { state: result.dataset.state, text: result.textContent,
        commandHidden: command.hidden, disabled: document.getElementById("st-update-check").disabled };
    });
    release.state.mode = "blocked";
    await page.click("#st-update-check");
    await page.waitForFunction(
      () => document.getElementById("st-update-result")?.dataset.state === "unknown",
      { timeout: 20000 },
    );
    const updateBlocked = await page.evaluate(() => {
      const result = document.getElementById("st-update-result");
      const command = document.getElementById("st-update-command");
      return { state: result.dataset.state, text: result.textContent,
        commandHidden: command.hidden, disabled: document.getElementById("st-update-check").disabled };
    });
    await sleepMs(150);
    const updateLog = kernel.output();
    check("U30-S01 检查更新：一次点击只查一次（桩见 3 次）、三态如实（有新版 99.0.0+命令 / 已是最新 / 查不到）、日志不写查询串",
      release.state.seen.length === 3
        && release.state.seen.every((url) => url.startsWith("/pypi/postel-studio/json"))
        && updateNewer.state === "update-available"
        && String(updateNewer.text).includes("有新版 99.0.0")
        && updateNewer.command === "uv tool install --upgrade postel-studio"
        && updateNewer.commandHidden === false && updateNewer.disabled === false
        && updateNewer.busy === ""
        && updateCurrent.state === "up-to-date"
        && String(updateCurrent.text).includes("已是最新")
        && String(updateCurrent.text).includes(currentVersion)
        && updateCurrent.commandHidden === true
        && updateBlocked.state === "unknown"
        && String(updateBlocked.text).startsWith("查不到：")
        && !String(updateBlocked.text).includes("已是最新")
        && updateBlocked.commandHidden === true && updateBlocked.disabled === false
        && updateLog.includes("/pypi/postel-studio/json")
        && !updateLog.includes("u30-acceptance-secret")
        && !updateLog.includes("token="),
      { seen: release.state.seen, newer: updateNewer, current: updateCurrent,
        blocked: updateBlocked, logHasTarget: updateLog.includes("/pypi/postel-studio/json"),
        logHasSecret: updateLog.includes("u30-acceptance-secret") });

    // =====================================================================
    // U07-S19：刷新后仍在（服务端真值）
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await openSettings(page);
    await page.click('#st-nav .st-nav-item[data-st="model"]');
    await sleepMs(200);
    // U11 起 provider/model 在页面里没有"手填一个值"的入口了，它的持久化由
    // `u11_model_panel.mjs#S14` 用真帧验；这条只留 U07 自己的三个服务端键。
    const reloadedModel = await page.evaluate(() => ({
      pane: Boolean(document.getElementById("st-providers")),
      addDisabled: document.getElementById("st-provider-add").disabled,
    }));
    await page.click('#st-nav .st-nav-item[data-st="approval"]');
    await sleepMs(120);
    // 刷新之后这三处都是**帧往返**的结果：等一下再读，而且读在页面里面一次完成——
    // 先 wait 再 evaluate 会在两次往返之间被下一帧重渲染，读回 `{}`（CI 上实测过一次红）。
    const reloadedApproval = await page
      .waitForFunction(
        () => {
          const button = document.querySelector("#st-approval button.on");
          return button ? { on: button.dataset.approval } : false;
        },
        { timeout: 15000 },
      )
      .then((handle) => handle.jsonValue());
    await page.click('#st-nav .st-nav-item[data-st="repo"]');
    await page.waitForFunction(
      () => document.querySelectorAll("#st-repo-policies [data-st-repo-row]").length >= 2,
      { timeout: 15000 },
    );
    await page.waitForFunction(
      (rowId) => document.querySelector(
        `[data-st-repo-row="${rowId}"] button.on`) !== null,
      { timeout: 15000 },
      firstRowId,
    );
    const reloadedPolicy = await page
      .waitForFunction(
        (rowId) => {
          const button = document.querySelector(`[data-st-repo-row="${rowId}"] button.on`);
          return button ? { on: button.dataset.repoPolicy } : false;
        },
        { timeout: 15000 },
        firstRowId,
      )
      .then((handle) => handle.jsonValue());
    check("S19 刷新后：审批模式与评审策略还是刚才存的那个（服务端真值）；模型面板重新读帧",
      reloadedApproval.on === "never" && reloadedPolicy.on === "manual"
        && reloadedModel.pane === true,
      { model: reloadedModel, approval: reloadedApproval, policy: reloadedPolicy });

    // U10 · U07-S19 的**外观半**：主题现在是服务端键 `settings.theme`（D04b D11），
    // 不是只写 localStorage。断言读三处：服务端文件、页面解析后的主题、控件回显。
    await page.click('#st-nav .st-nav-item[data-st="general"]');
    await sleepMs(120);
    await page.click('#st-theme button[data-theme-choice="light"]');
    await sleepMs(600);
    const themeFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 30000 },
    );
    const themeAfterReload = await page.evaluate(() => ({
      resolved: document.documentElement.getAttribute("data-theme"),
      stored: window.localStorage.getItem("postel.theme"),
    }));
    await openSettings(page);
    await sleepMs(250);
    const themeChoice = await page.evaluate(() =>
      document.querySelector('#st-theme button.on')?.dataset.themeChoice || null);
    check("U07-S19（拆行后的外观半）主题写进服务端 settings.json，刷新后仍是浅色",
      themeFile.theme === "light" && themeAfterReload.resolved === "light"
        && themeChoice === "light", { file: themeFile.theme, page: themeAfterReload, themeChoice });

    // =====================================================================
    // U07-S18 的后半句：断连 = 「已断开：设置未知」，控件全禁用（不静默保留）
    // =====================================================================
    await page.setOfflineMode(true);
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "disconnected",
      { timeout: 12000 },
    );
    await sleepMs(200);
    const offline = await page.evaluate(() => ({
      note: document.getElementById("st-note").textContent,
      tone: document.getElementById("st-note").dataset.tone,
      providerDisabled: document.getElementById("st-provider-add").disabled,
      modelDisabled: document.getElementById("st-default-model").disabled,
      approvalDisabled: Array.from(document.querySelectorAll("#st-approval button"))
        .every((b) => b.disabled),
      // U27: the two controls this slice wired join the same disconnected gate.
      identityDisabled: document.getElementById("st-identity-edit").disabled
        && document.getElementById("st-identity-name").disabled
        && document.getElementById("st-identity-save").disabled,
      limitDisabled: document.getElementById("st-checkout-limit").disabled
        && document.getElementById("st-checkout-limit-save").disabled,
    }));
    check("S18 断连：提示「已断开：设置未知」+ 真控件全禁用（不静默保留、不假装还能存）",
      /已断开/.test(offline.note) && offline.tone === "error"
        && offline.providerDisabled && offline.modelDisabled && offline.approvalDisabled
        && offline.identityDisabled && offline.limitDisabled,
      offline);
    await snap("09-settings-disconnected");
    await page.setOfflineMode(false);
    // `#reconnect` 在 connected 态是 CSS 隐藏的（原型如此），所以用 DOM click 触发"真按钮"
    await page.evaluate(() => document.getElementById("reconnect").click());
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 20000 },
    );

    // =====================================================================
    // U07-S20：三条关闭路径 + 焦点回齿轮
    // =====================================================================
    const closes = [];
    // ✕
    await page.click('#settings-modal .st-x');
    await sleepMs(260);
    closes.push(await page.evaluate(() => ({
      hidden: document.getElementById("settings-modal").hidden,
      focus: document.activeElement.id,
      expanded: document.getElementById("open-settings").getAttribute("aria-expanded"),
    })));
    // 遮罩
    await openSettings(page);
    await page.mouse.click(8, 8);   // 面板外（遮罩上）
    await sleepMs(260);
    closes.push(await page.evaluate(() => ({
      hidden: document.getElementById("settings-modal").hidden,
      focus: document.activeElement.id,
      expanded: document.getElementById("open-settings").getAttribute("aria-expanded"),
    })));
    // Escape
    await openSettings(page);
    await page.keyboard.press("Escape");
    await sleepMs(260);
    closes.push(await page.evaluate(() => ({
      hidden: document.getElementById("settings-modal").hidden,
      focus: document.activeElement.id,
      expanded: document.getElementById("open-settings").getAttribute("aria-expanded"),
    })));
    check("S20 ✕ / 遮罩 / Escape 三条都关，焦点每次都回到 #open-settings，aria-expanded 归 false",
      closes.every((c) => c.hidden === true && c.focus === "open-settings"
        && c.expanded === "false"),
      closes);

    // =====================================================================
    // U07-S01（第二档视口）+ 边界 B6：1280×800 与 1024×600
    // =====================================================================
    await page.setViewport({ width: 1280, height: 800, deviceScaleFactor: 1 });
    await openSettings(page);
    const panel1280 = await geo(page, "#settings-modal .st-panel");
    check("S01 1280×800：面板仍居中、尺寸不溢出（max-width/height 生效）",
      Math.abs((panel1280.left + panel1280.width / 2) - 640) <= 1
        && Math.abs((panel1280.top + panel1280.height / 2) - 400) <= 1
        && panel1280.width <= 1280 - 40 && panel1280.height <= 800 - 60,
      { width: panel1280.width, height: panel1280.height, left: panel1280.left,
        top: panel1280.top });
    await snap("10-settings-1280");

    await page.setViewport({ width: 1024, height: 600, deviceScaleFactor: 1 });
    await sleepMs(150);
    const tiny = await geo(page, "#settings-modal .st-panel");
    const tinyScroll = await page.evaluate(() => {
      const nav = document.getElementById("st-nav");
      const panes = document.getElementById("st-panes");
      return {
        navOverflow: getComputedStyle(nav).overflow,
        panesOverflow: getComputedStyle(panes).overflow,
        navScrollable: nav.scrollHeight >= nav.clientHeight,
        panesInView: panes.getBoundingClientRect().bottom <= window.innerHeight + 1,
      };
    });
    check("B6 1024×600：面板收进视口（calc(100vw-40px)/calc(100vh-60px)），导航与面板各自可滚",
      tiny.width <= 1024 - 40 && tiny.height <= 600 - 60
        && tiny.top >= 0 && tiny.bottom <= 600
        && tinyScroll.navOverflow === "auto" && tinyScroll.panesOverflow === "auto"
        && tinyScroll.panesInView,
      { width: tiny.width, height: tiny.height, top: tiny.top, bottom: tiny.bottom,
        ...tinyScroll });
    await snap("11-settings-1024");
    await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });

    // =====================================================================
    // U07-S18 的键盘一半 + 边界 B7：只用键盘开/切/关；禁用控件 Tab 跳过
    // =====================================================================
    await page.keyboard.press("Escape");
    await sleepMs(260);
    await page.focus("#open-settings");
    await page.keyboard.press("Enter");
    await page.waitForFunction(
      () => !document.getElementById("settings-modal").hidden, { timeout: 5000 });
    await sleepMs(120);
    const keyboardOpen = await page.evaluate(() => ({
      hidden: document.getElementById("settings-modal").hidden,
      focusInPanel: document.getElementById("settings-modal").contains(document.activeElement),
      focusId: document.activeElement.dataset.st || document.activeElement.id,
    }));
    // Tab 走一圈：禁用控件不该出现（焦点永远不落在 disabled 上）
    const tabStops = [];
    for (let i = 0; i < 26; i += 1) {
      await page.keyboard.press("Tab");
      tabStops.push(await page.evaluate(() => {
        const el = document.activeElement;
        return {
          id: el.id || el.dataset.st || el.className || el.tagName,
          disabled: Boolean(el.disabled),
          inPanel: document.getElementById("settings-modal").contains(el),
        };
      }));
    }
    check("B7 键盘：Enter 打开后焦点在面板里；Tab 26 次没有一次落在禁用的 M5 控件上",
      keyboardOpen.hidden === false && keyboardOpen.focusInPanel
        && tabStops.every((s) => s.disabled === false && s.inPanel),
      { open: keyboardOpen,
        bad: tabStops.map((s, i) => ({ i, ...s })).filter((s) => s.disabled || !s.inPanel) });
    await page.keyboard.press("Escape");
    await sleepMs(260);

    // =====================================================================
    // U07-S19：时区 / 语言是**页面真的用了**的值 —— 改一次，预览按新时区/新写法**就地**重画
    // （日期写法只有一份：内核注入 pattern，页面用 Intl 的分段结果组装它；不整页 reload）
    // =====================================================================
    await openSettings(page);
    await page.click('#st-nav .st-nav-item[data-st="general"]');
    await sleepMs(150);
    const beforeTz = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-timezone"),
      preview: document.getElementById("st-tz-preview").textContent,
    }));
    await page.select("#st-timezone", "UTC");
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-timezone") === "UTC"
        && document.getElementById("st-tz-preview").textContent.includes("（UTC）")
        && document.getElementById("status")?.dataset.state === "connected",
      { timeout: 15000 },
    );
    await sleepMs(300);
    const afterTz = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-timezone"),
      preview: document.getElementById("st-tz-preview").textContent,
      panelOpen: !document.getElementById("settings-modal").hidden,
    }));
    const tzFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    const hourOf = (text) => Number((String(text).match(/ (\d{2}):(\d{2})/) || [])[1]);
    const shHour = hourOf(beforeTz.preview);
    const utcHour = hourOf(afterTz.preview);
    check("S19 时区：存 UTC 后整页重画 —— html[data-timezone]=UTC、预览按 UTC 渲染（比原时区早 8 小时）",
      beforeTz.attr === "Asia/Shanghai" && /Asia\/Shanghai/.test(beforeTz.preview)
        && afterTz.attr === "UTC" && /（UTC）/.test(afterTz.preview)
        && beforeTz.preview !== afterTz.preview
        && Number.isFinite(shHour) && Number.isFinite(utcHour)
        && ((shHour - utcHour + 24) % 24) === 8
        && afterTz.panelOpen && tzFile.timezone === "UTC",
      { before: beforeTz, after: afterTz, file: tzFile.timezone });

    await page.select("#st-locale", "en");
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-locale") === "en"
        && /^现在：[A-Z][a-z]{2} /.test(document.getElementById("st-tz-preview").textContent),
      { timeout: 15000 },
    );
    await sleepMs(300);
    const afterLocale = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute("data-locale"),
      preview: document.getElementById("st-tz-preview").textContent,
      value: document.getElementById("st-locale").value,
      panelOpen: !document.getElementById("settings-modal").hidden,
    }));
    const localeFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("S19 语言：存 en 后预览改成英文日期写法（只改时间/日期，界面文案仍是中文）",
      afterLocale.attr === "en" && afterLocale.value === "en"
        && /^现在：[A-Z][a-z]{2} \d{1,2}, \d{4} \d{2}:\d{2}（UTC）$/.test(afterLocale.preview)
        && afterLocale.panelOpen && localeFile.locale === "en",
      { ...afterLocale, file: localeFile.locale });

    // =====================================================================
    // U07-S19：两个聊天开关是**真行为**（关掉后 Enter 不再走 composer 的发送处理器；
    // 关掉工具活动后 `.rkb-act` 工具卡不再显示）。U29 把另外两个开关（流式回复 / 自动加载
    // 网络图片）也接线了：下面接着验证四个开关都是真控件、写盘、恢复默认。
    // =====================================================================
    await page.evaluate(() => {
      const box = document.getElementById("st-enter-to-send");
      if (box.checked) { box.click(); }
    });
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-chat-enter") === "newline",
      { timeout: 8000 });
    const enterOff = await page.evaluate(() => {
      const input = document.getElementById("rkc-input");
      const saved = input.value;
      input.value = "";
      const ev = new KeyboardEvent("keydown",
        { key: "Enter", bubbles: true, cancelable: true });
      input.dispatchEvent(ev);
      const out = { prevented: ev.defaultPrevented, value: input.value };
      input.value = saved;
      return out;
    });
    await sleepMs(400);
    const chatFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("S19 按 Enter 发送：关掉后 composer 的发送处理器收不到 Enter（不再 preventDefault），且落盘",
      enterOff.prevented === false && chatFile.chatPreferences.enterToSend === false,
      { enter: enterOff, file: chatFile.chatPreferences });

    await page.evaluate(() => {
      const box = document.getElementById("st-show-tool-activity");
      if (box.checked) { box.click(); }
    });
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-tool-activity") === "off",
      { timeout: 8000 });
    const toolDisplay = await page.evaluate(() => {
      const probe = document.createElement("div");
      probe.className = "rkb-act";
      document.body.appendChild(probe);
      const display = getComputedStyle(probe).display;
      probe.remove();
      return display;
    });
    await sleepMs(400);
    const toolFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("S19 显示工具活动：关掉后 .rkb-act 工具卡不显示（节点还留着），且落盘",
      toolDisplay === "none" && toolFile.chatPreferences.showToolActivity === false,
      { display: toolDisplay, file: toolFile.chatPreferences });

    // U29：原先的两个 M5 开关现在也是真控件——有 id、data-wired="settings"、可点、进同一份
    // chatPreferences；点一下属性立刻变，落盘的也是四个键的整份对象。
    const chatSwitches = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll(
        '[data-stpane="general"] .st-switch input'));
      return rows.map((input) => ({
        id: input.id || "", disabled: input.disabled,
        wired: input.dataset.wired || "", checked: input.checked,
      }));
    });
    check("S19 聊天段四个开关都是真控件（U29 接线流式回复 / 自动加载网络图片，无 M5、无 disabled）",
      chatSwitches.length === 4
        && chatSwitches.every((row) => row.wired === "settings" && row.disabled === false)
        && ["st-enter-to-send", "st-show-tool-activity", "st-stream-replies",
          "st-auto-load-images"].every((id) => chatSwitches.some((row) => row.id === id)),
      chatSwitches);

    await page.evaluate(() => {
      const box = document.getElementById("st-stream-replies");
      if (box.checked) { box.click(); }
    });
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-chat-stream") === "off",
      { timeout: 8000 });
    await page.waitForFunction(
      () => !document.getElementById("st-auto-load-images").disabled, { timeout: 8000 });
    await sleepMs(120);
    const streamFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    await page.evaluate(() => {
      const box = document.getElementById("st-auto-load-images");
      if (!box.checked) { box.click(); }
    });
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-chat-images") === "on",
      { timeout: 8000 });
    await page.waitForFunction(
      () => !document.getElementById("st-stream-replies").disabled, { timeout: 8000 });
    await sleepMs(120);
    const imageFile = JSON.parse(await readFile(join(stateHome, "settings.json"), "utf8"));
    check("S19 U29：关流式 / 开图片 → html 属性与 settings.json 的四个键一起变（真接线）",
      streamFile.chatPreferences.streamReplies === false
        && imageFile.chatPreferences.streamReplies === false
        && imageFile.chatPreferences.autoLoadImages === true
        && imageFile.chatPreferences.enterToSend === false
        && imageFile.chatPreferences.showToolActivity === false,
      { stream: streamFile.chatPreferences, images: imageFile.chatPreferences });

    // 收尾：把四个开关恢复成默认（Enter / 工具活动 / 流式 开，自动加载图片 关）。
    // 一次只发一个 settings.set（面板的写闸）：逐个点、等它落盘（输入重新可用）再点下一个。
    for (const [id, want] of [
      ["st-enter-to-send", true], ["st-show-tool-activity", true],
      ["st-stream-replies", true], ["st-auto-load-images", false],
    ]) {
      await page.waitForFunction(
        (boxId) => {
          const box = document.getElementById(boxId);
          return box && !box.disabled;
        }, { timeout: 8000 }, id);
      await page.evaluate((boxId, wanted) => {
        const box = document.getElementById(boxId);
        if (box.checked !== wanted) { box.click(); }
      }, id, want);
      await sleepMs(250);
    }
    await page.waitForFunction(
      () => document.documentElement.getAttribute("data-chat-enter") === "send"
        && document.documentElement.getAttribute("data-tool-activity") === "on"
        && document.documentElement.getAttribute("data-chat-stream") === "on"
        && document.documentElement.getAttribute("data-chat-images") === "off"
        && !document.getElementById("st-stream-replies").disabled,
      { timeout: 15000 });
    await sleepMs(350);

    // =====================================================================
    // 收尾：没有 console 错误 / 未捕获异常
    // =====================================================================
    check("页面没有 console 错误、没有未捕获异常",
      consoleErrors.length === 0 && pageErrors.length === 0,
      { console: consoleErrors.slice(0, 3), page: pageErrors.slice(0, 3) });

    // ---- 截图归档（docs/design/shots/u07/）----
    const archive = shotsDir("u07");
    await mkdir(archive, { recursive: true });
    for (const name of [
      "01-settings-dark-1440.png", "02-settings-light-1440.png", "03-settings-system-light.png",
      "04-settings-model.png", "05-settings-approval.png", "06-settings-repo.png",
      "07-settings-memory.png", "08-settings-update.png", "09-settings-disconnected.png",
      "10-settings-1280.png", "11-settings-1024.png",
    ]) {
      const source = join(shots, name);
      if (existsSync(source)) await writeFile(join(archive, name), await readFile(source));
    }
    process.stdout.write(`截图归档：${archive}\n`);
  } finally {
    await browser.close().catch(() => {});
    await stopKernel(kernel);
    const logPath = join(work, "kernel.log");
    const kernelOutput = kernel && kernel.output ? kernel.output() : "";
    await writeFile(logPath, kernelOutput, "utf8");
    process.stdout.write(`内核日志：${logPath}\n截图目录：${shots}\n`);
    if (/WebSocket.*[?]ticket=(?!<REDACTED>)/.test(kernelOutput)) {
      failures += 1;
      process.stdout.write("CHECK ✗ 内核日志里出现了未脱敏的 ticket\n");
    }
    await release.close().catch(() => {});
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ ${failures} 项失败（共 ${checks} 项）\n`);
    process.exit(1);
  }
    process.stdout.write(
      `\n✅ U07 浏览器验收全部通过（${checks} 项 CHECK：居中/几何两档视口 / 7 项导航与切换 / `
      + "控件度量 / 真设置（外观·审批·评审策略·记忆工作区·密度·语言·时区·四个聊天开关）"
      + "+ 归 U11 的模型面板 / "
      + "system 跟着 OS 当场变 / 两套对比度 / M5 真 disabled / "
      + "刷新后仍在 / 断连=设置未知 / 三条关闭路径 / 纯键盘）\n",
    );
}

main().catch((error) => {
  process.stdout.write(`\n❌ 剧本崩溃：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
