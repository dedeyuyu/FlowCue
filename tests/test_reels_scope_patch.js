// Tests for Batch Reels subtitle & overlay style scope defaults ('task' = 仅当前任务)
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const ROOT = path.join(__dirname, "..");
const patchSrc = fs.readFileSync(path.join(ROOT, "services", "reels_flowcue_enhancements.js"), "utf8");

function makeMockElement(id, tagName = "DIV", initialValue = "") {
  const listeners = new Map();
  const children = [];
  const el = {
    id,
    tagName: tagName.toUpperCase(),
    value: initialValue,
    checked: false,
    disabled: false,
    textContent: "",
    innerHTML: "",
    style: {},
    dataset: {},
    options: [],
    children,
    parentElement: null,
    nextElementSibling: null,
    classList: { contains: () => false, add: () => {}, remove: () => {} },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    dispatchEvent(ev) {
      for (const fn of listeners.get(ev.type) || []) fn(ev);
    },
    triggerChange() {
      this.dispatchEvent({ type: "change", target: this });
    },
    appendChild(child) {
      child.parentElement = this;
      if (children.length > 0) children[children.length - 1].nextElementSibling = child;
      children.push(child);
      return child;
    },
    insertBefore(newNode, refNode) {
      newNode.parentElement = this;
      const idx = children.indexOf(refNode);
      if (idx >= 0) children.splice(idx, 0, newNode);
      else children.push(newNode);
      return newNode;
    },
    closest() { return null; },
    querySelector(sel) {
      if (sel === "span") return children.find(c => c.tagName === "SPAN") || null;
      return null;
    },
    querySelectorAll() { return []; },
  };
  return el;
}

