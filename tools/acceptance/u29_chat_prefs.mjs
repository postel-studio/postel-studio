#!/usr/bin/env node
/*
 * U29 验收（issue #167）：真 Chrome + 真内核 + 真 WS + 本地 SSE provider stub，跑「流式回复 /
 * 自动加载网络图片」两个偏好（规格 docs/design/issues/U29-chat-prefs.md）。
 *
 * 证明的东西（pytest 里没有浏览器，06-pitfalls T9）：
 *   U29-S01  默认流式开：delta 逐段上屏（Q03 的缓冲回归已修）；done 后完整正文。
 *            关掉流式：done 之前一个半成品都不画（MutationObserver 记录到的每个快照都等于基线或
 *            最终全文）；done 后整条回答一次出现；刷新后偏好仍是关、正文与历史一致。
 *   U29-S02  图片默认关：`![alt](https://…)` 是 inert 占位符（域名 + alt + 「网络图片已关闭」），
 *            没有 <img>、没有请求；打开开关后既有占位符就地变成可点击按钮（无 reload、无预加载）。
 *   U29-S03  点击才加载：点击前 0 个请求；点一次 → 恰好 1 个请求（规范化 https）+ 1 个
 *            `<img referrerpolicy="no-referrer">`；404 那张 → 「图片加载失败」文本占位符，没有破图。
 *   U29-S04  data: / javascript: / http: / 相对 / userinfo / localhost / 内网名 / 回环 / 十进制 IPv4 /
 *            私网 / [::1] / IPv4-mapped：全是 blocked 占位符，永不 <img>、永不请求；关开关后
 *            已渲染的 ready 占位符回到 inert、没有新请求。
 *
 * 请求拦截：Puppeteer 在本地应答 https://img.example.com/u29.png（1×1 PNG）与 fail 那张 404，
 * 所以整个验收**不需要公网**，也不会真的去访问那些主机；所有探测请求都记在 imageRequests 里。
 *
 * 不进项目依赖/CI 依赖：缺 Chrome 或 puppeteer-core 时 SKIP 并 exit 0（跳过不是通过）。
 * 用法：node tools/acceptance/u29_chat_prefs.mjs
 */

import { execFile, spawn } from "node:child_process";
import { mkdir, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromeProfile, tmpRoot } from "./tmp_guard.mjs";

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const BOOT_SECONDS = 40;
const sleepMs = (ms) => new Promise((r) => setTimeout(r, ms));

// A real 1x1 transparent PNG, served from the intercepted request (no network needed).
const PNG_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
const IMG_OK = "https://img.example.com/u29.png";
const IMG_FAIL = "https://fail.example.com/u29.png";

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
      /* try the next one */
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
      /* try the next one */
    }
  }
  return null;
}

