// 单元测试：Google Flow 设置面板 360p / 720p 精准切换、时长后防重置复核、英文兜底 & 混合批次导入独立保留
// 使用用户实测抓包的 <flow-toggles aria-label="视频分辨率"> 真实 DOM 结构进行验证
// 运行：node tests/test_flow_resolution_360p_dom.js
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

const syncSettingsCode = extractBlock(
  "  async function syncPageVideoSettings(settings) {",
  "  // 模拟真实的用户单击操作"
);
const durAndModelCode = extractBlock(
  "  function durationError(",
  "  async function syncPageVideoSettings("
);

// Lightweight DOM simulator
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

class FakeElement {
  constructor(tagName, attrs = {}, text = "") {
    this.tagName = tagName.toUpperCase();
    this.attrs = {};
    this.children = [];
    this.parentElement = null;
    this.isConnected = true;
    this._text = text;
    this.listeners = {};
    for (const [k, v] of Object.entries(attrs)) this.setAttribute(k, v);
  }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.attrs.id = String(v); }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = String(v); }
  get classList() {
    const self = this;
    return {
      contains: c => String(self.attrs.class || "").split(/\s+/).includes(c),
      add: c => {
        const set = new Set(String(self.attrs.class || "").split(/\s+/).filter(Boolean));
        set.add(c);
        self.attrs.class = Array.from(set).join(" ");
      },
      remove: c => {
        const set = new Set(String(self.attrs.class || "").split(/\s+/).filter(Boolean));
        set.delete(c);
        self.attrs.class = Array.from(set).join(" ");
      }
    };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  appendChild(ch) {
    ch.parentElement = this;
    this.children.push(ch);
    return ch;
  }
  remove() {
    if (this.parentElement) {
      this.parentElement.children = this.parentElement.children.filter(c => c !== this);
      this.parentElement = null;
    }
    this.isConnected = false;
  }
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map(c => c.textContent).join("");
  }
  set textContent(v) {
    this._text = String(v);
    this.children = [];
  }
  cloneNode(deep) {
    const cp = new FakeElement(this.tagName, { ...this.attrs }, this._text);
    if (deep) {
      for (const ch of this.children) cp.appendChild(ch.cloneNode(true));
    }
    return cp;
  }
  querySelectorAll(sel) { return queryAll(this, sel); }
  querySelector(sel) { return queryAll(this, sel)[0] || null; }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatchEvent(ev) {
    const list = this.listeners[ev.type] || [];
    for (const fn of list) fn(ev);
    return true;
  }
  click() {
    this.dispatchEvent({ type: "click", target: this });
  }
  getBoundingClientRect() { return { left: 10, top: 10, width: 60, height: 28, right: 70, bottom: 38 }; }
}

function buildToggleGroup(ariaLabel, options, initialIdx = 0) {
  const ft = new FakeElement("flow-toggles", ariaLabel ? { "aria-label": ariaLabel, class: "variant-compact" } : { class: "variant-compact" });
  const grp = ft.appendChild(new FakeElement("mat-button-toggle-group", { class: "mat-button-toggle-group toggle-group", role: "radiogroup" }));
  const toggles = [];
  options.forEach((opt, i) => {
    const checked = i === initialIdx;
    const t = grp.appendChild(new FakeElement("mat-button-toggle", {
      class: "mat-button-toggle toggle mat-button-toggle-appearance-standard" + (checked ? " mat-button-toggle-checked" : ""),
      id: `mat-button-toggle-${ariaLabel || "anon"}-${i}`,
      ...(opt.ariaDescription ? { "aria-description": opt.ariaDescription } : {})
    }));
    const btn = t.appendChild(new FakeElement("button", {
      type: "button",
      class: "mat-button-toggle-button mat-focus-indicator",
      role: "radio",
      "aria-checked": checked ? "true" : "false",
      "aria-pressed": checked ? "true" : "false",
    }));
    const labelContent = btn.appendChild(new FakeElement("span", { class: "mat-button-toggle-label-content" }));
    const toggleLabel = labelContent.appendChild(new FakeElement("span", { class: "toggle-label" }));
    if (opt.iconBefore) {
      toggleLabel.appendChild(new FakeElement("mat-icon", { class: "mat-icon material-symbols-outlined" }, opt.iconBefore));
    }
    toggleLabel.appendChild(new FakeElement("span", { class: "toggle-text" }, opt.text));
    if (opt.infoIcon) {
      toggleLabel.appendChild(new FakeElement("mat-icon", {
        class: "mat-icon notranslate mat-mdc-tooltip-trigger info-icon material-symbols-outlined",
        "aria-label": opt.ariaDescription || ""
      }, "info"));
    }
    btn.addEventListener("click", () => {
      toggles.forEach((other, j) => {
        const ob = other.querySelector("button");
        if (j === i) {
          other.classList.add("mat-button-toggle-checked");
          ob.setAttribute("aria-checked", "true");
          ob.setAttribute("aria-pressed", "true");
        } else {
          other.classList.remove("mat-button-toggle-checked");
          ob.setAttribute("aria-checked", "false");
          ob.setAttribute("aria-pressed", "false");
        }
      });
    });
    toggles.push(t);
  });
  return { ft, toggles };
}

