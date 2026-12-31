// Automated tests for FlowCue Batch Reels persistent preview/export toggles
// (字幕 / 循环 / 覆层) across reloads, V1<->V2 sync, late-mounted V2 DOM, and task switches.
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..");
const enhSrc = fs.readFileSync(path.join(ROOT, "services", "reels_flowcue_enhancements.js"), "utf8");
const bootSrc = fs.readFileSync(path.join(ROOT, "services", "reels_electron_bootstrap.js"), "utf8");

function makeCheckbox({ id = "", role = "", checked = true } = {}) {
  const listeners = {};
  const attrs = { type: "checkbox" };
  if (id) attrs.id = id;
  if (role) attrs["data-role"] = role;
  return {
    tagName: "INPUT",
    type: "checkbox",
    id,
    checked: !!checked,
    dataset: {},
    style: {},
    _attrs: attrs,
    _listeners: listeners,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    setAttribute(k, v) { attrs[k] = String(v); },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    dispatchEvent(ev) {
      const fns = listeners[ev.type] || [];
      fns.forEach((fn) => fn(ev));
      return true;
    },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
}

function makeEnv(sharedStore, { includeV2 = true } = {}) {
  const els = [];
  const subV1 = makeCheckbox({ id: "reels-subtitle-toggle", checked: true });
  const loopV1 = makeCheckbox({ id: "reels-preview-loop", checked: true });
  els.push(subV1, loopV1);

  let subV2 = null, loopV2 = null, ovV2 = null;
  function mountV2() {
    if (!subV2) {
      subV2 = makeCheckbox({ role: "subs", checked: true });
      loopV2 = makeCheckbox({ role: "loop", checked: true });
      ovV2 = makeCheckbox({ role: "overlays", checked: true });
      els.push(subV2, loopV2, ovV2);
    }
    return { subV2, loopV2, ovV2 };
  }
  if (includeV2) mountV2();

  const calls = {
    alert: 0,
    subtitleToast: 0,
    updatePreview: 0,
    v2Render: 0,
    loopModeChange: 0,
    v2LoopChangeEvents: 0,
    backups: [],
  };

  const attachV2LoopSpy = () => {
    if (loopV2 && !loopV2._spied) {
      loopV2._spied = true;
      loopV2.addEventListener("change", () => { calls.v2LoopChangeEvents += 1; });
    }
  };
  if (includeV2) attachV2LoopSpy();

  const timers = [];
  const intervals = [];
  let observerCb = null;

  const winListeners = {};
  const doc = {
    readyState: "complete",
    body: { tagName: "BODY", appendChild() {}, querySelectorAll() { return []; }, querySelector() { return null; } },
    head: { tagName: "HEAD", appendChild() {} },
    documentElement: { classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, dataset: {} },
    addEventListener() {},
    createElement(tag) {
      return {
        tagName: String(tag).toUpperCase(),
        id: "",
        style: {},
        dataset: {},
        textContent: "",
        innerHTML: "",
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
        appendChild(c) { return c; },
        setAttribute() {},
        getAttribute() { return null; },
        addEventListener() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
      };
    },
    getElementById(id) { return els.find((e) => e.id === id) || null; },
    querySelector(sel) { return doc.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      if (sel === "#reels-subtitle-toggle") return [subV1];
      if (sel === "#reels-preview-loop") return [loopV1];
      if (sel === '[data-role="subs"]') return subV2 ? [subV2] : [];
      if (sel === '[data-role="loop"]') return loopV2 ? [loopV2] : [];
      if (sel === '[data-role="overlays"]') return ovV2 ? [ovV2] : [];
      return [];
    },
  };

  class FakeEvent {
    constructor(type, opts = {}) { this.type = type; this.bubbles = !!opts.bubbles; }
  }
  class FakeMutationObserver {
    constructor(cb) { observerCb = cb; }
    observe() {}
    disconnect() {}
  }

  class FakeStorage {
    getItem(k) { return sharedStore.has(k) ? sharedStore.get(k) : null; }
    setItem(k, v) { sharedStore.set(k, String(v)); }
    removeItem(k) { sharedStore.delete(k); }
    clear() { sharedStore.clear(); }
    key(i) { return Array.from(sharedStore.keys())[i] || null; }
    get length() { return sharedStore.size; }
  }
  const localStorage = new FakeStorage();

  const sandbox = {
    console: { log() {}, warn() {}, error() {}, info() {}, debug() {} },
    document: doc,
    Storage: FakeStorage,
    localStorage,
    Event: FakeEvent,
    CustomEvent: FakeEvent,
    MouseEvent: FakeEvent,
    MutationObserver: FakeMutationObserver,
    HTMLElement: function () {},
    Node: { ELEMENT_NODE: 1 },
    URLSearchParams,
    alert() { calls.alert += 1; },
    showToast() { calls.subtitleToast += 1; },
    fetch(url, opts) {
      calls.backups.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
      return Promise.resolve({ ok: true });
    },
    setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; },
    clearTimeout() {},
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval() {},
    requestAnimationFrame(fn) { fn(); return 1; },
    location: { href: "http://127.0.0.1:5179/", search: "", origin: "http://127.0.0.1:5179" },
    __FLOWCUE_CTRL_PORT__: 5180,
    __FLOWCUE_CTRL_TOKEN__: "test-token",
    reelsUpdatePreview() { calls.updatePreview += 1; },
    reelsOnSubtitleToggleChange(cb) {
      calls.updatePreview += 1;
      if (cb && !cb.checked) calls.subtitleToast += 1;
    },
    reelsOnPreviewLoopModeChange() { calls.loopModeChange += 1; },
    ReelsPreviewV2: {
      open() {
        // Simulate VideoKit open resetting loop checkbox to checked=true
        if (loopV2) loopV2.checked = true;
      },
      resetForTaskSwitch() {
        // Simulate task switch resetting checkboxes to checked=true
        if (subV2) subV2.checked = true;
        if (ovV2) ovV2.checked = true;
      },
      render() { calls.v2Render += 1; },
    },
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener() {},
    dispatchEvent(ev) { (winListeners[ev.type] || []).forEach((fn) => fn(ev)); },
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(enhSrc, sandbox, { filename: "reels_flowcue_enhancements.js" });

  return {
    sandbox,
    subV1,
    loopV1,
    getV2: () => ({ subV2, loopV2, ovV2 }),
    mountV2: () => {
      const m = mountV2();
      attachV2LoopSpy();
      if (observerCb) observerCb([{ target: { tagName: "DIV", id: "rpv2" }, addedNodes: [m.subV2] }]);
      return m;
    },
    flushTimers: () => {
      while (timers.length) {
        const t = timers.shift();
        try { t.fn(); } catch (_) {}
      }
    },
    runInterval: () => {
      intervals.forEach((it) => { try { it.fn(); } catch (_) {} });
    },
    calls,
  };
}

// 1) Bootstrap lists include all 3 keys in both LATEST_VALUE_KEYS and inline latestValueKeys
for (const key of ["flowcue_reels_pref_subs", "flowcue_reels_pref_loop", "flowcue_reels_pref_overlays"]) {
  const matches = bootSrc.match(new RegExp(key, "g")) || [];
  assert.ok(matches.length >= 2, `Expected ${key} in BOTH LATEST_VALUE_KEYS and inline latestValueKeys of bootstrap.js (found ${matches.length})`);
}

// 2) First run leaves defaults checked=true and does not overwrite localStorage
const store = new Map();
const env1 = makeEnv(store, { includeV2: true });
assert.strictEqual(env1.subV1.checked, true);
assert.strictEqual(env1.getV2().subV2.checked, true);
assert.strictEqual(env1.loopV1.checked, true);
assert.strictEqual(env1.getV2().loopV2.checked, true);
assert.strictEqual(env1.getV2().ovV2.checked, true);
assert.strictEqual(store.has("flowcue_reels_pref_subs"), false);

// 3) User unchecks V2 subs, V2 loop, V2 overlays -> persists & syncs to V1
const v2_1 = env1.getV2();
v2_1.subV2.checked = false;
v2_1.subV2.dispatchEvent(new env1.sandbox.Event("change"));
v2_1.loopV2.checked = false;
v2_1.loopV2.dispatchEvent(new env1.sandbox.Event("change"));
v2_1.ovV2.checked = false;
v2_1.ovV2.dispatchEvent(new env1.sandbox.Event("change"));

assert.strictEqual(store.get("flowcue_reels_pref_subs"), "0");
assert.strictEqual(store.get("flowcue_reels_pref_loop"), "0");
assert.strictEqual(store.get("flowcue_reels_pref_overlays"), "0");
assert.strictEqual(env1.subV1.checked, false, "V1 subtitle toggle should mirror V2");
assert.strictEqual(env1.loopV1.checked, false, "V1 loop toggle should mirror V2");

env1.flushTimers();
assert.ok(
  env1.calls.backups.some((b) => b.body && b.body.entries && b.body.entries.flowcue_reels_pref_subs === "0" && b.body.entries.flowcue_reels_pref_loop === "0" && b.body.entries.flowcue_reels_pref_overlays === "0"),
  "Backup payload must include all 3 toggle prefs"
);

// 4) Fresh reload with late-mounted V2 -> restores all 3 to false SILENTLY (no alert/toast!)
const env2 = makeEnv(store, { includeV2: false });
assert.strictEqual(env2.subV1.checked, false, "V1 subs restored immediately");
assert.strictEqual(env2.loopV1.checked, false, "V1 loop restored immediately");
assert.strictEqual(env2.calls.alert, 0, "Silent restore must NEVER call alert()");
assert.strictEqual(env2.calls.subtitleToast, 0, "Silent restore must NEVER spam subtitle toast");
assert.ok(env2.calls.updatePreview >= 1, "Silent restore should refresh preview");

// Mount V2 lazily via MutationObserver
const v2_2 = env2.mountV2();
env2.flushTimers();
assert.strictEqual(v2_2.subV2.checked, false, "Late-mounted V2 subs restored");
assert.strictEqual(v2_2.loopV2.checked, false, "Late-mounted V2 loop restored");
assert.strictEqual(v2_2.ovV2.checked, false, "Late-mounted V2 overlays restored");
assert.ok(env2.calls.v2LoopChangeEvents >= 1, "Late-mounted V2 loop should fire change to run syncLoopFlags()");
assert.ok(env2.calls.v2Render >= 1, "Late-mounted V2 restore should call ReelsPreviewV2.render()");
assert.strictEqual(env2.calls.alert, 0);
assert.strictEqual(env2.calls.subtitleToast, 0);

// 5) Task switch & open() & silent setCheck drift all get restored back to saved false
env2.sandbox.ReelsPreviewV2.open();
assert.strictEqual(v2_2.loopV2.checked, false, "open() must keep loop=false");
env2.sandbox.ReelsPreviewV2.resetForTaskSwitch();
assert.strictEqual(v2_2.subV2.checked, false, "resetForTaskSwitch() must keep subs=false");
assert.strictEqual(v2_2.ovV2.checked, false, "resetForTaskSwitch() must keep overlays=false");

// Simulate VideoKit silent setCheck('reels-preview-loop', true) from autosave
env2.loopV1.checked = true;
env2.runInterval();
assert.strictEqual(env2.loopV1.checked, false, "Silent V1 drift back to true must be corrected to saved false");

// 6) User re-enables V1 subs -> persists '1' & mirrors to V2
env2.subV1.checked = true;
env2.subV1.dispatchEvent(new env2.sandbox.Event("change"));
assert.strictEqual(store.get("flowcue_reels_pref_subs"), "1");
assert.strictEqual(v2_2.subV2.checked, true);

// 7) pagehide sends keepalive backup snapshot
const beforePagehide = env2.calls.backups.length;
env2.sandbox.dispatchEvent(new env2.sandbox.Event("pagehide"));
assert.ok(env2.calls.backups.length > beforePagehide, "pagehide should flush toggle backup");

console.log("PASS - Batch Reels preview/export toggle persistence (subs / loop / overlays)");