function buildReelsScopeHarness() {
  const store = new Map();
  const elems = new Map();

  // Build subtitle scope row (<select id="reels-style-scope"> defaulting in original HTML to "folder")
  const subRow = makeMockElement("sub-scope-row", "DIV");
  const subSel = makeMockElement("reels-style-scope", "SELECT", "folder");
  const optTask = { value: "task", defaultSelected: false, textContent: "仅当前任务" };
  const optFolder = { value: "folder", defaultSelected: true, textContent: "当前分组 / 文件夹队列" };
  const optAll = { value: "all", defaultSelected: false, textContent: "全部任务" };
  subSel.options = [optTask, optFolder, optAll];
  const subHint = makeMockElement("sub-scope-hint", "SPAN");
  subHint.textContent = "默认：同一标签分组或文件夹队列内样式一致";
  subRow.appendChild(subSel);
  subRow.appendChild(subHint);
  elems.set("reels-style-scope", subSel);

  // Build overlay group preset section (.rop-group containing #rop-group-preset-select & preview bg row)
  const ropGroup = makeMockElement("rop-group-container", "DIV");
  const presetSelect = makeMockElement("rop-group-preset-select", "SELECT", "preset_A");
  const previewBgRow = makeMockElement("preview-bg-row", "DIV");
  previewBgRow.textContent = "仅预览背景";
  ropGroup.appendChild(presetSelect);
  ropGroup.appendChild(previewBgRow);
  presetSelect.closest = (sel) => (sel === ".rop-group" ? ropGroup : null);
  elems.set("rop-group-preset-select", presetSelect);

  const cbCardAll = makeMockElement("rop-card-apply-all", "INPUT");
  const cbCardSpan = makeMockElement("cb-card-span", "SPAN");
  cbCardAll.nextElementSibling = cbCardSpan;
  const cbScrollAll = makeMockElement("rop-scroll-apply-all", "INPUT");
  const cbScrollSpan = makeMockElement("cb-scroll-span", "SPAN");
  cbScrollAll.nextElementSibling = cbScrollSpan;
  elems.set("rop-card-apply-all", cbCardAll);
  elems.set("rop-scroll-apply-all", cbScrollAll);

  const overlayDom = makeMockElement("rop-root", "DIV");
  overlayDom.querySelector = (sel) => {
    if (sel === "#rop-group-preset-select") return presetSelect;
    if (sel === "#rop-card-apply-all") return cbCardAll;
    if (sel === "#rop-scroll-apply-all") return cbScrollAll;
    return null;
  };

  const t1 = {
    _folderQueueId: "grp1",
    _overlayPresetName: "",
    overlays: [{ id: "ov1", type: "textcard", x: 10, y: 20, title_text: "Title 1" }, { id: "m1", type: "solid_mask", opacity: 80 }],
  };
  const t2 = {
    _folderQueueId: "grp1",
    _overlayPresetName: "",
    overlays: [{ id: "ov2", type: "textcard", x: 0, y: 0, title_text: "Title 2" }, { id: "m2", type: "solid_mask", opacity: 50 }],
  };
  const t3 = {
    _folderQueueId: "grp2",
    _overlayPresetName: "",
    overlays: [{ id: "ov3", type: "textcard", x: 0, y: 0, title_text: "Title 3" }, { id: "m3", type: "solid_mask", opacity: 50 }],
  };

  let createdOvSelect = null;
  let createdOvHint = null;
  let textcardSyncCount = 0;

  class MockOverlayPanel {
    constructor() {
      this.container = overlayDom;
      this.videoCanvas = {
        scopedTask: null,
        overlayMgr: { overlays: t1.overlays },
        getTaskGroupTasks: () => [t1, t2],
        onOverlayChange: () => {},
      };
      this._selectedOv = t1.overlays[0];
    }
    _getStyleApplyScopeTasks() {
      return [t1, t2];
    }
    _applyTextcardStyleToAllTasks(ov) {
      textcardSyncCount++;
      for (const t of this._getStyleApplyScopeTasks()) {
        if (t !== t1 && t.overlays?.[0]) {
          t.overlays[0].x = ov.x;
          t.overlays[0].y = ov.y;
        }
      }
    }
    async _loadOverlayGroupPreset() {
      t1._overlayPresetName = presetSelect.value;
      return true;
    }
    async _applyPresetFromGallery(_data, _mode, name) {
      t1._overlayPresetName = name;
      return true;
    }
  }

  const docClickHandlers = [];
  const doc = {
    readyState: "complete",
    head: { appendChild: () => {} },
    body: { appendChild: () => {} },
    documentElement: { appendChild: () => {} },
    getElementById(id) {
      if (elems.has(id)) return elems.get(id);
      if (id === "flowcue-overlay-scope-row") return ropGroup.children.find(c => c.id === "flowcue-overlay-scope-row") || null;
      if (id === "flowcue-overlay-style-scope") return createdOvSelect;
      if (id === "flowcue-overlay-scope-hint") return createdOvHint;
      return null;
    },
    querySelector(sel) {
      if (sel.startsWith("#")) return this.getElementById(sel.slice(1));
      return null;
    },
    querySelectorAll() { return []; },
    createElement(tag) {
      const el = makeMockElement("", tag);
      // Parse simple innerHTML creation for flowcue-overlay-scope-row
      Object.defineProperty(el, "innerHTML", {
        get() { return this._html || ""; },
        set(v) {
          this._html = v;
          if (String(v).includes("flowcue-overlay-style-scope")) {
            createdOvSelect = makeMockElement("flowcue-overlay-style-scope", "SELECT", "task");
            createdOvHint = makeMockElement("flowcue-overlay-scope-hint", "SPAN");
          }
        },
      });
      return el;
    },
    addEventListener(ev, fn) {
      if (ev === "click") docClickHandlers.push(fn);
    },
    _triggerDocClick(ev) {
      for (const fn of docClickHandlers) fn(ev);
    },
  };

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    document: doc,
    window: null,
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
    },
    Storage: function MockStorage() {},
    MutationObserver: class { observe() {} },
    ReelsOverlayPanel: MockOverlayPanel,
    _reelsState: {
      tasks: [t1, t2, t3],
      selectedIdx: 0,
      lastSubtitleStyleScope: "folder",
      overlayPanel: null,
    },
    _getSubtitleStyleScope() {
      return subSel.value || "folder";
    },
    _getSelectedTask() {
      return sandbox._reelsState.tasks[sandbox._reelsState.selectedIdx];
    },
    _getCurrentReelsGroupTasks() {
      return [t1, t2];
    },
    _applyOverlayGroupPresetToTask(task, name) {
      task._overlayPresetName = name;
    },
    applyRestoredProject(res) {
      // Simulate original VideoKit resetting scope to 'folder' on project restore
      subSel.value = (res?.exportOpts?.subtitleStyleScope) || "folder";
      sandbox._reelsState.lastSubtitleStyleScope = subSel.value;
    },
    _resolveSubtitleStyleForTask: () => null,
    _writeStyleToUI: () => {},
    _renderBatchTable: () => {},
    _batchAutoSave: () => {},
    addEventListener: () => {},
    fetch: () => Promise.resolve({ ok: true }),
  };
  sandbox.window = sandbox;
  sandbox.Storage.prototype.setItem = function (k, v) { return sandbox.localStorage.setItem(k, v); };
  sandbox._reelsState.overlayPanel = new MockOverlayPanel();

  vm.createContext(sandbox);
  vm.runInContext(patchSrc, sandbox);
  // Re-run install after overlayPanel instance exists (simulating MutationObserver pass)
  sandbox.__flowcueTestHooks.installStyleScopeEnhancements();

  return {
    sandbox,
    subSel,
    optTask,
    optFolder,
    subHint,
    cbCardAll,
    getOvSel: () => createdOvSelect,
    getTextcardSyncCount: () => textcardSyncCount,
    tasks: { t1, t2, t3 },
  };
}

