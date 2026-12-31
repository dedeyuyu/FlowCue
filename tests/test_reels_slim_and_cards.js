// Automated tests for FlowCue Batch Reels Real-DOM Slim Mode, External Video Subtitle Alignment, & Card Overlay Injection
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..");
const patchSrc = fs.readFileSync(path.join(ROOT, "services", "reels_flowcue_enhancements.js"), "utf8");

function makeEl(tag, attrs = {}, text = "") {
  const children = [];
  const clsSet = new Set(String(attrs.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: String(tag || "DIV").toUpperCase(),
    id: attrs.id || "",
    className: String(attrs.class || ""),
    textContent: text,
    value: attrs.value ?? "",
    style: {},
    dataset: {},
    children,
    parentElement: null,
    _attrs: { ...attrs },
    _listeners: {},
    classList: {
      add(c) { clsSet.add(c); el.className = Array.from(clsSet).join(" "); },
      remove(c) { clsSet.delete(c); el.className = Array.from(clsSet).join(" "); },
      toggle(c, force) {
        if (force === undefined) {
          if (clsSet.has(c)) clsSet.delete(c);
          else clsSet.add(c);
        } else if (force) clsSet.add(c);
        else clsSet.delete(c);
        el.className = Array.from(clsSet).join(" ");
      },
      contains(c) { return clsSet.has(c); },
    },
    getAttribute(k) {
      if (k === "class") return el.className;
      return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
    },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    appendChild(c) {
      const prev = children[children.length - 1] || null;
      if (prev) {
        prev.nextElementSibling = c;
        c.previousElementSibling = prev;
      }
      children.push(c);
      c.parentElement = this;
      return c;
    },
    replaceChildren(...nodes) {
      children.length = 0;
      for (const n of nodes) this.appendChild(n);
    },
    insertAdjacentElement(pos, node) {
      if (pos === "afterend" && this.parentElement) {
        const siblings = this.parentElement.children;
        const idx = siblings.indexOf(this);
        if (idx >= 0) {
          siblings.splice(idx + 1, 0, node);
          node.parentElement = this.parentElement;
        }
      }
      return node;
    },
    addEventListener(type, fn) {
      this._listeners[type] = this._listeners[type] || [];
      this._listeners[type].push(fn);
    },
    dispatchEvent() {},
    click() {
      (this._listeners.click || []).forEach((fn) => fn({ preventDefault() {}, stopPropagation() {}, target: this }));
    },
    scrollIntoView() { this._scrolledIntoView = true; },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return el;
}

function buildHarness() {
  const store = new Map();
  const body = makeEl("body");
  const head = makeEl("head");
  const byId = new Map();
  const register = (el) => { if (el.id) byId.set(el.id, el); return el; };

  // 1) Real VideoKit .nle-toolbar buttons (matching src/index.html:4212-4235)
  const toolbar = makeEl("div", { class: "nle-toolbar" });
  const toolbarRow = makeEl("div");
  toolbar.appendChild(toolbarRow);
  const btnClear = makeEl("button", { class: "btn btn-secondary", onclick: "reelsClearTasks()" }, "🧹 清空");
  const btnBatchTable = makeEl("button", { class: "btn btn-secondary", onclick: "reelsToggleBatchTable()" }, "📊 批量表格");
  const btnBulkCreate = makeEl("button", { class: "btn btn-secondary", onclick: "window._showBulkCreateModal()" }, "🧩 大量制作");
  const btnAutoEdit = makeEl("button", { class: "btn btn-secondary", onclick: "openAutoEditFromReels()" }, "✂️ 文案拼接");
  const btnTplLib = makeEl("button", { class: "btn btn-secondary", onclick: "openTemplateLibrary()" }, "📂 模板库");
  const btnLoadAutoEdit = makeEl("button", { class: "btn btn-secondary", onclick: "loadAutoEditBatchReelsProject()" }, "加载自动剪辑批量工程");
  const btnMoreTools = makeEl("button", { class: "btn btn-secondary", onclick: "document.getElementById('reels-more-tools-dropdown').classList.toggle('show')" }, "⚙️ 更多工具 ▾");
  [btnClear, btnBatchTable, btnBulkCreate, btnAutoEdit, btnTplLib, btnLoadAutoEdit, btnMoreTools].forEach(b => toolbarRow.appendChild(b));
  toolbar.querySelector = (sel) => {
    if (sel.includes("reelsToggleBatchTable")) return btnBatchTable;
    return null;
  };

  // Top header tabs (visible when user clicks 🧭 导航栏)
  const tabReels = makeEl("button", { "data-tab": "batch-reels", class: "tab" }, "🎬 批量Reels");
  const tabSubtitle = makeEl("button", { "data-tab": "subtitle", class: "tab" }, "字幕对齐");
  const tabSrtTools = makeEl("button", { "data-tab": "srt-tools", class: "tab" }, "SRT工具");
  const tabSettings = makeEl("button", { "data-tab": "settings", class: "tab" }, "设置");

  // 2) #reels-more-tools-dropdown SRT items (must NEVER be hidden)
  const moreReseg = makeEl("div", { class: "reels-dropdown-item" }, "🧠 智能分段");
  const moreAlign = register(makeEl("div", { id: "reels-align-btn-wrap", class: "reels-dropdown-item" }, "🔗 对齐字幕"));

  // 3) Real VideoKit #rbt-table columns (matching src/reels-batch-table.js:1464-1536)
  const colDefs = [
    { cls: "rbt-col-act rbt-grp-base", label: "操作", expectHidden: false },
    { cls: "rbt-col-tpl rbt-grp-base", label: "动态字幕模版", expectHidden: false },
    { cls: "rbt-col-tpl rbt-grp-base", label: "覆层预设", expectHidden: false },
    { cls: "rbt-col-exportname rbt-grp-base", label: "导出命名", expectHidden: false },
    { cls: "rbt-col-hook rbt-grp-video", label: "前置Hook清", expectHidden: true },
    { cls: "rbt-col-bg rbt-grp-video", label: "背景素材📁清", expectHidden: false },
    { cls: "rbt-col-clippool rbt-grp-video", label: "背景片段池清", expectHidden: true },
    { cls: "rbt-col-bgclipsettings rbt-grp-video", label: "背景池剪辑📋清", expectHidden: true },
    { cls: "rbt-col-bgscale rbt-grp-video", label: "背景缩放清", expectHidden: false },
    { cls: "rbt-col-bgdurscale rbt-grp-video", label: "背景时长清", expectHidden: false },
    { cls: "rbt-col-bgvol rbt-grp-video", label: "背景音量倍率清", expectHidden: false },
    { cls: "rbt-col-bgm rbt-grp-video", label: "配乐📁清", expectHidden: false },
    { cls: "rbt-col-contentvideo rbt-grp-cv", label: "内容视频📁清", expectHidden: true },
    { cls: "rbt-col-cvtrim rbt-grp-cv", label: "内容视频-时间段清", expectHidden: true },
    { cls: "rbt-col-cvcrop rbt-grp-cv", label: "内容视频-裁切清", expectHidden: true },
    { cls: "rbt-col-cvblurbg rbt-grp-cv", label: "内容视频-毛玻璃背景清", expectHidden: true },
    { cls: "rbt-col-cvscale rbt-grp-cv", label: "内容视频-缩放清", expectHidden: true },
    { cls: "rbt-col-cvpos rbt-grp-cv", label: "内容视频-位置清", expectHidden: true },
    { cls: "rbt-col-cvvol rbt-grp-cv", label: "内容视频-音量清", expectHidden: true },
    // Subtitle & voice columns — MUST ALL REMAIN 100% VISIBLE!
    { cls: "rbt-col-ai_script rbt-grp-audio", label: "人声-原文案📋清", expectHidden: false },
    { cls: "rbt-col-tts_text rbt-grp-audio", label: "人声-配音文案📋清", expectHidden: false },
    { cls: "rbt-col-txtcontent rbt-grp-audio", label: "人声-断行文案📋清", expectHidden: false },
    { cls: "rbt-col-tts_voice rbt-grp-audio", label: "人声-配音音色📋清", expectHidden: false },
    { cls: "rbt-col-srt rbt-grp-audio", label: "人声-SRT字幕📁清", expectHidden: false },
    { cls: "rbt-col-audio rbt-grp-audio", label: "人声-音频文件📁清", expectHidden: false },
    { cls: "rbt-col-voicevol rbt-grp-audio", label: "人声-音频音量清", expectHidden: false },
    { cls: "rbt-col-audiodurscale rbt-grp-audio", label: "人声-音频变速清", expectHidden: false },
  ];
  const ths = colDefs.map((d) => makeEl("th", { class: d.cls }, d.label));
  const row1Tds = colDefs.map((d) => makeEl("td", { class: d.cls }, `v_${d.label}`));
  const tr1 = makeEl("tr", { class: "rbt-row" });
  row1Tds.forEach((td) => tr1.appendChild(td));
  const table = register(makeEl("table", { id: "rbt-table" }));
  table.querySelectorAll = (sel) => {
    if (sel === "thead tr th") return ths;
    if (sel === "tbody tr") return [tr1];
    return [];
  };

  // 4) Batch Table toolbar controls: unused vs subtitle alignment controls
  const rbtBulkBtn = register(makeEl("button", { id: "rbt-bulk-create-btn" }, "🧩 大量制作"));
  const rbtAlignSource = register(makeEl("select", { id: "rbt-align-source", value: "audio" }));
  const rbtAlignAllBtn = register(makeEl("button", { id: "rbt-align-all-btn" }, "一键对齐字幕"));
  const rbtContainer = register(makeEl("div", { id: "reels-batch-table-container" }));
  rbtContainer.style.display = "none";

  // Batch settings "内容视频" subgroup row (should hide in slim mode) vs "人声" subgroup (must stay visible)
  const batchSettingsGroup = makeEl("div", { class: "rbt-actions rbt-group-batch-settings" });
  const voiceSub = makeEl("span", { class: "rbt-batch-subgroup" }, "人声");
  const voiceBtn = makeEl("button", { id: "rbt-apply-batch-scale" }, "应用人声");
  const cvBreak = makeEl("span", { class: "rbt-batch-rowbreak" });
  const cvSub = makeEl("span", { class: "rbt-batch-subgroup" }, "内容视频");
  const cvBgBtn = register(makeEl("button", { id: "rbt-batch-bg-to-cv" }, "背景用于内容视频"));
  const cvApplyBtn = register(makeEl("button", { id: "rbt-apply-batch-cv" }, "应用内容视频"));
  [voiceSub, voiceBtn, cvBreak, cvSub, cvBgBtn, cvApplyBtn].forEach(n => batchSettingsGroup.appendChild(n));

  // Right inspector (#inspector-tab-background): Section 1 (keep) vs clippool & Section 2 Content Video (hide)
  const bgInspector = register(makeEl("div", { id: "inspector-tab-background" }));
  const clippoolBox = register(makeEl("div", { id: "reels-bg-clippool-container" }, "片段池自动拼接背景"));
  const cvDetails = makeEl("details");
  const cvSummary = makeEl("summary", {}, "2. 内容视频设置");
  const cvPathInput = register(makeEl("input", { id: "reels-cv-path-ui" }));
  cvDetails.appendChild(cvSummary);
  cvDetails.appendChild(cvPathInput);
  cvDetails.querySelector = (sel) => (sel === "summary" ? cvSummary : (sel === "#reels-cv-path-ui" ? cvPathInput : null));
  bgInspector.querySelectorAll = (sel) => {
    if (sel === "details") return [cvDetails];
    return [];
  };

  let styleEl = null;
  let quickBtnCreated = null;
  const doc = {
    readyState: "complete",
    body,
    head,
    documentElement: body,
    createElement: (t) => {
      const el = makeEl(t);
      return el;
    },
    createDocumentFragment: () => makeEl("fragment"),
    getElementById: (id) => {
      if (id === "flowcue-slim-mode-style") return styleEl;
      if (id === "flowcue-quick-align-subtitles-btn") return quickBtnCreated;
      return byId.get(id) || null;
    },
    querySelector: (sel) => {
      if (sel === ".nle-toolbar") return toolbar;
      if (sel.includes("th.rbt-col-txtcontent")) return ths[colDefs.findIndex(d => d.cls.includes("rbt-col-txtcontent"))];
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel.includes(".nle-toolbar button")) {
        const list = [...toolbarRow.children, tabReels, tabSubtitle, tabSrtTools, tabSettings];
        return list;
      }
      if (sel.includes("#reels-more-tools-dropdown")) return [moreReseg, moreAlign];
      if (sel.includes(".rbt-group-batch-settings .rbt-batch-subgroup")) return [voiceSub, cvSub];
      return [];
    },
    addEventListener() {},
  };
  const origHeadAppend = head.appendChild.bind(head);
  head.appendChild = (node) => {
    if (node.id === "flowcue-slim-mode-style") styleEl = node;
    return origHeadAppend(node);
  };
  const origAfterEnd = btnBatchTable.insertAdjacentElement.bind(btnBatchTable);
  btnBatchTable.insertAdjacentElement = (pos, node) => {
    if (node.id === "flowcue-quick-align-subtitles-btn") quickBtnCreated = node;
    return origAfterEnd(pos, node);
  };

  // External dragged video task: has bgPath/videoPath, NO audioPath, NO srtPath
  const externalVideoTask = {
    id: "ext_1",
    fileName: "Timeline 363.mov",
    bgPath: "D:\\videos\\Timeline 363.mov",
    videoPath: "D:\\videos\\Timeline 363.mov",
    audioPath: "",
    srtPath: "",
    aligned: false,
    duration: 62.3,
    overlays: [
      { id: "user_ov_1", type: "textcard", start: 0, end: 10, title_text: "User Custom Layer" },
    ],
  };

  let batchTableToggled = 0;
  const toasts = [];
  const windowObj = {
    __FLOWCUE_CTRL_PORT__: 0,
    __FLOWCUE_CTRL_TOKEN__: "",
    _reelsState: { tasks: [externalVideoTask], selectedIdx: 0 },
    reelsToggleBatchTable() {
      batchTableToggled++;
      rbtContainer.style.display = "block";
    },
    addEventListener() {},
    document: doc,
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    Storage: function Storage() {},
    Event: function Event(name) { this.type = name; },
    HTMLInputElement: { prototype: {} },
    HTMLTextAreaElement: { prototype: {} },
    MutationObserver: function MutationObserver() { this.observe = () => {}; },
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
  };
  windowObj.Storage.prototype = { setItem() {} };
  windowObj.window = windowObj;

  const sandbox = {
    window: windowObj,
    document: doc,
    localStorage: windowObj.localStorage,
    Storage: windowObj.Storage,
    Event: windowObj.Event,
    MutationObserver: windowObj.MutationObserver,
    showToast: (msg, type) => toasts.push({ msg, type }),
    console: { log() {}, warn() {}, error() {} },
    setTimeout: windowObj.setTimeout,
    clearTimeout: windowObj.clearTimeout,
    setInterval: windowObj.setInterval,
    clearInterval: windowObj.clearInterval,
    JSON, Math, Date, Set, Map, Array, Object, String, Number, Boolean, RegExp, Promise, encodeURIComponent,
  };
  vm.createContext(sandbox);
  vm.runInContext(patchSrc, sandbox, { filename: "reels_flowcue_enhancements.js" });

  return {
    windowObj, body, styleEl: () => styleEl, quickBtn: () => quickBtnCreated,
    btnClear, btnBatchTable, btnBulkCreate, btnAutoEdit, btnTplLib, btnLoadAutoEdit, btnMoreTools,
    tabReels, tabSubtitle, tabSrtTools, tabSettings, moreReseg, moreAlign,
    colDefs, ths, row1Tds, rbtBulkBtn, rbtAlignSource, rbtAlignAllBtn, rbtContainer,
    voiceSub, voiceBtn, cvSub, cvBgBtn, cvApplyBtn, clippoolBox, cvDetails,
    externalVideoTask, toasts, getBatchTableToggled: () => batchTableToggled,
  };
}

function runTests() {
  const h = buildHarness();
  const hooks = h.windowObj.__flowcueTestHooks;
  assert(hooks && typeof hooks.applyReelsSlimMode === "function", "applyReelsSlimMode hook must exist");
  assert(typeof hooks.autoSelectAlignSourceForExternalVideos === "function", "autoSelectAlignSourceForExternalVideos hook must exist");
  assert(typeof hooks.openQuickSubtitleAlignWorkflow === "function", "openQuickSubtitleAlignWorkflow hook must exist");
  assert(typeof hooks.injectReelsCardOverlaysIntoTask === "function", "injectReelsCardOverlaysIntoTask hook must exist");

  // 1) Real-DOM Slim Mode ON by default:
  //    - Injects real CSS stylesheet targeting .nle-toolbar buttons & #rbt-table .rbt-col-*
  //    - Hides 大量制作 / 文案拼接 / 模板库 / 加载自动剪辑批量工程
  //    - Preserves 清空 / 批量表格 / 识别/核对字幕 / 更多工具 / 字幕对齐 / SRT工具 / 设置
  assert.strictEqual(h.windowObj.flowcueGetSlimMode(), true);
  assert(h.body.classList.contains("flowcue-slim-mode"), "body must carry flowcue-slim-mode class");
  const cssText = h.styleEl()?.textContent || "";
  assert(cssText.includes(".rbt-col-hook"), "Slim CSS must target .rbt-col-hook");
  assert(cssText.includes(".rbt-col-contentvideo"), "Slim CSS must target .rbt-col-contentvideo");
  assert(!cssText.includes(".rbt-col-txtcontent"), "Slim CSS must NEVER hide .rbt-col-txtcontent");
  assert(!cssText.includes(".rbt-col-srt"), "Slim CSS must NEVER hide .rbt-col-srt");
  assert(!cssText.includes(".rbt-col-audio"), "Slim CSS must NEVER hide .rbt-col-audio");

  assert.strictEqual(h.btnBulkCreate.style.display, "none", "🧩 大量制作 must be hidden");
  assert.strictEqual(h.btnAutoEdit.style.display, "none", "✂️ 文案拼接 must be hidden");
  assert.strictEqual(h.btnTplLib.style.display, "none", "📂 模板库 must be hidden");
  assert.strictEqual(h.btnLoadAutoEdit.style.display, "none", "加载自动剪辑批量工程 must be hidden");
  assert.notStrictEqual(h.btnClear.style.display, "none", "🧹 清空 must stay visible");
  assert.notStrictEqual(h.btnBatchTable.style.display, "none", "📊 批量表格 must stay visible");
  assert.notStrictEqual(h.btnMoreTools.style.display, "none", "⚙️ 更多工具 must stay visible");
  assert.notStrictEqual(h.tabSubtitle.style.display, "none", "字幕对齐 tab must stay visible");
  assert.notStrictEqual(h.moreAlign.style.display, "none", "更多工具 -> 对齐字幕 must stay visible");
  assert(h.quickBtn(), "🎙️ 识别/核对字幕 quick button must be mounted next to 批量表格");
  assert.notStrictEqual(h.quickBtn().style.display, "none", "🎙️ 识别/核对字幕 button must stay visible");

  // Batch Table toolbar & inspector checks
  assert.strictEqual(h.rbtBulkBtn.style.display, "none", "Batch table 大量制作 must be hidden");
  assert.strictEqual(h.cvSub.style.display, "none", "内容视频 batch subgroup must be hidden");
  assert.strictEqual(h.cvBgBtn.style.display, "none", "背景用于内容视频 must be hidden");
  assert.strictEqual(h.cvApplyBtn.style.display, "none", "应用内容视频 must be hidden");
  assert.notStrictEqual(h.voiceSub.style.display, "none", "人声 batch subgroup must stay visible");
  assert.notStrictEqual(h.voiceBtn.style.display, "none", "应用人声 must stay visible");
  assert.strictEqual(h.clippoolBox.style.display, "none", "Inspector clippool must be hidden");
  assert.strictEqual(h.cvDetails.style.display, "none", "Inspector 2. 内容视频设置 must be hidden");

  // Batch Table columns: 前置Hook / 背景片段池 / 背景池剪辑 / 内容视频* hidden; 人声-断行文案 / 人声-SRT字幕 / 人声-音频文件 visible!
  h.colDefs.forEach((def, idx) => {
    if (def.expectHidden) {
      assert.strictEqual(h.ths[idx].style.display, "none", `Column header ${def.label} (${def.cls}) must be hidden`);
      assert.strictEqual(h.row1Tds[idx].style.display, "none", `Column cell ${def.label} (${def.cls}) must be hidden`);
    } else {
      assert.notStrictEqual(h.ths[idx].style.display, "none", `Column header ${def.label} (${def.cls}) must stay VISIBLE`);
      assert.notStrictEqual(h.row1Tds[idx].style.display, "none", `Column cell ${def.label} (${def.cls}) must stay VISIBLE`);
    }
  });
  console.log("PASS - JS Test 1: Real-DOM Slim mode hides 大量制作/文案拼接/模板库/前置Hook/内容视频* & strictly preserves 人声-断行文案/SRT/对齐");

  // 2) Toggling Slim mode OFF restores hidden elements cleanly & toggling ON re-hides
  h.windowObj.flowcueSetSlimMode(false);
  assert.strictEqual(h.body.classList.contains("flowcue-slim-mode"), false);
  assert.strictEqual(h.btnBulkCreate.style.display, "");
  assert.strictEqual(h.cvDetails.style.display, "");
  const hookIdx = h.colDefs.findIndex(d => d.cls.includes("rbt-col-hook"));
  const cvIdx = h.colDefs.findIndex(d => d.cls.includes("rbt-col-contentvideo"));
  assert.strictEqual(h.ths[hookIdx].style.display, "");
  assert.strictEqual(h.row1Tds[cvIdx].style.display, "");
  h.windowObj.flowcueSetSlimMode(true);
  assert.strictEqual(h.ths[hookIdx].style.display, "none");
  assert.strictEqual(h.row1Tds[cvIdx].style.display, "none");
  console.log("PASS - JS Test 2: Slim mode toggle cleanly restores and re-hides");

  // 3) External dragged video subtitle recognition / alignment guard:
  //    When rbt-align-source is stuck on "audio" but task is an external video (bgPath only, no audioPath),
  //    autoSelectAlignSourceForExternalVideos & quick button automatically switch to "video" and open Batch Table!
  assert.strictEqual(h.rbtAlignSource.value, "audio");
  h.quickBtn().click();
  assert.strictEqual(h.getBatchTableToggled(), 1, "Clicking 🎙️ 识别/核对字幕 must open Batch Table");
  assert.strictEqual(h.rbtAlignSource.value, "video", "External video with empty audioPath must auto-switch align source to 'video'");
  assert.strictEqual(h.windowObj.localStorage.getItem("rbt_align_source"), "video");
  const txtThIdx = h.colDefs.findIndex(d => d.cls.includes("rbt-col-txtcontent"));
  assert.strictEqual(h.ths[txtThIdx]._scrolledIntoView, true, "Must scroll Batch Table to 人声-断行文案 column");
  console.log("PASS - JS Test 3: External dragged video auto-switches align source to 'video' & jumps to 人声-断行文案");

  // 4) Transparent PNG Title Card (0 -> 6.5s) & Phone Card (30 -> 62.3s) injection + deduplication
  const added1 = hooks.injectReelsCardOverlaysIntoTask(h.externalVideoTask, [
    { _flowcueCardKind: "title_card", label: "🏷️ 标题卡片", filePath: "D:\\cards\\01_title_card.png", startTime: 0, endTime: 6.5 },
    { _flowcueCardKind: "phone_card", label: "📞 电话卡片(VIP)", filePath: "D:\\phone\\VIP.png", startTime: 30, endTime: 0 },
  ]);
  assert.strictEqual(added1, 2);
  assert.strictEqual(h.externalVideoTask.overlays.length, 3);
  const titleOv = h.externalVideoTask.overlays.find((o) => o._flowcueCardKind === "title_card");
  const phoneOv = h.externalVideoTask.overlays.find((o) => o._flowcueCardKind === "phone_card");
  assert(titleOv && titleOv.type === "image" && titleOv.start === 0 && titleOv.end === 6.5);
  assert(phoneOv && phoneOv.type === "image" && phoneOv.start === 30 && phoneOv.end === 62.3);
  console.log("PASS - JS Test 4: Transparent PNG Title & Phone card overlays inject with exact timing & dedup");

  // 5) One-Click Auto-Configure: subtitle preset + card injection + opening subtitle trim (word-level straddle) + idempotent re-run + undo restore
  h.windowObj.localStorage.setItem("reels_style_presets", JSON.stringify({ "小溪-黑框男": { fontSize: 54 }, "苏兰-神父": { fontSize: 48 } }));
  let inspectorSyncedStyle = null;
  h.windowObj._resolveSubtitleStyleForTask = (t) => (t && t._subtitlePreset ? { preset: t._subtitlePreset } : null);
  h.windowObj._writeStyleToUI = (st) => { inspectorSyncedStyle = st; };
  h.externalVideoTask.segments = [
    { index: 0, start: 0.0, end: 3.1, text: "Dios nunca te", words: [{ word: "Dios", start: 0.1, end: 1.0 }, { word: "nunca", start: 1.1, end: 2.0 }, { word: "te", start: 2.1, end: 3.0 }] },
    { index: 1, start: 3.1, end: 5.9, text: "abandona hoy", words: [{ word: "abandona", start: 3.2, end: 4.8 }, { word: "hoy", start: 4.9, end: 5.85 }] },
    { index: 2, start: 5.9, end: 9.2, text: "amigo escucha esto", words: [{ word: "amigo", start: 5.95, end: 6.18 }, { word: "escucha", start: 6.35, end: 7.5 }, { word: "esto", start: 7.6, end: 9.1 }] },
    { index: 3, start: 9.3, end: 14.0, text: "Sigue adelante siempre", words: [] },
  ];

  const ctx = hooks.getAutoConfigureContext();
  assert.strictEqual(ctx.ok, true);
  assert(ctx.subtitlePresets.includes("小溪-黑框男"), "Context must list custom subtitle presets");
  assert.strictEqual(ctx.tasks.length, 1);
  assert.strictEqual(ctx.tasks[0].segments.length, 4);

  const applyRes = hooks.applyAutoConfigurePlans([
    {
      taskIndex: 0,
      taskId: "ext_1",
      videoPath: h.externalVideoTask.videoPath,
      subtitlePreset: "小溪-黑框男",
      trimSubtitleBeforeSec: 6.2,
      overlays: [
        { _flowcueCardKind: "title_card", label: "🏷️ 标题卡片(小溪-黑框男)", filePath: "D:\\titles\\2026-12-14\\小溪-黑框男.png", startTime: 0, endTime: 6.2 },
        { _flowcueCardKind: "phone_card", label: "📞 电话卡片(小溪-黑框男)", filePath: "D:\\phones\\小溪-黑框男.png", startTime: 30, endTime: 0 },
      ],
    },
  ]);
  assert.strictEqual(applyRes.ok, true);
  assert.strictEqual(applyRes.updatedTasks, 1);
  assert.strictEqual(applyRes.subtitlePresetsApplied, 1);
  assert.strictEqual(applyRes.totalCardsInjected, 2);
  assert.strictEqual(applyRes.totalSubtitlesRemoved, 2);
  assert.strictEqual(applyRes.totalSubtitlesTrimmed, 1);
  assert.strictEqual(h.externalVideoTask._subtitlePreset, "小溪-黑框男");
  assert.deepStrictEqual(inspectorSyncedStyle, { preset: "小溪-黑框男" });
  // Segments 0 & 1 removed; segment 2 trimmed to keep only words after 6.2s ("escucha esto"); segment 3 untouched
  assert.strictEqual(h.externalVideoTask.segments.length, 2);
  assert.strictEqual(h.externalVideoTask.segments[0].text, "escucha esto");
  assert(h.externalVideoTask.segments[0].start >= 6.2);
  assert.strictEqual(h.externalVideoTask.segments[1].text, "Sigue adelante siempre");

  // Idempotent re-run with a shorter cutoff (3.2s) MUST recompute from backed-up original segments
  const ctx2 = hooks.getAutoConfigureContext();
  assert.strictEqual(ctx2.tasks[0].segments.length, 4, "Context must expose original untrimmed segments for idempotent re-run");
  const trimRes2 = hooks.trimLeadingSubtitlesForTask(h.externalVideoTask, 3.2);
  assert.strictEqual(trimRes2.removedCount, 1);
  assert.strictEqual(h.externalVideoTask.segments.length, 3);

  // Restore all trimmed subtitles -> 100% back to original 4 segments
  const restoreRes = hooks.restoreAllTrimmedSubtitles();
  assert.strictEqual(restoreRes.restoredTasks, 1);
  assert.strictEqual(h.externalVideoTask.segments.length, 4);
  assert.strictEqual(h.externalVideoTask.segments[0].text, "Dios nunca te");
  console.log("PASS - JS Test 5: One-click Auto-Configure applies preset, injects cards, word-trims 0~Xs subtitles idempotently & restores cleanly");

  // 6) Real VideoKit ReelsOverlay.createImageOverlay + toFileUrl + overlayProxy.overlayMgr sync + ReelsStyleEngine full-style presets (reels_subtitle_presets) + legacy card auto-repair
  const hiddenPresetInput = makeEl("input", { id: "reels-preset-select", value: "" });
  const triggerSpan = makeEl("span", {}, "-- 改全部样式 --");
  const triggerDiv = makeEl("div", { id: "reels-preset-select-trigger" });
  triggerDiv.appendChild(triggerSpan);
  const origGetById = h.windowObj.document.getElementById;
  h.windowObj.document.getElementById = (id) => {
    if (id === "reels-preset-select") return hiddenPresetInput;
    if (id === "reels-preset-select-trigger") return triggerDiv;
    return origGetById(id);
  };
  const origQuerySel = h.windowObj.document.querySelector;
  h.windowObj.document.querySelector = (sel) => {
    if (sel === "#reels-preset-select-trigger span") return triggerSpan;
    return origQuerySel(sel);
  };

  let previewV2Renders = 0;
  let overlayListRefreshes = 0;
  const liveOverlayMgr = { overlays: [] };
  h.windowObj._reelsState.overlayProxy = { overlayMgr: liveOverlayMgr };
  h.windowObj._reelsState.overlayPanel = { _refreshList() { overlayListRefreshes++; } };
  h.windowObj.ReelsPreviewV2 = { render() { previewV2Renders++; } };
  h.windowObj.electronAPI = {
    toFileUrl(p) {
      const s = String(p || "").replace(/\\/g, "/");
      return "local-media://" + (s.startsWith("/") ? s : "/" + s);
    },
  };
  h.windowObj.ReelsOverlay = {
    createImageOverlay(opts) {
      return { id: "ov_native_" + Math.random().toString(36).slice(2, 6), type: "image", x: 0, y: 0, w: 1080, h: 1920, opacity: 255, scale: 1.0, ...opts };
    },
  };
  // Put full-style subtitle presets ONLY inside VideoKit's real 'reels_subtitle_presets' & ReelsStyleEngine (clear old reels_style_presets)
  h.windowObj.localStorage.removeItem("reels_style_presets");
  const realFullPresets = {
    "郑叶-836作家": { fontsize: 64, color: "#FFE600", bold: true },
    "郑叶-0034神父": { fontsize: 58, color: "#FFFFFF", bold: true },
    "安沐晟-Kelly": { fontsize: 60, color: "#FFDD44", bold: true },
  };
  h.windowObj.localStorage.setItem("reels_subtitle_presets", JSON.stringify({ default: {}, presets: realFullPresets, presetGroups: {} }));
  h.windowObj.ReelsStyleEngine = {
    loadSubtitlePresets() { return { default: {}, presets: realFullPresets, presetGroups: {} }; },
    applySubtitlePreset(name) { return realFullPresets[name] ? { ...realFullPresets[name], _appliedFrom: name } : null; },
  };
  h.windowObj._resolveSubtitleStyleForTask = (t) => (t && t._subtitlePreset ? h.windowObj.ReelsStyleEngine.applySubtitlePreset(t._subtitlePreset) : null);

  // Verify getAutoConfigureContext discovers real VideoKit「T 字幕 → 全样式预设」
  const ctxReal = hooks.getAutoConfigureContext();
  assert(ctxReal.subtitlePresets.includes("郑叶-836作家"), "Must read presets from ReelsStyleEngine / reels_subtitle_presets");
  assert(ctxReal.subtitlePresets.includes("郑叶-0034神父"), "Must read all full-style subtitle presets");
  assert(ctxReal.subtitlePresets.includes("安沐晟-Kelly"), "Must include all user full-style subtitle presets");

  // Apply auto-configure plan -> verify native 1080x1920 overlay schema + local-media URL + live overlayMgr sync + dropdown UI sync!
  const applyReal = hooks.applyAutoConfigurePlans([
    {
      taskIndex: 0,
      taskId: "ext_1",
      videoPath: h.externalVideoTask.videoPath,
      subtitlePreset: "郑叶-836作家",
      trimSubtitleBeforeSec: 0,
      overlays: [
        { _flowcueCardKind: "title_card", label: "🏷️ 标题卡片(郑叶-836作家)", filePath: "D:\\标题卡片\\2026-12-14\\郑叶-836作家.png", startTime: 0, endTime: 5.4 },
        { _flowcueCardKind: "phone_card", label: "📞 电话卡片(郑叶-836作家)", filePath: "D:\\电话卡片\\郑叶-836作家.png", startTime: 30, endTime: 0 },
      ],
    },
  ]);
  assert.strictEqual(applyReal.ok, true);
  assert.strictEqual(applyReal.subtitlePresetsApplied, 1);
  assert.strictEqual(h.externalVideoTask._subtitlePreset, "郑叶-836作家");
  assert.strictEqual(h.externalVideoTask.subtitleStyle.fontsize, 64);
  assert.strictEqual(hiddenPresetInput.value, "郑叶-836作家", "Hidden #reels-preset-select must update");
  assert.strictEqual(triggerSpan.textContent, "郑叶-836作家", "Visible 全样式预设 dropdown text must update");

  const tOv2 = h.externalVideoTask.overlays.find((o) => o._flowcueCardKind === "title_card");
  const pOv2 = h.externalVideoTask.overlays.find((o) => o._flowcueCardKind === "phone_card");
  assert.strictEqual(tOv2.x, 0);
  assert.strictEqual(tOv2.y, 0);
  assert.strictEqual(tOv2.w, 1080);
  assert.strictEqual(tOv2.h, 1920);
  assert.strictEqual(tOv2.opacity, 255);
  assert.strictEqual(tOv2.scale, 1);
  assert.strictEqual(tOv2.above_subtitle, true);
  assert.strictEqual(tOv2.content, "local-media:///D:/标题卡片/2026-12-14/郑叶-836作家.png");
  assert.strictEqual(pOv2.w, 1080);
  assert.strictEqual(pOv2.h, 1920);
  assert.strictEqual(pOv2.opacity, 255);
  assert.strictEqual(pOv2.content, "local-media:///D:/电话卡片/郑叶-836作家.png");
  assert.strictEqual(liveOverlayMgr.overlays.length, h.externalVideoTask.overlays.length, "Must sync _reelsState.overlayProxy.overlayMgr.overlays for live preview!");
  assert(liveOverlayMgr.overlays.some((o) => o._flowcueCardKind === "title_card" && o.w === 1080));
  assert(overlayListRefreshes >= 1, "Must refresh right overlay panel list");
  assert(previewV2Renders >= 1, "Must trigger ReelsPreviewV2.render()");

  // Verify legacy broken cards from v2.0.25/v2.0.26 auto-repair cleanly without re-running auto-configure
  h.externalVideoTask.overlays.push({
    id: "old_broken_title",
    type: "image",
    name: "🏷️ 标题卡片(旧版)",
    content: "file:///D:/%E6%A0%87%E9%A2%98/old.png",
    filePath: "D:\\标题\\old.png",
    x: 50,
    y: 50,
    width: 100,
    height: 100,
    opacity: 1,
    scale: 1,
    start: 0,
    end: 5,
  });
  hooks.repairLegacyFlowcueCardOverlaysInTasks();
  const repaired = h.externalVideoTask.overlays.find((o) => o.id === "old_broken_title");
  assert.strictEqual(repaired.x, 0);
  assert.strictEqual(repaired.y, 0);
  assert.strictEqual(repaired.w, 1080);
  assert.strictEqual(repaired.h, 1920);
  assert.strictEqual(repaired.opacity, 255);
  assert.strictEqual(repaired.content, "local-media:///D:/标题/old.png");
  console.log("PASS - JS Test 6: Native 1080x1920 image overlays, local-media:// URL, live overlayProxy sync, reels_subtitle_presets & legacy auto-repair");

  console.log("\nALL REELS SLIM MODE, SUBTITLE ALIGN, CARD OVERLAY & AUTO-CONFIGURE JS TESTS PASSED.");
}

runTests();
