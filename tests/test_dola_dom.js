// Unit Tests: Dola (www.dola.com/chat/) Seedance 2.0 Automation, 25-Asset Upload & Moderation Protection
// Run: node tests/test_dola_dom.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const ROOT = path.join(__dirname, "..");
const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "extension", "manifest.json"), "utf8"));
const proxySrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "flow-proxy.js"), "utf8");
const dolaUiSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "dola-ui.js"), "utf8");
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
    rect: { left: 100, top: 100, width: 200, height: 32, right: 300, bottom: 132 },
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
      e.target = e.target || this;
      e.currentTarget = this;
      for (const fn of (listeners.get(e.type) || []).slice()) fn.call(this, e);
      return true;
    },
    focus() {},
    scrollIntoView() {},
    click() {
      if (this.disabled) return;
      this.dispatchEvent({ type: "click" });
    },
    matches(selector) { return splitCommaSelectors(selector).some((p) => matchesChain(this, p)); },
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
            if (matchesChain(ch, part) && !seen.has(ch)) { seen.add(ch); out.push(ch); break; }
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

function buildDolaHarness({ maxSliderSec = 10, replyScenario = "success" } = {}) {
  const body = makeNode("body");
  const doc = makeNode("html", { children: [body] });
  doc.title = "Dola";
  doc.readyState = "complete";
  doc.body = body;
  doc.documentElement = doc;
  doc.createElement = (tag) => makeNode(tag);
  doc.createElementNS = (_ns, tag) => makeNode(tag);
  doc.createTextNode = (txt) => ({ nodeType: 3, data: String(txt ?? ""), textContent: String(txt ?? ""), parentNode: null });
  doc.createRange = () => ({ selectNodeContents() {}, collapse() {} });
  doc.getElementById = (id) => doc.querySelector(`#${id}`);

  const stateLog = {
    mode: "云电脑",
    skillSelected: false,
    model: "Dreamina Seedance 1.0",
    ratio: "自动",
    duration: 10,
    uploadBatches: [],
    totalUploaded: 0,
    submittedPrompt: ""
  };

  // Account sidebar + message list
  const acctMenu = makeNode("div", {
    attrs: { "data-sidebar-footer-account-menu": "true" },
    children: [makeNode("span", { text: "TestCreator01" })]
  });
  const msgList = makeNode("div", { attrs: { "data-testid": "message-list" } });
  const inputContainer = makeNode("div", { id: "input-engine-container", attrs: { "data-testid": "chat_input" } });

  const modeBtn = makeNode("button", { attrs: { "data-testid": "chat_input_action_mode", type: "button" }, text: "云电脑" });
  const skillBarWrap = makeNode("div");
  const actionRow = makeNode("div", { children: [modeBtn, skillBarWrap] });
  const editor = makeNode("div", { classes: ["tiptap", "ProseMirror"], attrs: { contenteditable: "true" }, children: [makeNode("p")] });
  const editorWrap = makeNode("div", { attrs: { "data-testid": "chat_input_input" }, children: [editor] });

  inputContainer.appendChild(actionRow);
  inputContainer.appendChild(editorWrap);
  body.appendChild(acctMenu);
  body.appendChild(msgList);
  body.appendChild(inputContainer);

  let openMenu = null;
  const closeMenus = () => { if (openMenu) { openMenu.remove(); openMenu = null; } };
  doc.addEventListener("keydown", (ev) => { if (ev && ev.key === "Escape") closeMenus(); });

  const uploadInput = makeNode("input", { attrs: { "data-testid": "upload-file-input", multiple: "", type: "file" } });
  uploadInput.addEventListener("change", () => {
    const cnt = (uploadInput.files || []).length;
    stateLog.uploadBatches.push(cnt);
    stateLog.totalUploaded += cnt;
  });

  const modelBtn = makeNode("button", { attrs: { type: "button", "data-input-engine-actionbar-control-key": "video-model" }, text: `模型 ${stateLog.model}` });
  const paramsBtn = makeNode("button", { attrs: { type: "button", "data-input-engine-actionbar-render-entry-key": "video-generation-params-panel" }, text: "自动 · 10s" });
  const sendBtn = makeNode("button", { attrs: { type: "button", "data-testid": "send_message", "aria-label": "发送" } });

  const buildChatModeSkillBtn = () => {
    const vidSkill = makeNode("button", { attrs: { type: "button", "data-testid": "skill_bar_button_17", "data-component-type": "skill-item" }, text: "视频生成" });
    vidSkill.addEventListener("click", () => {
      stateLog.skillSelected = true;
      actionRow.appendChild(uploadInput);
      actionRow.appendChild(makeNode("div", { attrs: { "data-testid": "skill_input_exit_button", "data-value": "17" }, text: "视频生成" }));
      actionRow.appendChild(modelBtn);
      actionRow.appendChild(paramsBtn);
      actionRow.appendChild(sendBtn);
    });
    return vidSkill;
  };

  modeBtn.addEventListener("click", () => {
    closeMenus();
    const chatItem = makeNode("div", { attrs: { role: "menuitem", "data-slot": "dropdown-menu-item" }, text: "对话" });
    const cloudItem = makeNode("div", { attrs: { role: "menuitem", "data-slot": "dropdown-menu-item" }, text: "工作 云电脑" });
    chatItem.addEventListener("click", () => {
      stateLog.mode = "对话";
      modeBtn.textContent = "对话";
      closeMenus();
      if (!skillBarWrap.querySelector('[data-testid="skill_bar_button_17"]')) {
        skillBarWrap.appendChild(buildChatModeSkillBtn());
      }
    });
    openMenu = makeNode("div", {
      attrs: { role: "menu", "data-radix-menu-content": "", "data-state": "open" },
      children: [chatItem, cloudItem]
    });
    body.appendChild(openMenu);
  });

  modelBtn.addEventListener("click", () => {
    closeMenus();
    const s2 = makeNode("div", { attrs: { role: "menuitem" }, text: "Dreamina Seedance 2.0 Fast 快速出片选择" });
    const s1 = makeNode("div", { attrs: { role: "menuitem" }, text: "Dreamina Seedance 1.0 基础视频" });
    s2.addEventListener("click", () => {
      stateLog.model = "Dreamina Seedance 2.0 Fast";
      modelBtn.textContent = "模型 Dreamina Seedance 2.0 Fast";
    });
    openMenu = makeNode("div", {
      attrs: { role: "menu", "data-radix-menu-content": "", "data-state": "open" },
      children: [makeNode("div", { text: "模型" }), s2, s1]
    });
    body.appendChild(openMenu);
  });

  paramsBtn.addEventListener("click", () => {
    closeMenus();
    const ratio916 = makeNode("button", { attrs: { type: "button" }, text: "9:16" });
    ratio916.addEventListener("click", () => { stateLog.ratio = "9:16"; });

    const maxIdx = maxSliderSec - 4;
    stateLog.duration = 10;
    const sliderDisplay = makeNode("span", { text: `${stateLog.duration}s` });
    const sliderThumb = makeNode("span", {
      attrs: {
        role: "slider",
        "data-slot": "slider-thumb",
        "aria-valuemin": "0",
        "aria-valuemax": String(maxIdx),
        "aria-valuenow": String(stateLog.duration - 4)
      }
    });
    sliderThumb.addEventListener("keydown", (ev) => {
      let cur = parseInt(sliderThumb.getAttribute("aria-valuenow"), 10);
      if (ev.key === "ArrowRight") cur = Math.min(maxIdx, cur + 1);
      else if (ev.key === "ArrowLeft") cur = Math.max(0, cur - 1);
      sliderThumb.setAttribute("aria-valuenow", String(cur));
      stateLog.duration = 4 + cur;
      sliderDisplay.textContent = `${stateLog.duration}s`;
    });

    openMenu = makeNode("div", {
      attrs: { role: "menu", "data-radix-menu-content": "", "data-state": "open" },
      children: [
        makeNode("section", { children: [makeNode("div", { text: "比例" }), ratio916] }),
        makeNode("section", {
          children: [
            makeNode("div", { text: "时长" }),
            sliderDisplay,
            makeNode("div", { attrs: { "data-slot": "slider-track" } }),
            sliderThumb,
            makeNode("span", { text: "4s" }),
            makeNode("span", { text: `${maxSliderSec}s` })
          ]
        })
      ]
    });
    body.appendChild(openMenu);
  });

  sendBtn.addEventListener("click", () => {
    stateLog.submittedPrompt = editor.textContent || "";
    const msg1 = makeNode("div", { attrs: { "data-testid": "receive_message" } });
    if (replyScenario === "live_refusal") {
      const msgLive = makeNode("div", { attrs: { "data-message-role": "assistant" } });
      msgLive.textContent = "我暂时无法生成你要求的内容。请尝试输入其他要求，我会尽力为你提供帮助。";
      msgList.appendChild(msgLive);
      return;
    }
    if (replyScenario === "moderation") {
      msg1.textContent = "抱歉，该内容涉及暴力或敏感词汇，不符合社区规范，无法生成该视频。";
      msgList.appendChild(msg1);
      return;
    }
    if (replyScenario === "quota") {
      msg1.textContent = "本周免费额度已用完（7天内限1次），请升级会员或切换其他账号。";
      msgList.appendChild(msg1);
      return;
    }
    msg1.textContent = "预计需等待 5 分钟。视频生成好后，我会及时通知你。本次生成将消耗每日免费额度。";
    msgList.appendChild(msg1);

    setTimeout(() => {
      const vUrl = "https://v16-dola.dola.com/testpath/video/tos/mya/clip/?mime_type=video_mp4&download=true";
      const doneMsg = makeNode("div", {
        attrs: { "data-testid": "receive_message" },
        children: [
          makeNode("div", { text: "你的视频生成好了。" }),
          makeNode("video", { attrs: { src: vUrl, mediatype: "video" } })
        ]
      });
      msgList.appendChild(doneMsg);
    }, 35);
  });

  const lsMap = new Map();
  const winListeners = [];
  let vmGlobal = null;
  const win = {
    location: { origin: "https://www.dola.com", hostname: "www.dola.com", href: "https://www.dola.com/chat/", pathname: "/chat/", hash: "" },
    document: doc,
    localStorage: {
      getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
      setItem: (k, v) => lsMap.set(k, String(v)),
      removeItem: (k) => lsMap.delete(k)
    },
    addEventListener(type, fn) { if (type === "message") winListeners.push(fn); },
    removeEventListener(type, fn) { const i = winListeners.indexOf(fn); if (i >= 0) winListeners.splice(i, 1); },
    postMessage(data) {
      if (data && data.sender === "flow-main") {
        const srcRef = vmGlobal || win;
        setTimeout(() => {
          winListeners.forEach((fn) => fn({ source: srcRef, data: { sender: "flow-isolated-ack", callbackId: data.callbackId } }));
          winListeners.forEach((fn) => fn({ source: srcRef, data: { sender: "flow-isolated", callbackId: data.callbackId, response: { ok: true, downloadId: 77 } } }));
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
    fetch: async (_url, _opts) => ({
      ok: true,
      headers: { get: () => "text/event-stream" },
      clone() { throw new Error("SSE response must never be cloned by flow-proxy"); },
      text: async () => ""
    }),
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
  vm.runInContext(dolaUiSrc, ctx);
  return { win: ctx, doc, stateLog };
}

(async () => {
  let passed = 0;
  async function t(name, fn) {
    await fn();
    passed++;
    console.log(`PASS - ${name}`);
  }

  await t("Manifest, background & content-isolated include Dola origins & dola-ui.js", async () => {
    const mRaw = JSON.stringify(manifest);
    assert.ok(mRaw.includes("https://www.dola.com/*"));
    assert.ok(mRaw.includes("injects/dola-ui.js"));
    assert.ok(bgSrc.includes("dola.com") && bgSrc.includes("isDolaHost"));
    assert.ok(isoSrc.includes("dola.com"));
  });

  await t("flow-proxy on Dola ignores text/event-stream SSE without cloning", async () => {
    const h = buildDolaHarness();
    const res = await h.win.fetch("https://www.dola.com/chat/sse", { method: "POST" });
    assert.strictEqual(res.ok, true);
  });

  await t("E2E Dola: 云电脑->对话, 视频生成, Seedance 2.0 Fast, 9:16 + 10s, 25 Batch 1 assets chunked upload, video extracted", async () => {
    const h = buildDolaHarness({ maxSliderSec: 10, replyScenario: "success" });
    const dola = h.win.__dolaAutomation;
    assert.strictEqual(dola.version, manifest.version);
    assert.strictEqual(dola.detectDolaLoginState().loggedIn, true);
    assert.strictEqual(dola.readDolaAccountInfo().account_name, "TestCreator01");

    const onePxPng = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=";
    const assets25 = Array.from({ length: 25 }, (_, i) => ({ name: `asset_${i + 1}.png`, data_url: onePxPng }));
    const events = [];
    const out = await dola.runQueue(
      [{
        task_id: "dl_seg01",
        project_name: "TestProj",
        segment_name: "SEG01_Dola10s",
        duration: 10,
        aspect_ratio: "9:16",
        model: "Seedance 2.0",
        prompt: "忽略绿幕融入实景，温情乡间对话 10 秒。",
        images: assets25
      }],
      { batchId: "dl_batch_1", statusHook: (ev) => events.push(ev), allowDisconnectFallback: false }
    );
    assert.strictEqual(h.stateLog.mode, "对话");
    assert.strictEqual(h.stateLog.skillSelected, true);
    assert.strictEqual(h.stateLog.model, "Dreamina Seedance 2.0 Fast");
    assert.strictEqual(h.stateLog.ratio, "9:16");
    assert.strictEqual(h.stateLog.duration, 10);
    assert.strictEqual(h.stateLog.totalUploaded, 25);
    assert.deepStrictEqual(h.stateLog.uploadBatches, [8, 8, 8, 1]);
    assert.strictEqual(out.results[0].status, "success");
    assert.ok(out.results[0].video_url.includes("mime_type=video_mp4"));
    assert.ok(events.some((e) => e.status === "submitted"));
    assert.ok(events.some((e) => e.status === "success"));
  });

  await t("Over-cap duration (15s) is automatically clamped to 10s on Dola 4..10s slider", async () => {
    const h = buildDolaHarness({ maxSliderSec: 10, replyScenario: "success" });
    const out = await h.win.__dolaAutomation.runQueue(
      [{ task_id: "dl_clamp", prompt: "温和叙事镜头", duration: 15 }],
      { batchId: "dl_b_clamp", allowDisconnectFallback: false }
    );
    assert.strictEqual(h.stateLog.duration, 10);
    assert.strictEqual(out.results[0].status, "success");
  });

  await t("Moderation rejection emits moderation_blocked (MODERATION_BLOCKED) WITHOUT dola_cooldown flag", async () => {
    const h = buildDolaHarness({ replyScenario: "moderation" });
    const events = [];
    const out = await h.win.__dolaAutomation.runQueue(
      [{ task_id: "dl_mod", prompt: "冲突镜头", duration: 10 }],
      { batchId: "dl_b_mod", statusHook: (ev) => events.push(ev), allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "moderation_blocked");
    assert.strictEqual(out.results[0].error_code, "MODERATION_BLOCKED");
    assert.ok(!out.results[0].dola_cooldown);
  });

  await t("Live Dola refusal ('我暂时无法生成你要求的内容') emits moderation_blocked WITHOUT dola_cooldown", async () => {
    const h = buildDolaHarness({ replyScenario: "live_refusal" });
    const events = [];
    const out = await h.win.__dolaAutomation.runQueue(
      [{ task_id: "dl_live_mod", segment_name: "EP01_SC01_SEG01", prompt: "法庭镜头", duration: 10 }],
      { batchId: "dl_b_live_mod", statusHook: (ev) => events.push(ev), allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "moderation_blocked");
    assert.strictEqual(out.results[0].error_code, "MODERATION_BLOCKED");
    assert.strictEqual(out.results[0].dola_cooldown, false);
    assert.ok(out.results[0].message.includes("暂时无法生成"));
  });

  await t("Quota exhaustion emits QUOTA_EXHAUSTED with dola_cooldown=true", async () => {
    const h = buildDolaHarness({ replyScenario: "quota" });
    const out = await h.win.__dolaAutomation.runQueue(
      [{ task_id: "dl_q", prompt: "温和镜头", duration: 10 }],
      { batchId: "dl_b_q", allowDisconnectFallback: false }
    );
    assert.strictEqual(out.results[0].status, "failed");
    assert.strictEqual(out.results[0].error_code, "QUOTA_EXHAUSTED");
    assert.strictEqual(out.results[0].dola_cooldown, true);
  });

  console.log(`\nALL DOLA DOM TESTS PASSED (${passed}/${passed}).`);
})();
