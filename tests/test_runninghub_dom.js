// 单元测试：RunningHub International (www.runninghub.ai/runow/) 插件 DOM 自动化与网络观察
// 运行：node tests/test_runninghub_dom.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const ROOT = path.join(__dirname, "..");
const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "extension", "manifest.json"), "utf8"));
const proxySrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "flow-proxy.js"), "utf8");
const rhUiSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "runninghub-ui.js"), "utf8");

function makeNode(tagName, { id = "", classes = [], attrs = {}, text = "", disabled = false, children = [] } = {}) {
  const listeners = new Map();
  const classListSet = new Set(classes);
  const childList = [];
  const node = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    id,
    _attrs: { ...attrs },
    disabled: !!disabled,
    dataset: {},
    style: {},
    parentNode: null,
    parentElement: null,
    children: childList,
    childNodes: childList,
    files: null,
    _text: text,
    rect: { left: 100, top: 100, width: 220, height: 24, right: 320, bottom: 124 },
    getBoundingClientRect() { return this.rect; },
    classList: {
      add: (c) => classListSet.add(c),
      remove: (c) => classListSet.delete(c),
      contains: (c) => classListSet.has(c)
    },
    get className() { return Array.from(classListSet).join(" "); },
    set className(v) {
      classListSet.clear();
      String(v || "").split(/\s+/).filter(Boolean).forEach((c) => classListSet.add(c));
    },
    get textContent() {
      if (childList.length === 0) return this._text;
      return childList.map((c) => (c.nodeType === 3 ? c.data : c.textContent)).join("");
    },
    set textContent(v) {
      childList.length = 0;
      this._text = String(v ?? "");
    },
    getAttribute(k) {
      if (k === "class") return this.className;
      if (k === "id") return this.id || (Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null);
      return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
    },
    setAttribute(k, v) {
      if (k === "class") this.className = v;
      else {
        if (k === "id") this.id = String(v);
        this._attrs[k] = String(v);
      }
    },
    removeAttribute(k) {
      if (k === "class") this.className = "";
      else {
        if (k === "id") this.id = "";
        delete this._attrs[k];
      }
    },
    hasAttribute(k) {
      if (k === "disabled") return !!this.disabled || Object.prototype.hasOwnProperty.call(this._attrs, k);
      return Object.prototype.hasOwnProperty.call(this._attrs, k);
    },
    appendChild(child) {
      if (child.nodeType === 11) {
        for (const sub of [...child.childNodes]) this.appendChild(sub);
        return child;
      }
      child.parentNode = this;
      child.parentElement = this;
      childList.push(child);
      return child;
    },
    replaceChildren(...nodes) {
      childList.length = 0;
      this._text = "";
      for (const n of nodes) this.appendChild(n);
    },
    remove() {
      if (this.parentNode) {
        const idx = this.parentNode.childNodes.indexOf(this);
        if (idx !== -1) this.parentNode.childNodes.splice(idx, 1);
      }
      this.parentNode = null;
      this.parentElement = null;
    },
    get firstElementChild() { return childList.find((c) => c.nodeType === 1) || null; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type);
      if (!arr) return;
      const idx = arr.indexOf(fn);
      if (idx !== -1) arr.splice(idx, 1);
    },
    dispatchEvent(ev) {
      const e = ev || { type: "" };
      e.target = e.target || this;
      e.currentTarget = this;
      for (const fn of (listeners.get(e.type) || []).slice()) fn.call(this, e);
      return true;
    },
    focus() {},
    click() {
      if (this.disabled) return;
      this.dispatchEvent({ type: "click" });
    },
    matches(selector) {
      return splitCommaSelectors(selector).some((p) => matchesChain(this, p));
    },
    closest(selector) {
      let cur = this;
      while (cur && cur.nodeType === 1) {
        if (cur.matches(selector)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    },
    querySelectorAll(sel) {
      const parts = splitCommaSelectors(sel);
      const out = [];
      const seen = new Set();
      const visit = (cur) => {
        for (const ch of cur.childNodes) {
          if (ch.nodeType !== 1) continue;
          for (const part of parts) {
            if (matchesChain(ch, part) && !seen.has(ch)) {
              seen.add(ch);
              out.push(ch);
              break;
            }
          }
          visit(ch);
        }
      };
      visit(this);
      return out;
    }
  };
  for (const ch of children) node.appendChild(ch);
  return node;
}

function splitCommaSelectors(sel) {
  const res = [];
  let cur = "";
  let inBracket = 0;
  let quote = "";
  for (const ch of sel) {
    if (quote) {
      cur += ch;
      if (ch === quote) quote = "";
      continue;
    }
    if (ch === "'" || ch === '"') { quote = ch; cur += ch; continue; }
    if (ch === "[") inBracket++;
    if (ch === "]") inBracket = Math.max(0, inBracket - 1);
    if (ch === "," && !inBracket) { res.push(cur.trim()); cur = ""; continue; }
    cur += ch;
  }
  if (cur.trim()) res.push(cur.trim());
  return res;
}

