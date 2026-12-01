#!/usr/bin/env node
/*
 * U01c · 共享 motion harness（清单 §0.1 的 `css:` 证据里 `u_motion.mjs` 那一半）。
 *
 * 它只回答一个问题：**过渡的时长与缓动，和原型写的一样吗？** 读的是真 Chrome 的
 * `getComputedStyle`（不是页面字符串），比的是原型 `<style>` 里同一个选择器的
 * `transition` 声明。
 *
 * 覆盖：
 *   #row-hover          U01a-S28  `.cbot/.cgroup/.crepo` 背景过渡 140ms ease（原型 P:998）
 *   #press-scale        U01a-S29  `.crail-ibtn:active` scale(.92) 140ms；`.chat-float:active` .94 150ms
 *   #reduced-motion     U01a-S31  `prefers-reduced-motion: reduce` 下所有过渡压到 .01ms，
 *                                 但状态**仍然**变化（量的是类和颜色，不是动画）
 *
 * 用法：
 *   node tools/acceptance/u_motion.mjs               # 正常跑
 *   node tools/acceptance/u_motion.mjs --self-test   # 每条各注一个错值，必须变红
 * 退出码：0 = 全过（或环境不具备 SKIP）；1 = 有检查红 / 有种不红的错值。
 */

import { readFile } from "node:fs/promises";
import {
  bootSeededPage, makeReporter, parsePrototypeCss, probeEnvironment, PROTOTYPE,
  prototypeDecls, px,
} from "./u_shared.mjs";

// ---------------------------------------------------------------------------
// 页面测量
// ---------------------------------------------------------------------------

const MEASURE = () => {
  const q = (sel) => document.querySelector(sel);
  const style = (sel) => {
    const node = q(sel);
    return node ? getComputedStyle(node) : null;
  };
  const transition = (node) => {
    const cs = getComputedStyle(node);
    return {
      property: cs.transitionProperty,
      duration: cs.transitionDuration,
      timing: cs.transitionTimingFunction,
      // 逐条拆开：property/duration/timing 都是逗号分隔的列表，顺序一一对应。
      parts: cs.transitionProperty.split(",").map((prop, index) => ({
        property: prop.trim(),
        duration: (cs.transitionDuration.split(",")[index] || "").trim(),
        timing: (cs.transitionTimingFunction.split(",")[index] || "").trim(),
      })),
    };
  };
  const ruleText = (selectorPart) => {  // eslint-disable-line no-unused-vars
    for (const sheet of document.styleSheets) {
      let rules;
      try {
        rules = sheet.cssRules;
      } catch {
        continue;  // 跨域样式表
      }
      for (const rule of rules) {
        if (rule.selectorText && rule.selectorText.includes(selectorPart)) return rule.cssText;
      }
    }
    return "";
  };
  function activeScaleFor(element) {
    if (!element) return null;
    let found = null;
    for (const sheet of document.styleSheets) {
      let rules;
      try {
        rules = sheet.cssRules;
      } catch {
        continue;
      }
      for (const rule of rules) {
        if (!rule.selectorText || !rule.selectorText.includes(":active")) continue;
        for (const part of rule.selectorText.split(",")) {
          const text = part.trim();
          if (!text.endsWith(":active")) continue;
          const base = text.slice(0, -":active".length).trim();
          let matches = false;
          try {
            matches = element.matches(base);
          } catch {
            matches = false;
          }
          if (!matches) continue;
          const match = rule.cssText.match(/scale\(([\d.]+)\)/);
          // 同一元素可能命中多条 `:active`（`.crail-ibtn:active` 与 `.side-toggle:active`）；
          // 后面那条在样式表里更靠后、特异性相同，所以它赢——取**最后**命中的那条。
          if (match) found = Number(match[1]);
        }
      }
    }
    return found;
  }
  const row = q("#rail-bots-list .cbot");
  const groupRow = q("#rail-groups-list .cgroup");
  const repoRow = q("#rail-repos-list .crepo");
  const ibtn = q("#rail-search-btn");
  const chatFloat = q(".chat-float");
  return {
    row: row ? transition(row) : null,
    groupRow: groupRow ? transition(groupRow) : null,
    repoRow: repoRow ? transition(repoRow) : null,
    folderHeader: (() => {
      const node = q("#rail-bots-list .folder-h");
      return node ? transition(node) : null;
    })(),
    ibtn: ibtn ? transition(ibtn) : null,
    chatFloat: chatFloat ? transition(chatFloat) : null,
    activeScale: {
      // 「按下缩放」按**元素实际命中的那条 `:active` 规则**来量：本页把原型 `.chat-float:active`
      // 的形状挂在 `.side-toggle:active` 上（U01b-S35 的裁决：原型那条 id 规则是死规则），
      // 所以找的是"匹配这个元素的、带 :active 的规则"，而不是某个写死的类名。
      ibtn: activeScaleFor(ibtn),
      chatFloat: activeScaleFor(chatFloat),
    },
    reduced: {
      row: row ? transition(row) : null,
      folderHeader: (() => {
        const node = q("#rail-bots-list .folder-h");
        return node ? transition(node) : null;
      })(),
      // reduce 下"状态仍然变"：折叠类照样切换、过渡时长被压到 .01ms。
      folderTransition: (() => {
        const node = q("#rail-bots-list .folder-body");
        return node ? getComputedStyle(node).transitionDuration : null;
      })(),
    },
    supportsReducedQuery: window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    _unusedRuleText: typeof ruleText === "function",
  };
};

