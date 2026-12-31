// Automated tests for FlowCue Batch Reels subtitle preset export/import fix:
// - Includes presetGroups, exportedAt, presetCount in exportSubtitlePresets()
// - Uses Electron saveFile dialog with timestamped filename in reelsExportPresets()
// - Never calls URL.revokeObjectURL synchronously in Blob download fallback
// - Deduplicates ONLY by preset name (never drops differently-named presets with identical styles)
// - Preserves exact same-name duplicate skipping & same-name conflict handling
// - Bootstrap deep-merges reels_subtitle_presets, protects it in pickDictKeys, and exposes /save-export-subtitle-presets
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..");
const enhSrc = fs.readFileSync(path.join(ROOT, "services", "reels_flowcue_enhancements.js"), "utf8");
const bootSrc = fs.readFileSync(path.join(ROOT, "services", "reels_electron_bootstrap.js"), "utf8");

function makeLocalStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    get length() { return store.size; },
    key(i) { return Array.from(store.keys())[i] ?? null; },
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(String(k), String(v)); },
    removeItem(k) { store.delete(String(k)); },
    clear() { store.clear(); },
  };
}

function makeMockStyleEngine(localStorage) {
  const STYLE_KEYS = ["font_family", "fontsize", "color_text", "color_high", "use_stroke", "border_width"];
  const DEFAULT_SUBTITLE_STYLE = {
    font_family: "Segoe UI",
    fontsize: 60,
    color_text: "#FFFFFF",
    color_high: "#FFD700",
    use_stroke: true,
    border_width: 4,
  };
  const extractStyleKeys = (obj) => {
    const out = {};
    if (!obj || typeof obj !== "object") return out;
    for (const k of STYLE_KEYS) {
      if (k in obj) out[k] = obj[k];
    }
    return out;
  };
  const stable = (v) => {
    if (!v || typeof v !== "object") return v;
    const out = {};
    for (const k of Object.keys(v).sort()) out[k] = stable(v[k]);
    return out;
  };
  const subtitleStyleFingerprint = (style) => JSON.stringify(stable({ ...DEFAULT_SUBTITLE_STYLE, ...extractStyleKeys(style) }));

  return {
    MAX_PRESETS: 500,
    STYLE_KEYS,
    extractStyleKeys,
    subtitleStyleFingerprint,
    // Intentionally buggy originals (mimic VideoKit reels-style-engine.js)
    exportSubtitlePresets() {
      const raw = JSON.parse(localStorage.getItem("reels_subtitle_presets") || "{}");
      return JSON.stringify({ default: raw.default || {}, presets: raw.presets || {} });
    },
    prepareSubtitlePresetBatchImport() {
      throw new Error("Buggy original prepareSubtitlePresetBatchImport should be patched!");
    },
    importSubtitlePresets() {
      throw new Error("Buggy original importSubtitlePresets should be patched!");
    },
  };
}

