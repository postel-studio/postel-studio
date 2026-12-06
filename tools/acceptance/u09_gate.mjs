#!/usr/bin/env node
/*
 * u09_gate.mjs — D29 的门禁本体（清单 §14 的 U09-S03/S04/S09/S10/S12）。
 *
 * 它做的不是"又跑一遍测试"，而是回答一个清单回答不了的问题：**每一行的状态，能不能从它
 * 声明的 artefact 反推出来？**
 *
 *   1. no-todo         只允许 U04-S44 / U05-S20 两行未完成（并打印允许清单，防止静默长胖）
 *   2. artefact-proof  每行的 `dom:/run:/css:/shot:/test:` 必须真的存在并可解析；
 *                      `done` 行缺 artefact = 红，**非 gap 的 todo 行 artefact 全绿也 = 红**
 *   3. no-placeholders 被服务页面里的占位话术（TODO / coming soon / 未实现 / 占位 / M5 …）
 *                      必须命中显式 allowlist（每条都带裁定引用）
 *   4. no-mock-leak    原型的 mock 字符串不得进入被服务字节（U07-S14 钉住的那一条显式放行）
 *   5. reaudit         按 §1 重算计数 + 逐行判定，写 reaudit.json（S12 的再审计证据）
 *
 * 两种模式：
 *   node tools/acceptance/u09_gate.mjs --static     # 无浏览器：只跑上面 5 项（CI 用）
 *   node tools/acceptance/u09_gate.mjs              # 全门禁：先跑切片脚本，再跑"眼睛那层"
 *                                                   # （u09_shots / u09_motion / u09_keyboard）
 *
 * 用法：
 *   node tools/acceptance/u09_gate.mjs --static
 *   node tools/acceptance/u09_gate.mjs --selftest        # 种 3 个缺陷，逐个必须红
 *   node tools/acceptance/u09_gate.mjs --checklist X --assets Y --shots-root Z --out DIR
 *   node tools/acceptance/u09_gate.mjs --record rec.json --manifest parity.json ...
 *
 * 退出码：0 = 全绿或环境不具备而 SKIP（打印原因）；1 = 有检查红；2 = 用法/前提错误。
 */

import { execFile, execFileSync, spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, statSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { formatBytes, freeBytes, preflight, tmpRoot } from "./tmp_guard.mjs";

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");

// ---------------------------------------------------------------------------
// 常量：允许清单 = 门禁的合同（改它 = 改规格，必须同时改 U09 规格 §4）
// ---------------------------------------------------------------------------

/** 唯一允许未完成的两行；键是理由（打印出来，不许静默长胖）。 */
export const ALLOWED_GAPS = {
  // U05s20 之后为空：清单里最后一行 `todo`（U05-S20）已由 `tools/acceptance/u05_submission.mjs`
  // 的 `from-chat` 段翻成 `done`。这不是"允许清单被关掉"——`no-todo` 仍然对任何新 `todo` 变红。
};

/** `shot:` 的旧式文件名 → gate 的 parity surface。 */
export const SHOT_SURFACES = {
  "u01b/02-newmenu-dark.png": "newmenu",
  "u01c/parity/1440x900/dark/rail": "rail",
  "u02/01-bot-chat.png": "bot-chat",
  "u02/12-repo-bots.png": "repo-bots",
  "u04/01-code.png": "code",
  "u04/02-code-dir.png": "code",
  "u04/05-projects.png": "projects",
  "u04/11-disconnected.png": "disconnected",
  "u05/01-submission.png": "submission",
};

/**
 * 原型的 mock 字符串（U09-S10）。只收**不会与真实数据/产品名混淆**的形态：裸
 * `postel-studio` 是本产品名，不能当 mock；`Builder` 用词边界匹配。
 */
const MOCK_PATTERNS = [
  { id: "candidate-title", text: "t1：候选详情与拒绝理由", why: "原型候选标题（P:1122）" },
  { id: "commit-sha", text: "0b163e0", why: "原型提交号（P:1346）" },
  { id: "memory-budget", text: "12.4 / 64 KiB", why: "原型记忆预算（P:1219）" },
  { id: "run-1", text: "build · chore(release): 0.1.2", why: "原型 Actions 样例行（P:1634）" },
  { id: "run-2", text: "build · docs: 补 README", why: "原型 Actions 样例行（P:1644）" },
  { id: "run-3", text: "build · ci: Trusted Publishing", why: "原型 Actions 样例行（P:1653）" },
  { id: "mock-repo-row", text: 'data-repo="postel-studio"', why: "原型仓库行 fixture（P:1073）" },
  { id: "mock-bot-row", text: 'data-switch="Builder"', why: "原型 Bot 行 fixture（P:1039）" },
  { id: "mock-path", text: "~/code/postel-studio", why: "原型仓库路径 fixture（P:1073/1276）" },
];

/** 被 U07-S14 钉住、以字面量出现在设置「fork 源」的原型字符串。 */
const MOCK_ALLOWLIST = [
  {
    id: "fork-source-literal",
    text: "postel-studio/postel-studio",
    max: 1,
    rows: ["U07-S14"],
    why: "U07-S14 的 bar 逐字钉住设置「fork 源」这行；它不是 mock 行，是冻结的 UI 字面量",
  },
];

/** 占位话术的词表（U09-S09）。 */
const PLACEHOLDER_TOKENS = ["未提供", "TODO", "coming soon", "占位", "未实现", "M5", "lorem", "Lorem"];

/**
 * 显式 allowlist：每条都带裁定引用。窗口 = 命中点前后 180 字符。
 * 规则只放行**已经裁过的语义**（禁用 + M5 标签 / 缺帧的诚实说明），不放行新话术。
 */
const PLACEHOLDER_ALLOWLIST = [
  { id: "m5-ruled-entries", re: /属于 M5/, rows: ["Q12", "Q13", "Q24"],
    why: "禁用条目 + M5 标签（Q12 导入 / Q13 设置 / Q24 导出），不是占位页" },
  { id: "m5-copy", re: /(?:是 M5|M5 落地|（M5）|M5 设计线|（Q13：属于 M5）)/, rows: ["Q13", "Q24"],
    why: "设置/上游/模型/例程的 M5 文案（Q13/Q24 的裁定）" },
  { id: "missing-frame-annotation", re: /（无：[^）]*未提供）/, rows: ["S18", "U04-S45"],
    why: "诚实空态：data-source 写明「无此读帧」，不是「没做」" },
  { id: "missing-frame-note", re: /（D04b 未提供）/, rows: ["D07", "U04-S24"],
    why: "能力说明：该帧 D04b 未提供（honest-empty law），D29 允许" },
];

const ROW_HEADER = /^\|\s*ID\s*\|\s*Surface\s*\|\s*What must be true\s*\|\s*Proof\s*\|\s*Status\s*\|\s*Flag\s*\|\s*$/;
const PROOF_REF = /`(dom|shot|css|run|test):([^`]+)`/g;

// ---------------------------------------------------------------------------
// 参数与工具
// ---------------------------------------------------------------------------

function parseArgs(argv) {
  const options = {
    static: false,
    selftest: false,
    evidence: false,
    checklist: join(REPO_ROOT, "docs", "design", "22-ui-parity-checklist.md"),
    // C13：页面按截面拆成 `web/assets/` 包；目录走内核自己的装配函数取被服务字节。
    assets: join(REPO_ROOT, "src", "postel_studio", "web", "assets"),
    shotsRoot: join(REPO_ROOT, "docs", "design", "shots"),
    // U09b §3：证据默认写到**工作区之外**，跑门禁不改写已提交的树。`--evidence` 才写回
    // `docs/design/shots/u09`（并打印 WROTE 行），`--out` 指到哪儿就写到哪儿。
    outDir: "",
    record: "",
    manifest: "",
    motion: "",
    keyboard: "",
    skipScripts: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const next = () => argv[++i] ?? "";
    if (arg === "--static") options.static = true;
    else if (arg === "--selftest") options.selftest = true;
    else if (arg === "--skip-scripts") options.skipScripts = true;
    else if (arg === "--evidence") options.evidence = true;
    else if (arg === "--checklist") options.checklist = resolve(next());
    else if (arg === "--assets") options.assets = resolve(next());
    else if (arg === "--shots-root") options.shotsRoot = resolve(next());
    else if (arg === "--out") options.outDir = resolve(next());
    else if (arg === "--record") options.record = resolve(next());
    else if (arg === "--manifest") options.manifest = resolve(next());
    else if (arg === "--motion") options.motion = resolve(next());
    else if (arg === "--keyboard") options.keyboard = resolve(next());
    else if (arg === "--help" || arg === "-h") {
      process.stdout.write(
        "用法：node tools/acceptance/u09_gate.mjs [--static] [--selftest] [--evidence] "
        + "[--checklist F] [--assets F] [--shots-root D] [--out D] "
        + "[--record F] [--manifest F] [--motion F] [--keyboard F] [--skip-scripts]\n");
      process.exit(0);
    } else {
      process.stderr.write(`未知参数：${arg}\n`);
      process.exit(2);
    }
  }
  if (options.evidence) options.outDir = join(REPO_ROOT, "docs", "design", "shots", "u09");
  if (!options.outDir) {
    // 自动临时目录：成功退出自动删（失败保留现场）。--out / --evidence 指定的目录不动。
    options.outDir = tmpRoot("postel-u09-gate-out-");
    options.outDirAuto = true;
  }
  return options;
}

const stripTicks = (cell) => cell.replace(/`/g, "").trim();
const splitRow = (line) => line.split("|").slice(1, -1).map((cell) => cell.trim());
const isTableLine = (line) => line.trim().startsWith("|");
const isSeparator = (cells) => cells.every((cell) => /^:?-{2,}:?$/.test(cell));

