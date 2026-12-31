// 单元测试：Google Flow 720P 原片直链解析 (as29s) 与 /asb/=mm,22,18,15 防 360P 降级兜底
// 运行：node tests/test_flow_original_720p_download.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const ROOT = path.join(__dirname, "..");
const proxySrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "flow-proxy.js"), "utf8");
const uiSrc = fs.readFileSync(path.join(ROOT, "extension", "injects", "ui.js"), "utf8");

function extractBlock(src, startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = endMarker ? src.indexOf(endMarker, s) : src.length;
  assert.ok(s !== -1 && e !== -1 && e > s, `未能定位代码段: ${startMarker} -> ${endMarker}`);
  return src.slice(s, e);
}

const PROJ_UUID = "11111111-1111-4111-8111-111111111111";
const VID_UUID = "22222222-2222-4222-8222-222222222222";
const VID_UUID_OTHER = "33333333-3333-4333-8333-333333333333";
const IMG_UUID = "44444444-4444-4444-8444-444444444444";
const ASB_TOKEN = "FAKE_ASB_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789_abcdefghijklmnopqrstuvwxyz_9876543210";
const ASB_URL = `https://flow.google.com/asb/${ASB_TOKEN}=mm,22,18,15`;
const ORIG_URL = `https://flow-content.google/video/${VID_UUID}?Expires=1800000000&KeyName=labs-flow-prod-cdn-key&Signature=FAKE_SIG_12345678`;
const OTHER_ORIG_URL = `https://flow-content.google/video/${VID_UUID_OTHER}?Expires=1800000000&KeyName=labs-flow-prod-cdn-key&Signature=FAKE_SIG_87654321`;
const FAKE_AT = "FAKE_XSRF_TOKEN_VALUE:1800000000000";

function makeAs29sBody({ uuid, videoUrl, prompt = "Padre sabio hablando en estudio", size = 7943848, model = "macaron_cookie_i2v_10s" }) {
  const thumbUrl = `https://storage.googleapis.com/ai-sandbox-videofx/image/${uuid}?GoogleAccessId=svc&Expires=1800000001&Signature=FAKE_IMG_SIG`;
  const inner = [
    uuid,
    PROJ_UUID,
    "55555555-5555-4555-8555-555555555555",
    null,
    null,
    [[1800000000, 1], prompt, null, null, null, null, [null, [[model, 2]]], null, [3], 1, thumbUrl, [], null, size],
    null,
    [[null, 1, null, null, null, null, null, prompt, videoUrl || null, null, null, null, model]],
  ];
  const escapedInner = JSON.stringify(inner)
    .replace(/=/g, "\\u003d")
    .replace(/&/g, "\\u0026");
  const outer = JSON.stringify([["wrb.fr", "as29s", escapedInner, null, null, null, "generic"]]);
  return `)]}'\n\n${outer.length}\n${outer}\n`;
}

