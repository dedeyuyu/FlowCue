// Regression tests for:
// 1. Flow settings overlay auto-reopen after model/footage switch across all 3 models:
//    - Veo 3.1 - Lite [Lower Priority] (0pt free)
//    - Veo 3.1 - Lite (5pt)
//    - Omni 1.2 Flash (3-15s slider)
// 2. findFlowGenerateButton() scoping to .base-prompt-box & rejecting decoy/overlay/plugin buttons
// 3. submitTaskToPage() 3-stage trusted submission escalation:
//    DOM click -> CDP nativeClick (with FlowCue panel pointer-events pass-through) -> CDP nativeKeyPress(Enter) -> Fail-fast
// 4. flow-proxy.js classifyRequest future-proofing for Veo 3.1 Lite / Lower Priority / Omni 1.2 batchexecute payloads
// 5. background.js & content-isolated.js nativeKeyPress wiring

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.resolve(__dirname, "..");
const uiSrc = fs.readFileSync(path.join(root, "extension", "injects", "ui.js"), "utf8");
const proxySrc = fs.readFileSync(path.join(root, "extension", "injects", "flow-proxy.js"), "utf8");
const bgSrc = fs.readFileSync(path.join(root, "extension", "background.js"), "utf8");
const isoSrc = fs.readFileSync(path.join(root, "extension", "content-isolated.js"), "utf8");

