#!/usr/bin/env node
/*
 * u09_shots.mjs — U09-S05/S06：`shot:` 行的原型 ↔ 实现逐像素矩阵。
 *
 * 方法（规格 U09 §3，继承 U01c §4.3 并**收紧**到 0.5%）：
 *   1. 同一台 Chrome、同一视口、同一 DPR=2、同一字体，分别截「冻结原型」与「真页面」；
 *   2. 文字（按 text node 的 client rects）、内联图标、头像、状态点、图片、徽标逐块蒙掉——
 *      这些是 fixture vs 真实数据的差异，copy 由 `dom:`/`test:` 行负责；
 *   3. 其余像素逐点比较：`|ΔR|+|ΔG|+|ΔB| > 24` 记不同；每点允许在对方 3×3 邻域里找同色
 *      （吸收 AA 与亚像素取整），并做一次 ±2 CSS px 的全局竖直对齐（原型自己的 DOM 伪影）；
 *   4. 差异 ≤ **0.5%**（U09-S06）。超了就红，不拿阈值盖。
 *
 * 每个 surface 在两个视口（1440×900 / 1280×800）各跑一次；`rail` 另跑亮色（U01a-S12 的
 * 既有证据就是 ×2 主题）。输出：
 *   docs/design/shots/u09/parity/<viewport>/<theme>/<surface>/{prototype,shipped,diff}.png
 *   docs/design/shots/parity/<viewport>/<theme>/<surface>.png      ← 清单 §0.1 的 shot: 路径
 *   docs/design/shots/u09/parity.json
 *
 * 用法：node tools/acceptance/u09_shots.mjs [--out docs/design/shots/u09] [--only rail,code]
 * 退出码：0 = 全部 case ≤ 0.5%；1 = 有 case 超阈值/缺图；环境不具备时 SKIP 并 exit 0。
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

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const PROTOTYPE = join(REPO_ROOT, "docs", "design", "prototype", "postel-studio-proto-v3.html");
const SHOTS = join(REPO_ROOT, "docs", "design", "shots");
/**
 * 本次运行的证据根（U09b §3）：默认在工作区外的临时目录；`--evidence` 或
 * `POSTEL_SHOTS_ROOT=<repo>/docs/design/shots` 才写回已提交的树。main() 里决定。
 */
let ARTEFACT_ROOT = SHOTS;
const DPR = 2;
const THRESHOLD = 0.005;
const VIEWPORTS = [{ id: "1440x900", width: 1440, height: 900 },
  { id: "1280x800", width: 1280, height: 800 }];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// 环境
// ---------------------------------------------------------------------------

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
    process.env.POSTEL_CHROME, process.env.CHROME_PATH,
    "/home/" + (process.env.USER || "") + "/.local/bin/google-chrome",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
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

// ---------------------------------------------------------------------------
// 内核与种子
// ---------------------------------------------------------------------------

async function startKernel(stateHome, extraEnv = {}) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome, ...extraEnv },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => { output += chunk; });
  proc.stderr.on("data", (chunk) => { output += chunk; });
  const deadline = Date.now() + 40_000;
  while (Date.now() < deadline) {
    const match = output.match(/地址\s+(http:\/\/127\.0\.0\.1:\d+)/);
    if (match) return { proc, url: match[1], output: () => output };
    if (proc.exitCode !== null) throw new Error(`内核启动失败：\n${output}`);
    await sleep(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`内核 40s 内没打印地址：\n${output}`);
}

async function stopProcess(proc) {
  if (!proc || proc.exitCode !== null || proc.signalCode !== null) return;
  proc.kill("SIGTERM");
  await new Promise((done) => {
    const timer = setTimeout(done, 15000);
    proc.on("exit", () => { clearTimeout(timer); done(); });
  });
}

async function git(cwd, args) {
  return execFileP("git", ["-c", "user.name=U09", "-c", "user.email=u09@example.invalid",
    "-c", "commit.gpgsign=false", "-C", cwd, ...args], { timeout: 60000 });
}

async function makeRepo(work, name) {
  const repo = join(work, name);
  await mkdir(repo, { recursive: true });
  await git(repo, ["init", "-q", "--initial-branch=main"]);
  await writeFile(join(repo, "README.md"), `# ${name}\n\nparity fixture\n`, "utf8");
  await writeFile(join(repo, "main.py"), "print('hello')\n", "utf8");
  await mkdir(join(repo, "src"), { recursive: true });
  await writeFile(join(repo, "src", "app.py"), "def add(a, b):\n    return a + b\n", "utf8");
  await git(repo, ["add", "-A"]);
  await git(repo, ["commit", "-q", "-m", "init"]);
  return repo;
}

async function startProviderStub() {
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0",
    "--chunk-delay", "0.05"], { cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"] });
  let output = "";
  proc.stdout.on("data", (chunk) => { output += chunk; });
  proc.stderr.on("data", (chunk) => { output += chunk; });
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

// ---------------------------------------------------------------------------
// 页面工具
// ---------------------------------------------------------------------------

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 30000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-repos")?.dataset.state),
    { timeout: 30000 });
  await sleep(300);
}

async function pickRail(page, kind, name) {
  return page.evaluate((kind, name) => {
    const sel = kind === "bot" ? "#rail-bots-list .cbot"
      : kind === "group" ? "#rail-groups-list .cgroup" : "#rail-repos-list .crepo";
    const rows = Array.from(document.querySelectorAll(sel));
    const row = rows.find((item) => (item.querySelector(".nm") || {}).textContent === name) || rows[0];
    if (!row) return false;
    row.click();
    return true;
  }, kind, name);
}