// ---------------------------------------------------------------------------
// Part 1: 测试 flow-proxy.js 的 BoQ 上下文捕获、asb->UUID 索引、as29s 解析
// ---------------------------------------------------------------------------
function createProxyHarness(fetchImpl) {
  const logs = [];
  const dispatched = [];
  class FakeEventTarget {
    constructor() { this._l = {}; }
    addEventListener(t, fn) { (this._l[t] = this._l[t] || []).push(fn); }
    removeEventListener(t, fn) { this._l[t] = (this._l[t] || []).filter(f => f !== fn); }
    dispatchEvent(ev) { dispatched.push(ev); return true; }
  }
  class FakeCustomEvent {
    constructor(type, init) { this.type = type; this.detail = init?.detail; }
  }
  class FakeXHR extends FakeEventTarget {
    open(m, u) { this._m = m; this._u = u; }
    send(b) { this.status = 200; this.responseText = ""; }
  }
  const win = {
    location: {
      href: `https://flow.google.com/project/${PROJ_UUID}?hl=zh-CN`,
      origin: "https://flow.google.com",
      hostname: "flow.google.com",
      pathname: `/project/${PROJ_UUID}`,
      search: "?hl=zh-CN",
    },
    fetch: fetchImpl,
    XMLHttpRequest: FakeXHR,
    CustomEvent: FakeCustomEvent,
    URL,
    URLSearchParams,
    AbortController,
    document: { visibilityState: "visible", hasFocus: () => true, addEventListener: () => {} },
    navigator: {},
    dispatchEvent: (ev) => { dispatched.push(ev); return true; },
    addEventListener: () => {},
    console: {
      log: (...a) => logs.push(a.join(" ")),
      warn: (...a) => logs.push(a.join(" ")),
      error: (...a) => logs.push(a.join(" ")),
    },
    setTimeout,
    clearTimeout,
    setInterval: () => 0,
    clearInterval: () => {},
    Promise,
    Object,
    Array,
    Map,
    Set,
    RegExp,
    JSON,
    Math,
    Date,
    Number,
    String,
    Boolean,
    Error,
    TypeError,
    decodeURIComponent,
    encodeURIComponent,
  };
  win.window = win;
  win.self = win;
  win.top = win;
  win.globalThis = win;
  vm.createContext(win);
  vm.runInContext(proxySrc, win);
  return { win, logs, dispatched };
}