function createSandbox({ initialStorage = {}, electronAPI = null, withCtrlPort = false } = {}) {
  const localStorage = makeLocalStorage(initialStorage);
  const events = [];
  const toasts = [];
  const alerts = [];
  const createdElements = [];
  const revokedUrls = [];
  const scheduledTimers = [];
  const fetchCalls = [];
  let urlSeq = 0;

  const doc = {
    readyState: "complete",
    body: {
      tagName: "BODY",
      appendChild(el) { createdElements.push(el); },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    },
    head: { tagName: "HEAD", appendChild() {} },
    documentElement: { classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, dataset: {} },
    addEventListener() {},
    getElementById() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    createElement(tag) {
      return {
        tagName: String(tag || "").toUpperCase(),
        style: {},
        dataset: {},
        download: "",
        href: "",
        clicked: false,
        removed: false,
        click() { this.clicked = true; },
        remove() { this.removed = true; },
        addEventListener() {},
        setAttribute() {},
        getAttribute() { return null; },
        appendChild() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      };
    },
  };

  function Storage() {}
  Storage.prototype.setItem = function (k, v) { this.setItem(k, v); };
  const lsWrapper = Object.create(Storage.prototype);
  lsWrapper.getItem = (k) => localStorage.getItem(k);
  lsWrapper.setItem = (k, v) => localStorage.setItem(k, v);
  lsWrapper.removeItem = (k) => localStorage.removeItem(k);
  lsWrapper.key = (i) => localStorage.key(i);
  Object.defineProperty(lsWrapper, "length", { get: () => localStorage.length });

  const engine = makeMockStyleEngine(lsWrapper);

  class FakeEvent {
    constructor(type) { this.type = type; }
  }
  class FakeBlob {
    constructor(parts, opts) { this.parts = parts; this.type = opts?.type || ""; }
  }
  const fakeURL = {
    createObjectURL(blob) {
      urlSeq += 1;
      const u = `blob:test/${urlSeq}`;
      fakeURL._lastBlob = blob;
      return u;
    },
    revokeObjectURL(u) { revokedUrls.push({ url: u, atCall: true }); },
  };

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, info() {} },
    document: doc,
    localStorage: lsWrapper,
    Storage,
    Event: FakeEvent,
    Blob: FakeBlob,
    URL: fakeURL,
    CSS: { escape: (s) => String(s) },
    MutationObserver: class { observe() {} disconnect() {} },
    ReelsStyleEngine: engine,
    reelsExportPresets() { throw new Error("Buggy original reelsExportPresets should be patched!"); },
    showToast(msg, type) { toasts.push({ msg, type }); },
    alert(msg) { alerts.push(msg); },
    setTimeout(fn, delay) {
      const entry = { fn, delay, id: scheduledTimers.length + 1 };
      scheduledTimers.push(entry);
      return entry.id;
    },
    clearTimeout() {},
    setInterval() { return 0; },
    clearInterval() {},
    requestAnimationFrame() { return 0; },
    cancelAnimationFrame() {},
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      return { ok: true, json: async () => ({ ok: true }) };
    },
    __FLOWCUE_CTRL_PORT__: withCtrlPort ? 5180 : 0,
    __FLOWCUE_CTRL_TOKEN__: "test-token",
    electronAPI: electronAPI || undefined,
    dispatchEvent(ev) { events.push(ev.type); },
    addEventListener() {},
    removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(enhSrc, sandbox, { filename: "reels_flowcue_enhancements.js" });

  return {
    sandbox,
    engine,
    localStorage: lsWrapper,
    events,
    toasts,
    alerts,
    createdElements,
    revokedUrls,
    scheduledTimers,
    fetchCalls,
    fakeURL,
  };
}