function parseProof(cell) {
  const refs = [];
  for (const match of cell.matchAll(PROOF_REF)) {
    const kind = match[1];
    const target = match[2].trim();
    const hash = target.indexOf("#");
    refs.push({
      raw: `${kind}:${target}`,
      kind,
      target,
      script: hash >= 0 ? target.slice(0, hash) : target,
      label: hash >= 0 ? target.slice(hash + 1) : "",
    });
  }
  return refs;
}

/** 解析 §4–§13 的六列行表 + §1 汇总。返回 rows / summary。 */
export function parseChecklist(text) {
  const lines = text.split("\n");

  // ---- §1 汇总表 ----
  const summary = [];
  const s1 = lines.findIndex((line) => /^##\s+1\./.test(line));
  const s2 = lines.findIndex((line) => /^##\s+2\./.test(line));
  if (s1 >= 0 && s2 > s1) {
    for (let i = s1; i < s2; i += 1) {
      if (!isTableLine(lines[i])) continue;
      summary.push({ index: i + 1, cells: splitRow(lines[i]) });
    }
  }

  // ---- §4–§13 行表 ----
  const rows = [];
  let slice = null;
  for (let i = 0; i < lines.length; i += 1) {
    const heading = /^##\s+(\d+)\.\s+(.*)$/.exec(lines[i]);
    if (heading) {
      const found = /\bU(\d{2}[a-z]?)\b/.exec(heading[2]);
      slice = found ? `U${found[1]}` : null;
      continue;
    }
    if (!ROW_HEADER.test(lines[i].trim())) continue;
    for (let j = i + 2; j < lines.length && isTableLine(lines[j]); j += 1) {
      const cells = splitRow(lines[j]);
      if (cells.length !== 6) continue;
      const [id, surface, what, proof, status, flag] = cells;
      rows.push({
        line: j + 1,
        slice,
        id,
        surface,
        what,
        proof,
        status,
        flag,
        refs: parseProof(proof),
      });
    }
  }
  return { lines, summary, rows };
}

/** 从 `assets.py` 取出被服务的 `INDEX_HTML` 字符串（不是整份 .py）。 */
export function servedHtml(assetsText) {
  const match = /INDEX_HTML\s*:\s*Final\s*=\s*"""([\s\S]*?)"""/.exec(assetsText);
  return match ? match[1] : null;
}

/**
 * 被服务的页面字节。C13 之后 `assets` 有三种形态：
 * - 目录（现树 `web/assets/`）→ 问内核的装配函数（`sections.INDEX_HTML`），不在这里重写拼装；
 * - `.html`（种子往被服务字节里塞话术用）；
 * - `.py`（C13 之前的单文件形态；保留给旧树与夹具）。
 */
export function loadServedHtml(assetsPath) {
  if (!existsSync(assetsPath)) return null;
  const info = statSync(assetsPath);
  if (info.isDirectory()) {
    // 从**给的**包路径反推 `src/`：反向注入会把 assets 指到 `src/` 的副本，这里必须跟着走，
    // 否则读的是原树，注入永远"绿"（T30 的同一类坑）。
    const sourceRoot = dirname(dirname(dirname(assetsPath)));
    const venv = join(dirname(sourceRoot), ".venv", "bin", "python");
    const python = existsSync(venv) ? venv : "python3";
    return execFileSync(
      python,
      ["-c", "import sys; from postel_studio.web.assets import INDEX_HTML; sys.stdout.write(INDEX_HTML)"],
      {
        cwd: dirname(sourceRoot),
        env: { ...process.env, PYTHONPATH: sourceRoot, PYTHONDONTWRITEBYTECODE: "1" },
        encoding: "utf8",
        maxBuffer: 64 * 1024 * 1024,
      },
    );
  }
  if (assetsPath.endsWith(".html")) return readFileSync(assetsPath, "utf8");
  return servedHtml(readFileSync(assetsPath, "utf8"));
}

/** 去掉 HTML/CSS/JS 注释（保留下载到浏览器的可见文本与 JS 字符串）。 */
export function stripComments(html) {
  return html
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/^\s*\/\/.*$/gm, "");
}

/**
 * 占位话术只扫「用户能看到的文本 + 会变成 UI 的字符串」：
 *   - 可见文本（标签剥掉后的 text node）与 `<script>` 里的 JS 字符串；
 *   - `title / aria-label / placeholder / alt / data-source / data-empty` 的属性值。
 * 这样 SVG 的 path `d="…M5.5 4h5…"` 不会被当成 M5（U09-S09 的第一版就踩过）。
 */
export function placeholderCorpus(html) {
  const stripped = stripComments(html);
  const attrs = [];
  for (const match of stripped.matchAll(
    /\b(?:title|aria-label|placeholder|alt|data-source|data-empty)="([^"]*)"/g)) {
    attrs.push(match[1]);
  }
  // 可见的 M5 标签是 `<span class="m5">M5</span>`：整块摘掉（它是裁定过的标签，不是话术）。
  const withoutTags = stripped
    .replace(/<span[^>]*class="[^"]*\bm5\b[^"]*"[^>]*>\s*M5\s*<\/span>/g, "")
    .replace(/<[^>]+>/g, "\n");
  return `${withoutTags}\n${attrs.join("\n")}`;
}