async function testFlowProxy() {
  const seenCalls = [];
  const { win, logs } = createProxyHarness(async (url, init) => {
    const u = String(url);
    seenCalls.push({ url: u, method: init?.method || "GET", body: init?.body || "" });
    if (u.includes("rpcids=nzlxg")) {
      const body = `)]}'\n\n50\n[["wrb.fr","nzlxg","[20]",null,null,null,"generic"]]\n`;
      return { ok: true, status: 200, headers: { get: () => "text/plain" }, text: async () => body, clone() { return this; } };
    }
    if (u.includes("rpcids=WuwhI")) {
      // 返回一个包含 VID_UUID + ASB_URL 与嵌套兄弟项 VID_UUID_OTHER 的列表帧
      const inner = [
        [VID_UUID, PROJ_UUID, [ASB_URL], [VID_UUID_OTHER, PROJ_UUID, ["https://flow.google.com/asb/OTHER_TOKEN_123456789012345678901234=mm,22,18,15"]]],
      ];
      const outer = JSON.stringify([["wrb.fr", "WuwhI", JSON.stringify(inner), null, null, null, "generic"]]);
      const body = `)]}'\n\n${outer.length}\n${outer}\n`;
      return { ok: true, status: 200, headers: { get: () => "text/plain" }, text: async () => body, clone() { return this; } };
    }
    if (u.includes("rpcids=as29s")) {
      const params = new URLSearchParams(String(init?.body || ""));
      assert.strictEqual(params.get("at"), FAKE_AT, "as29s 必须携带当前会话的 at 字段");
      const reqArr = JSON.parse(params.get("f.req"));
      const reqId = JSON.parse(reqArr[0][0][1])[0];
      assert.strictEqual(reqArr[0][0][0], "as29s");
      assert.strictEqual(reqArr[0][0][3], "generic");
      if (reqId === VID_UUID) {
        const body = makeAs29sBody({ uuid: VID_UUID, videoUrl: ORIG_URL });
        return { ok: true, status: 200, text: async () => body };
      }
      if (reqId === IMG_UUID) {
        // 图片没有 flow-content.google/video/ 直链
        const body = makeAs29sBody({ uuid: IMG_UUID, videoUrl: null });
        return { ok: true, status: 200, text: async () => body };
      }
      return { ok: false, status: 404, text: async () => "" };
    }
    return { ok: false, status: 404, text: async () => "" };
  });

  // 未捕获上下文前调用应返回 MISSING_XSRF
  const before = await win.__flowProxyResolveOriginalVideo(VID_UUID);
  assert.strictEqual(before.ok, false);
  assert.strictEqual(before.error, "MISSING_XSRF");

  // 1) 触发一次页面 nzlxg 拦截，捕获 endpoint/bl/f.sid/hl 与编码后的 at
  await win.fetch(
    `https://flow.google.com/_/LabsAiSandboxUi/data/batchexecute?rpcids=nzlxg&source-path=%2Fproject%2F${PROJ_UUID}&bl=boq_labs-ai-sandbox-frontend_test&f.sid=-123456&hl=zh-CN&_reqid=1001&rt=c`,
    { method: "POST", body: `f.req=%5B%5D&at=${encodeURIComponent(FAKE_AT)}&` }
  );

  // 确保 at 不被挂到 window 也不被打印
  assert.ok(!Object.keys(win).some(k => String(win[k] || "").includes(FAKE_AT)), "at 不得暴露在 window 上");
  assert.ok(!logs.some(l => l.includes(FAKE_AT)), "at 不得打印到日志");

  // 2) 触发一次 WuwhI 拦截，测试 asb->UUID 索引（且不跨兄弟项污染）
  await win.fetch(
    `https://flow.google.com/_/LabsAiSandboxUi/data/batchexecute?rpcids=WuwhI&source-path=%2Fproject%2F${PROJ_UUID}`,
    { method: "POST", body: "f.req=%5B%5D" }
  );
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(win.__flowProxyLookupUuidForAsb(ASB_TOKEN), VID_UUID);
  assert.strictEqual(win.__flowProxyLookupUuidForAsb("OTHER_TOKEN_123456789012345678901234"), VID_UUID_OTHER);

  // 3) 拒绝 project UUID 与非法 UUID
  assert.strictEqual((await win.__flowProxyResolveOriginalVideo(PROJ_UUID)).error, "PROJECT_UUID");
  assert.strictEqual((await win.__flowProxyResolveOriginalVideo("not-a-uuid")).error, "INVALID_UUID");

  // 4) 正常解析 as29s 返回的 GCS 原片直链（自动反转义 \u003d / \u0026，忽略图片缩略图）
  const okRes = await win.__flowProxyResolveOriginalVideo(VID_UUID);
  assert.strictEqual(okRes.ok, true);
  assert.strictEqual(okRes.mediaId, VID_UUID);
  assert.strictEqual(okRes.url, ORIG_URL);
  assert.strictEqual(okRes.fileSize, 7943848);
  assert.strictEqual(okRes.modelKey, "macaron_cookie_i2v_10s");
  assert.ok(okRes.promptSnippet.includes("Padre sabio"));
  const as29sCall = seenCalls.find(c => c.url.includes("rpcids=as29s"));
  assert.ok(as29sCall.url.startsWith("https://flow.google.com/_/LabsAiSandboxUi/data/batchexecute?"));
  assert.ok(as29sCall.url.includes("bl=boq_labs-ai-sandbox-frontend_test"));
  assert.ok(as29sCall.url.includes("f.sid=-123456"));
  assert.ok(as29sCall.url.includes("rt=c"));

  // 5) 图片 UUID 仅有 storage.googleapis.com/.../image/，必须返回 NO_VIDEO_URL
  const imgRes = await win.__flowProxyResolveOriginalVideo(IMG_UUID);
  assert.strictEqual(imgRes.ok, false);
  assert.strictEqual(imgRes.error, "NO_VIDEO_URL");

  assert.ok(!logs.some(l => l.includes(FAKE_AT)), "全程日志不得泄漏 at");
  console.log("ok - Part 1: flow-proxy.js BoQ 上下文捕获、asb→UUID 索引与 as29s 解析全部通过");
}

// ---------------------------------------------------------------------------
// Part 2: 测试 ui.js 的 resolveBestFlowDownloadUrl 与 triggerAutoDownload
// ---------------------------------------------------------------------------
const urlHelpersCode = extractBlock(
  uiSrc,
  "  // 校验 Flow CDN 视频 URL 是否携带完整签名参数",
  "  function queryVideoTileElements("
);
const resolveAndTriggerCode = extractBlock(
  uiSrc,
  "  const FLOW_MEDIA_UUID_RE =",
  "  // 记录每个视频图块的悬停唤醒次数与时间戳"
);

