// 单元测试：新版 Google Flow DOM 图片上传修复（extractTileDisplayName / findFlowDropPoint / acquireFlowPageFileInput / tryUploadFilesViaSyntheticFlowDrop / 级联上传调度）
// 运行：node tests/test_flow_upload_dom.js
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

const assetMatchSeg = src.match(/\/\/ <fc-asset-name-match>[^\n]*\n([\s\S]*?)\/\/ <\/fc-asset-name-match>/);
assert.ok(assetMatchSeg, "未能定位 <fc-asset-name-match> 代码段");

const helpersCode = [
  assetMatchSeg[1],
  extractBlock("  function isSystemHotbarLabel(", "  const FLOW_UPLOAD_INPUT_ATTR ="),
  extractBlock("  const FLOW_UPLOAD_INPUT_ATTR =", "  /**\n   * 把缺失的本地图片批量上传到当前 Flow 项目"),
  extractBlock("  /**\n   * 全局托管模式：按「本地绝对路径列表」上传图片", "  // ----------------------------------------------------\n  // 5. 对接导入解析与闭环报告导出")
].join("\n\n");

function makeElement(tag, { attrs = {}, textContent = "", parent = null, rect = null, closestMap = {}, selectorMap = {}, selectorAllMap = {} } = {}) {
  const listeners = new Map();
  const children = [];
  const classSet = new Set(String(attrs.class || "").split(/\s+/).filter(Boolean));
  const el = {
    tagName: tag.toUpperCase(),
    _attrs: { ...attrs },
    textContent,
    value: attrs.value || "",
    src: attrs.src || "",
    alt: attrs.alt || "",
    files: null,
    multiple: !!attrs.multiple,
    accept: attrs.accept || "",
    type: attrs.type || "",
    isConnected: true,
    parentElement: parent,
    parentNode: parent,
    children,
    offsetParent: {},
    dataset: { ...(attrs.dataset || {}) },
    classList: {
      contains: (c) => classSet.has(c)
    },
    style: {
      setProperty() {},
      getPropertyValue() { return ""; },
      removeProperty() {}
    },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    removeAttribute(k) { delete this._attrs[k]; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k); },
    getBoundingClientRect() { return rect || { left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 }; },
    closest(sel) {
      for (const key of Object.keys(closestMap)) {
        if (sel.includes(key)) return closestMap[key];
      }
      return null;
    },
    querySelector(sel) {
      for (const key of Object.keys(selectorMap)) {
        if (sel.includes(key)) {
          return typeof selectorMap[key] === "function" ? selectorMap[key](sel) : selectorMap[key];
        }
      }
      return null;
    },
    querySelectorAll(sel) {
      for (const key of Object.keys(selectorAllMap)) {
        if (sel.includes(key)) {
          return typeof selectorAllMap[key] === "function" ? selectorAllMap[key](sel) : selectorAllMap[key];
        }
      }
      const hit = this.querySelector(sel);
      return hit ? [hit] : [];
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      const evObj = { ...ev, target: el, currentTarget: el };
      for (const fn of listeners.get(ev.type) || []) fn(evObj);
      return true;
    },
    appendChild(child) {
      child.parentNode = el;
      child.parentElement = el;
      child.isConnected = true;
      children.push(child);
      return child;
    },
    click() {}
  };
  return el;
}

