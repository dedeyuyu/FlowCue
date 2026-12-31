// 单元测试：Google Flow 素材模式 (VIDEO_REFERENCES / Ingredients) 多图挂载与多行单任务测试
// 运行：node tests/test_flow_ingredients_dom.js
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

const helpersCode = [
  extractBlock("  function isSystemHotbarLabel(", "  const FLOW_UPLOAD_INPUT_ATTR ="),
  extractBlock("  function simulateClick(el) {", "  async function attachImageToPage("),
  extractBlock("  function resolveDownloadPath(", "  function isStaticShowcaseAsset("),
  extractBlock("  function sanitizePathName(", "  function delay("),
].join("\n\n");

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
  set textContent(v) {
    this._textContent = String(v || "");
  }
  get innerText() {
    return this.textContent;
  }
  get childNodes() {
    const out = [];
    if (this._textContent) out.push({ nodeType: 3, nodeValue: this._textContent });
    return out.concat(this.children);
  }
  hasAttribute(k) {
    return this.getAttribute(k) !== null;
  }
  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  matches(selStr) {
    const sels = String(selStr || "").split(",").map(s => s.trim()).filter(Boolean);
    return sels.some(s => matchesSelector(this, s));
  }
  appendChild(child) {
    child.parentElement = this;
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) {
      this.children.splice(idx, 1);
      child.parentElement = null;
      child.parentNode = null;
      child.isConnected = false;
    }
  }
  getAttribute(k) {
    if (k === "class") return this.className;
    if (k === "id") return this.id || null;
    return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
  }
  setAttribute(k, v) {
    if (k === "class") this.className = String(v);
    else this._attrs[k] = String(v);
  }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    const fns = this._listeners.get(ev.type) || [];
    for (const fn of fns) fn(ev);
    return true;
  }
  click() {
    this.dispatchEvent({ type: "click", target: this });
  }
  focus() {}
  scrollIntoView() {}
  getBoundingClientRect() {
    if (!this._visible || !this.isConnected) return { left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 };
    if (this.tagName === "FLOW-ADD-MENU-POPOVER-CONTENT" || this.classList.contains("cdk-overlay-pane")) {
      return { left: 100, top: 100, width: 640, height: 600, right: 740, bottom: 700 };
    }
    return { left: 20, top: 20, width: 180, height: 36, right: 200, bottom: 56 };
  }
  querySelectorAll(sel) {
    return queryAll(this, sel);
  }
  querySelector(sel) {
    return queryAll(this, sel)[0] || null;
  }
  closest(sel) {
    const selectors = sel.split(",").map(s => s.trim()).filter(Boolean);
    let cur = this;
    while (cur) {
      if (selectors.some(s => matchesSelector(cur, s))) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
}

function buildHarness({ assetNames = [], keepPopoverOpenOnAdd = true, loadedPageImages = [] } = {}) {
  const root = new FakeNode("body");
  const bar = new FakeNode("flow-ingredient-bar", { className: "prompt-ingredient-bar" });
  const barInner = new FakeNode("div", { className: "ingredient-bar-container" });
  bar.appendChild(barInner);
  const addMenu = new FakeNode("flow-add-menu");
  const addBtn = new FakeNode("button", { className: "add-menu-trigger", attrs: { "aria-haspopup": "dialog", "aria-expanded": "false" } });
  addMenu.appendChild(addBtn);
  barInner.appendChild(addMenu);
  root.appendChild(bar);

  const overlayContainer = new FakeNode("div", { className: "cdk-overlay-container" });
  root.appendChild(overlayContainer);

  let popoverPane = null;
  let activeAsset = null;

  function renderPopoverRows(searchInput, listbox, filterText = "") {
    listbox.children.forEach(c => { c.isConnected = false; });
    listbox.children = [];
    const q = String(filterText || "").trim().toLowerCase();
    const matched = q ? assetNames.filter(n => n.toLowerCase().includes(q)) : assetNames;
    for (const name of matched) {
      const btn = new FakeNode("button", {
        className: "asset-item",
        attrs: { role: "option", "aria-selected": "false" },
      });
      const img = new FakeNode("img", { attrs: { src: `https://example.test/${encodeURIComponent(name)}`, alt: name } });
      img.complete = true;
      img.naturalWidth = 512;
      const span = new FakeNode("span", { className: "asset-title", textContent: name });
      btn.appendChild(img);
      btn.appendChild(span);
      btn.addEventListener("click", () => {
        for (const sib of listbox.children) {
          sib.classList.remove("asset-item-active");
          sib.setAttribute("aria-selected", "false");
        }
        btn.classList.add("asset-item-active");
        btn.setAttribute("aria-selected", "true");
        activeAsset = name;
      });
      listbox.appendChild(btn);
    }
  }

  function openPopover() {
    if (popoverPane && popoverPane.isConnected) return;
    popoverPane = new FakeNode("div", { className: "cdk-overlay-pane" });
    const content = new FakeNode("flow-add-menu-popover-content", { attrs: { role: "dialog" } });
    const searchInput = new FakeNode("input", { className: "search-input", attrs: { placeholder: "搜索资源", type: "text" } });
    const listbox = new FakeNode("cdk-virtual-scroll-viewport", { attrs: { role: "listbox", "aria-multiselectable": "true" } });
    const addPromptBtn = new FakeNode("button", { className: "detail-add-to-prompt-btn", textContent: "添加到提示" });

    searchInput.addEventListener("input", () => {
      renderPopoverRows(searchInput, listbox, searchInput.value);
    });

    addPromptBtn.addEventListener("click", () => {
      if (!activeAsset) return;
      const chip = new FakeNode("flow-ingredient-chip", { className: "reference-ingredient-chip" });
      const chipInner = new FakeNode("flow-image-ingredient-chip");
      const chipBtn = new FakeNode("button", { className: "chip-container", attrs: { "aria-label": "素材" } });
      const chipImg = new FakeNode("img", { className: "chip-image", attrs: { alt: activeAsset, src: "data:image/png;base64,AA" } });
      chipBtn.appendChild(chipImg);
      chipInner.appendChild(chipBtn);
      chip.appendChild(chipInner);
      barInner.appendChild(chip);

      if (!keepPopoverOpenOnAdd && popoverPane) {
        popoverPane.isConnected = false;
        popoverPane._visible = false;
        overlayContainer.removeChild(popoverPane);
        popoverPane = null;
        addBtn.setAttribute("aria-expanded", "false");
      }
    });

    renderPopoverRows(searchInput, listbox, "");
    content.appendChild(searchInput);
    content.appendChild(listbox);
    content.appendChild(addPromptBtn);
    popoverPane.appendChild(content);
    overlayContainer.appendChild(popoverPane);
    addBtn.setAttribute("aria-expanded", "true");
  }

  addBtn.addEventListener("click", () => openPopover());

  const documentObj = {
    querySelector: sel => root.querySelector(sel),
    querySelectorAll: sel => root.querySelectorAll(sel),
    dispatchEvent: ev => {
      if (ev && ev.key === "Escape" && popoverPane) {
        popoverPane.isConnected = false;
        popoverPane._visible = false;
        overlayContainer.removeChild(popoverPane);
        popoverPane = null;
        addBtn.setAttribute("aria-expanded", "false");
      }
    },
  };

  const sandbox = {
    URL,
    console,
    setTimeout,
    clearTimeout,
    PointerEvent: function PointerEvent(type, init) { return { type, ...(init || {}) }; },
    MouseEvent: function MouseEvent(type, init) { return { type, ...(init || {}) }; },
    KeyboardEvent: function KeyboardEvent(type, init) { return { type, ...(init || {}) }; },
    InputEvent: function InputEvent(type, init) { return { type, ...(init || {}) }; },
    Event: function Event(type, init) { return { type, ...(init || {}) }; },
    HTMLInputElement: { prototype: {} },
    HTMLTextAreaElement: { prototype: {} },
    getComputedStyle: el => ({ display: "block", visibility: el._visible === false ? "hidden" : "visible", opacity: "1" }),
    document: documentObj,
    localStorage: { getItem: () => null, setItem: () => {} },
    getFilenameFromPath: p => {
      const s = String(p || "").trim();
      const parts = s.split(/[\\/]/);
      return parts[parts.length - 1] || "";
    },
    location: { pathname: "/tools/flow/project/testproj", href: "https://labs.google/fx/tools/flow/project/testproj" },
    window: { promptBoxStore: null },
    state: { settings: {}, tasks: [] },
    isStopRequested: false,
    delay: ms => new Promise(r => setTimeout(r, Math.min(ms, 5))),
    splitTextToLines: txt => String(txt || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean),
    getProjectName: () => "FallbackProj",
    getLoadedPageImages: () => loadedPageImages,
    getRegisteredMediaKey: () => null,
    getValidatedRegisteredMediaKey: () => null,
    findPageImageMatchForSlot: () => null,
    fcIsVisible: el => !!(el && el.isConnected && el._visible !== false),
    fcIsButtonEnabled: el => !!(el && !el.disabled),
    fcButtonLabel: el => String(el?.textContent || "").trim(),
    fcWaitFor: async (fn, timeoutMs = 500, intervalMs = 5) => {
      const deadline = Date.now() + Math.min(timeoutMs, 250);
      while (Date.now() <= deadline) {
        const res = fn();
        if (res) return res;
        await new Promise(r => setTimeout(r, Math.min(intervalMs, 5)));
      }
      return fn() || null;
    },
    setNativeInputValue: (input, val) => {
      input.value = String(val || "");
      input.dispatchEvent({ type: "input", target: input });
      input.dispatchEvent({ type: "change", target: input });
    },
    buildAssetSearchQueries: targetName => {
      const base = String(targetName || "").trim();
      const stem = base.replace(/\.\w+$/, "");
      return Array.from(new Set([base, stem].filter(Boolean)));
    },
    isExactAssetNameMatch: (targetName, pageName) => String(targetName || "").trim().toLowerCase() === String(pageName || "").trim().toLowerCase(),
    pickExactAssetCandidate: (entries, targetName) => entries.find(e => String(e.name || "").trim().toLowerCase() === String(targetName || "").trim().toLowerCase()) || null,
    findAssetSearchInput: dlg => dlg.querySelector("input.search-input, input[placeholder*='搜索资源']"),
    findAddToPromptButton: dlg => dlg ? dlg.querySelector("button.detail-add-to-prompt-btn") : null,
    collectAssetNameEntries: dlg => dlg.querySelectorAll("button.asset-item").map(row => ({
      el: row,
      name: (row.querySelector("span.asset-title")?.textContent || "").trim(),
    })),
    findExactAssetRows: (dlg, targetName) => {
      const allRows = dlg.querySelectorAll("button.asset-item");
      const matched = allRows.filter(r => (r.querySelector("span.asset-title")?.textContent || "").trim().toLowerCase() === String(targetName || "").trim().toLowerCase());
      return {
        rows: matched,
        nameLike: allRows.length,
        sampleNames: allRows.map(r => (r.querySelector("span.asset-title")?.textContent || "").trim()),
      };
    },
    findAssetPickerDialog: () => (popoverPane && popoverPane.isConnected ? popoverPane.querySelector("flow-add-menu-popover-content") : null),
    scrollAssetListForTarget: async (dlg, scanFn) => {
      const s = scanFn();
      return s.rows.length ? s.rows[0] : null;
    },
    isAssetRowThumbReady: row => !!row,
  };

  const wrapped = `(function(global) {
    Object.assign(globalThis, global);
    ${helpersCode}
    return {
      getTaskPromptEntries,
      getTasksNeedingUpload,
      resolveDownloadPath,
      countAttachedReferenceChips,
      isAssetRowSelected,
      selectAssetInPickerDialog,
      closeAssetPickerDialog,
      attachReferenceImagesToPage,
    };
  })`;
  const api = eval(wrapped)(sandbox);
  return { api, sandbox, bar, root };
}

(async () => {
  // 1. 多行单条 prompt 解析：Flow 素材模式应保留为 1 条任务，不按换行拆分
  {
    const { api } = buildHarness();
    const multiPrompt = "镜头1：少女走进教堂\n镜头2：递出温暖面包";
    const flowEntries = api.getTaskPromptEntries({ text: multiPrompt, single_prompt: true });
    assert.strictEqual(flowEntries.length, 1);
    assert.strictEqual(flowEntries[0], multiPrompt);

    const multiEntries = api.getTaskPromptEntries({ text: multiPrompt, single_prompt: false });
    assert.strictEqual(multiEntries.length, 2);
  }
  console.log("PASS - Group 1: getTaskPromptEntries preserves multi-line single_prompt");

  // 2. 多图参考数组上传去重
  {
    const h = buildHarness();
    h.sandbox.state.tasks = [
      {
        text: "段1提示词",
        single_prompt: true,
        status: ["pending"],
        local_image_path: "C:/imgs/a.png",
        referenceImages: [
          { displayName: "a.png", localImagePath: "C:/imgs/a.png" },
          { displayName: "b.png", localImagePath: "C:/imgs/b.png" },
          { displayName: "c.png", localImagePath: "C:/imgs/c.png" },
        ],
      },
      {
        text: "段2提示词",
        single_prompt: true,
        status: ["pending"],
        referenceImages: [
          { displayName: "b.png", localImagePath: "C:/imgs/b.png" },
          { displayName: "d.png", localImagePath: "C:/imgs/d.png" },
        ],
      },
    ];
    const items = h.api.getTasksNeedingUpload();
    assert.deepStrictEqual(items.map(x => x.name), ["a.png", "b.png", "c.png", "d.png"]);
  }
  console.log("PASS - Group 2: getTasksNeedingUpload collects & deduplicates referenceImages");

  // 3. Flow 所有下载一律统一落入浏览器默认下载目录下的 Flow/<任务文件夹>/<文件名>.mp4，且绝不调用跨路径桌面直存劫持
  {
    const { api } = buildHarness();
    assert.strictEqual(
      api.resolveDownloadPath("FlowCue_Story/T001_Story/01_Intro.mp4", {}),
      "Flow/T001_Story/01_Intro.mp4"
    );
    assert.strictEqual(
      api.resolveDownloadPath("D:\\Projects\\01_陈渺-男2号\\downloads\\videos\\01.mp4", {}),
      "Flow/01_陈渺-男2号/01.mp4"
    );
    assert.strictEqual(
      api.resolveDownloadPath("D:\\Story\\T000054-安沐晟\\videos\\02_反转.mp4", {}),
      "Flow/T000054-安沐晟/02_反转.mp4"
    );
    assert.strictEqual(
      api.resolveDownloadPath("D:\\BatchOut\\批量任务A. \\03.mp4", {}),
      "Flow/批量任务A/03.mp4"
    );
    assert.strictEqual(
      api.resolveDownloadPath("MyProj/clip_1.mp4", {}),
      "Flow/MyProj/clip_1.mp4"
    );
    // 确认 triggerAutoDownload 与 Vids 分支均已移除 saveFlowVideoViaDesktop 跨路径劫持
    const triggerBody = extractBlock("  async function triggerAutoDownload(", "  // 记录每个视频图块的悬停唤醒次数");
    assert.ok(
      !triggerBody.includes("saveFlowVideoViaDesktop("),
      "triggerAutoDownload must NOT bypass browser downloads via saveFlowVideoViaDesktop"
    );
    assert.ok(
      triggerBody.includes('sendToExtension("download"'),
      "triggerAutoDownload must route directly to browser chrome.downloads"
    );
  }
  console.log("PASS - Group 3: All Flow downloads unify cleanly under Flow/<task>/<file>.mp4 via browser native download");

  // 4. Live Flow DOM 多参考图顺序挂载（保持弹窗打开模式，连续选择 6 张图）
  {
    const assets = [
      "@image1_hero.png",
      "@image2_angel.png",
      "@image3_church.png",
      "@image4_bread.png",
      "@image5_basket.png",
      "@image6_garden.png",
      "@image7_extra.png",
    ];
    const h = buildHarness({ assetNames: assets, keepPopoverOpenOnAdd: true });
    const refs = assets.slice(0, 6).map(n => ({ displayName: n, localImagePath: `C:/proj/${n}` }));
    const mountedCount = await h.api.attachReferenceImagesToPage(refs);
    assert.strictEqual(mountedCount, 6);
    assert.strictEqual(h.api.countAttachedReferenceChips(), 6);
    const chipImgs = h.bar.querySelectorAll("flow-ingredient-chip.reference-ingredient-chip img.chip-image").map(i => i.getAttribute("alt"));
    assert.deepStrictEqual(chipImgs, assets.slice(0, 6));
  }
  console.log("PASS - Group 4: attachReferenceImagesToPage mounts 6 chips with keepDialogOpen popover");

  // 5. 点击「添加到提示」自动关闭弹窗模式，自动重新点击 `+` 弹窗并连续挂载 5 张图
  {
    const assets = ["@image1_a.png", "@image2_b.png", "@image3_c.png", "@image4_d.png", "@image5_e.png"];
    const h = buildHarness({ assetNames: assets, keepPopoverOpenOnAdd: false });
    const refs = assets.map(n => ({ displayName: n, localImagePath: `C:/proj/${n}` }));
    const mountedCount = await h.api.attachReferenceImagesToPage(refs);
    assert.strictEqual(mountedCount, 5);
    assert.strictEqual(h.api.countAttachedReferenceChips(), 5);
  }
  console.log("PASS - Group 5: attachReferenceImagesToPage reopens auto-closing popover for 5 chips");

  console.log("\nALL FLOW INGREDIENTS DOM TESTS PASSED.");
})();