function createUiHarness({ as29sImpl, lookupImpl, fetchImpl, probeMap, domVideos = [], maxWaitMs = 120 } = {}) {
  const logs = [];
  const sentDownloads = [];
  const statusUpdates = [];
  const downloadedUrlsSet = new Set();
  const seenVideoIdentitySet = new Set();
  const discoveredVideoUrlsById = new Map();
  const inFlightOrCompletedDownloads = new Set();

  const ctx = {
    location: { pathname: `/project/${PROJ_UUID}`, origin: "https://flow.google.com" },
    URL,
    URLSearchParams,
    AbortController,
    Set,
    Map,
    Array,
    Object,
    Promise,
    Date,
    Math,
    Number,
    String,
    RegExp,
    JSON,
    Error,
    setTimeout,
    clearTimeout,
    isStopRequested: false,
    state: {
      isRunning: true,
      currentIndex: 0,
      currentLineIndex: 0,
      settings: { resolution: "VIDEO_RESOLUTION_720P" },
      tasks: [],
    },
    downloadedUrlsSet,
    seenVideoIdentitySet,
    discoveredVideoUrlsById,
    inFlightOrCompletedDownloads,
    markDownloadedUrl(url) {
      if (!url) return;
      downloadedUrlsSet.add(url);
      seenVideoIdentitySet.add(ctx.videoIdentity(url));
    },
    isStaticShowcaseAsset: () => false,
    wasVideoSeen: (url) => downloadedUrlsSet.has(url),
    findMediaBinding(mId) {
      for (let r = 0; r < ctx.state.tasks.length; r++) {
        const bs = ctx.state.tasks[r].mediaBindings || [];
        for (let l = 0; l < bs.length; l++) {
          if (bs[l]?.mediaIds?.includes(mId)) {
            return { task: ctx.state.tasks[r], binding: bs[l], rowIndex: r, lineIndex: l };
          }
        }
      }
      return null;
    },
    resolveDownloadPath: (p) => p,
    getStorageKey: () => `proj_${PROJ_UUID}`,
    saveState: async () => {},
    updateLineStatus: (r, l, s, m) => statusUpdates.push({ r, l, s, m }),
    delay: (ms) => new Promise(r => setTimeout(r, Math.min(ms, 25))),
    sendToExtension: async (action, payload) => {
      if (action === "download") {
        sentDownloads.push(payload);
        return { success: true, downloadId: sentDownloads.length };
      }
      return { success: true };
    },
    fetch: fetchImpl || (async () => ({ status: 302, type: "opaqueredirect" })),
    document: {
      querySelectorAll: () => domVideos,
      createElement: (tag) => {
        if (tag !== "video") return {};
        const listeners = {};
        const el = {
          muted: false,
          playsInline: false,
          preload: "",
          videoWidth: 0,
          videoHeight: 0,
          addEventListener(ev, fn) { listeners[ev] = fn; },
          removeEventListener(ev) { delete listeners[ev]; },
          removeAttribute() {},
          set src(val) {
            this._src = val;
            if (!val || !probeMap) return;
            const res = typeof probeMap === "function" ? probeMap(val) : probeMap[val];
            setTimeout(() => {
              if (!res || res.error) {
                listeners.error && listeners.error();
              } else {
                el.videoWidth = res.w;
                el.videoHeight = res.h;
                listeners.loadedmetadata && listeners.loadedmetadata();
              }
            }, 2);
          },
          get src() { return this._src || ""; },
          load() {},
        };
        return el;
      },
    },
    console: {
      log: (...a) => logs.push(a.join(" ")),
      warn: (...a) => logs.push(a.join(" ")),
      error: (...a) => logs.push(a.join(" ")),
    },
  };
  ctx.window = ctx;
  ctx.__flowProxyResolveOriginalVideo = as29sImpl;
  ctx.__flowProxyLookupUuidForAsb = lookupImpl;
  ctx.__flowAsbHdMaxWaitMs = maxWaitMs;
  ctx.__flowAsbHdRetryMs = 15;
  ctx.__flowAsbHdProbeMs = 80;

  vm.createContext(ctx);
  vm.runInContext(urlHelpersCode + "\n" + resolveAndTriggerCode, ctx);
  return { ctx, logs, sentDownloads, statusUpdates, downloadedUrlsSet, inFlightOrCompletedDownloads };
}

