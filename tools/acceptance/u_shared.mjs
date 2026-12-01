#!/usr/bin/env node
/*
 * U01c · `u_tokens.mjs` / `u_motion.mjs` 的共用脚手架。
 *
 * 两个 harness 都做同一件事：把**被服务页面**在真 Chrome 里的计算样式，与**冻结原型**
 * `<style>` 里同一选择器的声明逐值比对。所以这里只放三件共用的东西：
 *
 *   1. 环境探测（缺 Chrome / puppeteer-core 就 SKIP，绝不静默地绿）；
 *   2. 真内核 + 种子数据（左栏没有行就没有 `.cbot` 可量）；
 *   3. 原型 CSS 的**声明表**解析（`selector { prop: value; … }` → Map），以及对比小工具
 *      （数值比较、颜色解析、对比度）。
 *
 * 纪律（与 `u00_coverage.mjs` 同一条）：不猜、不近似——比的是计算样式与原型声明，跑不动就
 * SKIP 并说明原因；`--self-test` 会往活页面里**种一个错值**，要求对应检查真的变红。
 */

import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromeProfile, tmpRoot } from "./tmp_guard.mjs";

const execFileP = promisify(execFile);
export const HERE = dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = resolve(HERE, "..", "..");
export const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
export const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
export const PROTOTYPE = join(REPO_ROOT, "docs", "design", "prototype", "postel-studio-proto-v3.html");
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function findPuppeteer() {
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

export async function findChrome() {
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

export function skip(reason) {
  process.stdout.write(`SKIP 浏览器验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——本脚本只在本机有 Chrome + puppeteer-core 时运行。\n");
  process.exit(0);
}

/** 等三件东西都就位：Chrome + puppeteer-core + 装好的 CLI。缺一样就 SKIP 并返回 null。 */
export async function probeEnvironment() {
  const puppeteer = await findPuppeteer();
  if (!puppeteer) {
    skip("找不到 puppeteer-core（npm 包，本机没装）");
  }
  const chrome = await findChrome();
  if (!chrome) {
    skip("找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）");
  }
  if (!existsSync(CLI)) {
    skip(`找不到 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }
  try {
    await execFileP(CLI, ["version"], { timeout: 20000 });
  } catch {
    skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }
  return { puppeteer, chrome };
}

export async function startKernel(stateHome) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + 40_000;
  while (Date.now() < deadline) {
    const match = output.match(/地址\s+(http:\/\/127\.0\.0\.1:\d+)/);
    if (match) return { proc, url: match[1], output: () => output };
    if (proc.exitCode !== null) throw new Error(`内核启动失败（退出码 ${proc.exitCode}）：\n${output}`);
    await sleep(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`内核 40s 内没打印地址：\n${output}`);
}

export async function stopProcess(proc) {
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

/**
 * 起一个真内核、种一份**与原型同形**的左栏数据、开真 Chrome、等左栏就绪。
 * 返回 `{ browser, page, kernel, work, close }`——调用方负责 `close()`。
 */
export async function bootSeededPage({ puppeteer, chrome, viewport = { width: 1440, height: 900 },
  deviceScaleFactor = 2 } = {}) {
  const work = tmpRoot("postel-u-tokens-");
  const stateHome = join(work, "home");
  await mkdir(stateHome, { recursive: true });
  const repo = join(work, "postel-studio");
  await mkdir(repo, { recursive: true });
  await execFileP("git", ["init", "-q", "--initial-branch=main", repo], { timeout: 30000 });
  await execFileP("git", ["-C", repo, "-c", "user.email=a@b.invalid", "-c", "user.name=a",
    "commit", "-q", "--allow-empty", "-m", "init"], { timeout: 30000 });
  // 先起一次让内核建 schema，再停、种数据、再起（与其它验收脚本同一套路）。
  let kernel = await startKernel(stateHome);
  await stopProcess(kernel.proc);
  await execFileP(PYTHON, [join(HERE, "u01c_seed.py"), stateHome, repo],
    { cwd: REPO_ROOT, timeout: 90000 });
  kernel = await startKernel(stateHome);
  // 「一个回合正在跑 / 一个派活在排队」只能在启动后写（启动恢复会重置它们），
  // 这样 .rkb-dot.run / .rkb-dot.wait 才有真实来源可量。
  await execFileP(PYTHON, [join(HERE, "u01c_seed.py"), stateHome, "--mark-live"],
    { cwd: REPO_ROOT, timeout: 60000 });
  const browser = await puppeteer.launch({
    executablePath: chrome.path,
    userDataDir: chromeProfile(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  const page = await browser.newPage();
  await page.setViewport({ ...viewport, deviceScaleFactor });
  await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected",
    { timeout: 25000, polling: 200 });
  await page.waitForFunction(
    () => document.querySelectorAll("#rail-bots-list .cbot").length > 0,
    { timeout: 25000, polling: 200 });
  await sleep(500);
  return {
    work,
    kernel,
    browser,
    page,
    async close() {
      await browser.close().catch(() => {});
      await stopProcess(kernel.proc);
    },
  };
}

// ---------------------------------------------------------------------------
// 原型 CSS：解析成 `selector → {prop: value}`
// ---------------------------------------------------------------------------

/** 把 `<style>` 里的注释去掉、按 `}` 切块，返回 [{selectors:[...], decls:Map}]。 */
export function parsePrototypeCss(source) {
  const start = source.indexOf("<style>");
  const end = source.indexOf("</style>");
  if (start < 0 || end < 0) throw new Error("原型里找不到 <style>");
  const css = source.slice(start + 7, end).replace(/\/\*[\s\S]*?\*\//g, "");
  const blocks = [];
  for (const raw of css.split("}")) {
    const at = raw.indexOf("{");
    if (at < 0) continue;
    const selectorText = raw.slice(0, at).trim();
    if (!selectorText || selectorText.startsWith("@")) continue;
    const decls = new Map();
    for (const part of raw.slice(at + 1).split(";")) {
      const colon = part.indexOf(":");
      if (colon < 0) continue;
      const prop = part.slice(0, colon).trim();
      const value = part.slice(colon + 1).trim().replace(/\s+/g, " ");
      if (prop) decls.set(prop, value);
    }
    blocks.push({ selectors: selectorText.split(",").map((s) => s.trim()), decls });
  }
  return blocks;
}

/** 原型里某个选择器（精确匹配选择器文本）的声明表；返回合并后的 Map 或 null。 */
export function prototypeDecls(blocks, selector) {
  let merged = null;
  for (const block of blocks) {
    if (!block.selectors.includes(selector)) continue;
    merged = merged || new Map();
    for (const [prop, value] of block.decls) merged.set(prop, value);
  }
  return merged;
}

/** 原型 `:root` / `[data-theme="dark"]` / `[data-theme="light"]` 里的自定义属性。 */
export function prototypeToken(blocks, theme, name) {
  const selector = theme === "dark" ? ':root, [data-theme="dark"]' : '[data-theme="light"]';
  for (const block of blocks) {
    if (!block.selectors.some((s) => selector.split(", ").includes(s))) continue;
    const value = block.decls.get(name);
    if (value) return value;
  }
  return null;
}

// ---------------------------------------------------------------------------
// 比较小工具
// ---------------------------------------------------------------------------

/** `12px` → 12；`999px` → 999；不是长度就返回 null。 */
export function px(value) {
  const match = String(value || "").match(/^(-?\d+(?:\.\d+)?)px$/);
  return match ? Number(match[1]) : null;
}

/** 把 CSS 颜色（rgb/rgba/hex）解析成 [r,g,b,a]。 */
export function parseColor(value) {
  const text = String(value || "").trim();
  const rgba = text.match(/^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.%]+))?\s*\)$/);
  if (rgba) {
    const alpha = rgba[4] === undefined ? 1
      : rgba[4].endsWith("%") ? Number(rgba[4].slice(0, -1)) / 100 : Number(rgba[4]);
    return [Number(rgba[1]), Number(rgba[2]), Number(rgba[3]), alpha];
  }
  const hex = text.match(/^#([0-9a-fA-F]{3,8})$/);
  if (hex) {
    let body = hex[1];
    if (body.length === 3 || body.length === 4) {
      body = body.split("").map((c) => c + c).join("");
    }
    const alpha = body.length === 8 ? parseInt(body.slice(6, 8), 16) / 255 : 1;
    return [parseInt(body.slice(0, 2), 16), parseInt(body.slice(2, 4), 16),
      parseInt(body.slice(4, 6), 16), alpha];
  }
  return null;
}

/** 半透明前景叠在不透明背景上的实际颜色。 */
export function flatten(fg, bg) {
  const [r, g, b, a] = fg;
  return [Math.round(r * a + bg[0] * (1 - a)), Math.round(g * a + bg[1] * (1 - a)),
    Math.round(b * a + bg[2] * (1 - a)), 1];
}

function luminance([r, g, b]) {
  const channel = (c) => {
    const v = c / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

/** WCAG 对比度（1–21）。两边都允许带 alpha：按后者当背景拍平。 */
export function contrast(fg, bg) {
  const back = bg[3] === 1 ? bg : flatten(bg, [255, 255, 255, 1]);
  const front = fg[3] === 1 ? fg : flatten(fg, back);
  const a = luminance(front);
  const b = luminance(back);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

// ---------------------------------------------------------------------------
// 断言与报告
// ---------------------------------------------------------------------------

export function makeReporter(label) {
  let checks = 0;
  let failed = 0;
  const names = new Map();
  return {
    check(name, ok, detail) {
      checks += 1;
      names.set(name, !!ok);
      const tail = detail === undefined ? "" : `  ${JSON.stringify(detail)}`;
      if (ok) process.stdout.write(`CHECK ✓ ${checks} ${name}${tail}\n`);
      else {
        failed += 1;
        process.stdout.write(`CHECK ✗ ${checks} ${name}${tail}\n`);
      }
    },
    seed(name, ok, detail) {
      const tail = detail === undefined ? "" : `  ${JSON.stringify(detail)}`;
      process.stdout.write(`SEED ${ok ? "✓" : "✗"} ${name}${tail}\n`);
      if (!ok) failed += 1;
    },
    get counts() {
      return { checks, failed };
    },
    result(name) {
      return names.get(name);
    },
    finish() {
      process.stdout.write(`\n${label}：合计 ${checks} 项检查，失败 ${failed} 项\n`);
      return failed === 0 ? 0 : 1;
    },
  };
}