"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");
const versionPy = fs.readFileSync(path.join(ROOT, "version.py"), "utf8");
const appVerMatch = versionPy.match(/__version__\s*=\s*"([^"]+)"/);
assert.ok(appVerMatch, "version.py must define __version__");
const APP_VERSION = appVerMatch[1];
const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "extension", "manifest.json"), "utf8"));
const musicSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "gemini-music-ui.js"), "utf8");
const videoSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "gemini-video-ui.js"), "utf8");

// --- Lightweight DOM Mock (supports attribute, tag, class, descendant & :not() selectors) ---
class MockElement {
  constructor(tag, attrs = {}, children = [], text = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.attrs = {};
    for (const [k, v] of Object.entries(attrs || {})) {
      this.attrs[k.toLowerCase()] = String(v);
    }
    this.children = [];
    this.parentElement = null;
    this.parentNode = null;
    this.isConnected = true;
    this.hidden = false;
    this.disabled = Boolean(attrs && attrs.disabled);
    this.style = { display: "", visibility: "", opacity: "1" };
    this._ownText = text || "";
    this._onclick = null;
    this.shadowRoot = null;
    for (const c of children || []) this.appendChild(c);
  }
  get id() {
    return this.attrs.id || "";
  }
  set id(v) {
    this.attrs.id = String(v);
  }
  get className() {
    return this.attrs.class || "";
  }
  get textContent() {
    if (this.children.length) {
      return this._ownText + this.children.map((c) => c.textContent).join(" ");
    }
    return this._ownText;
  }
  set textContent(v) {
    this._ownText = String(v || "");
    this.children = [];
  }
  appendChild(child) {
    child.parentElement = this;
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  removeChild(child) {
    const i = this.children.indexOf(child);
    if (i >= 0) this.children.splice(i, 1);
    child.parentElement = null;
    child.parentNode = null;
  }
  getAttribute(name) {
    const k = String(name || "").toLowerCase();
    return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
  }
  setAttribute(name, val) {
    this.attrs[String(name || "").toLowerCase()] = String(val);
  }
  hasAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, String(name || "").toLowerCase());
  }
  getBoundingClientRect() {
    if (this.style.display === "none" || this.hidden) {
      return { left: 0, top: 0, width: 0, height: 0 };
    }
    return { left: 100, top: 100, width: 40, height: 32 };
  }
  scrollIntoView() {}
  focus() {}
  dispatchEvent() {
    return true;
  }
  click() {
    if (typeof this._onclick === "function") this._onclick(this);
  }
  matches(selector) {
    return matchSelectorList(this, selector);
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (matchSelectorList(cur, selector)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const visit = (node) => {
      for (const c of node.children || []) {
        if (matchSelectorList(c, selector)) out.push(c);
        visit(c);
      }
    };
    visit(this);
    return out;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

function splitTopLevel(str, sepChar) {
  const parts = [];
  let buf = "";
  let depth = 0;
  let quote = "";
  for (let i = 0; i < str.length; i++) {
    const ch = str[i];
    if (quote) {
      buf += ch;
      if (ch === quote) quote = "";
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      buf += ch;
      continue;
    }
    if (ch === "[" || ch === "(") depth++;
    else if (ch === "]" || ch === ")") depth = Math.max(0, depth - 1);
    if (depth === 0 && ch === sepChar) {
      parts.push(buf.trim());
      buf = "";
    } else {
      buf += ch;
    }
  }
  if (buf.trim()) parts.push(buf.trim());
  return parts;
}

function matchSimple(el, sel) {
  if (!el || !sel) return false;
  if (sel === "*") return true;
  let s = sel.trim();
  const nots = [];
  s = s.replace(/:not\(([^)]+)\)/g, (_, inner) => {
    nots.push(inner.trim());
    return "";
  });
  for (const n of nots) {
    if (matchSimple(el, n)) return false;
  }
  const attrs = [];
  s = s.replace(/\[([^\]=*^$~|]+)([*^$~|]?=)?(?:"([^"]*)"|'([^']*)'|([^\]]*))?(?:\s+i)?\]/g, (_, name, op, v1, v2, v3) => {
    const rawVal = v1 !== undefined ? v1 : v2 !== undefined ? v2 : v3 !== undefined ? v3 : undefined;
    const ci = /\s+i\]$/.test(_);
    attrs.push({ name: name.trim().toLowerCase(), op: op || "", val: rawVal, ci });
    return "";
  });
  const classes = [];
  s = s.replace(/\.([a-zA-Z0-9_-]+)/g, (_, cls) => {
    classes.push(cls);
    return "";
  });
  let reqId = "";
  s = s.replace(/#([a-zA-Z0-9_-]+)/g, (_, id) => {
    reqId = id;
    return "";
  });
  const tag = s.trim().toUpperCase();
  if (tag && el.tagName !== tag) return false;
  if (reqId && el.id !== reqId) return false;
  for (const cls of classes) {
    const list = (el.className || "").split(/\s+/).filter(Boolean);
    if (!list.includes(cls)) return false;
  }
  for (const a of attrs) {
    if (a.name === "disabled" && !a.op) {
      if (!el.disabled && !el.hasAttribute("disabled")) return false;
      continue;
    }
    const got = el.getAttribute(a.name);
    if (got === null) return false;
    if (a.val === undefined) continue;
    const lhs = a.ci ? got.toLowerCase() : got;
    const rhs = a.ci ? String(a.val).toLowerCase() : String(a.val);
    if (a.op === "=" && lhs !== rhs) return false;
    if (a.op === "*=" && !lhs.includes(rhs)) return false;
    if (a.op === "^=" && !lhs.startsWith(rhs)) return false;
  }
  return true;
}

