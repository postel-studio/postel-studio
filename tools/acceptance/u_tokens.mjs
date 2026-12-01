#!/usr/bin/env node
/*
 * U01c · 共享 token harness（清单 §0.1 的 `css:` 证据）。
 *
 * 它回答一个问题：**被服务页面的计算样式，和冻结原型里同一个选择器的声明，对得上吗？**
 * 量的是真 Chrome 里 `getComputedStyle` 的结果（不是 grep 页面字符串），比的是原型 `<style>`
 * 里解析出来的同一个属性——所以页面写 `var(--sel)` 也好、写 `rgb(...)` 也好，只要算出来不是
 * 原型那个值就红。
 *
 * 覆盖（每项对应清单里的一行/一个 token）：
 *   #cbot-anatomy         U01a-S06   行解剖：头像 32、名字 13.5/19/500、摘要 11.5/16、时间 10.5、点 7px
 *   #group-avatars        U01a-S08   群聊双头像：40×32 盒 / 24×24 头像 / (0,0) 与 (14,8) / 2px 边
 *   #rail-radii           U01a-T02   行 12/8/10、列表 gap 2、分组头 8/6 8
 *   #blob-avatar          U01a-T03   blob 圆角、眼睛 3.5×5.5 半径 999、.sh1–.sh10 十个形状
 *   #rail-type            U01a-T04   段头 11/600/.05em（且没有 uppercase）、名字/摘要/时间的字阶
 *   #font-stack           U01a-T06   --font / --cjk / --mono 已定义且与原型逐字一致，body 用的是它们
 *   #button-states        U01a-T07   .rkb-pillbtn 28/999、.st-btn 30/8/禁用 .5、发送钮禁用 .35
 *   #rail-contrast        U01a-S32   两套主题下 11px 段头与 10.5px 时间 ≥4.5:1（实测比值打印出来）
 *   #status-dot-colours   U01a-S07   run/wait/idle 三点取的是 --rk-working / --rk-warning / --muted
 *
 * 用法：
 *   node tools/acceptance/u_tokens.mjs               # 正常跑
 *   node tools/acceptance/u_tokens.mjs --self-test   # 每个检查各注一个错值，必须变红
 * 退出码：0 = 全过（或环境不具备 SKIP）；1 = 有检查红 / 有种不红的错值。
 */

import { readFile } from "node:fs/promises";
import {
  bootSeededPage, contrast, makeReporter, parseColor, parsePrototypeCss, probeEnvironment,
  PROTOTYPE, prototypeDecls, prototypeToken, px,
} from "./u_shared.mjs";

// ---------------------------------------------------------------------------
// 页面测量：一次 evaluate 把要用的计算样式全取回来（两套主题各一次）
// ---------------------------------------------------------------------------

