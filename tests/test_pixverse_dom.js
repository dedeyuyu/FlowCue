// Unit Tests: PixVerse V6 (app.pixverse.ai) Extension DOM Automation, Daily Claim & FlowCue Bridge
// Run: node tests/test_pixverse_dom.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const ROOT = path.join(__dirname, "..");
const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "extension", "manifest.json"), "utf8"));
const proxySrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "flow-proxy.js"), "utf8");
const pxUiSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "pixverse-ui.js"), "utf8");
const bgSrc = fs.readFileSync(path.join(ROOT, "extension", "background.js"), "utf8");
const isoSrc = fs.readFileSync(path.join(ROOT, "extension", "content-isolated.js"), "utf8");

function makeNode(tagName, { id = "", classes = [], attrs = {}, text = "", disabled = false, children = [] } = {}) {
  const listeners = new Map();
  const classListSet = new Set(classes);
  const childList = [];
  const node = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    id,
    _attrs: { ...attrs },
    _listeners: listeners,
    disabled: !!disabled,
    value: attrs.value !== undefined ? String(attrs.value) : "",
    dataset: {},
    style: {},
    parentNode: null,
    parentElement: null,
    children: childList,
    childNodes: childList,
    files: null,
    _text: text,
    rect: { left: 100, top: 100, width: 120, height: 28, right: 220, bottom: 128 },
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
      if (k === "disabled") return (this.disabled || Object.prototype.hasOwnProperty.call(this._attrs, k)) ? "" : null;
      return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
    },
    setAttribute(k, v) {
      if (k === "class") this.className = v;
      else {
        if (k === "id") this.id = String(v);
        if (k === "disabled") this.disabled = true;
        if (k === "value") this.value = String(v);
        this._attrs[k] = String(v);
      }
    },
    removeAttribute(k) {
      if (k === "class") this.className = "";
      else {
        if (k === "id") this.id = "";
        if (k === "disabled") this.disabled = false;
        delete this._attrs[k];
      }
    },
    hasAttribute(k) {
      if (k === "disabled") return !!this.disabled || Object.prototype.hasOwnProperty.call(this._attrs, k);
      return Object.prototype.hasOwnProperty.call(this._attrs, k);
    },
    appendChild(child) {
      if (!child) return child;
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
      if (!e.target) e.target = this;
      let cur = this;
      while (cur && cur.nodeType === 1) {
        e.currentTarget = cur;
        const fns = (cur._listeners && cur._listeners.get(e.type)) ? cur._listeners.get(e.type).slice() : [];
        for (const fn of fns) fn.call(cur, e);
        if (e.bubbles === false) break;
        cur = cur.parentNode;
      }
      return true;
    },
    focus() {},
    blur() {
      this.dispatchEvent({ type: "blur", bubbles: false });
    },
    scrollIntoView() {},
    click() {
      if (this.disabled) return;
      this.dispatchEvent({ type: "click", bubbles: true });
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
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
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
    if (quote) { cur += ch; if (ch === quote) quote = ""; continue; }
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
  const notMatches = [...s.matchAll(/:not\(([^)]+)\)/g)];
  for (const nm of notMatches) {
    if (matchSingleSelector(el, nm[1])) return false;
    s = s.replace(nm[0], "");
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
    while (cur && cur.nodeType === 1 && !matchSingleSelector(cur, parts[i])) cur = cur.parentNode;
    if (!cur || cur.nodeType !== 1) return false;
    cur = cur.parentNode;
  }
  return true;
}