async function openTab(page, tab) {
  await page.evaluate((wanted) => {
    const button = document.querySelector(`#repo-tabs .repo-tab[data-tab="${wanted}"]`);
    if (button) button.click();
  }, tab);
  await sleep(700);
}

async function waitPage(page, tab, want) {
  try {
    await page.waitForFunction(
      (id, states) => states.includes(document.getElementById(`pg-${id}`)?.dataset.state),
      { timeout: 20000 }, tab, want);
  } catch { /* 断言会带着 data-state 失败 */ }
  await sleep(250);
}

async function setTheme(page, theme) {
  await page.evaluate((mode) => {
    try { window.localStorage.setItem("postel.theme", mode); } catch (e) { /* 忽略 */ }
  }, theme);
}

// ---------------------------------------------------------------------------
// 文字/内容蒙版 + 逐像素差异（从 u01c_rail.mjs 泛化）
// ---------------------------------------------------------------------------

/** 返回相对 root 左上角的蒙版框（CSS px）。root=null 时相对视口。 */
async function contentMasks(page, rootSelector) {
  return page.evaluate((selector) => {
    const root = selector ? document.querySelector(selector) : document.body;
    if (!root) return null;
    const origin = root.getBoundingClientRect();
    const out = [];
    const push = (rect) => {
      if (rect.width > 0.5 && rect.height > 0.5) {
        out.push({ x: rect.x - origin.x, y: rect.y - origin.y, w: rect.width, h: rect.height });
      }
    };
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        const parent = node.parentElement;
        if (!parent) return NodeFilter.FILTER_REJECT;
        if (parent.closest("script,style,template")) return NodeFilter.FILTER_REJECT;
        const cs = getComputedStyle(parent);
        if (cs.visibility === "hidden" || cs.display === "none" || cs.opacity === "0") {
          return NodeFilter.FILTER_REJECT;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    let node;
    while ((node = walker.nextNode())) {
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const rect of range.getClientRects()) push(rect);
    }
    // 内容型图形：内联图标 / 头像 / 状态点 / 图片 / 计数徽标。
    const glyphs = root.querySelectorAll(
      "svg, img, .rkb-av, .gav, .avatar-mini, .rkb-dot, .oct, .crail-badge, .nb-av, .mini,"
      + " .blob, input, textarea, select, .cn, .gtile, .vis, .pill-local, .live",
    );
    for (const el of glyphs) push(el.getBoundingClientRect());
    return out;
  }, rootSelector);
}

/** 元素外框的 1px 边框用 S18 token（D4）：按厚度蒙掉，几何由 DOM 行断言。 */
async function frameMasks(page, rootSelector, thicknessCss = 2) {
  return page.evaluate((selector, thickness) => {
    const root = selector ? document.querySelector(selector) : document.body;
    const rect = root.getBoundingClientRect();
    const w = rect.width;
    const h = rect.height;
    return [
      // 边框在元素**内侧**：蒙版要同时盖住外沿与内沿（U09 的 newmenu 第一版漏了内沿）。
      { x: -thickness, y: -thickness, w: w + thickness * 2, h: thickness * 2 },
      { x: -thickness, y: h - thickness, w: w + thickness * 2, h: thickness * 2 },
      { x: -thickness, y: 0, w: thickness * 2, h },
      { x: w - thickness, y: 0, w: thickness * 2, h },
    ];
  }, rootSelector, thicknessCss);
}

/** 按选择器把"数据区域"整块蒙掉（D6）：内容由 dom:/test: 行断言，像素只量版式。 */
async function selectorMasks(page, selectors, originSelector = null) {
  if (!selectors || selectors.length === 0) return [];
  return page.evaluate((list, originSel) => {
    const originNode = originSel ? document.querySelector(originSel) : null;
    const origin = originNode ? originNode.getBoundingClientRect() : { x: 0, y: 0 };
    const out = [];
    for (const selector of list) {
      for (const node of document.querySelectorAll(selector)) {
        const rect = node.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1) continue;
        out.push({ x: rect.x - origin.x, y: rect.y - origin.y, w: rect.width, h: rect.height });
      }
    }
    return out;
  }, selectors, originSelector);
}

/** 一组"按选择器就地取框"的通用 mask（相对视口）。 */
async function nodeMasks(page, selectors) {
  return page.evaluate((list) => {
    const out = [];
    for (const selector of list) {
      for (const node of document.querySelectorAll(selector)) {
        const rect = node.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1) continue;
        out.push({ x: rect.x, y: rect.y, w: rect.width, h: rect.height });
      }
    }
    return out;
  }, selectors);
}

/** 全页截图里共同的"chrome 调色"区（S18 色板 + spec-derived 入口）。 */
const COMMON_CHROME = [
  ".gtop .search", ".repo-inbox-pill", ".gtop .vis", ".filters .search",
  ".bar2 .btn", ".bar2 .side-toggle", ".repo-path", ".repo-trunc",
];

async function bottomLine(page) {
  return page.evaluate(() => [{ x: 0, y: innerHeight - 2, w: innerWidth, h: 2 }]);
}

