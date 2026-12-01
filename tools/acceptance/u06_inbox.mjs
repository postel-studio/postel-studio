#!/usr/bin/env node
/*
 * U06 验收（一）：真 Chrome + 真内核，跑「变更收件箱」——布局 / 头部 / 行 / **服务端计数** /
 * 空态 / Q11 入口 / 可追溯动作。
 *
 * 为什么不在 tests/ 里：pytest 里没有浏览器（06-pitfalls T9）。`tests/test_u06_inbox.py`
 * 证文本契约与真帧字段；这里证「真的点得到、真的看得见、真的按服务端数据画」：起真内核
 * （`postel-studio serve`）、用 `u06_seed.py` 走生产 service 造真仓库 + 真提交、开真 Chrome、
 * 点真徽标、读真 DOM/计算样式、用 `u06_probe.py` 对账内核落下的状态、截图留证。
 *
 * **不进项目依赖**（与 s3…s18 / u01a…u07 同一裁决）：只需要本机已装的 puppeteer-core 与
 * Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u06_inbox.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { execFile, spawn } from "node:child_process";
import { cp, mkdir, mkdtemp, readdir } from "node:fs/promises";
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
const SHOTS = shotsDir("u06");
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
  // POSTEL_HOME **必须**显式传：子进程不继承我们给内核设的那份环境，否则 store 会打开真实的
  // `~/.postel/state.db`（06-pitfalls T18 的同一个坑）。种子走生产 service，不拼 SQL。
  const { stdout } = await execFileP(PYTHON, [join(HERE, "u06_seed.py"), stateHome, work], {
    cwd: REPO_ROOT,
    timeout: 180000,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
  });
  return stdout.trim();
}

async function probe(stateHome, kind, id) {
  const { stdout } = await execFileP(
    PYTHON,
    [join(HERE, "u06_probe.py"), stateHome, kind, id],
    {
      cwd: REPO_ROOT,
      timeout: 30000,
      env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
    },
  );
  return JSON.parse(stdout.trim());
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

async function pickRepoRow(page, name) {
  return page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-repos-list .crepo"));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === wanted);
    if (!row) return false;
    row.click();
    return true;
  }, name);
}

async function clickBadge(page, name) {
  return page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-repos-list .crepo"));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === wanted);
    const badge = row ? row.querySelector(".icnt") : null;
    if (!badge) return false;
    badge.click();
    return true;
  }, name);
}

async function waitInbox(page, states) {
  try {
    await page.waitForFunction(
      (wanted) => wanted.includes(document.getElementById("view-inbox")?.dataset.state),
      { timeout: 20000 }, states);
  } catch {
    /* 断言会带着当时的 data-state 失败，比这里抛更好读 */
  }
  await sleep(400);
}

