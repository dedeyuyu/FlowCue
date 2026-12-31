// injects/dola-ui.js - Dola (www.dola.com/chat/) Seedance 2.0 Story Automation & Hosted Bridge
// Runs in MAIN world alongside flow-proxy.js (which supplies __flowDelay / __flowSetKeepAwake / __dolaNetState).

(function() {
  "use strict";
  if (typeof window === "undefined") return;
  if (window.top && window.top !== window) return;

  const host = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
  if (!(host === "dola.com" || host.endsWith(".dola.com"))) return;

  const DOLA_SCRIPT_VERSION = "2.1.21";
  const dolaLog = (typeof console !== "undefined" && typeof console.log === "function") ? console.log.bind(console) : () => {};
  const dolaWarn = (typeof console !== "undefined" && typeof console.warn === "function") ? console.warn.bind(console) : () => {};
  const dolaError = (typeof console !== "undefined" && typeof console.error === "function") ? console.error.bind(console) : () => {};
  dolaLog(`[FlowCue-Dola v${DOLA_SCRIPT_VERSION}] Dola Seedance 2.0 自动化桥接脚本启动...`);

  // ----------------------------------------------------
  // 1. 基础桥接工具（复用 content-isolated.js postMessage 通道）
  // ----------------------------------------------------
  const extensionCallbacks = new Map();
  const ackedCallbacks = new Set();
  const NON_RETRYABLE_ACTIONS = new Set(["download", "closeBrowser", "focusMyTab", "keepTabAwake", "nativeFileInputUpload", "nativeClick", "nativeKeyPress"]);

  function delay(ms) {
    if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(ms);
    }
    return new Promise((r) => setTimeout(r, ms));
  }

  function sendToExtension(action, data) {
    return new Promise((resolve) => {
      const callbackId = "dl_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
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
  const STORAGE_KEY = "flowcue_dola_state_v1";
  const MAX_HISTORY_ITEMS = 80;
  const DEFAULT_VIDEO_WAIT_MS = 720000;
  let isStopRequested = false;
  let runningPromise = null;
  let activeVideoWaitCancel = null;
  const state = {
    isRunning: false,
    tasks: [],
    history: [],
    currentIndex: 0
  };

  function getTaskDisplayFilename(t) {
    if (!t || typeof t !== "object") return "dola_video.mp4";
    if (t.video_filename) return String(t.video_filename);
    if (t.clean_stem) return `${t.clean_stem}.mp4`;
    if (t.download_path) {
      const last = String(t.download_path).split("/").pop();
      if (last) return last;
    }
    const base = String(t.segment_name || t.task_id || "dola_video").replace(/[\\/:*?"<>|\r\n\t]+/g, "_");
    return base.toLowerCase().endsWith(".mp4") ? base : `${base}.mp4`;
  }

  function getTaskDownloadPath(t) {
    if (!t || typeof t !== "object") return "FlowCue_Story/dola_video.mp4";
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
      if (state.history.length > MAX_HISTORY_ITEMS) state.history.length = MAX_HISTORY_ITEMS;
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
    const btn = document.getElementById("dola-panel-toggle-btn");
    if (!btn) return;
    const pendingDl = getUndownloadedGeneratedCount();
    const total = state.tasks.length || state.history.length;
    const connTag = desktopConnected ? " · 已连" : "";
    if (pendingDl > 0) btn.textContent = `🌱 FlowCue Dola (${pendingDl}未下载)`;
    else if (total > 0) btn.textContent = `🌱 FlowCue Dola (${total})${connTag}`;
    else btn.textContent = `🌱 FlowCue Dola${connTag}`;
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

  function isLikelyDolaVideoUrl(u) {
    const s = String(u || "").trim();
    if (!s || s.startsWith("blob:") || !s.startsWith("https://")) return false;
    return /\.mp4(?:\?|$)/i.test(s) || /mime_type=video_mp4/i.test(s) || /dola\.com\/[^"'\s]*\/video\//i.test(s);
  }

  function collectDomVideoUrls(scope = null) {
    const root = scope || document;
    const out = [];
    const seen = new Set();
    const pushUrl = (u) => {
      const s = String(u || "").trim();
      if (!s || seen.has(s) || !isLikelyDolaVideoUrl(s)) return;
      seen.add(s);
      out.push(s);
    };
    root.querySelectorAll?.("video[src], video source[src], a[href*='video_mp4'], a[href*='.mp4']").forEach((el) => {
      pushUrl(el.getAttribute?.("src") || el.getAttribute?.("href") || el.currentSrc || "");
    });
    return out;
  }

  function scanPageVideosForFallback() {
    const out = [];
    const seen = new Set();
    const addUrl = (u, source) => {
      const s = String(u || "").trim();
      if (!s || seen.has(s) || !isLikelyDolaVideoUrl(s)) return;
      seen.add(s);
      out.push({ url: s, source });
    };
    for (const u of collectDomVideoUrls()) addUrl(u, "dom");
    const netUrls = window.__dolaNetState?.videoUrls || [];
    for (let i = netUrls.length - 1; i >= 0; i--) addUrl(netUrls[i], "network");
    try {
      if (typeof performance !== "undefined" && typeof performance.getEntriesByType === "function") {
        const res = performance.getEntriesByType("resource") || [];
        for (let i = res.length - 1; i >= 0; i--) {
          const name = String(res[i]?.name || "");
          if (isLikelyDolaVideoUrl(name)) addUrl(name, "resource");
        }
      }
    } catch (_) {}
    return out;
  }

  async function tryInPageBlobDownload(url, fileName) {
    const cleanName = String(fileName || "dola_video.mp4").split("/").pop() || "dola_video.mp4";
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
      if (scanned.length >= 1 && (scanned.length === 1 || manual)) targetUrl = scanned[0].url;
    }
    if (!targetUrl) {
      const msg = "未捕获到 Dola 视频直链，请点「🔍 扫描页面视频」或点击消息内视频打开右侧预览面板";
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

    const dlId = String(t.task_id || `dl_${Date.now()}`);
    const res = await sendToExtension("download", {
      url: targetUrl,
      filename: dlPath,
      task: {
        platform: "dola",
        taskId: dlId,
        submissionId: dlId,
        mediaId: dlId,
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
          platform: "dola",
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
    if (taskInfo.platform && taskInfo.platform !== "dola") return;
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
              platform: "dola",
              batch_id: t.batch_id,
              task_id: t.task_id || "",
              segment_name: t.segment_name || "",
              download_path: getTaskDownloadPath(t),
              video_filename: getTaskDisplayFilename(t),
              status: "browser_downloaded",
              message: "浏览器扩展已完成 Dola 视频下载并归位"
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
  // 3. DOM 辅助、Radix UI 点击与登录识别
  // ----------------------------------------------------
  function isOwnExtensionNode(el) {
    if (!el || typeof el !== "object") return false;
    let cur = el;
    while (cur) {
      if (cur.id === "flow-batch-overlay" || cur.id === "dola-panel-toggle-btn" || cur.id === "dola-floating-toast") {
        return true;
      }
      cur = cur.parentElement || cur.parentNode || null;
    }
    return false;
  }

  function isElementVisible(el) {
    if (!el || typeof el !== "object") return false;
    if (el.hasAttribute?.("hidden") || el.getAttribute?.("aria-hidden") === "true") return false;
    if (el.closest?.('[aria-hidden="true"]')) return false;
    if (el.style?.display === "none" || el.style?.visibility === "hidden") return false;
    if (typeof getComputedStyle === "function") {
      try {
        const cs = getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0")) return false;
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

  async function radixTriggerClick(el, { useNativeFallback = false } = {}) {
    if (!el) return false;
    try { el.scrollIntoView?.({ block: "center", inline: "center" }); } catch (_) {}
    try {
      if (typeof PointerEvent === "function") {
        el.dispatchEvent?.(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerType: "mouse", isPrimary: true }));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent?.(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view: window }));
      }
      if (typeof PointerEvent === "function") {
        el.dispatchEvent?.(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerType: "mouse", isPrimary: true }));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent?.(new MouseEvent("mouseup", { bubbles: true, cancelable: true, view: window }));
      }
      el.click?.();
    } catch (_) {
      try { el.click?.(); } catch (_) {}
    }
    if (useNativeFallback && typeof el.getBoundingClientRect === "function") {
      try {
        const r = el.getBoundingClientRect();
        if (r && r.width > 0 && r.height > 0) {
          await sendToExtension("nativeClick", { x: r.left + r.width / 2, y: r.top + r.height / 2 });
        }
      } catch (_) {}
    }
    return true;
  }

  async function sendEscapeKey() {
    try {
      if (typeof KeyboardEvent === "function" && typeof document !== "undefined") {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true }));
        document.dispatchEvent(new KeyboardEvent("keyup", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true }));
      }
    } catch (_) {}
  }

  function detectDolaLoginState() {
    try {
      const p = String((typeof location !== "undefined" && location.pathname) || "");
      if (/\/(login|signin|sign-in|passport|auth)\b/i.test(p)) {
        return { loggedIn: false, reason: "当前处于 Dola 登录页面" };
      }
    } catch (_) {}

    const acctEl = document.querySelector?.('[data-sidebar-footer-account-menu="true"], img[data-testid="chat_header_avatar_button"]');
    if (acctEl) return { loggedIn: true, reason: "" };

    const loginBtn = Array.from(document.querySelectorAll?.("button, a") || []).find((b) => {
      if (isOwnExtensionNode(b) || !isElementVisible(b)) return false;
      const t = (b.textContent || "").replace(/\s+/g, " ").trim();
      return /^(?:登录|立即登录|Sign\s*in|Log\s*in)$/i.test(t);
    });
    if (loginBtn) return { loggedIn: false, reason: `页面显示「${(loginBtn.textContent || "").trim()}」` };

    if (document.querySelector?.('#input-engine-container[data-testid="chat_input"]')) {
      return { loggedIn: true, reason: "" };
    }
    return { loggedIn: null, reason: "" };
  }

  function readDolaAccountInfo() {
    const login = detectDolaLoginState();
    if (login.loggedIn === false) {
      return {
        logged_in: false,
        login_reason: login.reason || "Dola 页面未登录",
        account_name: "",
        free_quota_available: false,
        quota_text: "🔒 未登录 Dola"
      };
    }
    const nameEl = document.querySelector?.('[data-sidebar-footer-account-menu="true"] span');
    const acctName = (nameEl?.textContent || "").replace(/\s+/g, " ").trim();
    const msgErr = detectDolaModerationOrQuotaInMessages([]);
    const isQuotaOut = msgErr && msgErr.code === "QUOTA_EXHAUSTED";
    return {
      logged_in: login.loggedIn,
      login_reason: "",
      account_name: acctName,
      free_quota_available: !isQuotaOut,
      dola_cooldown: !!isQuotaOut,
      quota_text: isQuotaOut
        ? "❄️ 本周额度已耗尽"
        : (acctName ? `🌱 ${acctName} (Seedance 2.0 就绪)` : "🌱 Seedance 2.0 就绪")
    };
  }

  // ----------------------------------------------------
  // 4. 工作区切换（云电脑 -> 对话 -> 视频生成 -> Seedance 2.0 -> 9:16 & 时长）
  // ----------------------------------------------------
  function findOpenRadixMenuForTrigger(triggerEl, textHintRe = null) {
    // Radix 的真正触发器是外层 [data-slot="dropdown-menu-trigger"]（带 id），菜单用 aria-labelledby 指向它
    const radixTrig = triggerEl?.closest?.('[data-slot="dropdown-menu-trigger"], [aria-haspopup="menu"]') || triggerEl;
    const ctrlIds = [
      radixTrig?.getAttribute?.("aria-controls"),
      radixTrig?.getAttribute?.("id"),
      triggerEl?.getAttribute?.("aria-controls"),
      triggerEl?.getAttribute?.("id"),
    ].filter(Boolean);
    const menus = Array.from(document.querySelectorAll?.('[data-radix-menu-content], [data-slot="dropdown-menu-content"], [role="menu"]') || []);
    // Dola 页面常驻一个「上传文件」的空菜单（data-state=open 但没有任何选项），必须排除空菜单
    const hasItems = (m) => !!m.querySelector?.('[role="menuitem"], [data-slot="dropdown-menu-item"], [role="menuitemradio"], [role="option"], button, [role="slider"]');
    const openMenus = menus.filter((m) => !isOwnExtensionNode(m) && (m.getAttribute?.("data-state") === "open" || isElementVisible(m)));
    for (const cid of ctrlIds) {
      const byCtrl = openMenus.find((m) => m.id === cid || m.getAttribute?.("aria-labelledby") === cid);
      if (byCtrl && hasItems(byCtrl)) return byCtrl;
    }
    const nonEmpty = openMenus.filter(hasItems);
    if (textHintRe) {
      const byHint = nonEmpty.find((m) => textHintRe.test(m.textContent || ""));
      if (byHint) return byHint;
      return null;
    }
    return nonEmpty[0] || null;
  }

  async function ensureNewChatIfNeeded(forceNew = false) {
    const msgCount = document.querySelectorAll?.('[data-testid="receive_message"], [data-message-role="assistant"], [data-testid="send_message"]')?.length || 0;
    if (!forceNew && msgCount === 0) return true;
    const newBtnWrap = document.querySelector?.('[data-testid="create_conversation_button"]');
    const clickTarget = newBtnWrap?.querySelector?.('[role="button"]') || newBtnWrap;
    if (!clickTarget) return false;
    await radixTriggerClick(clickTarget);
    await waitUntil(() => (document.querySelectorAll?.('[data-testid="receive_message"], [data-message-role="assistant"], [data-testid="send_message"]')?.length || 0) === 0 || document.querySelector?.('#input-engine-container'), 3000, 100);
    await delay(250);
    return true;
  }

  async function ensureChatMode() {
    // 若已激活「视频生成」技能与「video-model」选择器，说明已在对话-视频生成状态
    if (
      document.querySelector?.('[data-testid="skill_input_exit_button"][data-value="17"]') &&
      document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]')
    ) {
      return { ok: true };
    }

    const modeBtn = document.querySelector?.('button[data-testid="chat_input_action_mode"]') ||
      document.querySelector?.('[data-valid-btn="mode-select-action-btn"] button');
    if (!modeBtn) {
      if (document.querySelector?.('button[data-testid="skill_bar_button_17"]')) return { ok: true };
      return { ok: false, error: "未找到 Dola 模式切换按钮 ([data-testid='chat_input_action_mode'])" };
    }

    const curText = (modeBtn.textContent || "").replace(/\s+/g, " ").trim();
    if (/^(?:对话|Chat)$/i.test(curText) && !/云电脑|本地电脑|工作/.test(curText)) {
      return { ok: true };
    }

    await radixTriggerClick(modeBtn);
    let menu = await waitUntil(() => findOpenRadixMenuForTrigger(modeBtn, /对话|云电脑|本地电脑|Chat/i), 2500, 80);
    if (!menu) {
      await radixTriggerClick(modeBtn, { useNativeFallback: true });
      menu = await waitUntil(() => findOpenRadixMenuForTrigger(modeBtn, /对话|云电脑|本地电脑|Chat/i), 2500, 80);
    }
    if (!menu) return { ok: false, error: "打开 Dola 模式菜单失败（未能从云电脑切换为对话）" };

    const isChatItemText = (item) => {
      const txt = (item.textContent || "").replace(/\s+/g, " ").trim();
      return /^(?:对话|Chat)$/i.test(txt) || (/^(?:对话|Chat)\b/i.test(txt) && txt.length <= 8 && !/工作|云电脑|本地电脑/.test(txt));
    };
    const findChatItem = () => {
      const inMenu = Array.from(menu.querySelectorAll?.('[role="menuitem"], [data-slot="dropdown-menu-item"]') || []).find(isChatItemText);
      if (inMenu) return inMenu;
      // 兜底：在所有已打开菜单中查找「对话」选项
      return Array.from(document.querySelectorAll?.('[role="menu"][data-state="open"] [role="menuitem"], [data-slot="dropdown-menu-content"][data-state="open"] [data-slot="dropdown-menu-item"]') || [])
        .find((it) => !isOwnExtensionNode(it) && isChatItemText(it)) || null;
    };
    const chatItem = findChatItem() || await waitUntil(findChatItem, 1500, 80);
    if (!chatItem) {
      await sendEscapeKey();
      return { ok: false, error: "Dola 模式菜单中未找到「对话」选项" };
    }

    await radixTriggerClick(chatItem);
    const switched = await waitUntil(() => {
      const txt = (document.querySelector?.('button[data-testid="chat_input_action_mode"]')?.textContent || "").replace(/\s+/g, " ").trim();
      const hasSkill = !!document.querySelector?.('button[data-testid="skill_bar_button_17"]');
      return /^(?:对话|Chat)$/i.test(txt) || hasSkill;
    }, 3500, 80);
    await delay(200);
    return switched ? { ok: true } : { ok: false, error: "从「云电脑」切换到「对话」模式超时" };
  }

  async function ensureVideoGenerationSkill() {
    const alreadyExitBtn = document.querySelector?.('[data-testid="skill_input_exit_button"][data-value="17"]') ||
      Array.from(document.querySelectorAll?.('[data-testid="skill_input_exit_button"]') || []).find((el) => /视频生成|Video/i.test(el.textContent || ""));
    if (alreadyExitBtn && document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]')) {
      return { ok: true };
    }

    const findVisibleSkillBtn = () => {
      const byId = document.querySelector?.('button[data-testid="skill_bar_button_17"]');
      if (byId && isElementVisible(byId)) return byId;
      return Array.from(document.querySelectorAll?.('[data-component-type="skill-item"], [role="menuitem"]') || []).find((b) => {
        return !isOwnExtensionNode(b) && isElementVisible(b) && /视频生成/.test(b.textContent || "");
      }) || null;
    };

    let skillBtn = findVisibleSkillBtn();
    if (!skillBtn) {
      const moreBtn = Array.from(document.querySelectorAll?.('button[data-testid="skill_bar_button_more"]') || []).find((b) => isElementVisible(b));
      if (moreBtn) {
        await radixTriggerClick(moreBtn);
        skillBtn = await waitUntil(findVisibleSkillBtn, 2500, 80);
      }
    }
    if (!skillBtn) {
      return { ok: false, error: "未在对话模式快捷技能栏找到「视频生成」按钮 (skill_bar_button_17)" };
    }

    await radixTriggerClick(skillBtn);
    let ready = await waitUntil(() => !!document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]'), 3500, 80);
    if (!ready) {
      await radixTriggerClick(skillBtn, { useNativeFallback: true });
      ready = await waitUntil(() => !!document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]'), 3500, 80);
    }
    return ready ? { ok: true } : { ok: false, error: "点击「视频生成」后未出现视频模型选择栏" };
  }

  async function selectDolaModel(targetModel = "Seedance 2.0") {
    const modelBtn = document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]');
    if (!modelBtn) return { ok: false, error: "未找到 Dola 视频模型触发按钮 (video-model)" };

    const curText = (modelBtn.textContent || "").replace(/\s+/g, " ").trim();
    if (/Seedance\s*2\.0/i.test(curText)) {
      return { ok: true, model: curText };
    }

    await radixTriggerClick(modelBtn);
    let menu = await waitUntil(() => findOpenRadixMenuForTrigger(modelBtn, /Seedance/i), 2500, 80);
    if (!menu) {
      await radixTriggerClick(modelBtn, { useNativeFallback: true });
      menu = await waitUntil(() => findOpenRadixMenuForTrigger(modelBtn, /Seedance/i), 2500, 80);
    }
    if (!menu) return { ok: false, error: "打开 Dola 模型下拉菜单失败" };

    const items = Array.from(menu.querySelectorAll?.('[role="menuitem"], [data-slot="dropdown-menu-item"]') || []);
    const picked =
      items.find((it) => /Seedance\s*2\.0\s*Fast/i.test(it.textContent || "")) ||
      items.find((it) => /Seedance\s*2\.0/i.test(it.textContent || "")) ||
      items.find((it) => targetModel && (it.textContent || "").toLowerCase().includes(String(targetModel).toLowerCase()));
    if (!picked) {
      await sendEscapeKey();
      return { ok: false, error: "Dola 模型列表中未找到 Seedance 2.0 (Fast) 选项" };
    }

    await radixTriggerClick(picked);
    await waitUntil(() => /Seedance\s*2\.0/i.test(document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]')?.textContent || ""), 3000, 80);
    await sendEscapeKey();
    await delay(150);
    return {
      ok: true,
      model: (document.querySelector?.('button[data-input-engine-actionbar-control-key="video-model"]')?.textContent || "").replace(/\s+/g, " ").trim()
    };
  }

  function parseSliderRangeSeconds(menuEl, sliderEl) {
    const valMin = parseInt(sliderEl.getAttribute?.("aria-valuemin") || "0", 10);
    const valMax = parseInt(sliderEl.getAttribute?.("aria-valuemax") || "6", 10);
    const valNow = parseInt(sliderEl.getAttribute?.("aria-valuenow") || String(valMax), 10);
    const durSection = sliderEl.closest?.("section") || menuEl;
    const secLabels = Array.from(durSection.querySelectorAll?.("span") || [])
      .map((s) => (s.textContent || "").trim())
      .map((t) => {
        const m = t.match(/^(\d{1,2})s$/i);
        return m ? parseInt(m[1], 10) : null;
      })
      .filter((n) => n !== null);
    // 端点标签通常出现在滑块下方（最后两个 N s 标签，如 4s / 10s）
    let minSec = 4;
    let maxSec = 4 + Math.max(0, (valMax - valMin));
    if (secLabels.length >= 2) {
      const tail = secLabels.slice(-2);
      if (tail[0] < tail[1]) {
        minSec = tail[0];
        maxSec = tail[1];
      }
    }
    return { valMin, valMax, valNow, minSec, maxSec };
  }

  async function selectDolaParams({ aspect_ratio = "9:16", duration = 10 } = {}) {
    const paramsBtn = document.querySelector?.('button[data-input-engine-actionbar-render-entry-key="video-generation-params-panel"]');
    if (!paramsBtn) return { ok: false, error: "未找到 Dola 视频参数面板按钮 (video-generation-params-panel)" };

    await radixTriggerClick(paramsBtn);
    let menu = await waitUntil(() => findOpenRadixMenuForTrigger(paramsBtn, /比例|时长/), 2500, 80);
    if (!menu) {
      await radixTriggerClick(paramsBtn, { useNativeFallback: true });
      menu = await waitUntil(() => findOpenRadixMenuForTrigger(paramsBtn, /比例|时长/), 2500, 80);
    }
    if (!menu) return { ok: false, error: "打开 Dola 参数设置弹窗失败" };

    // 1) 选择比例 9:16
    const targetRatio = String(aspect_ratio || "9:16").trim();
    const ratioBtn = Array.from(menu.querySelectorAll?.("button") || []).find(
      (b) => (b.textContent || "").replace(/\s+/g, " ").trim() === targetRatio
    );
    if (ratioBtn) {
      await radixTriggerClick(ratioBtn);
      await delay(100);
    }

    // 2) 选择时长（Radix Slider 键盘步进 + 边界自适应，Seedance 2.0 实际支持 4~10s）
    const slider = menu.querySelector?.('[role="slider"][data-slot="slider-thumb"], [role="slider"]');
    let appliedSec = Math.max(4, Math.min(10, parseInt(duration, 10) || 10));
    if (slider) {
      const range = parseSliderRangeSeconds(menu, slider);
      const clampedSec = Math.max(range.minSec, Math.min(range.maxSec, appliedSec));
      appliedSec = clampedSec;
      const totalSteps = Math.max(1, range.valMax - range.valMin);
      const ratioPos = range.maxSec > range.minSec ? (clampedSec - range.minSec) / (range.maxSec - range.minSec) : 1;
      const targetStepVal = Math.round(range.valMin + ratioPos * totalSteps);
      const readCurStepVal = () => parseInt(slider.getAttribute?.("aria-valuenow") || String(range.valNow), 10);

      try { slider.focus?.(); } catch (_) {}
      let curStep = readCurStepVal();
      if (Number.isFinite(curStep) && curStep !== targetStepVal) {
        const keyName = curStep < targetStepVal ? "ArrowRight" : "ArrowLeft";
        const keyCode = curStep < targetStepVal ? 39 : 37;
        const delta = Math.abs(targetStepVal - curStep);
        for (let i = 0; i < delta; i++) {
          if (typeof KeyboardEvent === "function") {
            slider.dispatchEvent?.(new KeyboardEvent("keydown", { key: keyName, code: keyName, keyCode, which: keyCode, bubbles: true, cancelable: true }));
            slider.dispatchEvent?.(new KeyboardEvent("keyup", { key: keyName, code: keyName, keyCode, which: keyCode, bubbles: true }));
          }
          await delay(40);
        }
      }
      // 兜底：若测试桩或受控滑块仅支持 track 点击坐标，补充按比例点击 slider-track
      if (readCurStepVal() !== targetStepVal) {
        const track = menu.querySelector?.('[data-slot="slider-track"]');
        if (track && typeof track.getBoundingClientRect === "function") {
          const rect = track.getBoundingClientRect();
          if (rect && rect.width > 0) {
            const x = rect.left + Math.max(1, Math.min(rect.width - 1, rect.width * ratioPos));
            const y = rect.top + rect.height / 2;
            if (typeof PointerEvent === "function") {
              track.dispatchEvent?.(new PointerEvent("pointerdown", { bubbles: true, clientX: x, clientY: y }));
              track.dispatchEvent?.(new PointerEvent("pointerup", { bubbles: true, clientX: x, clientY: y }));
            }
            if (typeof MouseEvent === "function") {
              track.dispatchEvent?.(new MouseEvent("mousedown", { bubbles: true, clientX: x, clientY: y }));
              track.dispatchEvent?.(new MouseEvent("click", { bubbles: true, clientX: x, clientY: y }));
            }
          }
        }
      }
    }

    await sendEscapeKey();
    await delay(140);
    return { ok: true, aspect_ratio: targetRatio, duration: appliedSec };
  }

  // ----------------------------------------------------
  // 5. Batch 1 资产图上传（最高 25 张，分批注入）与提示词发送
  // ----------------------------------------------------
  function dataUrlToFileObj(dataUrl, fileName) {
    try {
      const parts = String(dataUrl || "").split(",");
      if (parts.length < 2) return null;
      const mimeMatch = parts[0].match(/data:([^;]+)/);
      const mime = mimeMatch ? mimeMatch[1] : "image/png";
      const bin = atob(parts[1]);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new File([bytes], fileName || "asset.png", { type: mime });
    } catch (_) {
      return null;
    }
  }

  function findDolaUploadInput() {
    return document.querySelector?.('#input-engine-container input[data-testid="upload-file-input"]') ||
      document.querySelector?.('input[data-testid="upload-file-input"]') ||
      document.querySelector?.('#input-engine-container input[type="file"]') ||
      null;
  }

  async function resolveImageAsFile(spec, idx, imageLoader = null) {
    const localPath = typeof spec === "string" ? spec : (spec?.path || "");
    const fileName = (typeof spec === "object" && spec?.name) || localPath.split(/[\\/]/).pop() || `asset_${idx + 1}.png`;
    const embeddedUrl = (typeof spec === "object" && (spec.data_url || spec.image_data_url || spec.src)) || "";

    if (typeof imageLoader === "function") {
      const f = await imageLoader(spec, idx);
      return f ? { file: f, channel: "custom_loader" } : null;
    }
    if (embeddedUrl && String(embeddedUrl).startsWith("data:image/")) {
      const f = dataUrlToFileObj(embeddedUrl, fileName);
      if (f) return { file: f, channel: "data_url" };
    }
    if (localPath && typeof desktopLocalImageReader === "function") {
      try {
        const wsRes = await desktopLocalImageReader(localPath);
        if (wsRes && wsRes.success && wsRes.data_url) {
          const f = dataUrlToFileObj(wsRes.data_url, wsRes.name || fileName);
          if (f) return { file: f, channel: "desktop_ws" };
        }
      } catch (_) {}
    }
    if (localPath) {
      try {
        const bgRes = await sendToExtension("readLocalImage", { path: localPath });
        if (bgRes && bgRes.ok && bgRes.dataUrl) {
          const f = dataUrlToFileObj(bgRes.dataUrl, bgRes.name || fileName);
          if (f) return { file: f, channel: "bg_file_url" };
        }
      } catch (_) {}
    }
    return null;
  }

  async function uploadDolaAssetsInOrder(images, { imageLoader = null } = {}) {
    const list = Array.isArray(images) ? images.slice(0, 25) : [];
    if (!list.length) return { ok: true, count: 0 };

    const fileInput = findDolaUploadInput();
    if (!fileInput) {
      return { ok: false, error: "未找到 Dola 文件上传控件 (input[data-testid='upload-file-input'])" };
    }

    const injectFilesBatch = (targetInput, fileObjs) => {
      try { targetInput.value = ""; } catch (_) {}
      const dt = new DataTransfer();
      for (const f of fileObjs) dt.items.add(f);
      targetInput.files = dt.files;
      targetInput.dispatchEvent?.(new Event("input", { bubbles: true }));
      targetInput.dispatchEvent?.(new Event("change", { bubbles: true }));
    };

    const CHUNK_SIZE = 8;
    let uploaded = 0;
    for (let start = 0; start < list.length; start += CHUNK_SIZE) {
      if (isStopRequested) return { ok: false, error: "用户已停止" };
      const slice = list.slice(start, start + CHUNK_SIZE);
      const curInput = findDolaUploadInput() || fileInput;
      const files = [];
      const localPaths = [];

      for (let j = 0; j < slice.length; j++) {
        const spec = slice[j];
        const lp = typeof spec === "string" ? spec : (spec?.path || "");
        if (lp) localPaths.push(lp);
        const resolved = await resolveImageAsFile(spec, start + j, imageLoader);
        if (resolved?.file) files.push(resolved.file);
      }

      if (files.length === slice.length) {
        injectFilesBatch(curInput, files);
        uploaded += files.length;
      } else if (localPaths.length === slice.length && typeof imageLoader !== "function") {
        // 降级：走 chrome.debugger DOM.setFileInputFiles 原生批量塞入
        try {
          curInput.setAttribute("data-dola-upload-target", "1");
          const dbgRes = await sendToExtension("nativeFileInputUpload", {
            paths: localPaths,
            selector: "input[data-dola-upload-target='1']",
            force: true
          });
          if (!dbgRes?.ok) {
            return { ok: false, error: `Dola 资产图批量上传失败: ${dbgRes?.error || "未知原因"}` };
          }
          uploaded += localPaths.length;
        } finally {
          try { curInput.removeAttribute("data-dola-upload-target"); } catch (_) {}
        }
      } else {
        const firstSpec = slice[files.length];
        const firstName = typeof firstSpec === "string" ? firstSpec : (firstSpec?.name || firstSpec?.path || `第${start + files.length + 1}张`);
        return { ok: false, error: `无法读取 Dola 资产图字节: ${firstName}` };
      }

      await delay(list.length > CHUNK_SIZE ? 650 : 350);
    }

    return { ok: true, count: uploaded };
  }

  function findDolaPromptEditor() {
    return document.querySelector?.('#input-engine-container [data-testid="chat_input_input"] .tiptap.ProseMirror[contenteditable="true"]') ||
      document.querySelector?.('[data-testid="chat_input_input"] [contenteditable="true"]') ||
      document.querySelector?.('#input-engine-container .tiptap.ProseMirror[contenteditable="true"]') ||
      null;
  }

  function findDolaSendButton() {
    const container = document.getElementById("input-engine-container") || document;
    const direct = container.querySelector?.(
      'button[data-testid="send_message"]:not([disabled]), button[data-testid*="send"]:not([disabled]), button[aria-label*="发送"]:not([disabled]), button[aria-label*="Send"]:not([disabled])'
    );
    if (direct && isElementVisible(direct)) return direct;
    // 在 .size-36 右下角发送容器内查找可点击的非麦克风按钮
    const btns = Array.from(container.querySelectorAll?.("button") || []).filter((b) => {
      if (isOwnExtensionNode(b) || b.disabled || b.hasAttribute?.("disabled") || !isElementVisible(b)) return false;
      const tid = String(b.getAttribute?.("data-testid") || "");
      const key = String(b.getAttribute?.("data-input-engine-actionbar-control-key") || b.getAttribute?.("data-input-engine-actionbar-render-entry-key") || "");
      if (tid.includes("upload") || tid.includes("action_mode") || tid.includes("action_model") || tid.includes("connector") || tid.includes("skill")) return false;
      if (key) return false;
      const al = String(b.getAttribute?.("aria-label") || "");
      if (/更多|项目|技能|连接器|语音|microphone/i.test(al)) return false;
      return /发送|send|提交|submit/i.test(`${tid} ${al} ${b.textContent || ""}`);
    });
    return btns[0] || null;
  }

  async function fillDolaPromptAndSubmit(promptText) {
    const editor = findDolaPromptEditor();
    if (!editor) return { ok: false, error: "未找到 Dola 视频提示词输入框 ([data-testid='chat_input_input'])" };

    const cleanPrompt = String(promptText || "").trim();
    if (!cleanPrompt) return { ok: false, error: "Dola 视频提示词为空" };

    try { editor.focus?.(); } catch (_) {}
    editor.textContent = "";
    const p = document.createElement("p");
    editor.appendChild?.(p);

    try {
      if (typeof window.getSelection === "function" && typeof document.createRange === "function") {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(p);
        range.collapse(false);
        sel?.removeAllRanges?.();
        sel?.addRange?.(range);
      }
    } catch (_) {}

    let filled = false;
    try {
      if (typeof ClipboardEvent === "function" && typeof DataTransfer === "function") {
        const dt = new DataTransfer();
        dt.setData("text/plain", cleanPrompt);
        editor.dispatchEvent?.(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt }));
        if ((editor.textContent || "").includes(cleanPrompt.slice(0, 12))) filled = true;
      }
    } catch (_) {}

    if (!filled && typeof document.execCommand === "function") {
      try { filled = !!document.execCommand("insertText", false, cleanPrompt); } catch (_) {}
    }

    if (!filled || !(editor.textContent || "").includes(cleanPrompt.slice(0, 12))) {
      p.textContent = cleanPrompt;
      try {
        if (typeof InputEvent === "function") {
          editor.dispatchEvent?.(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: cleanPrompt }));
        } else {
          editor.dispatchEvent?.(new Event("input", { bubbles: true }));
        }
      } catch (_) {
        editor.dispatchEvent?.(new Event("input", { bubbles: true }));
      }
    }
    editor.dispatchEvent?.(new Event("change", { bubbles: true }));
    await delay(250);

    const sendBtn = findDolaSendButton();
    if (sendBtn) {
      await radixTriggerClick(sendBtn);
      return { ok: true, method: "send_button" };
    }

    // Dola 支持直接按 Enter 提交消息
    try { editor.focus?.(); } catch (_) {}
    let enterDispatched = false;
    try {
      if (typeof KeyboardEvent === "function") {
        editor.dispatchEvent?.(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
        editor.dispatchEvent?.(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
        enterDispatched = true;
      }
    } catch (_) {}
    if (!enterDispatched) {
      await sendToExtension("nativeKeyPress", { key: "Enter" });
    }
    return { ok: true, method: "enter_key" };
  }

  // ----------------------------------------------------
  // 6. 审核拦截/额度耗尽检测与视频直链等待
  // ----------------------------------------------------
  const DOLA_MODERATION_RE = /(?:暂时无法生成|无法生成你要求的内容|无法生成.*(?:视频|内容)|请尝试输入其他要求|无法满足.*(?:要求|请求)|暂不支持(?:生成|该内容)|无法为你生成|不符合.*(?:社区|内容|安全)?(?:规范|准则)|违反.*(?:政策|规定|规范|准则)|内容安全|审核未通过|未通过审核|涉及敏感|敏感内容|安全审核|content\s*policy|community\s*guidelines|moderation|violat|inappropriate|cannot\s*(?:generate|fulfill|create)|can't\s*(?:generate|fulfill|create)|unable\s*to\s*(?:generate|create|fulfill)|try\s*(?:another|a\s*different)\s*(?:request|prompt)|restricted)/i;
  const DOLA_QUOTA_RE = /(?:免费额度已用|额度.*(?:用完|耗尽|不足)|次数.*上限|已达.*上限|本周.*已用|7天.*一次|升级.*会员|quota\s*exceeded|limit\s*reached|out\s*of\s*(?:credits|quota))/i;
  const DOLA_SUBMITTED_RE = /(?:预计需等待|视频生成好后|我会及时通知你|本次生成将消耗|正在生成.*视频|generating|will\s*notify)/i;

  function collectDolaAssistantMsgNodes() {
    const seen = new Set();
    const out = [];
    const nodes = document.querySelectorAll?.('[data-testid="receive_message"], [data-message-role="assistant"]') || [];
    for (const el of nodes) {
      if (!el || seen.has(el) || isOwnExtensionNode(el)) continue;
      seen.add(el);
      out.push(el);
    }
    return out;
  }

  function detectDolaModerationOrQuotaInMessages(newMsgNodes, toastNodes = []) {
    const candidates = [...(newMsgNodes || []), ...(toastNodes || [])];
    for (const el of candidates) {
      if (!el || isOwnExtensionNode(el)) continue;
      const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt) continue;
      if (DOLA_MODERATION_RE.test(txt)) {
        return { code: "MODERATION_BLOCKED", message: txt.slice(0, 200) };
      }
      if (DOLA_QUOTA_RE.test(txt)) {
        return { code: "QUOTA_EXHAUSTED", message: txt.slice(0, 200) };
      }
    }
    return null;
  }

  async function executeSingleDolaTask(task, onProgress, onSubmitted) {
    const login = detectDolaLoginState();
    if (login.loggedIn === false) {
      const err = new Error(`Dola 页面未登录（${login.reason || "请先登录"}）`);
      err.errorCode = "NOT_LOGGED_IN";
      err.loginReason = login.reason || "Dola 页面未登录";
      throw err;
    }

    onProgress?.("正在准备 Dola 对话与视频生成模式...");
    await ensureNewChatIfNeeded(false);

    const chatRes = await ensureChatMode();
    if (!chatRes.ok) throw new Error(chatRes.error);

    const skillRes = await ensureVideoGenerationSkill();
    if (!skillRes.ok) throw new Error(skillRes.error);

    onProgress?.("正在切换 Dreamina Seedance 2.0 模型与 9:16 参数...");
    const modelRes = await selectDolaModel(task.model || "Seedance 2.0");
    if (!modelRes.ok) throw new Error(modelRes.error);

    const targetDur = Math.max(4, Math.min(10, parseInt(task.duration, 10) || 10));
    const paramRes = await selectDolaParams({
      aspect_ratio: task.aspect_ratio || "9:16",
      duration: targetDur
    });
    if (!paramRes.ok) throw new Error(paramRes.error);

    const imgs = Array.isArray(task.images) && task.images.length
      ? task.images
      : (Array.isArray(task.reference_images) ? task.reference_images : []);
    if (imgs.length > 25) {
      throw new Error(`Dola 单次最多上传 25 张资产图，当前有 ${imgs.length} 张`);
    }
    if (imgs.length) {
      onProgress?.(`正在批量上传 ${imgs.length} 张 Batch 1 资产图...`);
      const upRes = await uploadDolaAssetsInOrder(imgs);
      if (!upRes.ok) throw new Error(upRes.error);
    }

    const baseMsgSet = new Set(collectDolaAssistantMsgNodes());
    const baseVidSet = new Set(collectDomVideoUrls());
    const baseNetSet = new Set(window.__dolaNetState?.videoUrls || []);

    onProgress?.("正在填入提示词并发送生成任务...");
    const sendRes = await fillDolaPromptAndSubmit(task.prompt || "");
    if (!sendRes.ok) throw new Error(sendRes.error);

    const startTs = Date.now();
    const waitTimeoutMs = Math.max(60000, Number(task.timeout_ms) || DEFAULT_VIDEO_WAIT_MS);
    let submittedFired = false;
    let previewClicked = false;
    let canceled = false;
    activeVideoWaitCancel = () => { canceled = true; };

    try {
      while (!canceled && !isStopRequested && Date.now() - startTs <= waitTimeoutMs) {
        const allMsgs = collectDolaAssistantMsgNodes();
        const newMsgs = allMsgs.filter((m) => !baseMsgSet.has(m));
        const toasts = Array.from(document.querySelectorAll?.('section[aria-label*="Notifications"] li, section[aria-label*="Notifications"] div[role="status"]') || []);

        const errHit = detectDolaModerationOrQuotaInMessages(newMsgs, toasts);
        if (errHit) {
          if (errHit.code === "MODERATION_BLOCKED") {
            dolaWarn(`[FlowCue-Dola v${DOLA_SCRIPT_VERSION}] 🚫 ${task.segment_name || task.task_id || ""} 触发 Dola 平台限制（未消耗账号 7 天额度）：${errHit.message}`);
          }
          const err = new Error(errHit.message);
          err.errorCode = errHit.code;
          if (errHit.code === "QUOTA_EXHAUSTED") err.dolaCooldown = true;
          throw err;
        }

        for (const m of newMsgs) {
          const txt = (m.textContent || "").replace(/\s+/g, " ").trim();
          if (!submittedFired && DOLA_SUBMITTED_RE.test(txt)) {
            submittedFired = true;
            onSubmitted?.({ waitedMs: Date.now() - startTs });
          }

          const newVidsInMsg = collectDomVideoUrls(m).filter((u) => !baseVidSet.has(u));
          if (newVidsInMsg.length) {
            return { video_url: newVidsInMsg[0] };
          }

          // 若文字已显示“你的视频生成好了”但 <video src> 尚未挂载，点击播放器容器唤起右侧预览弹窗
          if (/你的视频生成好了|video\s*is\s*ready/i.test(txt) && !previewClicked) {
            const clickTarget = m.querySelector?.("[data-xgplayerid], video, img");
            if (clickTarget) {
              previewClicked = true;
              await radixTriggerClick(clickTarget);
            }
          }
        }

        const domVidsNow = collectDomVideoUrls().filter((u) => !baseVidSet.has(u));
        if (domVidsNow.length) {
          return { video_url: domVidsNow[0] };
        }

        const netNow = window.__dolaNetState?.videoUrls || [];
        const newNet = netNow.find((u) => !baseNetSet.has(u));
        if (newNet) {
          return { video_url: newNet };
        }

        const elapsedSec = Math.floor((Date.now() - startTs) / 1000);
        if (submittedFired && elapsedSec >= 30 && elapsedSec % 30 === 0) {
          onProgress?.(`Dola Seedance 2.0 生成中，已等待 ${Math.floor(elapsedSec / 60)}m${elapsedSec % 60}s...`);
        }
        await delay(500);
      }
    } finally {
      activeVideoWaitCancel = null;
    }

    if (canceled || isStopRequested) throw new Error("已停止生成");
    throw new Error(`Dola 等待视频生成超时 (${Math.round(waitTimeoutMs / 1000)}s)`);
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
        t.message = "正在初始化 Dola Seedance 2.0...";
        saveLocalState();
        renderQueueTable();

        let lastProgressMsg = "";
        let submittedEmitted = false;
        try {
          const res = await executeSingleDolaTask(
            t,
            (msg) => {
              t.message = msg;
              renderQueueTable();
              if (msg && msg !== lastProgressMsg) {
                dolaLog(`[FlowCue-Dola v${DOLA_SCRIPT_VERSION}] ⏳ ${t.segment_name || t.task_id || ""}：${msg}`);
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
              t.message = "Dola 已接收生成任务，云端渲染中（预计等待 1~5 分钟）...";
              saveLocalState();
              renderQueueTable();
              statusHook?.({
                task_id: t.task_id || "",
                segment_name: t.segment_name || "",
                status: "submitted",
                message: `Dola 已提交（等待 ${(Number(info?.waitedMs || 0) / 1000).toFixed(1)}s），云端生成中...`
              });
            }
          );

          t.status = "success";
          t.video_url = res.video_url;
          t.video_filename = getTaskDisplayFilename(t);
          t.download_path = getTaskDownloadPath(t);
          t.batch_id = batchId || t.batch_id || "";
          if (t.download_status !== "downloaded") t.download_status = "none";
          t.message = "已捕获 Dola Seedance 2.0 视频直链";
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
          const isModeration = err?.errorCode === "MODERATION_BLOCKED";
          const errCode = isNotLogged ? "NOT_LOGGED_IN" : (isModeration ? "MODERATION_BLOCKED" : (err?.errorCode || ""));
          const statusVal = isModeration ? "moderation_blocked" : "failed";
          t.status = statusVal;
          t.message = String(err?.message || err);
          dolaError(`[FlowCue-Dola v${DOLA_SCRIPT_VERSION}] ❌ 任务结束 (${statusVal}):`, err);
          const failPayload = {
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            status: statusVal,
            message: t.message,
            ...(errCode ? { error_code: errCode } : {}),
            ...(err?.dolaCooldown ? { dola_cooldown: true } : (isModeration ? { dola_cooldown: false } : {})),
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
      try { window.__flowSetKeepAwake?.(false); } catch (_) {}
      return { results, stopped: isStopRequested, batch_id: batchId };
    })();

    return runningPromise;
  }

  // ----------------------------------------------------
  // 7. 轻量控制台 UI
  // ----------------------------------------------------
  function renderQueueTable() {
    if (typeof document === "undefined") return;
    const container = document.getElementById("dola-queue-list");
    if (!container) return;
    container.textContent = "";
    const items = state.tasks.length ? state.tasks : state.history;
    if (!items.length) {
      const empty = document.createElement("div");
      empty.style.cssText = "color:#9ca3af;padding:12px;";
      empty.textContent = "暂无 Dola 队列任务（等待桌面端派发）";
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
    const box = document.getElementById("dola-scan-results");
    if (!box) return;
    const found = scanPageVideosForFallback();
    box.style.display = "block";
    box.textContent = "";
    const hdr = document.createElement("div");
    hdr.style.cssText = "font-weight:600;color:#38bdf8;margin-bottom:6px;";
    hdr.textContent = `🔍 页面已扫描到 ${found.length} 条 Dola 视频链接`;
    box.appendChild(hdr);
    found.forEach((it, idx) => {
      const row = document.createElement("div");
      row.style.cssText = "padding:4px 0;border-top:1px solid rgba(255,255,255,.06);color:#e5e7eb;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";
      row.textContent = `${idx + 1}. [${it.source}] ${it.url}`;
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
      title.textContent = `🌱 FlowCue v${DOLA_SCRIPT_VERSION} · Dola Seedance 2.0 控制台`;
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
      actions.appendChild(mkBtn("⏹ 停止", "#dc2626", () => {
        isStopRequested = true;
        try { activeVideoWaitCancel?.(); } catch (_) {}
      }));
      actions.appendChild(mkBtn("🔍 扫描页面视频", "#0284c7", renderPageScanResults));

      const scanWrap = document.createElement("div");
      scanWrap.id = "dola-scan-results";
      scanWrap.style.cssText = "display:none;max-height:140px;overflow-y:auto;border:1px solid rgba(56,189,248,.35);border-radius:8px;padding:8px;";
      const tableWrap = document.createElement("div");
      tableWrap.id = "dola-queue-list";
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

    if (!document.getElementById("dola-panel-toggle-btn")) {
      const btn = document.createElement("button");
      btn.id = "dola-panel-toggle-btn";
      btn.type = "button";
      btn.textContent = "🌱 FlowCue Dola";
      btn.style.cssText = "position:fixed !important;bottom:24px !important;right:24px !important;display:inline-flex !important;align-items:center !important;visibility:visible !important;opacity:1 !important;padding:8px 14px !important;border-radius:999px !important;background:linear-gradient(135deg,#0284c7,#0f766e) !important;color:#fff !important;border:1px solid rgba(255,255,255,.28) !important;font-size:12px !important;font-weight:700 !important;cursor:pointer !important;box-shadow:0 6px 18px rgba(0,0,0,.35) !important;z-index:2147483635 !important;";
      btn.onclick = () => { openPanelHandler?.(); };
      mountRoot.appendChild(btn);
    }
    updatePanelToggleBadge();
  }

  // ----------------------------------------------------
  // 8. 托管 WebSocket 桥梁
  // ----------------------------------------------------
  function initDolaBridge() {
    if (window.__dolaBridgeInitialized) return;
    window.__dolaBridgeInitialized = true;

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
    const clientId = "dl_" + Math.random().toString(36).slice(2, 10);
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
        this._id = "dlws_" + Math.random().toString(36).slice(2, 9);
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
            platform: "dola",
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
      const acct = readDolaAccountInfo();
      send({
        type: "online",
        platform: "dola",
        mode: "dola",
        client_id: clientId,
        email: acct.account_name || "",
        url: cleanCurrentUrl(),
        credits: acct.logged_in === false ? 0 : 1,
        logged_in: acct.logged_in,
        login_reason: acct.login_reason || "",
        free_quota_available: acct.free_quota_available,
        dola_cooldown: !!acct.dola_cooldown,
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
        dolaLog(`[FlowCue-Dola v${DOLA_SCRIPT_VERSION}] ✅ 已连接桌面软件 (${wsUrl})`);
      }
    }

    desktopLocalImageReader = (filePath) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) { resolve(null); return; }
      const reqId = "dl_img_" + Math.random().toString(36).slice(2, 9);
      const timer = _unref(setTimeout(() => { pendingReads.delete(reqId); resolve(null); }, 15000));
      pendingReads.set(reqId, (msg) => { clearTimeout(timer); pendingReads.delete(reqId); resolve(msg); });
      send({ action: "read_local_image", request_id: reqId, path: String(filePath || "") });
    });

    desktopManualDownloadFn = (taskObj, targetUrl, timeoutMs = 4000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1 || !desktopConnected) { resolve({ accepted: false }); return; }
      const reqId = "dl_man_" + Math.random().toString(36).slice(2, 9);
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
      if (["ping", "get_points", "get_current_url", "locate_browser", "set_instance_name", "reset_instance_id",
           "close_browser", "clear_tasks", "stop_tasks", "run_tasks", "mark_task_downloaded", "fallback_browser_download"].includes(action)) {
        markHandshakeVerified(wsUrl);
      }
      if (action === "ping") { send({ type: "pong" }); return; }

      if (action === "get_points") {
        const acct = readDolaAccountInfo();
        const curUrl = cleanCurrentUrl();
        send({
          action: "get_points_response",
          request_id: msg.request_id,
          success: true,
          client_id: clientId,
          email: acct.account_name || "",
          url: curUrl,
          platform: "dola",
          logged_in: acct.logged_in,
          login_reason: acct.login_reason || "",
          free_quota_available: acct.free_quota_available,
          dola_cooldown: !!acct.dola_cooldown,
          quota_text: acct.quota_text,
          data: {
            remaining_points: acct.logged_in === false ? 0 : (acct.dola_cooldown ? 0 : 1),
            email: acct.account_name || "",
            url: curUrl,
            client_id: clientId,
            instance_id: identity.instance_id || "",
            instance_name: identity.instance_name || "",
            platform: "dola",
            mode: "dola",
            logged_in: acct.logged_in,
            login_reason: acct.login_reason || "",
            free_quota_available: acct.free_quota_available,
            dola_cooldown: !!acct.dola_cooldown,
            quota_text: acct.quota_text
          }
        });
        return;
      }

      if (action === "get_current_url") {
        send({ action: "get_current_url_response", request_id: msg.request_id, success: true, client_id: clientId, url: cleanCurrentUrl(), platform: "dola", data: { url: cleanCurrentUrl(), platform: "dola", client_id: clientId } });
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
          targetTask = { task_id: p.task_id || p.download_path || `dl_fb_${Date.now()}`, download_path: p.download_path || "", video_filename: p.video_filename || "", video_url: p.url || p.video_url || "", status: "success" };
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
        const loginCheck = detectDolaLoginState();
        if (loginCheck.loggedIn === false) {
          sendOnline();
          send({
            action: "run_tasks_response",
            request_id: msg.request_id,
            success: false,
            error: `Dola 页面未登录（${loginCheck.reason || "请先登录"}）`,
            error_code: "NOT_LOGGED_IN",
            logged_in: false,
            login_reason: loginCheck.reason || "Dola 页面未登录",
            client_id: clientId,
            data: { batch_id: batchId, error_code: "NOT_LOGGED_IN", logged_in: false, login_reason: loginCheck.reason || "Dola 页面未登录" }
          });
          return;
        }
        sendToExtension("keepTabAwake", {}).catch(() => {});
        if (runningPromise) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "Dola 插件正在执行其他任务", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        const incoming = Array.isArray(p.tasks) ? p.tasks : [];
        if (!incoming.length) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "任务列表为空", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        state.tasks = incoming.map((t) => ({ ...t, status: "pending", download_status: "none", download_source: "", message: "" }));
        dolaLog(`[FlowCue-Dola v${DOLA_SCRIPT_VERSION}] 📥 收到桌面端生成任务 ${incoming.length} 条，开始自动生成（批次 ${batchId}）`);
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
              send({ type: "hosted_task_status", platform: "dola", batch_id: batchId, client_id: clientId, ...st });
            }
          }
        });
        const notLoggedItem = (outcome?.results || []).find((r) => r && (r.error_code === "NOT_LOGGED_IN" || r.logged_in === false));
        if (notLoggedItem) sendOnline();
        send({
          type: "hosted_batch_finished",
          platform: "dola",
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
        try { handleMessage(JSON.parse(ev.data), wsUrl); } catch (_) {}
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

  window.__dolaAutomation = {
    version: DOLA_SCRIPT_VERSION,
    DEFAULT_VIDEO_WAIT_MS,
    detectDolaLoginState,
    readDolaAccountInfo,
    ensureNewChatIfNeeded,
    ensureChatMode,
    ensureVideoGenerationSkill,
    selectDolaModel,
    selectDolaParams,
    uploadDolaAssetsInOrder,
    fillDolaPromptAndSubmit,
    detectDolaModerationOrQuotaInMessages,
    executeSingleDolaTask,
    runQueue,
    isLikelyDolaVideoUrl,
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
      initDolaBridge();
      try { window.addEventListener?.("load", mountUi); } catch (_) {}
      const guardIv = setInterval(() => {
        if (typeof document !== "undefined" && !document.hidden && !document.getElementById("dola-panel-toggle-btn")) {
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