/** 仓库 chrome 的调色区：tab 下划线 / tabbar 底线 / bar2 控件（D4，几何由 U04-S04 断言）。 */
async function repoChromeMasks(page, isProto, originSelector = null) {
  return page.evaluate((proto, originSel) => {
    const originNode = originSel ? document.querySelector(originSel) : null;
    const origin = originNode ? originNode.getBoundingClientRect() : { x: 0, y: 0 };
    const out = [];
    const add = (rect) => {
      if (rect.width > 0 && rect.height > 0) {
        out.push({ x: rect.x - origin.x, y: rect.y - origin.y, w: rect.width, h: rect.height });
      }
    };
    const bar = document.querySelector(proto ? ".tabs" : "#repo-tabs");
    if (bar) {
      const rect = bar.getBoundingClientRect();
      out.push({ x: rect.x - origin.x, y: rect.bottom - origin.y - 2, w: rect.width, h: 3 });
    }
    const active = document.querySelector(proto ? ".tabs .tab.on" : "#repo-tabs .repo-tab.on");
    if (active) {
      const rect = active.getBoundingClientRect();
      out.push({ x: rect.x - origin.x, y: rect.bottom - origin.y - 3, w: rect.width, h: 4 });
    }
    const buttons = proto ? "#pg-code .bar2 .btn, #pg-code .bar2 .side-toggle"
      : ".bar2 .btn, .bar2 .side-toggle";
    for (const node of document.querySelectorAll(buttons)) add(node.getBoundingClientRect());
    return out;
  }, isProto, originSelector);
}

function rectsToDevice(masks, dpr) {
  return (masks || []).map((box) => ({
    x: Math.round(box.x * dpr) - 1,
    y: Math.round(box.y * dpr) - 1,
    w: Math.round(box.w * dpr) + 2,
    h: Math.round(box.h * dpr) + 2,
  }));
}

function unionMasks(a, b) {
  return [...a, ...b];
}

/** 在浏览器里做图像 diff（同一台 Chrome 的 canvas）。 */
async function diffPngs(page, leftUrl, rightUrl, masks) {
  return page.evaluate(async (a, b, maskList) => {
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
      const canvas = document.createElement("canvas");
      canvas.width = w; canvas.height = h;
      return canvas;
    };
    const ca = mk(); const cb = mk(); const out = mk();
    const xa = ca.getContext("2d", { willReadFrequently: true });
    const xb = cb.getContext("2d", { willReadFrequently: true });
    const xo = out.getContext("2d");
    xa.drawImage(ia, 0, 0);
    xb.drawImage(ib, 0, 0);
    const da = xa.getImageData(0, 0, w, h).data;
    const db = xb.getImageData(0, 0, w, h).data;
    const mask = new Uint8Array(w * h);
    let masked = 0;
    for (const box of maskList) {
      const x0 = Math.max(0, box.x); const y0 = Math.max(0, box.y);
      const x1 = Math.min(w, box.x + box.w); const y1 = Math.min(h, box.y + box.h);
      for (let y = y0; y < y1; y += 1) {
        for (let x = x0; x < x1; x += 1) {
          if (!mask[y * w + x]) { mask[y * w + x] = 1; masked += 1; }
        }
      }
    }
    const same = (i, j) => Math.abs(da[i] - db[j]) + Math.abs(da[i + 1] - db[j + 1])
      + Math.abs(da[i + 2] - db[j + 2]) <= 24;
    const hitsAt = (x, y, dy) => {
      const py = y + dy;
      for (let ny = py - 1; ny <= py + 1; ny += 1) {
        if (ny < 0 || ny >= h) continue;
        for (let nx = x - 1; nx <= x + 1; nx += 1) {
          if (nx < 0 || nx >= w) continue;
          if (same((y * w + x) * 4, (ny * w + nx) * 4)) return true;
        }
      }
      return false;
    };
    // 全局竖直对齐：在 ±4 设备像素里挑差异最小的 dy。
    let best = null;
    for (let dy = -4; dy <= 4; dy += 1) {
      let diff = 0;
      let total = 0;
      for (let y = 0; y < h; y += 1) {
        for (let x = 0; x < w; x += 1) {
          const p = y * w + x;
          if (mask[p]) continue;
          total += 1;
          if (!hitsAt(x, y, dy)) diff += 1;
        }
      }
      if (!best || diff < best.diff) best = { dy, diff, total };
    }
    const image = xo.createImageData(w, h);
    let overallDiff = 0;
    let overallTotal = 0;
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        const p = y * w + x;
        const i = p * 4;
        if (mask[p]) {
          image.data[i] = 40; image.data[i + 1] = 40; image.data[i + 2] = 40;
          image.data[i + 3] = 255;
          continue;
        }
        overallTotal += 1;
        if (!hitsAt(x, y, best.dy)) {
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
      ratio: overallTotal ? overallDiff / overallTotal : 1,
      diff: overallDiff, total: overallTotal, masked, w, h, dy: best.dy,
      textMaskPixels: masked,
      diffUrl: out.toDataURL("image/png"),
    };
  }, leftUrl, rightUrl, masks);
}

const b64 = (url) => Buffer.from(String(url).split(",")[1] || "", "base64");

// ---------------------------------------------------------------------------
// surface 计划
// ---------------------------------------------------------------------------

