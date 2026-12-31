// 单元测试：Google Flow Veo 3.1 Lite 4/6/8秒按钮切换 + 素材模式「语音 (Voice)」分类搜索、自定义演绎风格与添加闭环
// 运行：node tests/test_flow_veo_lite_and_voice_dom.js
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

const normDurCode = extractBlock("  function normalizeDuration(", "  // 手动解析 JSON 数据对接导入");
const durAndModelCode = extractBlock("  function durationError(", "  async function syncPageVideoSettings(");
const voiceAndPickerCode = [
  extractBlock("  function isSystemHotbarLabel(", "  const FLOW_UPLOAD_INPUT_ATTR ="),
  extractBlock("  function simulateClick(el) {", "  async function attachImageToPage("),
].join("\n\n");

// Lightweight DOM simulator (matching test_flow_ingredients_dom.js)
function matchesSelectorPart(el, part) {
  if (!el || !el.tagName) return false;
  part = part.trim();
  if (!part) return false;
  let rem = part;
  let neg = null;
  const notIdx = rem.indexOf(":not(");
  if (notIdx >= 0 && rem.endsWith(")")) {
    neg = rem.slice(notIdx + 5, -1);
    rem = rem.slice(0, notIdx);
  }
  const attrMatches = [];
  rem = rem.replace(/\[([^\]=*~^$]+)(?:([*^$~]?=)(?:'([^']*)'|"([^"]*)"|([^\]]*)))?(?:\s+i)?\]/gi, (_, k, op, v1, v2, v3) => {
    attrMatches.push({ key: k.trim(), op: op || "", val: v1 ?? v2 ?? v3 ?? "" });
    return "";
  });
  const classMatches = [];
  rem = rem.replace(/\.([a-zA-Z0-9_-]+)/g, (_, c) => {
    classMatches.push(c);
    return "";
  });
  let idMatch = null;
  rem = rem.replace(/#([a-zA-Z0-9_-]+)/g, (_, i) => {
    idMatch = i;
    return "";
  });
  const tagWanted = rem.trim().toUpperCase();
  if (tagWanted && tagWanted !== "*" && el.tagName.toUpperCase() !== tagWanted) return false;
  if (idMatch && el.id !== idMatch) return false;
  for (const c of classMatches) {
    const clsList = String(el.className || "").split(/\s+/).filter(Boolean);
    if (!clsList.includes(c)) return false;
  }
  for (const a of attrMatches) {
    const got = el.getAttribute(a.key);
    if (!a.op) {
      if (got === null || got === undefined) return false;
    } else if (a.op === "=") {
      if (String(got || "").toLowerCase() !== String(a.val).toLowerCase()) return false;
    } else if (a.op === "*=") {
      if (!String(got || "").toLowerCase().includes(String(a.val).toLowerCase())) return false;
    }
  }
  if (neg && matchesSelectorPart(el, neg)) return false;
  return true;
}

function matchesSelector(el, selector) {
  const parts = selector.split(/\s+/).filter(Boolean);
  if (!parts.length) return false;
  if (!matchesSelectorPart(el, parts[parts.length - 1])) return false;
  let cur = el.parentElement;
  for (let i = parts.length - 2; i >= 0; i--) {
    while (cur && !matchesSelectorPart(cur, parts[i])) cur = cur.parentElement;
    if (!cur) return false;
    cur = cur.parentElement;
  }
  return true;
}

function queryAll(root, selectorStr) {
  const selectors = selectorStr.split(",").map(s => s.trim()).filter(Boolean);
  const out = [];
  const walk = node => {
    if (!node || !node.children) return;
    for (const ch of node.children) {
      if (selectors.some(sel => matchesSelector(ch, sel))) out.push(ch);
      walk(ch);
    }
  };
  walk(root);
  return out;
}

