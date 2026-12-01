#!/usr/bin/env node
/*
 * Q03 UI acceptance: does the page stay usable while a Bot streams, after a long thread, and on
 * the largest diff the protocol can deliver — and does it leak?
 *
 * Same discipline as `u02_chat.mjs` / `u05_submission.mjs`: a **real** kernel subprocess, a **real**
 * local SSE provider (`q03_provider_stub.py`, connected to by the kernel's own `openai_chat`
 * adapter), a **real** Chrome driven by puppeteer-core. Nothing about the measured path is mocked.
 * What is scripted is only the provider's behaviour (a fixed-length stream) and the fixture data.
 *
 * Measurements (budgets in `q03_budgets.json`, provenance in the spec):
 *
 *   U1  longest main-thread task while deltas stream      (PerformanceObserver 'longtask')
 *   U2  input-event p95 while deltas stream               (Event Timing API, 'event')
 *   U3  input-event p95 with a 2 000-message thread       (same)
 *   U4  longest task rendering the 3 000-line submission diff
 *   U5  longest task loading one 100-message history page
 *   M1  post-GC JS heap after repo view + long thread + big diff
 *   M2  post-GC heap growth across 10 in-app navigation cycles
 *
 * Why "in-app navigation" for M2: this app is served as one document, and a full `page.goto`
 * discards the whole JS heap (a fresh document cannot leak). The cycles that *can* leak are the
 * ones the user actually performs — open a Bot, open a repo tab, come back — so those are what M2
 * cycles. Full reloads are still driven once (every scenario starts with `goto`) and their renderer
 * RSS is printed as a diagnostic, not a budget.
 *
 * **Not in the project's dependencies** (same ruling as s3…s18 / u02 / u05): it needs the locally
 * installed puppeteer-core and Chrome; without them it prints SKIP and exits 0 — a skip is not a
 * pass, and `tools/acceptance/README.md` says so.
 *
 * Usage: node tools/acceptance/q03_ui.mjs [--no-budgets]
 * Exit:  0 = every budget met or skipped; 1 = a budget was missed (`CHECK ✗`).
 *
 * **`--no-budgets`** is for the D29 correctness sweep (`u09_all.mjs`), which runs this script for
 * its functional path: a long-task budget is measured against a wall clock, so a loaded machine
 * turns it into "this box is busy" (`docs/design/issues/U09b-gate-reliability.md` §2). Under that
 * flag a miss prints `CHECK ⚠ …` and is counted as `budgetMisses`, not `failures`; the run still
 * fails on a real error (a crash, a timeout, a page that will not boot). The authoritative perf
 * guard stays `tests/test_perf_budgets.py` (a same-test baseline, not a wall clock) plus a
 * standalone run of this script, which keeps exit 1 on a miss.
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

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const BUDGETS = JSON.parse(
  await readFile(join(HERE, "q03_budgets.json"), "utf8"),
).rows;
const BOOT_SECONDS = 60;
//: The stream the U1/U2 row is measured on: 3 000 deltas of 20 chars (~60 KB) with **no** delay.
const LONG_DELTAS = 3000;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// Environment detection: skip loudly, never silently pass.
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
      /* try the next location */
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
      /* try the next location */
    }
  }
  return null;
}