function matchCompound(el, compound) {
  const parts = [];
  let buf = "";
  let depth = 0;
  let quote = "";
  for (let i = 0; i < compound.length; i++) {
    const ch = compound[i];
    if (quote) {
      buf += ch;
      if (ch === quote) quote = "";
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      buf += ch;
      continue;
    }
    if (ch === "[" || ch === "(") depth++;
    else if (ch === "]" || ch === ")") depth = Math.max(0, depth - 1);
    if (depth === 0 && /\s/.test(ch)) {
      if (buf.trim()) parts.push(buf.trim());
      buf = "";
    } else {
      buf += ch;
    }
  }
  if (buf.trim()) parts.push(buf.trim());
  if (!parts.length) return false;
  if (!matchSimple(el, parts[parts.length - 1])) return false;
  let cur = el.parentElement;
  for (let i = parts.length - 2; i >= 0; i--) {
    let found = false;
    while (cur) {
      if (matchSimple(cur, parts[i])) {
        found = true;
        cur = cur.parentElement;
        break;
      }
      cur = cur.parentElement;
    }
    if (!found) return false;
  }
  return true;
}

function matchSelectorList(el, selectorList) {
  const items = splitTopLevel(String(selectorList || ""), ",");
  return items.some((item) => matchCompound(el, item));
}

function setMockDocument(bodyChildren = []) {
  const body = new MockElement("body", {}, bodyChildren);
  global.document = {
    body,
    documentElement: body,
    activeElement: body,
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    querySelector: (sel) => body.querySelector(sel),
  };
  return body;
}

const gv = require(path.join(ROOT, "extension", "injects", "gemini-video-ui.js"));

