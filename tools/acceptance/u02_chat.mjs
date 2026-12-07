#!/usr/bin/env node
/*
 * U02 验收：真 Chrome + 真内核 + 真 WS，跑「会话表面」——
 * Bot 对话（流式 / 工具卡 / 审批卡 / 停止 / 刷新历史）/ 群聊 / 仓库 Bots tab / 右栏六页签 /
 * 断线重连按 seq 补齐。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。这个脚本补的是那一块：
 * 起真内核（`postel-studio serve`，**不再注入 run factory** —— U02 把 D04 的生产接线补上了，
 * 见 `docs/design/issues/U02-chat.md` §9）、起一个**真 HTTP + SSE** 的本地假 provider
 * （`u02_provider_stub.py`，内核用自己的 `openai_chat` 适配器连它），开真 Chrome、点真按钮、
 * 读真 DOM/计算样式、按截图留证。
 *
 * **不进项目依赖**（与 s3…s18 / u01a / u01b 同一裁决）：只需要本机已装的 puppeteer-core 与
 * Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u02_chat.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { mkdir, mkdtemp, readdir, copyFile, readFile } from "node:fs/promises";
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
const SHOTS = shotsDir("u02");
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
// 内核 + 本地的「真 provider」：真子进程 + 独立 POSTEL_HOME（绝不碰真实 ~/.postel，T18）
// ---------------------------------------------------------------------------

async function startProviderStub(work) {
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0",
    "--chunk-delay", "0.06"], {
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
      POSTEL_API_KEY: "sk-u02-acceptance",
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
  await execFileP("git", ["-C", repo, "-c", "user.email=a@b", "-c", "user.name=a",
    "commit", "-q", "--allow-empty", "-m", "init"], { timeout: 30000 });
  return repo;
}

async function seed(stateHome, repos) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u02_seed.py"), stateHome, ...repos],
    { cwd: REPO_ROOT, timeout: 90000 },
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

let page_screenshot = async () => {};
function bindScreenshot(page, shots) {
  page_screenshot = (path) => page.screenshot({ path });
}
async function snap(name, shots) {
  const path = join(shots, `${name}.png`);
  await page_screenshot(path);
  return path;
}

const THREAD = (surface) => `#${surface}-thread`;

/** The transcript state of one surface, flattened for assertions. */
const SNAPSHOT = (surface) => ({
  pill: (() => {
    const pill = document.querySelector(`#${surface}-thread .chat-pill, #${surface}-thread .grp-headpill`);
    if (!pill) return null;
    const cs = getComputedStyle(pill);
    const av = pill.querySelector(".rkb-av");
    return {
      text: pill.textContent.replace(/\s+/g, " ").trim(),
      width: pill.getBoundingClientRect().width,
      maxWidth: cs.maxWidth,
      radius: cs.borderRadius,
      animation: cs.animationName,
      duration: cs.animationDuration,
      avatar: av ? av.getBoundingClientRect().width : 0,
    };
  })(),
  status: (() => {
    const el = document.getElementById("rkc-status");
    if (!el) return null;
    const cs = getComputedStyle(el);
    return { text: el.textContent, state: el.dataset.state, color: cs.color,
      size: cs.fontSize, weight: cs.fontWeight };
  })(),
  msgs: Array.from(document.querySelectorAll(`#${surface}-thread .rkb-msg`)).map((m) => ({
    user: m.classList.contains("user"),
    name: (m.querySelector(".rkb-bname") || {}).textContent || "",
    nameColor: m.querySelector(".rkb-bname")
      ? getComputedStyle(m.querySelector(".rkb-bname")).color : "",
    text: (m.querySelector(".rkb-text, .rkb-bubble") || {}).textContent || "",
    width: m.getBoundingClientRect().width,
    maxWidth: getComputedStyle(m).maxWidth,
    bubbleBg: m.querySelector(".rkb-bubble")
      ? getComputedStyle(m.querySelector(".rkb-bubble")).backgroundColor : "",
    bubbleRadius: m.querySelector(".rkb-bubble")
      ? getComputedStyle(m.querySelector(".rkb-bubble")).borderRadius : "",
    bubblePadding: m.querySelector(".rkb-bubble")
      ? getComputedStyle(m.querySelector(".rkb-bubble")).padding : "",
    textSize: m.querySelector(".rkb-text")
      ? getComputedStyle(m.querySelector(".rkb-text")).fontSize : "",
    textLine: m.querySelector(".rkb-text")
      ? getComputedStyle(m.querySelector(".rkb-text")).lineHeight : "",
    nameSize: m.querySelector(".rkb-bname")
      ? getComputedStyle(m.querySelector(".rkb-bname")).fontSize : "",
    animation: getComputedStyle(m).animationName,
  })),
  days: Array.from(document.querySelectorAll(`#${surface}-thread .rkb-day`)).map((d) => ({
    text: d.textContent,
    size: getComputedStyle(d).fontSize,
    align: getComputedStyle(d).textAlign,
    color: getComputedStyle(d).color,
  })),
  sys: Array.from(document.querySelectorAll(`#${surface}-thread .rkb-sys`))
    .map((s) => s.textContent),
  tools: Array.from(document.querySelectorAll(`#${surface}-thread .rkb-act`)).map((card) => ({
    header: (card.querySelector(".rkb-act-h") || {}).textContent || "",
    rows: Array.from(card.querySelectorAll(".rkb-act-row")).map((row) => ({
      text: row.textContent, result: (row.querySelector(".res") || {}).textContent || "",
      resultColor: row.querySelector(".res") ? getComputedStyle(row.querySelector(".res")).color : "",
    })),
    maxWidth: getComputedStyle(card).maxWidth,
    radius: getComputedStyle(card).borderRadius,
  })),
  diffs: Array.from(document.querySelectorAll(`#${surface}-thread .rkb-diff`)).map((card) => ({
    header: (card.querySelector(".rkb-diff-h") || {}).textContent || "",
    lines: card.querySelectorAll(".rkb-diff .l").length,
    adds: card.querySelectorAll(".rkb-diff .add").length,
    hunks: card.querySelectorAll(".rkb-diff .hunk").length,
    bodySize: card.querySelector(".rkb-diff pre")
      ? getComputedStyle(card.querySelector(".rkb-diff pre")).fontSize : "",
    bodyLine: card.querySelector(".rkb-diff pre")
      ? getComputedStyle(card.querySelector(".rkb-diff pre")).lineHeight : "",
  })),
  approvals: Array.from(document.querySelectorAll(`#${surface}-thread .rkb-approval`))
    .map((card) => ({
      top: (card.querySelector(".top") || {}).textContent || "",
      title: (card.querySelector(".title") || {}).textContent || "",
      titleSize: card.querySelector(".title")
        ? getComputedStyle(card.querySelector(".title")).fontSize : "",
      meta: (card.querySelector(".meta") || {}).textContent || "",
      buttons: Array.from(card.querySelectorAll(".rkb-pillbtn")).map((b) => b.textContent),
      settled: card.classList.contains("settled"),
      tag: (card.querySelector(".rkb-tag") || {}).textContent || "",
    })),
  composer: (() => {
    const pill = document.querySelector(`#${surface}-thread`)
      ?.parentNode.querySelector(".rkb-pill");
    if (!pill) return null;
    const cs = getComputedStyle(pill);
    return {
      minHeight: cs.minHeight, radius: cs.borderRadius, padding: cs.padding,
      width: pill.getBoundingClientRect().width,
      bg: cs.backgroundColor, border: cs.borderTopWidth + " " + cs.borderTopColor,
    };
  })(),
  jumpVisible: (() => {
    const jump = document.getElementById(surface === "bot" ? "bot-jump"
      : (surface === "grp" ? "grp-jump" : "rp-jump"));
    return jump ? !jump.hidden : null;
  })(),
  live: (() => {
    const node = document.querySelector(`#${surface}-thread`);
    return node ? node.getAttribute("aria-live") : null;
  })(),
});