function buildFlowTestHarness({ resolutionAriaLabel = "视频分辨率", includeResolution = true, resetResOnDurationChange = false } = {}) {
  const body = new FakeElement("body");
  const summaryBtn = body.appendChild(new FakeElement("button", { class: "settings-trigger" }, "视频 · 帧 · 9:16 · 720p · x1 · Omni 1.2"));

  let overlayPane = null;
  let currentRes = "720p";
  let resGroupObj = null;

  function openOverlay() {
    if (overlayPane) return;
    overlayPane = body.appendChild(new FakeElement("div", { class: "cdk-overlay-pane" }));
    const box = overlayPane.appendChild(new FakeElement("flow-prompt-box-settings"));
    const content = box.appendChild(new FakeElement("div", { class: "settings-content" }));

    content.appendChild(buildToggleGroup("模式", [
      { text: "图片", iconBefore: "image" },
      { text: "视频", iconBefore: "videocam" },
    ], 1).ft);
    content.appendChild(buildToggleGroup("视频类型", [
      { text: "帧", iconBefore: "crop_free" },
      { text: "素材", iconBefore: "chrome_extension" },
    ], 0).ft);
    content.appendChild(buildToggleGroup("宽高比", [
      { text: "16:9", iconBefore: "crop_16_9" },
      { text: "9:16", iconBefore: "crop_9_16" },
    ], 1).ft);

    if (includeResolution) {
      resGroupObj = buildToggleGroup(resolutionAriaLabel, [
        { text: "360p", infoIcon: true, ariaDescription: "360p 分辨率的清晰度较低，生成速度较快" },
        { text: "720p" },
      ], currentRes === "360p" ? 0 : 1);
      // Track live state
      resGroupObj.toggles[0].querySelector("button").addEventListener("click", () => { currentRes = "360p"; });
      resGroupObj.toggles[1].querySelector("button").addEventListener("click", () => { currentRes = "720p"; });
      content.appendChild(resGroupObj.ft);
    }

    content.appendChild(buildToggleGroup("输出数量", [
      { text: "x1" }, { text: "x2" }, { text: "x3" }, { text: "x4" },
    ], 0).ft);
  }

  summaryBtn.addEventListener("click", () => openOverlay());

  const documentMock = {
    body,
    activeElement: body,
    querySelector: sel => body.querySelector(sel),
    querySelectorAll: sel => body.querySelectorAll(sel),
    dispatchEvent: ev => {
      if (ev.key === "Escape" && overlayPane) {
        overlayPane.remove();
        overlayPane = null;
      }
      return true;
    },
  };

  const sandboxFn = new Function(
    "document", "window", "KeyboardEvent", "PointerEvent", "MouseEvent", "delay", "fcIsVisible",
    "findFlowSettingsTriggerButton", "applyDurationSetting", "switchModelInPanel",
    "findModelTriggerButtonInOverlay", "readModelTriggerText", "readFlowCreditCostFromOverlay",
    "isModelNameMatch", "MODEL_DISPLAY_NAMES",
    `
    let lastObservedFlowPanelInfo = {};
    function durationError(msg) { const e = new Error(msg); e.configurationError = true; return e; }
    ${syncSettingsCode}
    return { syncPageVideoSettings };
    `
  );

  let durationApplyCalls = 0;
  const api = sandboxFn(
    documentMock,
    {},
    function KeyboardEvent(type, init) { return { type, ...(init || {}) }; },
    function PointerEvent(type, init) { return { type, ...(init || {}) }; },
    function MouseEvent(type, init) { return { type, ...(init || {}) }; },
    async () => {},
    () => true,
    () => summaryBtn,
    async () => {
      durationApplyCalls++;
      if (resetResOnDurationChange && resGroupObj) {
        // Simulate Flow Angular panel resetting resolution back to 720p after duration slider changes
        resGroupObj.toggles[1].querySelector("button").click();
      }
    },
    async () => false,
    () => null,
    () => "Omni 1.2",
    () => 15,
    () => true,
    { omni_1_2_flash: "Omni 1.2" }
  );

  return {
    api,
    getCurrentRes: () => currentRes,
    getDurationApplyCalls: () => durationApplyCalls,
  };
}

