"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.resolve(__dirname, "..");
const uiSrc = fs.readFileSync(path.join(ROOT, "extension/injects/ui.js"), "utf8");
const proxySrc = fs.readFileSync(path.join(ROOT, "extension/injects/flow-proxy.js"), "utf8");

// ── Test 1: Extract & unit-test collectFlowFailureSnapshot / detectNewFlowFailure from ui.js ──
function extractBetween(src, startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  assert(s !== -1, `Missing startMarker: ${startMarker}`);
  const e = src.indexOf(endMarker, s);
  assert(e !== -1, `Missing endMarker: ${endMarker}`);
  return src.slice(s, e);
}

const failSnippet = extractBetween(
  uiSrc,
  "const FLOW_TILE_FAIL_HEADING_RE =",
  "async function runBatch("
);

function makeFakeEl({ tagName = "DIV", text = "", attrs = {}, children = [], parent = null, classes = [] } = {}) {
  const el = {
    tagName: String(tagName).toUpperCase(),
    textContent: text,
    innerText: text,
    parentElement: parent,
    children: [],
    className: classes.join(" "),
    attributes: attrs,
    matches(sel) {
      return sel.split(",").map(s => s.trim()).some(part => {
        if (!part) return false;
        if (part.startsWith("#")) return attrs.id === part.slice(1);
        if (part.startsWith(".")) return classes.includes(part.slice(1));
        if (part.startsWith("[role='")) return attrs.role === part.slice(7, -2);
        if (part.startsWith("[class*='")) {
          const needle = part.slice(9, -2);
          return this.className.includes(needle);
        }
        return this.tagName === part.toUpperCase();
      });
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (cur.matches(sel)) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = node => {
        for (const ch of (node.children || [])) {
          if (ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    }
  };
  for (const c of children) {
    c.parentElement = el;
    el.children.push(c);
  }
  return el;
}

{
  const mainEl = makeFakeEl({ tagName: "MAIN" });
  const rootBody = makeFakeEl({ tagName: "BODY", children: [mainEl] });
  const fakeDoc = {
    body: rootBody,
    querySelector: sel => (sel === "main" ? mainEl : rootBody.querySelector(sel)),
    querySelectorAll: sel => rootBody.querySelectorAll(sel),
  };

  const sandbox = { document: fakeDoc, console };
  vm.createContext(sandbox);
  vm.runInContext(
    `${failSnippet}\nthis.__exports = { collectFlowFailureSnapshot, detectNewFlowFailure };`,
    sandbox
  );
  const { collectFlowFailureSnapshot, detectNewFlowFailure } = sandbox.__exports;

  // Baseline: 1 healthy video tile + 1 old pre-existing failed tile
  const videoChild = makeFakeEl({ tagName: "VIDEO" });
  const healthyTile = makeFakeEl({ tagName: "FLOW-GRID-TILE-CONTAINER", text: "生成完成", children: [videoChild] });
  const oldFailTile = makeFakeEl({ tagName: "FLOW-GRID-TILE-CONTAINER", text: "失败\n旧失败记录" });
  healthyTile.parentElement = mainEl;
  oldFailTile.parentElement = mainEl;
  mainEl.children.push(healthyTile, oldFailTile);

  const preSnap = collectFlowFailureSnapshot();
  assert.strictEqual(preSnap.count, 1, "Should count only the 1 pre-existing failed tile");
  assert.strictEqual(detectNewFlowFailure(preSnap), null, "No new failure before new tile appears");

  // Exact failure card text from user's screenshot!
  const newFailTile = makeFakeEl({
    tagName: "FLOW-GRID-TILE-CONTAINER",
    text: "失败\n我们发现了一些异常活动。请稍等片刻，然后重试，或访问 帮助中心 了解详情。\n我们将退还本次生成的费用。",
  });
  newFailTile.parentElement = mainEl;
  mainEl.children.push(newFailTile);

  const det1 = detectNewFlowFailure(preSnap);
  assert(det1 && det1.detected && det1.source === "dom_tile", "Must immediately detect new Chinese unusual-activity failure card");
  assert(/异常活动|失败/.test(det1.reason), `Unexpected fail reason: ${det1.reason}`);

  // Also test snackbar/alert toast detection when no new tile exists
  mainEl.children.pop();
  assert.strictEqual(detectNewFlowFailure(preSnap), null);
  const toastAlert = makeFakeEl({
    tagName: "DIV",
    attrs: { role: "alert" },
    text: "致命错误：无法生成该视频，请稍后重试",
  });
  toastAlert.parentElement = rootBody;
  rootBody.children.push(toastAlert);
  const det2 = detectNewFlowFailure(preSnap);
  assert(det2 && det2.detected && det2.source === "dom_toast", "Must detect post-submit fatal error toast");

  console.log("PASS - Test 1: Flow DOM failure card & fatal error toast incremental detection");
}

// ── Test 2: Verify forced probePoints bypasses 3s cache & waits for live balance change ──
{
  const probeSnippet = extractBetween(
    uiSrc,
    "function parseCreditNumber(",
    "function countMediaTiles("
  );

  let panelOpen = false;
  let avatarClicks = 0;
  let readAttemptsAfterOpen = 0;
  let simulatedPoints = 50;

  const panelEl = {
    querySelectorAll: () => [],
  };
  const closeBtn = {
    click() { panelOpen = false; }
  };
  const avatarBtn = {
    click() {
      avatarClicks++;
      panelOpen = true;
      readAttemptsAfterOpen = 0;
    }
  };
  const fakeDoc = {
    querySelector(sel) {
      if (sel.includes("credits-count")) {
        if (!panelOpen) return { textContent: "50" }; // STALE hidden/cached badge in DOM!
        readAttemptsAfterOpen++;
        // Simulate Angular updating the panel credit balance from 50 -> 20 on the 2nd poll tick!
        return { textContent: String(readAttemptsAfterOpen >= 2 ? simulatedPoints : 50) };
      }
      if (sel.includes("header-user-button")) return avatarBtn;
      if (sel.includes("close-button")) return panelOpen ? closeBtn : null;
      if (sel.includes("flow-account-panel")) return panelOpen ? panelEl : null;
      return null;
    },
    querySelectorAll() { return []; },
    dispatchEvent() {},
  };

  const sandbox = {
    document: fakeDoc,
    console,
    Date,
    Number,
    String,
    Math,
    KeyboardEvent: function (t, o) { this.type = t; Object.assign(this, o); },
    isVidsPage: () => false,
    readEmailCheap: () => "test@gmail.com",
    exactEmailIn: () => "test@gmail.com",
    sleep: () => Promise.resolve(),
    log: () => {},
    cachedEmail: "",
    cachedPoints: 50,
    lastProbeAt: Date.now(), // Within 3s cache window!
    probing: null,
  };
  vm.createContext(sandbox);
  vm.runInContext(
    `${probeSnippet}\nthis.__exports = { probePoints, getCachedPoints: () => cachedPoints };`,
    sandbox
  );

  (async () => {
    const { probePoints } = sandbox.__exports;

    // 1) Non-forced probe within 3s returns cached 50 without clicking avatar
    const pCached = await probePoints();
    assert.strictEqual(pCached, 50);
    assert.strictEqual(avatarClicks, 0);

    // 2) Forced probe after video spent 30 pts MUST ignore 3s cache, click avatar, wait past stale 50, and read 20!
    simulatedPoints = 20;
    const pFresh = await probePoints({ force: true, expectChangeFrom: 50, settleWaitMs: 0 });
    assert.strictEqual(pFresh, 20, `Expected fresh points=20, got ${pFresh}`);
    assert.strictEqual(avatarClicks, 1, "Forced probe must re-open avatar menu to refresh live balance");
    console.log("PASS - Test 2: probePoints({ force: true }) bypasses 3s cache & reads live 50 -> 20 balance");

    // 3) Test clearFlowMedia pageReadyTimeoutMs (immediate when loaded, waits when slow, times out when stuck)
    const clearSnippet = extractBetween(
      uiSrc,
      "function isFlowWorkspaceReady()",
      "const pendingLocalImageReads = new Map();"
    );
    let workspaceReady = true;
    let fakeNow = 100000;
    const clearFakeDoc = {
      activeElement: null,
      body: {},
      querySelector(sel) {
        if (workspaceReady && sel.includes(".base-prompt-box")) return { tagName: "DIV" };
        return null;
      },
      querySelectorAll() { return []; },
      dispatchEvent() {},
    };
    const clearSandbox = {
      document: clearFakeDoc,
      window: { focus() {} },
      console,
      Date: { now: () => fakeNow },
      Number,
      String,
      Math,
      countMediaTiles: () => 0,
      ensureFlowAgentModeOff: async () => ({ wasOn: false, closed: false }),
      findConfirmDeleteButton: () => null,
      findSelectionDeleteButton: () => null,
      fireKey: () => {},
      clearProjectUploadRegistry: () => {},
      scrollFlowGridToTop: () => {},
      log: () => {},
      sleep: async (ms) => { fakeNow += ms; },
    };
    vm.createContext(clearSandbox);
    vm.runInContext(
      `${clearSnippet}\nthis.__clearExports = { clearFlowMedia, isFlowWorkspaceReady };`,
      clearSandbox
    );
    const { clearFlowMedia } = clearSandbox.__clearExports;

    // 3a) Already loaded -> finishes immediately without waiting 30s
    workspaceReady = true;
    const t0 = fakeNow;
    const resReady = await clearFlowMedia({ waitForRenderMs: 0, pageReadyTimeoutMs: 30000 });
    assert.strictEqual(resReady.success, true);
    assert.strictEqual(resReady.timedOut, undefined);
    assert(fakeNow - t0 < 1000, `Already loaded page should finish immediately, took ${fakeNow - t0}ms`);

    // 3b) Stuck unloaded past 30s -> returns timedOut: true right around 30s
    workspaceReady = false;
    const t1 = fakeNow;
    const resStuck = await clearFlowMedia({ waitForRenderMs: 1800, pageReadyTimeoutMs: 30000 });
    assert.strictEqual(resStuck.success, false);
    assert.strictEqual(resStuck.timedOut, true);
    assert(fakeNow - t1 >= 30000 && fakeNow - t1 <= 30600, `Expected 30s timeout, got ${fakeNow - t1}ms`);
    console.log("PASS - Test 3: clearFlowMedia 30s pageReadyTimeoutMs (instant when ready, timedOut at 30s when stuck)");

    // 4) Static verification of 30s / 60s / 5s / 90s wiring + single-socket race fix in ui.js and flow-proxy.js
    assert(uiSrc.includes("failFastSec") && uiSrc.includes("p.fail_fast_sec"), "ui.js must wire failFastSec (5s)");
    assert(uiSrc.includes("maxWaitSec") && uiSrc.includes("p.max_wait_sec"), "ui.js must wire maxWaitSec (90s)");
    assert(uiSrc.includes("page_ready_timeout_sec"), "ui.js must wire page_ready_timeout_sec (30s)");
    assert(uiSrc.includes("result.timed_out = true"), "ui.js uploadPathsToFlow must flag timed_out on 60s timeout");
    assert(uiSrc.includes("failedFastOrTimedOut") && uiSrc.includes("hasMoreLinesOrRows"), "ui.js must skip redundant inter-task delay on fail-fast/timeout/last-task");
    assert(uiSrc.includes("flow-task-media-failed"), "ui.js must listen to flow-task-media-failed");
    assert(uiSrc.includes("postRunPoints") && uiSrc.includes("remaining_points: postRunPoints"), "ui.js must include refreshed remaining_points in hosted_batch_finished");
    assert(proxySrc.includes("flow-task-media-failed"), "flow-proxy.js must dispatch flow-task-media-failed on RPC/media errors");
    assert(!uiSrc.includes("setTimeout(() => connect(), 1500);"), "ui.js must NOT schedule an untracked setTimeout(() => connect(), 1500)");
    assert(uiSrc.includes("scheduleReconnect(1500);"), "ui.js must track startup connect in reconnectTimer via scheduleReconnect(1500)");
    assert(uiSrc.includes("if (socket && (socket.readyState === 0 || socket.readyState === 1))"), "ui.js connect() must guard against opening a 2nd socket while one is active");

    // 5) Test applyTitleBadge deduplicates repeated [FC-3U323] 📍📍 [FC-3U323] titles
    const badgeSnippet = extractBetween(
      uiSrc,
      "const TITLE_BADGE_RE =",
      "// 在页面上显示醒目的定位横幅"
    );
    const badgeSandbox = {
      document: { title: "[FC-3U323] 📍📍 [FC-3U323] 邓羽专用 - Google Flow" },
      identity: { instance_id: "FC-3U323", instance_name: "" },
      Date,
      setInterval: () => 1,
      clearInterval: () => {},
    };
    vm.createContext(badgeSandbox);
    vm.runInContext(
      `${badgeSnippet}\nbridgeActive = true;\napplyTitleBadge();\nthis.__title = document.title;`,
      badgeSandbox
    );
    assert.strictEqual(badgeSandbox.__title, "[FC-3U323] 邓羽专用 - Google Flow", `Expected clean single badge, got ${badgeSandbox.__title}`);
    console.log("PASS - Test 4 & 5: Single-socket race fix, title badge dedup & 30s/60s/5s/90s wiring verified");
    console.log("\nALL FLOW FAIL-FAST & POINTS REFRESH JS TESTS PASSED!");
  })().catch(err => {
    console.error(err);
    process.exit(1);
  });
}