function sha256(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}

// ---------------------------------------------------------------------------
// artefact 解析
// ---------------------------------------------------------------------------

const SCRIPT_KINDS = new Set(["dom", "run", "css"]);

function scriptPath(target) {
  if (target.startsWith("scripts/")) return join(REPO_ROOT, target);
  if (target.includes("/")) return join(REPO_ROOT, target);
  return join(HERE, target);
}

function labelInSource(source, label) {
  if (!label) return true;
  const variants = labelVariants(label);
  if (variants.some((variant) => source.includes(variant))) return true;
  // 有些 label 是运行时拼的（`U05-S10 ...` 里带 '/'）——退一步按"词边界"再找一次。
  return variants.some((variant) =>
    new RegExp(`(^|[^A-Za-z0-9_-])${variant.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([^A-Za-z0-9_-]|$)`).test(source));
}

/**
 * 清单里的 proof 常用行号前缀（`U01b-S02`），而脚本打印的是短标签（`S02 …`）。
 * 两种都算：`U01b-S02` → `U01b-S02` 与 `S02`。
 */
export function labelVariants(label) {
  const variants = [label];
  const match = /^U\d{2}[a-z]?-(S\d{2}|T\d{2})$/.exec(label);
  if (match) variants.push(match[1]);
  return variants;
}

function labelInRecord(record, label) {
  if (!label) return true;
  if (!record) return false;
  const variants = labelVariants(label);
  return record.labels.some((text) =>
    variants.some((variant) =>
      text === variant
      || text.startsWith(`${variant} `)
      || text.includes(variant)));
}

/** 失败行最多引多少条：够定位"哪个脚本、哪条断言"，不把门禁输出淹掉。 */
const MAX_FAILURE_LINES = 8;

/**
 * 一个红了的内层脚本，到底红在哪？（U09b §1）
 *
 * 旧输出只有 `u09_all.mjs 这次是红的（exit 1）`——27 个脚本里谁红的、哪条 `CHECK ✗`，
 * 读完这句一个都不知道，只能整轮重跑。现在把 run-record 里的 `failedLines`（u09_all 已经
 * 抓到的 `SCRIPT ✗ …` / `CHECK ✗ …` / `TIMEOUT …`）与 `all-scripts.json` 里的
 * `firstFailLine` 一起引出来，最多 8 条；连 `CHECK ✗` 都没有（崩溃/超时）时退到 stderr/tail。
 */
function describeRunFailure(run) {
  const lines = [];
  if (Array.isArray(run.failedScripts)) {
    for (const item of run.failedScripts) {
      lines.push(`${item.script} → ${item.firstFailLine || `exit ${item.exit}`}`);
    }
  }
  // `failedScripts` 的第一条失败行就是 `failedLines` 的第一条；别把同一句引两遍。
  for (const line of run.failedLines ?? []) {
    const text = String(line).trim();
    if (text && !lines.some((existing) => existing.includes(text))) lines.push(text);
  }
  const unique = [...new Set(lines.map((line) => String(line).trim()).filter(Boolean))];
  const parts = [`exit ${run.exitCode}`, `${run.failedChecks ?? 0} 条 CHECK ✗`];
  if (run.seconds) parts.push(`${run.seconds}s`);
  let text = parts.join("，");
  if (unique.length === 0) {
    // 崩溃/超时：优先"带消息的那一行"，不要栈顶（`at wrappedFn (node:internal/errors:537:14)`
    // 什么也说明不了——U09b 的诊断就栽在这上面）。
    const raw = [run.stderrTail, run.tail].filter(Boolean).join("\n");
    const lines = raw.split("\n").map((line) => line.trim())
      .filter((line) => line && !/^at\s/.test(line) && !line.includes("node:internal"));
    const hint = lines.find((line) => /(EDQUOT|Disk quota exceeded|Unknown system error|STATE_ROOT_UNAVAILABLE|Error)/i.test(line));
    const fallback = (hint || lines.at(-1) || "").slice(0, 400);
    return fallback ? `${text}；没有 CHECK ✗ 行，消息：${fallback}` : text;
  }
  const shown = unique.slice(0, MAX_FAILURE_LINES);
  text += `：${shown.join("；")}`;
  if (unique.length > shown.length) text += `（另有 ${unique.length - shown.length} 条，见 all-scripts.json）`;
  return text;
}

/**
 * 解析一条 artefact。
 * ctx: { record, manifest, shotsRoot, staticMode }
 * 返回 { ok, detail }。
 */
