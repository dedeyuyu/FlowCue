// injects/muse-ui.js - Muse (https://muse.ai/thread/new) Story & Talking-Head Automation & Hosted Bridge
// Runs in MAIN world alongside flow-proxy.js (__flowDelay / __flowKeepAwakeActive).
// Full feature parity with Flow (ui.js): floating console, standalone clipboard/JSON batch mode,
// desktop WS hosted mode, ordered unlimited multi-image upload, agent structured sentinel status
// protocol ([FLOWCUE_STATUS:...]), native quota/upgrade-card triple detection, and direct
// same-origin blob -> flow_video_chunk atomic save to exact target_video_path (zero re-filing!).

(function() {
  "use strict";
  if (typeof window === "undefined") return;
  if (window.top && window.top !== window) return;

  const host = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
  if (!(host === "muse.ai" || host.endsWith(".muse.ai"))) return;

  const MUSE_SCRIPT_VERSION = "2.1.72";
  const MUSE_NEW_THREAD_URL = "https://muse.ai/thread/new";
  const DEFAULT_VIDEO_WAIT_MS = 15 * 60 * 1000; // 15 min per video watchdog (typical 2~10 min)
  const STORAGE_KEY = "flowcue_muse_state_v1";
  const RESUME_KEY = "flowcue_muse_resume_v1";
  const COOLDOWN_KEY = "flowcue_muse_cooldown_v1";
  const SETTINGS_KEY = "flowcue_muse_settings_v1";
  const LAUNCH_PID_KEY = "flowcue_muse_launch_pid_v1";
  const CACHED_IID_KEY = "flowcue_muse_cached_iid_v1";
  const LAST_TASK_KEY = "flowcue_muse_last_task_v1";
  const MAX_HISTORY_ITEMS = 100;
  const MAX_LOG_LINES = 160;

  const mLog = (typeof console !== "undefined" && typeof console.log === "function") ? console.log.bind(console) : () => {};
  const mWarn = (typeof console !== "undefined" && typeof console.warn === "function") ? console.warn.bind(console) : () => {};
  const mErr = (typeof console !== "undefined" && typeof console.error === "function") ? console.error.bind(console) : () => {};
  mLog(`[FlowCue-Muse v${MUSE_SCRIPT_VERSION}] Muse 智能体视频自动化与全局托管桥接启动...`);

  // ----------------------------------------------------
  // 0a. 轻量 MP4 Blob 旁路捕获器（透明包装 URL.createObjectURL，仅按精确 URL 匹配留存 >=350KB 真实视频 Blob；
  //     彻底过滤 158KB 的 480x480 Muse 头像循环动画，绝不盲抓无关 Blob！）
  // ----------------------------------------------------
  const MIN_REAL_VIDEO_BLOB_BYTES = 350 * 1024;
  const recentMp4Blobs = [];
  (function installMp4BlobObserver() {
    if (window.__museObjUrlHooked || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return;
    window.__museObjUrlHooked = true;
    const origCreate = URL.createObjectURL.bind(URL);
    URL.createObjectURL = function(obj) {
      const url = origCreate(obj);
      try {
        if (obj instanceof Blob && obj.size >= MIN_REAL_VIDEO_BLOB_BYTES) {
          const mime = String(obj.type || "").toLowerCase();
          const record = () => {
            const now = Date.now();
            while (recentMp4Blobs.length && (recentMp4Blobs.length >= 6 || now - recentMp4Blobs[0].ts > 10 * 60 * 1000)) {
              recentMp4Blobs.shift();
            }
            recentMp4Blobs.push({ url: String(url || ""), blob: obj, ts: now, size: obj.size });
          };
          if (mime.includes("video") || mime.includes("mp4") || mime.includes("webm")) {
            record();
          } else {
            // 异步嗅探前 16 字节 MP4 魔数 "ftyp"（offset 4..8）或 WebM 魔数，零阻塞且绝不误抓图片/头像
            obj.slice(0, 16).arrayBuffer().then((buf) => {
              const u8 = new Uint8Array(buf);
              const isMp4 = u8.length >= 8 && u8[4] === 0x66 && u8[5] === 0x74 && u8[6] === 0x79 && u8[7] === 0x70;
              const isWebm = u8.length >= 4 && u8[0] === 0x1A && u8[1] === 0x45 && u8[2] === 0xDF && u8[3] === 0xA3;
              if (isMp4 || isWebm) {
                record();
              }
            }).catch(() => {});
          }
        }
      } catch (_) {}
      return url;
    };
  })();

  function findCachedMp4BlobByUrl(url) {
    const u = String(url || "").trim();
    if (!u) return null;
    for (let i = recentMp4Blobs.length - 1; i >= 0; i--) {
      if (recentMp4Blobs[i].url === u && recentMp4Blobs[i].blob && recentMp4Blobs[i].blob.size >= MIN_REAL_VIDEO_BLOB_BYTES) {
        return recentMp4Blobs[i].blob;
      }
    }
    return null;
  }

  // ----------------------------------------------------
  // 0. Trusted Types 安全 HTML 写入封装
  // ----------------------------------------------------
  let _ttPolicy = null;
  function setSafeHTML(el, html) {
    if (!el) return;
    try {
      if (window.trustedTypes && window.trustedTypes.createPolicy) {
        if (!_ttPolicy) {
          _ttPolicy = window.trustedTypes.defaultPolicy || window.trustedTypes.createPolicy("flowcue-muse-html", { createHTML: (s) => s });
        }
        el.innerHTML = _ttPolicy.createHTML(String(html || ""));
        return;
      }
    } catch (_) {}
    el.innerHTML = String(html || "");
  }

  function escHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ----------------------------------------------------
  // 1. 基础桥接工具（复用 content-isolated.js postMessage 通道）
  // ----------------------------------------------------
  const extensionCallbacks = new Map();
  const ackedCallbacks = new Set();
  const NON_RETRYABLE_ACTIONS = new Set([
    "download", "closeBrowser", "focusMyTab", "keepTabAwake",
    "nativeFileInputUpload", "nativeClick", "nativeKeyPress"
  ]);

  function delay(ms) {
    if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(ms);
    }
    return new Promise((r) => setTimeout(r, ms));
  }

  function setKeepAwake(mode) {
    const nextMode = mode === "passive" ? "passive" : (mode ? "active" : "off");
    try {
      if (typeof window.__flowSetKeepAwake === "function") {
        window.__flowSetKeepAwake(nextMode);
      } else {
        window.__flowKeepAwakeActive = (nextMode === "active");
      }
    } catch (_) {
      try { window.__flowKeepAwakeActive = (nextMode === "active"); } catch (__) {}
    }
    if (nextMode === "active") {
      sendToExtension("keepTabAwake", {}).catch(() => {});
    }
  }

  let lastWindowActivateAt = 0;
  async function activateMuseWindow(reason = "", { force = false } = {}) {
    const now = Date.now();
    const isNativeHidden = typeof window.__flowNativeIsHidden === "function"
      ? !!window.__flowNativeIsHidden()
      : !!(typeof document !== "undefined" && document.hidden);
    // 1.5 秒内防抖避免同一毫秒重复抢焦点；关键步骤可传 force=true 强制激活
    if (!force && now - lastWindowActivateAt < 1500 && !isNativeHidden) {
      return;
    }
    lastWindowActivateAt = now;
    try {
      await sendToExtension("ensureTabActiveSilent", { silent: true });
    } catch (_) {
      try { await sendToExtension("focusMyTab", { silent: true, noWindowFocus: true }); } catch (__) {}
    }
    if (typeof desktopSendFn === "function" && isDesktopConnected() && !desktopDocked && force) {
      try {
        desktopSendFn({
          type: "request_os_activate",
          client_id: (window.__museClientId || ""),
          reason: String(reason || ""),
          silent: true,
          force: !!force
        });
      } catch (_) {}
    }
    await delay(200);
    if (reason) {
      pushLog(`🪟 已静默唤醒当前 Muse 标签页（${reason}）`);
    }
  }

  function sendToExtension(action, data) {
    return new Promise((resolve) => {
      const callbackId = "ms_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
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
        action === "fetchFlowVideoBase64" ? 185000 :
        (action === "saveRemoteVideoToDesktopHttp" ? 185000 :
        (action === "uploadVideoChunkHttp" ? 60000 :
        (action === "download" ? 120000 :
        (action === "nativeFileInputUpload" ? 45000 :
        ((action === "readLocalImage" || action === "fetchDesktopLocalImage") ? 30000 : 15000)))));
      tTimeout = setTimeout(() => {
        finish({ error: `扩展通信超时 (${action})` });
      }, timeoutMs);
    });
  }

  let desktopConnected = false;
  let desktopMediaHttpUrl = "";
  let desktopMediaToken = "";
  let desktopDocked = false;
  let desktopLocalImageReader = null;
  let desktopVideoChunkSender = null;
  let desktopSendFn = null;
  let openPanelHandler = null;
  let bridgeIdentity = { instance_id: "", instance_name: "", browser_session: "" };
  let isSecondaryTab = false;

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
    if (event.data.sender === "flow-isolated-open-panel" && typeof openPanelHandler === "function") {
      openPanelHandler();
    }
  });

  // ----------------------------------------------------
  // 2. 状态管理、冷却缓存与日志系统
  // ----------------------------------------------------
  let isStopRequested = false;
  let isDrainStopRequested = false;
  let currentTaskPhase = "idle"; // idle | accepted | uploading | sending | retrying | reloading | generating | downloading
  let currentActiveTask = null;
  let manualDownloadBusy = false;
  let isPaused = false;
  let runningPromise = null;
  let activeWaitCancel = null;
  let liveStatusText = "空闲就绪";

  const settings = {
    enableControlWrapper: true,
    waitTimeoutMin: 15,
    retryOnTempError: 2,
    autoNewThread: true,
    defaultDuration: 10,
    defaultAspectRatio: "9:16"
  };

  const state = {
    isRunning: false,
    tasks: [],
    history: [],
    currentIndex: 0,
    logs: [],
    cooldownUntil: 0,
    cooldownReason: "",
    quotaStatus: "ready" // ready | exhausted | restricted
  };

  function pushLog(msg, level = "info") {
    const ts = new Date().toTimeString().slice(0, 8);
    const line = `[${ts}] ${msg}`;
    state.logs.push({ ts, msg, level });
    if (state.logs.length > MAX_LOG_LINES) state.logs.splice(0, state.logs.length - MAX_LOG_LINES);
    if (level === "error") mErr(`[FlowCue-Muse] ${msg}`);
    else if (level === "warn") mWarn(`[FlowCue-Muse] ${msg}`);
    else mLog(`[FlowCue-Muse] ${msg}`);
    renderLogs();
  }

  function loadSettings() {
    try {
      const raw = localStorage.getItem(SETTINGS_KEY);
      if (raw) Object.assign(settings, JSON.parse(raw));
      if (!settings._v2136RetryMigrated) {
        if (Number(settings.retryOnTempError) === 1) {
          settings.retryOnTempError = 2;
        }
        settings._v2136RetryMigrated = true;
        saveSettings();
      }
    } catch (_) {}
  }

  function saveSettings() {
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (_) {}
  }

  function loadCooldownState() {
    try {
      const raw = localStorage.getItem(COOLDOWN_KEY);
      if (!raw) return;
      const p = JSON.parse(raw);
      const until = Number(p?.cooldownUntil || 0);
      if (until > Date.now()) {
        state.cooldownUntil = until;
        state.cooldownReason = String(p?.cooldownReason || "视频生成额度已达上限");
        state.quotaStatus = "exhausted";
      } else {
        state.cooldownUntil = 0;
        state.cooldownReason = "";
        state.quotaStatus = "ready";
      }
    } catch (_) {}
  }

  function saveCooldownState(untilMs, reason) {
    state.cooldownUntil = Number(untilMs || 0);
    state.cooldownReason = String(reason || "");
    state.quotaStatus = state.cooldownUntil > Date.now() ? "exhausted" : "ready";
    try {
      localStorage.setItem(COOLDOWN_KEY, JSON.stringify({
        cooldownUntil: state.cooldownUntil,
        cooldownReason: state.cooldownReason
      }));
    } catch (_) {}
    updatePanelToggleBadge();
  }

  function clearCooldownState() {
    saveCooldownState(0, "");
  }

  function isLocalCooldownActive() {
    if (state.cooldownUntil && Date.now() >= state.cooldownUntil) {
      clearCooldownState();
      return false;
    }
    return !!(state.cooldownUntil && state.cooldownUntil > Date.now());
  }

  function getTaskDisplayFilename(t) {
    if (!t || typeof t !== "object") return "muse_video.mp4";
    if (t.video_filename) return String(t.video_filename);
    if (t.target_video_path) {
      const parts = String(t.target_video_path).replace(/\\/g, "/").split("/");
      const last = parts[parts.length - 1];
      if (last) return last.toLowerCase().endsWith(".mp4") ? last : `${last}.mp4`;
    }
    if (t.clean_stem) return `${t.clean_stem}.mp4`;
    const base = String(t.segment_name || t.name || t.task_id || "muse_video").replace(/[\\/:*?"<>|\r\n\t]+/g, "_");
    return base.toLowerCase().endsWith(".mp4") ? base : `${base}.mp4`;
  }

  function upsertHistoryTask(taskObj) {
    if (!taskObj || typeof taskObj !== "object") return;
    const snap = {
      ...taskObj,
      _blob: undefined,
      video_filename: getTaskDisplayFilename(taskObj),
      updated_at: Date.now()
    };
    const tid = snap.task_id || "";
    const idx = state.history.findIndex((h) => (tid && h.task_id === tid) || (snap.target_video_path && h.target_video_path === snap.target_video_path));
    if (idx >= 0) {
      state.history[idx] = { ...state.history[idx], ...snap };
    } else {
      state.history.unshift(snap);
      if (state.history.length > MAX_HISTORY_ITEMS) state.history.length = MAX_HISTORY_ITEMS;
    }
  }

  function loadLocalState() {
    loadSettings();
    loadCooldownState();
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
      const slimTasks = state.tasks.map((t) => ({ ...t, _blob: undefined }));
      const slimHist = state.history.slice(0, MAX_HISTORY_ITEMS).map((t) => ({ ...t, _blob: undefined }));
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        tasks: slimTasks,
        history: slimHist,
        currentIndex: state.currentIndex
      }));
    } catch (_) {}
  }

  function persistLastTaskMeta(task) {
    if (!task || typeof task !== "object") return;
    const slim = {
      task_id: String(task.task_id || ""),
      batch_id: String(task.batch_id || ""),
      row: task.row,
      line: task.line,
      project_name: String(task.project_name || ""),
      project_dir: String(task.project_dir || ""),
      segment_name: String(task.segment_name || task.name || ""),
      name: String(task.name || task.segment_name || ""),
      clean_stem: String(task.clean_stem || ""),
      video_filename: getTaskDisplayFilename(task),
      target_video_path: String(task.target_video_path || ""),
      download_path: String(task.download_path || task.target_video_path || ""),
      duration: Number(task.duration || settings.defaultDuration || 10),
      updated_at: Date.now()
    };
    const raw = JSON.stringify(slim);
    try { sessionStorage.setItem(LAST_TASK_KEY, raw); } catch (_) {}
    try { localStorage.setItem(LAST_TASK_KEY, raw); } catch (_) {}
  }

  function readLastTaskMeta() {
    try {
      const sRaw = sessionStorage.getItem(LAST_TASK_KEY);
      if (sRaw) {
        const parsed = JSON.parse(sRaw);
        if (parsed && typeof parsed === "object") return parsed;
      }
    } catch (_) {}
    try {
      const lRaw = localStorage.getItem(LAST_TASK_KEY);
      if (lRaw) {
        const parsed = JSON.parse(lRaw);
        if (parsed && typeof parsed === "object") return parsed;
      }
    } catch (_) {}
    return null;
  }

  function resolveBestManualTaskMeta(explicitTask = null) {
    if (explicitTask && typeof explicitTask === "object") return { ...explicitTask };
    if (currentActiveTask && typeof currentActiveTask === "object") return { ...currentActiveTask };
    if (Array.isArray(state.tasks) && state.tasks.length) {
      const running = state.tasks.find((t) => t && t.status === "running");
      if (running) return { ...running };
      const idx = Math.max(0, Math.min(state.tasks.length - 1, Number(state.currentIndex || 0)));
      if (state.tasks[idx]) return { ...state.tasks[idx] };
      return { ...state.tasks[0] };
    }
    const last = readLastTaskMeta();
    if (last) return last;
    if (Array.isArray(state.history) && state.history.length) return { ...state.history[0] };
    return {};
  }

  function deriveSafeProjectFolderName(meta) {
    let raw = String((meta && meta.project_name) || "").trim();
    if (!raw && meta && meta.target_video_path) {
      const parts = String(meta.target_video_path).replace(/\\/g, "/").split("/").filter(Boolean);
      const vidIdx = parts.findIndex((p) => p.toLowerCase() === "videos");
      if (vidIdx >= 1) raw = parts[vidIdx - 1];
      else if (parts.length >= 2) raw = parts[parts.length - 2];
    }
    if (!raw && meta && meta.project_dir) {
      const parts = String(meta.project_dir).replace(/\\/g, "/").split("/").filter(Boolean);
      if (parts.length) raw = parts[parts.length - 1];
    }
    const safe = String(raw || "Muse_Videos").replace(/[\\/:*?"<>|\r\n\t]+/g, "_").replace(/[.\s]+$/, "").trim();
    return safe || "Muse_Videos";
  }

  function syncStopButtonAppearance() {
    const btn = typeof document !== "undefined" ? document.getElementById("fc-muse-stop-btn") : null;
    if (!btn) return;
    if (runningPromise && isDrainStopRequested) {
      btn.textContent = "⏳ 收尾中(强停)";
      btn.style.background = "#D97706";
      btn.style.color = "#FFFFFF";
      btn.title = "不再派发新任务，正等待当前生成中的视频自动下载并归位；再次点击将强制立即中止";
    } else if (runningPromise) {
      btn.textContent = "⏹ 停止";
      btn.style.background = "#EF4444";
      btn.style.color = "#FFFFFF";
      btn.title = "停止派发新任务（若视频已在生成中，会先等它生成完自动下载归位）";
    } else {
      btn.textContent = "⏹ 停止";
      btn.style.background = "#EF4444";
      btn.style.color = "#FFFFFF";
      btn.title = "停止当前任务";
    }
  }

  function requestMuseStop({ force = false } = {}) {
    const inFlight = !!(runningPromise && (currentTaskPhase === "generating" || currentTaskPhase === "downloading"));
    if (inFlight && !force && !isDrainStopRequested) {
      isDrainStopRequested = true;
      isPaused = false;
      liveStatusText = "收尾中(等完)";
      pushLog(`⏳ [优雅停止] 已停止后续新任务派发；当前视频正处于「${currentTaskPhase}」阶段，将一直等待生成完成并自动下载归位（再次点击停止可强制中止）`, "warn");
      syncStopButtonAppearance();
      updatePanelToggleBadge();
      showToast("⏳ 已停止后续任务，正等待当前视频生成完并自动下载归位（再点一次强停）", 4500);
      return { mode: "drain", phase: currentTaskPhase };
    }

    const wasDrain = isDrainStopRequested;
    isStopRequested = true;
    isDrainStopRequested = false;
    isPaused = false;
    try { activeWaitCancel?.(); } catch (_) {}
    syncStopButtonAppearance();
    updatePanelToggleBadge();
    if (force || wasDrain) {
      pushLog("⏹ 已执行强制立即停止，中止当前等待", "warn");
      showToast("⏹ 已强制立即停止", 3000);
    } else {
      pushLog("⏹ 已发出停止指令", "warn");
      showToast("⏹ 已发出停止指令", 2500);
    }
    return { mode: "force", phase: currentTaskPhase };
  }

  function savePendingResume(payload) {
    try {
      const str = JSON.stringify({ ...payload, savedAt: Date.now() });
      sessionStorage.setItem(RESUME_KEY, str);
      localStorage.setItem(RESUME_KEY, str);
    } catch (_) {}
  }

  function consumePendingResume() {
    let raw = null;
    try { raw = sessionStorage.getItem(RESUME_KEY) || localStorage.getItem(RESUME_KEY); } catch (_) {}
    try { sessionStorage.removeItem(RESUME_KEY); } catch (_) {}
    try { localStorage.removeItem(RESUME_KEY); } catch (_) {}
    if (!raw) return null;
    try {
      const obj = JSON.parse(raw);
      if (!obj || !Array.isArray(obj.tasks) || !obj.tasks.length) return null;
      if (Date.now() - Number(obj.savedAt || 0) > 90000) return null;
      return obj;
    } catch (_) {
      return null;
    }
  }

  // ----------------------------------------------------
  // 3. Muse 页面 DOM 探测、登录识别与新对话导航
  // ----------------------------------------------------
  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    try {
      const st = window.getComputedStyle(el);
      if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    } catch (_) {
      return false;
    }
  }

  function isDomNotHidden(el) {
    if (!el || !el.isConnected) return false;
    try {
      const st = window.getComputedStyle(el);
      if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
      return true;
    } catch (_) {
      return false;
    }
  }

  function getComposerTextarea() {
    const selectors = [
      'textarea[data-hatch-composer-prehydration-input="true"]',
      'textarea[data-hatch-composer-prehydration-input]',
      'textarea[aria-label="消息"]',
      'textarea[aria-label="Message"]',
      'textarea[placeholder="消息"]',
      'textarea[placeholder="Message"]',
      'textarea'
    ];
    for (const sel of selectors) {
      const nodes = document.querySelectorAll(sel);
      for (const n of nodes) {
        if (isVisible(n) && !n.closest("#muse-panel-root")) return n;
      }
    }
    // 后台/最小化窗口兜底：窗口最小化时 getBoundingClientRect() 可能返回 0x0，仍允许识别未隐藏的已挂载输入框
    for (const sel of selectors) {
      const nodes = document.querySelectorAll(sel);
      for (const n of nodes) {
        if (isDomNotHidden(n) && !n.disabled && !n.closest("#muse-panel-root")) return n;
      }
    }
    return null;
  }

  function getComposerFileInput() {
    const inputs = Array.from(document.querySelectorAll('input[type="file"]')).filter((el) => !el.closest("#muse-panel-root"));
    if (!inputs.length) return null;
    const multi = inputs.find((el) => el.hasAttribute("multiple"));
    return multi || inputs[0];
  }

  function getSendButton() {
    const selectors = [
      'button[data-pel-click="chat_send_message"]',
      'div[data-hatch-composer-action="send"] button',
      'button[aria-label="发送"]',
      'button[aria-label="Send"]'
    ];
    for (const sel of selectors) {
      const btn = document.querySelector(sel);
      if (btn && isVisible(btn) && !btn.closest("#muse-panel-root")) return btn;
    }
    for (const sel of selectors) {
      const btn = document.querySelector(sel);
      if (btn && isDomNotHidden(btn) && !btn.closest("#muse-panel-root")) return btn;
    }
    return null;
  }

  function getStopButton() {
    const selectors = [
      'button[data-pel-click="chat_stop_response"]',
      'button[aria-label="停止"]',
      'button[aria-label="Stop"]'
    ];
    for (const sel of selectors) {
      const btn = document.querySelector(sel);
      if (btn && isVisible(btn) && !btn.closest("#muse-panel-root")) return btn;
    }
    return null;
  }

  function getChatLogContainer() {
    return document.querySelector('[role="log"]') || document.querySelector('main') || document.body;
  }

  function getAssistantBubbles() {
    const logEl = getChatLogContainer();
    if (!logEl) return [];
    return Array.from(logEl.querySelectorAll('[data-message-role="assistant"]'));
  }

  function getUserBubbles() {
    const logEl = getChatLogContainer();
    if (!logEl) return [];
    return Array.from(logEl.querySelectorAll('[data-message-role="user"]'));
  }

  function getChatVideoCards() {
    const logEl = getChatLogContainer();
    if (!logEl) return [];
    return Array.from(logEl.querySelectorAll('[data-testid="hatch-chat-attachment-presentation-video"]'));
  }

  const MUSE_UNLINKED_REASON = "Muse已解除关联（需提交工单），按未登录处理";
  const MUSE_UNLINKED_STRONG_RE = /Muse\s*已解除关联|已解除关联\s*Muse|请提交反馈工单来重新关联|重新关联\s*Muse|为保护你的信息[\s\S]{0,40}解除关联|muse\s*(?:has\s*been\s*)?unlinked|unlinked\s*muse|re-?link\s*muse|submit\s*(?:a\s*)?feedback\s*ticket\s*to\s*re-?link/i;
  const MUSE_UNLINKED_PAGE_RE = /Muse\s*已解除关联|已解除关联\s*Muse|提交反馈工单|提交工单|重新关联\s*Muse|为保护你的信息[\s\S]{0,40}解除关联|submit\s*(?:a\s*)?(?:feedback\s*)?ticket|re-?link\s*muse|muse\s*(?:has\s*been\s*)?unlinked|unlinked\s*muse/i;

  function readNonPanelPageText(maxLen = 2500) {
    if (typeof document === "undefined" || !document.body) return "";
    try {
      const children = document.body.childNodes;
      if (children && children.length) {
        const parts = [];
        let total = 0;
        for (const node of children) {
          if (!node) continue;
          if (node.nodeType === 1) {
            if (node.id === "muse-panel-root" || node.closest?.("#muse-panel-root")) continue;
            const tag = String(node.tagName || "").toUpperCase();
            if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT" || tag === "TEMPLATE") continue;
          } else if (node.nodeType !== 3) {
            continue;
          }
          const txt = String(node.innerText ?? node.textContent ?? "").trim();
          if (!txt) continue;
          parts.push(txt);
          total += txt.length;
          if (total >= maxLen) break;
        }
        return parts.join(" ").slice(0, maxLen);
      }
      return String(document.body.innerText || "").slice(0, maxLen);
    } catch (_) {
      return "";
    }
  }

  function detectMuseDisabledOrUnlinkedState() {
    if (typeof document === "undefined") return null;
    try {
      const disabledSelectors = [
        "#hatch-disabled-vm-title",
        '[data-pel-impression="vm_disabled_state_impression"]',
        '[data-pel-click="vm_disabled_submit_ticket_click"]'
      ];
      for (const sel of disabledSelectors) {
        const nodes = document.querySelectorAll ? document.querySelectorAll(sel) : [];
        for (const el of nodes) {
          if (!el || el.closest?.("#muse-panel-root")) continue;
          return { unlinked: true, reason: MUSE_UNLINKED_REASON };
        }
      }
      const containers = document.querySelectorAll
        ? document.querySelectorAll('section, [role="dialog"], [role="alertdialog"], [role="alert"], main')
        : [];
      for (const el of containers) {
        if (!el || el.closest?.("#muse-panel-root")) continue;
        if (el.closest?.('[role="log"], [data-message-role]')) continue;
        const txt = String(el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 1000);
        if (!txt) continue;
        if (MUSE_UNLINKED_STRONG_RE.test(txt)) {
          return { unlinked: true, reason: MUSE_UNLINKED_REASON };
        }
      }
      if (!getComposerTextarea()) {
        const pageText = readNonPanelPageText(2500).replace(/\s+/g, " ").trim();
        if (pageText && MUSE_UNLINKED_PAGE_RE.test(pageText)) {
          return { unlinked: true, reason: MUSE_UNLINKED_REASON };
        }
      }
    } catch (_) {}
    return null;
  }

  function detectMuseLoginState() {
    const unlinked = detectMuseDisabledOrUnlinkedState();
    if (unlinked && unlinked.unlinked) {
      return { loggedIn: false, reason: unlinked.reason || MUSE_UNLINKED_REASON, unlinked: true };
    }
    const hasLoggedInNav = !!(
      document.querySelector('[data-testid="hatch-nav-chat"]') ||
      document.querySelector('[data-testid="hatch-dock-more"]') ||
      getComposerTextarea()
    );
    if (hasLoggedInNav) {
      return { loggedIn: true, reason: "" };
    }
    const bodyText = readNonPanelPageText(1200);
    if (/登录或创建账户|手机号或邮箱|Sign in|Log in|Create account|Continue with/i.test(bodyText)) {
      return { loggedIn: false, reason: "Muse 页面处于登录页，请先登录账号" };
    }
    return { loggedIn: null, reason: "页面加载中" };
  }

  const GENERIC_MUSE_NAMES_RE = /^(?:muse(?:\s*ai)?|new\s*thread|新对话|新旁聊|chat|home|untitled|loading|加载中|对话)$/i;

  function _isMeaningfulMuseName(raw) {
    const s = String(raw || "").replace(/\s+/g, " ").trim();
    if (!s || s.length < 2 || s.length > 40) return false;
    if (GENERIC_MUSE_NAMES_RE.test(s)) return false;
    return true;
  }

  function readMuseAgentName() {
    try {
      // 1) 优先探测侧边栏/顶栏/账户区中非通用词的 Muse/智能体名称（严格排除聊天区与悬浮控制台）
      if (typeof document !== "undefined" && document.querySelectorAll) {
        const selectors = [
          '[data-testid*="profile-name"]',
          '[data-testid*="agent-name"]',
          '[data-testid*="account-name"]',
          '[data-testid*="workspace-name"]',
          'header [aria-label*="账户"], header [aria-label*="账号"], header [aria-label*="profile" i]',
          'nav [data-testid*="user"] span, aside [data-testid*="user"] span'
        ];
        for (const sel of selectors) {
          const nodes = document.querySelectorAll(sel);
          for (const el of nodes) {
            if (!el || el.closest?.("#muse-panel-root") || el.closest?.('[role="log"], [data-message-role]')) continue;
            const txt = String(el.innerText || el.textContent || el.getAttribute?.("aria-label") || "").replace(/\s+/g, " ").trim();
            if (_isMeaningfulMuseName(txt)) return txt;
          }
        }
      }
      // 2) 回退：解析网页标题（严格过滤 "Muse" / "New Thread" 等通用词）
      const title = String(document.title || "")
        .replace(/^📍+\s*/, "")
        .replace(/^\[[^\]]+\]\s*/, "")
        .trim();
      const parts = title.split(/\s*[—\-|]\s*/).map((p) => p.trim()).filter(Boolean);
      if (parts.length >= 2) {
        const tail = parts[parts.length - 1];
        if (_isMeaningfulMuseName(tail)) return tail;
        const head = parts[0];
        if (_isMeaningfulMuseName(head)) return head;
        return "";
      }
      if (_isMeaningfulMuseName(title)) return title;
    } catch (_) {}
    return "";
  }

  const MUSE_QUOTA_TEXT_RE = /你已达到(?:最近|过去)?\s*(?:7\s*天|七天|每周|本周|每日).*(?:上限|限额)|(?:最近|过去)\s*(?:7\s*天|七天).*(?:上限|限额|用完|耗尽)|(?:7\s*天|七天)(?:的|内)?(?:视频|生成|使用)?(?:上限|限额|次数).*(?:达到|用完|耗尽|满)|(?:每周|本周|每日)(?:视频|生成|使用)?(?:数量)?(?:上限|限额)|视频(?:生成)?(?:次数|数量)?(?:已)?(?:达|达到)(?:到)?上限|使用上限已达到|quota\s*(?:reached|exceeded)|weekly\s*(?:video\s*)?(?:generation\s*)?limit|daily\s*(?:video\s*)?(?:generation\s*)?quota|video\s*generation\s*limit|(?:past|last)\s*7\s*days?.*(?:limit|quota)|7[- ]day\s*(?:video\s*|usage\s*)?limit|reached\s*(?:your\s*)?(?:the\s*)?(?:7[- ]day|weekly|daily|usage|video).*limit/i;
  const MUSE_WEEKLY_HINT_RE = /7\s*天|七天|每周|本周|weekly|7[- ]day|7\s*days/i;

  function detectMusePageQuotaExhausted() {
    if (typeof document === "undefined") return null;
    try {
      const selectors = [
        '[role="dialog"]',
        '[role="alertdialog"]',
        '[role="alert"]',
        '[role="status"]',
        'button[data-pel-click="text_with_button_click"]'
      ];
      const candidates = [];
      for (const sel of selectors) {
        for (const el of document.querySelectorAll(sel)) {
          if (el.closest("#muse-panel-root")) continue;
          const node = el.tagName === "BUTTON" ? (el.closest('[data-message-role], section, article, div') || el) : el;
          candidates.push(node);
        }
      }
      const bubbles = getAssistantBubbles();
      if (bubbles.length) candidates.push(bubbles[bubbles.length - 1]);
      for (const node of candidates) {
        if (!node || node.closest?.("#muse-panel-root")) continue;
        const txt = String(node.innerText || node.textContent || "").replace(/\s+/g, " ").trim();
        if (!txt || txt.length > 800) continue;
        const hasUpgradeBtn = !!node.querySelector?.('button[data-pel-click="text_with_button_click"]');
        if (MUSE_QUOTA_TEXT_RE.test(txt) || (hasUpgradeBtn && /上限|升级|limit|upgrade|quota/i.test(txt))) {
          const parsedMs = parseResetAtToEpochMs(txt);
          const defaultDurMs = MUSE_WEEKLY_HINT_RE.test(txt) ? (7 * 24 * 3600 * 1000) : (24 * 3600 * 1000);
          return {
            exhausted: true,
            reason: txt.slice(0, 140),
            resetAtMs: parsedMs > Date.now() ? parsedMs : (Date.now() + defaultDurMs),
            isWeekly: MUSE_WEEKLY_HINT_RE.test(txt)
          };
        }
      }
    } catch (_) {}
    return null;
  }

  function readMuseAccountInfo() {
    const login = detectMuseLoginState();
    let cooling = isLocalCooldownActive();
    if (!cooling && login.loggedIn !== false) {
      const pageQ = detectMusePageQuotaExhausted();
      if (pageQ && pageQ.exhausted) {
        saveCooldownState(pageQ.resetAtMs, pageQ.reason);
        cooling = true;
      }
    }
    const agentName = readMuseAgentName();
    let quotaText = "🟢 Muse 就绪";
    if (login.loggedIn === false) {
      quotaText = "🔒 未登录 Muse";
    } else if (cooling) {
      const dt = new Date(state.cooldownUntil);
      const mm = String(dt.getMonth() + 1).padStart(2, "0");
      const dd = String(dt.getDate()).padStart(2, "0");
      const hh = String(dt.getHours()).padStart(2, "0");
      const mi = String(dt.getMinutes()).padStart(2, "0");
      quotaText = `❄️ 冷却至 ${mm}-${dd} ${hh}:${mi}`;
    } else if (state.isRunning) {
      quotaText = `🎬 ${liveStatusText}`;
    }
    return {
      account_name: agentName,
      muse_detected_name: agentName,
      logged_in: login.loggedIn,
      login_reason: login.reason || "",
      muse_cooldown: cooling,
      muse_cooldown_until: cooling ? Math.floor(state.cooldownUntil / 1000) : 0,
      muse_cooldown_reason: cooling ? state.cooldownReason : "",
      free_quota_available: login.loggedIn === false ? false : !cooling,
      quota_text: quotaText
    };
  }

  function isCleanNewThreadPage() {
    const p = String(location.pathname || "").toLowerCase();
    const noMsgs = getAssistantBubbles().length === 0 && getUserBubbles().length === 0 && getChatVideoCards().length === 0;
    return p.includes("/thread/new") && noMsgs;
  }

  async function waitForComposerReady(timeoutMs = 30000, { needFileInput = false, onProgress = null } = {}) {
    const start = Date.now();
    let lastReportAt = 0;
    let reActivated5s = false;
    let reActivated15s = false;
    while (Date.now() - start < timeoutMs) {
      if (isStopRequested) return { ok: false, stopped: true, hasTextarea: false, hasFileInput: false };
      const login = detectMuseLoginState();
      if (login.loggedIn === false) {
        return { ok: false, notLoggedIn: true, reason: login.reason || "", hasTextarea: false, hasFileInput: false };
      }
      const hasTa = !!getComposerTextarea();
      const hasFile = !!getComposerFileInput();
      if (hasTa && (!needFileInput || hasFile)) {
        return { ok: true, hasTextarea: true, hasFileInput: hasFile };
      }
      const elapsedSec = Math.round((Date.now() - start) / 1000);
      if (!reActivated5s && elapsedSec >= 5) {
        reActivated5s = true;
        await activateMuseWindow("等待 Muse 页面与输入框就绪补激活(5s)", { force: true });
      } else if (!reActivated15s && elapsedSec >= 15) {
        reActivated15s = true;
        await activateMuseWindow("等待 Muse 页面与输入框就绪补激活(15s)", { force: true });
      }
      if (elapsedSec >= 6 && Date.now() - lastReportAt >= 8000) {
        lastReportAt = Date.now();
        const hint = hasTa && needFileInput && !hasFile
          ? `输入框已见，等待文件上传控件挂载 (${elapsedSec}s)...`
          : `等待 Muse 页面与输入框就绪 (${elapsedSec}s)...`;
        try { onProgress?.(hint); } catch (_) {}
      }
      await delay(350);
    }
    const finalLogin = detectMuseLoginState();
    if (finalLogin.loggedIn === false) {
      return { ok: false, notLoggedIn: true, reason: finalLogin.reason || "", hasTextarea: false, hasFileInput: false };
    }
    const hasTa = !!getComposerTextarea();
    const hasFile = !!getComposerFileInput();
    return { ok: hasTa && (!needFileInput || hasFile), hasTextarea: hasTa, hasFileInput: hasFile };
  }

  function readPersistedLaunchPid() {
    try {
      const hm = String(location.hash || "").match(/fc_pid=([A-Za-z0-9_-]+)/);
      if (hm && hm[1]) {
        try { sessionStorage.setItem(LAUNCH_PID_KEY, hm[1]); } catch (_) {}
        return hm[1];
      }
      return String(sessionStorage.getItem(LAUNCH_PID_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function navigateToNewThread(forceReload = false) {
    const pid = readPersistedLaunchPid();
    const targetUrl = pid ? `${MUSE_NEW_THREAD_URL}#fc_pid=${encodeURIComponent(pid)}` : MUSE_NEW_THREAD_URL;
    const onNewThread = String(location.pathname || "").toLowerCase().includes("/thread/new");
    if (forceReload && onNewThread) {
      try {
        if (pid && !String(location.hash || "").includes("fc_pid=")) {
          location.hash = `fc_pid=${encodeURIComponent(pid)}`;
        }
        window.location.reload();
        return;
      } catch (_) {}
    }
    try {
      window.location.assign(targetUrl);
    } catch (_) {
      window.location.href = targetUrl;
    }
  }

  // ----------------------------------------------------
  // 4. 多图按序上传（不设 5 张上限！优先 DataTransfer 无黄条，失败自动回退 CDP）
  // ----------------------------------------------------
  function extractOrderedImagePaths(task) {
    const out = [];
    const seen = new Set();
    const pushPath = (raw) => {
      const s = String(raw || "").trim();
      if (!s || seen.has(s)) return;
      seen.add(s);
      out.push(s);
    };
    if (Array.isArray(task.reference_images)) {
      for (const item of task.reference_images) {
        pushPath(typeof item === "string" ? item : (item?.local_image_path || item?.path || item?.local_path || ""));
      }
    }
    if (Array.isArray(task.images)) {
      for (const item of task.images) {
        pushPath(typeof item === "string" ? item : (item?.local_image_path || item?.path || item?.local_path || ""));
      }
    }
    if (!out.length && task.local_image_path) {
      pushPath(task.local_image_path);
    }
    if (task.end_local_image_path) {
      pushPath(task.end_local_image_path);
    }
    return out;
  }

  function dataUrlToFile(dataUrl, fileName) {
    const parts = String(dataUrl || "").split(",");
    if (parts.length < 2) throw new Error("无效图片 DataURL");
    const mimeMatch = parts[0].match(/data:([^;]+);/i);
    const mime = mimeMatch ? mimeMatch[1] : "image/png";
    const binStr = atob(parts[1]);
    const len = binStr.length;
    const u8 = new Uint8Array(len);
    for (let i = 0; i < len; i++) u8[i] = binStr.charCodeAt(i);
    const cleanName = String(fileName || "ref.png").replace(/[\\/:*?"<>|]+/g, "_");
    return new File([u8], cleanName, { type: mime, lastModified: Date.now() });
  }

  function basenameFromPath(p) {
    const s = String(p || "").replace(/\\/g, "/");
    const segs = s.split("/");
    return segs[segs.length - 1] || "ref.png";
  }

  function countAttachedPreviews() {
    const btns = document.querySelectorAll('button[data-pel-click="chat_remove_attachment_click"]');
    return btns.length;
  }

  async function clearExistingAttachments() {
    for (let guard = 0; guard < 40; guard++) {
      const btn = document.querySelector('button[data-pel-click="chat_remove_attachment_click"]');
      if (!btn) break;
      try { btn.click(); } catch (_) {}
      await delay(140);
    }
  }

  function clearComposerTextarea() {
    try {
      const ta = getComposerTextarea();
      if (!ta) return;
      const nativeSetter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
      if (nativeSetter) nativeSetter.call(ta, "");
      else ta.value = "";
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      ta.dispatchEvent(new Event("change", { bubbles: true }));
    } catch (_) {}
  }

  async function readSingleLocalImageAsDataUrl(filePath) {
    const fname = basenameFromPath(filePath);
    let lastErr = "";

    // 通道 1：优先经桌面端回环二进制 HTTP 读取（绕开 WebSocket 大 JSON）
    if (desktopMediaHttpUrl && desktopMediaToken) {
      try {
        const httpResp = await sendToExtension("fetchDesktopLocalImage", {
          mediaHttpUrl: desktopMediaHttpUrl,
          mediaToken: desktopMediaToken,
          path: filePath
        });
        if (httpResp && httpResp.ok && httpResp.dataUrl) {
          return { dataUrl: httpResp.dataUrl, name: httpResp.name || fname };
        }
        lastErr = String(httpResp?.error || lastErr || "HTTP 读取返回空");
      } catch (e) {
        lastErr = String(e?.message || e);
      }
    }

    // 通道 2：经桌面端 WS 读取（最多 2 次重试）
    if (typeof desktopLocalImageReader === "function") {
      for (let attempt = 1; attempt <= 2; attempt++) {
        if (isStopRequested) throw new Error("任务已停止");
        if (!isDesktopConnected()) {
          await waitForDesktopBridge(6000);
        }
        if (isDesktopConnected()) {
          try {
            const resp = await desktopLocalImageReader(filePath);
            if (resp && resp.success && (resp.data_url || resp.data)) {
              const mime = resp.mime || "image/png";
              const durl = resp.data_url || (String(resp.data).startsWith("data:") ? resp.data : `data:${mime};base64,${resp.data}`);
              return { dataUrl: durl, name: resp.filename || fname };
            }
            lastErr = String(resp?.error || "桌面端返回空图片数据");
          } catch (e) {
            lastErr = String(e?.message || e);
          }
        } else {
          lastErr = "桌面端 WS 暂未连接";
        }
        if (attempt < 2) {
          await delay(attempt * 1200);
        }
      }
    }

    // 通道 3：回退扩展 background readLocalImage（最多 2 次重试）
    for (let attempt = 1; attempt <= 2; attempt++) {
      if (isStopRequested) throw new Error("任务已停止");
      try {
        const extResp = await sendToExtension("readLocalImage", { path: filePath });
        if (extResp && (extResp.dataUrl || extResp.data_url)) {
          return { dataUrl: extResp.dataUrl || extResp.data_url, name: extResp.filename || fname };
        }
        lastErr = String(extResp?.error || lastErr || "扩展读取返回空");
      } catch (e) {
        lastErr = String(e?.message || e);
      }
      if (attempt < 2) await delay(1500);
    }

    throw new Error(`无法读取本地参考图 ${fname}${lastErr ? ` (${lastErr})` : ""}`);
  }

  function inspectAttachmentUploadState() {
    const removeBtns = Array.from(document.querySelectorAll('button[data-pel-click="chat_remove_attachment_click"]'))
      .filter((b) => !b.closest("#muse-panel-root"));
    const count = removeBtns.length;
    let loadingCount = 0;
    let errorCount = 0;

    for (const btn of removeBtns) {
      // 向上最多查找 3 层定位单张附件缩略图容器（避免越界到整个 composer 表单）
      let card = btn.parentElement;
      for (let depth = 0; depth < 2 && card && card.parentElement; depth++) {
        const parentRemoveCount = card.parentElement.querySelectorAll('button[data-pel-click="chat_remove_attachment_click"]').length;
        if (parentRemoveCount === 1 && !card.parentElement.querySelector("textarea")) {
          card = card.parentElement;
        } else {
          break;
        }
      }
      if (!card) continue;

      const cardText = String(card.innerText || card.textContent || "").trim();
      if (/上传失败|加载失败|upload failed|failed to upload|retry|重试/i.test(cardText)) {
        errorCount++;
        continue;
      }

      const hasSpinner = !!card.querySelector(
        '[role="progressbar"], [aria-busy="true"], [data-uploading="true"], [data-status="uploading"], ' +
        '[class*="animate-spin"], [class*="animate-pulse"], [class*="spinner"], [class*="loading"], [class*="progress"]'
      );
      const imgs = Array.from(card.querySelectorAll("img"));
      const hasUnloadedImg = imgs.some((img) => !img.complete || img.naturalWidth === 0);
      let isDimmed = false;
      try {
        for (const img of imgs) {
          const op = parseFloat(window.getComputedStyle(img).opacity || "1");
          if (!isNaN(op) && op < 0.75) {
            isDimmed = true;
            break;
          }
        }
      } catch (_) {}

      if (hasSpinner || hasUnloadedImg || isDimmed) {
        loadingCount++;
      }
    }

    return { count, loadingCount, errorCount };
  }

  async function waitForAttachmentCount(expectedCount, timeoutMs = 45000, onProgress = null) {
    const start = Date.now();
    let lastReportAt = 0;
    while (Date.now() - start < timeoutMs) {
      if (isStopRequested) return false;
      const cur = countAttachedPreviews();
      if (cur >= expectedCount) {
        await delay(450);
        return true;
      }
      const elapsedSec = Math.round((Date.now() - start) / 1000);
      if (elapsedSec >= 6 && Date.now() - lastReportAt >= 8000) {
        lastReportAt = Date.now();
        const msg = `等待附件缩略图挂载 (${cur}/${expectedCount}，已等待 ${elapsedSec}s)...`;
        pushLog(`⏳ ${msg}`);
        try { onProgress?.(msg); } catch (_) {}
      }
      await delay(300);
    }
    return countAttachedPreviews() >= expectedCount;
  }

  async function waitForAttachmentsUploadSettled(expectedCount, maxWaitMs = 90000, onProgress = null) {
    const start = Date.now();
    let stableTicks = 0;
    let lastReportAt = 0;
    let lastAwakeAt = 0;

    while (Date.now() - start < maxWaitMs) {
      if (isStopRequested) return { ok: false, reason: "任务已停止" };
      const st = inspectAttachmentUploadState();
      if (st.errorCount > 0) {
        return { ok: false, uploadError: true, reason: `检测到 ${st.errorCount} 张参考图上传失败` };
      }
      if (st.count >= expectedCount && st.loadingCount === 0) {
        stableTicks++;
        // 连续 2 次（约 1.2 秒）确认无上传转圈且预览图加载完成，避免闪态误判
        if (stableTicks >= 2) {
          return { ok: true, count: st.count };
        }
      } else {
        stableTicks = 0;
      }

      const now = Date.now();
      const elapsedSec = Math.round((now - start) / 1000);
      if (elapsedSec >= 5 && now - lastReportAt >= 8000) {
        lastReportAt = now;
        const msg = `弱网等待参考图云端上传就绪（已挂载 ${st.count}/${expectedCount}，上传中 ${st.loadingCount}，已等待 ${elapsedSec}s）...`;
        pushLog(`⏳ ${msg}`);
        try { onProgress?.(msg); } catch (_) {}
      }
      if (now - lastAwakeAt >= 25000) {
        lastAwakeAt = now;
        sendToExtension("keepTabAwake", {}).catch(() => {});
      }
      await delay(600);
    }

    const finalSt = inspectAttachmentUploadState();
    if (finalSt.errorCount > 0) {
      return { ok: false, uploadError: true, reason: `参考图云端上传失败 (${finalSt.errorCount} 张异常)` };
    }
    if (finalSt.count >= expectedCount && finalSt.loadingCount === 0) {
      return { ok: true, count: finalSt.count };
    }
    return {
      ok: false,
      reason: `等待参考图上传超时（已挂载 ${finalSt.count}/${expectedCount}，仍有 ${finalSt.loadingCount} 张上传中）`
    };
  }

  async function uploadMuseImagesInOrder(imagePaths, { onProgress = null } = {}) {
    if (!imagePaths || !imagePaths.length) return { ok: true, count: 0 };

    const fileInput = getComposerFileInput();
    if (!fileInput) {
      return { ok: false, error: "未找到 Muse 文件上传控件 input[type=file]" };
    }

    pushLog(`🖼️ 正在按序上传 ${imagePaths.length} 张参考图...`);
    try { onProgress?.(`正在通过零拷贝通道上传 ${imagePaths.length} 张参考图...`); } catch (_) {}

    const settleTimeoutMs = Math.min(180000, Math.max(60000, imagePaths.length * 15000));

    // 通道 1（默认零拷贝高速通道）：CDP nativeFileInputUpload 直接传入本地路径，彻底免除 Base64 与 WS 拥堵
    const MAX_CDP_ATTEMPTS = 2;
    let lastCdpErr = "参考图上传失败";
    for (let attempt = 1; attempt <= MAX_CDP_ATTEMPTS; attempt++) {
      if (isStopRequested) return { ok: false, error: "任务已停止" };
      try {
        await activateMuseWindow(attempt === 1 ? "上传参考图前激活" : `第 ${attempt} 次重传参考图前激活`, { force: false });
        await clearExistingAttachments();
        await delay(250);
        const inp = getComposerFileInput();
        if (!inp) throw new Error("未找到 input[type=file]");
        inp.setAttribute("data-flowcue-upload-target", "1");
        try { onProgress?.(`正在通过零拷贝原生通道上传 ${imagePaths.length} 张参考图 (第 ${attempt}/${MAX_CDP_ATTEMPTS} 次)...`); } catch (_) {}
        const resp = await sendToExtension("nativeFileInputUpload", {
          paths: imagePaths,
          selector: "input[data-flowcue-upload-target='1'], input[type='file'][multiple], input[type='file']",
          force: true
        });
        if (resp && resp.error) {
          throw new Error(`CDP 上传失败: ${resp.error}`);
        }
        const mountTimeoutMs = Math.min(150000, Math.max(60000, imagePaths.length * 12000));
        const mounted = await waitForAttachmentCount(imagePaths.length, mountTimeoutMs, onProgress);
        if (!mounted) {
          throw new Error(`上传超时：已挂载 ${countAttachedPreviews()}/${imagePaths.length} 张`);
        }
        const settled = await waitForAttachmentsUploadSettled(imagePaths.length, settleTimeoutMs, onProgress);
        if (!settled.ok) {
          throw new Error(settled.reason || "原生通道上传未就绪");
        }
        pushLog(`✅ ${imagePaths.length} 张参考图已通过零拷贝原生通道按序上传就绪`);
        return { ok: true, count: imagePaths.length };
      } catch (cdpErr) {
        lastCdpErr = String(cdpErr?.message || cdpErr);
        pushLog(`⚠️ 原生通道第 ${attempt}/${MAX_CDP_ATTEMPTS} 次上传未完成: ${lastCdpErr}`, "warn");
        if (attempt < MAX_CDP_ATTEMPTS) {
          await delay(2500);
        }
      }
    }

    pushLog(`⚠️ 原生通道未就绪，自动切换二进制 HTTP + DataTransfer 兜底上传...`, "warn");

    // 通道 2（兜底）：优先通过回环二进制 HTTP 读取本地图片再走 DataTransfer 按序分批注入
    let loadedFiles = null;
    try {
      const files = [];
      for (let i = 0; i < imagePaths.length; i++) {
        if (isStopRequested) return { ok: false, error: "任务已停止" };
        const loaded = await readSingleLocalImageAsDataUrl(imagePaths[i]);
        const fName = loaded.name || `image_${i + 1}.png`;
        files.push(dataUrlToFile(loaded.dataUrl, fName));
      }
      loadedFiles = files;
    } catch (readErr) {
      return { ok: false, error: `图片上传异常: ${lastCdpErr}; 兜底读图失败: ${readErr?.message || readErr}` };
    }

    const MAX_DT_ATTEMPTS = 2;
    let lastDtErr = lastCdpErr;
    for (let attempt = 1; attempt <= MAX_DT_ATTEMPTS; attempt++) {
      if (isStopRequested) return { ok: false, error: "任务已停止" };
      try {
        await activateMuseWindow(`兜底重传参考图前激活 (${attempt}/${MAX_DT_ATTEMPTS})`, { force: false });
        await clearExistingAttachments();
        await delay(300);
        const BATCH_SIZE = 10;
        let expectedTotal = 0;
        for (let off = 0; off < loadedFiles.length; off += BATCH_SIZE) {
          const slice = loadedFiles.slice(off, off + BATCH_SIZE);
          const dt = new DataTransfer();
          for (const f of slice) dt.items.add(f);
          const inp = getComposerFileInput();
          if (!inp) throw new Error("上传中途丢失 input[type=file]");
          try {
            const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "files");
            if (desc && desc.set) desc.set.call(inp, dt.files);
            else inp.files = dt.files;
          } catch (_) {
            inp.files = dt.files;
          }
          inp.dispatchEvent(new Event("input", { bubbles: true }));
          inp.dispatchEvent(new Event("change", { bubbles: true }));
          expectedTotal += slice.length;

          const mountTimeoutMs = Math.min(120000, Math.max(45000, expectedTotal * 10000));
          const mounted = await waitForAttachmentCount(expectedTotal, mountTimeoutMs, onProgress);
          if (!mounted) {
            throw new Error(`附件缩略图仅挂载 ${countAttachedPreviews()}/${expectedTotal} 张`);
          }
        }
        const settled = await waitForAttachmentsUploadSettled(loadedFiles.length, settleTimeoutMs, onProgress);
        if (!settled.ok) {
          throw new Error(settled.reason || "参考图云端上传未就绪");
        }
        pushLog(`✅ ${loadedFiles.length} 张参考图已通过兜底通道按序上传就绪`);
        return { ok: true, count: loadedFiles.length };
      } catch (dtErr) {
        lastDtErr = String(dtErr?.message || dtErr);
        pushLog(`⚠️ DataTransfer 第 ${attempt}/${MAX_DT_ATTEMPTS} 次上传未完成: ${lastDtErr}`, "warn");
        if (attempt < MAX_DT_ATTEMPTS) {
          await delay(3000);
        }
      }
    }
    return { ok: false, error: `图片上传异常: ${lastDtErr}` };
  }

  // ----------------------------------------------------
  // 5. 智能体控制外壳（强制结构化状态信标）+ 输入与发送
  // ----------------------------------------------------
  function buildMuseWrappedPrompt(task, uploadedCount) {
    const rawPrompt = String(task.prompt || task.text || "").trim();
    if (!rawPrompt) return "";
    if (!settings.enableControlWrapper || rawPrompt.includes("[FLOWCUE_STATUS:")) {
      return rawPrompt;
    }

    const dur = Math.max(4, Math.min(30, Number(task.duration || settings.defaultDuration || 10)));
    const ratio = String(task.aspect_ratio || settings.defaultAspectRatio || "9:16").trim() || "9:16";
    const isAssetDirect = String(task.input_source || "").toLowerCase() === "assets";
    const isTalkingHead = !!(task.is_talking_head || task.task_kind === "talking_head");

    const refLine = uploadedCount > 0
      ? `严格按顺序使用刚才上传的 ${uploadedCount} 张参考图（依次对应 @image1..@image${uploadedCount}）`
      : "按下方提示词直接生成";
    const greenLine = isAssetDirect
      ? "，自动忽略参考图中的纯绿色背景并自然融入实景光影，严禁将四宫格拆画或克隆多个分身"
      : "";
    const thLine = isTalkingHead
      ? "，保持画面人物居中正对镜头口播自然连贯、唇形与语音精准同步、一镜到底不切换场景"
      : "";

    const orientWord = ratio === "16:9" ? "横屏" : (ratio === "1:1" ? "方屏" : "竖屏");

    return (
      "【系统执行指令（严禁把本区块任何文字写入视频画面、字幕或台词）】\n" +
      `1. 请立即调用你的视频生成工具，${refLine}${greenLine}${thLine}，生成 1 条 ${ratio} ${orientWord}、时长 ${dur} 秒的高清真人实拍视频，无字幕、画面干净无杂乱贴纸与角标、无背景音乐。\n` +
      "2. 直接执行生成，不要向我反问或二次确认，也不要改写正文台词与细节。\n" +
      "3. 任务结束后，你必须在回复的最后一行严格按以下格式之一输出状态标记（仅输出唯一匹配的一行）：\n" +
      "   - 成功生成视频：[FLOWCUE_STATUS:OK]\n" +
      "   - 账号无额度/次数用完：[FLOWCUE_STATUS:QUOTA_EXHAUSTED | RESET_AT:具体恢复时间或未知]\n" +
      "   - 触发内容审核拦截：[FLOWCUE_STATUS:MODERATION_BLOCKED | REASON:具体原因]\n" +
      "   - 工具临时报错：[FLOWCUE_STATUS:RETRYABLE_ERROR | REASON:具体原因]\n" +
      "   - 账号受限或未绑定：[FLOWCUE_STATUS:ACCOUNT_RESTRICTED | REASON:具体原因]\n\n" +
      "【视频生成提示词】\n" +
      rawPrompt
    );
  }

  function isSendButtonTrulyEnabled(btn) {
    if (!btn || !btn.isConnected || !(isVisible(btn) || isDomNotHidden(btn))) return false;
    if (btn.disabled) return false;
    if (btn.getAttribute("aria-disabled") === "true" || btn.getAttribute("data-disabled") === "true") return false;
    try {
      const st = window.getComputedStyle(btn);
      if (st.pointerEvents === "none") return false;
    } catch (_) {}
    return true;
  }

  function injectTextareaValue(ta, text) {
    ta.focus();
    const nativeSetter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
    if (nativeSetter) nativeSetter.call(ta, text);
    else ta.value = text;
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    ta.dispatchEvent(new Event("change", { bubbles: true }));
  }

  async function fillComposerAndSend(text, { expectedAttachments = 0, onProgress = null } = {}) {
    const taInit = getComposerTextarea();
    if (!taInit) return { ok: false, error: "未找到 Muse 消息输入框" };

    const baselineUserCount = getUserBubbles().length;
    const baselineAssistantCount = getAssistantBubbles().length;
    const baselinePath = String(location.pathname || "").toLowerCase();

    const checkMessageActuallySent = (allowComposerCleared = false) => {
      if (getUserBubbles().length > baselineUserCount) {
        return { sent: true, via: "user_bubble" };
      }
      const curPath = String(location.pathname || "").toLowerCase();
      if (baselinePath.includes("/thread/new") && curPath && !curPath.includes("/thread/new")) {
        return { sent: true, via: "url_changed" };
      }
      if (getStopButton()) {
        return { sent: true, via: "stop_button" };
      }
      if (getAssistantBubbles().length > baselineAssistantCount) {
        return { sent: true, via: "assistant_bubble" };
      }
      if (allowComposerCleared) {
        const curTa = getComposerTextarea();
        const curVal = String(curTa?.value || "").trim();
        if (curTa && curVal.length === 0 && countAttachedPreviews() === 0) {
          return { sent: true, via: "composer_cleared" };
        }
      }
      return { sent: false, via: "" };
    };

    injectTextareaValue(taInit, text);
    await delay(500);

    // 阶段 A：弱网耐心等待参考图云端上传完毕 & 发送按钮真正可点击（最长 3.5 分钟）
    const maxWaitSendReadyMs = Math.min(210000, Math.max(90000, Number(expectedAttachments || 0) * 20000));
    const waitStart = Date.now();
    let lastWaitLogAt = 0;
    let lastAwakeAt = 0;
    let enabledConsecutive = 0;

    while (Date.now() - waitStart < maxWaitSendReadyMs) {
      if (isStopRequested) return { ok: false, error: "任务已停止" };
      const loginNow = detectMuseLoginState();
      if (loginNow.loggedIn === false) {
        return { ok: false, notLoggedIn: true, error: loginNow.reason || "Muse 登录已失效" };
      }
      const attSt = expectedAttachments > 0 ? inspectAttachmentUploadState() : { count: 0, loadingCount: 0, errorCount: 0 };
      if (attSt.errorCount > 0) {
        return { ok: false, uploadError: true, error: `检测到 ${attSt.errorCount} 张参考图云端上传失败` };
      }
      const btn = getSendButton();
      const btnReady = isSendButtonTrulyEnabled(btn);
      const attachmentsReady = expectedAttachments <= 0 || (attSt.count >= expectedAttachments && attSt.loadingCount === 0);

      if (btnReady && attachmentsReady) {
        enabledConsecutive++;
        // 连续 2 次（约 900ms）确认按钮稳定可点且附件已全部落云，避免最后一张图刚完瞬间 React 吃点击
        if (enabledConsecutive >= 2) break;
      } else {
        enabledConsecutive = 0;
      }

      const now = Date.now();
      const elapsedSec = Math.round((now - waitStart) / 1000);
      if (elapsedSec >= 4 && now - lastWaitLogAt >= 8000) {
        lastWaitLogAt = now;
        const waitMsg = expectedAttachments > 0
          ? `弱网等待参考图云端上传完毕、发送按钮亮起（已等待 ${elapsedSec}s）...`
          : `等待 Muse 发送按钮就绪（已等待 ${elapsedSec}s）...`;
        pushLog(`⏳ ${waitMsg}`);
        try { onProgress?.(waitMsg); } catch (_) {}
      }
      if (now - lastAwakeAt >= 25000) {
        lastAwakeAt = now;
        sendToExtension("keepTabAwake", {}).catch(() => {});
      }
      await delay(450);
    }

    // 阶段 B：点击发送 + 严格校验消息确实已发出（最多 5 次尝试，递增退避，绝不假成功！）
    const MAX_SEND_ATTEMPTS = 5;
    const BACKOFF_MS = [3000, 5000, 8000, 10000, 10000];

    for (let attempt = 1; attempt <= MAX_SEND_ATTEMPTS; attempt++) {
      if (isStopRequested) return { ok: false, error: "任务已停止" };

      // 防止上一次慢响应刚好生效导致重复发送
      const preCheck = checkMessageActuallySent(attempt > 1);
      if (preCheck.sent) {
        pushLog(`✅ 指令已确认发出（${preCheck.via}）`);
        return { ok: true, via: preCheck.via };
      }

      // 确保输入框内容仍在（避免异常清空却未发送）
      const ta = getComposerTextarea();
      if (!ta) return { ok: false, error: "发送前丢失 Muse 消息输入框" };
      if (String(ta.value || "").trim().length === 0) {
        injectTextareaValue(ta, text);
        await delay(500);
      }

      // 若发送按钮因网速波动暂时变灰，额外最多再等 30 秒让它亮起
      let sendBtn = getSendButton();
      if (!isSendButtonTrulyEnabled(sendBtn)) {
        const reWaitStart = Date.now();
        while (Date.now() - reWaitStart < 30000) {
          if (isStopRequested) return { ok: false, error: "任务已停止" };
          const midCheck = checkMessageActuallySent(attempt > 1);
          if (midCheck.sent) {
            pushLog(`✅ 指令已确认发出（${midCheck.via}）`);
            return { ok: true, via: midCheck.via };
          }
          sendBtn = getSendButton();
          if (isSendButtonTrulyEnabled(sendBtn)) break;
          await delay(500);
        }
      }

      // 触发发送动作前先激活当前窗口，防止后台页点击/Enter 被浏览器限流吃掉
      await activateMuseWindow(attempt === 1 ? "发送指令前激活" : `第 ${attempt} 次重试发送前激活`, { force: attempt >= 2 });

      // 触发发送动作（逐次升级触发方式，兼容普通点击、React 指针事件与硬件级点击）
      sendBtn = getSendButton();
      if (sendBtn && isSendButtonTrulyEnabled(sendBtn)) {
        try { sendBtn.scrollIntoView({ behavior: "instant", block: "center" }); } catch (_) {}
        try { sendBtn.click(); } catch (_) {}
        if (attempt >= 2) {
          try {
            sendBtn.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerId: 1 }));
            sendBtn.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
            sendBtn.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
            sendBtn.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
          } catch (_) {}
        }
        if (attempt >= 3) {
          try {
            const rect = sendBtn.getBoundingClientRect();
            if (rect.width > 0 && rect.height > 0) {
              await sendToExtension("nativeClick", {
                x: Math.round(rect.left + rect.width / 2),
                y: Math.round(rect.top + rect.height / 2)
              });
            }
          } catch (_) {}
        }
      }

      // 尝试 Enter 键作为补充（仅在按钮不可用或第 2+ 次尝试仍未触发时）
      if (!sendBtn || !isSendButtonTrulyEnabled(sendBtn) || attempt >= 2) {
        const preEnterCheck = checkMessageActuallySent(true);
        if (preEnterCheck.sent) {
          pushLog(`✅ 指令已确认发出（${preEnterCheck.via}，第 ${attempt} 次尝试）`);
          return { ok: true, via: preEnterCheck.via };
        }
        try {
          ta.focus();
          ta.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
          ta.dispatchEvent(new KeyboardEvent("keypress", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
          ta.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
        } catch (_) {}
      }

      // 校验 4.5 秒内是否真的发出消息（聊天区出现用户气泡 / URL 脱离 /thread/new / 出现停止按钮 / 输入框与附件同时清空）
      const verifyStart = Date.now();
      while (Date.now() - verifyStart < 4500) {
        if (isStopRequested) return { ok: false, error: "任务已停止" };
        const chk = checkMessageActuallySent(true);
        if (chk.sent) {
          pushLog(`✅ 指令已确认发出（${chk.via}，第 ${attempt}/${MAX_SEND_ATTEMPTS} 次尝试）`);
          return { ok: true, via: chk.via };
        }
        await delay(250);
      }

      if (attempt < MAX_SEND_ATTEMPTS) {
        const waitMs = BACKOFF_MS[Math.min(attempt - 1, BACKOFF_MS.length - 1)];
        const retryMsg = `第 ${attempt}/${MAX_SEND_ATTEMPTS} 次点击发送未生效（参考图可能仍在云端上传中），等待 ${Math.round(waitMs / 1000)}s 后重试发送...`;
        pushLog(`⏳ ${retryMsg}`, "warn");
        try { onProgress?.(retryMsg); } catch (_) {}

        // 退避等待期间继续轮询，防止上一次弱网慢提交迟到生效后被误重发
        const backoffStart = Date.now();
        while (Date.now() - backoffStart < waitMs) {
          if (isStopRequested) return { ok: false, error: "任务已停止" };
          const lateCheck = checkMessageActuallySent(true);
          if (lateCheck.sent) {
            pushLog(`✅ 指令已延迟确认发出（${lateCheck.via}，第 ${attempt} 次尝试）`);
            return { ok: true, via: lateCheck.via };
          }
          await delay(400);
        }
      }
    }

    return {
      ok: false,
      error: `连续 ${MAX_SEND_ATTEMPTS} 次尝试发送均未生效（可能弱网图片上传未完成或页面无响应）`
    };
  }

  // ----------------------------------------------------
  // 6. 状态信标 + 原生升级卡片 + 动态栏三重解析引擎
  // ----------------------------------------------------
  function parseResetAtToEpochMs(rawText) {
    const s = String(rawText || "").trim();
    if (!s || /未知|unknown|未提供|稍后/i.test(s)) return 0;

    // 1. 相对小时/分钟: "23h50m", "14 hours 20 minutes", "6小时30分", "3天后"
    const mDays = s.match(/(\d+)\s*(?:天|days?|d)\b/i);
    if (mDays) return Date.now() + Number(mDays[1]) * 86400000;
    const mHm = s.match(/(\d+)\s*(?:小时|hours?|hrs?|h)\s*(?:(\d+)\s*(?:分钟?|mins?|minutes?|m))?/i);
    if (mHm) {
      const hrs = Number(mHm[1] || 0);
      const mins = Number(mHm[2] || 0);
      if (hrs > 0 || mins > 0) return Date.now() + (hrs * 60 + mins) * 60000;
    }

    // 2. 完整 ISO / YYYY-MM-DD HH:MM
    const mIso = s.match(/(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?/);
    if (mIso) {
      const dt = new Date(Number(mIso[1]), Number(mIso[2]) - 1, Number(mIso[3]), Number(mIso[4] || 9), Number(mIso[5] || 0), 0);
      if (!isNaN(dt.getTime()) && dt.getTime() > Date.now()) return dt.getTime();
    }

    // 3. 中文日期 "12月24日" / "12月24日 09:00"
    const mCn = s.match(/(\d{1,2})月(\d{1,2})日(?:\s*(\d{1,2}):(\d{2}))?/);
    if (mCn) {
      const now = new Date();
      let yr = now.getFullYear();
      const dt = new Date(yr, Number(mCn[1]) - 1, Number(mCn[2]), Number(mCn[3] || 9), Number(mCn[4] || 0), 0);
      if (dt.getTime() < Date.now() - 3600000) dt.setFullYear(yr + 1);
      if (!isNaN(dt.getTime())) return dt.getTime();
    }

    return 0;
  }

  function parseSentinelFromText(fullText) {
    const matches = [...String(fullText || "").matchAll(/\[FLOWCUE_STATUS\s*:\s*([A-Z_]+)(?:\s*\|\s*([^\]]+))?\]/gi)];
    if (!matches.length) return null;
    const last = matches[matches.length - 1];
    const code = String(last[1] || "").toUpperCase();
    const extra = String(last[2] || "").trim();
    let resetAtRaw = "";
    let reason = extra;
    const mReset = extra.match(/RESET_AT\s*:\s*([^|\]]+)/i);
    if (mReset) resetAtRaw = mReset[1].trim();
    const mReason = extra.match(/REASON\s*:\s*([^|\]]+)/i);
    if (mReason) reason = mReason[1].trim();
    return {
      code,
      reason,
      resetAtRaw,
      resetAtMs: parseResetAtToEpochMs(resetAtRaw)
    };
  }

  function inspectMuseReplySnapshot(baselineAssistantCount, baselineVideoCardCount, sentAtMs) {
    const login = detectMuseLoginState();
    if (login.loggedIn === false) {
      return { kind: "ACCOUNT_RESTRICTED", errorCode: "NOT_LOGGED_IN", reason: login.reason || "页面跳回登录页" };
    }

    const allBubbles = getAssistantBubbles();
    const newBubbles = allBubbles.slice(baselineAssistantCount);
    const combinedText = newBubbles.map((b) => String(b.innerText || b.textContent || "").trim()).join("\n");

    const allCards = getChatVideoCards();
    const newCards = allCards.slice(baselineVideoCardCount);

    // 1. 优先检查结构化状态信标
    const sentinel = parseSentinelFromText(combinedText);
    if (sentinel) {
      if (sentinel.code === "QUOTA_EXHAUSTED") {
        return {
          kind: "QUOTA_EXHAUSTED",
          errorCode: "QUOTA_EXHAUSTED",
          reason: sentinel.reason || "Muse 视频生成额度已用完",
          resetAtRaw: sentinel.resetAtRaw,
          resetAtMs: sentinel.resetAtMs
        };
      }
      if (sentinel.code === "MODERATION_BLOCKED") {
        return {
          kind: "MODERATION_BLOCKED",
          errorCode: "MODERATION_BLOCKED",
          reason: sentinel.reason || "触发 Muse 内容审核拦截"
        };
      }
      if (sentinel.code === "ACCOUNT_RESTRICTED") {
        return {
          kind: "ACCOUNT_RESTRICTED",
          errorCode: "ACCOUNT_RESTRICTED",
          reason: sentinel.reason || "Muse 账号受限或未绑定"
        };
      }
      if (sentinel.code === "RETRYABLE_ERROR") {
        return {
          kind: "RETRYABLE_ERROR",
          errorCode: "RETRYABLE_ERROR",
          reason: sentinel.reason || "Muse 视频生成工具临时报错"
        };
      }
      if (sentinel.code === "OK" && newCards.length > 0) {
        return { kind: "OK", videoCard: newCards[newCards.length - 1], replyText: combinedText };
      }
    }

    // 2. 原生内嵌升级卡片 & 全页 7 天/每周上限横幅弹窗兜底（覆盖气泡外 toast/modal/upgrade banner）
    for (const b of newBubbles) {
      const bTxt = String(b.innerText || "").trim();
      const hasUpgradeBtn = !!b.querySelector('button[data-pel-click="text_with_button_click"]');
      if (
        (hasUpgradeBtn && /上限|升级|limit|upgrade|quota/i.test(bTxt)) ||
        MUSE_QUOTA_TEXT_RE.test(bTxt) ||
        /你已达到每周视频生成数量上限|每周视频.*上限|每日视频.*上限|最近\s*7\s*天的视频上限已达到|daily quota reached|weekly video generation limit|video generation limit/i.test(bTxt)
      ) {
        const cleanTxt = bTxt.replace(/\s+/g, " ").slice(0, 140);
        const parsedMs = parseResetAtToEpochMs(bTxt);
        const defaultDurMs = MUSE_WEEKLY_HINT_RE.test(bTxt) ? (7 * 24 * 3600 * 1000) : (24 * 3600 * 1000);
        return {
          kind: "QUOTA_EXHAUSTED",
          errorCode: "QUOTA_EXHAUSTED",
          reason: cleanTxt,
          resetAtRaw: "",
          resetAtMs: parsedMs > Date.now() ? parsedMs : (Date.now() + defaultDurMs)
        };
      }
    }
    const globalQuotaHit = detectMusePageQuotaExhausted();
    if (globalQuotaHit && globalQuotaHit.exhausted) {
      return {
        kind: "QUOTA_EXHAUSTED",
        errorCode: "QUOTA_EXHAUSTED",
        reason: globalQuotaHit.reason,
        resetAtRaw: "",
        resetAtMs: globalQuotaHit.resetAtMs
      };
    }

    // 3. 审核拦截文本兜底（覆盖 Muse 官方文档两类拦截：提交时参考图被拒 / 生成后 Meta 内容安全检查拦截不可原样重试）
    if (newCards.length === 0) {
      const isRefImgRejected = /参考图.*(?:被拒|拒绝|不支持|违规|不合规|无法使用|未通过)|素材.*(?:被拒|违规|不合规|未通过)|reference\s*(?:image|material|asset)s?.*(?:rejected|blocked|not allowed|violat|unsafe|policy)/i.test(combinedText);
      const isContentPolicyBlocked = /违反.*(?:社区|内容|安全)政策|不符合.*(?:内容|安全)政策|安全检查未通过|触发.*(?:安全检查|安全机制|内容政策)|不可原样重试|无法按原样重试|修改提示词或参考|无法生成.*(?:违规|敏感|未成年|暴力|血腥|伤害|羞辱|安全)|violates.*policy|meta'?s?\s*content\s*policy|content\s*policy|safety\s*(?:guidelines|check|filter)|cannot\s*be\s*retried|modify\s*(?:the\s*|your\s*)?prompt\s*or\s*reference|harmful\s*content/i.test(combinedText);
      if (isRefImgRejected || isContentPolicyBlocked) {
        const tag = isRefImgRejected ? "[参考图被拒] " : "[内容安全检查拦截] ";
        return {
          kind: "MODERATION_BLOCKED",
          errorCode: "MODERATION_BLOCKED",
          reason: tag + combinedText.replace(/\s+/g, " ").slice(-180)
        };
      }
    }

    // 4. 视频卡片已出（即使智能体偶尔忘写 OK 信标，卡片稳定出现即可交付）
    if (newCards.length > 0) {
      return {
        kind: "VIDEO_CARD_READY",
        videoCard: newCards[newCards.length - 1],
        replyText: combinedText,
        hasOkSentinel: !!(sentinel && sentinel.code === "OK")
      };
    }

    // 5. 若智能体写了 [FLOWCUE_STATUS:OK] 但没有视频卡片，等待数秒防卡片延迟渲染
    if (sentinel && sentinel.code === "OK") {
      return { kind: "OK_WAIT_CARD", replyText: combinedText };
    }

    // 6. 右侧动态栏仅在发送后 ≥15s 检查最新“今天”条目是否出现 quota reached（避免误读历史旧任务）
    if (Date.now() - sentAtMs > 15000 && newBubbles.length > 0 && !getStopButton()) {
      const rightPanelText = String(document.body?.innerText || "");
      // 仅在助手消息本身也提到失败/上限时才联动确认
      if (/失败|未能生成|无法生成|failed/i.test(combinedText) && /quota reached|limit reached|上限/i.test(rightPanelText)) {
        return {
          kind: "QUOTA_EXHAUSTED",
          errorCode: "QUOTA_EXHAUSTED",
          reason: "视频生成失败（检测到额度上限）",
          resetAtRaw: "",
          resetAtMs: 0
        };
      }
    }

    return {
      kind: "PENDING",
      bubbleCount: newBubbles.length,
      lastText: newBubbles.length ? String(newBubbles[newBubbles.length - 1].innerText || "").trim().slice(0, 80) : "",
      hasStopBtn: !!getStopButton()
    };
  }

  async function waitForMuseGenerationResult(baselineAssistantCount, baselineVideoCardCount, sentAtMs, onProgress) {
    const maxWaitMs = Math.max(120000, Number(settings.waitTimeoutMin || 15) * 60000);
    let cardFirstSeenAt = 0;
    let okWithoutCardAt = 0;
    let lastProgressReportAt = 0;
    let lastBubbleSignature = "";
    let lastBubbleChangedAt = Date.now();
    let wokeNoResp25s = false;
    let wokeNoResp55s = false;
    let wokeCardExtract = false;
    let cancelled = false;

    activeWaitCancel = () => { cancelled = true; };

    try {
      while (!cancelled && !isStopRequested && (Date.now() - sentAtMs < maxWaitMs)) {
        const snap = inspectMuseReplySnapshot(baselineAssistantCount, baselineVideoCardCount, sentAtMs);
        const elapsedSec = Math.round((Date.now() - sentAtMs) / 1000);

        if (snap.kind === "OK") {
          return snap;
        }
        if (snap.kind === "QUOTA_EXHAUSTED" || snap.kind === "MODERATION_BLOCKED" || snap.kind === "ACCOUNT_RESTRICTED" || snap.kind === "RETRYABLE_ERROR") {
          return snap;
        }
        if (snap.kind === "VIDEO_CARD_READY") {
          if (!cardFirstSeenAt) cardFirstSeenAt = Date.now();
          if (!wokeCardExtract && typeof window.__flowNativeIsHidden === "function" && window.__flowNativeIsHidden()) {
            wokeCardExtract = true;
            await activateMuseWindow("视频卡片就绪唤醒提取", { force: true });
          }
          // 若 4 秒内收到 OK 信标会直接走上面 OK 分支；超过 7 秒直接提取视频不空等
          if (Date.now() - cardFirstSeenAt >= 7000) {
            return { kind: "OK", videoCard: snap.videoCard, replyText: snap.replyText };
          }
        }
        if (snap.kind === "OK_WAIT_CARD") {
          if (!okWithoutCardAt) okWithoutCardAt = Date.now();
          if (!wokeCardExtract && typeof window.__flowNativeIsHidden === "function" && window.__flowNativeIsHidden()) {
            wokeCardExtract = true;
            await activateMuseWindow("视频卡片就绪唤醒提取", { force: true });
          }
          // 弱网下视频预览卡片渲染较慢，给足 35 秒等待窗口
          if (Date.now() - okWithoutCardAt >= 35000) {
            return { kind: "RETRYABLE_ERROR", errorCode: "NO_VIDEO_CARD", reason: "智能体回复 OK 但 35 秒内未检测到视频卡片" };
          }
        }

        // 若发送后迟迟无气泡且无停止按钮，先自动唤醒窗口（避免后台限流停滞），再于 110 秒判定断流重试
        if (
          snap.kind === "PENDING" &&
          (snap.bubbleCount || 0) === 0 &&
          !snap.hasStopBtn &&
          getChatVideoCards().length <= baselineVideoCardCount
        ) {
          if (!wokeNoResp25s && elapsedSec >= 25) {
            wokeNoResp25s = true;
            await activateMuseWindow("等待智能体响应补激活(25s)", { force: true });
          } else if (!wokeNoResp55s && elapsedSec >= 55) {
            wokeNoResp55s = true;
            await activateMuseWindow("等待智能体响应补激活(55s)", { force: true });
          }
        }

        // 弱网断流快速恢复：若已确认发出超过 110 秒仍无任何助手气泡、无停止按钮、无视频卡片，判定为流中断触发自动重试（不等满 15 分钟）
        if (
          elapsedSec >= 110 &&
          snap.kind === "PENDING" &&
          (snap.bubbleCount || 0) === 0 &&
          !snap.hasStopBtn &&
          getChatVideoCards().length <= baselineVideoCardCount
        ) {
          return {
            kind: "RETRYABLE_ERROR",
            errorCode: "NO_RESPONSE_AFTER_SEND",
            reason: "发送后 110 秒无智能体响应（可能弱网连接重置/流中断）"
          };
        }

        const sig = `${snap.bubbleCount || 0}:${snap.lastText || ""}`;
        if (sig !== lastBubbleSignature) {
          lastBubbleSignature = sig;
          lastBubbleChangedAt = Date.now();
        }

        if (Date.now() - lastProgressReportAt >= 10000) {
          lastProgressReportAt = Date.now();
          liveStatusText = `生成中 (${elapsedSec}s)`;
          updatePanelToggleBadge();
          if (typeof onProgress === "function") {
            onProgress(elapsedSec, snap.lastText || "后台渲染视频中...");
          }
        }

        // 防后台休眠保活心跳（每 30 秒触发一次）
        if (elapsedSec > 0 && elapsedSec % 30 < 2) {
          sendToExtension("keepTabAwake", {}).catch(() => {});
        }

        await delay(2000);
      }

      if (cancelled || isStopRequested) {
        return { kind: "CANCELLED", errorCode: "STOPPED", reason: "用户已手动停止任务" };
      }
      return { kind: "RETRYABLE_ERROR", errorCode: "TIMEOUT", reason: `等待视频生成超时（超过 ${Math.round(maxWaitMs / 60000)} 分钟）` };
    } finally {
      activeWaitCancel = null;
    }
  }

  // ----------------------------------------------------
  // 7. 同源 Blob 提取 -> 严格防头像误抓校验 -> 桌面端 flow_video_chunk 直写目标路径（零归位！）
  // ----------------------------------------------------
  function isMediaLightboxDialog(el) {
    if (!el || !el.isConnected || el.closest("#muse-panel-root")) return false;
    // 1) Muse 实机媒体灯箱专属按钮标识（绝不会出现在右侧常驻头像栏）
    if (
      el.querySelector('button[data-pel-click="media_close"]') ||
      el.querySelector('button[data-pel-click="media_lightbox_options_open"]') ||
      el.querySelector('[data-pel-click="media_share_open"]') ||
      el.querySelector('[data-pel-click="media_nav_next"], [data-pel-click="media_nav_prev"]')
    ) {
      return true;
    }
    // 2) 全屏大模态媒体浮层兜底（面积至少覆盖 45% 视口且内含非头像视频）
    try {
      const rect = el.getBoundingClientRect();
      if (rect.width >= window.innerWidth * 0.45 && rect.height >= window.innerHeight * 0.45) {
        const vid = el.querySelector("video");
        if (vid && !vid.closest('[data-testid*="avatar"], [class*="avatar"]')) {
          return true;
        }
      }
    } catch (_) {}
    return false;
  }

  function findOpenMediaLightbox() {
    const candidates = Array.from(
      document.querySelectorAll('[role="dialog"], [aria-modal="true"], [data-radix-portal] [data-state="open"]')
    );
    for (let i = candidates.length - 1; i >= 0; i--) {
      if (isMediaLightboxDialog(candidates[i])) return candidates[i];
    }
    return null;
  }

  async function closeLightboxIfOpen() {
    for (let i = 0; i < 3; i++) {
      const dlg = findOpenMediaLightbox();
      if (!dlg) return;
      const closeBtn =
        dlg.querySelector('button[data-pel-click="media_close"]') ||
        dlg.querySelector('button[aria-label="关闭"], button[aria-label="Close"]');
      if (closeBtn) {
        try { closeBtn.click(); } catch (_) {}
      } else {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, bubbles: true }));
      }
      await delay(300);
    }
  }

  function resolveMediaCandidateUrl(raw) {
    const s = String(raw || "").trim();
    if (!s || s.startsWith("data:") || s.startsWith("javascript:")) return "";
    if (s.startsWith("blob:") || s.startsWith("http://") || s.startsWith("https://")) return s;
    try {
      const abs = new URL(s, location.href).href;
      if (abs.startsWith("http://") || abs.startsWith("https://") || abs.startsWith("blob:")) return abs;
    } catch (_) {}
    return "";
  }

  function extractVideoSrcFromElement(vidEl) {
    if (!vidEl) return "";
    const candidates = [
      vidEl.currentSrc,
      vidEl.src,
      vidEl.getAttribute?.("src"),
      vidEl.querySelector?.("source[src]")?.src,
      vidEl.querySelector?.("source[src]")?.getAttribute?.("src")
    ];
    for (const c of candidates) {
      const u = resolveMediaCandidateUrl(c);
      if (u) return u;
    }
    return "";
  }

  function collectForbiddenNonChatVideoUrls() {
    const forbidden = new Set();
    const logEl = getChatLogContainer();
    const openLb = findOpenMediaLightbox();
    const vids = Array.from(document.querySelectorAll("video"));
    for (const v of vids) {
      if (v.closest("#muse-panel-root")) continue;
      if (logEl && logEl.contains(v)) continue;
      if (openLb && openLb.contains(v)) continue;
      const u = extractVideoSrcFromElement(v);
      if (u) forbidden.add(u);
    }
    return forbidden;
  }

  function isSuspectedMascotVideoElement(vidEl, forbiddenUrls) {
    if (!vidEl || !vidEl.isConnected) return true;
    if (vidEl.closest("#muse-panel-root")) return true;
    const u = extractVideoSrcFromElement(vidEl);
    if (u && forbiddenUrls && forbiddenUrls.has(u)) return true;

    // 硬性 DOM 范围锁：只认「已打开的媒体灯箱」内或「对话视频卡片」内的 <video>，严禁触碰右侧 Muse 玩偶头像！
    const openLb = findOpenMediaLightbox();
    const inLightbox = !!(openLb && openLb.contains(vidEl));
    const inChatCard = !!vidEl.closest('[data-testid="hatch-chat-attachment-presentation-video"], [data-hatch-video-wrapper="true"]');
    if (!inLightbox && !inChatCard) return true;

    // 尺寸/时长指纹防线：Muse 右侧玩偶头像固定为 480x480 方形短循环 (~5s)
    const vw = Number(vidEl.videoWidth || 0);
    const vh = Number(vidEl.videoHeight || 0);
    const dur = Number(vidEl.duration || 0);
    if (vw === 480 && vh === 480) return true;
    if (vw > 0 && vh > 0 && vw === vh && vw <= 512 && dur > 0 && dur <= 6.5) return true;
    return false;
  }

  function extractMediaFromScopedContainer(rootEl, forbiddenUrls) {
    if (!rootEl || !rootEl.querySelectorAll) return null;
    const vids = Array.from(rootEl.querySelectorAll("video"))
      .filter((v) => !isSuspectedMascotVideoElement(v, forbiddenUrls));
    // 优先匹配 Muse 媒体灯箱正式播放器（class 含 object-contain）
    vids.sort((a, b) => {
      const aScore = (String(a.className || "").includes("object-contain") ? 2 : 0) + (isVisible(a) ? 1 : 0);
      const bScore = (String(b.className || "").includes("object-contain") ? 2 : 0) + (isVisible(b) ? 1 : 0);
      return bScore - aScore;
    });
    for (const v of vids) {
      const u = extractVideoSrcFromElement(v);
      if (u) return { url: u, videoEl: v };
    }
    return null;
  }

  function detectLightboxNoiseError(lightboxEl) {
    if (!lightboxEl) return "";
    const txt = String(lightboxEl.innerText || lightboxEl.textContent || "").trim();
    if (!txt) return "";
    if (/failed to read|failed to load|failed to download|could not load|无法加载|加载失败|下载失败|网络错误|重试|try again/i.test(txt)) {
      return txt.replace(/\s+/g, " ").slice(0, 120);
    }
    return "";
  }

  async function probeVideoBlobMetadata(blob) {
    return new Promise((resolve) => {
      let tempUrl = "";
      let settled = false;
      const v = document.createElement("video");
      v.muted = true;
      v.preload = "metadata";
      const done = (meta) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        try { v.removeAttribute("src"); v.load(); } catch (_) {}
        if (tempUrl) {
          try { URL.revokeObjectURL(tempUrl); } catch (_) {}
        }
        resolve(meta);
      };
      const timer = setTimeout(() => done({ width: 0, height: 0, duration: 0 }), 4000);
      v.onloadedmetadata = () => done({
        width: Number(v.videoWidth || 0),
        height: Number(v.videoHeight || 0),
        duration: Number(v.duration || 0)
      });
      v.onerror = () => done({ width: 0, height: 0, duration: 0 });
      try {
        tempUrl = URL.createObjectURL(blob);
        v.src = tempUrl;
      } catch (_) {
        done({ width: 0, height: 0, duration: 0 });
      }
    });
  }

  async function validateExtractedVideoBlob(blob, videoEl, task) {
    if (!blob || blob.size < MIN_REAL_VIDEO_BLOB_BYTES) {
      const kb = Math.round((blob ? blob.size : 0) / 1024);
      throw new Error(`提取到的视频体积异常过小 (${kb} KB < 350 KB)，疑似 Muse 头像动画或损坏流，已拦截拒绝保存`);
    }
    // 1) 二进制文件头魔数校验（必须为真实 MP4 ftyp 或 WebM，拒绝 HTML/JSON/图片）
    const headBuf = await blob.slice(0, 16).arrayBuffer();
    const u8 = new Uint8Array(headBuf);
    const isMp4 = u8.length >= 8 && u8[4] === 0x66 && u8[5] === 0x74 && u8[6] === 0x79 && u8[7] === 0x70;
    const isWebm = u8.length >= 4 && u8[0] === 0x1A && u8[1] === 0x45 && u8[2] === 0xDF && u8[3] === 0xA3;
    if (!isMp4 && !isWebm) {
      throw new Error(`下载内容不是有效的 MP4/WebM 视频流（前 8 字节异常，大小 ${Math.round(blob.size / 1024)} KB）`);
    }

    // 2) 分辨率与时长二次硬核校验（彻底杜绝 480x480 5.0s 玩偶头像混入！）
    let w = Number(videoEl?.videoWidth || 0);
    let h = Number(videoEl?.videoHeight || 0);
    let dur = Number(videoEl?.duration || 0);
    if (!w || !h || !Number.isFinite(dur) || dur <= 0) {
      const probed = await probeVideoBlobMetadata(blob);
      if (probed.width > 0) w = probed.width;
      if (probed.height > 0) h = probed.height;
      if (probed.duration > 0) dur = probed.duration;
    }

    const kb = Math.round(blob.size / 1024);
    if (w === 480 && h === 480 && blob.size < 1024 * 1024) {
      throw new Error(`拦截到疑似 Muse 头像动画 (480x480 · ${dur.toFixed(1)}s · ${kb} KB)，已拒绝写入目标文件`);
    }
    const expectedRatio = String(task?.aspect_ratio || settings.defaultAspectRatio || "9:16").trim();
    if (expectedRatio === "9:16" && w > 0 && h > 0 && w === h && w <= 512 && blob.size < 1024 * 1024) {
      throw new Error(`拦截到 1:1 小尺寸方形视频 (${w}x${h} · ${kb} KB)，与 9:16 任务不符，疑似头像动画已拒绝保存`);
    }
    return { width: w, height: h, duration: dur };
  }

  function resolveLiveVideoCard(preferredCard) {
    if (preferredCard && preferredCard.isConnected) return preferredCard;
    const cards = getChatVideoCards();
    if (cards.length) return cards[cards.length - 1];
    const logEl = getChatLogContainer();
    if (!logEl) return null;
    const fallbackCards = Array.from(
      logEl.querySelectorAll('[data-testid*="attachment"][data-testid*="video"], [data-hatch-video-wrapper="true"]')
    ).filter((el) => !el.closest("#muse-panel-root"));
    return fallbackCards.length ? fallbackCards[fallbackCards.length - 1] : null;
  }

  async function triggerCardOpenClick(liveCard, { useNativeClick = false } = {}) {
    if (!liveCard || !liveCard.isConnected) return;
    const target =
      liveCard.querySelector('[data-hatch-video-wrapper="true"]') ||
      liveCard.querySelector('[role="button"]') ||
      liveCard.querySelector("button") ||
      liveCard;

    try { target.scrollIntoView({ behavior: "instant", block: "center" }); } catch (_) {}
    await delay(250);

    if (useNativeClick) {
      try {
        const rect = target.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          const res = await sendToExtension("nativeClick", {
            x: Math.round(rect.left + rect.width / 2),
            y: Math.round(rect.top + rect.height / 2)
          });
          if (res && !res.error) return;
        }
      } catch (_) {}
    }

    // 仅发 1 次干净点击（严禁叠加第二次 synthetic MouseEvent("click") 造成 React 双击关闭灯箱！）
    try { target.click(); } catch (_) {}
  }

  function base64ToBlob(b64, mime = "video/mp4") {
    const binStr = atob(String(b64 || ""));
    const len = binStr.length;
    const u8 = new Uint8Array(len);
    for (let i = 0; i < len; i++) u8[i] = binStr.charCodeAt(i);
    return new Blob([u8], { type: mime });
  }

  async function extractVideoBlobFromCard(videoCard, { task = null, onProgress = null, allowDuringStop = false } = {}) {
    if (!videoCard) throw new Error("视频卡片节点为空");
    // 弱网 / Muse Noise 加密视频流偶发抖动时，最多重开灯箱重试 5 次（5s→10s→15s→20s 渐进退避）
    const MAX_DL_ATTEMPTS = 5;
    const DL_BACKOFF_MS = [5000, 10000, 15000, 20000];
    let lastErr = null;

    for (let attempt = 1; attempt <= MAX_DL_ATTEMPTS; attempt++) {
      if (isStopRequested && !allowDuringStop) throw new Error("任务已停止");
      let videoSrc = "";
      let matchedVideoEl = null;
      try {
        await activateMuseWindow(attempt === 1 ? "提取视频前激活" : `第 ${attempt}/${MAX_DL_ATTEMPTS} 次重试提取视频前激活`, { force: true });
        await closeLightboxIfOpen();
        await delay(300);

        // 0) 锁定右侧栏等非对话/非灯箱区域的头像 <video> URL 黑名单，严禁误抓！
        const forbiddenUrls = collectForbiddenNonChatVideoUrls();

        // 1) 重定位当前仍在 DOM 中的最新对话视频卡片
        const liveCard = resolveLiveVideoCard(videoCard);
        if (!liveCard) {
          throw new Error("未在对话区找到已连接的视频卡片节点");
        }

        // 2) 仅检查对话视频卡片自身内部是否已挂载真实 <video>（绝不扫页面其他位置！）
        const inlineHit = extractMediaFromScopedContainer(liveCard, forbiddenUrls);
        if (inlineHit) {
          videoSrc = inlineHit.url;
          matchedVideoEl = inlineHit.videoEl;
        }

        // 3) 若卡片内仅含海报缩略图，干净单击卡片打开 Muse 媒体灯箱，只从该灯箱内部等待 Noise 解密出 <video src>
        if (!videoSrc) {
          const openStart = Date.now();
          let retriedOpenClick = false;
          let lastProgAt = 0;
          let lastAwakeAt = openStart;
          let lbSeen = false;

          // 第 1 次用干净 DOM click；第 3 次及以后改用硬件级 nativeClick 保底
          await triggerCardOpenClick(liveCard, { useNativeClick: attempt >= 3 });

          while (Date.now() - openStart < 60000) {
            if (isStopRequested && !allowDuringStop) throw new Error("任务已停止");
            const elapsed = Date.now() - openStart;
            const lb = findOpenMediaLightbox();

            if (lb) {
              lbSeen = true;
              const hit = extractMediaFromScopedContainer(lb, forbiddenUrls);
              if (hit && hit.url) {
                videoSrc = hit.url;
                matchedVideoEl = hit.videoEl;
                break;
              }
              // 检测灯箱内 Noise 视频读取失败提示，尽早结束本次等待进入干净重开重试
              if (elapsed >= 8000) {
                const lbErr = detectLightboxNoiseError(lb);
                if (lbErr) {
                  throw new Error(`Muse 灯箱加载视频失败（疑似网络/Noise 通道异常：${lbErr}）`);
                }
              }
            } else {
              // 灯箱未打开时也顺带检查卡片内部是否懒加载出 <video>
              const cardHit = extractMediaFromScopedContainer(resolveLiveVideoCard(liveCard), forbiddenUrls);
              if (cardHit && cardHit.url) {
                videoSrc = cardHit.url;
                matchedVideoEl = cardHit.videoEl;
                break;
              }
              // 仅在灯箱确实完全没打开时补点 1 次硬件点击（灯箱已开则绝不误重击导致关闭！）
              if (!retriedOpenClick && elapsed >= 5000) {
                retriedOpenClick = true;
                await activateMuseWindow("视频灯箱未弹出，补激活并点击卡片", { force: true });
                await triggerCardOpenClick(resolveLiveVideoCard(liveCard), { useNativeClick: true });
              }
            }

            const now = Date.now();
            if (elapsed >= 8000 && now - lastProgAt >= 10000) {
              lastProgAt = now;
              const waitHint = lbSeen
                ? `等待 Muse 通过 Noise 解密视频流（第 ${attempt}/${MAX_DL_ATTEMPTS} 次，已等待 ${Math.round(elapsed / 1000)}s，弱网请稍候）...`
                : `等待打开 Muse 视频灯箱（第 ${attempt}/${MAX_DL_ATTEMPTS} 次，已等待 ${Math.round(elapsed / 1000)}s）...`;
              pushLog(`⏳ ${waitHint}`);
              try { onProgress?.(waitHint); } catch (_) {}
            }
            if (now - lastAwakeAt >= 20000) {
              lastAwakeAt = now;
              sendToExtension("keepTabAwake", {}).catch(() => {});
            }
            await delay(400);
          }
        }

        if (!videoSrc) {
          const lbOpen = !!findOpenMediaLightbox();
          const curConn = !!(resolveLiveVideoCard(videoCard)?.isConnected);
          pushLog(
            `🔍 [视频提取诊断] attempt=${attempt}/${MAX_DL_ATTEMPTS}, cardConnected=${curConn}, mediaLightboxOpen=${lbOpen}, forbiddenAvatarUrls=${forbiddenUrls.size}, cachedRealBlobs=${recentMp4Blobs.length}`,
            "warn"
          );
          throw new Error(
            lbOpen
              ? "视频灯箱已打开但 60 秒内未解密出视频流（疑似当前网络/节点不稳定导致 Muse Noise 读取失败）"
              : "点击视频卡片 60 秒内未能打开 Muse 视频灯箱"
          );
        }

        // 优先使用精确 URL 匹配的旁路真实视频 Blob（免疫 URL 吊销，且绝不盲取无关 Blob！）
        let blob = findCachedMp4BlobByUrl(videoSrc);
        let fetchErr = null;

        if (blob && blob.size >= MIN_REAL_VIDEO_BLOB_BYTES) {
          pushLog(`🎬 已按精确 URL 从内存旁路捕获视频流 (${(blob.size / (1024 * 1024)).toFixed(2)} MB)`);
        } else {
          const dlMsg = `已定位灯箱视频流，正在拉取 MP4（第 ${attempt}/${MAX_DL_ATTEMPTS} 次）...`;
          pushLog(`🎬 ${dlMsg}`);
          try { onProgress?.(dlMsg); } catch (_) {}
          sendToExtension("keepTabAwake", {}).catch(() => {});

          const ac = typeof AbortController === "function" ? new AbortController() : null;
          const fetchTimer = ac ? setTimeout(() => { try { ac.abort(); } catch (_) {} }, 180000) : null;
          const awakeInterval = setInterval(() => {
            sendToExtension("keepTabAwake", {}).catch(() => {});
          }, 25000);
          try {
            const resp = await fetch(videoSrc, {
              credentials: "include",
              signal: ac ? ac.signal : undefined
            });
            if (!resp.ok) {
              throw new Error(`读取视频流失败: HTTP ${resp.status}`);
            }
            blob = await resp.blob();
          } catch (fe) {
            fetchErr = fe && fe.name === "AbortError" ? new Error("拉取 MP4 视频流超时 (180s)") : fe;
          } finally {
            if (fetchTimer) clearTimeout(fetchTimer);
            clearInterval(awakeInterval);
          }

          // 若页面 fetch 失败且是 HTTPS 链接（如 Meta/FBCDN 跨域），自动走扩展后台通道绕开 CORS 拉取
          if ((!blob || blob.size < MIN_REAL_VIDEO_BLOB_BYTES) && videoSrc.startsWith("https:")) {
            pushLog(`⚠️ 页面拉取视频异常（${fetchErr?.message || "数据不足"}），尝试扩展后台通道拉取...`, "warn");
            const bgResp = await sendToExtension("fetchFlowVideoBase64", { url: videoSrc });
            if (bgResp && bgResp.ok && bgResp.base64) {
              blob = base64ToBlob(bgResp.base64, "video/mp4");
              fetchErr = null;
            } else if (bgResp && bgResp.error && !fetchErr) {
              fetchErr = new Error(bgResp.error);
            }
          }
        }

        if (fetchErr) {
          await closeLightboxIfOpen();
          throw fetchErr;
        }

        // 核心防呆关口：二进制头 + 分辨率 + 体积多重校验，100% 拦死 480x480 158KB Muse 头像！
        const meta = await validateExtractedVideoBlob(blob, matchedVideoEl, task);
        await closeLightboxIfOpen();

        const mb = (blob.size / (1024 * 1024)).toFixed(2);
        const dimTxt = meta.width && meta.height ? `${meta.width}x${meta.height}` : "已验MP4头";
        const durTxt = meta.duration > 0 ? ` · ${meta.duration.toFixed(1)}s` : "";
        pushLog(`✅ 视频流校验通过 (${dimTxt}${durTxt} · ${mb} MB)`);
        return { blob, videoSrc, meta };
      } catch (err) {
        lastErr = err;
        await closeLightboxIfOpen();
        if (attempt < MAX_DL_ATTEMPTS && (!isStopRequested || allowDuringStop)) {
          const waitMs = DL_BACKOFF_MS[Math.min(attempt - 1, DL_BACKOFF_MS.length - 1)];
          const retryMsg = `视频流拉取失败（${err?.message || err}），等待 ${Math.round(waitMs / 1000)}s 后重开灯箱第 ${attempt + 1}/${MAX_DL_ATTEMPTS} 次重试...`;
          pushLog(`🔄 ${retryMsg}`, "warn");
          try { onProgress?.(retryMsg); } catch (_) {}
          await delay(waitMs);
        }
      }
    }

    throw new Error(`视频流拉取失败（已重试 ${MAX_DL_ATTEMPTS} 次，若网络/节点不稳定请切换网络后重试）：${lastErr?.message || lastErr || "未知错误"}`);
  }

  function arrayBufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    const chunk = 0x8000;
    let bin = "";
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }

  async function uploadBlobToDesktopTarget(blob, targetPath, { onProgress = null, allowDuringStop = false } = {}) {
    const ab = await blob.arrayBuffer();
    const totalMb = (ab.byteLength / (1024 * 1024)).toFixed(2);

    // 优先走回环二进制 HTTP 分片直传（1.5MB/片，彻底避开 WS 主通道堵塞）
    if (desktopMediaHttpUrl && desktopMediaToken) {
      const HTTP_CHUNK_BYTES = 1536 * 1024;
      let httpUploadId = "";
      try {
        const startResp = await sendToExtension("uploadVideoChunkHttp", {
          mediaHttpUrl: desktopMediaHttpUrl,
          mediaToken: desktopMediaToken,
          phase: "start",
          targetPath: String(targetPath || ""),
          platform: "muse"
        });
        if (!startResp || !startResp.success || !startResp.upload_id) {
          throw new Error(startResp?.error || "初始化 HTTP 分片上传失败");
        }
        httpUploadId = startResp.upload_id;
        let lastPctBucket = -1;
        for (let offset = 0; offset < ab.byteLength; offset += HTTP_CHUNK_BYTES) {
          if (isStopRequested && !allowDuringStop) {
            sendToExtension("uploadVideoChunkHttp", {
              mediaHttpUrl: desktopMediaHttpUrl,
              mediaToken: desktopMediaToken,
              phase: "abort",
              uploadId: httpUploadId
            }).catch(() => {});
            return { success: false, error: "任务已停止" };
          }
          const end = Math.min(offset + HTTP_CHUNK_BYTES, ab.byteLength);
          const b64 = arrayBufferToBase64(ab.slice(offset, end));
          const ckResp = await sendToExtension("uploadVideoChunkHttp", {
            mediaHttpUrl: desktopMediaHttpUrl,
            mediaToken: desktopMediaToken,
            phase: "chunk",
            uploadId: httpUploadId,
            dataBase64: b64
          });
          if (!ckResp || !ckResp.success) {
            throw new Error(ckResp?.error || "HTTP 分片写入失败");
          }
          const pct = Math.min(100, Math.floor((end / Math.max(1, ab.byteLength)) * 100));
          const bucket = Math.floor(pct / 25);
          if (bucket > lastPctBucket && pct < 100) {
            lastPctBucket = bucket;
            try { onProgress?.(`正在写入目标路径 (${pct}% · ${totalMb} MB)...`); } catch (_) {}
          }
        }
        const finResp = await sendToExtension("uploadVideoChunkHttp", {
          mediaHttpUrl: desktopMediaHttpUrl,
          mediaToken: desktopMediaToken,
          phase: "finish",
          uploadId: httpUploadId
        });
        if (!finResp || !finResp.success) {
          throw new Error(finResp?.error || "HTTP 完成落盘校验失败");
        }
        return { success: true, saved_path: finResp.saved_path || targetPath, size: finResp.size || ab.byteLength };
      } catch (httpErr) {
        if (httpUploadId) {
          sendToExtension("uploadVideoChunkHttp", {
            mediaHttpUrl: desktopMediaHttpUrl,
            mediaToken: desktopMediaToken,
            phase: "abort",
            uploadId: httpUploadId
          }).catch(() => {});
        }
        pushLog(`⚠️ HTTP 分片直传失败，回退 WS 直传通道: ${httpErr?.message || httpErr}`, "warn");
      }
    }

    if (typeof desktopVideoChunkSender !== "function") {
      return { success: false, error: "桌面直传通道未初始化" };
    }
    const CHUNK_BYTES = 384 * 1024; // 384KB raw -> ~512KB base64 per WS frame
    const MAX_SAVE_ATTEMPTS = 3;
    const SAVE_BACKOFF_MS = [2000, 5000];
    let lastErr = "桌面写入失败";

    for (let attempt = 1; attempt <= MAX_SAVE_ATTEMPTS; attempt++) {
      if (isStopRequested && !allowDuringStop) return { success: false, error: "任务已停止" };
      if (!isDesktopConnected()) {
        pushLog(`⏳ 桌面 WS 暂断开，等待最多 15 秒重连以直写目标路径 (第 ${attempt}/${MAX_SAVE_ATTEMPTS} 次)...`, "warn");
        await waitForDesktopBridge(15000);
      }
      if (!isDesktopConnected()) {
        lastErr = "桌面端未连接";
        if (attempt < MAX_SAVE_ATTEMPTS) {
          await delay(SAVE_BACKOFF_MS[Math.min(attempt - 1, SAVE_BACKOFF_MS.length - 1)]);
          continue;
        }
        return { success: false, error: lastErr };
      }

      let uploadId = "";
      try {
        const startResp = await desktopVideoChunkSender({
          phase: "start",
          target_path: String(targetPath || ""),
          platform: "muse"
        }, 25000);
        if (!startResp || !startResp.success || !startResp.upload_id) {
          throw new Error(startResp?.error || "初始化分片直传失败");
        }
        uploadId = startResp.upload_id;
        let lastPctBucket = -1;

        for (let offset = 0; offset < ab.byteLength; offset += CHUNK_BYTES) {
          const end = Math.min(offset + CHUNK_BYTES, ab.byteLength);
          const slice = ab.slice(offset, end);
          const b64 = arrayBufferToBase64(slice);
          const ckResp = await desktopVideoChunkSender({
            phase: "chunk",
            upload_id: uploadId,
            data: b64
          }, 45000);
          if (!ckResp || !ckResp.success) {
            throw new Error(ckResp?.error || "分片写入失败");
          }
          const pct = Math.min(100, Math.floor((end / Math.max(1, ab.byteLength)) * 100));
          const bucket = Math.floor(pct / 25);
          if (bucket > lastPctBucket && pct < 100) {
            lastPctBucket = bucket;
            try { onProgress?.(`正在写入目标路径 (${pct}% · ${totalMb} MB)...`); } catch (_) {}
          }
        }

        const finResp = await desktopVideoChunkSender({
          phase: "finish",
          upload_id: uploadId
        }, 45000);
        if (!finResp || !finResp.success) {
          throw new Error(finResp?.error || "完成落盘校验失败");
        }
        return { success: true, saved_path: finResp.saved_path || targetPath, size: finResp.size || ab.byteLength };
      } catch (err) {
        lastErr = String(err?.message || err);
        if (uploadId) {
          desktopVideoChunkSender({ phase: "abort", upload_id: uploadId }, 8000).catch(() => {});
        }
        if (attempt < MAX_SAVE_ATTEMPTS && (!isStopRequested || allowDuringStop)) {
          const waitMs = SAVE_BACKOFF_MS[Math.min(attempt - 1, SAVE_BACKOFF_MS.length - 1)];
          pushLog(`🔄 桌面直传落盘异常（${lastErr}），等待 ${Math.round(waitMs / 1000)}s 后第 ${attempt + 1}/${MAX_SAVE_ATTEMPTS} 次重试...`, "warn");
          try { onProgress?.(`桌面直传重试中 (${attempt + 1}/${MAX_SAVE_ATTEMPTS})...`); } catch (_) {}
          await delay(waitMs);
        }
      }
    }

    return { success: false, error: lastErr };
  }

  function triggerBrowserBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || "muse_video.mp4";
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      try { a.remove(); } catch (_) {}
      try { URL.revokeObjectURL(url); } catch (_) {}
    }, 5000);
  }

  async function manualDownloadAndFileLatestVideo({ targetTask = null } = {}) {
    if (manualDownloadBusy) {
      showToast("⏳ 正在执行手动下载与归位，请稍候...", 2500);
      return { ok: false, error: "busy" };
    }
    manualDownloadBusy = true;
    const btn = typeof document !== "undefined" ? document.getElementById("fc-muse-manual-dl-btn") : null;
    const origBtnText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "⏳ 提取归位中...";
      btn.style.opacity = "0.75";
    }

    try {
      const meta = resolveBestManualTaskMeta(targetTask);
      const fname = getTaskDisplayFilename(meta);
      const safeProj = deriveSafeProjectFolderName(meta);
      const targetPath = String(meta.target_video_path || "").trim();
      const card = resolveLiveVideoCard(null);
      if (!card) {
        const msg = "未在当前对话中找到已生成的视频卡片（请确认视频已生成完毕）";
        pushLog(`⚠️ [手动下载] ${msg}`, "warn");
        showToast(`⚠️ ${msg}`, 4000);
        return { ok: false, error: msg };
      }

      pushLog(`⬇️ [手动下载兜底] 开始提取最新视频卡片 → 目标文件：${fname}${targetPath ? ` (${targetPath})` : ""}`);
      showToast(`⬇️ 正在提取最新视频并归位：${fname}...`, 3500);

      const { blob, videoSrc } = await extractVideoBlobFromCard(card, {
        task: meta,
        allowDuringStop: true,
        onProgress: (m) => {
          showToast(`⏳ ${m}`, 2500);
        }
      });
      const mb = (blob.size / (1024 * 1024)).toFixed(2);

      // 通道 A：桌面软件在线（或 2.5s 内重连）且存在目标绝对路径 → 直接原子落盘并通知桌面端同步完成状态
      if (targetPath && (isDesktopConnected() || await waitForDesktopBridge(2500))) {
        const saveRes = await uploadBlobToDesktopTarget(blob, targetPath, {
          allowDuringStop: true,
          onProgress: (m) => showToast(`⏳ ${m}`, 2500)
        });
        if (saveRes && saveRes.success) {
          const finalPath = saveRes.saved_path || targetPath;
          const finalSize = saveRes.size || blob.size;
          pushLog(`✅ [手动下载兜底] 已直存并归位 (${mb} MB)：${finalPath}`);
          try {
            if (typeof desktopSendFn === "function" && isDesktopConnected()) {
              desktopSendFn({
                type: "hosted_task_status",
                platform: "muse",
                manual_fallback: true,
                batch_id: String(meta.batch_id || ""),
                task_id: String(meta.task_id || ""),
                row: meta.row,
                line: meta.line,
                project_name: String(meta.project_name || ""),
                project_dir: String(meta.project_dir || ""),
                segment_name: String(meta.segment_name || meta.name || ""),
                video_filename: fname,
                target_video_path: finalPath,
                saved_path: finalPath,
                download_path: finalPath,
                status: "success",
                direct_saved: true,
                file_size: finalSize,
                message: `手动下载并直存归位完成 (${mb} MB)`
              });
            }
          } catch (_) {}
          showToast(`✅ 已手动下载并直存归位 (${mb} MB)：${fname}`, 4500);
          return { ok: true, direct_saved: true, saved_path: finalPath, filename: fname, file_size: finalSize };
        }
        pushLog(`⚠️ [手动下载兜底] 桌面直写未成功 (${saveRes?.error || "未知原因"})，回退浏览器下载归档`, "warn");
      }

      // 通道 B：桌面软件已关闭 / 未连 / 无目标路径 → 优先 chrome.downloads 归入 FlowCue_Muse/<项目名>/<文件名>.mp4
      const relPath = `FlowCue_Muse/${safeProj}/${fname}`;
      if (videoSrc && /^https:\/\//i.test(videoSrc)) {
        try {
          const dlRes = await sendToExtension("download", {
            url: videoSrc,
            filename: relPath,
            task: {
              manual: true,
              platform: "muse",
              task_id: String(meta.task_id || ""),
              download_path: relPath
            }
          });
          if (dlRes && !dlRes.error) {
            pushLog(`✅ [手动下载兜底] 已通过浏览器下载并归档 (${mb} MB)：${relPath}`);
            showToast(`✅ 已下载并归档至「下载/${relPath}」`, 4500);
            return { ok: true, direct_saved: false, method: "chrome_downloads", filename: relPath, file_size: blob.size };
          }
        } catch (dlErr) {
          pushLog(`⚠️ [手动下载兜底] chrome.downloads 通道异常，改用 Blob 改名直下：${dlErr?.message || dlErr}`, "warn");
        }
      }

      // 兜底：Blob 原生下载（保留精确期望文件名）
      triggerBrowserBlobDownload(blob, fname);
      pushLog(`✅ [手动下载兜底] 已触发浏览器改名保存 (${mb} MB)：${fname}`);
      showToast(`✅ 已触发下载（${fname}，${mb} MB）`, 4500);
      return { ok: true, direct_saved: false, method: "blob_download", filename: fname, file_size: blob.size };
    } catch (err) {
      const errMsg = String(err?.message || err);
      pushLog(`❌ [手动下载兜底] 失败：${errMsg}`, "error");
      showToast(`❌ 手动下载失败: ${errMsg}`, 4500);
      return { ok: false, error: errMsg };
    } finally {
      manualDownloadBusy = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = origBtnText || "⬇️ 手动下载并归位";
        btn.style.opacity = "1";
      }
    }
  }

  // ----------------------------------------------------
  // 8. 单条任务完整执行引擎 + 串行队列执行器
  // ----------------------------------------------------
  const PERMISSION_ALLOW_BTN_RE = /^(?:允许|同意|继续|确认允许|allow|approve|continue|permit|yes,?\s*allow)$/i;

  function tryClickMusePermissionAllowButton() {
    if (typeof document === "undefined" || !document.querySelectorAll) return false;
    try {
      const containers = Array.from(
        document.querySelectorAll('[role="dialog"], [role="alertdialog"], [data-message-role="assistant"], main')
      );
      const seen = new Set();
      for (const root of containers) {
        if (!root || root.closest?.("#muse-panel-root")) continue;
        const buttons = root.querySelectorAll("button, [role='button']");
        for (const btn of buttons) {
          if (!btn || seen.has(btn) || btn.closest?.("#muse-panel-root")) continue;
          seen.add(btn);
          if (btn.disabled || btn.getAttribute("aria-disabled") === "true") continue;
          if (!isVisible(btn) && !isDomNotHidden(btn)) continue;
          const label = String(btn.innerText || btn.textContent || btn.getAttribute?.("aria-label") || "")
            .replace(/\s+/g, " ")
            .trim();
          if (label && PERMISSION_ALLOW_BTN_RE.test(label)) {
            try { btn.click(); } catch (_) {}
            pushLog(`✅ 观察窗内自动点击了权限允许按钮（「${label}」）`);
            return true;
          }
        }
      }
    } catch (_) {}
    return false;
  }

  function _readCleanThreadUrl() {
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

  async function executeFastAsyncMuseTask(task, { statusHook = null } = {}) {
    const label = task.segment_name || task.name || getTaskDisplayFilename(task);
    currentActiveTask = task;
    persistLastTaskMeta(task);
    const emit = (st) => {
      if (st && st.phase) currentTaskPhase = String(st.phase);
      try { statusHook?.(st); } catch (_) {}
    };

    const loginCheck = detectMuseLoginState();
    if (loginCheck.loggedIn === false) {
      return {
        status: "failed",
        fast_async: true,
        error_code: "NOT_LOGGED_IN",
        logged_in: false,
        message: loginCheck.reason || "Muse 页面未登录"
      };
    }

    const preQuota = detectMusePageQuotaExhausted();
    if (preQuota && preQuota.exhausted) {
      saveCooldownState(preQuota.resetAtMs, preQuota.reason);
      pushLog(`❄️ [${label}] 快派前已检测到额度上限：${preQuota.reason}`, "warn");
      return {
        status: "failed",
        fast_async: true,
        error_code: "QUOTA_EXHAUSTED",
        quota_exhausted: true,
        reset_at_ts: Math.floor(preQuota.resetAtMs / 1000),
        message: preQuota.reason
      };
    }

    const imagePaths = extractOrderedImagePaths(task);
    emit({
      task_id: task.task_id,
      row: task.row,
      status: "running",
      phase: "accepted",
      message: `快派已接单（${imagePaths.length}图），正在激活窗口并准备发单...`
    });
    await activateMuseWindow("极速快派前激活", { force: true });

    const readyInfo = await waitForComposerReady(30000, {
      needFileInput: imagePaths.length > 0,
      onProgress: (msg) => emit({ task_id: task.task_id, row: task.row, status: "running", phase: "accepted", message: msg })
    });
    if (!readyInfo || !readyInfo.ok) {
      if (readyInfo?.stopped || isStopRequested) {
        return { status: "stopped", fast_async: true, error_code: "STOPPED", message: "任务已手动停止" };
      }
      const latestLogin = detectMuseLoginState();
      if (readyInfo?.notLoggedIn || latestLogin.loggedIn === false) {
        return {
          status: "failed",
          fast_async: true,
          error_code: "NOT_LOGGED_IN",
          logged_in: false,
          message: readyInfo?.reason || latestLogin.reason || "Muse 页面未登录"
        };
      }
      return {
        status: "failed",
        fast_async: true,
        error_code: "PAGE_NOT_READY",
        message: "30 秒内未检测到 Muse 输入框或上传控件"
      };
    }

    let uploadedCount = 0;
    if (imagePaths.length > 0) {
      liveStatusText = `快派上传 ${imagePaths.length} 张图`;
      updatePanelToggleBadge();
      emit({ task_id: task.task_id, row: task.row, status: "running", phase: "uploading", message: `正在上传 ${imagePaths.length} 张参考图...` });
      const upRes = await uploadMuseImagesInOrder(imagePaths, {
        onProgress: (msg) => emit({ task_id: task.task_id, row: task.row, status: "running", phase: "uploading", message: msg })
      });
      if (!upRes.ok) {
        return { status: "failed", fast_async: true, error_code: "UPLOAD_FAILED", message: upRes.error || "参考图上传失败" };
      }
      uploadedCount = upRes.count;
    }

    const dispatchPrompt = String(task.fast_dispatch_prompt || "").trim() || buildMuseWrappedPrompt(task, uploadedCount);
    if (!dispatchPrompt) {
      return { status: "failed", fast_async: true, error_code: "EMPTY_PROMPT", message: "极速快派提示词为空" };
    }

    const baselineAssistantCount = getAssistantBubbles().length;
    const baselineVideoCardCount = getChatVideoCards().length;
    liveStatusText = `快派发送 (${label})`;
    updatePanelToggleBadge();
    emit({ task_id: task.task_id, row: task.row, status: "running", phase: "sending", message: `正在发送快派指令（${uploadedCount}图）...` });

    const sendRes = await fillComposerAndSend(dispatchPrompt, {
      expectedAttachments: uploadedCount,
      onProgress: (msg) => emit({ task_id: task.task_id, row: task.row, status: "running", phase: "sending", message: msg })
    });
    if (!sendRes.ok) {
      if (isStopRequested) return { status: "stopped", fast_async: true, error_code: "STOPPED", message: "任务已手动停止" };
      if (sendRes.notLoggedIn) {
        return { status: "failed", fast_async: true, error_code: "NOT_LOGGED_IN", logged_in: false, message: sendRes.error || "Muse 未登录" };
      }
      return { status: "failed", fast_async: true, error_code: "SEND_FAILED", message: sendRes.error || "快派指令发送失败" };
    }

    const sentAtMs = Date.now();
    const observeSec = Math.max(5, Math.min(60, Number(task.observe_sec || 20)));
    let threadUrl = _readCleanThreadUrl();
    let clickedAllowOnce = false;
    liveStatusText = `快派观察 (${observeSec}s)`;
    updatePanelToggleBadge();
    emit({
      task_id: task.task_id,
      row: task.row,
      status: "running",
      phase: "observing",
      thread_url: threadUrl,
      message: `已发送指令，进入 ${observeSec} 秒短观察窗（检测额度/允许弹窗）...`
    });

    const obsDeadline = sentAtMs + observeSec * 1000;
    while (!isStopRequested && Date.now() < obsDeadline) {
      const curUrl = _readCleanThreadUrl();
      if (curUrl && !curUrl.toLowerCase().includes("/thread/new")) {
        threadUrl = curUrl;
      }
      const loginNow = detectMuseLoginState();
      if (loginNow.loggedIn === false) {
        return {
          status: "failed",
          fast_async: true,
          error_code: "NOT_LOGGED_IN",
          logged_in: false,
          thread_url: threadUrl,
          message: loginNow.reason || "观察窗内检测到 Muse 退出登录"
        };
      }
      const snap = inspectMuseReplySnapshot(baselineAssistantCount, baselineVideoCardCount, sentAtMs);
      if (snap.kind === "QUOTA_EXHAUSTED") {
        const cooldownUntilMs = snap.resetAtMs > Date.now() ? snap.resetAtMs : (Date.now() + 7 * 24 * 3600 * 1000);
        saveCooldownState(cooldownUntilMs, snap.reason || "Muse 额度已用完");
        return {
          status: "failed",
          fast_async: true,
          error_code: "QUOTA_EXHAUSTED",
          quota_exhausted: true,
          reset_at_ts: Math.floor(cooldownUntilMs / 1000),
          thread_url: threadUrl,
          message: snap.reason || "观察窗内检测到额度耗尽"
        };
      }
      if (snap.kind === "MODERATION_BLOCKED") {
        return {
          status: "failed",
          fast_async: true,
          error_code: "MODERATION_BLOCKED",
          moderation_blocked: true,
          thread_url: threadUrl,
          message: snap.reason || "观察窗内触发内容审核限制"
        };
      }
      if (snap.kind === "ACCOUNT_RESTRICTED") {
        return {
          status: "failed",
          fast_async: true,
          error_code: snap.errorCode || "ACCOUNT_RESTRICTED",
          account_restricted: true,
          thread_url: threadUrl,
          message: snap.reason || "账号受限"
        };
      }
      if (!clickedAllowOnce && tryClickMusePermissionAllowButton()) {
        clickedAllowOnce = true;
      }
      await delay(1500);
    }

    // 发完观察期后、关闭窗口前，再补发一句防偷懒催促
    const nudgeText = String(task.nudge_text || "").trim();
    if (task.send_nudge !== false && nudgeText && !isStopRequested) {
      liveStatusText = "补发催促中";
      updatePanelToggleBadge();
      emit({
        task_id: task.task_id,
        row: task.row,
        status: "running",
        phase: "nudging",
        thread_url: threadUrl,
        message: "正在补发防偷懒催促指令..."
      });
      await fillComposerAndSend(nudgeText, { expectedAttachments: 0 });
      await delay(2500);
      const afterNudgeUrl = _readCleanThreadUrl();
      if (afterNudgeUrl && !afterNudgeUrl.toLowerCase().includes("/thread/new")) {
        threadUrl = afterNudgeUrl;
      }
    }

    const elapsedSec = Math.round((Date.now() - sentAtMs) / 1000);
    pushLog(`🚀 [${label}] 极速快派已完成（观察 ${observeSec}s + 催促），交由 Muse 云端执行并填表`);
    return {
      status: "dispatched",
      fast_async: true,
      thread_url: threadUrl,
      muse_name: String(task.assigned_muse_name || ""),
      clicked_allow: clickedAllowOnce,
      elapsed_sec: elapsedSec,
      message: "已完成发单、观察窗与催促，交由 Muse 云端执行并填表"
    };
  }

  async function executeSingleMuseTask(task, { statusHook = null, retryAttempt = 0 } = {}) {
    if (task && String(task.dispatch_mode || "").toLowerCase() === "fast_async") {
      return executeFastAsyncMuseTask(task, { statusHook });
    }
    const label = task.segment_name || task.name || getTaskDisplayFilename(task);
    const maxRetries = Math.max(0, Number(settings.retryOnTempError ?? 2));
    currentActiveTask = task;
    persistLastTaskMeta(task);
    const emit = (st) => {
      if (st && st.phase) {
        currentTaskPhase = String(st.phase);
      }
      try { statusHook?.(st); } catch (_) {}
    };

    const retryOrFail = async (errorCode, message, { clearComposer = false, backoffMs = 6000 } = {}) => {
      if (retryAttempt < maxRetries && !isStopRequested && !isDrainStopRequested) {
        const waitSec = Math.round(backoffMs / 1000);
        const nextTry = retryAttempt + 1;
        pushLog(`🔄 [${label}] ${message}，等待 ${waitSec} 秒后自动重试 (${nextTry}/${maxRetries})...`, "warn");
        liveStatusText = `重试等待 (${nextTry}/${maxRetries})`;
        updatePanelToggleBadge();
        emit({
          task_id: task.task_id,
          row: task.row,
          status: "running",
          phase: "retrying",
          message: `${message}，${waitSec}s 后自动重试 (${nextTry}/${maxRetries})...`
        });
        if (clearComposer) {
          clearComposerTextarea();
          await clearExistingAttachments();
        }
        await delay(backoffMs);
        if (isStopRequested || isDrainStopRequested) {
          return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };
        }
        return executeSingleMuseTask(task, { statusHook, retryAttempt: nextTry });
      }
      return { status: "failed", error_code: errorCode, message };
    };

    const loginCheck = detectMuseLoginState();
    if (loginCheck.loggedIn === false) {
      return {
        status: "failed",
        error_code: "NOT_LOGGED_IN",
        logged_in: false,
        message: loginCheck.reason || "Muse 页面未登录"
      };
    }

    const preQuota = detectMusePageQuotaExhausted();
    if (preQuota && preQuota.exhausted) {
      saveCooldownState(preQuota.resetAtMs, preQuota.reason);
      pushLog(`❄️ [${label}] 上传前已检测到 7 天/使用上限：${preQuota.reason}`, "warn");
      return {
        status: "failed",
        error_code: "QUOTA_EXHAUSTED",
        quota_exhausted: true,
        reset_at_raw: "",
        reset_at_ts: Math.floor(preQuota.resetAtMs / 1000),
        message: preQuota.reason
      };
    }

    const imagePaths = extractOrderedImagePaths(task);

    // 接单后立即发送 accepted 信号：兼容当前桌面端立刻释放跨窗口全局锁，让其余健康 Muse 窗口并行发车（本账号单任务串行锁依然有效）
    if (retryAttempt === 0) {
      emit({
        task_id: task.task_id,
        row: task.row,
        status: "running",
        phase: "accepted",
        message: `已接单（${imagePaths.length}图），正在激活窗口并检测页面...`
      });
    }

    // 执行任务前先激活窗口，防止后台页长期未渲染导致输入框/上传控件卡住
    await activateMuseWindow("开始执行任务前激活", { force: true });

    const readyInfo = await waitForComposerReady(30000, {
      needFileInput: imagePaths.length > 0,
      onProgress: (msg) => emit({ task_id: task.task_id, row: task.row, status: "running", phase: "accepted", message: msg })
    });
    if (!readyInfo || !readyInfo.ok) {
      if (readyInfo?.stopped || isStopRequested) {
        return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };
      }
      const latestLogin = detectMuseLoginState();
      if (readyInfo?.notLoggedIn || latestLogin.loggedIn === false) {
        return {
          status: "failed",
          error_code: "NOT_LOGGED_IN",
          logged_in: false,
          message: readyInfo?.reason || latestLogin.reason || "Muse 页面未登录"
        };
      }
      const readyReason = (readyInfo?.hasTextarea && !readyInfo?.hasFileInput)
        ? "30 秒内未检测到 Muse 文件上传控件 (input[type=file])，可能页面连接未就绪"
        : "30 秒内未检测到 Muse 输入框，页面可能白屏或加载卡住";

      // 首次遇到页面/控件未就绪时，自动强制刷新重进 /thread/new 一次自救（绝不对着死页原地干等 3 轮）
      if (!task._pageReloaded && !isStopRequested) {
        pushLog(`🔄 [${label}] ${readyReason}，自动刷新重进空白旁聊自救 (1/1)...`, "warn");
        emit({
          task_id: task.task_id,
          row: task.row,
          status: "running",
          phase: "reloading",
          message: `${readyReason}，正在自动刷新 /thread/new 重试...`
        });
        return { status: "__RELOAD_PAGE__", error_code: "PAGE_NOT_READY", message: readyReason };
      }
      // 刷新后最多再轻等重试 1 次，仍不行则快速失败交由桌面端换号/重开
      if (retryAttempt < 1 && !isStopRequested) {
        return retryOrFail("PAGE_NOT_READY", readyReason, { backoffMs: 4000 });
      }
      return { status: "failed", error_code: "PAGE_NOT_READY", message: readyReason };
    }

    let uploadedCount = 0;
    if (imagePaths.length > 0) {
      liveStatusText = `上传 ${imagePaths.length} 张参考图`;
      updatePanelToggleBadge();
      emit({ task_id: task.task_id, row: task.row, status: "running", phase: "uploading", message: `正在按序上传 ${imagePaths.length} 张参考图...` });
      const upRes = await uploadMuseImagesInOrder(imagePaths, {
        onProgress: (msg) => {
          liveStatusText = `上传参考图`;
          updatePanelToggleBadge();
          emit({ task_id: task.task_id, row: task.row, status: "running", phase: "uploading", message: msg });
        }
      });
      if (!upRes.ok) {
        if (isStopRequested) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };
        const loginAfterUp = detectMuseLoginState();
        if (loginAfterUp.loggedIn === false) {
          return { status: "failed", error_code: "NOT_LOGGED_IN", logged_in: false, message: loginAfterUp.reason || "Muse 页面未登录" };
        }
        return retryOrFail("UPLOAD_FAILED", upRes.error || "参考图上传失败", { clearComposer: true, backoffMs: 6000 });
      }
      uploadedCount = upRes.count;
    }

    const wrappedPrompt = buildMuseWrappedPrompt(task, uploadedCount);
    if (!wrappedPrompt) {
      return { status: "failed", error_code: "EMPTY_PROMPT", message: "视频提示词为空" };
    }

    const baselineAssistantCount = getAssistantBubbles().length;
    const baselineVideoCardCount = getChatVideoCards().length;

    liveStatusText = `等待发送 (${label})`;
    updatePanelToggleBadge();
    pushLog(`🚀 [${label}] 填入指令并等待上传就绪后发送（${uploadedCount} 图 · ${task.duration || settings.defaultDuration}s）...`);
    emit({
      task_id: task.task_id,
      row: task.row,
      status: "running",
      phase: "sending",
      message: `正在填入指令并确认发送（${uploadedCount}图）...`
    });

    const sendRes = await fillComposerAndSend(wrappedPrompt, {
      expectedAttachments: uploadedCount,
      onProgress: (msg) => {
        liveStatusText = `等待发送就绪`;
        updatePanelToggleBadge();
        emit({ task_id: task.task_id, row: task.row, status: "running", phase: "sending", message: msg });
      }
    });
    if (!sendRes.ok) {
      if (isStopRequested) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };
      const loginAfterSend = detectMuseLoginState();
      if (sendRes.notLoggedIn || loginAfterSend.loggedIn === false) {
        return { status: "failed", error_code: "NOT_LOGGED_IN", logged_in: false, message: sendRes.error || loginAfterSend.reason || "Muse 页面未登录" };
      }
      return retryOrFail("SEND_FAILED", sendRes.error || "发送提示词未生效", { clearComposer: true, backoffMs: 6000 });
    }

    // 只有在确认消息已真正发出后，才推进到 generating 阶段（并通知桌面端释放提交锁）！
    const sentAtMs = Date.now();
    liveStatusText = `生成中 (${label})`;
    updatePanelToggleBadge();
    emit({
      task_id: task.task_id,
      row: task.row,
      status: "running",
      phase: "generating",
      message: `已确认发出指令（${uploadedCount}图），等待 Muse 生成视频...`
    });

    const waitRes = await waitForMuseGenerationResult(
      baselineAssistantCount,
      baselineVideoCardCount,
      sentAtMs,
      (elapsedSec, hint) => {
        emit({
          task_id: task.task_id,
          row: task.row,
          status: "running",
          phase: "generating",
          elapsed_sec: elapsedSec,
          message: `Muse 生成中 (${elapsedSec}s) · ${hint.slice(0, 48)}`
        });
      }
    );

    if (waitRes.kind === "CANCELLED") {
      return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };
    }

    if (waitRes.kind === "QUOTA_EXHAUSTED") {
      const isWeekly = MUSE_WEEKLY_HINT_RE.test(String(waitRes.reason || ""));
      const cooldownUntilMs = waitRes.resetAtMs > Date.now()
        ? waitRes.resetAtMs
        : (Date.now() + (isWeekly ? 7 : 1) * 24 * 3600 * 1000);
      saveCooldownState(cooldownUntilMs, waitRes.reason || "Muse 视频生成额度已耗尽");
      pushLog(`❄️ [${label}] 检测到额度耗尽：${waitRes.reason}`, "warn");
      try { if (typeof desktopSendFn === "function" && isDesktopConnected()) desktopSendFn({ type: "online", platform: "muse", muse_cooldown: true, muse_cooldown_until: Math.floor(cooldownUntilMs / 1000), muse_cooldown_reason: waitRes.reason || "", free_quota_available: false }); } catch (_) {}
      return {
        status: "failed",
        error_code: "QUOTA_EXHAUSTED",
        quota_exhausted: true,
        reset_at_raw: waitRes.resetAtRaw || "",
        reset_at_ts: Math.floor(cooldownUntilMs / 1000),
        message: waitRes.reason || "Muse 视频生成额度已用完"
      };
    }

    if (waitRes.kind === "MODERATION_BLOCKED") {
      pushLog(`⚠️ [${label}] 触发内容审核拦截（不冷却账号）：${waitRes.reason}`, "warn");
      return {
        status: "failed",
        error_code: "MODERATION_BLOCKED",
        moderation_blocked: true,
        message: waitRes.reason || "触发内容审核拦截"
      };
    }

    if (waitRes.kind === "ACCOUNT_RESTRICTED") {
      pushLog(`🚫 [${label}] 账号受限或登录失效：${waitRes.reason}`, "error");
      return {
        status: "failed",
        error_code: waitRes.errorCode || "ACCOUNT_RESTRICTED",
        logged_in: waitRes.errorCode === "NOT_LOGGED_IN" ? false : undefined,
        account_restricted: true,
        message: waitRes.reason || "Muse 账号受限"
      };
    }

    if (waitRes.kind === "RETRYABLE_ERROR") {
      return retryOrFail(
        waitRes.errorCode || "RETRYABLE_ERROR",
        `临时错误（${waitRes.reason || "视频生成失败"}）`,
        { clearComposer: true, backoffMs: 8000 }
      );
    }

    if (waitRes.kind === "OK" && waitRes.videoCard) {
      liveStatusText = `保存 MP4 (${label})`;
      updatePanelToggleBadge();
      emit({ task_id: task.task_id, row: task.row, status: "running", phase: "downloading", message: "视频已生成，正在拉取并直接写入目标路径..." });

      try {
        const { blob } = await extractVideoBlobFromCard(waitRes.videoCard, {
          task,
          onProgress: (msg) => emit({ task_id: task.task_id, row: task.row, status: "running", phase: "downloading", message: msg })
        });
        task._blob = blob;
        const targetPath = String(task.target_video_path || "").trim();
        const fname = getTaskDisplayFilename(task);

        if (targetPath && !isDesktopConnected()) {
          await waitForDesktopBridge(12000);
        }

        if (isDesktopConnected() && targetPath) {
          const saveRes = await uploadBlobToDesktopTarget(blob, targetPath, {
            onProgress: (msg) => emit({ task_id: task.task_id, row: task.row, status: "running", phase: "downloading", message: msg })
          });
          if (saveRes.success) {
            const mb = ((saveRes.size || blob.size) / (1024 * 1024)).toFixed(2);
            pushLog(`✅ [${label}] 已直写目标路径 (${mb} MB)：${saveRes.saved_path}`);
            return {
              status: "success",
              direct_saved: true,
              saved_path: saveRes.saved_path,
              target_video_path: saveRes.saved_path,
              download_path: saveRes.saved_path,
              file_size: saveRes.size || blob.size,
              elapsed_sec: Math.round((Date.now() - sentAtMs) / 1000),
              message: `已完成并直存 (${mb} MB)`
            };
          }
          pushLog(`⚠️ [${label}] 桌面直传 3 次均失败 (${saveRes.error})，回退浏览器保存`, "warn");
        }

        // 独立单机模式或未传 target_video_path 时，直接触发浏览器下载
        triggerBrowserBlobDownload(blob, fname);
        const mb = (blob.size / (1024 * 1024)).toFixed(2);
        pushLog(`✅ [${label}] 已触发浏览器保存 ${fname} (${mb} MB)`);
        return {
          status: "success",
          direct_saved: false,
          video_filename: fname,
          download_path: task.download_path || targetPath || fname,
          file_size: blob.size,
          elapsed_sec: Math.round((Date.now() - sentAtMs) / 1000),
          message: `已保存 ${fname} (${mb} MB)`
        };
      } catch (dlErr) {
        return {
          status: "failed",
          error_code: "VIDEO_EXTRACT_FAILED",
          message: `视频提取或写入失败: ${dlErr?.message || dlErr}`
        };
      }
    }

    return { status: "failed", error_code: "UNKNOWN", message: "未获取到有效视频结果" };
  }

  async function runQueue(tasks, { batchId = "", isHosted = false, statusHook = null, startIndex = 0 } = {}) {
    if (runningPromise) return runningPromise;

    let drainStoppedFlag = false;
    const runner = (async () => {
      isStopRequested = false;
      isDrainStopRequested = false;
      currentTaskPhase = "idle";
      isPaused = false;
      state.isRunning = true;
      setKeepAwake(true);
      syncStopButtonAppearance();
      updatePanelToggleBadge();
      renderQueueTable();

      const results = [];
      let quotaExhausted = false;
      let quotaMeta = null;

      try {
        for (let idx = startIndex; idx < tasks.length; idx++) {
          state.currentIndex = idx;
          while (isPaused && !isStopRequested && !isDrainStopRequested) {
            liveStatusText = "已暂停";
            updatePanelToggleBadge();
            await delay(400);
          }
          if (isStopRequested || isDrainStopRequested) break;

          const t = tasks[idx];
          if (!t || t.status === "success" || t.status === "dispatched") continue;
          if (batchId && !t.batch_id) t.batch_id = batchId;
          persistLastTaskMeta(t);

          const isFastAsyncTask = String(t.dispatch_mode || "").toLowerCase() === "fast_async";
          // 若当前不是空白的 /thread/new，先激活当前窗口再持久化待续状态并跳往干净的新旁聊页面（防止后台切页卡死！）
          if (settings.autoNewThread && !isCleanNewThreadPage() && !isFastAsyncTask) {
            await activateMuseWindow("切往新旁聊窗口前激活", { force: true });
            pushLog(`🆕 切往全新空白侧边栏 (${MUSE_NEW_THREAD_URL}) 执行下一条...`);
            savePendingResume({
              batchId,
              isHosted,
              currentIndex: idx,
              tasks: tasks.map((x) => ({ ...x, _blob: undefined }))
            });
            saveLocalState();
            navigateToNewThread();
            return { navigatedForNext: true, results };
          }

          t.status = "running";
          t.message = "准备执行...";
          upsertHistoryTask(t);
          saveLocalState();
          renderQueueTable();

          const res = await executeSingleMuseTask(t, { statusHook });
          if (res && res.status === "__RELOAD_PAGE__") {
            if (isStopRequested || isDrainStopRequested) break;
            await activateMuseWindow("刷新空白旁聊自救前激活", { force: true });
            t._pageReloaded = true;
            t.status = "pending";
            t.message = "自动刷新重进空白旁聊自救中...";
            savePendingResume({
              batchId,
              isHosted,
              currentIndex: idx,
              tasks: tasks.map((x) => ({ ...x, _blob: undefined }))
            });
            saveLocalState();
            navigateToNewThread(true);
            return { navigatedForNext: true, results };
          }
          t.status = res.status;
          t.message = res.message || "";
          t.error_code = res.error_code || "";
          if (res.saved_path) t.saved_path = res.saved_path;
          upsertHistoryTask(t);
          saveLocalState();
          renderQueueTable();

          const payload = {
            task_id: t.task_id || "",
            row: t.row,
            line: t.line,
            segment_name: t.segment_name || t.name || "",
            target_video_path: res.saved_path || t.target_video_path || "",
            download_path: res.saved_path || t.download_path || t.target_video_path || "",
            ...res
          };
          results.push(payload);
          try { statusHook?.(payload); } catch (_) {}

          if (res.quota_exhausted || res.error_code === "QUOTA_EXHAUSTED") {
            quotaExhausted = true;
            quotaMeta = res;
            break;
          }
          if (res.account_restricted || res.error_code === "NOT_LOGGED_IN") {
            break;
          }
          if (isStopRequested || isDrainStopRequested) break;

          // 如果后面还有任务，短暂缓冲后通过下一次循环跳去 /thread/new
          if (idx + 1 < tasks.length) {
            await delay(1200);
          }
        }
      } finally {
        const wasDrainStopped = isDrainStopRequested;
        drainStoppedFlag = wasDrainStopped;
        state.isRunning = false;
        isDrainStopRequested = false;
        currentTaskPhase = "idle";
        currentActiveTask = null;
        liveStatusText = quotaExhausted ? "额度耗尽(冷却)" : (wasDrainStopped ? "已收尾停止" : "空闲就绪");
        setKeepAwake(isDesktopConnected() ? "passive" : false);
        runningPromise = null;
        saveLocalState();
        renderQueueTable();
        syncStopButtonAppearance();
        updatePanelToggleBadge();
      }

      return {
        navigatedForNext: false,
        stopped: isStopRequested,
        drain_stopped: drainStoppedFlag,
        quota_exhausted: quotaExhausted,
        fast_async: results.some((r) => r && r.fast_async === true),
        ...(quotaMeta ? {
          error_code: "QUOTA_EXHAUSTED",
          reset_at_raw: quotaMeta.reset_at_raw || "",
          reset_at_ts: quotaMeta.reset_at_ts || 0,
          message: quotaMeta.message || ""
        } : {}),
        results
      };
    })();

    runningPromise = runner;
    return runner;
  }

  // ----------------------------------------------------
  // 9. 悬浮控制台 UI（100% 对标 Google Flow：悬浮球 + 单机 JSON/剪贴板导入 + 队列 + 日志 + 设置）
  // ----------------------------------------------------
  function showToast(msg, duration = 3000) {
    try {
      let el = document.getElementById("flowcue-muse-toast");
      if (!el) {
        el = document.createElement("div");
        el.id = "flowcue-muse-toast";
        el.style.cssText = "position:fixed;top:16px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#0F172A;color:#F8FAFC;padding:9px 18px;border-radius:10px;font-size:13px;font-weight:600;box-shadow:0 8px 24px rgba(15,23,42,.35);border:1px solid rgba(99,102,241,.45);transition:opacity .25s;";
        document.body.appendChild(el);
      }
      el.textContent = String(msg || "");
      el.style.opacity = "1";
      clearTimeout(el._t);
      el._t = setTimeout(() => { el.style.opacity = "0"; }, duration);
    } catch (_) {}
  }

  function parseImportedJsonText(rawText) {
    const txt = String(rawText || "").trim();
    if (!txt) throw new Error("导入内容为空");
    const parsed = JSON.parse(txt);
    const list = [];
    const pushItem = (obj, idx) => {
      if (!obj || typeof obj !== "object") return;
      const prompt = String(obj.prompt || obj.text || obj.positive_prompt || "").trim();
      if (!prompt) return;
      list.push({
        task_id: String(obj.task_id || `muse_local_${Date.now()}_${idx}`),
        segment_name: String(obj.segment_name || obj.name || obj.title || `任务_${idx + 1}`),
        prompt,
        duration: Number(obj.duration || settings.defaultDuration || 10),
        aspect_ratio: String(obj.aspect_ratio || settings.defaultAspectRatio || "9:16"),
        input_source: String(obj.input_source || "assets"),
        reference_images: Array.isArray(obj.reference_images) ? obj.reference_images : (Array.isArray(obj.images) ? obj.images : []),
        local_image_path: obj.local_image_path || "",
        target_video_path: obj.target_video_path || "",
        is_talking_head: !!obj.is_talking_head,
        status: "pending",
        message: ""
      });
    };
    if (Array.isArray(parsed)) {
      parsed.forEach((it, i) => {
        if (Array.isArray(it?.tasks)) it.tasks.forEach((sub, j) => pushItem(sub, i * 100 + j));
        else pushItem(it, i);
      });
    } else if (Array.isArray(parsed.tasks)) {
      parsed.tasks.forEach((it, i) => pushItem(it, i));
    } else if (Array.isArray(parsed.segments)) {
      parsed.segments.forEach((it, i) => pushItem(it, i));
    } else {
      pushItem(parsed, 0);
    }
    if (!list.length) throw new Error("未在 JSON 中找到包含 prompt 的有效任务");
    return list;
  }

  function updatePanelToggleBadge() {
    const btn = document.getElementById("muse-panel-toggle-btn");
    if (!btn) return;
    const dot = btn.querySelector(".fc-muse-dot");
    const lbl = btn.querySelector(".fc-muse-lbl");
    const cooling = isLocalCooldownActive();
    const login = detectMuseLoginState();

    let color = "#94A3B8";
    let text = "FlowCue Muse";
    if (login.loggedIn === false) {
      color = "#EF4444";
      text = "Muse 未登录";
    } else if (cooling) {
      color = "#0EA5E9";
      text = "Muse 冷却中";
    } else if (state.isRunning) {
      color = "#8B5CF6";
      text = liveStatusText;
    } else if (desktopConnected) {
      color = isSecondaryTab ? "#F59E0B" : "#10B981";
      text = isSecondaryTab ? "Muse 副页" : `Muse 已连${bridgeIdentity.instance_id ? " · " + bridgeIdentity.instance_id : ""}`;
    } else {
      color = "#64748B";
      text = "Muse 离线(单机)";
    }
    if (dot) dot.style.background = color;
    if (lbl) lbl.textContent = text;

    const stEl = document.getElementById("fc-muse-conn-badge");
    if (stEl) {
      const acct = readMuseAccountInfo();
      stEl.textContent = `${desktopConnected ? "🟢 已连桌面" : "⚪ 单机模式"} ｜ ${acct.quota_text}${isSecondaryTab ? " (副标签页)" : ""}`;
    }
  }

  function renderQueueTable() {
    const box = document.getElementById("fc-muse-queue-list");
    if (!box) return;
    const items = state.tasks.length ? state.tasks : state.history.slice(0, 20);
    if (!items.length) {
      setSafeHTML(box, '<div style="color:#94A3B8;font-size:12px;padding:18px;text-align:center;">暂无任务（支持桌面端全自动托管，或点击上方「📋 剪贴板导入」单机批量跑）</div>');
      return;
    }
    const statusMap = {
      pending: ["⏳ 待执行", "#64748B"],
      running: ["🎬 生成中", "#6366F1"],
      success: ["✅ 已完成", "#10B981"],
      failed: ["❌ 失败", "#EF4444"],
      stopped: ["⏹ 已停", "#94A3B8"]
    };
    const rows = items.map((t, i) => {
      const [stText, stColor] = statusMap[t.status] || [t.status || "待执行", "#64748B"];
      const name = escHtml(t.segment_name || t.name || getTaskDisplayFilename(t));
      const msg = escHtml(t.message || "");
      const imgCnt = extractOrderedImagePaths(t).length;
      const retryBtn = (t.status === "failed" || t.status === "stopped")
        ? `<button data-muse-retry="${i}" style="border:none;background:#EEF2FF;color:#4F46E5;border-radius:4px;padding:2px 6px;font-size:11px;cursor:pointer;">重试</button>`
        : "";
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;border-bottom:1px solid #F1F5F9;font-size:12px;">
          <div style="min-width:0;flex:1;">
            <div style="font-weight:600;color:#1E293B;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${i + 1}. ${name} <span style="font-weight:400;color:#64748B;">(${t.duration || 10}s · ${imgCnt}图)</span></div>
            ${msg ? `<div style="color:#64748B;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${msg}">${msg}</div>` : ""}
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
            <span style="color:${stColor};font-weight:600;font-size:11px;">${stText}</span>
            ${retryBtn}
          </div>
        </div>
      `;
    }).join("");
    setSafeHTML(box, rows);
    box.querySelectorAll("[data-muse-retry]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-muse-retry"));
        const target = items[idx];
        if (!target || runningPromise) return;
        target.status = "pending";
        target.message = "";
        if (!state.tasks.includes(target)) state.tasks = [target];
        runQueue(state.tasks, { isHosted: false });
      });
    });
  }

  function renderLogs() {
    const box = document.getElementById("fc-muse-log-box");
    if (!box) return;
    const html = state.logs.slice(-60).map((l) => {
      const col = l.level === "error" ? "#FCA5A5" : (l.level === "warn" ? "#FCD34D" : "#E2E8F0");
      return `<div style="color:${col};line-height:1.45;word-break:break-all;">[${escHtml(l.ts)}] ${escHtml(l.msg)}</div>`;
    }).join("");
    setSafeHTML(box, html);
    box.scrollTop = box.scrollHeight;
  }

  function mountUi() {
    if (typeof document === "undefined" || !document.body) return;
    if (document.getElementById("muse-panel-root")) {
      updatePanelToggleBadge();
      return;
    }

    const root = document.createElement("div");
    root.id = "muse-panel-root";
    root.style.cssText = "position:fixed;right:14px;bottom:84px;z-index:2147483640;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Microsoft YaHei',sans-serif;";

    setSafeHTML(root, `
      <button id="muse-panel-toggle-btn" title="展开/收起 FlowCue Muse 控制台" style="display:flex;align-items:center;gap:7px;padding:7px 13px;border-radius:999px;border:1px solid rgba(99,102,241,.4);background:rgba(15,23,42,.92);color:#F8FAFC;font-size:12px;font-weight:600;cursor:pointer;box-shadow:0 6px 20px rgba(15,23,42,.28);backdrop-filter:blur(8px);">
        <span class="fc-muse-dot" style="width:8px;height:8px;border-radius:50%;background:#94A3B8;display:inline-block;"></span>
        <span class="fc-muse-lbl">FlowCue Muse</span>
      </button>

      <div id="fc-muse-panel" style="display:none;position:fixed;right:14px;bottom:126px;width:390px;max-height:76vh;background:#FFFFFF;border:1px solid #E2E8F0;border-radius:14px;box-shadow:0 16px 40px rgba(15,23,42,.22);overflow:hidden;flex-direction:column;">
        <div style="display:flex;align-items:center;justify-content:space-between;padding:10px 14px;background:linear-gradient(135deg,#4F46E5,#7C3AED);color:#FFF;">
          <div>
            <div style="font-size:13px;font-weight:700;">✨ FlowCue Muse 自动化桥接 v${MUSE_SCRIPT_VERSION}</div>
            <div id="fc-muse-conn-badge" style="font-size:11px;opacity:.9;margin-top:2px;">初始化中...</div>
          </div>
          <button id="fc-muse-close-btn" style="border:none;background:rgba(255,255,255,.18);color:#FFF;width:24px;height:24px;border-radius:6px;cursor:pointer;font-size:13px;">✕</button>
        </div>

        <div style="display:flex;flex-wrap:wrap;gap:6px;padding:9px 12px;background:#F8FAFC;border-bottom:1px solid #E2E8F0;">
          <button id="fc-muse-clip-run" style="border:none;background:#4F46E5;color:#FFF;border-radius:6px;padding:5px 9px;font-size:11px;font-weight:600;cursor:pointer;">📋 剪贴板一键开跑</button>
          <button id="fc-muse-import-btn" style="border:1px solid #CBD5E1;background:#FFF;color:#334155;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">📥 导入JSON</button>
          <button id="fc-muse-start-btn" style="border:none;background:#10B981;color:#FFF;border-radius:6px;padding:5px 8px;font-size:11px;font-weight:600;cursor:pointer;">▶️ 开始</button>
          <button id="fc-muse-pause-btn" style="border:1px solid #CBD5E1;background:#FFF;color:#334155;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">⏸️ 暂停</button>
          <button id="fc-muse-stop-btn" style="border:none;background:#EF4444;color:#FFF;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">⏹ 停止</button>
          <button id="fc-muse-manual-dl-btn" title="兜底：提取当前对话最新生成的视频，自动改名并归位（桌面在线直存目标路径，离线则归入 FlowCue_Muse 文件夹）" style="border:none;background:#0D9488;color:#FFF;border-radius:6px;padding:5px 9px;font-size:11px;font-weight:600;cursor:pointer;">⬇️ 手动下载并归位</button>
          <button id="fc-muse-clear-cd" style="border:1px solid #CBD5E1;background:#FFF;color:#0284C7;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">❄️ 清冷却</button>
          <button id="fc-muse-new-btn" style="border:1px solid #CBD5E1;background:#FFF;color:#4F46E5;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">🆕 新旁聊</button>
        </div>

        <div id="fc-muse-import-area" style="display:none;padding:8px 12px;background:#F1F5F9;border-bottom:1px solid #E2E8F0;">
          <textarea id="fc-muse-import-txt" rows="4" placeholder="粘贴单套或多套任务 JSON..." style="width:100%;box-sizing:border-box;font-size:11px;border:1px solid #CBD5E1;border-radius:6px;padding:6px;resize:vertical;"></textarea>
          <div style="display:flex;justify-content:flex-end;gap:6px;margin-top:6px;">
            <button id="fc-muse-import-cancel" style="border:1px solid #CBD5E1;background:#FFF;border-radius:5px;padding:3px 9px;font-size:11px;cursor:pointer;">取消</button>
            <button id="fc-muse-import-ok" style="border:none;background:#4F46E5;color:#FFF;border-radius:5px;padding:3px 10px;font-size:11px;font-weight:600;cursor:pointer;">确认导入</button>
          </div>
        </div>

        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;padding:6px 12px;font-size:11px;color:#475569;border-bottom:1px solid #F1F5F9;">
          <label style="display:flex;align-items:center;gap:4px;cursor:pointer;">
            <input id="fc-muse-chk-wrap" type="checkbox" ${settings.enableControlWrapper ? "checked" : ""}> 信标回执
          </label>
          <label style="display:flex;align-items:center;gap:3px;">
            超时 <input id="fc-muse-inp-timeout" type="number" min="3" max="30" value="${settings.waitTimeoutMin}" style="width:38px;border:1px solid #CBD5E1;border-radius:4px;padding:1px 3px;font-size:11px;"> 分
          </label>
          <label style="display:flex;align-items:center;gap:3px;" title="弱网上传/发送/临时异常自动重试次数">
            重试 <input id="fc-muse-inp-retry" type="number" min="0" max="5" value="${settings.retryOnTempError}" style="width:34px;border:1px solid #CBD5E1;border-radius:4px;padding:1px 3px;font-size:11px;"> 次
          </label>
          <button id="fc-muse-clear-q" style="border:none;background:transparent;color:#94A3B8;font-size:11px;cursor:pointer;">清空</button>
        </div>

        <div id="fc-muse-queue-list" style="max-height:220px;overflow-y:auto;background:#FFF;"></div>
        <div id="fc-muse-log-box" style="height:125px;overflow-y:auto;background:#0F172A;padding:7px 10px;font-family:Consolas,monospace;font-size:11px;"></div>
      </div>
    `);

    document.body.appendChild(root);

    const panel = document.getElementById("fc-muse-panel");
    const toggleBtn = document.getElementById("muse-panel-toggle-btn");
    const openPanel = () => { panel.style.display = "flex"; renderQueueTable(); renderLogs(); updatePanelToggleBadge(); };
    const closePanel = () => { panel.style.display = "none"; };
    openPanelHandler = openPanel;

    toggleBtn.addEventListener("click", () => {
      if (panel.style.display === "none") openPanel();
      else closePanel();
    });
    document.getElementById("fc-muse-close-btn").addEventListener("click", closePanel);

    document.getElementById("fc-muse-clip-run").addEventListener("click", async () => {
      try {
        const txt = await navigator.clipboard.readText();
        const imported = parseImportedJsonText(txt);
        state.tasks = imported;
        state.currentIndex = 0;
        saveLocalState();
        renderQueueTable();
        showToast(`✅ 已导入 ${imported.length} 条任务，立即开跑！`);
        runQueue(state.tasks, { isHosted: false });
      } catch (e) {
        showToast(`❌ 剪贴板导入失败: ${e?.message || e}`, 4000);
      }
    });

    const importArea = document.getElementById("fc-muse-import-area");
    document.getElementById("fc-muse-import-btn").addEventListener("click", () => {
      importArea.style.display = importArea.style.display === "none" ? "block" : "none";
    });
    document.getElementById("fc-muse-import-cancel").addEventListener("click", () => { importArea.style.display = "none"; });
    document.getElementById("fc-muse-import-ok").addEventListener("click", () => {
      try {
        const txt = document.getElementById("fc-muse-import-txt").value;
        const imported = parseImportedJsonText(txt);
        state.tasks = imported;
        state.currentIndex = 0;
        saveLocalState();
        renderQueueTable();
        importArea.style.display = "none";
        showToast(`✅ 已导入 ${imported.length} 条任务`);
      } catch (e) {
        showToast(`❌ JSON 解析失败: ${e?.message || e}`, 4000);
      }
    });

    document.getElementById("fc-muse-start-btn").addEventListener("click", () => {
      if (runningPromise) {
        if (isPaused) { isPaused = false; showToast("▶️ 已继续执行"); }
        return;
      }
      if (!state.tasks.length) { showToast("请先导入任务或由桌面软件派发"); return; }
      runQueue(state.tasks, { isHosted: false });
    });
    document.getElementById("fc-muse-pause-btn").addEventListener("click", () => {
      isPaused = !isPaused;
      showToast(isPaused ? "⏸️ 已暂停（当前条完成后生效）" : "▶️ 已继续");
    });
    document.getElementById("fc-muse-stop-btn").addEventListener("click", () => {
      requestMuseStop({ force: false });
    });
    document.getElementById("fc-muse-manual-dl-btn").addEventListener("click", () => {
      manualDownloadAndFileLatestVideo();
    });
    document.getElementById("fc-muse-clear-cd").addEventListener("click", () => {
      clearCooldownState();
      pushLog("🔓 已手动清除本浏览器 Muse 冷却标记");
      if (typeof desktopSendFn === "function") desktopSendFn({ type: "online", ...readMuseAccountInfo() });
      showToast("🔓 已清除本地冷却标记");
    });
    document.getElementById("fc-muse-new-btn").addEventListener("click", () => navigateToNewThread());
    document.getElementById("fc-muse-clear-q").addEventListener("click", () => {
      if (runningPromise) { showToast("运行中无法清空队列"); return; }
      state.tasks = [];
      state.currentIndex = 0;
      saveLocalState();
      renderQueueTable();
    });
    document.getElementById("fc-muse-chk-wrap").addEventListener("change", (ev) => {
      settings.enableControlWrapper = !!ev.target.checked;
      saveSettings();
    });
    document.getElementById("fc-muse-inp-timeout").addEventListener("change", (ev) => {
      settings.waitTimeoutMin = Math.max(3, Math.min(30, Number(ev.target.value) || 15));
      saveSettings();
    });
    document.getElementById("fc-muse-inp-retry").addEventListener("change", (ev) => {
      const v = Number(ev.target.value);
      settings.retryOnTempError = isNaN(v) ? 2 : Math.max(0, Math.min(5, Math.round(v)));
      saveSettings();
    });

    renderQueueTable();
    renderLogs();
    syncStopButtonAppearance();
    updatePanelToggleBadge();
  }

  // ----------------------------------------------------
  // 10. 桌面端 WebSocket 全托管桥梁（100% 兼容 Flow / Dola 协议）
  // ----------------------------------------------------
  let bridgeWaiters = [];
  function waitForDesktopBridge(timeoutMs = 6000) {
    if (desktopConnected) return Promise.resolve(true);
    return new Promise((resolve) => {
      let done = false;
      const timer = setTimeout(() => { if (!done) { done = true; resolve(desktopConnected); } }, timeoutMs);
      bridgeWaiters.push(() => {
        if (!done) { done = true; clearTimeout(timer); resolve(true); }
      });
    });
  }

  function initMuseBridge() {
    if (window.__museBridgeInitialized) return;
    window.__museBridgeInitialized = true;

    const WS_ENDPOINTS = ["ws://127.0.0.1:18188", "ws://127.0.0.1:8000", "ws://localhost:8000", "ws://127.0.0.1:8765"];
    let endpointIdx = 0;
    let socket = null;
    let reconnectTimer = null;
    let bridgeActive = false;
    let handshakeVerified = false;
    let useNativeFallback = false;
    let fastReconnectRequested = false;
    const clientId = "ms_" + Math.random().toString(36).slice(2, 10);
    window.__museClientId = clientId;
    const pendingReads = new Map();
    const pendingChunks = new Map();
    let _applyingTitle = false;
    let _titleObserver = null;
    let _readinessTimer = null;
    let _unlinkedWatchTimer = null;
    let _lastReportedLoggedIn = undefined;

    let launchProfileId = readPersistedLaunchPid();
    try {
      const cachedIid = String(localStorage.getItem(CACHED_IID_KEY) || "").trim();
      if (cachedIid && /^FC-[0-9A-Z]{4,8}$/.test(cachedIid) && !bridgeIdentity.instance_id) {
        bridgeIdentity = { ...bridgeIdentity, instance_id: cachedIid };
      }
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
      if (_applyingTitle || !bridgeActive || !bridgeIdentity.instance_id || typeof document === "undefined") return;
      _applyingTitle = true;
      try {
        const rest = String(document.title || "").replace(/^📍+\s*/, "").replace(/^\[[^\]]+\]\s*/, "");
        const badge = `[${bridgeIdentity.instance_id}${bridgeIdentity.instance_name ? " " + bridgeIdentity.instance_name : ""}] `;
        const want = (locatePrefix ? "📍 " : "") + badge + rest;
        if (document.title !== want) document.title = want;
      } catch (_) {
      } finally {
        _applyingTitle = false;
      }
    }

    function ensureTitleBadgeObserver() {
      if (_titleObserver || typeof MutationObserver !== "function" || typeof document === "undefined") return;
      const targetNode = document.querySelector("title") || document.head || document.documentElement;
      if (!targetNode) return;
      try {
        _titleObserver = new MutationObserver(() => {
          if (_applyingTitle || !bridgeActive || !bridgeIdentity.instance_id) return;
          const cur = String(document.title || "");
          if (!cur.includes(`[${bridgeIdentity.instance_id}`)) {
            applyTitleBadge(false);
          }
        });
        _titleObserver.observe(targetNode, { childList: true, characterData: true, subtree: true });
      } catch (_) {}
    }

    function startReadinessWatcher() {
      if (_readinessTimer) return;
      if (getComposerTextarea() && detectMuseLoginState().loggedIn !== null) return;
      let ticks = 0;
      _readinessTimer = setInterval(() => {
        ticks++;
        if (socket == null || socket.readyState !== 1 || ticks > 35) {
          clearInterval(_readinessTimer);
          _readinessTimer = null;
          return;
        }
        const hasTa = !!getComposerTextarea();
        const li = detectMuseLoginState().loggedIn;
        if (hasTa || li !== null) {
          clearInterval(_readinessTimer);
          _readinessTimer = null;
          sendOnline();
        }
      }, 1000);
    }

    function startUnlinkedWatcher() {
      if (_unlinkedWatchTimer) return;
      _unlinkedWatchTimer = setInterval(() => {
        if (socket == null || socket.readyState !== 1) {
          clearInterval(_unlinkedWatchTimer);
          _unlinkedWatchTimer = null;
          return;
        }
        const li = detectMuseLoginState();
        if (li.loggedIn === false && _lastReportedLoggedIn !== false) {
          sendOnline();
        }
      }, 2000);
    }

    class RelayWebSocket {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this._id = "msws_" + Math.random().toString(36).slice(2, 9);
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
        setTimeout(() => { if (!this._acked) this._fireClose(1006, "relay-no-ack"); }, 1500);
        setTimeout(() => { if (this.readyState === 0) this._fireClose(1006, "relay-timeout"); }, 5000);
      }
      send(data) {
        if (this.readyState === 1) window.postMessage({ sender: "flow-main-ws", id: this._id, op: "send", data: String(data) }, this._postOrigin);
      }
      close() {
        if (this._closed || this.readyState >= 2) return;
        this.readyState = 2;
        try { window.postMessage({ sender: "flow-main-ws", id: this._id, op: "close" }, this._postOrigin); } catch (_) {}
        setTimeout(() => this._fireClose(1000, "client-close"), 250);
      }
    }

    async function loadIdentity(forceRefresh = false) {
      if (!forceRefresh && bridgeIdentity.instance_id && /^FC-[0-9A-Z]{4,8}$/.test(bridgeIdentity.instance_id)) {
        return bridgeIdentity;
      }
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const r = await Promise.race([sendToExtension("getInstanceInfo", {}), delay(2500).then(() => null)]);
          if (r && r.instance_id) {
            bridgeIdentity = {
              instance_id: r.instance_id,
              instance_name: r.instance_name || "",
              browser_session: r.browser_session || ""
            };
            try { localStorage.setItem(CACHED_IID_KEY, r.instance_id); } catch (_) {}
            if (bridgeActive) applyTitleBadge();
            return bridgeIdentity;
          }
        } catch (_) {}
        if (attempt === 0) await delay(600);
      }
      try {
        const cached = String(localStorage.getItem(CACHED_IID_KEY) || "").trim();
        if (cached && /^FC-[0-9A-Z]{4,8}$/.test(cached) && !bridgeIdentity.instance_id) {
          bridgeIdentity = { ...bridgeIdentity, instance_id: cached };
        }
      } catch (_) {}
      return bridgeIdentity;
    }

    function send(obj) {
      try {
        if (socket && socket.readyState === 1) {
          socket.send(JSON.stringify({
            platform: "muse",
            instance_id: bridgeIdentity.instance_id,
            instance_name: bridgeIdentity.instance_name,
            browser_session: bridgeIdentity.browser_session,
            ...(launchProfileId ? { launch_profile_id: launchProfileId } : {}),
            ...obj
          }));
        }
      } catch (_) {}
    }

    function sendOnline() {
      applyTitleBadge();
      const acct = readMuseAccountInfo();
      _lastReportedLoggedIn = acct.logged_in;
      send({
        type: "online",
        platform: "muse",
        mode: "muse",
        client_id: clientId,
        email: acct.account_name || "",
        name: acct.account_name || "",
        muse_detected_name: acct.muse_detected_name || acct.account_name || "",
        url: cleanCurrentUrl(),
        ext_version: MUSE_SCRIPT_VERSION,
        status: runningPromise ? "busy" : "idle",
        page_ready: !!getComposerTextarea(),
        credits: acct.logged_in === false ? 0 : (acct.muse_cooldown ? 0 : 100),
        logged_in: acct.logged_in,
        login_reason: acct.login_reason || "",
        free_quota_available: acct.free_quota_available,
        muse_cooldown: !!acct.muse_cooldown,
        muse_cooldown_until: acct.muse_cooldown_until || 0,
        muse_cooldown_reason: acct.muse_cooldown_reason || "",
        quota_text: acct.quota_text
      });
    }

    function markHandshakeVerified(wsUrl, serverMsg) {
      const firstConn = !desktopConnected;
      handshakeVerified = true;
      bridgeActive = true;
      desktopConnected = true;
      desktopSendFn = send;
      if (serverMsg && typeof serverMsg.media_http_url === "string" && serverMsg.media_http_url) {
        desktopMediaHttpUrl = serverMsg.media_http_url;
      }
      if (serverMsg && typeof serverMsg.media_token === "string" && serverMsg.media_token) {
        desktopMediaToken = serverMsg.media_token;
      }
      if (serverMsg && typeof serverMsg.client_id === "string" && serverMsg.client_id.includes("#")) {
        isSecondaryTab = true;
      }
      applyTitleBadge();
      ensureTitleBadgeObserver();
      if (!runningPromise) setKeepAwake("passive");
      updatePanelToggleBadge();
      while (bridgeWaiters.length) {
        const fn = bridgeWaiters.shift();
        try { fn(); } catch (_) {}
      }
      if (firstConn) {
        pushLog(`✅ 已连接 FlowCue 桌面软件 (${wsUrl})`);
        if (!getComposerTextarea() && detectMuseLoginState().loggedIn !== false) {
          // 刚打开的 Muse 标签页可能停在加载转圈，轻唤醒一次以完成 SPA 水合
          sendToExtension("focusMyTab", { silent: true, forceFocus: true }).catch(() => {});
        }
      }
    }

    desktopLocalImageReader = (filePath) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) { resolve(null); return; }
      const reqId = "ms_img_" + Math.random().toString(36).slice(2, 9);
      const timer = setTimeout(() => { pendingReads.delete(reqId); resolve(null); }, 25000);
      pendingReads.set(reqId, (msg) => { clearTimeout(timer); pendingReads.delete(reqId); resolve(msg); });
      send({ action: "read_local_image", request_id: reqId, path: String(filePath || "") });
    });

    desktopVideoChunkSender = (payload, timeoutMs = 30000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) { resolve({ success: false, error: "WebSocket 未连接" }); return; }
      const reqId = "ms_chk_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
      const timer = setTimeout(() => { pendingChunks.delete(reqId); resolve({ success: false, error: "桌面写入分片超时" }); }, timeoutMs);
      pendingChunks.set(reqId, (resp) => { clearTimeout(timer); pendingChunks.delete(reqId); resolve(resp || { success: false, error: "空响应" }); });
      send({ type: "flow_video_chunk", request_id: reqId, ...payload });
    });

    function scheduleReconnect(delayMs) {
      if (reconnectTimer) clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(() => { reconnectTimer = null; connect(); }, delayMs);
    }

    async function dispatchHostedRun(tasks, batchId) {
      const outcome = await runQueue(tasks, {
        batchId,
        isHosted: true,
        statusHook: (st) => {
          if (isDesktopConnected()) {
            send({ type: "hosted_task_status", platform: "muse", batch_id: batchId, client_id: clientId, ...st });
          }
        }
      });
      if (outcome && outcome.navigatedForNext) return;

      const notLoggedItem = (outcome?.results || []).find((r) => r && (r.error_code === "NOT_LOGGED_IN" || r.logged_in === false));
      if (notLoggedItem || outcome?.quota_exhausted) sendOnline();
      send({
        type: "hosted_batch_finished",
        platform: "muse",
        batch_id: batchId,
        client_id: clientId,
        ...(notLoggedItem ? { error_code: "NOT_LOGGED_IN", logged_in: false, login_reason: notLoggedItem.message || "" } : {}),
        ...(outcome || {})
      });

      // 单任务正常跑完且未耗尽额度（且非 fast_async 模式）：先激活当前窗口，再自动回到空白 /thread/new
      if (!outcome?.fast_async && !outcome?.quota_exhausted && !outcome?.stopped && !outcome?.drain_stopped && !notLoggedItem && settings.autoNewThread) {
        setTimeout(async () => {
          if (!runningPromise && !isCleanNewThreadPage()) {
            await activateMuseWindow("上条完成，切往新旁聊前激活", { force: true });
            if (!runningPromise && !isCleanNewThreadPage()) {
              navigateToNewThread();
            }
          }
        }, 600);
      }
    }

    async function handleMessage(msg, wsUrl) {
      const action = msg.action || msg.type;
      if (action === "read_local_image_response" && msg.request_id && pendingReads.has(msg.request_id)) {
        pendingReads.get(msg.request_id)?.(msg);
        return;
      }
      if (action === "flow_video_chunk_response" && msg.request_id && pendingChunks.has(msg.request_id)) {
        pendingChunks.get(msg.request_id)?.(msg);
        return;
      }
      if (action === "server_hello" || action === "pong" || msg.server === "FlowCue") {
        markHandshakeVerified(wsUrl, msg);
        if (action === "server_hello" || action === "pong") return;
      }
      if (["ping", "get_points", "get_current_url", "locate_browser", "set_instance_name", "reset_instance_id",
           "close_browser", "clear_tasks", "stop_tasks", "run_tasks", "execute_tasks", "clear_cooldown"].includes(action)) {
        markHandshakeVerified(wsUrl, msg);
      }
      if (action === "ping") { send({ type: "pong" }); return; }

      if (action === "clear_cooldown") {
        clearCooldownState();
        sendOnline();
        send({ action: "clear_cooldown_response", request_id: msg.request_id, success: true, client_id: clientId });
        return;
      }

      if (action === "get_points") {
        const acct = readMuseAccountInfo();
        const curUrl = cleanCurrentUrl();
        send({
          action: "get_points_response",
          request_id: msg.request_id,
          success: true,
          client_id: clientId,
          email: acct.account_name || "",
          url: curUrl,
          platform: "muse",
          muse_detected_name: acct.muse_detected_name || acct.account_name || "",
          logged_in: acct.logged_in,
          login_reason: acct.login_reason || "",
          free_quota_available: acct.free_quota_available,
          muse_cooldown: !!acct.muse_cooldown,
          muse_cooldown_until: acct.muse_cooldown_until || 0,
          muse_cooldown_reason: acct.muse_cooldown_reason || "",
          quota_text: acct.quota_text,
          data: {
            remaining_points: acct.logged_in === false ? 0 : (acct.muse_cooldown ? 0 : 100),
            email: acct.account_name || "",
            muse_detected_name: acct.muse_detected_name || acct.account_name || "",
            url: curUrl,
            client_id: clientId,
            instance_id: bridgeIdentity.instance_id || "",
            instance_name: bridgeIdentity.instance_name || "",
            platform: "muse",
            mode: "muse",
            logged_in: acct.logged_in,
            login_reason: acct.login_reason || "",
            free_quota_available: acct.free_quota_available,
            muse_cooldown: !!acct.muse_cooldown,
            muse_cooldown_until: acct.muse_cooldown_until || 0,
            muse_cooldown_reason: acct.muse_cooldown_reason || "",
            quota_text: acct.quota_text
          }
        });
        return;
      }

      if (action === "set_tab_zoom_response") {
        return;
      }
      if (action === "set_tab_zoom" || action === "set_dock_layout") {
        const p = msg.params || {};
        const zoomVal = p.zoom ?? msg.zoom ?? 0.5;
        const dockedVal = typeof p.docked === "boolean" ? p.docked : true;
        const rectDip = p.rect_dip || msg.rect_dip || null;
        const slotIndex = p.slot_index ?? msg.slot_index ?? null;
        desktopDocked = !!dockedVal;
        sendToExtension("setDockLayout", {
          zoom: zoomVal,
          rectDip,
          docked: dockedVal,
          slotIndex,
        }).then((res) => {
          send({
            action: "set_tab_zoom_response",
            request_id: msg.request_id || "",
            success: !!(res && res.ok),
            zoom_ok: !!(res && res.zoom_ok),
            bounds_ok: !!(res && res.bounds_ok),
            zoom: (res && res.zoom != null) ? res.zoom : zoomVal,
            actual_zoom: (res && res.actual_zoom != null) ? res.actual_zoom : null,
            bounds: (res && res.bounds) || null,
            window_id: (res && res.window_id) ?? null,
            slot_index: (res && res.slot_index != null) ? res.slot_index : slotIndex,
            error: (res && res.error) || "",
          });
        }).catch(() => {});
        return;
      }

      if (action === "get_current_url") {
        send({ action: "get_current_url_response", request_id: msg.request_id, success: true, client_id: clientId, url: cleanCurrentUrl(), platform: "muse", data: { url: cleanCurrentUrl(), platform: "muse", client_id: clientId } });
        return;
      }

      if (action === "locate_browser") {
        const params = msg.params || {};
        const isSilent = !!params.silent;
        const wakeHydrate = !!params.wake_hydrate;
        const noWinFocus = !wakeHydrate && !!(params.silent || params.no_window_focus);
        applyTitleBadge(!isSilent);
        const r = await sendToExtension("focusMyTab", {
          silent: isSilent,
          noWindowFocus: noWinFocus,
          forceFocus: wakeHydrate,
        });
        if (!noWinFocus) {
          try { window.focus(); } catch (_) {}
        }
        if (wakeHydrate && typeof document !== "undefined" && document.body) {
          try {
            document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
            document.body.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
            document.body.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
          } catch (_) {}
        }
        if (!isSilent) showToast(`📍 已定位此 Muse 浏览器 (${bridgeIdentity.instance_id || clientId})`, 3500);
        if (!runningPromise && (getComposerTextarea() || detectMuseLoginState().loggedIn !== null)) {
          sendOnline();
        }
        send({ action: "locate_browser_response", request_id: msg.request_id, success: true, client_id: clientId, data: { focused: !!(r && r.ok) } });
        return;
      }

      if (action === "set_instance_name") {
        const r = await sendToExtension("setInstanceName", { name: String((msg.params || {}).name || "") });
        if (r && r.instance_id) bridgeIdentity.instance_name = r.instance_name || "";
        applyTitleBadge();
        send({ action: "set_instance_name_response", request_id: msg.request_id, success: !!(r && r.instance_id), client_id: clientId });
        sendOnline();
        return;
      }

      if (action === "reset_instance_id") {
        fastReconnectRequested = true;
        const r = await sendToExtension("resetInstanceId", {});
        if (r && r.instance_id) bridgeIdentity = { instance_id: r.instance_id, instance_name: r.instance_name || "", browser_session: r.browser_session || "" };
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

      if (action === "stop_tasks") {
        const stopRes = requestMuseStop({ force: !!(msg.params && msg.params.force) });
        send({
          action: "stop_tasks_response",
          request_id: msg.request_id,
          success: true,
          mode: stopRes.mode,
          phase: stopRes.phase,
          client_id: clientId
        });
        return;
      }

      if (action === "run_tasks" || action === "execute_tasks") {
        const p = action === "execute_tasks" ? msg : (msg.params || {});
        const batchId = String(p.batch_id || msg.batch_id || "");
        const loginCheck = detectMuseLoginState();
        if (loginCheck.loggedIn === false) {
          sendOnline();
          send({
            action: "run_tasks_response",
            request_id: msg.request_id,
            success: false,
            error: `Muse 页面未登录（${loginCheck.reason || "请先登录"}）`,
            error_code: "NOT_LOGGED_IN",
            logged_in: false,
            login_reason: loginCheck.reason || "Muse 页面未登录",
            client_id: clientId,
            data: { batch_id: batchId, error_code: "NOT_LOGGED_IN", logged_in: false }
          });
          return;
        }
        if (runningPromise) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "Muse 插件正在执行上一条任务", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        const incoming = Array.isArray(p.tasks) ? p.tasks : [];
        if (!incoming.length) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "任务列表为空", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        state.tasks = incoming.map((t) => ({ ...t, status: "pending", message: "" }));
        state.currentIndex = 0;
        state.tasks.forEach((t) => upsertHistoryTask(t));
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
        pushLog(`📥 收到桌面端 Muse 托管任务 ${incoming.length} 条（批次 ${batchId}）`);
        if (msg.request_id) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: true, client_id: clientId, data: { batch_id: batchId, count: incoming.length } });
        }

        setKeepAwake("active");
        activateMuseWindow("收到桌面端 Muse 任务立即激活", { force: true }).catch(() => {});
        dispatchHostedRun(state.tasks, batchId);
      }
    }

    function connect() {
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      if (socket && (socket.readyState === 0 || socket.readyState === 1)) return;
      const wsUrl = WS_ENDPOINTS[endpointIdx % WS_ENDPOINTS.length];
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
        startReadinessWatcher();
        startUnlinkedWatcher();
        send({ type: "ping", client_id: clientId });
        if (!bridgeIdentity.instance_id) {
          setTimeout(async () => {
            if (socket !== ws || ws.readyState !== 1) return;
            await loadIdentity(true);
            if (bridgeIdentity.instance_id && socket === ws && ws.readyState === 1) {
              sendOnline();
            }
          }, 3500);
        }
      };
      ws.onmessage = (ev) => {
        if (socket !== ws) return;
        try { handleMessage(JSON.parse(ev.data), wsUrl); } catch (_) {}
      };
      ws.onerror = () => {};
      ws.onclose = (ev) => {
        if (socket !== ws) return;
        socket = null;
        bridgeActive = false;
        desktopConnected = false;
        desktopSendFn = null;
        desktopMediaHttpUrl = "";
        desktopMediaToken = "";
        desktopDocked = false;
        if (_readinessTimer) { clearInterval(_readinessTimer); _readinessTimer = null; }
        if (_unlinkedWatchTimer) { clearInterval(_unlinkedWatchTimer); _unlinkedWatchTimer = null; }
        _lastReportedLoggedIn = undefined;
        if (!runningPromise) setKeepAwake(false);
        updatePanelToggleBadge();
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

    setTimeout(connect, 900);

    // 导出恢复接续入口供新旁聊跳转后无缝续跑
    window.__museResumeHosted = dispatchHostedRun;
  }

  window.__museAutomation = {
    version: MUSE_SCRIPT_VERSION,
    MUSE_NEW_THREAD_URL,
    detectMuseDisabledOrUnlinkedState,
    detectMuseLoginState,
    readMuseAccountInfo,
    readMuseAgentName,
    tryClickMusePermissionAllowButton,
    buildMuseWrappedPrompt,
    parseSentinelFromText,
    parseResetAtToEpochMs,
    uploadMuseImagesInOrder,
    executeFastAsyncMuseTask,
    executeSingleMuseTask,
    runQueue,
    requestMuseStop,
    manualDownloadAndFileLatestVideo,
    clearCooldownState,
    mountUi,
    isDesktopConnected,
    getState: () => state
  };

  loadLocalState();
  if (typeof document !== "undefined") {
    const boot = async () => {
      mountUi();
      initMuseBridge();
      try { window.addEventListener?.("load", mountUi); } catch (_) {}
      setInterval(() => {
        if (typeof document !== "undefined" && !document.hidden && !document.getElementById("muse-panel-root")) {
          mountUi();
        }
      }, 3000);
      setTimeout(() => {
        sendToExtension("getBgVersion", { checkDiskUpdate: true }).catch(() => {});
      }, 800);

      // 若刚刚为了清理对话自动跳往 /thread/new，在此无缝续跑队列！
      const pending = consumePendingResume();
      if (pending && Array.isArray(pending.tasks) && pending.tasks.length) {
        pushLog(`🔄 新旁聊已就绪，自动续跑第 ${Number(pending.currentIndex || 0) + 1}/${pending.tasks.length} 条任务...`);
        state.tasks = pending.tasks;
        state.currentIndex = Number(pending.currentIndex || 0);
        renderQueueTable();
        if (pending.isHosted) {
          await waitForDesktopBridge(18000);
        }
        setKeepAwake("active");
        await activateMuseWindow("新旁聊自动续跑前激活", { force: true });
        await waitForComposerReady(30000);
        if (pending.isHosted && typeof window.__museResumeHosted === "function") {
          window.__museResumeHosted(state.tasks.slice(state.currentIndex), pending.batchId || "");
        } else {
          runQueue(state.tasks, { batchId: pending.batchId || "", isHosted: false, startIndex: state.currentIndex });
        }
      }
    };
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", boot);
    } else {
      boot();
    }
  }
})();