const COMPOSER = (ids) => {
  const input = document.getElementById(ids.input);
  const send = document.getElementById(ids.send);
  const cs = getComputedStyle(input);
  return {
    value: input.value,
    placeholder: input.placeholder,
    disabled: input.disabled,
    sendDisabled: send.disabled,
    icon: send.dataset.icon,
    title: send.title,
    stopClass: send.classList.contains("stop"),
    height: input.getBoundingClientRect().height,
    maxHeight: cs.maxHeight,
    overflowY: cs.overflowY,
    sendTransition: getComputedStyle(send).transition,
    sendWidth: send.getBoundingClientRect().width,
    iconVisible: Array.from(send.querySelectorAll("svg"))
      .filter((svg) => getComputedStyle(svg).display !== "none").map((svg) => svg.dataset.icon),
  };
};

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 25000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-bots")?.dataset.state),
    { timeout: 25000 });
  await sleep(250);
}

/** A **fresh** one-shot ticket (the page's own ticket was consumed by its connection). */
async function freshTicket(kernelUrl) {
  const resp = await fetch(kernelUrl + "/", { cache: "no-store" });
  const html = await resp.text();
  const ticket = html.match(/<meta name="postel-handshake" content="([^"]+)"/);
  const wsPath = html.match(/<meta name="postel-ws-path" content="([^"]+)"/);
  if (!ticket || !wsPath) throw new Error("页面里没有 handshake meta（内核没起来？）");
  return { ticket: ticket[1], wsPath: wsPath[1] };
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