export function resolveRef(ref, ctx) {
  const { record, manifest } = ctx;
  if (ref.kind === "test") {
    // 两种写法都认：`tests/x.py::test_y` 与 `tests/x.py#test_y`（§0.1 的 proof 词表用 #）。
    const separator = ref.target.includes("::") ? "::" : "#";
    const [file, name] = ref.target.split(separator);
    const path = join(REPO_ROOT, file);
    if (!existsSync(path)) return { ok: false, detail: `测试文件不存在：${file}` };
    if (name) {
      const source = readFileSync(path, "utf8");
      const found = new RegExp(`def\\s+${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\(`).test(source);
      if (!found) return { ok: false, detail: `${file} 里没有 def ${name}` };
      return { ok: true, detail: `${file}::${name}` };
    }
    return { ok: true, detail: file };
  }

  if (ref.kind === "shot") {
    const target = ref.target;
    const canonical = /^\d+x\d+\/[a-z]+\/[a-z0-9-]+$/.test(target);
    if (canonical) {
      const path = join(ctx.shotsRoot, "parity", `${target}.png`);
      if (!existsSync(path)) return { ok: false, detail: `缺少 parity 截图：${path}` };
      if (ctx.staticMode || !manifest) return { ok: true, detail: path };
      const [viewport, theme, surface] = target.split("/");
      const shot = (manifest.cases || []).find((item) =>
        item.viewport === viewport && item.theme === theme && item.surface === surface);
      if (!shot) return { ok: false, detail: `parity.json 没有 ${target} 的 case` };
      if (!(shot.ratio <= manifest.threshold)) {
        return { ok: false, detail: `${target} 差异 ${(shot.ratio * 100).toFixed(3)}% > 阈值` };
      }
      return { ok: true, detail: `${path}（${(shot.ratio * 100).toFixed(3)}%）` };
    }
    const path = join(ctx.shotsRoot, target);
    if (!existsSync(path)) return { ok: false, detail: `缺少截图：${path}` };
    const surface = SHOT_SURFACES[target];
    if (surface && manifest) {
      const cases = (manifest.cases || []).filter((item) => item.surface === surface);
      if (cases.length === 0) return { ok: false, detail: `parity.json 没有 surface ${surface} 的 case` };
      const worst = Math.max(...cases.map((item) => item.ratio));
      if (!(worst <= manifest.threshold)) {
        return { ok: false, detail: `${surface} 最差差异 ${(worst * 100).toFixed(3)}% > 阈值` };
      }
    }
    if (statSync(path).isDirectory()) {
      for (const file of ["prototype.png", "shipped.png", "diff.png"]) {
        if (!existsSync(join(path, file))) return { ok: false, detail: `${path} 缺 ${file}` };
      }
    }
    return { ok: true, detail: path };
  }

  if (SCRIPT_KINDS.has(ref.kind)) {
    if (ref.script.startsWith("scripts/check.sh")) {
      const path = join(REPO_ROOT, "scripts", "check.sh");
      if (!existsSync(path)) return { ok: false, detail: "scripts/check.sh 不存在" };
      const source = readFileSync(path, "utf8");
      const command = ref.target.split(/\s+/)[1] ?? "";
      if (!command) return { ok: false, detail: "check.sh 的 proof 没写子命令" };
      const hasCase = new RegExp(`(^|\\n)\\s*(?:[a-z]+\\|)*${command.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:\\|[a-z]+)*\\)`).test(source);
      if (!hasCase) return { ok: false, detail: `check.sh 没有 ${command}) 目标` };
      return { ok: true, detail: `check.sh ${command}` };
    }
    const path = scriptPath(ref.script);
    if (!existsSync(path)) return { ok: false, detail: `脚本不存在：${ref.script}` };
    // 门禁自己的 proof：`run:u09_gate.mjs#no-todo` 是"这次运行正在执行的检查"。
    // 它不可能出现在 run-record 里（会递归），所以按源码里的检查名解析。
    if (ref.script === "u09_gate.mjs") {
      const source = readFileSync(path, "utf8");
      if (!labelInSource(source, ref.label)) {
        return { ok: false, detail: `u09_gate.mjs 里没有检查「${ref.label}」` };
      }
      return { ok: true, detail: `u09_gate.mjs#${ref.label}（本次运行）` };
    }
    if (record) {
      const run = record.scripts?.find((item) => item.name === ref.script);
      if (!run) return { ok: false, detail: `本次 run-record 没跑 ${ref.script}` };
      if (run.missing) return { ok: false, detail: `${ref.script} 缺失` };
      if (run.exitCode !== 0 || run.failedChecks > 0) {
        return { ok: false, detail: `${ref.script} 这次是红的（${describeRunFailure(run)}）` };
      }
      if (run.skipped && run.checks === 0) {
        return { ok: false, detail: `${ref.script} 这次跳过了：${run.skipped}` };
      }
      if (!labelInRecord(run, ref.label)) {
        return { ok: false, detail: `${ref.script} 没有打印 label「${ref.label}」` };
      }
      return { ok: true, detail: `${ref.script}#${ref.label || "(whole script)"}` };
    }
    const source = readFileSync(path, "utf8");
    if (!labelInSource(source, ref.label)) {
      return { ok: false, detail: `${ref.script} 源码里找不到 label「${ref.label}」` };
    }
    return { ok: true, detail: `${ref.script}#${ref.label || "(whole script)"}（静态解析）` };
  }
  return { ok: false, detail: `未知 proof 前缀：${ref.kind}` };
}

// ---------------------------------------------------------------------------
// 五项静态检查
// ---------------------------------------------------------------------------

function checkNoTodo(doc) {
  const problems = [];
  const unfinished = doc.rows.filter((row) => row.status === "todo");
  for (const row of unfinished) {
    if (!(row.id in ALLOWED_GAPS)) {
      problems.push(`${row.id} 未完成（第 ${row.line} 行）：不在允许清单里`);
    }
  }
  for (const [id, why] of Object.entries(ALLOWED_GAPS)) {
    const row = doc.rows.find((item) => item.id === id);
    if (!row) problems.push(`允许清单里的 ${id} 在清单里不存在（清单被改坏了）`);
    else if (row.status !== "todo") {
      problems.push(`${id} 是允许的 gap，但状态是 ${row.status}——它要等 artefact 真正存在才能翻`);
    }
  }
  for (const row of doc.rows) {
    if (row.status !== "n/a") continue;
    if (!row.flag.trim()) problems.push(`${row.id} 是 n/a 但 Flag 里没有写理由（第 ${row.line} 行）`);
  }
  return {
    name: "no-todo",
    ok: problems.length === 0,
    summary: `${doc.rows.length} 行：${doc.rows.filter((r) => r.status === "done").length} done / `
      + `${unfinished.length} todo / ${doc.rows.filter((r) => r.status === "n/a").length} n/a`,
    problems,
  };
}

function checkArtefactProof(doc, ctx) {
  const problems = [];
  const resolved = [];
  for (const row of doc.rows) {
    if (row.refs.length === 0) {
      problems.push(`${row.id} 没有可解析的 proof（第 ${row.line} 行）`);
      continue;
    }
    const results = row.refs.map((ref) => ({ ref, ...resolveRef(ref, ctx) }));
    const allOk = results.every((item) => item.ok);
    const anyOk = results.some((item) => item.ok);
    if (row.status === "done" && !allOk) {
      const bad = results.filter((item) => !item.ok)
        .map((item) => `${item.ref.raw} → ${item.detail}`).join("；");
      problems.push(`${row.id} 是 done，但 artefact 解析不了：${bad}`);
    }
    if (row.status === "todo" && !(row.id in ALLOWED_GAPS) && anyOk) {
      problems.push(`${row.id} 是 todo，但 artefact 已经能解析——状态与事实不符（应翻 done）`);
    }
    if (row.status === "todo" && row.id in ALLOWED_GAPS && anyOk) {
      // gap 行的 proof 往往断言"这里的诚实形态"，不是"功能存在"；打印而不判红。
      process.stdout.write(`GAP-PROOF ${row.id}：${row.refs.map((ref) => ref.raw).join("; ")}\n`);
    }
    resolved.push({ id: row.id, status: row.status, ok: allOk, refs: results });
  }
  const done = doc.rows.filter((row) => row.status === "done").length;
  const unresolved = resolved.filter((item) => !item.ok).length;
  return {
    name: "artefact-proof",
    ok: problems.length === 0,
    summary: `${done} 个 done 行的 artefact 全部可解析（${unresolved} 行有未解析项）`,
    problems,
    resolved,
  };
}