function skip(reason) {
  process.stdout.write(`SKIP Q03 浏览器验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——没有 Chrome + puppeteer-core 时无法测量这个切片。\n");
  process.exit(0);
}

// ---------------------------------------------------------------------------
// Kernel + provider stub (real subprocesses, isolated POSTEL_HOME)
// ---------------------------------------------------------------------------

async function startStub() {
  const proc = spawn(
    PYTHON,
    [join(HERE, "q03_provider_stub.py"), "--port", "0", "--chunk-delay", "0",
      "--long-deltas", String(LONG_DELTAS)],
    { cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"] },
  );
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
      POSTEL_API_KEY: "sk-q03-acceptance",
      POSTEL_BASE_URL: `http://127.0.0.1:${providerPort}/v1`,
      POSTEL_PROVIDER: "openai_chat",
      POSTEL_MODEL: "q03-stub",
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
    if (proc.exitCode !== null) {
      throw new Error(`内核启动失败（退出码 ${proc.exitCode}）：\n${output}`);
    }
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

async function python(args, env = {}) {
  return execFileP(PYTHON, args, {
    cwd: REPO_ROOT,
    env: { ...process.env, ...env },
    timeout: 240000,
    maxBuffer: 64 * 1024 * 1024,
  });
}

async function git(cwd, args) {
  return execFileP(
    "git",
    ["-C", cwd, "-c", "user.email=q03@example.invalid", "-c", "user.name=q03",
      "-c", "commit.gpgsign=false", ...args],
    { timeout: 60000 },
  );
}

// ---------------------------------------------------------------------------
// A WS client for the kernel (used only to *create* the submission fixture)
// ---------------------------------------------------------------------------

class Frames {
  constructor(ws) {
    this.ws = ws;
    this.pending = new Map();
    this.seq = 0;
    ws.onmessage = (ev) => {
      let frame;
      try {
        frame = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (!frame || frame.type !== "res" || !this.pending.has(frame.id)) return;
      const done = this.pending.get(frame.id);
      this.pending.delete(frame.id);
      done(frame);
    };
  }

  static async connect(url) {
    const where = await (await fetch(url + "/api/where")).json();
    const html = await (await fetch(url + "/")).text();
    const ticket = /name="postel-handshake" content="([^"]+)"/.exec(html)?.[1];
    if (!ticket) throw new Error("页面缺少 handshake ticket");
    const ws = new WebSocket(`ws://${new URL(url).host}${where.wsPath}?ticket=${ticket}`);
    await new Promise((done, fail) => {
      ws.onopen = done;
      ws.onerror = () => fail(new Error("WS 连不上"));
    });
    return new Frames(ws);
  }

  call(method, params) {
    const id = "q03-" + ++this.seq;
    return new Promise((resolveCall, reject) => {
      this.pending.set(id, (frame) => {
        if (frame.ok) resolveCall(frame.result?.data);
        else reject(new Error(`${method}: ${frame.error?.code} ${frame.error?.message || ""}`));
      });
      this.ws.send(JSON.stringify({ type: "req", id, method, params }));
    });
  }

  close() {
    try {
      this.ws.close();
    } catch {
      /* already closed */
    }
  }
}

// ---------------------------------------------------------------------------
// Page helpers
// ---------------------------------------------------------------------------

let failures = 0;
let budgetMisses = 0;
/** 门禁的正确性扫描用 `--no-budgets`：超预算只打 ⚠，不判红（见文件头）。 */
const NO_BUDGETS = process.argv.includes("--no-budgets");
const measured = {};

function check(row, value, detail) {
  const budget = BUDGETS[row].budget;
  const unit = BUDGETS[row].unit === "MB" ? "MB" : "ms";
  measured[row] = value;
  const ok = Number.isFinite(value) && value <= budget;
  const tail = detail === undefined ? "" : "  " + JSON.stringify(detail);
  if (ok) {
    process.stdout.write(`CHECK ✓ Q03 ${row} ${BUDGETS[row].label} (budget ${budget}${unit})${tail}\n`);
  } else if (NO_BUDGETS) {
    budgetMisses += 1;
    process.stdout.write(
      `CHECK ⚠ Q03 ${row} ${BUDGETS[row].label} (budget ${budget}${unit}) MISSED `
      + `—— --no-budgets：超预算不判红${tail}\n`,
    );
  } else {
    failures += 1;
    process.stdout.write(
      `CHECK ✗ Q03 ${row} ${BUDGETS[row].label} (budget ${budget}${unit}) MISSED${tail}\n`,
    );
  }
  return ok;
}

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected",
    { timeout: 30000 },
  );
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-bots")?.dataset.state),
    { timeout: 30000 },
  );
  await sleep(300);
}