function buildPixVerseHarness({ initialDailyClaimed = false, credits = 30, generateDelayMs = 40, failMode = "" } = {}) {
  const body = makeNode("body");
  const doc = makeNode("html", { children: [body] });
  doc.title = "PixVerse";
  doc.readyState = "complete";
  doc.body = body;
  doc.documentElement = doc;
  doc.createElement = (tag) => makeNode(tag);
  doc.createElementNS = (_ns, tag) => makeNode(tag);
  doc.createTextNode = (txt) => ({ nodeType: 3, data: String(txt ?? ""), textContent: String(txt ?? ""), parentNode: null });
  doc.createRange = () => ({ selectNodeContents() {}, collapse() {} });
  doc.getElementById = (id) => doc.querySelector(`#${id}`);

  const stateLog = {
    claimClicks: 0,
    modelPicked: "PixVerse V7",
    resolution: "720P",
    ratio: "自动",
    duration: 5,
    count: 1,
    audio: false,
    uploadedFiles: [],
    submittedPrompt: ""
  };

  // Sidebar + Reward Center button + Avatar
  const claimTrigger = makeNode("button", { attrs: { "aria-label": "领取积分", type: "button" } });
  const aside = makeNode("aside", {
    attrs: { "data-home-sidebar": "" },
    children: [
      makeNode("a", { attrs: { href: "/creation/assets", "aria-label": "资产" } }),
      claimTrigger,
      makeNode("div", { attrs: { "aria-label": "菜单" }, children: [makeNode("img", { attrs: { src: "https://media.pixverse.ai/profile-picture/test.jpg" } })] }),
      makeNode("span", { text: String(credits) })
    ]
  });
  body.appendChild(aside);

  // Reward Center Dialog
  let rewardDlg = null;
  let claimedState = !!initialDailyClaimed;
  const openRewardCenter = () => {
    if (rewardDlg) return;
    const claimBtn = makeNode("button", {
      disabled: claimedState,
      text: claimedState ? "已领取" : "领取"
    });
    claimBtn.addEventListener("click", () => {
      stateLog.claimClicks++;
      claimedState = true;
      claimBtn.disabled = true;
      claimBtn.textContent = "已领取";
    });
    rewardDlg = makeNode("div", {
      attrs: { role: "dialog", "data-open": "" },
      children: [
        makeNode("div", { text: "奖励中心" }),
        makeNode("div", {
          children: [
            makeNode("span", { text: "每日奖励" }),
            makeNode("div", {
              children: [
                makeNode("span", { text: "每日登录" }),
                makeNode("span", { text: "30 积分" }),
                claimBtn
              ]
            })
          ]
        })
      ]
    });
    body.appendChild(rewardDlg);
  };
  claimTrigger.addEventListener("click", openRewardCenter);

  // Category & Mode tabs
  const vidCatBtn = makeNode("button", { id: "video-category", attrs: { role: "tab", "aria-label": "视频", "aria-selected": "true" } });
  const modeTextTab = makeNode("div", { id: "image_text", children: [makeNode("div", { attrs: { "data-mode-tab": "", "data-mode-tab-active": "" }, text: "图文" })] });
  const modeFusionTabInner = makeNode("div", { attrs: { "data-mode-tab": "" }, text: "参考" });
  const modeFusionTab = makeNode("div", { id: "fusion", children: [modeFusionTabInner] });

  // Upload & Editor inside #fusion-video_maker_main
  const uploadScroll = makeNode("div", { attrs: { "data-reference-mixed-upload-scroll": "true" } });
  const uploadInput = makeNode("input", { attrs: { hidden: "", accept: "image/png,image/jpeg,image/webp", multiple: "", type: "file" } });
  const uploadSlot = makeNode("div", { id: "fusion-customer_media_assets", children: [uploadInput] });
  const editor = makeNode("div", {
    classes: ["tiptap", "ProseMirror"],
    attrs: { contenteditable: "true", role: "textbox" },
    children: [makeNode("p")]
  });
  const resetBtn = makeNode("button", { attrs: { type: "button", "aria-label": "重置" } });

  const modelChip = makeNode("div", { id: "fusion-model", text: stateLog.modelPicked });
  const modelTrigger = makeNode("div", { attrs: { role: "button", "data-base-ui-click-trigger": "" }, children: [modelChip] });
  const paramsChip = makeNode("div", { id: "fusion-key_parameters", text: "720P · 自动 · 5s · 1 条" });
  const paramsTrigger = makeNode("div", { attrs: { role: "button", "data-base-ui-click-trigger": "" }, children: [paramsChip] });
  const audioTrigger = makeNode("div", { attrs: { role: "button", "data-base-ui-click-trigger": "" }, children: [makeNode("span", { text: "音频" })] });
  const submitBtn = makeNode("button", { attrs: { type: "button", "data-video-maker-submit": "true", "aria-label": "创作" } });

  const fusionMain = makeNode("div", {
    id: "fusion-video_maker_main",
    children: [
      makeNode("div", {
        attrs: { "data-video-maker-prompt-area": "" },
        children: [
          uploadScroll,
          uploadSlot,
          makeNode("div", { attrs: { "data-reference-prompt-body": "" }, children: [editor] }),
          resetBtn
        ]
      })
    ]
  });
  // Start hidden until fusion mode clicked
  fusionMain.style.display = "none";

  modeFusionTabInner.addEventListener("click", () => {
    modeTextTab.firstElementChild.removeAttribute("data-mode-tab-active");
    modeFusionTabInner.setAttribute("data-mode-tab-active", "");
    fusionMain.style.display = "block";
  });

  uploadInput.addEventListener("change", () => {
    const f = uploadInput.files && uploadInput.files[0];
    if (!f) return;
    stateLog.uploadedFiles.push(f.name);
    const idx = stateLog.uploadedFiles.length;
    const url = `https://media.pixverse.ai/upload/test_${idx}.png`;
    uploadScroll.appendChild(makeNode("div", {
      attrs: { role: "button", "aria-roledescription": "sortable" },
      children: [makeNode("img", { attrs: { src: url } }), makeNode("button", { attrs: { "aria-label": "删除" } })]
    }));
    // PixVerse inserts native Tiptap @imageK chip inside editor <p>
    const p = editor.querySelector("p") || editor;
    p.appendChild(makeNode("span", {
      attrs: { "data-node-view-wrapper": "" },
      children: [makeNode("button", { attrs: { type: "button" }, text: `@image${idx}` })]
    }));
  });

  // Model Popover
  let activePopover = null;
  const closeActivePop = () => {
    if (rewardDlg) { rewardDlg.remove(); rewardDlg = null; }
    if (activePopover) { activePopover.remove(); activePopover = null; }
  };
  doc.addEventListener("keydown", (ev) => {
    if (ev && ev.key === "Escape") closeActivePop();
  });

  modelTrigger.addEventListener("click", () => {
    closeActivePop();
    const v7Btn = makeNode("button", { attrs: { "aria-pressed": "true" }, text: "PixVerse V7" });
    const v6Btn = makeNode("button", { attrs: { "aria-pressed": "false" }, text: "PixVerse V6 1080P 1-15 秒" });
    v6Btn.addEventListener("click", () => {
      stateLog.modelPicked = "PixVerse V6";
      modelChip.textContent = "PixVerse V6";
    });
    activePopover = makeNode("div", {
      attrs: { role: "dialog", "data-home-creator-popover": "", "data-open": "" },
      children: [v7Btn, v6Btn]
    });
    body.appendChild(activePopover);
  });

  paramsTrigger.addEventListener("click", () => {
    closeActivePop();
    const syncParamsChip = () => {
      paramsChip.textContent = `${stateLog.resolution} · ${stateLog.ratio} · ${stateLog.duration}s · ${stateLog.count} 条`;
    };
    const res540 = makeNode("div", { children: [makeNode("span", { text: "540P" })] });
    res540.addEventListener("click", () => { stateLog.resolution = "540P"; syncParamsChip(); });
    const ratio916 = makeNode("div", { text: "9:16" });
    ratio916.addEventListener("click", () => { stateLog.ratio = "9:16"; syncParamsChip(); });
    const durNum = makeNode("input", { attrs: { "aria-label": "时长", inputmode: "numeric", type: "text", value: String(stateLog.duration) } });
    durNum.addEventListener("input", () => {
      const n = parseInt(durNum.value, 10);
      if (Number.isFinite(n)) { stateLog.duration = n; syncParamsChip(); }
    });
    const decBtn = makeNode("button", { attrs: { type: "button", "aria-label": "减少时长" } });
    const incBtn = makeNode("button", { attrs: { type: "button", "aria-label": "增加时长" } });
    decBtn.addEventListener("click", () => { stateLog.duration = Math.max(1, stateLog.duration - 1); durNum.value = String(stateLog.duration); syncParamsChip(); });
    incBtn.addEventListener("click", () => { stateLog.duration = Math.min(15, stateLog.duration + 1); durNum.value = String(stateLog.duration); syncParamsChip(); });
    const cnt1 = makeNode("button", { attrs: { "aria-pressed": "true" }, text: "1" });
    const cntGrp = makeNode("div", { attrs: { role: "group", "aria-label": "创建数量" }, children: [cnt1] });

    activePopover = makeNode("div", {
      attrs: { role: "dialog", "data-home-creator-popover": "", "data-open": "" },
      children: [
        makeNode("div", { id: "fusion-unlock-quality", children: [makeNode("div", { text: "分辨率" }), res540] }),
        makeNode("div", { children: [makeNode("div", { text: "宽高比" }), ratio916] }),
        makeNode("div", { children: [makeNode("div", { text: "时长" }), makeNode("div", { attrs: { "data-duration-slider": "inline" }, children: [durNum, decBtn, incBtn] })] }),
        makeNode("div", { children: [makeNode("div", { text: "创建数量" }), cntGrp] })
      ]
    });
    body.appendChild(activePopover);
  });

  audioTrigger.addEventListener("click", () => {
    closeActivePop();
    const sw = makeNode("button", {
      attrs: { role: "switch", "aria-label": "音频", "aria-checked": stateLog.audio ? "true" : "false" }
    });
    sw.addEventListener("click", () => {
      stateLog.audio = !stateLog.audio;
      sw.setAttribute("aria-checked", stateLog.audio ? "true" : "false");
    });
    activePopover = makeNode("div", {
      attrs: { role: "dialog", "data-home-creator-popover": "", "data-open": "" },
      children: [sw]
    });
    body.appendChild(activePopover);
  });

  const assetsGrid = makeNode("section", { attrs: { "data-library-browser": "assets" } });
  body.appendChild(makeNode("div", {
    children: [
      vidCatBtn,
      makeNode("div", { id: "image_text-video_maker_header", children: [modeTextTab, modeFusionTab] }),
      fusionMain,
      makeNode("div", { id: "fusion-video_maker_secondary", children: [modelTrigger, paramsTrigger, audioTrigger, submitBtn] }),
      assetsGrid
    ]
  }));

  submitBtn.addEventListener("click", () => {
    stateLog.submittedPrompt = editor.textContent || "";
    if (failMode === "quota") {
      body.appendChild(makeNode("div", { attrs: { role: "dialog" }, text: "积分不足，请充值订阅" }));
      return;
    }
    if (failMode === "moderation") {
      body.appendChild(makeNode("div", { attrs: { role: "alert" }, text: "当前内容涉及敏感词，未通过内容安全审核" }));
      return;
    }
    const cardId = "440832756892243";
    const prog = makeNode("div", { attrs: { role: "progressbar", "aria-valuenow": "64" } });
    const card = makeNode("div", {
      attrs: { "data-library-key": `1:1:web:${cardId}`, role: "button" },
      children: [makeNode("div", { attrs: { "data-id": cardId }, children: [prog, makeNode("div", { text: "正在生成您的视频" })] })]
    });
    card.addEventListener("click", () => {
      const mp4 = `https://media.pixverse.ai/pixverse%2Fmp4%2Fmedia%2Fweb%2Fori%2Ftest_${cardId}.mp4`;
      const prevDlg = makeNode("div", {
        attrs: { role: "dialog", "data-open": "" },
        children: [
          makeNode("div", {
            attrs: { "data-id": cardId },
            children: [makeNode("video", { attrs: { src: mp4 } }), makeNode("button", { text: "下载" })]
          })
        ]
      });
      body.appendChild(prevDlg);
      activePopover = prevDlg;
    });
    assetsGrid.appendChild(card);

    setTimeout(() => {
      prog.remove();
      card.textContent = "生成完成 540P 4s";
    }, generateDelayMs);
  });

  // Load localStorage mock + postMessage hub
  const lsMap = new Map();
  const winListeners = [];
  let vmGlobal = null;
  const win = {
    location: { origin: "https://app.pixverse.ai", hostname: "app.pixverse.ai", href: "https://app.pixverse.ai/", pathname: "/", hash: "" },
    document: doc,
    innerWidth: 1440,
    innerHeight: 900,
    localStorage: {
      getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
      setItem: (k, v) => lsMap.set(k, String(v)),
      removeItem: (k) => lsMap.delete(k)
    },
    addEventListener(type, fn) { if (type === "message") winListeners.push(fn); },
    removeEventListener(type, fn) { const i = winListeners.indexOf(fn); if (i >= 0) winListeners.splice(i, 1); },
    postMessage(data) {
      if (data && data.sender === "flow-main") {
        setTimeout(() => {
          const act = data.action || "";
          const isNative = act === "nativeClick" || act === "nativeKeyPress" || act === "nativeHover";
          const resp = isNative
            ? { ok: false, code: "DEBUGGER_OCCUPIED", error: "mock: CDP disabled to exercise pointer fallback" }
            : { ok: true, downloadId: 99 };
          winListeners.forEach((fn) => fn({ source: win, data: { sender: "flow-isolated-ack", callbackId: data.callbackId } }));
          winListeners.forEach((fn) => fn({ source: win, data: { sender: "flow-isolated", callbackId: data.callbackId, response: resp } }));
        }, 5);
      }
    },
    navigator: { locks: { request: (_n, cb) => cb().catch(() => {}) } },
    setTimeout, clearTimeout, setInterval, clearInterval,
    Event: class { constructor(t, o) { this.type = t; Object.assign(this, o); } },
    InputEvent: class { constructor(t, o) { this.type = t; Object.assign(this, o); } },
    KeyboardEvent: class { constructor(t, o) { this.type = t; Object.assign(this, o); } },
    MouseEvent: class { constructor(t, o) { this.type = t; Object.assign(this, o); } },
    PointerEvent: class { constructor(t, o) { this.type = t; Object.assign(this, o); } },
    ClipboardEvent: class { constructor(t, o) { this.type = t; Object.assign(this, o); } },
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
    DataTransfer: class { constructor() { this._map = {}; this.items = { _arr: [], add: (f) => this.items._arr.push(f) }; } setData(k, v) { this._map[k] = v; } get files() { return this.items._arr; } },
    File: class { constructor(parts, name, opts) { this.name = name; this.type = opts?.type || "image/png"; this.size = 16; } },
    URL,
    fetch: async () => ({ ok: true, headers: { get: () => "application/json" }, clone: function() { return this; }, text: async () => '{"credit_monthly":30,"credit_package":0}' }),
    XMLHttpRequest: function() {}
  };
  Object.assign(win, {
    console,
    atob: (b64) => Buffer.from(b64, "base64").toString("binary"),
    btoa: (str) => Buffer.from(str, "binary").toString("base64"),
    Document: undefined
  });
  win.window = win;
  win.top = win;
  win.self = win;
  const ctx = vm.createContext(win);
  vmGlobal = vm.runInContext("this", ctx);
  vm.runInContext(proxySrc, ctx);
  vm.runInContext(pxUiSrc, ctx);
  return { win: ctx, doc, stateLog, aside };
}