class FakeNode {
  constructor(tag, { id = "", className = "", attrs = {}, textContent = "" } = {}) {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = className;
    this._attrs = { ...attrs };
    this._textContent = textContent;
    this.value = attrs.value || "";
    this.children = [];
    this.parentElement = null;
    this.parentNode = null;
    this.isConnected = true;
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this._listeners = new Map();
    this._visible = true;
    this.classList = {
      add: (...names) => {
        const s = new Set(String(this.className || "").split(/\s+/).filter(Boolean));
        names.forEach(n => s.add(n));
        this.className = Array.from(s).join(" ");
      },
      remove: (...names) => {
        const s = new Set(String(this.className || "").split(/\s+/).filter(Boolean));
        names.forEach(n => s.delete(n));
        this.className = Array.from(s).join(" ");
      },
      contains: n => String(this.className || "").split(/\s+/).filter(Boolean).includes(n),
    };
  }
  get textContent() {
    if (this._textContent) return this._textContent;
    return this.children.map(c => c.textContent).join(" ");
  }
  set textContent(v) { this._textContent = String(v || ""); }
  get childNodes() {
    const out = [];
    if (this._textContent) out.push({ nodeType: 3, nodeValue: this._textContent });
    return out.concat(this.children);
  }
  hasAttribute(k) { return this.getAttribute(k) !== null; }
  contains(other) {
    let cur = other;
    while (cur) { if (cur === this) return true; cur = cur.parentElement; }
    return false;
  }
  matches(selStr) {
    return String(selStr || "").split(",").map(s => s.trim()).filter(Boolean).some(s => matchesSelector(this, s));
  }
  appendChild(child) {
    child.parentElement = this;
    child.parentNode = this;
    child.isConnected = true;
    this.children.push(child);
    return child;
  }
  replaceChildren(...nodes) {
    this.children.forEach(c => { c.parentElement = null; c.parentNode = null; c.isConnected = false; });
    this.children = [];
    nodes.forEach(n => this.appendChild(n));
  }
  getAttribute(k) {
    if (k === "class") return this.className;
    if (k === "id") return this.id || null;
    return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
  }
  setAttribute(k, v) {
    if (k === "class") this.className = String(v);
    else if (k === "id") this.id = String(v);
    else this._attrs[k] = String(v);
  }
  closest(selStr) {
    let cur = this;
    while (cur) {
      if (cur.matches && cur.matches(selStr)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(sel) { return queryAll(this, sel); }
  querySelector(sel) { return queryAll(this, sel)[0] || null; }
  getBoundingClientRect() {
    return this._visible ? { left: 10, top: 10, width: 120, height: 36, right: 130, bottom: 46 } : { left: 0, top: 0, width: 0, height: 0 };
  }
  focus() {}
  scrollIntoView() {}
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    const fns = this._listeners.get(ev.type) || [];
    fns.forEach(fn => fn(ev));
    return true;
  }
  click() {
    this.dispatchEvent({ type: "click", target: this });
  }
}

class FakeEv { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }

(async () => {
  // ── Part 1: Veo 3.1 - Lite 4/6/8s discrete button selection (including upward snap 5s->6s, 7s->8s, 10s->8s) ──
  {
    const makeVeoLiteDurationEnv = (initialSec = 4, usePlainButtons = false) => {
      let selectedSec = initialSec;
      const body = new FakeNode("body");
      const overlayPane = body.appendChild(new FakeNode("div", { className: "cdk-overlay-pane" }));
      const settings = overlayPane.appendChild(new FakeNode("flow-prompt-box-settings"));
      const modelLabel = settings.appendChild(new FakeNode("span", { className: "model-select-trigger-content", textContent: "Veo 3.1 - Lite" }));
      void modelLabel;
      const group = settings.appendChild(
        usePlainButtons
          ? new FakeNode("div", { className: "duration-buttons" })
          : new FakeNode("flow-toggles", { attrs: { "aria-label": "时长" } })
      );
      const syncClasses = () => {
        for (const { sec, node, btn } of items) {
          const on = sec === selectedSec;
          if (usePlainButtons) {
            node.setAttribute("aria-pressed", on ? "true" : "false");
          } else {
            if (on) node.classList.add("mat-button-toggle-checked");
            else node.classList.remove("mat-button-toggle-checked");
            btn.setAttribute("aria-checked", on ? "true" : "false");
          }
        }
      };
      const items = [4, 6, 8].map(sec => {
        if (usePlainButtons) {
          const btn = group.appendChild(new FakeNode("button", { textContent: `${sec} 秒`, attrs: { "aria-pressed": "false" } }));
          btn.addEventListener("click", () => { selectedSec = sec; syncClasses(); });
          return { sec, node: btn, btn };
        }
        const tog = group.appendChild(new FakeNode("mat-button-toggle"));
        const btn = tog.appendChild(new FakeNode("button", { textContent: `${sec} 秒`, attrs: { "aria-checked": "false" } }));
        btn.addEventListener("click", () => { selectedSec = sec; syncClasses(); });
        return { sec, node: tog, btn };
      });
      syncClasses();

      const fakeDoc = {
        body,
        querySelector: s => body.querySelector(s),
        querySelectorAll: s => body.querySelectorAll(s),
        dispatchEvent() {},
      };
      const api = new Function(
        "document", "window", "console", "Event", "InputEvent", "MouseEvent", "KeyboardEvent", "PointerEvent", "HTMLInputElement", "delay", "isStopRequested", "findFlowGenerateButton", "fcIsVisible", "sendToExtension",
        `${normDurCode}\n${durAndModelCode}\nreturn { applyDurationSetting, findDurationGroup };`
      )(fakeDoc, { dispatchEvent() {} }, { log() {}, warn() {}, error() {} }, FakeEv, FakeEv, FakeEv, FakeEv, FakeEv, { prototype: {} }, () => Promise.resolve(), false, () => null, () => true, null);
      return { api, getSelected: () => selectedSec };
    };

    // Exact 4/6/8s clicks on flow-toggles (Ultra Veo 3.1 Lite)
    const env1 = makeVeoLiteDurationEnv(4, false);
    await env1.api.applyDurationSetting(6, "veo_3_1_lite_ultra");
    assert.strictEqual(env1.getSelected(), 6);
    await env1.api.applyDurationSetting(8, "veo_3_1_lite_ultra");
    assert.strictEqual(env1.getSelected(), 8);
    await env1.api.applyDurationSetting(4, "veo_3_1_lite_ultra");
    assert.strictEqual(env1.getSelected(), 4);

    // Upward snap on unsupported durations (5s -> 6s, 7s -> 8s, 10s -> 8s) so dialogue isn't truncated
    await env1.api.applyDurationSetting(5, "veo_3_1_lite_ultra");
    assert.strictEqual(env1.getSelected(), 6, "5s should snap up to 6s on Ultra Veo 3.1 Lite");
    await env1.api.applyDurationSetting(7, "veo_3_1_lite_ultra");
    assert.strictEqual(env1.getSelected(), 8, "7s should snap up to 8s on Ultra Veo 3.1 Lite");
    await env1.api.applyDurationSetting(10, "veo_3_1_lite_ultra");
    assert.strictEqual(env1.getSelected(), 8, "10s should cap at 8s on Ultra Veo 3.1 Lite");

    // Plain <button> layout (no flow-toggles wrapper)
    const env2 = makeVeoLiteDurationEnv(4, true);
    await env2.api.applyDurationSetting(8, "veo_3_1_lite_low_priority");
    assert.strictEqual(env2.getSelected(), 8);

    // Non-Ultra Veo 3.1 Lite: NO duration controls in settings overlay + fixed 8s summary + 10-credit cost label
    {
      const body = new FakeNode("body");
      const trigBtn = body.appendChild(new FakeNode("button", { className: "settings-trigger-button", textContent: "视频 · 720p · 8 秒 crop_9_16 x1" }));
      void trigBtn;
      const overlayPane = body.appendChild(new FakeNode("div", { className: "cdk-overlay-pane" }));
      const settings = overlayPane.appendChild(new FakeNode("flow-prompt-box-settings", { className: "settings-content-overlay" }));
      settings.appendChild(new FakeNode("span", { className: "model-select-trigger-content", textContent: "Veo 3.1 - Lite" }));
      settings.appendChild(new FakeNode("flow-toggles", { attrs: { "aria-label": "输出数量" } }));
      const costEl = settings.appendChild(new FakeNode("flow-credit-cost-label", { className: "settings-credit-cost" }));
      costEl.appendChild(new FakeNode("span", { className: "credit-cost-label", textContent: "生成将消耗 10 个点数" }));

      const fakeDoc = {
        body,
        querySelector: s => body.querySelector(s),
        querySelectorAll: s => body.querySelectorAll(s),
        getElementById: () => null,
        dispatchEvent() {},
      };
      const api = new Function(
        "document", "window", "console", "Event", "InputEvent", "MouseEvent", "KeyboardEvent", "PointerEvent", "HTMLInputElement", "delay", "isStopRequested", "findFlowGenerateButton", "fcIsVisible", "sendToExtension",
        `${normDurCode}\n${durAndModelCode}\nreturn { applyDurationSetting, readFlowCreditCostFromOverlay, getInfo: () => lastObservedFlowPanelInfo };`
      )(fakeDoc, { dispatchEvent() {} }, { log() {}, warn() {}, error() {} }, FakeEv, FakeEv, FakeEv, FakeEv, FakeEv, { prototype: {} }, () => Promise.resolve(), false, () => null, () => true, null);
      const resSec = await api.applyDurationSetting(8, "veo_3_1_lite");
      assert.strictEqual(resSec, 8);
      assert.strictEqual(api.readFlowCreditCostFromOverlay(settings), 10);
      assert.strictEqual(api.getInfo().hasDurationControl, false);
      assert.strictEqual(api.getInfo().creditCost, 10);
    }
    console.log("ok - Veo 3.1 Lite: Ultra 4/6/8s discrete buttons + Non-Ultra fixed-8s 10pt detection");
  }

  // ── Part 2: Google Flow Ingredients Voice (语音) full DOM flow matching user's exact HTML ──
  {
    const VOICES = [
      { title: "Achernar", desc: "Female, soft, high pitch" },
      { title: "Charon", desc: "Male, informative, lower pitch" },
      { title: "Fenrir", desc: "Male, excitable, younger pitch" },
      { title: "MyCustomNarrator", desc: "Custom user voice" },
    ];
    const IMAGES = [
      { title: "FC0001.jpg" },
      { title: "FC0002.jpg" },
    ];

    let activeTab = "all";
    let popoverOpen = false;
    let selectedVoice = null;
    let recordedStyle = "";
    let addedAssets = [];
    let searchQuery = "";

    const body = new FakeNode("body");
    const ingredientBar = body.appendChild(new FakeNode("flow-ingredient-bar", { className: "prompt-ingredient-bar" }));
    const addMenu = body.appendChild(new FakeNode("flow-add-menu"));
    const addTrigger = addMenu.appendChild(new FakeNode("button", { className: "add-menu-trigger", attrs: { "aria-label": "在提示框中添加素材" } }));
    const overlayContainer = body.appendChild(new FakeNode("div", { className: "cdk-overlay-container" }));
    const overlayPane = overlayContainer.appendChild(new FakeNode("div", { className: "cdk-overlay-pane" }));
    overlayPane._visible = false;
    overlayPane.getBoundingClientRect = () => (overlayPane._visible ? { left: 40, top: 40, width: 820, height: 560, right: 860, bottom: 600 } : { left: 0, top: 0, width: 0, height: 0 });

    const popover = overlayPane.appendChild(new FakeNode("div", { className: "add-menu-popover-container flow-menu-panel" }));
    popover.getBoundingClientRect = () => (overlayPane._visible ? { left: 40, top: 40, width: 820, height: 560, right: 860, bottom: 600 } : { left: 0, top: 0, width: 0, height: 0 });
    const panelsLayout = popover.appendChild(new FakeNode("div", { className: "panels-layout" }));
    const sideNav = panelsLayout.appendChild(new FakeNode("flow-add-menu-side-nav"));
    const navList = sideNav.appendChild(new FakeNode("mat-nav-list", { attrs: { role: "tablist", "aria-label": "类别导航" } }));

    const tabSpecs = [
      { key: "all", icon: "dashboard", label: "全部" },
      { key: "image", icon: "image", label: "图片" },
      { key: "voice", icon: "voice_selection", label: "语音" },
    ];
    const tabNodes = {};
    const syncTabs = () => {
      for (const spec of tabSpecs) {
        const node = tabNodes[spec.key];
        const on = activeTab === spec.key;
        node.setAttribute("aria-selected", on ? "true" : "false");
        if (on) node.classList.add("side-nav-list-item-active", "mdc-list-item--activated");
        else node.classList.remove("side-nav-list-item-active", "mdc-list-item--activated");
      }
      renderAssetList();
    };
    for (const spec of tabSpecs) {
      const li = navList.appendChild(new FakeNode("mat-list-item", { className: "side-nav-list-item", attrs: { role: "tab", "aria-selected": "false" } }));
      li.appendChild(new FakeNode("mat-icon", { textContent: spec.icon }));
      const content = li.appendChild(new FakeNode("span", { className: "mdc-list-item__content" }));
      content.appendChild(new FakeNode("span", { className: "side-nav-list-item-title", textContent: spec.label }));
      li.addEventListener("click", () => {
        activeTab = spec.key;
        syncTabs();
      });
      tabNodes[spec.key] = li;
    }

    const rightPanel = panelsLayout.appendChild(new FakeNode("div", { className: "right-panel" }));
    const searchHeader = rightPanel.appendChild(new FakeNode("header", { className: "search-header" }));
    const searchContainer = searchHeader.appendChild(new FakeNode("div", { className: "search-input-container" }));
    const searchInput = searchContainer.appendChild(new FakeNode("input", {
      className: "search-input",
      attrs: { type: "text", "aria-label": "搜索资源", placeholder: "搜索资源" },
    }));
    const contentArea = rightPanel.appendChild(new FakeNode("div", { className: "content-area" }));
    const assetList = contentArea.appendChild(new FakeNode("flow-add-menu-asset-list"));
    const viewport = assetList.appendChild(new FakeNode("cdk-virtual-scroll-viewport", { attrs: { role: "listbox" } }));
    const wrapper = viewport.appendChild(new FakeNode("div", { className: "cdk-virtual-scroll-content-wrapper" }));

    const detailPane = contentArea.appendChild(new FakeNode("flow-add-menu-detail-pane"));
    const voicePreview = detailPane.appendChild(new FakeNode("flow-voice-preview-pane"));
    const perfTextarea = voicePreview.appendChild(new FakeNode("textarea", {
      id: "voices/achernar-performance",
      className: "voice-textarea performance-input",
      attrs: { placeholder: "请描述语音演绎风格…" },
    }));
    perfTextarea.addEventListener("input", () => { recordedStyle = perfTextarea.value; });
    const bottomActions = detailPane.appendChild(new FakeNode("div", { className: "bottom-actions" }));
    const addToPromptBtn = bottomActions.appendChild(new FakeNode("button", {
      className: "mdc-button detail-add-to-prompt-btn",
      attrs: { type: "button" },
    }));
    addToPromptBtn.appendChild(new FakeNode("span", { className: "mdc-button__label", textContent: "添加到提示" }));

    let pendingSelectedAsset = null;
    function renderAssetList() {
      const q = String(searchQuery || "").trim().toLowerCase();
      const pool = activeTab === "voice" ? VOICES : IMAGES;
      const filtered = pool.filter(it => !q || it.title.toLowerCase().includes(q));
      const nodes = filtered.map(it => {
        const container = new FakeNode("div", { className: "asset-item-container" });
        const btn = container.appendChild(new FakeNode("button", {
          className: "asset-item",
          attrs: { type: "button", role: "option", "aria-selected": "false" },
        }));
        const itemHost = btn.appendChild(new FakeNode("flow-add-menu-asset-item"));
        if (activeTab === "voice") {
          const thumb = itemHost.appendChild(new FakeNode("div", { className: "asset-thumbnail asset-thumbnail-voice" }));
          thumb.appendChild(new FakeNode("mat-icon", { className: "voice-icon", textContent: "voice_selection" }));
        } else {
          const img = itemHost.appendChild(new FakeNode("img", { attrs: { alt: it.title, src: `https://flow/${it.title}` } }));
          img.complete = true;
          img.naturalWidth = 512;
        }
        const txt = itemHost.appendChild(new FakeNode("div", { className: "asset-text" }));
        txt.appendChild(new FakeNode("span", { className: "asset-title", textContent: it.title }));
        if (it.desc) txt.appendChild(new FakeNode("span", { className: "asset-description", textContent: it.desc }));
        btn.addEventListener("click", () => {
          btn.setAttribute("aria-selected", "true");
          btn.classList.add("asset-item-active");
          pendingSelectedAsset = { type: activeTab === "voice" ? "voice" : "image", title: it.title };
          if (activeTab === "voice") selectedVoice = it.title;
        });
        return container;
      });
      wrapper.replaceChildren(...nodes);
    }

    searchInput.addEventListener("input", () => {
      searchQuery = searchInput.value;
      renderAssetList();
    });
    addTrigger.addEventListener("click", () => {
      popoverOpen = true;
      overlayPane._visible = true;
      syncTabs();
    });
    addToPromptBtn.addEventListener("click", () => {
      if (!pendingSelectedAsset) return;
      addedAssets.push({ ...pendingSelectedAsset, style: pendingSelectedAsset.type === "voice" ? recordedStyle : "" });
      if (pendingSelectedAsset.type === "voice") {
        const chip = ingredientBar.appendChild(new FakeNode("flow-voice-ingredient-chip", { className: "voice-chip", textContent: pendingSelectedAsset.title }));
        chip.appendChild(new FakeNode("mat-icon", { textContent: "voice_selection" }));
      } else {
        ingredientBar.appendChild(new FakeNode("flow-ingredient-chip", { className: "reference-ingredient-chip", textContent: pendingSelectedAsset.title }));
      }
      popoverOpen = false;
      overlayPane._visible = false;
    });

    const fakeDoc = {
      body,
      querySelector: s => body.querySelector(s),
      querySelectorAll: s => body.querySelectorAll(s),
      dispatchEvent(ev) {
        if (ev.type === "keydown" && ev.key === "Escape") {
          popoverOpen = false;
          overlayPane._visible = false;
        }
      },
    };
    const fakeWin = {
      getComputedStyle: () => ({ display: "block", visibility: "visible", opacity: "1", overflowY: "auto" }),
    };

    const api = new Function(
      "document", "window", "getComputedStyle", "console", "Event", "InputEvent", "MouseEvent", "KeyboardEvent", "PointerEvent", "HTMLInputElement", "HTMLTextAreaElement", "delay", "isStopRequested",
      `${voiceAndPickerCode}\nreturn { attachVoiceToPage, selectAssetInPickerDialog, findAddMenuCategoryTab, findAssetPickerDialog, countAttachedReferenceChips };`
    )(fakeDoc, fakeWin, fakeWin.getComputedStyle, { log() {}, warn() {}, error() {} }, FakeEv, FakeEv, FakeEv, FakeEv, FakeEv, { prototype: {} }, { prototype: {} }, () => Promise.resolve(), false);

    // Step A: Attach image FC0001.jpg first (on 全部 tab)
    addTrigger.click();
    const imgPick1 = await api.selectAssetInPickerDialog(null, "FC0001.jpg", { slotLabel: "参考图#1" });
    assert.strictEqual(imgPick1.status, "selected");
    assert.strictEqual(addedAssets.length, 1);
    assert.strictEqual(addedAssets[0].title, "FC0001.jpg");

    // Step B: Attach built-in voice "Achernar" with custom performance style
    const vOk1 = await api.attachVoiceToPage("Achernar", "calm storytelling tone");
    assert.strictEqual(vOk1, true);
    assert.strictEqual(selectedVoice, "Achernar");
    assert.strictEqual(addedAssets.length, 2);
    assert.deepStrictEqual(addedAssets[1], { type: "voice", title: "Achernar", style: "calm storytelling tone" });

    // Step C: Simulate Flow remembering the 语音 tab on Task #2 -> selectAssetInPickerDialog MUST auto-switch back to 全部 so image FC0002.jpg is found!
    activeTab = "voice";
    addTrigger.click();
    assert.strictEqual(activeTab, "voice");
    const imgPick2 = await api.selectAssetInPickerDialog(null, "FC0002.jpg", { slotLabel: "参考图#2" });
    assert.strictEqual(imgPick2.status, "selected", "Image picker must auto-switch off 语音 tab back to 全部!");
    assert.strictEqual(activeTab, "all");
    assert.strictEqual(addedAssets[2].title, "FC0002.jpg");

    // Step D: Attach custom user-defined voice (case-insensitive search)
    recordedStyle = "";
    const vOk2 = await api.attachVoiceToPage("mycustomnarrator", "");
    assert.strictEqual(vOk2, true);
    assert.strictEqual(addedAssets[3].title, "MyCustomNarrator");
    assert.strictEqual(addedAssets[3].type, "voice");
    assert.strictEqual(api.countAttachedReferenceChips(), 4);

    console.log("ok - Flow Ingredients Voice DOM flow (image -> 语音 tab -> search -> custom style -> 添加到提示 -> tab reset for next image)");
  }

  // ── Part 3: Verify importTaskList voice_name + mode auto-upgrade in ui.js ──
  {
    assert.ok(src.includes("voiceName: voiceName"), "importTaskList must store voiceName on task");
    assert.ok(src.includes("voiceStyle: voiceStyle"), "importTaskList must store voiceStyle on task");
    assert.ok(src.includes("await attachVoiceToPage(targetVoiceName, targetVoiceStyle)"), "submitTaskToPage must call attachVoiceToPage after image attach");
    console.log("ok - importTaskList & submitTaskToPage voice wiring verified");
  }

  console.log("\nAll Veo 3.1 Lite & Flow Voice DOM tests passed.");
})().catch(err => {
  console.error(err);
  process.exit(1);
});