async function pickBot(page, name) {
  // The rail loads asynchronously (`bot.list` after connect/reconnect): wait for the row, but
  // never forever — a missing row is a real failure and says which rows exist.
  try {
    await page.waitForFunction(
      (wanted) => Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
        .some((row) => ((row.querySelector(".nm") || {}).textContent || "") === wanted),
      { timeout: 20000 },
      name,
    );
  } catch {
    /* fall through to the explanatory failure below */
  }
  const names = await page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-bots-list .cbot"));
    const visible = rows.map((r) => (r.querySelector(".nm") || {}).textContent || "");
    const row = rows.find((r) => ((r.querySelector(".nm") || {}).textContent || "") === wanted);
    if (!row) return { clicked: false, visible };
    row.click();
    return { clicked: true, visible };
  }, name);
  if (!names.clicked) {
    const dump = await page.evaluate(() => ({
      bots: document.querySelectorAll(".cbot").length,
      railList: (document.getElementById("rail-bots-list") || {}).childNodes?.length || 0,
      railState: (document.getElementById("rail-bots-list") || {}).dataset?.state,
      sections: Array.from(document.querySelectorAll("#rail [data-rail], #rail-bots-list *"))
        .slice(0, 12).map((n) => n.id || n.className || n.tagName),
      html: (document.getElementById("rail-bots-list") || {}).innerHTML?.slice(0, 400),
      href: location.href,
      status: document.getElementById("status")?.dataset.state,
      statusText: document.getElementById("status-text")?.textContent,
      docMark: window.__q03DocMark,
      railState: document.getElementById("rail-bots-state")?.textContent,
      errors: (window.__q03OuterErrors || []).slice(-5),
      bodyStart: document.body.innerHTML.slice(0, 300),
      appHtml: document.getElementById("app")?.innerHTML?.length,
    }));
    throw new Error(
      `左栏找不到 Bot 行：${name}（现有：${JSON.stringify(names.visible)}）`
      + `${JSON.stringify({ ...dump, errors: page.__q03Errors?.slice(-5) })}`,
    );
  }
  await sleep(600);
}

async function pickRepo(page, name) {
  const ok = await page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-repos-list .crepo"));
    const row = rows.find((r) => ((r.querySelector(".nm") || {}).textContent || "") === wanted);
    if (!row) return false;
    row.click();
    return true;
  }, name);
  if (!ok) throw new Error(`左栏找不到仓库行：${name}`);
  await sleep(700);
}

async function openTab(page, tab) {
  await page.evaluate((wanted) => {
    const btn = document.querySelector(`#repo-tabs .repo-tab[data-tab="${wanted}"]`);
    if (btn) btn.click();
  }, tab);
  await sleep(600);
}

/** The performance collectors, installed into every document before the page's own JS runs. */
const COLLECTORS = () => {
  window.__q03 = { long: [], event: [], marks: {} };
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        window.__q03.long.push({ start: entry.startTime, duration: entry.duration });
      }
    }).observe({ entryTypes: ["longtask"] });
  } catch {
    window.__q03.longUnsupported = true;
  }
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        window.__q03.event.push({
          name: entry.name,
          start: entry.startTime,
          duration: entry.duration,
        });
      }
    }).observe({ type: "event", durationThreshold: 16, buffered: true });
  } catch {
    window.__q03.eventUnsupported = true;
  }
};

async function snapshot(page) {
  return page.evaluate(() => ({
    long: window.__q03.long.length,
    event: window.__q03.event.length,
    now: performance.now(),
  }));
}

/** Longest `longtask` that started inside `[from, now)` — the row a budget is about. */
async function longestTaskSince(page, from) {
  return page.evaluate((start) => {
    let longest = 0;
    for (const entry of window.__q03.long) {
      if (entry.start >= start && entry.duration > longest) longest = entry.duration;
    }
    return longest;
  }, from);
}

