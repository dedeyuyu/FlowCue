// 单元测试：Google Flow「Flow 智能体」自动检测关闭 + 单窗并发加载后清空页面媒体 (Ctrl+A + 删除)
// 运行：node tests/test_flow_agent_and_clear_dom.js
"use strict";
const fs = require("fs");
const path = require("path");
const assert = require("assert");

const src = fs.readFileSync(path.join(__dirname, "..", "extension", "injects", "ui.js"), "utf8");

function extractBlock(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  assert.ok(s !== -1 && e !== -1 && e > s, `未能定位代码段: ${startMarker} -> ${endMarker}`);
  return src.slice(s, e);
}

const agentAndSettingsCode = extractBlock(
  "  function _isFlowElementShown(",
  "  function detectInsufficientCreditsWarning("
);
const clearMediaCode = extractBlock(
  "    function countMediaTiles()",
  "    const pendingLocalImageReads = new Map();"
);

class FakeClassList {
  constructor(str = "") {
    this._set = new Set(String(str || "").split(/\s+/).filter(Boolean));
  }
  contains(c) { return this._set.has(c); }
  add(c) { this._set.add(c); }
  remove(c) { this._set.delete(c); }
  toString() { return Array.from(this._set).join(" "); }
}

class FakeEl {
  constructor(tag, { attrs = {}, text = "", children = [], visible = true, rect = null, onClick = null } = {}) {
    this.tagName = String(tag || "div").toUpperCase();
    this._attrs = {};
    for (const [k, v] of Object.entries(attrs)) {
      this._attrs[k.toLowerCase()] = v;
    }
    this.classList = new FakeClassList(this._attrs.class || "");
    this.className = this.classList.toString();
    this.hidden = Object.prototype.hasOwnProperty.call(this._attrs, "hidden");
    this.disabled = Object.prototype.hasOwnProperty.call(this._attrs, "disabled");
    this._text = text;
    this.children = [];
    this.parentElement = null;
    this.isConnected = true;
    this._visible = visible;
    this._rect = rect || (visible && !this.hidden ? { width: 120, height: 120, left: 10, top: 10 } : { width: 0, height: 0, left: 0, top: 0 });
    this._onClick = onClick;
    this.blurred = false;
    for (const ch of children) this.appendChild(ch);
  }
  get offsetParent() {
    if (!this.isConnected || this.hidden || !this._visible) return null;
    return {};
  }
  get textContent() {
    return this._text + this.children.map(c => c.textContent).join("");
  }
  set textContent(v) { this._text = String(v); }
  appendChild(ch) {
    ch.parentElement = this;
    this.children.push(ch);
    return ch;
  }
  getAttribute(k) {
    const lk = String(k).toLowerCase();
    if (lk === "class") return this.classList.toString();
    return Object.prototype.hasOwnProperty.call(this._attrs, lk) ? this._attrs[lk] : null;
  }
  hasAttribute(k) {
    return Object.prototype.hasOwnProperty.call(this._attrs, String(k).toLowerCase());
  }
  getBoundingClientRect() {
    if (this.hidden || !this._visible) return { width: 0, height: 0, left: 0, top: 0 };
    return this._rect;
  }
  blur() { this.blurred = true; }
  click() { if (typeof this._onClick === "function") this._onClick(this); }
  matches(selectorList) {
    return String(selectorList).split(",").map(s => s.trim()).filter(Boolean).some(sel => this._matchSingle(sel));
  }
  _matchSingle(sel) {
    // Support simple descendant chains like "div.submit-controls button:not(.generate-icon-button)"
    const parts = sel.split(/\s+/).filter(Boolean);
    if (parts.length > 1) {
      const leaf = parts[parts.length - 1];
      if (!this._matchAtom(leaf)) return false;
      let cur = this.parentElement;
      for (let i = parts.length - 2; i >= 0; i--) {
        let found = false;
        while (cur) {
          if (cur._matchAtom(parts[i])) { found = true; cur = cur.parentElement; break; }
          cur = cur.parentElement;
        }
        if (!found) return false;
      }
      return true;
    }
    return this._matchAtom(parts[0]);
  }
  _matchAtom(atom) {
    let rest = atom;
    // :not(...)
    const notMatches = [];
    rest = rest.replace(/:not\(([^)]+)\)/g, (_m, inner) => { notMatches.push(inner.trim()); return ""; });
    for (const neg of notMatches) {
      if (this._matchAtom(neg)) return false;
    }
    // Attribute selectors [k='v'] / [k*='v' i] / [k]
    const attrRegex = /\[([^\]=*]+)(?:(\*?)=['"]([^'"]*)['"](?:\s+([iI]))?)?\]/g;
    let m;
    while ((m = attrRegex.exec(rest)) !== null) {
      const [, attrName, op, expected, flags] = m;
      const val = this.getAttribute(attrName);
      if (op === undefined) {
        if (val === null) return false;
      } else if (op === "") {
        if (val === null) return false;
        if (flags ? val.toLowerCase() !== expected.toLowerCase() : val !== expected) return false;
      } else if (op === "*") {
        if (val === null) return false;
        if (flags ? !val.toLowerCase().includes(expected.toLowerCase()) : !val.includes(expected)) return false;
      }
    }
    rest = rest.replace(attrRegex, "");
    // ID selector
    const idM = rest.match(/#([a-zA-Z0-9_-]+)/);
    if (idM) {
      if (this.getAttribute("id") !== idM[1]) return false;
      rest = rest.replace(/#[a-zA-Z0-9_-]+/, "");
    }
    // Classes
    const clsMatches = rest.match(/\.[a-zA-Z0-9_-]+/g) || [];
    for (const cm of clsMatches) {
      if (!this.classList.contains(cm.slice(1))) return false;
    }
    rest = rest.replace(/\.[a-zA-Z0-9_-]+/g, "");
    // Tag
    if (rest && rest !== "*") {
      if (this.tagName !== rest.toUpperCase()) return false;
    }
    return true;
  }
  closest(selectorList) {
    let cur = this;
    while (cur) {
      if (cur.matches(selectorList)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(selectorList) {
    const out = [];
    const walk = (node) => {
      for (const ch of node.children) {
        if (ch.matches(selectorList)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selectorList) {
    return this.querySelectorAll(selectorList)[0] || null;
  }
}

function buildSandbox({
  agentOnInitially = true,
  tileCount = 0,
  deleteViaHotkey = true,
  deleteViaToolbar = false,
  confirmDialogNeeded = true,
} = {}) {
  let agentOn = agentOnInitially;
  let tilesRemaining = tileCount;
  let selectedAll = false;
  let showConfirmDialog = false;
  let showSelectionBar = false;
  let agentSwitchClicks = 0;
  let agentSettingsClicks = 0;
  let confirmClicks = 0;
  let toolbarDeleteClicks = 0;
  let registryCleared = 0;
  const keyEvents = [];

  const root = new FakeEl("html");
  const body = new FakeEl("body");
  root.appendChild(body);
  const main = new FakeEl("main");
  body.appendChild(main);

  const editor = new FakeEl("div", { attrs: { class: "ProseMirror", contenteditable: "true" } });
  let activeEl = editor;

  function rebuildDom() {
    main.children = [];
    body.children = [main];

    // Media tiles inside main
    for (let i = 0; i < tilesRemaining; i++) {
      const container = new FakeEl("flow-grid-tile-container", { attrs: { "data-tile-id": `tile_${i}` } });
      const tile = new FakeEl("flow-image-tile");
      tile.appendChild(new FakeEl("img", { attrs: { src: `https://flow.google.com/img/${i}.png` }, rect: { width: 200, height: 200, left: 0, top: 0 } }));
      container.appendChild(tile);
      main.appendChild(container);
    }

    // Plugin overlay (must always be excluded!)
    const pluginOverlay = new FakeEl("div", { attrs: { id: "flow-batch-overlay" } });
    pluginOverlay.appendChild(new FakeEl("img", { attrs: { src: "https://example.com/preview.png" }, rect: { width: 200, height: 200, left: 0, top: 0 } }));
    pluginOverlay.appendChild(new FakeEl("button", { attrs: { "aria-label": "删除" }, text: "删除" }));
    body.appendChild(pluginOverlay);

    // Selection toolbar if active
    if (showSelectionBar && tilesRemaining > 0) {
      const selBar = new FakeEl("div", { attrs: { class: "selection-toolbar" } });
      const delIcon = new FakeEl("mat-icon", { attrs: { class: "google-symbols" }, text: "delete" });
      const delBtn = new FakeEl("button", {
        attrs: { "aria-label": "删除所选项目" },
        children: [delIcon],
        onClick: () => {
          toolbarDeleteClicks += 1;
          if (confirmDialogNeeded) {
            showConfirmDialog = true;
            rebuildDom();
          } else {
            tilesRemaining = 0;
            showSelectionBar = false;
            rebuildDom();
          }
        },
      });
      selBar.appendChild(delBtn);
      main.appendChild(selBar);
    }

    // Prompt box matching user's exact Agent ON / Agent OFF DOM
    const promptBox = new FakeEl("div", {
      attrs: { class: agentOn ? "base-prompt-box compact single-row" : "base-prompt-box compact" },
    });
    if (!agentOn) {
      const ingBar = new FakeEl("flow-ingredient-bar", { attrs: { class: "prompt-ingredient-bar" } });
      ingBar.appendChild(new FakeEl("button", { attrs: { class: "empty-chip" }, text: "开始" }));
      ingBar.appendChild(new FakeEl("button", { attrs: { class: "empty-chip" }, text: "结束" }));
      promptBox.appendChild(ingBar);
    }
    promptBox.appendChild(editor);

    const submitControls = new FakeEl("div", {
      attrs: { class: agentOn ? "submit-controls single-row" : "submit-controls" },
    });

    // settings-trigger-button: hidden="" when agentOn, visible with summary text when agentOff
    const settingsBtn = new FakeEl("button", {
      attrs: Object.assign(
        { "aria-label": "设置触发器", class: "mdc-button settings-trigger-button" },
        agentOn ? { hidden: "" } : {}
      ),
      text: agentOn ? "" : "视频 · 720p · 7 秒 x1",
      visible: !agentOn,
    });
    submitControls.appendChild(settingsBtn);

    const switchIcon = new FakeEl("mat-icon", {
      attrs: { class: "mat-icon handle-icon google-symbols" },
      text: agentOn ? "spark" : "spark_off",
    });
    const handleSpan = new FakeEl("span", {
      attrs: { class: agentOn ? "handle checked" : "handle" },
      children: [switchIcon],
    });
    const switchBtn = new FakeEl("button", {
      attrs: {
        type: "button",
        class: agentOn ? "mat-mdc-tooltip-trigger switch checked" : "mat-mdc-tooltip-trigger switch",
        "aria-pressed": agentOn ? "true" : "false",
        "aria-label": "Flow 智能体",
      },
      children: [handleSpan],
      onClick: () => {
        agentSwitchClicks += 1;
        agentOn = !agentOn;
        // Simulate Angular tearing down old component and mounting new one
        rebuildDom();
      },
    });
    const switchHost = new FakeEl("flow-agent-mode-switch", { children: [switchBtn] });

    if (agentOn) {
      const agentFooter = new FakeEl("div", { attrs: { class: "agent-footer-actions" } });
      const agentSettingsBtn = new FakeEl("button", {
        attrs: { class: "agent-action-button", "aria-label": "智能体设置" },
        children: [new FakeEl("mat-icon", { attrs: { class: "google-symbols" }, text: "settings_2" })],
        onClick: () => { agentSettingsClicks += 1; },
      });
      agentFooter.appendChild(agentSettingsBtn);
      agentFooter.appendChild(switchHost);
      submitControls.appendChild(agentFooter);
    } else {
      submitControls.appendChild(switchHost);
    }

    const genBtn = new FakeEl("button", {
      attrs: { class: "generate-icon-button", "aria-label": "开始生成" },
      children: [new FakeEl("mat-icon", { attrs: { class: "google-symbols" }, text: "arrow_forward" })],
    });
    submitControls.appendChild(genBtn);
    promptBox.appendChild(submitControls);
    main.appendChild(promptBox);

    if (showConfirmDialog) {
      const dlg = new FakeEl("div", { attrs: { role: "dialog", class: "cdk-overlay-pane" } });
      const confirmBtn = new FakeEl("button", {
        text: "删除",
        onClick: () => {
          confirmClicks += 1;
          tilesRemaining = 0;
          showConfirmDialog = false;
          showSelectionBar = false;
          rebuildDom();
        },
      });
      dlg.appendChild(confirmBtn);
      body.appendChild(dlg);
    }
  }

  body.dispatchEvent = (ev) => {
    keyEvents.push({ type: ev.type, key: ev.key, ctrlKey: !!ev.ctrlKey });
    if (ev.type === "keydown" && ev.ctrlKey && ev.key.toLowerCase() === "a") {
      // Only select media tiles if activeElement was blurred (not stuck in ProseMirror!)
      if (!activeEl || activeEl.blurred || activeEl === body) {
        selectedAll = true;
        if (deleteViaToolbar && tilesRemaining > 0) {
          showSelectionBar = true;
          rebuildDom();
        }
      }
    } else if (ev.type === "keydown" && ev.key === "Delete" && selectedAll && tilesRemaining > 0) {
      if (deleteViaHotkey) {
        if (confirmDialogNeeded) {
          showConfirmDialog = true;
          rebuildDom();
        } else {
          tilesRemaining = 0;
          rebuildDom();
        }
      }
    }
    return true;
  };

  rebuildDom();

  const documentObj = {
    body,
    get activeElement() { return activeEl; },
    querySelector: (s) => root.querySelector(s),
    querySelectorAll: (s) => root.querySelectorAll(s),
  };
  const windowObj = { focus() {} };
  class FakeKeyboardEvent {
    constructor(type, opts = {}) {
      this.type = type;
      Object.assign(this, opts);
    }
  }

  const factory = new Function(
    "document",
    "window",
    "KeyboardEvent",
    "delay",
    "sleep",
    "fcIsVisible",
    "isVidsPage",
    "closePanel",
    "scrollFlowGridToTop",
    "clearProjectUploadRegistry",
    "log",
    `
    ${agentAndSettingsCode}
    ${clearMediaCode}
    return {
      findFlowAgentSwitchButton,
      isFlowAgentModeOn,
      ensureFlowAgentModeOff,
      findFlowSettingsTriggerButton,
      countMediaTiles,
      findSelectionDeleteButton,
      clearFlowMedia,
    };
    `
  );

  const fastDelay = () => new Promise(r => setTimeout(r, 1));
  const fns = factory(
    documentObj,
    windowObj,
    FakeKeyboardEvent,
    fastDelay,
    fastDelay,
    (el) => !!(el && el.isConnected && !el.hidden && el._visible),
    () => false,
    () => {},
    () => {},
    () => { registryCleared += 1; },
    () => {}
  );

  return {
    fns,
    stats: () => ({
      agentOn,
      tilesRemaining,
      agentSwitchClicks,
      agentSettingsClicks,
      confirmClicks,
      toolbarDeleteClicks,
      registryCleared,
      keyEvents,
      editorBlurred: editor.blurred,
    }),
  };
}

async function runTests() {
  // 1. Agent Mode ON -> hidden settings button ignored, smart switch found & toggled OFF -> normal UI restored
  {
    const env = buildSandbox({ agentOnInitially: true, tileCount: 0 });
    assert.strictEqual(
      env.fns.findFlowSettingsTriggerButton(),
      null,
      "Agent Mode ON: findFlowSettingsTriggerButton must ignore hidden settings-trigger-button and agent-action-button"
    );
    const sw = env.fns.findFlowAgentSwitchButton();
    assert.ok(sw, "Must find <flow-agent-mode-switch> button");
    assert.strictEqual(sw.getAttribute("aria-label"), "Flow 智能体");
    assert.strictEqual(env.fns.isFlowAgentModeOn(sw), true, "Must detect Agent Mode ON");

    const res = await env.fns.ensureFlowAgentModeOff({ maxWaitMs: 2000 });
    assert.deepStrictEqual(res, { wasOn: true, closed: true });
    const st = env.stats();
    assert.strictEqual(st.agentOn, false, "Agent Mode must be OFF now");
    assert.strictEqual(st.agentSwitchClicks, 1, "Should click switch once");
    assert.strictEqual(st.agentSettingsClicks, 0, "Must NEVER click 智能体设置!");
    const normalSettings = env.fns.findFlowSettingsTriggerButton();
    assert.ok(normalSettings && normalSettings.classList.contains("settings-trigger-button"), "Normal settings trigger must now be found");
    console.log("ok - Case 1: Flow 智能体 ON auto-detected, clicked OFF, hidden/agent buttons ignored");
  }

  // 2. Agent Mode already OFF -> zero clicks, immediate return
  {
    const env = buildSandbox({ agentOnInitially: false, tileCount: 0 });
    const sw = env.fns.findFlowAgentSwitchButton();
    assert.ok(sw);
    assert.strictEqual(env.fns.isFlowAgentModeOn(sw), false, "spark_off / aria-pressed=false must be detected as OFF");
    const res = await env.fns.ensureFlowAgentModeOff({ maxWaitMs: 2000 });
    assert.deepStrictEqual(res, { wasOn: false, closed: false });
    assert.strictEqual(env.stats().agentSwitchClicks, 0, "Must NOT toggle switch when already OFF");
    console.log("ok - Case 2: Flow 智能体 OFF is untouched (0 clicks)");
  }

  // 3. clearFlowMedia when Agent Mode is ON + 3 media tiles -> turns off Agent first, blurs ProseMirror, Ctrl+A + Delete + confirm
  {
    const env = buildSandbox({ agentOnInitially: true, tileCount: 3, deleteViaHotkey: true, confirmDialogNeeded: true });
    assert.strictEqual(env.fns.countMediaTiles(), 3, "Must count 3 media tiles and ignore #flow-batch-overlay img");
    const res = await env.fns.clearFlowMedia({ waitForRenderMs: 50 });
    const st = env.stats();
    assert.strictEqual(res.success, true);
    assert.strictEqual(res.before, 3);
    assert.strictEqual(res.after, 0);
    assert.strictEqual(res.confirmed, true);
    assert.strictEqual(res.agentWasOn, true);
    assert.strictEqual(res.agentClosed, true);
    assert.strictEqual(st.agentOn, false);
    assert.strictEqual(st.editorBlurred, true, "ProseMirror editor must be blurred before Ctrl+A");
    assert.strictEqual(st.confirmClicks, 1);
    assert.strictEqual(st.registryCleared, 1, "Must clear projectUploadRegistry after clearing media");
    assert.ok(st.keyEvents.some(e => e.type === "keydown" && e.ctrlKey && e.key === "a"), "Must dispatch Ctrl+A");
    assert.ok(st.keyEvents.some(e => e.type === "keydown" && e.key === "Delete"), "Must dispatch Delete");
    console.log("ok - Case 3: clearFlowMedia closes Agent first, blurs editor, Ctrl+A + Delete + confirm clears 3->0");
  }

  // 4. clearFlowMedia fallback: Delete hotkey ignored -> clicks floating selection toolbar delete button + confirm
  {
    const env = buildSandbox({
      agentOnInitially: false,
      tileCount: 2,
      deleteViaHotkey: false,
      deleteViaToolbar: true,
      confirmDialogNeeded: true,
    });
    const res = await env.fns.clearFlowMedia({ waitForRenderMs: 50 });
    const st = env.stats();
    assert.strictEqual(res.success, true);
    assert.strictEqual(res.before, 2);
    assert.strictEqual(res.after, 0);
    assert.strictEqual(st.toolbarDeleteClicks, 1, "Must click floating selection toolbar delete button when Delete hotkey didn't trigger");
    assert.strictEqual(st.confirmClicks, 1);
    assert.strictEqual(st.registryCleared, 1);
    console.log("ok - Case 4: clearFlowMedia clicks selection toolbar delete button fallback when Delete hotkey does not pop dialog");
  }

  // 5. clearFlowMedia on empty page still closes Agent & clears upload registry
  {
    const env = buildSandbox({ agentOnInitially: true, tileCount: 0 });
    const res = await env.fns.clearFlowMedia({ waitForRenderMs: 20 });
    const st = env.stats();
    assert.strictEqual(res.success, true);
    assert.strictEqual(res.before, 0);
    assert.strictEqual(res.after, 0);
    assert.strictEqual(res.agentWasOn, true);
    assert.strictEqual(res.agentClosed, true);
    assert.strictEqual(st.registryCleared, 1, "Empty page must still clear stale upload registry");
    console.log("ok - Case 5: clearFlowMedia on empty page still closes Agent and resets upload registry");
  }

  console.log("\nALL FLOW AGENT & CLEAR MEDIA DOM TESTS PASSED.");
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
