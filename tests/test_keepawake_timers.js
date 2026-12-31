// 单元测试：按需抗遮挡保活引擎（flow-proxy.js: Web Lock + 后台 Service Worker 不限频时钟 + 合并 rAF + 闲置零开销）
// 运行：node tests/test_keepawake_timers.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const proxySrc = fs.readFileSync(path.join(__dirname, "..", "extension", "injects", "flow-proxy.js"), "utf8");

function buildProxyHarness({ initialHidden = true } = {}) {
  let nowMs = 1000;
  let nativeHidden = initialHidden;
  let seq = 1;
  const nativeTimeouts = new Map();
  const nativeIntervals = new Map();
  const nativeRafs = new Map();
  const bgTimers = new Map();
  const postedMessages = [];
  const winListeners = new Map();
  const docListeners = new Map();
  const activeLocks = new Set();
  const lockEvents = [];

  let swEnabled = false;
  let nativeTimeoutCalls = 0;
  let nativeIntervalCalls = 0;
  let nativeRafCalls = 0;

  function scheduleNativeTimeout(fn, ms) {
    nativeTimeoutCalls++;
    const id = seq++;
    const requested = Math.max(0, Number(ms) || 0);
    // 模拟 Windows Chrome 被遮挡后 5 分钟进入深度节流：原生定时器被强制推迟到 >= 60000ms
    const effective = nativeHidden ? Math.max(requested, 60000) : requested;
    nativeTimeouts.set(id, { id, due: nowMs + effective, fn });
    return id;
  }

  function clearNativeTimeout(id) {
    nativeTimeouts.delete(id);
  }

  function scheduleNativeInterval(fn, ms) {
    nativeIntervalCalls++;
    const id = seq++;
    const requested = Math.max(0, Number(ms) || 0);
    const effective = nativeHidden ? Math.max(requested, 60000) : requested;
    nativeIntervals.set(id, { id, due: nowMs + effective, interval: effective, fn });
    return id;
  }

  function clearNativeInterval(id) {
    nativeIntervals.delete(id);
  }

  function scheduleNativeRaf(fn) {
    nativeRafCalls++;
    const id = seq++;
    // 窗口被遮挡时，原生 rAF 在 Chrome 中永远不会触发；前台时约 16ms 触发
    nativeRafs.set(id, { id, due: nativeHidden ? Infinity : nowMs + 16, fn });
    return id;
  }

  function clearNativeRaf(id) {
    nativeRafs.delete(id);
  }

  function WindowCtor() {}
  WindowCtor.prototype.addEventListener = function(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  };
  WindowCtor.prototype.removeEventListener = function(type, fn) {
    const arr = winListeners.get(type);
    if (!arr) return;
    const idx = arr.indexOf(fn);
    if (idx !== -1) arr.splice(idx, 1);
  };

  function DocumentCtor() {}
  Object.defineProperties(DocumentCtor.prototype, {
    hidden: { configurable: true, enumerable: true, get: () => nativeHidden },
    webkitHidden: { configurable: true, enumerable: true, get: () => nativeHidden },
    mozHidden: { configurable: true, enumerable: true, get: () => nativeHidden },
    msHidden: { configurable: true, enumerable: true, get: () => nativeHidden },
    visibilityState: { configurable: true, enumerable: true, get: () => (nativeHidden ? "hidden" : "visible") },
    webkitVisibilityState: { configurable: true, enumerable: true, get: () => (nativeHidden ? "hidden" : "visible") }
  });
  DocumentCtor.prototype.hasFocus = function() { return !nativeHidden; };
  DocumentCtor.prototype.addEventListener = function(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  };
  DocumentCtor.prototype.removeEventListener = function(type, fn) {
    const arr = docListeners.get(type);
    if (!arr) return;
    const idx = arr.indexOf(fn);
    if (idx !== -1) arr.splice(idx, 1);
  };

  const doc = new DocumentCtor();
  const win = new WindowCtor();
  win.top = win;
  win.setTimeout = scheduleNativeTimeout;
  win.clearTimeout = clearNativeTimeout;
  win.setInterval = scheduleNativeInterval;
  win.clearInterval = clearNativeInterval;
  win.requestAnimationFrame = scheduleNativeRaf;
  win.cancelAnimationFrame = clearNativeRaf;

  function dispatchWinMessage(data) {
    const list = (winListeners.get("message") || []).slice();
    for (const fn of list) fn({ source: win, data });
  }

  win.postMessage = (msg) => {
    postedMessages.push({ t: nowMs, msg });
    if (msg && msg.sender === "flow-main-timer") {
      if (msg.op === "enable") {
        swEnabled = true;
      } else if (msg.op === "disable") {
        swEnabled = false;
        bgTimers.clear();
      } else if (msg.op === "set" && swEnabled) {
        const ms = Math.max(0, Math.min(60000, Math.round(Number(msg.ms) || 0)));
        bgTimers.set(msg.id, { id: msg.id, due: nowMs + ms });
      } else if (msg.op === "clear") {
        bgTimers.delete(msg.id);
      }
    }
  };

  const nav = {
    locks: {
      request(name, cb) {
        activeLocks.add(name);
        lockEvents.push({ op: "acquire", name });
        return Promise.resolve().then(() => cb({ name })).finally(() => {
          activeLocks.delete(name);
          lockEvents.push({ op: "release", name });
        });
      }
    }
  };

  const sandbox = {
    window: win,
    self: win,
    document: doc,
    Window: WindowCtor,
    Document: DocumentCtor,
    navigator: nav,
    location: { hostname: "docs.google.com", href: "https://docs.google.com/videos/test" },
    performance: { now: () => nowMs },
    console: { log() {}, warn() {}, error() {} },
    Date,
    Math,
    Number,
    Object,
    Array,
    Map,
    Set,
    WeakMap,
    Promise
  };

  vm.runInNewContext(proxySrc, sandbox, { filename: "flow-proxy.js" });

  function advance(deltaMs) {
    const target = nowMs + deltaMs;
    while (true) {
      let nextDue = Infinity;
      let kind = null;
      let entry = null;

      for (const e of bgTimers.values()) {
        if (e.due < nextDue) { nextDue = e.due; kind = "bg"; entry = e; }
      }
      for (const e of nativeTimeouts.values()) {
        if (e.due < nextDue) { nextDue = e.due; kind = "nt"; entry = e; }
      }
      for (const e of nativeIntervals.values()) {
        if (e.due < nextDue) { nextDue = e.due; kind = "ni"; entry = e; }
      }
      for (const e of nativeRafs.values()) {
        if (e.due < nextDue) { nextDue = e.due; kind = "raf"; entry = e; }
      }

      if (nextDue > target) {
        nowMs = target;
        break;
      }
      nowMs = nextDue;
      if (kind === "bg") {
        bgTimers.delete(entry.id);
        dispatchWinMessage({ sender: "flow-isolated-timer", op: "fire", id: entry.id });
      } else if (kind === "nt") {
        nativeTimeouts.delete(entry.id);
        entry.fn();
      } else if (kind === "ni") {
        entry.due = nowMs + entry.interval;
        entry.fn();
      } else if (kind === "raf") {
        nativeRafs.delete(entry.id);
        entry.fn(nowMs);
      }
    }
  }

  return {
    win,
    doc,
    advance,
    postedMessages,
    bgTimers,
    activeLocks,
    lockEvents,
    setNativeHidden: (v) => { nativeHidden = !!v; },
    getStats: () => ({
      swEnabled,
      nativeTimeoutCalls,
      nativeIntervalCalls,
      nativeRafCalls,
      bgTimerCount: bgTimers.size,
      nativeTimeoutCount: nativeTimeouts.size
    }),
    getNow: () => nowMs
  };
}