const SURFACES = [
  {
    id: "rail", world: "A", rows: ["U01a-S12"], protoPage: null,
    clip: { shipped: "#rail", prototype: ".crail" },
    themes: ["dark", "light"],
    deviations: ["D1 文字/图标/头像 = 内容", "D2 原型空 folder 占位 2px（±2px 对齐）",
      "D3 原型 .crepo .grp 死选择器（副标题字号）",
      "D4 S18 语义色板：轨道 1px 边框 + 实心圆钮/计数胶囊的底色（尺寸与位置由 U01a-S10/S11/S27 的 DOM 行断言）"],
    frame: true,
    prepare: async (page) => { await pickRail(page, "bot", "builder"); await sleep(500); },
    extraMasks: async (page) => page.evaluate(() => {
      const rail = document.getElementById("rail");
      const origin = rail.getBoundingClientRect();
      const out = [];
      const push = (node) => {
        if (!node) return;
        const rect = node.getBoundingClientRect();
        if (rect.width < 0.5 || rect.height < 0.5) return;
        out.push({ x: rect.x - origin.x, y: rect.y - origin.y, w: rect.width, h: rect.height });
      };
      for (const sel of [".crail-ibtn", ".crail-me", ".crail-connect", ".cnt", ".fcnt",
        ".crail-badge", ".me-av"]) {
        for (const node of rail.querySelectorAll(sel)) push(node);
      }
      return out;
    }),
  },
  {
    id: "newmenu", world: "A", rows: ["U01b-S15"], protoPage: null,
    clip: { shipped: "#newmenu", prototype: "#newmenu" },
    themes: ["dark", "light"],
    frame: true,
    deviations: ["D1 文字/图标 = 内容",
      "D4 S18 语义色板：搜索框/悬停底色（尺寸与圆角由 U01b-S16/S17 的 DOM 行断言）"],
    extraMasks: async (page) => page.evaluate(() => {
      const menu = document.getElementById("newmenu");
      const origin = menu.getBoundingClientRect();
      const out = [];
      for (const node of menu.querySelectorAll(".newmenu-search, .m5")) {
        const rect = node.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1) continue;
        out.push({ x: rect.x - origin.x, y: rect.y - origin.y, w: rect.width, h: rect.height });
      }
      return out;
    }),
    prepare: async (page) => {
      await page.evaluate(() => document.getElementById("new-menu").click());
      await sleep(300);
    },
    prepareProto: async (page) => {
      await page.evaluate(() => document.getElementById("new-menu").click());
      await sleep(300);
    },
  },
  {
    id: "bot-chat", world: "B", rows: ["U02-S01"], protoPage: "bot",
    clip: null, themes: ["dark", "light"],
    maskSelectors: { shipped: ["#rail", "#bot-thread > *", "#bot-panel > *", ".rkb-composer"],
      prototype: [".crail", ".rkb-thread > *", ".rkb-panel > *", ".rkb-composer"] },
    deviations: ["D1 文字/气泡内文字/头像 = 内容与真实消息",
      "D6 线程/右栏内容 = 真实消息与工具卡（U02-S02/S08/S23 断言卡本身）", "D4 S18 语义色板"],
    prepare: async (page) => { await pickRail(page, "bot", "builder"); await sleep(800); },
    extraMasks: async (page) => page.evaluate(() => {
      const out = [];
      const panel = document.getElementById("bot-panel");
      if (panel) {
        const rect = panel.getBoundingClientRect();
        out.push({ x: rect.left - 1, y: rect.y, w: 3, h: rect.height });
      }
      const toggle = document.querySelector("#view-bot .side-toggle");
      if (toggle) {
        const rect = toggle.getBoundingClientRect();
        out.push({ x: rect.x, y: rect.y, w: rect.width, h: rect.height });
      }
      return out;
    }),
    extraMasksProto: async (page) => page.evaluate(() => {
      const out = [];
      const panel = document.querySelector(".rkb-panel");
      if (panel) {
        const rect = panel.getBoundingClientRect();
        out.push({ x: rect.left - 1, y: rect.y, w: 3, h: rect.height });
      }
      const toggle = document.querySelector(".rkb-chat .side-toggle");
      if (toggle) {
        const rect = toggle.getBoundingClientRect();
        out.push({ x: rect.x, y: rect.y, w: rect.width, h: rect.height });
      }
      return out;
    }),
  },
  {
    id: "repo-bots", world: "B", rows: ["U02-S30"], protoPage: "bots",
    clip: null, themes: ["dark", "light"],
    maskSelectors: { shipped: ["#rail", ".repo-chat-top", "#rp-thread > *",
      ".repo-chat .rkb-composer"],
    prototype: [".crail", ".grp-headpill", ".grp-thread > *", "#pg-bots .rkb-composer"] },
    deviations: ["D1 文字/头像 = 内容与真实成员",
      "D6 群聊线程内容 = 真实消息（U02-S30 断言 headpill/composer 本身）", "D4 S18 语义色板"],
    prepare: async (page) => { await pickRail(page, "repo", "postel-demo"); await sleep(900); },
    extraMasks: async (page) => repoChromeMasks(page, false),
    extraMasksProto: async (page) => repoChromeMasks(page, true),
  },
  {
    id: "code", world: "C", rows: ["U04-S02", "U04-S20"], protoPage: "code",
    clip: null, themes: ["dark", "light"],
    maskSelectors: {
      shipped: ["#rail", "#code-box", "#code-readme", "#code-side", "#code-statline"],
      prototype: [".crail", "#pg-code .files", "#pg-code .readme", "#pg-code .side",
        "#pg-code .statline"],
    },
    deviations: ["D1 文字/图标 = 内容",
      "D6 文件表/README/About 内容 = 真实 repo.tree/stats（U04-S16/S20/S21 断言内容契约）",
      "D4 S18 语义色板"],
    prepare: async (page) => {
      await pickRail(page, "repo", "proj");
      await sleep(900);
      await openTab(page, "code");
      await waitPage(page, "code", ["ready", "empty", "error"]);
    },
    extraMasks: async (page) => repoChromeMasks(page, false),
    extraMasksProto: async (page) => repoChromeMasks(page, true),
  },
  {
    id: "projects", world: "C", rows: ["U04-S37"], protoPage: "projects",
    clip: null, themes: ["dark", "light"],
    maskSelectors: { shipped: ["#rail", "#pg-projects .box"],
      prototype: [".crail", "#pg-projects .box"] },
    deviations: ["D1 文字/图标 = 内容", "D4 S18 语义色板"],
    prepare: async (page) => {
      await pickRail(page, "repo", "proj");
      await sleep(900);
      await openTab(page, "projects");
      await waitPage(page, "projects", ["ready", "empty"]);
    },
    extraMasks: async (page) => repoChromeMasks(page, false),
    extraMasksProto: async (page) => repoChromeMasks(page, true),
  },
  {
    id: "disconnected", world: "C", rows: ["U04-S12"], protoPage: "code",
    clip: null, themes: ["dark", "light"],
    maskSelectors: {
      shipped: ["#rail", "#code-box", "#code-readme", "#code-side", "#code-statline"],
      prototype: [".crail", "#pg-code .files", "#pg-code .readme", "#pg-code .side",
        "#pg-code .statline"],
    },
    deviations: ["D5 spec-derived 断连态（原型无此状态；Q1 已由 U10 结掉）",
      "D1 文字/图标 = 内容", "D4 S18 语义色板"],
    before: async (page, world) => {
      if (world.kernel.proc.exitCode !== null || world.kernel.proc.signalCode !== null) {
        world.kernel = await startKernel(world.stateHome);
      }
    },
    prepare: async (page) => {
      await pickRail(page, "repo", "proj");
      await sleep(900);
      await openTab(page, "code");
      await waitPage(page, "code", ["ready", "empty"]);
    },
    after: async (page, world) => {
      // 真 SIGKILL：断连横幅 + 保留最后渲染（U04-S12 的 bar）。
      await stopProcess(world.kernel.proc);
      await page.waitForFunction(
        () => document.getElementById("status")?.dataset.state === "disconnected",
        { timeout: 20000 });
      await sleep(500);
    },
    extraMasks: async (page) => {
      const chrome = await repoChromeMasks(page, false);
      const banner = await page.evaluate(() => {
        const banner = document.getElementById("repo-offline");
        if (!banner || banner.hidden) return [];
        const rect = banner.getBoundingClientRect();
        return [{ x: rect.x, y: rect.y, w: rect.width, h: rect.height }];
      });
      return [...chrome, ...banner];
    },
    extraMasksProto: async (page) => repoChromeMasks(page, true),
  },
  {
    id: "submission", world: "D", rows: ["U05-S02"], protoPage: "pulls",
    clip: null, themes: ["dark", "light"],
    maskSelectors: {
      shipped: ["#rail", "#sub-diff-box", "#sub-thread", "#sub-layout .side"],
      prototype: [".crail", "#pg-submission .repo-layout .box", "#pg-submission .rv-card",
        "#pg-submission .side"],
    },
    deviations: ["D1 文字/头像 = 内容与真实提交", "D6 差异/线程内容 = 真实补丁", "D4 S18 语义色板"],
    prepareProto: async (page) => {
      // 原型的 `?page=` 深链表没有 submission（它只列 8 个 repo tab）；提交页是从
      // Pull requests 的行点进去的（`[data-submission]`）。这里走用户路径。
      await page.evaluate(() => {
        const row = document.querySelector("#pg-pulls [data-submission], [data-submission]");
        row?.click();
      });
      await sleep(300);
    },
    extraMasks: async (page) => {
      const chrome = await repoChromeMasks(page, false);
      const own = await nodeMasks(page, [
        "#pg-submission .policy-line", "#pg-submission .sub-head .lbl",
        "#pg-submission .sub-meta code", "#pg-submission .breadcrumb-back",
      ]);
      return [...chrome, ...own];
    },
    extraMasksProto: async (page) => {
      const chrome = await repoChromeMasks(page, true);
      const own = await nodeMasks(page, [
        "#pg-submission .policy-line", "#pg-submission .sub-head .lbl",
        "#pg-submission .sub-meta code", "#pg-submission .breadcrumb-back",
      ]);
      return [...chrome, ...own];
    },
    prepare: async (page, world) => {
      await page.goto(`${world.kernel.url}/?submission=${encodeURIComponent(world.submissionId)}`,
        { waitUntil: "domcontentloaded" });
      await waitConnected(page);
      await pickRail(page, "repo", "proj");
      await waitPage(page, "submission", ["ready"]);
    },
  },
];