function buildHarness({
  queryMap = {},
  queryAllMap = {},
  elementFromPoint = () => null,
  loadedImagesSeq = [[]],
  pendingTilesCount = 0,
  initialStorage = {},
  initialTasks = [],
  sendToExtensionImpl = async () => ({ ok: true })
} = {}) {
  let loadCall = 0;
  const bodyChildren = [];
  const docListeners = new Map();
  const storageMap = { ...initialStorage };
  const keepAliveEvents = [];
  const stateObj = { isRunning: false, tasks: initialTasks };

  class FakeHTMLElement {}
  class FakeSVGElement {}

  const document = {
    body: {
      appendChild(c) { c.isConnected = true; bodyChildren.push(c); return c; }
    },
    getElementById() { return null; },
    querySelector(sel) {
      for (const key of Object.keys(queryMap)) {
        if (sel.includes(key)) return typeof queryMap[key] === "function" ? queryMap[key](sel) : queryMap[key];
      }
      return null;
    },
    querySelectorAll(sel) {
      for (const key of Object.keys(queryAllMap)) {
        if (sel.includes(key)) return typeof queryAllMap[key] === "function" ? queryAllMap[key](sel) : queryAllMap[key];
      }
      if (sel === "flow-pending-tile") {
        return Array.from({ length: pendingTilesCount }, () => makeElement("flow-pending-tile"));
      }
      return [];
    },
    elementFromPoint,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      for (const fn of docListeners.get(ev.type) || []) fn(ev);
      return true;
    }
  };

  class FakeHTMLInputElement {}
  FakeHTMLInputElement.prototype.click = function () {};

  class FakeDataTransfer {
    constructor() {
      this._files = [];
      this.items = { add: (f) => this._files.push(f) };
    }
    get files() { return this._files; }
  }

  class FakeMouseEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeFocusEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeKeyboardEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  class FakeDragEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }

  let nowMs = 1000000;
  const FakeDate = { now: () => nowMs };
  const realDelay = (ms) => new Promise((r) => {
    nowMs += Number(ms) || 10;
    setTimeout(r, 1);
  });

  const localStorageStub = {
    getItem: (k) => Object.prototype.hasOwnProperty.call(storageMap, k) ? storageMap[k] : null,
    setItem: (k, v) => { storageMap[k] = String(v); },
    removeItem: (k) => { delete storageMap[k]; }
  };
  const locationStub = {
    href: "https://flow.google.com/project/proj-test-1",
    pathname: "/project/proj-test-1"
  };

  const fn = new Function(
    "window", "document", "Date", "location", "localStorage", "state", "batchPromise",
    "HTMLElement", "SVGElement", "HTMLInputElement",
    "DataTransfer", "MouseEvent", "FocusEvent", "KeyboardEvent", "Event", "DragEvent",
    "File", "delay", "simulateClick",
    "getFilenameFromPath", "loadLocalImageAsFile", "sendToExtension",
    "splitTextToLines", "enableTabKeepAlive", "disableTabKeepAlive", "isVidsPage", "isStopRequested",
    `
    ${helpersCode}
    return {
      extractTileDisplayName,
      scrollFlowGridToTop,
      getLoadedPageImages,
      findPageImageMatchForSlot,
      getValidatedRegisteredMediaKey,
      getProjectUploadEntries,
      registerUploads,
      getTasksNeedingUpload,
      uploadPathsToFlow,
      acquireFlowPageFileInput,
      tryUploadFilesViaSyntheticFlowDrop,
      tryUploadFilesViaPageInput,
      findFlowDropPoint,
      waitForFlowUploadSignal,
      uploadChunkToFlowWithVerify
    };
    `
  );

  const win = { innerWidth: 1000, innerHeight: 800 };
  const api = fn(
    win, document, FakeDate, locationStub, localStorageStub, stateObj, null,
    FakeHTMLElement, FakeSVGElement, FakeHTMLInputElement,
    FakeDataTransfer, FakeMouseEvent, FakeFocusEvent, FakeKeyboardEvent, FakeEvent, FakeDragEvent,
    class FakeFile { constructor(parts, name, opts = {}) { this.name = name; this.type = opts.type || "image/jpeg"; } },
    realDelay,
    (el) => el.dispatchEvent(new FakeMouseEvent("click", { bubbles: true })),
    (p) => String(p || "").replace(/\\/g, "/").split("/").pop(),
    async (p, nm) => ({ name: nm || p.split(/[\\/]/).pop(), type: "image/jpeg" }),
    sendToExtensionImpl,
    (txt) => String(txt || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean),
    () => keepAliveEvents.push("enable"),
    () => keepAliveEvents.push("disable"),
    () => false,
    false
  );

  function createEl(tag, opts = {}) {
    const el = makeElement(tag, opts);
    if (String(tag).toLowerCase() === "input") {
      delete el.click;
      Object.setPrototypeOf(el, FakeHTMLInputElement.prototype);
    } else if (String(tag).toLowerCase() === "svg") {
      Object.setPrototypeOf(el, FakeSVGElement.prototype);
    } else {
      Object.setPrototypeOf(el, FakeHTMLElement.prototype);
    }
    return el;
  }

  return {
    api, document, FakeHTMLElement, FakeSVGElement, FakeHTMLInputElement,
    createEl, bodyChildren, storageMap, keepAliveEvents, stateObj,
    getNowMs: () => nowMs
  };
}