function checkNoPlaceholders(html) {
  const problems = [];
  const hits = [];
  if (html === null) {
    return { name: "no-placeholders", ok: false, summary: "取不到被服务的 INDEX_HTML", problems: ["assets.py 里没有 INDEX_HTML"] };
  }
  const text = placeholderCorpus(html);
  for (const token of PLACEHOLDER_TOKENS) {
    const re = new RegExp(token.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g");
    for (const match of text.matchAll(re)) {
      const window = text.slice(Math.max(0, match.index - 180), match.index + 180);
      const allowed = PLACEHOLDER_ALLOWLIST.find((entry) => entry.re.test(window));
      hits.push({ token, index: match.index, allowed: allowed ? allowed.id : null });
      if (!allowed) {
        problems.push(`占位话术「${token}」没有被 allowlist 放行：…${window.replace(/\s+/g, " ").slice(0, 140)}…`);
      }
    }
  }
  return {
    name: "no-placeholders",
    ok: problems.length === 0,
    summary: `${hits.length} 处命中全部在显式 allowlist 里（${PLACEHOLDER_ALLOWLIST.length} 条规则）`,
    problems,
    hits,
  };
}

function checkNoMockLeak(html) {
  const problems = [];
  const hits = [];
  if (html === null) {
    return { name: "no-mock-leak", ok: false, summary: "取不到被服务的 INDEX_HTML", problems: ["assets.py 里没有 INDEX_HTML"] };
  }
  for (const pattern of MOCK_PATTERNS) {
    if (html.includes(pattern.text)) {
      problems.push(`mock 字符串「${pattern.text}」出现在被服务字节里（${pattern.why}）`);
      hits.push({ id: pattern.id, count: 1 });
    }
  }
  const allow = MOCK_ALLOWLIST[0];
  const occurrences = html.split(allow.text).length - 1;
  if (occurrences > allow.max) {
    problems.push(`「${allow.text}」出现 ${occurrences} 次，allowlist 只放行 ${allow.max} 次（${allow.why}）`);
  }
  return {
    name: "no-mock-leak",
    ok: problems.length === 0,
    summary: `${MOCK_PATTERNS.length} 个 mock 形态 0 命中；1 条显式放行（${allow.text} × ${occurrences}）`,
    problems,
    hits,
  };
}

function checkTarget() {
  const path = join(REPO_ROOT, "scripts", "check.sh");
  const problems = [];
  if (!existsSync(path)) {
    return { name: "target", ok: false, summary: "scripts/check.sh 不存在", problems: ["缺少 check.sh"] };
  }
  const source = readFileSync(path, "utf8");
  if (!/(^|\n)\s*parity\)/.test(source)) {
    problems.push("check.sh 没有 parity) 目标（U09-S11：opt-in 门禁）");
  }
  if (/run_fast\s*\(\)\s*\{[\s\S]*?\n\}/.test(source)) {
    const fastBody = /run_fast\s*\(\)\s*\{([\s\S]*?)\n\}/.exec(source)[1];
    if (/parity/.test(fastBody)) problems.push("run_fast 里调用了 parity（浏览器门禁不许进 fast/all）");
  }
  const allBody = /(^|\n)\s*all\)([\s\S]*?);;/m.exec(source);
  if (allBody && /parity/.test(allBody[2])) {
    problems.push("all) 里调用了 parity（必须显式 opt-in，不能拖慢每个 check.sh all）");
  }
  if (!/gate_parity\s*\(\)\s*\{[\s\S]*?SKIP/.test(source)) {
    problems.push("parity 目标没有 SKIP 分支（缺 Chrome/puppeteer 时要打印原因并以 0 退出）");
  }
  return {
    name: "target",
    ok: problems.length === 0,
    summary: "check.sh 有 parity 目标，且不在 fast/all 里",
    problems,
  };
}