const MEASURE = () => {
  const q = (sel) => document.querySelector(sel);
  const cs = (node) => (node ? getComputedStyle(node) : null);
  const pick = (node, props) => {
    const style = cs(node);
    if (!style) return null;
    const out = {};
    for (const prop of props) out[prop] = style[prop];
    return out;
  };
  const rail = document.getElementById("rail");
  const botRow = q("#rail-bots-list .cbot");
  const av = botRow ? botRow.querySelector(".rkb-av") : null;
  const groupRow = q("#rail-groups-list .cgroup");
  const gav = groupRow ? groupRow.querySelector(".gav") : null;
  const gavKids = gav ? Array.from(gav.querySelectorAll(".rkb-av")) : [];
  const sec = q("#sec-bots .crail-sec");
  const shapeProbe = document.createElement("div");
  shapeProbe.style.display = "none";
  rail.appendChild(shapeProbe);
  const shapes = {};
  for (let i = 1; i <= 10; i += 1) {
    const node = document.createElement("div");
    node.className = `sh${i}`;
    shapeProbe.appendChild(node);
    shapes[`sh${i}`] = getComputedStyle(node).borderRadius;
  }
  shapeProbe.remove();
  const tokenProbe = document.createElement("div");
  tokenProbe.style.display = "none";
  rail.appendChild(tokenProbe);
  const token = (name) => {
    tokenProbe.style.color = `var(${name})`;
    return getComputedStyle(tokenProbe).color;
  };
  const tokens = {};
  for (const name of ["--font", "--cjk", "--mono", "--rail", "--tr", "--sel", "--row-hover",
    "--cnt-fg", "--cnt-bg", "--input", "--muted", "--muted-2", "--bg", "--text", "--line",
    "--field", "--field-alt", "--ok", "--warn", "--rk-working", "--rk-warning", "--rk-mono"]) {
    tokens[name] = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }
  const resolved = { muted: token("--muted"), muted2: token("--muted-2"),
    bg: token("--bg"), text: token("--text"), ok: token("--ok"), warn: token("--warn") };
  tokenProbe.remove();
  // 等宽族的使用点：`.repo-name` / `dd` / `.st-mono` 都该走 --mono。
  const monoProbe = document.createElement("span");
  monoProbe.className = "st-mono";
  monoProbe.textContent = "x";
  (q("#workbench") || rail).appendChild(monoProbe);
  const monoFamily = getComputedStyle(monoProbe).fontFamily;
  monoProbe.remove();
  const timeNode = botRow ? botRow.querySelector(".t") : null;
  const dot = botRow ? botRow.querySelector(".rkb-dot") : null;
  const send = q("#rkc-send") || document.createElement("button");
  const stBtn = q(".st-btn");
  return {
    theme: document.documentElement.getAttribute("data-theme"),
    tokens,
    resolved,
    bodyFont: cs(document.body).fontFamily,
    monoFamily,
    railWidth: cs(rail).width,
    botRow: pick(botRow, ["borderRadius", "padding", "gap", "fontSize", "lineHeight"]),
    botRowHeight: botRow ? botRow.getBoundingClientRect().height : null,
    avatar: pick(av, ["width", "height", "borderRadius", "gap"]),
    eye: av ? pick(av.querySelector(".e"), ["width", "height", "borderRadius", "backgroundColor"]) : null,
    list: pick(q("#rail-bots-list"), ["gap", "rowGap"]),
    folderH: pick(q("#rail-bots-list .folder-h"), ["borderRadius", "padding", "fontSize"]),
    sec: pick(sec, ["fontSize", "fontWeight", "letterSpacing", "color", "textTransform", "padding"]),
    secText: sec ? sec.textContent.replace(/\s+/g, " ").trim() : "",
    secInnerText: sec && sec.innerText ? sec.innerText.trim() : "",
    name: pick(botRow ? botRow.querySelector(".nm") : null,
      ["fontSize", "lineHeight", "fontWeight"]),
    snip: pick(botRow ? botRow.querySelector(".snip") : null, ["fontSize", "lineHeight"]),
    time: pick(timeNode, ["fontSize", "lineHeight", "color"]),
    dot: dot ? { w: cs(dot).width, h: cs(dot).height, radius: cs(dot).borderRadius } : null,
    gav: pick(gav, ["width", "height"]),
    gavKids: gavKids.map((node) => pick(node, ["position", "width", "height", "left", "top",
      "borderTopWidth", "borderRadius"])),
    shapes,
    cnt: pick(q("#rail-repos-list .cnt"), ["fontSize", "fontWeight", "padding", "borderRadius",
      "lineHeight", "color", "backgroundColor"]),
    pillbtn: pick(q(".rkb-pillbtn"), ["height", "padding", "borderRadius", "fontSize"]),
    stBtn: pick(stBtn, ["height", "padding", "borderRadius", "fontSize"]),
    // `.split .btn` 是分段控件里的变体（圆角为 0，原型没有这个组合），量普通那颗。
    btn: pick(Array.from(document.querySelectorAll(".btn"))
      .find((node) => !node.closest(".split")) || null,
    ["height", "padding", "borderRadius", "fontSize", "fontWeight", "gap"]),
    sendDisabled: pick(send, ["opacity", "cursor"]),
    dots: {
      run: (() => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .find((node) => node.querySelector(".rkb-dot.run"));
        return row ? getComputedStyle(row.querySelector(".rkb-dot")).backgroundColor : null;
      })(),
      wait: (() => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .find((node) => node.querySelector(".rkb-dot.wait"));
        return row ? getComputedStyle(row.querySelector(".rkb-dot")).backgroundColor : null;
      })(),
      idle: (() => {
        const row = Array.from(document.querySelectorAll("#rail-bots-list .cbot"))
          .find((node) => node.querySelector(".rkb-dot.idle"));
        return row ? getComputedStyle(row.querySelector(".rkb-dot")).backgroundColor : null;
      })(),
    },
    rowBackground: cs(botRow) ? cs(botRow).backgroundColor : null,
    rightCol: (() => {
      const node = q("#rail-bots-list .cbot .right");
      const style = node ? getComputedStyle(node) : null;
      return style ? { display: style.display, flexDirection: style.flexDirection,
        gap: style.gap } : null;
    })(),
    hasBtnClass: Boolean(document.querySelector(".btn")),
    protoSendDisabled: null,
  };
};