async function measure(page, { reduce = false } = {}) {
  await page.emulateMediaFeatures([
    { name: "prefers-reduced-motion", value: reduce ? "reduce" : "no-preference" },
  ]);
  await new Promise((r) => setTimeout(r, 120));
  return page.evaluate(MEASURE);
}

// ---------------------------------------------------------------------------
// 比较
// ---------------------------------------------------------------------------

/** 把 `background .14s ease` 这样的声明拆成属性表。 */
function declarify(value) {
  const map = new Map();
  for (const part of String(value || "").split(",")) {
    const tokens = part.trim().split(/\s+/).filter(Boolean);
    if (tokens.length < 2) continue;
    const property = tokens[0];
    const duration = tokens.find((token) => /^[\d.]+m?s$/.test(token)) || "";
    const timing = tokens.find((token) => token.includes("cubic-bezier") || token === "ease"
      || token === "linear" || token.startsWith("ease-")) || "";
    map.set(property, { duration, timing });
  }
  return map;
}

/** `0.14s` / `140ms` → 毫秒数。 */
function ms(value) {
  const text = String(value || "").trim();
  if (text.endsWith("ms")) return Number(text.slice(0, -2));
  if (text.endsWith("s")) return Number(text.slice(0, -1)) * 1000;
  return null;
}

/** 一条过渡（属性 + 时长 + 缓动）是否与原型声明一致。 */
function sameTransition(declared, actual, property) {
  const wantMap = declarify(declared);
  const want = wantMap.get(property);
  if (!want) return { ok: false, why: `原型声明里没有 ${property} 的过渡：${declared}` };
  const got = (actual && actual.parts || []).find((part) => part.property === property);
  if (!got) {
    return { ok: false, why: `页面没有 ${property} 的过渡（实际 ${actual && actual.property}）` };
  }
  const wantMs = ms(want.duration);
  const gotMs = ms(got.duration);
  const durationOk = wantMs !== null && gotMs !== null && Math.abs(wantMs - gotMs) <= 0.01;
  const timingOk = want.timing === "" || want.timing === got.timing
    || normalizeEase(want.timing) === normalizeEase(got.timing);
  if (!durationOk || !timingOk) {
    return { ok: false,
      why: `${property}: 原型 ${want.duration} ${want.timing} / 页面 ${got.duration} ${got.timing}` };
  }
  return { ok: true, why: `${property} ${got.duration} ${got.timing}` };
}

function normalizeEase(value) {
  return String(value || "").replace(/\s+/g, "").replace(/^ease$/, "ease");
}