function parseSummaryCounts(doc) {
  const table = doc.summary;
  if (table.length === 0) return null;
  const header = table[0].cells;
  const columns = {
    rows: header.findIndex((cell) => /^Rows$/.test(stripTicks(cell))),
    todo: header.findIndex((cell) => /todo/.test(cell)),
    done: header.findIndex((cell) => /done/.test(cell)),
  };
  for (const line of table.slice(2)) {
    if (stripTicks(line.cells[0]).replace(/\*/g, "") !== "Total") continue;
    const number = (key) => Number(String(line.cells[columns[key]] ?? "").replace(/[*`]/g, "").trim());
    return { rows: number("rows"), todo: number("todo"), done: number("done") };
  }
  return null;
}

function checkReaudit(doc, artefact) {
  const problems = [];
  const actual = {
    rows: doc.rows.length,
    done: doc.rows.filter((row) => row.status === "done").length,
    todo: doc.rows.filter((row) => row.status === "todo").length,
    na: doc.rows.filter((row) => row.status === "n/a").length,
  };
  const claimed = parseSummaryCounts(doc);
  if (!claimed) problems.push("§1 汇总表里找不到 Total 行（计数无从复算）");
  else {
    for (const key of ["rows", "done", "todo"]) {
      if (claimed[key] !== actual[key]) {
        problems.push(`§1 Total 的 ${key}=${claimed[key]}，表格实际 ${actual[key]}`);
      }
    }
  }
  for (const [id, why] of Object.entries(ALLOWED_GAPS)) {
    const row = doc.rows.find((item) => item.id === id);
    if (!row) problems.push(`允许 gap ${id} 不在清单里`);
    else if (row.status !== "todo") problems.push(`gap ${id} 不再是 todo（${why}）`);
  }
  const demoted = artefact.resolved.filter((item) => item.status === "done" && !item.ok);
  for (const item of demoted) {
    // 降级理由要带上"哪一条 artefact、为什么解析不了"，否则读者只有一句"应降为 todo"。
    const bad = item.refs.filter((ref) => !ref.ok)
      .map((ref) => `${ref.ref.raw} → ${ref.detail}`).join("；");
    problems.push(`${item.id}：artefact 不再解析 → 应降为 todo（${bad}）`);
  }
  return {
    name: "reaudit",
    ok: problems.length === 0,
    summary: `${actual.rows} 行 = ${actual.done} done / ${actual.todo} todo / ${actual.na} n/a；`
      + `允许清单 ${Object.keys(ALLOWED_GAPS).length} 条（均须仍是 todo）；`
      + `${demoted.length} 行需要降级`,
    problems,
    actual,
    claimed,
  };
}

// ---------------------------------------------------------------------------
// 运行（静态 / 全量 / selftest）
// ---------------------------------------------------------------------------

function loadJson(path) {
  if (!path || !existsSync(path)) return null;
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return null;
  }
}

/** `--evidence` 跑完，仓库里到底有多少证据文件被这次运行改了（U09b §3 的 WROTE 行）。 */
async function changedEvidenceFiles() {
  try {
    const { stdout } = await execFileP(
      "git", ["status", "--porcelain", "--", "docs/design/shots"], { cwd: REPO_ROOT },
    );
    return stdout.split("\n").filter((line) => line.trim()).length;
  } catch {
    return null;
  }
}

async function runGate(options) {
  // U09b §4：盘满会伪装成竞态（EDQUOT 让脚本 0.1s 就 exit 1、checks=0）。开跑前先证明盘还在。
  const guard = preflight({ label: options.static ? "U09 静态门禁" : "U09 门禁" });
  process.stdout.write(`${guard.line}\n`);
  if (!guard.ok) {
    if (options.outDirAuto) await rm(options.outDir, { recursive: true, force: true });
    process.stdout.write("❌ 临时盘不可用，本次没有跑任何检查（不是竞态，先清盘）\n");
    return 2;
  }
  const checklistText = readFileSync(options.checklist, "utf8");
  const doc = parseChecklist(checklistText);
  if (doc.rows.length === 0) {
    process.stderr.write(`清单里解析不到任何行：${options.checklist}\n`);
    return 2;
  }
  const html = loadServedHtml(options.assets);
  // 静态模式（CI，无浏览器）没有本次 parity 结果：只按文件存在性解析 shot:，
  // 不读旧 manifest（旧 manifest 可能是上一次 --only 的部分结果）。
  const manifest = options.static
    ? null
    : (loadJson(options.manifest) ?? loadJson(join(options.outDir, "parity.json")));
  const record = loadJson(options.record);
  const ctx = {
    staticMode: options.static,
    record,
    manifest,
    shotsRoot: options.shotsRoot,
  };

  const results = [];
  results.push(checkNoTodo(doc));
  const artefact = checkArtefactProof(doc, ctx);
  results.push(artefact);
  results.push(checkNoPlaceholders(html));
  results.push(checkNoMockLeak(html));
  results.push(checkReaudit(doc, artefact));
  if (!options.static) {
    results.push(checkTarget());
    const motion = loadJson(options.motion ?? join(options.outDir, "motion.json"));
    const keyboard = loadJson(options.keyboard ?? join(options.outDir, "keyboard.json"));
    results.push({
      name: "reduced",
      ok: Boolean(motion && motion.ok),
      summary: motion ? motion.summary : "缺少 motion.json（u09_motion.mjs 未跑）",
      problems: motion && motion.ok ? [] : [motion ? motion.summary : "u09_motion.mjs 没有产出 motion.json"],
    });
    results.push({
      name: "keyboard",
      ok: Boolean(keyboard && keyboard.ok),
      summary: keyboard ? keyboard.summary : "缺少 keyboard.json（u09_keyboard.mjs 未跑）",
      problems: keyboard && keyboard.ok ? [] : [keyboard ? keyboard.summary : "u09_keyboard.mjs 没有产出 keyboard.json"],
    });
  }

  // 截图门禁（S05/S06）：只在全量模式检查（静态模式没有 manifest）。
  if (!options.static) {
    results.push(checkShots(doc, manifest, options));
  }

  let failed = 0;
  const report = { generatedAt: new Date().toISOString(), mode: options.static ? "static" : "full",
    checklist: options.checklist, results: [] };
  for (const result of results) {
    const mark = result.ok ? "✓" : "✗";
    process.stdout.write(`CHECK ${mark} ${result.name}  ${result.summary}\n`);
    for (const problem of result.problems ?? []) process.stdout.write(`  - ${problem}\n`);
    if (!result.ok) {
      failed += 1;
      if (process.env.GITHUB_ACTIONS === "true") {
        const detail = (result.problems ?? [])[0] ?? result.summary;
        process.stdout.write(`::error title=U09 ${result.name}::${String(detail).slice(0, 300)}\n`);
      }
    }
    report.results.push({ name: result.name, ok: result.ok, summary: result.summary,
      problems: result.problems ?? [] });
  }

  // 允许清单必须每次打印（U09-S03 的"不许静默长胖"）。
  for (const [id, why] of Object.entries(ALLOWED_GAPS)) {
    process.stdout.write(`ALLOWED-GAPS ${id} (${why})\n`);
  }

  await mkdir(options.outDir, { recursive: true });
  const out = join(options.outDir, "reaudit.json");
  const reaudit = {
    generatedAt: report.generatedAt,
    rows: doc.rows.map((row) => {
      const evidence = artefact.resolved.find((item) => item.id === row.id);
      return {
        id: row.id,
        slice: row.slice,
        status: row.status,
        ok: Boolean(evidence && evidence.ok),
        artefacts: (evidence?.refs ?? []).map((item) => ({
          ref: item.ref.raw, ok: item.ok, detail: item.detail,
        })),
      };
    }),
  };
  await writeFile(out, JSON.stringify(reaudit, null, 2), "utf8");
  await writeFile(join(options.outDir, "gate-report.json"), JSON.stringify(report, null, 2), "utf8");
  process.stdout.write(`\nREAUDIT ${out}（${doc.rows.length} 行）\n`);
  // U09b §3：一次门禁运行要么**说清**它没有写工作区，要么说清它写了多少。
  // 静默改写已提交的截图纸是错的（下一次 `git status` 说不清谁改了什么）。
  if (options.evidence) {
    const changed = await changedEvidenceFiles();
    process.stdout.write(
      `WROTE ${options.outDir}（docs/design/shots 有 ${changed === null ? "?" : changed} 个文件变化：`
      + "证据已刷新，需要一起提交）\n",
    );
  } else {
    process.stdout.write(
      `ARTEFACTS ${options.outDir}（工作区外，本次没有写仓库；`
      + (options.outDirAuto ? "成功退出会自动清理，失败保留现场；" : "")
      + "刷新已提交的证据用 `--evidence`）\n",
    );
  }
  if (failed > 0) {
    process.stdout.write(`\n❌ U09 门禁未通过：${failed} 项红（共 ${results.length} 项）\n`);
    return 1;
  }
  process.stdout.write(`\n✅ U09 门禁全绿：${results.length} 项检查\n`);
  return 0;
}

/** S05/S06：每个 shot: 行都要有 parity case；每个 case 的差异 ≤ 阈值。 */
function checkShots(doc, manifest, options) {
  const problems = [];
  if (!manifest) {
    return { name: "shots", ok: false, summary: "缺少 parity.json（u09_shots.mjs 未跑）",
      problems: ["u09_shots.mjs 没有产出 parity.json"] };
  }
  if (manifest.threshold !== 0.005) {
    problems.push(`parity.json 的阈值是 ${manifest.threshold}，U09-S06 要求 0.005`);
  }
  const bySurface = new Map();
  for (const item of manifest.cases ?? []) {
    if (!bySurface.has(item.surface)) bySurface.set(item.surface, []);
    bySurface.get(item.surface).push(item);
  }
  const shotRows = doc.rows.filter((row) => row.refs.some((ref) => ref.kind === "shot"));
  for (const row of shotRows) {
    for (const ref of row.refs.filter((item) => item.kind === "shot")) {
      const target = ref.target;
      const canonical = /^\d+x\d+\/[a-z]+\/[a-z0-9-]+$/.test(target);
      const surface = canonical ? target.split("/")[2] : SHOT_SURFACES[target];
      if (!surface) {
        problems.push(`${row.id} 的 shot 图 ${target} 没有映射到 parity surface`);
        continue;
      }
      const cases = bySurface.get(surface) ?? [];
      if (cases.length === 0) {
        problems.push(`${row.id} 的 surface ${surface} 没有 parity case`);
        continue;
      }
      const viewports = new Set(cases.map((item) => item.viewport));
      for (const viewport of ["1440x900", "1280x800"]) {
        if (!viewports.has(viewport)) problems.push(`${row.id}（${surface}）缺 ${viewport} 的 parity case`);
      }
      const themes = new Set(cases.map((item) => item.theme));
      for (const theme of ["dark", "light"]) {
        if (!themes.has(theme)) problems.push(`${row.id}（${surface}）缺 ${theme} 主题的 parity case（U09-S05）`);
      }
      if (!cases.every((item) => item.ok && item.ratio <= manifest.threshold)) {
        const bad = cases.filter((item) => !item.ok || item.ratio > manifest.threshold)
          .map((item) => `${item.viewport}/${item.theme} ${(item.ratio * 100).toFixed(3)}%`);
        problems.push(`${row.id}（${surface}）超出阈值：${bad.join(", ")}`);
      }
      if (cases.some((item) => !(item.textMaskPixels > 0))) {
        problems.push(`${row.id}（${surface}）没有文字蒙版（S06 的 "text-region" 证据缺失）`);
      }
    }
  }
  const worst = Math.max(0, ...(manifest.cases ?? []).map((item) => item.ratio));
  return {
    name: "shots",
    ok: problems.length === 0,
    summary: `${shotRows.length} 个 shot 行 / ${bySurface.size} 个 surface / `
      + `${(manifest.cases ?? []).length} 张截图；最差 ${(worst * 100).toFixed(3)}% ≤ 0.5%`,
    problems,
  };
}

// ---------------------------------------------------------------------------
// selftest：种三个缺陷，逐个必须红
// ---------------------------------------------------------------------------

async function runStatic(options) {
  const code = await runGate({ ...options, static: true });
  return code;
}

async function selfTest(baseOptions) {
  const work = await mkdtemp(join(tmpdir(), "postel-u09-selftest-"));
  const seeds = [];
  const baseChecklist = readFileSync(baseOptions.checklist, "utf8");
  const baseAssets = loadServedHtml(baseOptions.assets);

  // G1：todo 行翻成 done，但 artefact 仍不可解析（U05-S20 的 `#from-chat` 标签不存在）。
  {
    const dir = join(work, "g1");
    await mkdir(dir, { recursive: true });
    const start = baseChecklist.indexOf("| U05-S20 |");
    if (start < 0) throw new Error("selftest G1 找不到 U05-S20 行");
    const end = baseChecklist.indexOf("\n", start);
    const row = baseChecklist.slice(start, end);
    const flippedRow = row.replace("| todo |", "| done |");
    const text = baseChecklist.slice(0, start) + flippedRow + baseChecklist.slice(end);
    if (text === baseChecklist) throw new Error("selftest G1 的锚点没命中（清单被改过？）");
    const path = join(dir, "checklist.md");
    await writeFile(path, text, "utf8");
    seeds.push({ id: "G1-row-done-no-artefact", expect: "artefact-proof",
      options: { ...baseOptions, checklist: path, outDir: join(dir, "out") } });
  }

  // G2：删掉一个 shot artefact。
  {
    const dir = join(work, "g2");
    await mkdir(dir, { recursive: true });
    await cp(baseOptions.shotsRoot, join(dir, "shots"), { recursive: true });
    const target = join(dir, "shots", "u02", "01-bot-chat.png");
    if (!existsSync(target)) throw new Error("selftest G2 找不到 u02/01-bot-chat.png");
    await rm(target);
    seeds.push({ id: "G2-artefact-deleted", expect: "artefact-proof",
      options: { ...baseOptions, shotsRoot: join(dir, "shots"), outDir: join(dir, "out") } });
  }

  // G3：把原型 mock 字符串塞进被服务字节。
  {
    const dir = join(work, "g3");
    await mkdir(dir, { recursive: true });
    if (baseAssets === null) throw new Error("selftest G3 取不到被服务的页面");
    const text = baseAssets.replace(
      "<title>Postel Studio · 连接状态</title>",
      "<title>Postel Studio · 连接状态 build · chore(release): 0.1.2</title>",
    );
    if (text === baseAssets) throw new Error("selftest G3 的锚点没命中（页面标题被改过？）");
    const path = join(dir, "assets.html");
    await writeFile(path, text, "utf8");
    seeds.push({ id: "G3-mock-string-in-served-bytes", expect: "no-mock-leak",
      options: { ...baseOptions, assets: path, outDir: join(dir, "out") } });
  }

  let failed = 0;
  for (const seed of seeds) {
    process.stdout.write(`\n=== SEED ${seed.id} → 期望 ${seed.expect} 红 ===\n`);
    const code = await runStatic({ ...seed.options, checklist: seed.options.checklist,
      assets: seed.options.assets, shotsRoot: seed.options.shotsRoot });
    const report = loadJson(join(seed.options.outDir, "gate-report.json"));
    const target = report?.results?.find((item) => item.name === seed.expect);
    const ok = code !== 0 && target && target.ok === false;
    process.stdout.write(`SEED ${ok ? "✓" : "✗"} ${seed.id}：`
      + (ok ? `${seed.expect} 真的红了` : `没有按预期变红（code=${code}）`) + "\n");
    if (!ok) failed += 1;
  }
  await rm(work, { recursive: true, force: true });
  process.stdout.write(`\nSELFTEST：${seeds.length - failed}/${seeds.length} 个种子按预期变红\n`);
  return failed === 0 ? 0 : 1;
}

// ---------------------------------------------------------------------------
// 全量：跑切片脚本 + 三个"眼睛那层"脚本
// ---------------------------------------------------------------------------

function nodeRun(script, extraArgs = [], timeoutMs = 1_800_000, extraEnv = {}) {
  return new Promise((resolvePromise) => {
    const proc = spawn(process.execPath, [join(HERE, script), ...extraArgs], {
      cwd: REPO_ROOT,
      env: { ...process.env, ...extraEnv },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let output = "";
    proc.stdout.on("data", (chunk) => { output += chunk; process.stdout.write(chunk); });
    proc.stderr.on("data", (chunk) => { output += chunk; process.stderr.write(chunk); });
    const timer = setTimeout(() => proc.kill("SIGKILL"), timeoutMs);
    proc.on("close", (code) => {
      clearTimeout(timer);
      resolvePromise({ code, output });
    });
  });
}

async function runFull(options) {
  const env = await probeBrowser();
  if (!env.ok) {
    process.stdout.write(`\nSKIP 浏览器门禁未运行：${env.reason}\n`);
    process.stdout.write("      跳过不是失败；静态门禁（no-todo / artefact-proof / "
      + "no-placeholders / no-mock-leak / reaudit）仍然照跑。\n");
    return runGate({ ...options, static: true });
  }
  const work = await mkdtemp(join(tmpdir(), "postel-u09-gate-"));
  const recordPath = join(work, "run-record.json");
  const manifestPath = join(options.outDir, "parity.json");
  const motionPath = join(options.outDir, "motion.json");
  const keyboardPath = join(options.outDir, "keyboard.json");
  const summaryPath = join(options.outDir, "all-scripts.json");
  await mkdir(options.outDir, { recursive: true });
  // 子脚本的截图归档根：默认在本次运行的证据目录里，`--evidence` 才写回仓库。
  const childEnv = {
    POSTEL_SHOTS_ROOT: options.evidence
      ? join(REPO_ROOT, "docs", "design", "shots")
      : join(options.outDir, "shots"),
  };

  const tempBefore = freeBytes(tmpdir());
  process.stdout.write("=== U09-S01/S02：跑全部切片验收脚本 ===\n");
  const allArgs = ["--record", recordPath, "--summary", summaryPath];
  if (options.evidence) allArgs.push("--evidence");
  const all = await nodeRun("u09_all.mjs", allArgs, 1_800_000, childEnv);
  if (all.code !== 0) {
    process.stdout.write("\n❌ 有切片验收脚本红了（见上）；门禁按真实状态判红\n");
    // 仍然跑静态检查，把 artefact 解析的情况打印出来。
  }

  let browserOk = true;
  process.stdout.write("\n=== U09-S05/S06：截图 parity ===\n");
  const shotsArgs = ["--out", options.outDir];
  if (options.evidence) shotsArgs.push("--evidence");
  const shots = await nodeRun("u09_shots.mjs", shotsArgs, 1_800_000, childEnv);
  if (shots.code !== 0) browserOk = false;
  process.stdout.write("\n=== U09-S07：reduced motion ===\n");
  const motion = await nodeRun("u09_motion.mjs", ["--out", options.outDir], 1_800_000, childEnv);
  if (motion.code !== 0) browserOk = false;
  process.stdout.write("\n=== U09-S08：keyboard-only ===\n");
  const keyboard = await nodeRun("u09_keyboard.mjs", ["--out", options.outDir], 1_800_000, childEnv);
  if (keyboard.code !== 0) browserOk = false;

  // 把 U09 自己的三个 harness 也写进 run-record（清单里 U09-S05/06/07/08 的 proof 指向它们）。
  // u09_all 的 record 只含切片脚本；这里合并，而不是再跑一遍。
  const merged = loadJson(recordPath) ?? { scripts: [] };
  merged.scripts = merged.scripts ?? [];
  const labelsOf = (output) => {
    const labels = [];
    let failed = 0;
    const failedLines = [];
    for (const line of String(output).split("\n")) {
      const text = line.trim();
      const match = /^CHECK\s+([✓✗])\s+(\d+)\s+(.*)$/.exec(text);
      if (match) {
        labels.push(match[3]);
        if (match[1] === "✗") { failed += 1; failedLines.push(text); }
        continue;
      }
      const named = /^CHECK\s+(\S+)\s+([✓✗])(?:\s|$)/.exec(text);
      if (named && named[1] !== "✓" && named[1] !== "✗") {
        labels.push(named[1]);
        if (named[2] === "✗") { failed += 1; failedLines.push(text); }
        continue;
      }
      // 标记在前的格式：`CHECK ✓ Q03 U1 …`（q03_ui）
      const marked = /^CHECK\s+([✓✗])\s+(\S+)(?:\s+(\S+))?(?:\s|$)/.exec(text);
      if (marked) {
        labels.push([marked[2], marked[3]].filter(Boolean).join(" "));
        if (marked[1] === "✗") { failed += 1; failedLines.push(text); }
      }
    }
    return { labels, failed, failedLines };
  };
  // 内层脚本谁红了：u09_all 已经写了机读汇总（U09b §1），门禁直接引它，
  // 不必让读者拿 "u09_all.mjs exit 1" 去猜是 27 个脚本里的哪一个。
  const machine = loadJson(summaryPath) ?? {};
  const failedScripts = (machine.scripts ?? [])
    .filter((item) => !item.skipped && (item.exit !== 0 || (item.failed ?? 0) > 0))
    .map((item) => ({
      script: item.script,
      exit: item.exit,
      failed: item.failed ?? 0,
      firstFailLine: item.firstFailLine ?? "",
    }));
  merged.scripts.push({ slice: "U09", name: "u09_all.mjs", exitCode: all.code,
    checks: (machine.scripts ?? []).reduce((sum, item) => sum + (item.checks ?? 0), 0),
    labels: [], failedChecks: failedScripts.reduce((sum, item) => sum + item.failed, 0),
    failedScripts, failedLines: failedScripts.map((item) => item.firstFailLine).filter(Boolean),
    skipped: null, seconds: (machine.scripts ?? []).reduce((sum, item) => sum + (item.seconds ?? 0), 0),
    tail: all.output.split("\n").slice(-6).join("\n") });
  for (const [name, run] of [["u09_shots.mjs", shots], ["u09_motion.mjs", motion],
    ["u09_keyboard.mjs", keyboard]]) {
    const parsed = labelsOf(run.output);
    merged.scripts.push({ slice: "U09", name, exitCode: run.code,
      checks: parsed.labels.length, labels: parsed.labels, failedChecks: parsed.failed,
      failedLines: parsed.failedLines, firstFailLine: parsed.failedLines[0] ?? "",
      skipped: null, tail: run.output.split("\n").slice(-6).join("\n") });
  }
  await writeFile(recordPath, JSON.stringify(merged, null, 2), "utf8");

  const code = await runGate({
    ...options,
    static: false,
    record: recordPath,
    manifest: manifestPath,
    motion: motionPath,
    keyboard: keyboardPath,
  });
  await rm(work, { recursive: true, force: true });
  const tempAfter = freeBytes(tmpdir());
  if (tempBefore !== null && tempAfter !== null) {
    process.stdout.write(
      `\nTEMP 本次全量门禁：≈ ${formatBytes(Math.max(tempBefore - tempAfter, 0))}`
      + `（/tmp 现可用 ${formatBytes(tempAfter)}）\n`,
    );
  }
  if (!browserOk) {
    process.stdout.write("\nSKIP 浏览器门禁的一部分没有运行（见上）；静态门禁的结论仍然有效\n");
    return code === 0 ? 0 : code;
  }
  return code === 0 && all.code === 0 ? 0 : 1;
}

async function probeBrowser() {
  const require = (name) => {
    try {
      return createRequireHack()(name);
    } catch {
      return null;
    }
  };
  void require;
  if (!existsSync(join(REPO_ROOT, ".venv", "bin", "postel-studio"))) {
    return { ok: false, reason: "找不到 .venv/bin/postel-studio（先跑一次 uv sync）" };
  }
  const candidates = [
    "puppeteer-core",
    `${process.env.HOME || ""}/.local/lib/node_modules/puppeteer-core`,
    "/usr/lib/node_modules/puppeteer-core",
    "/usr/local/lib/node_modules/puppeteer-core",
  ];
  let puppeteer = null;
  for (const candidate of candidates) {
    try {
      const { createRequire } = await import("node:module");
      puppeteer = createRequire(import.meta.url)(candidate);
      break;
    } catch {
      /* 试下一个 */
    }
  }
  if (!puppeteer) return { ok: false, reason: "找不到 puppeteer-core" };
  const chromeCandidates = [
    process.env.POSTEL_CHROME,
    process.env.CHROME_PATH,
    `${process.env.HOME || ""}/.local/bin/google-chrome`,
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  for (const path of chromeCandidates) {
    try {
      await execFileP(path, ["--version"], { timeout: 15000 });
      return { ok: true, chrome: path };
    } catch {
      /* 试下一个 */
    }
  }
  return { ok: false, reason: "找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）" };
}

function createRequireHack() {
  throw new Error("unused");
}

// ---------------------------------------------------------------------------

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.selftest) {
    const code = await selfTest(options);
    process.exit(code);
  }
  if (options.static) process.exit(await runStatic(options));
  process.exit(await runFull(options));
}

main().catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