let passed = 0;
async function t(name, fn) { await fn(); passed++; console.log("ok -", name); }

(async () => {
  await t("idle mode has zero flow-main-timer messages and passes timers straight to native APIs", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    assert.strictEqual(h.win.__flowKeepAwakeActive, false);
    assert.strictEqual(h.doc.hidden, true);
    assert.strictEqual(h.doc.visibilityState, "hidden");

    let fired = 0;
    h.win.setTimeout(() => { fired++; }, 200);
    h.win.setInterval(() => { fired++; }, 200);
    h.win.requestAnimationFrame(() => { fired++; });

    assert.strictEqual(h.postedMessages.length, 0, "idle mode must post zero timer messages");
    assert.strictEqual(h.getStats().nativeTimeoutCalls, 1);
    assert.strictEqual(h.getStats().nativeIntervalCalls, 1);
    assert.strictEqual(h.getStats().nativeRafCalls, 1);
    h.advance(1000);
    assert.strictEqual(fired, 0, "idle occluded timers must remain natively throttled");
  });

  await t("occluded setTimeout fires promptly via SW timer and executes exactly once even if native timer fires later", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    h.win.__flowSetKeepAwake(true);
    assert.strictEqual(h.doc.hidden, false);
    assert.strictEqual(h.doc.visibilityState, "visible");
    assert.strictEqual(h.win.__flowNativeIsHidden(), true);

    let count = 0;
    let receivedArg = null;
    h.win.setTimeout((v) => { count++; receivedArg = v; }, 200, "hello");

    h.advance(199);
    assert.strictEqual(count, 0);
    h.advance(1);
    assert.strictEqual(count, 1, "must fire at 200ms via SW clock despite 60s native throttle");
    assert.strictEqual(receivedArg, "hello");

    // 推进超过 60s，确认原生定时器已被清除、绝不会二次触发
    h.advance(65000);
    assert.strictEqual(count, 1, "callback must run exactly once");
    assert.strictEqual(h.getStats().nativeTimeoutCount, 0);
  });

  await t("clearTimeout cancels both native and SW timers and never runs callback", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    h.win.__flowSetKeepAwake(true);

    let fired = false;
    const id = h.win.setTimeout(() => { fired = true; }, 300);
    assert.strictEqual(h.getStats().bgTimerCount, 1);

    h.win.clearTimeout(id);
    assert.strictEqual(h.getStats().bgTimerCount, 0);
    assert.strictEqual(h.getStats().nativeTimeoutCount, 0);
    assert.ok(h.postedMessages.some(m => m.msg.op === "clear" && m.msg.id === id));

    h.advance(65000);
    assert.strictEqual(fired, false);
  });

  await t("occluded setInterval ticks repeatedly via SW timer and stops cleanly on clearInterval", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    h.win.__flowSetKeepAwake(true);

    let ticks = 0;
    const iv = h.win.setInterval(() => { ticks++; }, 150);

    h.advance(460);
    assert.strictEqual(ticks, 3, `expected 3 ticks in 460ms, got ${ticks}`);

    h.win.clearInterval(iv);
    h.advance(1000);
    assert.strictEqual(ticks, 3, "no ticks after clearInterval");
  });

  await t("occluded requestAnimationFrame coalesces multiple callbacks into 1 SW tick (~65ms) and stops messaging when empty", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    h.win.__flowSetKeepAwake(true);

    const beforeMsgs = h.postedMessages.length;
    const ran = [];
    h.win.requestAnimationFrame(() => ran.push("a"));
    h.win.requestAnimationFrame(() => ran.push("b"));
    const cId = h.win.requestAnimationFrame(() => ran.push("c"));
    h.win.cancelAnimationFrame(cId);

    const setMsgs = h.postedMessages.slice(beforeMsgs).filter(m => m.msg.op === "set");
    assert.strictEqual(setMsgs.length, 1, "3 rAF calls must coalesce into exactly 1 SW timer");
    assert.strictEqual(setMsgs[0].msg.ms, 65);

    h.advance(65);
    assert.deepStrictEqual(ran, ["a", "b"], "a and b must flush together; cancelled c must not run");

    const afterFlushMsgs = h.postedMessages.length;
    h.advance(5000);
    assert.strictEqual(h.postedMessages.length, afterFlushMsgs, "once pendingFrames is empty, zero timer messages may be posted");
  });

  await t("__flowDelay resolves promptly via SW timer when active & occluded", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    h.win.__flowSetKeepAwake(true);

    let resolved = false;
    const p = h.win.__flowDelay(120).then(() => { resolved = true; });
    h.advance(119);
    await Promise.resolve();
    assert.strictEqual(resolved, false);
    h.advance(1);
    await p;
    assert.strictEqual(resolved, true);
  });

  await t("Web Lock is acquired on __flowSetKeepAwake(true) and released cleanly on __flowSetKeepAwake(false)", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    const flushMicrotasks = () => new Promise((r) => setImmediate(r));

    h.win.__flowSetKeepAwake(true);
    await flushMicrotasks();
    assert.strictEqual(h.activeLocks.size, 1, "Web Lock must be held while keep-awake is active");
    assert.ok(h.postedMessages.some(m => m.msg.op === "enable"));

    h.win.__flowSetKeepAwake(false);
    await flushMicrotasks();
    assert.strictEqual(h.activeLocks.size, 0, "Web Lock must be released when keep-awake is disabled");
    assert.ok(h.postedMessages.some(m => m.msg.op === "disable"));
    assert.strictEqual(h.doc.hidden, true, "native visibility must be restored when idle");

    // 同步快速启停（在 locks.request 回调尚未执行前就关闭）也必须自动释放锁，不发生锁泄漏
    h.win.__flowSetKeepAwake(true);
    h.win.__flowSetKeepAwake(false);
    await flushMicrotasks();
    assert.strictEqual(h.activeLocks.size, 0, "rapid true->false toggle must not leak Web Lock");
  });

  await t("passive mode keeps Web Lock held to prevent tab freezing while disabling SW timers/rAF & occluded spoofing", async () => {
    const h = buildProxyHarness({ initialHidden: true });
    const flushMicrotasks = () => new Promise((r) => setImmediate(r));

    h.win.__flowSetKeepAwake(true);
    await flushMicrotasks();
    assert.strictEqual(h.activeLocks.size, 1);
    assert.strictEqual(h.win.__flowKeepAwakeActive, true);
    assert.strictEqual(h.win.__flowKeepAwakeMode, "active");
    assert.strictEqual(h.getStats().swEnabled, true);

    const disableCountBefore = h.postedMessages.filter(m => m.msg.op === "disable").length;
    const msgCountBefore = h.postedMessages.length;

    // 切入 passive 模式：关闭后台高频时钟与 rAF，但仍保持 Web Lock 防冻结
    h.win.__flowSetKeepAwake("passive");
    await flushMicrotasks();
    assert.strictEqual(h.win.__flowKeepAwakeMode, "passive");
    assert.strictEqual(h.win.__flowKeepAwakeActive, false);
    assert.strictEqual(h.getStats().swEnabled, false);
    assert.strictEqual(h.doc.hidden, true, "passive mode must restore real hidden state so Runow pauses occluded animations");
    assert.strictEqual(h.activeLocks.size, 1, "Web Lock MUST stay held in passive mode!");
    assert.strictEqual(h.postedMessages.filter(m => m.msg.op === "disable").length, disableCountBefore + 1);

    const afterPassiveMsgs = h.postedMessages.length;
    h.win.setTimeout(() => {}, 200);
    h.win.requestAnimationFrame(() => {});
    assert.strictEqual(h.postedMessages.length, afterPassiveMsgs, "passive mode must emit ZERO flow-main-timer messages");
    assert.ok(afterPassiveMsgs > msgCountBefore);

    // 最终关闭：释放 Web Lock
    h.win.__flowSetKeepAwake(false);
    await flushMicrotasks();
    assert.strictEqual(h.win.__flowKeepAwakeMode, "off");
    assert.strictEqual(h.activeLocks.size, 0, "Web Lock must release when returning to off");
  });

  await t("muse.ai host keeps keep-awake/WebLock/SW timers active without installing Flow webpack or hasOwnProperty hooks", async () => {
    const winListeners = new Map();
    const docListeners = new Map();
    const posted = [];
    const activeLocks = new Set();
    let nowMs = 1000;
    let swEnabled = false;
    const bgTimers = new Map();

    function WindowCtor() {}
    WindowCtor.prototype.addEventListener = function(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    };
    WindowCtor.prototype.removeEventListener = function() {};
    function DocumentCtor() {}
    Object.defineProperties(DocumentCtor.prototype, {
      hidden: { configurable: true, enumerable: true, get: () => true },
      visibilityState: { configurable: true, enumerable: true, get: () => "hidden" },
    });
    DocumentCtor.prototype.hasFocus = () => false;
    DocumentCtor.prototype.addEventListener = function(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    };
    DocumentCtor.prototype.removeEventListener = function() {};

    const origHasOwn = Object.prototype.hasOwnProperty;
    const win = new WindowCtor();
    win.top = win;
    win.setTimeout = () => 1;
    win.clearTimeout = () => {};
    win.setInterval = () => 2;
    win.clearInterval = () => {};
    win.postMessage = (msg) => {
      posted.push(msg);
      if (msg && msg.sender === "flow-main-timer") {
        if (msg.op === "enable") swEnabled = true;
        else if (msg.op === "disable") { swEnabled = false; bgTimers.clear(); }
        else if (msg.op === "set" && swEnabled) bgTimers.set(msg.id, msg);
      }
    };
    const sandbox = {
      window: win,
      self: win,
      document: new DocumentCtor(),
      Window: WindowCtor,
      Document: DocumentCtor,
      navigator: {
        locks: {
          request(name, cb) {
            activeLocks.add(name);
            return Promise.resolve().then(() => cb({ name })).finally(() => activeLocks.delete(name));
          }
        }
      },
      location: { hostname: "muse.ai", href: "https://muse.ai/thread/new" },
      performance: { now: () => nowMs },
      console: { log() {}, warn() {}, error() {} },
      Date, Math, Number, Object, Array, Map, Set, WeakMap, Promise
    };

    vm.runInNewContext(proxySrc, sandbox, { filename: "flow-proxy.js" });
    assert.strictEqual(typeof win.__flowSetKeepAwake, "function", "muse.ai must get __flowSetKeepAwake");
    assert.strictEqual(typeof win.__flowDelay, "function", "muse.ai must get __flowDelay");
    assert.strictEqual(typeof win.__flowNativeIsHidden, "function", "muse.ai must get __flowNativeIsHidden");
    assert.strictEqual(win.__flowNativeIsHidden(), true, "muse.ai must expose real native hidden state");
    assert.strictEqual(win.webpackChunk_N_E, undefined, "muse.ai MUST NOT install Google Flow webpackChunk_N_E hook");
    assert.strictEqual(Object.prototype.hasOwnProperty, origHasOwn, "muse.ai MUST NOT hook Object.prototype.hasOwnProperty");

    win.__flowSetKeepAwake("active");
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(win.__flowKeepAwakeActive, true);
    assert.strictEqual(swEnabled, true);
    assert.strictEqual(activeLocks.size, 1);
    assert.ok(posted.some(m => m.op === "enable"));

    win.__flowSetKeepAwake("passive");
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(win.__flowKeepAwakeActive, false);
    assert.strictEqual(swEnabled, false);
    assert.strictEqual(activeLocks.size, 1);

    win.__flowSetKeepAwake(false);
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(activeLocks.size, 0);
  });

  console.log(`\nAll ${passed} keep-awake timer test groups passed.`);
})();