(async () => {
  // Case 1: Mixed batch switching 720p -> 360p -> 360p -> 720p using exact Flow DOM
  const h1 = buildFlowTestHarness({ resolutionAriaLabel: "视频分辨率" });
  await h1.api.syncPageVideoSettings({
    resolution: "VIDEO_RESOLUTION_720P",
    aspectRatio: "ASPECT_RATIO_9_16",
    videoModel: "omni_1_2_flash",
    footageType: "VIDEO_FRAMES",
    count: 1,
    duration: 5,
  });
  assert.strictEqual(h1.getCurrentRes(), "720p", "第1句应保持 720p");

  await h1.api.syncPageVideoSettings({
    resolution: "VIDEO_RESOLUTION_360P",
    aspectRatio: "ASPECT_RATIO_9_16",
    videoModel: "omni_1_2_flash",
    footageType: "VIDEO_FRAMES",
    count: 1,
    duration: 5,
  });
  assert.strictEqual(h1.getCurrentRes(), "360p", "第2句应精准切换为 360p");

  await h1.api.syncPageVideoSettings({
    resolution: "VIDEO_RESOLUTION_720P",
    aspectRatio: "ASPECT_RATIO_9_16",
    videoModel: "omni_1_2_flash",
    footageType: "VIDEO_FRAMES",
    count: 1,
    duration: 5,
  });
  assert.strictEqual(h1.getCurrentRes(), "720p", "第3句应能切回 720p");

  // Case 2: Flow resets resolution to 720p after duration change -> post-duration check MUST restore 360p!
  const h2 = buildFlowTestHarness({ resolutionAriaLabel: "视频分辨率", resetResOnDurationChange: true });
  await h2.api.syncPageVideoSettings({
    resolution: "VIDEO_RESOLUTION_360P",
    aspectRatio: "ASPECT_RATIO_9_16",
    videoModel: "omni_1_2_flash",
    footageType: "VIDEO_FRAMES",
    count: 1,
    duration: 6,
  });
  assert.strictEqual(h2.getDurationApplyCalls(), 1);
  assert.strictEqual(h2.getCurrentRes(), "360p", "时长调整重置分辨率后，复核逻辑必须自动切回 360p");

  // Case 3: Unlabeled / foreign-language fallback (no aria-label; matched strictly by 360p/720p .toggle-text)
  const h3 = buildFlowTestHarness({ resolutionAriaLabel: "" });
  await h3.api.syncPageVideoSettings({
    resolution: "VIDEO_RESOLUTION_360P",
    aspectRatio: "ASPECT_RATIO_9_16",
    videoModel: "omni_1_2_flash",
    footageType: "VIDEO_FRAMES",
    count: 1,
    duration: 5,
  });
  assert.strictEqual(h3.getCurrentRes(), "360p", "无中文 aria-label 时也必须通过 .toggle-text 精准切到 360p");

  // Case 4: Model without resolution toggle skips gracefully
  const h4 = buildFlowTestHarness({ includeResolution: false });
  await h4.api.syncPageVideoSettings({
    resolution: "VIDEO_RESOLUTION_360P",
    aspectRatio: "ASPECT_RATIO_9_16",
    videoModel: "veo_3_1_lite",
    footageType: "VIDEO_FRAMES",
    count: 1,
    duration: 8,
  });

  // Case 5: Verify ui.js has per-task resolution dropdown & mixed-batch guard
  assert.ok(src.includes("const explicitResolutions = new Set()"), "importTaskList 应跟踪独立分辨率集合");
  assert.ok(src.includes('syncDomVal("cfg-resolution", state.settings.resolution)'), "导入后应同步 cfg-resolution 下拉框");
  assert.ok(src.includes("时长后复核分辨率"), "应在时长设置完成后复核分辨率");

  console.log("✅ ALL Flow 360p/720p DOM tests passed (5/5)!");
})().catch(err => {
  console.error("❌ Test failed:", err);
  process.exit(1);
});