function matchSingleSelector(el, simple) {
  let s = simple.trim();
  if (!s) return true;
  // Support :not(...)
  const notMatch = s.match(/:not\(([^)]+)\)/);
  if (notMatch) {
    if (matchSingleSelector(el, notMatch[1])) return false;
    s = s.replace(notMatch[0], "");
  }
  const tagM = s.match(/^[a-zA-Z0-9_-]+/);
  if (tagM) {
    if (el.tagName.toLowerCase() !== tagM[0].toLowerCase()) return false;
    s = s.slice(tagM[0].length);
  }
  for (const idM of s.matchAll(/#([a-zA-Z0-9_-]+)/g)) {
    if (el.id !== idM[1]) return false;
  }
  const noAttr = s.replace(/\[[^\]]+\]/g, "");
  for (const clsM of noAttr.matchAll(/\.([a-zA-Z0-9_-]+)/g)) {
    if (!el.classList.contains(clsM[1])) return false;
  }
  for (const attrM of s.matchAll(/\[([^\]=*\^$|~]+)(?:([*^$|~]?=)(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g)) {
    const key = attrM[1].trim();
    const op = attrM[2];
    const val = attrM[3] ?? attrM[4] ?? attrM[5];
    const actual = el.getAttribute(key);
    if (actual === null) return false;
    if (op === "=" && actual !== val) return false;
    if (op === "*=" && !actual.includes(val)) return false;
  }
  return true;
}

function matchesChain(el, chain) {
  const parts = chain.trim().split(/\s+/);
  if (!matchSingleSelector(el, parts[parts.length - 1])) return false;
  let cur = el.parentNode;
  for (let i = parts.length - 2; i >= 0; i--) {
    while (cur && cur.nodeType === 1 && !matchSingleSelector(cur, parts[i])) {
      cur = cur.parentNode;
    }
    if (!cur || cur.nodeType !== 1) return false;
    cur = cur.parentNode;
  }
  return true;
}

function buildRunowHarness({ feeText = "120", initialFallbackFab = false, onExtensionCall = null, onRelayWsMessage = null, fetchImpl = null, pageTitle = "RunningHub" } = {}) {
  const body = makeNode("body");
  const doc = makeNode("html", { children: [body] });
  doc.title = pageTitle;
  doc.readyState = "complete";
  doc.body = body;
  doc.documentElement = doc;
  doc.createElement = (tag) => makeNode(tag);
  doc.createElementNS = (_ns, tag) => makeNode(tag);
  doc.createTextNode = (txt) => ({ nodeType: 3, data: String(txt ?? ""), textContent: String(txt ?? ""), parentNode: null });
  doc.createDocumentFragment = () => {
    const frag = {
      nodeType: 11,
      childNodes: [],
      appendChild(ch) {
        if (ch && ch.nodeType === 11) {
          for (const sub of [...ch.childNodes]) this.appendChild(sub);
          return ch;
        }
        this.childNodes.push(ch);
        return ch;
      }
    };
    return frag;
  };
  doc.createRange = () => ({ selectNodeContents() {}, collapse() {} });
  doc.getElementById = (id) => doc.querySelector(`#${id}`);

  if (initialFallbackFab) {
    body.appendChild(makeNode("div", { id: "flow-batch-fab", text: "+" }));
  }

  // Build authentic Runow UI structure matching user-provided HTML
  const tabAgent = makeNode("button", { attrs: { role: "tab", "aria-selected": "false" }, text: "Agent" });
  const tabImg = makeNode("button", { attrs: { role: "tab", "aria-selected": "false" }, text: "图片" });
  const tabVid = makeNode("button", { attrs: { role: "tab", "aria-selected": "false" }, text: "视频" });
  [tabAgent, tabImg, tabVid].forEach((tb) => {
    tb.addEventListener("click", () => {
      [tabAgent, tabImg, tabVid].forEach((x) => { x.classList.remove("is-active"); x.setAttribute("aria-selected", "false"); });
      tb.classList.add("is-active");
      tb.setAttribute("aria-selected", "true");
    });
  });
  const tablist = makeNode("div", {
    classes: ["qcv2-home-creation-mode"],
    attrs: { role: "tablist", "aria-label": "选择创作方式" },
    children: [tabAgent, tabImg, tabVid]
  });

  const acctBtn = makeNode("button", {
    classes: ["qcv2-miora-account-trigger"],
    text: "creator creator@example.com"
  });

  const feeVal = makeNode("span", { classes: ["qcv2-hero-fee-value"], text: feeText });
  const sendBtn = makeNode("button", {
    classes: ["qcv2-hero-send-button"],
    attrs: { "data-testid": "hero-send", "aria-label": "生成" }
  });

  const refList = makeNode("div", { classes: ["qcv2-hero-reference-list"] });
  const refInput = makeNode("input", {
    attrs: { type: "file", "data-qcv2-local-reference-input": "", multiple: "" }
  });
  const editor = makeNode("div", {
    classes: ["qcv2-hero-mention-editor"],
    attrs: { contenteditable: "true", role: "textbox", "data-empty": "true" }
  });

  const modelChipLabel = makeNode("span", { attrs: { "data-tooltip-label": "" }, text: "Seedance 2.5" });
  const modelChip = makeNode("button", {
    classes: ["qcv2-hero-chip", "is-model"],
    attrs: { "aria-label": "Seedance 2.5" },
    children: [modelChipLabel]
  });

  const modeChipLabel = makeNode("span", { attrs: { "data-tooltip-label": "" }, text: "自由创作" });
  const modeChip = makeNode("button", {
    classes: ["qcv2-hero-chip", "is-mode"],
    attrs: { "aria-label": "自由创作" },
    children: [modeChipLabel]
  });

  const paramsChip = makeNode("button", {
    classes: ["qcv2-hero-chip", "is-params"],
    attrs: { "aria-label": "16:9 (Widescreen) / 480p / 5秒" }
  });

  const heroInput = makeNode("div", {
    classes: ["qcv2-hero-input"],
    children: [refList, refInput, editor, modelChip, modeChip, paramsChip, feeVal, sendBtn]
  });

  body.appendChild(acctBtn);
  body.appendChild(tablist);
  body.appendChild(heroInput);

  // Dynamic dropdown popovers mounted on chip clicks
  const MODEL_NAMES = [
    "Seedance 2.5", "Minimax H3-RH Enhanced", "Vidu Q4 Preview", "Kling 4.0",
    "Seedance2.5-Flash", "WAN 3.0", "Seedance2.0", "WAN 3.0-Prime",
    "Hailuo H3", "Seedance2.0-Global-Fast", "Seedance2.0-Global",
    "Seedance2.0-Global-Mini", "Seedance2.0-Mini", "Seedance2.0-Fast",
    "HappyHorse 1.1", "HappyHorse"
  ];
  let modelDropdown = null;
  modelChip.addEventListener("click", () => {
    if (modelDropdown) { modelDropdown.remove(); modelDropdown = null; return; }
    modelDropdown = makeNode("div", {
      classes: ["qcv2-model-dropdown", "is-light"],
      children: MODEL_NAMES.map((mName) => {
        const strong = makeNode("strong", { text: mName });
        const heading = makeNode("span", { classes: ["qcv2-model-row-heading"], children: [strong] });
        const row = makeNode("div", { classes: ["qcv2-model-row"], attrs: { role: "button" }, children: [heading] });
        row.addEventListener("click", () => {
          modelChipLabel.textContent = mName;
          modelChip.setAttribute("aria-label", mName);
          modelDropdown?.remove();
          modelDropdown = null;
        });
        return row;
      })
    });
    body.appendChild(modelDropdown);
  });

  let modeMenu = null;
  modeChip.addEventListener("click", () => {
    if (modeMenu) { modeMenu.remove(); modeMenu = null; return; }
    const MODES = [
      { name: "多模态参考", disabled: false },
      { name: "自由创作", disabled: false },
      { name: "首尾帧", disabled: false },
      { name: "主体参考", disabled: false },
      { name: "视频编辑", disabled: true }
    ];
    modeMenu = makeNode("div", {
      classes: ["qcv2-multiref-menu", "is-light"],
      children: MODES.map((m) => {
        const item = makeNode("button", {
          classes: ["qcv2-mode-menu-item"],
          disabled: m.disabled,
          children: [makeNode("span", { classes: ["qcv2-multiref-copy"], children: [makeNode("strong", { text: m.name })] })]
        });
        item.addEventListener("click", () => {
          modeChipLabel.textContent = m.name;
          modeChip.setAttribute("aria-label", m.name);
          modeMenu?.remove();
          modeMenu = null;
        });
        return item;
      })
    });
    body.appendChild(modeMenu);
  });

  let paramsBody = null;
  let curRatio = "16:9 (Widescreen)";
  let curRes = "480p";
  let curDur = 5;
  paramsChip.addEventListener("click", () => {
    if (paramsBody) { paramsBody.remove(); paramsBody = null; return; }
    const ratios = ["Auto", "1:1 (Square)", "9:16 (Portrait Widescreen)", "16:9 (Widescreen)"];
    const ratioBtns = ratios.map((rt) => {
      const b = makeNode("button", { classes: ["qcv2-aggregate-ratio"], text: rt });
      if (rt === curRatio) b.classList.add("is-active");
      b.addEventListener("click", () => {
        ratioBtns.forEach((x) => x.classList.remove("is-active"));
        b.classList.add("is-active");
        curRatio = rt;
      });
      return b;
    });
    const ratioBlk = makeNode("div", {
      classes: ["qcv2-panel-param"],
      children: [
        makeNode("div", { text: "视频比例" }),
        makeNode("div", { classes: ["qcv2-aggregate-ratio-grid"], children: ratioBtns })
      ]
    });

    const resBtns = ["480p", "768p", "1080p"].map((q) => {
      const b = makeNode("button", { attrs: { title: q }, text: q });
      if (q === curRes) b.classList.add("is-active");
      b.addEventListener("click", () => {
        resBtns.forEach((x) => x.classList.remove("is-active"));
        b.classList.add("is-active");
        curRes = q;
      });
      return b;
    });
    const resBlk = makeNode("div", {
      classes: ["qcv2-panel-param"],
      children: [
        makeNode("div", { text: "视频质量" }),
        makeNode("div", { classes: ["qcv2-aggregate-segment"], children: resBtns })
      ]
    });

    const durSpan = makeNode("span", { text: String(curDur) });
    const slider = makeNode("div", {
      classes: ["qcv2-aggregate-duration-track"],
      attrs: { role: "slider", "aria-valuemin": "4", "aria-valuemax": "15", "aria-valuenow": String(curDur) }
    });
    slider.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowRight") curDur = Math.min(15, curDur + 1);
      else if (ev.key === "ArrowLeft") curDur = Math.max(4, curDur - 1);
      slider.setAttribute("aria-valuenow", String(curDur));
      durSpan.textContent = String(curDur);
    });
    const durBlk = makeNode("div", {
      classes: ["qcv2-panel-param"],
      children: [
        makeNode("div", { text: "视频时长" }),
        makeNode("div", {
          classes: ["qcv2-panel-param__duration"],
          children: [slider, makeNode("div", { classes: ["qcv2-panel-param__duration-value"], children: [durSpan, makeNode("span", { text: "秒" })] })]
        })
      ]
    });

    paramsBody = makeNode("div", {
      classes: ["qcv2-home-params-body"],
      children: [makeNode("div", { classes: ["qcv2-panel-params"], children: [ratioBlk, resBlk, durBlk] })]
    });
    body.appendChild(paramsBody);
  });

  // Helper to mount a reference preview item when CDP nativeFileInputUpload injects a path
  const appendMockRefCard = (fileName) => {
    uploadOrderLog.push(fileName);
    const slotIdx = refList.querySelectorAll(".qcv2-ref-preview:not(.qcv2-ref-expand-button)").length;
    const img = makeNode("img", { attrs: { src: `blob:https://www.runninghub.ai/mock-${slotIdx + 1}-${fileName}` } });
    const clr = makeNode("button", { attrs: { "aria-label": "清除参考图" } });
    const card = makeNode("div", {
      classes: ["qcv2-ref-preview"],
      attrs: { "data-reference-order-item": `hero-reference-${slotIdx}` },
      children: [img, clr]
    });
    clr.addEventListener("click", () => card.remove());
    refList.appendChild(card);
  };

  // Upload listener: appends strictly 1 preview per change event and records exact order
  const uploadOrderLog = [];
  refInput.addEventListener("change", () => {
    const fl = Array.from(refInput.files || []);
    for (const f of fl) appendMockRefCard(f.name);
  });

  const extMessages = [];

  class FakeDataTransfer {
    constructor() {
      this._files = [];
      this.items = { add: (f) => this._files.push(f) };
    }
    get files() { return this._files; }
  }
  class FakeFile {
    constructor(parts, name, opts = {}) {
      this.name = name;
      this.type = opts.type || "image/png";
    }
  }
  class FakeMouseEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakePointerEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeKeyboardEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeInputEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeCustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init?.detail; } }

  const winListeners = new Map();
  const win = {
    location: { hostname: "www.runninghub.ai", href: "https://www.runninghub.ai/runow/" },
    document: doc,
    getSelection: () => ({ removeAllRanges() {}, addRange() {} }),
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const a = winListeners.get(type);
      if (a) { const i = a.indexOf(fn); if (i !== -1) a.splice(i, 1); }
    },
    dispatchEvent(ev) {
      for (const fn of (winListeners.get(ev.type) || []).slice()) fn(ev);
    },
    postMessage(msg) {
      if (msg && msg.sender === "flow-main" && msg.callbackId) {
        extMessages.push(msg.payload);
        queueMicrotask(async () => {
          win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ack", callbackId: msg.callbackId } });
          let response = { ok: true };
          if (typeof onExtensionCall === "function") {
            response = await onExtensionCall(msg.payload, { appendMockRefCard, doc, win });
          } else if (msg.payload?.action === "nativeFileInputUpload") {
            const p0 = (msg.payload.paths || [])[0] || "";
            appendMockRefCard(p0.split(/[\\/]/).pop());
            response = { ok: true, count: 1, method: "chrome_debugger_file_input" };
          }
          win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated", callbackId: msg.callbackId, response } });
        });
      } else if (msg && msg.sender === "flow-main-ws" && typeof onRelayWsMessage === "function") {
        onRelayWsMessage(msg, { win, doc });
      }
    },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    fetch: typeof fetchImpl === "function" ? fetchImpl : async () => ({
      headers: { get: () => "application/json" },
      clone() {
        return {
          text: async () => JSON.stringify({ code: 0, data: { remainCoins: 88, videoUrl: "https://rh-hk-images.xiaoyaoyou.com/out/story_seg01.mp4?sign=ok" } })
        };
      }
    }),
    XMLHttpRequest: function() {}
  };
  win.top = win;
  win.window = win;

  class SandboxURL extends URL {}
  const createdBlobUrls = [];
  const revokedBlobUrls = [];
  SandboxURL.createObjectURL = (blob) => {
    const u = `blob:https://www.runninghub.ai/mock_${createdBlobUrls.length + 1}_${blob?.size || 0}`;
    createdBlobUrls.push(u);
    return u;
  };
  SandboxURL.revokeObjectURL = (u) => { revokedBlobUrls.push(u); };

  const lsMap = {};
  const sandbox = {
    window: win,
    self: win,
    document: doc,
    location: win.location,
    URL: SandboxURL,
    navigator: { clipboard: { readText: async () => "" } },
    localStorage: {
      getItem: (k) => (k in lsMap ? lsMap[k] : null),
      setItem: (k, v) => { lsMap[k] = String(v); },
      removeItem: (k) => { delete lsMap[k]; }
    },
    DataTransfer: FakeDataTransfer,
    File: FakeFile,
    MouseEvent: FakeMouseEvent,
    PointerEvent: FakePointerEvent,
    KeyboardEvent: FakeKeyboardEvent,
    InputEvent: FakeInputEvent,
    Event: FakeEvent,
    CustomEvent: FakeCustomEvent,
    XMLHttpRequest: win.XMLHttpRequest,
    fetch: win.fetch,
    atob: (s) => Buffer.from(s, "base64").toString("binary"),
    console: { log() {}, warn() {}, error() {} },
    Date, Math, Number, String, Boolean, Array, Object, Map, Set, WeakMap, Promise, RegExp, JSON,
    setTimeout, clearTimeout, setInterval, clearInterval
  };
  sandbox.XMLHttpRequest.prototype = { open() {}, send() {}, addEventListener() {} };

  vm.runInNewContext(proxySrc, sandbox, { filename: "flow-proxy.js" });
  vm.runInNewContext(rhUiSrc, sandbox, { filename: "runninghub-ui.js" });

  return {
    win,
    doc,
    editor,
    tabVid,
    sendBtn,
    feeVal,
    uploadOrderLog,
    extMessages,
    appendMockRefCard,
    CustomEvent: FakeCustomEvent,
    setClipboardText: (txt) => { sandbox.navigator.clipboard.readText = async () => txt; },
    getModelLabel: () => modelChipLabel.textContent,
    getModeLabel: () => modeChipLabel.textContent,
    getParamsState: () => ({ curRatio, curRes, curDur })
  };
}

let passed = 0;
async function t(name, fn) { await fn(); passed++; console.log("ok -", name); }