function makeTask({ res = "VIDEO_RESOLUTION_720P", text = "Padre sabio hablando en estudio", mediaIds = [VID_UUID, ASB_TOKEN], readyIds = [ASB_TOKEN] } = {}) {
  return {
    taskId: "t1",
    resolution: res,
    text,
    image: { displayName: "FC0029.png" },
    status: ["generating"],
    downloaded: [false],
    downloadIds: [null],
    mediaBindings: [{
      submissionId: "sub1",
      lineText: text,
      downloadPath: "Flow/demo/02.mp4",
      mediaIds: [...mediaIds],
      readyIds: [...readyIds],
      urls: { [ASB_TOKEN]: ASB_URL },
      downloading: false,
      downloadInitiated: false,
    }],
  };
}

async function testUiResolutionAndTrigger() {
  // Case A: 720p 任务命中 /asb/，通过 as29s 升级为 GCS 原片直链，日志隐藏 Signature，原 video 暂停，缩略图登记
  {
    let paused = false;
    const fakeThumb = { getAttribute: () => `https://flow.google.com/asb/THUMB_TOK_123456789012345678901234=s400` };
    const fakeTile = {
      getAttribute: () => "",
      closest: () => null,
      querySelectorAll: () => [],
      querySelector: () => fakeThumb,
    };
    const fakeVideo = {
      paused: false,
      getAttribute: () => ASB_URL,
      removeAttribute: () => {},
      pause: () => { paused = true; fakeVideo.paused = true; },
      closest: () => fakeTile,
    };
    const { ctx, logs, sentDownloads, downloadedUrlsSet, inFlightOrCompletedDownloads } = createUiHarness({
      domVideos: [fakeVideo],
      as29sImpl: async (uuid) => ({ ok: true, mediaId: uuid, url: ORIG_URL, fileSize: 7943848, promptSnippet: "Padre sabio" }),
    });
    ctx.state.tasks.push(makeTask());
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(sentDownloads.length, 1);
    assert.strictEqual(sentDownloads[0].url, ORIG_URL, "必须下载 GCS 原始高清直链而非 /asb/");
    assert.strictEqual(sentDownloads[0].task.mediaId, VID_UUID, "download.task.mediaId 必须与直链 UUID 一致");
    assert.ok(inFlightOrCompletedDownloads.has(`media:${ASB_TOKEN}`), "旧 /asb/ token 也必须锁死防重下");
    assert.ok(inFlightOrCompletedDownloads.has(`media:${VID_UUID}`), "新 UUID 必须锁死防重下");
    assert.ok(downloadedUrlsSet.has(fakeThumb.getAttribute()), "所属缩略图必须登记");
    assert.strictEqual(paused, true, "旧 /asb/ 预览 video 必须暂停");
    assert.ok(!logs.some(l => l.includes("FAKE_SIG_12345678")), "日志中的 Signature 必须脱敏");
    console.log("ok - Case A: 720p 优先升级为 as29s GCS 原片直链");
  }

  // Case B: 360p 任务跳过 as29s 和元数据探测，直接秒下
  {
    let as29sCalled = false;
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: async () => { as29sCalled = true; return { ok: true, url: ORIG_URL }; },
    });
    ctx.state.tasks.push(makeTask({ res: "VIDEO_RESOLUTION_360P" }));
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(as29sCalled, false);
    assert.strictEqual(sentDownloads[0].url, ASB_URL);
    console.log("ok - Case B: 360p 任务直接跳过升级与探测");
  }

  // Case C: 直接收到 flow-content.google/video/ 直链时 0 额外请求
  {
    let as29sCalled = false;
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: async () => { as29sCalled = true; return { ok: false }; },
    });
    ctx.state.tasks.push(makeTask({ mediaIds: [VID_UUID], readyIds: [VID_UUID] }));
    const ok = await ctx.triggerAutoDownload(ORIG_URL, VID_UUID);
    assert.strictEqual(ok, true);
    assert.strictEqual(as29sCalled, false);
    assert.strictEqual(sentDownloads[0].url, ORIG_URL);
    console.log("ok - Case C: 已是 GCS 原片直链直接下发");
  }

  // Case D: 多候选 UUID（项目 UUID + 图片 UUID + 错文案视频 + 匹配文案视频）精准选中匹配项
  {
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: async (uuid) => {
        if (uuid === IMG_UUID) return { ok: false, error: "NO_VIDEO_URL" };
        if (uuid === VID_UUID_OTHER) return { ok: true, mediaId: uuid, url: OTHER_ORIG_URL, promptSnippet: "Completely different scene" };
        if (uuid === VID_UUID) return { ok: true, mediaId: uuid, url: ORIG_URL, promptSnippet: "Padre sabio hablando en estudio" };
        return { ok: false, error: "404" };
      },
    });
    ctx.state.tasks.push(makeTask({ mediaIds: [PROJ_UUID, IMG_UUID, VID_UUID_OTHER, VID_UUID, ASB_TOKEN] }));
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(sentDownloads[0].url, ORIG_URL);
    assert.strictEqual(sentDownloads[0].task.mediaId, VID_UUID);
    console.log("ok - Case D: 多候选 UUID 排除项目/图片/错文案，命中正确视频");
  }

  // Case E: as29s 不可用 → /asb/ 探测：=dv 被 403 拒绝后缓存，=m22 返回 720x1280 立刻下载
  {
    const headCounts = {};
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: async () => ({ ok: false, fatal: true, error: "HTTP_403" }),
      fetchImpl: async (url) => {
        const suffix = url.slice(url.lastIndexOf("="));
        headCounts[suffix] = (headCounts[suffix] || 0) + 1;
        if (suffix === "=dv") return { status: 403, type: "basic" };
        return { status: 302, type: "opaqueredirect" };
      },
      probeMap: (url) => {
        if (url.endsWith("=m22")) return { w: 720, h: 1280 };
        return { w: 360, h: 640 };
      },
    });
    ctx.state.tasks.push(makeTask({ mediaIds: [ASB_TOKEN] }));
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(sentDownloads[0].url, `https://flow.google.com/asb/${ASB_TOKEN}=m22`);
    assert.strictEqual(headCounts["=dv"], 1);
    console.log("ok - Case E: as29s 403 兜底命中 =m22 (720×1280)");
  }

  // Case F: 所有升级后缀被 403 拒绝 → 原链第 1 轮返回 360x640，第 2 轮 reload 后返回 720x1280
  {
    let origProbeCount = 0;
    let sawReload = false;
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: undefined,
      fetchImpl: async (url, init) => {
        if (url.endsWith("=mm,22,18,15") && init?.cache === "reload") {
          sawReload = true;
          return { status: 302, type: "opaqueredirect" };
        }
        return { status: 403, type: "basic" };
      },
      probeMap: (url) => {
        if (url.endsWith("=mm,22,18,15")) {
          origProbeCount += 1;
          return origProbeCount === 1 ? { w: 360, h: 640 } : { w: 720, h: 1280 };
        }
        return { error: true };
      },
      maxWaitMs: 500,
    });
    ctx.state.tasks.push(makeTask({ mediaIds: [ASB_TOKEN] }));
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(origProbeCount, 2, "第 1 轮 360p 必须等待重试");
    assert.strictEqual(sawReload, true, "第 2 轮必须发 HEAD cache:reload 绕过旧缓存");
    assert.strictEqual(sentDownloads[0].url, ASB_URL);
    console.log("ok - Case F: 原链 360p→720p 自动防缓存等待重试");
  }

  // Case G: 始终只有 360p 时，超时优雅回退不死锁
  {
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: undefined,
      fetchImpl: async () => ({ status: 403, type: "basic" }),
      probeMap: () => ({ w: 360, h: 640 }),
      maxWaitMs: 40,
    });
    ctx.state.tasks.push(makeTask({ mediaIds: [ASB_TOKEN] }));
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(sentDownloads[0].url, ASB_URL);
    console.log("ok - Case G: 超时优雅退回原链不死锁");
  }

  // Case H: 已由其他已完成任务认领的 UUID 不得被窃取
  {
    let askedUuids = [];
    const { ctx, sentDownloads } = createUiHarness({
      as29sImpl: async (uuid) => { askedUuids.push(uuid); return { ok: false, fatal: true, error: "NONE" }; },
      fetchImpl: async () => ({ status: 403, type: "basic" }),
      probeMap: () => ({ w: 720, h: 1280 }),
    });
    const prevTask = makeTask({ mediaIds: [VID_UUID_OTHER], readyIds: [VID_UUID_OTHER] });
    prevTask.downloaded = [true];
    prevTask.status = ["success"];
    prevTask.mediaBindings[0].downloadInitiated = true;
    ctx.state.tasks.push(prevTask);
    ctx.state.tasks.push(makeTask({ mediaIds: [VID_UUID_OTHER, ASB_TOKEN], readyIds: [ASB_TOKEN] }));
    ctx.state.currentIndex = 1;
    await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(askedUuids.length, 0, "已被上一任务认领的 UUID 不得再次调用 as29s");
    assert.strictEqual(sentDownloads.length, 1);
    console.log("ok - Case H: 绝不窃取其他任务已认领的 UUID");
  }

  // Case I: 通过 lookupImpl (asb->UUID) 找到 UUID（即使 binding.mediaIds 里没有 UUID）
  {
    const { ctx, sentDownloads } = createUiHarness({
      lookupImpl: (tok) => (tok === ASB_TOKEN ? VID_UUID : null),
      as29sImpl: async (uuid) => ({ ok: true, mediaId: uuid, url: ORIG_URL, fileSize: 7943848 }),
    });
    ctx.state.tasks.push(makeTask({ mediaIds: [ASB_TOKEN], readyIds: [ASB_TOKEN] }));
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, true);
    assert.strictEqual(sentDownloads[0].url, ORIG_URL);
    console.log("ok - Case I: 无绑定 UUID 时通过 asb→UUID 索引成功拉取原片");
  }

  // Case J: 探测期间用户停止队列，必须释放锁
  {
    const { ctx, sentDownloads, inFlightOrCompletedDownloads } = createUiHarness({
      as29sImpl: async () => {
        ctx.state.isRunning = false;
        return { ok: false, error: "NO_VIDEO_URL" };
      },
    });
    const t = makeTask();
    ctx.state.tasks.push(t);
    const ok = await ctx.triggerAutoDownload(ASB_URL, ASB_TOKEN);
    assert.strictEqual(ok, false);
    assert.strictEqual(sentDownloads.length, 0);
    assert.strictEqual(t.mediaBindings[0].downloading, false);
    assert.strictEqual(t.mediaBindings[0].downloadInitiated, false);
    assert.strictEqual(inFlightOrCompletedDownloads.has(`media:${ASB_TOKEN}`), false);
    console.log("ok - Case J: 中途停止任务正确释放全部下载锁");
  }
}

(async () => {
  await testFlowProxy();
  await testUiResolutionAndTrigger();
  console.log("\nALL PASS: test_flow_original_720p_download.js");
})().catch(err => {
  console.error("FAIL:", err);
  process.exit(1);
});