/** p95 of the Event Timing durations that started inside `[from, now)`; null when none ≥ 16ms. */
async function inputP95Since(page, from) {
  return page.evaluate((start) => {
    const durations = window.__q03.event
      .filter((entry) => entry.start >= start)
      .map((entry) => entry.duration)
      .sort((a, b) => a - b);
    if (!durations.length) return 0;
    const index = Math.max(0, Math.min(durations.length - 1, Math.ceil(0.95 * durations.length) - 1));
    window.__q03.lastInputs = durations;
    return durations[index];
  }, from);
}

async function typeInto(page, selector, text) {
  await page.click(selector);
  for (const char of text) {
    await page.keyboard.type(char);
    await sleep(12);
  }
}

async function sendPrompt(page, inputId, text) {
  await page.evaluate(
    (id, value) => {
      const input = document.getElementById(id);
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    },
    inputId,
    text,
  );
  await page.focus(`#${inputId}`);
  await page.keyboard.press("Enter");
}

async function waitRunIdle(page, timeout = 120000) {
  await page.waitForFunction(
    () => {
      const el = document.getElementById("rkc-status");
      const state = el ? el.dataset.state : "";
      return ["idle", "failed", "cancelled", "interrupted"].includes(state);
    },
    { timeout },
  );
  await sleep(150);
}

/** Force a GC and read the post-GC heap (bytes) through CDP's `Runtime.getHeapUsage`. */
async function heapBytes(page, cdp) {
  await page.evaluate(() => {
    if (typeof window.gc === "function") {
      window.gc();
      window.gc();
    }
  });
  await sleep(120);
  const usage = await cdp.send("Runtime.getHeapUsage");
  return usage.usedSize;
}

