#!/usr/bin/env node
/*
 * u00_coverage.mjs — the eight mechanical checks that `U00-S01…S09` name.
 *
 * 为什么要有它：`docs/design/22-ui-parity-checklist.md` 是 D29 的门禁（260 行），但「清单覆盖了
 * 原型」这件事此前只是文档里的一句话 —— 每条 U00 元行的 Proof 都写着
 * `run:u00_coverage.mjs#…`，而那个文件并不存在。一个不能变红的门禁不是门禁。
 *
 * 它**只读**：读清单、读冻结原型、读被服务页面，八项检查各打印一行 `CHECK <name> ✓/✗`，
 * 失败时逐条打印肇事行。八项全过才 exit 0。
 *
 *   CHECK surface-coverage  U00-S01  §2.1 的每个 surface 都被 ≥1 行引用
 *   CHECK motion-coverage   U00-S02  原型里每条 transition/animation 声明都由 §2.3 的某条覆盖
 *   CHECK cite-range        U00-S03  每个 P:<n> 落在 1..行数 内，且首行非空
 *   CHECK counts            U00-S04  §1 的计数 = 表格里实际的行数/状态数
 *   CHECK row-shape         U00-S05  行 id 形状 / surface 词表 / proof 前缀 / status 词表
 *   CHECK slice-prefix      U00-S06  行 id 前缀 = 它所在小节的切片
 *   CHECK dormant-verdicts  U00-S07  §3 的每条死代码都有裁决（且引用的行号存在）
 *   CHECK id-reachability   U00-S09  getElementById / CSS #id 与 id= 对得上
 *
 * 用法：
 *   node tools/acceptance/u00_coverage.mjs
 *   node tools/acceptance/u00_coverage.mjs --selftest          # 种 8 个违规，逐个必须变红
 *   node tools/acceptance/u00_coverage.mjs --checklist X --prototype Y --assets Z
 *
 * 退出码：0 = 八项全过（或原型文件缺失 → 依赖它的三项 SKIP 并打印原因）；1 = 有检查红；
 *        2 = 用法错误 / 清单或页面文件缺失。
 *
 * 规矩（规格 docs/design/issues/U00b-checklist-coverage.md §2 D2）：它不改文件、不猜语义、
 * 不做「看起来像」的模糊匹配。每条规则都写在规格 §5 里，并由 --selftest 逐条反向验证
 * （06-pitfalls T23/T30：没被反向验证过的检查可能只是装饰品）。
 */