(async () => {
  const h = buildReelsScopeHarness();
  const ovSel = h.getOvSel();
  assert.ok(ovSel, "Overlay style scope selector must be injected into ReelsOverlayPanel");

  // 1. Both subtitle scope & overlay scope default strictly to 'task' (仅当前任务)
  assert.strictEqual(h.subSel.value, "task");
  assert.strictEqual(h.optTask.defaultSelected, true);
  assert.strictEqual(h.optFolder.defaultSelected, false);
  assert.strictEqual(h.sandbox._getSubtitleStyleScope(), "task");
  assert.ok(h.subHint.textContent.includes("仅当前任务"));

  // Legacy project restore with no saved user preference still keeps default 'task'
  h.sandbox.applyRestoredProject({ exportOpts: { subtitleStyleScope: "folder" } });
  assert.strictEqual(h.subSel.value, "task");

  // Explicit user switch to 'all' persists across restore
  h.subSel.value = "all";
  h.subSel.triggerChange();
  h.sandbox.applyRestoredProject({ exportOpts: { subtitleStyleScope: "folder" } });
  assert.strictEqual(h.subSel.value, "all");

  // 2. Overlay scope default is 'task' -> preset & transform edits affect ONLY t1
  assert.strictEqual(ovSel.value, "task");
  assert.strictEqual(h.cbCardAll.checked, false);
  const panel = h.sandbox._reelsState.overlayPanel;
  await panel._loadOverlayGroupPreset();
  assert.strictEqual(h.tasks.t1._overlayPresetName, "preset_A");
  assert.strictEqual(h.tasks.t2._overlayPresetName, "");
  assert.strictEqual(h.tasks.t3._overlayPresetName, "");

  h.tasks.t1.overlays[0].x = 77;
  panel.videoCanvas.onOverlayChange(h.tasks.t1.overlays[0]);
  assert.strictEqual(h.tasks.t2.overlays[0].x, 0, "task scope must NOT touch t2");

  // 3. Switch overlay scope to 'folder' -> affects t1 & t2 ONLY (not t3 in grp2), preserving text!
  ovSel.value = "folder";
  ovSel.triggerChange();
  assert.strictEqual(h.cbCardAll.checked, true);
  await panel._applyPresetFromGallery({}, "replace", "preset_Folder");
  assert.strictEqual(h.tasks.t1._overlayPresetName, "preset_Folder");
  assert.strictEqual(h.tasks.t2._overlayPresetName, "preset_Folder");
  assert.strictEqual(h.tasks.t3._overlayPresetName, "", "folder scope must NOT leak into grp2");

  h.tasks.t1.overlays[0].x = 123;
  h.tasks.t1.overlays[1].opacity = 35;
  panel.videoCanvas.onOverlayChange(h.tasks.t1.overlays[0]);
  panel.videoCanvas.onOverlayChange(h.tasks.t1.overlays[1]);
  assert.strictEqual(h.tasks.t2.overlays[0].x, 123);
  assert.strictEqual(h.tasks.t2.overlays[0].title_text, "Title 2", "must preserve sibling text");
  assert.strictEqual(h.tasks.t2.overlays[1].opacity, 35);
  assert.strictEqual(h.tasks.t3.overlays[1].opacity, 50);

  // 4. Switch overlay scope to 'all' -> affects t1, t2, AND t3!
  ovSel.value = "all";
  ovSel.triggerChange();
  assert.strictEqual(h.tasks.t3.overlays[0].x, 123);
  await panel._applyPresetFromGallery({}, "replace", "preset_All");
  assert.strictEqual(h.tasks.t3._overlayPresetName, "preset_All");

  // 5. Quick Review visualReviewCard wrapper & buildDeleteDeferButtonsHtml (fixes ReferenceError regression)
  h.sandbox.visualReviewCard = function (file) {
    return (
      `<article data-review-card="${encodeURIComponent(file.path)}">` +
      `<div class="thumb"></div>` +
      `<div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));border-top:1px solid var(--border-color);">` +
      `<button data-review-status="pass">✓ 合格</button><button data-review-status="usable">△ 勉强</button>` +
      `</div></article>`
    );
  };
  h.sandbox.__flowcueTestHooks.installVisualReviewHooks();
  const samplePath = `D:\\clips\\01_百合-神父\\clip"1'&.mp4`;
  const renderedCard = h.sandbox.visualReviewCard({ path: samplePath });
  assert.ok(renderedCard.includes('data-flowcue-vr-btn="delete"'), "Card must include Delete button");
  assert.ok(renderedCard.includes('data-flowcue-vr-btn="defer"'), "Card must include Defer button");
  assert.ok(renderedCard.includes("🗑️ 删除") && renderedCard.includes("⏸️ 暂缓"));
  assert.ok(!renderedCard.includes("data-review-status=\"pass\""), "Original pass button must be replaced");
  assert.ok(!renderedCard.includes("onclick="), "Buttons must use CSP-safe delegated click instead of inline onclick");

  const calls = [];
  h.sandbox.flowcueVisualReviewDelete = (enc) => calls.push(["delete", decodeURIComponent(enc)]);
  h.sandbox.flowcueVisualReviewDefer = (enc) => calls.push(["defer", decodeURIComponent(enc)]);
  const encSample = encodeURIComponent(samplePath);
  const delBtnMock = { dataset: { flowcueVrBtn: "delete", flowcueEncoded: encSample }, closest: () => delBtnMock };
  const defBtnMock = { dataset: { flowcueVrBtn: "defer", flowcueEncoded: encSample }, closest: () => defBtnMock };
  h.sandbox.document._triggerDocClick({ target: delBtnMock, stopPropagation: () => {} });
  h.sandbox.document._triggerDocClick({ target: defBtnMock, stopPropagation: () => {} });
  assert.deepStrictEqual(calls, [["delete", samplePath], ["defer", samplePath]]);

  console.log("PASS - Batch Reels subtitle/overlay style scope & Quick Review visualReviewCard tests passed.");
})();