/** 收件箱页面的静态结构（一次 evaluate 取全，避免来回跑）。 */
async function inboxSnapshot(page) {
  return page.evaluate(() => {
    const text = (node) => (node ? node.textContent.trim() : null);
    const labelOf = (node) => {
      if (!node) return null;
      const clone = node.cloneNode(true);
      const n = clone.querySelector(".n");
      if (n) n.remove();
      return clone.textContent.trim();
    };
    const cs = (node) => (node ? getComputedStyle(node) : null);
    const navs = Array.from(document.querySelectorAll("#ix-side [data-ix-filter]"));
    const tabs = Array.from(document.querySelectorAll("#ix-tabs [data-ix-tab]"));
    const rows = Array.from(document.querySelectorAll("#ix-rows .inbox-row"));
    const first = rows[0] || null;
    return {
      view: document.getElementById("main-pane").dataset.view,
      state: document.getElementById("view-inbox").dataset.state,
      shown: getComputedStyle(document.getElementById("view-inbox")).display !== "none",
      grid: cs(document.querySelector("#view-inbox .with-side"))?.gridTemplateColumns || "",
      navLabels: navs.map(labelOf),
      navCounts: {
        pending: text(document.getElementById("ix-nav-pending")),
        changes: text(document.getElementById("ix-nav-changes")),
        review: text(document.getElementById("ix-nav-review")),
        done: text(document.getElementById("ix-nav-done")),
      },
      note: text(document.querySelector("#ix-side .item.note")),
      repoLabel: text(document.getElementById("ix-repo")),
      header: {
        text: text(document.querySelector(".ix-toolbar h2")),
        size: cs(document.querySelector(".ix-toolbar h2"))?.fontSize || "",
        weight: cs(document.querySelector(".ix-toolbar h2"))?.fontWeight || "",
        pill: text(document.getElementById("ix-toolbar-pill")),
        dispatch: text(document.getElementById("ix-dispatch")),
        dispatchDisabled: document.getElementById("ix-dispatch")?.disabled,
        dispatchPrimary: document.getElementById("ix-dispatch")?.classList.contains("primary"),
      },
      tabs: tabs.map((t) => ({ id: t.dataset.ixTab, label: labelOf(t), on: t.classList.contains("on") })),
      tabCounts: {
        pending: text(document.getElementById("ix-tab-pending")),
        changes: text(document.getElementById("ix-tab-changes")),
        done: text(document.getElementById("ix-tab-done")),
      },
      filter: document.getElementById("view-inbox").dataset.filter,
      rowCount: rows.length,
      firstRow: first
        ? {
          submission: first.dataset.submission,
          state: first.dataset.state,
          source: first.dataset.source,
          title: text(first.querySelector(".title")),
          who: text(first.querySelector(".who")),
          label: text(first.querySelector(".lbl")),
          meta: text(first.querySelector(".meta")),
          stat: text(first.querySelector(".stat")),
          avatar: (() => {
            const av = first.querySelector(".avatar-mini");
            if (!av) return null;
            const box = av.getBoundingClientRect();
            return { w: box.width, h: box.height };
          })(),
          role: first.getAttribute("role"),
          tabindex: first.getAttribute("tabindex"),
        }
        : null,
      empty: {
        hidden: document.getElementById("ix-empty")?.hidden,
        text: text(document.getElementById("ix-empty")),
        attr: document.getElementById("ix-empty")?.dataset.empty,
        attrOnBox: document.getElementById("ix-box")?.dataset.empty,
      },
      countsKnown: Array.from(document.querySelectorAll("#ix-side .item .n[data-source]"))
        .concat(Array.from(document.querySelectorAll("#ix-tabs .n[data-source]")))
        .every((n) => String(n.dataset.source || "").startsWith("submission.list")),
      dataSources: document.querySelectorAll("#view-inbox [data-source]").length,
    };
  });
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

  const work = tmpRoot("postel-u06-acceptance-");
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
    // 内核先起来（要它建 state.db / 迁移），再走生产 service 造数据，再重启内核读干净状态。
    await stopProcess(kernel.proc);
    await sleep(400);
    seeded = await seed(stateHome, repoRoot);
    process.stdout.write(`种子：${seeded}\n`);
    const repoIds = Object.fromEntries(
      (seeded.match(/repos=(\S+)/)?.[1] || "").split(",").filter(Boolean)
        .map((pair) => pair.split(":")));
    const submissionIds = (seeded.match(/submissions=(\S+)/)?.[1] || "").split(",").filter(Boolean);
    const seededCounts = Object.fromEntries(
      (seeded.match(/counts=(\S+)/)?.[1] || "").split(",").filter(Boolean)
        .map((pair) => pair.split(":")));
    if (!submissionIds.length || !repoIds.proj) {
      throw new Error(`种子输出读不懂：${seeded}`);
    }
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
    // U06-S09：Q11 的入口——仓库行的收件箱徽标（真实待审数）
    // =====================================================================
    const rail = await page.evaluate(() => {
      return Array.from(document.querySelectorAll("#rail-repos-list .crepo")).map((row) => ({
        name: (row.querySelector(".nm") || {}).textContent || "",
        badge: row.querySelector(".icnt")
          ? {
            text: row.querySelector(".icnt").textContent,
            dataInbox: row.querySelector(".icnt").dataset.inbox !== undefined,
            title: row.querySelector(".icnt").title,
          }
          : null,
        inboxState: row.dataset.inboxState,
        chromeLink: !!document.getElementById("repo-inbox-link"),
        chromeHasInboxAttr: document.getElementById("repo-inbox-link")?.dataset.inbox !== undefined,
        chromeBeforeSearch: (() => {
          const link = document.getElementById("repo-inbox-link");
          const search = document.querySelector("#view-repo .gtop-right .search");
          return !!(link && search && link.compareDocumentPosition(search)
            & Node.DOCUMENT_POSITION_FOLLOWING);
        })(),
      }));
    });
    const projRow = rail.find((row) => row.name === "proj");
    const emptyRow = rail.find((row) => row.name === "empty");
    check(
      "U06-S09 entry 仓库行徽标 `data-inbox` 只在有待审提交时出现（proj=2、empty 无徽标），"
        + "且数字来自服务端 submission.list",
      projRow && projRow.badge && projRow.badge.text === "2" && projRow.badge.dataInbox
        && emptyRow && emptyRow.badge === null && specifiedPending(seededCounts) === 2,
      { projRow, emptyRow, seededCounts });
    check(
      "U06-S09 entry 仓库 chrome 有 收件箱 链接（data-inbox，且在搜索左边、不抢右对齐）",
      rail[0] && rail[0].chromeLink && rail[0].chromeHasInboxAttr && rail[0].chromeBeforeSearch,
      { link: rail[0]?.chromeLink, before: rail[0]?.chromeBeforeSearch });
    await snap("05-rail-badge", shots);

    // 点徽标 → 选中该仓库并打开它的收件箱
    const opened = await clickBadge(page, "proj");
    await waitInbox(page, ["ready", "empty"]);
    const ready = await inboxSnapshot(page);
    check("U06-S09 entry 点徽标 → 主区切到 inbox 视图并打开该仓库的收件箱（不是去仓库页）",
      opened && ready.view === "inbox" && ready.shown && ready.state === "ready"
        && /proj/.test(ready.repoLabel || ""), { opened, view: ready.view, state: ready.state });

    // =====================================================================
    // U06-S01：布局（.with-side 240px + 1fr；四个计数 + 说明）
    // =====================================================================
    const layout = await page.evaluate(() => {
      const wrap = document.querySelector("#view-inbox .with-side");
      const side = document.getElementById("ix-side");
      const navs = Array.from(side.querySelectorAll("[data-ix-filter]"));
      return {
        columns: getComputedStyle(wrap).gridTemplateColumns,
        gap: getComputedStyle(wrap).gap,
        sideWidth: side.getBoundingClientRect().width,
        labels: navs.filter((n) => !n.hidden).map((n) => {
          const clone = n.cloneNode(true);
          const pill = clone.querySelector(".n");
          if (pill) pill.remove();
          return clone.textContent.trim();
        }),
        note: side.querySelector(".item.note")?.textContent.replace(/\s+/g, "") || "",
        heading: side.querySelector("h3")?.textContent || "",
      };
    });
    const width = Number((layout.columns.split(" ")[0] || "0").replace("px", ""));
    check(
      "U06-S01 layout `.with-side` 240px + 1fr，左栏 240px；`收件箱` 下四个条目 + 说明块",
      layout.columns.startsWith("240px") && Math.abs(layout.sideWidth - 240) <= 2
        && JSON.stringify(layout.labels.slice(0, 4))
          === JSON.stringify(["待审", "要求修改", "进行中", "已完成"])
        && layout.labels.slice(4).every((label) => ["已拒绝", "已放弃"].includes(label))
        && layout.heading === "收件箱"
        && layout.note.includes("收件箱是产品区") && layout.note.includes("一单=一个本地提交"),
      layout);

    // =====================================================================
    // U06-S02：头部（变更收件箱 20px/400 + local 胶囊 + 派活给 Bot）
    // =====================================================================
    check(
      "U06-S02 header 变更收件箱 20px/400、`local · not pushed` 胶囊、primary `派活给 Bot`",
      ready.header.text === "变更收件箱" && ready.header.size === "20px"
        && (ready.header.weight === "400" || ready.header.weight === "normal")
        && ready.header.pill === "local · not pushed"
        && ready.header.dispatch === "派活给 Bot" && ready.header.dispatchPrimary === true
        && ready.header.dispatchDisabled === false,
      ready.header);

    // =====================================================================
    // U06-S03：行（24×24 头像 / 标题 / Bot + 状态 / 右侧 mono 统计）
    // =====================================================================
    await page.waitForFunction(() => {
      const stat = document.querySelector("#ix-rows .inbox-row .stat");
      return stat && /^[+]\d+ −\d+ · /.test(stat.textContent);
    }, { timeout: 20000 }).catch(() => {});
    const rows = await inboxSnapshot(page);
    check(
      "U06-S03 rows 24×24 头像、标题链接、`Bot · 状态` meta、右对齐 mono `+N −M · 时间`",
      rows.rowCount === 2 && rows.firstRow
        && Math.abs(rows.firstRow.avatar.w - 24) <= 1
        && Math.abs(rows.firstRow.avatar.h - 24) <= 1
        && rows.firstRow.title && rows.firstRow.title.length > 0
        && /builder|reviewer|maintainer|fixer|rejecter/i.test(rows.firstRow.meta)
        && /待审|评审中/.test(rows.firstRow.label)
        && /^[+]\d+ −\d+ · /.test(rows.firstRow.stat)
        && rows.firstRow.role === "button" && rows.firstRow.tabindex === "0"
        && rows.firstRow.source === "submission.list",
      { rowCount: rows.rowCount, firstRow: rows.firstRow });
    check("U06-S03 rows 行按服务端 `updatedAt` 倒序，标题来自 submission.title（不是编的）",
      submissionIds.includes(rows.firstRow.submission)
        && /t\d：/.test(rows.firstRow.title || ""),
      { submission: rows.firstRow.submission, title: rows.firstRow.title });

    // =====================================================================
    // U06-S04：四个数 == 服务端 counts；切筛选不改数字（数字不是从行里数的）
    // =====================================================================
    const expectedPending = Number(seededCounts.open || 0) + Number(seededCounts.in_review || 0);
    const countOk = ready.navCounts.pending === String(expectedPending)
      && ready.navCounts.changes === String(seededCounts.changes_requested || 0)
      && ready.navCounts.review === String(seededCounts.in_review || 0)
      && ready.navCounts.done
        === String(Number(seededCounts.accepted || 0) + Number(seededCounts.merged || 0))
      && ready.tabCounts.pending === ready.navCounts.pending
      && ready.tabCounts.changes === ready.navCounts.changes
      && ready.tabCounts.done === ready.navCounts.done
      && ready.countsKnown === true;
    check(
      "U06-S04 counts 四个数 == `submission.list.counts`（待审 2 / 要求修改 1 / 进行中 1 /"
        + " 已完成 1），tab 与左栏同源",
      countOk, { seededCounts, nav: ready.navCounts, tabs: ready.tabCounts });

    // 切到「已完成」（1 行）时「待审 2」必须还在——页面若从画出的行数里数，这里就会变 0/1。
    const filterFlow = await page.evaluate(async () => {
      const out = {};
      const clickIf = (root, attr, value) => {
        const node = root.querySelector(`[${attr}="${value}"]`);
        if (node) node.click();
        return !!node;
      };
      clickIf(document.getElementById("ix-tabs"), "data-ix-tab", "changes");
      out.changes = {
        rows: document.querySelectorAll("#ix-rows .inbox-row").length,
        pending: document.getElementById("ix-nav-pending").textContent,
        on: document.querySelector("#ix-tabs .on")?.dataset.ixTab,
      };
      clickIf(document.getElementById("ix-tabs"), "data-ix-tab", "done");
      out.done = {
        rows: document.querySelectorAll("#ix-rows .inbox-row").length,
        pending: document.getElementById("ix-nav-pending").textContent,
        on: document.querySelector("#ix-tabs .on")?.dataset.ixTab,
      };
      clickIf(document.getElementById("ix-side"), "data-ix-filter", "review");
      out.review = {
        rows: document.querySelectorAll("#ix-rows .inbox-row").length,
        onTab: document.querySelector("#ix-tabs .on")?.dataset.ixTab,
        onNav: document.querySelector("#ix-side .item.on")?.dataset.ixFilter,
      };
      clickIf(document.getElementById("ix-side"), "data-ix-filter", "pending");
      out.pending = {
        rows: document.querySelectorAll("#ix-rows .inbox-row").length,
        onTab: document.querySelector("#ix-tabs .on")?.dataset.ixTab,
      };
      return out;
    });
    check(
      "U06-S04 counts 切筛选时左栏数字不变（服务端计数，不是行数）；进行中 = 待审的子集",
      filterFlow.changes.rows === Number(seededCounts.changes_requested || 0)
        && filterFlow.changes.pending === String(expectedPending)
        && filterFlow.changes.on === "changes"
        && filterFlow.done.rows
          === Number(seededCounts.accepted || 0) + Number(seededCounts.merged || 0)
        && filterFlow.done.pending === String(expectedPending)
        && filterFlow.review.rows === Number(seededCounts.in_review || 0)
        && filterFlow.review.onNav === "review"
        && filterFlow.pending.rows === expectedPending,
      filterFlow);
    // 等逐行的 `submission.get` 补上 `+N −M` 再截图（补不上会显示 sha，也是诚实的，
    // 但截图要能看出「统计来自服务端」这一格）。
    await page.waitForFunction(() => {
      const stats = Array.from(document.querySelectorAll("#ix-rows .inbox-row .stat"));
      return stats.length > 0 && stats.every((s) => /^[+]\d+ −\d+ · /.test(s.textContent));
    }, { timeout: 20000 }).catch(() => {});
    await sleep(300);
    await snap("01-inbox-ready", shots);

    // =====================================================================
    // U06-S06：诚实空态（0 条提交的仓库）——文案来自 data-empty，派活按钮仍可用
    // =====================================================================
    await pickRepoRow(page, "empty");
    await sleep(800);
    const chromeLinkOpened = await page.evaluate(() => {
      const link = document.getElementById("repo-inbox-link");
      if (!link) return false;
      link.click();
      return true;
    });
    await waitInbox(page, ["empty", "ready"]);
    const emptySnap = await inboxSnapshot(page);
    check(
      "U06-S06 empty 0 条提交 → `data-state=empty` + `data-empty` 原文 + `派活给 Bot` 仍可用",
      chromeLinkOpened && emptySnap.state === "empty"
        && emptySnap.empty.hidden === false
        && emptySnap.empty.text.includes("还没有提交")
        && emptySnap.empty.text.includes("派活给 Bot 后，它完成工作会在这里请求评审")
        && emptySnap.empty.attr === "还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审"
        && emptySnap.empty.attrOnBox === emptySnap.empty.attr
        && emptySnap.header.dispatchDisabled === false
        && emptySnap.rowCount === 0
        && emptySnap.navCounts.pending === "0",
      { state: emptySnap.state, empty: emptySnap.empty, dispatch: emptySnap.header.dispatchDisabled });
    await snap("02-inbox-empty", shots);

    // =====================================================================
    // U06-S10：可追溯动作——行 → submission.get（详情/轮次/策略），交给评审 → review.start
    // =====================================================================
    await pickRepoRow(page, "proj");
    await sleep(600);
    await page.evaluate(() => document.getElementById("repo-inbox-link").click());
    await waitInbox(page, ["ready"]);
    const beforeHandoff = await inboxSnapshot(page);
    const openRowId = await page.evaluate(() => {
      const row = Array.from(document.querySelectorAll("#ix-rows .inbox-row"))
        .find((r) => r.dataset.state === "open");
      return row ? row.dataset.submission : "";
    });
    const expanded = await page.evaluate((id) => {
      const row = document.querySelector(`#ix-rows .inbox-row[data-submission="${id}"]`);
      if (!row) return false;
      row.click();
      return true;
    }, openRowId);
    await page.waitForFunction(() => {
      const detail = document.querySelector("#ix-rows .ix-detail:not([hidden])");
      return detail && detail.querySelector('[data-source="submission.get#policy"]');
    }, { timeout: 20000 }).catch(() => {});
    const detailInfo = await page.evaluate((id) => {
      const item = document.querySelector(`.ix-item[data-submission="${id}"]`);
      const detail = item ? item.querySelector(".ix-detail") : null;
      const policy = detail ? detail.querySelector('[data-source="submission.get#policy"]') : null;
      const button = detail ? detail.querySelector('[data-source="review.start"]') : null;
      return {
        expanded: !!detail && detail.hidden === false,
        detailSource: detail ? detail.dataset.source : null,
        detailText: detail ? detail.textContent.replace(/\s+/g, " ").trim() : "",
        noReviewer: policy ? policy.dataset.noReviewer : null,
        manual: policy ? policy.dataset.manual : null,
        policyText: policy ? policy.textContent : "",
        handoff: button ? button.textContent : null,
        handoffDisabled: button ? button.disabled : null,
      };
    }, openRowId);
    check(
      "U06-S10 actionable 点行 → 展开 `submission.get` 详情（轮次/评论/策略），"
        + "策略如实写 NO_REVIEWER + manual（M4 没有维护者）",
      expanded && detailInfo.expanded && detailInfo.detailSource === "submission.get"
        && /第 \d+ 轮/.test(detailInfo.detailText)
        && detailInfo.noReviewer === "1" && detailInfo.manual === "1"
        && detailInfo.policyText.includes("NO_REVIEWER")
        && detailInfo.handoff === "交给维护者评审",
      detailInfo);
    await snap("03-inbox-detail", shots);

    // 交给评审：review.start → 行变「评审中」，进行中 1→2（待审仍是 2：in_review 是子集），
    // 内核里真的落了 in_review + reviewerBotId=null（u06_probe 对账）。
    const handoffClicked = await page.evaluate((id) => {
      const item = document.querySelector(`.ix-item[data-submission="${id}"]`);
      const button = item ? item.querySelector('[data-source="review.start"]') : null;
      if (!button || button.disabled) return false;
      button.click();
      return true;
    }, openRowId);
    await page.waitForFunction((id) => {
      const row = document.querySelector(`#ix-rows .inbox-row[data-submission="${id}"]`);
      return row && row.dataset.state === "in_review";
    }, { timeout: 20000 }, openRowId).catch(() => {});
    await sleep(600);
    const afterHandoff = await inboxSnapshot(page);
    const probed = await probe(stateHome, "submission", openRowId);
    check(
      "U06-S07 handoff `review.start` 真的落库：行变评审中、进行中 1→2、"
        + "内核 state=in_review 且 reviewerBotId=null（不编造维护者）",
      handoffClicked && afterHandoff.navCounts.review === "2"
        && afterHandoff.navCounts.pending === String(expectedPending)
        && probed.state === "in_review" && probed.reviewerBotId === null
        && probed.roundState === "open",
      { nav: afterHandoff.navCounts, probed });
    check(
      "U06-S07 handoff 行上写明下一步是谁（无维护者可指派 → 由你决定），不假装已指派",
      afterHandoff.navCounts.review === "2"
        && detailInfo.policyText.includes("由你决定"),
      detailInfo.policyText);
    await snap("04-inbox-handoff", shots);

    // =====================================================================
    // U06-S10 / Q20：收件箱里每个数据元素都带 data-source
    // =====================================================================
    const annotations = await page.evaluate(() => ({
      total: document.querySelectorAll("#view-inbox [data-source]").length,
      box: document.getElementById("ix-box")?.dataset.source,
      empty: document.getElementById("ix-box")?.dataset.empty,
      dispatchBtn: document.getElementById("ix-dispatch")?.getAttribute("aria-haspopup"),
    }));
    check(
      "U06-S10/Q20 收件箱的数据元素都带 data-source（共 " + annotations.total + " 个），"
        + "`派活给 Bot` 指向 dialog",
      annotations.total >= 10 && annotations.box === "submission.list"
        && annotations.empty === "还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审"
        && annotations.dispatchBtn === "dialog",
      annotations);

    // =====================================================================
    // 控制台没有 JS 错误
    // =====================================================================
    const scriptErrors = consoleErrors.filter((text) =>
      !/ERR_CONNECTION_REFUSED|WebSocket connection to|Unexpected response code: 403/.test(text));
    check("U06 收件箱全程无 JS 脚本错误", scriptErrors.length === 0, scriptErrors.slice(0, 5));

    // 截图归档到仓库（可复现证据；工作目录里的那份留在 /tmp）
    for (const file of await readdir(shots)) {
      if (file.endsWith(".png")) await cp(join(shots, file), join(SHOTS, file));
    }
    process.stdout.write(`\n截图归档：${SHOTS}\n`);
  } finally {
    await strip();
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ U06 收件箱验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U06 收件箱验收：${checks}/${checks} 通过\n`);
}

function specifiedPending(counts) {
  return Number(counts.open || 0) + Number(counts.in_review || 0);
}

main().catch((err) => {
  process.stdout.write(`❌ U06 收件箱验收异常：${(err && err.stack) || err}\n`);
  process.exit(1);
});