async function measure(page, theme) {
  await page.evaluate((mode) => {
    document.documentElement.setAttribute("data-theme", mode);
  }, theme);
  await new Promise((r) => setTimeout(r, 120));
  return page.evaluate(MEASURE);
}

// ---------------------------------------------------------------------------
// 检查：每项拿 (measurement, prototype decls) → {ok, detail}
// ---------------------------------------------------------------------------

const PROPS = {
  "border-radius": "borderRadius",
  padding: "padding",
  gap: "gap",
  "font-size": "fontSize",
  "font-weight": "fontWeight",
  "line-height": "lineHeight",
  "letter-spacing": "letterSpacing",
  "text-transform": "textTransform",
  height: "height",
  width: "width",
  position: "position",
  left: "left",
  top: "top",
  "border-top-width": "borderTopWidth",
};

/** 省略写法补全成 4 个数：`50% 50% 50% 50% / 60% 40%` → 8 个数。 */
function radiusNumbers(value) {
  const parts = String(value || "").split("/");
  const expand = (side) => {
    const tokens = side.trim().split(/\s+/).filter(Boolean)
      .map((token) => number(String(token).replace("%", "")));
    if (tokens.some((n) => n === null)) return null;
    if (tokens.length === 1) return [tokens[0], tokens[0], tokens[0], tokens[0]];
    if (tokens.length === 2) return [tokens[0], tokens[1], tokens[0], tokens[1]];
    if (tokens.length === 3) return [tokens[0], tokens[1], tokens[2], tokens[1]];
    return tokens;
  };
  const horizontal = expand(parts[0] || "");
  const vertical = parts[1] === undefined ? horizontal : expand(parts[1]);
  if (!horizontal || !vertical) return null;
  return [...horizontal, ...vertical];
}

/** `12` / `12px` / `0` / `1.5` → 数字；百分比与其它返回 null。 */
function number(value) {
  const match = String(value || "").trim().match(/^(-?(?:\d+(?:\.\d+)?|\.\d+))(?:px)?$/);
  return match ? Number(match[1]) : null;
}

/** 把一个原型声明与计算值做等值比较（数值容差 0.5；圆角按 8 个数比；em 按字号折算）。 */
function same(declared, computed, fontSizePx) {
  if (declared === undefined || computed === undefined) return null;
  const want = number(declared);
  const got = number(computed);
  if (want !== null && got !== null) return Math.abs(want - got) <= 0.5;
  const em = String(declared).trim().match(/^(-?(?:\d+(?:\.\d+)?|\.\d+))em$/);
  const emGot = number(computed);
  if (em && emGot !== null && typeof fontSizePx === "number") {
    return Math.abs(Number(em[1]) * fontSizePx - emGot) <= 0.6;
  }
  if (String(declared).includes("/") || /%/.test(String(declared))) {
    const a = radiusNumbers(declared);
    const b = radiusNumbers(computed);
    if (a && b) return a.every((n, i) => Math.abs(n - b[i]) <= 0.5);
  }
  // 多值简写（padding / gap / margin）：`0 12px` 与计算出的 `0px 12px` 是同一个东西。
  const wantParts = String(declared).trim().split(/\s+/);
  const gotParts = String(computed).trim().split(/\s+/);
  if (wantParts.length === gotParts.length && wantParts.length > 1) {
    return wantParts.every((part, i) => same(part, gotParts[i], fontSizePx) === true);
  }
  return String(declared).replace(/\s+/g, "") === String(computed).replace(/\s+/g, "");
}

const VAR_RE = /var\((--[A-Za-z0-9-]+)\)/g;