/** Renderer RSS in MB from `/proc` (diagnostic: Chrome's allocator is not the JS heap). */
async function rendererRssMb(browser) {
  try {
    const session = await browser.target().createCDPSession();
    const { processInfo } = await session.send("SystemInfo.getProcessInfo");
    let total = 0;
    for (const info of processInfo) {
      if (info.type !== "renderer") continue;
      try {
        const status = await readFile(`/proc/${info.id}/status`, "utf8");
        const match = /VmRSS:\s+(\d+) kB/.exec(status);
        if (match) total += Number(match[1]) / 1024;
      } catch {
        /* the process may be gone; the number is a diagnostic either way */
      }
    }
    return Math.round(total);
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// Main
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

  const work = tmpRoot("postel-q03-ui-");
  const stateHome = join(work, "postel-home");
  const repoRoot = join(work, "repos");
  await mkdir(stateHome, { recursive: true });
  await mkdir(repoRoot, { recursive: true });
  process.stdout.write(`浏览器：${chrome.version}\n工作目录：${work}\n`);

  const stub = await startStub();
  let kernel = await startKernel(stateHome, stub.port);
  let browser = null;
  let frames = null;
  try {
    // The kernel creates/migrates state.db; stop it so the seeders write through product stores
    // against a quiet database, then boot again for the measurement (the u05 harness's order).
    await stopProcess(kernel.proc);
    await sleep(400);
    const { stdout: u05Out } = await python([
      join(HERE, "u05_seed.py"), "prepare", stateHome, repoRoot,
    ]);
    const u05 = JSON.parse(u05Out.trim().replace(/^seeded\s+/, ""));
    const { stdout: q03Out } = await python([join(HERE, "q03_seed.py"), stateHome, repoRoot]);
    const fixture = JSON.parse(q03Out.trim().split("\n").at(-1));
    process.stdout.write(
      `种子：u05 bots=${JSON.stringify(u05.bots)} · q03 bots=${fixture.botId},${fixture.longBotId}\n`,
    );
    kernel = await startKernel(stateHome, stub.port);

    // ---- the 3 000-line submission (a real worktree commit + submission.create) ----
    frames = await Frames.connect(kernel.url);
    const worker = u05.bots.sixth || Object.values(u05.bots)[0];
    const acquired = await frames.call("worktree.acquire", { repoId: u05.repo, botId: worker });
    const huge = Array.from({ length: 3000 }, (_, i) => "line " + i).join("\n") + "\n";
    await writeFile(join(acquired.path, "zhuge.txt"), huge, "utf8");
    await git(acquired.path, ["add", "-A"]);
    await git(acquired.path, ["commit", "-q", "-m", "work: three thousand lines"]);
    const workstreams = await frames.call("workstream.list", { repoId: u05.repo });
    const stream = workstreams.find((row) => row.botId === worker && row.state === "active");
    if (!stream) throw new Error("workstream.list 没有给这个 Bot 的 active workstream");
    const created = await frames.call("submission.create", {
      workstreamId: stream.workstreamId,
      title: "three thousand lines",
    });
    const submissionId = created.submissionId;
    process.stdout.write(`提交：${submissionId}（3000 行差异）\n`);

    // ---- Chrome ----
    browser = await puppeteer.launch({
      executablePath: chrome.path,

      userDataDir: chromeProfile(),
      headless: "new",
      args: [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--js-flags=--expose-gc",
        "--enable-precise-memory-info",
        "--window-size=1440,900",
      ],
    });
    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 900 });
    await page.evaluateOnNewDocument(() => {
      window.__q03DocMark = Date.now();
    });
    await page.evaluateOnNewDocument(COLLECTORS);
    const cdp = await page.createCDPSession();
    await cdp.send("Performance.enable");
    const consoleErrors = [];
    page.__q03Errors = consoleErrors;
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    page.on("pageerror", (error) => consoleErrors.push("pageerror: " + error.message));
    let wsOpened = 0;
    let wsClosed = 0;
    page.on("websocket", (socket) => {
      wsOpened += 1;
      socket.on("close", () => {
        wsClosed += 1;
      });
    });

    // =====================================================================
    // A · streaming turn: U1 (longest task) and U2 (input latency)
    // =====================================================================
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await pickBot(page, "perf");
    await page.waitForFunction(
      () => document.querySelectorAll("#bot-thread .rkb-msg").length >= 0
        && document.getElementById("bot-thread") !== null,
      { timeout: 20000 },
    );
    await sleep(500);
    const beforeStream = await snapshot(page);
    const t0 = beforeStream.now;
    await sendPrompt(page, "rkc-input", "长");
    // Type while the deltas are arriving: this is the interaction the budget is about.
    await page.waitForFunction(
      () => (document.querySelector("#bot-thread .rkb-text") || {}).textContent?.length > 40,
      { timeout: 30000 },
    );
    const typedDuring = await page.evaluate(() => window.__q03.long.length);
    await typeInto(page, "#rkc-input", "main-thread-still-alive");
    await waitRunIdle(page);
    const streamed = await page.evaluate(() => {
      const text = document.querySelector("#bot-thread .rkb-text");
      return text ? text.textContent.length : 0;
    });
    const streamLongest = await longestTaskSince(page, t0);
    const streamInput = await inputP95Since(page, t0);
    const longTasks = await page.evaluate(() => window.__q03.long.map(
      (entry) => Math.round(entry.duration * 10) / 10,
    ).sort((a, b) => b - a).slice(0, 8));
    check("U1", streamLongest, {
      measuredMs: Math.round(streamLongest * 10) / 10,
      longTaskCount: longTasks.length,
      longest: longTasks,
      typedDuringLongTasks: typedDuring - beforeStream.long,
      streamedChars: streamed,
    });
    check("U2", streamInput, { note: "Event Timing only reports events ≥ 16 ms" });
    process.stdout.write(
      `  诊断：长流之后 WS 打开 ${wsOpened} 条、关闭 ${wsClosed} 条\n`,
    );

    // =====================================================================
    // B · the 2 000-message thread: U5 (page render) and U3 (input latency)
    // =====================================================================
    // A fresh document first: U5/U3 are about a page load, and carrying scenario A's 60 KB
    // streaming state into them would make the two rows incomparable.
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await pickBot(page, "longthread");
    await page.waitForFunction(
      () => document.querySelectorAll("#bot-thread .rkb-msg").length > 0,
      { timeout: 30000 },
    );
    await sleep(500);
    let pages = 0;
    let worstPageTask = 0;
    while (pages < 20) {
      const more = await page.evaluate(() => {
        const button = document.querySelector("#bot-thread .rkb-more");
        if (!button) return false;
        const before = document.querySelectorAll("#bot-thread .rkb-msg").length;
        window.__q03.pageStart = performance.now();
        window.__q03.pageBefore = before;
        button.click();
        return true;
      });
      if (!more) break;
      await page.waitForFunction(
        () => document.querySelectorAll("#bot-thread .rkb-msg").length > window.__q03.pageBefore,
        { timeout: 30000 },
      );
      await sleep(120);
      const task = await page.evaluate(
        () => {
          let longest = 0;
          for (const entry of window.__q03.long) {
            if (entry.start >= window.__q03.pageStart && entry.duration > longest) {
              longest = entry.duration;
            }
          }
          return longest;
        },
      );
      worstPageTask = Math.max(worstPageTask, task);
      pages += 1;
    }
    const rendered = await page.evaluate(
      () => document.querySelectorAll("#bot-thread .rkb-msg").length,
    );
    check("U5", worstPageTask, { pagesLoaded: pages, messages: rendered });
    if (rendered < 2000) {
      process.stdout.write(`  注意：只渲染了 ${rendered} 条（期望 2000）\n`);
    }
    const beforeTyping = await snapshot(page);
    await typeInto(page, "#rkc-input", "typing-in-a-huge-thread");
    await sleep(200);
    const hugeInput = await inputP95Since(page, beforeTyping.now);
    check("U3", hugeInput, { messages: rendered });

    // =====================================================================
    // C · the 3 000-line diff on the submission page: U4
    // =====================================================================
    // Reached the way a user reaches it: repo → Pull requests → the submission row. That keeps this
    // in the same document as the long thread, which is what M1 (below) needs.
    await pickRepo(page, "proj");
    await openTab(page, "pulls");
    await page.waitForFunction(
      (wanted) => Boolean(
        document.querySelector(`#pg-pulls .sub-row[data-submission="${wanted}"]`)),
      { timeout: 30000 },
      submissionId,
    );
    const diffWindow = await page.evaluate(() => performance.now());
    await page.evaluate((wanted) => {
      const row = document.querySelector(`#pg-pulls .sub-row[data-submission="${wanted}"]`);
      row.click();
    }, submissionId);
    await page.waitForFunction(
      () => document.querySelectorAll("#sub-diff .l").length > 0,
      { timeout: 30000 },
    );
    await sleep(400);
    const diffTask = await longestTaskSince(page, diffWindow);
    const diffLines = await page.evaluate(() => document.querySelectorAll("#sub-diff .l").length);
    check("U4", diffTask, { renderedLines: diffLines });

    // =====================================================================
    // D · memory: M1 — one document that has held all three heavy surfaces
    // =====================================================================
    // Same document as C and B: the 2 000-message thread's DOM, the submission's diff lines and the
    // repository views are all in it (the app hides surfaces, it does not unload them).
    await pickRepo(page, "proj");
    await openTab(page, "code");
    await sleep(1200);
    await openTab(page, "insights");
    await sleep(1500);
    const heap = await heapBytes(page, cdp);
    const rss = await rendererRssMb(browser);
    const surfaces = await page.evaluate(() => ({
      threadMessages: document.querySelectorAll("#bot-thread .rkb-msg").length,
      diffLines: document.querySelectorAll("#sub-diff .l").length,
      repoTreeRows: document.querySelectorAll("#code-files .row, #tree-list li").length,
    }));
    check("M1", Math.round((heap / (1024 * 1024)) * 10) / 10, {
      rendererRssMb: rss,
      heldSurfaces: surfaces,
      note: "post-GC JS heap with the 2000-message thread + 3000-line diff + repo view in one document",
    });

    // =====================================================================
    // E · leak check: M2 — 10 in-app navigation cycles, post-GC heap each
    // =====================================================================
    const cycleHeaps = [];
    for (let cycle = 0; cycle < 10; cycle += 1) {
      // In-app cycles (clicks), not `page.goto`: a reload would throw the whole JS heap away and
      // any leak would look like zero growth. These are the navigations a user actually performs.
      await pickBot(page, "perf");
      await sleep(250);
      await pickRepo(page, "proj");
      await openTab(page, "code");
      await sleep(250);
      await openTab(page, "insights");
      await sleep(400);
      await pickBot(page, "longthread");
      await sleep(250);
      cycleHeaps.push(await heapBytes(page, cdp));
    }
    const first = cycleHeaps[0] / (1024 * 1024);
    const last = cycleHeaps[cycleHeaps.length - 1] / (1024 * 1024);
    const growth = last - first;
    const slopes = [];
    for (let index = 1; index < cycleHeaps.length; index += 1) {
      slopes.push((cycleHeaps[index] - cycleHeaps[index - 1]) / (1024 * 1024));
    }
    const meanSlope = slopes.reduce((sum, value) => sum + value, 0) / slopes.length;
    const m2Budget = BUDGETS.M2.budget;
    const slopeBudget = BUDGETS.M2.slope_budget;
    const m2Ok = growth <= m2Budget && meanSlope <= slopeBudget;
    if (m2Ok) {
      process.stdout.write(
        `CHECK ✓ Q03 M2 leak check: heap growth ${growth.toFixed(1)}MB over 10 cycles `
        + `(budget ${m2Budget}MB), mean slope ${meanSlope.toFixed(2)}MB/cycle `
        + `(budget ${slopeBudget}MB)\n`,
      );
    } else if (NO_BUDGETS) {
      budgetMisses += 1;
      process.stdout.write(
        `CHECK ⚠ Q03 M2 leak check: heap growth ${growth.toFixed(1)}MB over 10 cycles `
        + `(budget ${m2Budget}MB), mean slope ${meanSlope.toFixed(2)}MB/cycle `
        + `(budget ${slopeBudget}MB) MISSED —— --no-budgets：超预算不判红\n`,
      );
    } else {
      failures += 1;
      process.stdout.write(
        `CHECK ✗ Q03 M2 leak check: heap growth ${growth.toFixed(1)}MB over 10 cycles `
        + `(budget ${m2Budget}MB), mean slope ${meanSlope.toFixed(2)}MB/cycle `
        + `(budget ${slopeBudget}MB) MISSED\n`,
      );
    }
    process.stdout.write(
      `  堆（MB，每轮）：${cycleHeaps.map((b) => (b / (1024 * 1024)).toFixed(1)).join(" · ")}\n`,
    );
    process.stdout.write(`  渲染进程 RSS（MB）：${rss === null ? "不可用" : rss}\n`);
    if (consoleErrors.length) {
      process.stdout.write(`  页面 console error ${consoleErrors.length} 条（前 3 条）：\n`);
      for (const text of consoleErrors.slice(0, 3)) process.stdout.write(`    ${text}\n`);
    }
    process.stdout.write(
      `  实测：U1 ${measured.U1?.toFixed(1)}ms · U2 ${measured.U2?.toFixed(1)}ms · `
      + `U3 ${measured.U3?.toFixed(1)}ms · U4 ${measured.U4?.toFixed(1)}ms · `
      + `U5 ${measured.U5?.toFixed(1)}ms · M1 ${measured.M1}MB\n`,
    );
    if (budgetMisses > 0) {
      process.stdout.write(
        `BUDGETS ⚠ ${budgetMisses} 项超预算（--no-budgets：不判红；权威守门是 `
        + `tests/test_perf_budgets.py，单独跑本脚本仍会红）\n`,
      );
    }
    return failures === 0 ? 0 : 1;
  } finally {
    if (frames) frames.close();
    if (browser) await browser.close().catch(() => {});
    await stopProcess(kernel?.proc);
    await stopProcess(stub?.proc);
  }
}

process.exitCode = await main();
