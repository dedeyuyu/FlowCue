// injects/flow-proxy.js - 核心代理拦截脚本，在 document_start 运行于 MAIN 页面上下文

(function() {
  "use strict";
  if (window.top !== window) return;
  
  console.log("[FlowProxy] 代理脚本注入成功，正在启动拦截...");

  // ----------------------------------------------------
  // 0. 适配 Trusted Types 安全策略 (仅放行 createHTML 以兼容悬浮窗 DOM 渲染，严禁放行 createScript / createScriptURL)
  // ----------------------------------------------------
  if (typeof window !== "undefined" && window.trustedTypes && window.trustedTypes.createPolicy) {
    try {
      if (!window.trustedTypes.defaultPolicy) {
        window.trustedTypes.createPolicy("default", {
          createHTML: (string) => string,
        });
        console.log("[FlowProxy] 已注册仅限 createHTML 的 default TrustedTypePolicy（保留站点原生脚本 XSS 防护）");
      }
    } catch (e) {
      console.warn("[FlowProxy] 注册 default TrustedTypePolicy 提示:", e);
    }
  }

  // ----------------------------------------------------
  // 0.5 按需抗遮挡保活引擎：前台可见性伪装 + Web Lock 防冻结 + 后台 Service Worker 不限频时钟 + 合并 rAF 驱动
  //     仅在批量任务/图片上传真正运行期间（window.__flowKeepAwakeActive === true）启用，
  //     页面闲置/停止时完全还原浏览器原生休眠节流，避免多开浏览器持续满载占 CPU/GPU
  // ----------------------------------------------------
  window.__flowKeepAwakeActive = false;

  try {
    const _isMuseHost =
      typeof location !== "undefined" &&
      (location.hostname === "muse.ai" || String(location.hostname || "").endsWith(".muse.ai"));
    const origSetTimeout = window.setTimeout.bind(window);
    const origClearTimeout = window.clearTimeout.bind(window);
    const origSetInterval = window.setInterval.bind(window);
    const origClearInterval = window.clearInterval.bind(window);
    const origRAF = typeof window.requestAnimationFrame === "function" ? window.requestAnimationFrame.bind(window) : null;
    const origCAF = typeof window.cancelAnimationFrame === "function" ? window.cancelAnimationFrame.bind(window) : null;

    const origDocProto = typeof Document !== "undefined" ? Document.prototype : null;
    const getProtoGetter = (proto, prop) => {
      try { return proto ? Object.getOwnPropertyDescriptor(proto, prop)?.get || null : null; } catch (_) { return null; }
    };
    const origHiddenGet = getProtoGetter(origDocProto, "hidden");
    const origWebkitHiddenGet = getProtoGetter(origDocProto, "webkitHidden");
    const origMozHiddenGet = getProtoGetter(origDocProto, "mozHidden");
    const origMsHiddenGet = getProtoGetter(origDocProto, "msHidden");
    const origVisStateGet = getProtoGetter(origDocProto, "visibilityState");
    const origWebkitVisStateGet = getProtoGetter(origDocProto, "webkitVisibilityState");
    const origProtoHasFocus = origDocProto && origDocProto.hasFocus;
    const origDocHasFocus = typeof document !== "undefined" && document.hasFocus;

    window.__flowNativeIsHidden = () => {
      try {
        return !!(origHiddenGet && typeof document !== "undefined" ? origHiddenGet.call(document) : false);
      } catch (_) {
        return false;
      }
    };

    const defineProp = (target, prop, getter) => {
      try {
        Object.defineProperty(target, prop, {
          configurable: true,
          enumerable: true,
          get: getter
        });
      } catch (_) {}
    };
    const safeCallGetter = (getter, receiver, fallbackVal) => {
      if (!getter) return fallbackVal;
      try { return getter.call(receiver); } catch (_) { return fallbackVal; }
    };

    if (origDocProto) {
      defineProp(origDocProto, "hidden", function() {
        return window.__flowKeepAwakeActive ? false : safeCallGetter(origHiddenGet, this, false);
      });
      defineProp(origDocProto, "webkitHidden", function() {
        return window.__flowKeepAwakeActive ? false : safeCallGetter(origWebkitHiddenGet, this, false);
      });
      defineProp(origDocProto, "mozHidden", function() {
        return window.__flowKeepAwakeActive ? false : safeCallGetter(origMozHiddenGet, this, false);
      });
      defineProp(origDocProto, "msHidden", function() {
        return window.__flowKeepAwakeActive ? false : safeCallGetter(origMsHiddenGet, this, false);
      });
      defineProp(origDocProto, "visibilityState", function() {
        return window.__flowKeepAwakeActive ? "visible" : safeCallGetter(origVisStateGet, this, "visible");
      });
      defineProp(origDocProto, "webkitVisibilityState", function() {
        return window.__flowKeepAwakeActive ? "visible" : safeCallGetter(origWebkitVisStateGet, this, "visible");
      });
      if (origProtoHasFocus) {
        origDocProto.hasFocus = function() {
          return window.__flowKeepAwakeActive ? true : origProtoHasFocus.call(this);
        };
      }
    }
    if (typeof document !== "undefined") {
      defineProp(document, "hidden", () => window.__flowKeepAwakeActive ? false : safeCallGetter(origHiddenGet, document, false));
      defineProp(document, "webkitHidden", () => window.__flowKeepAwakeActive ? false : safeCallGetter(origWebkitHiddenGet, document, false));
      defineProp(document, "visibilityState", () => window.__flowKeepAwakeActive ? "visible" : safeCallGetter(origVisStateGet, document, "visible"));
      if (origDocHasFocus) {
        document.hasFocus = () => window.__flowKeepAwakeActive ? true : origDocHasFocus.call(document);
      }
    }

    const BLOCKED_BG_EVENTS = new Set(["visibilitychange", "webkitvisibilitychange", "mozvisibilitychange", "freeze", "pagehide"]);
    const bgListenerWrappers = new WeakMap();
    const wrapEventMethods = (proto) => {
      if (!proto || !proto.addEventListener) return;
      const origAdd = proto.addEventListener;
      const origRemove = proto.removeEventListener;
      proto.addEventListener = function(type, listener, options) {
        if (typeof type === "string" && BLOCKED_BG_EVENTS.has(type.toLowerCase()) && listener && (typeof listener === "function" || typeof listener === "object")) {
          let wrapped = bgListenerWrappers.get(listener);
          if (!wrapped) {
            wrapped = function(ev) {
              if (window.__flowKeepAwakeActive) return;
              if (typeof listener === "function") return listener.call(this, ev);
              if (typeof listener.handleEvent === "function") return listener.handleEvent(ev);
            };
            bgListenerWrappers.set(listener, wrapped);
          }
          return origAdd.call(this, type, wrapped, options);
        }
        return origAdd.call(this, type, listener, options);
      };
      if (origRemove) {
        proto.removeEventListener = function(type, listener, options) {
          if (typeof type === "string" && BLOCKED_BG_EVENTS.has(type.toLowerCase()) && listener && bgListenerWrappers.has(listener)) {
            return origRemove.call(this, type, bgListenerWrappers.get(listener), options);
          }
          return origRemove.call(this, type, listener, options);
        };
      }
    };
    wrapEventMethods(origDocProto);
    wrapEventMethods(typeof Window !== "undefined" ? Window.prototype : null);

    // 后台 Service Worker 不限频时钟竞赛调度器（原生 setTimeout 与后台 Service Worker 时钟竞速，先到先触发且仅触发一次）
    let bgTimerSeq = 2000000;
    const bgPending = new Map();
    const activeTimeoutCancels = new Map();
    const activeIntervals = new Map();

    window.addEventListener("message", (event) => {
      if (event.source !== window || !event.data || event.data.sender !== "flow-isolated-timer") return;
      if (event.data.op === "fire") {
        const fireFn = bgPending.get(event.data.id);
        if (fireFn) fireFn(true);
      }
    });

    function scheduleBgRaceTimeout(fn, ms) {
      const delayMs = Math.max(0, Math.min(60000, Math.round(Number(ms) || 0)));
      const id = ++bgTimerSeq;
      let settled = false;
      let nativeHandle = null;

      const cancel = () => {
        if (settled) return;
        settled = true;
        bgPending.delete(id);
        activeTimeoutCancels.delete(id);
        if (nativeHandle !== null) {
          try { origClearTimeout(nativeHandle); } catch (_) {}
          nativeHandle = null;
        }
        const _postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        try { window.postMessage({ sender: "flow-main-timer", op: "clear", id }, _postOrigin); } catch (_) {}
      };

      const fireOnce = (fromBg) => {
        if (settled) return;
        settled = true;
        bgPending.delete(id);
        activeTimeoutCancels.delete(id);
        if (nativeHandle !== null) {
          try { origClearTimeout(nativeHandle); } catch (_) {}
          nativeHandle = null;
        }
        if (!fromBg) {
          const _postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
          try { window.postMessage({ sender: "flow-main-timer", op: "clear", id }, _postOrigin); } catch (_) {}
        }
        fn();
      };

      bgPending.set(id, fireOnce);
      activeTimeoutCancels.set(id, cancel);
      nativeHandle = origSetTimeout(() => fireOnce(false), delayMs);
      try {
        const _postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        window.postMessage({ sender: "flow-main-timer", op: "set", id, ms: delayMs }, _postOrigin);
      } catch (_) {}
      return { id, cancel };
    }

    // 供 ui.js 的 delay(ms) 使用：在保活开启时走后台不限频时钟，确保被遮挡窗口的每一步延时都按时唤醒
    // Muse 站点仅对 delayMs >= 450 启用后台时钟唤醒，避免高频短轮询挤爆单线程 Service Worker
    window.__flowDelay = (ms) => {
      const delayMs = Math.max(0, Number(ms) || 0);
      if (window.__flowKeepAwakeActive && delayMs <= 60000 && (!_isMuseHost || delayMs >= 450)) {
        return new Promise((resolve) => {
          scheduleBgRaceTimeout(resolve, delayMs);
        });
      }
      return new Promise((resolve) => origSetTimeout(resolve, delayMs));
    };

    if (!_isMuseHost) {
      // 按需加速 window.setTimeout / setInterval：
      // - 闲置或窗口位于前台时零拦截直通原生 API；
      // - 仅当任务运行中且窗口确实被遮挡时，让 Angular/RxJS/ProseMirror 与 Flow 轮询也能避开 Chrome 的 1s~60s 限频
      window.setTimeout = function(callback, delay) {
        if (!window.__flowKeepAwakeActive || !window.__flowNativeIsHidden() || typeof callback !== "function") {
          return origSetTimeout.apply(window, arguments);
        }
        const delayMs = Math.max(0, Number(delay) || 0);
        if (delayMs > 30000 || bgPending.size >= 64) {
          return origSetTimeout.apply(window, arguments);
        }
        const extraArgs = arguments.length > 2 ? Array.prototype.slice.call(arguments, 2) : null;
        const { id } = scheduleBgRaceTimeout(() => {
          if (extraArgs) callback.apply(window, extraArgs);
          else callback();
        }, delayMs);
        return id;
      };

      window.clearTimeout = function(id) {
        const cancel = activeTimeoutCancels.get(id);
        if (cancel) {
          cancel();
          return;
        }
        return origClearTimeout(id);
      };

      window.setInterval = function(callback, delay) {
        if (!window.__flowKeepAwakeActive || typeof callback !== "function") {
          return origSetInterval.apply(window, arguments);
        }
        const intervalMs = Math.max(0, Number(delay) || 0);
        if (intervalMs < 50 || intervalMs > 30000 || activeIntervals.size >= 32) {
          return origSetInterval.apply(window, arguments);
        }
        const extraArgs = arguments.length > 2 ? Array.prototype.slice.call(arguments, 2) : null;
        const ivId = ++bgTimerSeq;
        const ivState = { cleared: false, cancelNext: null };
        activeIntervals.set(ivId, ivState);

        const scheduleNext = () => {
          if (ivState.cleared) return;
          if (window.__flowKeepAwakeActive && window.__flowNativeIsHidden() && bgPending.size < 64) {
            const { cancel } = scheduleBgRaceTimeout(tick, intervalMs);
            ivState.cancelNext = cancel;
          } else {
            const h = origSetTimeout(tick, intervalMs);
            ivState.cancelNext = () => origClearTimeout(h);
          }
        };

        const tick = () => {
          if (ivState.cleared) return;
          ivState.cancelNext = null;
          scheduleNext();
          try {
            if (extraArgs) callback.apply(window, extraArgs);
            else callback();
          } catch (err) {
            origSetTimeout(() => { throw err; }, 0);
          }
        };

        scheduleNext();
        return ivId;
      };

      window.clearInterval = function(id) {
        const ivState = activeIntervals.get(id);
        if (ivState) {
          ivState.cleared = true;
          activeIntervals.delete(id);
          if (ivState.cancelNext) {
            try { ivState.cancelNext(); } catch (_) {}
            ivState.cancelNext = null;
          }
          return;
        }
        return origClearInterval(id);
      };
    }

    // 合并式后台 requestAnimationFrame 驱动器：仅当任务运行且存在待渲染回调时，以单路 65ms 后台时钟合并唤醒，空闲时零消息零开销
    let syntheticIdSeq = 1000000;
    const pendingFrames = new Map();
    let coalescedCancel = null;
    let nativeRafHandle = null;

    const cancelCoalescedFallback = () => {
      if (coalescedCancel) {
        const c = coalescedCancel;
        coalescedCancel = null;
        try { c(); } catch (_) {}
      }
    };

    const flushPendingFrames = (ts) => {
      cancelCoalescedFallback();
      if (nativeRafHandle !== null && origCAF) {
        const nh = nativeRafHandle;
        nativeRafHandle = null;
        try { origCAF(nh); } catch (_) {}
      } else {
        nativeRafHandle = null;
      }
      if (pendingFrames.size === 0) return;
      const batch = Array.from(pendingFrames.entries());
      pendingFrames.clear();
      const now = typeof ts === "number" ? ts : ((typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now());
      for (const [, cb] of batch) {
        try {
          cb(now);
        } catch (err) {
          origSetTimeout(() => { throw err; }, 0);
        }
      }
      if (pendingFrames.size > 0 && window.__flowKeepAwakeActive) {
        ensureCoalescedFallback();
      }
    };

    const ensureCoalescedFallback = () => {
      if (coalescedCancel || pendingFrames.size === 0 || !window.__flowKeepAwakeActive) return;
      if (window.__flowNativeIsHidden() && bgPending.size < 64) {
        const { cancel } = scheduleBgRaceTimeout(() => flushPendingFrames(), 65);
        coalescedCancel = cancel;
      } else {
        const h = origSetTimeout(() => flushPendingFrames(), 45);
        coalescedCancel = () => origClearTimeout(h);
      }
    };

    if (origRAF && !_isMuseHost) {
      window.requestAnimationFrame = function(callback) {
        if (!window.__flowKeepAwakeActive || typeof callback !== "function") {
          return origRAF(callback);
        }
        const frameId = ++syntheticIdSeq;
        pendingFrames.set(frameId, callback);
        if (nativeRafHandle === null) {
          try {
            nativeRafHandle = origRAF((ts) => {
              nativeRafHandle = null;
              flushPendingFrames(ts);
            });
          } catch (_) {}
        }
        ensureCoalescedFallback();
        return frameId;
      };

      window.cancelAnimationFrame = function(id) {
        if (pendingFrames.delete(id)) {
          if (pendingFrames.size === 0) {
            cancelCoalescedFallback();
            if (nativeRafHandle !== null && origCAF) {
              const nh = nativeRafHandle;
              nativeRafHandle = null;
              try { origCAF(nh); } catch (_) {}
            }
          }
          return;
        }
        if (origCAF) return origCAF(id);
      };
    }

    // Web Lock 防冻结（Chromium PageFreezingPolicy 官方豁免条件 CannotFreezeReason::kHoldingWebLock）+ 后台时钟通道启停
    // 支持三种模式：true / "active"（全速防遮挡）、"passive"（仅持 Web Lock 防冻结，关停 rAF/SW 时钟以大幅降低多开卡顿）、false / "off"（全关）
    let releaseWebLock = null;
    let webLockHeld = false;
    let webLockGen = 0;
    let timerBridgeEnabled = false;
    window.__flowKeepAwakeMode = "off";

    window.__flowSetKeepAwake = (mode) => {
      const nextMode = mode === "passive" ? "passive" : (mode ? "active" : "off");
      const prevMode = window.__flowKeepAwakeMode || "off";
      window.__flowKeepAwakeMode = nextMode;
      window.__flowKeepAwakeActive = (nextMode === "active");

      const wantLock = nextMode === "active" || nextMode === "passive";
      const wantTimers = (nextMode === "active") && !_isMuseHost;

      if (wantLock && !webLockHeld) {
        webLockHeld = true;
        const myGen = ++webLockGen;
        if (typeof navigator !== "undefined" && navigator.locks && typeof navigator.locks.request === "function") {
          try {
            navigator.locks.request(`flowcue_keepawake_${myGen}`, () => new Promise((resolve) => {
              if (window.__flowKeepAwakeMode === "off" || myGen !== webLockGen) {
                resolve();
                return;
              }
              releaseWebLock = resolve;
            })).catch(() => {});
          } catch (_) {}
        }
      } else if (!wantLock && (webLockHeld || prevMode !== "off")) {
        webLockHeld = false;
        webLockGen++;
        if (releaseWebLock) {
          const rel = releaseWebLock;
          releaseWebLock = null;
          try { rel(); } catch (_) {}
        }
      }

      const _postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
      if (wantTimers && !timerBridgeEnabled) {
        timerBridgeEnabled = true;
        try { window.postMessage({ sender: "flow-main-timer", op: "enable" }, _postOrigin); } catch (_) {}
      } else if (!wantTimers && timerBridgeEnabled) {
        timerBridgeEnabled = false;
        cancelCoalescedFallback();
        try { window.postMessage({ sender: "flow-main-timer", op: "disable" }, _postOrigin); } catch (_) {}
      } else if (!wantTimers) {
        cancelCoalescedFallback();
      }
    };

    console.log("[FlowProxy] ⚡ 已就绪按需抗遮挡保活引擎（Web Lock + 后台不限频时钟 + passive 低占用模式；空闲零占用）");
  } catch (e) {
    window.__flowKeepAwakeMode = "off";
    window.__flowSetKeepAwake = (mode) => {
      const nextMode = mode === "passive" ? "passive" : (mode ? "active" : "off");
      window.__flowKeepAwakeMode = nextMode;
      window.__flowKeepAwakeActive = (nextMode === "active");
    };
    console.warn("[FlowProxy] 初始化防休眠引擎提示:", e);
  }

  // Google Vids (docs.google.com) 使用 DOM 级自动化且包含 Object.prototype SEAL 检测，无需注入 Flow 专属的网络/原型钩子
  if (location.hostname === "docs.google.com") {
    console.log("[FlowProxy] 检测到 Google Vids 页面，跳过 Flow 专属原型钩子，交由 ui.js Vids 引擎接管。");
    return;
  }

  // Google Colab (colab.research.google.com) 仅保留抗遮挡保活时钟，跳过 Flow 专属原型/网络钩子
  if (location.hostname === "colab.research.google.com" || location.hostname.endsWith(".colab.research.google.com")) {
    console.log("[FlowProxy] 检测到 Google Colab 页面，跳过 Flow 专属原型钩子，交由 colab-ui.js 接管。");
    return;
  }

  // RunningHub 国际站 (www.runninghub.ai) 仅挂载只读网络观察器捕获生成视频直链与余额，跳过 Flow 原型钩子
  if (location.hostname === "runninghub.ai" || location.hostname.endsWith(".runninghub.ai")) {
    const rhState = (window.__rhNetState = window.__rhNetState || {
      videoUrls: [],
      videoUrlSet: new Set(),
      lastCredits: null
    });
    const recordRhVideoUrl = (u) => {
      if (typeof u !== "string") return;
      const clean = u.trim().replace(/\\u0026/g, "&");
      if (/^https:\/\/[^\s"'<>\\]+\.mp4(?:\?[^\s"'<>\\]*)?$/i.test(clean) && !rhState.videoUrlSet.has(clean)) {
        rhState.videoUrlSet.add(clean);
        rhState.videoUrls.push(clean);
        try {
          window.dispatchEvent(new CustomEvent("flowcue-rh-net", { detail: { type: "video_url", url: clean } }));
        } catch (_) {}
      }
    };
    const scanRhJson = (obj, depth = 0) => {
      if (!obj || depth > 8) return;
      if (typeof obj === "string") {
        if (obj.includes(".mp4")) recordRhVideoUrl(obj);
        return;
      }
      if (Array.isArray(obj)) {
        for (let i = 0; i < Math.min(obj.length, 60); i++) scanRhJson(obj[i], depth + 1);
        return;
      }
      if (typeof obj === "object") {
        for (const [k, v] of Object.entries(obj)) {
          if (typeof v === "string") {
            if (v.includes(".mp4")) recordRhVideoUrl(v);
          } else if (typeof v === "number" && /^(remainCoins|rhCoins|coins|balance|credits|point)$/i.test(k)) {
            rhState.lastCredits = v;
          } else if (v && typeof v === "object") {
            scanRhJson(v, depth + 1);
          }
        }
      }
    };
    const inspectRhText = (txt) => {
      if (!txt || typeof txt !== "string") return;
      const hasMp4 = /\.mp4/i.test(txt);
      const hasCredits = /(?:remainCoins|rhCoins|coins|balance|credits|point)/i.test(txt);
      if (!hasMp4 && !hasCredits) return;
      if (hasMp4) {
        const hits = txt.match(/https:\/\/[^\s"'\\<>]+\.mp4(?:\?[^\s"'\\<>]*)?/gi) || [];
        hits.forEach(recordRhVideoUrl);
      }
      const ch = txt[0];
      if (ch === "{" || ch === "[") {
        try { scanRhJson(JSON.parse(txt), 0); } catch (_) {}
      }
    };
    if (typeof window.fetch === "function") {
      const origFetch = window.fetch;
      window.fetch = function() {
        const rawArg = arguments[0];
        const reqUrl = typeof rawArg === "string" ? rawArg : (rawArg && typeof rawArg.url === "string" ? rawArg.url : "");
        if (/^(?:blob|data):/i.test(reqUrl)) {
          return origFetch.apply(this, arguments);
        }
        const p = origFetch.apply(this, arguments);
        try {
          p.then((res) => {
            if (!res || typeof res.clone !== "function") return;
            const ct = (res.headers && res.headers.get && res.headers.get("content-type")) || "";
            if (ct && !/json|text|javascript/i.test(ct)) return;
            res.clone().text().then(inspectRhText).catch(() => {});
          }).catch(() => {});
        } catch (_) {}
        return p;
      };
    }
    if (typeof XMLHttpRequest !== "undefined" && XMLHttpRequest.prototype) {
      const origSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.send = function() {
        try {
          this.addEventListener("load", function() {
            try {
              if (!this.responseType || this.responseType === "text") {
                inspectRhText(this.responseText);
              }
            } catch (_) {}
          });
        } catch (_) {}
        return origSend.apply(this, arguments);
      };
    }
    console.log("[FlowProxy] 检测到 RunningHub 国际站，已激活只读网络监听与抗遮挡保活，交由 runninghub-ui.js 接管。");
    return;
  }

  // PixVerse (app.pixverse.ai) 只读网络观察器：严格隔离个人资产/创作接口，绝不捕获首页精选/社区广场视频
  if (location.hostname === "pixverse.ai" || location.hostname.endsWith(".pixverse.ai")) {
    const pxState = (window.__pxNetState = window.__pxNetState || {
      videoUrls: [],
      videoUrlSet: new Set(),
      videoById: {},
      createdIds: [],
      lastCredits: null,
      lastErrors: [],
    });
    if (!Array.isArray(pxState.createdIds)) pxState.createdIds = [];

    const isIgnoredPxFeedUrl = (reqUrl) => {
      const s = String(reqUrl || "").toLowerCase();
      if (!s) return false;
      // 严格屏蔽首页「V7 创作精选」、探索广场、社区 Feed、模板推荐、特效示例等公共展示视频接口
      return /(?:\/feed\b|\/feeds\b|\/explore\b|\/square\b|\/discover\b|\/recommend|\/template|\/inspiration|\/banner|\/trending|\/community|\/showcase|\/popular|\/gallery|\/featured|\/effect|\/v7_pick|\/home_?page|\/world\b|\/public_?video|\/plaza|\/hot\b|\/rank|\/challenge|\/activity|\/demo|\/sample|\/marketing)/i.test(s);
    };
    const isPersonalPxCreationApi = (reqUrl) => {
      const s = String(reqUrl || "").toLowerCase();
      if (!s) return true; // 兼容单测或无 URL mock
      if (isIgnoredPxFeedUrl(s)) return false;
      if (/\.(?:js|mjs|css|html|svg|png|jpg|jpeg|webp|woff2?)(?:\?|$)/i.test(s)) return false;
      return /(?:\/creative_platform\/|\/video\/|\/asset|\/library|\/creation|\/fusion|\/generate|\/task|\/personal|\/my_?video|\/user\/video|\/status|\/detail|\/info)/i.test(s);
    };
    const isPxCreateSubmitRequest = (reqUrl, method) => {
      const m = String(method || "GET").toUpperCase();
      const s = String(reqUrl || "").toLowerCase();
      if (m !== "POST" || !s || isIgnoredPxFeedUrl(s)) return false;
      return /(?:create|fusion|generate|text2video|img2video|i2v|t2v|reference|submit|video\/create|video\/fusion|video\/gen)/i.test(s);
    };
    const recordPxCreatedId = (rawId, reqUrl = "") => {
      const id = String(rawId ?? "").trim();
      if (!id || id.length < 6 || !/^[a-z0-9_-]+$/i.test(id)) return;
      if (pxState.createdIds.some((it) => it && it.id === id)) return;
      pxState.createdIds.push({ id, ts: Date.now(), url: String(reqUrl || "") });
      if (pxState.createdIds.length > 40) pxState.createdIds.shift();
      try {
        window.dispatchEvent(new CustomEvent("flowcue-px-net", { detail: { type: "created_id", videoId: id, reqUrl: String(reqUrl || "") } }));
      } catch (_) {}
    };
    const recordPxVideoUrl = (u, videoId = "", reqUrl = "") => {
      if (typeof u !== "string") return;
      if (isIgnoredPxFeedUrl(reqUrl)) return;
      const clean = u.trim().replace(/\\u0026/g, "&");
      if (!/^https:\/\/[^\s"'<>\\]+\.mp4(?:\?[^\s"'<>\\]*)?$/i.test(clean)) return;
      const cleanId = String(videoId || "").trim();
      // 仅对带有明确 video_id 的个人资产接口条目登记到 videoById（禁止未绑定 ID 的匿名社区 MP4 污染！）
      if (cleanId) {
        pxState.videoById[cleanId] = clean;
        if (!pxState.videoUrlSet.has(clean)) {
          pxState.videoUrlSet.add(clean);
          pxState.videoUrls.push(clean);
          try {
            window.dispatchEvent(new CustomEvent("flowcue-px-net", { detail: { type: "video_url", url: clean, videoId: cleanId } }));
          } catch (_) {}
        }
      }
    };
    const recordPxError = (msg) => {
      const s = String(msg || "").trim();
      if (!s) return;
      pxState.lastErrors.push({ message: s, ts: Date.now() });
      if (pxState.lastErrors.length > 30) pxState.lastErrors.shift();
    };
    const scanPxJson = (obj, depth = 0, parentId = "", ctx = null) => {
      if (!obj || depth > 8) return;
      const reqUrl = ctx?.reqUrl || "";
      const allowVideo = !!ctx?.allowVideo;
      const isCreateResp = !!ctx?.isCreateResp;
      if (typeof obj === "string") {
        if (allowVideo && parentId && obj.includes(".mp4")) recordPxVideoUrl(obj, parentId, reqUrl);
        return;
      }
      if (Array.isArray(obj)) {
        for (let i = 0; i < Math.min(obj.length, 60); i++) scanPxJson(obj[i], depth + 1, parentId, ctx);
        return;
      }
      if (typeof obj === "object") {
        // 跳过明确带有社区精选/广场/模板标记的对象，绝不把他人公开作品写入个人视频映射
        if (obj.is_feed === true || obj.is_public === true || obj.feed_id || obj.template_id || obj.square_id) {
          return;
        }
        const rawCurId = obj.video_id ?? obj.videoId ?? (obj.url || obj.video_url || obj.output_url || isCreateResp ? obj.id : null);
        const curId = String(rawCurId ?? parentId ?? "").trim();
        if (isCreateResp && (obj.video_id || obj.videoId || obj.task_id || (depth <= 2 && obj.id))) {
          recordPxCreatedId(obj.video_id ?? obj.videoId ?? obj.task_id ?? obj.id, reqUrl);
        }
        const hasDaily = typeof obj.credit_daily === "number" && Number.isFinite(obj.credit_daily);
        const hasMonthly = typeof obj.credit_monthly === "number" && Number.isFinite(obj.credit_monthly);
        const hasPackage = typeof obj.credit_package === "number" && Number.isFinite(obj.credit_package);
        if (hasDaily || hasMonthly || hasPackage) {
          // 每日签到 30 积分计入 credit_daily，必须一起累加，否则免费号会被误判为 0 积分
          pxState.lastCredits =
            (hasDaily ? obj.credit_daily : 0) + (hasMonthly ? obj.credit_monthly : 0) + (hasPackage ? obj.credit_package : 0);
        }
        for (const [k, v] of Object.entries(obj)) {
          if (typeof v === "string") {
            if (allowVideo && curId && v.includes(".mp4")) recordPxVideoUrl(v, curId, reqUrl);
            else if (/^(ErrMsg|err_msg|error_msg|message|reason)$/i.test(k) && /(?:credit|积分|insufficient|moderation|policy|violat|违规|审核|安全|fail)/i.test(v)) {
              recordPxError(v);
            }
          } else if (typeof v === "number" && /^(remain_credits|total_credits|credit_balance|remain_credit|available_credit)$/i.test(k)) {
            if (!hasDaily && !hasMonthly && !hasPackage) pxState.lastCredits = v;
          } else if (v && typeof v === "object") {
            scanPxJson(v, depth + 1, curId, ctx);
          }
        }
      }
    };
    const inspectPxText = (txt, reqUrl = "", reqMethod = "GET") => {
      if (!txt || typeof txt !== "string") return;
      if (isIgnoredPxFeedUrl(reqUrl)) return;
      const allowVideo = isPersonalPxCreationApi(reqUrl);
      const isCreateResp = isPxCreateSubmitRequest(reqUrl, reqMethod);
      const hasMp4 = allowVideo && /\.mp4/i.test(txt);
      const hasCredits = /(?:credit_daily|credit_monthly|credit_package|remain_credits|total_credits|credit_balance)/i.test(txt);
      const hasErr = /(?:ErrCode|err_code|insufficient|moderation|policy|violat|积分不足|审核|违规)/i.test(txt);
      if (!hasMp4 && !hasCredits && !hasErr && !isCreateResp) return;
      const ch = txt.trimStart()[0];
      if (ch === "{" || ch === "[") {
        try {
          scanPxJson(JSON.parse(txt), 0, "", { reqUrl, reqMethod, allowVideo, isCreateResp });
        } catch (_) {}
      }
    };
    if (typeof window.fetch === "function") {
      const origFetch = window.fetch;
      window.fetch = function() {
        const rawArg = arguments[0];
        const initArg = arguments[1] || {};
        const reqUrl = typeof rawArg === "string" ? rawArg : (rawArg && typeof rawArg.url === "string" ? rawArg.url : "");
        const reqMethod = String(initArg.method || (rawArg && rawArg.method) || "GET").toUpperCase();
        if (/^(?:blob|data):/i.test(reqUrl) || isIgnoredPxFeedUrl(reqUrl)) {
          return origFetch.apply(this, arguments);
        }
        const p = origFetch.apply(this, arguments);
        try {
          p.then((res) => {
            if (!res || typeof res.clone !== "function") return;
            const ct = (res.headers && res.headers.get && res.headers.get("content-type")) || "";
            if (ct && (ct.toLowerCase().includes("event-stream") || !/json|text/i.test(ct))) return;
            res.clone().text().then((txt) => inspectPxText(txt, reqUrl, reqMethod)).catch(() => {});
          }).catch(() => {});
        } catch (_) {}
        return p;
      };
    }
    if (typeof XMLHttpRequest !== "undefined" && XMLHttpRequest.prototype) {
      const origOpen = XMLHttpRequest.prototype.open;
      const origSend = XMLHttpRequest.prototype.send;
      if (typeof origOpen === "function") {
        XMLHttpRequest.prototype.open = function(method, url) {
          try {
            this._fcPxMethod = String(method || "GET").toUpperCase();
            this._fcPxUrl = String(url || "");
          } catch (_) {}
          return origOpen.apply(this, arguments);
        };
      }
      XMLHttpRequest.prototype.send = function() {
        try {
          this.addEventListener("load", function() {
            try {
              if (!this.responseType || this.responseType === "text") {
                inspectPxText(this.responseText, this._fcPxUrl || "", this._fcPxMethod || "GET");
              }
            } catch (_) {}
          });
        } catch (_) {}
        return origSend.apply(this, arguments);
      };
    }
    console.log("[FlowProxy] 检测到 PixVerse 站点，已激活只读网络监听（已隔离社区精选 Feed）与抗遮挡保活，交由 pixverse-ui.js 接管。");
    return;
  }

  // Dola (www.dola.com) 只读网络观察器：捕获生成视频直链（跳过 SSE event-stream），跳过 Flow 原型钩子
  if (location.hostname === "dola.com" || location.hostname.endsWith(".dola.com")) {
    const dolaState = (window.__dolaNetState = window.__dolaNetState || {
      videoUrls: [],
      videoUrlSet: new Set(),
      lastErrors: [],
    });
    const isDolaVideoUrl = (u) => {
      if (typeof u !== "string") return false;
      const clean = u.trim().replace(/\\u0026/g, "&");
      if (!/^https:\/\/[^\s"'<>\\]+$/i.test(clean)) return false;
      return (
        /\.mp4(?:\?|$)/i.test(clean) ||
        /mime_type=video_mp4/i.test(clean) ||
        /https:\/\/[^/]*dola\.com\/[^"'\s]*\/video\//i.test(clean)
      );
    };
    const recordDolaVideoUrl = (u) => {
      if (!isDolaVideoUrl(u)) return;
      const clean = u.trim().replace(/\\u0026/g, "&");
      if (!dolaState.videoUrlSet.has(clean)) {
        dolaState.videoUrlSet.add(clean);
        dolaState.videoUrls.push(clean);
        try {
          window.dispatchEvent(new CustomEvent("flowcue-dola-net", { detail: { type: "video_url", url: clean } }));
        } catch (_) {}
      }
    };
    const scanDolaJson = (obj, depth = 0) => {
      if (!obj || depth > 8) return;
      if (typeof obj === "string") {
        if (isDolaVideoUrl(obj)) recordDolaVideoUrl(obj);
        return;
      }
      if (Array.isArray(obj)) {
        for (let i = 0; i < Math.min(obj.length, 60); i++) scanDolaJson(obj[i], depth + 1);
        return;
      }
      if (typeof obj === "object") {
        for (const v of Object.values(obj)) {
          if (typeof v === "string") {
            if (isDolaVideoUrl(v)) recordDolaVideoUrl(v);
          } else if (v && typeof v === "object") {
            scanDolaJson(v, depth + 1);
          }
        }
      }
    };
    const inspectDolaText = (txt) => {
      if (!txt || typeof txt !== "string") return;
      if (!/(?:\.mp4|mime_type=video_mp4|\/video\/tos\/)/i.test(txt)) return;
      const hits = txt.match(/https:\/\/[^\s"'\\<>]+/gi) || [];
      hits.forEach(recordDolaVideoUrl);
      const ch = txt[0];
      if (ch === "{" || ch === "[") {
        try { scanDolaJson(JSON.parse(txt), 0); } catch (_) {}
      }
    };
    if (typeof window.fetch === "function") {
      const origFetch = window.fetch;
      window.fetch = function() {
        const rawArg = arguments[0];
        const reqUrl = typeof rawArg === "string" ? rawArg : (rawArg && typeof rawArg.url === "string" ? rawArg.url : "");
        if (/^(?:blob|data):/i.test(reqUrl)) {
          return origFetch.apply(this, arguments);
        }
        const p = origFetch.apply(this, arguments);
        try {
          p.then((res) => {
            if (!res || typeof res.clone !== "function") return;
            const ct = ((res.headers && res.headers.get && res.headers.get("content-type")) || "").toLowerCase();
            if (!ct || ct.includes("event-stream") || !/json|text|javascript/i.test(ct)) return;
            res.clone().text().then(inspectDolaText).catch(() => {});
          }).catch(() => {});
        } catch (_) {}
        return p;
      };
    }
    if (typeof XMLHttpRequest !== "undefined" && XMLHttpRequest.prototype) {
      const origSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.send = function() {
        try {
          this.addEventListener("load", function() {
            try {
              if (!this.responseType || this.responseType === "text") {
                inspectDolaText(this.responseText);
              }
            } catch (_) {}
          });
        } catch (_) {}
        return origSend.apply(this, arguments);
      };
    }
    console.log("[FlowProxy] 检测到 Dola 站点，已激活只读网络监听与抗遮挡保活，交由 dola-ui.js 接管。");
    return;
  }

  // Muse (muse.ai) 仅保留按需抗遮挡保活引擎（Web Lock + 后台不限频时钟 + 可见性伪装），跳过 Google Flow 专属原型/Fetch/XHR/Webpack 钩子
  if (location.hostname === "muse.ai" || location.hostname.endsWith(".muse.ai")) {
    console.log("[FlowProxy] 检测到 Muse 站点，已激活抗遮挡保活引擎，跳过 Flow 专属原型/网络/Webpack 钩子，交由 muse-ui.js 接管。");
    return;
  }

  // ----------------------------------------------------
  // 1. Hook Object.prototype.hasOwnProperty
  // ----------------------------------------------------
  // 通过 Hook hasOwnProperty 拦截 React/Next.js 组件上下文，获取 promptBoxStore 和 onSubmit 方法
  let lastLoggedPromptStore = null;
  const origHasOwnProperty = Object.prototype.hasOwnProperty;
  Object.prototype.hasOwnProperty = function(prop) {
    const obj = this;
    if (obj && typeof obj === "object" && obj !== window && obj.promptBoxStore && obj.onSubmit) {
      window.promptBoxStore = obj.promptBoxStore;
      if (lastLoggedPromptStore !== obj.promptBoxStore) {
        lastLoggedPromptStore = obj.promptBoxStore;
        try {
          console.log("[FlowProxy] 成功拦截 promptBoxStore! 动作列表:", Object.keys(obj.promptBoxStore.getState?.()?.actions || {}));
        } catch (_) {}
      }
      // 当不是提示词编辑框模式且拥有 placeholder 时，暴露出全局的生成触发方法
      if (!obj.promptBoxId && obj.placeholder && !window.generateVideo) {
        window.generateVideo = () => {
          console.log("[FlowProxy] 触发 window.generateVideo()");
          return obj.onSubmit(true, true);
        };
      }
    }
    return origHasOwnProperty.call(this, prop);
  };

  // ----------------------------------------------------
  // ----------------------------------------------------
  // 2. Hook window.fetch 与 XMLHttpRequest 深度拦截 API 响应与流式传输
  // ----------------------------------------------------
  window.currentProcess = null; // 由 ui.js 设置，表示当前正在处理的行元数据

  // 辅助函数：深度反转义 BoQ 响应文本 (支持单层/多层嵌套 JSON 的 \\u003d、\\u0026、\\/、\" 等，防止残留反斜杠截断签名 URL)
  function unescapeBoQ(text) {
    if (typeof text !== "string" || !text) return "";
    try {
      let res = text;
      for (let i = 0; i < 3; i++) {
        res = res
          .replace(/\\+u002f/gi, "/")
          .replace(/\\+u0026/gi, "&")
          .replace(/\\+u003d/gi, "=")
          .replace(/\\+u0022/gi, '"')
          .replace(/\\+u003c/gi, "<")
          .replace(/\\+u003e/gi, ">")
          .replace(/\\+\//g, "/")
          .replace(/\\+"/g, '"')
          .replace(/\\\\/g, "\\");
      }
      return res;
    } catch {
      return text;
    }
  }

  // 校验 flow-content.google 视频直链是否包含完整的 CDN 签名参数 (防止截断的 ?Expires 导致下载成 .xml 错误文件)
  function isCompleteSignedFlowVideoUrl(url) {
    try {
      const parsed = new URL(url);
      if (parsed.hostname === "flow-content.google") {
        return parsed.pathname.startsWith("/video/") &&
               Boolean(parsed.searchParams.get("Expires")) &&
               Boolean(parsed.searchParams.get("Signature"));
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  // 过滤 Google 官方展示页及公共静态样例视频
  function isStaticShowcaseAsset(url) {
    if (!url || typeof url !== "string") return true;
    const u = url.toLowerCase();
    return u.includes("/website/flow/") || 
           u.includes("/flow_camera/") || 
           u.includes("/showcase/") || 
           u.includes("gstatic.com") || 
           u.includes("recaptcha") ||
           u.includes("left.mp4") ||
           u.includes("right.mp4") ||
           u.includes("center.mp4") ||
           u.includes("high.mp4");
  }

  // 辅助函数：提取字符串中所有的 http/https 视频直链与生成的 mediaName
  function extractMediaAssets(text, mediaUrlResponse = false) {
    if (typeof text !== "string" || !text) return { urls: [], mediaNames: [] };
    const cleanText = unescapeBoQ(text);
    const urls = new Set();
    const mediaNames = new Set();
    // 生成后页面的真实视频 CDN：无 .mp4 后缀，图片使用独立的 /image/ 路径。必须包含完整签名参数。
    for (const value of cleanText.match(/https:\/\/flow-content\.google\/video\/[^\s"'<>\\`]+/gi) || []) {
      const candidate = value.replace(/&amp;/g, "&");
      if (isCompleteSignedFlowVideoUrl(candidate)) {
        urls.add(candidate);
      }
    }

    // 保存页确认 uurnC 是 GetMediaUrl；此接口可返回不带 .mp4 后缀的签名视频地址。
    if (mediaUrlResponse) {
      const matches = cleanText.match(/https?:\/\/[^\s"'<>\\]+/g) || [];
      for (const value of matches) {
        try {
          const cleanVal = value.replace(/&amp;/g, "&");
          const parsed = new URL(cleanVal);
          if (/(^|\.)(googleusercontent\.com|googlevideo\.com|storage\.googleapis\.com)$/.test(parsed.hostname) && !isStaticShowcaseAsset(cleanVal)) {
            urls.add(cleanVal);
          }
        } catch (_) {}
      }
    }

    // 1. 匹配标准直链 (mp4, googlevideo, googleapis, video-downloads)
    const directRegex = /https?:\/\/[a-zA-Z0-9_.-]+(?:google[a-zA-Z0-9_.-]*|[a-zA-Z0-9_.-]+)\/[^\s"'\<\>\\\`]+(?:\.mp4|videoplayback|storage\.googleapis\.com\/[^\s"'\<\>\\\`]+|video-downloads[^\s"'\<\>\\\`]+)[^\s"'\<\>\\\`]*/gi;
    let match;
    while ((match = directRegex.exec(cleanText)) !== null) {
      let cleanUrl = match[0].replace(/&amp;/g, "&");
      if (!isStaticShowcaseAsset(cleanUrl)) {
        urls.add(cleanUrl);
      }
    }

    // 2. 匹配 media.getMediaUrlRedirect 直链
    const redirectRegex = /https?:\/\/labs\.google\/fx\/api\/trpc\/media\.getMediaUrlRedirect[^\s"'\<\>\\\`]*/gi;
    while ((match = redirectRegex.exec(cleanText)) !== null) {
      urls.add(match[0]);
    }

    // 3. 提取 mediaName (形如 projects/.../locations/.../media/...)
    const mediaNameRegex = /(projects\/[^\s"'\<\>\`\/]+\/locations\/[^\s"'\<\>\`\/]+(?:\/publishers\/[^\s"'\<\>\`\/]+\/models\/[^\s"'\<\>\`\/]+)?\/media\/[a-zA-Z0-9_-]+)/g;
    while ((match = mediaNameRegex.exec(cleanText)) !== null) {
      const mName = match[1];
      mediaNames.add(mName);
    }

    // 4. 提取相对格式 mediaName (形如 "media/xyz")
    const shortMediaRegex = /["'](media\/[a-zA-Z0-9_-]{8,})["']/g;
    while ((match = shortMediaRegex.exec(cleanText)) !== null) {
      const mName = match[1];
      mediaNames.add(mName);
    }

    return {
      urls: Array.from(urls),
      mediaNames: Array.from(mediaNames)
    };
  }

  // 辅助函数：深度剥离 Google 防注入前缀 (兼容 BoQ )]}' 与 Next.js for(;;);)
  function cleanBoQResponseText(rawText) {
    if (typeof rawText !== "string") return "";
    return rawText
      .replace(/^for\s*\(\s*;;\s*\);/, "")
      .replace(/^\)\]\}'/, "")
      .trim();
  }

  async function parseFetchResponse(response) {
    const contentType = (response.headers.get("Content-Type") || "").toLowerCase();
    try {
      if (contentType.includes("application/octet-stream") || contentType.includes("blob") || contentType.includes("video/") || contentType.includes("image/") || contentType.includes("audio/")) {
        return await response.blob();
      } else if (contentType.includes("form-data")) {
        return await response.formData();
      } else {
        const text = await response.text();
        const cleaned = cleanBoQResponseText(text);
        if (!cleaned) return "";
        try {
          return JSON.parse(cleaned);
        } catch {
          // Google BoQ batchexecute 响应包含长度前缀与多行帧 (如 5014\n[["wrb.fr",...]])，直接返回清洗后的文本供 readRpcFrames 逐帧解析
          return cleaned;
        }
      }
    } catch (e) {
      console.warn("[FlowProxy] 解析普通响应体提示:", e);
    }
    return null;
  }

  function getUrlString(urlObj) {
    if (typeof urlObj === "string") return urlObj;
    if (urlObj instanceof URL) return urlObj.href;
    if (urlObj instanceof Request) return urlObj.url;
    return String(urlObj ?? "");
  }

  // 只接受服务端生成响应中的 media.name；任何 URL 扫描都不能建立归属。
  function mediaIdOf(value) {
    if (typeof value !== "string" || !value.trim()) return null;
    const name = value.trim();
    if (/^[a-zA-Z0-9_-]+$/.test(name)) return name;
    const match = name.match(/(?:^|\/)media\/([a-zA-Z0-9_-]+)$/);
    return match ? match[1] : null;
  }

  function responseMediaLists(data) {
    const lists = [];
    function visit(value, depth = 0) {
      if (depth > 12 || value == null) return;
      if (typeof value === "string") {
        try { visit(JSON.parse(cleanBoQResponseText(value)), depth + 1); } catch (_) {}
      } else if (Array.isArray(value)) {
        value.forEach(item => visit(item, depth + 1));
      } else if (typeof value === "object") {
        if (Array.isArray(value.media)) lists.push(value.media);
        // 只解包已知传输包装，不递归搜输入素材、历史记录等任意字段。
        for (const key of ["result", "data", "json", "response"]) {
          if (value[key] != null) visit(value[key], depth + 1);
        }
      }
    }
    visit(data);
    return lists;
  }

  // BoQ 响应由长度行与独立 JSON 帧组成，不能整体 JSON.parse。
  function readRpcFrames(data) {
    const frames = [];
    const seenFrameKeys = new Set();
    const visit = value => {
      if (!Array.isArray(value)) return;
      if (value[0] === "wrb.fr" && typeof value[1] === "string") {
        try {
          const payload = typeof value[2] === "string" ? JSON.parse(value[2]) : value[2];
          const key = `${value[1]}:${typeof value[2] === "string" ? value[2].length : ""}`;
          if (!seenFrameKeys.has(key)) {
            seenFrameKeys.add(key);
            frames.push({ rpc: value[1], payload, rawPayload: value[2] });
          }
        } catch (_) {}
      } else {
        value.forEach(visit);
      }
    };
    if (typeof data === "string") {
      // 优先按 BoQ 字节长度标记分割块（避免含多行文本的 JSON 块被按行切碎），失败时回退逐行解析
      const lengthBlocks = data.split(/(?:^|\r?\n)\d+\r?\n/).map(s => s.trim()).filter(Boolean);
      for (const block of lengthBlocks) {
        try {
          visit(JSON.parse(block));
        } catch (_) {
          for (const line of block.split(/\r?\n/).map(s => s.trim()).filter(Boolean)) {
            try { visit(JSON.parse(line)); } catch (__) {}
          }
        }
      }
    } else {
      visit(data);
    }
    if (frames.length > 0 && (window.__flowDebug || window.currentProcess)) {
      console.log("[FlowProxy] 🔍 readRpcFrames 提取到的 RPC 帧列表:", frames.map(f => f.rpc));
    }
    return frames;
  }

  // ----------------------------------------------------
  // 2.1 Google Flow BoQ batchexecute 会话上下文 (仅驻留闭包内存，严禁打印/持久化) & as29s 原片直链解析
  // ----------------------------------------------------
  const FLOW_UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const boqRpcCtx = {
    endpoint: "",
    bl: "",
    fSid: "",
    hl: "",
    sourcePath: "",
    authuser: "",
    at: "",
    reqSeq: 100000 + Math.floor(Math.random() * 800000),
  };
  let rawPageFetch = (typeof window !== "undefined" && typeof window.fetch === "function")
    ? window.fetch.bind(window)
    : null;
  const asbTokenToUuid = new Map();
  const MAX_ASB_UUID_ENTRIES = 500;

  function getCurrentFlowProjectUuid() {
    try {
      const m = String(location.pathname || "").match(/\/project\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i);
      return m ? m[1].toLowerCase() : "";
    } catch (_) {
      return "";
    }
  }

  function recordAsbTokenUuid(token, uuid) {
    if (typeof token !== "string" || typeof uuid !== "string") return;
    const cleanTok = token.trim();
    const cleanUuid = uuid.trim().toLowerCase();
    if (cleanTok.length < 24 || !FLOW_UUID_RE.test(cleanUuid)) return;
    if (cleanUuid === getCurrentFlowProjectUuid()) return;
    if (asbTokenToUuid.size >= MAX_ASB_UUID_ENTRIES && !asbTokenToUuid.has(cleanTok)) {
      const oldestKey = asbTokenToUuid.keys().next().value;
      if (oldestKey !== undefined) asbTokenToUuid.delete(oldestKey);
    }
    asbTokenToUuid.set(cleanTok, cleanUuid);
  }

  function indexAsbToUuidFromFrames(frames) {
    if (!Array.isArray(frames) || !frames.length) return;
    const projUuid = getCurrentFlowProjectUuid();
    const scanSubtreeForTokens = (node, ownerUuid, depth) => {
      if (depth > 14 || node == null) return;
      if (typeof node === "string") {
        if (node.length < 24 || node.length > 4096) return;
        const urlRe = /\/asb\/([a-zA-Z0-9_-]{24,260})(?:=|[?&#]|$)/g;
        let m;
        while ((m = urlRe.exec(node)) !== null) {
          recordAsbTokenUuid(m[1], ownerUuid);
        }
        const bare = node.match(/^([A-Za-z0-9_-]{80,260})(?:=[a-zA-Z0-9,_-]+)?$/);
        if (bare) recordAsbTokenUuid(bare[1], ownerUuid);
        return;
      }
      if (Array.isArray(node)) {
        if (typeof node[0] === "string" && FLOW_UUID_RE.test(node[0])) {
          const nested = node[0].toLowerCase();
          if (nested !== projUuid && nested !== ownerUuid) return;
        }
        for (let i = 0; i < node.length; i++) {
          scanSubtreeForTokens(node[i], ownerUuid, depth + 1);
        }
      } else if (typeof node === "object") {
        const vals = Object.values(node);
        for (let i = 0; i < vals.length; i++) {
          scanSubtreeForTokens(vals[i], ownerUuid, depth + 1);
        }
      }
    };
    const visit = (node, depth) => {
      if (depth > 14 || node == null || typeof node !== "object") return;
      if (Array.isArray(node)) {
        if (typeof node[0] === "string" && FLOW_UUID_RE.test(node[0])) {
          const candidate = node[0].toLowerCase();
          if (candidate !== projUuid) {
            scanSubtreeForTokens(node, candidate, depth);
          }
        }
        for (let i = 0; i < node.length; i++) {
          visit(node[i], depth + 1);
        }
      } else {
        const vals = Object.values(node);
        for (let i = 0; i < vals.length; i++) {
          visit(vals[i], depth + 1);
        }
      }
    };
    for (const frame of frames) {
      if (frame && frame.payload != null) visit(frame.payload, 0);
    }
  }

  function extractFormFieldRaw(bodyText, fieldName) {
    if (typeof bodyText !== "string" || !bodyText) return "";
    const re = new RegExp(`(?:^|&)${fieldName}=([^&]+)`);
    const m = bodyText.match(re);
    if (!m || !m[1]) return "";
    const raw = m[1];
    if (/%[0-9a-f]{2}/i.test(raw)) {
      try { return decodeURIComponent(raw); } catch (_) { return raw; }
    }
    return raw;
  }

  function captureBoqRpcContext(url, bodyText) {
    try {
      if (!url || typeof url !== "string" || !/batchexecute/i.test(url)) return;
      const base = (typeof location !== "undefined" && location.href) ? location.href : "https://flow.google.com/";
      const parsed = new URL(url, base);
      if (!/\/batchexecute$/i.test(parsed.pathname)) return;
      const host = parsed.hostname.toLowerCase();
      if (host !== "flow.google.com" && !host.endsWith(".flow.google.com") && host !== "labs.google") return;
      boqRpcCtx.endpoint = `${parsed.origin}${parsed.pathname}`;
      const bl = parsed.searchParams.get("bl");
      const fSid = parsed.searchParams.get("f.sid");
      const hl = parsed.searchParams.get("hl");
      const srcPath = parsed.searchParams.get("source-path");
      const authuser = parsed.searchParams.get("authuser");
      if (bl) boqRpcCtx.bl = bl;
      if (fSid) boqRpcCtx.fSid = fSid;
      if (hl) boqRpcCtx.hl = hl;
      if (srcPath) boqRpcCtx.sourcePath = srcPath;
      if (authuser !== null && authuser !== "") boqRpcCtx.authuser = authuser;
      if (bodyText) {
        const atVal = extractFormFieldRaw(bodyText, "at");
        if (atVal) boqRpcCtx.at = atVal;
      }
    } catch (_) {}
  }

  function parseAs29sOriginalVideo(rawText, targetUuid) {
    const cleanUuid = String(targetUuid || "").trim().toLowerCase();
    const cleaned = cleanBoQResponseText(rawText || "");
    if (!cleaned || !FLOW_UUID_RE.test(cleanUuid)) return null;
    const frames = readRpcFrames(cleaned);
    const as29sFrame = frames.find(f => f && f.rpc === "as29s") || null;
    const payload = as29sFrame ? as29sFrame.payload : null;
    const searchBlocks = [];
    if (payload != null) searchBlocks.push(JSON.stringify(payload));
    searchBlocks.push(cleaned);

    let matchedUrl = "";
    for (const block of searchBlocks) {
      const extracted = extractMediaAssets(block, false);
      for (const candidate of extracted.urls) {
        try {
          const parsed = new URL(candidate);
          if (
            parsed.hostname === "flow-content.google" &&
            parsed.pathname.toLowerCase() === `/video/${cleanUuid}` &&
            isCompleteSignedFlowVideoUrl(candidate)
          ) {
            matchedUrl = candidate;
            break;
          }
        } catch (_) {}
      }
      if (matchedUrl) break;
    }
    if (!matchedUrl) return null;

    let fileSize = 0;
    if (Array.isArray(payload?.[5])) {
      for (let i = payload[5].length - 1; i >= 0; i--) {
        const v = payload[5][i];
        if (typeof v === "number" && Number.isFinite(v) && v >= 1024 && v < 1e10) {
          fileSize = v;
          break;
        }
      }
    }
    const promptText = typeof payload?.[5]?.[1] === "string"
      ? payload[5][1]
      : (typeof payload?.[7]?.[0]?.[7] === "string" ? payload[7][0][7] : "");
    const modelKey = typeof payload?.[7]?.[0]?.[12] === "string"
      ? payload[7][0][12]
      : (typeof payload?.[5]?.[6]?.[1]?.[0]?.[0] === "string" ? payload[5][6][1][0][0] : "");
    return {
      mediaId: cleanUuid,
      url: matchedUrl,
      fileSize,
      modelKey,
      promptSnippet: promptText ? promptText.slice(0, 120) : "",
    };
  }

  async function resolveOriginalFlowVideoUrl(mediaUuid, options = {}) {
    const cleanUuid = String(mediaUuid || "").trim().toLowerCase();
    if (!FLOW_UUID_RE.test(cleanUuid)) {
      return { ok: false, error: "INVALID_UUID" };
    }
    if (cleanUuid === getCurrentFlowProjectUuid()) {
      return { ok: false, error: "PROJECT_UUID" };
    }
    const fetchFn = rawPageFetch || (typeof window !== "undefined" && typeof window.fetch === "function" ? window.fetch.bind(window) : null);
    if (!fetchFn) {
      return { ok: false, error: "NO_FETCH" };
    }
    const wiz = (typeof window !== "undefined" && window.WIZ_global_data && typeof window.WIZ_global_data === "object")
      ? window.WIZ_global_data
      : {};
    const atVal = boqRpcCtx.at || (typeof wiz.SNlM0e === "string" ? wiz.SNlM0e : "");
    if (!atVal) {
      return { ok: false, error: "MISSING_XSRF" };
    }
    const origin = (typeof location !== "undefined" && location.origin) ? location.origin : "https://flow.google.com";
    const endpoints = boqRpcCtx.endpoint
      ? [boqRpcCtx.endpoint]
      : [`${origin}/_/LabsAiSandboxUi/data/batchexecute`, `${origin}/_/LabsFlowUi/data/batchexecute`];
    const bl = boqRpcCtx.bl || (typeof wiz.cfb2h === "string" ? wiz.cfb2h : "");
    const fSid = boqRpcCtx.fSid || (typeof wiz.FdrFJe === "string" ? wiz.FdrFJe : "");
    let pageHl = "";
    let pageAuthuser = "";
    try {
      const sp = new URLSearchParams(location.search || "");
      pageHl = sp.get("hl") || "";
      pageAuthuser = sp.get("authuser") || "";
    } catch (_) {}
    const hl = boqRpcCtx.hl || pageHl || (typeof wiz.eptZe === "string" ? wiz.eptZe : "");
    const authuser = boqRpcCtx.authuser || pageAuthuser;
    const locPath = (typeof location !== "undefined" && location.pathname) ? location.pathname : "/";
    const sourcePath = locPath.startsWith("/project/") ? locPath : (boqRpcCtx.sourcePath || locPath);
    const timeoutMs = Number.isFinite(Number(options.timeoutMs)) ? Math.max(2000, Number(options.timeoutMs)) : 12000;
    const fReq = JSON.stringify([[["as29s", JSON.stringify([cleanUuid]), null, "generic"]]]);

    let lastError = "NO_VIDEO_URL";
    let lastStatus = 0;
    for (const ep of endpoints) {
      boqRpcCtx.reqSeq = (boqRpcCtx.reqSeq + 100000) % 9000000 + 100000;
      const qs = new URLSearchParams();
      qs.set("rpcids", "as29s");
      qs.set("source-path", sourcePath);
      if (bl) qs.set("bl", bl);
      if (fSid) qs.set("f.sid", fSid);
      if (hl) qs.set("hl", hl);
      qs.set("_reqid", String(boqRpcCtx.reqSeq));
      qs.set("rt", "c");
      if (authuser) qs.set("authuser", authuser);

      const form = new URLSearchParams();
      form.set("f.req", fReq);
      form.set("at", atVal);

      const controller = typeof AbortController === "function" ? new AbortController() : null;
      const timer = controller ? setTimeout(() => { try { controller.abort(); } catch (_) {} }, timeoutMs) : null;
      try {
        const resp = await fetchFn(`${ep}?${qs.toString()}`, {
          method: "POST",
          credentials: "include",
          headers: {
            "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
            "x-same-domain": "1",
          },
          body: form.toString(),
          ...(controller ? { signal: controller.signal } : {}),
        });
        lastStatus = Number(resp?.status) || 0;
        if (!resp || !resp.ok) {
          lastError = `HTTP_${lastStatus || 0}`;
          if (lastStatus === 404 && !boqRpcCtx.endpoint) continue;
          return { ok: false, status: lastStatus, error: lastError, fatal: lastStatus === 400 || lastStatus === 401 || lastStatus === 403 };
        }
        if (!boqRpcCtx.endpoint) boqRpcCtx.endpoint = ep;
        const rawText = await resp.text();
        const parsed = parseAs29sOriginalVideo(rawText, cleanUuid);
        if (parsed && parsed.url) {
          return { ok: true, status: lastStatus, ...parsed };
        }
        lastError = "NO_VIDEO_URL";
        return { ok: false, status: lastStatus, error: lastError, fatal: false };
      } catch (err) {
        lastError = (err && err.name === "AbortError") ? "TIMEOUT" : String(err?.message || "NETWORK_ERROR");
      } finally {
        if (timer) clearTimeout(timer);
      }
    }
    return { ok: false, status: lastStatus, error: lastError, fatal: false };
  }

  function receiveGenerationData(data, process, isGenerateRequest) {
    const activeProcess = process || window.currentProcess;
    if (window.__flowDebug || activeProcess || isGenerateRequest) {
      console.log(`[FlowProxy] ⚙️ receiveGenerationData 开始处理: isGenerateRequest=${isGenerateRequest}, process=${activeProcess ? `Row=${activeProcess.rowIndex}, Line=${activeProcess.lineIndex}, SubId=${activeProcess.submissionId}` : 'null'}`);
    }
    if (data == null) return;

    const frames = readRpcFrames(data);
    try { indexAsbToUuidFromFrames(frames); } catch (_) {}
    let boundInThisResponse = false;

    const submission = frames.find(frame => frame.rpc === "eb1hJf" || (Array.isArray(frame.payload?.[2]) && Array.isArray(frame.payload?.[3])));
    if (submission && activeProcess?.submissionId && window.currentProcess === activeProcess) {
      const groups = submission.payload?.[2];
      const media = submission.payload?.[3];
      console.log(`[FlowProxy] 🎯 捕获到提交帧 [${submission.rpc}]:`, {
        submissionId: activeProcess.submissionId,
        groupsCount: Array.isArray(groups) ? groups.length : 0,
        mediaCount: Array.isArray(media) ? media.length : 0,
        groupsSample: groups?.[0],
        mediaSample: media?.[0]
      });
      // 1. 优先使用严格交叉核对
      let ids = Array.isArray(media) && Array.isArray(groups) ? media.filter(item =>
        Array.isArray(item) && typeof item[0] === "string" &&
        groups.some(group => group?.[0] === item[2] && group?.[4] === item[1] && group?.[3]?.[4] === item[0])
      ).map(item => item[0]) : [];

      // 2. 宽松交叉核对兜底：若 groups 结构微调，只要 item[0] (UUID) 出现在 groups 序列化文本中即认领
      if (!ids.length && Array.isArray(media) && Array.isArray(groups)) {
        const groupsJson = JSON.stringify(groups) || "";
        ids = media.filter(item =>
          Array.isArray(item) && typeof item[0] === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(item[0]) &&
          groupsJson.includes(item[0])
        ).map(item => item[0]);
      }

      // 3. 终极兜底：从 groups 或 media 的首项提取新生成的媒体 UUID（排除纯图片素材）
      if (!ids.length && Array.isArray(media) && media.length > 0) {
        ids = media.filter(item => {
          if (!Array.isArray(item) || typeof item[0] !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(item[0])) return false;
          const s = JSON.stringify(item) || "";
          return !s.includes("flow-content.google/image/") || s.includes("flow-content.google/video/");
        }).map(item => item[0]);
      }

      console.log(`[FlowProxy] [${submission.rpc}] 提取到的 mediaIds:`, ids);
      if (ids.length) {
        boundInThisResponse = true;
        activeProcess.mediaBound = true;
        console.log(`[FlowProxy] 🚀 [${submission.rpc}] 成功匹配媒体 ID! 派发 flow-task-media-bound: submissionId=${activeProcess.submissionId}, mediaIds=`, ids);
        window.dispatchEvent(new CustomEvent("flow-task-media-bound", { detail: { submissionId: activeProcess.submissionId, mediaIds: [...new Set(ids)], source: "submission" } }));
      } else {
        console.warn(`[FlowProxy] ⚠️ [${submission.rpc}] 帧存在，暂未直接提取到 mediaIds，将继续通过轮询帧/DOM 认领`);
      }
    }

    // 检查所有 BoQ 轮询帧 (仅在当前任务尚未绑定 mediaId 时尝试通过当前行独有文案认领，严禁使用预设前缀匹配或覆盖已有绑定)
    if (!boundInThisResponse && activeProcess?.submissionId && window.currentProcess === activeProcess && !activeProcess.mediaBound) {
      for (const frame of frames) {
        if (frame.payload) {
          const candidateItems = [];
          const scanItems = obj => {
            if (!obj || typeof obj !== "object") return;
            if (Array.isArray(obj)) {
              if (typeof obj[0] === "string" && /^[a-zA-Z0-9_-]{8,64}$/.test(obj[0]) &&
                  typeof obj[1] === "string" && /^[a-zA-Z0-9_-]{8,64}$/.test(obj[1])) {
                candidateItems.push(obj);
              } else {
                obj.forEach(scanItems);
              }
            } else {
              Object.values(obj).forEach(scanItems);
            }
          };
          scanItems(frame.payload);

          const targetLine = (activeProcess.lineText || "").trim();
          const cleanTargetLine = targetLine.replace(/\s+/g, "");
          const lineSnippet = cleanTargetLine.length >= 6 ? cleanTargetLine.substring(0, Math.min(cleanTargetLine.length, 28)) : "";

          for (const item of candidateItems) {
            const mId = item[0];
            const itemStrings = [];
            const collectStrings = v => {
              if (!v) return;
              if (typeof v === "string" && v.trim().length >= 8) itemStrings.push(v.trim());
              else if (Array.isArray(v)) v.forEach(collectStrings);
              else if (typeof v === "object") Object.values(v).forEach(collectStrings);
            };
            collectStrings(item);

            const promptMatches = lineSnippet && itemStrings.some(rpcStr => {
              const cleanRpc = rpcStr.replace(/\s+/g, "");
              return cleanRpc.includes(lineSnippet);
            });
            if (promptMatches) {
              boundInThisResponse = true;
              activeProcess.mediaBound = true;
              console.log(`[FlowProxy] 🚀 [${frame.rpc}] 通过当前行独有文案识别到任务媒体 ID! 派发 flow-task-media-bound: submissionId=${activeProcess.submissionId}, mediaId=${mId}`);
              window.dispatchEvent(new CustomEvent("flow-task-media-bound", { detail: { submissionId: activeProcess.submissionId, mediaIds: [mId], source: "poll" } }));
              break;
            }
          }
          if (boundInThisResponse) break;
        }
      }
    }

    // 从已解析的 RPC 帧 (JSON.parse 后天然消除转义) 与原始响应文本中提取带完整 CDN 签名的 flow-content.google/video/<mediaId> 视频直链
    const parsedFramesText = frames.length > 0 ? frames.map(f => JSON.stringify(f.payload || "")).join("\n") : "";
    const rawTextForScan = [parsedFramesText, typeof data === "string" ? data : JSON.stringify(data || "")].filter(Boolean).join("\n");
    if (rawTextForScan) {
      const extracted = extractMediaAssets(rawTextForScan, true);
      const dispatchedIds = new Set();
      for (const url of extracted.urls) {
        try {
          const parsed = new URL(url);
          if (parsed.hostname === "flow-content.google" && parsed.pathname.startsWith("/video/") && isCompleteSignedFlowVideoUrl(url)) {
            const mId = parsed.pathname.match(/^\/video\/([a-zA-Z0-9_-]+)/)?.[1];
            if (mId && !dispatchedIds.has(mId)) {
              dispatchedIds.add(mId);
              console.log(`[FlowProxy] 🎉 从网络响应捕获到完整签名视频直链! mediaId=${mId}, URL=${url.substring(0, 120)}`);
              window.dispatchEvent(new CustomEvent("flow-task-media-ready", { detail: { mediaId: mId, url } }));
            }
          }
        } catch (_) {}
      }
    }

    const lists = responseMediaLists(data);
    if (lists.length > 0 && (window.__flowDebug || activeProcess || isGenerateRequest)) {
      console.log(`[FlowProxy] responseMediaLists 解析到 ${lists.length} 组数据，展开后共 ${lists.flat().length} 个媒体条目`);
    }
    const FAIL_STATUS_RE = /(?:FAILED|ERROR|REJECTED|CANCELLED|VIOLAT|UNUSUAL_ACTIVITY|RESOURCE_EXHAUSTED|PERMISSION_DENIED)/i;
    const RPC_FAIL_TEXT_RE = /PUBLIC_ERROR_[A-Z0-9_]+|MEDIA_GENERATION_STATUS_FAILED|UNUSUAL_ACTIVITY|POLICY_VIOLATION|RESOURCE_EXHAUSTED|我们发现了一些异常活动|異常活動|不尋常的活動|unusual activity|致命错误|fatal error/i;

    if (!boundInThisResponse && isGenerateRequest && activeProcess?.submissionId && window.currentProcess === activeProcess) {
      const ids = lists.flat().map(media => mediaIdOf(media?.name)).filter(Boolean);
      if (ids.length) {
        activeProcess.mediaBound = true;
        console.log(`[FlowProxy] 🚀 [mediaLists] 派发 flow-task-media-bound: submissionId=${activeProcess.submissionId}, mediaIds=`, ids);
        window.dispatchEvent(new CustomEvent("flow-task-media-bound", {
          detail: { submissionId: activeProcess.submissionId, mediaIds: [...new Set(ids)], source: "submission" }
        }));
      } else {
        const failMatch = rawTextForScan ? rawTextForScan.match(RPC_FAIL_TEXT_RE) : null;
        if (failMatch) {
          const reason = failMatch[0];
          console.warn(`[FlowProxy] ❌ 生成请求返回明确错误标识 (${reason})，派发 flow-task-media-failed (submissionId=${activeProcess.submissionId})`);
          window.dispatchEvent(new CustomEvent("flow-task-media-failed", {
            detail: { submissionId: activeProcess.submissionId, mediaId: "", status: "RPC_GENERATE_ERROR", reason }
          }));
        } else {
          console.log(`[FlowProxy] ℹ️ 生成请求响应未直接返回 mediaLists ID (submissionId=${activeProcess.submissionId})，继续等待后续轮询帧或 DOM 视频渲染认领`);
        }
      }
    }
    for (const media of lists.flat()) {
      const mediaId = mediaIdOf(media?.name);
      const status = media?.mediaMetadata?.mediaStatus?.mediaGenerationStatus;
      if (window.__flowDebug || activeProcess) {
        console.log(`[FlowProxy] 媒体项状态检查: name=${media?.name}, mediaId=${mediaId}, status=${status}`);
      }
      if (mediaId && status && FAIL_STATUS_RE.test(String(status))) {
        const errMsg = media?.mediaMetadata?.mediaStatus?.errorMessage || media?.mediaMetadata?.mediaStatus?.error || status;
        console.warn(`[FlowProxy] ❌ 检测到视频生成失败状态! mediaId=${mediaId}, status=${status}, reason=${errMsg}`);
        window.dispatchEvent(new CustomEvent("flow-task-media-failed", {
          detail: {
            submissionId: activeProcess?.submissionId || "",
            mediaId,
            status: String(status),
            reason: String(errMsg || status)
          }
        }));
        continue;
      }
      if (!mediaId || status !== "MEDIA_GENERATION_STATUS_SUCCESSFUL") continue;
      const candidates = extractMediaAssets(JSON.stringify(media)).urls;
      const url = candidates.find(value => {
        try {
          const parsed = new URL(value);
          return parsed.hostname === "flow-content.google" && parsed.pathname === `/video/${mediaId}` && isCompleteSignedFlowVideoUrl(value);
        } catch (_) { return false; }
      }) || `https://labs.google/fx/api/trpc/media.getMediaUrlRedirect?name=${encodeURIComponent(media.name)}&mediaUrlType=MEDIA_URL_TYPE_FULL_MEDIA`;
      console.log(`[FlowProxy] 🎉 发现已就绪视频! mediaId=${mediaId}, 最终选定 URL=${url}`);
      window.dispatchEvent(new CustomEvent("flow-task-media-ready", { detail: { mediaId, url } }));
    }
  }

  function shouldInspectNetworkUrl(url) {
    if (!url || typeof url !== "string") return false;
    if (/^(?:blob:|data:)/i.test(url)) return false;
    if (/\.(?:png|jpe?g|webp|gif|svg|ico|woff2?|ttf|css|js|mp4|webm)(?:[?#]|$)/i.test(url)) return false;
    if (/\/\/(?:flow-content\.google|[^/]*\.googleusercontent\.com|fonts\.|play\.google\.com|www\.googletagmanager\.com|www\.google-analytics\.com)/i.test(url)) {
      return false;
    }
    return /(?:labs\.google|flow\.google\.com|_\/LabsFlowUi|_\/AiSandbox|FlowService|aisandbox|batchexecute|trpc|batchAsyncGenerateVideo|batchCheckAsyncVideoGenerationStatus|StreamGenerateContent|BatchGetMedia|ListMedia|L2jnw|eb1hJf|Iyc41d|bOKtO|jwpduf|as29s|nzlxg)/i.test(url);
  }

  function classifyRequest(url, body) {
    let decoded = body || "";
    try { decoded = decodeURIComponent(decoded); } catch (_) {}
    try { if (/%[0-9a-f]{2}/i.test(decoded)) decoded = decodeURIComponent(decoded); } catch (_) {}
    const combined = String(url || "") + decoded;
    const isKnownReadOnlyRpc = /[?&]rpcids=(?:WuwhI|Iyc41d|bOKtO|jwpduf|as29s|nzlxg|uurnC)(?:&|$)/i.test(String(url || ""));
    const looksLikeBatchExecuteGenerate = (
      /batchexecute/i.test(String(url || "")) &&
      !isKnownReadOnlyRpc &&
      /(?:veo[\s_-]*3(?:[\._-]*1)?|omni[\s_-]*1[\._-]*2|VIDEO_FRAMES|VIDEO_REFERENCES|ASPECT_RATIO_|video:batchAsyncGenerateVideo)/i.test(decoded)
    );
    return {
      generate: /video:batchAsyncGenerateVideo|StreamGenerateContent|L2jnw|eb1hJf/.test(combined) || looksLikeBatchExecuteGenerate,
      status: /batchCheckAsyncVideoGenerationStatus|BatchGetMedia|Iyc41d|ListMedia|bOKtO|jwpduf|as29s|nzlxg|batchexecute/.test(combined)
    };
  }

  function isChatGptHost() {
    try {
      const h = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
      return h === "chatgpt.com" || h.endsWith(".chatgpt.com");
    } catch (_) {
      return false;
    }
  }

  function isChatGptFileUploadRequest(method, url) {
    if (!url || typeof url !== "string") return false;
    const m = String(method || "GET").toUpperCase();
    if (m !== "POST" && m !== "PUT") return false;
    return (
      /\/backend-api\/files(?:\/process_upload_stream|\/[^/?#]+\/uploaded|\?|$)/i.test(url) ||
      /\/backend-api\/estuary\/upload/i.test(url) ||
      /\/\/files\.oaiusercontent\.com\//i.test(url) ||
      /\.blob\.core\.windows\.net\//i.test(url) ||
      (/oaiusercontent\.com\//i.test(url) && /[?&](?:sig|se|sv)=/i.test(url))
    );
  }

  const gptUploadNetState = (typeof window !== "undefined")
    ? (window.__flowGptUploadNet = window.__flowGptUploadNet || {
        startedCount: 0,
        inFlightCount: 0,
        completedCount: 0,
        failedCount: 0,
        lastStartedAt: 0,
        lastCompletedAt: 0,
        lastStatus: 0,
        lastUrl: "",
      })
    : null;

  function markGptUploadStart(url) {
    if (!gptUploadNetState) return null;
    gptUploadNetState.startedCount += 1;
    gptUploadNetState.inFlightCount += 1;
    gptUploadNetState.lastStartedAt = Date.now();
    gptUploadNetState.lastUrl = String(url || "").slice(0, 140);
    let done = false;
    return (ok, status) => {
      if (done) return;
      done = true;
      gptUploadNetState.inFlightCount = Math.max(0, gptUploadNetState.inFlightCount - 1);
      if (status) gptUploadNetState.lastStatus = Number(status) || 0;
      if (ok) {
        gptUploadNetState.completedCount += 1;
        gptUploadNetState.lastCompletedAt = Date.now();
      } else {
        gptUploadNetState.failedCount += 1;
      }
    };
  }

  function setupFetchHook() {
    function tryGetSyncFetchBodyText(init) {
      if (!init || !init.body) return { sync: true, text: "" };
      if (typeof init.body === "string") return { sync: true, text: init.body };
      if (typeof URLSearchParams !== "undefined" && init.body instanceof URLSearchParams) return { sync: true, text: init.body.toString() };
      return { sync: false, text: "" };
    }
    async function getFetchBodyText(input, init) {
      if (typeof init?.body === "string") return init.body;
      if (typeof URLSearchParams !== "undefined" && init?.body instanceof URLSearchParams) return init.body.toString();
      if (typeof FormData !== "undefined" && init?.body instanceof FormData) {
        try {
          const pairs = [];
          for (const [k, v] of init.body.entries()) {
            pairs.push(`${k}=${typeof v === "string" ? v : ""}`);
          }
          return pairs.join("&");
        } catch (_) { return ""; }
      }
      if (typeof Blob !== "undefined" && init?.body instanceof Blob) {
        try { return await init.body.text(); } catch (_) { return ""; }
      }
      if (typeof Request !== "undefined" && input instanceof Request) {
        try { return await input.clone().text(); } catch (_) { return ""; }
      }
      return "";
    }

    const originalFetch = window.fetch;
    rawPageFetch = typeof originalFetch === "function" ? originalFetch.bind(window) : rawPageFetch;
    window.fetch = function(input, init) {
      const url = getUrlString(input);
      if (isChatGptHost()) {
        const reqMethod = (init && init.method) || (typeof Request !== "undefined" && input instanceof Request ? input.method : "GET");
        if (isChatGptFileUploadRequest(reqMethod, url)) {
          const finishUpload = markGptUploadStart(url);
          const p = originalFetch.apply(this, arguments);
          if (finishUpload && p && typeof p.then === "function") {
            p.then(
              (resp) => finishUpload(!!(resp && resp.ok), resp && resp.status),
              () => finishUpload(false, 0)
            );
          }
          return p;
        }
      }
      if (!shouldInspectNetworkUrl(url)) {
        return originalFetch.apply(this, arguments);
      }
      const process = window.currentProcess;
      const syncInfo = !(typeof Request !== "undefined" && input instanceof Request) ? tryGetSyncFetchBodyText(init) : { sync: false, text: "" };
      if (/batchexecute/i.test(url)) {
        captureBoqRpcContext(url, syncInfo.sync ? syncInfo.text : "");
      }
      const syncType = syncInfo.sync ? classifyRequest(url, syncInfo.text) : null;
      if (syncType && !syncType.generate && !syncType.status) {
        return originalFetch.apply(this, arguments);
      }
      if (syncType?.generate && process) {
        process.generateRequestSent = true;
      }
      const bodyPromise = syncInfo.sync ? Promise.resolve(syncInfo.text) : getFetchBodyText(input, init);
      if (!syncInfo.sync) {
        void bodyPromise.then(text => {
          if (/batchexecute/i.test(url) && text) captureBoqRpcContext(url, text);
          const type = classifyRequest(url, text);
          if (type.generate && process) {
            process.generateRequestSent = true;
          }
        }).catch(() => {});
      }
      const result = originalFetch.apply(this, arguments);
      result.then(response => {
        if (!response || response.ok === false) {
          if (response && (syncType?.generate || process || window.__flowDebug)) {
            console.warn(`[FlowProxy] ⚠️ Fetch 响应非成功状态 (HTTP ${response.status}): URL=${url.substring(0, 120)}, activeProcess=${process?.submissionId || '无'}`);
          }
          return;
        }
        const copy = response.clone();
        void bodyPromise.then(async text => {
          const type = syncType || classifyRequest(url, text);
          if (!type.generate && !type.status) return;
          if (window.__flowDebug || type.generate || process) {
            console.log(`[FlowProxy] 📥 解析请求响应 (Fetch): URL=${url.substring(0, 120)}, generate=${type.generate}, activeProcess=${process?.submissionId || '无'}`);
          }
          const data = await parseFetchResponse(copy);
          receiveGenerationData(data, process, type.generate);
        }).catch(err => console.warn("[FlowProxy] ID 响应解析失败", err));
      }).catch(() => {});
      return result;
    };
  }

  function getXhrBodyText(body) {
    if (typeof body === "string") return body;
    if (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) return body.toString();
    if (typeof FormData !== "undefined" && body instanceof FormData) {
      try {
        const pairs = [];
        for (const [k, v] of body.entries()) {
          pairs.push(`${k}=${typeof v === "string" ? v : ""}`);
        }
        return pairs.join("&");
      } catch (_) {}
    }
    return "";
  }

  // Hook XMLHttpRequest
  function setupXhrHook() {
    const open = XMLHttpRequest.prototype.open;
    const send = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function(method, url) {
      this._flowMethod = String(method || "GET").toUpperCase();
      this._flowUrl = getUrlString(url);
      return open.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function(body) {
      const url = this._flowUrl || "";
      let xUploadFinish = null;
      if (isChatGptHost() && isChatGptFileUploadRequest(this._flowMethod, url)) {
        xUploadFinish = markGptUploadStart(url);
        if (xUploadFinish) {
          this.addEventListener("loadend", function() {
            const st = Number(this.status) || 0;
            xUploadFinish(st >= 200 && st < 300, st);
          }, { once: true });
        }
      }
      if (!shouldInspectNetworkUrl(url)) {
        try {
          return send.apply(this, arguments);
        } catch (err) {
          if (xUploadFinish) xUploadFinish(false, 0);
          throw err;
        }
      }
      const process = window.currentProcess;
      const bodyText = getXhrBodyText(body);
      if (/batchexecute/i.test(url)) {
        captureBoqRpcContext(url, bodyText);
      }
      const type = classifyRequest(url, bodyText);
      if (type.generate && process) {
        process.generateRequestSent = true;
      }
      if ((type.generate || type.status) && (window.__flowDebug || type.generate || process)) {
        console.log(`[FlowProxy] 🌐 捕获网络请求 (XHR): URL=${url.substring(0, 120)}, generate=${type.generate}, activeProcess=${process?.submissionId || '无'}`);
      }
      if (type.generate || type.status) this.addEventListener("load", function() {
        if (this.status < 200 || this.status >= 300) {
          if (window.__flowDebug || process) {
            console.warn(`[FlowProxy] ⚠️ XHR 响应非成功状态 (${this.status}): URL=${url.substring(0, 120)}`);
          }
          return;
        }
        try {
          if (window.__flowDebug || type.generate || process) {
            console.log(`[FlowProxy] 📥 开始解析 XHR 响应: URL=${url.substring(0, 120)}`);
          }
          const data = this.responseType === "json" ? this.response : cleanBoQResponseText(this.responseText || "");
          receiveGenerationData(data, process, type.generate);
        } catch (err) { console.warn("[FlowProxy] XHR ID 解析失败", err); }
      }, { once: true });
      return send.apply(this, arguments);
    };
  }

  // ----------------------------------------------------
  // 3. Hook webpackChunk_N_E 窃取 React 模块
  // ----------------------------------------------------
  function hookModuleFactory(chunk, index) {
    if (window.modulefactory) return;
    const firstKey = Object.keys(chunk)[0];
    const originalFactory = chunk[firstKey];
    console.log("[FlowProxy] 发现 Webpack 模块加载，开始挂载 modulefactory...");
    chunk[firstKey] = function() {
      window.modulefactory = arguments[2]; // 保存 Webpack module map
      originalFactory.apply(this, arguments);
    };
  }

  const moduleState = { Modules: [] };

  function refreshModules() {
    if (!window.modulefactory) return;
    console.log("[FlowProxy] 刷新模块缓存中...");
    
    moduleState.Modules = Object.keys(window.modulefactory.m).map(id => {
      let moduleExports = null;
      try {
        moduleExports = window.modulefactory(id);
      } catch {}
      return moduleExports;
    });

    const findModule = (predicate) => {
      const results = [];
      moduleState.Modules.forEach(mod => {
        if (typeof mod !== "undefined") {
          if (typeof predicate === "string") {
            if (typeof mod.default === "object") {
              for (const k in mod.default) if (k === predicate) results.push(mod);
            }
            for (const k in mod) if (k === predicate) results.push(mod);
          } else if (typeof predicate === "function") {
            if (predicate(mod)) results.push(mod);
          }
        }
      });
      return results;
    };

    const getModule = (predicate) => {
      const results = [];
      moduleState.Modules.forEach(mod => {
        if (typeof mod !== "undefined") {
          if (typeof predicate === "string") {
            if (typeof mod.default === "object") {
              for (const k in mod.default) if (k === predicate) results.push(mod);
            }
            for (const k in mod) if (k === predicate) results.push(mod);
          } else if (typeof predicate === "function") {
            const mapped = predicate(mod);
            if (mapped) results.push(mapped);
          }
        }
      });
      return results;
    };

    const findFunction = (query) => {
      if (moduleState.Modules.length === 0) throw Error("无模块缓存");
      const results = [];
      if (typeof query === "string") {
        moduleState.Modules.forEach(mod => {
          if (mod.toString().includes(query)) results.push(mod);
        });
      } else if (typeof query === "function") {
        moduleState.Modules.forEach(mod => {
          if (query(mod)) results.push(mod);
        });
      }
      return results;
    };

    window.moduleManager = {
      modules: moduleState.Modules,
      findModule,
      getModule,
      findFunction,
      get: window.modulefactory ? (id => window.modulefactory(id)) : null
    };
  }

  function setupWebpackHook() {
    if (window.webpackChunk_N_E) {
      console.log("[FlowProxy] webpackChunk_N_E 已经存在，将无法自动 hook chunk 加载");
    } else {
      window.webpackChunk_N_E = [];
      const originalPush = window.webpackChunk_N_E.push;
      window.fbmodules = {};
      const pendingModules = {};
      window.replaceIds = [];
      
      const storePredicate = (storeKey) => (mod) => {
        if (typeof mod === "object") {
          for (const k of Object.keys(mod)) {
            try {
              const keys = Object.keys(mod[k]);
              if (keys.includes("getState") && keys.includes("setState") && storeKey in mod[k].getState()) {
                return mod[k];
              }
            } catch {}
          }
        }
      };

      // 暴露全局 require，模拟 CJS 加载核心 React Store
      window.require = function(moduleName) {
        if (!fbmodules[moduleName]) {
          if (!window.moduleManager) return {};
          let targetModule;
          if (["workflows", "projectDetails", "collections"].includes(moduleName)) {
            targetModule = window.moduleManager.getModule(storePredicate(moduleName));
          } else {
            // 如需获取 react, react-dom 等模块
            if (moduleName === "react") {
              targetModule = window.moduleManager.findModule(mod => mod && mod.createElement);
            } else if (moduleName === "react-dom") {
              targetModule = window.moduleManager.findModule(mod => mod && mod.hydrateRoot && mod.render);
            }
          }
          if (!targetModule?.[0]) return {};
          fbmodules[moduleName] = targetModule?.[0];
        }
        return fbmodules[moduleName];
      };

      let pushCount = 0;
      const registeredPushes = { 0: originalPush };
      let refreshTimeout;

      Object.defineProperty(webpackChunk_N_E, "push", {
        get: () => {
          if (pushCount > 0) {
            const currentIdx = pushCount;
            return function() {
              // 触发模块 hook
              const chunk = arguments[0][1];
              replaceIds.forEach(id => {
                if (pendingModules[id]) {
                  pendingModules[id](chunk, fbmodules);
                } else {
                  window.replaceIds = window.replaceIds.filter(x => x !== id);
                }
              });

              if (window.__flowNeedsWebpackRefresh) {
                clearTimeout(refreshTimeout);
                refreshTimeout = setTimeout(() => {
                  refreshModules();
                }, 1000);
              }

              return registeredPushes[currentIdx].apply(webpackChunk_N_E, arguments);
            };
          }
          return originalPush;
        },
        set: val => {
          pushCount++;
          registeredPushes[pushCount] = val;
        }
      });

      // 注册初始 Hook
      const initialId = "hook-initial";
      pendingModules[initialId] = hookModuleFactory;
      window.replaceIds.push(initialId);
    }
  }

  // ----------------------------------------------------
  // 4. 执行初始化 Hook
  // ----------------------------------------------------
  setupFetchHook();
  setupXhrHook();
  setupWebpackHook();
  
  try {
    Object.defineProperty(window, "__flowProxyResolveOriginalVideo", {
      value: resolveOriginalFlowVideoUrl,
      writable: false,
      configurable: true,
      enumerable: false,
    });
    Object.defineProperty(window, "__flowProxyLookupUuidForAsb", {
      value: (token) => {
        const key = String(token || "").trim();
        return key ? (asbTokenToUuid.get(key) || null) : null;
      },
      writable: false,
      configurable: true,
      enumerable: false,
    });
  } catch (_) {}

  console.log("[FlowProxy] 代理拦截已就绪。");
})();