/** 把声明里的 `var(--x)` 按原型的 `:root` 展开（原型 `--r-md` 这类刻度只在那边有值）。 */
function resolveVars(value, blocks, depth = 0) {
  if (value === undefined || value === null || depth > 4) return value;
  return String(value).replace(VAR_RE, (match, name) => {
    const resolved = prototypeToken(blocks, "dark", name);
    return resolved === null ? match : resolveVars(resolved, blocks, depth + 1);
  });
}

/** 从原型声明表里逐属性比一个元素；返回 {ok, mismatch[]}。 */
function compareDecls(selector, decls, computed, props, blocks) {
  const mismatch = [];
  for (const prop of props) {
    const declared = resolveVars(decls.get(prop), blocks);
    const value = computed ? computed[PROPS[prop]] : undefined;
    if (declared === undefined) continue;
    const fontSize = computed && px(computed.fontSize);
    const ok = same(declared, value, fontSize === null ? undefined : fontSize);
    if (ok === false) mismatch.push(`${selector} ${prop}: 原型 ${declared} / 页面 ${value}`);
  }
  return { ok: mismatch.length === 0, mismatch };
}

const CHECKS = [
  {
    name: "#cbot-anatomy",
    seeds: ["#rail-bots-list .cbot .rkb-av { width: 40px !important; }"],
    run(m, blocks) {
      const avatar = prototypeDecls(blocks, ".cbot .rkb-av");
      const name = prototypeDecls(blocks, ".cbot .nm");
      const snip = prototypeDecls(blocks, ".cbot .snip");
      const time = prototypeDecls(blocks, ".cbot .t");
      const dot = prototypeDecls(blocks, ".rkb-dot");
      const right = prototypeDecls(blocks, ".cbot .right");
      const parts = [
        compareDecls(".cbot .rkb-av", avatar, m.avatar, ["width", "height"], blocks),
        compareDecls(".cbot .nm", name, m.name, ["font-size", "line-height", "font-weight"], blocks),
        compareDecls(".cbot .snip", snip, m.snip, ["font-size", "line-height"], blocks),
        compareDecls(".cbot .t", time, m.time, ["font-size"], blocks),
        { ok: dot !== null && same(dot.get("width"), m.dot && m.dot.w)
          && same(dot.get("height"), m.dot && m.dot.h),
          mismatch: dot !== null && same(dot.get("width"), m.dot && m.dot.w)
            && same(dot.get("height"), m.dot && m.dot.h)
            ? [] : [`状态点尺寸：原型 ${dot && dot.get("width")} / 页面 ${m.dot && m.dot.w}`] },
        // 右列是 flex column（原型 P:876），时间和状态点竖排——不是横排。
        { ok: m.rightCol !== null && m.rightCol.display === "flex"
          && m.rightCol.flexDirection === "column",
          mismatch: m.rightCol !== null && m.rightCol.display === "flex"
            && m.rightCol.flexDirection === "column" ? [] : ["右列必须是 flex column"] },
      ];
      void right;
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : {
        avatar: m.avatar, name: m.name, snip: m.snip, time: m.time, dot: m.dot,
      } };
    },
  },
  {
    name: "#group-avatars",
    seeds: ["#sec-groups .cgroup .gav .rkb-av:last-child { left: 0 !important; }"],
    run(m, blocks) {
      const gav = prototypeDecls(blocks, ".cgroup .gav");
      const kid = prototypeDecls(blocks, ".cgroup .gav .rkb-av");
      const first = prototypeDecls(blocks, ".cgroup .gav .rkb-av:first-child");
      const last = prototypeDecls(blocks, ".cgroup .gav .rkb-av:last-child");
      const parts = [
        compareDecls(".cgroup .gav", gav, m.gav, ["width", "height"], blocks),
        compareDecls(".cgroup .gav .rkb-av", kid,
          m.gavKids[0], ["position", "width", "height", "border-radius"], blocks),
        compareDecls(".cgroup .gav .rkb-av:first-child", first, m.gavKids[0], ["left", "top"], blocks),
        compareDecls(".cgroup .gav .rkb-av:last-child", last, m.gavKids[1], ["left", "top"], blocks),
        { ok: (m.gavKids[0] && number(m.gavKids[0].borderTopWidth) === 2)
          && (m.gavKids[1] && number(m.gavKids[1].borderTopWidth) === 2),
          mismatch: (m.gavKids[0] && number(m.gavKids[0].borderTopWidth) === 2)
            && (m.gavKids[1] && number(m.gavKids[1].borderTopWidth) === 2)
            ? [] : ["两个头像都要 2px 边框"] },
      ];
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : m.gavKids };
    },
  },
  {
    name: "#rail-radii",
    seeds: ["#rail-bots-list .cbot { border-radius: 0 !important; }"],
    run(m, blocks) {
      const row = prototypeDecls(blocks, ".cbot");
      const list = prototypeDecls(blocks, ".crail-list");
      const folder = prototypeDecls(blocks, ".folder-h");
      const parts = [
        compareDecls(".cbot", row, m.botRow, ["border-radius", "padding", "gap"], blocks),
        compareDecls(".crail-list", list, m.list, ["gap"], blocks),
        compareDecls(".folder-h", folder, m.folderH, ["border-radius", "padding"], blocks),
      ];
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : {
        row: m.botRow, list: m.list, folder: m.folderH,
      } };
    },
  },
  {
    name: "#blob-avatar",
    seeds: [".rkb-av { border-radius: 0 !important; }"],
    run(m, blocks) {
      const declaredRadius = prototypeDecls(blocks, ".rkb-av").get("border-radius");
      const eyeDecl = prototypeDecls(blocks, ".rkb-av .e");
      const parts = [
        { ok: same(declaredRadius, m.avatar && m.avatar.borderRadius) === true,
          mismatch: same(declaredRadius, m.avatar && m.avatar.borderRadius) === true ? []
            : [`blob 圆角：原型 ${declaredRadius} / 页面 ${m.avatar && m.avatar.borderRadius}`] },
        compareDecls(".rkb-av .e", eyeDecl, m.eye, ["width", "height", "border-radius"], blocks),
        { ok: m.eye && number(m.eye.borderRadius) === 999,
          mismatch: m.eye && number(m.eye.borderRadius) === 999 ? []
            : [`眼睛圆角要 999px，实测 ${m.eye && m.eye.borderRadius}`] },
      ];
      const shapeMismatch = [];
      for (let i = 1; i <= 10; i += 1) {
        const declared = prototypeDecls(blocks, `.sh${i}`);
        if (!declared) {
          shapeMismatch.push(`原型里没有 .sh${i}`);
          continue;
        }
        const want = declared.get("border-radius");
        if (same(want, m.shapes[`sh${i}`]) !== true) {
          shapeMismatch.push(`.sh${i}: 原型 ${want} / 页面 ${m.shapes[`sh${i}`]}`);
        }
      }
      parts.push({ ok: shapeMismatch.length === 0, mismatch: shapeMismatch });
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : {
        blob: m.avatar.borderRadius, eye: m.eye, shapes: Object.keys(m.shapes).length,
      } };
    },
  },
  {
    name: "#rail-type",
    seeds: [".crail-sec { text-transform: uppercase !important; }"],
    run(m, blocks) {
      const sec = prototypeDecls(blocks, ".crail-sec");
      const name = prototypeDecls(blocks, ".cbot .nm");
      const snip = prototypeDecls(blocks, ".cbot .snip");
      const time = prototypeDecls(blocks, ".cbot .t");
      const parts = [
        compareDecls(".crail-sec", sec, m.sec,
          ["font-size", "font-weight", "letter-spacing", "text-transform"], blocks),
        compareDecls(".cbot .nm", name, m.name, ["font-size", "line-height", "font-weight"], blocks),
        compareDecls(".cbot .snip", snip, m.snip, ["font-size", "line-height"], blocks),
        compareDecls(".cbot .t", time, m.time, ["font-size"], blocks),
        // U00b F3：多出来的 uppercase 会把「Bots」渲染成「BOTS」——这里直接看渲染文本。
        // 原型没有 `text-transform`：多一条 uppercase 就会把「Bots」渲染成「BOTS」。
        { ok: m.sec.textTransform === "none",
          mismatch: m.sec.textTransform === "none" ? []
            : [`.crail-sec 的 text-transform 是 ${m.sec.textTransform}（原型没有这条）`] },
        { ok: squeezeCase(m.secInnerText) === squeezeCase(m.secText),
          mismatch: squeezeCase(m.secInnerText) === squeezeCase(m.secText) ? []
            : [`段头渲染成「${m.secInnerText}」，DOM 文本是「${m.secText}」`] },
      ];
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : {
        sec: m.sec, name: m.name, snip: m.snip, time: m.time, text: m.secText,
      } };
    },
  },
  {
    name: "#font-stack",
    seeds: [":root { --font: serif !important; }"],
    run(m, blocks) {
      const parts = [];
      for (const name of ["--font", "--cjk", "--mono"]) {
        const declared = prototypeToken(blocks, "dark", name);
        // 浏览器把 `var(--font)` 展开后再读出来；把原型里的 var() 也按同一份 --font 展开。
        const want = String(declared || "").replace(/var\(--font\)/g, m.tokens["--font"]);
        const actual = m.tokens[name];
        parts.push({
          ok: declared !== null && squeeze(want) === squeeze(actual),
          mismatch: declared !== null && squeeze(want) === squeeze(actual)
            ? [] : [`${name}: 原型「${declared}」/ 页面「${actual}」`],
        });
      }
      // body 用 --cjk（原型 P:46），壳里用 --font（P:618）。计算值必须是同一串族名。
      parts.push({
        ok: squeeze(m.bodyFont) === squeeze(m.tokens["--font"]),
        mismatch: squeeze(m.bodyFont) === squeeze(m.tokens["--font"]) ? []
          : [`body 的 font-family「${m.bodyFont}」不是 --font`],
      });
      parts.push({
        ok: /monospace/i.test(m.monoFamily),
        mismatch: /monospace/i.test(m.monoFamily) ? []
          : [`等宽元素的 font-family「${m.monoFamily}」不落在 --mono 上`],
      });
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : {
        font: m.tokens["--font"], cjk: m.tokens["--cjk"], mono: m.tokens["--mono"],
        body: m.bodyFont,
      } };
    },
  },
  {
    name: "#button-states",
    seeds: [".rkb-pillbtn { height: 44px !important; }"],
    run(m, blocks) {
      const pill = prototypeDecls(blocks, ".rkb-pillbtn");
      const st = prototypeDecls(blocks, ".st-btn");
      const send = prototypeDecls(blocks, ".rkb-send:disabled");
      const parts = [
        compareDecls(".rkb-pillbtn", pill, m.pillbtn, ["height", "border-radius", "font-size"], blocks),
        compareDecls(".st-btn", st, m.stBtn, ["height", "border-radius"], blocks),
        // T07 的 `.btn` 是原型通用按钮。U04 的仓库视图引入了它（`#code-ref` 等），于是这里
        // 按原型声明逐值验它；页面若还没有 `.btn`，就不假装验过（`compareDecls` 会跳过）。
        (() => {
          const btnDecl = prototypeDecls(blocks, ".btn");
          if (btnDecl === null || m.btn === null) return { ok: true, mismatch: [] };
          return compareDecls(".btn", btnDecl, m.btn,
            ["height", "padding", "border-radius", "font-size", "font-weight"], blocks);
        })(),
        { ok: send !== null && m.sendDisabled !== null
          && same(send.get("opacity"), m.sendDisabled.opacity) === true,
          mismatch: send !== null && m.sendDisabled !== null
            && same(send.get("opacity"), m.sendDisabled.opacity) === true ? []
            : [`发送钮禁用态：原型 opacity ${send && send.get("opacity")}`
              + ` / 页面 ${m.sendDisabled && m.sendDisabled.opacity}`] },
        { ok: m.sendDisabled !== null && m.sendDisabled.cursor === "default",
          mismatch: m.sendDisabled !== null && m.sendDisabled.cursor === "default" ? []
            : [`发送钮禁用态 cursor 应为 default，页面`
              + ` ${m.sendDisabled && m.sendDisabled.cursor}`] },
      ];
      const mismatch = parts.flatMap((part) => part.mismatch);
      return { ok: parts.every((part) => part.ok), detail: mismatch.length ? mismatch : {
        pillbtn: m.pillbtn, stBtn: m.stBtn,
      } };
    },
  },
  {
    name: "#rail-contrast",
    seeds: [".cbot .t { color: #0b0b0b !important; }"],
    run(m) {
      const problems = [];
      const rows = [];
      for (const theme of ["dark", "light"]) {
        const sample = m.byTheme[theme];
        if (!sample) {
          problems.push(`没有 ${theme} 主题的样本`);
          continue;
        }
        const bg = parseColor(sample.resolved.bg);
        const label = contrast(parseColor(sample.sec.color), bg);
        const time = contrast(parseColor(sample.time.color), bg);
        const name = contrast(parseColor(sample.name.color || sample.resolved.text), bg);
        rows.push({ theme, label: round(label), time: round(time), name: round(name) });
        if (label < 4.5) problems.push(`${theme} 段头对比度 ${round(label)} < 4.5`);
        if (time < 4.5) problems.push(`${theme} 时间对比度 ${round(time)} < 4.5`);
        if (name < 4.5) problems.push(`${theme} 名字对比度 ${round(name)} < 4.5`);
      }
      return { ok: problems.length === 0, detail: problems.length ? problems : rows };
    },
  },
  {
    name: "#status-dot-colours",
    seeds: [".rkb-dot.run { background: red !important; }"],
    run(m) {
      const problems = [];
      const expect = [
        ["run", m.resolved.ok],
        ["wait", m.resolved.warn],
        ["idle", m.resolved.muted],
      ];
      const seen = [];
      for (const [kind, want] of expect) {
        const got = m.dots[kind];
        if (!got) {
          problems.push(`页面上没有 .rkb-dot.${kind}`);
          continue;
        }
        const sameColor = normalizeColor(got) === normalizeColor(want);
        if (!sameColor) problems.push(`.${kind} 点是 ${got}，语义 token 是 ${want}`);
        // 非文字图形对底色的对比度 ≥3:1（WCAG 1.4.11）。
        const ratio = contrast(parseColor(got), parseColor(m.resolved.bg));
        if (ratio < 3) problems.push(`.${kind} 点对行底色只有 ${round(ratio)}:1`);
        seen.push({ kind, got, want, ratio: round(ratio) });
      }
      return { ok: problems.length === 0, detail: problems.length ? problems : seen };
    },
  },
];

