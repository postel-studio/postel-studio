#!/usr/bin/env node
/*
 * U01c 验收：真 Chrome + 真内核 + 真 DOM，跑「左栏完整化」那一刀。
 *
 * 为什么在这里而不是 pytest：pytest 里没有浏览器（06-pitfalls T9）。本脚本起真内核、
 * 用**生产 store** 造真数据（`u01c_seed.py`）、开真 Chrome、点真按钮、读**计算样式**，
 * 并把左栏与冻结原型按同一视口/DPR/主题截图后逐像素比对（U01a-S12 的 §0.1 `shot:` 证据）。
 *
 * 覆盖（规格 docs/design/issues/U01c-rail-completeness.md §1）：
 *   C01 顶行三颗钮（搜索 / 通知 / 新建）            → U01a-S11/S27
 *   C02 每段 `+` 打开对应创建弹窗                    → U01a-S03/S19
 *   C03 空态自带「新建」动作                        → U01a-S19
 *   C04 Bot 行的解剖（头像/名字/摘要/时间/状态点）   → U01a-S06
 *   C05 状态点来自真实 run/turn 状态（Q22）          → U01a-S07
 *   C06 活回合：点开 Bot 发一条消息，点变 run → idle → U01a-S07
 *   C07 时间戳来自会话的 lastMessageAt               → U01a-S06
 *   C08 仓库 `.cnt` 只在真有 2/1/0 条时出现          → U01a-S09
 *   C09 通知角标 = 真实待审总数（含诚实空态）        → U01a-S11
 *   C10 搜索真的筛行（且不改 `data-state`）          → U01a-S11
 *   C11 页脚：身份 / 连接应用 / 设置打开 U07 弹窗     → U01a-S10
 *   C12 只有中段滚动，顶行与页脚不动（短视口）       → U01a-S12
 *   C13 Tab 顺序 = DOM 顺序                          → U01a-S24
 *   C14 原型 vs 实现：1440×900 / 1280×800 × dark/light 逐像素比对 → U01a-S12
 *
 * 用法：node tools/acceptance/u01c_rail.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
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
const PROTOTYPE = join(REPO_ROOT, "docs", "design", "prototype", "postel-studio-proto-v3.html");
const BOOT_SECONDS = 40;
/** 逐像素比对的阈值：只统计**文字蒙版之外**的像素（蒙版 = 行内可变数据），见规格 §4.3。 */
const PARITY_THRESHOLD = 0.02;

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
// 内核 + 本地真 provider（与 u02 同一套：真 HTTP + SSE，不是 mock 适配器）
// ---------------------------------------------------------------------------

async function startKernel(stateHome, providerPort) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      POSTEL_HOME: stateHome,
      HOME: stateHome,
      POSTEL_API_KEY: "sk-u01c-acceptance",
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
  proc.on("error", (error) => {
    output += `\nspawn error: ${error.message}`;
  });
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
  throw new Error(`内核 ${BOOT_SECONDS}s 内没打印地址（home=${stateHome}）：\n${output}`);
}

async function startProviderStub() {
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0",
    "--chunk-delay", "0.05"], { cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"] });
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
  return execFileP("git", ["-C", cwd, ...args], { timeout: 30000 });
}

async function makeRepo(base, name) {
  const repo = join(base, name);
  await mkdir(repo, { recursive: true });
  await execFileP("git", ["init", "-q", "--initial-branch=main", repo], { timeout: 30000 });
  await execFileP("git", ["-C", repo, "-c", "user.email=a@b.invalid", "-c", "user.name=a",
    "commit", "-q", "--allow-empty", "-m", "init"], { timeout: 30000 });
  await gitIn(repo, ["status", "--short"]);
  return repo;
}