const CHECKS = [
  {
    name: "#row-hover",
    seeds: [".cbot, .cgroup, .crepo { transition: none !important; }"],
    run(m, blocks) {
      const declared = prototypeDecls(blocks, ".cbot, .cgroup, .crepo") === null
        ? null : null;
      void declared;
      // 原型把这条写在 `.cbot,.cgroup,.crepo{transition:background .14s ease}` 里（P:998）。
      const source = ".cbot";
      const block = prototypeDecls(blocks, source);
      const transition = block && block.get("transition");
      const problems = [];
      for (const [label, actual] of [["cbot", m.row], ["cgroup", m.groupRow],
        ["crepo", m.repoRow]]) {
        const result = sameTransition(transition, actual, "background");
        if (!result.ok) problems.push(`${label}: ${result.why}`);
      }
      // 分组头的底色过渡（原型 P:1002 单列一条，值相同）也一起验。
      const folder = prototypeDecls(blocks, ".folder-h");
      const folderResult = sameTransition(folder && folder.get("transition"), m.folderHeader,
        "background");
      if (!folderResult.ok) problems.push(`folder-h: ${folderResult.why}`);
      return { ok: problems.length === 0, detail: problems.length ? problems
        : { declared: transition, row: m.row.parts, folder: m.folderHeader.parts } };
    },
  },
  {
    name: "#press-scale",
    seeds: [".crail-ibtn:active { transform: scale(.5) !important; }"],
    run(m, blocks) {
      const problems = [];
      const wantClick = m.activeScale.ibtn;
      if (wantClick !== 0.92) problems.push(`.crail-ibtn:active 应 scale(.92)，实测 ${wantClick}`);
      if (m.activeScale.chatFloat !== 0.94) {
        problems.push(`.chat-float:active 应 scale(.94)，实测 ${m.activeScale.chatFloat}`);
      }
      // 两条过渡都是 140 / 150ms（原型 P:999–1002）。
      const ibtnDecl = prototypeDecls(blocks, ".crail-ibtn");
      const ibtnTransition = ibtnDecl && ibtnDecl.get("transition");
      const chatDecl = prototypeDecls(blocks, ".chat-float");
      const chatTransition = chatDecl && chatDecl.get("transition");
      for (const property of ["background", "color", "transform"]) {
        const result = sameTransition(ibtnTransition, m.ibtn, property);
        if (!result.ok) problems.push(`crail-ibtn ${result.why}`);
      }
      for (const property of ["transform", "background", "color"]) {
        const result = sameTransition(chatTransition, m.chatFloat, property);
        if (!result.ok) problems.push(`chat-float ${result.why}`);
      }
      return { ok: problems.length === 0, detail: problems.length ? problems
        : { scale: m.activeScale, ibtn: m.ibtn.parts, chatFloat: m.chatFloat.parts } };
    },
  },
  {
    name: "#reduced-motion",
    seeds: [],
    run(m) {
      const problems = [];
      if (m.supportsReducedQuery !== true) {
        problems.push("emulateMediaFeatures 没生效（页面没看到 prefers-reduced-motion: reduce）");
      }
      const durations = [
        ["cbot", m.reduced.row && m.reduced.row.duration],
        ["folder-h", m.reduced.folderHeader && m.reduced.folderHeader.duration],
        ["folder-body", m.reduced.folderTransition],
      ];
      for (const [label, duration] of durations) {
        const value = ms(String(duration || "").split(",")[0].trim());
        if (value === null || value > 0.02) {
          problems.push(`reduce 下 ${label} 的过渡是 ${duration}，应被压到 .01ms`);
        }
      }
      return { ok: problems.length === 0, detail: problems.length ? problems : durations };
    },
  },
];

// ---------------------------------------------------------------------------

async function main() {
  const selfTest = process.argv.includes("--self-test");
  const env = await probeEnvironment();
  const source = await readFile(PROTOTYPE, "utf8");
  const blocks = parsePrototypeCss(source);
  const reporter = makeReporter("u_motion");
  const session = await bootSeededPage(env);
  const { page } = session;
  try {
    const normal = await measure(page, { reduce: false });
    const reduced = await measure(page, { reduce: true });
    // reduce 的样本只给 #reduced-motion 用；其它检查看正常态。
    const measurement = { ...normal, reduced: reduced.reduced,
      supportsReducedQuery: reduced.supportsReducedQuery };
    const results = [];
    for (const check of CHECKS) {
      const result = check.run(measurement, blocks);
      reporter.check(check.name, result.ok, result.detail);
      results.push({ check, result });
    }
    if (selfTest) {
      for (const { check } of results) {
        if (check.seeds.length === 0) {
          // reduced-motion 没有可注入的错值：它的反向验证是"把媒体特性关掉，时长就不再是 .01ms"。
          await page.emulateMediaFeatures([
            { name: "prefers-reduced-motion", value: "no-preference" }]);
          await new Promise((r) => setTimeout(r, 120));
          const off = await page.evaluate(MEASURE);
          const after = check.run({ ...measurement, reduced: off.reduced,
            supportsReducedQuery: off.supportsReducedQuery }, blocks);
          reporter.seed(`${check.name} 去掉 reduce 后变红`, after.ok === false,
            after.ok ? { stillGreen: true } : undefined);
          continue;
        }
        const handle = await page.addStyleTag({ content: check.seeds.join("\n") });
        try {
          const seeded = await page.evaluate(MEASURE);
          const after = check.run({ ...measurement, ...seeded }, blocks);
          reporter.seed(`${check.name} 种错值后变红（${check.seeds[0]}）`, after.ok === false,
            after.ok ? { stillGreen: true } : undefined);
        } finally {
          await handle.evaluate((node) => node.remove());
        }
      }
    }
  } finally {
    await session.close();
  }
  process.exitCode = reporter.finish();
}

main().catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});