async function runTests() {
  const styleA = { font_family: "Impact", fontsize: 68, color_text: "#FFFFFF", color_high: "#FFD700", use_stroke: true, border_width: 6 };
  const styleB = { font_family: "Arial", fontsize: 52, color_text: "#EEEEEE", color_high: "#00FFFF", use_stroke: false, border_width: 0 };

  const sourceData = {
    default: styleA,
    presets: {
      "李娜-舞台男": styleA,
      "郑叶-1156神父": styleA,
      "心予-老修女": styleA,
      "景萱-景萱": styleA,
      "陈思-老神父": styleB,
    },
    presetGroups: {
      "李娜-舞台男": "我的预设",
      "郑叶-1156神父": "神父组",
      "心予-老修女": "修女组",
      "景萱-景萱": "我的预设",
      "陈思-老神父": "神父组",
    },
  };

  // Test 1: exportSubtitlePresets includes default, presets, presetGroups, exportedAt, presetCount
  {
    const env = createSandbox({
      initialStorage: { reels_subtitle_presets: JSON.stringify(sourceData) },
    });
    const exportedStr = env.engine.exportSubtitlePresets();
    const exported = JSON.parse(exportedStr);
    assert.deepStrictEqual(Object.keys(exported.presets).sort(), Object.keys(sourceData.presets).sort());
    assert.deepStrictEqual(JSON.parse(JSON.stringify(exported.presetGroups)), sourceData.presetGroups);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(exported.default)), styleA);
    assert.strictEqual(exported.presetCount, 5);
    assert.ok(typeof exported.exportedAt === "string" && exported.exportedAt.length >= 10);
    console.log("PASS - Test 1: exportSubtitlePresets() includes presetGroups, exportedAt, presetCount");
  }

  // Test 2: reelsExportPresets uses electronAPI.saveFile with timestamped filename
  {
    let savedOpts = null;
    const env = createSandbox({
      initialStorage: { reels_subtitle_presets: JSON.stringify(sourceData) },
      electronAPI: {
        async saveFile(opts) {
          savedOpts = opts;
          return { success: true, filePath: "D:\\exports\\latest.json" };
        },
      },
    });
    await env.sandbox.reelsExportPresets();
    assert.ok(savedOpts, "electronAPI.saveFile should be called");
    assert.match(savedOpts.defaultPath, /^subtitle_presets_\d{8}_\d{6}\.json$/);
    const parsed = JSON.parse(savedOpts.content);
    assert.strictEqual(parsed.presetCount, 5);
    assert.strictEqual(Object.keys(parsed.presetGroups).length, 5);
    assert.ok(env.toasts.some((t) => t.type === "success" && t.msg.includes("5")));
    console.log("PASS - Test 2: reelsExportPresets() uses electronAPI.saveFile with timestamped filename");
  }

  // Test 3: Blob fallback does NOT synchronously revoke object URL
  {
    const env = createSandbox({
      initialStorage: { reels_subtitle_presets: JSON.stringify(sourceData) },
      electronAPI: null,
      withCtrlPort: false,
    });
    await env.sandbox.reelsExportPresets();
    assert.strictEqual(env.createdElements.length, 1, "Should create <a> element for fallback download");
    const anchor = env.createdElements[0];
    assert.strictEqual(anchor.clicked, true);
    assert.match(anchor.download, /^subtitle_presets_\d{8}_\d{6}\.json$/);
    assert.strictEqual(env.revokedUrls.length, 0, "MUST NOT revoke object URL synchronously");
    const revokeTimer = env.scheduledTimers.find((t) => t.delay >= 10000);
    assert.ok(revokeTimer, "Should schedule delayed URL.revokeObjectURL");
    revokeTimer.fn();
    assert.strictEqual(env.revokedUrls.length, 1, "Delayed timer should revoke object URL");
    console.log("PASS - Test 3: Blob download fallback delays URL.revokeObjectURL");
  }

  // Test 4: Cross-name identical styles are ALL preserved on prepare + import (0 false duplicates)
  {
    const env = createSandbox({ initialStorage: {} });
    const exported = JSON.parse(JSON.stringify(sourceData));
    const existing = {};
    const prep = env.engine.prepareSubtitlePresetBatchImport(
      [{ source: "FlowCue_字幕预设_最新全量_20261226.json", data: exported }],
      existing
    );
    assert.strictEqual(Object.keys(prep.payload.presets).length, 5);
    assert.strictEqual(prep.duplicates.length, 0, "Must NOT drop differently-named presets with identical styles");
    assert.strictEqual(prep.conflicts.length, 0);
    assert.strictEqual(prep.invalid.length, 0);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(prep.payload.presetGroups)), sourceData.presetGroups);

    const imp = env.engine.importSubtitlePresets(JSON.stringify(prep.payload), false);
    assert.strictEqual(imp.added.length, 5);
    assert.strictEqual(imp.duplicates.length, 0);
    assert.strictEqual(imp.skipped.length, 0);

    const stored = JSON.parse(env.localStorage.getItem("reels_subtitle_presets"));
    assert.strictEqual(Object.keys(stored.presets).length, 5);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(stored.presetGroups)), sourceData.presetGroups);
    assert.ok(env.events.includes("videokit-presets-updated"));
    console.log("PASS - Test 4: Same-style differently-named persona presets are 100% preserved with groups");
  }

  // Test 5: Exact same-name + identical-style presets ARE still skipped as duplicates
  {
    const env = createSandbox({
      initialStorage: {
        reels_subtitle_presets: JSON.stringify({
          default: {},
          presets: { "李娜-舞台男": styleA },
          presetGroups: {},
        }),
      },
    });
    const prep = env.engine.prepareSubtitlePresetBatchImport(
      [{
        source: "test.json",
        data: {
          presets: {
            "李娜-舞台男": styleA,
            "郑叶-1156神父": styleA, // Same style, different name -> MUST be added!
          },
          presetGroups: {
            "李娜-舞台男": "我的预设",
            "郑叶-1156神父": "神父组",
          },
        },
      }],
      { "李娜-舞台男": styleA }
    );
    assert.deepStrictEqual(JSON.parse(JSON.stringify(prep.duplicates)), ["李娜-舞台男"]);
    assert.deepStrictEqual(Object.keys(prep.payload.presets), ["郑叶-1156神父"]);
    assert.strictEqual(prep.payload.presetGroups["郑叶-1156神父"], "神父组");

    const imp = env.engine.importSubtitlePresets(JSON.stringify({
      presets: { "李娜-舞台男": styleA, "郑叶-1156神父": styleA },
      presetGroups: { "李娜-舞台男": "我的预设", "郑叶-1156神父": "神父组" },
    }), false);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(imp.duplicates)), ["李娜-舞台男"]);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(imp.added)), ["郑叶-1156神父"]);
    const stored = JSON.parse(env.localStorage.getItem("reels_subtitle_presets"));
    assert.strictEqual(stored.presetGroups["李娜-舞台男"], "我的预设");
    assert.strictEqual(stored.presetGroups["郑叶-1156神父"], "神父组");
    console.log("PASS - Test 5: Exact same-name duplicates skipped while new same-style name added");
  }

  // Test 6: Same-name + modified-style conflict handling (skip vs overwrite)
  {
    const modifiedA = { ...styleA, fontsize: 84 };
    const existingStore = {
      default: {},
      presets: { "景萱-景萱": styleA },
      presetGroups: { "景萱-景萱": "旧分组" },
    };
    const envSkip = createSandbox({
      initialStorage: { reels_subtitle_presets: JSON.stringify(existingStore) },
    });
    const prep = envSkip.engine.prepareSubtitlePresetBatchImport(
      [{ source: "update.json", data: { presets: { "景萱-景萱": modifiedA }, presetGroups: { "景萱-景萱": "新分组" } } }],
      { "景萱-景萱": styleA }
    );
    assert.deepStrictEqual(JSON.parse(JSON.stringify(prep.conflicts)), ["景萱-景萱"]);
    const impSkip = envSkip.engine.importSubtitlePresets(JSON.stringify(prep.payload), false);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(impSkip.skipped)), ["景萱-景萱"]);
    let stored = JSON.parse(envSkip.localStorage.getItem("reels_subtitle_presets"));
    assert.strictEqual(stored.presets["景萱-景萱"].fontsize, 68);
    assert.strictEqual(stored.presetGroups["景萱-景萱"], "旧分组");

    const impOverwrite = envSkip.engine.importSubtitlePresets(JSON.stringify(prep.payload), true);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(impOverwrite.conflicts)), ["景萱-景萱"]);
    stored = JSON.parse(envSkip.localStorage.getItem("reels_subtitle_presets"));
    assert.strictEqual(stored.presets["景萱-景萱"].fontsize, 84);
    assert.strictEqual(stored.presetGroups["景萱-景萱"], "新分组");
    console.log("PASS - Test 6: Same-name modified-style conflicts respected for skip and overwrite");
  }

  // Test 7: Bootstrap checks (pickDictKeys includes NESTED_SUBTITLE_PRESET_KEY, deep merge, endpoint)
  {
    const pickMatch = bootSrc.match(/function pickDictKeys\(entries\)\s*\{[\s\S]*?\n\}/);
    assert.ok(pickMatch, "pickDictKeys function should exist in bootstrap");
    assert.ok(
      pickMatch[0].includes("NESTED_SUBTITLE_PRESET_KEY"),
      "pickDictKeys MUST include NESTED_SUBTITLE_PRESET_KEY to prevent hydrate clobbering"
    );
    assert.ok(
      bootSrc.includes("if (k === 'reels_subtitle_presets')") &&
      bootSrc.includes("mergedPresets") &&
      bootSrc.includes("mergedGroups"),
      "activateBatchReelsInRenderer MUST deep-merge reels_subtitle_presets"
    );
    assert.ok(
      bootSrc.includes("pathname === '/save-export-subtitle-presets'"),
      "ctrlServer MUST expose /save-export-subtitle-presets"
    );
    console.log("PASS - Test 7: Bootstrap deep-merge, pickDictKeys protection, and save endpoint verified");
  }

  console.log("\nALL 7 TESTS PASSED");
}

runTests().catch((err) => {
  console.error("TEST FAILED:", err);
  process.exit(1);
});