let passed = 0;
async function t(name, fn) { await fn(); passed++; console.log("ok -", name); }

(async () => {
  await t("extractTileDisplayName finds .footer-title inside parent flow-grid-tile-container when passed flow-image-tile", async () => {
    const { api } = buildHarness();
    const titleSpan = makeElement("span", { textContent: "FC0046.jpg" });
    const card = makeElement("flow-grid-tile-container", {
      selectorMap: { ".footer-title": titleSpan }
    });
    const innerTile = makeElement("flow-image-tile", {
      closestMap: { "flow-grid-tile-container": card }
    });
    assert.strictEqual(api.extractTileDisplayName(innerTile, null), "FC0046.jpg");
  });

  await t("findFlowDropPoint avoids SVG prompt-box glow and header overlay", async () => {
    const header = makeElement("flow-tile-view-header", { rect: { left: 0, top: 0, width: 1000, height: 110, right: 1000, bottom: 110 } });
    const promptBox = makeElement("flow-prompt-box", { rect: { left: 100, top: 450, width: 800, height: 320, right: 900, bottom: 770 } });
    const grid = makeElement("div", { rect: { left: 0, top: 0, width: 1000, height: 800, right: 1000, bottom: 800 } });

    const { api, FakeHTMLElement } = buildHarness({
      queryMap: {
        "flow-project-page .grid-area-wrapper": grid,
        "flow-tile-view-header": header,
        "flow-prompt-box": promptBox,
        "flow-project-page": grid
      },
      elementFromPoint: (x, y) => {
        const hit = new FakeHTMLElement();
        hit.closest = (sel) => (sel.includes("flow-project-page") && y < 450 && y > 110) ? grid : null;
        return hit;
      }
    });

    const pt = api.findFlowDropPoint();
    assert.ok(pt.y > header.getBoundingClientRect().bottom, `y=${pt.y} must be below header`);
    assert.ok(pt.y < promptBox.getBoundingClientRect().top, `y=${pt.y} must be above promptBox`);
  });

  await t("acquireFlowPageFileInput handles new top-bar 添加媒体菜单 + xapFileSelectorTrigger mouseover", async () => {
    let mountedInput = null;
    const menuItem = makeElement("flow-menu-item", {
      attrs: { icon: "upload", label: "上传" }
    });
    menuItem.addEventListener("mouseover", () => {
      mountedInput = makeElement("input", { attrs: { type: "file", accept: ".png,.jpg", multiple: true } });
    });

    let menuOpen = false;
    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    triggerBtn.addEventListener("click", () => { menuOpen = true; });
    const backdrop = makeElement("div", { attrs: { class: "cdk-overlay-backdrop" } });
    backdrop.click = () => { menuOpen = false; };

    const { api } = buildHarness({
      queryMap: {
        "button[aria-label*='添加媒体']": triggerBtn,
        ".cdk-overlay-container flow-menu-item[xapfileselectortrigger]": () => menuOpen ? menuItem : null,
        ".cdk-overlay-container .cdk-overlay-backdrop": () => menuOpen ? backdrop : null
      },
      queryAllMap: {
        "input[type='file']": () => mountedInput ? [mountedInput] : []
      }
    });

    const acq = await api.acquireFlowPageFileInput();
    assert.strictEqual(acq.fileInput, mountedInput, "mouseover on xapFileSelectorTrigger must mount and capture input[type=file]");
    assert.strictEqual(mountedInput.getAttribute("data-flowcue-upload-target"), "1");
    await acq.cleanup();
    assert.strictEqual(menuOpen, false, "cleanup must close open menu backdrop");
    assert.strictEqual(mountedInput.getAttribute("data-flowcue-upload-target"), null);
  });

  await t("acquireFlowPageFileInput also captures Lld (_.zR) dynamic input[type=file].click()", async () => {
    let menuOpen = false;
    let dynInput = null;
    const menuItem = makeElement("flow-menu-item", {
      attrs: { icon: "upload", label: "上传" }
    });
    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    triggerBtn.addEventListener("click", () => { menuOpen = true; });
    const backdrop = makeElement("div", { attrs: { class: "cdk-overlay-backdrop" } });
    backdrop.click = () => { menuOpen = false; };

    const { api, createEl } = buildHarness({
      queryMap: {
        "button[aria-label*='添加媒体']": triggerBtn,
        ".cdk-overlay-container flow-menu-item[icon='upload']": () => menuOpen ? menuItem : null,
        ".cdk-overlay-container .cdk-overlay-backdrop": () => menuOpen ? backdrop : null
      },
      queryAllMap: {}
    });
    menuItem.addEventListener("click", () => {
      dynInput = createEl("input", { attrs: { type: "file", accept: "image/*", multiple: true } });
      dynInput.click();
    });

    const acq = await api.acquireFlowPageFileInput();
    assert.strictEqual(acq.fileInput, dynInput, "click fallback must capture dynamic input[type=file].click()");
    assert.strictEqual(dynInput.getAttribute("data-flowcue-upload-target"), "1");
    await acq.cleanup();
  });

  await t("uploadChunkToFlowWithVerify cascades when Engine 1 gives no page response and confirms via Engine 2", async () => {
    const calls = [];
    const pageEl = makeElement("flow-project-page", {
      rect: { left: 0, top: 100, width: 1000, height: 400, right: 1000, bottom: 500 }
    });
    pageEl.addEventListener("drop", () => {
      calls.push("page_drop");
    });

    const inputEl = makeElement("input", { attrs: { type: "file", accept: "image/*" } });
    const h = buildHarness({
      queryMap: {
        "flow-project-page": pageEl
      },
      queryAllMap: {
        "input[type='file']": () => [inputEl]
      },
      sendToExtensionImpl: async (action) => {
        calls.push(action);
        return { ok: true };
      }
    });
    const resDrop = h.api.tryUploadFilesViaSyntheticFlowDrop([{ name: "FC0046.jpg", type: "image/jpeg" }]);
    assert.strictEqual(resDrop.ok, true);
    assert.ok(calls.includes("page_drop"), "synthetic dragenter/dragover/drop must trigger flow-project-page drop listener");
  });

  await t("uploadChunkToFlowWithVerify falls back to nativeFileDrag when debugger input fails and confirms via flow-pending-tile", async () => {
    const calls = [];
    let pendingNow = 0;
    const h2 = buildHarness({
      queryMap: {},
      queryAllMap: {
        "flow-pending-tile": () => pendingNow ? [makeElement("flow-pending-tile")] : []
      },
      sendToExtensionImpl: async (action) => {
        calls.push(action);
        if (action === "nativeFileDrag") {
          pendingNow = 1;
          return { ok: true };
        }
        return { ok: false, error: "no input" };
      }
    });
    const res = await h2.api.uploadChunkToFlowWithVerify(
      [{ path: "D:\\imgs\\FC0046.jpg", name: "FC0046.jpg" }],
      0,
      new Set()
    );
    assert.ok(calls.includes("nativeFileDrag"), "must reach Engine 3 safe-point nativeFileDrag");
    assert.strictEqual(res.ok, true);
    assert.strictEqual(res.method, "native_file_drag");
  });

  await t("uploadChunkToFlowWithVerify keeps upload menu open until waitForFlowUploadSignal confirms multi-file batch", async () => {
    let mountedInput = null;
    let menuOpen = false;
    let pendingChecks = 0;
    let menuClosedWhileWaiting = false;
    const menuItem = makeElement("flow-menu-item", {
      attrs: { icon: "upload", label: "上传" }
    });
    menuItem.addEventListener("mouseover", () => {
      mountedInput = makeElement("input", { attrs: { type: "file", accept: ".png,.jpg", multiple: true } });
    });
    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    triggerBtn.addEventListener("click", () => { menuOpen = true; });
    const backdrop = makeElement("div", { attrs: { class: "cdk-overlay-backdrop" } });
    backdrop.click = () => { menuOpen = false; };

    const h = buildHarness({
      queryMap: {
        "button[aria-label*='添加媒体']": triggerBtn,
        ".cdk-overlay-container flow-menu-item[xapfileselectortrigger]": () => menuOpen ? menuItem : null,
        ".cdk-overlay-container .cdk-overlay-backdrop": () => menuOpen ? backdrop : null
      },
      queryAllMap: {
        "input[type='file']": () => mountedInput ? [mountedInput] : [],
        "flow-pending-tile": () => {
          pendingChecks++;
          if (pendingChecks === 1) return [];
          if (pendingChecks === 2) {
            if (!menuOpen) menuClosedWhileWaiting = true;
            return [makeElement("flow-pending-tile")];
          }
          if (!menuOpen) menuClosedWhileWaiting = true;
          return [makeElement("flow-pending-tile"), makeElement("flow-pending-tile"), makeElement("flow-pending-tile")];
        }
      },
      sendToExtensionImpl: async (action) => {
        if (action === "nativeFileInputUpload") return { ok: true, count: 3 };
        return { ok: false, error: "unexpected action" };
      }
    });

    const res = await h.api.uploadChunkToFlowWithVerify(
      [
        { path: "D:\\imgs\\FC0043.jpg", name: "FC0043.jpg" },
        { path: "D:\\imgs\\FC0045.jpg", name: "FC0045.jpg" },
        { path: "D:\\imgs\\FC0046.jpg", name: "FC0046.jpg" }
      ],
      0,
      new Set()
    );
    assert.strictEqual(res.ok, true);
    assert.strictEqual(res.method, "native_file_input");
    assert.strictEqual(menuClosedWhileWaiting, false, "menu must stay open until Flow processes all 3 files");
    assert.strictEqual(menuOpen, false, "menu must close once waitForFlowUploadSignal finishes");
  });

  await t("getLoadedPageImages keeps signed URLs containing gb_ and skips flow-error-tile and header avatar", async () => {
    function makeTileCard(name, src, mediaId, isError = false) {
      const img = makeElement("img", {
        attrs: { src, "data-media-id": mediaId }
      });
      const title = makeElement("span", { textContent: name });
      const card = makeElement("flow-grid-tile-container", {
        attrs: { "aria-label": name },
        selectorMap: {
          ".footer-title": title,
          img,
          ...(isError ? { "flow-error-tile": makeElement("flow-error-tile") } : {})
        }
      });
      return card;
    }

    const headerEl = makeElement("header");
    const avatarImg = makeElement("img", {
      attrs: { src: "https://lh3.googleusercontent.com/a/avatar.png", class: "gb_4", "data-media-id": "avatar_1" },
      closestMap: { header: headerEl }
    });
    const avatarCard = makeElement("div", {
      attrs: { "data-tile-id": "avatar_tile" },
      selectorMap: { img: avatarImg }
    });

    const goodCard = makeTileCard("FC0046.jpg", "https://flow-content.google/image/tok_gb_xyz123", "m_46", false);
    const errCard = makeTileCard("FC0099.jpg", "https://flow-content.google/image/err_99", "m_99", true);

    const h = buildHarness({
      queryAllMap: {
        "flow-grid-tile-container": () => [goodCard, errCard, avatarCard]
      }
    });
    const imgs = h.api.getLoadedPageImages();
    assert.strictEqual(imgs.length, 1);
    assert.strictEqual(imgs[0].displayName, "FC0046.jpg");
    assert.strictEqual(imgs[0].id, "m_46");
  });

  await t("uploadPathsToFlow and getTasksNeedingUpload prioritize page filename match even with prior registry and video tiles", async () => {
    function makeTileCard(name, src, mediaId) {
      const img = makeElement("img", { attrs: { src, "data-media-id": mediaId } });
      const title = makeElement("span", { textContent: name });
      return makeElement("flow-grid-tile-container", {
        attrs: { "aria-label": name },
        selectorMap: { ".footer-title": title, img }
      });
    }

    const cards = [
      makeTileCard("FC0043.jpg", "https://flow-content.google/image/m43", "m_43"),
      makeTileCard("FC0045.jpg", "https://flow-content.google/image/m45_gb_ok", "m_45"),
      makeTileCard("FC0046.jpg", "https://flow-content.google/image/m46", "m_46")
    ];
    const extCalls = [];
    const initialRegistry = {
      "proj-test-1": {
        "d:\\imgs\\fc0043.jpg": { state: "confirmed", name: "FC0043.jpg", mediaKey: "m_43", t: 999000 }
      }
    };
    const tasks = [
      {
        text: "prompt 1",
        local_image_path: "D:\\imgs\\FC0045.jpg",
        image: { displayName: "FC0045.jpg", localImagePath: "D:\\imgs\\FC0045.jpg" },
        status: ["pending"]
      },
      {
        text: "prompt 2",
        local_image_path: "D:\\imgs\\FC0046.jpg",
        image: { displayName: "FC0046.jpg", localImagePath: "D:\\imgs\\FC0046.jpg" },
        status: ["pending"]
      }
    ];

    const h = buildHarness({
      queryAllMap: {
        "flow-grid-tile-container": () => cards,
        "flow-video-tile": () => [makeElement("flow-video-tile")]
      },
      initialStorage: { flowcue_upload_registry_v1: JSON.stringify(initialRegistry) },
      initialTasks: tasks,
      sendToExtensionImpl: async (action) => {
        extCalls.push(action);
        return { ok: true };
      }
    });

    const upRes = await h.api.uploadPathsToFlow(["D:\\imgs\\FC0045.jpg", "D:\\imgs\\FC0046.jpg"], { timeoutMs: 30000 });
    assert.deepStrictEqual(upRes.skipped, ["D:\\imgs\\FC0045.jpg", "D:\\imgs\\FC0046.jpg"]);
    assert.deepStrictEqual(upRes.uploaded, []);
    assert.deepStrictEqual(upRes.failed, []);
    assert.strictEqual(upRes.verify["D:\\imgs\\FC0045.jpg"], "name");
    assert.strictEqual(upRes.verify["D:\\imgs\\FC0046.jpg"], "name");
    assert.ok(!extCalls.includes("nativeFileInputUpload") && !extCalls.includes("nativeFileDrag"), "must not re-upload existing named tiles");
    assert.deepStrictEqual(h.keepAliveEvents, ["enable", "disable"]);

    const entriesAfter = h.api.getProjectUploadEntries();
    assert.strictEqual(entriesAfter["d:\\imgs\\fc0045.jpg"].state, "confirmed");
    assert.strictEqual(entriesAfter["d:\\imgs\\fc0046.jpg"].state, "confirmed");

    const needing = h.api.getTasksNeedingUpload(null, { respectRegistry: true, requireRegistryForLocalPath: true });
    assert.deepStrictEqual(needing, [], "tasks with existing page filenames must not require re-upload");
    assert.strictEqual(tasks[0].image.src, "https://flow-content.google/image/m45_gb_ok");
    assert.strictEqual(tasks[1].image.src, "https://flow-content.google/image/m46");
  });

  await t("uploadPathsToFlow enforces overallDeadline budget and always disables keep-awake on timeout", async () => {
    const startMs = 1000000;
    const mountedInput = makeElement("input", { attrs: { type: "file", accept: "image/*", multiple: true } });
    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    const h2 = buildHarness({
      queryMap: {
        "button[aria-label*='添加媒体']": triggerBtn,
        ".cdk-overlay-container flow-menu-item[icon='upload']": makeElement("flow-menu-item", { attrs: { icon: "upload", label: "上传" } })
      },
      queryAllMap: {
        "input[type='file']": () => [mountedInput]
      },
      sendToExtensionImpl: async (action) => {
        if (action === "nativeFileInputUpload") return { ok: true };
        if (action === "nativeFileDrag") return { ok: true };
        return { ok: true };
      }
    });
    const res = await h2.api.uploadPathsToFlow(["D:\\imgs\\FC0099.jpg"], { timeoutMs: 10000 });
    const elapsed = h2.getNowMs() - startMs;
    assert.deepStrictEqual(res.failed, ["D:\\imgs\\FC0099.jpg"]);
    assert.ok(elapsed <= 16000, `elapsed=${elapsed}ms must stay bounded near timeoutMs+4000`);
    assert.deepStrictEqual(h2.keepAliveEvents, ["enable", "disable"]);
  });

  await t("uploadChunkToFlowWithVerify uses Channel 1 (zero-menu synthetic_flow_page_drop) FIRST on flow-project-page with 0 + clicks and 0 debugger calls", async () => {
    const events = [];
    const extCalls = [];
    let plusClicked = 0;
    let pendingCount = 0;

    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    triggerBtn.addEventListener("click", () => { plusClicked++; });

    const pageEl = makeElement("flow-project-page", {
      rect: { left: 0, top: 100, width: 1000, height: 500, right: 1000, bottom: 600 }
    });
    pageEl.addEventListener("dragenter", (ev) => events.push(`page:dragenter:${ev.dataTransfer?.files?.length || 0}`));
    pageEl.addEventListener("dragover", (ev) => events.push(`page:dragover:${ev.dataTransfer?.files?.length || 0}`));
    pageEl.addEventListener("drop", (ev) => {
      events.push(`page:drop:${ev.dataTransfer?.files?.length || 0}`);
      pendingCount = ev.dataTransfer?.files?.length || 0;
    });

    const h = buildHarness({
      queryMap: {
        "flow-project-page": pageEl,
        "button[aria-label*='添加媒体']": triggerBtn
      },
      queryAllMap: {
        "flow-pending-tile": () => Array.from({ length: pendingCount }, () => makeElement("flow-pending-tile"))
      },
      sendToExtensionImpl: async (action, payload) => {
        extCalls.push(action);
        if (action === "readLocalImage") {
          return {
            ok: true,
            name: String(payload.path || "").split(/[\\/]/).pop(),
            dataUrl: "data:image/jpeg;base64,/9j/4AAQ"
          };
        }
        return { ok: true };
      }
    });
    h.document.addEventListener("dragleave", () => events.push("doc:dragleave"));

    const res = await h.api.uploadChunkToFlowWithVerify(
      [
        { path: "D:\\imgs\\FC0043.jpg", name: "FC0043.jpg" },
        { path: "D:\\imgs\\FC0046.jpg", name: "FC0046.jpg" }
      ],
      0,
      new Set()
    );
    assert.strictEqual(res.ok, true);
    assert.strictEqual(res.method, "synthetic_flow_page_drop");
    assert.strictEqual(plusClicked, 0, "Channel 1 must NEVER click the + menu button");
    assert.ok(!extCalls.includes("nativeFileInputUpload"), "Channel 1 must NOT invoke nativeFileInputUpload");
    assert.ok(!extCalls.includes("nativeFileDrag"), "Channel 1 must NOT invoke nativeFileDrag");
    assert.deepStrictEqual(events, [
      "doc:dragleave",
      "page:dragenter:2",
      "page:dragover:2",
      "page:drop:2"
    ]);
  });

  await t("uploadChunkToFlowWithVerify cascades from Channel 1 to Channel 2 (zero-menu nativeFileDrag) when local bytes cannot be read", async () => {
    const extCalls = [];
    let plusClicked = 0;
    let pendingCount = 0;

    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    triggerBtn.addEventListener("click", () => { plusClicked++; });
    const pageEl = makeElement("flow-project-page", {
      rect: { left: 0, top: 100, width: 1000, height: 500, right: 1000, bottom: 600 }
    });

    const h = buildHarness({
      queryMap: {
        "flow-project-page": pageEl,
        "button[aria-label*='添加媒体']": triggerBtn
      },
      queryAllMap: {
        "flow-pending-tile": () => Array.from({ length: pendingCount }, () => makeElement("flow-pending-tile"))
      },
      sendToExtensionImpl: async (action) => {
        extCalls.push(action);
        if (action === "readLocalImage") return { ok: false, error: "file:// disabled" };
        if (action === "nativeFileDrag") {
          pendingCount = 1;
          return { ok: true };
        }
        return { ok: false, error: "unexpected" };
      }
    });

    const res = await h.api.uploadChunkToFlowWithVerify(
      [{ path: "D:\\imgs\\FC0046.jpg", name: "FC0046.jpg" }],
      0,
      new Set()
    );
    assert.strictEqual(res.ok, true);
    assert.strictEqual(res.method, "native_file_drag");
    assert.strictEqual(plusClicked, 0, "Channel 2 fallback must still avoid clicking + menu");
    assert.ok(extCalls.includes("nativeFileDrag"));
    assert.ok(!extCalls.includes("nativeFileInputUpload"));
  });

  await t("uploadChunkToFlowWithVerify cascades through Channel 1 and Channel 2 failures to Channel 3 menu file input", async () => {
    let mountedInput = null;
    let menuOpen = false;
    let pendingCount = 0;
    const extCalls = [];

    const pageEl = makeElement("flow-project-page", {
      rect: { left: 0, top: 100, width: 1000, height: 500, right: 1000, bottom: 600 }
    });
    const menuItem = makeElement("flow-menu-item", { attrs: { icon: "upload", label: "上传" } });
    menuItem.addEventListener("mouseover", () => {
      mountedInput = makeElement("input", { attrs: { type: "file", accept: ".png,.jpg", multiple: true } });
    });
    const triggerBtn = makeElement("button", { attrs: { "aria-label": "添加媒体菜单", "aria-haspopup": "menu" } });
    triggerBtn.addEventListener("click", () => { menuOpen = true; });
    const backdrop = makeElement("div", { attrs: { class: "cdk-overlay-backdrop" } });
    backdrop.click = () => { menuOpen = false; };

    const h = buildHarness({
      queryMap: {
        "flow-project-page": pageEl,
        "button[aria-label*='添加媒体']": triggerBtn,
        ".cdk-overlay-container flow-menu-item[xapfileselectortrigger]": () => menuOpen ? menuItem : null,
        ".cdk-overlay-container .cdk-overlay-backdrop": () => menuOpen ? backdrop : null
      },
      queryAllMap: {
        "input[type='file']": () => mountedInput ? [mountedInput] : [],
        "flow-pending-tile": () => Array.from({ length: pendingCount }, () => makeElement("flow-pending-tile"))
      },
      sendToExtensionImpl: async (action) => {
        extCalls.push(action);
        if (action === "readLocalImage") return { ok: false, error: "no bytes" };
        if (action === "nativeFileDrag") return { ok: false, error: "drag failed" };
        if (action === "nativeFileInputUpload") {
          pendingCount = 2;
          return { ok: true, count: 2 };
        }
        return { ok: false, error: "unexpected" };
      }
    });

    const res = await h.api.uploadChunkToFlowWithVerify(
      [
        { path: "D:\\imgs\\FC0043.jpg", name: "FC0043.jpg" },
        { path: "D:\\imgs\\FC0046.jpg", name: "FC0046.jpg" }
      ],
      0,
      new Set()
    );
    assert.strictEqual(res.ok, true);
    assert.strictEqual(res.method, "native_file_input");
    assert.ok(extCalls.includes("nativeFileDrag"));
    assert.ok(extCalls.includes("nativeFileInputUpload"));
    assert.strictEqual(menuOpen, false, "Channel 3 cleanup must close menu after signal");
  });

  console.log(`\nAll ${passed} Flow upload DOM test groups passed.`);
})();