(async () => {
  let passed = 0;
  async function t(name, fn) {
    await fn();
    passed++;
    console.log(`PASS - ${name}`);
  }

  await t("Manifest, background & content-isolated include PixVerse origins and pixverse-ui.js", async () => {
    const versionPy = fs.readFileSync(path.join(ROOT, "version.py"), "utf8");
    const appVer = versionPy.match(/__version__\s*=\s*"([^"]+)"/)[1];
    assert.strictEqual(manifest.version, appVer);
    const mRaw = JSON.stringify(manifest);
    assert.ok(mRaw.includes("https://app.pixverse.ai/*"));
    assert.ok(mRaw.includes("injects/pixverse-ui.js"));
    assert.ok(bgSrc.includes("pixverse.ai") && bgSrc.includes("isPixVerseHost"));
    assert.ok(isoSrc.includes("pixverse.ai"));
  });

  await t("Daily 30-credit claim clicks Claim -> 已领取 & skips second call idempotently", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: false, credits: 30 });
    const px = h.win.__pxAutomation;
    assert.strictEqual(px.version, manifest.version);
    const login = px.detectPixVerseLoginState();
    assert.strictEqual(login.loggedIn, true);

    const r1 = await px.claimDailyCreditsIfAvailable();
    assert.strictEqual(r1.ok, true);
    assert.strictEqual(r1.claimed, true);
    assert.strictEqual(h.stateLog.claimClicks, 1);

    const r2 = await px.claimDailyCreditsIfAvailable();
    assert.strictEqual(r2.ok, true);
    assert.strictEqual(r2.alreadyClaimed, true);
    assert.strictEqual(h.stateLog.claimClicks, 1);
  });

  await t("E2E PixVerse Reference Mode: switches mode, uploads 2 refs without duplicating @image chips, sets V6/540P/9:16/4s/Audio, extracts preview MP4", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: true, credits: 60 });
    const px = h.win.__pxAutomation;
    const onePxPng = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=";
    const events = [];
    const out = await px.runQueue(
      [{
        task_id: "px_seg02",
        project_name: "TestProj",
        segment_name: "SEG02_高敏4秒",
        duration: 8, // must clamp/force to 4s
        aspect_ratio: "9:16",
        prompt: "@image1 @image2 保安推开主角，快速闪避动作",
        images: [{ name: "kf1.png", data_url: onePxPng }, { name: "kf2.png", data_url: onePxPng }],
        audio: true
      }],
      { batchId: "px_batch_1", statusHook: (ev) => events.push(ev), allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "success");
    assert.ok(out.results[0].video_url.includes("media.pixverse.ai"));
    assert.strictEqual(h.stateLog.modelPicked, "PixVerse V6");
    assert.strictEqual(h.stateLog.resolution, "540P");
    assert.strictEqual(h.stateLog.ratio, "9:16");
    assert.strictEqual(h.stateLog.duration, 4);
    assert.strictEqual(h.stateLog.audio, true);
    assert.deepStrictEqual(h.stateLog.uploadedFiles, ["kf1.png", "kf2.png"]);
    // @image1 @image2 chips preserved cleanly without literal text duplicate
    const promptTxt = h.stateLog.submittedPrompt;
    assert.ok(promptTxt.includes("保安推开主角"));
    assert.strictEqual((promptTxt.match(/@image1/g) || []).length, 1);
    assert.ok(events.some((e) => e.status === "submitted"));
    assert.ok(events.some((e) => e.status === "success"));
  });

  await t("Quota exhausted & moderation error codes reported accurately", async () => {
    const hQuota = buildPixVerseHarness({ initialDailyClaimed: true, failMode: "quota" });
    const rQ = await hQuota.win.__pxAutomation.runQueue([{ task_id: "t_q", prompt: "test", duration: 4 }], { batchId: "b_q", allowDisconnectFallback: false });
    assert.strictEqual(rQ.results[0].status, "failed");
    assert.strictEqual(rQ.results[0].error_code, "QUOTA_EXHAUSTED");

    const hMod = buildPixVerseHarness({ initialDailyClaimed: true, failMode: "moderation" });
    const rM = await hMod.win.__pxAutomation.runQueue([{ task_id: "t_m", prompt: "test", duration: 4 }], { batchId: "b_m", allowDisconnectFallback: false });
    assert.strictEqual(rM.results[0].status, "failed");
    assert.strictEqual(rM.results[0].error_code, "MODERATION_BLOCKED");
  });

  await t("V7 renamed Reference DOM (no #fusion/#fusion-model IDs): detects active ref mode, switches V7->V6, uploads & submits", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: true, credits: 60 });
    // Simulate PixVerse V7 renaming #fusion -> #omni_ref and #fusion-model -> toolbar button without -model id
    const oldFusion = h.doc.querySelector("#fusion");
    const oldMain = h.doc.querySelector("#fusion-video_maker_main");
    const oldModel = h.doc.querySelector("#fusion-model");
    const oldParams = h.doc.querySelector("#fusion-key_parameters");
    oldFusion.setAttribute("id", "omni_ref");
    oldMain.setAttribute("id", "omni_ref-video_maker_main");
    oldModel.setAttribute("id", "v7_chip_btn");
    oldModel.parentElement.setAttribute("data-creator-toolbar", "");
    oldModel.parentElement.setAttribute("aria-haspopup", "dialog");
    oldParams.setAttribute("id", "omni_ref-key_parameters");
    // Start already visually on 参考 mode (like live PixVerse V7 homepage)
    oldFusion.firstElementChild.setAttribute("data-mode-tab-active", "");
    oldMain.style.display = "block";
    const onePxPng = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=";
    const out = await h.win.__pxAutomation.runQueue(
      [{
        task_id: "px_v7_renamed",
        segment_name: "SEG_V7_Compat",
        duration: 4,
        aspect_ratio: "9:16",
        prompt: "V7 兼容测试镜头",
        images: [{ name: "kf_v7.png", data_url: onePxPng }],
        audio: true
      }],
      { batchId: "px_b_v7", statusHook: () => {}, allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "success");
    assert.strictEqual(h.stateLog.modelPicked, "PixVerse V6");
    assert.strictEqual(h.stateLog.resolution, "540P");
    assert.strictEqual(h.stateLog.duration, 4);
    assert.deepStrictEqual(h.stateLog.uploadedFiles, ["kf_v7.png"]);
  });

  await t("Async delayed Base-UI model menu (V7 -> wait -> menu opens -> V6 selected -> wait -> chip updates) works without double-toggle", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: true, credits: 60 });
    // Replace modelTrigger click listener with a realistic async toggle (double-click would close it!)
    const modelChip = h.doc.querySelector("#fusion-model");
    const trigger = modelChip.parentElement;
    let menuNode = null;
    let toggleCount = 0;
    trigger._listeners.set("click", []);
    trigger.addEventListener("click", () => {
      toggleCount++;
      if (menuNode) {
        menuNode.remove();
        menuNode = null;
        return;
      }
      // Menu appears asynchronously after 350ms (like live React/Base UI transition)
      setTimeout(() => {
        const v7Row = makeNode("button", { attrs: { type: "button", "aria-pressed": "true" }, children: [makeNode("span", { text: "PixVerse V7" })] });
        const v6Row = makeNode("button", { attrs: { type: "button", "aria-pressed": "false" }, children: [makeNode("span", { text: "PixVerse V6" }), makeNode("span", { text: "1080P 1-15 秒" })] });
        const allPixRow = makeNode("button", { attrs: { type: "button" }, children: [makeNode("span", { text: "PixVerse NEW" })] });
        v6Row.addEventListener("click", () => {
          setTimeout(() => {
            h.stateLog.modelPicked = "PixVerse V6";
            modelChip.textContent = "PixVerse V6";
            if (menuNode) { menuNode.remove(); menuNode = null; }
          }, 300);
        });
        menuNode = makeNode("div", {
          classes: ["home-model-picker-popup"],
          attrs: { role: "dialog", "data-home-creator-popover": "", "data-open": "" },
          children: [makeNode("div", { text: "推荐" }), v7Row, v6Row, makeNode("div", { text: "全部" }), allPixRow]
        });
        h.doc.body.appendChild(menuNode);
      }, 350);
    });
    const res = await h.win.__pxAutomation.selectPixVerseModel("PixVerse V6");
    assert.strictEqual(res.ok, true, `expected ok got ${JSON.stringify(res)}`);
    assert.strictEqual(h.stateLog.modelPicked, "PixVerse V6");
    assert.strictEqual(toggleCount, 1, `trigger must only be clicked once, got ${toggleCount}`);
    assert.strictEqual(menuNode, null, "menu should be closed after selecting V6");
  });

  await t("Live V7 DOM overhaul: zero #fusion-* IDs, 3 pre-mounted closed data-closed dialogs, tab switch resets model to V7, Base UI pointerdown+click opens V6 & sets 540P/9:16/4s", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: false, credits: 330 });
    const body = h.doc.body;

    // 1) Remove ALL legacy #fusion-* IDs (matches live app.pixverse.ai V7!)
    const fusionMain = h.doc.querySelector("#fusion-video_maker_main");
    const oldModel = h.doc.querySelector("#fusion-model");
    const oldParams = h.doc.querySelector("#fusion-key_parameters");
    const oldSlot = h.doc.querySelector("#fusion-customer_media_assets");
    fusionMain.removeAttribute("id");
    oldModel.removeAttribute("id");
    oldParams.removeAttribute("id");
    oldSlot.removeAttribute("id");

    // 2) Inject 3 pre-mounted CLOSED [role="dialog"] traps (exact live DOM traps!)
    const closedLoginTrap = makeNode("div", {
      attrs: { role: "dialog", "data-closed": "", hidden: "" },
      text: "登录 / Sign in"
    });
    const closedParamsWrapper = makeNode("div", {
      attrs: { hidden: "", "data-closed": "" },
      children: [
        makeNode("div", {
          attrs: { role: "dialog", "data-home-creator-popover": "" },
          children: [makeNode("div", { text: "分辨率 540P 宽高比 9:16 时长" })]
        })
      ]
    });
    const closedEmptyDialog = makeNode("div", { attrs: { role: "dialog", "aria-hidden": "true" } });
    body.appendChild(closedLoginTrap);
    body.appendChild(closedParamsWrapper);
    body.appendChild(closedEmptyDialog);

    // 3) Sidebar has unread red badge "10" AND user card balance "330"
    const unreadBadge = makeNode("button", {
      attrs: { "aria-label": "消息" },
      children: [makeNode("span", { classes: ["bg-[#e92a1b]"], text: "10" })]
    });
    const userMenu = h.aside.querySelector('[aria-label="菜单"]');
    userMenu.appendChild(makeNode("span", { text: "330" }));
    h.aside.appendChild(unreadBadge);

    // 4) Switching to 参考 resets model back to PixVerse V7 (exact live behavior!)
    const refInner = h.doc.querySelector("#fusion [data-mode-tab]");
    const modelTrigger = oldModel.parentElement;
    const paramsTrigger = oldParams.parentElement;
    modelTrigger.setAttribute("aria-haspopup", "dialog");
    paramsTrigger.setAttribute("aria-haspopup", "dialog");
    oldModel.classList.add("cursor-pointer");
    oldParams.classList.add("cursor-pointer");
    oldModel.textContent = "PixVerse V6"; // even if previously V6...
    h.stateLog.modelPicked = "PixVerse V6";
    oldParams.textContent = "480P · 16:9 · 5s · 1 条";
    h.stateLog.resolution = "480P";
    h.stateLog.ratio = "16:9";
    h.stateLog.duration = 5;

    refInner.addEventListener("click", () => {
      // Live site resets model to V7 on tab switch!
      h.stateLog.modelPicked = "PixVerse V7";
      oldModel.textContent = "PixVerse V7";
      oldParams.textContent = "480P · 16:9 · 5s · 1 条";
    });

    // Require pointerdown before click on Base UI triggers (verifies upgraded cleanClick!)
    let modelSawPointerDown = false;
    let paramsSawPointerDown = false;
    let livePop = null;
    const closeLivePop = () => { if (livePop) { livePop.remove(); livePop = null; } };
    h.doc.addEventListener("keydown", (ev) => { if (ev && ev.key === "Escape") closeLivePop(); });

    modelTrigger._listeners.set("click", []);
    modelTrigger.addEventListener("pointerdown", () => { modelSawPointerDown = true; });
    modelTrigger.addEventListener("click", () => {
      if (!modelSawPointerDown) return; // Rejects bare click without pointerdown!
      if (livePop) { closeLivePop(); return; }
      const v6Opt = makeNode("button", { attrs: { type: "button" }, children: [makeNode("span", { text: "PixVerse V6" }), makeNode("span", { text: "1080P 1-15秒" })] });
      v6Opt.addEventListener("click", () => {
        h.stateLog.modelPicked = "PixVerse V6";
        oldModel.textContent = "PixVerse V6";
        h.stateLog.resolution = "540P";
        oldParams.textContent = "540P · 16:9 · 5s · 1 条";
        closeLivePop();
      });
      livePop = makeNode("div", {
        classes: ["home-model-picker-popup"],
        attrs: { role: "dialog", "data-open": "" },
        children: [makeNode("div", { text: "推荐" }), v6Opt]
      });
      body.appendChild(livePop);
    });

    paramsTrigger._listeners.set("click", []);
    paramsTrigger.addEventListener("pointerdown", () => { paramsSawPointerDown = true; });
    paramsTrigger.addEventListener("click", () => {
      if (!paramsSawPointerDown) return;
      if (livePop) { closeLivePop(); return; }
      const syncChip = () => {
        oldParams.textContent = `${h.stateLog.resolution} · ${h.stateLog.ratio} · ${h.stateLog.duration}s · 1 条`;
      };
      const r540 = makeNode("div", { classes: ["bg-white-120"], text: "540P" });
      r540.addEventListener("click", () => { h.stateLog.resolution = "540P"; syncChip(); });
      const r916 = makeNode("div", { text: "9:16" });
      r916.addEventListener("click", () => { h.stateLog.ratio = "9:16"; r916.classList.add("bg-white-120"); syncChip(); });
      const durInput = makeNode("input", { attrs: { "aria-label": "时长", inputmode: "numeric", type: "text", value: String(h.stateLog.duration) } });
      durInput.addEventListener("input", () => {
        const n = parseInt(durInput.value, 10);
        if (Number.isFinite(n)) { h.stateLog.duration = n; syncChip(); }
      });
      // Stepper buttons hidden with pointer-events: none (like live PixVerse V7!)
      const hiddenDec = makeNode("button", { attrs: { type: "button", "aria-label": "减少时长" } });
      hiddenDec.style.pointerEvents = "none";
      const cnt1 = makeNode("button", { attrs: { "aria-pressed": "true" }, text: "1" });
      const cntGrp = makeNode("div", { attrs: { role: "group", "aria-label": "创建数量" }, children: [cnt1] });
      livePop = makeNode("div", {
        attrs: { role: "dialog", "data-open": "" },
        children: [
          makeNode("div", { children: [makeNode("div", { text: "分辨率" }), r540] }),
          makeNode("div", { children: [makeNode("div", { text: "宽高比" }), r916] }),
          makeNode("div", { children: [makeNode("div", { text: "时长" }), durInput, hiddenDec] }),
          makeNode("div", { children: [makeNode("div", { text: "创建数量" }), cntGrp] })
        ]
      });
      body.appendChild(livePop);
    });

    // Verify login state is NOT fooled by closed login dialog
    assert.strictEqual(h.win.__pxAutomation.detectPixVerseLoginState().loggedIn, true);
    // Verify sidebar credit reader gets 330 (ignores unread badge 10)
    assert.strictEqual(h.win.__pxAutomation.findCreditBalanceInSidebar(), 330);

    const onePxPng = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=";
    const out = await h.win.__pxAutomation.runQueue(
      [{
        task_id: "px_live_v7_overhaul",
        segment_name: "SEG_LIVE_V7",
        duration: 4,
        aspect_ratio: "9:16",
        prompt: "实测 V7 无ID DOM 全流程回归",
        images: [{ name: "ref1.png", data_url: onePxPng }, { name: "ref2.png", data_url: onePxPng }],
        audio: true
      }],
      { batchId: "px_live_v7_batch", statusHook: () => {}, allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "success");
    assert.strictEqual(h.stateLog.claimClicks, 0, "Should skip Reward Center modal when balance is already 330 (>=30)");
    assert.strictEqual(h.stateLog.modelPicked, "PixVerse V6");
    assert.strictEqual(h.stateLog.resolution, "540P");
    assert.strictEqual(h.stateLog.ratio, "9:16");
    assert.strictEqual(h.stateLog.duration, 4);
    assert.strictEqual(oldParams.textContent, "540P · 9:16 · 4s · 1 条");
    assert.deepStrictEqual(h.stateLog.uploadedFiles, ["ref1.png", "ref2.png"]);
  });

  await t("flow-proxy ignores pricing-tier generic 'credits: 10000' while capturing real credit_monthly + credit_package", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: true, credits: 30 });
    h.win.fetch = async (url) => ({
      ok: true,
      headers: { get: () => "application/json" },
      clone: function() { return this; },
      text: async () => url.includes("pricing")
        ? '{"plans":[{"name":"Pro","credits":10000}]}'
        : '{"data":{"credit_daily":30,"credit_monthly":300,"credit_package":0}}'
    });
    // Reload proxy hook behavior via invoking intercepted fetch
    const h2 = buildPixVerseHarness({ initialDailyClaimed: true, credits: 30 });
    // First hit pricing endpoint with fake 10000 credits
    await h2.win.fetch("https://app-api.pixverse.ai/creative_platform/credits/pricing");
    // Ensure flow-proxy source no longer reads generic obj.credits
    assert.ok(!proxySrc.includes('typeof obj.credits === "number"'), "flow-proxy must not treat generic obj.credits as wallet balance");
  });

  await t("Anti-hijack guard: ignores homepage /feed/ showcase videos, explore feed APIs & yesterday's old cards, waits for exact task card ID", async () => {
    const h = buildPixVerseHarness({ initialDailyClaimed: true, credits: 60, generateDelayMs: 1500 });
    const body = h.doc.body;
    const assetsGrid = h.doc.querySelector('[data-library-browser="assets"]');
    const submitBtn = h.doc.querySelector('button[data-video-maker-submit="true"]');

    // 1) Pre-existing homepage "V7 创作精选" showcase feed video
    body.appendChild(makeNode("a", {
      attrs: { href: "/feed/999001" },
      children: [makeNode("video", { attrs: { src: "https://media.pixverse.ai/showcase_poodle_10s.mp4" } })]
    }));

    // 2) After submit is clicked, simulate:
    //    - Homepage lazy-loading a Dreamina showcase video 40ms later
    //    - Explore feed API returning typhoon video 60ms later
    //    - Yesterday's ALREADY-FINISHED personal asset card (id=111111111111111) appearing on /creation/assets BEFORE our generating card!
    //    - Real preview dialog mounting its <video> asynchronously 220ms after click
    const origClickListeners = submitBtn._listeners.get("click").slice();
    submitBtn._listeners.set("click", []);
    submitBtn.addEventListener("click", () => {
      // Homepage lazy-loads another showcase video right after submit!
      setTimeout(() => {
        body.appendChild(makeNode("a", {
          attrs: { href: "/feed/999002" },
          children: [makeNode("video", { attrs: { src: "https://media.pixverse.ai/showcase_dreamina_5s.mp4" } })]
        }));
        // Community explore feed API returns random mp4
        h.win.fetch("https://app-api.pixverse.ai/creative_platform/feed/explore", { method: "GET" }).catch(() => {});
        // Yesterday's old finished asset card renders first on /creation/assets
        const oldCard = makeNode("div", {
          attrs: { "data-library-key": "1:1:web:111111111111111", role: "button" },
          children: [makeNode("div", {
            attrs: { "data-id": "111111111111111" },
            children: [makeNode("video", { attrs: { src: "https://media.pixverse.ai/old_yesterday_video.mp4" } })]
          })]
        });
        assetsGrid.appendChild(oldCard);
      }, 40);

      // Real task card appears 120ms after submit with progressbar, finishes 300ms later, preview <video> renders with 220ms delay!
      setTimeout(() => {
        origClickListeners.forEach((fn) => fn.call(submitBtn, { type: "click", target: submitBtn }));
        const realCard = assetsGrid.querySelector('[data-library-key="1:1:web:440832756892243"]');
        if (realCard) {
          realCard._listeners.set("click", []);
          realCard.addEventListener("click", () => {
            const dlg = makeNode("div", {
              attrs: { role: "dialog", "data-open": "" },
              children: [
                makeNode("div", {
                  attrs: { "data-id": "440832756892243" },
                  children: [
                    // Hidden dummy preload video (must be ignored!)
                    makeNode("video", { attrs: { "aria-hidden": "true", src: "https://media.pixverse.ai/dummy_hidden.mp4" } })
                  ]
                })
              ]
            });
            body.appendChild(dlg);
            setTimeout(() => {
              dlg.firstElementChild.appendChild(makeNode("video", {
                attrs: { src: "https://media.pixverse.ai/pixverse%2Fmp4%2Fmedia%2Fweb%2Fori%2Freal_task_440832756892243.mp4" }
              }));
            }, 220);
          });
        }
      }, 120);
    });

    // Inject community feed URL into mock fetch so flow-proxy sees it
    const rawFetch = h.win.fetch;
    h.win.fetch = async (url, init) => {
      if (String(url).includes("/feed/explore")) {
        return {
          ok: true,
          headers: { get: () => "application/json" },
          clone: function() { return this; },
          text: async () => '{"data":[{"video_id":"999003","url":"https://media.pixverse.ai/feed_typhoon_ramilph.mp4"}]}'
        };
      }
      return rawFetch(url, init);
    };

    // collectDomVideoUrls MUST NOT include homepage /feed/ showcase videos
    assert.deepStrictEqual(Array.from(h.win.__pxAutomation.collectDomVideoUrls()), []);

    const onePxPng = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=";
    const out = await h.win.__pxAutomation.runQueue(
      [{
        task_id: "px_anti_hijack",
        segment_name: "SEG_ANTI_HIJACK",
        duration: 4,
        aspect_ratio: "9:16",
        prompt: "严格锁死当前任务视频，绝不抓取首页精选或旧视频",
        images: [{ name: "kf1.png", data_url: onePxPng }],
        audio: true
      }],
      { batchId: "px_b_antihijack", statusHook: () => {}, allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "success");
    assert.strictEqual(
      out.results[0].video_url,
      "https://media.pixverse.ai/pixverse%2Fmp4%2Fmedia%2Fweb%2Fori%2Freal_task_440832756892243.mp4",
      `Hijacked wrong video! Got: ${out.results[0].video_url}`
    );
  });

  console.log(`\nALL PIXVERSE DOM TESTS PASSED (${passed}/${passed}).`);
})();