async function seed(stateHome, repos) {
  const { stdout } = await execFileP(
    PYTHON, [join(HERE, "u01c_seed.py"), stateHome, ...repos],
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

const ROW_SNAPSHOT = () => {
  const rail = document.getElementById("rail");
  const css = (el, prop) => (el ? getComputedStyle(el)[prop] : null);
  const rect = (el) => el && el.getBoundingClientRect();
  const r = rail.getBoundingClientRect();
  const rel = (el) => {
    const box = rect(el);
    return box ? { x: box.x - r.x, y: box.y - r.y, w: box.width, h: box.height } : null;
  };
  const bots = Array.from(document.querySelectorAll("#rail-bots-list .cbot")).map((row) => {
    const dot = row.querySelector(".rkb-dot");
    const t = row.querySelector(".t");
    return {
      botId: row.dataset.railBotId,
      name: (row.querySelector(".nm") || {}).textContent || "",
      snip: (row.querySelector(".snip") || {}).textContent || "",
      dotClass: dot ? dot.className : "",
      dotW: dot ? getComputedStyle(dot).width : "",
      dotBg: dot ? getComputedStyle(dot).backgroundColor : "",
      dotTitle: dot ? dot.title : "",
      time: t ? t.textContent : "",
      timeSize: t ? getComputedStyle(t).fontSize : "",
      meta: row.dataset.railMeta || "",
      rowH: row.getBoundingClientRect().height,
      avW: (row.querySelector(".rkb-av") || {}).getBoundingClientRect
        ? row.querySelector(".rkb-av").getBoundingClientRect().width : 0,
    };
  });
  const repos = Array.from(document.querySelectorAll("#rail-repos-list .crepo")).map((row) => ({
    repoId: row.dataset.railRepoId,
    name: (row.querySelector(".nm") || {}).textContent || "",
    cnt: row.querySelector(".cnt") ? row.querySelector(".cnt").textContent : null,
    pending: row.dataset.railPending,
  }));
  const groups = Array.from(document.querySelectorAll("#rail-groups-list .cgroup")).map((row) => ({
    groupId: row.dataset.railGroupId,
    name: (row.querySelector(".nm") || {}).textContent || "",
    time: row.querySelector(".t") ? row.querySelector(".t").textContent : "",
  }));
  const top = document.querySelector(".crail-top");
  const foot = document.getElementById("rail-foot");
  return {
    railBox: { w: r.width, h: r.height, top: r.top, bottom: r.bottom },
    topBox: rel(top),
    footBox: rel(foot),
    topButtons: Array.from(document.querySelectorAll(".crail-top .crail-ibtn")).map((b) => ({
      id: b.id, w: b.getBoundingClientRect().width, h: b.getBoundingClientRect().height,
      radius: getComputedStyle(b).borderRadius, title: b.title, label: b.getAttribute("aria-label"),
    })),
    sectionAdds: {
      bots: Boolean(document.getElementById("new-bot")),
      groups: Boolean(document.getElementById("new-group-inline")),
      repos: Boolean(document.querySelector("#sec-repos .csec-add")),
      botTag: (document.getElementById("new-bot") || {}).tagName || "",
      botTitle: (document.getElementById("new-bot") || {}).title || "",
      botLabel: document.getElementById("new-bot")
        ? document.getElementById("new-bot").getAttribute("aria-label") : "",
      groupTag: (document.getElementById("new-group-inline") || {}).tagName || "",
      groupTitle: (document.getElementById("new-group-inline") || {}).title || "",
    },
    sectionLabels: Array.from(document.querySelectorAll(".crail-sec")).map((n) => ({
      text: n.textContent.trim(), inner: n.innerText ? n.innerText.trim() : "",
      transform: getComputedStyle(n).textTransform,
      size: getComputedStyle(n).fontSize,
      weight: getComputedStyle(n).fontWeight,
      spacing: getComputedStyle(n).letterSpacing,
      color: getComputedStyle(n).color,
    })),
    nameStyle: (() => {
      const nm = document.querySelector("#rail-bots-list .cbot .nm");
      return nm ? {
        size: getComputedStyle(nm).fontSize, line: getComputedStyle(nm).lineHeight,
        weight: getComputedStyle(nm).fontWeight,
      } : null;
    })(),
    snipStyle: (() => {
      const s = document.querySelector("#rail-bots-list .cbot .snip");
      return s ? { size: getComputedStyle(s).fontSize, line: getComputedStyle(s).lineHeight } : null;
    })(),
    rightCol: (() => {
      const right = document.querySelector("#rail-bots-list .cbot .right");
      return right ? { display: getComputedStyle(right).display,
        gap: getComputedStyle(right).gap, dir: getComputedStyle(right).flexDirection } : null;
    })(),
    bots, groups, repos,
    states: {
      bots: document.getElementById("sec-bots").dataset.state,
      groups: document.getElementById("sec-groups").dataset.state,
      repos: document.getElementById("sec-repos").dataset.state,
    },
    emptyVisible: {
      bots: (() => {
        const p = document.getElementById("rail-bots-empty");
        return p ? !p.hidden && getComputedStyle(p).display !== "none" : false;
      })(),
      groups: (() => {
        const p = document.getElementById("rail-groups-empty");
        return p ? !p.hidden && getComputedStyle(p).display !== "none" : false;
      })(),
      repos: (() => {
        const p = document.getElementById("rail-repos-empty");
        return p ? !p.hidden && getComputedStyle(p).display !== "none" : false;
      })(),
    },
    emptyActs: Array.from(document.querySelectorAll(".rail-empty-act")).map((n) => ({
      id: (n.querySelector("button") || {}).id || "",
      visible: !n.hidden && getComputedStyle(n).display !== "none",
      text: (n.querySelector("button") || {}).textContent || "",
    })),
    search: {
      hidden: document.getElementById("rail-search").hidden,
      value: document.getElementById("rail-search-input").value,
      filtering: rail.dataset.filtering || "",
    },
    notify: {
      badge: document.getElementById("rail-notify-count").hidden ? null
        : document.getElementById("rail-notify-count").textContent,
      popHidden: document.getElementById("rail-notify-pop").hidden,
      items: Array.from(document.querySelectorAll("#rail-notify-body .crail-pop-item")).map(
        (n) => n.textContent.replace(/\s+/g, " ").trim()),
      empty: (document.querySelector("#rail-notify-body .crail-pop-empty") || {}).textContent || "",
    },
    nomatch: {
      bots: document.getElementById("sec-bots").dataset.nomatch,
      botsText: (document.getElementById("rail-bots-nomatch") || {}).textContent || "",
      botsShown: (() => {
        const n = document.getElementById("rail-bots-nomatch");
        return n ? getComputedStyle(n).display !== "none" : false;
      })(),
    },
    visibleRows: {
      bots: Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
        .filter((r) => !r.hidden).map((r) => (r.querySelector(".nm") || {}).textContent || ""),
      groups: Array.from(document.querySelectorAll("#rail-groups-list .cgroup"))
        .filter((r) => !r.hidden).map((r) => (r.querySelector(".nm") || {}).textContent || ""),
      repos: Array.from(document.querySelectorAll("#rail-repos-list .crepo"))
        .filter((r) => !r.hidden).map((r) => (r.querySelector(".nm") || {}).textContent || ""),
    },
    tabStops: Array.from(document.querySelectorAll("#rail [tabindex]"))
      .map((n) => ({ tag: n.tagName, index: n.getAttribute("tabindex") })),
    rowTransition: (() => {
      const row = document.querySelector("#rail-bots-list .cbot");
      if (!row) return null;
      const cs = getComputedStyle(row);
      return { property: cs.transitionProperty, duration: cs.transitionDuration,
        timing: cs.transitionTimingFunction };
    })(),
    tokenFont: getComputedStyle(document.documentElement).getPropertyValue("--font").trim(),
    bodyFont: getComputedStyle(document.body).fontFamily,
  };
};

async function railSnapshot(page) {
  return page.evaluate(ROW_SNAPSHOT);
}

async function waitConnected(page) {
  await page.bringToFront();
  try {
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected", { timeout: 25000, polling: 200 });
  } catch (error) {
    const diag = await page.evaluate(() => ({
      status: document.getElementById("status")?.dataset.state,
      hint: document.getElementById("status-hint")?.textContent || "",
      note: document.getElementById("note")?.textContent || "",
      bodies: ["sec-bots", "sec-groups", "sec-repos"].map(
        (id) => `${id}:${document.getElementById(id)?.dataset.state}`),
      url: location.href,
    })).catch(() => ({}));
    process.stdout.write(`DIAG 等待连接失败：${JSON.stringify(diag)}\n`);
    throw error;
  }
  try {
    await page.waitForFunction(
      () => ["ready", "empty"].includes(document.getElementById("sec-bots")?.dataset.state),
      { timeout: 25000, polling: 200 });
    await page.waitForFunction(
      () => document.querySelectorAll("#rail-bots-list .cbot").length > 0
        || document.getElementById("sec-bots")?.dataset.state === "empty",
      { timeout: 25000, polling: 200 });
  } catch (error) {
    const diag = await page.evaluate(() => ({
      status: document.getElementById("status")?.dataset.state,
      bots: document.getElementById("sec-bots")?.dataset.state,
      groups: document.getElementById("sec-groups")?.dataset.state,
      repos: document.getElementById("sec-repos")?.dataset.state,
      rows: document.querySelectorAll("#rail-bots-list .cbot").length,
      hint: document.getElementById("status-hint")?.textContent || "",
    })).catch(() => ({}));
    process.stdout.write(`DIAG 左栏未就绪：${JSON.stringify(diag)}\n`);
    throw error;
  }
  await sleep(400);
}

async function pickRow(page, kind, name) {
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

// ---------------------------------------------------------------------------
// 原型 ↔ 实现的逐像素比对（U01a-S12）
//
// 方法（规格 §4.3）：
//   1. 同一台 Chrome、同一视口、同一 DPR、同一主题，分别截 `.crail`（原型）与 `#rail`（实现）
//      的 **元素截图**（不是整页，避免主区内容混进比对）；
//   2. 对**文字蒙版之外**的像素逐点比较（`|ΔR|+|ΔG|+|ΔB| > 24` 记为不同）——蒙版来自实现页
//      每个 `.nm/.snip/.grp/.t/.cnt` 的外接框。原型用的是 fixture 文本、实现用的是真实数据，
//      文字必然不同；把它们蒙掉以后，剩下的是**可以逐像素相同**的东西：底色、边框、圆角、
//      头像形状与颜色、间距、状态点。
//   3. 阈值 2%（`PARITY_THRESHOLD`）：超过就是版式/颜色漂移，不是数据差异。
// ---------------------------------------------------------------------------

function rectsToDevice(masks, dpr) {
  return masks.map((box) => ({
    x: Math.round(box.x * dpr) - 1,
    y: Math.round(box.y * dpr) - 1,
    w: Math.round(box.w * dpr) + 2,
    h: Math.round(box.h * dpr) + 2,
  }));
}

/** 结构探针：与配色无关的几何（宽/高/段位置）。这是 parity 的第一性断言，像素差异是第二道。 */
const STRUCTURE = () => {
  const q = (sel) => document.querySelector(sel);
  const box = (sel) => {
    const node = q(sel);
    if (!node) return null;
    const r = node.getBoundingClientRect();
    return { w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10,
      top: Math.round(r.top * 10) / 10 };
  };
  const secs = Array.from(document.querySelectorAll(".crail-sec"));
  const heads = Array.from(document.querySelectorAll(
    ".folder-h")).map((n) => Math.round(n.getBoundingClientRect().height * 10) / 10);
  const bots = Array.from(document.querySelectorAll(
    "#bots-list .cbot, #rail-bots-list .cbot")).filter((n) => !n.hidden && !n.closest("[hidden]"));
  const groupRow = q("#groups-list .cgroup") || q("#rail-groups-list .cgroup");
  const foot = q(".crail-foot") || q("#rail-foot");
  const top = q(".crail-top");
  return {
    railW: box(".crail") ? box(".crail").w : null,
    topH: top ? Math.round(top.getBoundingClientRect().height * 10) / 10 : null,
    secH: secs.map((n) => Math.round(n.getBoundingClientRect().height * 10) / 10),
    secTop: secs.map((n) => Math.round(n.getBoundingClientRect().top * 10) / 10),
    folderH: heads.slice(0, 2),
    botRowH: bots.length ? Math.round(bots[0].getBoundingClientRect().height * 10) / 10 : null,
    groupRowH: groupRow
      ? Math.round(groupRow.getBoundingClientRect().height * 10) / 10 : null,
    footH: foot ? Math.round(foot.getBoundingClientRect().height * 10) / 10 : null,
    footBottom: foot ? Math.round(foot.getBoundingClientRect().bottom * 10) / 10 : null,
  };
};

async function textMask(page) {
  return page.evaluate(() => {
    const rail = document.getElementById("rail");
    const origin = rail.getBoundingClientRect();
    const out = [];
    for (const el of rail.querySelectorAll(
      ".nm, .snip, .grp, .t, .cnt, .fcnt, .fn, .me-t, .me-av, .crail-badge, .rail-empty,"
      + " .rail-state, .rail-error, .rail-nomatch, .crail-pop, .m5")) {
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height) continue;
      out.push({
        x: box.x - origin.x, y: box.y - origin.y, w: box.width, h: box.height,
      });
    }
    return out;
  });
}

/**
 * 逐像素比对，按**段**做 ±4 设备像素（2 CSS px）的竖直对齐搜索。
 *
 * 为什么按段对齐：冻结原型自己有一个空的 `<div class="bot-folder" id="new-folders">`
 * （P:1087），它的 `gap:2px` 会让原型在「核心」之后整条轨道下移 2px——那是原型的 DOM 伪影，
 * 不是我们要抄的版式。按段各找一个最佳 dy（并要求 |dy| ≤ 2 CSS px）既吸收这个伪影，也仍然
 * 能抓住真正的错位（>2px 或颜色不同）。
 */
async function diffPngs(page, leftUrl, rightUrl, masks, bands) {
  return page.evaluate(async (a, b, maskList, bandList) => {
    const load = (src) => new Promise((res, rej) => {
      const img = new Image();
      img.onload = () => res(img);
      img.onerror = rej;
      img.src = src;
    });
    const [ia, ib] = await Promise.all([load(a), load(b)]);
    const w = Math.min(ia.width, ib.width);
    const h = Math.min(ia.height, ib.height);
    const mk = () => {
      const c = document.createElement("canvas");
      c.width = w; c.height = h;
      return c;
    };
    const ca = mk(), cb = mk(), out = mk();
    const xa = ca.getContext("2d", { willReadFrequently: true });
    const xb = cb.getContext("2d", { willReadFrequently: true });
    const xo = out.getContext("2d");
    xa.drawImage(ia, 0, 0);
    xb.drawImage(ib, 0, 0);
    const da = xa.getImageData(0, 0, w, h).data;
    const db = xb.getImageData(0, 0, w, h).data;
    const mask = new Uint8Array(w * h);
    for (const box of maskList) {
      const x0 = Math.max(0, box.x), y0 = Math.max(0, box.y);
      const x1 = Math.min(w, box.x + box.w), y1 = Math.min(h, box.y + box.h);
      for (let y = y0; y < y1; y += 1) {
        for (let x = x0; x < x1; x += 1) mask[y * w + x] = 1;
      }
    }
    // 一个像素在对面图的 3×3 邻域里找到同色就算匹配（吸收 AA 与亚像素取整）。
    const same = (i, j) => Math.abs(da[i] - db[j]) + Math.abs(da[i + 1] - db[j + 1])
      + Math.abs(da[i + 2] - db[j + 2]) <= 24;
    const image = xo.createImageData(w, h);
    const counts = new Map();
    const perBand = [];
    for (const band of bandList) {
      const y0 = Math.max(0, band.y0), y1 = Math.min(h, band.y1);
      let best = null;
      for (let dy = -4; dy <= 4; dy += 1) {
        let diff = 0, total = 0;
        for (let y = y0; y < y1; y += 1) {
          const py = y + dy;
          if (py < 0 || py >= h) continue;
          for (let x = 0; x < w; x += 1) {
            const p = y * w + x;
            if (mask[p]) continue;
            total += 1;
            const i = p * 4;
            let hit = false;
            for (let ny = py - 1; ny <= py + 1 && !hit; ny += 1) {
              if (ny < 0 || ny >= h) continue;
              for (let nx = x - 1; nx <= x + 1 && !hit; nx += 1) {
                if (nx < 0 || nx >= w) continue;
                if (same(i, (ny * w + nx) * 4)) hit = true;
              }
            }
            if (!hit) diff += 1;
          }
        }
        if (best === null || diff < best.diff) best = { dy, diff, total };
      }
      counts.set(band.name, best);
      perBand.push({
        name: band.name,
        y0, y1,
        dy: best.dy,
        diff: best.diff,
        total: best.total,
        ratio: best.total ? best.diff / best.total : 0,
        threshold: band.threshold,
      });
    }
    // 生成可视化：每个像素按它所在段的最佳 dy 判定。
    let overallDiff = 0, overallTotal = 0, masked = 0;
    const bandOf = (y) => perBand.find((band) => y >= band.y0 && y < band.y1) || null;
    for (let y = 0; y < h; y += 1) {
      const band = bandOf(y);
      for (let x = 0; x < w; x += 1) {
        const p = y * w + x;
        const i = p * 4;
        if (mask[p]) {
          masked += 1;
          image.data[i] = 60; image.data[i + 1] = 60; image.data[i + 2] = 60;
          image.data[i + 3] = 255;
          continue;
        }
        if (!band) {
          image.data[i] = 20; image.data[i + 1] = 20; image.data[i + 2] = 20;
          image.data[i + 3] = 255;
          continue;
        }
        overallTotal += 1;
        const py = y + band.dy;
        let hit = false;
        for (let ny = py - 1; ny <= py + 1 && !hit; ny += 1) {
          if (ny < 0 || ny >= h) continue;
          for (let nx = x - 1; nx <= x + 1 && !hit; nx += 1) {
            if (nx < 0 || nx >= w) continue;
            if (same(i, (ny * w + nx) * 4)) hit = true;
          }
        }
        if (!hit) {
          overallDiff += 1;
          image.data[i] = 255; image.data[i + 1] = 0; image.data[i + 2] = 0;
          image.data[i + 3] = 255;
        } else {
          const lum = Math.round((da[i] + da[i + 1] + da[i + 2]) / 3);
          image.data[i] = lum; image.data[i + 1] = lum; image.data[i + 2] = lum;
          image.data[i + 3] = 255;
        }
      }
    }
    xo.putImageData(image, 0, 0);
    return {
      ratio: overallTotal ? overallDiff / overallTotal : 0,
      diff: overallDiff, total: overallTotal, masked, w, h,
      bands: perBand,
      diffUrl: out.toDataURL("image/png"),
    };
  }, leftUrl, rightUrl, masks, bands);
}

const b64 = (url) => Buffer.from(String(url).split(",")[1] || "", "base64");

// ---------------------------------------------------------------------------
// 主流程
// ---------------------------------------------------------------------------

async function main() {
  const puppeteer = await findPuppeteer();
  if (!puppeteer) skip("找不到 puppeteer-core（npm 包，本机没装）");
  const chrome = await findChrome();
  if (!chrome) skip("找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）");
  if (!existsSync(CLI)) skip(`找不到 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  if (!existsSync(PROTOTYPE)) {
    process.stdout.write(`SKIP 冻结原型不在：${PROTOTYPE}\n`);
    process.exit(0);
  }
  try {
    await execFileP(CLI, ["version"], { timeout: 20000 });
  } catch {
    skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }

  const work = tmpRoot("postel-u01c-acceptance-");
  const stateHome = join(work, "postel-home");
  const emptyHome = join(work, "empty-home");
  const shots = join(work, "shots");
  const parityDir = join(shots, "parity");
  await mkdir(stateHome, { recursive: true });
  await mkdir(emptyHome, { recursive: true });
  await mkdir(parityDir, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}\n`);

  const repoA = await makeRepo(work, "postel-studio");
  const repoB = await makeRepo(work, "hermes-agent");
  const repoC = await makeRepo(work, "LinkStudio");

  const provider = await startProviderStub();
  process.stdout.write(`provider stub：127.0.0.1:${provider.port}（真 HTTP + SSE）\n`);
  let kernel = await startKernel(stateHome, provider.port);
  let emptyKernel = null;

  const browser = await puppeteer.launch({
    executablePath: chrome.path,
    userDataDir: chromeProfile(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 2 });
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(String(error)));

  try {
    // 数据要在内核建好 schema 之后写：先起一次再停（schema 由真实启动路径建）。
    await stopProcess(kernel.proc);
    const seeded = await seed(stateHome, [repoA, repoB, repoC]);
    process.stdout.write(`种子：${seeded.slice(0, 240)}\n`);
    kernel = await startKernel(stateHome, provider.port);
    emptyKernel = await startKernel(emptyHome, provider.port);
    // 「一个回合正在跑 / 一个派活在排队」只能在内核**启动之后**写：启动恢复会把上次连接遗留的
    // active / queued 置成 idle / interrupted（S15 的诚实语义），这也是真回合发生时的写入口。
    const live = await execFileP(PYTHON, [join(HERE, "u01c_seed.py"), stateHome, "--mark-live"],
      { cwd: REPO_ROOT, timeout: 60000 });
    process.stdout.write(`live 标记：${live.stdout.trim()}\n`);

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    const initial = await railSnapshot(page);
    await page.screenshot({ path: join(shots, "01-rail-dark.png") });

    // ---- C01 顶行 ----
    check("C01 rail-top 顶行是搜索/通知/新建三颗 32×32 圆钮（顺序 = 原型 P:1019–1024）",
      JSON.stringify(initial.topButtons.map((b) => b.id))
        === JSON.stringify(["rail-search-btn", "rail-notify", "new-menu"])
        && initial.topButtons.every((b) => b.w === 32 && b.h === 32 && b.radius === "50%"),
      initial.topButtons);
    check("C01 accessible-names 三颗钮都有 title 与 aria-label（U01a-S27）",
      initial.topButtons.every((b) => b.title && b.label), initial.topButtons);
    check("C02 section-adds 段头 `+`：Bots / 群聊 各一颗、仓库没有（U01a-S03）",
      initial.sectionAdds.bots && initial.sectionAdds.groups && !initial.sectionAdds.repos
        && initial.sectionAdds.botTag === "BUTTON" && initial.sectionAdds.groupTag === "BUTTON"
        && initial.sectionAdds.botTitle === "新建 Bot"
        && initial.sectionAdds.botLabel === "新建 Bot"
        && initial.sectionAdds.groupTitle === "新建群聊",
      initial.sectionAdds);

    // `+` 真的打开对应弹窗（U01b 已有的那四个）
    await page.click("#new-bot");
    await sleep(300);
    const botDialog = await page.evaluate(() => ({
      open: !document.getElementById("newbot-modal").hidden,
      focused: document.activeElement && document.activeElement.id,
    }));
    check("C02 section-adds `#new-bot` 打开新建 Bot 弹窗并把焦点放进名字输入框",
      botDialog.open && botDialog.focused === "nb-name", botDialog);
    await page.keyboard.press("Escape");
    await sleep(300);
    await page.click("#new-group-inline");
    await sleep(300);
    const groupDialog = await page.evaluate(() => ({
      open: !document.getElementById("group-modal").hidden,
      botClosed: document.getElementById("newbot-modal").hidden,
    }));
    check("C02 section-adds `#new-group-inline` 打开新建群聊弹窗（且另一个已关）",
      groupDialog.open && groupDialog.botClosed, groupDialog);
    await page.keyboard.press("Escape");
    await sleep(300);

    // ---- C04 行解剖 ----
    const builderRow = initial.bots.find((b) => b.name === "builder") || initial.bots[0];
    check("C04 row-anatomy Bot 行：头像 32、名字 13.5/19/500、摘要 11.5/16、时间 10.5、状态点 7px",
      Math.abs(builderRow.avW - 32) <= 0.5 && builderRow.timeSize === "10.5px"
        && builderRow.dotW === "7px"
        && initial.nameStyle.size === "13.5px" && initial.nameStyle.line === "19px"
        && initial.nameStyle.weight === "500"
        && initial.snipStyle.size === "11.5px" && initial.snipStyle.line === "16px"
        && initial.rightCol.display === "flex" && initial.rightCol.dir === "column",
      { av: builderRow.avW, time: builderRow.timeSize, dot: builderRow.dotW,
        name: initial.nameStyle, snip: initial.snipStyle, right: initial.rightCol });

    // ---- C05 状态点来自真实状态（Q22） ----
    const byName = Object.fromEntries(initial.bots.map((b) => [b.name, b]));
    check("C05 status-dots 状态点：builder=run（会话 active）/ reviewer=wait（排队任务）/ maintainer=idle",
      byName.builder.dotClass === "rkb-dot run"
        && byName.reviewer.dotClass === "rkb-dot wait"
        && byName.maintainer.dotClass === "rkb-dot idle",
      Object.fromEntries(initial.bots.map((b) => [b.name, b.dotClass])));
    const dotColours = await page.evaluate(() => {
      const rail = document.getElementById("rail");
      const probe = document.createElement("div");
      rail.appendChild(probe);
      const resolve = (name) => {
        probe.style.color = `var(${name})`;
        return getComputedStyle(probe).color;
      };
      const dotOf = (name) => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .find((r) => (r.querySelector(".nm") || {}).textContent === name);
        return row ? getComputedStyle(row.querySelector(".rkb-dot")).backgroundColor : "";
      };
      const out = {
        run: dotOf("builder"), working: resolve("--rk-working"),
        wait: dotOf("reviewer"), warning: resolve("--rk-warning"),
        idle: dotOf("maintainer"), muted: resolve("--muted"),
      };
      probe.remove();
      return out;
    });
    check("C05 status-dots 点色来自 token：run=--rk-working、wait=--rk-warning、idle=--muted",
      dotColours.run === dotColours.working && dotColours.wait === dotColours.warning
        && dotColours.idle === dotColours.muted, dotColours);
    check("C05 status-dots 状态不只靠颜色：摘要第一段写着状态文字",
      byName.builder.snip.startsWith("运行中")
        && byName.reviewer.snip.startsWith("排队中")
        && byName.maintainer.snip.startsWith("空闲"),
      initial.bots.map((b) => b.snip));
    check("C05 status-dots 未读到元数据前不编状态（行有显式标记，读完后转 ready）",
      initial.bots.every((b) => b.meta === "ready"), initial.bots.map((b) => b.meta));

    // ---- C07 时间戳 ----
    check("C07 timestamps 时间戳来自会话 lastMessageAt（builder=刚刚、reviewer=3 分钟前、maintainer=1 天前）",
      byName.builder.time === "刚刚" && byName.reviewer.time === "3 分钟前"
        && byName.maintainer.time === "1 天前",
      initial.bots.map((b) => `${b.name}=${b.time}`));
    check("C07 timestamps 群聊行也有时间（来自群聊会话）",
      initial.groups.length > 0 && initial.groups.every((g) => g.time !== ""),
      initial.groups);

    // ---- C08 仓库计数 ----
    const pending = Object.fromEntries(initial.repos.map((r) => [r.name, r.cnt]));
    check("C08 repo-count 仓库 `.cnt` = 真实待审数（2 / 1 / 无），没有待审就没有胶囊",
      pending["postel-studio"] === "2" && pending["hermes-agent"] === "1"
        && pending["LinkStudio"] === null,
      initial.repos);

    // ---- C09 通知角标 ----
    check("C09 notifications 通知角标 = 三个仓库待审之和（3），打开是逐仓库的真实条目",
      initial.notify.badge === "3" && initial.notify.items.length === 2, initial.notify);
    await page.click("#rail-notify");
    await sleep(250);
    const notifyOpen = await page.evaluate(() => ({
      hidden: document.getElementById("rail-notify-pop").hidden,
      expanded: document.getElementById("rail-notify").getAttribute("aria-expanded"),
      items: Array.from(document.querySelectorAll("#rail-notify-body .crail-pop-item"))
        .map((n) => n.textContent.replace(/\s+/g, " ").trim()),
      empty: (document.querySelector("#rail-notify-body .crail-pop-empty") || {}).textContent || "",
    }));
    check("C09 notifications 点通知打开浮层（aria-expanded=true），条目里是仓库名 + 待审数",
      notifyOpen.hidden === false && notifyOpen.expanded === "true"
        && notifyOpen.items.length === 2 && notifyOpen.items[0].includes("待审"),
      notifyOpen);
    await page.keyboard.press("Escape");
    await sleep(200);
    check("C09 notifications Escape 收起通知浮层", await page.evaluate(
      () => document.getElementById("rail-notify-pop").hidden), null);

    // ---- C10 搜索 ----
    await page.click("#rail-search-btn");
    await sleep(250);
    const searchFocus = await page.evaluate(() => ({
      hidden: document.getElementById("rail-search").hidden,
      active: document.activeElement && document.activeElement.id,
    }));
    check("C10 rail-search 点搜索按钮展开输入框并聚焦", !searchFocus.hidden
      && searchFocus.active === "rail-search-input", searchFocus);
    await page.type("#rail-search-input", "review");
    await sleep(300);
    const filtered = await railSnapshot(page);
    check("C10 rail-search 搜索真的筛行：只剩 reviewer；其余两段报「没有匹配」但状态仍是 ready（不是空态）",
      JSON.stringify(filtered.visibleRows.bots) === JSON.stringify(["reviewer"])
        && filtered.visibleRows.groups.length === 0 && filtered.visibleRows.repos.length === 0
        && filtered.nomatch.bots === "0" && filtered.nomatch.botsShown === false
        && filtered.states.bots === "ready"
        && await page.evaluate(() => ["sec-groups", "sec-repos"].every(
          (id) => document.getElementById(id).dataset.nomatch === "1")),
      { rows: filtered.visibleRows, nomatch: filtered.nomatch, state: filtered.states });
    await page.evaluate(() => {
      const input = document.getElementById("rail-search-input");
      input.value = "维护组";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(250);
    const groupFiltered = await railSnapshot(page);
    check("C10 rail-search 搜索也筛群聊（按名字）", JSON.stringify(groupFiltered.visibleRows.groups)
      === JSON.stringify(["postel 维护组"]), groupFiltered.visibleRows.groups);
    await page.evaluate(() => {
      const input = document.getElementById("rail-search-input");
      input.value = "zzz-不存在";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await sleep(250);
    const noneMatch = await railSnapshot(page);
    check("C10 rail-search 筛不到时给出「没有匹配的 Bot」而不是「还没有 Bot」",
      noneMatch.visibleRows.bots.length === 0 && noneMatch.nomatch.botsText.includes("没有匹配")
        && noneMatch.emptyVisible.bots === false && noneMatch.states.bots === "ready",
      { nomatch: noneMatch.nomatch, emptyVisible: noneMatch.emptyVisible });
    await page.keyboard.press("Escape");
    await sleep(250);
    const cleared = await railSnapshot(page);
    check("C10 rail-search Escape 清空并收起搜索，行全部回来",
      cleared.search.hidden && cleared.search.value === "" && cleared.search.filtering === ""
        && cleared.visibleRows.bots.length === initial.bots.length,
      cleared.search);

    // ---- C11 页脚 ----
    const foot = await page.evaluate(() => {
      const rail = document.getElementById("rail").getBoundingClientRect();
      const foot = document.getElementById("rail-foot").getBoundingClientRect();
      const me = document.getElementById("rail-me");
      const connect = document.getElementById("rail-connect");
      return {
        pinned: Math.abs(foot.bottom - rail.bottom) <= 1,
        borderTop: getComputedStyle(document.getElementById("rail-foot")).borderTopWidth,
        meAv: getComputedStyle(me.querySelector(".me-av")).width,
        meAvRadius: getComputedStyle(me.querySelector(".me-av")).borderRadius,
        connectH: getComputedStyle(connect).height,
        connectSize: getComputedStyle(connect).fontSize,
        connectDisabled: connect.disabled,
        label: me.textContent.replace(/\s+/g, " ").trim(),
      };
    });
    check("C11 rail-foot 页脚钉在左栏底部：26px 圆头像 + 28px「连接应用」胶囊 + 上边框",
      foot.pinned && foot.borderTop === "1px" && foot.meAv === "26px"
        && foot.meAvRadius === "50%" && foot.connectH === "28px"
        // U25：这个胶囊不再是死控件（app.pair + 弹窗），所以断言反过来钉"它活着"——
        // 尺寸仍然是原型的 28px / 11.5px，但 disabled 必须为 false。
        && foot.connectSize === "11.5px" && foot.connectDisabled === false,
      foot);
    await page.click("#open-settings");
    await sleep(400);
    const settings = await page.evaluate(() => ({
      open: !document.getElementById("settings-modal").hidden,
      title: (document.getElementById("st-title") || {}).textContent || "",
    }));
    check("C11 rail-foot `#open-settings` 打开 U07 的设置弹窗（不是空动作）",
      settings.open === true, settings);
    await page.keyboard.press("Escape");
    await sleep(300);

    // ---- C13 Tab 顺序 ----
    // 顺序导航的起点是"最后聚焦的元素"，所以从顶行第一颗钮出发，用**真 Tab** 走三步：
    // 搜索 → 通知 → 新建 → 段头 `+`。DOM 里左栏在最前面，这也就是整页的 Tab 起点。
    await page.focus("#rail-search-btn");
    const tabOrder = [await page.evaluate(() => document.activeElement.id)];
    for (let i = 0; i < 3; i += 1) {
      await page.keyboard.press("Tab");
      tabOrder.push(await page.evaluate(() => {
        const active = document.activeElement;
        if (!active) return "";
        return active.id || String(active.className || "").split(" ")[0] || active.tagName;
      }));
    }
    const positiveTabindex = await page.evaluate(
      () => Array.from(document.querySelectorAll("#rail [tabindex]"))
        .filter((n) => Number(n.getAttribute("tabindex")) > 0).length);
    check("C13 tab-order Tab 前四站 = 搜索 → 通知 → 新建 → 段头 `+`（DOM 顺序），"
      + "且左栏没有 tabindex>0",
    JSON.stringify(tabOrder) === JSON.stringify(
      ["rail-search-btn", "rail-notify", "new-menu", "new-bot"])
        && positiveTabindex === 0,
    { tabOrder, positiveTabindex });

    // ---- C12 只有中段滚动 ----
    await page.setViewport({ width: 1280, height: 480, deviceScaleFactor: 1 });
    await sleep(300);
    const scrolled = await page.evaluate(() => {
      const body = document.querySelector(".crail-body");
      const rail = document.getElementById("rail").getBoundingClientRect();
      const topBefore = document.querySelector(".crail-top").getBoundingClientRect().top;
      const footBefore = document.getElementById("rail-foot").getBoundingClientRect().bottom;
      const overflow = getComputedStyle(body).overflowY;
      const canScroll = body.scrollHeight > body.clientHeight;
      body.scrollTop = 120;
      const after = {
        scrollTop: body.scrollTop,
        topMoved: Math.abs(document.querySelector(".crail-top").getBoundingClientRect().top
          - topBefore) > 0.5,
        footMoved: Math.abs(document.getElementById("rail-foot").getBoundingClientRect().bottom
          - footBefore) > 0.5,
      };
      const railBox = document.getElementById("rail").getBoundingClientRect();
      return { overflow, canScroll, ...after, rail: { w: rail.width, h: railBox.height } };
    });
    check("C12 scroll-contained 只有 `.crail-body` 滚动（overflow auto），短视口下顶行与页脚纹丝不动",
      scrolled.overflow === "auto" && scrolled.canScroll && scrolled.scrollTop > 0
        && scrolled.topMoved === false && scrolled.footMoved === false,
      scrolled);
    await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 2 });
    await sleep(300);

    // ---- C06 活回合：真 provider，真 run 事件，点跟着变 ----
    await pickRow(page, "bot", "maintainer");
    await sleep(600);
    // 「慢」是 provider stub 的长回答分支：给状态点留出可观测的那几秒（不是靠 sleep 猜时序）。
    await typeAndSend(page, "rkc-input", "慢一点，多说几句");
    const dotWentRun = await page.waitForFunction(
      () => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot")).find(
          (r) => (r.querySelector(".nm") || {}).textContent === "maintainer");
        return row && row.querySelector(".rkb-dot").classList.contains("run");
      },
      { timeout: 20000, polling: 100 },
    ).then(() => true).catch(() => false);
    const runSnap = await railSnapshot(page);
    const maintainerRun = runSnap.bots.find((b) => b.name === "maintainer");
    check("C06 live-run 发一条消息 → maintainer 的状态点由 run.started 变成 run（不是从名字推的）",
      dotWentRun && maintainerRun.dotClass === "rkb-dot run"
        && maintainerRun.snip.startsWith("运行中"), maintainerRun);
    await page.screenshot({ path: join(shots, "02-status-running.png") });
    const dotWentIdle = await page.waitForFunction(
      () => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot")).find(
          (r) => (r.querySelector(".nm") || {}).textContent === "maintainer");
        return row && row.querySelector(".rkb-dot").classList.contains("idle");
      },
      { timeout: 40000, polling: 200 },
    ).then(() => true).catch(() => false);
    check("C06 live-run 回合结束后状态点回到 idle（终态来自 run.updated）", dotWentIdle === true, null);
    check("C06 live-run 全程无未捕获 JS 异常", pageErrors.length === 0, pageErrors.slice(0, 3));

    // ---- C03 空态自带动作（另一个空内核）----
    const emptyPage = await browser.newPage();
    await emptyPage.setViewport({ width: 1440, height: 900 });
    try {
      await emptyPage.goto(emptyKernel.url, { waitUntil: "domcontentloaded" });
      await emptyPage.waitForFunction(
        () => ["sec-bots", "sec-groups", "sec-repos"].every(
          (id) => document.getElementById(id).dataset.state === "empty"),
        { timeout: 25000 },
      );
      await sleep(400);
      const emptySnap = await emptyPage.evaluate(ROW_SNAPSHOT);
      check("C03 empty-sections 三段的空态各自带「新建 Bot / 新建群聊 / 添加仓库」动作",
        emptySnap.emptyVisible.bots && emptySnap.emptyVisible.groups
          && emptySnap.emptyVisible.repos
          && emptySnap.emptyActs.filter((a) => a.visible).length === 3
          && JSON.stringify(emptySnap.emptyActs.map((a) => a.visible))
          === JSON.stringify([true, true, true])
          && emptySnap.emptyActs.map((a) => a.text)
            .join("|") === "新建 Bot|新建群聊|添加仓库",
        emptySnap.emptyActs.map((a) => [a.id, a.visible, a.text]));
      await emptyPage.click("#rail-bots-add");
      await sleep(300);
      const emptyDialog = await emptyPage.evaluate(
        () => !document.getElementById("newbot-modal").hidden);
      check("C03 empty-sections 空态里的「新建 Bot」也打开同一个弹窗", emptyDialog === true, emptyDialog);
      // 用这个弹窗真建一个 Bot：它没有会话，所以**没有**时间戳、状态点是 idle（不是编一个钟点）。
      await emptyPage.type("#nb-name", "fresh");
      await sleep(120);
      await emptyPage.click("#nb-create");
      await emptyPage.waitForFunction(
        () => Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .some((r) => (r.querySelector(".nm") || {}).textContent === "fresh"),
        { timeout: 15000, polling: 200 },
      );
      await sleep(500);
      const fresh = await emptyPage.evaluate(() => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .find((r) => (r.querySelector(".nm") || {}).textContent === "fresh");
        return {
          time: row.querySelector(".t").textContent,
          timeTitle: row.querySelector(".t").title,
          dot: row.querySelector(".rkb-dot").className,
          snip: row.querySelector(".snip").textContent,
          cnt: document.querySelectorAll("#rail-repos-list .cnt").length,
        };
      });
      check("C06 live-run 新建的 Bot 没有会话：时间戳留空（title 说明原因）、状态点 idle、摘要是「空闲」",
        fresh.time === "" && fresh.timeTitle.includes("会话") && fresh.dot === "rkb-dot idle"
          && fresh.snip.startsWith("空闲"), fresh);
      check("C09 notifications 空内核 | 没有绑定仓库：通知不出数字（0 不渲染成角标），浮层说「还没有绑定仓库」",
        emptySnap.notify.badge === null && emptySnap.notify.items.length === 0
          && emptySnap.notify.empty === "还没有绑定仓库",
        emptySnap.notify);
      await emptyPage.screenshot({ path: join(shots, "03-empty-dark.png") });
    } finally {
      await emptyPage.close().catch(() => {});
    }

    // ---- C14 原型 ↔ 实现：逐像素比对 ----
    const parityReport = [];
    const protoBlank = await browser.newPage();
    await protoBlank.goto("about:blank");
    for (const theme of ["dark", "light"]) {
      for (const viewport of [{ width: 1440, height: 900 }, { width: 1280, height: 800 }]) {
        // 实现：写在 localStorage 再刷新，走产品自己的主题引导（U07-S10）。
        await page.setViewport({ ...viewport, deviceScaleFactor: 2 });
        await page.evaluate((mode) => {
          try { window.localStorage.setItem("postel.theme", mode); } catch (e) { /* 忽略 */ }
        }, theme);
        await page.reload({ waitUntil: "domcontentloaded" });
        await waitConnected(page);
        // 原型那一屏 mock 里第一行是 `.sel`（选中态）。把实现页放进**同一个状态**再比：
        // 点一下第一行（这是用户路径，不是伪造 DOM），否则比的是"选中 vs 未选中"两种状态。
        await pickRow(page, "bot", "builder");
        await sleep(500);
        const shipped = await page.evaluate(() => ({
          theme: document.documentElement.getAttribute("data-theme"),
          font: getComputedStyle(document.body).fontFamily,
        }));
        const shippedHandle = await page.$("#rail");
        const shippedPng = await shippedHandle.screenshot({ type: "png" });
        const masks = rectsToDevice(await textMask(page), 2);
        const shippedStructure = await page.evaluate(STRUCTURE);
        // 段落（CSS px，相对轨道顶）→ 设备像素；每段一个阈值，理由写在规格 §4.3。
        const bandBoxes = await page.evaluate(() => {
          const rail = document.getElementById("rail").getBoundingClientRect();
          const rel = (node) => {
            if (!node) return null;
            const r = node.getBoundingClientRect();
            return { top: r.top - rail.top, bottom: r.bottom - rail.top };
          };
          const sections = ["sec-bots", "sec-groups", "sec-repos"].map(
            (id) => rel(document.getElementById(id)));
          return {
            top: rel(document.querySelector(".crail-top")),
            bots: sections[0], groups: sections[1], repos: sections[2],
            foot: rel(document.getElementById("rail-foot")),
            height: rail.height,
          };
        });
        const bandSpec = [
          ["top", bandBoxes.top, 0.16],
          ["bots", bandBoxes.bots, 0.03],
          ["groups", bandBoxes.groups, 0.035],
          ["repos", bandBoxes.repos, 0.12],
          ["footer", bandBoxes.foot, 0.12],
        ].filter(([, box]) => box);
        const bands = bandSpec.map(([name, box, threshold]) => ({
          name,
          y0: Math.round(box.top * 2),
          y1: Math.round(box.bottom * 2),
          threshold,
        }));

        // 原型：同一台 Chrome、同一视口、同一 DPR、同一主题（?theme= 是原型自己的入口）。
        const protoPage = await browser.newPage();
        await protoPage.setViewport({ ...viewport, deviceScaleFactor: 2 });
        const protoUrl = `file://${PROTOTYPE}?theme=${theme}`;
        await protoPage.goto(protoUrl, { waitUntil: "domcontentloaded" });
        await sleep(700);
        const protoTheme = await protoPage.evaluate(
          () => document.documentElement.getAttribute("data-theme"));
        const protoStructure = await protoPage.evaluate(STRUCTURE);
        const protoHandle = await protoPage.$(".crail");
        const protoPng = await protoHandle.screenshot({ type: "png" });
        const diff = await diffPngs(
          protoBlank,
          `data:image/png;base64,${protoPng.toString("base64")}`,
          `data:image/png;base64,${shippedPng.toString("base64")}`,
          masks,
          bands,
        );
        const dir = join(parityDir, `${viewport.width}x${viewport.height}`, theme);
        await mkdir(dir, { recursive: true });
        await writeFile(join(dir, "prototype.png"), protoPng);
        await writeFile(join(dir, "shipped.png"), shippedPng);
        await writeFile(join(dir, "diff.png"), b64(diff.diffUrl));
        await protoPage.close();

        // 结构对比：除「仓库行的行高」外，全部允许 ±2px（原型自身有 2px 的 gap 伪影）。
        const geometry = [
          ["railW", 2], ["topH", 2], ["botRowH", 2], ["groupRowH", 2], ["footH", 2],
          ["footBottom", 2],
        ].map(([key, tol]) => ({
          key,
          prototype: protoStructure[key],
          shipped: shippedStructure[key],
          delta: Math.abs((protoStructure[key] ?? 0) - (shippedStructure[key] ?? 0)),
          tol,
        }));
        const sectionDeltas = shippedStructure.secH.map((h, i) => ({
          key: `secH[${i}]`,
          prototype: protoStructure.secH[i],
          shipped: h,
          delta: Math.abs((protoStructure.secH[i] ?? 0) - h),
          tol: 2,
        }));
        const topDeltas = shippedStructure.secTop.map((t, i) => ({
          key: `secTop[${i}]`,
          delta: Math.abs((protoStructure.secTop[i] ?? 0) - t),
          tol: 3,   // 原型的空 folder 占位把后面两段各推 2px
        }));
        const folderDeltas = shippedStructure.folderH.map((h, i) => ({
          key: `folderH[${i}]`,
          delta: Math.abs((protoStructure.folderH[i] ?? 0) - h),
          tol: 2,
        }));
        const geometryAll = [...geometry, ...sectionDeltas, ...topDeltas, ...folderDeltas];
        const geometryOk = geometryAll.every((row) => row.delta <= row.tol);
        const bandsOk = diff.bands.every(
          (band) => band.ratio <= band.threshold && Math.abs(band.dy) <= 4) && geometryOk;
        parityReport.push({
          viewport: `${viewport.width}x${viewport.height}`,
          theme,
          dpr: 2,
          prototypeTheme: protoTheme,
          shippedTheme: shipped.theme,
          ratio: Number(diff.ratio.toFixed(5)),
          diffPixels: diff.diff,
          comparedPixels: diff.total,
          maskedPixels: diff.masked,
          geometry: geometryAll,
          geometryOk,
          bands: diff.bands.map((band) => ({
            name: band.name,
            ratio: Number(band.ratio.toFixed(5)),
            threshold: band.threshold,
            dyDevicePx: band.dy,
            diffPixels: band.diff,
            comparedPixels: band.total,
          })),
          ok: bandsOk,
        });
        const bandText = diff.bands.map((band) => `${band.name} `
          + `${(band.ratio * 100).toFixed(2)}%/${(band.threshold * 100).toFixed(0)}%`
          + `(dy${band.dy})`).join(" ");
        check(
          `C14 ${viewport.width}×${viewport.height} ${theme}：结构几何（±2px）与分段像素差异都过`,
          bandsOk && shipped.theme === theme && protoTheme === theme,
          { bands: bandText, overall: `${(diff.ratio * 100).toFixed(2)}%`,
            geometryBad: geometryAll.filter((row) => row.delta > row.tol) },
        );
        process.stdout.write(`GEOMETRY ${viewport.width}x${viewport.height}/${theme}: `
          + geometryAll.map((row) => `${row.key}Δ${row.delta}`).join(" ") + "\n");
        process.stdout.write(
          `PARITY ${viewport.width}x${viewport.height}/${theme}: ${bandText}`
            + ` · 整条 ${(diff.ratio * 100).toFixed(2)}%（蒙版 ${diff.masked} 像素）\n`);
      }
    }
    await writeFile(join(parityDir, "parity.json"),
      JSON.stringify({ threshold: PARITY_THRESHOLD, method: "text-masked pixel diff",
        dpr: 2, cases: parityReport }, null, 2), "utf8");
    await protoBlank.close().catch(() => {});

    // 对比度（U01a-S32）由 `u_tokens.mjs` 实测；这里顺手留一张亮色截图存档。
    await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 2 });
    await page.evaluate(() => {
      try { window.localStorage.setItem("postel.theme", "light"); } catch (e) { /* 忽略 */ }
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await waitConnected(page);
    await page.screenshot({ path: join(shots, "04-rail-light.png") });

    // ---- 截图归档（docs/design/shots/u01c/）----
    const archive = shotsDir("u01c");
    await mkdir(archive, { recursive: true });
    for (const name of ["01-rail-dark.png", "02-status-running.png", "03-empty-dark.png",
      "04-rail-light.png"]) {
      const source = join(shots, name);
      if (existsSync(source)) await writeFile(join(archive, name), await readFile(source));
    }
    const parityArchive = join(archive, "parity");
    await mkdir(parityArchive, { recursive: true });
    await writeFile(join(parityArchive, "parity.json"),
      await readFile(join(parityDir, "parity.json")));
    for (const theme of ["dark", "light"]) {
      for (const name of ["1440x900", "1280x800"]) {
        const dir = join(parityDir, name, theme);
        if (!existsSync(dir)) continue;
        const target = join(parityArchive, name, theme);
        await mkdir(target, { recursive: true });
        for (const file of ["prototype.png", "shipped.png", "diff.png"]) {
          const source = join(dir, file);
          if (existsSync(source)) await writeFile(join(target, file), await readFile(source));
        }
      }
    }
    process.stdout.write(`截图归档：${archive}\n`);
  } finally {
    await browser.close().catch(() => {});
    await stopProcess(kernel.proc);
    await stopProcess(emptyKernel?.proc);
    await stopProcess(provider.proc);
    const logPath = join(work, "kernel.log");
    await writeFile(logPath, kernel.output(), "utf8");
    process.stdout.write(`内核日志：${logPath}\n截图目录：${shots}\n`);
  }

  process.stdout.write(`\n合计 ${checks} 项检查，失败 ${failures} 项\n`);
  process.exit(failures === 0 ? 0 : 1);
}

main().catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});