function skip(reason) {
  process.stdout.write(`SKIP 浏览器验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——本脚本只在本机有 Chrome + puppeteer-core 时运行。\n");
  process.exit(0);
}

async function startProviderStub() {
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0",
    "--chunk-delay", "0.06"], { cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"] });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const match = output.match(/^(\d{4,5})\s*$/m);
    if (match) return { proc, port: Number(match[1]) };
    if (proc.exitCode !== null) throw new Error(`provider stub failed to start:\n${output}`);
    await sleepMs(50);
  }
  proc.kill("SIGKILL");
  throw new Error(`provider stub printed no port in 20s:\n${output}`);
}

async function startKernel(stateHome, providerPort) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      POSTEL_HOME: stateHome,
      HOME: stateHome,
      POSTEL_API_KEY: "sk-u29-acceptance",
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
    if (proc.exitCode !== null) throw new Error(`kernel failed to start (exit ${proc.exitCode}):\n${output}`);
    await sleepMs(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`kernel printed no address in ${BOOT_SECONDS}s:\n${output}`);
}

async function stopProcess(proc) {
  if (!proc || proc.exitCode !== null || proc.signalCode !== null) return;
  proc.kill("SIGTERM");
  await new Promise((done) => {
    const timer = setTimeout(done, 15000);
    proc.on("exit", () => { clearTimeout(timer); done(); });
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
  const { stdout } = await execFileP(PYTHON, [join(HERE, "u02_seed.py"), stateHome, ...repos],
    { cwd: REPO_ROOT, timeout: 90000 });
  return stdout.trim();
}

// ---------------------------------------------------------------------------
// assertions + page helpers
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

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 25000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-bots")?.dataset.state),
    { timeout: 25000 });
  await sleepMs(250);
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

async function openBuilder(page) {
  await pickRail(page, "bot", "builder");
  await page.waitForFunction(
    () => document.getElementById("rkc-name")?.textContent === "builder"
      && document.querySelectorAll("#bot-thread .rkb-msg").length >= 2, { timeout: 20000 });
  await sleepMs(400);
}

async function openSettings(page) {
  await page.click("#open-settings");
  await page.waitForFunction(() => {
    const modal = document.getElementById("settings-modal");
    return modal && !modal.hidden && !modal.classList.contains("closing");
  }, { timeout: 10000 });
  await sleepMs(260);
}

async function closeSettings(page) {
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => document.getElementById("settings-modal").hidden, { timeout: 6000 });
  await sleepMs(280);
}

/** Flip one 聊天 switch through the real settings UI and wait for the server to confirm. */
async function setSwitch(page, id, attr, wanted) {
  await openSettings(page);
  await page.waitForFunction((boxId) => {
    const box = document.getElementById(boxId);
    return box && !box.disabled;
  }, { timeout: 10000 }, id);
  await page.evaluate((boxId, want) => {
    const box = document.getElementById(boxId);
    if (box.checked !== want) { box.click(); }
  }, id, wanted);
  await page.waitForFunction(([boxId, attrName, want]) => {
    const box = document.getElementById(boxId);
    return box && !box.disabled && box.checked === (want === "on")
      && document.documentElement.getAttribute(attrName) === want;
  }, { timeout: 12000 }, [id, attr, wanted ? "on" : "off"]);
  await sleepMs(150);
  await closeSettings(page);
}

async function sendMessage(page, text) {
  await page.focus("#rkc-input");
  await page.evaluate((value) => {
    const input = document.getElementById("rkc-input");
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, text);
  await sleepMs(80);
  await page.keyboard.press("Enter");
}

async function waitRunStarted(page) {
  await page.waitForFunction(() => {
    const st = document.getElementById("rkc-status")?.dataset.state || "";
    return st === "running" || st === "waiting_approval";
  }, { timeout: 10000 });
}

async function waitRunIdle(page, timeout = 40000) {
  await page.waitForFunction(() => {
    const st = document.getElementById("rkc-status")?.dataset.state || "";
    return st === "idle" || st === "cancelled" || st === "failed" || st === "interrupted";
  }, { timeout });
  await sleepMs(350);
}

async function assistantTexts(page) {
  return page.evaluate(() => Array.from(
    document.querySelectorAll("#bot-thread .rkb-msg:not(.user) .rkb-text"),
  ).map((n) => n.textContent));
}

const ASSISTANT_COUNT = () => document.querySelectorAll("#bot-thread .rkb-msg:not(.user)").length;

/** Install a MutationObserver that records (count, last assistant text) after every mutation. */
async function watchThread(page) {
  await page.evaluate(() => {
    const thread = document.getElementById("bot-thread");
    window.__u29Seen = [];
    if (window.__u29Observer) window.__u29Observer.disconnect();
    window.__u29Observer = new MutationObserver(() => {
      const nodes = Array.from(thread.querySelectorAll(".rkb-msg:not(.user) .rkb-text"));
      window.__u29Seen.push({ count: nodes.length,
        last: nodes.length ? nodes[nodes.length - 1].textContent : "" });
    });
    window.__u29Observer.observe(thread, { childList: true, subtree: true, characterData: true });
  });
}

const STOP_WATCH = () => {
  const seen = window.__u29Seen || [];
  if (window.__u29Observer) window.__u29Observer.disconnect();
  window.__u29Observer = null;
  return seen;
};

/** Snapshot of the `.rkb-img` placeholders under the assistant text that contains `marker`. */
const IMAGE_SUMMARY = (marker) => {
  const root = Array.from(document.querySelectorAll("#bot-thread .rkb-text"))
    .find((n) => n.textContent.includes(marker));
  if (!root) return null;
  return {
    imgs: root.querySelectorAll("img").length,
    loaded: Array.from(root.querySelectorAll("img")).map((img) => ({
      src: img.getAttribute("src") || "", alt: img.alt || "",
      referrerpolicy: img.getAttribute("referrerpolicy") || "",
      complete: img.complete, naturalWidth: img.naturalWidth,
    })),
    items: Array.from(root.querySelectorAll(".rkb-img")).map((n) => ({
      tag: n.tagName, state: n.dataset.imgState || "", host: n.dataset.imgHost || "",
      href: n.dataset.imgHref || "", alt: n.dataset.imgAlt || "",
      note: (n.querySelector(".rkb-img-note") || {}).textContent || "",
      hostText: (n.querySelector(".rkb-img-host") || {}).textContent || "",
      altText: (n.querySelector(".rkb-img-alt") || {}).textContent || "",
      disabled: Boolean(n.disabled),
      buttons: n.querySelectorAll("button").length,
      nestedImgs: n.querySelectorAll("img").length,
    })),
    text: root.textContent,
    html: root.innerHTML,
  };
};

// ---------------------------------------------------------------------------
// main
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

  const work = tmpRoot("postel-u29-acceptance-");
  const stateHome = join(work, "postel-home");
  await mkdir(stateHome, { recursive: true });
  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}\n`);

  const repoDemo = await makeRepo(work, "postel-demo");
  let provider = await startProviderStub();
  process.stdout.write(`provider stub：127.0.0.1:${provider.port}（真 HTTP + SSE）\n`);
  let kernel = await startKernel(stateHome, provider.port);
  let browser = null;
  let imageRequests = [];
  try {
    await stopProcess(kernel.proc);
    await sleepMs(400);
    const seeded = await seed(stateHome, [repoDemo]);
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
    await page.setViewport({ width: 1440, height: 900 });
    const consoleErrors = [];
    const pageErrors = [];
    page.on("pageerror", (err) => {
      const text = String((err && err.stack) || err);
      pageErrors.push(text);
      process.stdout.write(`PAGEERROR ${text.split("\n")[0]}\n`);
    });
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    // Intercept image probes locally. Every request that mentions one of the probe hosts is recorded;
    // the OK image is answered with a real 1x1 PNG, the failure one with 404, everything else 404.
    await page.setRequestInterception(true);
    page.on("request", (req) => {
      const url = req.url();
      const probe = /(img\.example\.com|cdn\.example\.com|fail\.example\.com|intranet|nas\.local|localhost\/u29|127\.0\.0\.1\/u29|2130706433)/.test(url)
        || /example\.com\/u29\.png/.test(url);
      if (!probe) {
        req.continue().catch(() => {});
        return;
      }
      imageRequests.push(url);
      if (url === IMG_OK) {
        req.respond({ status: 200, contentType: "image/png", body: Buffer.from(PNG_1X1, "base64") }).catch(() => {});
      } else {
        req.respond({ status: 404, contentType: "text/plain", body: "not found" }).catch(() => {});
      }
    });

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await openBuilder(page);

    // ===================================================================
    // U29-S01: defaults + the four real switches
    // ===================================================================
    const rootDefaults = await page.evaluate(() => ({
      stream: document.documentElement.getAttribute("data-chat-stream"),
      images: document.documentElement.getAttribute("data-chat-images"),
    }));
    await openSettings(page);
    await page.waitForFunction(() => !document.getElementById("st-stream-replies").disabled,
      { timeout: 10000 });
    const switches = await page.evaluate(() => {
      const ids = ["st-enter-to-send", "st-show-tool-activity", "st-stream-replies",
        "st-auto-load-images"];
      const chat = document.getElementById("st-stream-replies").closest(".st-card");
      return {
        boxes: ids.map((id) => {
          const box = document.getElementById(id);
          return box ? { id, checked: box.checked, disabled: box.disabled,
            wired: box.dataset.wired || "" } : { id, missing: true };
        }),
        m5InChat: chat ? chat.querySelectorAll(".st-tag.m5").length : -1,
      };
    });
    await closeSettings(page);
    const box = (id) => switches.boxes.find((b) => b.id === id) || {};
    check("U29-S01 默认：流式开、图片关；四个聊天开关都是真控件（无 M5、无 disabled）",
      rootDefaults.stream === "on" && rootDefaults.images === "off"
        && switches.boxes.length === 4
        && switches.boxes.every((b) => !b.missing && b.wired === "settings" && b.disabled === false)
        && box("st-stream-replies").checked === true && box("st-auto-load-images").checked === false
        && box("st-enter-to-send").checked === true && box("st-show-tool-activity").checked === true
        && switches.m5InChat === 0,
      { rootDefaults, switches });

    // ===================================================================
    // U29-S01 (on): deltas still paint (the Q03 regression is fixed) and done is the full body
    // ===================================================================
    const onBaseline = await page.evaluate(ASSISTANT_COUNT);
    await watchThread(page);
    await sendMessage(page, "慢一点说，注意按停止");
    await waitRunStarted(page);
    let partialSeen = false;
    try {
      await page.waitForFunction((baseline) => {
        const nodes = Array.from(document.querySelectorAll("#bot-thread .rkb-msg:not(.user) .rkb-text"));
        return nodes.length > baseline && nodes[nodes.length - 1].textContent.length > 0
          && document.getElementById("rkc-status")?.dataset.state === "running";
      }, { timeout: 20000 }, onBaseline);
      partialSeen = true;
    } catch (e) {
      partialSeen = false;
    }
    const duringOn = await page.evaluate(() => ({
      count: document.querySelectorAll("#bot-thread .rkb-msg:not(.user)").length,
      last: (() => {
        const nodes = document.querySelectorAll("#bot-thread .rkb-msg:not(.user) .rkb-text");
        return nodes.length ? nodes[nodes.length - 1].textContent : "";
      })(),
    }));
    await waitRunIdle(page);
    const onSeen = await page.evaluate(STOP_WATCH);
    const onTexts = await assistantTexts(page);
    const onFinal = onTexts[onTexts.length - 1] || "";
    const onSnapshots = onSeen.filter((s) => s.count === onBaseline + 1);
    const partials = new Set(onSnapshots.map((s) => s.last).filter((t) => t !== onFinal));
    check("U29-S01 流式开：delta 逐段上屏（Q03 回归已修），done 后是完整正文",
      partialSeen && duringOn.count === onBaseline + 1
        && duringOn.last.length > 0 && duringOn.last !== onFinal
        && partials.size >= 1
        && onTexts.length === onBaseline + 1
        && onFinal.length > 100 && onFinal === onSnapshots[onSnapshots.length - 1].last
        && onFinal.includes("故意慢一点") && onFinal.includes("停止"),
      { partialSeen, duringOn: duringOn.last.length, final: onFinal.length,
        partialSnapshots: partials.size, snapshots: onSnapshots.length });

    // ===================================================================
    // U29-S01 (off): turn streaming off through the UI
    // ===================================================================
    await setSwitch(page, "st-stream-replies", "data-chat-stream", false);
    const offRoot = await page.evaluate(() => document.documentElement.getAttribute("data-chat-stream"));
    const offBaseline = await page.evaluate(ASSISTANT_COUNT);
    await watchThread(page);
    await sendMessage(page, "慢一点说，再看一次");
    await waitRunStarted(page);
    // Poll while the run is live: there must be no new assistant bubble / no partial text at all.
    const liveSamples = [];
    for (let i = 0; i < 6; i += 1) {
      liveSamples.push(await page.evaluate((baseline) => {
        const nodes = Array.from(document.querySelectorAll("#bot-thread .rkb-msg:not(.user) .rkb-text"));
        return { count: nodes.length, last: nodes.length ? nodes[nodes.length - 1].textContent : "",
          state: document.getElementById("rkc-status")?.dataset.state || "" };
      }, offBaseline));
      await sleepMs(250);
    }
    await waitRunIdle(page);
    const offSeen = await page.evaluate(STOP_WATCH);
    const offTexts = await assistantTexts(page);
    const offFinal = offTexts[offTexts.length - 1] || "";
    const beforeDone = offSeen.filter((s) => s.count > offBaseline && s.last !== offFinal);
    check("U29-S01 流式关：done 之前没有半成品（轮询 + MutationObserver），done 后整条回答一次出现",
      offRoot === "off" && liveSamples.every((s) => s.count === offBaseline)
        && offSeen.every((s) => s.count === offBaseline || (s.count === offBaseline + 1 && s.last === offFinal))
        && beforeDone.length === 0
        && offTexts.length === offBaseline + 1
        && offFinal.length > 100 && offFinal === onSnapshots[onSnapshots.length - 1].last,
      { offRoot, liveSamples: liveSamples.map((s) => [s.count, s.state]),
        snapshots: offSeen.length, beforeDone: beforeDone.length, final: offFinal.length });

    // Reload: the preference and the complete answer come from the server / history, not from a script.
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await openBuilder(page);
    const reloadRoot = await page.evaluate(() => document.documentElement.getAttribute("data-chat-stream"));
    const reloadTexts = await assistantTexts(page);
    check("U29-S01 刷新后：流式仍是关（服务端写在 <html>），正文与刚才的完整回答一致",
      reloadRoot === "off" && reloadTexts[reloadTexts.length - 1] === offFinal,
      { reloadRoot, same: reloadTexts[reloadTexts.length - 1] === offFinal });

    // Back on for the image scenarios (the shipped streaming mode).
    await setSwitch(page, "st-stream-replies", "data-chat-stream", true);

    // ===================================================================
    // U29-S02: images off by default → inert placeholders, no <img>, no request
    // ===================================================================
    await sendMessage(page, "网络图片");
    await waitRunStarted(page);
    await waitRunIdle(page);
    const offSummary = await page.evaluate(IMAGE_SUMMARY, "图片验收");
    const offCount = offSummary ? offSummary.items.length : -1;
    const offStates = offSummary ? offSummary.items.map((i) => i.state) : [];
    const offSafe = offSummary ? offSummary.items.filter((i) => i.host) : [];
    check("U29-S02 图片默认关：https 图片是带域名/alt/「网络图片已关闭」的 inert 占位符；无 <img>、无请求",
      Boolean(offSummary) && offSummary.imgs === 0
        && offCount === 17
        && offStates.filter((s) => s === "off").length === 3
        && offStates.filter((s) => s === "blocked").length === 14
        && offSummary.items.every((i) => i.tag === "SPAN" && i.buttons === 0 && i.nestedImgs === 0)
        && offSummary.items.filter((i) => i.state === "off").every((i) =>
          i.hostText === "img.example.com" || i.hostText === "cdn.example.com"
          || i.hostText === "fail.example.com")
        && offSafe.every((i) => i.note === "网络图片已关闭")
        && offSummary.items.filter((i) => i.state === "blocked")
          .every((i) => i.note === "不加载此图片：仅支持 https 公网地址" && i.href === "")
        && imageRequests.length === 0 && !offSummary.html.includes("<img"),
      { count: offCount, states: offStates, requests: imageRequests.slice(),
        first: offSummary ? offSummary.items[0] : null });

    // ===================================================================
    // U29-S02 (on): the switch turns the existing placeholders into buttons, without a reload
    // ===================================================================
    await setSwitch(page, "st-auto-load-images", "data-chat-images", true);
    await sleepMs(300);
    const onSummary = await page.evaluate(IMAGE_SUMMARY, "图片验收");
    const ready = onSummary ? onSummary.items.filter((i) => i.state === "ready") : [];
    check("U29-S02 打开开关：既有占位符就地变成可点击按钮（无 reload、无预加载、落盘 on）",
      Boolean(onSummary) && onSummary.imgs === 0 && imageRequests.length === 0
        && ready.length === 3
        && ready.every((i) => i.tag === "BUTTON" && i.note === "点击加载图片" && i.disabled === false
          && (i.hostText === "img.example.com" || i.hostText === "cdn.example.com"
            || i.hostText === "fail.example.com"))
        && ready[0].altText === "公开图"
        && ready[0].href === IMG_OK
        && onSummary.items.filter((i) => i.state === "blocked").length === 14
        && onSummary.items.filter((i) => i.state === "blocked")
          .every((i) => i.tag === "SPAN" && i.nestedImgs === 0),
      { ready: ready.length, blocked: onSummary ? onSummary.items.length - ready.length : -1,
        requests: imageRequests.length, first: ready[0] || null });

    // ===================================================================
    // U29-S03: click → exactly one request → <img>; 404 → failed placeholder
    // ===================================================================
    const clicked = await page.evaluate(() => {
      const button = document.querySelector(
        '#bot-thread .rkb-img[data-img-state="ready"][data-img-host="img.example.com"]');
      if (!button) return false;
      button.click();
      return true;
    });
    let okLoaded = true;
    try {
      await page.waitForFunction(
        () => document.querySelectorAll("#bot-thread img.rkb-img-loaded").length === 1,
        { timeout: 12000 });
    } catch (e) {
      okLoaded = false;
    }
    await sleepMs(250);
    const afterClick = await page.evaluate(() => {
      const img = document.querySelector("#bot-thread img.rkb-img-loaded");
      return {
        imgs: document.querySelectorAll("#bot-thread img").length,
        loaded: img ? { src: img.getAttribute("src") || "", alt: img.alt || "",
          referrerpolicy: img.getAttribute("referrerpolicy") || "",
          decoding: img.getAttribute("decoding") || "", complete: img.complete,
          naturalWidth: img.naturalWidth } : null,
        stillPlaceholderForOk: Boolean(document.querySelector(
          '#bot-thread .rkb-img[data-img-host="img.example.com"]')),
      };
    });
    const okRequests = imageRequests.filter((u) => u === IMG_OK);
    check("U29-S03 点击才加载：点击前 0 请求；点一次 → 1 个 https 请求 + 1 个 <img referrerpolicy=no-referrer>",
      clicked && okLoaded && afterClick.imgs === 1 && afterClick.loaded !== null
        && afterClick.loaded.src === IMG_OK && afterClick.loaded.alt === "公开图"
        && afterClick.loaded.referrerpolicy === "no-referrer"
        && afterClick.loaded.complete === true && afterClick.loaded.naturalWidth === 1
        && afterClick.stillPlaceholderForOk === false
        && okRequests.length === 1 && imageRequests.length === 1,
      { clicked, afterClick, requests: imageRequests.slice() });

    const failClicked = await page.evaluate(() => {
      const button = document.querySelector(
        '#bot-thread .rkb-img[data-img-state="ready"][data-img-host="fail.example.com"]');
      if (!button) return false;
      button.click();
      return true;
    });
    let failSeen = true;
    try {
      await page.waitForFunction(
        () => Boolean(document.querySelector('#bot-thread .rkb-img[data-img-state="failed"]')),
        { timeout: 12000 });
    } catch (e) {
      failSeen = false;
    }
    await sleepMs(200);
    const failSummary = await page.evaluate(IMAGE_SUMMARY, "图片验收");
    const failed = failSummary ? failSummary.items.filter((i) => i.state === "failed") : [];
    check("U29-S03 加载失败：显示「图片加载失败」文本占位符（host 仍在），没有破图 <img>",
      failClicked && failSeen && failSummary.imgs === 1
        && failed.length === 1 && failed[0].tag === "SPAN" && failed[0].note === "图片加载失败"
        && failed[0].hostText === "fail.example.com" && failed[0].nestedImgs === 0
        && imageRequests.filter((u) => u === IMG_FAIL).length === 1
        && imageRequests.length === 2,
      { failed: failed[0] || null, imgs: failSummary ? failSummary.imgs : -1,
        requests: imageRequests.slice() });

    // ===================================================================
    // U29-S04: unsafe schemes / hosts are blocked and never requested
    // ===================================================================
    const blockedNow = failSummary.items.filter((i) => i.state === "blocked");
    const probePattern = /^(data:|javascript:|http:\/\/|https:\/\/user:pass@|https:\/\/localhost|https:\/\/intranet|https:\/\/nas\.local|https:\/\/127\.0\.0\.1\/|https:\/\/2130706433|https:\/\/10\.0\.0\.1|https:\/\/192\.168\.1\.1|https:\/\/\[::1\]|https:\/\/\[::ffff:127\.0\.0\.1\]|\/\/example\.com)/;
    check("U29-S04 非 https / 本机 / 内网 / 映射地址：14 个全是 blocked 占位符，永不 <img>、永不请求",
      blockedNow.length === 14
        && blockedNow.every((i) => i.tag === "SPAN" && i.state === "blocked" && i.note === "不加载此图片：仅支持 https 公网地址"
          && i.href === "" && i.nestedImgs === 0 && i.buttons === 0)
        && blockedNow.every((i) => !probePattern.test(i.href) && !i.href.startsWith("https://"))
        && imageRequests.length === 2
        && imageRequests.every((u) => u === IMG_OK || u === IMG_FAIL)
        && failSummary.imgs === 1,
      { blocked: blockedNow.length, requests: imageRequests.slice(),
        blockedHosts: blockedNow.map((i) => i.host) });

    // Turn the switch off: the remaining ready placeholder becomes inert again; no new request.
    await setSwitch(page, "st-auto-load-images", "data-chat-images", false);
    await sleepMs(300);
    const finalSummary = await page.evaluate(IMAGE_SUMMARY, "图片验收");
    const finalOff = finalSummary ? finalSummary.items.filter((i) => i.state === "off") : [];
    check("U29-S04 关闭开关：剩余 ready 占位符回到 inert off（按钮消失），没有新请求",
      Boolean(finalSummary) && finalOff.length === 1 && finalOff[0].tag === "SPAN"
        && finalOff[0].note === "网络图片已关闭" && finalOff[0].hostText === "cdn.example.com"
        && finalSummary.items.filter((i) => i.state === "ready").length === 0
        && imageRequests.length === 2 && finalSummary.imgs === 1,
      { off: finalOff.map((i) => i.hostText), requests: imageRequests.slice() });

    // ===================================================================
    // no unexpected console errors / page errors (the deliberate 404 is the only allowed error)
    // ===================================================================
    const unexpected = consoleErrors.filter((text) =>
      !/Failed to load resource/.test(text) && !/fail\.example\.com/.test(text));
    check("页面没有未捕获异常；console 错误只有那一张故意 404 的图片",
      unexpected.length === 0 && pageErrors.length === 0,
      { console: unexpected.slice(0, 3), page: pageErrors.slice(0, 3) });
  } finally {
    if (browser) await browser.close().catch(() => {});
    await stopProcess(kernel?.proc);
    await stopProcess(provider?.proc);
    const logPath = join(work, "kernel.log");
    await writeFile(logPath, kernel && kernel.output ? kernel.output() : "", "utf8");
    process.stdout.write(`内核日志：${logPath}\n`);
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ ${failures} 项失败（共 ${checks} 项）\n`);
    process.exit(1);
  }
  process.stdout.write(
    `\n✅ U29 浏览器验收全部通过（${checks} 项 CHECK：四个聊天开关 / 流式开与关 / 图片默认关的占位符 / `
    + "点击才加载与失败占位符 / 非 https 与本机内网地址一律不加载）\n",
  );
}

main().catch((error) => {
  process.stdout.write(`\n❌ 剧本崩溃：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