async function runTests() {
  // 1. Static contract & manifest checks
  assert.strictEqual(manifest.version, APP_VERSION, `manifest version must be ${APP_VERSION}`);
  assert.strictEqual(gv.GEMINI_VIDEO_VERSION, APP_VERSION, `gemini-video-ui version must be ${APP_VERSION}`);
  const geminiEntry = manifest.content_scripts.find(
    (cs) => Array.isArray(cs.matches) && cs.matches.includes("https://gemini.google.com/*") && cs.world === "MAIN"
  );
  assert.ok(geminiEntry, "Gemini MAIN-world content_script entry must exist");
  const mIdx = geminiEntry.js.indexOf("injects/gemini-music-ui.js");
  const vIdx = geminiEntry.js.indexOf("injects/gemini-video-ui.js");
  assert.ok(mIdx >= 0 && vIdx > mIdx, "gemini-video-ui.js must be registered after gemini-music-ui.js");
  assert.ok(musicSrc.includes("window.__FLOWCUE_GEMINI_BRIDGE__"), "music script must expose shared bridge");
  assert.ok(musicSrc.includes("isVideoBusyNow()"), "music script must guard against video busy collision");
  assert.ok(musicSrc.includes(`const EXT_VERSION = "${APP_VERSION}";`), `music script version must be ${APP_VERSION}`);
  assert.ok(!/new\s+WebSocket\s*\(|createRelayWebSocketClass|RelayWebSocket/.test(videoSrc), "video script must NOT open a second WebSocket");

  // 2. React+BaseUI DOM test (with sidebar "+ 新建笔记本" trap, submenu fallback, aspect switch, format switch)
  {
    const sidebarPlus = new MockElement(
      "button",
      { "aria-label": "新建笔记本" },
      [new MockElement("span", { "aria-hidden": "true" }, [], "plus")],
      "新建笔记本"
    );
    const sidebar = new MockElement("nav", { "aria-label": "侧边栏" }, [sidebarPlus]);

    const editor = new MockElement("div", {
      "data-test-id": "prompt-input",
      contenteditable: "true",
      role: "textbox",
      "aria-label": "问问 Gemini",
      "aria-placeholder": "问问 Gemini",
    });

    const composerPlus = new MockElement(
      "button",
      { jslog: "300142;track:generic_click", "aria-haspopup": "menu", "aria-label": "打开输入菜单" },
      [new MockElement("span", { "aria-hidden": "true" }, [], "plus")]
    );
    const sendBtn = new MockElement(
      "button",
      { "aria-label": "发送" },
      [new MockElement("span", { "aria-hidden": "true" }, [], "send")]
    );
    const form = new MockElement("form", {}, [composerPlus, editor, sendBtn]);
    const main = new MockElement("main", {}, [form]);
    const body = setMockDocument([sidebar, main]);

    // Trap verification: must pick composer '+', NEVER sidebar '+ 新建笔记本'
    const foundPlus = gv.findPlusButton();
    assert.strictEqual(foundPlus, composerPlus, "Must pick composer + button, NOT sidebar + 新建笔记本");
    assert.strictEqual(gv.isVideoModeSelected(), false);

    // Wire clicking '+' -> opens menu with 创作视频 & 创作音乐
    let aspectChip = null;
    let formatChip = null;
    let modeChip = null;
    let activeMenu = null;

    const closeMenu = () => {
      if (activeMenu && activeMenu.parentNode === body) {
        body.removeChild(activeMenu);
        activeMenu = null;
      }
    };

    composerPlus._onclick = () => {
      closeMenu();
      const musicItem = new MockElement(
        "div",
        { role: "menuitemcheckbox", jslog: "297655;track:click" },
        [new MockElement("span", { "aria-hidden": "true" }, [], "music_note")],
        "创作音乐"
      );
      const videoItem = new MockElement(
        "div",
        { role: "menuitemcheckbox", jslog: "255043;track:click" },
        [new MockElement("span", { "aria-hidden": "true" }, [], "movie")],
        "创作视频"
      );
      let clickedVideo = false;
      videoItem._onclick = () => {
        clickedVideo = true;
        closeMenu();
        editor.setAttribute("aria-label", "描述视频");
        modeChip = new MockElement("button", { jslog: "255043;track:click", "aria-label": "取消选择“生成视频”" }, [], "视频");
        aspectChip = new MockElement(
          "button",
          { jslog: "316870;track:click", "aria-label": "宽高比，横向 (16:9)" },
          [new MockElement("span", { "aria-hidden": "true" }, [], "crop_16_9")],
          "横向 (16:9)"
        );
        formatChip = new MockElement(
          "button",
          { jslog: "354351;track:click", "aria-label": "格式" },
          [new MockElement("span", { "aria-hidden": "true" }, [], "gif_box")],
          "GIF"
        );
        aspectChip._onclick = () => {
          closeMenu();
          const optLand = new MockElement(
            "div",
            { role: "menuitemradio", jslog: "316863;track:click" },
            [new MockElement("span", { "aria-hidden": "true" }, [], "crop_16_9")],
            "横向 (16:9)"
          );
          const optPort = new MockElement(
            "div",
            { role: "menuitemradio", jslog: "316864;track:click" },
            [new MockElement("span", { "aria-hidden": "true" }, [], "crop_9_16")],
            "纵向 (9:16)"
          );
          optLand._onclick = () => {
            aspectChip.setAttribute("aria-label", "宽高比，横向 (16:9)");
            aspectChip.textContent = "横向 (16:9)";
            closeMenu();
          };
          optPort._onclick = () => {
            aspectChip.setAttribute("aria-label", "宽高比，纵向 (9:16)");
            aspectChip.textContent = "纵向 (9:16)";
            closeMenu();
          };
          activeMenu = new MockElement("div", { role: "menu", jslog: "300143" }, [optLand, optPort]);
          body.appendChild(activeMenu);
        };
        formatChip._onclick = () => {
          closeMenu();
          const optVid = new MockElement(
            "div",
            { role: "menuitemradio", jslog: "354352;track:click" },
            [new MockElement("span", { "aria-hidden": "true" }, [], "drive_video")],
            "视频"
          );
          const optGif = new MockElement(
            "div",
            { role: "menuitemradio", jslog: "354353;track:click" },
            [new MockElement("span", { "aria-hidden": "true" }, [], "gif_box")],
            "GIF"
          );
          optVid._onclick = () => {
            formatChip.textContent = "视频";
            closeMenu();
          };
          activeMenu = new MockElement("div", { role: "menu" }, [optVid, optGif]);
          body.appendChild(activeMenu);
        };
        form.appendChild(modeChip);
        form.appendChild(aspectChip);
        form.appendChild(formatChip);
      };
      activeMenu = new MockElement("div", { role: "menu", jslog: "300143" }, [musicItem, videoItem]);
      body.appendChild(activeMenu);
    };

    const entered = await gv.ensureVideoModeSelected();
    assert.strictEqual(entered, true, "ensureVideoModeSelected must succeed");
    assert.strictEqual(gv.isVideoModeSelected(), true, "video mode must be active");

    // Switch Landscape 16:9 -> Portrait 9:16 -> Landscape 16:9
    const rPort = await gv.ensureAspectRatioSelected("9:16");
    assert.strictEqual(rPort.ok, true);
    assert.strictEqual(rPort.ratio, "9:16");
    assert.ok(aspectChip.getAttribute("aria-label").includes("纵向"));

    const rLand = await gv.ensureAspectRatioSelected("16:9");
    assert.strictEqual(rLand.ok, true);
    assert.strictEqual(rLand.ratio, "16:9");
    assert.ok(aspectChip.getAttribute("aria-label").includes("横向"));

    // Format GIF -> Video
    const fRes = await gv.ensureVideoFormatSelected({ enabled: true });
    assert.strictEqual(fRes.ok, true);
    assert.strictEqual(formatChip.textContent, "视频");

    assert.strictEqual(gv.findSendButton(), sendBtn);
  }

  // 3. Submenu "更多工具" + missing format chip tolerance
  {
    const editor = new MockElement("div", {
      "data-test-id": "prompt-input",
      contenteditable: "true",
      role: "textbox",
      "aria-label": "Ask Gemini",
    });
    const plusBtn = new MockElement("button", { jslog: "300142", "aria-label": "打开输入菜单" });
    const form = new MockElement("form", {}, [plusBtn, editor]);
    const main = new MockElement("main", {}, [form]);
    const body = setMockDocument([main]);

    let menu = null;
    plusBtn._onclick = () => {
      const moreTools = new MockElement("div", { role: "menuitem", jslog: "308513" }, [], "更多工具");
      moreTools._onclick = () => {
        if (menu) body.removeChild(menu);
        const videoItem = new MockElement("div", { role: "menuitemcheckbox", jslog: "255043" }, [], "创作视频");
        videoItem._onclick = () => {
          if (menu) body.removeChild(menu);
          form.appendChild(new MockElement("button", { jslog: "255043", "aria-label": "取消选择视频" }, [], "视频"));
        };
        menu = new MockElement("div", { role: "menu" }, [videoItem]);
        body.appendChild(menu);
      };
      menu = new MockElement("div", { role: "menu" }, [moreTools]);
      body.appendChild(menu);
    };

    assert.strictEqual(await gv.ensureVideoModeSelected(), true, "must find 创作视频 inside 更多工具 submenu");
    // Format chip absent must gracefully return ok:true, skipped:true
    const fMissing = await gv.ensureVideoFormatSelected({ enabled: true });
    assert.deepStrictEqual(fMissing, { ok: true, skipped: true });
  }

  // 4. Legacy Angular Material DOM compatibility
  {
    const editor = new MockElement("div", { class: "ql-editor", role: "textbox", contenteditable: "true" });
    const rich = new MockElement("rich-textarea", {}, [editor]);
    const plusBtn = new MockElement(
      "button",
      { "aria-label": "上传和工具" },
      [new MockElement("mat-icon", { fonticon: "add" })]
    );
    const sim = new MockElement("simplified-input-menu", {}, [plusBtn]);
    const inputArea = new MockElement("input-area-v2", {}, [sim, rich]);
    const body = setMockDocument([inputArea]);

    assert.strictEqual(gv.findPromptInput(), editor);
    assert.strictEqual(gv.findPlusButton(), plusBtn);

    let panel = null;
    plusBtn._onclick = () => {
      const videoItem = new MockElement(
        "gem-menu-item",
        { role: "menuitem" },
        [new MockElement("mat-icon", { fonticon: "movie" })],
        "制作视频"
      );
      videoItem._onclick = () => {
        if (panel) body.removeChild(panel);
        editor.setAttribute("data-placeholder", "描述视频内容");
      };
      panel = new MockElement("gem-menu", { role: "menu" }, [videoItem]);
      body.appendChild(panel);
    };
    assert.strictEqual(await gv.ensureVideoModeSelected(), true);
  }

  // 5. Helpers: normalizeAspectRatio, parseImportedJsonText, classifyGeminiErrorText
  assert.strictEqual(gv.normalizeAspectRatio("纵向"), "9:16");
  assert.strictEqual(gv.normalizeAspectRatio("竖屏"), "9:16");
  assert.strictEqual(gv.normalizeAspectRatio("PORTRAIT"), "9:16");
  assert.strictEqual(gv.normalizeAspectRatio("横向"), "16:9");
  assert.strictEqual(gv.normalizeAspectRatio("横屏"), "16:9");
  assert.strictEqual(gv.normalizeAspectRatio("landscape"), "16:9");
  assert.strictEqual(gv.normalizeAspectRatio("", "9:16"), "9:16");

  assert.strictEqual(gv.parseImportedJsonText(JSON.stringify([{ prompt: "hello" }])).length, 1);
  assert.strictEqual(gv.parseImportedJsonText(JSON.stringify({ tasks: [{ prompt: "a" }, { prompt: "b" }] })).length, 2);
  assert.strictEqual(gv.parseImportedJsonText(JSON.stringify({ batches: [{ tasks: [{ prompt: "c" }] }] })).length, 1);
  assert.strictEqual(gv.parseImportedJsonText(JSON.stringify({ projects: [{ segments: [{ prompt: "d" }] }] })).length, 1);

  assert.strictEqual(gv.classifyGeminiErrorText("您已达到今日视频生成上限，请明天再试").kind, "QUOTA_EXHAUSTED");
  assert.strictEqual(gv.classifyGeminiErrorText("You have reached your daily limit").kind, "QUOTA_EXHAUSTED");
  assert.strictEqual(gv.classifyGeminiErrorText("此内容违反了我们的内容政策，无法生成此视频").kind, "MODERATION_BLOCKED");
  assert.strictEqual(gv.classifyGeminiErrorText("This violates our safety guidelines").kind, "MODERATION_BLOCKED");
  assert.strictEqual(gv.classifyGeminiErrorText("出了点问题，请稍后再试").kind, "RETRYABLE_ERROR");
  assert.strictEqual(gv.classifyGeminiErrorText("Something went wrong, try again later").kind, "RETRYABLE_ERROR");

  console.log("PASS - test_gemini_video_dom.js (all React+BaseUI, Legacy Angular, submenu, trap & contract assertions passed)");
}

runTests().catch((err) => {
  console.error("FAIL - test_gemini_video_dom.js:", err);
  process.exit(1);
});
