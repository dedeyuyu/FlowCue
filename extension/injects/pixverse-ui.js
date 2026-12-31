// injects/pixverse-ui.js - PixVerse V6 (app.pixverse.ai) Reference Mode Story Automation & Hosted Bridge
// Runs in MAIN world alongside flow-proxy.js (which supplies __flowDelay / __flowSetKeepAwake / __pxNetState).

(function() {
  "use strict";
  if (typeof window === "undefined") return;
  if (window.top && window.top !== window) return;

  const host = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
  if (!(host === "pixverse.ai" || host.endsWith(".pixverse.ai"))) return;

  const PX_SCRIPT_VERSION = "2.1.21";
  const pxLog = (typeof console !== "undefined" && typeof console.log === "function") ? console.log.bind(console) : () => {};
  const pxWarn = (typeof console !== "undefined" && typeof console.warn === "function") ? console.warn.bind(console) : () => {};
  const pxError = (typeof console !== "undefined" && typeof console.error === "function") ? console.error.bind(console) : () => {};
  pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] PixVerse 自动化桥接脚本启动...`);

  // ----------------------------------------------------
  // 1. 基础桥接工具（复用 content-isolated.js postMessage 通道）
  // ----------------------------------------------------
  const extensionCallbacks = new Map();
  const ackedCallbacks = new Set();
  const NON_RETRYABLE_ACTIONS = new Set(["download", "closeBrowser", "focusMyTab", "keepTabAwake", "nativeFileInputUpload", "nativeClick"]);

  function delay(ms) {
    if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(ms);
    }
    return new Promise((r) => setTimeout(r, ms));
  }

  function sendToExtension(action, data) {
    return new Promise((resolve) => {
      const callbackId = "px_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
      let tRetry1 = null;
      let tRetry2 = null;
      let tTimeout = null;
      let settled = false;

      const finish = (resp) => {
        if (settled) return;
        settled = true;
        extensionCallbacks.delete(callbackId);
        ackedCallbacks.delete(callbackId);
        if (tRetry1) clearTimeout(tRetry1);
        if (tRetry2) clearTimeout(tRetry2);
        if (tTimeout) clearTimeout(tTimeout);
        resolve(resp);
      };

      extensionCallbacks.set(callbackId, finish);

      const postPayload = () => {
        if (!extensionCallbacks.has(callbackId)) return;
        try {
          const targetOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
          window.postMessage({ sender: "flow-main", callbackId, payload: { action, ...data } }, targetOrigin);
        } catch (err) {
          finish({ error: String(err?.message || err) });
        }
      };

      postPayload();

      if (!NON_RETRYABLE_ACTIONS.has(action)) {
        tRetry1 = setTimeout(() => {
          if (extensionCallbacks.has(callbackId) && !ackedCallbacks.has(callbackId)) postPayload();
        }, 800);
        tRetry2 = setTimeout(() => {
          if (extensionCallbacks.has(callbackId) && !ackedCallbacks.has(callbackId)) postPayload();
        }, 2500);
      }

      const timeoutMs =
        action === "download" ? 90000 :
        (action === "nativeFileInputUpload" ? 30000 :
        (action === "readLocalImage" ? 20000 : 12000));
      tTimeout = setTimeout(() => {
        finish({ error: `扩展通信超时 (${action})` });
      }, timeoutMs);
    });
  }

  let desktopLocalImageReader = null;
  let desktopManualDownloadFn = null;
  let openPanelHandler = null;
  let desktopConnected = false;
  let desktopSendFn = null;
  let liveStepHint = "";
  let claimInFlightPromise = null;

  function setLiveStepHint(hint = "") {
    liveStepHint = String(hint || "").trim();
    updatePanelToggleBadge();
  }

  function isDesktopConnected() {
    return !!desktopConnected;
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) return;
    if (event.data.sender === "flow-isolated-ack" && event.data.callbackId) {
      ackedCallbacks.add(event.data.callbackId);
      return;
    }
    if (event.data.sender === "flow-isolated" && event.data.callbackId) {
      const cb = extensionCallbacks.get(event.data.callbackId);
      if (cb) cb(event.data.response);
      return;
    }
    if (event.data.sender === "flow-isolated-event" && event.data.event) {
      handleExtensionDownloadEvent(event.data.event, event.data.data || {});
      return;
    }
    if (event.data.sender === "flow-isolated-open-panel" && typeof openPanelHandler === "function") {
      openPanelHandler();
    }
  });

  // ----------------------------------------------------
  // 2. 运行状态与本地存储
  // ----------------------------------------------------
  const STORAGE_KEY = "flowcue_pixverse_state_v1";
  const CLAIM_STORAGE_KEY = "flowcue_pixverse_daily_claim_v1";
  const MAX_HISTORY_ITEMS = 80;
  const DEFAULT_VIDEO_WAIT_MS = 480000;
  let isStopRequested = false;
  let runningPromise = null;
  let activeVideoWaitCancel = null;
  const state = {
    isRunning: false,
    tasks: [],
    history: [],
    currentIndex: 0
  };

  function todayDateStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function isClaimedTodayLocally() {
    try {
      return localStorage.getItem(CLAIM_STORAGE_KEY) === todayDateStr();
    } catch (_) {
      return false;
    }
  }

  function markClaimedTodayLocally() {
    try {
      localStorage.setItem(CLAIM_STORAGE_KEY, todayDateStr());
    } catch (_) {}
  }

  function getTaskDisplayFilename(t) {
    if (!t || typeof t !== "object") return "pixverse_video.mp4";
    if (t.video_filename) return String(t.video_filename);
    if (t.clean_stem) return `${t.clean_stem}.mp4`;
    if (t.download_path) {
      const last = String(t.download_path).split("/").pop();
      if (last) return last;
    }
    const base = String(t.segment_name || t.task_id || "pixverse_video").replace(/[\\/:*?"<>|\r\n\t]+/g, "_");
    return base.toLowerCase().endsWith(".mp4") ? base : `${base}.mp4`;
  }

  function getTaskDownloadPath(t) {
    if (!t || typeof t !== "object") return "FlowCue_Story/pixverse_video.mp4";
    if (t.download_path) {
      const p = String(t.download_path).replace(/\\/g, "/");
      return p.toLowerCase().endsWith(".mp4") ? p : `${p}.mp4`;
    }
    const proj = String(t.project_name || "StoryProject").replace(/[\\/:*?"<>|\r\n\t]+/g, "_").trim() || "StoryProject";
    const fname = getTaskDisplayFilename(t);
    return `FlowCue_Story/${proj}/${fname}`;
  }

  function _matchTaskRecord(item, matcher) {
    if (!item || !matcher) return false;
    if (typeof matcher === "string") {
      return item.task_id === matcher || item.download_path === matcher || item.video_filename === matcher;
    }
    const tid = matcher.task_id || matcher.taskId || "";
    const dp = matcher.download_path || matcher.filename || "";
    const vf = matcher.video_filename || "";
    const url = matcher.url || matcher.video_url || "";
    if (tid && item.task_id === tid) return true;
    if (dp && item.download_path === dp) return true;
    if (vf && (item.video_filename === vf || getTaskDisplayFilename(item) === vf)) return true;
    if (url && item.video_url && item.video_url === url) return true;
    return false;
  }

  function upsertHistoryTask(taskObj) {
    if (!taskObj || typeof taskObj !== "object") return;
    const snap = {
      ...taskObj,
      _transient: undefined,
      _awaitingDesktopDl: !!taskObj._awaitingDesktopDl,
      _autoFallbackTriggered: !!taskObj._autoFallbackTriggered,
      video_filename: getTaskDisplayFilename(taskObj),
      download_path: getTaskDownloadPath(taskObj),
      download_status: taskObj.download_status || "none",
      download_source: taskObj.download_source || "",
      download_error: taskObj.download_error || "",
      updated_at: Date.now()
    };
    const idx = state.history.findIndex((h) => _matchTaskRecord(h, snap));
    if (idx >= 0) {
      const prev = state.history[idx];
      state.history[idx] = {
        ...prev,
        ...snap,
        video_url: snap.video_url || prev.video_url || "",
        download_status: (snap.download_status && snap.download_status !== "none") ? snap.download_status : (prev.download_status || "none"),
        download_source: snap.download_source || prev.download_source || "",
      };
    } else {
      state.history.unshift(snap);
      if (state.history.length > MAX_HISTORY_ITEMS) {
        state.history.length = MAX_HISTORY_ITEMS;
      }
    }
  }

  function loadLocalState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed?.tasks)) state.tasks = parsed.tasks;
      if (Array.isArray(parsed?.history)) state.history = parsed.history.slice(0, MAX_HISTORY_ITEMS);
      state.currentIndex = Number(parsed?.currentIndex) || 0;
    } catch (_) {}
  }

  function saveLocalState() {
    try {
      const slimTasks = state.tasks.map((t) => ({ ...t, _transient: undefined }));
      const slimHist = state.history.slice(0, MAX_HISTORY_ITEMS).map((t) => ({ ...t, _transient: undefined }));
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        tasks: slimTasks,
        history: slimHist,
        currentIndex: state.currentIndex
      }));
    } catch (_) {}
  }

  function getUndownloadedGeneratedCount() {
    const seen = new Set();
    let count = 0;
    for (const t of [...state.tasks, ...state.history]) {
      const key = t?.task_id || getTaskDownloadPath(t);
      if (!t || seen.has(key)) continue;
      seen.add(key);
      if (t.status === "success" && t.download_status !== "downloaded") count++;
    }
    return count;
  }

  function updatePanelToggleBadge() {
    if (typeof document === "undefined") return;
    const btn = document.getElementById("px-panel-toggle-btn");
    if (!btn) return;
    const pendingDl = getUndownloadedGeneratedCount();
    const total = state.tasks.length || state.history.length;
    const connTag = desktopConnected ? " · 已连" : "";
    if (liveStepHint) {
      const shortHint = liveStepHint.length > 18 ? `${liveStepHint.slice(0, 18)}…` : liveStepHint;
      btn.textContent = `🎞️ PX · ${shortHint}`;
    } else if (pendingDl > 0) {
      btn.textContent = `🎞️ FlowCue PX (${pendingDl}未下载)`;
    } else if (total > 0) {
      btn.textContent = `🎞️ FlowCue PX (${total})${connTag}`;
    } else {
      btn.textContent = `🎞️ FlowCue PX${connTag}`;
    }
  }

  function markTaskDownloaded(matcher, source = "desktop", message = "") {
    let touched = false;
    const applyMark = (item) => {
      item.download_status = "downloaded";
      item.download_source = source || item.download_source || "desktop";
      item.download_error = "";
      item._awaitingDesktopDl = false;
      if (message) item.message = message;
      touched = true;
    };
    for (const t of state.tasks) if (_matchTaskRecord(t, matcher)) applyMark(t);
    for (const h of state.history) if (_matchTaskRecord(h, matcher)) applyMark(h);
    if (touched) {
      saveLocalState();
      renderQueueTable();
      updatePanelToggleBadge();
    }
    return touched;
  }

  function collectDomVideoUrls() {
    const out = [];
    const seen = new Set();
    const pushUrl = (u) => {
      const s = String(u || "").trim();
      if (!s || seen.has(s) || s.startsWith("blob:")) return;
      if (!/^https:\/\/[^\s"'<>]+\.mp4/i.test(s)) return;
      seen.add(s);
      out.push(s);
    };
    // 严格仅扫描个人资产网格 ([data-library-key] / [data-library-browser]) 或已打开的资产预览弹窗内的真实视频，
    // 彻底屏蔽首页「V7 创作精选」(<a href="/feed/...">) 及社区展示视频！
    document.querySelectorAll?.("video[src], video source[src], a[href*='.mp4']").forEach((el) => {
      if (isOwnExtensionNode(el)) return;
      if (el.getAttribute?.("aria-hidden") === "true") return;
      if (el.closest?.('a[href*="/feed"], [data-feed], [data-closed], [hidden]')) return;
      const inPersonalScope = !!el.closest?.('[data-library-key], [data-library-browser], [role="dialog"][data-open]');
      if (!inPersonalScope) return;
      pushUrl(el.getAttribute?.("src") || el.getAttribute?.("href") || el.currentSrc || "");
    });
    return out;
  }

  function scanPageVideosForFallback() {
    const out = [];
    const seen = new Set();
    const addUrl = (u, source) => {
      const s = String(u || "").trim();
      if (!s || seen.has(s) || s.startsWith("blob:")) return;
      seen.add(s);
      out.push({ url: s, source });
    };
    for (const u of collectDomVideoUrls()) addUrl(u, "dom");
    const netUrls = window.__pxNetState?.videoUrls || [];
    for (let i = netUrls.length - 1; i >= 0; i--) addUrl(netUrls[i], "network");
    try {
      if (typeof performance !== "undefined" && typeof performance.getEntriesByType === "function") {
        const res = performance.getEntriesByType("resource") || [];
        for (let i = res.length - 1; i >= 0; i--) {
          const name = String(res[i]?.name || "");
          if (/media\.pixverse\.ai.*\.mp4/i.test(name) || /\.mp4(?:\?|$)/i.test(name)) {
            addUrl(name, "resource");
          }
        }
      }
    } catch (_) {}
    return out;
  }

  async function tryInPageBlobDownload(url, fileName) {
    const cleanName = String(fileName || "pixverse_video.mp4").split("/").pop() || "pixverse_video.mp4";
    try {
      if (typeof fetch === "function" && typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
        const resp = await fetch(url, { mode: "cors", credentials: "omit" });
        if (resp && resp.ok) {
          const blob = await resp.blob();
          if (blob && blob.size > 0) {
            const objUrl = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = objUrl;
            a.download = cleanName;
            a.style.cssText = "display:none;";
            (document.body || document.documentElement)?.appendChild?.(a);
            a.click?.();
            a.remove?.();
            const rt = setTimeout(() => { try { URL.revokeObjectURL(objUrl); } catch (_) {} }, 60000);
            if (typeof rt?.unref === "function") rt.unref();
            return { ok: true, mode: "blob" };
          }
        }
      }
    } catch (_) {}

    try {
      const a = document.createElement("a");
      a.href = url;
      a.download = cleanName;
      a.target = "_blank";
      a.rel = "noopener";
      a.style.cssText = "display:none;";
      (document.body || document.documentElement)?.appendChild?.(a);
      a.click?.();
      a.remove?.();
      return { ok: true, mode: "anchor" };
    } catch (err) {
      return { ok: false, error: String(err?.message || err) };
    }
  }

  async function triggerBrowserTaskDownload(t, { manual = false, overrideUrl = "", skipDesktop = false } = {}) {
    if (!t || typeof t !== "object") return { ok: false, error: "无效任务对象" };
    let targetUrl = String(overrideUrl || t.video_url || "").trim();
    if (!targetUrl) {
      const scanned = scanPageVideosForFallback();
      if (scanned.length >= 1 && (scanned.length === 1 || manual)) {
        targetUrl = scanned[0].url;
      }
    }
    if (!targetUrl) {
      const msg = "未捕获到该分镜的 PixVerse 视频链接，请点「🔍 扫描页面视频」或打开视频预览后重试";
      t.download_status = "failed";
      t.download_error = msg;
      upsertHistoryTask(t);
      saveLocalState();
      renderQueueTable();
      updatePanelToggleBadge();
      return { ok: false, error: msg };
    }

    t.video_url = targetUrl;
    t._awaitingDesktopDl = false;
    t.download_status = "downloading";
    t.download_error = "";
    const dlPath = getTaskDownloadPath(t);
    const fileName = getTaskDisplayFilename(t);
    t.download_path = dlPath;
    t.video_filename = fileName;
    upsertHistoryTask(t);
    saveLocalState();
    renderQueueTable();
    updatePanelToggleBadge();

    if (
      manual &&
      !skipDesktop &&
      isDesktopConnected() &&
      typeof desktopManualDownloadFn === "function" &&
      (t.target_video_path || t.project_name || t.batch_id)
    ) {
      try {
        const dRes = await desktopManualDownloadFn(t, targetUrl);
        if (dRes && dRes.accepted) {
          t._awaitingDesktopDl = true;
          t.download_status = "downloading";
          t.message = "已通知 FlowCue 桌面端直接下载保存...";
          upsertHistoryTask(t);
          saveLocalState();
          renderQueueTable();
          updatePanelToggleBadge();
          return { ok: true, source: "desktop", target_path: dRes.target_path || "", filename: dlPath };
        }
      } catch (_) {}
    }

    const pxId = String(t.task_id || `px_${Date.now()}`);
    const res = await sendToExtension("download", {
      url: targetUrl,
      filename: dlPath,
      task: {
        platform: "pixverse",
        taskId: pxId,
        submissionId: pxId,
        mediaId: pxId,
        download_path: dlPath,
        video_filename: fileName,
        project_name: t.project_name || "",
        segment_name: t.segment_name || "",
        batch_id: t.batch_id || "",
        manual: !!manual
      }
    });

    if (res?.error) {
      const fb = await tryInPageBlobDownload(targetUrl, fileName);
      if (fb.ok) {
        t.download_status = fb.mode === "blob" ? "downloaded" : "downloading";
        t.download_source = fb.mode === "blob" ? "browser_blob" : "browser_anchor";
        t.download_error = "";
        t.message = "已通过浏览器直链兜底下载并命名";
        upsertHistoryTask(t);
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
        return { ok: true, source: t.download_source, filename: fileName, warning: res.error };
      }
      t.download_status = "failed";
      t.download_error = String(res.error);
      upsertHistoryTask(t);
      saveLocalState();
      renderQueueTable();
      updatePanelToggleBadge();
      if (isDesktopConnected() && typeof desktopSendFn === "function" && t.batch_id) {
        desktopSendFn({
          type: "hosted_task_status",
          platform: "pixverse",
          batch_id: t.batch_id,
          task_id: t.task_id || "",
          segment_name: t.segment_name || "",
          download_path: dlPath,
          video_filename: fileName,
          status: "browser_download_failed",
          message: `浏览器下载启动失败：${res.error}`
        });
      }
      return { ok: false, error: String(res.error) };
    }

    upsertHistoryTask(t);
    saveLocalState();
    renderQueueTable();
    updatePanelToggleBadge();
    return { ok: true, source: "extension", downloadId: res?.downloadId, filename: dlPath };
  }

  function handleExtensionDownloadEvent(eventName, data) {
    const taskInfo = data?.task || {};
    if (taskInfo.platform && taskInfo.platform !== "pixverse") return;
    const matcher = {
      task_id: taskInfo.taskId || "",
      download_path: taskInfo.download_path || "",
      video_filename: taskInfo.video_filename || "",
      url: taskInfo.url || ""
    };
    const matched = [...state.tasks, ...state.history].filter((it) => _matchTaskRecord(it, matcher));
    if (!matched.length) return;

    if (eventName === "downloadCompleted") {
      markTaskDownloaded(matcher, "browser_ext", `浏览器已下载 (${data?.filename || taskInfo.download_path || ""})`);
      if (isDesktopConnected() && typeof desktopSendFn === "function") {
        for (const t of matched) {
          if (t.batch_id) {
            desktopSendFn({
              type: "hosted_task_status",
              platform: "pixverse",
              batch_id: t.batch_id,
              task_id: t.task_id || "",
              segment_name: t.segment_name || "",
              download_path: getTaskDownloadPath(t),
              video_filename: getTaskDisplayFilename(t),
              status: "browser_downloaded",
              message: "浏览器扩展已完成 PixVerse 下载并归位"
            });
          }
        }
      }
    } else if (eventName === "downloadFailed") {
      for (const t of matched) {
        t.download_status = "failed";
        t.download_error = String(data?.error || "下载中断");
      }
      saveLocalState();
      renderQueueTable();
      updatePanelToggleBadge();
    }
  }

  // ----------------------------------------------------
  // 3. DOM 辅助、登录/积分检测与每日 30 积分自动领取
  // ----------------------------------------------------
  function isOwnExtensionNode(el) {
    if (!el || typeof el !== "object") return false;
    let cur = el;
    while (cur) {
      if (cur.id === "flow-batch-overlay" || cur.id === "flow-batch-fab" || cur.id === "px-panel-toggle-btn" || cur.id === "px-floating-toast") {
        return true;
      }
      cur = cur.parentElement || cur.parentNode || null;
    }
    return false;
  }

  function isElementVisible(el) {
    if (!el || typeof el !== "object") return false;
    if (el.hasAttribute?.("hidden") || el.hasAttribute?.("inert") || el.hasAttribute?.("data-closed") || el.getAttribute?.("aria-hidden") === "true") return false;
    if (el.style?.display === "none" || el.style?.visibility === "hidden" || el.style?.opacity === "0" || el.style?.pointerEvents === "none") return false;
    if (typeof getComputedStyle === "function") {
      try {
        const cs = getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0" || cs.pointerEvents === "none")) return false;
      } catch (_) {}
    }
    return true;
  }

  async function waitUntil(pred, timeoutMs = 10000, intervalMs = 120) {
    const start = Date.now();
    while (Date.now() - start <= timeoutMs) {
      if (isStopRequested) return false;
      try {
        const v = pred();
        if (v) return v;
      } catch (_) {}
      await delay(intervalMs);
    }
    return false;
  }

  async function ensureInViewport(el) {
    if (!el || typeof el.getBoundingClientRect !== "function") return;
    try {
      const r = el.getBoundingClientRect();
      const vh = (typeof window !== "undefined" && window.innerHeight) || 900;
      const vw = (typeof window !== "undefined" && window.innerWidth) || 1440;
      const outOfView = !r || r.width === 0 || r.height === 0 || r.top < 12 || r.bottom > vh - 12 || r.left < 0 || r.right > vw;
      if (outOfView) {
        el.scrollIntoView?.({ block: "nearest", inline: "nearest" });
        await delay(260);
      }
    } catch (_) {}
  }

  function getClickableCenterRect(el) {
    if (!el) return null;
    try {
      const r = typeof el.getBoundingClientRect === "function" ? el.getBoundingClientRect() : null;
      if (r && r.width > 0 && r.height > 0) return r;
    } catch (_) {}
    // 若外层容器为 display:contents 等导致宽高为 0，取第一个可见子元素坐标
    try {
      const kids = Array.from(el.querySelectorAll?.("*") || []);
      for (const ch of kids) {
        if (typeof ch.getBoundingClientRect !== "function") continue;
        const cr = ch.getBoundingClientRect();
        if (cr && cr.width > 0 && cr.height > 0) return cr;
      }
    } catch (_) {}
    return null;
  }

  function getBestClickableTarget(el) {
    if (!el) return null;
    // 实测 PixVerse Base UI 的外层 [data-base-ui-click-trigger] 内部包含 flex 子元素，优先取带尺寸的可见内层 .cursor-pointer 或文本 span
    try {
      const inner = el.querySelector?.(".cursor-pointer");
      if (inner && getClickableCenterRect(inner)) return inner;
    } catch (_) {}
    if (getClickableCenterRect(el)) return el;
    try {
      const kids = Array.from(el.querySelectorAll?.("span, div, button") || []);
      const hit = kids.find((k) => getClickableCenterRect(k));
      if (hit) return hit;
    } catch (_) {}
    return el;
  }

  // 完整 Pointer + Mouse + Click 合成事件链：兼容 @base-ui/react 与 React 19 Floating UI（即使 F12 打开导致 CDP 被占用也能点开弹窗！）
  async function cleanClick(el) {
    if (!el) return false;
    const target = getBestClickableTarget(el) || el;
    await ensureInViewport(target);
    const r = getClickableCenterRect(target) || getClickableCenterRect(el);
    const cx = r ? Math.round(r.left + r.width / 2) : 10;
    const cy = r ? Math.round(r.top + r.height / 2) : 10;
    const baseOpts = {
      bubbles: true,
      cancelable: true,
      composed: true,
      view: typeof window !== "undefined" ? window : undefined,
      clientX: cx,
      clientY: cy,
      screenX: cx,
      screenY: cy,
      button: 0
    };

    try {
      const hasPointer = typeof PointerEvent === "function";
      const hasMouse = typeof MouseEvent === "function";
      if (hasPointer) {
        target.dispatchEvent?.(new PointerEvent("pointerover", { ...baseOpts, buttons: 0, pointerId: 1, pointerType: "mouse", isPrimary: true }));
        target.dispatchEvent?.(new PointerEvent("pointerenter", { ...baseOpts, bubbles: false, buttons: 0, pointerId: 1, pointerType: "mouse", isPrimary: true }));
      }
      if (hasMouse) {
        target.dispatchEvent?.(new MouseEvent("mouseover", { ...baseOpts, buttons: 0 }));
      }
      if (hasPointer) {
        target.dispatchEvent?.(new PointerEvent("pointerdown", { ...baseOpts, buttons: 1, pointerId: 1, pointerType: "mouse", isPrimary: true }));
      }
      if (hasMouse) {
        target.dispatchEvent?.(new MouseEvent("mousedown", { ...baseOpts, buttons: 1 }));
      }
      try { el.focus?.({ preventScroll: true }); } catch (_) { try { el.focus?.(); } catch (_) {} }
      if (hasPointer) {
        target.dispatchEvent?.(new PointerEvent("pointerup", { ...baseOpts, buttons: 0, pointerId: 1, pointerType: "mouse", isPrimary: true }));
      }
      if (hasMouse) {
        target.dispatchEvent?.(new MouseEvent("mouseup", { ...baseOpts, buttons: 0 }));
      }
      if (typeof target.click === "function") {
        target.click();
        return true;
      }
      if (hasMouse) {
        target.dispatchEvent?.(new MouseEvent("click", { ...baseOpts, buttons: 0, detail: 1 }));
        return true;
      }
    } catch (_) {}

    try {
      if (typeof el.click === "function") {
        el.click();
        return true;
      }
    } catch (_) {}
    return false;
  }

  async function nativeClickOnly(el) {
    if (!el) return { ok: false, error: "目标元素为空" };
    const target = getBestClickableTarget(el) || el;
    await ensureInViewport(target);
    await delay(140);
    const r = getClickableCenterRect(target) || getClickableCenterRect(el);
    if (!r || r.width <= 0 || r.height <= 0) {
      return { ok: false, error: "目标元素无有效屏幕坐标" };
    }
    const x = Math.round(r.left + r.width / 2);
    const y = Math.round(r.top + r.height / 2);
    try {
      const res = await sendToExtension("nativeClick", { x, y });
      if (res && res.ok) return { ok: true, x, y };
      if (res?.code === "DEBUGGER_OCCUPIED" || /another debugger|开发者工具/i.test(String(res?.error || ""))) {
        pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ℹ️ 检测到已打开 F12 调试器占用 CDP 硬件点击，自动切换合成指针事件点击`);
      }
      return { ok: false, code: res?.code || "", error: res?.error || "nativeClick 失败", x, y };
    } catch (e) {
      return { ok: false, error: String(e?.message || e), x, y };
    }
  }

  // 不再在同一调用中同时发「合成点击 + 硬件点击」，避免把 Base UI 弹窗点开又立刻点关！
  async function safeClick(el, { useNativeFallback = false } = {}) {
    if (!el) return false;
    if (useNativeFallback) {
      const nr = await nativeClickOnly(el);
      if (nr.ok) return true;
      // 仅在无 CDP 环境的单测/F12占用兜底中退回完整指针点击
      return await cleanClick(el);
    }
    return await cleanClick(el);
  }

  async function sendKeyOnElement(el, key = "Enter", { native = false } = {}) {
    const target = el || (typeof document !== "undefined" ? (document.activeElement || document) : null);
    const code = key === "Enter" ? "Enter" : (key === " " ? "Space" : key);
    const keyCode = key === "Enter" ? 13 : (key === " " ? 32 : (key === "Escape" ? 27 : (key === "ArrowLeft" ? 37 : (key === "ArrowRight" ? 39 : 0))));
    try {
      if (target && typeof KeyboardEvent === "function") {
        target.dispatchEvent?.(new KeyboardEvent("keydown", { key, code, keyCode, which: keyCode, bubbles: true, cancelable: true }));
        target.dispatchEvent?.(new KeyboardEvent("keyup", { key, code, keyCode, which: keyCode, bubbles: true, cancelable: true }));
      }
    } catch (_) {}
    if (native) {
      try { await sendToExtension("nativeKeyPress", { key }); } catch (_) {}
    }
  }

  async function sendEscapeKey({ native = false } = {}) {
    try {
      if (typeof KeyboardEvent === "function" && typeof document !== "undefined") {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true }));
        document.dispatchEvent(new KeyboardEvent("keyup", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true }));
      }
    } catch (_) {}
    if (native) {
      try { await sendToExtension("nativeKeyPress", { key: "Escape" }); } catch (_) {}
    }
  }

  async function closePopoverOrDialog(dialogFinder, { label = "弹窗", timeoutMs = 2500 } = {}) {
    const cur = typeof dialogFinder === "function" ? dialogFinder() : null;
    if (!cur) return true;
    // 1) 优先点击弹窗内的关闭按钮
    const closeBtn = cur.querySelector?.('button[aria-label="关闭"], button[aria-label="Close"], button[data-dialog-close]');
    if (closeBtn && isElementVisible(closeBtn)) {
      await cleanClick(closeBtn);
      await delay(300);
      if (!dialogFinder()) return true;
    }
    // 2) 发送 Escape
    await sendEscapeKey({ native: false });
    let gone = await waitUntil(() => !dialogFinder(), 900, 100);
    if (gone) return true;
    // 3) 硬件 Escape 兜底
    await sendEscapeKey({ native: true });
    gone = await waitUntil(() => !dialogFinder(), Math.max(800, timeoutMs - 900), 120);
    if (!gone) {
      pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⚠️ 关闭${label}超时，继续后续步骤`);
    }
    return !!gone;
  }

  function detectPixVerseLoginState() {
    try {
      const p = String((typeof location !== "undefined" && location.pathname) || "");
      if (/\/(login|signin|sign-in|auth)\b/i.test(p)) {
        return { loggedIn: false, reason: "当前处于 PixVerse 登录页面" };
      }
    } catch (_) {}

    const dialogs = document.querySelectorAll?.('[role="dialog"]') || [];
    for (const dlg of dialogs) {
      if (isOwnExtensionNode(dlg) || !isReallyShown(dlg)) continue;
      const txt = (dlg.textContent || "").replace(/\s+/g, " ").trim();
      if (txt && txt.length <= 500 && /(?:登录|注册|continue\s+with\s+google|sign\s+in|log\s+in)/i.test(txt) && !/奖励中心|reward\s*center|模型|分辨率/i.test(txt)) {
        return { loggedIn: false, reason: "页面弹出登录弹窗" };
      }
    }

    const avatarMenu = document.querySelector?.('aside [aria-label="菜单"], aside img[src*="profile-picture"], aside button[aria-label="领取积分"], aside a[href="/creation/assets"]');
    if (avatarMenu) return { loggedIn: true, reason: "" };

    const loginBtn = Array.from(document.querySelectorAll?.("button, a") || []).find((b) => {
      if (isOwnExtensionNode(b) || !isElementVisible(b)) return false;
      const txt = (b.textContent || b.getAttribute?.("aria-label") || "").replace(/\s+/g, " ").trim();
      return /^(?:登录|立即登录|登录\/注册|Sign\s*in|Log\s*in)$/i.test(txt);
    });
    if (loginBtn) return { loggedIn: false, reason: `页面显示「${(loginBtn.textContent || "").trim()}」` };

    return { loggedIn: null, reason: "" };
  }

  function findCreditBalanceInSidebar() {
    // 1) 优先信任网络接口返回的真实钱包余额（credit_daily + credit_monthly + credit_package）
    if (window.__pxNetState && typeof window.__pxNetState.lastCredits === "number" && Number.isFinite(window.__pxNetState.lastCredits)) {
      return window.__pxNetState.lastCredits;
    }
    // 2) 兜底：从左侧栏用户卡片（[aria-label="菜单"] 内部，排除红点消息角标 bg-[#e92a1b] / 消息按钮）读取真实显示积分（如 ⚡ 330）
    try {
      const menuCard = document.querySelector?.('aside [aria-label="菜单"]');
      if (menuCard && isReallyShown(menuCard)) {
        const spans = Array.from(menuCard.querySelectorAll?.("span, div") || []);
        for (const sp of spans) {
          if ((sp.children?.length || 0) > 0) continue;
          if (sp.closest?.('[aria-label="消息"]') || String(sp.className || "").includes("e92a1b")) continue;
          const t = (sp.textContent || "").replace(/[,，\s]+/g, "").trim();
          if (/^\d{1,6}$/.test(t)) {
            const n = parseInt(t, 10);
            if (Number.isFinite(n) && n >= 0) return n;
          }
        }
      }
    } catch (_) {}
    return null;
  }

  function findClaimCreditsTrigger() {
    const aside = document.querySelector?.("aside");
    const scope = aside || document;
    const direct = scope.querySelector?.('button[aria-label="领取积分"], button[aria-label*="Claim"], button[aria-label*="积分"], button[aria-label*="Reward"]');
    if (direct) return direct;
    return Array.from(scope.querySelectorAll?.("button") || []).find((b) => {
      if (isOwnExtensionNode(b)) return false;
      const lbl = `${b.getAttribute?.("aria-label") || ""} ${b.textContent || ""}`.trim();
      return /领取积分|每日奖励|reward|claim\s*credit/i.test(lbl);
    }) || null;
  }

  function findRewardCenterDialog() {
    const dialogs = Array.from(document.querySelectorAll?.('[role="dialog"], [data-home-creator-popover], [data-base-ui-portal] div') || []);
    for (const d of dialogs) {
      if (isOwnExtensionNode(d) || !isReallyShown(d)) continue;
      if (d.hasAttribute?.("data-closed") || d.closest?.("[data-closed], [hidden], [inert]")) continue;
      const txt = (d.textContent || "").replace(/\s+/g, " ").trim();
      if (/奖励中心|Reward\s*Center/i.test(txt) && /每日登录|Daily\s*Login|每日奖励/i.test(txt)) {
        return d;
      }
    }
    return null;
  }

  function findDailyLoginActionInDialog(dlg) {
    if (!dlg) return null;
    const rows = Array.from(dlg.querySelectorAll?.("div, li, section") || []);
    let bestRow = null;
    for (const row of rows) {
      const txt = (row.textContent || "").replace(/\s+/g, " ").trim();
      if (/每日登录|Daily\s*Login/i.test(txt) && txt.length <= 80 && row.querySelector?.("button")) {
        bestRow = row;
      }
    }
    const targetScope = bestRow || dlg;
    const btn = Array.from(targetScope.querySelectorAll?.("button") || []).find((b) => {
      if (isOwnExtensionNode(b)) return false;
      const t = (b.textContent || b.getAttribute?.("aria-label") || "").replace(/\s+/g, " ").trim();
      return /(?:领取|已领取|Claim|Claimed|Check\s*in|签到)/i.test(t) || b.hasAttribute?.("disabled");
    }) || bestRow?.querySelector?.("button") || null;
    if (!btn) return null;
    const btnText = (btn.textContent || btn.getAttribute?.("aria-label") || "").replace(/\s+/g, " ").trim();
    const isClaimed = !!btn.disabled || btn.hasAttribute?.("disabled") || /已领取|claimed|completed/i.test(btnText);
    const isClaimable = !isClaimed && /(?:领取|claim|collect|check\s*in|签到)/i.test(btnText);
    return { button: btn, text: btnText, isClaimed, isClaimable };
  }

  async function claimDailyCreditsIfAvailable({ force = false } = {}) {
    if (claimInFlightPromise) {
      return await claimInFlightPromise;
    }
    const login = detectPixVerseLoginState();
    if (login.loggedIn === false) {
      return { ok: false, notLoggedIn: true, claimed: false, alreadyClaimed: false, reason: login.reason };
    }
    if (!force && isClaimedTodayLocally()) {
      return { ok: true, claimed: false, alreadyClaimed: true, cached: true };
    }
    const knownCredits = findCreditBalanceInSidebar();
    if (!force && knownCredits != null && knownCredits >= 30) {
      pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 💰 当前账号余额已有 ${knownCredits} 积分 (≥30)，跳过弹出奖励中心直接开工`);
      return { ok: true, claimed: false, alreadyClaimed: false, sufficientCredits: knownCredits };
    }

    claimInFlightPromise = (async () => {
      try {
        const trigger = findClaimCreditsTrigger();
        if (!trigger) {
          return { ok: false, claimed: false, alreadyClaimed: false, reason: "未找到侧栏「领取积分」按钮" };
        }

        let dlg = findRewardCenterDialog();
        if (!dlg) {
          await cleanClick(trigger);
          await delay(500);
          dlg = await waitUntil(() => findRewardCenterDialog(), 3200, 100);
          if (!dlg) {
            await nativeClickOnly(trigger);
            await delay(500);
            dlg = await waitUntil(() => findRewardCenterDialog(), 3500, 100);
          }
        }
        if (!dlg) {
          return { ok: false, claimed: false, alreadyClaimed: false, reason: "打开奖励中心弹窗失败" };
        }
        await delay(400);

        const action = findDailyLoginActionInDialog(dlg);
        if (!action) {
          await closePopoverOrDialog(findRewardCenterDialog, { label: "奖励中心" });
          await delay(400);
          return { ok: false, claimed: false, alreadyClaimed: false, reason: "未在奖励中心找到「每日登录 30积分」条目" };
        }

        if (action.isClaimed) {
          markClaimedTodayLocally();
          await closePopoverOrDialog(findRewardCenterDialog, { label: "奖励中心" });
          await delay(450);
          return { ok: true, claimed: false, alreadyClaimed: true, creditsAwarded: 0 };
        }

        if (action.isClaimable) {
          await cleanClick(action.button);
          await delay(500);
          let done = await waitUntil(() => {
            const curDlg = findRewardCenterDialog();
            if (!curDlg) return true;
            const curAct = findDailyLoginActionInDialog(curDlg);
            return curAct && curAct.isClaimed;
          }, 3500, 120);
          if (!done && action.button && !action.button.disabled) {
            await nativeClickOnly(action.button);
            await delay(500);
            done = await waitUntil(() => {
              const curDlg = findRewardCenterDialog();
              if (!curDlg) return true;
              const curAct = findDailyLoginActionInDialog(curDlg);
              return curAct && curAct.isClaimed;
            }, 3500, 120);
          }
          if (done) {
            markClaimedTodayLocally();
            pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🎁 已自动领取 PixVerse 每日登录 30 积分！`);
          }
          await closePopoverOrDialog(findRewardCenterDialog, { label: "奖励中心" });
          await delay(500);
          return { ok: !!done, claimed: !!done, alreadyClaimed: false, creditsAwarded: done ? 30 : 0 };
        }

        await closePopoverOrDialog(findRewardCenterDialog, { label: "奖励中心" });
        await delay(450);
        return { ok: true, claimed: false, alreadyClaimed: false, reason: `当前按钮状态: ${action.text}` };
      } finally {
        claimInFlightPromise = null;
      }
    })();
    return await claimInFlightPromise;
  }

  function readPixVerseAccountInfo() {
    const login = detectPixVerseLoginState();
    if (login.loggedIn === false) {
      return {
        logged_in: false,
        login_reason: login.reason || "PixVerse 页面未登录",
        credits: 0,
        daily_claimed: false,
        free_quota_available: false,
        quota_verified: true,
        quota_text: "🔒 未登录 PixVerse"
      };
    }
    const credits = findCreditBalanceInSidebar();
    const dlg = findRewardCenterDialog();
    const dailyAct = dlg ? findDailyLoginActionInDialog(dlg) : null;
    const claimed = dailyAct ? dailyAct.isClaimed : isClaimedTodayLocally();
    let freeAvail = null;
    if (credits != null) {
      freeAvail = credits >= 30 || !claimed;
    } else if (dailyAct && dailyAct.isClaimable) {
      freeAvail = true;
    }
    const qText = credits != null
      ? `🎞️ ${credits} 积分${claimed ? " (今日已领)" : ""}`
      : (claimed ? "🎞️ PixVerse 在线 (今日已领30分)" : "🎞️ PixVerse V6 就绪");
    return {
      logged_in: login.loggedIn,
      login_reason: "",
      credits: credits != null ? credits : (claimed ? 30 : null),
      daily_claimed: claimed,
      free_quota_available: freeAvail,
      quota_verified: credits != null,
      quota_text: qText
    };
  }

  // ----------------------------------------------------
  // 4. 创作台展开、参考模式切换、9图上传与提示词输入
  // ----------------------------------------------------
  // PixVerse 页面存在两套创作框（顶部紧凑版 + 展开版），且新版 V7 已全面取消 #fusion-* 固定 id、
  // 同时预先挂载了多个 data-closed="" / hidden="" 的关闭弹窗；必须严格检查自身及全部祖先节点的可见性！
  function isReallyShown(el) {
    if (!el || !isElementVisible(el)) return false;
    try {
      if (el.closest?.('[inert], [aria-hidden="true"], [hidden], [data-closed]')) return false;
    } catch (_) {}
    try {
      let cur = el.parentElement || el.parentNode;
      let depth = 0;
      while (cur && cur.nodeType === 1 && depth < 16) {
        if (cur.style?.display === "none" || cur.style?.visibility === "hidden" || cur.style?.opacity === "0" || cur.style?.pointerEvents === "none") return false;
        if (cur.hasAttribute?.("hidden") || cur.hasAttribute?.("inert") || cur.hasAttribute?.("data-closed") || cur.getAttribute?.("aria-hidden") === "true") return false;
        if (typeof getComputedStyle === "function") {
          try {
            const pcs = getComputedStyle(cur);
            if (pcs && (pcs.display === "none" || pcs.visibility === "hidden" || pcs.opacity === "0" || pcs.pointerEvents === "none")) return false;
          } catch (_) {}
        }
        cur = cur.parentElement || cur.parentNode;
        depth++;
      }
    } catch (_) {}
    try {
      if (typeof el.getClientRects === "function" && el.getClientRects().length === 0) return false;
    } catch (_) {}
    return true;
  }

  function pickVisibleById(id, { strictShown = false } = {}) {
    let all = [];
    try { all = Array.from(document.querySelectorAll?.(`[id="${id}"]`) || []); } catch (_) { all = []; }
    if (!all.length) {
      const single = document.getElementById?.(id) || null;
      if (!single) return null;
      return strictShown ? (isReallyShown(single) ? single : null) : single;
    }
    const shown = all.find(isReallyShown);
    if (shown) return shown;
    if (strictShown) return null;
    return all.find((el) => isElementVisible(el)) || all[0];
  }

  function findVisibleCreatorPromptArea() {
    const fMain = pickVisibleById("fusion-video_maker_main", { strictShown: true });
    if (fMain) {
      const pa = fMain.querySelector?.("[data-video-maker-prompt-area]");
      if (pa && isReallyShown(pa)) return pa;
      return fMain;
    }
    const areas = Array.from(document.querySelectorAll?.("[data-video-maker-prompt-area]") || []);
    return areas.find(isReallyShown) || null;
  }

  function findAnyModelChip() {
    // 1) 优先精确匹配可见的 #fusion-model
    const shownFusion = pickVisibleById("fusion-model", { strictShown: true });
    if (shownFusion) return shownFusion;

    // 2) 匹配其他模式带 -model 后缀的可见元素（涵盖 V7 改名模式，且排除包裹整条工具栏的大容器）
    let cands = [];
    try { cands = Array.from(document.querySelectorAll?.('[id$="-model"]') || []); } catch (_) { cands = []; }
    const shownModel = cands.find((el) => {
      if (!isReallyShown(el) || !String(el.id || "").endsWith("-model")) return false;
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!t || t.length > 48 || /(?:360|480|540|720|1080)P|\d+:\d+/i.test(t)) return false;
      return /PixVerse\s*V\d|PixVerse\b|Kling|Veo|Wan|Seedance/i.test(t);
    });
    if (shownModel) return shownModel;

    // 3) 兼容 V7 无 -model id 的情况：在创作栏工具条或表单对话框触发器中按文本查 PixVerse V7/V6
    let toolbarBtns = [];
    try {
      toolbarBtns = Array.from(document.querySelectorAll?.(
        '[data-creator-toolbar] [role="button"], [data-creator-secondary-controls] [role="button"], [id$="-video_maker_secondary"] [role="button"], [data-home-creator] [aria-haspopup="dialog"], form [aria-haspopup="dialog"], form [role="button"]'
      ) || []);
    } catch (_) { toolbarBtns = []; }
    const byToolbar = toolbarBtns.find((el) => {
      if (isOwnExtensionNode(el) || !isReallyShown(el)) return false;
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!t || t.length > 48) return false;
      if (/(?:360|480|540|720|1080)P|\d+:\d+/i.test(t)) return false;
      return /PixVerse\s*V\d/i.test(t);
    });
    if (byToolbar) return byToolbar;

    // 4) 兜底：查页面可见文本为 "PixVerse V7" / "PixVerse V6" 的叶子元素并取其外层可点击按钮
    let spans = [];
    try { spans = Array.from(document.querySelectorAll?.("form span, form div, [data-creator-toolbar] span, [data-creator-toolbar] div") || []); } catch (_) { spans = []; }
    const leaf = spans.find((el) => {
      if (isOwnExtensionNode(el) || !isReallyShown(el) || (el.children && el.children.length > 0)) return false;
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      return /^PixVerse\s*V\d(?:\.\d)?$/i.test(t);
    });
    if (leaf) {
      return leaf.closest?.('[role="button"], [aria-haspopup="dialog"], button') || leaf.parentElement || leaf;
    }
    return null;
  }

  function findParamChip() {
    const shownFusion = pickVisibleById("fusion-key_parameters", { strictShown: true });
    if (shownFusion) return shownFusion;
    let bySuffix = [];
    try { bySuffix = Array.from(document.querySelectorAll?.('[id$="-key_parameters"]') || []); } catch (_) { bySuffix = []; }
    const shownSuffix = bySuffix.find((el) => isReallyShown(el) && String(el.id || "").endsWith("-key_parameters"));
    if (shownSuffix) return shownSuffix;
    let toolbarBtns = [];
    try {
      toolbarBtns = Array.from(document.querySelectorAll?.(
        '[data-creator-toolbar] [role="button"], [data-creator-secondary-controls] [role="button"], [id$="-video_maker_secondary"] [role="button"], form [aria-haspopup="dialog"]'
      ) || []);
    } catch (_) { toolbarBtns = []; }
    const byText = toolbarBtns.find((el) => {
      if (isOwnExtensionNode(el) || !isReallyShown(el)) return false;
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!t || t.length > 64 || /PixVerse\s*V\d/i.test(t)) return false;
      return /(?:360|480|540|720|1080)P/i.test(t) || /\d+:\d+/.test(t);
    });
    return byText || pickVisibleById("fusion-key_parameters");
  }

  function findReferenceModeTab() {
    const fNode = pickVisibleById("fusion", { strictShown: true });
    if (fNode) return fNode;
    const tabs = Array.from(document.querySelectorAll?.("[data-mode-tab]") || []);
    const shownRef = tabs.find((el) => {
      if (isOwnExtensionNode(el) || !isReallyShown(el)) return false;
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      return /参考|reference/i.test(t) && !/首尾帧|图文|模板|编辑|transition|template|edit/i.test(t);
    });
    if (shownRef) return shownRef;
    const anyTab = Array.from(document.querySelectorAll?.('[data-creator-mode-header] [role="tab"], [data-creator-mode-header] button, [data-creator-mode-header] div, nav button, [role="tablist"] [role="tab"]') || [])
      .find((el) => {
        if (isOwnExtensionNode(el) || !isReallyShown(el)) return false;
        const t = (el.textContent || "").replace(/\s+/g, "").trim();
        return /^(?:参考|参考参考|reference|referencereference)$/i.test(t);
      });
    return anyTab || pickVisibleById("fusion") || tabs.find((el) => /参考|reference/i.test(el.textContent || "")) || null;
  }

  function isModeTabMarkedActive(tabEl) {
    if (!tabEl) return false;
    const check = (node) => {
      if (!node || node.nodeType !== 1) return false;
      if (node.hasAttribute?.("data-mode-tab-active")) return true;
      if (node.getAttribute?.("aria-selected") === "true" || node.getAttribute?.("aria-pressed") === "true") return true;
      if (node.getAttribute?.("data-state") === "active") return true;
      return false;
    };
    if (check(tabEl)) return true;
    const inner = tabEl.querySelector?.("[data-mode-tab]");
    if (inner && check(inner)) return true;
    if (tabEl.querySelector?.("[data-mode-tab-active], [data-mode-tab-selection]")) return true;
    if (tabEl.parentElement && check(tabEl.parentElement)) return true;
    return false;
  }

  function hasVisibleReferenceCreatorUI() {
    if (pickVisibleById("fusion-video_maker_main", { strictShown: true })) return true;
    const sels = [
      "[data-reference-mixed-upload-scroll]",
      "[data-reference-prompt-body]",
      ".tiptap.fusion-prompt-editor",
      '[data-placeholder*="参考"]',
      '[data-placeholder*="reference" i]',
      "[data-video-maker-prompt-area] [data-video-upload-placeholder]"
    ];
    for (const sel of sels) {
      let nodes = [];
      try { nodes = Array.from(document.querySelectorAll?.(sel) || []); } catch (_) { nodes = []; }
      if (nodes.some(isReallyShown)) return true;
    }
    return false;
  }

  async function ensureVideoCategoryAndReferenceMode() {
    // 1) 若创作栏处于 compact/inert（如在 /creation/assets 页），尝试激活展开
    const header = pickVisibleById("image_text-video_maker_header") || document.querySelector?.("[data-creator-mode-header]");
    const activeBody = document.querySelector?.("[data-creator-active-body]");
    const isCompact = !!document.querySelector?.('[data-creator-dock-state="compact"]') || !!header?.hasAttribute?.("inert");
    if (isCompact && (activeBody || document.querySelector?.("[data-floating-creator]"))) {
      await safeClick(activeBody || document.querySelector("[data-floating-creator]"));
      await delay(350);
    }

    // 2) 选择左侧垂直分类「视频 (#video-category)」
    const vidTab = pickVisibleById("video-category", { strictShown: true }) ||
      document.getElementById?.("video-category") ||
      Array.from(document.querySelectorAll?.('nav[aria-label="创建"] button[role="tab"], [data-creator-category-rail] button[role="tab"]') || [])
        .find((b) => isReallyShown(b) && /视频|video/i.test(b.getAttribute?.("aria-label") || b.textContent || ""));
    if (vidTab && vidTab.getAttribute?.("aria-selected") !== "true") {
      await safeClick(vidTab);
      await waitUntil(() => vidTab.getAttribute?.("aria-selected") === "true" || !!findReferenceModeTab(), 3000, 80);
      await delay(200);
    }

    // 3) 判断或切换至「参考」模式（兼容 V6 #fusion 与 V7 任意改名 DOM）
    const isRefActive = () => {
      const refTab = findReferenceModeTab();
      const tabActive = isModeTabMarkedActive(refTab);
      const refUiShown = hasVisibleReferenceCreatorUI();
      if (tabActive && (refUiShown || !!findVisibleCreatorPromptArea() || !!findAnyModelChip())) {
        return true;
      }
      if (refUiShown && (!refTab || tabActive)) {
        return true;
      }
      // 兜底：若页面已可见参考图上传区或「上传参考图」提示词框，说明参考模式已生效
      if (refUiShown) return true;
      return false;
    };

    if (!isRefActive()) {
      const refWrapper = findReferenceModeTab();
      if (!refWrapper) {
        return { ok: false, error: "未找到 PixVerse「参考」模式标签，请确认停留在主页创作区" };
      }
      const clickTarget = refWrapper.querySelector?.("[data-mode-tab]") || refWrapper;
      pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ 正在点击「参考」模式标签...`);
      await cleanClick(clickTarget);
      await delay(500);
      let ok = await waitUntil(isRefActive, 4000, 120);
      if (!ok && clickTarget !== refWrapper) {
        await cleanClick(refWrapper);
        await delay(500);
        ok = await waitUntil(isRefActive, 3000, 120);
      }
      if (!ok) {
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ 切换「参考」改用原生硬件点击重试...`);
        await nativeClickOnly(clickTarget);
        await delay(600);
        ok = await waitUntil(isRefActive, 4500, 120);
      }
      if (!ok) {
        const tabsDbg = Array.from(document.querySelectorAll?.("[data-mode-tab]") || [])
          .filter(isReallyShown)
          .map((t) => `${(t.textContent || "").replace(/\s+/g, "").slice(0, 8)}${t.hasAttribute?.("data-mode-tab-active") ? "*" : ""}`)
          .join(",");
        const chipTxt = (findAnyModelChip()?.textContent || "").replace(/\s+/g, " ").trim();
        pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 切换参考模式超时诊断: tabs=[${tabsDbg}] model=${chipTxt} hasRefUI=${hasVisibleReferenceCreatorUI()}`);
        return { ok: false, error: `切换 PixVerse「参考」模式超时（tabs=${tabsDbg || "无"}, model=${chipTxt || "无"}）` };
      }
      await delay(700);
    }
    return { ok: true };
  }

  function getRefScrollContainer() {
    const fMain = pickVisibleById("fusion-video_maker_main", { strictShown: true });
    if (fMain) {
      const s1 = fMain.querySelector?.("[data-reference-mixed-upload-scroll]");
      if (s1) return s1;
    }
    const all = Array.from(document.querySelectorAll?.("[data-reference-mixed-upload-scroll]") || []);
    return all.find(isReallyShown) || all[0] || findVisibleCreatorPromptArea() || null;
  }

  function getUploadedRefThumbImgs() {
    const scrollBox = getRefScrollContainer();
    if (!scrollBox) return [];
    return Array.from(scrollBox.querySelectorAll?.("img[src]") || []).filter((img) => {
      const src = String(img.getAttribute?.("src") || img.src || "");
      return /^(?:https?:|blob:|data:)/i.test(src) && !img.closest?.("[data-node-view-wrapper]");
    });
  }

  function getRefCount() {
    const thumbCnt = getUploadedRefThumbImgs().length;
    const scrollBox = getRefScrollContainer();
    const delCnt = scrollBox
      ? Array.from(scrollBox.querySelectorAll?.('button[aria-label="删除"], button[aria-label="Delete"], button[aria-label="Remove"]') || []).length
      : 0;
    return Math.max(thumbCnt, delCnt);
  }

  function findActiveUploadInput() {
    const scopes = [
      pickVisibleById("fusion-video_maker_main", { strictShown: true }),
      getRefScrollContainer(),
      findVisibleCreatorPromptArea(),
      document
    ].filter(Boolean);
    const seen = new Set();
    for (const root of scopes) {
      if (seen.has(root)) continue;
      seen.add(root);
      const all = Array.from(root.querySelectorAll?.('#fusion-customer_media_assets input[type="file"], [data-slot="upload"] input[type="file"], input[type="file"]') || [])
        .filter((inp) => {
          if (isOwnExtensionNode(inp)) return false;
          if (inp.closest?.('[data-library-browser], [inert], [aria-hidden="true"]')) return false;
          return true;
        });
      const enabled = all.filter((inp) => {
        if (inp.disabled || inp.hasAttribute?.("disabled")) return false;
        const trig = inp.parentElement?.querySelector?.('[data-slot="upload-trigger"]');
        if (trig && trig.getAttribute?.("aria-disabled") === "true") return false;
        return true;
      });
      if (enabled.length) return enabled[enabled.length - 1];
      if (root !== document && all.length) return all[all.length - 1];
    }
    return null;
  }

  async function clearReferencesAndPrompt() {
    const existingRefs = getRefCount();
    const editor = findPixVersePromptEditor();
    const existingText = (editor?.textContent || "").replace(/\s+/g, "").trim();
    if (existingRefs === 0 && !existingText) return true;

    const promptArea = findVisibleCreatorPromptArea() ||
      document.querySelector?.("#fusion-video_maker_main [data-video-maker-prompt-area]") ||
      document.querySelector?.("[data-video-maker-prompt-area]") ||
      document;
    const resetBtn = promptArea.querySelector?.('button[aria-label="重置"], button[aria-label="Reset"]');
    if (resetBtn && !resetBtn.disabled && !resetBtn.hasAttribute?.("disabled")) {
      await safeClick(resetBtn);
      await delay(300);
    }
    for (let guard = 0; guard < 12; guard++) {
      const scrollBox = getRefScrollContainer();
      const delBtns = scrollBox ? Array.from(scrollBox.querySelectorAll?.('button[aria-label="删除"], button[aria-label="Delete"], button[aria-label="Remove"]') || []) : [];
      if (!delBtns.length && getRefCount() === 0) break;
      if (delBtns.length) {
        await safeClick(delBtns[0]);
        await delay(200);
      } else {
        break;
      }
    }
    return true;
  }

  function dataUrlToFileObj(dataUrl, fileName) {
    try {
      const parts = String(dataUrl || "").split(",");
      if (parts.length < 2) return null;
      const mimeMatch = parts[0].match(/data:([^;]+)/);
      const mime = mimeMatch ? mimeMatch[1] : "image/png";
      const bin = atob(parts[1]);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new File([bytes], fileName || "ref.png", { type: mime });
    } catch (_) {
      return null;
    }
  }

  async function uploadReferenceImagesInOrder(images, { imageLoader = null } = {}) {
    await clearReferencesAndPrompt();
    const list = Array.isArray(images) ? images.slice(0, 9) : [];
    if (!list.length) return { ok: true, count: 0 };

    const injectFileIntoInput = (targetInput, fileObj) => {
      try { targetInput.value = ""; } catch (_) {}
      const dt = new DataTransfer();
      dt.items.add(fileObj);
      targetInput.files = dt.files;
      targetInput.dispatchEvent?.(new Event("input", { bubbles: true }));
      targetInput.dispatchEvent?.(new Event("change", { bubbles: true }));
    };

    for (let i = 0; i < list.length; i++) {
      if (isStopRequested) return { ok: false, error: "用户已停止" };
      const spec = list[i];
      const localPath = typeof spec === "string" ? spec : (spec?.path || "");
      const fileName = (typeof spec === "object" && spec?.name) || localPath.split(/[\\/]/).pop() || `ref_${i + 1}.png`;
      const embeddedUrl = (typeof spec === "object" && (spec.data_url || spec.image_data_url || spec.src)) || "";

      const fileInput = findActiveUploadInput() || await waitUntil(() => findActiveUploadInput(), 4500, 100);
      if (!fileInput) {
        return { ok: false, error: `上传第 ${i + 1} 张参考图 (${fileName}) 时未找到可用文件控件` };
      }
      const beforeCount = getRefCount();
      let injected = false;
      let channelUsed = "";
      let errDetail = "";

      const runCdpNativeFallback = async () => {
        if (!localPath) return false;
        const targetInp = findActiveUploadInput() || fileInput;
        if (!targetInp) return false;
        try {
          targetInp.setAttribute("data-px-upload-target", "1");
          const dbgRes = await sendToExtension("nativeFileInputUpload", {
            paths: [localPath],
            selector: "input[data-px-upload-target='1']",
            force: true
          });
          if (dbgRes && dbgRes.ok) {
            channelUsed = "cdp_native_input";
            return true;
          }
          if (dbgRes?.error) errDetail = String(dbgRes.error);
        } catch (e) {
          errDetail = String(e?.message || e);
        } finally {
          try { targetInp.removeAttribute("data-px-upload-target"); } catch (_) {}
        }
        return false;
      };

      if (typeof imageLoader === "function") {
        const f = await imageLoader(spec, i);
        if (!f) return { ok: false, error: `无法读取第 ${i + 1} 张参考图: ${fileName}` };
        injectFileIntoInput(fileInput, f);
        injected = true;
        channelUsed = "custom_loader";
      } else {
        if (embeddedUrl && String(embeddedUrl).startsWith("data:image/")) {
          const f = dataUrlToFileObj(embeddedUrl, fileName);
          if (f) {
            injectFileIntoInput(fileInput, f);
            injected = true;
            channelUsed = "data_url";
          }
        }
        if (!injected && localPath && typeof desktopLocalImageReader === "function") {
          try {
            const wsRes = await desktopLocalImageReader(localPath);
            if (wsRes && wsRes.success && wsRes.data_url) {
              const f = dataUrlToFileObj(wsRes.data_url, wsRes.name || fileName);
              if (f) {
                injectFileIntoInput(fileInput, f);
                injected = true;
                channelUsed = "desktop_ws";
              }
            }
          } catch (_) {}
        }
        if (!injected && localPath) {
          injected = await runCdpNativeFallback();
        }
        if (!injected && localPath) {
          try {
            const bgRes = await sendToExtension("readLocalImage", { path: localPath });
            if (bgRes && bgRes.ok && bgRes.dataUrl) {
              const f = dataUrlToFileObj(bgRes.dataUrl, bgRes.name || fileName);
              if (f) {
                injectFileIntoInput(fileInput, f);
                injected = true;
                channelUsed = "bg_file_url";
              }
            } else if (bgRes?.error) {
              errDetail = errDetail || String(bgRes.error);
            }
          } catch (e) {
            errDetail = errDetail || String(e?.message || e);
          }
        }
      }

      if (!injected) {
        return { ok: false, error: `第 ${i + 1} 张参考图 (${fileName}) 读取/注入失败${errDetail ? `：${errDetail}` : ""}` };
      }

      // 若使用合成 DataTransfer 注入，先等 4.5s 看是否上墙；若未上墙且有本地路径则自动切 CDP 原生文件注入兜底！
      const syntheticWaitMs = (localPath && channelUsed !== "cdp_native_input" && channelUsed !== "custom_loader") ? 4500 : 15000;
      let mounted = await waitUntil(() => getRefCount() >= beforeCount + 1, syntheticWaitMs, 120);
      if (!mounted && localPath && channelUsed !== "cdp_native_input" && channelUsed !== "custom_loader") {
        pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⚠️ 第 ${i + 1} 张参考图 (${fileName}) [${channelUsed}] 4.5s 未上墙，自动切换 CDP 原生注入重试...`);
        const cdpOk = await runCdpNativeFallback();
        if (cdpOk) {
          mounted = await waitUntil(() => getRefCount() >= beforeCount + 1, 15000, 120);
        }
      }
      if (!mounted) {
        return { ok: false, error: `第 ${i + 1} 张参考图 (${fileName}) [${channelUsed}] 未上墙 (before=${beforeCount}, now=${getRefCount()})${errDetail ? ` · ${errDetail}` : ""}` };
      }
      pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 📸 已上传第 ${i + 1}/${list.length} 张参考图 (${fileName}) [${channelUsed}]`);
      if (i + 1 < list.length) {
        await waitUntil(() => !!findActiveUploadInput(), 8000, 120);
        await delay(650);
      } else {
        await delay(700);
      }
    }
    return { ok: true, count: list.length };
  }

  function findPixVersePromptEditor() {
    const visibleArea = findVisibleCreatorPromptArea();
    const inArea = visibleArea?.querySelector?.('.tiptap.ProseMirror[contenteditable="true"], [contenteditable="true"][role="textbox"]');
    if (inArea) return inArea;
    return pickVisibleById("fusion-video_maker_main")?.querySelector?.('.tiptap.ProseMirror[contenteditable="true"]') ||
      document.querySelector?.('#fusion-video_maker_main .tiptap.ProseMirror[contenteditable="true"]') ||
      document.querySelector?.('[data-reference-prompt-body] .tiptap.ProseMirror[contenteditable="true"]') ||
      document.querySelector?.('.tiptap.fusion-prompt-editor [contenteditable="true"]') ||
      document.querySelector?.('[data-video-maker-prompt-area] [contenteditable="true"][role="textbox"]') ||
      null;
  }

  function stripRedundantLeadingMentions(promptText, existingChipLabels) {
    let text = String(promptText || "");
    if (!existingChipLabels.length) return text;
    const chipSet = new Set(existingChipLabels.map((s) => s.toLowerCase()));
    const leadingRe = /^(?:\s*@(?:image|video|audio)\d+)+(?:\s+)/i;
    const m = text.match(leadingRe);
    if (!m) return text;
    const tokens = (m[0].match(/@(?:image|video|audio)\d+/gi) || []).map((x) => x.toLowerCase());
    if (tokens.length && tokens.every((tok) => chipSet.has(tok))) {
      return text.slice(m[0].length);
    }
    return text;
  }

  async function fillPixVersePrompt(promptText) {
    const editor = findPixVersePromptEditor();
    if (!editor) return { ok: false, error: "未找到 PixVerse 提示词输入框 (.tiptap.ProseMirror)" };

    const existingChips = Array.from(editor.querySelectorAll?.('[data-node-view-wrapper]') || []);
    const chipLabels = existingChips.map((c) => {
      const m = (c.textContent || "").match(/@(?:image|video|audio)\d+/i);
      return m ? m[0] : "";
    }).filter(Boolean);

    // 清除原有纯文本节点（保留 PixVerse 自动挂载的 @image1..@imageN 芯片节点）
    const paragraphs = Array.from(editor.querySelectorAll?.("p") || []);
    if (paragraphs.length > 1) {
      for (let i = paragraphs.length - 1; i >= 1; i--) {
        if (!paragraphs[i].querySelector?.('[data-node-view-wrapper]')) {
          paragraphs[i].remove?.();
        }
      }
    }
    const targetP = paragraphs[0] || editor;
    Array.from(targetP.childNodes || []).forEach((ch) => {
      if (ch.nodeType === 3) ch.remove?.();
      else if (ch.nodeType === 1 && !ch.querySelector?.('[data-node-view-wrapper]') && !ch.hasAttribute?.('data-node-view-wrapper')) {
        if (ch.tagName === "BR") ch.remove?.();
      }
    });

    let bodyToInsert = stripRedundantLeadingMentions(promptText, chipLabels).trim();
    if (bodyToInsert.length > 4950) {
      bodyToInsert = bodyToInsert.slice(0, 4950);
    }
    if (existingChips.length && bodyToInsert) {
      bodyToInsert = " " + bodyToInsert;
    }

    try { editor.focus?.(); } catch (_) {}
    try {
      if (typeof window.getSelection === "function" && typeof document.createRange === "function") {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(targetP);
        range.collapse(false);
        sel?.removeAllRanges?.();
        sel?.addRange?.(range);
      }
    } catch (_) {}

    let pasted = false;
    try {
      if (typeof ClipboardEvent === "function" && typeof DataTransfer === "function") {
        const dt = new DataTransfer();
        dt.setData("text/plain", bodyToInsert);
        const ev = new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt });
        editor.dispatchEvent?.(ev);
        if ((editor.textContent || "").includes(bodyToInsert.trim().slice(0, 12))) {
          pasted = true;
        }
      }
    } catch (_) {}

    if (!pasted && typeof document.execCommand === "function") {
      try {
        pasted = !!document.execCommand("insertText", false, bodyToInsert);
      } catch (_) {}
    }

    if (!pasted || !(editor.textContent || "").includes(bodyToInsert.trim().slice(0, 12))) {
      targetP.appendChild?.(document.createTextNode(bodyToInsert));
      try {
        if (typeof InputEvent === "function") {
          editor.dispatchEvent?.(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: bodyToInsert }));
        } else {
          editor.dispatchEvent?.(new Event("input", { bubbles: true }));
        }
      } catch (_) {
        editor.dispatchEvent?.(new Event("input", { bubbles: true }));
      }
    }
    editor.dispatchEvent?.(new Event("change", { bubbles: true }));
    await delay(150);
    return {
      ok: true,
      chipCount: editor.querySelectorAll?.('[data-node-view-wrapper]')?.length || 0,
      length: (editor.textContent || "").length
    };
  }

  // ----------------------------------------------------
  // 5. 模型与参数选择（PixVerse V6 · 540P · 9:16 · 4s · 1条 · 音频）
  // ----------------------------------------------------
  // 注意：真实 PixVerse DOM 中 <span>PixVerse V6</span> 与 <span>1080P</span> 中间无空格，
  // textContent 会直接拼成 "PixVerse V61080P"，因此绝不能用 \b（6 和 1 都是词字符导致永远失配）！
  const PIXVERSE_V6_RE = /PixVerse\s*V6(?:\b|(?=(?:360|480|540|720|1080)P|2K|4K|[^\d.]))/i;
  const PIXVERSE_V7_RE = /PixVerse\s*V7(?:\b|(?=(?:360|480|540|720|1080)P|2K|4K|[^\d.]))/i;

  function findVisibleCreatorPopovers() {
    return Array.from(document.querySelectorAll?.('.home-model-picker-popup, [data-home-creator-popover], [role="dialog"], [data-base-ui-focusable]') || []).filter((el) => {
      if (isOwnExtensionNode(el)) return false;
      if (el.hasAttribute?.("data-closed") || el.closest?.("[data-closed], [hidden], [inert]")) return false;
      return isReallyShown(el);
    });
  }

  function findOpenModelPickerDialog() {
    const pops = findVisibleCreatorPopovers();
    return pops.find((p) => {
      const txt = (p.textContent || "").replace(/\s+/g, " ").trim();
      const hasV6Span = Array.from(p.querySelectorAll?.("span, div") || []).some(
        (sp) => (sp.children?.length || 0) === 0 && /^PixVerse\s*V6$/i.test((sp.textContent || "").replace(/\s+/g, " ").trim())
      );
      if (!hasV6Span && !PIXVERSE_V6_RE.test(txt)) return false;
      // 避免把单行按钮或提示气泡误判为整个模型菜单
      return p.classList?.contains("home-model-picker-popup") ||
        /推荐|全部|PixVerse\s*V7|1080P|1-15/i.test(txt) ||
        (p.querySelectorAll?.('button, [role="button"], [role="option"], [role="menuitem"]')?.length || 0) >= 2;
    }) || null;
  }

  function findV6OptionInModelMenu(pop) {
    if (!pop) return null;
    const items = Array.from(pop.querySelectorAll?.('button, [role="button"], [role="option"], [role="menuitem"]') || []);
    // 1) 优先精确命中包含独立 "PixVerse V6" 标题 span 的推荐行（避免点到 "全部 -> PixVerse" 折叠组）
    const exactSpanMatch = items.find((b) => {
      const spans = Array.from(b.querySelectorAll?.("span, div") || []);
      return spans.some((sp) => (sp.children?.length || 0) === 0 && /^PixVerse\s*V6$/i.test((sp.textContent || "").replace(/\s+/g, " ").trim()));
    });
    if (exactSpanMatch) return exactSpanMatch;
    // 2) 兜底：匹配包含 PixVerse V6 且不包含 PixVerse V7 的按钮
    return items.find((b) => {
      const txt = (b.textContent || "").replace(/\s+/g, " ").trim();
      return PIXVERSE_V6_RE.test(txt) && !PIXVERSE_V7_RE.test(txt);
    }) || null;
  }

  async function openModelPickerMenu(trigger, clickVisual, curText) {
    // 若菜单本来就开着，直接返回
    let pop = findOpenModelPickerDialog();
    if (pop) return pop;

    // 方式 1：纯硬件级 CDP 鼠标点击内层可见目标（实测对 Base UI data-base-ui-click-trigger 最稳，绝不发合成事件防二次开关！）
    const visualTarget = getBestClickableTarget(clickVisual || trigger) || clickVisual || trigger;
    const visualRect = getClickableCenterRect(visualTarget);
    const hasRealRect = !!(visualRect && visualRect.width > 0 && visualRect.height > 0 && typeof window.getComputedStyle === "function");
    if (hasRealRect) {
      pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ [选模型 1/3] 原生点击「${curText}」按钮展开模型菜单 @(${Math.round(visualRect.left + visualRect.width / 2)},${Math.round(visualRect.top + visualRect.height / 2)})...`);
      const nr = await nativeClickOnly(visualTarget);
      if (nr.ok) {
        await delay(650);
        pop = await waitUntil(findOpenModelPickerDialog, 4500, 120);
        if (pop) return pop;
      }
    }

    // 方式 2：完整 Pointer+Mouse+Click 合成事件链（兼容 F12 打开占用 CDP 或单测环境）
    pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ [选模型 2/3] 指针事件点击「${curText}」按钮展开模型菜单...`);
    await cleanClick(visualTarget);
    await delay(550);
    pop = await waitUntil(findOpenModelPickerDialog, 4000, 120);
    if (pop) return pop;

    if (trigger && trigger !== visualTarget) {
      await cleanClick(trigger);
      await delay(550);
      pop = await waitUntil(findOpenModelPickerDialog, 3000, 120);
      if (pop) return pop;
    }

    // 方式 3：键盘焦点 + Enter / Space（Base UI role="button" tabindex="0" 标准无障碍触发）
    pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⌨️ [选模型 3/3] 聚焦模型按钮并按 Enter/Space 展开模型菜单...`);
    try { trigger.focus?.({ preventScroll: true }); } catch (_) { try { trigger.focus?.(); } catch (_) {} }
    await delay(250);
    await sendKeyOnElement(trigger, "Enter", { native: hasRealRect });
    await delay(650);
    pop = await waitUntil(findOpenModelPickerDialog, 3500, 120);
    if (pop) return pop;
    await sendKeyOnElement(trigger, " ", { native: false });
    await delay(500);
    pop = await waitUntil(findOpenModelPickerDialog, 2500, 120);
    return pop || null;
  }

  async function selectPixVerseModel(targetModel = "PixVerse V6", chipOverride = null) {
    // 1) 等待模型选择按钮挂载完成（最多等 8 秒，避免页面刚加载还没渲染好就跳过）
    const modelChip = chipOverride || findAnyModelChip() || await waitUntil(() => findAnyModelChip(), 8000, 150);
    if (!modelChip) return { ok: false, error: "等待 8s 仍未找到 PixVerse 模型选择按钮" };
    const chipId = modelChip.id || "";
    const readChipText = () => {
      const liveChip = (chipId ? pickVisibleById(chipId, { strictShown: true }) : null) || findAnyModelChip() || modelChip;
      return (liveChip?.textContent || "").replace(/\s+/g, " ").trim();
    };
    const curText = (modelChip.textContent || "").replace(/\s+/g, " ").trim();
    if (PIXVERSE_V6_RE.test(curText) && /V6/i.test(String(targetModel))) {
      pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 当前模型已是 ${curText}`);
      return { ok: true, model: curText, switched: false };
    }

    // 先确保没有其他残留弹窗（如奖励中心）遮挡
    await closePopoverOrDialog(findRewardCenterDialog, { label: "奖励中心" });
    await delay(300);

    const trigger = modelChip.closest?.('[data-base-ui-click-trigger], [aria-haspopup="dialog"], [role="button"], button') || modelChip;
    const clickVisual = modelChip.querySelector?.(".cursor-pointer") || modelChip;

    // 2) 展开模型菜单，并等待菜单动画渲染完毕
    let pop = await openModelPickerMenu(trigger, clickVisual, curText || "当前模型");
    if (!pop) {
      const expanded = trigger.getAttribute?.("aria-expanded") || "";
      const dlgs = findVisibleCreatorPopovers().map((d) => (d.textContent || "").replace(/\s+/g, " ").slice(0, 30)).join(" | ");
      pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ❌ 展开模型菜单失败: chip="${curText}" id=${chipId} expanded=${expanded} dialogs=[${dlgs}]`);
      return { ok: false, error: `未打开 PixVerse 模型选择弹窗（当前模型：${curText || "未知"}）` };
    }
    pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 📂 已展开 PixVerse 模型菜单，等待列表就绪后选择 PixVerse V6...`);
    await delay(550);

    // 3) 在展开后的模型菜单中等待并定位 PixVerse V6 行
    let v6Btn = findV6OptionInModelMenu(pop) || await waitUntil(() => findV6OptionInModelMenu(findOpenModelPickerDialog() || pop), 3500, 120);
    if (!v6Btn) {
      await closePopoverOrDialog(findOpenModelPickerDialog, { label: "模型菜单" });
      return { ok: false, error: "模型菜单已展开，但未在菜单中找到 PixVerse V6 选项" };
    }

    // 4) 点击 PixVerse V6 并等待底部按钮文字真正变为 PixVerse V6
    const hasRealRect = !!(getClickableCenterRect(v6Btn) && typeof window.getComputedStyle === "function");
    let switched = false;
    if (hasRealRect) {
      pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ 正在原生点击菜单中的 PixVerse V6 选项...`);
      await nativeClickOnly(v6Btn);
      await delay(650);
      switched = await waitUntil(() => PIXVERSE_V6_RE.test(readChipText()), 4500, 120);
    }
    if (!switched) {
      // 若菜单还开着则直接 DOM 点击；若菜单已关但没切过去则重新打开再点
      let curPop = findOpenModelPickerDialog();
      if (!curPop) {
        curPop = await openModelPickerMenu(trigger, clickVisual, readChipText() || curText);
        if (curPop) await delay(500);
      }
      const liveV6 = findV6OptionInModelMenu(curPop || pop) || v6Btn;
      if (liveV6) {
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ 正在 DOM 点击菜单中的 PixVerse V6 选项...`);
        await cleanClick(liveV6);
        await delay(600);
        switched = await waitUntil(() => PIXVERSE_V6_RE.test(readChipText()), 4500, 120);
      }
    }

    // 若模型菜单未自动收起，温和关闭它
    if (findOpenModelPickerDialog()) {
      await closePopoverOrDialog(findOpenModelPickerDialog, { label: "模型菜单" });
    }
    // 切换模型后留足 900ms 让页面从 V7 切换渲染为 V6 创作框与参数栏
    await delay(900);

    const finalText = readChipText();
    if (/V6/i.test(String(targetModel)) && !PIXVERSE_V6_RE.test(finalText)) {
      return { ok: false, error: `未能将模型切换为 PixVerse V6（当前仍为：${finalText || curText || "未知"}）` };
    }
    pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 已成功切换模型为 ${finalText}`);
    return { ok: true, model: finalText, switched: true };
  }

  function setNativeInputValue(inputEl, val) {
    try {
      const proto = typeof HTMLInputElement !== "undefined" ? HTMLInputElement.prototype : null;
      const desc = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
      if (desc && typeof desc.set === "function") {
        desc.set.call(inputEl, String(val));
      } else {
        inputEl.value = String(val);
      }
      inputEl.setAttribute?.("value", String(val));
      inputEl.dispatchEvent?.(new Event("input", { bubbles: true }));
      inputEl.dispatchEvent?.(new Event("change", { bubbles: true }));
    } catch (_) {
      inputEl.value = String(val);
    }
  }

  async function applyPixVerseParamsOnce({ resolution = "540P", aspect_ratio = "9:16", duration = 4, count = 1 } = {}) {
    const paramEl = findParamChip() || await waitUntil(() => findParamChip(), 6000, 150);
    if (!paramEl) return { ok: false, error: "未找到参数面板触发器 (分辨率/宽高比/时长)" };
    const trigger = paramEl.closest?.('[data-base-ui-click-trigger], [aria-haspopup="dialog"], [role="button"], button') || paramEl;
    const findParamPop = () => findVisibleCreatorPopovers().find((p) => /分辨率|宽高比|创建数量/.test(p.textContent || "")) || null;

    let pop = findParamPop();
    if (!pop) {
      const clickTarget = getBestClickableTarget(paramEl) || paramEl;
      const hasRealRect = !!(getClickableCenterRect(clickTarget) && typeof window.getComputedStyle === "function");
      if (hasRealRect) {
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🖱️ 正在展开 PixVerse 参数设置面板...`);
        const nr = await nativeClickOnly(clickTarget);
        if (nr.ok) {
          await delay(550);
          pop = await waitUntil(findParamPop, 4000, 120);
        }
      }
      if (!pop) {
        await cleanClick(clickTarget);
        await delay(550);
        pop = await waitUntil(findParamPop, 4000, 120);
      }
      if (!pop && trigger && trigger !== clickTarget) {
        await cleanClick(trigger);
        await delay(500);
        pop = await waitUntil(findParamPop, 3000, 120);
      }
    }
    if (!pop) return { ok: false, error: "打开 PixVerse 参数弹窗失败" };
    await delay(450);

    // 1) 分辨率 (严格 540P；兼容无 #fusion-unlock-quality ID 的新版 DOM)
    const targetRes = String(resolution || "540P").toUpperCase();
    const resScope = pop.querySelector?.("#fusion-unlock-quality") || pop;
    const resTarget = Array.from(resScope.querySelectorAll?.("span, div, button") || []).find((el) => {
      const t = (el.textContent || "").replace(/\s+/g, " ").trim().toUpperCase();
      return t === targetRes && (el.children?.length || 0) === 0;
    });
    if (resTarget) {
      const resClickEl = resTarget.closest?.('.cursor-pointer, [role="button"], button') || resTarget.parentElement || resTarget;
      const alreadyActive = /bg-white-120/.test(String(resClickEl.className || "")) || /font-semibold/.test(String(resTarget.parentElement?.className || ""));
      if (!alreadyActive) {
        const useReal = !!(getClickableCenterRect(resClickEl) && typeof window.getComputedStyle === "function");
        if (useReal) {
          const nr = await nativeClickOnly(resClickEl);
          if (!nr.ok) await cleanClick(resClickEl);
        } else {
          await cleanClick(resClickEl);
        }
        await delay(350);
      }
    }

    // 2) 宽高比 (9:16；点击包含 <div>9:16</div> 的整个可点击卡片)
    const targetRatio = String(aspect_ratio || "9:16").trim();
    const ratioTarget = Array.from(pop.querySelectorAll?.("div, span, button") || []).find((el) => {
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      return t === targetRatio && (el.children?.length || 0) === 0;
    });
    if (ratioTarget) {
      const clickable = ratioTarget.closest?.('.cursor-pointer, [role="button"], button') ||
        ((ratioTarget.parentElement && ratioTarget.parentElement !== pop && (ratioTarget.parentElement.textContent || "").trim() === targetRatio)
          ? ratioTarget.parentElement
          : ratioTarget);
      const alreadyActive = /bg-white-120/.test(String(clickable.className || ""));
      if (!alreadyActive) {
        const useReal = !!(getClickableCenterRect(clickable) && typeof window.getComputedStyle === "function");
        if (useReal) {
          const nr = await nativeClickOnly(clickable);
          if (!nr.ok) await cleanClick(clickable);
        } else {
          await cleanClick(clickable);
        }
        await delay(350);
      }
    }

    // 3) 时长 (4 秒；范围 1~15；实测 stepper 按钮默认 pointer-events-none，优先用数值输入框 + 滑块输入/键盘同步)
    const targetSec = Math.max(1, Math.min(15, parseInt(duration, 10) || 4));
    const numInput = pop.querySelector?.('input[aria-label="时长"][inputmode="numeric"], input[inputmode="numeric"]');
    const incBtn = pop.querySelector?.('button[aria-label="增加时长"]');
    const decBtn = pop.querySelector?.('button[aria-label="减少时长"]');
    const rangeInput = pop.querySelector?.('input[type="range"][aria-label="时长"]');

    if (numInput) {
      try { numInput.focus?.(); } catch (_) {}
      let cur = parseInt(numInput.value || numInput.getAttribute?.("value") || "", 10);
      if (Number.isFinite(cur) && cur !== targetSec && (incBtn || decBtn)) {
        for (let step = 0; step < 16 && cur !== targetSec; step++) {
          if (cur < targetSec && incBtn) await cleanClick(incBtn);
          else if (cur > targetSec && decBtn) await cleanClick(decBtn);
          else break;
          await delay(140);
          cur = parseInt(numInput.value || numInput.getAttribute?.("value") || "", 10);
        }
      }
      if (parseInt(numInput.value || numInput.getAttribute?.("value") || "", 10) !== targetSec) {
        setNativeInputValue(numInput, targetSec);
        await sendKeyOnElement(numInput, "Enter", { native: false });
        try { numInput.blur?.(); } catch (_) {}
        await delay(180);
      }
    }
    if (rangeInput) {
      const minIdx = parseInt(rangeInput.getAttribute?.("min") || "0", 10) || 0;
      const maxIdx = parseInt(rangeInput.getAttribute?.("max") || "14", 10) || 14;
      const targetIdx = Math.max(minIdx, Math.min(maxIdx, targetSec - 1));
      let curIdx = parseInt(rangeInput.value || rangeInput.getAttribute?.("aria-valuenow") || rangeInput.getAttribute?.("value") || "", 10);
      if (!Number.isFinite(curIdx) || curIdx !== targetIdx) {
        setNativeInputValue(rangeInput, targetIdx);
        await delay(120);
      }
      // 再次核对：若 React 受控滑块忽略直接赋值，则聚焦滑块按 ArrowLeft/ArrowRight 逐格微调
      curIdx = parseInt(rangeInput.value || rangeInput.getAttribute?.("aria-valuenow") || "", 10);
      if (Number.isFinite(curIdx) && curIdx !== targetIdx) {
        try { rangeInput.focus?.(); } catch (_) {}
        const stepKey = curIdx > targetIdx ? "ArrowLeft" : "ArrowRight";
        for (let s = 0; s < Math.abs(curIdx - targetIdx) && s < 15; s++) {
          await sendKeyOnElement(rangeInput, stepKey, { native: false });
          await delay(100);
        }
      }
    }
    await delay(300);

    // 4) 创建数量 (1 条)
    const targetCount = String(Math.max(1, Math.min(4, parseInt(count, 10) || 1)));
    const countGrp = pop.querySelector?.('[role="group"][aria-label="创建数量"]');
    if (countGrp) {
      const cntBtn = Array.from(countGrp.querySelectorAll?.("button") || []).find(
        (b) => (b.textContent || "").trim() === targetCount
      );
      if (cntBtn && cntBtn.getAttribute?.("aria-pressed") !== "true") {
        const useReal = !!(getClickableCenterRect(cntBtn) && typeof window.getComputedStyle === "function");
        if (useReal) {
          const nr = await nativeClickOnly(cntBtn);
          if (!nr.ok) await cleanClick(cntBtn);
        } else {
          await cleanClick(cntBtn);
        }
        await delay(250);
      }
    }

    await closePopoverOrDialog(findParamPop, { label: "参数设置面板" });
    await delay(500);
    return { ok: true, resolution: targetRes, aspect_ratio: targetRatio, duration: targetSec, count: Number(targetCount) };
  }

  async function selectPixVerseParams({ resolution = "540P", aspect_ratio = "9:16", duration = 4, count = 1, audio = true } = {}) {
    const targetRes = String(resolution || "540P").toUpperCase();
    const targetRatio = String(aspect_ratio || "9:16").trim();
    const targetSec = Math.max(1, Math.min(15, parseInt(duration, 10) || 4));
    const targetCount = Math.max(1, Math.min(4, parseInt(count, 10) || 1));

    let res = await applyPixVerseParamsOnce({ resolution: targetRes, aspect_ratio: targetRatio, duration: targetSec, count: targetCount });
    if (!res.ok) return res;

    // 读取底部参数胶囊核实设置是否真正生效（例如 540P · 9:16 · 4s · 1 条）；若未生效则温和重试 1 次
    const liveSummary = (findParamChip()?.textContent || "").replace(/\s+/g, " ").trim();
    const hasRes = !liveSummary || new RegExp(targetRes, "i").test(liveSummary);
    const hasRatio = !liveSummary || liveSummary.includes(targetRatio);
    const hasSec = !liveSummary || new RegExp(`(?:^|\\D)${targetSec}\\s*s\\b`, "i").test(liveSummary) || liveSummary.includes(`${targetSec}s`);
    if (liveSummary && (!hasRes || !hasRatio || !hasSec)) {
      pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⚠️ 参数复检尚未完全同步（当前显示：${liveSummary}），重新打开参数面板补设 1 次...`);
      await delay(500);
      res = await applyPixVerseParamsOnce({ resolution: targetRes, aspect_ratio: targetRatio, duration: targetSec, count: targetCount });
      if (!res.ok) return res;
    }

    // 5) 音频开关 (默认开启；兼容无 #fusion-video_maker_secondary ID 的新版 DOM)
    const secBar =
      pickVisibleById("fusion-video_maker_secondary", { strictShown: true }) ||
      document.querySelector?.("[data-creator-secondary-controls]") ||
      document.querySelector?.("[data-creator-toolbar]") ||
      document.querySelector?.("form") ||
      document;
    const audioTrigger = Array.from(secBar.querySelectorAll?.('[data-base-ui-click-trigger], [role="button"], button') || []).find((el) => {
      if (isOwnExtensionNode(el) || !isReallyShown(el)) return false;
      if (el.id === "fusion-model" || el.id === "fusion-key_parameters" || el.querySelector?.("#fusion-model, #fusion-key_parameters")) return false;
      const t = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!t || t.length > 32 || /PixVerse\s*V\d|\d+:\d+|(?:360|480|540|720|1080)P/i.test(t)) return false;
      return /(?:音频|\baudio\b)/i.test(t);
    });
    if (audioTrigger) {
      const findAudPop = () => findVisibleCreatorPopovers().find((p) => p.querySelector?.('button[role="switch"][aria-label="音频"]')) || null;
      const useRealAud = !!(getClickableCenterRect(audioTrigger) && typeof window.getComputedStyle === "function");
      if (useRealAud) {
        const nr = await nativeClickOnly(audioTrigger);
        if (!nr.ok) await cleanClick(audioTrigger);
      } else {
        await cleanClick(audioTrigger);
      }
      await delay(400);
      let audPop = await waitUntil(findAudPop, 2400, 100);
      if (!audPop && useRealAud) {
        await cleanClick(audioTrigger);
        await delay(400);
        audPop = await waitUntil(findAudPop, 2200, 100);
      }
      if (audPop) {
        const sw = audPop.querySelector('button[role="switch"][aria-label="音频"]');
        const want = audio !== false;
        const isChecked = sw.getAttribute?.("aria-checked") === "true";
        if (sw && isChecked !== want) {
          await cleanClick(sw);
          await delay(250);
        }
        await closePopoverOrDialog(findAudPop, { label: "音频面板" });
        await delay(350);
      }
    }

    const finalSummary = (findParamChip()?.textContent || "").replace(/\s+/g, " ").trim();
    pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 参数已设置完成：${targetRes} · ${targetRatio} · ${targetSec}s · ${targetCount}条${finalSummary ? `（页面显示：${finalSummary}）` : ""}`);
    return { ok: true, resolution: targetRes, aspect_ratio: targetRatio, duration: targetSec, count: targetCount, summary: finalSummary };
  }

  // ----------------------------------------------------
  // 6. 提交、资产卡片监控与预览弹窗 MP4 提取
  // ----------------------------------------------------
  function listAssetCards() {
    return Array.from(document.querySelectorAll?.('[data-library-key]') || []);
  }

  function getCardKeyAndId(card) {
    if (!card) return { key: "", id: "" };
    const key = String(card.getAttribute?.("data-library-key") || "");
    const idNode = card.querySelector?.('[data-id]');
    const id = String(idNode?.getAttribute?.("data-id") || (key.split(":").pop() || ""));
    return { key, id };
  }

  function detectPixVerseSubmitOrPageError() {
    const netErrs = window.__pxNetState?.lastErrors || [];
    const recentNet = netErrs.filter((e) => Date.now() - (e.ts || 0) < 12000).pop();
    if (recentNet) {
      const m = recentNet.message;
      if (/(?:credit|积分|insufficient|余额不足)/i.test(m)) return { code: "QUOTA_EXHAUSTED", message: m };
      if (/(?:moderation|policy|violat|违规|审核|安全)/i.test(m)) return { code: "MODERATION_BLOCKED", message: m };
    }
    const dialogs = Array.from(document.querySelectorAll?.('[role="dialog"], [role="alert"], [aria-live="assertive"]') || []);
    for (const el of dialogs) {
      if (isOwnExtensionNode(el) || !isElementVisible(el)) continue;
      const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 400) continue;
      if (/(?:积分不足|余额不足|insufficient\s*credit|not\s*enough\s*credit|请充值|升级会员)/i.test(txt)) {
        return { code: "QUOTA_EXHAUSTED", message: txt };
      }
      if (/(?:内容安全|审核未通过|违反.*政策|敏感内容|content\s*policy|moderation|violat)/i.test(txt)) {
        return { code: "MODERATION_BLOCKED", message: txt };
      }
    }
    return null;
  }

  function isAssetCardGenerating(card) {
    if (!card) return false;
    if (card.querySelector?.('[role="progressbar"]')) return true;
    const txt = (card.textContent || "").replace(/\s+/g, " ").trim();
    return /(?:正在生成|队列中|排队中|生成中|creating|generating|queued|processing|\b\d{1,2}%\b)/i.test(txt);
  }

  function extractRealVideoUrlInside(rootEl) {
    if (!rootEl) return "";
    const vids = Array.from(rootEl.querySelectorAll?.("video[src], video source[src]") || []);
    for (const v of vids) {
      if (v.getAttribute?.("aria-hidden") === "true") continue;
      if (v.closest?.('[aria-hidden="true"], [data-closed], [hidden]')) continue;
      const s = String(v.getAttribute?.("src") || v.src || "").trim();
      if (/^https:\/\/[^\s"'<>]+\.mp4/i.test(s)) return s;
    }
    return "";
  }

  async function extractVideoUrlFromPreviewDialog(card, expectedId = "") {
    if (!card) return "";
    const targetId = String(expectedId || getCardKeyAndId(card).id || "").trim();
    if (targetId && window.__pxNetState?.videoById?.[targetId]) {
      return window.__pxNetState.videoById[targetId];
    }

    const readFromOpenPreview = () => {
      // 若此时网络回调已精准返回该 targetId 的直链，直接返回
      if (targetId && window.__pxNetState?.videoById?.[targetId]) {
        return window.__pxNetState.videoById[targetId];
      }
      const dlgs = findVisibleCreatorPopovers();
      for (const d of dlgs) {
        // 如果弹窗内部声明了 data-id 且与当前任务 targetId 不一致，严禁误抓！
        if (targetId) {
          const idEl = d.querySelector?.("[data-id]");
          const dlgId = String(idEl?.getAttribute?.("data-id") || "").trim();
          if (dlgId && dlgId !== targetId) continue;
        }
        const s = extractRealVideoUrlInside(d);
        if (s) return s;
      }
      return "";
    };

    await cleanClick(card);
    let vidUrl = await waitUntil(readFromOpenPreview, 4500, 150);
    if (!vidUrl) {
      // 若合成点击未点开预览抽屉，再补一次硬件原生点击
      const hasRealRect = !!(getClickableCenterRect(card) && typeof window.getComputedStyle === "function");
      if (hasRealRect) {
        await nativeClickOnly(card);
        vidUrl = await waitUntil(readFromOpenPreview, 7500, 150);
      }
    }
    await sendEscapeKey();
    await delay(150);
    return vidUrl || "";
  }

  async function executeSinglePixVerseTask(task, onProgress, onSubmitted) {
    const login = detectPixVerseLoginState();
    if (login.loggedIn === false) {
      const err = new Error(`PixVerse 页面未登录（${login.reason || "请先登录"}）`);
      err.errorCode = "NOT_LOGGED_IN";
      err.loginReason = login.reason || "PixVerse 页面未登录";
      throw err;
    }

    // 0) 等待 PixVerse 创作台 React SPA 完整渲染就绪（绝不在页面还没水合完就急着点按钮）
    setLiveStepHint("等待页面就绪...");
    onProgress?.("正在等待 PixVerse 创作台加载就绪...");
    const uiReady = await waitUntil(
      () => !!(findAnyModelChip() || findReferenceModeTab() || findVisibleCreatorPromptArea()),
      15000,
      200
    );
    if (!uiReady) {
      throw new Error("等待 15s 仍未检测到 PixVerse 主页创作区，请确认页面已加载完成且窗口宽度足够");
    }
    await delay(800);

    // 1) 检查并领取每日 30 积分（若账号余额已 ≥ 30 或今日已领则直接跳过，不乱弹奖励中心）
    setLiveStepHint("检查每日积分...");
    onProgress?.("正在检查每日 30 积分奖励...");
    const claimRes = await claimDailyCreditsIfAvailable();
    if (claimRes?.notLoggedIn) {
      const err = new Error(`PixVerse 页面未登录（${claimRes.reason || ""}）`);
      err.errorCode = "NOT_LOGGED_IN";
      err.loginReason = claimRes.reason || "PixVerse 页面未登录";
      throw err;
    }
    await delay(500);

    // 2) 先切换至「视频 -> 参考」模式（实测官网切换「参考」标签会重置模型回 V7，必须先切参考再切 V6！）
    setLiveStepHint("切换参考模式...");
    onProgress?.("正在切换至参考模式...");
    const modeRes = await ensureVideoCategoryAndReferenceMode();
    if (!modeRes.ok) throw new Error(modeRes.error);
    await delay(750);

    // 3) 再将模型从 PixVerse V7 切换为 PixVerse V6，切完等待页面刷新为 V6 控件（540P / 0/5000）
    setLiveStepHint("切换 PixVerse V6...");
    onProgress?.("正在将模型切换为 PixVerse V6（展开菜单并选择 V6）...");
    const mPreUpload = await selectPixVerseModel("PixVerse V6");
    if (!mPreUpload.ok) throw new Error(mPreUpload.error);
    await delay(700);

    // 4) 按序上传参考图（每张确认上墙并留足稳定时间）
    const imgs = Array.isArray(task.images) && task.images.length
      ? task.images
      : (Array.isArray(task.reference_images) ? task.reference_images : []);
    if (imgs.length > 9) {
      throw new Error(`PixVerse 参考模式最多支持 9 张图片，当前有 ${imgs.length} 张`);
    }
    if (imgs.length) {
      setLiveStepHint(`上传${imgs.length}张参考图...`);
      onProgress?.(`正在按序上传 ${imgs.length} 张参考图...`);
      const upRes = await uploadReferenceImagesInOrder(imgs);
      if (!upRes.ok) throw new Error(upRes.error);
    }

    // 5) 填入提示词，留足间隔后再核对模型并设置 540P / 9:16 / 4s / 1条
    setLiveStepHint("填入提示词...");
    onProgress?.("正在填入提示词...");
    const pRes = await fillPixVersePrompt(task.prompt || "");
    if (!pRes.ok) throw new Error(pRes.error);
    await delay(500);

    setLiveStepHint("设V6·540P·9:16·4s...");
    onProgress?.("正在核对模型并设置参数（PixVerse V6 / 540P / 9:16 / 4s / 1条）...");
    const mRes = await selectPixVerseModel("PixVerse V6");
    if (!mRes.ok) throw new Error(mRes.error);

    const paramRes = await selectPixVerseParams({
      resolution: "540P",
      aspect_ratio: task.aspect_ratio || "9:16",
      duration: 4,
      count: 1,
      audio: task.audio !== false
    });
    if (!paramRes.ok) throw new Error(paramRes.error);
    await delay(600);

    setLiveStepHint("提交生成...");

    const submitBtn = await waitUntil(() => {
      const subs = Array.from(document.querySelectorAll?.('button[data-video-maker-submit="true"], button[aria-label="创作"]') || []);
      const b = subs.find(isReallyShown) || subs[0] || null;
      if (b && !b.disabled && !b.hasAttribute?.("disabled")) return b;
      return null;
    }, 8000, 150);
    if (!submitBtn) {
      const errInfo = detectPixVerseSubmitOrPageError();
      if (errInfo) {
        const err = new Error(errInfo.message);
        err.errorCode = errInfo.code;
        throw err;
      }
      throw new Error("PixVerse 创作提交按钮不可用或超时（请检查提示词/参考图/积分）");
    }

    const startedOnAssetsPage = /\/creation\/assets/i.test(String(location.pathname || ""));
    const baseCardKeys = new Set(listAssetCards().map((c) => getCardKeyAndId(c).key).filter(Boolean));
    const baseCardIds = new Set(listAssetCards().map((c) => getCardKeyAndId(c).id).filter(Boolean));
    const baseCreatedCount = (window.__pxNetState?.createdIds || []).length;
    const baseByIdSnapshot = { ...(window.__pxNetState?.videoById || {}) };
    const startTs = Date.now();

    onProgress?.("正在点击「创作」提交视频生成任务...");
    await cleanClick(submitBtn);
    await delay(900);
    const hasPostCreatedAfterClick = () => {
      const arr = (window.__pxNetState?.createdIds || []).slice(baseCreatedCount);
      return arr.some((it) => it && it.id && (it.ts || 0) >= startTs - 500);
    };
    if (
      submitBtn &&
      !submitBtn.disabled &&
      !hasPostCreatedAfterClick() &&
      !listAssetCards().some((c) => !baseCardKeys.has(getCardKeyAndId(c).key))
    ) {
      const immediateErr = detectPixVerseSubmitOrPageError();
      if (immediateErr) {
        const err = new Error(immediateErr.message);
        err.errorCode = immediateErr.code;
        throw err;
      }
      await nativeClickOnly(submitBtn);
      await delay(500);
    }

    let submittedFired = false;
    let trackedKey = "";
    let trackedId = "";
    let sawGeneratingState = false;
    let sawCreatedApiId = false;
    let jumpedToAssetsFallback = false;
    const waitTimeoutMs = Math.max(60000, Number(task.timeout_ms) || DEFAULT_VIDEO_WAIT_MS);

    let canceled = false;
    activeVideoWaitCancel = () => { canceled = true; };

    try {
      while (!canceled && !isStopRequested && Date.now() - startTs <= waitTimeoutMs) {
        const pageErr = detectPixVerseSubmitOrPageError();
        if (pageErr) {
          const err = new Error(pageErr.message);
          err.errorCode = pageErr.code;
          throw err;
        }

        // 1) 优先锁定本次提交 POST 接口返回的精确新视频 ID（最高精度，绝不串号！）
        if (!trackedId) {
          const freshCreated = (window.__pxNetState?.createdIds || [])
            .slice(baseCreatedCount)
            .find((it) => it && it.id && !baseCardIds.has(it.id) && (it.ts || 0) >= startTs - 1000);
          if (freshCreated) {
            trackedId = String(freshCreated.id);
            sawCreatedApiId = true;
            pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🆔 已锁定本次提交创建的新视频 ID: ${trackedId}`);
          }
        }

        // 2) 仅从个人资产网格 ([data-library-key]) 追踪本次新卡片，绝不碰首页「V7 创作精选」社区视频！
        const cards = listAssetCards();
        let targetCard = null;
        if (trackedKey || trackedId) {
          targetCard = cards.find((c) => {
            const info = getCardKeyAndId(c);
            return (trackedKey && info.key === trackedKey) || (trackedId && info.id === trackedId);
          }) || null;
          if (targetCard) {
            const info = getCardKeyAndId(targetCard);
            if (!trackedKey && info.key) trackedKey = info.key;
            if (!trackedId && info.id) trackedId = info.id;
          }
        } else if (cards.length > 0) {
          const freshCards = cards.filter((c) => {
            const info = getCardKeyAndId(c);
            return info.key && !baseCardKeys.has(info.key) && (!info.id || !baseCardIds.has(info.id));
          });
          // 优先锁定带有进度条或「正在生成」状态的卡片（防止从首页跳转到 /creation/assets 时误锁昨天的旧成品！）
          const activeGenCard = freshCards.find((c) => isAssetCardGenerating(c)) || null;
          if (activeGenCard) {
            targetCard = activeGenCard;
            sawGeneratingState = true;
          } else if (startedOnAssetsPage && freshCards.length > 0) {
            // 本就在 /creation/assets 发起提交，baseCardKeys 已覆盖所有旧卡，新出现卡片即为本次任务
            targetCard = freshCards[0];
          } else if (!startedOnAssetsPage && Date.now() - startTs >= 20000 && freshCards.length > 0) {
            // 从首页跳转过来且 20s 后仍未见到进度条（极少见：极快生成或页面结构变更），仅取资产列表最顶端的最新 1 张卡片
            const newest = freshCards[0];
            const nInfo = getCardKeyAndId(newest);
            if (!nInfo.id || !baseByIdSnapshot[nInfo.id]) {
              targetCard = newest;
              pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⚠️ 等待 20s 未观测到生成进度条，兜底锁定个人资产首卡 ID=${nInfo.id || nInfo.key}`);
            }
          }
          if (targetCard) {
            const info = getCardKeyAndId(targetCard);
            trackedKey = info.key;
            trackedId = info.id;
            pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 🎯 已锁定个人资产任务卡片 key=${trackedKey} id=${trackedId} (生成中=${sawGeneratingState})`);
          }
        }

        // 若 POST 已确认提交成功但 12s 仍停在首页未自动跳转资产页，主动点侧栏「资产」进入个人资产网格
        if (sawCreatedApiId && !targetCard && !jumpedToAssetsFallback && Date.now() - startTs > 12000 && !/\/creation\/assets/i.test(String(location.pathname || ""))) {
          const assetsLink = document.querySelector?.('aside a[href="/creation/assets"]');
          if (assetsLink) {
            jumpedToAssetsFallback = true;
            pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 📂 提交已成功但仍停在首页，自动点击侧栏「资产」追踪视频 ID=${trackedId}...`);
            await cleanClick(assetsLink);
          }
        }

        if ((targetCard || sawCreatedApiId) && !submittedFired) {
          submittedFired = true;
          onSubmitted?.({ waitedMs: Date.now() - startTs, cardId: trackedId });
        } else if (!submittedFired && /\/creation\/assets/i.test(String(location.pathname || "")) && Date.now() - startTs > 3500) {
          submittedFired = true;
          onSubmitted?.({ waitedMs: Date.now() - startTs, cardId: trackedId });
        }

        const stillGenerating = targetCard ? isAssetCardGenerating(targetCard) : false;
        if (stillGenerating) {
          sawGeneratingState = true;
          const prog = targetCard.querySelector?.('[role="progressbar"]');
          const pct = prog?.getAttribute?.("aria-valuenow") || prog?.getAttribute?.("aria-valuetext") || "";
          setLiveStepHint(pct ? `生成中 ${pct}%...` : "云端生成中...");
          onProgress?.(pct ? `PixVerse 云端生成中 (${pct}%)...` : "PixVerse 云端生成中...");
        } else {
          // 3) 仅允许返回与当前 trackedId / targetCard 严格一一对应的视频直链（彻底杜绝首页推荐/他人作品/旧视频串号！）
          if (trackedId) {
            const mappedUrl = window.__pxNetState?.videoById?.[trackedId] || "";
            if (mappedUrl && mappedUrl !== baseByIdSnapshot[trackedId]) {
              pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 精准匹配本次视频直链 (network ID=${trackedId}, 耗时 ${Math.round((Date.now() - startTs) / 1000)}s)`);
              return { video_url: mappedUrl, cardId: trackedId };
            }
          }

          if (targetCard) {
            const inlineSrc = extractRealVideoUrlInside(targetCard);
            if (inlineSrc) {
              pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 精准提取任务卡片内嵌视频 (ID=${trackedId}, 耗时 ${Math.round((Date.now() - startTs) / 1000)}s)`);
              return { video_url: inlineSrc, cardId: trackedId };
            }
            const extracted = await extractVideoUrlFromPreviewDialog(targetCard, trackedId);
            if (extracted) {
              pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 精准从任务预览弹窗提取视频 (ID=${trackedId}, 耗时 ${Math.round((Date.now() - startTs) / 1000)}s)`);
              return { video_url: extracted, cardId: trackedId };
            }
          }
        }
        await delay(500);
      }
    } finally {
      activeVideoWaitCancel = null;
    }

    if (canceled || isStopRequested) throw new Error("已停止生成");
    throw new Error(`PixVerse 等待视频生成超时 (${Math.round(waitTimeoutMs / 1000)}s)`);
  }

  async function runQueue(tasks, { batchId = "", statusHook = null, allowDisconnectFallback = true } = {}) {
    if (runningPromise) return runningPromise;
    isStopRequested = false;
    state.isRunning = true;
    const list = Array.isArray(tasks) ? tasks : state.tasks;

    runningPromise = (async () => {
      try { window.__flowSetKeepAwake?.("active"); } catch (_) {}
      const results = [];
      for (let i = 0; i < list.length; i++) {
        if (isStopRequested) break;
        const t = list[i];
        state.currentIndex = i;
        t.status = "running";
        t.message = "正在初始化 PixVerse V6 参考模式...";
        saveLocalState();
        renderQueueTable();

        let lastProgressMsg = "";
        let submittedEmitted = false;
        try {
          const res = await executeSinglePixVerseTask(
            t,
            (msg) => {
              t.message = msg;
              renderQueueTable();
              if (msg && msg !== lastProgressMsg) {
                pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⏳ ${t.segment_name || t.task_id || ""}：${msg}`);
              }
              if (msg && msg !== lastProgressMsg && !submittedEmitted) {
                lastProgressMsg = msg;
                statusHook?.({
                  task_id: t.task_id || "",
                  segment_name: t.segment_name || "",
                  status: "generating",
                  message: msg
                });
              }
            },
            (info) => {
              submittedEmitted = true;
              t.status = "submitted";
              t.message = "已提交至 PixVerse 云端，生成 540P·4s 视频中...";
              saveLocalState();
              renderQueueTable();
              statusHook?.({
                task_id: t.task_id || "",
                segment_name: t.segment_name || "",
                status: "submitted",
                message: `已提交 PixVerse 云端（消耗 30 积分，card=${info?.cardId || ""}），生成中...`
              });
            }
          );

          t.status = "success";
          t.video_url = res.video_url;
          t.video_filename = getTaskDisplayFilename(t);
          t.download_path = getTaskDownloadPath(t);
          t.batch_id = batchId || t.batch_id || "";
          if (t.download_status !== "downloaded") t.download_status = "none";
          t.message = "已捕获 PixVerse 540P·4s 视频直链";
          t._awaitingDesktopDl = !!(statusHook && isDesktopConnected());
          upsertHistoryTask(t);
          saveLocalState();
          renderQueueTable();
          updatePanelToggleBadge();

          results.push({
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            video_filename: t.video_filename,
            download_path: t.download_path,
            target_video_path: t.target_video_path || "",
            status: "success",
            video_url: res.video_url
          });
          statusHook?.({
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            video_filename: t.video_filename,
            download_path: t.download_path,
            status: "success",
            video_url: res.video_url
          });
          if ((!statusHook || (allowDisconnectFallback && !isDesktopConnected())) && t.download_path) {
            await triggerBrowserTaskDownload(t, { manual: false });
          }
        } catch (err) {
          const isNotLogged = err?.errorCode === "NOT_LOGGED_IN" || /未登录/.test(String(err?.message || ""));
          const errCode = isNotLogged ? "NOT_LOGGED_IN" : (err?.errorCode || "");
          t.status = "failed";
          t.message = String(err?.message || err);
          pxError(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ❌ 任务失败:`, err);
          const failPayload = {
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            status: "failed",
            message: t.message,
            ...(errCode ? { error_code: errCode } : {}),
            ...(isNotLogged ? { logged_in: false, login_reason: err?.loginReason || t.message } : {})
          };
          results.push(failPayload);
          statusHook?.(failPayload);
          if (isNotLogged || errCode === "QUOTA_EXHAUSTED") break;
        }
        saveLocalState();
        renderQueueTable();
        if (!isStopRequested && i + 1 < list.length) await delay(1500);
      }
      state.isRunning = false;
      runningPromise = null;
      setLiveStepHint("");
      try { window.__flowSetKeepAwake?.(false); } catch (_) {}
      return { results, stopped: isStopRequested, batch_id: batchId };
    })();

    return runningPromise;
  }

  // ----------------------------------------------------
  // 7. 轻量控制台 UI
  // ----------------------------------------------------
  let toastHideTimer = null;
  function showPxToast(msg, isError = false, durationMs = 4500) {
    if (typeof document === "undefined" || !document.body) return;
    let toast = document.getElementById("px-floating-toast");
    if (!toast) {
      toast = document.createElement("div");
      toast.id = "px-floating-toast";
      document.body.appendChild(toast);
    }
    const bg = isError ? "rgba(185,28,28,.95)" : "rgba(17,24,39,.94)";
    const border = isError ? "1px solid rgba(252,165,165,.6)" : "1px solid rgba(244,114,182,.55)";
    toast.style.cssText = `position:fixed;bottom:74px;right:24px;max-width:420px;padding:10px 14px;border-radius:10px;background:${bg};color:#fff;border:${border};box-shadow:0 8px 24px rgba(0,0,0,.35);font-size:13px;z-index:2147483645;font-family:Inter,system-ui,sans-serif;word-break:break-word;display:block;`;
    toast.textContent = String(msg || "");
    if (toastHideTimer) clearTimeout(toastHideTimer);
    toastHideTimer = setTimeout(() => { try { toast.style.display = "none"; } catch (_) {} }, durationMs);
    if (typeof toastHideTimer?.unref === "function") toastHideTimer.unref();
  }

  function renderQueueTable() {
    if (typeof document === "undefined") return;
    const container = document.getElementById("px-queue-list");
    if (!container) return;
    container.textContent = "";
    const items = state.tasks.length ? state.tasks : state.history;
    if (!items.length) {
      const empty = document.createElement("div");
      empty.style.cssText = "color:#9ca3af;padding:12px;";
      empty.textContent = "暂无 PixVerse 队列任务（等待桌面端派发）";
      container.appendChild(empty);
      return;
    }
    items.forEach((t, idx) => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px;border-bottom:1px solid rgba(255,255,255,.08);";
      const left = document.createElement("div");
      left.style.cssText = "flex:1;min-width:0;";
      const name = document.createElement("div");
      name.style.cssText = "font-weight:600;color:#f3f4f6;";
      name.textContent = `#${idx + 1} ${getTaskDisplayFilename(t)} [${t.status || "pending"}]`;
      const meta = document.createElement("div");
      meta.style.cssText = "font-size:12px;color:#9ca3af;margin-top:2px;word-break:break-word;";
      meta.textContent = t.message || getTaskDownloadPath(t);
      left.appendChild(name);
      left.appendChild(meta);
      row.appendChild(left);
      if (t.video_url || t.status === "success") {
        const dlBtn = document.createElement("button");
        dlBtn.textContent = "⬇️ 手动下载并命名";
        dlBtn.style.cssText = "background:#0284c7;color:#fff;border:none;border-radius:6px;padding:4px 10px;font-size:12px;cursor:pointer;";
        dlBtn.onclick = () => { triggerBrowserTaskDownload(t, { manual: true }); };
        row.appendChild(dlBtn);
      }
      container.appendChild(row);
    });
  }

  function renderPageScanResults() {
    const box = document.getElementById("px-scan-results");
    if (!box) return;
    const found = scanPageVideosForFallback();
    box.style.display = "block";
    box.textContent = "";
    const hdr = document.createElement("div");
    hdr.style.cssText = "font-weight:600;color:#f472b6;margin-bottom:6px;";
    hdr.textContent = `🔍 页面已扫描到 ${found.length} 条 PixVerse 视频链接`;
    box.appendChild(hdr);
    found.forEach((it, idx) => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-top:1px solid rgba(255,255,255,.06);";
      const lbl = document.createElement("span");
      lbl.style.cssText = "flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#e5e7eb;";
      lbl.textContent = `${idx + 1}. [${it.source}] ${it.url}`;
      row.appendChild(lbl);
      box.appendChild(row);
    });
  }

  function mountUi() {
    if (typeof document === "undefined") return;
    const mountRoot = document.documentElement || document.body;
    if (!mountRoot) return;
    let overlay = document.getElementById("flow-batch-overlay");
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.id = "flow-batch-overlay";
      overlay.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.68);backdrop-filter:blur(8px);z-index:2147483640;display:none;align-items:center;justify-content:center;";
      const panel = document.createElement("div");
      panel.id = "flow-batch-panel";
      panel.style.cssText = "width:84vw;max-width:980px;height:76vh;background:#121216;color:#f3f4f6;border:1px solid rgba(255,255,255,.15);border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:12px;box-sizing:border-box;font-family:Inter,system-ui,sans-serif;";
      const hdr = document.createElement("div");
      hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;";
      const title = document.createElement("div");
      title.style.cssText = "font-size:17px;font-weight:700;";
      title.textContent = `🎞️ FlowCue v${PX_SCRIPT_VERSION} · PixVerse V6 (540P · 4s) 自动化控制台`;
      const closeBtn = document.createElement("button");
      closeBtn.textContent = "✕ 关闭";
      closeBtn.style.cssText = "background:#374151;color:#fff;border:none;border-radius:6px;padding:6px 12px;cursor:pointer;";
      closeBtn.onclick = () => { overlay.style.display = "none"; };
      hdr.appendChild(title);
      hdr.appendChild(closeBtn);

      const actions = document.createElement("div");
      actions.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;";
      const mkBtn = (txt, bg, fn) => {
        const b = document.createElement("button");
        b.textContent = txt;
        b.style.cssText = `background:${bg};color:#fff;border:none;border-radius:6px;padding:7px 12px;font-weight:600;cursor:pointer;`;
        b.onclick = fn;
        return b;
      };
      actions.appendChild(mkBtn("🎁 领取每日 30 积分", "#db2777", async () => {
        const r = await claimDailyCreditsIfAvailable({ force: true });
        showPxToast(r.claimed ? "🎁 成功领取今日 30 积分！" : (r.alreadyClaimed ? "✅ 今日 30 积分已领取" : `⚠️ ${r.reason || "领取失败"}`), !r.ok);
      }));
      actions.appendChild(mkBtn("🧪 自测切V6与参数", "#7c3aed", async () => {
        overlay.style.display = "none";
        try {
          setLiveStepHint("自测:切参考...");
          const r1 = await ensureVideoCategoryAndReferenceMode();
          if (!r1.ok) throw new Error(r1.error);
          await delay(650);
          setLiveStepHint("自测:切V6...");
          const r2 = await selectPixVerseModel("PixVerse V6");
          if (!r2.ok) throw new Error(r2.error);
          await delay(650);
          setLiveStepHint("自测:设参数...");
          const r3 = await selectPixVerseParams({ resolution: "540P", aspect_ratio: "9:16", duration: 4, count: 1, audio: true });
          if (!r3.ok) throw new Error(r3.error);
          showPxToast(`✅ 自测通过！当前：${r2.model} | ${r3.summary || "540P·9:16·4s·1条"}`, false, 6000);
        } catch (err) {
          showPxToast(`❌ 自测失败：${err?.message || err}`, true, 7000);
        } finally {
          setLiveStepHint("");
        }
      }));
      actions.appendChild(mkBtn("⏹ 停止", "#dc2626", () => {
        isStopRequested = true;
        try { activeVideoWaitCancel?.(); } catch (_) {}
      }));
      actions.appendChild(mkBtn("🔍 扫描页面视频", "#0d9488", renderPageScanResults));

      const scanWrap = document.createElement("div");
      scanWrap.id = "px-scan-results";
      scanWrap.style.cssText = "display:none;max-height:140px;overflow-y:auto;border:1px solid rgba(244,114,182,.35);border-radius:8px;padding:8px;";
      const tableWrap = document.createElement("div");
      tableWrap.id = "px-queue-list";
      tableWrap.style.cssText = "flex:1;overflow-y:auto;border:1px solid rgba(255,255,255,.1);border-radius:8px;padding:8px;";

      panel.appendChild(hdr);
      panel.appendChild(actions);
      panel.appendChild(scanWrap);
      panel.appendChild(tableWrap);
      overlay.appendChild(panel);
      mountRoot.appendChild(overlay);
    }

    openPanelHandler = () => {
      renderQueueTable();
      overlay.style.display = "flex";
    };

    if (!document.getElementById("px-panel-toggle-btn")) {
      const btn = document.createElement("button");
      btn.id = "px-panel-toggle-btn";
      btn.type = "button";
      btn.textContent = "🎞️ FlowCue PX";
      btn.style.cssText = "position:fixed !important;bottom:24px !important;right:24px !important;display:inline-flex !important;align-items:center !important;visibility:visible !important;opacity:1 !important;padding:8px 14px !important;border-radius:999px !important;background:linear-gradient(135deg,#db2777,#9d174d) !important;color:#fff !important;border:1px solid rgba(255,255,255,.28) !important;font-size:12px !important;font-weight:700 !important;cursor:pointer !important;box-shadow:0 6px 18px rgba(0,0,0,.35) !important;z-index:2147483635 !important;";
      btn.onclick = () => { openPanelHandler?.(); };
      mountRoot.appendChild(btn);
    }
    updatePanelToggleBadge();
  }

  // ----------------------------------------------------
  // 8. 托管 WebSocket 桥梁
  // ----------------------------------------------------
  function initPixVerseBridge() {
    if (window.__pxBridgeInitialized) return;
    window.__pxBridgeInitialized = true;

    const WS_ENDPOINTS = ["ws://127.0.0.1:18188", "ws://127.0.0.1:8000", "ws://localhost:8000", "ws://127.0.0.1:8765"];
    let endpointIdx = 0;
    let socket = null;
    let reconnectTimer = null;
    let bridgeActive = false;
    let handshakeVerified = false;
    let useNativeFallback = false;
    let fastReconnectRequested = false;
    let currentWsUrl = WS_ENDPOINTS[0];
    let identity = { instance_id: "", instance_name: "", browser_session: "" };
    const clientId = "px_" + Math.random().toString(36).slice(2, 10);
    const pendingReads = new Map();
    const pendingManualDlAcks = new Map();
    const _unref = (h) => { try { if (h && typeof h.unref === "function") h.unref(); } catch (_) {} return h; };

    let launchProfileId = "";
    try {
      const hm = String(location.hash || "").match(/fc_pid=([A-Za-z0-9_-]+)/);
      if (hm) launchProfileId = hm[1];
    } catch (_) {}

    function cleanCurrentUrl() {
      try {
        const u = new URL(location.href);
        if (u.hash && u.hash.includes("fc_pid=")) {
          u.hash = u.hash.replace(/(^#|&)fc_pid=[^&]+/g, "").replace(/^#&/, "#");
          if (u.hash === "#") u.hash = "";
        }
        return u.toString();
      } catch (_) {
        return String(location?.href || "");
      }
    }

    function applyTitleBadge(locatePrefix = false) {
      if (!bridgeActive || !identity.instance_id || typeof document === "undefined") return;
      try {
        const rest = String(document.title || "").replace(/^📍+\s*/, "").replace(/^\[[^\]]+\]\s*/, "");
        const badge = `[${identity.instance_id}${identity.instance_name ? " " + identity.instance_name : ""}] `;
        const want = (locatePrefix ? "📍 " : "") + badge + rest;
        if (document.title !== want) document.title = want;
      } catch (_) {}
    }

    class RelayWebSocket {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this._id = "pxws_" + Math.random().toString(36).slice(2, 9);
        this._closed = false;
        this._acked = false;
        this._fireClose = (code, reason) => {
          if (this._closed) return;
          this._closed = true;
          this.readyState = 3;
          window.removeEventListener("message", this._onMsg);
          try { this.onclose?.({ code: code || 1006, reason: reason || "" }); } catch (_) {}
        };
        this._onMsg = (event) => {
          if (event.source !== window || !event.data || event.data.sender !== "flow-isolated-ws" || event.data.id !== this._id) return;
          const d = event.data;
          this._acked = true;
          if (d.event === "open") {
            if (this.readyState === 0) { this.readyState = 1; this.onopen?.(); }
          } else if (d.event === "message") {
            if (this.readyState === 1) this.onmessage?.({ data: d.data });
          } else if (d.event === "error") {
            this.onerror?.({ type: "error" });
          } else if (d.event === "close") {
            this._fireClose(d.code || 1006, d.reason || "");
          }
        };
        window.addEventListener("message", this._onMsg);
        this._postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        window.postMessage({ sender: "flow-main-ws", id: this._id, op: "open", url }, this._postOrigin);
        _unref(setTimeout(() => { if (!this._acked) this._fireClose(1006, "relay-no-ack"); }, 1500));
        _unref(setTimeout(() => { if (this.readyState === 0) this._fireClose(1006, "relay-timeout"); }, 5000));
      }
      send(data) {
        if (this.readyState === 1) window.postMessage({ sender: "flow-main-ws", id: this._id, op: "send", data: String(data) }, this._postOrigin);
      }
      close() {
        if (this._closed || this.readyState >= 2) return;
        this.readyState = 2;
        try { window.postMessage({ sender: "flow-main-ws", id: this._id, op: "close" }, this._postOrigin); } catch (_) {}
        _unref(setTimeout(() => this._fireClose(1000, "client-close"), 250));
      }
    }

    async function loadIdentity(forceRefresh = false) {
      if (!forceRefresh && identity.instance_id) return identity;
      try {
        const r = await Promise.race([sendToExtension("getInstanceInfo", {}), delay(2500).then(() => null)]);
        if (r && r.instance_id) {
          identity = { instance_id: r.instance_id, instance_name: r.instance_name || "", browser_session: r.browser_session || "" };
          if (bridgeActive) applyTitleBadge();
        }
      } catch (_) {}
      return identity;
    }

    function send(obj) {
      try {
        if (socket && socket.readyState === 1) {
          socket.send(JSON.stringify({
            platform: "pixverse",
            instance_id: identity.instance_id,
            instance_name: identity.instance_name,
            browser_session: identity.browser_session,
            ...(launchProfileId ? { launch_profile_id: launchProfileId } : {}),
            ...obj
          }));
        }
      } catch (_) {}
    }

    function sendOnline() {
      const acct = readPixVerseAccountInfo();
      send({
        type: "online",
        platform: "pixverse",
        mode: "pixverse",
        client_id: clientId,
        url: cleanCurrentUrl(),
        credits: acct.credits != null ? acct.credits : 30,
        logged_in: acct.logged_in,
        login_reason: acct.login_reason || "",
        free_quota_available: acct.free_quota_available,
        quota_verified: acct.quota_verified,
        daily_claimed: acct.daily_claimed,
        quota_text: acct.quota_text
      });
    }

    function markHandshakeVerified(wsUrl) {
      const firstConn = !desktopConnected;
      handshakeVerified = true;
      bridgeActive = true;
      desktopConnected = true;
      desktopSendFn = send;
      applyTitleBadge();
      updatePanelToggleBadge();
      if (firstConn) {
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ✅ 已连接桌面软件 (${wsUrl})`);
      }
    }

    desktopLocalImageReader = (filePath) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) { resolve(null); return; }
      const reqId = "px_img_" + Math.random().toString(36).slice(2, 9);
      const timer = _unref(setTimeout(() => { pendingReads.delete(reqId); resolve(null); }, 15000));
      pendingReads.set(reqId, (msg) => { clearTimeout(timer); pendingReads.delete(reqId); resolve(msg); });
      send({ action: "read_local_image", request_id: reqId, path: String(filePath || "") });
    });

    desktopManualDownloadFn = (taskObj, targetUrl, timeoutMs = 4000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1 || !desktopConnected) { resolve({ accepted: false }); return; }
      const reqId = "px_dl_" + Math.random().toString(36).slice(2, 9);
      const timer = _unref(setTimeout(() => { pendingManualDlAcks.delete(reqId); resolve({ accepted: false }); }, Math.max(500, Number(timeoutMs) || 4000)));
      pendingManualDlAcks.set(reqId, (ack) => { clearTimeout(timer); pendingManualDlAcks.delete(reqId); resolve(ack || { accepted: false }); });
      send({
        type: "manual_download_request",
        request_id: reqId,
        batch_id: taskObj?.batch_id || "",
        task_id: taskObj?.task_id || "",
        project_name: taskObj?.project_name || "",
        segment_name: taskObj?.segment_name || "",
        video_filename: getTaskDisplayFilename(taskObj),
        download_path: getTaskDownloadPath(taskObj),
        target_video_path: taskObj?.target_video_path || "",
        video_url: String(targetUrl || "")
      });
    });

    function scheduleReconnect(delayMs) {
      if (reconnectTimer) clearTimeout(reconnectTimer);
      reconnectTimer = _unref(setTimeout(() => { reconnectTimer = null; connect(); }, delayMs));
    }

    async function handleMessage(msg, wsUrl) {
      const action = msg.action || msg.type;
      if (action === "read_local_image_response" && msg.request_id && pendingReads.has(msg.request_id)) {
        pendingReads.get(msg.request_id)?.(msg);
        return;
      }
      if (action === "manual_download_ack") {
        markHandshakeVerified(wsUrl);
        const p = msg.params || {};
        const ackReqId = String(p.request_id || msg.request_id || "");
        if (ackReqId && pendingManualDlAcks.has(ackReqId)) {
          pendingManualDlAcks.get(ackReqId)?.({
            accepted: !!(p.accepted !== undefined ? p.accepted : msg.accepted),
            target_path: String(p.target_path || msg.target_path || "")
          });
        }
        return;
      }
      if (action === "server_hello" || action === "pong" || msg.server === "FlowCue") {
        markHandshakeVerified(wsUrl);
        if (action === "server_hello" || action === "pong") return;
      }
      if (["ping", "get_points", "claim_daily_credits", "get_current_url", "locate_browser", "set_instance_name", "reset_instance_id",
           "close_browser", "clear_tasks", "stop_tasks", "run_tasks", "mark_task_downloaded", "fallback_browser_download"].includes(action)) {
        markHandshakeVerified(wsUrl);
      }
      if (action === "ping") { send({ type: "pong" }); return; }
      if (action && !["server_hello", "pong", "read_local_image_response", "manual_download_ack"].includes(action)) {
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 📨 收到桌面指令: action=${action}`);
      }

      if (action === "get_points" || action === "claim_daily_credits") {
        const params = msg.params || {};
        let claimInfo = null;
        // 仅在显式领取（claim_daily_credits 或 auto_claim === true）且空闲时才打开奖励中心，避免被动探测与 run_tasks 争抢弹窗
        if ((action === "claim_daily_credits" || params.auto_claim === true) && !runningPromise) {
          claimInfo = await claimDailyCreditsIfAvailable({ force: action === "claim_daily_credits" });
        }
        const acct = readPixVerseAccountInfo();
        const curUrl = cleanCurrentUrl();
        const remPts = acct.logged_in === false ? 0 : (acct.credits != null ? acct.credits : 30);
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 💰 上报账号状态: logged_in=${acct.logged_in}, credits=${remPts}, verified=${acct.quota_verified}, text=${acct.quota_text}`);
        send({
          action: action === "claim_daily_credits" ? "claim_daily_credits_response" : "get_points_response",
          request_id: msg.request_id,
          success: true,
          client_id: clientId,
          url: curUrl,
          platform: "pixverse",
          logged_in: acct.logged_in,
          login_reason: acct.login_reason || "",
          free_quota_available: acct.free_quota_available,
          quota_verified: acct.quota_verified,
          daily_claimed: acct.daily_claimed || !!claimInfo?.claimed || !!claimInfo?.alreadyClaimed,
          quota_text: acct.quota_text,
          data: {
            remaining_points: remPts,
            url: curUrl,
            client_id: clientId,
            instance_id: identity.instance_id || "",
            instance_name: identity.instance_name || "",
            platform: "pixverse",
            mode: "pixverse",
            logged_in: acct.logged_in,
            login_reason: acct.login_reason || "",
            free_quota_available: acct.free_quota_available,
            quota_verified: acct.quota_verified,
            daily_claimed: acct.daily_claimed || !!claimInfo?.claimed || !!claimInfo?.alreadyClaimed,
            claim_result: claimInfo,
            quota_text: acct.quota_text
          }
        });
        return;
      }

      if (action === "get_current_url") {
        send({ action: "get_current_url_response", request_id: msg.request_id, success: true, client_id: clientId, url: cleanCurrentUrl(), platform: "pixverse", data: { url: cleanCurrentUrl(), platform: "pixverse", client_id: clientId } });
        return;
      }

      if (action === "locate_browser") {
        const params = msg.params || {};
        const isSilent = !!params.silent;
        applyTitleBadge(!isSilent);
        const r = await sendToExtension("focusMyTab", { silent: isSilent });
        send({ action: "locate_browser_response", request_id: msg.request_id, success: true, client_id: clientId, data: { focused: !!(r && r.ok) } });
        return;
      }

      if (action === "set_instance_name") {
        const r = await sendToExtension("setInstanceName", { name: String((msg.params || {}).name || "") });
        if (r && r.instance_id) identity.instance_name = r.instance_name || "";
        applyTitleBadge();
        send({ action: "set_instance_name_response", request_id: msg.request_id, success: !!(r && r.instance_id), client_id: clientId });
        sendOnline();
        return;
      }

      if (action === "reset_instance_id") {
        fastReconnectRequested = true;
        const r = await sendToExtension("resetInstanceId", {});
        if (r && r.instance_id) identity = { instance_id: r.instance_id, instance_name: r.instance_name || "", browser_session: r.browser_session || "" };
        applyTitleBadge();
        if (socket) { try { socket.close(); } catch (_) {} } else scheduleReconnect(250);
        return;
      }

      if (action === "close_browser") {
        sendToExtension("closeBrowser", {}).catch(() => {});
        send({ action: "close_browser_response", request_id: msg.request_id, success: true, client_id: clientId });
        return;
      }

      if (action === "clear_tasks") {
        if (!runningPromise) { state.tasks = []; saveLocalState(); renderQueueTable(); }
        send({ action: "clear_tasks_response", request_id: msg.request_id, success: !runningPromise, client_id: clientId });
        return;
      }

      if (action === "mark_task_downloaded") {
        const p = msg.params || {};
        const matched = markTaskDownloaded({ task_id: p.task_id, video_filename: p.video_filename, download_path: p.download_path }, "desktop", "桌面端已下载保存");
        send({ action: "mark_task_downloaded_response", request_id: msg.request_id, success: matched, client_id: clientId });
        return;
      }

      if (action === "fallback_browser_download") {
        const p = msg.params || {};
        let targetTask = [...state.tasks, ...state.history].find((it) => _matchTaskRecord(it, p));
        if (!targetTask) {
          targetTask = { task_id: p.task_id || p.download_path || `px_fb_${Date.now()}`, download_path: p.download_path || "", video_filename: p.video_filename || "", video_url: p.url || p.video_url || "", status: "success" };
          upsertHistoryTask(targetTask);
        }
        const dlRes = await triggerBrowserTaskDownload(targetTask, { manual: false, overrideUrl: p.url || p.video_url || targetTask.video_url || "", skipDesktop: true });
        send({ action: "fallback_browser_download_response", request_id: msg.request_id, success: !!dlRes.ok, client_id: clientId, data: dlRes });
        return;
      }

      if (action === "stop_tasks") {
        isStopRequested = true;
        try { activeVideoWaitCancel?.(); } catch (_) {}
        send({ action: "stop_tasks_response", request_id: msg.request_id, success: true, client_id: clientId });
        return;
      }

      if (action === "run_tasks") {
        const p = msg.params || {};
        const batchId = p.batch_id || "";
        const loginCheck = detectPixVerseLoginState();
        if (loginCheck.loggedIn === false) {
          sendOnline();
          send({
            action: "run_tasks_response",
            request_id: msg.request_id,
            success: false,
            error: `PixVerse 页面未登录（${loginCheck.reason || "请先登录"}）`,
            error_code: "NOT_LOGGED_IN",
            logged_in: false,
            login_reason: loginCheck.reason || "PixVerse 页面未登录",
            client_id: clientId,
            data: { batch_id: batchId, error_code: "NOT_LOGGED_IN", logged_in: false, login_reason: loginCheck.reason || "PixVerse 页面未登录" }
          });
          return;
        }
        sendToExtension("keepTabAwake", {}).catch(() => {});
        if (runningPromise) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "PixVerse 插件正在执行其他任务", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        const incoming = Array.isArray(p.tasks) ? p.tasks : [];
        if (!incoming.length) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "任务列表为空", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        state.tasks = incoming.map((t) => ({ ...t, status: "pending", download_status: "none", download_source: "", message: "" }));
        pxLog(`[FlowCue-PX v${PX_SCRIPT_VERSION}] 📥 收到桌面端生成任务 ${incoming.length} 条，开始自动生成（批次 ${batchId}）`);
        state.tasks.forEach((t) => upsertHistoryTask(t));
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
        send({ action: "run_tasks_response", request_id: msg.request_id, success: true, client_id: clientId, data: { batch_id: batchId, count: incoming.length } });

        const outcome = await runQueue(state.tasks, {
          batchId,
          allowDisconnectFallback: true,
          statusHook: (st) => {
            if (isDesktopConnected()) {
              send({ type: "hosted_task_status", platform: "pixverse", batch_id: batchId, client_id: clientId, ...st });
            }
          }
        });
        const notLoggedItem = (outcome?.results || []).find((r) => r && (r.error_code === "NOT_LOGGED_IN" || r.logged_in === false));
        if (notLoggedItem) sendOnline();
        send({
          type: "hosted_batch_finished",
          platform: "pixverse",
          batch_id: batchId,
          client_id: clientId,
          ...(notLoggedItem ? { error_code: "NOT_LOGGED_IN", logged_in: false, login_reason: notLoggedItem.login_reason || notLoggedItem.message || "" } : {}),
          ...outcome
        });
      }
    }

    function connect() {
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      if (socket && (socket.readyState === 0 || socket.readyState === 1)) return;
      const wsUrl = WS_ENDPOINTS[endpointIdx % WS_ENDPOINTS.length];
      currentWsUrl = wsUrl;
      handshakeVerified = false;
      bridgeActive = false;

      let ws;
      try {
        ws = (useNativeFallback && typeof WebSocket === "function") ? new WebSocket(wsUrl) : new RelayWebSocket(wsUrl);
      } catch (_) {
        useNativeFallback = false;
        endpointIdx++;
        scheduleReconnect(5000);
        return;
      }
      socket = ws;

      ws.onopen = async () => {
        if (socket !== ws || ws.readyState !== 1) return;
        await loadIdentity(true);
        if (socket !== ws || ws.readyState !== 1) return;
        sendOnline();
        send({ type: "ping", client_id: clientId });
      };
      ws.onmessage = (ev) => {
        if (socket !== ws) return;
        let parsed = null;
        try {
          parsed = JSON.parse(ev.data);
        } catch (parseErr) {
          pxWarn(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ⚠️ 解析桌面消息 JSON 失败:`, parseErr);
          return;
        }
        Promise.resolve(handleMessage(parsed, wsUrl)).catch((err) => {
          pxError(`[FlowCue-PX v${PX_SCRIPT_VERSION}] ❌ 处理桌面指令 (${parsed?.action || parsed?.type || "unknown"}) 异常:`, err);
        });
      };
      ws.onerror = () => {};
      ws.onclose = (ev) => {
        if (socket !== ws) return;
        socket = null;
        const wasBridgeActive = bridgeActive;
        bridgeActive = false;
        desktopConnected = false;
        desktopSendFn = null;
        updatePanelToggleBadge();
        if (wasBridgeActive && !fastReconnectRequested) {
          const orphanTasks = [...state.tasks, ...state.history].filter(
            (t) => t && t.status === "success" && t.video_url && t.download_status === "none" && t._awaitingDesktopDl && !t._autoFallbackTriggered
          );
          for (const ot of orphanTasks) {
            ot._autoFallbackTriggered = true;
            ot._awaitingDesktopDl = false;
            triggerBrowserTaskDownload(ot, { manual: false }).catch(() => {});
          }
        }
        if (fastReconnectRequested) {
          fastReconnectRequested = false;
          useNativeFallback = false;
          scheduleReconnect(250);
          return;
        }
        const reason = String((ev && ev.reason) || "");
        if (!handshakeVerified && !useNativeFallback && /^(relay-no-ack|relay-disconnected|extension-context-invalidated)/i.test(reason) && typeof WebSocket === "function") {
          useNativeFallback = true;
          scheduleReconnect(80);
          return;
        }
        useNativeFallback = false;
        if (!handshakeVerified) endpointIdx++;
        scheduleReconnect(handshakeVerified ? 2500 : 5000);
      };
    }

    _unref(setTimeout(connect, 1500));
  }

  window.__pxAutomation = {
    version: PX_SCRIPT_VERSION,
    DEFAULT_VIDEO_WAIT_MS,
    detectPixVerseLoginState,
    findCreditBalanceInSidebar,
    readPixVerseAccountInfo,
    claimDailyCreditsIfAvailable,
    ensureVideoCategoryAndReferenceMode,
    clearReferencesAndPrompt,
    uploadReferenceImagesInOrder,
    fillPixVersePrompt,
    selectPixVerseModel,
    selectPixVerseParams,
    detectPixVerseSubmitOrPageError,
    extractVideoUrlFromPreviewDialog,
    executeSinglePixVerseTask,
    runQueue,
    collectDomVideoUrls,
    scanPageVideosForFallback,
    triggerBrowserTaskDownload,
    markTaskDownloaded,
    getTaskDisplayFilename,
    getTaskDownloadPath,
    mountUi,
    isDesktopConnected,
    getState: () => state
  };

  loadLocalState();
  if (typeof document !== "undefined") {
    const boot = () => {
      mountUi();
      initPixVerseBridge();
      try { window.addEventListener?.("load", mountUi); } catch (_) {}
      const guardIv = setInterval(() => {
        if (typeof document !== "undefined" && !document.hidden && !document.getElementById("px-panel-toggle-btn")) {
          mountUi();
        }
      }, 3000);
      if (typeof guardIv?.unref === "function") guardIv.unref();
      const vt = setTimeout(() => {
        sendToExtension("getBgVersion", { checkDiskUpdate: true }).catch(() => {});
      }, 800);
      if (typeof vt?.unref === "function") vt.unref();
    };
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", boot);
    } else {
      boot();
    }
  }
})();