function extractFunction(src, fnName) {
  const sig = new RegExp(`(?:async\\s+)?function\\s+${fnName}\\s*\\(`);
  const m = sig.exec(src);
  if (!m) throw new Error(`Function ${fnName} not found`);
  let i = src.indexOf("{", m.index);
  let depth = 0;
  let inStr = null;
  let esc = false;
  for (; i < src.length; i++) {
    const ch = src[i];
    if (inStr) {
      if (esc) { esc = false; continue; }
      if (ch === "\\") { esc = true; continue; }
      if (ch === inStr) inStr = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") { inStr = ch; continue; }
    if (ch === "/" && src[i + 1] === "/") {
      const nl = src.indexOf("\n", i);
      i = nl === -1 ? src.length : nl;
      continue;
    }
    if (ch === "/" && src[i + 1] === "*") {
      const end = src.indexOf("*/", i + 2);
      i = end === -1 ? src.length : end + 1;
      continue;
    }
    if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error(`Unclosed function ${fnName}`);
}

class MiniNode {
  constructor(tag, attrs = {}, text = "") {
    this.tagName = tag.toUpperCase();
    this.attrs = { ...attrs };
    this._text = text;
    this.children = [];
    this.parentElement = null;
    this.isConnected = true;
    this.disabled = attrs.disabled === true || attrs.disabled === "true";
    this.style = { display: "", visibility: "", pointerEvents: "" };
    this._rect = { left: 100, top: 600, width: 40, height: 40, right: 140, bottom: 640 };
    this._clickHandlers = [];
    this.id = attrs.id || "";
    const clsSet = new Set(String(attrs.class || "").split(/\s+/).filter(Boolean));
    this.classList = {
      contains: (c) => clsSet.has(c),
      add: (...cs) => cs.forEach(c => clsSet.add(c)),
      remove: (...cs) => cs.forEach(c => clsSet.delete(c)),
    };
    Object.defineProperty(this, "className", {
      get: () => Array.from(clsSet).join(" "),
      set: (v) => { clsSet.clear(); String(v || "").split(/\s+/).filter(Boolean).forEach(c => clsSet.add(c)); },
    });
  }
  appendChild(c) { c.parentElement = this; this.children.push(c); return c; }
  remove() {
    const markDisconnected = (n) => {
      n.isConnected = false;
      for (const ch of n.children) markDisconnected(ch);
    };
    markDisconnected(this);
    if (this.parentElement) {
      this.parentElement.children = this.parentElement.children.filter(x => x !== this);
      this.parentElement = null;
    }
  }
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map(c => c.textContent).join("");
  }
  set textContent(v) { this._text = String(v || ""); this.children = []; }
  getAttribute(k) { return k in this.attrs ? String(this.attrs[k]) : null; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "disabled") this.disabled = true; }
  hasAttribute(k) { return k in this.attrs; }
  removeAttribute(k) { delete this.attrs[k]; if (k === "disabled") this.disabled = false; }
  getBoundingClientRect() { return { ...this._rect }; }
  scrollIntoView() {}
  focus() {}
  dispatchEvent() { return true; }
  click() { this._clickHandlers.forEach(fn => fn(this)); }
  onClick(fn) { this._clickHandlers.push(fn); }
  cloneNode() {
    const c = new MiniNode(this.tagName, { ...this.attrs, class: this.className }, this._text);
    this.children.forEach(ch => c.appendChild(ch.cloneNode()));
    return c;
  }
  matches(sel) {
    return sel.split(",").some(part => {
      const s = part.trim();
      if (!s) return false;
      const pieces = s.split(/\s+/);
      const leaf = pieces[pieces.length - 1];
      if (!this._matchSimple(leaf)) return false;
      if (pieces.length === 1) return true;
      let cur = this.parentElement;
      for (let idx = pieces.length - 2; idx >= 0; idx--) {
        while (cur && !cur._matchSimple(pieces[idx])) cur = cur.parentElement;
        if (!cur) return false;
        cur = cur.parentElement;
      }
      return true;
    });
  }
  _matchSimple(simple) {
    let rem = simple;
    // Strip :not(...)
    const notMatches = [];
    rem = rem.replace(/:not\(([^)]+)\)/g, (_, inner) => { notMatches.push(inner); return ""; });
    for (const nm of notMatches) {
      if (this._matchSimple(nm)) return false;
    }
    // Check [attr=val] or [attr*=val]
    const attrRe = /\[([^\]=*]+)(?:(\*?=)['"]?([^'"\]]+)['"]?(?:\s*i)?)?\]/g;
    let m;
    while ((m = attrRe.exec(rem)) !== null) {
      const [, attr, op, val] = m;
      const got = this.getAttribute(attr);
      if (!op) { if (got == null) return false; }
      else if (op === "=") { if ((got || "").toLowerCase() !== val.toLowerCase()) return false; }
      else if (op === "*=") { if (!(got || "").toLowerCase().includes(val.toLowerCase())) return false; }
    }
    rem = rem.replace(attrRe, "");
    const idMatch = rem.match(/#([a-zA-Z0-9_-]+)/);
    if (idMatch && this.id !== idMatch[1]) return false;
    rem = rem.replace(/#[a-zA-Z0-9_-]+/g, "");
    const clsMatches = [...rem.matchAll(/\.([a-zA-Z0-9_-]+)/g)].map(x => x[1]);
    for (const c of clsMatches) if (!this.classList.contains(c)) return false;
    rem = rem.replace(/\.[a-zA-Z0-9_-]+/g, "").trim();
    if (rem && rem !== "*" && this.tagName !== rem.toUpperCase()) return false;
    return true;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (cur.matches(sel)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => {
      for (const ch of n.children) {
        if (ch.matches(sel)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

// ── Test 1: background.js & content-isolated.js nativeKeyPress wiring ──
assert.ok(bgSrc.includes('message.action === "nativeKeyPress"'), "background.js must handle nativeKeyPress");
assert.ok(bgSrc.includes("async function dispatchNativeKey("), "background.js must define dispatchNativeKey");
assert.ok(bgSrc.includes("Input.dispatchKeyEvent"), "background.js must use CDP Input.dispatchKeyEvent");
assert.ok(isoSrc.includes('"nativeKeyPress"'), "content-isolated.js must allowlist nativeKeyPress");
assert.ok(uiSrc.includes('"nativeKeyPress"'), "ui.js must include nativeKeyPress in NON_RETRYABLE_ACTIONS");
console.log("ok - Test 1: background.js / content-isolated.js / ui.js nativeKeyPress wiring verified");

// ── Test 2: flow-proxy.js classifyRequest recognizes new batchexecute payloads across all 3 models ──
{
  const classifyFn = extractFunction(proxySrc, "classifyRequest");
  const ctx = {};
  vm.runInNewContext(`${classifyFn}; this.classifyRequest = classifyRequest;`, ctx);
  const { classifyRequest } = ctx;

  // Classic eb1hJf
  assert.strictEqual(classifyRequest("https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=eb1hJf", "").generate, true);
  // New RPC id carrying veo_3_1_lite_low_priority + VIDEO_FRAMES
  assert.strictEqual(
    classifyRequest(
      "https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=NewRpc1",
      'f.req=[[["NewRpc1","{\\"model\\":\\"veo-3.1-lite-no-watermark-public\\",\\"mode\\":\\"VIDEO_FRAMES\\"}"]]]'
    ).generate,
    true
  );
  // New RPC id carrying veo_3_1_lite (5pt)
  assert.strictEqual(
    classifyRequest(
      "https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=NewRpc2",
      'f.req=[[["NewRpc2","{\\"model\\":\\"veo_3_1_lite\\",\\"aspect\\":\\"ASPECT_RATIO_9_16\\"}"]]]'
    ).generate,
    true
  );
  // New RPC id carrying omni_1_2_flash
  assert.strictEqual(
    classifyRequest(
      "https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=NewRpc3",
      'f.req=[[["NewRpc3","{\\"model\\":\\"omni_1_2_flash\\"}"]]]'
    ).generate,
    true
  );
  // Polling WuwhI must remain generate=false, status=true
  const wuwhi = classifyRequest(
    "https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=WuwhI&source-path=%2Fproject%2F123",
    "veo_3_1_lite"
  );
  assert.strictEqual(wuwhi.generate, false);
  assert.strictEqual(wuwhi.status, true);
  console.log("ok - Test 2: flow-proxy.js classifyRequest detects all 3 models & ignores WuwhI polling");
}

// ── Test 3: findFlowGenerateButton() scopes to .base-prompt-box & ignores decoy arrow_forward buttons ──
{
  const findBtnFn = extractFunction(uiSrc, "findFlowGenerateButton");
  const rootEl = new MiniNode("body");

  // Decoy arrow_forward button earlier in DOM (e.g. carousel or top nav)
  const decoyBtn = new MiniNode("button", { class: "nav-btn" });
  decoyBtn._rect = { left: 20, top: 80, width: 32, height: 32 };
  decoyBtn.appendChild(new MiniNode("mat-icon", { class: "google-symbols" }, "arrow_forward"));
  rootEl.appendChild(decoyBtn);

  // Decoy generate-icon-button inside FlowCue overlay
  const fcOverlay = new MiniNode("div", { id: "flow-batch-overlay" });
  const fcDecoy = new MiniNode("button", { class: "generate-icon-button" });
  fcDecoy.appendChild(new MiniNode("mat-icon", { class: "google-symbols" }, "arrow_forward"));
  fcOverlay.appendChild(fcDecoy);
  rootEl.appendChild(fcOverlay);

  // Real .base-prompt-box containing ProseMirror editor and flow-generate-icon-button
  const basePromptBox = new MiniNode("div", { class: "base-prompt-box compact" });
  const rEditor = new MiniNode("flow-rich-text-editor");
  const pm = new MiniNode("div", { class: "ProseMirror", contenteditable: "true" }, "hola");
  rEditor.appendChild(pm);
  basePromptBox.appendChild(rEditor);
  const submitControls = new MiniNode("div", { class: "submit-controls" });
  const genHost = new MiniNode("flow-generate-icon-button");
  const realGenBtn = new MiniNode("button", { class: "mdc-icon-button generate-icon-button", type: "submit", "aria-label": "开始生成" });
  realGenBtn._rect = { left: 900, top: 720, width: 40, height: 40 };
  realGenBtn.appendChild(new MiniNode("mat-icon", { class: "google-symbols" }, "arrow_forward"));
  genHost.appendChild(realGenBtn);
  submitControls.appendChild(genHost);
  basePromptBox.appendChild(submitControls);
  rootEl.appendChild(basePromptBox);

  const doc = {
    querySelector: (s) => rootEl.querySelector(s),
    querySelectorAll: (s) => rootEl.querySelectorAll(s),
  };
  const ctx = {
    document: doc,
    getComputedStyle: () => ({ visibility: "visible", display: "inline-flex" }),
  };
  vm.runInNewContext(`${findBtnFn}; this.findFlowGenerateButton = findFlowGenerateButton;`, ctx);
  const found = ctx.findFlowGenerateButton();
  assert.strictEqual(found, realGenBtn, "findFlowGenerateButton must return real generate button inside .base-prompt-box");
  console.log("ok - Test 3: findFlowGenerateButton() locks onto .base-prompt-box & rejects decoy/overlay buttons");
}

// ── Test 4: syncPageVideoSettings() auto-reopens overlay after 视频类型 click detaches it (Veo Lite Low Priority + 5pt + Omni 1.2) ──
(async () => {
  const fnNames = [
    "normalizeDuration",
    "durationError",
    "readFlowCreditCostFromOverlay",
    "readDescribedByTooltipText",
    "detectInsufficientCreditsWarning",
    "findFlowDurationSlider",
    "findDurationGroup",
    "applyFlowDurationSlider",
    "applyDurationSetting",
    "isModelNameMatch",
    "findModelTriggerButtonInOverlay",
    "readModelTriggerText",
    "findOpenModelMenuEntries",
    "clickElementWithCdpFallback",
    "switchModelInPanel",
    "syncPageVideoSettings",
  ];
  const code = `let lastObservedFlowPanelInfo = { modelText: "", creditCost: null, hasDurationControl: null, fixedDurationSec: null, ts: 0 };\n` + fnNames.map(n => extractFunction(uiSrc, n)).join("\n\n");

  async function runOverlayReopenScenario(modelId, modelDisplay, modeType, targetSec) {
    const body = new MiniNode("body");
    const settingsBtn = new MiniNode("button", { class: "settings-trigger-button" }, `视频 · 720p · 4秒 · x1`);
    body.appendChild(settingsBtn);

    let currentModel = modelDisplay;
    let currentFootage = "素材";
    let selectedDuration = 4;
    let openCount = 0;
    let activeOverlayPane = null;

    function mountOverlay() {
      if (activeOverlayPane) activeOverlayPane.remove();
      openCount++;
      const pane = new MiniNode("div", { class: "cdk-overlay-pane" });
      const panel = new MiniNode("flow-prompt-box-settings", { class: "settings-content-overlay" });
      pane.appendChild(panel);

      // Mode toggle (视频 checked)
      const tMode = new MiniNode("flow-toggles", { "aria-label": "模式" });
      const mVid = new MiniNode("mat-button-toggle", { class: "mat-button-toggle-checked" });
      mVid.appendChild(new MiniNode("button", { class: "mat-button-toggle-button", "aria-checked": "true" }, "视频"));
      tMode.appendChild(mVid);
      panel.appendChild(tMode);

      // Footage toggle (帧 vs 素材) — clicking 帧 detaches/closes overlay to simulate real Angular CDK rebuild!
      const tFoot = new MiniNode("flow-toggles", { "aria-label": "视频类型" });
      const fFrame = new MiniNode("mat-button-toggle", { class: currentFootage === "帧" ? "mat-button-toggle-checked" : "" });
      const fFrameBtn = new MiniNode("button", { class: "mat-button-toggle-button", "aria-checked": currentFootage === "帧" ? "true" : "false" }, "帧");
      fFrameBtn.onClick(() => {
        currentFootage = "帧";
        // Simulate CDK overlay detaching immediately on footage switch!
        pane.remove();
        activeOverlayPane = null;
      });
      fFrame.appendChild(fFrameBtn);
      tFoot.appendChild(fFrame);
      panel.appendChild(tFoot);

      // Aspect 9:16
      const tAsp = new MiniNode("flow-toggles", { "aria-label": "宽高比" });
      const a916 = new MiniNode("mat-button-toggle", { class: "mat-button-toggle-checked" });
      a916.appendChild(new MiniNode("button", { class: "mat-button-toggle-button", "aria-checked": "true" }, "9:16"));
      tAsp.appendChild(a916);
      panel.appendChild(tAsp);

      // Outputs x1
      const tOut = new MiniNode("flow-toggles", { "aria-label": "输出数量" });
      const ox1 = new MiniNode("mat-button-toggle", { class: "mat-button-toggle-checked" });
      ox1.appendChild(new MiniNode("button", { class: "mat-button-toggle-button", "aria-checked": "true" }, "x1"));
      tOut.appendChild(ox1);
      panel.appendChild(tOut);

      if (modeType === "fixed_no_dur") {
        // Non-Ultra Veo 3.1 - Lite: NO duration toggle / NO slider; fixed 8s & 10 credits label!
        const costHost = new MiniNode("flow-credit-cost-label", { class: "settings-credit-cost" });
        costHost.appendChild(new MiniNode("span", { class: "credit-cost-label" }, "生成将消耗 10 个点数"));
        panel.appendChild(costHost);
      } else if (modeType === "discrete") {
        const tDur = new MiniNode("flow-toggles", { "aria-label": "时长" });
        for (const s of [4, 6, 8]) {
          const isSel = selectedDuration === s;
          const opt = new MiniNode("mat-button-toggle", { class: isSel ? "mat-button-toggle-checked" : "" });
          const label = modelId === "veo_3_1_lite_ultra" ? `${s}秒 (5 积分)` : `${s}秒`;
          const b = new MiniNode("button", { class: "mat-button-toggle-button", "aria-checked": isSel ? "true" : "false" }, label);
          b.onClick(() => {
            selectedDuration = s;
            tDur.querySelectorAll("mat-button-toggle").forEach(x => {
              x.classList.remove("mat-button-toggle-checked");
              x.querySelector("button")?.setAttribute("aria-checked", "false");
            });
            opt.classList.add("mat-button-toggle-checked");
            b.setAttribute("aria-checked", "true");
          });
          opt.appendChild(b);
          tDur.appendChild(opt);
        }
        panel.appendChild(tDur);
        const costHost = new MiniNode("flow-credit-cost-label", { class: "settings-credit-cost" });
        costHost.appendChild(new MiniNode("span", { class: "credit-cost-label" }, modelId === "veo_3_1_lite_ultra" ? "生成将消耗 5 个点数" : "免费"));
        panel.appendChild(costHost);
      } else {
        // Omni 1.2 slider 3..15s (index 0..12)
        const host = new MiniNode("flow-duration-slider");
        const valLbl = new MiniNode("span", { class: "duration-slider-value" }, `${selectedDuration} 秒`);
        const inp = new MiniNode("input", { type: "range", min: "0", max: "12", step: "1", "aria-valuenow": String(selectedDuration - 3) });
        inp.value = String(selectedDuration - 3);
        inp.dispatchEvent = (ev) => {
          if (ev.type === "input" || ev.type === "change") {
            const idx = Number(inp.value);
            selectedDuration = idx + 3;
            inp.setAttribute("aria-valuenow", String(idx));
            valLbl.textContent = `${selectedDuration} 秒`;
          }
          return true;
        };
        host.appendChild(valLbl);
        host.appendChild(inp);
        panel.appendChild(host);
      }

      body.appendChild(pane);
      activeOverlayPane = pane;
    }

    settingsBtn.onClick(() => mountOverlay());

    const doc = {
      body,
      activeElement: body,
      querySelector: (s) => body.querySelector(s),
      querySelectorAll: (s) => body.querySelectorAll(s),
      getElementById: () => null,
      dispatchEvent: () => true,
    };
    const ctx = {
      document: doc,
      window: {},
      console: { log: () => {}, warn: () => {}, error: () => {} },
      Event: class Event { constructor(t) { this.type = t; } },
      InputEvent: class InputEvent { constructor(t) { this.type = t; } },
      MouseEvent: class MouseEvent { constructor(t) { this.type = t; } },
      KeyboardEvent: class KeyboardEvent { constructor(t) { this.type = t; } },
      PointerEvent: class PointerEvent { constructor(t) { this.type = t; } },
      HTMLInputElement: { prototype: {} },
      isStopRequested: false,
      delay: () => Promise.resolve(),
      fcIsVisible: (el) => !!(el && el.isConnected),
      findFlowSettingsTriggerButton: () => settingsBtn,
      MODEL_DISPLAY_NAMES: {
        omni_1_2_flash: "Omni 1.2 Flash",
        veo_3_1_lite: "Veo 3.1 - Lite",
        veo_3_1_lite_ultra: "Veo 3.1 - Lite",
        veo_3_1_lite_low_priority: "Veo 3.1 - Lite [Lower Priority]",
      },
    };
    vm.runInNewContext(`${code}\nthis.syncPageVideoSettings = syncPageVideoSettings;\nthis.getObservedInfo = () => lastObservedFlowPanelInfo;`, ctx);
    // Attach current model button inside mountOverlay if not present — mountOverlay already called on click, so patch switchModelInPanel for footage-detach test
    ctx.switchModelInPanel = async () => false;
    await ctx.syncPageVideoSettings({
      resolution: "VIDEO_RESOLUTION_720P",
      aspectRatio: "ASPECT_RATIO_9_16",
      videoModel: modelId,
      footageType: "VIDEO_FRAMES",
      count: 1,
      duration: targetSec,
    });
    assert.strictEqual(currentFootage, "帧", `${modelId}: footage must switch to 帧`);
    if (modeType === "fixed_no_dur") {
      const obs = ctx.getObservedInfo();
      assert.strictEqual(obs.hasDurationControl, false, "Non-Ultra Veo 3.1 Lite must be detected as fixed-duration (no controls)");
      assert.strictEqual(obs.creditCost, 10, "Non-Ultra Veo 3.1 Lite must observe live 10-credit cost");
    } else {
      assert.strictEqual(selectedDuration, targetSec, `${modelId}: duration must reach ${targetSec}s after overlay auto-reopen`);
    }
    assert.ok(openCount >= 2, `${modelId}: overlay must auto-reopen after detaching on footage switch (openCount=${openCount})`);
  }

  await runOverlayReopenScenario("veo_3_1_lite_low_priority", "Veo 3.1 - Lite [Lower Priority]", "discrete", 8);
  await runOverlayReopenScenario("veo_3_1_lite_ultra", "Veo 3.1 - Lite", "discrete", 8);
  await runOverlayReopenScenario("veo_3_1_lite", "Veo 3.1 - Lite", "fixed_no_dur", 8);
  await runOverlayReopenScenario("omni_1_2_flash", "Omni 1.2 Flash", "slider", 10);

  // ── Test 4B: Real switchModelInPanel() when switching Omni 1.2 -> Non-Ultra Veo 3.1 - Lite DETACHES overlay & replaces settingsBtn! ──
  {
    const body = new MiniNode("body");
    const overlayContainer = new MiniNode("div", { class: "cdk-overlay-container" });
    body.appendChild(overlayContainer);

    let currentModel = "Omni 1.2 Flash";
    let settingsBtn = new MiniNode("button", { class: "settings-trigger-button", "aria-label": "设置触发器" }, "视频 · 720p · 5 秒 crop_9_16 x1");
    body.appendChild(settingsBtn);

    let activeBackdrop = null;
    let activePanelPane = null;
    let activeMenuPane = null;
    let closeCount = 0;

    function closePanel() {
      if (activePanelPane) { activePanelPane.remove(); activePanelPane = null; closeCount++; }
      if (activeBackdrop) { activeBackdrop.remove(); activeBackdrop = null; }
      if (activeMenuPane) { activeMenuPane.remove(); activeMenuPane = null; }
    }

    function openModelMenu() {
      if (activeMenuPane) activeMenuPane.remove();
      const pane = new MiniNode("div", { id: "cdk-overlay-13", class: "cdk-overlay-pane" });
      const menuPanel = new MiniNode("div", { role: "menu", class: "mat-mdc-menu-panel flow-menu-panel flow-model-picker-panel" });
      const content = new MiniNode("div", { class: "mat-mdc-menu-content" });
      for (const lbl of ["Omni 1.2 Flash", "Veo 3.1 - Lite"]) {
        const mi = new MiniNode("flow-menu-item", { class: currentModel === lbl ? "selected" : "" });
        const b = new MiniNode("button", { role: "menuitem", class: "mat-mdc-menu-item mat-mdc-menu-trigger flow-internal-menu-item" });
        const sp = new MiniNode("span", { class: "label" }, lbl);
        b.appendChild(sp);
        b.onClick(() => {
          currentModel = lbl;
          // Simulate real Angular Flow: choosing model closes BOTH the menu AND the settings overlay, AND replaces settingsBtn!
          closePanel();
          settingsBtn.remove();
          settingsBtn = new MiniNode("button", { class: "settings-trigger-button", "aria-label": "设置触发器" }, "视频 · 720p · 8 秒 crop_9_16 x1");
          settingsBtn.onClick(() => openSettingsOverlay());
          body.appendChild(settingsBtn);
        });
        mi.appendChild(b);
        content.appendChild(mi);
      }
      menuPanel.appendChild(content);
      pane.appendChild(menuPanel);
      overlayContainer.appendChild(pane);
      activeMenuPane = pane;
    }

    function openSettingsOverlay() {
      closePanel();
      const bd = new MiniNode("div", { class: "cdk-overlay-backdrop" });
      bd.onClick(() => closePanel());
      overlayContainer.appendChild(bd);
      activeBackdrop = bd;

      const pane = new MiniNode("div", { class: "cdk-overlay-pane" });
      const panel = new MiniNode("flow-prompt-box-settings", { class: "settings-content-overlay" });
      // 模式/视频类型/宽高比/输出数量
      const mkToggle = (aria, txt) => {
        const g = new MiniNode("flow-toggles", { "aria-label": aria });
        const t = new MiniNode("mat-button-toggle", { class: "mat-button-toggle-checked" });
        t.appendChild(new MiniNode("button", { class: "mat-button-toggle-button", "aria-checked": "true" }, txt));
        g.appendChild(t);
        panel.appendChild(g);
      };
      mkToggle("模式", "视频");
      mkToggle("视频类型", "帧");
      mkToggle("宽高比", "9:16");
      const mBtn = new MiniNode("button", { "aria-label": "选择模型系列", class: "mat-mdc-menu-trigger" });
      mBtn.appendChild(new MiniNode("span", { class: "model-select-trigger-content" }, `${currentModel} arrow_drop_down`));
      mBtn.onClick(() => openModelMenu());
      panel.appendChild(mBtn);
      mkToggle("输出数量", "x1");
      const costHost = new MiniNode("flow-credit-cost-label", { class: "settings-credit-cost" });
      costHost.appendChild(new MiniNode("span", { class: "credit-cost-label" }, currentModel === "Veo 3.1 - Lite" ? "生成将消耗 10 个点数" : "生成将消耗 15 个点数"));
      panel.appendChild(costHost);

      pane.appendChild(panel);
      overlayContainer.appendChild(pane);
      activePanelPane = pane;
    }
    settingsBtn.onClick(() => openSettingsOverlay());

    const doc = {
      body,
      activeElement: body,
      querySelector: (s) => body.querySelector(s),
      querySelectorAll: (s) => body.querySelectorAll(s),
      getElementById: () => null,
      dispatchEvent: () => true,
    };
    const ctx = {
      document: doc,
      window: {},
      console: { log: () => {}, warn: () => {}, error: () => {} },
      Event: class Event { constructor(t) { this.type = t; } },
      InputEvent: class InputEvent { constructor(t) { this.type = t; } },
      MouseEvent: class MouseEvent { constructor(t) { this.type = t; } },
      KeyboardEvent: class KeyboardEvent { constructor(t) { this.type = t; } },
      PointerEvent: class PointerEvent { constructor(t) { this.type = t; } },
      HTMLInputElement: { prototype: {} },
      isStopRequested: false,
      delay: () => Promise.resolve(),
      fcIsVisible: (el) => !!(el && el.isConnected),
      findFlowSettingsTriggerButton: () => body.querySelector("button.settings-trigger-button"),
      MODEL_DISPLAY_NAMES: {
        omni_1_2_flash: "Omni 1.2 Flash",
        veo_3_1_lite: "Veo 3.1 - Lite",
        veo_3_1_lite_ultra: "Veo 3.1 - Lite",
        veo_3_1_lite_low_priority: "Veo 3.1 - Lite [Lower Priority]",
      },
    };
    vm.runInNewContext(`${code}\nthis.syncPageVideoSettings = syncPageVideoSettings;\nthis.getObservedInfo = () => lastObservedFlowPanelInfo;`, ctx);
    await ctx.syncPageVideoSettings({
      resolution: "VIDEO_RESOLUTION_720P",
      aspectRatio: "ASPECT_RATIO_9_16",
      videoModel: "veo_3_1_lite",
      footageType: "VIDEO_FRAMES",
      count: 1,
      duration: 8,
    });
    assert.strictEqual(currentModel, "Veo 3.1 - Lite", "Must switch from Omni 1.2 Flash to Veo 3.1 - Lite even when overlay detaches!");
    assert.strictEqual(activePanelPane, null, "Settings overlay must be cleanly closed via backdrop/fresh trigger after sync!");
    assert.strictEqual(ctx.getObservedInfo().creditCost, 10, "Live credit cost 10 must be observed");
    assert.strictEqual(ctx.getObservedInfo().hasDurationControl, false, "Fixed-8s Non-Ultra mode must be observed");
    assert.strictEqual(ctx.getObservedInfo().fixedDurationSec, 8);
    assert.ok(closeCount >= 2);
  }
  console.log("ok - Test 4: syncPageVideoSettings handles detached model switch, Non-Ultra fixed-8s 10pt Lite, Ultra 5pt Lite, Lower Priority & Omni 1.2");

  // ── Test 5: submitTaskToPage 3-stage trusted submission escalation (Stage 2 nativeClick + panel pass-through, Stage 3 Enter, Fail-Fast) ──
  const submitFn = extractFunction(uiSrc, "submitTaskToPage");
  const findBtnFn = extractFunction(uiSrc, "findFlowGenerateButton");
  const placeCaretFn = extractFunction(uiSrc, "placeCaretAtEditorEnd");

  async function runSubmitScenario({ domClickSucceeds = false, nativeClickSucceeds = false, enterSucceeds = false }) {
    const body = new MiniNode("body");
    const fcPanel = new MiniNode("div", { id: "flow-batch-overlay" });
    fcPanel.style.pointerEvents = "auto";
    body.appendChild(fcPanel);

    const box = new MiniNode("div", { class: "base-prompt-box compact" });
    const edHost = new MiniNode("flow-rich-text-editor");
    const editor = new MiniNode("div", { class: "ProseMirror", contenteditable: "true" }, "");
    edHost.appendChild(editor);
    box.appendChild(edHost);

    const sc = new MiniNode("div", { class: "submit-controls" });
    const gh = new MiniNode("flow-generate-icon-button");
    const genBtn = new MiniNode("button", { class: "generate-icon-button", type: "submit", "aria-label": "开始生成" });
    genBtn._rect = { left: 880, top: 700, width: 40, height: 40 };
    genBtn.appendChild(new MiniNode("mat-icon", { class: "google-symbols" }, "arrow_forward"));
    gh.appendChild(genBtn);
    sc.appendChild(gh);
    box.appendChild(sc);
    body.appendChild(box);

    let domClickCount = 0;
    let panelPointerEventsDuringNativeClick = null;
    const extCalls = [];
    const paramsObj = {
      image: null,
      referenceImages: null,
      endImage: null,
      lineText: "Test prompt text for Veo 3.1 Lite Lower Priority",
      presetBefore: "",
      presetAfter: "",
      footageType: "VIDEO_FRAMES",
      count: 1,
      duration: 8,
      rowIndex: 0,
      lineIndex: 0,
      resolution: "VIDEO_RESOLUTION_720P",
      aspectRatio: "ASPECT_RATIO_9_16",
      videoModel: "veo_3_1_lite_low_priority",
    };

    genBtn.onClick(() => {
      domClickCount++;
      if (domClickSucceeds) paramsObj.generateRequestSent = true;
    });

    const doc = {
      querySelector: (s) => body.querySelector(s),
      querySelectorAll: (s) => body.querySelectorAll(s),
      getElementById: (id) => id === "flow-batch-overlay" ? fcPanel : null,
      createElement: (t) => new MiniNode(t),
      elementFromPoint: () => genBtn,
      execCommand: () => false,
      dispatchEvent: () => true,
    };

    const state = {
      isSuspended: false,
      settings: { resolution: "VIDEO_RESOLUTION_720P", aspectRatio: "ASPECT_RATIO_9_16", videoModel: "veo_3_1_lite_low_priority", footageType: "VIDEO_FRAMES", defaultCount: 1 },
      tasks: [{ mediaBindings: [], downloadIds: [], videoUrls: [] }],
      activeTasksQueue: [],
    };

    const ctx = {
      document: doc,
      window: {},
      crypto: { randomUUID: () => "sub-uuid-1" },
      console: { log: () => {}, warn: () => {}, error: () => {} },
      Event: class Event { constructor(t) { this.type = t; } },
      InputEvent: class InputEvent { constructor(t) { this.type = t; } },
      MouseEvent: class MouseEvent { constructor(t) { this.type = t; } },
      KeyboardEvent: class KeyboardEvent { constructor(t) { this.type = t; } },
      PointerEvent: class PointerEvent { constructor(t) { this.type = t; } },
      getComputedStyle: () => ({ visibility: "visible", display: "inline-flex" }),
      isStopRequested: false,
      state,
      delay: () => Promise.resolve(),
      Date: { now: (() => { let t = 1000; return () => { t += 400; return t; }; })() },
      clearFlowPromptBox: async () => {},
      syncPageVideoSettings: async () => {},
      cleanupPageOverlays: async () => {},
      setSafeHTML: (el, html) => { el.textContent = ""; },
      resolveDownloadPath: () => "Flow/test/1.mp4",
      getStorageKey: () => "proj-1",
      saveState: async () => {},
      snapshotCurrentDomMedia: () => {},
      isFlowCurrentlyGenerating: () => false,
      detectInsufficientCreditsWarning: () => false,
      lastObservedFlowPanelInfo: { modelText: "", creditCost: null, hasDurationControl: null, fixedDurationSec: null, ts: 0 },
      sendToExtension: async (action, data) => {
        extCalls.push({ action, data });
        if (action === "nativeClick") {
          panelPointerEventsDuringNativeClick = fcPanel.style.pointerEvents;
          if (nativeClickSucceeds) paramsObj.generateRequestSent = true;
          return { ok: true };
        }
        if (action === "nativeKeyPress") {
          if (enterSucceeds) editor.textContent = ""; // Flow clears prompt box on Enter submit
          return { ok: true };
        }
        return { ok: true };
      },
    };
    vm.runInNewContext(`${findBtnFn}\n${placeCaretFn}\n${submitFn}\nthis.submitTaskToPage = submitTaskToPage;`, ctx);

    let err = null;
    try {
      await ctx.submitTaskToPage(paramsObj);
    } catch (e) {
      err = e;
    }
    return { err, domClickCount, extCalls, panelPointerEventsDuringNativeClick, panelPointerEventsAfter: fcPanel.style.pointerEvents };
  }

  // Case A: Stage 1 DOM click ignored -> Stage 2 CDP nativeClick succeeds & sets panel pointer-events=none during click!
  const resA = await runSubmitScenario({ domClickSucceeds: false, nativeClickSucceeds: true, enterSucceeds: false });
  assert.strictEqual(resA.err, null, `Case A should succeed via CDP nativeClick, got ${resA.err}`);
  assert.strictEqual(resA.domClickCount, 1, "Stage 1 DOM click runs once");
  assert.strictEqual(resA.extCalls.filter(c => c.action === "nativeClick").length, 1, "Stage 2 CDP nativeClick must fire once");
  assert.strictEqual(resA.extCalls.filter(c => c.action === "nativeKeyPress").length, 0, "Stage 3 Enter must NOT run after Stage 2 succeeds");
  assert.strictEqual(resA.panelPointerEventsDuringNativeClick, "none", "FlowCue panel must pass through pointer events during CDP nativeClick");
  assert.strictEqual(resA.panelPointerEventsAfter, "auto", "FlowCue panel pointer-events must be restored in finally");

  // Case B: Stage 1 + Stage 2 ignored -> Stage 3 CDP Enter clears editor -> succeeds!
  const resB = await runSubmitScenario({ domClickSucceeds: false, nativeClickSucceeds: false, enterSucceeds: true });
  assert.strictEqual(resB.err, null, `Case B should succeed via Stage 3 Enter, got ${resB.err}`);
  assert.strictEqual(resB.extCalls.filter(c => c.action === "nativeClick").length, 1);
  assert.strictEqual(resB.extCalls.filter(c => c.action === "nativeKeyPress").length, 1);

  // Case C: All 3 stages ignored -> fails fast instead of hanging 300s!
  const resC = await runSubmitScenario({ domClickSucceeds: false, nativeClickSucceeds: false, enterSucceeds: false });
  assert.ok(resC.err && /未触发 Flow 生成请求/.test(resC.err.message), `Case C must fail fast with diagnostic error, got ${resC.err}`);

  console.log("ok - Test 5: submitTaskToPage 3-stage trusted submission (DOM -> CDP nativeClick -> CDP Enter -> fail-fast) verified");

  // ── Test 6: readPointsFromDom() ignores settings-content-overlay credit cost label ("生成将消耗 10 个点数") & detectInsufficientCreditsWarning() reads aria-describedby ──
  {
    const parseCreditFn = extractFunction(uiSrc, "parseCreditNumber");
    const readPtsFn = extractFunction(uiSrc, "readPointsFromDom");
    const readTipFn = extractFunction(uiSrc, "readDescribedByTooltipText");
    const detectWarnFn = extractFunction(uiSrc, "detectInsufficientCreditsWarning");

    const body = new MiniNode("body");
    const pane = new MiniNode("div", { class: "cdk-overlay-pane" });
    const sett = new MiniNode("flow-prompt-box-settings", { class: "settings-content-overlay" });
    const costLbl = new MiniNode("flow-credit-cost-label", { class: "settings-credit-cost" });
    costLbl.appendChild(new MiniNode("span", { class: "credit-cost-label" }, "生成将消耗 10 个点数"));
    sett.appendChild(costLbl);
    pane.appendChild(sett);
    body.appendChild(pane);

    const pBox = new MiniNode("div", { class: "base-prompt-box compact" });
    const gh = new MiniNode("flow-generate-icon-button", { "aria-describedby": "cdk-tip-credits" });
    const gb = new MiniNode("button", { class: "generate-icon-button mat-mdc-button-disabled", disabled: "true", "aria-label": "开始生成" });
    gh.appendChild(gb);
    pBox.appendChild(gh);
    body.appendChild(pBox);

    const tipEl = new MiniNode("div", { id: "cdk-tip-credits" }, "点数不足，无法生成此视频");
    body.appendChild(tipEl);

    const doc = {
      querySelector: (s) => body.querySelector(s),
      querySelectorAll: (s) => body.querySelectorAll(s),
      getElementById: (id) => id === "cdk-tip-credits" ? tipEl : null,
    };
    const ctx = {
      document: doc,
      isVidsPage: () => false,
      findFlowGenerateButton: () => gb,
      fcIsVisible: () => true,
    };
    vm.runInNewContext(`${parseCreditFn}\n${readPtsFn}\n${readTipFn}\n${detectWarnFn}\nthis.readPointsFromDom = readPointsFromDom;\nthis.detectInsufficientCreditsWarning = detectInsufficientCreditsWarning;`, ctx);
    assert.strictEqual(ctx.readPointsFromDom(), null, "readPointsFromDom must NEVER mistake settings credit-cost label (10) for account balance!");
    assert.strictEqual(ctx.detectInsufficientCreditsWarning(), true, "detectInsufficientCreditsWarning must detect aria-describedby credit shortfall tooltip");
    console.log("ok - Test 6: readPointsFromDom ignores settings cost label & detectInsufficientCreditsWarning reads aria-describedby");
  }

  console.log("\nALL FLOW SEND & DURATION FIX TESTS PASSED.");
})().catch(err => {
  console.error(err);
  process.exit(1);
});