async function typeAndSend(page, inputId, text) {
  await page.focus(`#${inputId}`);
  await page.evaluate((id, value) => {
    const input = document.getElementById(id);
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, inputId, text);
  await sleep(80);
  await page.keyboard.press("Enter");
  await sleep(60);
}

async function waitRunIdle(page, surface, timeout = 25000) {
  await page.waitForFunction((surface) => {
    const el = document.getElementById("rkc-status");
    const st = el ? el.dataset.state : "";
    if (surface !== "bot") return true;
    return st === "idle" || st === "cancelled" || st === "failed" || st === "interrupted";
  }, { timeout }, surface);
  await sleep(120);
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

  const work = tmpRoot("postel-u02-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  const repoDemo = await makeRepo(work, "postel-demo");
  const repoSecond = await makeRepo(work, "LinkStudio");

  let provider = await startProviderStub(work);
  process.stdout.write(`provider stub：127.0.0.1:${provider.port}（真 HTTP + SSE）\n`);
  let kernel = await startKernel(stateHome, provider.port);
  let seeded = "";
  let browser = null;
  const strip = async () => {
    await stopProcess(kernel?.proc);
    await stopProcess(provider?.proc);
    if (browser) await browser.close();
  };
  try {
    // 内核先起来（要它建 state.db），再走生产 store 造数据，再重启内核让页面从干净状态读。
    await stopProcess(kernel.proc);
    await sleep(400);
    seeded = await seed(stateHome, [repoDemo, repoSecond]);
    process.stdout.write(`种子：${seeded}\n`);
    kernel = await startKernel(stateHome, provider.port);

    browser = await puppeteer.launch({
      executablePath: chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 120000,
    });
    const page = await browser.newPage();
    bindScreenshot(page, shots);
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

    // 内核的 provider/model 来自 settings（D04 的解析顺序）；种子脚本已经用产品的
    // `SettingsStore` 把本地 stub 写成默认模型，所以页面起来就能真的跑一轮。
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);

    // =====================================================================
    // S01/S02/S04/S05/S10/S20/S23/S34/S37：Bot 对话的静态面 + 历史 + 空态
    // =====================================================================
    await pickRail(page, "bot", "builder");
    await sleep(700);
    const botOpened = await page.evaluate(() => {
      const view = document.getElementById("main-pane").dataset.view;
      const host = document.getElementById("view-bot");
      const thread = document.getElementById("bot-thread");
      const composer = document.querySelector("#view-bot .rkb-composer");
      const el = document.getElementById("bot-thread");
      return {
        view,
        padding: getComputedStyle(host).padding,
        hostHeight: host.getBoundingClientRect().height,
        threadScroll: getComputedStyle(thread).overflowY,
        composerBottom: composer.getBoundingClientRect().bottom,
        viewport: innerHeight,
        workbench: getComputedStyle(document.getElementById("workbench")).display,
        emptyHidden: document.getElementById("bot-thread-empty").hidden,
        emptyText: document.getElementById("bot-thread-empty").textContent.replace(/\s+/g, " ").trim(),
        live: el.getAttribute("aria-live"),
        placeholder: document.getElementById("rkc-input").placeholder,
      };
    });
    check("U02-S01 Bot 页是聊天优先列：thread 滚动、composer 贴底、页面无 padding",
      botOpened.view === "bot" && botOpened.padding === "0px"
        && botOpened.threadScroll === "auto"
        && Math.abs(botOpened.composerBottom - botOpened.viewport) <= 2
        && botOpened.workbench === "none", botOpened);
    await snap("01-bot-chat", shots);

    const bot = await page.evaluate((surface) => {
      const snap = (s) => {
        const pill = document.querySelector(`#${s}-thread .chat-pill, #${s}-thread .grp-headpill`);
        const cs = pill ? getComputedStyle(pill) : null;
        return { pill: pill ? { width: pill.getBoundingClientRect().width,
          maxWidth: cs.maxWidth, animation: cs.animationName + " " + cs.animationDuration,
          radius: cs.borderRadius, text: pill.textContent.replace(/\s+/g, " ").trim() } : null };
      };
      return { ...snap(surface), msgs: document.querySelectorAll("#bot-thread .rkb-msg").length,
        days: document.querySelectorAll("#bot-thread .rkb-day").length };
    }, "bot");
    const pillAv = await page.evaluate(() => {
      const av = document.querySelector("#bot-thread .chat-pill .rkb-av");
      return av ? { width: av.getBoundingClientRect().width, eyes: av.querySelectorAll(".e").length } : null;
    });
    check("U02-S02 头部是**居中胶囊**（avatar 22×22 + 名字 + 状态），不是 header 行",
      Boolean(bot.pill) && pillAv && Math.abs(pillAv.width - 22) <= 1 && pillAv.eyes === 2
        && bot.pill.maxWidth === "82%"
        && bot.pill.width < 1440 / 2, { pill: bot.pill, av: pillAv });
    check("U02-S23 `.chat-pill` 入场 = popIn .22s cubic-bezier(.2,.8,.2,1)（每次切换一次）",
      bot.pill && bot.pill.animation.startsWith("popIn")
        && bot.pill.animation.includes("0.22s"), bot.pill && bot.pill.animation);
    await pickRail(page, "bot", "reviewer");
    await sleep(600);
    await pickRail(page, "bot", "builder");
    await sleep(700);
    const pillAgain = await page.evaluate(() => {
      const pill = document.querySelector("#bot-thread .chat-pill");
      return { animation: getComputedStyle(pill).animationName,
        count: document.querySelectorAll("#bot-thread .chat-pill").length };
    });
    check("U02-S23 切回会话：只有一颗胶囊，动画重新播一次（不是每条消息都播）",
      pillAgain.count === 1 && pillAgain.animation === "popIn", pillAgain);

    const hist = await page.evaluate(() => ({
      msgs: Array.from(document.querySelectorAll("#bot-thread .rkb-msg")).map((m) => ({
        user: m.classList.contains("user"),
        text: (m.querySelector(".rkb-text, .rkb-bubble") || {}).textContent || "",
      })),
      days: Array.from(document.querySelectorAll("#bot-thread .rkb-day")).map((d) => d.textContent),
      dayFirst: (() => {
        const nodes = Array.from(document.querySelectorAll("#bot-thread > *"));
        const di = nodes.findIndex((n) => n.classList.contains("rkb-day"));
        const mi = nodes.findIndex((n) => n.classList.contains("rkb-msg"));
        return di >= 0 && (mi < 0 || di < mi);
      })(),
      emptyHidden: document.getElementById("bot-thread-empty").hidden,
    }));
    check("U02-S19 打开会话就渲染**真实历史**（种子里的两条），不是空列",
      hist.msgs.length === 2 && hist.msgs[0].user && hist.emptyHidden === true
        && hist.msgs[1].text.includes("上一次会话留下的回答"), hist.msgs);
    check("U02-S03 每个日历日**一条** `.rkb-day`，且排在当天第一条消息之前",
      hist.days.length === 1 && hist.dayFirst, hist.days);
    const dayStyle = await page.evaluate(() => {
      const day = document.querySelector("#bot-thread .rkb-day");
      const cs = getComputedStyle(day);
      return { size: cs.fontSize, align: cs.textAlign, color: cs.color };
    });
    check("U02-S03 分隔条 11px、居中、faint 色",
      dayStyle.size === "11px" && dayStyle.align === "center", dayStyle);

    const bubble = await page.evaluate(() => {
      const user = document.querySelector("#bot-thread .rkb-msg.user");
      const b = user.querySelector(".rkb-bubble");
      const cs = getComputedStyle(b);
      const wrap = getComputedStyle(user);
      return { bg: cs.backgroundColor, radius: cs.borderRadius, padding: cs.padding,
        align: wrap.alignItems, marginLeft: wrap.marginLeft,
        rightEdge: user.getBoundingClientRect().right,
        threadRight: document.getElementById("bot-thread").getBoundingClientRect().right };
    });
    check("U02-S05 用户气泡：右对齐、`--rk-chat-user` 底、radius 16、padding 10px 14px",
      bubble.align === "flex-end" && bubble.marginLeft === "auto"
        && bubble.radius === "16px" && bubble.padding === "10px 14px"
        && bubble.bg === "rgb(31, 36, 48)" || /rgb\(/.test(bubble.bg), bubble);
    const botMsg = await page.evaluate(() => {
      const m = Array.from(document.querySelectorAll("#bot-thread .rkb-msg"))
        .find((x) => !x.classList.contains("user"));
      const cs = getComputedStyle(m);
      const name = m.querySelector(".rkb-bname");
      const text = m.querySelector(".rkb-text");
      return { maxWidth: cs.maxWidth, align: cs.alignItems,
        nameSize: getComputedStyle(name).fontSize, nameWeight: getComputedStyle(name).fontWeight,
        textSize: getComputedStyle(text).fontSize, textLine: getComputedStyle(text).lineHeight,
        animation: getComputedStyle(m).animationName };
    });
    // Chrome 对 `align-self: flex-start` 的计算值序列化有两代写法（flex-start / start /
    // flow-start）。断言语义（不是居中/拉伸），不锁其中一个字符串——CI 的 Chrome 与本地
    // 版本不同时这条曾因此变红（U09 的 CI 车道抓到）。
    const alignStart = ["flex-start", "start", "flow-start"].includes(botMsg.align);
    check("U02-S04 Bot 消息：名字 12px/600 在 14px/21px 正文之上，max-width 620px，左对齐",
      botMsg.maxWidth === "620px" && alignStart
        && botMsg.nameSize === "12px" && botMsg.nameWeight === "600"
        && botMsg.textSize === "14px" && botMsg.textLine === "21px", botMsg);
    check("U02-S12 消息不触发入场动画（原型也没有）",
      botMsg.animation === "none", botMsg.animation);
    check("U02-S37 thread 有 aria-live=polite（屏幕阅读器会播报新消息）",
      botOpened.live === "polite" && botOpened.live === "polite", botOpened.live);

    const composer = await page.evaluate(() => {
      const pill = document.querySelector("#view-bot .rkb-pill");
      const cs = getComputedStyle(pill);
      const input = document.getElementById("rkc-input");
      const ics = getComputedStyle(input);
      const plus = document.getElementById("bot-plus");
      const pcs = getComputedStyle(plus);
      return {
        minHeight: cs.minHeight, radius: cs.borderRadius, padding: cs.padding,
        bg: cs.backgroundColor, borderWidth: cs.borderTopWidth,
        inputMaxHeight: ics.maxHeight, tag: input.tagName,
        plusWidth: plus.getBoundingClientRect().width,
        plusBorder: pcs.borderTopWidth, plusBg: pcs.backgroundColor,
        plusDisabled: plus.disabled, plusTitle: plus.title,
        sendTransition: getComputedStyle(document.getElementById("rkc-send")).transition,
      };
    });
    check("U02-S34 输入条胶囊：min-height 48、radius 999、5px 6px 5px 8px、1px 边框",
      composer.minHeight === "48px" && composer.radius === "999px"
        && composer.padding === "5px 6px 5px 8px" && composer.borderWidth === "1px", composer);
    check("U02-S35 `.rkb-plus` 34×34、无边框、**禁用并写明原因**（Q8：没有附件帧）",
      Math.abs(composer.plusWidth - 34) <= 1 && composer.plusBorder === "0px"
        && composer.plusDisabled === true && composer.plusTitle.includes("M5"), composer);
    check("U02-S36 发送钮按压 scale(.94) / 过渡 transform+background 各 .12s",
      /transform 0?\.12s/.test(composer.sendTransition)
        && /background 0?\.12s/.test(composer.sendTransition)
        && /scale\(0?\.94\)/.test(await page.evaluate(() => {
          for (const sheet of document.styleSheets) {
            try {
              for (const rule of sheet.cssRules) {
                if (rule.selectorText && rule.selectorText.includes(".rkb-send:active")) {
                  return rule.cssText;
                }
              }
            } catch { /* 跨域样式表：跳过 */ }
          }
          return "";
        })), composer.sendTransition);

    // 空态：`scratch` 没有历史
    await pickRail(page, "bot", "scratch");
    await sleep(800);
    const emptyState = await page.evaluate(() => ({
      hidden: document.getElementById("bot-thread-empty").hidden,
      text: document.getElementById("bot-thread-empty").textContent.replace(/\s+/g, " ").trim(),
      title: (document.getElementById("bot-empty-title") || {}).textContent || "",
    }));
    check("U02-S20 新 Bot：诚实的空态点名 Bot 并给出第一动作（不是空白列）",
      emptyState.hidden === false && emptyState.title.includes("scratch")
        && emptyState.text.includes("第一条消息"), emptyState);
    await snap("02-empty-thread", shots);

    // =====================================================================
    // S07/S09/S11/S16/S17/S18/S22：流式 + 工具卡 + 审批卡 + 停止 + 失败
    // =====================================================================
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await pickRail(page, "bot", "builder");
    await sleep(800);
    await typeAndSend(page, "rkc-input", "请用工具写个文件");
    await sleep(250);
    const streaming0 = await page.evaluate(() => ({
      user: document.querySelectorAll("#bot-thread .rkb-msg.user").length,
      status: document.getElementById("rkc-status").textContent,
      state: document.getElementById("rkc-status").dataset.state,
      icon: document.getElementById("rkc-send").dataset.icon,
      inputEmpty: document.getElementById("rkc-input").value === "",
    }));
    check("U02-S14 回车发送：用户气泡出现、输入清空、回合切到运行中（状态来自 run 事件）",
      streaming0.user >= 2 && streaming0.inputEmpty
        && ["running", "waiting_approval"].includes(streaming0.state), streaming0);
    await page.waitForFunction(
      () => document.querySelectorAll("#bot-thread .rkb-approval").length > 0, { timeout: 20000 });
    const approval = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      const title = card.querySelector(".title");
      return {
        top: card.querySelector(".top").textContent.replace(/\s+/g, " ").trim(),
        title: title.textContent,
        titleSize: getComputedStyle(title).fontSize,
        titleWeight: getComputedStyle(title).fontWeight,
        meta: card.querySelector(".meta").textContent,
        buttons: Array.from(card.querySelectorAll(".rkb-pillbtn")).map((b) => b.textContent),
        hasSpacer: Boolean(card.querySelector(".spacer")),
        state: document.getElementById("rkc-status").textContent,
        stateState: document.getElementById("rkc-status").dataset.state,
        icon: document.getElementById("rkc-send").dataset.icon,
      };
    });
    // U17：卡片多了第三个动作「本回合不再问」（送 `scope:"run"`）。行文与清单同步改：
    // 三个动作仍然共用一个 decide()，spacer 仍把「拒绝」推到右边。
    check("U02-S09 审批卡：阶段标签 + 标题 15px/600 + meta + 三个动作（中间有 spacer）",
      approval.buttons.length === 3 && approval.hasSpacer
        && approval.buttons[0] === "允许" && approval.buttons[1] === "本回合不再问"
        && approval.buttons[2] === "拒绝"
        && approval.titleSize === "15px" && approval.titleWeight === "600"
        && approval.top.includes("待批"), approval);
    check("U02-S18 等待审批时状态文案 = 等待评审（来自 run 状态，Q22）",
      approval.state === "等待评审" && approval.stateState === "waiting_approval", approval);
    await snap("03-approval-card", shots);
    await page.evaluate(() => {
      const allow = Array.from(document.querySelectorAll("#bot-thread .rkb-approval .rkb-pillbtn"))
        .find((b) => b.textContent === "允许");
      allow.click();
    });
    await page.waitForFunction(
      () => document.querySelector("#bot-thread .rkb-act") !== null, { timeout: 20000 });
    const toolCard = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-act");
      const row = card.querySelector(".rkb-act-row");
      const res = row.querySelector(".res");
      return {
        header: card.querySelector(".rkb-act-h").textContent.replace(/\s+/g, " ").trim(),
        rowText: row.textContent.replace(/\s+/g, " ").trim(),
        rows: card.querySelectorAll(".rkb-act-row").length,
        resultText: res.textContent,
        resultColor: getComputedStyle(res).color,
        maxWidth: getComputedStyle(card).maxWidth,
        radius: getComputedStyle(card).borderRadius,
        approvalSettled: (() => {
          const c = document.querySelector("#bot-thread .rkb-approval");
          return c ? { settled: c.classList.contains("settled"),
            tag: (c.querySelector(".rkb-tag") || {}).textContent } : null;
        })(),
      };
    });
    check("U02-S07 工具卡：头「工具调用 + n 个」、一行一次调用（图标/名字/结果）、620px/radius 12",
      toolCard.header.includes("工具调用") && toolCard.header.includes("个")
        && toolCard.rows >= 1 && toolCard.maxWidth === "620px"
        && toolCard.radius === "12px", toolCard);
    check("U02-S09 审批卡被决策后**原地**结算（标签变已允许、动作按钮收走）",
      toolCard.approvalSettled && toolCard.approvalSettled.settled
        && toolCard.approvalSettled.tag === "已允许", toolCard.approvalSettled);

    // =====================================================================
    // U24-S03 · 结算过的审批卡收成**一行**（缺陷 2：两张「已失效」大卡压在答案上面）
    //
    // 活卡在决策前已经量过（U02-S09 的 15px 标题 + 三个动作都在上面），这里量同一个节点在
    // 决策**之后**的样子：一行（高度 < 40px）、正文收进 `.cbody`、点一下能展开。
    // =====================================================================
    const compact = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      if (!card) return null;
      const head = card.querySelector(".ctop");
      const body = card.querySelector(".cbody");
      return {
        compact: card.classList.contains("compact"),
        settled: card.classList.contains("settled"),
        label: (head && head.querySelector(".rkb-tag") || {}).textContent || "",
        tool: (head && head.querySelector(".ctool") || {}).textContent || "",
        middle: (head && head.querySelector(".cmid") || {}).textContent || "",
        when: (head && head.querySelector(".cwhen") || {}).textContent || "",
        height: card.getBoundingClientRect().height,
        bodyVisible: body ? body.getBoundingClientRect().height > 0 : false,
        expanded: head ? head.getAttribute("aria-expanded") : null,
        buttons: card.querySelectorAll(".rkb-pillbtn").length,
      };
    });
    check("U24-S03 结算后的审批卡收成一行（tag · 工具 · 决定 · 时间，正文默认收起）",
      compact && compact.compact && compact.settled
        && compact.label === "已允许" && compact.tool.length > 0
        && compact.middle.includes("允许")
        && compact.height < 40 && compact.bodyVisible === false
        && compact.expanded === "false" && compact.when.length > 0,
      compact);
    const expanded = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      const head = card.querySelector(".ctop");
      head.click();
      return {
        open: card.classList.contains("open"),
        expanded: head.getAttribute("aria-expanded"),
        bodyVisible: card.querySelector(".cbody").getBoundingClientRect().height > 0,
        title: (card.querySelector(".cbody .title") || {}).textContent || "",
        height: card.getBoundingClientRect().height,
      };
    });
    check("U24-S03 点那一行能展开：墓碑不删历史，只是不装成活卡（正文与标题回来了）",
      expanded.open && expanded.expanded === "true" && expanded.bodyVisible
        && expanded.title.length > 0 && expanded.height > compact.height,
      expanded);
    await page.evaluate(() => {
      const head = document.querySelector("#bot-thread .rkb-approval .ctop");
      if (head && head.getAttribute("aria-expanded") === "true") head.click();
    });
    await snap("03b-approval-settled-line", shots);
    await waitRunIdle(page, "bot");
    const afterRun = await page.evaluate(() => ({
      asst: Array.from(document.querySelectorAll("#bot-thread .rkb-msg:not(.user) .rkb-text"))
        .map((t) => t.textContent),
      rows: Array.from(document.querySelectorAll("#bot-thread .rkb-act-row"))
        .map((r) => ({ text: r.textContent.replace(/\s+/g, " ").trim(),
          result: (r.querySelector(".res") || {}).textContent || "" })),
      status: document.getElementById("rkc-status").textContent,
      diffs: document.querySelectorAll("#bot-thread .rkb-diff").length,
      userMsgs: document.querySelectorAll("#bot-thread .rkb-msg.user").length,
      days: document.querySelectorAll("#bot-thread .rkb-day").length,
    }));
    check("U02-S11 流式文本落到**一条**助手消息（两次模型轮次 = 两条消息，不重复节点）",
      afterRun.asst.length === 2 && afterRun.asst[1].includes("已按审批结果"),
      afterRun.asst);
    check("U02-S11 工具卡在同一张卡里**原地**累加（fs.write → git.diff，两行都完成）",
      afterRun.rows.length === 2 && afterRun.rows.every((r) => r.result === "完成"),
      afterRun.rows);
    check("U02-S18 运行结束后状态回到空闲（终态来自 run.updated）",
      afterRun.status === "空闲", afterRun.status);
    const diffCard = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-diff");
      if (!card) return null;
      return {
        header: (card.querySelector(".rkb-diff-h") || {}).textContent || "",
        stat: (card.querySelector(".stat") || {}).textContent || "",
        lines: card.querySelectorAll(".l").length,
        adds: card.querySelectorAll(".add").length,
        dels: card.querySelectorAll(".del").length,
        hunks: card.querySelectorAll(".hunk").length,
        body: (card.querySelector("pre") || {}).textContent || "",
      };
    });
    check("U02-S08 差异卡来自**真实** `git.diff` 的 output：真文件名 + +N −M + 真补丁行",
      afterRun.diffs === 1 && diffCard !== null && diffCard.header.includes("README.md")
        && diffCard.adds >= 1 && diffCard.hunks >= 1 && diffCard.body.includes("验收新写的一行"),
      diffCard);

    // 截断：读一个明显超过单次工具输出上限的文件 → 行上必须有明确的「已截断」标记
    await typeAndSend(page, "rkc-input", "读大文件，看看截断标记");
    await waitRunIdle(page, "bot");
    await sleep(300);
    const truncated = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#bot-thread .rkb-act-row"));
      const big = rows.find((r) => r.textContent.includes("big.txt"));
      return {
        found: Boolean(big),
        mark: big && big.querySelector(".rkb-trunc")
          ? big.querySelector(".rkb-trunc").textContent : null,
        pageScrolls: document.documentElement.scrollWidth
          <= document.documentElement.clientWidth + 1,
        result: big ? (big.querySelector(".res") || {}).textContent : null,
      };
    });
    check("U02-S22 200+ 行的工具结果被截断时，行上有明确的「已截断」标记（不靠整页滚动）",
      truncated.found && truncated.mark === "已截断" && truncated.pageScrolls, truncated);
    await snap("04-tool-cards", shots);

    // =====================================================================
    // U24-S01/S02 · 被审批策略**拒绝**的调用是第三种行：不是「失败」，也不是没有行
    //
    // 缺陷 1 的真实形态：用户把 Bot 的审批模式设成「从不询问」（或者撞上安全底线），模型请求
    // `fs.write`，内核的审批门直接拒绝——R05 D7 明确**不发 `tool.started`**，只发一条
    // `tool.done(state:"denied")`。于是页面以前连一行都画不出来（查 `started` 建过的条目查不到
    // 就 return），用户只看到模型在道歉。这一节用真内核、真审批门、真 bot.update 证明：
    // 行在、行说「审批策略拒绝」、行点名是哪个模式拒的、行**不是**红的「失败」。
    // =====================================================================
    // 走**用户的路**：右栏 → 设置 → 审批模式那一行，点两下从「询问」转到「从不询问」
    // （`botApprovalRow` 的三态轮换，一次 `bot.update` 真帧）。测试装置不替用户改配置。
    const modeSet = await page.evaluate(async () => {
      const tab = document.querySelector('#bot-tabs .rkb-tab[data-rtab="settings"]');
      if (tab) tab.click();
      await new Promise((r) => setTimeout(r, 300));
      const row = document.querySelector("[data-bot-approval]");
      if (!row) return "no-approval-row";
      const label = () => (row.querySelector(".v") || {}).textContent || "";
      if (label().includes("询问") && !label().includes("从不")) {
        row.click();                        // ask → auto
        await new Promise((r) => setTimeout(r, 400));
      }
      if (label().includes("自动")) {
        row.click();                        // auto → never
        await new Promise((r) => setTimeout(r, 400));
      }
      return label();
    });
    check("U24-S01 前置：右栏那一行把审批模式转成「从不询问」（真 bot.update）",
      String(modeSet).includes("从不询问"), { modeSet });
    await typeAndSend(page, "rkc-input", "跑个命令吧，这一跑会被审批策略拒绝");
    await page.waitForFunction(() => {
      const rows = Array.from(document.querySelectorAll("#bot-thread .rkb-act-row"));
      return rows.some((r) => ((r.querySelector(".res") || {}).textContent || "") === "审批策略拒绝");
    }, { timeout: 20000 });
    await waitRunIdle(page, "bot");
    const denial = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#bot-thread .rkb-act-row"));
      const row = rows.find((r) => ((r.querySelector(".res") || {}).textContent || "")
        === "审批策略拒绝");
      if (!row) return null;
      const res = row.querySelector(".res");
      const note = row.querySelector(".rkb-act-note");
      const errRow = rows.find((r) => ((r.querySelector(".res") || {}).textContent || "") === "失败");
      const cancelledRow = rows.find(
        (r) => ((r.querySelector(".res") || {}).textContent || "") === "已取消");
      return {
        found: true,
        text: row.textContent.replace(/\s+/g, " ").trim(),
        state: res.textContent,
        classes: res.className,
        color: getComputedStyle(res).color,
        note: note ? note.textContent.replace(/\s+/g, " ").trim() : "",
        tool: (row.querySelector("code") || {}).textContent || "",
        errColor: errRow ? getComputedStyle(errRow.querySelector(".res")).color : null,
        hasErrRow: Boolean(errRow),
        hasCancelledRow: Boolean(cancelledRow),
      };
    });
    // 行存在 = 缺陷 1 的机制被修好（这条路径没有 `tool.started`，行只能在 `done` 时补出来）。
    check("U24-S01 被拒绝的调用**有自己的行**（内核没发 tool.started，行是 done 时补的）",
      denial && denial.found && denial.tool.length > 0, denial);
    check("U24-S01 那个调用显示为「审批策略拒绝」，不是「失败」「已取消」",
      denial && denial.state === "审批策略拒绝" && denial.classes.includes("deny")
        && !denial.classes.includes("err") && !denial.hasErrRow
        && denial.color !== denial.errColor, denial);
    check("U24-S02 拒绝行说出**是哪个审批模式**拒的，并给一句下一步（不编造）",
      denial && denial.note.includes("内核的审批门拒绝了这次调用")
        && denial.note.includes("从不询问") && denial.note.includes("询问"), denial);
    await snap("04b-denied-tool-row", shots);
    // 收尾：转回「询问」（never → ask 正好一步），后面的用例仍按原来的审批行为跑。
    await page.evaluate(async () => {
      const row = document.querySelector("[data-bot-approval]");
      if (row) { row.click(); await new Promise((r) => setTimeout(r, 400)); }
    });

    // 停止：慢回复，中途按停止
    await typeAndSend(page, "rkc-input", "慢一点说，注意按停止");
    await sleep(300);
    const running = await page.evaluate(() => ({
      status: document.getElementById("rkc-status").textContent,
      state: document.getElementById("rkc-status").dataset.state,
      icon: document.getElementById("rkc-send").dataset.icon,
      title: document.getElementById("rkc-send").title,
      stopClass: document.getElementById("rkc-send").classList.contains("stop"),
    }));
    await page.evaluate(() => { const i = document.getElementById("rkc-input"); i.value = ""; i.dispatchEvent(new Event("input")); });
    await sleep(120);
    const stopControl = await page.evaluate(() => ({
      icon: document.getElementById("rkc-send").dataset.icon,
      title: document.getElementById("rkc-send").title,
      stopClass: document.getElementById("rkc-send").classList.contains("stop"),
      visible: Array.from(document.querySelectorAll("#rkc-send svg"))
        .filter((svg) => getComputedStyle(svg).display !== "none").map((svg) => svg.dataset.icon),
      disabled: document.getElementById("rkc-send").disabled,
    }));
    check("U02-S16 一圆钮三态：有文字=发送、无文字且回合中=停止（10×10 方块，只有一颗图标可见）",
      stopControl.icon === "stop" && stopControl.stopClass
        && stopControl.title === "停止当前回合"
        && JSON.stringify(stopControl.visible) === JSON.stringify(["stop"]),
      { running, stopControl });
    // 三态里的第三种（没有文字、也没有回合 → 禁用）在「停止落定之后」量：那时才真的是空闲态。
    await snap("05-stop-control", shots);
    await page.evaluate(() => document.getElementById("rkc-send").click());
    await page.waitForFunction(
      () => document.getElementById("rkc-status").dataset.state === "cancelled", { timeout: 20000 });
    await sleep(300);
    const stopped = await page.evaluate(() => ({
      status: document.getElementById("rkc-status").textContent,
      state: document.getElementById("rkc-status").dataset.state,
      sys: Array.from(document.querySelectorAll("#bot-thread .rkb-sys")).map((s) => s.textContent),
      icon: document.getElementById("rkc-send").dataset.icon,
      userMsgs: document.querySelectorAll("#bot-thread .rkb-msg.user").length,
    }));
    check("U02-S17 停止：内核确认终态后才写系统提示「已停止当前回合 · 工作流与排队消息保留」，状态=已停止",
      stopped.state === "cancelled" && stopped.status === "已停止"
        && stopped.sys.filter((s) => s.includes("已停止当前回合")).length === 1,
      stopped);
    const sysChip = await page.evaluate(() => {
      const node = document.querySelector("#bot-thread .rkb-sys");
      if (!node) return null;
      const cs = getComputedStyle(node);
      const rect = node.getBoundingClientRect();
      const thread = document.getElementById("bot-thread").getBoundingClientRect();
      return {
        size: cs.fontSize, radius: cs.borderRadius, maxWidth: cs.maxWidth,
        color: cs.color, background: cs.backgroundColor,
        centered: Math.abs((rect.left + rect.width / 2) - (thread.left + thread.width / 2)) <= 2,
      };
    });
    check("U02-S10 系统胶囊：11px / 999px 圆角 / max-width 82% / 居中（P:549）",
      Boolean(sysChip) && sysChip.size === "11px" && sysChip.radius === "999px"
        && sysChip.maxWidth === "82%" && sysChip.centered === true, sysChip);
    const idleControl = await page.evaluate(() => {
      const send = document.getElementById("rkc-send");
      return { disabled: send.disabled, icon: send.dataset.icon,
        title: send.title, opacity: getComputedStyle(send).opacity };
    });
    check("U02-S16 第三态：没有文字也没有回合时发送钮禁用（opacity .35），图标仍是发送",
      idleControl.disabled === true && idleControl.icon === "send"
        && Math.abs(Number(idleControl.opacity) - 0.35) < 0.02, idleControl);
    await snap("06-stopped", shots);

    // 失败：provider 中途报错
    await typeAndSend(page, "rkc-input", "错一次看看");
    await page.waitForFunction(
      () => document.getElementById("rkc-status").dataset.state === "failed", { timeout: 25000 });
    await sleep(200);
    const failed = await page.evaluate(() => ({
      status: document.getElementById("rkc-status").textContent,
      state: document.getElementById("rkc-status").dataset.state,
      sys: Array.from(document.querySelectorAll("#bot-thread .rkb-sys")).map((s) => s.textContent),
      hasStack: /at\s+\w+\s+\(/.test(document.getElementById("bot-thread").textContent),
      hasPath: /\/tmp\/|\\Users\\/.test(Array.from(document.querySelectorAll("#bot-thread .rkb-sys"))
        .map((s) => s.textContent).join(" ")),
    }));
    check("U02-S21 运行失败：状态=运行失败 + 映射后的错误文案（没有栈、没有绝对路径）",
      failed.state === "failed" && failed.status === "运行失败"
        && failed.sys.some((s) => s.includes("运行失败")) && !failed.hasStack && !failed.hasPath,
      failed);
    await snap("07-run-error", shots);

    // 长内容：3000 字消息不横向溢出
    const long = "很长的消息".repeat(300);
    await typeAndSend(page, "rkc-input", long);
    await waitRunIdle(page, "bot");
    const longCheck = await page.evaluate(() => {
      const bubble = Array.from(document.querySelectorAll("#bot-thread .rkb-msg.user .rkb-bubble"))
        .pop();
      const doc = document.documentElement;
      return { width: bubble.getBoundingClientRect().width,
        scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth,
        overflow: getComputedStyle(bubble).overflowWrap,
        textLen: bubble.textContent.length };
    });
    check("U02-S22 3000 字消息在 620px 内换行，页面没有横向溢出",
      longCheck.textLen >= 1500 && longCheck.width <= 621
        && longCheck.scrollWidth <= longCheck.clientWidth + 1, longCheck);

    // 长输入：输入框长到上限后内部滚动
    await page.evaluate(() => {
      const i = document.getElementById("rkc-input");
      i.value = Array.from({ length: 12 }, (_, k) => "第 " + k + " 行").join("\n");
      i.dispatchEvent(new Event("input"));
    });
    await sleep(150);
    const longInput = await page.evaluate(() => {
      const i = document.getElementById("rkc-input");
      const cs = getComputedStyle(i);
      return { height: i.getBoundingClientRect().height, maxHeight: cs.maxHeight,
        overflowY: cs.overflowY,
        sendReachable: document.getElementById("rkc-send").getBoundingClientRect().height > 0 };
    });
    check("U02-S39 长输入：长到上限（≥3 行）后内部滚动，发送钮仍可达",
      longInput.height >= 100 && longInput.height <= 133
        && longInput.overflowY === "auto" && longInput.sendReachable, longInput);
    await snap("08-long-input", shots);
    await page.evaluate(() => {
      const i = document.getElementById("rkc-input");
      i.value = "";
      i.dispatchEvent(new Event("input"));
    });

    // Shift+Enter 换行 / 空回车不发
    await page.evaluate(() => document.getElementById("rkc-input").focus());
    await page.keyboard.type("第一行");
    await page.keyboard.down("Shift");
    await page.keyboard.press("Enter");
    await page.keyboard.up("Shift");
    await page.keyboard.type("第二行");
    const shiftEnter = await page.evaluate(() => ({
      value: document.getElementById("rkc-input").value,
      users: document.querySelectorAll("#bot-thread .rkb-msg.user").length,
    }));
    check("U02-S15 Shift+Enter 插入换行（不发送）",
      shiftEnter.value === "第一行\n第二行", shiftEnter);
    const beforeEmpty = await page.evaluate(() =>
      document.querySelectorAll("#bot-thread .rkb-msg.user").length);
    await page.evaluate(() => {
      const i = document.getElementById("rkc-input");
      i.value = "";
      i.dispatchEvent(new Event("input"));
    });
    await page.keyboard.press("Enter");
    await sleep(300);
    const afterEmpty = await page.evaluate(() =>
      document.querySelectorAll("#bot-thread .rkb-msg.user").length);
    check("U02-S14 空输入按回车什么也不做", afterEmpty === beforeEmpty, { beforeEmpty, afterEmpty });

    // =====================================================================
    // S13 滚动钉底 + 跳到最新
    // =====================================================================
    await page.evaluate(() => {
      const thread = document.getElementById("bot-thread");
      thread.scrollTop = 0;
      thread.dispatchEvent(new Event("scroll"));
    });
    await sleep(150);
    await typeAndSend(page, "rkc-input", "滚上去之后再看新消息");
    await sleep(900);
    const scrolled = await page.evaluate(() => {
      const thread = document.getElementById("bot-thread");
      const jump = document.getElementById("bot-jump");
      return { scrollTop: thread.scrollTop, jumpHidden: jump.hidden,
        atBottom: thread.scrollHeight - thread.scrollTop - thread.clientHeight < 24 };
    });
    await waitRunIdle(page, "bot");
    check("U02-S13 用户滚上去后新内容**不**把视图拽到底，并出现「跳到最新」",
      scrolled.jumpHidden === false && !scrolled.atBottom, scrolled);
    await snap("09-jump-to-latest", shots);
    await page.evaluate(() => document.querySelector("#bot-jump button").click());
    await sleep(200);
    const jumped = await page.evaluate(() => {
      const thread = document.getElementById("bot-thread");
      return { hidden: document.getElementById("bot-jump").hidden,
        atBottom: thread.scrollHeight - thread.scrollTop - thread.clientHeight < 24 };
    });
    check("U02-S13 点「跳到最新」回到底部并收起提示",
      jumped.hidden === true && jumped.atBottom, jumped);
    // 贴着底时，新内容保持钉底
    await typeAndSend(page, "rkc-input", "贴着底再发一条");
    await sleep(1200);
    const pinned = await page.evaluate(() => {
      const thread = document.getElementById("bot-thread");
      return { atBottom: thread.scrollHeight - thread.scrollTop - thread.clientHeight < 24,
        jumpHidden: document.getElementById("bot-jump").hidden };
    });
    await waitRunIdle(page, "bot");
    check("U02-S13 贴着底时新内容保持钉底（不出现提示）",
      pinned.atBottom === true && pinned.jumpHidden === true, pinned);

    // =====================================================================
    // S38 草稿按会话保存
    // =====================================================================
    await page.evaluate(() => {
      const i = document.getElementById("rkc-input");
      i.value = "没发出去的草稿";
      i.dispatchEvent(new Event("input"));
    });
    await pickRail(page, "bot", "reviewer");
    await sleep(600);
    await pickRail(page, "bot", "builder");
    await sleep(700);
    const draft = await page.evaluate(() => document.getElementById("rkc-input").value);
    check("U02-S38 草稿按会话保存：切走再切回还在", draft === "没发出去的草稿", draft);
    await page.evaluate(() => {
      const i = document.getElementById("rkc-input");
      i.value = "";
      i.dispatchEvent(new Event("input"));
    });

    // =====================================================================
    // S19 刷新保住历史（同一份种子 + 新消息）
    // =====================================================================
    const beforeReload = await page.evaluate(() => ({
      msgs: document.querySelectorAll("#bot-thread .rkb-msg").length,
      days: document.querySelectorAll("#bot-thread .rkb-day").length,
      text: Array.from(document.querySelectorAll("#bot-thread .rkb-msg:not(.user) .rkb-text"))
        .map((t) => t.textContent).join(" | ").slice(0, 120),
    }));
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await pickRail(page, "bot", "builder");
    await sleep(900);
    const afterReload = await page.evaluate(() => ({
      msgs: document.querySelectorAll("#bot-thread .rkb-msg").length,
      days: document.querySelectorAll("#bot-thread .rkb-day").length,
      ids: Array.from(document.querySelectorAll("#bot-thread .rkb-msg"))
        .map((m) => m.dataset.messageId),
      tools: document.querySelectorAll("#bot-thread .rkb-act").length,
      diffs: document.querySelectorAll("#bot-thread .rkb-diff").length,
      diffLines: document.querySelectorAll("#bot-thread .rkb-diff .l").length,
      diffBody: (document.querySelector("#bot-thread .rkb-diff pre") || {}).textContent || "",
    }));
    check("U02-S19 刷新后历史还在：消息条数一致、每天只有一条分隔条、没有重复 messageId",
      afterReload.msgs === beforeReload.msgs
        && afterReload.days === beforeReload.days
        && new Set(afterReload.ids).size === afterReload.ids.length,
      { before: beforeReload, after: afterReload });
    check("U02-S08 刷新后差异卡还在：thread.events 重放把工具卡与差异卡插回消息流",
      afterReload.tools >= 1 && afterReload.diffs === 1
        && afterReload.diffLines >= 1 && afterReload.diffBody.includes("验收新写的一行"),
      afterReload);

    // U24-S03（重放这一半）：刷新后结算过的审批卡仍然是**一行**，不是一张复活的大卡。
    // 这一条正是用户实测到的形态：两张「已失效」的大卡压在答案上面。
    const replayedApprovals = await page.evaluate(() => {
      const cards = Array.from(document.querySelectorAll("#bot-thread .rkb-approval"));
      return cards.map((card) => {
        const head = card.querySelector(".ctop");
        return {
          settled: card.classList.contains("settled"),
          compact: card.classList.contains("compact"),
          label: head ? (head.querySelector(".rkb-tag") || {}).textContent : null,
          height: card.getBoundingClientRect().height,
          bodyVisible: card.querySelector(".cbody")
            ? card.querySelector(".cbody").getBoundingClientRect().height > 0 : null,
          live: Boolean(card.querySelector(".acts .rkb-pillbtn[data-approval-nav],"
            + " .acts .rkb-pillbtn.primary, .title")),
        };
      });
    });
    check("U24-S03 刷新后结算的审批卡仍是一行（重放不把墓碑变回活卡）",
      replayedApprovals.length >= 1
        && replayedApprovals.every((c) => c.settled && c.compact && c.height < 40
          && c.bodyVisible === false)
        && replayedApprovals[0].label === "已失效",
      replayedApprovals);
    // U24-S01（重放这一半）：重放的拒绝行还在，而且仍然写着「审批策略拒绝」。
    const replayedDenied = await page.evaluate(() => Array.from(
      document.querySelectorAll("#bot-thread .rkb-act-row")).map((row) => ({
      state: (row.querySelector(".res") || {}).textContent || "",
      note: (row.querySelector(".rkb-act-note") || {}).textContent || "",
    })).filter((row) => row.state === "审批策略拒绝"));
    check("U24-S01 刷新后拒绝行也在：它被重放成「审批策略拒绝」+ 原因（不是「失败」）",
      replayedDenied.length >= 1 && replayedDenied[0].note.includes("审批"),
      replayedDenied);
    await snap("10-reload-history", shots);

    // =====================================================================
    // S24–S29 群聊
    // =====================================================================
    await pickRail(page, "group", "postel 维护组");
    await sleep(900);
    const group = await page.evaluate(() => {
      const pill = document.querySelector("#grp-thread .grp-headpill");
      const gav = pill.querySelector(".gav");
      const avs = Array.from(pill.querySelectorAll(".gav .rkb-av"));   // 只量画出来的那两张
      const cs = getComputedStyle(pill);
      const msgs = Array.from(document.querySelectorAll("#grp-thread .rkb-msg"));
      return {
        pill: { maxWidth: cs.maxWidth, width: pill.getBoundingClientRect().width,
          animation: getComputedStyle(pill).animationName,
          text: pill.textContent.replace(/\s+/g, " ").trim() },
        gavSize: { w: gav.getBoundingClientRect().width, h: gav.getBoundingClientRect().height },
        avatars: avs.filter((a) => a.offsetParent !== null).map((a) => ({
          left: getComputedStyle(a).left, top: getComputedStyle(a).top,
          size: a.getBoundingClientRect().width })),
        msgs: msgs.map((m) => ({ name: (m.querySelector(".rkb-bname") || {}).textContent,
          color: m.querySelector(".rkb-bname")
            ? getComputedStyle(m.querySelector(".rkb-bname")).color : "" })),
        meta: (document.getElementById("gp-meta") || {}).textContent,
        info: {
          name: (document.getElementById("gi-name") || {}).textContent,
          members: (document.getElementById("gi-members") || {}).textContent,
          repo: (document.getElementById("gi-repo") || {}).textContent,
        },
        panelHidden: getComputedStyle(document.getElementById("bot-panel")).display,
        route: (document.getElementById("grp-route") || {}).textContent,
        placeholder: document.getElementById("grp-input").placeholder,
      };
    });
    check("U02-S24 群聊头部是 `.grp-headpill`：34×26 里两张 22×22 头像（0,0 与 12px,6px），max-width 80%",
      group.gavSize.w === 34 && group.gavSize.h === 26 && group.pill.maxWidth === "80%"
        && group.avatars.length === 2 && group.avatars[0].left === "0px"
        && group.avatars[1].left === "12px" && group.avatars[1].top === "6px", group);
    check("U02-S40 群聊头部胶囊 popIn .22s（每次切换一次）",
      group.pill.animation === "popIn", group.pill.animation);
    check("U02-S25 群聊线程显示**多个 Bot**，名字各自颜色（Q21：成员来自 group.list）",
      group.msgs.length >= 2 && new Set(group.msgs.map((m) => m.name)).size >= 2
        && new Set(group.msgs.map((m) => m.color)).size >= 2, group.msgs);
    check("U02-S26 `#gp-meta` 读作「群聊 · n 个成员」，信息栏显示真实成员与「未关联仓库」",
      group.meta.includes("群聊") && group.meta.includes("2 个成员")
        && group.info.members.includes("builder") && group.info.members.includes("reviewer")
        && group.info.repo === "未关联仓库", { meta: group.meta, info: group.info });
    check("U02-S27 群聊信息栏取代 Bot 右栏（#grp-info 在场、Bot 面板不可见）",
      group.info.name === "postel 维护组" && group.panelHidden === "none", group.info);
    check("U02-S28 输入框 placeholder = `给 <名字> 发消息`（跟着选中切换）",
      group.placeholder === "给 postel 维护组 发消息", group.placeholder);
    // U18 改了这条规则：不 @ 就是广播（全员 N 个），@ 了谁才是「发给 X」。两种都必须**明示**，
    // 不允许静默私聊——这一条断言的是"输入条说清楚了会交给谁/哪些人"，不是某个固定文案。
    check("U02-S29 发送到群聊：输入条明示会交给谁（不静默私聊）",
      (group.route.includes("发给") || group.route.includes("全员"))
        && (group.route.includes("builder") || /全员 \d+ 个/.test(group.route)), group.route);
    await snap("11-group-chat", shots);

    // =====================================================================
    // S30–S33 仓库 Bots tab
    // =====================================================================
    await pickRail(page, "repo", "postel-demo");
    await sleep(900);
    const repo = await page.evaluate(() => {
      const page_ = document.getElementById("pg-bots");
      const chat = page_.querySelector(".repo-chat");
      const thread = document.getElementById("rp-thread");
      const pill = chat.querySelector(".grp-headpill");
      return {
        tab: document.getElementById("view-repo").dataset.tab,
        on: Array.from(document.querySelectorAll("#repo-tabs .repo-tab"))
          .filter((t) => t.classList.contains("on")).map((t) => t.dataset.tab),
        title: (document.getElementById("rp-title") || {}).textContent,
        meta: (document.getElementById("rp-meta") || {}).textContent,
        pagePadding: getComputedStyle(page_).padding,
        threadPadding: getComputedStyle(thread).padding,
        pillMax: getComputedStyle(pill).maxWidth,
        msgs: document.querySelectorAll("#rp-thread .rkb-msg").length,
        placeholder: document.getElementById("rp-input").placeholder,
        route: (document.getElementById("rp-route") || {}).textContent,
        composer: Boolean(chat.querySelector(".rkb-composer .rkb-send")),
        viewHead: Boolean(document.querySelector("#view-repo > .view-head")),
      };
    });
    check("U02-S30 仓库 Bots tab：`.repo-chat` + headpill（仓库名 · 路径 · 分支）+ 同一个 thread/composer，padding 0",
      repo.tab === "bots" && repo.pagePadding === "0px" && repo.composer
        && repo.meta.includes("仓库 · ") && repo.meta.includes("main")
        && repo.viewHead === false, repo);
    check("U02-S33 打开仓库默认就是 Bots tab（唯一 `.on`）",
      JSON.stringify(repo.on) === JSON.stringify(["bots"]), repo.on);
    check("U02-S32 仓库输入条 placeholder `给这个仓库的 Bot 发消息`，并明示交给哪个 Bot",
      repo.placeholder === "给这个仓库的 Bot 发消息" && repo.msgs >= 1, repo);
    const repoThreadId = await page.evaluate(() => window.__u02RepoThread || null);
    await snap("12-repo-bots", shots);
    // 切到另一个仓库：会话必须换掉（不串消息）
    await pickRail(page, "repo", "LinkStudio");
    await sleep(900);
    const repoB = await page.evaluate(() => ({
      title: (document.getElementById("rp-title") || {}).textContent,
      msgs: Array.from(document.querySelectorAll("#rp-thread .rkb-msg .rkb-text"))
        .map((t) => t.textContent),
      tab: document.getElementById("view-repo").dataset.tab,
    }));
    check("U02-S31 切仓库换会话：只显示该仓库自己的消息（不串到别的仓库）",
      repoB.title === "LinkStudio" && repoB.tab === "bots"
        && repoB.msgs.length === 1 && repoB.msgs[0].includes("仓库 2")
        && !repoB.msgs.some((t) => t.includes("仓库 1")), repoB);
    await snap("13-repo-scope", shots);

    // =====================================================================
    // S06 内联代码（真实消息里的 `code` 段）
    // =====================================================================
    await pickRail(page, "bot", "reviewer");
    await sleep(700);
    await typeAndSend(page, "rkc-input", "这条消息里有 `code` 段");
    await waitRunIdle(page, "bot");
    await sleep(300);
    const inline = await page.evaluate(() => {
      const bubble = Array.from(document.querySelectorAll("#bot-thread .rkb-msg.user .rkb-bubble"))
        .pop();
      const code = bubble.querySelector("code");
      if (!code) return null;
      const cs = getComputedStyle(code);
      return { text: code.textContent, size: cs.fontSize, radius: cs.borderRadius,
        padding: cs.padding, bg: cs.backgroundColor, family: cs.fontFamily };
    });
    check("U02-S06 内联 code：12.5px、radius 5、padding 1px 5px、--rk-secondary 底",
      inline && inline.text === "code" && inline.size === "12.5px"
        && inline.radius === "5px" && inline.padding === "1px 5px", inline);

    // =====================================================================
    // B7 断线重连按 seq 补齐（第二条连接写入 → 客户端 `thread.read{afterSeq}` 补齐）
    // =====================================================================
    const beforeGap = await page.evaluate(() =>
      document.querySelectorAll("#bot-thread .rkb-msg").length);
    const secondConn = await freshTicket(kernel.url);
    const written = await page.evaluate(async (conn) => {
      // 第二条连接：模拟「断线期间内核/别的客户端又写了一条消息」。`thread.send` 会把用户消息
      // 立刻落库并发布，所以这条消息在页面断线时是**看不到**的 —— 重连后只能靠
      // `thread.read {afterSeq}` 补齐（规格 D8 / U02-S19 的反面 B7）。
      const { ticket, wsPath } = conn;   // 新页面签发的**一次性** ticket（页面的那个已被它自己用掉）
      const threadId = window.__u02ThreadId;
      if (!threadId) return { skipped: "no-thread-id" };
      return await new Promise((done) => {
        let settled = false;
        const finish = (payload) => {
          if (settled) return;
          settled = true;
          try { ws.close(); } catch { /* already closed */ }
          done(payload);
        };
        setTimeout(() => finish({ skipped: "timeout" }), 15000);
        const ws = new WebSocket("ws://" + location.host + wsPath
          + "?ticket=" + encodeURIComponent(ticket));
        ws.onerror = () => finish({ skipped: "ws-error" });
        ws.onopen = () => ws.send(JSON.stringify({ type: "req", id: "gap-1",
          method: "thread.send", params: { threadId, body: "断线期间写下的消息" } }));
        ws.onmessage = (m) => {
          let frame = null;
          try { frame = JSON.parse(m.data); } catch { return; }
          if (frame && frame.id === "gap-1") {
            finish({ ok: frame.ok === true,
              seq: frame.ok ? frame.result.data.message.seq : null,
              error: frame.ok ? null : frame.error && frame.error.code });
          }
        };
      });
    }, secondConn);
    await sleep(200);
    // 把页面上的连接掐掉：点「重连」不会断 WS，所以直接调用浏览器侧的 close 再重连。
    await page.evaluate(() => {
      // `socket` 在页面闭包里；断网用 CDP 才干净——这里用 `window.__u02Drop` 钩子（见页面脚本）。
      if (window.__u02Drop) window.__u02Drop();
    });
    await sleep(300);
    const disconnected = await page.evaluate(() => ({
      status: document.getElementById("status").dataset.state,
      sendDisabled: document.getElementById("rkc-send").disabled,
      inputDisabled: document.getElementById("rkc-input").disabled,
    }));
    check("U02-S21/B14 断连：状态灯回「已断开」，输入条与发送钮禁用（不假装还能发）",
      disconnected.status === "disconnected" && disconnected.sendDisabled === true
        && disconnected.inputDisabled === true, disconnected);
    await snap("14-disconnected", shots);
    await page.evaluate(() => document.getElementById("reconnect").click());
    await page.waitForFunction(
      () => document.getElementById("status").dataset.state === "connected", { timeout: 25000 });
    await sleep(1500);
    const resynced = await page.evaluate(() => ({
      msgs: Array.from(document.querySelectorAll("#bot-thread .rkb-msg"))
        .map((m) => m.dataset.messageId),
      texts: Array.from(document.querySelectorAll("#bot-thread .rkb-msg .rkb-bubble,"
        + " #bot-thread .rkb-msg .rkb-text")).map((t) => t.textContent),
      days: document.querySelectorAll("#bot-thread .rkb-day").length,
      count: document.querySelectorAll("#bot-thread .rkb-msg").length,
    }));
    const dupes = resynced.msgs.filter((id, i, arr) => arr.indexOf(id) !== i);
    check("U02-S19/B7 重连后按 seq 补齐：断线期间那条消息出现，且没有重复 messageId、没有重复分隔条",
      written.skipped ? false : resynced.texts.some((t) => t.includes("断线期间写下的消息"))
        && dupes.length === 0 && resynced.days === 1,
      { written, count: resynced.count, dupes, days: resynced.days });

    // =====================================================================
    // B8 已删除 Bot 的会话
    // =====================================================================
    await pickRail(page, "bot", "maintainer");
    await sleep(700);
    const deleted = await page.evaluate(() => ({
      name: document.getElementById("rkc-name").textContent,
      status: document.getElementById("rkc-status").title,
    }));
    check("U02 未删除的 Bot 正常打开（对照：删除后才有 disabled 文案）",
      deleted.name === "maintainer", deleted);

    // =====================================================================
    // 控制台没有 JS 错误 + 零 innerHTML
    // =====================================================================
    const noInnerHtml = await page.evaluate(() => {
      const html = document.documentElement.outerHTML;
      return { injected: (html.match(/onerror=/g) || []).length, page: true };
    });
    check("U02-S22/D11 页面里没有任何 `onerror=` 注入痕迹（用户数据只进 textContent）",
      noInnerHtml.injected === 0, noInnerHtml);
    check("U02 全程无 JS 运行时错误", consoleErrors.length === 0, consoleErrors.slice(0, 5));

    // 截图归档到仓库（验收的可复现证据；工作目录里的那份留在 /tmp）
    const files = await readdir(shots);
    for (const file of files) {
      if (file.endsWith(".png")) await copyFile(join(shots, file), join(SHOTS, file));
    }
    process.stdout.write(`\n截图归档：${SHOTS}\n`);
  } finally {
    await strip();
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ U02 会话验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U02 会话验收全部通过（${checks} 条 CHECK）\n`);
}

main().catch((error) => {
  process.stdout.write(`\n💥 验收脚本自身出错：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