import {
  copyFileSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");

// ---------------------------------------------------------------------------
// 语法（规格 §5；改这里 = 改门禁的语义，必须同时改规格和 --selftest 的种子）
// ---------------------------------------------------------------------------

/** 行表表头：§4–§13 的六列。 */
const ROW_HEADER =
  /^\|\s*ID\s*\|\s*Surface\s*\|\s*What must be true\s*\|\s*Proof\s*\|\s*Status\s*\|\s*Flag\s*\|\s*$/;
/** 小节切片：`## 5. U01a — …` → `U01a`（U00 与 U09 也认）。 */
const SECTION_SLICE = /\bU(\d{2}[a-z]?)\b/;
/** `P:962` / `P:962–968`（原型用 en dash，也接受 ASCII 连字符）。 */
const CITE = /P:\s*(\d+)(?:\s*[–-]\s*(\d+))?/g;
/** `#id` / `.class` 锚点（前后不能粘着别的标识符字符）。 */
const ANCHOR = /(^|[^A-Za-z0-9_.#-])([#.][A-Za-z][A-Za-z0-9_-]*)/g;
const ROW_ID = /^U\d{2}[a-z]?-[ST]\d{2}$/;
const SURFACES = new Set(["view", "dialog", "state", "interaction", "animation", "token"]);
/** §0.1 的 proof 词表 + `test:`（pytest 文本契约，本切片补的第五种，见规格 §2 D1）。 */
const PROOF_PREFIXES = ["dom:", "shot:", "css:", "run:", "test:"];
const STATUSES = new Set(["todo", "done", "n/a"]);
/** §0.2 的裁决词表。 */
const VERDICTS = new Set(["implement", "delete", "question", "gap", "decorative", "dormant"]);

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

const stripTicks = (cell) => cell.replace(/`/g, "").trim();
const splitRow = (line) => line.split("|").slice(1, -1).map((cell) => cell.trim());
const isTableLine = (line) => line.trim().startsWith("|");
const isSeparator = (cells) => cells.every((cell) => /^:?-{2,}:?$/.test(cell));

function readText(path) {
  return readFileSync(path, "utf8");
}

/** C13：页面资产是一个包（`web/assets/*.py`）时，把各段源码拼起来再扫 id。 */
function readAssets(path) {
  const info = statSync(path);
  if (!info.isDirectory()) return readText(path);
  return readdirSync(path)
    .filter((name) => name.endsWith(".py"))
    .sort()
    .map((name) => readText(join(path, name)))
    .join("");
}

/** 收集一段文本里所有 `P:` 引用；返回 [{raw, from, to}]。 */
function citations(text) {
  const out = [];
  for (const match of text.matchAll(CITE)) {
    out.push({
      raw: match[0],
      from: Number(match[1]),
      to: match[2] === undefined ? Number(match[1]) : Number(match[2]),
    });
  }
  return out;
}

/** 一段文本里被引用的行号集合（区间展开）。 */
function citedLines(text, expand = 4000) {
  const out = new Set();
  for (const cite of citations(text)) {
    const end = Math.min(cite.to, cite.from + expand);
    for (let n = cite.from; n <= end; n += 1) out.add(n);
  }
  return out;
}

/** 一段文本里出现的锚点集合（`#x` / `.y`）。 */
function anchorTokens(text) {
  const out = new Set();
  for (const match of text.matchAll(ANCHOR)) out.add(match[2]);
  return out;
}

/**
 * 原型里 `<style>` 块的 [start, end) 行下标区间（0 基）。
 * 只在这些区间里解析 CSS —— 否则内联 JS 里的字符串（`'#candidate'`、`'#L31'`）会被当成
 * CSS 选择器，那是假阳性（gate-docs.py 踩过的同一个坑）。
 */
function styleRanges(lines) {
  const ranges = [];
  let start = -1;
  for (let i = 0; i < lines.length; i += 1) {
    if (start < 0 && /<style[\s>]/.test(lines[i])) start = i + 1;
    else if (start >= 0 && /<\/style>/.test(lines[i])) {
      ranges.push([start, i]);
      start = -1;
    }
  }
  return ranges;
}

const inRanges = (ranges, index) => ranges.some(([a, b]) => index >= a && index < b);

/** 找到包住 index 的最近一个 `function NAME(` 的行区间（朴素花括号计数，够用且可解释）。 */
function enclosingFunction(lines, index) {
  for (let i = index; i >= 0; i -= 1) {
    if (!/^\s*(?:async\s+)?function\s+[A-Za-z_$][\w$]*\s*\(/.test(lines[i])) continue;
    let depth = 0;
    let opened = false;
    for (let j = i; j < lines.length; j += 1) {
      for (const ch of lines[j]) {
        if (ch === "{") {
          depth += 1;
          opened = true;
        } else if (ch === "}") depth -= 1;
      }
      if (opened && depth <= 0) return [i, j];
    }
    return [i, Math.min(lines.length - 1, i + 80)];
  }
  return [index, index];
}

// ---------------------------------------------------------------------------
// 解析清单
// ---------------------------------------------------------------------------

function parseChecklist(text) {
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

  // ---- §2.1 清单（surface / where / what） ----
  const surfaces = [];
  const i21 = lines.findIndex((line) => /^###\s+2\.1/.test(line));
  const i22 = lines.findIndex((line) => /^###\s+2\.2/.test(line));
  if (i21 >= 0 && i22 > i21) {
    for (let i = i21 + 1; i < i22; i += 1) {
      if (!isTableLine(lines[i])) continue;
      const cells = splitRow(lines[i]);
      if (cells[0] === "Surface" || isSeparator(cells)) continue;
      surfaces.push({ line: i + 1, name: cells[0], where: cells[1] ?? "", spans: citations(cells[1] ?? "") });
    }
  }

  // ---- §2.3 动效表（# / declaration / timing / row） ----
  const motion = [];
  const i23 = lines.findIndex((line) => /^###\s+2\.3/.test(line));
  const i3 = lines.findIndex((line) => /^##\s+3\./.test(line));
  if (i23 >= 0 && i3 > i23) {
    for (let i = i23 + 1; i < i3; i += 1) {
      if (!isTableLine(lines[i])) continue;
      const cells = splitRow(lines[i]);
      if (cells[0] === "#" || isSeparator(cells)) continue;
      const text = cells.join(" | ");
      motion.push({
        line: i + 1,
        declaration: cells[1] ?? "",
        rowIds: [...text.matchAll(/U\d{2}[a-z]?-[ST]\d{2}/g)].map((m) => m[0]),
        cites: citations(text),
      });
    }
  }

  // ---- §3 死代码表（code / where / why / ruling） ----
  const dormant = [];
  const i31 = lines.findIndex((line) => /^###\s+3\.1/.test(line));
  if (i3 >= 0) {
    const end = i31 > i3 ? i31 : lines.length;
    for (let i = i3 + 1; i < end; i += 1) {
      if (!isTableLine(lines[i])) continue;
      const cells = splitRow(lines[i]);
      if (cells[0] === "Code" || isSeparator(cells)) continue;
      dormant.push({ line: i + 1, code: cells[0], where: cells[1] ?? "", ruling: cells[cells.length - 1] ?? "" });
    }
  }

  // ---- §4–§13 行表 ----
  const rows = [];
  let slice = null;
  for (let i = 0; i < lines.length; i += 1) {
    const heading = /^##\s+(\d+)\.\s+(.*)$/.exec(lines[i]);
    if (heading) {
      const found = SECTION_SLICE.exec(heading[2]);
      slice = found ? `U${found[1]}` : null;
      continue;
    }
    if (!ROW_HEADER.test(lines[i].trim())) continue;
    for (let j = i + 2; j < lines.length && isTableLine(lines[j]); j += 1) {
      const cells = splitRow(lines[j]);
      if (cells.length !== 6) {
        rows.push({ line: j + 1, slice, cells, broken: cells.length });
        continue;
      }
      rows.push({ line: j + 1, slice, cells });
    }
  }

  const rowText = rows.map((row) => row.cells.join(" | ")).join("\n");
  return { lines, summary, surfaces, motion, dormant, rows, rowText };
}

// ---------------------------------------------------------------------------
// 八项检查
// ---------------------------------------------------------------------------

/**
 * U00-S01：§2.1 的每个 surface 至少被一行引用。
 * 判据（规格 §5.1）：该 surface 的锚点里有 ≥1 个被行表引用，**或**它的某条原型行被行表的
 * P: 区间覆盖。粒度是 surface（理由见规格 §5.1 的 granularity note）。
 */
function checkSurfaceCoverage({ doc, proto }) {
  const citedTokens = anchorTokens(doc.rowText);
  const citedRowLines = citedLines(doc.rowText);
  const problems = [];
  let anchorsSeen = 0;
  let anchorsCited = 0;

  for (const surface of doc.surfaces) {
    const anchors = new Set();
    for (const cite of surface.spans) {
      for (let n = cite.from; n <= Math.min(cite.to, proto.lines.length); n += 1) {
        const line = proto.lines[n - 1] ?? "";
        for (const match of line.matchAll(/\bid="([A-Za-z][\w-]*)"/g)) anchors.add(`#${match[1]}`);
        for (const match of line.matchAll(/\bclass="([^"]*)"/g)) {
          for (const token of match[1].split(/\s+/)) if (token) anchors.add(`.${token}`);
        }
        for (const token of anchorTokens(line)) anchors.add(token);
      }
    }
    anchorsSeen += anchors.size;
    const hit = [...anchors].filter((anchor) => citedTokens.has(anchor));
    anchorsCited += hit.length;
    const rangeHit = [...surface.spans].some((cite) => {
      for (let n = cite.from; n <= cite.to; n += 1) if (citedRowLines.has(n)) return true;
      return false;
    });
    if (hit.length === 0 && !rangeHit) {
      problems.push(
        `§2.1 surface 「${surface.name}」(line ${surface.line}) 没有任何行引用：` +
          `锚点 ${anchors.size ? [...anchors].slice(0, 6).join(",") : "（无）"}；` +
          `行区间 ${surface.spans.map((c) => `P:${c.from}${c.to === c.from ? "" : `–${c.to}`}`).join(",") || "（无）"}`,
      );
    }
  }
  if (doc.surfaces.length === 0) problems.push("找不到 §2.1 清单表（检查前提没了，不能静默通过）");
  return {
    name: "surface-coverage",
    ok: problems.length === 0,
    summary:
      `${doc.surfaces.length} 个 surface 全部被引用（锚点覆盖 ${anchorsCited}/${anchorsSeen}）`,
    problems,
  };
}

/**
 * U00-S02：原型里每条 `transition:` / `animation:` / `@keyframes` 声明（以及 JS 驱动的 FLIP）
 * 都被 §2.3 的某条覆盖，且那条引用的行 id 真的存在。
 * 判据（规格 §5.2）：CSS 声明按行号精确匹配；JS 声明按它所在的函数区间匹配（FLIP 是一段
 * 20 行的就地动画，不是一行声明，所以判据是「某条 §2.3 条目的 P: 落在同一个函数体里」）。
 */
function checkMotionCoverage({ doc, proto }) {
  const ranges = styleRanges(proto.lines);
  const problems = [];
  const sites = [];

  for (let i = 0; i < proto.lines.length; i += 1) {
    const line = proto.lines[i];
    if (inRanges(ranges, i) && (/(?:^|[;{\s])transition\s*:/.test(line) || /(?:^|[;{\s])animation\s*:/.test(line) || /@keyframes\s+[A-Za-z_]/.test(line))) {
      sites.push({ line: i + 1, kind: "css", text: line.trim().slice(0, 80) });
    } else if (/\.style\.transition\s*=\s*['"][^'"]*\d/.test(line)) {
      const [from, to] = enclosingFunction(proto.lines, i);
      sites.push({
        line: i + 1,
        kind: "js",
        range: [from + 1, to + 1],
        text: line.trim().slice(0, 80),
      });
    }
  }

  const coveredLines = new Set();
  for (const entry of doc.motion) for (const cite of entry.cites) for (let n = cite.from; n <= cite.to; n += 1) coveredLines.add(n);

  for (const entry of doc.motion) {
    if (entry.cites.length === 0) problems.push(`§2.3 第 ${entry.line} 行（「${entry.declaration}」）没有 P: 引用，无法映射`);
    if (entry.rowIds.length === 0) problems.push(`§2.3 第 ${entry.line} 行（「${entry.declaration}」）没有归属行 id`);
    for (const id of entry.rowIds) {
      if (!doc.rows.some((row) => row.cells[0] === id)) {
        problems.push(`§2.3 第 ${entry.line} 行引用了不存在的行 id：${id}`);
      }
    }
  }

  for (const site of sites) {
    let covered;
    if (site.kind === "css") covered = coveredLines.has(site.line);
    else {
      covered = doc.motion.some((entry) =>
        entry.cites.some((cite) => cite.from <= site.range[1] && cite.to >= site.range[0]),
      );
    }
    if (!covered) {
      const where = site.kind === "css" ? `P:${site.line}` : `P:${site.range[0]}–${site.range[1]}`;
      problems.push(`未被 §2.3 覆盖的动效声明 ${where}（${site.kind}）：${site.text}`);
    }
  }
  if (doc.motion.length === 0) problems.push("找不到 §2.3 动效表（检查前提没了）");
  return {
    name: "motion-coverage",
    ok: problems.length === 0,
    summary: `${sites.length} 处声明 / ${doc.motion.length} 条 §2.3 条目全部对得上`,
    problems,
  };
}

/**
 * U00-S03：每个 `P:<n>` 落在 1..行数 内，区间不倒序，且**首个**被引行非空。
 * 区间末尾允许落在空行（20 处，惯例是停在下一个注释之前）——只打印，不判红。
 */
function checkCiteRange({ doc, proto }) {
  const problems = [];
  let total = 0;
  let blankEnds = 0;
  doc.lines.forEach((line, index) => {
    for (const cite of citations(line)) {
      total += 1;
      if (cite.to < cite.from) problems.push(`第 ${index + 1} 行 ${cite.raw}：区间倒序`);
      for (const point of cite.to === cite.from ? [cite.from] : [cite.from]) {
        if (point < 1 || point > proto.lines.length) {
          problems.push(`第 ${index + 1} 行 ${cite.raw}：超出原文行数 1..${proto.lines.length}`);
        } else if ((proto.lines[point - 1] ?? "").trim() === "") {
          problems.push(`第 ${index + 1} 行 ${cite.raw}：引用的首行是空行`);
        }
      }
      if (cite.to !== cite.from) {
        if (cite.to < 1 || cite.to > proto.lines.length) {
          problems.push(`第 ${index + 1} 行 ${cite.raw}：区间端点超出 1..${proto.lines.length}`);
        } else if ((proto.lines[cite.to - 1] ?? "").trim() === "") blankEnds += 1;
      }
    }
  });
  return {
    name: "cite-range",
    ok: problems.length === 0,
    summary: `${total} 处 P: 引用全部可解析（区间末尾落在空行 ${blankEnds} 处，允许）`,
    problems,
  };
}

/**
 * U00-S04：§1 的汇总表 = 行表里实际的行数 / 状态数。
 * prototype-derived = rows − spec-derived（文档自己的口径）；U00/U09 那一格是 `—`，
 * 这两行要求 spec == 0 且 proto == rows。
 */
function checkCounts({ doc }) {
  const problems = [];
  const actual = new Map();
  for (const row of doc.rows) {
    if (!row.slice) continue;
    const bucket = actual.get(row.slice) ?? { rows: 0, todo: 0, done: 0, na: 0, spec: 0 };
    bucket.rows += 1;
    const status = (row.cells[4] ?? "").trim();
    if (status === "todo") bucket.todo += 1;
    else if (status === "done") bucket.done += 1;
    else if (status === "n/a") bucket.na += 1;
    if (/spec-derived/.test(row.cells[5] ?? "")) bucket.spec += 1;
    actual.set(row.slice, bucket);
  }

  const table = doc.summary;
  if (table.length < 3) return { name: "counts", ok: false, summary: "找不到 §1 汇总表", problems: ["§1 汇总表缺失或为空"] };
  const header = table[0].cells;
  const columns = {
    rows: header.indexOf("Rows"),
    todo: header.indexOf("`todo`"),
    done: header.indexOf("`done`"),
    proto: header.indexOf("Prototype-derived"),
    spec: header.indexOf("`spec-derived`"),
  };
  for (const [key, index] of Object.entries(columns)) {
    if (index < 0) problems.push(`§1 表头缺少 ${key} 列（表头：${header.join(" / ")}）`);
  }
  if (problems.length) return { name: "counts", ok: false, summary: "§1 表头不认识", problems };

  const seen = new Set();
  const totals = { rows: 0, todo: 0, done: 0, proto: 0, spec: 0 };
  for (const line of table.slice(2)) {
    const label = stripTicks(line.cells[0]);
    if (!label) continue;
    const num = (cell) => Number(String(cell ?? "").replace(/[*`]/g, "").trim());
    const dash = (cell) => String(cell ?? "").replace(/[*`]/g, "").trim() === "—";
    const numbers = {
      rows: num(line.cells[columns.rows]),
      todo: num(line.cells[columns.todo]),
      done: num(line.cells[columns.done]),
      proto: dash(line.cells[columns.proto]) ? null : num(line.cells[columns.proto]),
      spec: dash(line.cells[columns.spec]) ? null : num(line.cells[columns.spec]),
    };
    if (label.replace(/\*/g, "") === "Total") {
      for (const key of ["rows", "todo", "done"]) {
        const claimed = Number(String(line.cells[columns[key]] ?? "").replace(/[*`]/g, "").trim());
        if (claimed !== totals[key]) problems.push(`| 总计 | 的 ${key} 写 ${claimed}，实际列相加 ${totals[key]}`);
      }
      const claimedProto = Number(String(line.cells[columns.proto] ?? "").replace(/[*`]/g, "").trim());
      const claimedSpec = Number(String(line.cells[columns.spec] ?? "").replace(/[*`]/g, "").trim());
      if (claimedProto !== totals.proto) problems.push(`| 总计 | 的 prototype-derived 写 ${claimedProto}，实际 ${totals.proto}`);
      if (claimedSpec !== totals.spec) problems.push(`| 总计 | 的 spec-derived 写 ${claimedSpec}，实际 ${totals.spec}`);
      continue;
    }
    const slice = label;
    seen.add(slice);
    const bucket = actual.get(slice);
    if (!bucket) {
      problems.push(`§1 列了 ${slice}，但行表里没有这个小节的行`);
      continue;
    }
    if (numbers.rows !== bucket.rows) problems.push(`${slice}：§1 写 ${numbers.rows} 行，行表实际 ${bucket.rows} 行`);
    if (numbers.todo !== bucket.todo) problems.push(`${slice}：§1 写 todo ${numbers.todo}，行表实际 ${bucket.todo}`);
    if (numbers.done !== bucket.done) problems.push(`${slice}：§1 写 done ${numbers.done}，行表实际 ${bucket.done}`);
    const protoClaim = numbers.proto;
    const specClaim = numbers.spec;
    if (specClaim === null) {
      if (bucket.spec !== 0) problems.push(`${slice}：§1 的 spec-derived 写 —，但行表里有 ${bucket.spec} 行带 spec-derived`);
    } else if (specClaim !== bucket.spec) {
      problems.push(`${slice}：§1 写 spec-derived ${specClaim}，行表实际 ${bucket.spec}`);
    }
    if (protoClaim === null) {
      // `—` 只对没有视觉标杆的两节合法（U00 元行 / U09 门禁机制），文档 §1 的脚注就是这么说的。
      if (slice !== "U00" && slice !== "U09") {
        problems.push(`${slice}：§1 的 prototype-derived 写 —，但只有 U00/U09 允许留空`);
      }
    } else if (protoClaim !== bucket.rows - bucket.spec) {
      problems.push(`${slice}：§1 写 prototype-derived ${protoClaim}，行表实际 ${bucket.rows - bucket.spec}`);
    }
    totals.rows += bucket.rows;
    totals.todo += bucket.todo;
    totals.done += bucket.done;
    totals.proto += protoClaim === null ? 0 : bucket.rows - bucket.spec;
    totals.spec += bucket.spec;
  }
  for (const slice of actual.keys()) {
    if (!seen.has(slice)) problems.push(`行表里有 ${slice} 的行，但 §1 没列这一行`);
  }
  return {
    name: "counts",
    ok: problems.length === 0,
    summary: `${doc.rows.length} 行 / todo ${[...actual.values()].reduce((s, b) => s + b.todo, 0)} / done ${[...actual.values()].reduce((s, b) => s + b.done, 0)}，§1 与表格一致`,
    problems,
  };
}

/** U00-S05：行 id 形状 / surface 词表 / proof 非空前缀 / status 词表 / n/a 要写理由 / id 不重复。 */
function checkRowShape({ doc }) {
  const problems = [];
  const ids = new Map();
  for (const row of doc.rows) {
    const [id, surface, , proof, status, flag] = row.cells;
    const where = `第 ${row.line} 行 ${id}`;
    if (row.broken) {
      problems.push(`${where}：只有 ${row.broken} 列（六列表）`);
      continue;
    }
    if (!ROW_ID.test(id)) problems.push(`${where}：id 不匹配 ^U\\d{2}[ab]?-[ST]\\d{2}$`);
    if (ids.has(id)) problems.push(`${where}：id 与第 ${ids.get(id)} 行重复`);
    else ids.set(id, row.line);
    if (!SURFACES.has(surface)) problems.push(`${where}：surface 「${surface}」不在 view/dialog/state/interaction/animation/token 里`);
    if (!proof) problems.push(`${where}：proof 为空`);
    else if (!PROOF_PREFIXES.some((prefix) => stripTicks(proof).startsWith(prefix))) {
      problems.push(`${where}：proof 「${proof}」不以 ${PROOF_PREFIXES.join(" / ")} 开头`);
    }
    if (!STATUSES.has(status)) problems.push(`${where}：status 「${status}」不在 todo/done/n/a 里`);
    if (status === "n/a" && !flag) problems.push(`${where}：n/a 没有写理由（Flag 为空）`);
  }
  if (doc.rows.length === 0) problems.push("找不到任何行表（检查前提没了）");
  return {
    name: "row-shape",
    ok: problems.length === 0,
    summary: `${doc.rows.length} 行的 id / surface / proof / status 全部合法`,
    problems,
  };
}

/** U00-S06：行 id 的切片前缀 = 它所在小节的切片。 */
function checkSlicePrefix({ doc }) {
  const problems = [];
  for (const row of doc.rows) {
    if (!row.slice) {
      problems.push(`第 ${row.line} 行 ${row.cells[0]}：不在任何 "## N. Uxx" 小节下，切片未知`);
      continue;
    }
    if (!String(row.cells[0]).startsWith(`${row.slice}-`)) {
      problems.push(`第 ${row.line} 行 ${row.cells[0]}：id 前缀与所在小节 ${row.slice} 不一致`);
    }
  }
  const slices = new Set(doc.rows.map((row) => row.slice).filter(Boolean));
  return {
    name: "slice-prefix",
    ok: problems.length === 0,
    summary: `${doc.rows.length} 行的前缀与所在小节一致（${[...slices].sort().join(" ")}）`,
    problems,
  };
}

/** U00-S07：§3 的每条死代码都有裁决，且裁决里引用的行 id 真的存在。 */
function checkDormantVerdicts({ doc }) {
  const problems = [];
  let ruled = 0;
  for (const entry of doc.dormant) {
    const verdict = /\*\*([a-z]+)\*\*/.exec(entry.ruling)?.[1] ?? "";
    if (!VERDICTS.has(verdict)) {
      problems.push(`§3 第 ${entry.line} 行（${entry.code.slice(0, 40)}）没有裁决（implement/delete/question/gap/decorative/dormant）`);
      continue;
    }
    ruled += 1;
    const ids = [...entry.ruling.matchAll(/U\d{2}[a-z]?-[ST]\d{2}/g)].map((m) => m[0]);
    for (const id of ids) {
      if (!doc.rows.some((row) => row.cells[0] === id)) problems.push(`§3 第 ${entry.line} 行裁决引用了不存在的行 id：${id}`);
    }
    if (verdict === "implement" && ids.length === 0) {
      problems.push(`§3 第 ${entry.line} 行裁决为 implement，但没写实现它的行 id`);
    }
  }
  if (doc.dormant.length === 0) problems.push("找不到 §3 死代码表（检查前提没了）");
  return {
    name: "dormant-verdicts",
    ok: problems.length === 0,
    summary: `${ruled}/${doc.dormant.length} 条死代码都有裁决`,
    problems,
  };
}

/**
 * U00-S09：id 可达性。
 * 被服务页面（assets.py）必须 0 漏；冻结原型必须**恰好**漏文档登记的 2 个
 * （`collapse` 被 JS 读、`#side-toggle` 在 CSS 里），多一个 = 新增死引用，少一个 = §3.1 的数字过期。
 */
const PROTOTYPE_KNOWN_MISSES = { reads: ["collapse"], css: ["side-toggle"] };
function measureIds(text) {
  const lines = text.split("\n");
  const ranges = styleRanges(lines);
  const ids = new Set();
  for (const match of text.matchAll(/\bid="([A-Za-z][\w-]*)"/g)) ids.add(match[1]);
  const reads = new Set();
  for (const match of text.matchAll(/getElementById\(\s*["']([\w-]+)["']\s*\)/g)) reads.add(match[1]);
  const css = new Set();
  const scope = ranges.length ? ranges.map(([a, b]) => lines.slice(a, b).join("\n")).join("\n") : text;
  for (const line of scope.split("\n")) {
    for (const match of line.matchAll(/(?<![\w&])#([A-Za-z][\w-]*)/g)) css.add(match[1]);
  }
  const notHex = (name) => !/^[0-9a-fA-F]{3,8}$/.test(name);
  return {
    ids,
    reads,
    css: new Set([...css].filter(notHex)),
    readMisses: [...reads].filter((name) => !ids.has(name)).sort(),
    cssMisses: [...css].filter((name) => notHex(name) && !ids.has(name)).sort(),
  };
}

function checkIdReachability({ assetText, proto }) {
  const problems = [];
  const served = measureIds(assetText);
  for (const name of served.readMisses) problems.push(`assets.py：getElementById("${name}") 在页面里没有对应 id`);
  for (const name of served.cssMisses) problems.push(`assets.py：CSS 选择器 #${name} 指向不存在的 id`);
  if (served.ids.size === 0) problems.push("assets.py：一个 id 都没解析到（检查前提没了）");

  // 原型缺失时只验被服务页面那一半；§3.1 的基线数字无从复算，如实说明而不假装通过。
  if (proto.lines.length === 0) {
    return {
      name: "id-reachability",
      ok: problems.length === 0,
      summary:
        `页面 ${served.ids.size} id / ${served.reads.size} 读 / ${served.css.size} CSS 选择器，` +
        `0 漏（原型缺失：§3.1 的基线未复算）`,
      problems,
    };
  }

  const baseline = measureIds(proto.lines.join("\n"));
  for (const name of baseline.readMisses) {
    if (!PROTOTYPE_KNOWN_MISSES.reads.includes(name)) problems.push(`原型：新增的 getElementById("${name}") 没有对应 id（§3.1 只登记了 ${PROTOTYPE_KNOWN_MISSES.reads.join(",")}）`);
  }
  for (const name of PROTOTYPE_KNOWN_MISSES.reads) {
    if (!baseline.readMisses.includes(name)) problems.push(`原型：§3.1 登记的 JS 漏读「${name}」不再漏了——§3.1 的数字过期，更新文档`);
  }
  for (const name of baseline.cssMisses) {
    if (!PROTOTYPE_KNOWN_MISSES.css.includes(name)) problems.push(`原型：新增的 CSS 选择器 #${name} 指向不存在的 id（§3.1 只登记了 #${PROTOTYPE_KNOWN_MISSES.css.join(",#")}）`);
  }
  for (const name of PROTOTYPE_KNOWN_MISSES.css) {
    if (!baseline.cssMisses.includes(name)) problems.push(`原型：§3.1 登记的 CSS 死规则 #${name} 不再指向缺失 id——§3.1 的数字过期`);
  }
  return {
    name: "id-reachability",
    ok: problems.length === 0,
    summary:
      `页面 ${served.ids.size} id / ${served.reads.size} 读 / ${served.css.size} CSS 选择器，0 漏；` +
      `原型 ${baseline.ids.size} id / ${baseline.reads.size} 读，仅登记的 2 处漏`,
    problems,
  };
}

// ---------------------------------------------------------------------------
// 跑八项
// ---------------------------------------------------------------------------

/** 依赖冻结原型的三项（原型缺失时 SKIP，见规格 §2 D3）。 */
const PROTO_DEPENDENT = new Set(["surface-coverage", "motion-coverage", "cite-range"]);

function runChecks(inputs) {
  const doc = parseChecklist(inputs.checklist);
  const proto = { lines: inputs.prototype === null ? [] : inputs.prototype.split("\n") };
  const results = [];
  if (inputs.prototype === null) {
    for (const name of PROTO_DEPENDENT) {
      results.push({ name, ok: null, skipped: true, summary: "冻结原型缺失，跳过（reason: prototype absent）", problems: [] });
    }
  } else {
    results.push(checkSurfaceCoverage({ doc, proto }));
    results.push(checkMotionCoverage({ doc, proto }));
    results.push(checkCiteRange({ doc, proto }));
  }
  results.push(checkCounts({ doc }));
  results.push(checkRowShape({ doc }));
  results.push(checkSlicePrefix({ doc }));
  results.push(checkDormantVerdicts({ doc }));
  results.push(checkIdReachability({ assetText: inputs.assets, proto }));
  return results;
}

function report(results) {
  let failed = 0;
  let run = 0;
  for (const result of results) {
    if (result.skipped) {
      process.stdout.write(`SKIP ${result.name}  ${result.summary}\n`);
      continue;
    }
    run += 1;
    if (result.ok) {
      process.stdout.write(`CHECK ${result.name} ✓  ${result.summary}\n`);
    } else {
      failed += 1;
      process.stdout.write(`CHECK ${result.name} ✗  ${result.problems.length} 项：\n`);
      for (const problem of result.problems) process.stdout.write(`  ✗ ${problem}\n`);
    }
  }
  const skipped = results.length - run;
  process.stdout.write(
    `\nu00_coverage: ${run - failed}/${run} checks passed` +
      (skipped ? `（${skipped} 项因原型缺失跳过）` : "") +
      "\n",
  );
  return failed;
}

// ---------------------------------------------------------------------------
// --selftest：种 8 个违规，逐个必须变红（只红那一个）
// ---------------------------------------------------------------------------

function replaceOnce(text, needle, replacement, label) {
  const count = text.split(needle).length - 1;
  if (count !== 1) throw new Error(`selftest: 种子「${label}」要替换的片段出现 ${count} 次（必须恰好 1 次）`);
  return text.replace(needle, replacement);
}

/** 每个种子只改一个文件、只改一处，且必须只让目标检查变红。 */
const SEEDS = [
  {
    check: "surface-coverage",
    apply(files) {
      files.checklist = replaceOnce(
        files.checklist,
        "### 2.2 States the prototype can actually render",
        "| Self-test orphan surface | `P:2812` | 没有任何行引用这一行，也没有锚点 |\n\n### 2.2 States the prototype can actually render",
        "surface-coverage",
      );
    },
  },
  {
    check: "motion-coverage",
    apply(files) {
      // 替换原型里的一行空行（不动行数、也不落在 §2.3 任何区间里），把它变成一条没人认领的声明。
      const lines = files.prototype.split("\n");
      const anchor = lines.findIndex((line) => line.includes(".bot-folder.drop-hover .folder-h"));
      let target = -1;
      for (let i = anchor + 1; i < anchor + 6; i += 1) {
        if (lines[i] !== undefined && lines[i].trim() === "") {
          target = i;
          break;
        }
      }
      if (target < 0) throw new Error("selftest: 找不到可替换的空行来种 motion-coverage");
      lines[target] = ".selftest-motion{transition:opacity .3s}";
      files.prototype = lines.join("\n");
    },
  },
  {
    check: "cite-range",
    apply(files) {
      files.checklist = replaceOnce(files.checklist, "`P:2307–2313`", "`P:2307–99999`", "cite-range");
    },
  },
  {
    check: "counts",
    apply(files) {
      const lines = files.checklist.split("\n");
      const index = lines.findIndex((line) => line.includes("**Total**"));
      if (index < 0) throw new Error("selftest: 找不到 §1 的总计行");
      const before = lines[index];
      lines[index] = before.replace(/\|\s*\*\*(\d+)\*\*\s*\|/, "| **999** |");
      if (lines[index] === before) throw new Error("selftest: 总计行没有可修改的数字");
      files.checklist = lines.join("\n");
    },
  },
  {
    check: "row-shape",
    apply(files) {
      files.checklist = replaceOnce(files.checklist, "| U03-S01 | interaction |", "| U03-S01 | widget |", "row-shape");
    },
  },
  {
    check: "slice-prefix",
    apply(files) {
      files.checklist = replaceOnce(files.checklist, "| U04-S46 | view |", "| U05-S46 | view |", "slice-prefix");
    },
  },
  {
    check: "dormant-verdicts",
    apply(files) {
      files.checklist = replaceOnce(
        files.checklist,
        "### 3.1 Id and selector reachability (measured, not asserted)",
        "| `.selftest-dead` | `P:900` | self-test 种的一行 |  |\n\n### 3.1 Id and selector reachability (measured, not asserted)",
        "dormant-verdicts",
      );
    },
  },
  {
    check: "id-reachability",
    apply(files) {
      files.assets += '\n# self-test: getElementById("phantom-id")\n';
    },
  },
];

function readInputs(paths) {
  const prototype = paths.prototype === null ? null : readText(paths.prototype);
  return {
    checklist: readText(paths.checklist),
    prototype,
    assets: readAssets(paths.assets),
  };
}

function redNames(results) {
  return results.filter((result) => result.ok === false).map((result) => result.name);
}

function selfTest(paths) {
  const baseline = runChecks(readInputs(paths));
  const baselineRed = redNames(baseline);
  let ok = true;
  process.stdout.write(
    `SELFTEST 基线：${baselineRed.length === 0 ? "8/8 全绿 ✓" : `✗ 基线本来就是红的（${baselineRed.join(", ")}）`}\n`,
  );
  if (baselineRed.length > 0) {
    for (const result of baseline.filter((entry) => entry.ok === false)) {
      process.stdout.write(`  ✗ ${result.name}: ${result.problems.slice(0, 3).join("；")}\n`);
    }
    return 1;
  }

  for (const seed of SEEDS) {
    const files = readInputs(paths);
    try {
      seed.apply(files);
    } catch (error) {
      process.stdout.write(`SELFTEST ✗ ${seed.check}: 种子无法落地 —— ${error.message}\n`);
      ok = false;
      continue;
    }
    const work = mkdtempSync(join(tmpdir(), "u00-selftest-"));
    try {
      const checklist = join(work, "checklist.md");
      const prototype = join(work, "prototype.html");
      const assets = join(work, "assets.py");
      writeFileSync(checklist, files.checklist, "utf8");
      writeFileSync(prototype, files.prototype, "utf8");
      writeFileSync(assets, files.assets, "utf8");
      const results = runChecks(readInputs({ checklist, prototype, assets }));
      const red = redNames(results);
      if (!red.includes(seed.check)) {
        process.stdout.write(`SELFTEST ✗ ${seed.check}: 种了违规仍然是绿的（红的是：${red.join(", ") || "无"}）\n`);
        ok = false;
      } else if (red.length !== 1) {
        process.stdout.write(`SELFTEST ✗ ${seed.check}: 目标变红了，但连带把 ${red.filter((name) => name !== seed.check).join(", ")} 也弄红了（种子不够干净）\n`);
        ok = false;
      } else {
        process.stdout.write(`SELFTEST ✓ ${seed.check} red as seeded（只有它红）\n`);
      }
    } finally {
      rmSync(work, { recursive: true, force: true });
    }
  }

  process.stdout.write(ok ? "\nSELFTEST: 8/8 seeded violations caught\n" : "\nSELFTEST: 至少一个种子没被抓住\n");
  return ok ? 0 : 1;
}

// ---------------------------------------------------------------------------
// 入口
// ---------------------------------------------------------------------------

function parseArgs(argv) {
  const paths = {
    checklist: join(REPO_ROOT, "docs", "design", "22-ui-parity-checklist.md"),
    prototype: join(REPO_ROOT, "docs", "design", "prototype", "postel-studio-proto-v3.html"),
    // C13：页面按截面拆成 `web/assets/` 包（`readAssets` 会把各段拼起来）。
    assets: join(REPO_ROOT, "src", "postel_studio", "web", "assets"),
  };
  const options = { selftest: false, paths };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const value = () => {
      i += 1;
      if (i >= argv.length) throw new Error(`${arg} 需要一个路径`);
      return isAbsolute(argv[i]) ? argv[i] : resolve(process.cwd(), argv[i]);
    };
    if (arg === "--selftest" || arg === "--self-test") options.selftest = true;
    else if (arg === "--checklist") paths.checklist = value();
    else if (arg === "--prototype") paths.prototype = value();
    else if (arg === "--assets") paths.assets = value();
    else if (arg === "--no-prototype") paths.prototype = null;
    else if (arg === "--help" || arg === "-h") options.help = true;
    else throw new Error(`未知参数：${arg}`);
  }
  return options;
}

function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (error) {
    process.stderr.write(`u00_coverage: ${error.message}\n`);
    return 2;
  }
  if (options.help) {
    process.stdout.write(
      "用法：node tools/acceptance/u00_coverage.mjs [--selftest] [--checklist P] [--prototype P] [--assets P]\n",
    );
    return 0;
  }
  const { paths } = options;
  // 清单与被服务页面是硬依赖：缺一个是用法/环境错误，不是「跳过」。
  for (const [label, path] of [
    ["checklist", paths.checklist],
    ["assets", paths.assets],
  ]) {
    try {
      // assets 可能是包目录（C13）：统一走 readAssets（单文件时等价于 readText）。
      if (label === "assets") readAssets(path);
      else readText(path);
    } catch {
      process.stderr.write(`u00_coverage: 找不到 ${label}：${path}\n`);
      return 2;
    }
  }
  // 冻结原型是软依赖：缺了就 SKIP 三项并打印原因（规格 §2 D3）。
  let prototypeMissing = paths.prototype === null;
  if (!prototypeMissing) {
    try {
      readText(paths.prototype);
    } catch {
      prototypeMissing = true;
      process.stdout.write(`SKIP 冻结原型缺失：${paths.prototype}（surface/motion/cite 三项无法检查）\n`);
    }
  }
  const effective = { ...paths, prototype: prototypeMissing ? null : paths.prototype };
  if (options.selftest) {
    if (prototypeMissing) {
      process.stderr.write("u00_coverage: --selftest 需要冻结原型（motion/cite 的种子依赖它）\n");
      return 2;
    }
    return selfTest(effective);
  }
  return report(runChecks(readInputs(effective))) === 0 ? 0 : 1;
}

process.exitCode = main();