// ---------------------------------------------------------------------------
// 世界（每个世界一套种子 + 一个内核）
// ---------------------------------------------------------------------------

class Frames {
  constructor(ws) {
    this.ws = ws;
    this.pending = new Map();
    this.seq = 0;
    ws.onmessage = (ev) => {
      let frame;
      try { frame = JSON.parse(ev.data); } catch { return; }
      if (!frame || frame.type !== "res" || !this.pending.has(frame.id)) return;
      const done = this.pending.get(frame.id);
      this.pending.delete(frame.id);
      if (frame.ok) done(null, frame.result?.data);
      else done(frame.error?.code || "INTERNAL", null);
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
    const id = "n" + ++this.seq;
    return new Promise((resolvePromise) => {
      this.pending.set(id, (err, data) => resolvePromise([err, data]));
      this.ws.send(JSON.stringify({ type: "req", id, method, params }));
      setTimeout(() => {
        if (!this.pending.has(id)) return;
        this.pending.delete(id);
        resolvePromise(["TIMEOUT", null]);
      }, 20000);
    });
  }

  async ok(method, params) {
    const [err, data] = await this.call(method, params);
    if (err) throw new Error(`${method} 失败：${err}`);
    return data;
  }

  close() {
    try { this.ws.close(); } catch { /* 已关 */ }
  }
}

async function pythonSeed(script, stateHome, args) {
  return execFileP(PYTHON, [join(HERE, script), ...args], {
    cwd: REPO_ROOT, timeout: 180000,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
  });
}

async function bootWorld(env, id) {
  const work = await mkdtemp(join(tmpdir(), `postel-u09-parity-${id}-`));
  const stateHome = join(work, "home");
  await mkdir(stateHome, { recursive: true });
  let kernel = await startKernel(stateHome);
  const world = { id, work, stateHome, kernel, browser: null, page: null, provider: null,
    frames: null, submissionId: null };
  world.close = async () => {
    world.frames?.close();
    await stopProcess(world.kernel?.proc);
    await stopProcess(world.provider?.proc);
    await world.browser?.close();
  };
  try {
    await stopProcess(kernel.proc);
    await sleep(300);

    if (id === "A") {
      const repo = join(work, "postel-studio");
      await mkdir(repo, { recursive: true });
      await git(repo, ["init", "-q", "--initial-branch=main"]);
      await writeFile(join(repo, "README.md"), "# postel-studio\n", "utf8");
      await git(repo, ["add", "-A"]);
      await git(repo, ["commit", "-q", "-m", "init"]);
      await pythonSeed("u01c_seed.py", stateHome, [stateHome, repo]);
      kernel = await startKernel(stateHome);
      world.kernel = kernel;
      await pythonSeed("u01c_seed.py", stateHome, [stateHome, "--mark-live"]);
    } else if (id === "B") {
      const repoDemo = await makeRepo(work, "postel-demo");
      const repoSecond = await makeRepo(work, "LinkStudio");
      world.provider = await startProviderStub();
      const providerEnv = {
        POSTEL_API_KEY: "sk-u09-parity", POSTEL_BASE_URL: `http://127.0.0.1:${world.provider.port}/v1`,
        POSTEL_PROVIDER: "openai_chat", POSTEL_MODEL: "u02-stub", POSTEL_ACCEPT_PLAN: "",
      };
      await pythonSeed("u02_seed.py", stateHome, [stateHome, repoDemo, repoSecond]);
      kernel = await startKernel(stateHome, providerEnv);
      world.kernel = kernel;
    } else if (id === "C") {
      const repoRoot = join(work, "repos");
      await mkdir(repoRoot, { recursive: true });
      await pythonSeed("u04_seed.py", stateHome, [stateHome, repoRoot]);
      kernel = await startKernel(stateHome);
      world.kernel = kernel;
    } else if (id === "D") {
      const repoRoot = join(work, "repos");
      await mkdir(repoRoot, { recursive: true });
      const { stdout } = await pythonSeed("u05_seed.py", stateHome, ["prepare", stateHome, repoRoot]);
      const seeded = JSON.parse(stdout.trim().replace(/^seeded\s+/, ""));
      kernel = await startKernel(stateHome);
      world.kernel = kernel;
      world.frames = await Frames.connect(kernel.url);
      const acquired = await world.frames.ok("worktree.acquire",
        { repoId: seeded.repo, botId: seeded.bots.builder });
      const checkout = acquired.path;
      await mkdir(join(checkout, "src"), { recursive: true });
      await writeFile(join(checkout, "feature.txt"), "feature\n", "utf8");
      await git(checkout, ["add", "-A"]);
      await git(checkout, ["commit", "-q", "-m", "work: add the feature"]);
      const workstreams = await world.frames.ok("workstream.list", { repoId: seeded.repo });
      const workstream = workstreams.find(
        (item) => item.botId === seeded.bots.builder && item.state === "active");
      const created = await world.frames.ok("submission.create", {
        workstreamId: workstream.workstreamId, title: "Add the feature",
      });
      world.submissionId = created.submissionId;
      await world.frames.ok("review.start", { submissionId: world.submissionId });
      await world.frames.ok("review.comment", {
        submissionId: world.submissionId, body: "补一下边界与测试。", authorKind: "bot",
        botId: seeded.bots.maintainer, path: "src/app.py", line: 2,
      });
    }

    world.browser = await env.puppeteer.launch({
      executablePath: env.chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 120000,
    });
    world.page = await world.browser.newPage();
    world.page.on("pageerror", () => { /* parity 不看 JS 错误（切片脚本负责） */ });
    await world.page.setViewport({ width: 1440, height: 900, deviceScaleFactor: DPR });
    await world.page.goto(world.kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(world.page);
    return world;
  } catch (error) {
    await world.close();
    throw error;
  }
}

// ---------------------------------------------------------------------------
// 一个 case：shipped vs prototype
// ---------------------------------------------------------------------------

async function captureCase(browser, world, surface, viewport, theme) {
  const { page } = world;
  await page.setViewport({ ...viewport.size, deviceScaleFactor: DPR });
  if (surface.before) await surface.before(page, world);
  await page.goto(world.kernel.url, { waitUntil: "domcontentloaded" });
  // 主题的单一出口是 localStorage；它按 origin 存。disconnected 的第二个视口会重启内核
  // （端口变了 → origin 变了），所以主题必须在**当前 origin** 上写，再 reload 走首帧引导。
  await setTheme(page, theme);
  await page.reload({ waitUntil: "domcontentloaded" });
  await waitConnected(page);
  await surface.prepare(page, world);
  await sleep(500);
  if (surface.after) await surface.after(page, world);

  const shippedSelector = surface.clip ? surface.clip.shipped : null;
  const shippedMasks = rectsToDevice(await contentMasks(page, shippedSelector), DPR);
  if (surface.frame && shippedSelector) {
    shippedMasks.push(...rectsToDevice(await frameMasks(page, shippedSelector), DPR));
  }
  if (surface.maskSelectors) {
    shippedMasks.push(...rectsToDevice(
      await selectorMasks(page, surface.maskSelectors.shipped, shippedSelector), DPR));
  }
  if (!shippedSelector) {
    shippedMasks.push(...rectsToDevice(await nodeMasks(page, COMMON_CHROME), DPR));
    shippedMasks.push(...rectsToDevice(await bottomLine(page), DPR));
  }
  const extra = surface.extraMasks ? rectsToDevice(await surface.extraMasks(page), DPR) : [];
  const shippedPng = shippedSelector
    ? await (await page.$(shippedSelector)).screenshot({ type: "png" })
    : await page.screenshot({ type: "png" });

  const proto = await browser.newPage();
  await proto.setViewport({ ...viewport.size, deviceScaleFactor: DPR });
  const query = [`theme=${theme}`];
  if (surface.protoPage) query.push(`page=${surface.protoPage}`);
  await proto.goto(`file://${PROTOTYPE}?${query.join("&")}`, { waitUntil: "domcontentloaded" });
  await sleep(800);
  if (surface.prepareProto) await surface.prepareProto(proto);
  await sleep(300);
  const protoSelector = surface.clip ? surface.clip.prototype : null;
  const protoMasks = rectsToDevice(await contentMasks(proto, protoSelector), DPR);
  if (surface.frame && protoSelector) {
    protoMasks.push(...rectsToDevice(await frameMasks(proto, protoSelector), DPR));
  }
  if (surface.maskSelectors) {
    protoMasks.push(...rectsToDevice(
      await selectorMasks(proto, surface.maskSelectors.prototype, protoSelector), DPR));
  }
  if (!protoSelector) {
    protoMasks.push(...rectsToDevice(await nodeMasks(proto, COMMON_CHROME), DPR));
    protoMasks.push(...rectsToDevice(await bottomLine(proto), DPR));
  }
  const extraProto = surface.extraMasksProto
    ? rectsToDevice(await surface.extraMasksProto(proto), DPR) : [];
  const protoPng = protoSelector
    ? await (await proto.$(protoSelector)).screenshot({ type: "png" })
    : await proto.screenshot({ type: "png" });
  const protoTheme = await proto.evaluate(() => document.documentElement.dataset.theme);
  await proto.close();

  const masks = unionMasks(unionMasks(unionMasks(shippedMasks, protoMasks), extra), extraProto);
  if (process.env.U09_SHOTS_DEBUG === "1") {
    const biggest = [...masks].sort((a, b) => b.w * b.h - a.w * a.h).slice(0, 6);
    process.stdout.write(`MASKS ${surface.id} ${viewport.id}/${theme}: `
      + `shipped=${shippedMasks.length} proto=${protoMasks.length} extra=${extra.length} `
      + `biggest=${JSON.stringify(biggest)}\n`);
  }
  const diff = await diffPngs(page,
    `data:image/png;base64,${protoPng.toString("base64")}`,
    `data:image/png;base64,${shippedPng.toString("base64")}`, masks);

  const name = `${viewport.id}/${theme}/${surface.id}`;
  const dir = join(ARTEFACT_ROOT, "u09", "parity", viewport.id, theme, surface.id);
  await mkdir(dir, { recursive: true });
  await writeFile(join(dir, "prototype.png"), protoPng);
  await writeFile(join(dir, "shipped.png"), shippedPng);
  const diffPng = b64(diff.diffUrl);
  await writeFile(join(dir, "diff.png"), diffPng);

  // 清单 §0.1 的 shot: 路径：prototype | shipped | diff 三联图。
  const canonical = join(ARTEFACT_ROOT, "parity", viewport.id, theme);
  await mkdir(canonical, { recursive: true });
  const side = await browser.newPage();
  await side.setViewport({ width: 3 * Math.round(viewport.size.width * DPR / 2), height: 40, deviceScaleFactor: 1 });
  // 三联图用 canvas 在浏览器里拼，保持同尺寸。
  const sidePng = await side.evaluate(async (a, b, c) => {
    const load = (src) => new Promise((res, rej) => {
      const img = new Image();
      img.onload = () => res(img);
      img.onerror = rej;
      img.src = src;
    });
    const [ia, ib, ic] = await Promise.all([load(a), load(b), load(c)]);
    const w = ia.width; const h = ia.height;
    const canvas = document.createElement("canvas");
    canvas.width = w * 3; canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(ia, 0, 0);
    ctx.drawImage(ib, w, 0);
    ctx.drawImage(ic, w * 2, 0);
    return canvas.toDataURL("image/png");
  }, `data:image/png;base64,${protoPng.toString("base64")}`,
  `data:image/png;base64,${shippedPng.toString("base64")}`,
  `data:image/png;base64,${diffPng.toString("base64")}`);
  await side.close();
  await writeFile(join(canonical, `${surface.id}.png`), b64(sidePng));

  const accepted = surface.deviations;
  const ok = diff.ratio <= THRESHOLD;
  process.stdout.write(
    `PARITY ${name}: ${(diff.ratio * 100).toFixed(3)}% (≤0.5%) `
    + `unmasked=${diff.total} masked=${diff.masked} dy=${diff.dy} `
    + `theme=${theme}/${protoTheme} ${ok ? "✓" : "✗"}\n`);
  // 供 U09-S04 的 run-record 解析：`run:u09_shots.mjs#<surface>`。
  process.stdout.write(`CHECK ${surface.id} ${ok ? "✓" : "✗"} ${name} `
    + `${(diff.ratio * 100).toFixed(3)}% masked=${diff.masked}/${diff.total + diff.masked}\n`);
  return {
    row: surface.rows.join(","),
    surface: surface.id,
    viewport: viewport.id,
    theme,
    ratio: Number(diff.ratio.toFixed(6)),
    diffPixels: diff.diff,
    comparedPixels: diff.total,
    maskedPixels: diff.masked,
    textMaskPixels: diff.masked,
    dyDevicePx: diff.dy,
    prototypeTheme: protoTheme,
    shippedTheme: theme,
    acceptedDeviations: accepted,
    prototype: join(dir, "prototype.png"),
    shipped: join(dir, "shipped.png"),
    diff: join(dir, "diff.png"),
    sideBySide: join(canonical, `${surface.id}.png`),
    ok,
  };
}

// ---------------------------------------------------------------------------
// main
// ---------------------------------------------------------------------------

async function main() {
  const argv = process.argv.slice(2);
  let out = "";
  let evidence = false;
  let only = [];
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--out") out = resolve(argv[++i] ?? out);
    else if (argv[i] === "--evidence") evidence = true;
    else if (argv[i] === "--only") only = String(argv[++i] ?? "").split(",").filter(Boolean);
    else if (argv[i] === "--help" || argv[i] === "-h") {
      process.stdout.write("用法：node tools/acceptance/u09_shots.mjs [--out DIR] [--evidence] "
        + "[--only rail,code]\n");
      process.exit(0);
    }
  }
  // U09b §3：默认不写工作区。`--evidence` = 有意刷新提交的证据（写回 docs/design/shots）。
  if (evidence) out = join(SHOTS, "u09");
  if (!out) out = tmpRoot("postel-u09-shots-");
  ARTEFACT_ROOT = process.env.POSTEL_SHOTS_ROOT
    ? resolve(process.env.POSTEL_SHOTS_ROOT)
    : (evidence ? SHOTS : out);
  process.stdout.write(`证据根：${ARTEFACT_ROOT}${evidence ? "（--evidence：写仓库）" : "（工作区外）"}\n`);
  const puppeteer = await findPuppeteer();
  if (!puppeteer) skip("找不到 puppeteer-core（npm 包，本机没装）");
  const chrome = await findChrome();
  if (!chrome) skip("找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）");
  if (!existsSync(CLI)) skip(`找不到 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  if (!existsSync(PROTOTYPE)) skip(`冻结原型不在：${PROTOTYPE}`);
  try {
    await execFileP(CLI, ["version"], { timeout: 20000 });
  } catch {
    skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }

  const plan = SURFACES.filter((surface) => only.length === 0 || only.includes(surface.id));
  const worlds = [...new Set(plan.map((surface) => surface.world))];
  const env = { puppeteer, chrome };
  const booted = new Map();
  const cases = [];
  let failed = 0;
  try {
    for (const id of worlds) {
      process.stdout.write(`\n=== 世界 ${id}：起内核 + 种子 ===\n`);
      booted.set(id, await bootWorld(env, id));
    }
    for (const surface of plan) {
      const world = booted.get(surface.world);
      for (const viewport of VIEWPORTS) {
        for (const theme of surface.themes) {
          try {
            const result = await captureCase(world.browser, world, surface,
              { id: viewport.id, size: { width: viewport.width, height: viewport.height } }, theme);
            cases.push(result);
            if (!result.ok) failed += 1;
          } catch (error) {
            failed += 1;
            process.stdout.write(`PARITY ✗ ${surface.id} ${viewport.id}/${theme}: `
              + `${error && error.message ? error.message : error}\n`);
            cases.push({ row: surface.rows.join(","), surface: surface.id,
              viewport: viewport.id, theme, ratio: 1, ok: false,
              error: String(error && error.message ? error.message : error) });
          }
        }
      }
    }
  } finally {
    for (const world of booted.values()) await world.close();
  }

  await mkdir(out, { recursive: true });
  const manifest = {
    generatedAt: new Date().toISOString(),
    method: "text/content-masked pixel diff, same Chrome / same DPR=2 / same fonts",
    dpr: DPR,
    threshold: THRESHOLD,
    browser: chrome.version,
    prototype: PROTOTYPE,
    prototypeSha256: (await import("node:crypto"))
      .createHash("sha256").update(await readFile(PROTOTYPE)).digest("hex"),
    cases,
    ok: failed === 0,
  };
  await writeFile(join(out, "parity.json"), JSON.stringify(manifest, null, 2), "utf8");
  process.stdout.write(`CHECK threshold ${failed === 0 ? "✓" : "✗"} `
    + `每张截图 ≤ ${(THRESHOLD * 100).toFixed(1)}%，共 ${cases.length} 个 case\n`);
  process.stdout.write(`\nPARITY 矩阵：${cases.length} 个 case，${failed} 个超阈值/失败\n`);
  process.stdout.write(`manifest：${join(out, "parity.json")}\n`);
  if (evidence) {
    process.stdout.write(`WROTE ${ARTEFACT_ROOT}（截图证据已写回仓库，需要一起提交）\n`);
  } else {
    process.stdout.write(`ARTEFACTS ${out}（工作区外；刷新已提交的证据用 --evidence）\n`);
  }
  if (failed > 0) {
    process.stdout.write("\n❌ U09-S06：有截图超过 0.5% 或没有产出\n");
    process.exit(1);
  }
  process.stdout.write("\n✅ U09-S05/S06：全部 screenshot ≤ 0.5%，视口/主题齐全\n");
}

main().catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