(async () => {
  await t("manifest & server strictly target international runninghub.ai and never runninghub.cn", async () => {
    const manifestRaw = JSON.stringify(manifest);
    assert.ok(manifestRaw.includes("www.runninghub.ai"), "manifest must include www.runninghub.ai");
    assert.ok(!manifestRaw.includes("runninghub.cn"), "manifest must NEVER include runninghub.cn");
    const serverSrc = fs.readFileSync(path.join(ROOT, "services", "plugin_server.py"), "utf8");
    assert.ok(serverSrc.includes("www.runninghub.ai"));
    assert.ok(!serverSrc.includes("runninghub.cn"));
  });

  await t("flow-proxy on www.runninghub.ai skips Flow Object.prototype hooks and captures mp4 & coins passively", async () => {
    const h = buildRunowHarness();
    assert.ok(h.win.__rhNetState, "__rhNetState must initialize on runninghub.ai");
    await h.win.fetch("https://www.runninghub.ai/api/task/status");
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(h.win.__rhNetState.lastCredits, 88);
    assert.ok(h.win.__rhNetState.videoUrls.some((u) => u.includes("story_seg01.mp4")));
  });

  await t("runninghub automation selects 视频 tab, Minimax H3-RH Enhanced, 多模态参考, 9:16, default 1080p & 12s/14s slider", async () => {
    const h = buildRunowHarness();
    const rh = h.win.__rhAutomation;
    assert.ok(rh, "__rhAutomation must be exposed");

    const rTab = await rh.ensureVideoTab();
    assert.strictEqual(rTab.ok, true);
    assert.strictEqual(h.tabVid.getAttribute("aria-selected"), "true");

    const rMod = await rh.selectModel("Minimax H3-RH Enhanced");
    assert.strictEqual(rMod.ok, true);
    assert.strictEqual(h.getModelLabel(), "Minimax H3-RH Enhanced");

    // Disabled 视频编辑 should be ignored / refused, active 多模态参考 should succeed
    const rBadMode = await rh.selectMode("视频编辑");
    assert.strictEqual(rBadMode.ok, false);
    const rMode = await rh.selectMode("多模态参考");
    assert.strictEqual(rMode.ok, true);
    assert.strictEqual(h.getModeLabel(), "多模态参考");

    // Default resolution (when omitted) must be 1080p
    const rParams = await rh.selectParams({
      aspectRatio: "9:16 (Portrait Widescreen)",
      duration: 14
    });
    assert.strictEqual(rParams.ok, true);
    assert.strictEqual(rParams.duration, 14);
    assert.strictEqual(rParams.exactDuration, true);
    assert.deepStrictEqual(h.getParamsState(), {
      curRatio: "9:16 (Portrait Widescreen)",
      curRes: "1080p",
      curDur: 14
    });
  });

  await t("readRunningHubAccountInfo ignores Agent/Seedance fee and only reports free/exhausted on 视频 + Minimax H3", async () => {
    // 1) Still on Agent / Seedance 2.5 with "988.72积分" -> MUST NOT falsely mark exhausted!
    const hSeedance = buildRunowHarness({ feeText: "988.72积分" });
    const aPre = hSeedance.win.__rhAutomation.readRunningHubAccountInfo();
    assert.strictEqual(aPre.free_quota_available, null, "Must return null (pending) before switching to 视频 + Minimax H3");
    assert.strictEqual(aPre.quota_verified, false);
    assert.ok(aPre.quota_text.includes("待检测额度"), `Expected pending hint, got: ${aPre.quota_text}`);

    // 2) On 视频 tab + Seedance 2.5 -> still MUST NOT falsely mark exhausted!
    await hSeedance.win.__rhAutomation.ensureVideoTab();
    const aVideoSeedance = hSeedance.win.__rhAutomation.readRunningHubAccountInfo();
    assert.strictEqual(aVideoSeedance.free_quota_available, null, "Must return null on Seedance 2.5 even inside 视频 tab");
    assert.ok(aVideoSeedance.quota_text.includes("Seedance 2.5"), `Expected model name in hint, got: ${aVideoSeedance.quota_text}`);

    // 3) After switching to 视频 + Minimax H3-RH Enhanced -> accurately detects free ('免费') vs exhausted ('120')
    const hFree = buildRunowHarness({ feeText: "免费" });
    await hFree.win.__rhAutomation.ensureVideoAndDefaultModel("Minimax H3-RH Enhanced");
    const aFree = hFree.win.__rhAutomation.readRunningHubAccountInfo();
    assert.strictEqual(aFree.free_quota_available, true);
    assert.strictEqual(aFree.quota_verified, true);
    assert.ok(aFree.quota_text.includes("免费"));

    const hUsed = buildRunowHarness({ feeText: "120" });
    await hUsed.win.__rhAutomation.ensureVideoAndDefaultModel("Minimax H3-RH Enhanced");
    const aUsed = hUsed.win.__rhAutomation.readRunningHubAccountInfo();
    assert.strictEqual(aUsed.free_quota_available, false);
    assert.strictEqual(aUsed.quota_verified, true);
    assert.ok(aUsed.quota_text.includes("已用完"));
  });

  await t("uploadReferenceImagesInOrder falls back to nativeFileInputUpload (CDP DOM.setFileInputFiles) strictly 1-by-1 without file://", async () => {
    const nativeCalls = [];
    const h = buildRunowHarness({
      onExtensionCall: async (payload, { appendMockRefCard }) => {
        if (payload.action === "nativeFileInputUpload") {
          nativeCalls.push({ paths: payload.paths, selector: payload.selector, force: payload.force });
          appendMockRefCard(payload.paths[0].split(/[\\/]/).pop());
          return { ok: true, count: 1 };
        }
        return { ok: false, error: "file:// blocked in test" };
      }
    });
    const rh = h.win.__rhAutomation;

    const images = [1, 2, 3].map((n) => ({
      name: `@image${n}_scene.png`,
      path: `D:\\stories\\seg01\\@image${n}_scene.png`
    }));
    const up = await rh.uploadReferenceImagesInOrder(images);
    assert.strictEqual(up.ok, true);
    assert.strictEqual(up.count, 3);
    assert.strictEqual(nativeCalls.length, 3);
    assert.strictEqual(nativeCalls[0].selector, "input[data-rh-upload-target='1']");
    assert.strictEqual(nativeCalls[0].force, true);
    assert.deepStrictEqual(nativeCalls.map((c) => c.paths[0]), images.map((x) => x.path));
    assert.deepStrictEqual(h.uploadOrderLog, images.map((x) => x.name));
    assert.strictEqual(h.doc.querySelector("input[data-rh-upload-target='1']"), null, "temp marker attribute must be cleaned up");
  });

  await t("mountUi upgrades fallback FAB to ⚡+＋ capsule, parseTasksJson handles single/array, and standalone run sends full download binding", async () => {
    const dlPayloads = [];
    const h = buildRunowHarness({
      feeText: "免费",
      initialFallbackFab: true,
      onExtensionCall: async (payload, { appendMockRefCard }) => {
        if (payload.action === "nativeFileInputUpload") {
          appendMockRefCard(payload.paths[0].split(/[\\/]/).pop());
          return { ok: true, count: 1 };
        }
        if (payload.action === "download") {
          dlPayloads.push(payload);
          return { success: true, downloadId: 99 };
        }
        return { ok: true };
      }
    });
    const rh = h.win.__rhAutomation;

    // Fallback + FAB must be upgraded to single green-on-orange lightning button (and useless '+' removed)
    const singleFab = h.doc.getElementById("flow-batch-fab");
    assert.ok(singleFab && singleFab.classList.contains("rh-single-fab"), "expected single .rh-single-fab lightning button");
    assert.strictEqual(h.doc.getElementById("flow-batch-fab-open"), null, "useless '+' button must be removed");
    assert.strictEqual(h.doc.getElementById("flow-batch-fab-quick"), null, "legacy 2-button capsule id must be gone");
    const boltSvg = singleFab.querySelector("svg");
    const boltGrad = singleFab.querySelector("#rh-bolt-grad");
    assert.ok(boltSvg && boltGrad, "expected custom green lightning SVG inside single FAB");

    // parseTasksJson supports single object, {tasks:[...]}, and [...]
    assert.strictEqual(rh.parseTasksJson(JSON.stringify({ segment_name: "S1", prompt: "hi" })).length, 1);
    assert.strictEqual(rh.parseTasksJson(JSON.stringify({ platform: "runninghub", tasks: [{ segment_name: "S1", prompt: "hi" }] })).length, 1);
    assert.strictEqual(rh.parseTasksJson(JSON.stringify([{ segment_name: "S1", prompt: "hi" }, { segment_name: "S2", prompt: "yo" }])).length, 2);

    // Trigger video URL appearance once hero-send is clicked
    h.sendBtn.addEventListener("click", () => {
      h.win.__rhNetState.videoUrls.push("https://rh-hk-images.xiaoyaoyou.com/out/seg01_1080p.mp4");
    });

    const singleTask = {
      task_id: "01_故事::SEG01",
      segment_name: "SEG01",
      model: "Minimax H3-RH Enhanced",
      mode: "多模态参考",
      aspect_ratio: "9:16 (Portrait Widescreen)",
      resolution: "1080p",
      duration: 12,
      prompt: "参考 @image1 和 @image2 镜头。",
      images: [
        { name: "@image1_bg.png", path: "D:\\story\\@image1_bg.png" },
        { name: "@image2_role.png", path: "D:\\story\\@image2_role.png" }
      ],
      download_path: "FlowCue_Story/01_故事/SEG01.mp4"
    };
    const quickRes = await rh.quickRunFromClipboard(JSON.stringify(singleTask));
    assert.strictEqual(quickRes.ok, true);
    assert.deepStrictEqual(h.getParamsState(), {
      curRatio: "9:16 (Portrait Widescreen)",
      curRes: "1080p",
      curDur: 12
    });
    assert.strictEqual(dlPayloads.length, 1);
    assert.strictEqual(dlPayloads[0].task.platform, "runninghub");
    assert.strictEqual(dlPayloads[0].task.taskId, "01_故事::SEG01");
    assert.strictEqual(dlPayloads[0].task.submissionId, "01_故事::SEG01");
    assert.strictEqual(dlPayloads[0].task.mediaId, "01_故事::SEG01");
    assert.strictEqual(dlPayloads[0].task.download_path, "FlowCue_Story/01_故事/SEG01.mp4");
  });

  await t("uploadReferenceImagesInOrder injects 6 images strictly 1-by-1 in order & preserves @图片1..6 slots", async () => {
    const h = buildRunowHarness();
    const rh = h.win.__rhAutomation;

    const images = [1, 2, 3, 4, 5, 6].map((n) => ({
      name: `@image${n}_ref_${n}.png`,
      data_url: "data:image/png;base64,iVBORw0KGgo="
    }));
    const up = await rh.uploadReferenceImagesInOrder(images);
    assert.strictEqual(up.ok, true);
    assert.strictEqual(up.count, 6);
    assert.deepStrictEqual(h.uploadOrderLog, images.map((x) => x.name), "files must upload strictly in slot order 1..6");
    assert.strictEqual(up.blobUrls.length, 6);
    assert.ok(up.blobUrls[0].includes("@image1_ref_1.png"));
    assert.ok(up.blobUrls[5].includes("@image6_ref_6.png"));
  });

  await t("fillMentionPrompt converts @image1..@image6 tokens into native .qcv2-hero-mention-tag chips", async () => {
    const h = buildRunowHarness();
    const rh = h.win.__rhAutomation;
    const blobs = [1, 2, 3, 4, 5, 6].map((n) => `blob:https://www.runninghub.ai/id-${n}`);
    const prompt = "场景参考 @image1 ，站位图 @image2 ，人物 @image3 和 @image4 以及 @图片5 、火把 @image6 。";

    const res = await rh.fillMentionPrompt(prompt, blobs, 6);
    assert.strictEqual(res.ok, true);
    assert.strictEqual(res.mentionCount, 6);

    const chips = h.editor.querySelectorAll(".qcv2-hero-mention-tag.is-image");
    assert.strictEqual(chips.length, 6);
    chips.forEach((chip, idx) => {
      assert.strictEqual(chip.getAttribute("data-mention-kind"), "image");
      assert.strictEqual(chip.getAttribute("data-mention-index"), String(idx));
      assert.strictEqual(chip.getAttribute("contenteditable"), "false");
      assert.strictEqual(chip.querySelector(".qcv2-hero-mention-label").textContent, `@图片${idx + 1}`);
      assert.strictEqual(chip.querySelector("img").getAttribute("src"), `blob:https://www.runninghub.ai/id-${idx + 1}`);
    });
    assert.strictEqual(h.editor.dataset.empty, "false");
  });

  await t("多模态参考 top-strip layout (no .qcv2-hero-reference-list/.qcv2-ref-preview, with 1/9..3/9 counter) uploads all 3 images, fills prompt & clears", async () => {
    const nativePaths = [];
    const strip = makeNode("div", { classes: ["qcv2-multiref-top-strip"] });
    const cardsBox = makeNode("div", { classes: ["strip-cards"] });
    const counter = makeNode("span", { classes: ["strip-counter"], text: "" });
    strip.appendChild(cardsBox);
    strip.appendChild(counter);

    const h = buildRunowHarness({
      feeText: "免费",
      onExtensionCall: async (payload) => {
        if (payload.action === "nativeFileInputUpload") {
          const p0 = payload.paths[0];
          nativePaths.push(p0);
          const idx = cardsBox.childNodes.length + 1;
          const img = makeNode("img", { attrs: { src: `blob:https://www.runninghub.ai/top-${idx}` } });
          const badge = makeNode("span", { text: `图片 ${idx}` });
          const rmBtn = makeNode("button", { attrs: { "aria-label": "清除参考图" }, text: "×" });
          const card = makeNode("div", { classes: ["top-strip-card"], children: [img, badge, rmBtn] });
          rmBtn.addEventListener("click", () => {
            card.remove();
            const n = cardsBox.childNodes.length;
            counter.textContent = n > 0 ? `${n}/9` : "";
          });
          cardsBox.appendChild(card);
          counter.textContent = `${idx}/9`;
          return { ok: true, count: 1 };
        }
        return { ok: true };
      }
    });

    // Replace legacy .qcv2-hero-reference-list inside .qcv2-hero-input with top-strip layout
    const legacyList = h.doc.querySelector(".qcv2-hero-reference-list");
    const heroBox = h.doc.querySelector(".qcv2-hero-input");
    assert.ok(legacyList && heroBox);
    legacyList.remove();
    heroBox.appendChild(strip);

    const rh = h.win.__rhAutomation;
    const images = [1, 2, 3].map((n) => ({
      name: `@image${n}_top_${n}.png`,
      path: `D:\\stories\\seg02\\@image${n}_top_${n}.png`
    }));

    const up = await rh.uploadReferenceImagesInOrder(images);
    assert.strictEqual(up.ok, true, `upload failed: ${up.error}`);
    assert.strictEqual(up.count, 3);
    assert.strictEqual(nativePaths.length, 3);
    assert.strictEqual(rh.readRefCounterCount(), 3);
    assert.strictEqual(rh.getRefPreviewItems().length, 3);
    assert.strictEqual(rh.getRefCount(), 3);
    assert.deepStrictEqual(Array.from(up.blobUrls), [
      "blob:https://www.runninghub.ai/top-1",
      "blob:https://www.runninghub.ai/top-2",
      "blob:https://www.runninghub.ai/top-3"
    ]);

    const pRes = await rh.fillMentionPrompt("画面中 @image1 和 @image2 及 @image3 同框出现。", up.blobUrls, 3);
    assert.strictEqual(pRes.ok, true);
    assert.strictEqual(pRes.mentionCount, 3);

    await rh.clearReferences();
    assert.strictEqual(rh.getRefCount(), 0);
  });

  await t("waitForSendButtonReady waits while sendBtn is disabled (~120ms), unlocks after 2 stable checks, respects timeout & is-disabled, and skips blob fetch in flow-proxy", async () => {
    // 1) Delayed unlock in direct waitForSendButtonReady & end-to-end executeSingleRunningHubTask
    const h = buildRunowHarness({ feeText: "免费" });
    const rh = h.win.__rhAutomation;
    assert.strictEqual(rh.version, manifest.version);

    h.sendBtn.disabled = true;
    let sendClicks = 0;
    h.sendBtn.addEventListener("click", () => {
      sendClicks++;
      assert.strictEqual(h.sendBtn.disabled, false, "send button must be enabled when clicked");
      h.win.__rhNetState.videoUrls.push("https://rh-hk-images.xiaoyaoyou.com/out/wait_unlock.mp4");
    });

    setTimeout(() => { h.sendBtn.disabled = false; }, 120);
    const directRes = await rh.waitForSendButtonReady({ timeoutMs: 2000, pollMs: 30, stableChecks: 2 });
    assert.strictEqual(directRes.ok, true);
    assert.strictEqual(directRes.button, h.sendBtn);
    assert.ok(directRes.waitedMs >= 100, `expected waitedMs >= 100ms, got ${directRes.waitedMs}`);

    // Now test full executeSingleRunningHubTask while button unlocks lazily after prompt fill
    h.sendBtn.disabled = true;
    let unlockedScheduled = false;
    h.editor.addEventListener("change", () => {
      if (!unlockedScheduled) {
        unlockedScheduled = true;
        setTimeout(() => { h.sendBtn.disabled = false; }, 130);
      }
    });
    const execRes = await rh.executeSingleRunningHubTask({
      task_id: "01::SEG_WAIT",
      segment_name: "SEG_WAIT",
      model: "Minimax H3-RH Enhanced",
      mode: "多模态参考",
      aspect_ratio: "9:16 (Portrait Widescreen)",
      resolution: "1080p",
      duration: 10,
      send_ready_timeout_ms: 2000,
      send_ready_poll_ms: 30,
      send_ready_stable_checks: 2,
      prompt: "画面中 @image1 登场说话。",
      images: [{ name: "@image1_role.png", path: "D:\\story\\@image1_role.png" }]
    });
    assert.strictEqual(execRes.ok, true);
    assert.strictEqual(sendClicks, 1);
    assert.strictEqual(execRes.video_url, "https://rh-hk-images.xiaoyaoyou.com/out/wait_unlock.mp4");

    // 2) Permanent disabled attribute & is-disabled CSS class must both time out cleanly
    h.sendBtn.disabled = true;
    const timeoutDisabledRes = await rh.waitForSendButtonReady({ timeoutMs: 120, pollMs: 30, stableChecks: 2 });
    assert.strictEqual(timeoutDisabledRes.ok, false);
    assert.ok(timeoutDisabledRes.error.includes("等待发送按钮激活超时"));

    h.sendBtn.disabled = false;
    h.sendBtn.classList.add("is-disabled");
    const timeoutClassRes = await rh.waitForSendButtonReady({ timeoutMs: 120, pollMs: 30, stableChecks: 2 });
    assert.strictEqual(timeoutClassRes.ok, false);
    assert.ok(timeoutClassRes.error.includes("等待发送按钮激活超时"));
    h.sendBtn.classList.remove("is-disabled");

    // 3) flow-proxy skips blob: and data: fetch inspection without touching response.clone()
    let cloneCalled = false;
    const hBlob = buildRunowHarness({
      fetchImpl: async (url) => ({
        url,
        headers: { get: () => "application/octet-stream" },
        clone() {
          cloneCalled = true;
          throw new Error("should not clone blob/data fetch response");
        }
      })
    });
    const blobRes = await hBlob.win.fetch("blob:https://www.runninghub.ai/e55d5ebb-1b52-4585-b0b3-17892979a4df", { method: "HEAD" });
    assert.strictEqual(blobRes.url, "blob:https://www.runninghub.ai/e55d5ebb-1b52-4585-b0b3-17892979a4df");
    assert.strictEqual(cloneCalled, false);
  });

  await t("Hosted WebSocket bridge handles reset_instance_id fast reconnect, RelayWebSocket.close fallback, title badge, get_points, and relay-no-ack", async () => {
    const waitFor = async (pred, timeoutMs = 4500, stepMs = 25) => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        if (pred()) return true;
        await new Promise((r) => setTimeout(r, stepMs));
      }
      return pred();
    };

    let curInstanceId = "FC-DUP01";
    let resetCalls = 0;
    const relayOps = [];
    const openedUrls = [];
    const openedSocketIds = [];
    const closedSocketIds = [];
    const sentPayloads = [];
    let activeSocketId = "";

    const pushFromServer = (socketId, obj) => {
      hBridge.win.dispatchEvent({
        type: "message",
        source: hBridge.win,
        data: { sender: "flow-isolated-ws", id: socketId, event: "message", data: JSON.stringify(obj) }
      });
    };

    const hBridge = buildRunowHarness({
      feeText: "免费",
      pageTitle: "Runow Studio",
      onExtensionCall: async (payload) => {
        if (payload.action === "getInstanceInfo") {
          return { instance_id: curInstanceId, instance_name: "主力号", browser_session: "SESS1" };
        }
        if (payload.action === "resetInstanceId") {
          resetCalls++;
          curInstanceId = "FC-NEW99";
          return { instance_id: curInstanceId, instance_name: "主力号", browser_session: "SESS1" };
        }
        if (payload.action === "getBgVersion") {
          return { version: "1.3.4-hosted-relay", relay: true, ext_version: manifest.version, nativeDrag: true };
        }
        return { ok: true };
      },
      onRelayWsMessage: (msg, { win }) => {
        relayOps.push({ id: msg.id, op: msg.op, url: msg.url });
        if (msg.op === "open") {
          openedUrls.push(msg.url);
          openedSocketIds.push(msg.id);
          activeSocketId = msg.id;
          queueMicrotask(() => {
            win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ws", id: msg.id, event: "ack" } });
            win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ws", id: msg.id, event: "open" } });
          });
        } else if (msg.op === "close") {
          // Deliberately omit echoing flow-isolated-ws close to test RelayWebSocket.close()'s 250ms fallback!
          closedSocketIds.push(msg.id);
        } else if (msg.op === "send") {
          const parsed = JSON.parse(msg.data);
          sentPayloads.push({ socketId: msg.id, msg: parsed });
          if (parsed.type === "online") {
            if (openedSocketIds.length === 1) {
              // Simulate cloned-profile duplicate rejection BEFORE server_hello arrives
              queueMicrotask(() => pushFromServer(msg.id, { action: "reset_instance_id", request_id: "", params: {} }));
            } else if (openedSocketIds.length === 2) {
              queueMicrotask(() => {
                pushFromServer(msg.id, { type: "server_hello", server: "FlowCue", client_id: "Worker_2" });
                pushFromServer(msg.id, { action: "get_points", request_id: "req_pt_1", params: {} });
              });
            }
          }
        }
      }
    });

    const gotSecondOnline = await waitFor(
      () => sentPayloads.filter((x) => x.msg.type === "online").length >= 2 &&
            sentPayloads.some((x) => x.msg.action === "get_points_response"),
      6500
    );
    assert.strictEqual(gotSecondOnline, true, "expected fast reconnect + second online + get_points_response");
    assert.strictEqual(resetCalls, 1);
    assert.strictEqual(openedUrls[0], "ws://127.0.0.1:18188");
    assert.strictEqual(openedUrls[1], "ws://127.0.0.1:18188", "reset_instance_id reconnect must stay pinned to working endpoint");
    assert.strictEqual(closedSocketIds[0], openedSocketIds[0], "old socket must receive op=close");

    const onlines = sentPayloads.filter((x) => x.msg.type === "online");
    assert.strictEqual(onlines[0].msg.instance_id, "FC-DUP01");
    assert.strictEqual(onlines[0].msg.platform, "runninghub");
    assert.strictEqual(onlines[1].msg.instance_id, "FC-NEW99");
    assert.strictEqual(onlines[1].msg.platform, "runninghub");

    const ptsResp = sentPayloads.find((x) => x.msg.action === "get_points_response");
    assert.ok(ptsResp && ptsResp.msg.request_id === "req_pt_1");
    assert.strictEqual(ptsResp.msg.platform, "runninghub");
    assert.strictEqual(ptsResp.msg.free_quota_available, true);
    assert.strictEqual(hBridge.getModelLabel(), "Minimax H3-RH Enhanced", "get_points auto_prepare must switch model to Minimax H3-RH Enhanced");
    assert.ok(hBridge.doc.title.startsWith("[FC-NEW99 主力号] "), `expected instance badge in title, got: ${hBridge.doc.title}`);

    // Drop ack subtest: ensure _ackTimer (1500ms) prevents CONNECTING deadlock
    const ackDropOpens = [];
    buildRunowHarness({
      onRelayWsMessage: (msg) => {
        if (msg.op === "open") ackDropOpens.push(msg.url);
      }
    });
    const gotAckTimeout = await waitFor(() => ackDropOpens.length >= 2, 9500);
    assert.strictEqual(gotAckTimeout, true, "expected relay-no-ack timeout to unstick socket and advance to next endpoint");
    assert.strictEqual(ackDropOpens[0], "ws://127.0.0.1:18188");
    assert.strictEqual(ackDropOpens[1], "ws://localhost:18188");
  });

  await t("Lazy Agent->Video SPA switch, swallowed model click retry, and nativeFileInputUpload portClosed retry & Channel 4 fallback", async () => {
    // 1) Lazy SPA switch + swallowed first click on .qcv2-hero-chip.is-model
    const hLazy = buildRunowHarness({ feeText: "免费" });
    const heroInput = hLazy.doc.querySelector(".qcv2-hero-input");
    const modelChip = heroInput.querySelector("button.qcv2-hero-chip.is-model");
    const tabAgent = hLazy.doc.querySelectorAll('[role="tab"]')[0];
    assert.ok(heroInput && modelChip && tabAgent);

    tabAgent.classList.add("is-active");
    tabAgent.setAttribute("aria-selected", "true");
    heroInput.remove(); // Simulate /runow/agent before video composer mounts

    hLazy.tabVid.addEventListener("click", () => {
      setTimeout(() => {
        if (!heroInput.parentNode) hLazy.doc.body.appendChild(heroInput);
      }, 180);
    });

    let chipClicks = 0;
    const origDispatch = modelChip.dispatchEvent.bind(modelChip);
    modelChip.dispatchEvent = (ev) => {
      if (ev && ev.type === "click") {
        chipClicks++;
        if (chipClicks === 1) return true; // Swallow 1st click to simulate React hydration re-render
      }
      return origDispatch(ev);
    };

    const prep = await hLazy.win.__rhAutomation.ensureVideoAndDefaultModel("Minimax H3-RH Enhanced");
    assert.strictEqual(prep.ok, true, `ensureVideoAndDefaultModel failed: ${prep.error}`);
    assert.strictEqual(prep.tabSwitched, true);
    assert.ok(chipClicks >= 2, `expected retry click on model chip, got ${chipClicks}`);
    assert.strictEqual(hLazy.tabVid.classList.contains("is-active"), true);
    assert.strictEqual(hLazy.getModelLabel(), "Minimax H3-RH Enhanced");

    // 2a) nativeFileInputUpload portClosed on attempt 1 -> succeeds cleanly on retry
    let attemptA = 0;
    const hRetry = buildRunowHarness({
      onExtensionCall: async (payload, { appendMockRefCard }) => {
        if (payload.action === "nativeFileInputUpload") {
          attemptA++;
          if (attemptA === 1) {
            return { ok: false, portClosed: true, error: "The message port closed before a response was received." };
          }
          appendMockRefCard("@image1_retry.png");
          return { ok: true, count: 1 };
        }
        return { ok: true };
      }
    });
    const upRetry = await hRetry.win.__rhAutomation.uploadReferenceImagesInOrder([
      { name: "@image1_retry.png", path: "D:\\story\\@image1_retry.png" }
    ]);
    assert.strictEqual(upRetry.ok, true, `portClosed retry upload failed: ${upRetry.error}`);
    assert.strictEqual(upRetry.count, 1);
    assert.strictEqual(attemptA, 2);
    assert.deepStrictEqual(hRetry.uploadOrderLog, ["@image1_retry.png"]);

    // 2b) nativeFileInputUpload portClosed on both attempts -> automatic fallback to Channel 4 readLocalImage
    let dbgFailCount = 0;
    let readLocalCalls = 0;
    const PNG_1X1 = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
    const hFallback = buildRunowHarness({
      onExtensionCall: async (payload) => {
        if (payload.action === "nativeFileInputUpload") {
          dbgFailCount++;
          return { ok: false, portClosed: true, error: "The message port closed before a response was received." };
        }
        if (payload.action === "readLocalImage") {
          readLocalCalls++;
          return { ok: true, dataUrl: PNG_1X1, name: "@image1_ch4.png" };
        }
        return { ok: true };
      }
    });
    const upFb = await hFallback.win.__rhAutomation.uploadReferenceImagesInOrder([
      { name: "@image1_ch4.png", path: "D:\\story\\@image1_ch4.png" }
    ]);
    assert.strictEqual(upFb.ok, true, `Channel 4 fallback upload failed: ${upFb.error}`);
    assert.strictEqual(upFb.count, 1);
    assert.strictEqual(dbgFailCount, 2);
    assert.strictEqual(readLocalCalls, 1);
    assert.deepStrictEqual(hFallback.uploadOrderLog, ["@image1_ch4.png"]);

    // 2c) Direct runtime check of extension/content-isolated.js message-port-closed handling
    const isoSrc = fs.readFileSync(path.join(ROOT, "extension", "content-isolated.js"), "utf8");
    const isoListeners = [];
    const postedOut = [];
    const isoWin = {
      location: { hostname: "www.runninghub.ai", href: "https://www.runninghub.ai/runow/" },
      addEventListener: (type, fn) => { if (type === "message") isoListeners.push(fn); },
      postMessage: (m) => postedOut.push(m)
    };
    isoWin.top = isoWin;
    isoWin.window = isoWin;
    const isoChrome = {
      runtime: {
        id: "ext_test_id",
        lastError: null,
        onMessage: { addListener() {} },
        sendMessage: (_payload, cb) => {
          isoChrome.runtime.lastError = { message: "The message port closed before a response was received." };
          cb(undefined);
          isoChrome.runtime.lastError = null;
        }
      }
    };
    vm.runInNewContext(isoSrc, {
      window: isoWin,
      location: isoWin.location,
      chrome: isoChrome,
      console: { log() {}, warn() {}, error() {} },
      setTimeout: (fn, ms) => { const h = setTimeout(fn, ms); h.unref?.(); return h; },
      clearTimeout,
      setInterval: (fn, ms) => { const h = setInterval(fn, ms); h.unref?.(); return h; },
      clearInterval,
      Map, Set, Promise, Date, Math, Number, String, Boolean, Array, Object
    }, { filename: "content-isolated.js" });

    assert.ok(isoListeners.length >= 1);
    for (const fn of isoListeners) {
      fn({ source: isoWin, data: { sender: "flow-main", callbackId: "cb_input", payload: { action: "nativeFileInputUpload", paths: ["D:\\x\\a.png"] } } });
      fn({ source: isoWin, data: { sender: "flow-main", callbackId: "cb_drag", payload: { action: "nativeFileDrag", paths: ["D:\\x\\a.png"] } } });
    }
    await new Promise((r) => setTimeout(r, 30));
    const respInput = postedOut.find((m) => m.sender === "flow-isolated" && m.callbackId === "cb_input")?.response;
    const respDrag = postedOut.find((m) => m.sender === "flow-isolated" && m.callbackId === "cb_drag")?.response;
    assert.strictEqual(respInput?.ok, false, "nativeFileInputUpload must NEVER report ok:true on port close");
    assert.strictEqual(respInput?.portClosed, true);
    assert.strictEqual(respDrag?.ok, true, "nativeFileDrag legacy port-closed guard must remain intact");
  });

  await t("runQueue emits status:'submitted' right after send click (before video returns), and content-isolated skips fallback FAB on runninghub.ai while keeping Flow FAB", async () => {
    // 1) Verify submitted fires BEFORE the MP4 URL arrives (using a short test interval only via poll hook)
    const hSub = buildRunowHarness({ feeText: "免费" });
    const rhSub = hSub.win.__rhAutomation;
    const events = [];
    let resolvedBeforeVideo = false;
    let videoReleased = false;

    hSub.sendBtn.addEventListener("click", () => {
      setTimeout(() => {
        videoReleased = true;
        hSub.win.__rhNetState.videoUrls.push("https://rh-hk-images.xiaoyaoyou.com/out/seq_check.mp4");
      }, 2600);
    });

    const queuePromise = rhSub.runQueue([{
      task_id: "01::SEG_SEQ",
      segment_name: "SEG_SEQ",
      model: "Minimax H3-RH Enhanced",
      mode: "多模态参考",
      aspect_ratio: "9:16 (Portrait Widescreen)",
      resolution: "1080p",
      duration: 10,
      submit_confirm_ms: 350,
      poll_interval_ms: 400,
      prompt: "画面中 @image1 登场。",
      images: [{ name: "@image1_bg.png", data_url: "data:image/png;base64,iVBORw0KGgo=" }]
    }], {
      batchId: "rh_01::SEG_SEQ",
      statusHook: (st) => {
        events.push({ ...st, videoReleasedAtEmit: videoReleased });
        if (st.status === "submitted") {
          assert.strictEqual(videoReleased, false, "submitted must fire BEFORE cloud video URL arrives!");
          resolvedBeforeVideo = true;
        }
      }
    });

    const outcome = await queuePromise;
    assert.strictEqual(resolvedBeforeVideo, true, "expected status:'submitted' callback");
    assert.strictEqual(outcome.results[0].status, "success");
    const subIdx = events.findIndex((e) => e.status === "submitted");
    const okIdx = events.findIndex((e) => e.status === "success");
    assert.ok(subIdx !== -1 && okIdx > subIdx, "submitted must precede success");

    // 2) Verify ui.css has .rh-single-fab override (orange-yellow bg + green lightning)
    const cssSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "ui.css"), "utf8");
    assert.ok(cssSrc.includes("#flow-batch-fab.rh-single-fab"), "missing .rh-single-fab CSS rule");

    // 3) Verify content-isolated.js skips fallback '+' FAB on runninghub.ai while keeping it on labs.google
    const isoSrc = fs.readFileSync(path.join(ROOT, "extension", "content-isolated.js"), "utf8");
    const runIsolatedHostTest = (hostname) => {
      const appended = [];
      const fakeBody = { appendChild: (el) => appended.push(el) };
      const fakeDoc = {
        hidden: false,
        body: fakeBody,
        documentElement: fakeBody,
        getElementById: () => null,
        createElement: (tag) => makeNode(tag),
        createElementNS: (_ns, tag) => makeNode(tag)
      };
      const fakeWin = {
        location: { hostname, href: `https://${hostname}/` },
        addEventListener() {},
        postMessage() {}
      };
      fakeWin.top = fakeWin;
      fakeWin.window = fakeWin;
      const queuedTimers = [];
      vm.runInNewContext(isoSrc, {
        window: fakeWin,
        document: fakeDoc,
        location: fakeWin.location,
        chrome: { runtime: { onMessage: { addListener() {} } } },
        console: { log() {}, warn() {}, error() {} },
        setTimeout: (fn) => { queuedTimers.push(fn); return 1; },
        clearTimeout() {},
        setInterval: () => 1,
        clearInterval() {},
        Map, Set, Promise, Date, Math, Number, String, Boolean, Array, Object
      }, { filename: "content-isolated.js" });
      if (queuedTimers.length) queuedTimers[0]();
      return appended;
    };
    assert.strictEqual(runIsolatedHostTest("www.runninghub.ai").length, 0, "must not mount '+' fallback FAB on www.runninghub.ai");
    assert.strictEqual(runIsolatedHostTest("labs.google").length, 1, "must still keep fallback FAB on labs.google");
  });

  await t("120-min extended timeout, passive keep-awake transition on submit, instant flowcue-rh-net MP4 capture, and skipped unrelated JSON.parse", async () => {
    const hWait = buildRunowHarness({ feeText: "免费" });
    const rhWait = hWait.win.__rhAutomation;

    // 1) Default wait timeout is 120 minutes
    assert.strictEqual(rhWait.DEFAULT_VIDEO_WAIT_MS, 120 * 60 * 1000);

    // 2 & 3) Mode transitions active -> passive on submit -> off after completion, and 0ms event-driven capture beats 60s poll
    const modesAtHooks = [];
    let submitAt = 0;
    const targetUrl = "https://rh-hk-images.xiaoyaoyou.com/out/long_render_35min.mp4";
    hWait.sendBtn.addEventListener("click", () => {
      submitAt = Date.now();
      setTimeout(() => {
        hWait.win.__rhNetState.videoUrls.push(targetUrl);
        hWait.win.dispatchEvent(new hWait.CustomEvent("flowcue-rh-net", { detail: { type: "video_url", url: targetUrl } }));
      }, 450);
    });

    const outcome = await rhWait.runQueue([{
      task_id: "01::SEG_LONG",
      segment_name: "SEG_LONG",
      model: "Minimax H3-RH Enhanced",
      mode: "多模态参考",
      aspect_ratio: "9:16 (Portrait Widescreen)",
      resolution: "1080p",
      duration: 10,
      submit_confirm_ms: 200,
      poll_interval_ms: 60000, // Deliberately 60s so only CustomEvent("flowcue-rh-net") can resolve in < 1s
      prompt: "画面中 @image1 出现。",
      images: [{ name: "@image1_bg.png", data_url: "data:image/png;base64,iVBORw0KGgo=" }]
    }], {
      batchId: "rh_long_1",
      statusHook: (st) => {
        modesAtHooks.push({ status: st.status, mode: hWait.win.__flowKeepAwakeMode, active: hWait.win.__flowKeepAwakeActive });
      }
    });

    const totalAfterSendMs = Date.now() - submitAt;
    assert.strictEqual(outcome.results[0].status, "success");
    assert.strictEqual(outcome.results[0].video_url, targetUrl);
    assert.ok(totalAfterSendMs < 2000, `expected event-driven capture << 60s poll, took ${totalAfterSendMs}ms`);

    const generatingEntry = modesAtHooks.find((m) => m.status === "generating");
    const successEntry = modesAtHooks.find((m) => m.status === "success");
    assert.strictEqual(generatingEntry?.mode, "active");
    assert.strictEqual(successEntry?.mode, "passive", "passive mode must remain active during wait and only turn off after runQueue finishes");
    assert.strictEqual(hWait.win.__flowKeepAwakeMode, "off");

    // 4) Short max_wait_ms timeout formats minutes accurately
    const toRes = await rhWait.waitForGeneratedVideoUrl({
      beforeNet: new Set([targetUrl]),
      beforeDom: new Set(),
      maxWaitMs: 120,
      pollIntervalMs: 30
    });
    assert.strictEqual(toRes.ok, false);
    assert.ok(toRes.error.includes("等待 RunningHub 生成视频超时"), `unexpected timeout msg: ${toRes.error}`);

    // 5) flow-proxy skips JSON.parse when RunningHub JSON lacks .mp4 & credit fields
    let parseCount = 0;
    let unrelatedParses = 0;
    let mp4Parses = 0;
    const spyWin = {
      location: { hostname: "www.runninghub.ai", href: "https://www.runninghub.ai/runow/" },
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent() {},
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
      fetch: async (url) => ({
        headers: { get: () => "application/json" },
        clone: () => ({
          text: async () => String(url).includes("unrelated")
            ? '{"status":"queued","progress":42}'
            : '{"data":{"videoUrl":"https://rh-hk-images.xiaoyaoyou.com/out/fast.mp4"}}'
        })
      }),
      XMLHttpRequest: function() {}
    };
    spyWin.top = spyWin;
    spyWin.window = spyWin;
    spyWin.XMLHttpRequest.prototype = { open() {}, send() {}, addEventListener() {} };
    let currentPhase = "unrelated";
    const countingJSON = {
      parse: (s) => {
        parseCount++;
        if (currentPhase === "unrelated") unrelatedParses++;
        else mp4Parses++;
        return JSON.parse(s);
      },
      stringify: JSON.stringify
    };
    vm.runInNewContext(proxySrc, {
      window: spyWin,
      self: spyWin,
      document: { documentElement: {} },
      location: spyWin.location,
      console: { log() {}, warn() {}, error() {} },
      CustomEvent: hWait.CustomEvent,
      Date, Math, Number, String, Boolean, Array, Object, Map, Set, WeakMap, Promise, RegExp,
      JSON: countingJSON,
      setTimeout, clearTimeout, setInterval, clearInterval
    }, { filename: "flow-proxy-spy.js" });

    await spyWin.fetch("https://www.runninghub.ai/api/unrelated");
    await new Promise((r) => setTimeout(r, 20));
    currentPhase = "mp4";
    await spyWin.fetch("https://www.runninghub.ai/api/result");
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(unrelatedParses, 0, "unrelated JSON must NOT invoke JSON.parse");
    assert.strictEqual(mp4Parses, 1);
    assert.ok(spyWin.__rhNetState.videoUrls.includes("https://rh-hk-images.xiaoyaoyou.com/out/fast.mp4"));
  });

  await t("version sync + fast-fail on composer upload error, strictly-1 auto-retry on '执行失败', and double failure stops cleanly", async () => {
    // 1) Manifest and script version match version.py __version__
    const versionPy = fs.readFileSync(path.join(ROOT, "version.py"), "utf8");
    const verMatch = versionPy.match(/__version__\s*=\s*"([^"]+)"/);
    const appVersion = verMatch ? verMatch[1] : "";
    assert.ok(appVersion, "version.py must define __version__");
    assert.strictEqual(manifest.version, appVersion);

    // 2) Fast-fail within <500ms when composer renders '参考图或视频上传失...' while sendBtn stays disabled
    const hUpErr = buildRunowHarness({ feeText: "免费" });
    assert.strictEqual(hUpErr.win.__rhAutomation.version, appVersion);
    hUpErr.sendBtn.disabled = true;
    hUpErr.sendBtn.setAttribute("disabled", "");
    const errPill = makeNode("span", { classes: ["qcv2-upload-err"], text: "参考图或视频上传失..." });
    hUpErr.doc.querySelector(".qcv2-hero-input").appendChild(errPill);

    const t0 = Date.now();
    const waitErrRes = await hUpErr.win.__rhAutomation.waitForSendButtonReady({
      timeoutMs: 30000,
      pollMs: 15,
      uploadErrorChecks: 2
    });
    const elapsedErrMs = Date.now() - t0;
    assert.strictEqual(waitErrRes.ok, false);
    assert.strictEqual(waitErrRes.errorCode, "UPLOAD_FAILED");
    assert.ok(waitErrRes.error.includes("参考图或视频上传失"), `unexpected err: ${waitErrRes.error}`);
    assert.ok(elapsedErrMs < 1000, `expected <1s fast-fail, took ${elapsedErrMs}ms`);

    // 3) Auto-retry ONCE on '⚠️ 执行失败': Attempt 1 fails -> keeps composer & clicks Send again -> Attempt 2 succeeds
    const hRetry = buildRunowHarness({ feeText: "免费" });
    const feedBox = makeNode("div", { classes: ["qcv2-feed-list"] });
    hRetry.doc.body.appendChild(feedBox);
    let sendClicks = 0;
    hRetry.sendBtn.addEventListener("click", () => {
      sendClicks++;
      if (sendClicks === 1) {
        setTimeout(() => {
          const failCard = makeNode("div", {
            classes: ["qcv2-result-card"],
            children: [
              makeNode("div", { text: "⚠️ 执行失败" }),
              makeNode("div", { text: "Bridge input must contain non-empty finite floating point embeddings" })
            ]
          });
          feedBox.appendChild(failCard);
        }, 20);
      } else if (sendClicks === 2) {
        setTimeout(() => {
          hRetry.win.__rhNetState.videoUrls.push("https://rh-hk-images.xiaoyaoyou.com/out/retried_ok.mp4");
        }, 20);
      }
    });

    let submittedCallbacks = 0;
    const okRetryRes = await hRetry.win.__rhAutomation.executeSingleRunningHubTask({
      task_id: "01::SEG_RETRY_OK",
      segment_name: "SEG_RETRY_OK",
      duration: 10,
      prompt: "神父站在 @image1 讲道。",
      images: [{ name: "@image1_church.png", data_url: "data:image/png;base64,iVBORw0KGgo=" }],
      send_ready_poll_ms: 15,
      send_ready_stable_checks: 1,
      submit_confirm_ms: 30,
      poll_interval_ms: 20,
      fail_confirm_checks: 2,
      retry_backoff_ms: 15,
      max_wait_ms: 2500
    }, null, () => {
      submittedCallbacks++;
    });
    assert.strictEqual(okRetryRes.ok, true);
    assert.strictEqual(okRetryRes.retried, true);
    assert.strictEqual(okRetryRes.video_url, "https://rh-hk-images.xiaoyaoyou.com/out/retried_ok.mp4");
    assert.strictEqual(sendClicks, 2, "must click send twice total (initial + 1 retry)");
    assert.strictEqual(submittedCallbacks, 1, "hosted sequential lock should only need initial submitted signal");

    // 4) Old failed card + active generating card does NOT premature-fail; 2nd '执行失败' aborts without 3rd click
    const hFail2 = buildRunowHarness({ feeText: "免费" });
    const feed2 = makeNode("div", { classes: ["qcv2-feed-list"] });
    const activeGenerating = makeNode("div", {
      classes: ["qcv2-result-card"],
      children: [makeNode("div", { text: "任务已提交，正在获取生成进度 03:33" })]
    });
    const staleFailed = makeNode("div", {
      classes: ["qcv2-result-card"],
      children: [makeNode("div", { text: "⚠️ 执行失败" })]
    });
    feed2.appendChild(staleFailed);
    feed2.appendChild(activeGenerating);
    hFail2.doc.body.appendChild(feed2);
    // While activeGenerating is present alongside staleFailed, hasActiveGeneratingCard suppresses false error
    assert.strictEqual(hFail2.win.__rhAutomation.hasActiveGeneratingCard(), true);
    assert.strictEqual(hFail2.win.__rhAutomation.getExecutionFailedCardsInfo().count, 1);

    let clicks2 = 0;
    hFail2.sendBtn.addEventListener("click", () => {
      clicks2++;
      if (clicks2 === 1) {
        setTimeout(() => {
          activeGenerating.remove();
          feed2.appendChild(makeNode("div", {
            classes: ["qcv2-result-card"],
            children: [makeNode("div", { text: "⚠️ 执行失败" })]
          }));
        }, 25);
      } else if (clicks2 === 2) {
        setTimeout(() => {
          feed2.appendChild(makeNode("div", {
            classes: ["qcv2-result-card"],
            children: [makeNode("div", { text: "⚠️ 执行失败" })]
          }));
        }, 25);
      }
    });

    await assert.rejects(
      () => hFail2.win.__rhAutomation.executeSingleRunningHubTask({
        task_id: "01::SEG_RETRY_FAIL2",
        segment_name: "SEG_RETRY_FAIL2",
        duration: 10,
        prompt: "测试连续两次执行失败 @image1 。",
        images: [{ name: "@image1_bg.png", data_url: "data:image/png;base64,iVBORw0KGgo=" }],
        send_ready_poll_ms: 15,
        send_ready_stable_checks: 1,
        submit_confirm_ms: 30,
        poll_interval_ms: 20,
        fail_confirm_checks: 2,
        retry_backoff_ms: 15,
        max_wait_ms: 2500
      }),
      /已自动重试 1 次仍执行失败/
    );
    assert.strictEqual(clicks2, 2, "must NEVER perform a 3rd retry send");

    // 4) Desktop Story Video passes max_attempts: 1 -> fails fast after strictly 1 click (NO in-page resend; desktop closes & reopens browser instead!)
    const hSingle = buildRunowHarness({ feeText: "免费" });
    const feedSingle = makeNode("div", { classes: ["qcv2-result-feed"] });
    hSingle.doc.body.appendChild(feedSingle);
    let clicksSingle = 0;
    hSingle.sendBtn.addEventListener("click", () => {
      clicksSingle++;
      setTimeout(() => {
        feedSingle.appendChild(makeNode("div", {
          classes: ["qcv2-result-card"],
          children: [makeNode("div", { text: "⚠️ 执行失败" })]
        }));
      }, 25);
    });
    await assert.rejects(
      () => hSingle.win.__rhAutomation.executeSingleRunningHubTask({
        task_id: "01::SEG_MAX1",
        segment_name: "SEG_MAX1",
        duration: 10,
        max_attempts: 1,
        prompt: "测试 max_attempts=1 不在页内重发 @image1 。",
        images: [{ name: "@image1_bg.png", data_url: "data:image/png;base64,iVBORw0KGgo=" }],
        send_ready_poll_ms: 15,
        send_ready_stable_checks: 1,
        submit_confirm_ms: 30,
        poll_interval_ms: 20,
        fail_confirm_checks: 2,
        retry_backoff_ms: 15,
        max_wait_ms: 2500
      }),
      /执行失败/
    );
    assert.strictEqual(clicksSingle, 1, "max_attempts=1 must NOT perform in-page resend");
  });

  await t("Disconnect fallback download, downloadCompleted tracking, mark_task_downloaded RPC & manual download button work", async () => {
    const h = buildRunowHarness({ feeText: "免费" });
    const rh = h.win.__rhAutomation;

    // Auto-complete generation inside test helper
    h.sendBtn.addEventListener("click", () => {
      setTimeout(() => {
        h.win.__rhNetState.videoUrls.push("https://rh-hk-images.xiaoyaoyou.com/out/01_test_fallback.mp4");
      }, 25);
    });

    const taskObj = {
      task_id: "01_测试::01_开场分镜",
      project_name: "01_测试",
      segment_name: "EP01_SC01_SEG01_0-12s_12s_开场分镜",
      clean_stem: "01_开场分镜",
      video_filename: "01_开场分镜.mp4",
      duration: 12,
      prompt: "参考 @image1 生成。",
      images: [{ name: "@image1_bg.png", data_url: "data:image/png;base64,iVBORw0KGgo=" }],
      download_path: "FlowCue_Story/01_测试/01_开场分镜.mp4",
      send_ready_poll_ms: 15,
      send_ready_stable_checks: 1,
      submit_confirm_ms: 30,
      poll_interval_ms: 20,
      max_wait_ms: 2000
    };

    // 1) Hosted runQueue when desktop WS is disconnected triggers automatic browser fallback download
    assert.strictEqual(rh.isDesktopConnected(), false);
    rh.getState().tasks = [taskObj];
    const out = await rh.runQueue(rh.getState().tasks, { batchId: "rh_b1", statusHook: () => {}, allowDisconnectFallback: true });
    assert.strictEqual(out.results[0].status, "success");
    const dlPayloads = () => h.extMessages.filter((m) => m.action === "download");
    assert.strictEqual(dlPayloads().length, 1, "Disconnected desktop must auto-trigger browser fallback download");
    assert.strictEqual(dlPayloads()[0].filename, "FlowCue_Story/01_测试/01_开场分镜.mp4");

    // 2) Simulated downloadCompleted message flips task to downloaded and updates toggle badge
    h.win.dispatchEvent({
      type: "message",
      source: h.win,
      data: {
        sender: "flow-isolated-event",
        event: "downloadCompleted",
        data: {
          url: "https://rh-hk-images.xiaoyaoyou.com/out/01_test_fallback.mp4",
          task: {
            platform: "runninghub",
            taskId: "01_测试::01_开场分镜",
            download_path: "FlowCue_Story/01_测试/01_开场分镜.mp4",
            video_filename: "01_开场分镜.mp4"
          }
        }
      }
    });
    const st = rh.getState();
    assert.strictEqual(st.tasks[0].download_status, "downloaded");
    assert.strictEqual(st.tasks[0].download_source, "browser");

    // 3) Reset to none & test markTaskDownloaded + manualDownloadTask with DOM/net scan
    st.tasks[0].download_status = "none";
    const mRes = await rh.manualDownloadTask(st.tasks[0]);
    assert.strictEqual(mRes.ok, true);
    assert.strictEqual(dlPayloads().length, 2);
    assert.strictEqual(dlPayloads()[1].task.manual, true);
    assert.strictEqual(dlPayloads()[1].filename, "FlowCue_Story/01_测试/01_开场分镜.mp4");

    rh.markTaskDownloaded({ task_id: "01_测试::01_开场分镜" }, "desktop", "桌面端已保存");
    assert.strictEqual(st.tasks[0].download_status, "downloaded");
    assert.strictEqual(st.tasks[0].download_source, "desktop");
    assert.ok(rh.scanPageVideosForFallback().length >= 1);
  });

  await t("background.js whitelist tolerates missing tab.url & RunningHub 3-tier manual download (desktop RPC + in-page Blob fallback)", async () => {
    // 1) Test background.js handleDownload inside Node VM (covers empty sender.tab.url & CDN allowlist)
    const bgSrc = fs.readFileSync(path.join(ROOT, "extension", "background.js"), "utf8");
    const msgListeners = [];
    const sessionStore = {};
    const dlCalls = [];
    let dlSeq = 100;
    const bgSandbox = {
      console: { log() {}, warn() {}, error() {} },
      fetch: async () => ({ ok: false, status: 404 }),
      navigator: { userAgent: "Mozilla/5.0" },
      URL,
      Map, Set, Array, Object, Promise, RegExp, Math, Date, JSON, Number, String, Boolean, Error, Uint32Array,
      crypto: { getRandomValues: (arr) => arr.fill(7) },
      setTimeout, clearTimeout, setInterval, clearInterval,
      chrome: {
        runtime: {
          id: "ext_test_id",
          lastError: null,
          getManifest: () => ({ version: manifest.version }),
          getURL: (p) => `chrome-extension://ext_test_id/${p}`,
          onInstalled: { addListener: () => {} },
          onMessage: { addListener: (fn) => msgListeners.push(fn) },
          onConnect: { addListener: () => {} },
          getPlatformInfo: (cb) => cb && cb()
        },
        downloads: {
          download: (opts, cb) => {
            dlCalls.push(opts);
            cb(++dlSeq);
          },
          search: async () => [{ state: "in_progress" }],
          onDeterminingFilename: { addListener: () => {} },
          onChanged: { addListener: () => {} }
        },
        storage: {
          local: { get: (_k, cb) => cb ? cb({}) : Promise.resolve({}), set: (_d, cb) => cb && cb() },
          session: {
            get: async (keys) => {
              const arr = Array.isArray(keys) ? keys : [keys];
              const res = {};
              for (const k of arr) res[k] = sessionStore[k];
              return res;
            },
            set: async (obj) => Object.assign(sessionStore, obj),
            remove: async (k) => { delete sessionStore[k]; }
          }
        },
        tabs: { sendMessage: async () => {}, update: async () => {} },
        windows: { get: async () => ({}), update: async () => {} }
      }
    };
    vm.runInNewContext(bgSrc, bgSandbox, { filename: "background.js" });
    const invokeBg = (msg, sender) => new Promise((resolve) => {
      msgListeners[0](msg, sender, resolve);
    });

    const okWithTab = await invokeBg(
      {
        action: "download",
        url: "https://rh-hk-images.xiaoyaoyou.com/out/05_clip.mp4?v=1",
        filename: "FlowCue_Story/P1/05_clip.mp4",
        task: { platform: "runninghub", manual: true, taskId: "t5", submissionId: "t5", mediaId: "t5", download_path: "FlowCue_Story/P1/05_clip.mp4" }
      },
      { tab: { id: 1, url: "https://www.runninghub.ai/runow/123" }, frameId: 0 }
    );
    assert.strictEqual(okWithTab.success, true, `expected success with RH tab url, got ${JSON.stringify(okWithTab)}`);

    // Even if sender.tab.url is missing ("") on detached/sandboxed call, CDN allowlist + sender.origin permits RH download
    const okNoTabUrl = await invokeBg(
      {
        action: "download",
        url: "https://rh-hk-images.xiaoyaoyou.com/out/05_clip_notab.mp4",
        filename: "FlowCue_Story/P1/05_clip.mp4",
        task: { platform: "runninghub", manual: true, taskId: "t5b", submissionId: "t5b", mediaId: "t5b", download_path: "FlowCue_Story/P1/05_clip.mp4" }
      },
      { tab: { id: 1, url: "" }, origin: "https://www.runninghub.ai", frameId: 0 }
    );
    assert.strictEqual(okNoTabUrl.success, true, `expected success without tab.url, got ${JSON.stringify(okNoTabUrl)}`);

    // Non-RH untrusted host must STILL be rejected with hostname detail
    const blockedRes = await invokeBg(
      {
        action: "download",
        url: "https://evil.example.com/bad.mp4",
        filename: "FlowCue_Story/P1/bad.mp4",
        task: { platform: "flow", manual: true, taskId: "tb", submissionId: "tb", mediaId: "tb", download_path: "FlowCue_Story/P1/bad.mp4" }
      },
      { tab: { id: 2, url: "https://labs.google/fx/tools/flow" }, frameId: 0 }
    );
    assert.ok(blockedRes.error && blockedRes.error.includes("下载域名不受信任 (evil.example.com)"), `unexpected blocked error: ${JSON.stringify(blockedRes)}`);

    // 2) Tier-3 In-Page Blob fallback when chrome.downloads rejects (e.g. stale SW)
    const clickedAnchors = [];
    const hBlobFb = buildRunowHarness({
      feeText: "免费",
      onExtensionCall: async (payload) => {
        if (payload.action === "download") {
          return { error: "下载域名不受信任，已安全拦截" };
        }
        return { ok: true };
      },
      fetchImpl: async (url) => ({
        ok: true,
        url,
        headers: { get: () => "video/mp4" },
        blob: async () => ({ size: 4096, type: "video/mp4" }),
        clone() { return { text: async () => "{}" }; }
      })
    });
    const origCreateEl = hBlobFb.doc.createElement;
    hBlobFb.doc.createElement = (tag) => {
      const el = origCreateEl(tag);
      if (String(tag).toLowerCase() === "a") {
        el.click = () => clickedAnchors.push({ href: el.href, download: el.download });
      }
      return el;
    };
    const fbTask = {
      task_id: "01_P::05_test",
      project_name: "01_P",
      video_filename: "05_test.mp4",
      download_path: "FlowCue_Story/01_P/05_test.mp4",
      video_url: "https://rh-hk-images.xiaoyaoyou.com/out/05_test.mp4",
      status: "success"
    };
    hBlobFb.win.__rhAutomation.getState().tasks = [fbTask];
    const fbRes = await hBlobFb.win.__rhAutomation.manualDownloadTask(fbTask);
    assert.strictEqual(fbRes.ok, true);
    assert.strictEqual(fbRes.source, "browser_blob");
    assert.strictEqual(fbTask.download_status, "downloaded");
    assert.strictEqual(fbTask.download_source, "browser_blob");
    assert.strictEqual(clickedAnchors.length, 1);
    assert.strictEqual(clickedAnchors[0].download, "05_test.mp4");
    assert.ok(clickedAnchors[0].href.startsWith("blob:https://www.runninghub.ai/mock_"));

    // 3) Tier-1 Desktop direct download delegation when WS connected
    const manualReqs = [];
    let sockId = "";
    const hDesk = buildRunowHarness({
      feeText: "免费",
      onExtensionCall: async (payload) => {
        if (payload.action === "getInstanceInfo") {
          return { instance_id: "FC-MAN1", instance_name: "Man", browser_session: "SMAN" };
        }
        if (payload.action === "getBgVersion") {
          return { version: "1.3.21-rh-dl", relay: true, ext_version: manifest.version, nativeDrag: true };
        }
        return { ok: true };
      },
      onRelayWsMessage: (msg, { win }) => {
        if (msg.op === "open") {
          sockId = msg.id;
          queueMicrotask(() => {
            win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ws", id: msg.id, event: "ack" } });
            win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ws", id: msg.id, event: "open" } });
          });
        } else if (msg.op === "send") {
          const d = JSON.parse(msg.data);
          if (d.type === "online") {
            queueMicrotask(() => win.dispatchEvent({
              type: "message",
              source: win,
              data: { sender: "flow-isolated-ws", id: msg.id, event: "message", data: JSON.stringify({ type: "server_hello", server: "FlowCue", client_id: "FC-MAN1@rh" }) }
            }));
          } else if (d.type === "manual_download_request") {
            manualReqs.push(d);
            queueMicrotask(() => win.dispatchEvent({
              type: "message",
              source: win,
              data: {
                sender: "flow-isolated-ws",
                id: msg.id,
                event: "message",
                data: JSON.stringify({
                  action: "manual_download_ack",
                  request_id: "rpc_1",
                  params: { request_id: d.request_id, accepted: true, target_path: "D:\\story\\01_P\\videos\\05_test.mp4" }
                })
              }
            }));
          }
        }
      }
    });
    const waitConnected = async () => {
      for (let i = 0; i < 120; i++) {
        if (hDesk.win.__rhAutomation.isDesktopConnected()) return true;
        await new Promise((r) => setTimeout(r, 30));
      }
      return false;
    };
    assert.strictEqual(await waitConnected(), true, "desktop bridge must connect");
    const deskTask = {
      task_id: "01_P::05_desk",
      project_name: "01_P",
      video_filename: "05_test.mp4",
      download_path: "FlowCue_Story/01_P/05_test.mp4",
      target_video_path: "D:\\story\\01_P\\videos\\05_test.mp4",
      video_url: "https://rh-hk-images.xiaoyaoyou.com/out/05_desk.mp4",
      status: "success"
    };
    hDesk.win.__rhAutomation.getState().tasks = [deskTask];
    const deskDlRes = await hDesk.win.__rhAutomation.manualDownloadTask(deskTask);
    assert.strictEqual(deskDlRes.ok, true);
    assert.strictEqual(deskDlRes.source, "desktop");
    assert.strictEqual(manualReqs.length, 1);
    assert.strictEqual(hDesk.extMessages.filter((m) => m.action === "download").length, 0, "desktop delegation must not duplicate chrome.downloads call");

    // Simulate desktop completion RPC
    hDesk.win.dispatchEvent({
      type: "message",
      source: hDesk.win,
      data: {
        sender: "flow-isolated-ws",
        id: sockId,
        event: "message",
        data: JSON.stringify({ action: "mark_task_downloaded", request_id: "rpc_2", params: { task_id: "01_P::05_desk" } })
      }
    });
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(deskTask.download_status, "downloaded");
    assert.strictEqual(deskTask.download_source, "desktop");
  });

  await t("detectRunningHubLoginState blocks logged-out pages ('登录 Runow' / '登录后显示价格' / login modal) and skips upload/send immediately", async () => {
    const wsSent = [];
    let sockId = null;
    const h = buildRunowHarness({
      feeText: "登录后显示价格",
      onRelayWsMessage: (msg, { win }) => {
        if (msg.op === "open") {
          sockId = msg.id;
          queueMicrotask(() => {
            win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ws", id: msg.id, event: "ack" } });
            win.dispatchEvent({ type: "message", source: win, data: { sender: "flow-isolated-ws", id: msg.id, event: "open" } });
          });
        } else if (msg.op === "send") {
          const d = JSON.parse(msg.data);
          wsSent.push(d);
          if (d.type === "online") {
            queueMicrotask(() => win.dispatchEvent({
              type: "message",
              source: win,
              data: { sender: "flow-isolated-ws", id: msg.id, event: "message", data: JSON.stringify({ type: "server_hello", server: "FlowCue", client_id: "FC-NL1@rh" }) }
            }));
          }
        }
      }
    });
    // Replace sidebar account button text with authentic logged-out DOM ("登录 Runow / 同步项目与创作记录")
    const acctBtn = h.doc.querySelector(".qcv2-miora-account-trigger");
    acctBtn.setAttribute("data-testid", "miora-account-trigger");
    acctBtn.textContent = "登录 Runow 同步项目与创作记录";

    const rh = h.win.__rhAutomation;
    const st = rh.detectRunningHubLoginState();
    assert.strictEqual(st.loggedIn, false, "must detect logged-out page");
    const acct = rh.readRunningHubAccountInfo();
    assert.strictEqual(acct.logged_in, false);
    assert.strictEqual(acct.free_quota_available, null, "logged-out must not be mislabeled as daily-used");
    assert.ok(acct.quota_text.includes("未登录"));

    // Wait for bridge connect
    for (let i = 0; i < 120 && !rh.isDesktopConnected(); i++) {
      await new Promise((r) => setTimeout(r, 25));
    }
    assert.strictEqual(rh.isDesktopConnected(), true);
    const onlineMsg = wsSent.find((m) => m.type === "online");
    assert.strictEqual(onlineMsg.logged_in, false);
    assert.strictEqual(onlineMsg.credits, 0);

    // 1) get_points must immediately reply logged_in=false
    h.win.dispatchEvent({
      type: "message",
      source: h.win,
      data: {
        sender: "flow-isolated-ws",
        id: sockId,
        event: "message",
        data: JSON.stringify({ action: "get_points", request_id: "req_pts_nl", params: {} })
      }
    });
    await new Promise((r) => setTimeout(r, 30));
    const ptsResp = wsSent.find((m) => m.action === "get_points_response" && m.request_id === "req_pts_nl");
    assert.ok(ptsResp, "must reply get_points_response");
    assert.strictEqual(ptsResp.logged_in, false);
    assert.strictEqual(ptsResp.data.logged_in, false);
    assert.strictEqual(ptsResp.data.remaining_points, 0);

    // 2) run_tasks must immediately reject at Gate 0 with NOT_LOGGED_IN without uploading any image or clicking send
    let sendClicks = 0;
    h.sendBtn.addEventListener("click", () => { sendClicks++; });
    h.win.dispatchEvent({
      type: "message",
      source: h.win,
      data: {
        sender: "flow-isolated-ws",
        id: sockId,
        event: "message",
        data: JSON.stringify({
          action: "run_tasks",
          request_id: "req_run_nl",
          params: {
            batch_id: "rh_nl_test",
            tasks: [{
              task_id: "seg_nl_1",
              segment_name: "01_test",
              prompt: "test prompt",
              duration: 10,
              images: [{ local_image_path: "D:\\a.png" }]
            }]
          }
        })
      }
    });
    await new Promise((r) => setTimeout(r, 40));
    const runResp = wsSent.find((m) => m.action === "run_tasks_response" && m.request_id === "req_run_nl");
    assert.ok(runResp, "must reply run_tasks_response");
    assert.strictEqual(runResp.success, false);
    assert.strictEqual(runResp.error_code, "NOT_LOGGED_IN");
    assert.strictEqual(runResp.logged_in, false);
    assert.strictEqual(h.uploadOrderLog.length, 0, "must upload ZERO reference images when not logged in");
    assert.strictEqual(sendClicks, 0, "must NEVER click send button when not logged in");

    // 3) Expired session: page looks logged in initially, but clicking Send pops up a login modal -> abort without firing onSubmitted!
    const h2 = buildRunowHarness({ feeText: "免费" });
    let submittedFired = false;
    h2.sendBtn.addEventListener("click", () => {
      const dlg = makeNode("div", { attrs: { role: "dialog" }, text: "欢迎登录 登录 Runow Continue with Google" });
      h2.doc.body.appendChild(dlg);
    });
    const hookedStatuses = [];
    const outcome = await h2.win.__rhAutomation.runQueue(
      [{ task_id: "seg_exp", segment_name: "02_exp", prompt: "hello", duration: 10, images: [], send_ready_poll_ms: 10, submit_confirm_ms: 400 }],
      { statusHook: (st) => { hookedStatuses.push(st); if (st.status === "submitted") submittedFired = true; } }
    );
    assert.strictEqual(submittedFired, false, "must NEVER emit 'submitted' when clicking Send pops up login modal");
    assert.strictEqual(outcome.results[0].status, "failed");
    assert.strictEqual(outcome.results[0].error_code, "NOT_LOGGED_IN");
    assert.strictEqual(outcome.results[0].logged_in, false);
    assert.ok(hookedStatuses.some((s) => s.error_code === "NOT_LOGGED_IN" && s.logged_in === false));
  });

  await t("get_points from Agent/Seedance ('988.72积分') switches to 视频 + Minimax H3 and waits for async fee update to '免费'", async () => {
    const wsSent = [];
    let sockId = null;
    const h = buildRunowHarness({
      feeText: "988.72积分",
      onRelaySend: (id, raw) => {
        sockId = id;
        try { wsSent.push(JSON.parse(raw)); } catch (_) {}
      }
    });
    // Start on Agent tab (just like opening runninghub.ai/runow/ by default)
    const tabAgent = h.doc.querySelector('button[role="tab"]');
    tabAgent.click();
    // Simulate React updating fee pill asynchronously 250ms AFTER Minimax H3-RH Enhanced is selected
    const origClick = h.modelChip.click.bind(h.modelChip);
    h.modelChip.addEventListener("click", () => {
      const dd = h.doc.querySelector(".qcv2-model-dropdown");
      if (!dd) return;
      for (const row of dd.querySelectorAll(".qcv2-model-row")) {
        if (String(row.textContent || "").includes("Minimax H3-RH Enhanced")) {
          row.addEventListener("click", () => {
            setTimeout(() => { h.feeVal.textContent = "免费"; }, 250);
          });
        }
      }
    });
    void origClick;

    await h.triggerBridgeOpen();
    await new Promise((r) => setTimeout(r, 40));
    const onlineMsg = wsSent.find((m) => m.type === "online");
    assert.ok(onlineMsg, "must send online on connect");
    assert.strictEqual(onlineMsg.free_quota_available, null, "Initial online on Agent page MUST NOT mark exhausted!");
    assert.ok(String(onlineMsg.quota_text || "").includes("Agent"), `Expected Agent hint on online, got: ${onlineMsg.quota_text}`);

    // Now simulate clicking '🔄 刷新额度' -> sends get_points with model + auto_prepare=true
    h.win.dispatchEvent({
      type: "message",
      source: h.win,
      data: {
        sender: "flow-isolated-ws",
        id: sockId,
        event: "message",
        data: JSON.stringify({
          action: "get_points",
          request_id: "req_pts_h3_async",
          params: { model: "Minimax H3-RH Enhanced", auto_prepare: true }
        })
      }
    });
    const deadline = Date.now() + 5000;
    while (Date.now() < deadline && !wsSent.some((m) => m.action === "get_points_response" && m.request_id === "req_pts_h3_async")) {
      await new Promise((r) => setTimeout(r, 40));
    }
    const resp = wsSent.find((m) => m.action === "get_points_response" && m.request_id === "req_pts_h3_async");
    assert.ok(resp, "must receive get_points_response");
    assert.strictEqual(h.getModelLabel(), "Minimax H3-RH Enhanced", "must have switched to Minimax H3-RH Enhanced");
    assert.strictEqual(resp.free_quota_available, true, "must wait for async React fee update and return true instead of stale Seedance 988.72积分!");
    assert.strictEqual(resp.quota_verified, true);
    assert.ok(String(resp.quota_text || "").includes("免费"));
  });

  assert.strictEqual(passed, 19, `expected 19 test groups, got ${passed}`);
  console.log(`\nAll ${passed} RunningHub DOM test groups passed.`);
})();