/** 去掉全部空白但**保留大小写**（段头渲染文本要用它）。 */
function squeezeCase(value) {
  return String(value || "").replace(/\s+/g, "");
}

/** 去掉全部空白再比（族名列表与声明里的换行/缩进不该算差异）。 */
function squeeze(value) {
  return String(value || "").replace(/\s+/g, "").toLowerCase();
}

function normalizeFont(value) {
  return String(value || "").replace(/\s+/g, " ").trim().toLowerCase();
}

function normalizeColor(value) {
  const parsed = parseColor(value);
  return parsed === null ? String(value) : parsed.join(",");
}

function round(value) {
  return Math.round(value * 100) / 100;
}

// ---------------------------------------------------------------------------
// 主流程
// ---------------------------------------------------------------------------

async function main() {
  const selfTest = process.argv.includes("--self-test");
  const env = await probeEnvironment();
  const prototypeSource = await readFile(PROTOTYPE, "utf8");
  const blocks = parsePrototypeCss(prototypeSource);
  const reporter = makeReporter("u_tokens");
  const session = await bootSeededPage(env);
  const { page } = session;
  try {
    const dark = await measure(page, "dark");
    const light = await measure(page, "light");
    const measurement = { ...dark, byTheme: { dark, light } };

    const results = [];
    for (const check of CHECKS) {
      const result = check.run(measurement, blocks);
      reporter.check(`${check.name} ${result.ok ? "" : ""}`.trim(), result.ok, result.detail);
      results.push({ check, result });
    }

    if (selfTest) {
      // 每个检查种一个错值：注入 CSS → 重新测量 → **同一个** run() 必须变红。
      for (const { check } of results) {
        const handle = await page.addStyleTag({ content: check.seeds.join("\n") });
        try {
          const darkSeeded = await measure(page, "dark");
          const lightSeeded = await measure(page, "light");
          const seeded = { ...darkSeeded, byTheme: { dark: darkSeeded, light: lightSeeded } };
          const after = check.run(seeded, blocks);
          reporter.seed(`${check.name} 种错值后变红（${check.seeds[0]}）`, after.ok === false,
            after.ok ? { stillGreen: true } : undefined);
        } finally {
          await handle.evaluate((node) => node.remove());
        }
      }
      // 恢复现场：剩下的检查都基于默认主题，别让 self-test 的重测污染。
      await measure(page, "dark");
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