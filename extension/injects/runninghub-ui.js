// injects/runninghub-ui.js - RunningHub International (www.runninghub.ai/runow/) Story Automation & Hosted Bridge
// Runs in MAIN world alongside flow-proxy.js (which supplies __flowDelay / __flowSetKeepAwake / __rhNetState).

(function() {
  "use strict";
  if (typeof window === "undefined") return;
  if (window.top && window.top !== window) return;

  const host = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
  if (!(host === "runninghub.ai" || host.endsWith(".runninghub.ai"))) return;

  const RH_SCRIPT_VERSION = "2.1.21";
  const rhLog = (typeof console !== "undefined" && typeof console.log === "function") ? console.log.bind(console) : () => {};
  const rhWarn = (typeof console !== "undefined" && typeof console.warn === "function") ? console.warn.bind(console) : () => {};
  const rhError = (typeof console !== "undefined" && typeof console.error === "function") ? console.error.bind(console) : () => {};
  rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] RunningHub 国际站自动化脚本启动...`);

  let lastChunkErrorText = "";
  let lastChunkErrorAt = 0;
  function recordChunkOrUploadRuntimeError(rawMsg) {
    const msg = String(rawMsg || "").trim();
    if (!msg) return;
    if (/awsStorageClient|text\/html.*not.*JavaScript|Importing a module script failed|Failed to fetch dynamically imported module|ERR_FAILED.*assets\//i.test(msg)) {
      lastChunkErrorText = msg;
      lastChunkErrorAt = Date.now();
    }
  }
  if (typeof window.addEventListener === "function") {
    try {
      window.addEventListener("error", (ev) => {
        recordChunkOrUploadRuntimeError(ev?.message || ev?.error?.message || ev?.filename || "");
      });
      window.addEventListener("unhandledrejection", (ev) => {
        const r = ev?.reason;
        recordChunkOrUploadRuntimeError((r && (r.message || String(r))) || "");
      });
    } catch (_) {}
  }

  // ----------------------------------------------------
  // 1. 基础桥接工具（复用 content-isolated.js 的 postMessage 通道）
  // ----------------------------------------------------
  const extensionCallbacks = new Map();
  const ackedCallbacks = new Set();
  const NON_RETRYABLE_ACTIONS = new Set(["download", "closeBrowser", "focusMyTab", "keepTabAwake", "nativeFileInputUpload"]);

  function delay(ms) {
    if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(ms);
    }
    return new Promise((r) => setTimeout(r, ms));
  }

  function sendToExtension(action, data) {
    return new Promise((resolve) => {
      const callbackId = "rh_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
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
      if (cb) {
        cb(event.data.response);
      }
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
  // 2. 运行状态与本地存储（含历史记录、下载状态与断连兜底）
  // ----------------------------------------------------
  const STORAGE_KEY = "flowcue_runninghub_state_v1";
  const MAX_HISTORY_ITEMS = 80;
  let isStopRequested = false;
  let runningPromise = null;
  const state = {
    isRunning: false,
    tasks: [],
    history: [],
    currentIndex: 0
  };

  function getTaskDisplayFilename(t) {
    if (!t || typeof t !== "object") return "video.mp4";
    if (t.video_filename) return String(t.video_filename);
    if (t.clean_stem) return `${t.clean_stem}.mp4`;
    if (t.download_path) {
      const last = String(t.download_path).split("/").pop();
      if (last) return last;
    }
    const base = String(t.segment_name || t.task_id || "story_video").replace(/[\\/:*?"<>|\r\n\t]+/g, "_");
    return base.toLowerCase().endsWith(".mp4") ? base : `${base}.mp4`;
  }

  function getTaskDownloadPath(t) {
    if (!t || typeof t !== "object") return "FlowCue_Story/video.mp4";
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
      if (t.status === "success" && t.download_status !== "downloaded") {
        count++;
      }
    }
    return count;
  }

  function updatePanelToggleBadge() {
    if (typeof document === "undefined") return;
    const btn = document.getElementById("rh-panel-toggle-btn");
    if (!btn) return;
    const pendingDl = getUndownloadedGeneratedCount();
    const total = state.tasks.length || state.history.length;
    if (pendingDl > 0) {
      btn.textContent = `📋 控制台 (${pendingDl}未下载)`;
      if (btn.style) {
        btn.style.background = "linear-gradient(135deg,#D97706,#B45309)";
        btn.style.border = "1.5px solid rgba(254,240,138,.85)";
      }
    } else if (total > 0) {
      btn.textContent = `📋 控制台 (${total})`;
      if (btn.style) {
        btn.style.background = "rgba(17,24,39,.9)";
        btn.style.border = "1px solid rgba(255,255,255,.28)";
      }
    } else {
      btn.textContent = "📋 控制台";
      if (btn.style) {
        btn.style.background = "rgba(17,24,39,.86)";
        btn.style.border = "1px solid rgba(255,255,255,.24)";
      }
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
    for (const t of state.tasks) {
      if (_matchTaskRecord(t, matcher)) applyMark(t);
    }
    for (const h of state.history) {
      if (_matchTaskRecord(h, matcher)) applyMark(h);
    }
    if (touched) {
      saveLocalState();
      renderQueueTable();
      updatePanelToggleBadge();
    }
    return touched;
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
    const netUrls = window.__rhNetState?.videoUrls || [];
    for (let i = netUrls.length - 1; i >= 0; i--) addUrl(netUrls[i], "net_state");
    const domUrls = collectDomVideoUrls();
    for (let i = domUrls.length - 1; i >= 0; i--) addUrl(domUrls[i], "dom_scan");
    return out;
  }

  async function tryInPageBlobDownload(url, fileName) {
    const cleanName = String(fileName || "video.mp4").trim() || "video.mp4";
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
            const rt = setTimeout(() => {
              try { URL.revokeObjectURL(objUrl); } catch (_) {}
            }, 60000);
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
      if (scanned.length === 1) {
        targetUrl = scanned[0].url;
      } else if (scanned.length > 0 && manual) {
        targetUrl = scanned[0].url;
      }
    }
    if (!targetUrl) {
      const msg = "未捕获到该分镜的视频链接，请点击「🔍 扫描页面已生成视频」后手动关联下载";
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

    // Tier 1: 手动下载且桌面端在线时，优先通知桌面端分段断点直下并直接保存进项目 videos/ 目录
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
          t.download_error = "";
          t.message = "已通知 FlowCue 桌面端直接下载保存...";
          upsertHistoryTask(t);
          saveLocalState();
          renderQueueTable();
          updatePanelToggleBadge();
          return { ok: true, source: "desktop", target_path: dRes.target_path || "", filename: dlPath };
        }
      } catch (_) {}
    }

    // Tier 2: 通过扩展后台 chrome.downloads 下载并归类到 FlowCue_Story/<项目>/
    const rhId = String(t.task_id || `rh_${Date.now()}`);
    const res = await sendToExtension("download", {
      url: targetUrl,
      filename: dlPath,
      task: {
        platform: "runninghub",
        taskId: rhId,
        submissionId: rhId,
        mediaId: rhId,
        download_path: dlPath,
        video_filename: fileName,
        project_name: t.project_name || "",
        segment_name: t.segment_name || "",
        batch_id: t.batch_id || "",
        manual: !!manual
      }
    });

    if (res?.error) {
      // Tier 3: 后台扩展拒绝（例如扩展未在 chrome://extensions 重载导致旧版拦截）或上下文失效时，使用页面内 Blob / 直链兜底下载并命名
      const fb = await tryInPageBlobDownload(targetUrl, fileName);
      if (fb.ok && fb.mode === "blob") {
        t.download_status = "downloaded";
        t.download_source = "browser_blob";
        t.download_error = "";
        t.message = "已通过页面直连兜底下载并命名（建议在扩展管理页刷新 FlowCue 插件）";
        upsertHistoryTask(t);
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
        return { ok: true, source: "browser_blob", filename: fileName, warning: res.error };
      }
      if (fb.ok && fb.mode === "anchor") {
        t.download_status = "downloading";
        t.download_error = "";
        t.message = "已触发浏览器直链下载（请到 chrome://extensions 刷新 FlowCue 插件）";
        upsertHistoryTask(t);
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
        return { ok: true, source: "browser_anchor", filename: fileName, warning: res.error };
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
          platform: "runninghub",
          batch_id: t.batch_id,
          task_id: t.task_id || "",
          segment_name: t.segment_name || "",
          download_path: dlPath,
          video_filename: fileName,
          status: "browser_download_failed",
          message: `浏览器下载启动失败：${res.error}`
        });
      }
      return { ok: false, error: res.error };
    }

    t._downloadId = res?.downloadId || t._downloadId;
    saveLocalState();
    return { ok: true, downloadId: res?.downloadId, filename: res?.filename || dlPath };
  }

  async function manualDownloadTask(t, overrideUrl = "") {
    if (!t || typeof t !== "object") return { ok: false, error: "任务无效" };
    const r = await triggerBrowserTaskDownload(t, { manual: true, overrideUrl });
    if (r.ok) {
      if (r.source === "desktop") {
        showRhToast(`⬇️ 已通知 FlowCue 桌面端直接下载并归位：${getTaskDisplayFilename(t)}`, false, 5000);
      } else if (r.source === "browser_blob") {
        showRhToast(`✅ 已通过页面兜底下载并命名：${getTaskDisplayFilename(t)}（建议在 chrome://extensions 刷新 FlowCue 插件）`, false, 7000);
      } else if (r.source === "browser_anchor") {
        showRhToast(`⬇️ 已触发浏览器直接下载：${getTaskDisplayFilename(t)}（建议刷新 FlowCue 插件）`, false, 6000);
      } else {
        showRhToast(`⬇️ 已启动手动下载并命名：${getTaskDisplayFilename(t)}`, false, 5000);
      }
    } else {
      showRhToast(`❌ 手动下载失败：${r.error || "未知原因"}`, true, 8000);
    }
    return r;
  }

  function handleExtensionDownloadEvent(evName, payloadData) {
    const taskMeta = payloadData?.task || {};
    if (taskMeta.platform && taskMeta.platform !== "runninghub") return;
    const matcher = {
      taskId: taskMeta.taskId,
      download_path: taskMeta.download_path || taskMeta.filename || payloadData?.filename,
      video_filename: taskMeta.video_filename,
      url: payloadData?.url || taskMeta.url
    };
    const isOk = evName === "downloadCompleted";
    if (isOk) {
      const matched = markTaskDownloaded(matcher, "browser", "浏览器已完成兜底下载并命名");
      if (!matched && taskMeta.download_path) {
        upsertHistoryTask({
          task_id: taskMeta.taskId || taskMeta.download_path,
          project_name: taskMeta.project_name || "",
          segment_name: taskMeta.segment_name || "",
          video_filename: taskMeta.video_filename || "",
          download_path: taskMeta.download_path,
          video_url: payloadData?.url || taskMeta.url || "",
          status: "success",
          download_status: "downloaded",
          download_source: "browser",
          message: "浏览器已完成兜底下载并命名"
        });
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
      }
      const fn = taskMeta.video_filename || (taskMeta.download_path ? String(taskMeta.download_path).split("/").pop() : "视频.mp4");
      showRhToast(`✅ 浏览器已完成下载并命名：${fn}`, false, 6000);
      if (isDesktopConnected() && typeof desktopSendFn === "function" && taskMeta.batch_id) {
        desktopSendFn({
          type: "hosted_task_status",
          platform: "runninghub",
          batch_id: taskMeta.batch_id,
          task_id: taskMeta.taskId || "",
          segment_name: taskMeta.segment_name || "",
          download_path: taskMeta.download_path || "",
          video_filename: fn,
          status: "browser_downloaded",
          message: `浏览器已完成下载：${taskMeta.download_path || fn}`
        });
      }
    } else if (evName === "downloadFailed") {
      const errTxt = String(payloadData?.error || "浏览器下载中断");
      for (const item of [...state.tasks, ...state.history]) {
        if (_matchTaskRecord(item, matcher)) {
          item.download_status = "failed";
          item.download_error = errTxt;
          item.message = `下载失败：${errTxt}`;
        }
      }
      saveLocalState();
      renderQueueTable();
      updatePanelToggleBadge();
      if (isDesktopConnected() && typeof desktopSendFn === "function" && taskMeta.batch_id) {
        desktopSendFn({
          type: "hosted_task_status",
          platform: "runninghub",
          batch_id: taskMeta.batch_id,
          task_id: taskMeta.taskId || "",
          segment_name: taskMeta.segment_name || "",
          download_path: taskMeta.download_path || "",
          status: "browser_download_failed",
          message: `浏览器下载中断：${errTxt}`
        });
      }
    }
  }

  // ----------------------------------------------------
  // 3. RunningHub Runow DOM 自动化核心引擎
  // ----------------------------------------------------
  function normText(s) {
    return String(s || "").replace(/\s+/g, " ").trim().toLowerCase();
  }

  function isElementDisabled(el) {
    if (!el) return true;
    if (el.disabled) return true;
    if (typeof el.hasAttribute === "function" && el.hasAttribute("disabled")) return true;
    if (typeof el.getAttribute === "function" && el.getAttribute("aria-disabled") === "true") return true;
    if (el.classList && (el.classList.contains("is-disabled") || el.classList.contains("disabled"))) return true;
    return false;
  }

  function clickElement(el) {
    if (!el) return false;
    try {
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerId: 1, isPrimary: true, button: 0, buttons: 1 }));
        el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerId: 1, isPrimary: true, button: 0, buttons: 0 }));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view: window }));
        el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, view: window }));
      }
      if (typeof el.click === "function") el.click();
      else if (typeof MouseEvent === "function") {
        el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  async function waitUntil(fn, timeoutMs = 4000, intervalMs = 80) {
    const start = Date.now();
    while (Date.now() - start <= timeoutMs) {
      if (isStopRequested) return null;
      let val = null;
      try { val = fn(); } catch (_) { val = null; }
      if (val) return val;
      await delay(intervalMs);
    }
    return null;
  }

  function getActiveCreationModeTab() {
    const tablist =
      document.querySelector('div[role="tablist"][aria-label*="创作方式"]') ||
      document.querySelector("div.qcv2-home-creation-mode[role='tablist']") ||
      document.querySelector('[role="tablist"]');
    const isTabActive = (btn) => !!(btn && (btn.classList?.contains("is-active") || btn.getAttribute?.("aria-selected") === "true"));
    if (tablist) {
      const tabs = Array.from(tablist.querySelectorAll('button[role="tab"], [role="tab"]'));
      const videoTab =
        tabs.find((b) => /^视频$/i.test(String(b.textContent || "").trim())) ||
        tabs.find((b) => /(视频|video)/i.test(String(b.textContent || "").trim())) ||
        null;
      const activeTab = tabs.find((b) => isTabActive(b)) || null;
      const activeLabel = String(activeTab?.textContent || "").replace(/\s+/g, " ").trim();
      const isVideoActive = !!(videoTab && isTabActive(videoTab));
      return { tablist, tabs, videoTab, activeTab, activeLabel, isVideoActive };
    }
    const urlStr = String((typeof location !== "undefined" && location.href) || "");
    const hasVideoParam = /[?&]mode=video(?:&|#|$)/i.test(urlStr);
    const hasModelChip = !!document.querySelector("button.qcv2-hero-chip.is-model");
    return {
      tablist: null,
      tabs: [],
      videoTab: null,
      activeTab: null,
      activeLabel: hasVideoParam ? "视频" : "",
      isVideoActive: hasVideoParam && hasModelChip
    };
  }

  function readCurrentModelChipName() {
    const chip = document.querySelector("button.qcv2-hero-chip.is-model");
    if (!chip) return "";
    return String(
      chip.querySelector?.("[data-tooltip-label]")?.textContent ||
      chip.getAttribute?.("aria-label") ||
      chip.textContent ||
      ""
    ).replace(/\s+/g, " ").trim();
  }

  function isModelNameMatchingTarget(curName, targetModel = "Minimax H3-RH Enhanced") {
    const cur = normText(curName);
    const want = normText(targetModel || "Minimax H3-RH Enhanced");
    if (!cur || !want) return false;
    if (cur === want) return true;
    const curCompact = cur.replace(/[\s\-_]+/g, "");
    const wantCompact = want.replace(/[\s\-_]+/g, "");
    return !!curCompact && curCompact === wantCompact;
  }

  function findRunowHomeNavButton() {
    const candidates = Array.from(
      document.querySelectorAll('a[href*="/runow/home"], button, a, [role="menuitem"], [role="link"]')
    );
    for (const el of candidates) {
      if (isOwnExtensionNode(el)) continue;
      const txt = String(el.textContent || "").replace(/\s+/g, " ").trim();
      if (/^(首页|首頁|home)$/i.test(txt)) return el;
    }
    return null;
  }

  async function ensureVideoTab() {
    const findVideoTabInfo = () => {
      const info = getActiveCreationModeTab();
      return info.videoTab ? { tablist: info.tablist, videoTab: info.videoTab } : null;
    };
    const isTabActive = (btn) => !!(btn && (btn.classList?.contains("is-active") || btn.getAttribute?.("aria-selected") === "true"));

    let found = await waitUntil(findVideoTabInfo, 2500, 80);
    if (!found) {
      // 若当前停留在非首页（例如旧项目详情页），自动点左侧栏「首页」返回后再切「视频」标签
      const homeBtn = findRunowHomeNavButton();
      if (homeBtn) {
        clickElement(homeBtn);
        found = await waitUntil(findVideoTabInfo, 4000, 100);
      } else {
        found = await waitUntil(findVideoTabInfo, 1500, 80);
      }
    }
    if (!found) {
      const anyTablist =
        document.querySelector('div[role="tablist"][aria-label*="创作方式"]') ||
        document.querySelector("div.qcv2-home-creation-mode[role='tablist']") ||
        document.querySelector('[role="tablist"]');
      return { ok: false, error: anyTablist ? "未找到「视频」创作标签页" : "未找到顶部创作方式 TabBar" };
    }
    const already = isTabActive(found.videoTab) && !!document.querySelector("button.qcv2-hero-chip.is-model");
    if (already) return { ok: true, already: true };

    if (!isTabActive(found.videoTab)) {
      clickElement(found.videoTab);
    }
    let retriedClick = false;
    const switchedAt = Date.now();
    const ready = await waitUntil(() => {
      const cur = findVideoTabInfo();
      const active = isTabActive(cur?.videoTab);
      if (!active && !retriedClick && Date.now() - switchedAt >= 1200 && cur?.videoTab) {
        retriedClick = true;
        clickElement(cur.videoTab);
      }
      return active && !!document.querySelector("button.qcv2-hero-chip.is-model");
    }, 6000, 80);
    if (!ready) {
      const cur = findVideoTabInfo();
      if (!isTabActive(cur?.videoTab)) return { ok: false, error: "切换「视频」创作标签页超时" };
      return { ok: false, error: "切换视频标签后未加载出模型选择按钮 (.qcv2-hero-chip.is-model)" };
    }
    await delay(450);
    return { ok: true, already: false };
  }

  function findMatchingOption(items, targetText, extractLabel) {
    const want = normText(targetText);
    if (!want) return null;
    // 1) Exact match
    for (const item of items) {
      if (isElementDisabled(item)) continue;
      const lbl = normText(extractLabel(item));
      if (lbl === want) return item;
    }
    // 2) Prefix match (e.g. "9:16" -> "9:16 (Portrait Widescreen)")
    for (const item of items) {
      if (isElementDisabled(item)) continue;
      const lbl = normText(extractLabel(item));
      if (lbl.startsWith(want) || want.startsWith(lbl)) return item;
    }
    // 3) Substring match (normalize hyphens/spaces for MiniMax/Minimax H3 etc.)
    const wantCompact = want.replace(/[\s\-_]+/g, "");
    for (const item of items) {
      if (isElementDisabled(item)) continue;
      const lbl = normText(extractLabel(item));
      const lblCompact = lbl.replace(/[\s\-_]+/g, "");
      if (lbl.includes(want) || lblCompact.includes(wantCompact)) return item;
    }
    return null;
  }

  async function selectModel(modelName) {
    const target = String(modelName || "Minimax H3-RH Enhanced").trim();
    const readChipLabel = (el) => el?.querySelector?.("[data-tooltip-label]")?.textContent || el?.getAttribute?.("aria-label") || el?.textContent || "";
    const chip0 = await waitUntil(() => document.querySelector("button.qcv2-hero-chip.is-model"), 4000, 80);
    if (!chip0) return { ok: false, error: "未找到模型选择按钮 (.qcv2-hero-chip.is-model)" };

    if (normText(readChipLabel(chip0)) === normText(target)) {
      return { ok: true, model: target, skippedClick: true };
    }

    let rows = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      const freshChip = document.querySelector("button.qcv2-hero-chip.is-model");
      if (!freshChip) return { ok: false, error: "未找到模型选择按钮 (.qcv2-hero-chip.is-model)" };
      if (!document.querySelector(".qcv2-model-dropdown")) {
        clickElement(freshChip);
      }
      rows = await waitUntil(() => {
        const dd = document.querySelector(".qcv2-model-dropdown") || document.querySelector('[role="listbox"]');
        if (!dd) return null;
        const list = Array.from(dd.querySelectorAll('.qcv2-model-row, [role="option"]'));
        return list.length ? list : null;
      }, 1400, 60);
      if (rows) break;
      await delay(180);
    }
    if (!rows) return { ok: false, error: "点击模型后未弹出模型列表 (.qcv2-model-dropdown)" };

    const match = findMatchingOption(rows, target, (r) =>
      r.querySelector(".qcv2-model-row-heading strong")?.textContent ||
      r.querySelector(".qcv2-model-row-heading")?.textContent ||
      r.textContent
    );
    if (!match) {
      const freshChip = document.querySelector("button.qcv2-hero-chip.is-model");
      if (document.querySelector(".qcv2-model-dropdown") && freshChip) clickElement(freshChip);
      return { ok: false, error: `模型列表中未找到 "${target}"` };
    }

    const pickedName = match.querySelector(".qcv2-model-row-heading strong")?.textContent?.trim() || target;
    clickElement(match);
    await waitUntil(() => {
      const curChip = document.querySelector("button.qcv2-hero-chip.is-model");
      const lbl = readChipLabel(curChip);
      return (normText(lbl) && normText(lbl) === normText(pickedName)) || !document.querySelector(".qcv2-model-dropdown");
    }, 2500, 60);
    await delay(300);
    return {
      ok: true,
      model: pickedName
    };
  }

  let prepareVideoModelPromise = null;
  async function ensureVideoAndDefaultModel(modelName = "Minimax H3-RH Enhanced") {
    if (prepareVideoModelPromise) return prepareVideoModelPromise;
    prepareVideoModelPromise = (async () => {
      const tabRes = await ensureVideoTab();
      if (!tabRes.ok) return tabRes;
      const modRes = await selectModel(modelName || "Minimax H3-RH Enhanced");
      if (!modRes.ok) return modRes;
      return { ok: true, tabSwitched: !tabRes.already, model: modRes.model || modelName };
    })();
    try {
      return await prepareVideoModelPromise;
    } finally {
      prepareVideoModelPromise = null;
    }
  }

  async function selectMode(modeName) {
    const target = String(modeName || "多模态参考").trim();
    const chip0 = await waitUntil(() => document.querySelector("button.qcv2-hero-chip.is-mode"), 3500, 80);
    if (!chip0) return { ok: false, error: "未找到生成模式按钮 (.qcv2-hero-chip.is-mode)" };

    const curLabel = chip0.querySelector("[data-tooltip-label]")?.textContent || chip0.getAttribute("aria-label") || chip0.textContent || "";
    if (normText(curLabel) === normText(target)) {
      return { ok: true, mode: target, skippedClick: true };
    }

    let items = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      const freshChip = document.querySelector("button.qcv2-hero-chip.is-mode");
      if (!freshChip) return { ok: false, error: "未找到生成模式按钮 (.qcv2-hero-chip.is-mode)" };
      if (!document.querySelector(".qcv2-multiref-menu")) {
        clickElement(freshChip);
      }
      items = await waitUntil(() => {
        const menu = document.querySelector(".qcv2-multiref-menu");
        if (!menu) return null;
        const list = Array.from(menu.querySelectorAll(".qcv2-mode-menu-item"));
        return list.length ? list : null;
      }, 1200, 60);
      if (items) break;
      await delay(150);
    }
    if (!items) return { ok: false, error: "点击模式后未弹出模式菜单 (.qcv2-multiref-menu)" };

    const match = findMatchingOption(items, target, (it) =>
      it.querySelector(".qcv2-multiref-copy strong")?.textContent || it.textContent
    );
    if (!match) {
      const freshChip = document.querySelector("button.qcv2-hero-chip.is-mode");
      if (document.querySelector(".qcv2-multiref-menu") && freshChip) clickElement(freshChip);
      return { ok: false, error: `模式菜单中未找到可用的 "${target}"（可能当前模型不支持或被禁用）` };
    }

    clickElement(match);
    await delay(250);
    return {
      ok: true,
      mode: match.querySelector(".qcv2-multiref-copy strong")?.textContent?.trim() || target
    };
  }

  function readSliderValue(track, valueEl) {
    const attrVal = track?.getAttribute?.("aria-valuenow");
    if (attrVal != null && attrVal !== "" && !isNaN(Number(attrVal))) return Number(attrVal);
    const txt = valueEl?.textContent || "";
    const m = txt.match(/(\d+)/);
    return m ? Number(m[1]) : NaN;
  }

  async function setDurationSlider(panelBody, desiredSeconds) {
    const track = panelBody.querySelector('.qcv2-aggregate-duration-track[role="slider"], [role="slider"]');
    if (!track) return { ok: false, error: "未找到视频时长滑块 ([role='slider'])" };

    const minVal = Number(track.getAttribute("aria-valuemin") || 4);
    const maxVal = Number(track.getAttribute("aria-valuemax") || 15);
    const target = Math.max(minVal, Math.min(maxVal, Math.round(Number(desiredSeconds) || 10)));
    const valueEl = panelBody.querySelector(".qcv2-panel-param__duration-value span:first-child");

    if (readSliderValue(track, valueEl) === target) {
      return { ok: true, duration: target, skipped: true, exact: true };
    }

    // 1) Coordinate pointer/mouse click along track
    try {
      const rect = typeof track.getBoundingClientRect === "function" ? track.getBoundingClientRect() : null;
      if (rect && rect.width > 10) {
        const frac = maxVal > minVal ? (target - minVal) / (maxVal - minVal) : 0;
        const cx = Math.round(rect.left + frac * rect.width);
        const cy = Math.round(rect.top + rect.height / 2);
        if (typeof PointerEvent === "function") {
          track.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 1 }));
          track.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 0 }));
        }
        if (typeof MouseEvent === "function") {
          track.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
          track.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, clientX: cx, clientY: cy, button: 0, buttons: 0 }));
          track.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, clientX: cx, clientY: cy, button: 0 }));
        }
        await delay(90);
      }
    } catch (_) {}

    // 2) Fine-tune via ArrowLeft / ArrowRight keyboard events until aria-valuenow == target
    try { track.focus?.(); } catch (_) {}
    const maxSteps = Math.max(1, (maxVal - minVal) + 3);
    for (let step = 0; step < maxSteps; step++) {
      const cur = readSliderValue(track, valueEl);
      if (cur === target) {
        return { ok: true, duration: cur, exact: true };
      }
      if (isNaN(cur)) break;
      const goRight = cur < target;
      const key = goRight ? "ArrowRight" : "ArrowLeft";
      const keyCode = goRight ? 39 : 37;
      try {
        if (typeof KeyboardEvent === "function") {
          track.dispatchEvent(new KeyboardEvent("keydown", { key, code: key, keyCode, which: keyCode, bubbles: true, cancelable: true }));
          track.dispatchEvent(new KeyboardEvent("keyup", { key, code: key, keyCode, which: keyCode, bubbles: true, cancelable: true }));
        }
      } catch (_) {}
      await delay(35);
      const after = readSliderValue(track, valueEl);
      if (after === cur) break;
    }

    const finalVal = readSliderValue(track, valueEl);
    return {
      ok: finalVal === target || !isNaN(finalVal),
      duration: isNaN(finalVal) ? target : finalVal,
      exact: finalVal === target
    };
  }

  async function selectParams({ aspectRatio, resolution, duration } = {}) {
    const wantRatio = String(aspectRatio || "9:16 (Portrait Widescreen)").trim();
    const wantRes = String(resolution || "1080p").trim();
    const wantDur = Math.max(4, Math.min(15, Math.round(Number(duration) || 10)));

    const chip0 = await waitUntil(() => document.querySelector("button.qcv2-hero-chip.is-params"), 3500, 80);
    if (!chip0) return { ok: false, error: "未找到参数设置按钮 (.qcv2-hero-chip.is-params)" };

    const ensurePanelOpen = async () => {
      for (let attempt = 0; attempt < 3; attempt++) {
        let body = document.querySelector(".qcv2-home-params-body");
        if (body) return body;
        const freshChip = document.querySelector("button.qcv2-hero-chip.is-params");
        if (!freshChip) return null;
        clickElement(freshChip);
        body = await waitUntil(() => document.querySelector(".qcv2-home-params-body"), 1200, 60);
        if (body) return body;
        await delay(150);
      }
      return null;
    };

    const panelBody = await ensurePanelOpen();
    if (!panelBody) return { ok: false, error: "未弹出参数设置面板 (.qcv2-home-params-body)" };

    // 1. 视频比例
    const ratioBtns = Array.from(panelBody.querySelectorAll(".qcv2-aggregate-ratio-grid button.qcv2-aggregate-ratio"));
    if (ratioBtns.length) {
      const rMatch = findMatchingOption(ratioBtns, wantRatio, (b) => b.textContent);
      if (rMatch && !rMatch.classList?.contains("is-active") && rMatch.getAttribute("aria-pressed") !== "true") {
        clickElement(rMatch);
        await delay(80);
      }
    }

    // 2. 视频质量 / resolution（优先匹配标题为「视频质量」的分段按钮组，避免误触其他区块）
    const paramBlocks = Array.from(panelBody.querySelectorAll(".qcv2-panel-param"));
    const resBlock =
      paramBlocks.find((blk) => /视频质量/.test(blk.firstElementChild?.textContent || "")) ||
      paramBlocks.find((blk) => blk.querySelector(".qcv2-aggregate-segment"));
    if (resBlock) {
      const resBtns = Array.from(resBlock.querySelectorAll(".qcv2-aggregate-segment button"));
      const qMatch = findMatchingOption(resBtns, wantRes, (b) => b.getAttribute("title") || b.textContent);
      if (qMatch && !qMatch.classList?.contains("is-active") && qMatch.getAttribute("aria-pressed") !== "true") {
        clickElement(qMatch);
        await delay(80);
      }
    }

    // 3. 视频时长滑块
    const durRes = await setDurationSlider(panelBody, wantDur);

    // 关闭参数面板，避免遮挡后续发送
    if (document.querySelector(".qcv2-home-params-body")) {
      const closeChip = document.querySelector("button.qcv2-hero-chip.is-params");
      if (closeChip) clickElement(closeChip);
      await delay(100);
    }

    return {
      ok: true,
      duration: durRes.duration,
      exactDuration: !!durRes.exact
    };
  }

  const EXTENSION_UI_SEL = "#flow-batch-overlay, #flow-batch-fab, #rh-floating-toast";

  function isInsideExtensionUi(el) {
    if (!el || el.nodeType !== 1) return false;
    if (typeof el.closest === "function" && el.closest(EXTENSION_UI_SEL)) return true;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.id === "flow-batch-overlay" || cur.id === "flow-batch-fab" || cur.id === "rh-floating-toast") return true;
      cur = cur.parentNode || cur.parentElement;
    }
    return false;
  }

  function isDescendantOf(el, ancestorSelector) {
    if (!el || el.nodeType !== 1) return false;
    if (typeof el.closest === "function") return !!el.closest(ancestorSelector);
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (typeof cur.matches === "function" && cur.matches(ancestorSelector)) return true;
      cur = cur.parentNode || cur.parentElement;
    }
    return false;
  }

  function findHeroComposerRoot() {
    const hero = document.querySelector(".qcv2-hero-input");
    if (hero) return hero;
    const anchor =
      document.querySelector(".qcv2-hero-mention-editor[contenteditable='true'], div[role='textbox'].qcv2-hero-mention-editor") ||
      document.querySelector("input[type='file'][data-qcv2-local-reference-input]");
    let cur = anchor?.parentNode || anchor?.parentElement;
    while (cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement) {
      if (cur.querySelector?.('button[data-testid="hero-send"], button.qcv2-hero-send-button, button.qcv2-hero-chip.is-model')) {
        return cur;
      }
      cur = cur.parentNode || cur.parentElement;
    }
    return document.body || document.documentElement || document;
  }

  function hasCounterDescendant(el) {
    if (!el || typeof el.querySelectorAll !== "function") return false;
    const leaves = el.querySelectorAll("span, div, em, p");
    for (const node of leaves) {
      if (isDescendantOf(node, ".qcv2-hero-mention-editor")) continue;
      if (node.querySelector?.("span, div, button, img")) continue;
      const t = String(node.textContent || "").trim();
      const m = t.match(/^(\d{1,2})\s*\/\s*(\d{1,2})$/);
      if (m) {
        const num = parseInt(m[1], 10);
        const den = parseInt(m[2], 10);
        if (den >= 3 && den <= 20 && num <= den) return true;
      }
    }
    return false;
  }

  function findCardContainer(el, root) {
    if (!el) return null;
    let cur = el;
    let best = null;
    while (cur && cur.nodeType === 1 && cur !== root && cur !== document.body && !isInsideExtensionUi(cur)) {
      if (cur.querySelector?.(".qcv2-hero-mention-editor, .qcv2-hero-chips")) break;
      if (hasCounterDescendant(cur)) break;
      const imgsHere = cur.querySelectorAll?.("img")?.length || 0;
      if (imgsHere > 1) break;
      if (imgsHere === 1) {
        best = cur;
        const hasBadgeOrRemove = !!(
          cur.querySelector?.('.qcv2-ref-kind-mark, button[aria-label*="清除"], button[aria-label*="删除"], button[aria-label*="移除"], svg.lucide-x') ||
          /^(?:图片|图像|image)\s*\d+$/i.test(String(cur.textContent || "").replace(/\s+/g, " ").trim())
        );
        if (cur.tagName !== "IMG" && cur.tagName !== "BUTTON" && hasBadgeOrRemove) {
          return cur;
        }
      }
      cur = cur.parentNode || cur.parentElement;
    }
    return best || el;
  }

  function readRefCounterCount() {
    const root = findHeroComposerRoot();
    if (!root || typeof root.querySelectorAll !== "function") return 0;
    let best = 0;
    for (const node of root.querySelectorAll("span, div, em, p")) {
      if (isInsideExtensionUi(node) || isDescendantOf(node, ".qcv2-hero-mention-editor, .qcv2-hero-chips")) continue;
      if (node.querySelector?.("span, div, button, img")) continue;
      const t = String(node.textContent || "").trim();
      const m = t.match(/^(\d{1,2})\s*\/\s*(\d{1,2})$/);
      if (m) {
        const num = parseInt(m[1], 10);
        const den = parseInt(m[2], 10);
        if (den >= 3 && den <= 20 && num <= den && num > best) {
          best = num;
        }
      }
    }
    return best;
  }

  function getRefPreviewItems() {
    const root = findHeroComposerRoot();
    if (!root || typeof root.querySelectorAll !== "function") return [];

    const clean = (arr) => Array.from(arr).filter((el) => !isInsideExtensionUi(el) && !isDescendantOf(el, ".qcv2-hero-mention-editor, .qcv2-hero-mention-tag"));

    // 1. 原版横向参考区
    const s1 = clean(root.querySelectorAll(".qcv2-hero-reference-list .qcv2-ref-preview:not(.qcv2-ref-expand-button)"));
    if (s1.length) return s1;

    // 2. 不限父容器的 .qcv2-ref-preview
    const s2 = clean(root.querySelectorAll(".qcv2-ref-preview:not(.qcv2-ref-expand-button)"));
    if (s2.length) return s2;

    // 3. [data-reference-order-item]
    const s3 = clean(root.querySelectorAll("[data-reference-order-item]"));
    if (s3.length) return s3;

    // 4. 带 .qcv2-ref-kind-mark 或清除/删除按钮的卡片容器
    const marksAndClear = clean(root.querySelectorAll('.qcv2-ref-kind-mark, button[aria-label*="清除参考"], button[aria-label*="删除参考"], button[aria-label*="移除"], button[aria-label="清除参考图"]'));
    if (marksAndClear.length) {
      const cards = [];
      const seen = new Set();
      for (const el of marksAndClear) {
        const card = findCardContainer(el, root);
        if (card && !seen.has(card)) { seen.add(card); cards.push(card); }
      }
      if (cards.length) return cards;
    }

    // 5. composer 内的 blob: / data:image/ 缩略图容器（排除 @图片 chips、模型图标、chip 按钮）
    const blobImgs = clean(root.querySelectorAll("img")).filter((img) => {
      if (isDescendantOf(img, ".qcv2-hero-mention-tag, .qcv2-model-row-icon, button.qcv2-hero-chip")) return false;
      const src = String(img.getAttribute("src") || img.src || "");
      return src.startsWith("blob:") || src.startsWith("data:image/");
    });
    if (blobImgs.length) {
      const cards = [];
      const seen = new Set();
      for (const img of blobImgs) {
        const card = findCardContainer(img, root);
        if (card && !seen.has(card)) { seen.add(card); cards.push(card); }
      }
      if (cards.length) return cards;
    }

    // 6. 徽标文字为 "图片 1" / "图片1" / "image 1" 的叶子元素对应卡片
    const badgeNodes = clean(root.querySelectorAll("span, div")).filter((el) => {
      if (el.querySelector?.("span, div, img")) return false;
      return /^(?:图片|图像|image)\s*\d+$/i.test(String(el.textContent || "").trim());
    });
    if (badgeNodes.length) {
      const cards = [];
      const seen = new Set();
      for (const b of badgeNodes) {
        const card = findCardContainer(b, root);
        if (card && !seen.has(card)) { seen.add(card); cards.push(card); }
      }
      if (cards.length) return cards;
    }

    return [];
  }

  function getRefCount() {
    return Math.max(getRefPreviewItems().length, readRefCounterCount());
  }

  function collectRefBlobUrls() {
    const items = getRefPreviewItems();
    const urls = items.map((item) => {
      const img = item.tagName === "IMG" ? item : item.querySelector?.("img");
      return img ? (img.getAttribute("src") || img.src || "") : "";
    });
    const nonEmpty = urls.filter(Boolean);
    if (nonEmpty.length > 0 && nonEmpty.length >= readRefCounterCount()) {
      return urls;
    }
    // 兜底直接从 composer 内读取非 chip 的 blob:/data:image/ 缩略图
    const root = findHeroComposerRoot();
    if (!root || typeof root.querySelectorAll !== "function") return urls;
    const fallbackUrls = [];
    for (const img of root.querySelectorAll("img")) {
      if (isInsideExtensionUi(img) || isDescendantOf(img, ".qcv2-hero-mention-editor, .qcv2-hero-mention-tag, .qcv2-model-row-icon, button.qcv2-hero-chip")) continue;
      const src = String(img.getAttribute("src") || img.src || "");
      if (src.startsWith("blob:") || src.startsWith("data:image/")) fallbackUrls.push(src);
    }
    return fallbackUrls.length >= nonEmpty.length ? fallbackUrls : urls;
  }

  function findRefClearButtons() {
    const root = findHeroComposerRoot();
    const btns = [];
    const seen = new Set();
    const pushIfValid = (b) => {
      if (!b || seen.has(b) || isInsideExtensionUi(b) || isDescendantOf(b, ".qcv2-hero-mention-editor, .qcv2-hero-chips")) return;
      seen.add(b);
      btns.push(b);
    };
    if (root && typeof root.querySelectorAll === "function") {
      root.querySelectorAll('button[aria-label="清除参考图"], button[aria-label*="清除参考"], button[aria-label*="删除参考"], button[aria-label*="移除"]').forEach(pushIfValid);
    }
    if (!btns.length) {
      for (const card of getRefPreviewItems()) {
        card.querySelectorAll?.("button").forEach((b) => {
          const al = String(b.getAttribute("aria-label") || "");
          if (/清除|删除|移除|remove|delete|close/i.test(al) || b.querySelector?.("svg.lucide-x") || /^[×✕x]$/i.test(String(b.textContent || "").trim())) {
            pushIfValid(b);
          }
        });
      }
    }
    return btns;
  }

  async function clearReferences() {
    for (let i = 0; i < 20; i++) {
      const clearBtns = findRefClearButtons();
      if (!clearBtns.length || getRefCount() === 0) break;
      clickElement(clearBtns[0]);
      await delay(90);
    }
  }

  function dataUrlToFileObj(dataUrl, fileName) {
    if (!dataUrl || !String(dataUrl).startsWith("data:")) return null;
    const parts = String(dataUrl).split(",");
    if (parts.length < 2) return null;
    const mimeMatch = parts[0].match(/data:([^;]+)/i);
    const mime = mimeMatch ? mimeMatch[1] : "image/jpeg";
    const bin = atob(parts[1]);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], fileName || "image.png", { type: mime });
  }

  async function loadReferenceImageAsFile(imgSpec) {
    const localPath = typeof imgSpec === "string" ? imgSpec : (imgSpec?.path || "");
    const fileName = (typeof imgSpec === "object" && imgSpec?.name) || localPath.split(/[\\/]/).pop() || "ref.png";
    const embeddedUrl = (typeof imgSpec === "object" && (imgSpec.data_url || imgSpec.image_data_url || imgSpec.src)) || "";

    if (embeddedUrl && String(embeddedUrl).startsWith("data:image/")) {
      const f = dataUrlToFileObj(embeddedUrl, fileName);
      if (f) return f;
    }
    if (localPath && typeof desktopLocalImageReader === "function") {
      try {
        const wsRes = await desktopLocalImageReader(localPath);
        if (wsRes && wsRes.success && wsRes.data_url) {
          const f = dataUrlToFileObj(wsRes.data_url, wsRes.name || fileName);
          if (f) return f;
        }
      } catch (_) {}
    }
    if (localPath) {
      try {
        const bgRes = await sendToExtension("readLocalImage", { path: localPath });
        if (bgRes && bgRes.ok && bgRes.dataUrl) {
          const f = dataUrlToFileObj(bgRes.dataUrl, bgRes.name || fileName);
          if (f) return f;
        }
      } catch (_) {}
    }
    return null;
  }

  // 严格按 @image1 → @imageN 顺序逐张注入参考图，每传 1 张等待数量 +1，确保 @图片1..@图片9 顺序 100% 锁定
  async function uploadReferenceImagesInOrder(images, { imageLoader = null } = {}) {
    await clearReferences();
    const list = Array.isArray(images) ? images.slice(0, 9) : [];
    if (!list.length) return { ok: true, count: 0, blobUrls: [] };

    const findRefInput = () =>
      document.querySelector("input[type='file'][data-qcv2-local-reference-input]") ||
      findHeroComposerRoot()?.querySelector?.("input[type='file']:not([data-qcv2-reference-replacement])") ||
      document.querySelector("input[type='file']:not([data-qcv2-reference-replacement])");

    if (!findRefInput()) {
      return { ok: false, error: "未找到参考图上传控件 (input[data-qcv2-local-reference-input])" };
    }

    const injectFileIntoInput = (targetInput, fileObj) => {
      try { targetInput.value = ""; } catch (_) {}
      const dt = new DataTransfer();
      dt.items.add(fileObj);
      targetInput.files = dt.files;
      targetInput.dispatchEvent(new Event("input", { bubbles: true }));
      targetInput.dispatchEvent(new Event("change", { bubbles: true }));
    };

    for (let i = 0; i < list.length; i++) {
      if (isStopRequested) return { ok: false, error: "用户已停止" };
      const spec = list[i];
      const localPath = typeof spec === "string" ? spec : (spec?.path || "");
      const fileName = (typeof spec === "object" && spec?.name) || localPath.split(/[\\/]/).pop() || `ref_${i + 1}.png`;
      const embeddedUrl = (typeof spec === "object" && (spec.data_url || spec.image_data_url || spec.src)) || "";

      const fileInput = findRefInput();
      if (!fileInput) {
        return { ok: false, error: `上传第 ${i + 1} 张 (${fileName}) 时未找到参考图上传控件` };
      }
      const beforeCount = getRefCount();

      let injected = false;
      let channelUsed = "";
      let debuggerError = "";
      let readLocalError = "";

      if (typeof imageLoader === "function") {
        const file = await imageLoader(spec, i);
        if (!file) {
          return { ok: false, error: `无法读取第 ${i + 1} 张参考图字节: ${fileName}` };
        }
        injectFileIntoInput(fileInput, file);
        injected = true;
        channelUsed = "custom_loader";
      } else {
        // 通道 1：内嵌 data_url 直注
        if (embeddedUrl && String(embeddedUrl).startsWith("data:image/")) {
          const f = dataUrlToFileObj(embeddedUrl, fileName);
          if (f) {
            injectFileIntoInput(fileInput, f);
            injected = true;
            channelUsed = "data_url";
          }
        }

        // 通道 2：FlowCue 桌面端 WebSocket 直传（无需 Chrome file:// 权限，即使打开 F12 也可用）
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

        // 通道 3：chrome.debugger DOM.setFileInputFiles 原生注入（无需 file:// 权限；F12 关闭时可用）
        if (!injected && localPath) {
          const tryNativeInputOnce = async () => {
            const targetInp = findRefInput() || fileInput;
            try { targetInp.value = ""; } catch (_) {}
            try {
              targetInp.setAttribute("data-rh-upload-target", "1");
              return await sendToExtension("nativeFileInputUpload", {
                paths: [localPath],
                selector: "input[data-rh-upload-target='1']",
                force: true
              });
            } catch (e) {
              return { ok: false, error: String(e?.message || e) };
            } finally {
              try { targetInp.removeAttribute("data-rh-upload-target"); } catch (_) {}
            }
          };

          let dbgRes = await tryNativeInputOnce();
          if (dbgRes && dbgRes.portClosed) {
            await delay(600);
            if (getRefCount() >= beforeCount + 1) {
              injected = true;
              channelUsed = "cdp_native_input";
            } else {
              await delay(400);
              dbgRes = await tryNativeInputOnce();
            }
          }
          if (!injected && dbgRes && dbgRes.ok && !dbgRes.portClosed) {
            injected = true;
            channelUsed = "cdp_native_input";
          } else if (!injected && dbgRes && (dbgRes.error || dbgRes.code || dbgRes.portClosed)) {
            debuggerError = (dbgRes.portClosed ? "port_closed: " : "") + String(dbgRes.error || dbgRes.code || "message port closed");
          }
        }

        // 通道 4：扩展后台 file:// fetch 兜底（需扩展开启「允许访问文件网址」）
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
            } else if (bgRes && bgRes.error) {
              readLocalError = String(bgRes.error);
            }
          } catch (e) {
            readLocalError = String(e?.message || e);
          }
        }
      }

      if (!injected) {
        let hint = "";
        if (/port_closed/i.test(debuggerError)) {
          hint = "（插件后台通信通道断开，请到 chrome://extensions 点击 FlowCue 插件「刷新」并刷新本页，或在 FlowCue 开启「🔌 开始识别浏览器」走桌面端直传）";
        } else if (/debugger|devtools|occupied/i.test(debuggerError)) {
          hint = "（检测到 F12 开发者工具占用了调试器；请关闭 F12 后重试，或在 FlowCue 点击「🔌 开始识别浏览器」走桌面直传）";
        } else if (/file:\/\/|文件网址|HTTP/i.test(readLocalError) || debuggerError) {
          hint = "（请先关闭 F12 后重试，或开启 FlowCue「🔌 开始识别浏览器」/ 扩展「允许访问文件网址」）";
        }
        rhError(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ❌ 第 ${i + 1} 张参考图读取失败:`, { fileName, debuggerError, readLocalError });
        return { ok: false, error: `无法读取第 ${i + 1} 张参考图字节: ${fileName}${hint}` };
      }

      rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 参考图 ${i + 1}/${list.length} 已注入 (${channelUsed}): ${fileName}, before=${beforeCount}, 等待页面挂载...`);
      let mounted = false;
      if (channelUsed === "cdp_native_input") {
        mounted = await waitUntil(() => getRefCount() >= beforeCount + 1, 4000, 80);
        if (!mounted) {
          try {
            const curInp = findRefInput();
            if (curInp && curInp.files && curInp.files.length > 0) {
              curInp.dispatchEvent(new Event("input", { bubbles: true }));
              curInp.dispatchEvent(new Event("change", { bubbles: true }));
              mounted = await waitUntil(() => getRefCount() >= beforeCount + 1, 1000, 80);
            }
          } catch (_) {}
        }
        if (!mounted && localPath) {
          try {
            const bgRes = await sendToExtension("readLocalImage", { path: localPath });
            if (bgRes && bgRes.ok && bgRes.dataUrl) {
              const f = dataUrlToFileObj(bgRes.dataUrl, bgRes.name || fileName);
              const curInp = findRefInput();
              if (f && curInp) {
                injectFileIntoInput(curInp, f);
                channelUsed = "bg_file_url_fallback";
                mounted = await waitUntil(() => getRefCount() >= beforeCount + 1, 3000, 80);
              }
            }
          } catch (_) {}
        }
      } else {
        mounted = await waitUntil(() => getRefCount() >= beforeCount + 1, 8000, 80);
      }
      if (!mounted) {
        const snap = {
          beforeCount,
          afterCount: getRefCount(),
          items: getRefPreviewItems().length,
          counter: readRefCounterCount(),
          blobUrls: collectRefBlobUrls()
        };
        rhError(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ❌ 第 ${i + 1} 张参考图挂载超时:`, snap);
        return { ok: false, error: `第 ${i + 1} 张参考图 (${fileName}) 注入后 8s 内未出现在预览列表 (before=${beforeCount}, now=${snap.afterCount})，中止以避免顺序错位` };
      }
      rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ✅ 参考图 ${i + 1}/${list.length} 已上墙: total=${getRefCount()} (items=${getRefPreviewItems().length}, counter=${readRefCounterCount()})`);
      await delay(220);
    }

    return { ok: true, count: list.length, blobUrls: collectRefBlobUrls() };
  }

  // 把文本中的 @imageK / @图片K 转为 RunningHub 原生 <span class="qcv2-hero-mention-tag is-image" data-mention-index="k-1">@图片k</span> 芯片
  function buildMentionFragment(doc, promptText, refBlobUrls = [], refCount = 0) {
    const frag = doc.createDocumentFragment();
    const text = String(promptText || "");
    const re = /@(?:image|图片)(\d+)/gi;
    let lastIndex = 0;
    let match;
    const maxSlots = Math.max(Number(refCount) || 0, Array.isArray(refBlobUrls) ? refBlobUrls.length : 0, 9);

    while ((match = re.exec(text)) !== null) {
      if (match.index > lastIndex) {
        frag.appendChild(doc.createTextNode(text.slice(lastIndex, match.index)));
      }
      const num = parseInt(match[1], 10);
      if (num >= 1 && num <= maxSlots) {
        const span = doc.createElement("span");
        span.className = "qcv2-hero-mention-tag is-image";
        span.setAttribute("contenteditable", "false");
        span.setAttribute("data-mention-kind", "image");
        span.setAttribute("data-mention-index", String(num - 1));

        const blobUrl = Array.isArray(refBlobUrls) ? (refBlobUrls[num - 1] || "") : "";
        if (blobUrl) {
          const img = doc.createElement("img");
          img.setAttribute("src", blobUrl);
          img.setAttribute("alt", "");
          span.appendChild(img);
        }

        const lbl = doc.createElement("span");
        lbl.className = "qcv2-hero-mention-label";
        lbl.textContent = `@图片${num}`;
        span.appendChild(lbl);
        frag.appendChild(span);
      } else {
        frag.appendChild(doc.createTextNode(match[0]));
      }
      lastIndex = re.lastIndex;
    }

    if (lastIndex < text.length) {
      frag.appendChild(doc.createTextNode(text.slice(lastIndex)));
    }
    return frag;
  }

  async function fillMentionPrompt(promptText, refBlobUrls = [], refCount = 0) {
    const editor = document.querySelector(".qcv2-hero-mention-editor[contenteditable='true'], div[role='textbox'].qcv2-hero-mention-editor");
    if (!editor) return { ok: false, error: "未找到提示词输入框 (.qcv2-hero-mention-editor)" };

    try { editor.focus?.(); } catch (_) {}
    const frag = buildMentionFragment(document, promptText, refBlobUrls, refCount);
    if (typeof editor.replaceChildren === "function") {
      editor.replaceChildren(frag);
    } else {
      editor.textContent = "";
      editor.appendChild(frag);
    }
    try { editor.dataset.empty = String(!String(promptText || "").trim()); } catch (_) {}

    try {
      if (typeof window.getSelection === "function" && typeof document.createRange === "function") {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(editor);
        range.collapse(false);
        sel?.removeAllRanges?.();
        sel?.addRange?.(range);
      }
    } catch (_) {}

    try {
      if (typeof InputEvent === "function") {
        try {
          editor.dispatchEvent(new InputEvent("beforeinput", {
            bubbles: true,
            cancelable: true,
            inputType: "insertText",
            data: editor.textContent || ""
          }));
        } catch (_) {}
        editor.dispatchEvent(new InputEvent("input", {
          bubbles: true,
          cancelable: true,
          inputType: "insertText",
          data: editor.textContent || ""
        }));
      }
      editor.dispatchEvent(new Event("input", { bubbles: true }));
      if (typeof KeyboardEvent === "function") {
        editor.dispatchEvent(new KeyboardEvent("keyup", { key: " ", code: "Space", keyCode: 32, which: 32, bubbles: true }));
      }
      editor.dispatchEvent(new Event("change", { bubbles: true }));
    } catch (_) {}

    await delay(150);
    return { ok: true, mentionCount: editor.querySelectorAll(".qcv2-hero-mention-tag").length };
  }

  function collectDomVideoUrls() {
    const urls = [];
    document.querySelectorAll("video[src], video source[src], a[href*='.mp4'], [data-video-url*='.mp4']").forEach((el) => {
      const u = (el.getAttribute("src") || el.getAttribute("href") || el.getAttribute("data-video-url") || el.currentSrc || "").trim();
      if (/^https:\/\/[^\s"'<>]+\.mp4/i.test(u)) urls.push(u);
    });
    return urls;
  }

  function detectRunningHubLoginState() {
    // 1) Explicit login / auth route
    try {
      const pathStr = String((typeof location !== "undefined" && location.pathname) || "");
      if (/\/(login|signin|sign-in|auth)\b/i.test(pathStr)) {
        return { loggedIn: false, reason: "当前处于登录页面" };
      }
    } catch (_) {}

    // 2) Composer fee pill explicitly prompting login ("登录后显示价格" / "Sign in to view price")
    const feeEl = document.querySelector(".qcv2-hero-fee-value, .qcv2-hero-fee-pill");
    const feeText = (feeEl?.textContent || "").replace(/\s+/g, " ").trim();
    if (/(?:登录后显示价格|请先登录|登录后查看|登录后显示|sign\s*in\s*to\s*(?:view|see)\s*price|log\s*in\s*to\s*(?:view|see)\s*price|login\s*to\s*(?:view|see)\s*price)/i.test(feeText)) {
      return { loggedIn: false, reason: `页面提示「${feeText}」` };
    }

    // 3) Sidebar account trigger showing "登录 Runow" / "同步项目与创作记录" / "Sign in"
    const acctEl = document.querySelector('button[data-testid="miora-account-trigger"], .qcv2-miora-account-trigger, .qcv2-miora-sidebar-footer .qcv2-miora-account');
    const acctText = (acctEl?.textContent || "").replace(/\s+/g, " ").trim();
    const hasEmail = /[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/.test(acctText);
    if (acctText && !hasEmail) {
      if (/(?:登录\s*runow|立即登录|点击登录|请先登录|请登录|同步项目与创作记录|^登录$|sign\s*in(?:\s+to\s+runow)?|log\s*in(?:\s+to\s+runow)?|sync\s*projects)/i.test(acctText)) {
        return { loggedIn: false, reason: `侧边栏显示「${acctText.slice(0, 32)}」` };
      }
    }

    // 4) Visible login modal / dialog popped up (e.g. expired session after clicking generate)
    const dialogs = document.querySelectorAll?.('[role="dialog"], .qcv2-modal, .ant-modal, [class*="login-modal"], [class*="auth-modal"]') || [];
    for (const dlg of dialogs) {
      if (isOwnExtensionNode(dlg)) continue;
      if (dlg.hasAttribute?.("hidden") || dlg.getAttribute?.("aria-hidden") === "true") continue;
      if (dlg.style?.display === "none" || dlg.style?.visibility === "hidden") continue;
      if (typeof getComputedStyle === "function") {
        try {
          const cs = getComputedStyle(dlg);
          if (cs && (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0")) continue;
        } catch (_) {}
      }
      const dTxt = (dlg.textContent || "").replace(/\s+/g, " ").trim();
      if (dTxt && dTxt.length <= 600 && /(?:登录\s*runow|欢迎登录|手机号登录|邮箱登录|登录\s*\/\s*注册|continue\s+with\s+google|sign\s+in\s+to\s+runow|log\s+in\s+to\s+runow)/i.test(dTxt)) {
        return { loggedIn: false, reason: "页面弹出登录弹窗" };
      }
    }

    // 5) Positive confirmation of logged-in session
    if (hasEmail) return { loggedIn: true, reason: "" };
    if (feeText && (/(?:免费|free|^0$)/i.test(feeText) || /\d+/.test(feeText))) {
      return { loggedIn: true, reason: "" };
    }
    if (acctText && !/(?:登录|login|sign\s*in)/i.test(acctText)) {
      return { loggedIn: true, reason: "" };
    }

    return { loggedIn: null, reason: "" };
  }

  function createNotLoggedInError(reason = "") {
    const detail = reason ? `（${reason}）` : "";
    const err = new Error(`RunningHub 页面未登录账号${detail}，已跳过生成`);
    err.errorCode = "NOT_LOGGED_IN";
    err.loginReason = String(reason || "RunningHub 页面未登录");
    return err;
  }

  function readRunningHubAccountInfo(targetModel = "Minimax H3-RH Enhanced") {
    let email = "";
    const emailRe = /([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})/;
    const acctEl = document.querySelector('button[data-testid="miora-account-trigger"], .qcv2-miora-account-trigger');
    if (acctEl) {
      const m = (acctEl.textContent || "").match(emailRe);
      if (m) email = m[1].toLowerCase();
    }
    const loginState = detectRunningHubLoginState();
    const modeInfo = getActiveCreationModeTab();
    const curModelName = readCurrentModelChipName();
    if (loginState.loggedIn === false) {
      return {
        email: "",
        credits: null,
        logged_in: false,
        login_reason: loginState.reason || "RunningHub 页面未登录",
        free_quota_available: null,
        quota_verified: false,
        active_mode: modeInfo.activeLabel || "",
        active_model: curModelName || "",
        quota_text: "🔒 未登录 RunningHub",
        balanceText: "🔒 未登录"
      };
    }

    const wantModel = String(targetModel || "Minimax H3-RH Enhanced").trim();
    const onVideoAndTargetModel = modeInfo.isVideoActive && isModelNameMatchingTarget(curModelName, wantModel);
    const feeEl = document.querySelector(".qcv2-hero-fee-value, .qcv2-hero-fee-pill");
    const feeText = (feeEl?.textContent || "").replace(/\s+/g, " ").trim();
    let credits = window.__rhNetState?.lastCredits ?? null;

    // 严格防误判：只有在「视频」创作页且当前模型已切换为目标 MiniMax H3 模型时，
    // 才读取费用标签判定今日免费额度；停留在 Agent / 图片页或 Seedance 等其他模型时绝不误判为「已用完」！
    if (!onVideoAndTargetModel) {
      let pendingHint = "⏳ 待检测额度 (点刷新额度)";
      if (!modeInfo.isVideoActive) {
        pendingHint = modeInfo.activeLabel
          ? `⏳ 待检测额度 (当前:${modeInfo.activeLabel}页)`
          : "⏳ 待检测额度 (未在视频页)";
      } else if (curModelName) {
        pendingHint = `⏳ 待检测额度 (当前:${curModelName})`;
      }
      return {
        email,
        credits,
        logged_in: loginState.loggedIn,
        login_reason: "",
        free_quota_available: null,
        quota_verified: false,
        active_mode: modeInfo.activeLabel || "",
        active_model: curModelName || "",
        quota_text: pendingHint,
        balanceText: pendingHint
      };
    }

    if (credits === null && /^\d+$/.test(feeText)) credits = parseInt(feeText, 10);

    let freeQuotaAvailable = null;
    let quotaText = feeText || "⏳ 待检测";
    if (/免费|free|^0$/i.test(feeText)) {
      freeQuotaAvailable = true;
      quotaText = "🎁 今日免费可用 (1次)";
    } else if (/\d+/.test(feeText)) {
      freeQuotaAvailable = false;
      quotaText = `⛔ 今日已用完 (需${feeText})`;
    }
    return {
      email,
      credits,
      logged_in: loginState.loggedIn,
      login_reason: "",
      free_quota_available: freeQuotaAvailable,
      quota_verified: freeQuotaAvailable !== null,
      active_mode: "视频",
      active_model: curModelName,
      quota_text: quotaText,
      balanceText: quotaText
    };
  }

  function isOwnExtensionNode(el) {
    let cur = el;
    while (cur) {
      const id = String(cur.id || "");
      if (/^(?:flow-batch|flow-rh|rh-floating|flow-toast)/.test(id)) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function detectComposerUploadError() {
    const root = findHeroComposerRoot() || document;
    const scope = [root];
    if (root !== document && document?.body) scope.push(document.body);
    const re = /参考图或视频上传失|参考图上传失败|视频上传失败|图片上传失败|上传失败|upload\s*failed/i;
    for (const container of scope) {
      const nodes = container?.querySelectorAll?.("div, span, p, a, button") || [];
      for (const el of nodes) {
        if (isOwnExtensionNode(el)) continue;
        const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
        if (!txt || txt.length > 80) continue;
        if (el.children && el.children.length > 2) continue;
        if (re.test(txt)) {
          const hint = (lastChunkErrorText && Date.now() - lastChunkErrorAt < 60000)
            ? "（检测到 RunningHub 前端上传脚本或静态资源加载异常，建议 F5 刷新页面后重试）"
            : "（建议 F5 刷新页面后重新提交）";
          return { detected: true, text: txt, hint };
        }
      }
    }
    return { detected: false, text: "", hint: "" };
  }

  function getExecutionFailedCardsInfo() {
    const failElements = [];
    const nodes = document.querySelectorAll?.("div, span, p, a, button") || [];
    const failRe = /^(?:⚠️\s*)?(?:执行失败|生成失败|任务失败|Execution failed|Generation failed)$/i;
    for (const el of nodes) {
      if (isOwnExtensionNode(el)) continue;
      const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 32) continue;
      if (el.children && el.children.length > 2) continue;
      if (failRe.test(txt)) {
        const hasChildMatch = Array.from(el.children || []).some((ch) =>
          failRe.test((ch.textContent || "").replace(/\s+/g, " ").trim())
        );
        if (!hasChildMatch) {
          failElements.push(el);
        }
      }
    }
    let latestDetail = "";
    if (failElements.length > 0) {
      const first = failElements[0];
      const card = first.closest?.("[class*='card'], [class*='item'], [class*='task'], [class*='result']") || first.parentElement;
      if (card) {
        const detail = (card.textContent || "").replace(/\s+/g, " ").trim();
        if (detail && detail.length <= 220) latestDetail = detail;
      }
    }
    return { count: failElements.length, latestDetail };
  }

  function hasActiveGeneratingCard() {
    const nodes = document.querySelectorAll?.("div, span, p") || [];
    for (const el of nodes) {
      if (isOwnExtensionNode(el)) continue;
      const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 120) continue;
      if (el.children && el.children.length > 2) continue;
      if (/任务已提交[，,]?\s*正在获取生成进度|正在获取生成进度|\d+\s*个生成中|生成中\.\.\./i.test(txt)) {
        return true;
      }
    }
    return false;
  }

  async function waitForSendButtonReady({ timeoutMs = 120000, pollMs = 250, stableChecks = 2, uploadErrorChecks = 2, onWaitTick = null } = {}) {
    const findSendBtn = () => document.querySelector('button[data-testid="hero-send"], button.qcv2-hero-send-button');
    if (!findSendBtn()) {
      return { ok: false, error: "未找到生成发送按钮 (button[data-testid='hero-send'])" };
    }

    const pulseEditorOnce = () => {
      const editor = document.querySelector(".qcv2-hero-mention-editor[contenteditable='true'], div[role='textbox'].qcv2-hero-mention-editor");
      if (!editor) return;
      try {
        editor.focus?.();
        if (typeof window.getSelection === "function" && typeof document.createRange === "function") {
          const sel = window.getSelection();
          const range = document.createRange();
          range.selectNodeContents(editor);
          range.collapse(false);
          sel?.removeAllRanges?.();
          sel?.addRange?.(range);
        }
        if (typeof document.execCommand === "function") {
          const inserted = document.execCommand("insertText", false, " ");
          if (inserted !== false) {
            document.execCommand("delete", false);
            return;
          }
        }
        if (typeof Event === "function") {
          editor.dispatchEvent(new Event("input", { bubbles: true }));
        }
      } catch (_) {}
    };

    const start = Date.now();
    let stableCount = 0;
    let uploadErrHits = 0;
    let pulsedAtStart = false;
    let pulsedAfterWait = false;
    let lastReportedSec = 0;

    while (Date.now() - start <= timeoutMs) {
      if (isStopRequested) {
        return { ok: false, error: "用户已停止任务" };
      }
      const upErr = detectComposerUploadError();
      if (upErr.detected) {
        stableCount = 0;
        uploadErrHits++;
        if (uploadErrHits >= Math.max(1, Number(uploadErrorChecks) || 2)) {
          return {
            ok: false,
            errorCode: "UPLOAD_FAILED",
            error: `RunningHub 页面提示「${upErr.text}」${upErr.hint}`
          };
        }
      } else {
        uploadErrHits = 0;
        const btn = findSendBtn();
        const ready = !!(btn && !isElementDisabled(btn));
        if (ready) {
          stableCount++;
          if (stableCount >= stableChecks) {
            return { ok: true, button: btn, waitedMs: Date.now() - start };
          }
        } else {
          stableCount = 0;
          const elapsed = Date.now() - start;
          if (elapsed >= 350 && !pulsedAtStart) {
            pulsedAtStart = true;
            pulseEditorOnce();
          }
          if (elapsed >= 6000 && !pulsedAfterWait) {
            pulsedAfterWait = true;
            const editor = document.querySelector(".qcv2-hero-mention-editor[contenteditable='true'], div[role='textbox'].qcv2-hero-mention-editor");
            try {
              if (editor && typeof Event === "function") {
                editor.dispatchEvent(new Event("input", { bubbles: true }));
              }
            } catch (_) {}
          }
          const sec = Math.floor(elapsed / 1000);
          if (sec >= 1 && sec !== lastReportedSec) {
            lastReportedSec = sec;
            onWaitTick?.(sec, Math.round(timeoutMs / 1000));
          }
        }
      }
      await delay(pollMs);
    }

    return {
      ok: false,
      error: `等待发送按钮激活超时（已等待 ${Math.round(timeoutMs / 1000)} 秒仍为灰色禁用，请检查参考图云端上传是否失败、提示词是否生效或今日免费额度是否已用完）`
    };
  }

  const DEFAULT_VIDEO_WAIT_MS = 120 * 60 * 1000; // 120 分钟（2 小时），适配 RunningHub 长排队高画质渲染
  let activeVideoWaitCancel = null;

  function waitForGeneratedVideoUrl({
    beforeNet = new Set(),
    beforeDom = new Set(),
    beforeFailCount = 0,
    failConfirmChecks = 2,
    maxWaitMs = DEFAULT_VIDEO_WAIT_MS,
    pollIntervalMs = null,
    onWaitingMinute = null
  } = {}) {
    const findUrlNow = () => {
      const netUrls = window.__rhNetState?.videoUrls || [];
      const netHit = netUrls.find((u) => !beforeNet.has(u));
      if (netHit) return { url: netHit, source: "net_state" };
      const domUrls = collectDomVideoUrls();
      const domHit = domUrls.find((u) => !beforeDom.has(u));
      if (domHit) return { url: domHit, source: "dom_scan" };
      return null;
    };

    if (isStopRequested) return Promise.resolve({ ok: false, stopped: true });
    const immediate = findUrlNow();
    if (immediate) return Promise.resolve({ ok: true, ...immediate });

    return new Promise((resolve) => {
      const start = Date.now();
      const limitMs = Math.max(50, Number(maxWaitMs) || DEFAULT_VIDEO_WAIT_MS);
      const maxMin = Math.max(1, Math.round(limitMs / 60000));
      const reqFailChecks = Math.max(1, Number(failConfirmChecks) || 2);
      let settled = false;
      let timerId = null;
      let lastMinuteReported = 0;
      let failHits = 0;

      const cleanup = () => {
        if (timerId !== null) {
          clearTimeout(timerId);
          timerId = null;
        }
        try { window.removeEventListener?.("flowcue-rh-net", onNetEvent); } catch (_) {}
        try { document?.removeEventListener?.("visibilitychange", onVisChange); } catch (_) {}
        if (activeVideoWaitCancel === cancelOnStop) {
          activeVideoWaitCancel = null;
        }
      };

      const finish = (res) => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(res);
      };

      const cancelOnStop = () => {
        finish({ ok: false, stopped: true });
      };
      activeVideoWaitCancel = cancelOnStop;

      const onNetEvent = (ev) => {
        if (settled) return;
        if (isStopRequested) {
          finish({ ok: false, stopped: true });
          return;
        }
        const detail = ev?.detail;
        if (detail?.type === "video_url" && detail.url && !beforeNet.has(detail.url)) {
          finish({ ok: true, url: detail.url, source: "net_event" });
        }
      };

      const nextDelayMs = (elapsed) => {
        if (typeof pollIntervalMs === "number" && pollIntervalMs > 0) {
          return Math.min(pollIntervalMs, Math.max(10, limitMs - elapsed));
        }
        const hidden = !!(typeof document !== "undefined" && document.hidden);
        let base;
        if (elapsed < 2 * 60 * 1000) base = hidden ? 8000 : 5000;
        else if (elapsed < 10 * 60 * 1000) base = hidden ? 20000 : 12000;
        else base = hidden ? 30000 : 20000;
        return Math.min(base, Math.max(50, limitMs - elapsed));
      };

      const checkAndSchedule = () => {
        if (settled) return;
        if (isStopRequested) {
          finish({ ok: false, stopped: true });
          return;
        }
        const hit = findUrlNow();
        if (hit) {
          finish({ ok: true, ...hit });
          return;
        }
        const waitLogin = detectRunningHubLoginState();
        if (waitLogin.loggedIn === false) {
          finish({
            ok: false,
            notLoggedIn: true,
            errorCode: "NOT_LOGGED_IN",
            loginReason: waitLogin.reason,
            error: `RunningHub 页面未登录账号${waitLogin.reason ? `（${waitLogin.reason}）` : ""}，已跳过生成`
          });
          return;
        }
        const elapsed = Date.now() - start;
        const failInfo = getExecutionFailedCardsInfo();
        if (failInfo.count > beforeFailCount && !hasActiveGeneratingCard()) {
          failHits++;
          if (failHits >= reqFailChecks) {
            finish({
              ok: false,
              executionFailed: true,
              failCount: failInfo.count,
              error: `RunningHub 页面提示「执行失败」${failInfo.latestDetail ? `（${failInfo.latestDetail}）` : ""}`
            });
            return;
          }
          const confirmWait = typeof pollIntervalMs === "number" && pollIntervalMs > 0
            ? Math.min(pollIntervalMs, Math.max(10, limitMs - elapsed))
            : Math.min(800, nextDelayMs(elapsed));
          timerId = setTimeout(checkAndSchedule, confirmWait);
          return;
        }
        failHits = 0;

        if (elapsed >= limitMs) {
          finish({
            ok: false,
            error: `等待 RunningHub 生成视频超时（${maxMin} 分钟内未捕获到新的 MP4 链接）`
          });
          return;
        }
        const elapsedMin = Math.floor(elapsed / 60000);
        if (elapsedMin >= 1 && elapsedMin !== lastMinuteReported) {
          lastMinuteReported = elapsedMin;
          try { onWaitingMinute?.(elapsedMin, maxMin); } catch (_) {}
        }
        const waitNext = nextDelayMs(elapsed);
        timerId = setTimeout(checkAndSchedule, waitNext);
      };

      const onVisChange = () => {
        if (settled || (typeof document !== "undefined" && document.hidden)) return;
        if (timerId !== null) {
          clearTimeout(timerId);
          timerId = null;
        }
        checkAndSchedule();
      };

      try { window.addEventListener?.("flowcue-rh-net", onNetEvent); } catch (_) {}
      try { document?.addEventListener?.("visibilitychange", onVisChange); } catch (_) {}

      const firstWait = nextDelayMs(0);
      timerId = setTimeout(checkAndSchedule, firstWait);
    });
  }

  async function executeSingleRunningHubTask(task, onProgress, onSubmitted) {
    if (!task || typeof task !== "object") {
      throw new Error("任务对象无效");
    }
    const modelName = task.model || "Minimax H3-RH Enhanced";
    const modeName = task.mode || "多模态参考";
    const aspectRatio = task.aspect_ratio || "9:16 (Portrait Widescreen)";
    const resolution = task.resolution || "1080p";
    const duration = Math.max(4, Math.min(15, Math.round(Number(task.duration) || 10)));
    const images = Array.isArray(task.images) ? task.images : [];
    const rawMaxAttempts = Number(task.max_attempts ?? task.maxAttempts);
    // 桌面端托管可显式传 max_attempts=1（禁用页内原窗重发，交由桌面端执行「关闭原浏览器→重开同一浏览器→重试1次」）；独立使用默认保留 2 次
    const maxAttempts = (Number.isFinite(rawMaxAttempts) && rawMaxAttempts >= 1) ? Math.floor(rawMaxAttempts) : 2;
    const isPanelOpen = () => {
      const ov = document.getElementById("flow-batch-overlay");
      return !!(ov && ov.style && ov.style.display && ov.style.display !== "none");
    };

    rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ▶ 开始执行分镜: ${task.segment_name || task.task_id || "未命名"}`, { modelName, modeName, aspectRatio, resolution, duration, imageCount: images.length });

    const preLogin = detectRunningHubLoginState();
    if (preLogin.loggedIn === false) {
      rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 检测到 RunningHub 页面未登录（${preLogin.reason}），跳过生成！`);
      throw createNotLoggedInError(preLogin.reason);
    }

    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      if (isStopRequested) throw new Error("用户已停止任务");

      const loopLogin = detectRunningHubLoginState();
      if (loopLogin.loggedIn === false) {
        rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 检测到 RunningHub 页面未登录（${loopLogin.reason}），跳过生成！`);
        throw createNotLoggedInError(loopLogin.reason);
      }

      const composerEditor = document.querySelector(".qcv2-hero-mention-editor[contenteditable='true'], div[role='textbox'].qcv2-hero-mention-editor");
      const canReuseExistingComposer = attempt > 1
        && !!document.querySelector('button[data-testid="hero-send"], button.qcv2-hero-send-button')
        && !!(composerEditor && String(composerEditor.textContent || "").trim())
        && (images.length === 0 || getRefCount() >= images.length)
        && !detectComposerUploadError().detected;

      if (attempt === 1 || !canReuseExistingComposer) {
        onProgress?.(attempt > 1 ? "检测到执行失败，正在重新填写参数与提示词重试..." : "正在切换视频模式并设置参数...");
        const tabRes = await ensureVideoTab();
        if (!tabRes.ok) throw new Error(tabRes.error);
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 1/5 视频标签就绪 (attempt ${attempt}/${maxAttempts})`);

        const modRes = await selectModel(modelName);
        if (!modRes.ok) throw new Error(modRes.error);
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 2/5 模型已选择:`, modRes.model || modelName);

        const afterModelLogin = detectRunningHubLoginState();
        if (afterModelLogin.loggedIn === false) {
          rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 选择模型后检测到 RunningHub 未登录（${afterModelLogin.reason}），跳过上传与生成！`);
          throw createNotLoggedInError(afterModelLogin.reason);
        }

        const modeRes = await selectMode(modeName);
        if (!modeRes.ok) throw new Error(modeRes.error);
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 3/5 模式已选择:`, modeRes.mode || modeName);

        const paramRes = await selectParams({ aspectRatio, resolution, duration });
        if (!paramRes.ok) throw new Error(paramRes.error);
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 4/5 参数已设置:`, paramRes);

        onProgress?.(`正在按顺序上传 ${images.length} 张参考图 (@图片1~${images.length})...`);
        const upRes = await uploadReferenceImagesInOrder(images);
        if (!upRes.ok) throw new Error(upRes.error);

        onProgress?.("正在填入带 @图片N 引用芯片的提示词...");
        const promptRes = await fillMentionPrompt(task.prompt || "", upRes.blobUrls || [], images.length);
        if (!promptRes.ok) throw new Error(promptRes.error);
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 5/5 提示词已填入:`, promptRes);
      } else {
        onProgress?.("⚠️ 检测到页面提示「执行失败」，当前页面参考图与提示词仍保留，直接自动重发第 2 次...");
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔄 检测到「执行失败」，直接再次点击发送进行第 2 次重试（最后 1 次）...`);
        await ensureVideoTab();
      }

      const waitRes = await waitForSendButtonReady({
        timeoutMs: Number(task.send_ready_timeout_ms) > 0 ? Number(task.send_ready_timeout_ms) : 120000,
        pollMs: Number(task.send_ready_poll_ms) > 0 ? Number(task.send_ready_poll_ms) : 250,
        stableChecks: Number(task.send_ready_stable_checks) > 0 ? Number(task.send_ready_stable_checks) : 2,
        uploadErrorChecks: Number(task.upload_error_checks) > 0 ? Number(task.upload_error_checks) : 2,
        onWaitTick: (sec, maxSec) => {
          onProgress?.(`参考图云端处理中，等待发送按钮激活... (${sec}s/${maxSec}s)`);
          if (!isPanelOpen() && (sec === 1 || sec % 2 === 0)) {
            showRhToast(`⏳ 参考图正在上传至云端，等待发送按钮激活... (${sec}s)`, false, 5000);
          }
        }
      });
      if (!waitRes.ok) {
        throw new Error(waitRes.error);
      }
      const sendBtn = waitRes.button;

      const beforeNet = new Set(window.__rhNetState?.videoUrls || []);
      const beforeDom = new Set(collectDomVideoUrls());
      const beforeFailCount = getExecutionFailedCardsInfo().count;

      const beforeSendLogin = detectRunningHubLoginState();
      if (beforeSendLogin.loggedIn === false) {
        rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 发送前检测到 RunningHub 页面未登录（${beforeSendLogin.reason}），中止点击发送！`);
        throw createNotLoggedInError(beforeSendLogin.reason);
      }

      rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🚀 发送按钮已激活（第 ${attempt}/${maxAttempts} 次，等待 ${(waitRes.waitedMs / 1000).toFixed(1)}s），点击发送开始生成...`);
      clickElement(sendBtn);

      const confirmMs = Number(task.submit_confirm_ms) > 0 ? Number(task.submit_confirm_ms) : 1500;
      const confirmStart = Date.now();
      await delay(Math.min(250, confirmMs));
      while (Date.now() - confirmStart < confirmMs) {
        if (isStopRequested) throw new Error("用户已停止任务");
        const postClickLogin = detectRunningHubLoginState();
        if (postClickLogin.loggedIn === false) {
          rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 点击发送后检测到未登录/登录弹窗（${postClickLogin.reason}），中止等待！`);
          throw createNotLoggedInError(postClickLogin.reason);
        }
        const hasNewNet = (window.__rhNetState?.videoUrls || []).some((u) => !beforeNet.has(u));
        const hasClearedRefs = images.length > 0 && getRefCount() === 0;
        if (isElementDisabled(sendBtn) || hasClearedRefs || hasNewNet) break;
        await delay(100);
      }
      const finalConfirmLogin = detectRunningHubLoginState();
      if (finalConfirmLogin.loggedIn === false) {
        rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 提交确认阶段检测到未登录（${finalConfirmLogin.reason}），中止等待！`);
        throw createNotLoggedInError(finalConfirmLogin.reason);
      }

      onProgress?.(
        attempt > 1
          ? "🔄 已自动重新点击发送（第 2 次），正在低占用等待 RunningHub 返回结果视频..."
          : "已提交生成，正在等待 RunningHub 返回结果视频..."
      );
      rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ✅ 第 ${attempt}/${maxAttempts} 次提交已发送，切换低占用模式继续等待结果视频（最长 ${Math.max(1, Math.round((Number(task.max_wait_ms) > 0 ? Number(task.max_wait_ms) : DEFAULT_VIDEO_WAIT_MS) / 60000))} 分钟）...`);
      if (attempt === 1) {
        try { onSubmitted?.({ waitedMs: waitRes.waitedMs }); } catch (_) {}
      }
      try { window.__flowSetKeepAwake?.("passive"); } catch (_) {}
      if (!isPanelOpen()) {
        showRhToast(
          attempt > 1
            ? "🔄 检测到「执行失败」，已自动重发（第 2 次）继续等待结果..."
            : "🚀 发送按钮已激活并提交生成，正在低占用等待视频返回...",
          false,
          6000
        );
      }

      const waitVideoRes = await waitForGeneratedVideoUrl({
        beforeNet,
        beforeDom,
        beforeFailCount,
        failConfirmChecks: Number(task.fail_confirm_checks) > 0 ? Number(task.fail_confirm_checks) : 2,
        maxWaitMs: Number(task.max_wait_ms) > 0 ? Number(task.max_wait_ms) : DEFAULT_VIDEO_WAIT_MS,
        pollIntervalMs: Number(task.poll_interval_ms) > 0 ? Number(task.poll_interval_ms) : null,
        onWaitingMinute: (elapsedMin, maxMin) => {
          const retryTag = attempt > 1 ? " [第2次自动重试]" : "";
          onProgress?.(`云端生成中${retryTag}... 已等待 ${elapsedMin} 分钟（低占用监听，上限 ${maxMin} 分钟）`);
        }
      });

      if (waitVideoRes.ok) {
        return { ok: true, video_url: waitVideoRes.url, retried: attempt > 1 };
      }
      if (waitVideoRes.stopped) {
        throw new Error("用户已停止任务");
      }
      if (waitVideoRes.notLoggedIn || waitVideoRes.errorCode === "NOT_LOGGED_IN") {
        throw createNotLoggedInError(waitVideoRes.loginReason || "请先登录 RunningHub");
      }
      if (waitVideoRes.executionFailed && attempt < maxAttempts) {
        rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ⚠️ 第 ${attempt} 次提交后页面提示「执行失败」，准备在当前页自动点击发送重试 1 次...`, waitVideoRes.error);
        onProgress?.("⚠️ 检测到页面提示「执行失败」，正在当前页自动点击发送重试（仅限 1 次）...");
        if (!isPanelOpen()) {
          showRhToast("⚠️ 检测到「执行失败」，正在自动重新提交（最多重试 1 次）...", true, 5000);
        }
        await delay(Number(task.retry_backoff_ms) > 0 ? Number(task.retry_backoff_ms) : 600);
        continue;
      }
      if (attempt > 1 && waitVideoRes.executionFailed) {
        throw new Error(`已自动重试 1 次仍执行失败：${waitVideoRes.error}`);
      }
      throw new Error(waitVideoRes.error);
    }
  }

  async function runQueue(tasks, { batchId = "", statusHook = null, allowDisconnectFallback = false } = {}) {
    if (runningPromise) return runningPromise;
    isStopRequested = false;
    state.isRunning = true;
    try { window.__flowSetKeepAwake?.(true); } catch (_) {}

    const list = Array.isArray(tasks) ? tasks : state.tasks;
    runningPromise = (async () => {
      const results = [];
      for (let i = 0; i < list.length; i++) {
        if (isStopRequested) break;
        try { window.__flowSetKeepAwake?.(true); } catch (_) {}
        const t = list[i];
        t.status = "generating";
        saveLocalState();
        renderQueueTable();

        let submittedFired = false;
        let lastProgressMsg = "正在填充参数与上传参考图...";
        try {
          statusHook?.({
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            status: "generating",
            message: lastProgressMsg
          });
          const res = await executeSingleRunningHubTask(
            t,
            (msg) => {
              t.message = msg;
              renderQueueTable();
              const isWaitHeartbeat = submittedFired && /已等待 \d+ 分钟|执行失败|自动重试|自动重发|第 2 次/.test(String(msg || ""));
              if ((!submittedFired || isWaitHeartbeat) && msg && msg !== lastProgressMsg) {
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
              submittedFired = true;
              t.status = "submitted";
              t.message = "已提交生成，正在等待 RunningHub 返回结果视频...";
              saveLocalState();
              renderQueueTable();
              statusHook?.({
                task_id: t.task_id || "",
                segment_name: t.segment_name || "",
                status: "submitted",
                message: `已发送成功（等待激活 ${((info?.waitedMs || 0) / 1000).toFixed(1)}s），云端生成中...`
              });
            }
          );
          t.status = "success";
          t.video_url = res.video_url;
          t.video_filename = getTaskDisplayFilename(t);
          t.download_path = getTaskDownloadPath(t);
          t.batch_id = batchId || t.batch_id || "";
          if (t.download_status !== "downloaded") {
            t.download_status = "none";
          }
          t.message = "已捕获生成视频直链";
          const connectedNow = !!(statusHook && isDesktopConnected());
          t._awaitingDesktopDl = connectedNow;
          upsertHistoryTask(t);
          saveLocalState();
          renderQueueTable();
          updatePanelToggleBadge();

          results.push({
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            video_filename: t.video_filename,
            download_path: t.download_path || "",
            target_video_path: t.target_video_path || "",
            status: "success",
            video_url: res.video_url
          });
          statusHook?.({
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            video_filename: t.video_filename,
            download_path: t.download_path || "",
            status: "success",
            video_url: res.video_url
          });
          if ((!statusHook || (allowDisconnectFallback && !isDesktopConnected())) && t.download_path) {
            // 单机无托管，或等待期间与 FlowCue 桌面端已断开连接：直接走浏览器兜底下载并按规范命名
            if (statusHook && !isDesktopConnected()) {
              t._autoFallbackTriggered = true;
              showRhToast(`⚠️ 与 FlowCue 桌面端连接已断开，正自动在浏览器兜底下载：${t.video_filename}`, false, 6000);
            }
            await triggerBrowserTaskDownload(t, { manual: false });
          }
        } catch (err) {
          const isNotLoggedIn = err?.errorCode === "NOT_LOGGED_IN" || /未登录/.test(String(err?.message || ""));
          const errCode = isNotLoggedIn ? "NOT_LOGGED_IN" : (err?.errorCode || "");
          const loginReason = isNotLoggedIn ? String(err?.loginReason || err?.message || "RunningHub 页面未登录") : "";
          t.status = "failed";
          t.message = String(err?.message || err);
          rhError(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ❌ 任务执行失败 (${t.segment_name || t.task_id || ""}):`, err);
          const failPayload = {
            task_id: t.task_id || "",
            segment_name: t.segment_name || "",
            status: "failed",
            message: t.message,
            ...(errCode ? { error_code: errCode } : {}),
            ...(isNotLoggedIn ? { logged_in: false, login_reason: loginReason } : {})
          };
          results.push(failPayload);
          statusHook?.(failPayload);
          if (isNotLoggedIn) {
            showRhToast(`🔒 ${t.message}`, true, 7000);
            saveLocalState();
            renderQueueTable();
            break;
          }
        }
        saveLocalState();
        renderQueueTable();
        if (!isStopRequested && i + 1 < list.length) await delay(2000);
      }
      state.isRunning = false;
      runningPromise = null;
      try { window.__flowSetKeepAwake?.(false); } catch (_) {}
      return { results, stopped: isStopRequested, batch_id: batchId };
    })();

    return runningPromise;
  }

  // ----------------------------------------------------
  // 4. 单一绿色闪电悬浮球（橙黄底色 + RunningHub 绿色闪电）与非阻塞 Toast
  // ----------------------------------------------------
  let uiMounted = false;
  let quickRunBusy = false;
  let spaGuardTimer = null;
  let toastHideTimer = null;

  function showRhToast(msg, isError = false, durationMs = null) {
    if (typeof document === "undefined" || !document.body) return;
    let toast = document.getElementById("rh-floating-toast");
    if (!toast) {
      toast = document.createElement("div");
      toast.id = "rh-floating-toast";
      document.body.appendChild(toast);
    }
    const ms = durationMs != null ? durationMs : (isError ? 15000 : 4500);
    const bg = isError ? "rgba(185,28,28,.95)" : "rgba(17,24,39,.94)";
    const border = isError ? "1px solid rgba(252,165,165,.6)" : "1px solid rgba(167,139,250,.5)";
    const pe = isError ? "pointer-events:auto;cursor:pointer;" : "pointer-events:none;";
    toast.style.cssText = `position:fixed;bottom:195px;right:24px;max-width:420px;padding:10px 14px;border-radius:10px;background:${bg};color:#fff;border:${border};box-shadow:0 8px 24px rgba(0,0,0,.35);font-size:13px;line-height:1.45;z-index:2147483645;font-family:Inter,system-ui,sans-serif;${pe}word-break:break-word;display:block;`;
    toast.textContent = String(msg || "");
    toast.onclick = isError ? () => { openPanelHandler?.(); } : null;
    if (toastHideTimer) clearTimeout(toastHideTimer);
    toastHideTimer = setTimeout(() => {
      try { toast.style.display = "none"; } catch (_) {}
    }, ms);
    if (typeof toastHideTimer?.unref === "function") toastHideTimer.unref();
  }

  function parseTasksJson(rawText) {
    const cleaned = String(rawText || "").trim();
    if (!cleaned) return [];
    const obj = JSON.parse(cleaned);
    let list = [];
    if (Array.isArray(obj)) {
      list = obj;
    } else if (obj && Array.isArray(obj.tasks)) {
      list = obj.tasks;
    } else if (obj && typeof obj === "object" && (obj.prompt !== undefined || obj.segment_name || obj.task_id)) {
      list = [obj];
    }
    return list
      .filter((it) => it && typeof it === "object")
      .map((it) => ({ ...it, status: "pending", message: "" }));
  }

  async function quickRunFromClipboard(overrideText) {
    if (quickRunBusy || runningPromise) {
      showRhToast("⚡ 队列正在执行中，请等待完成或先点击停止", true, 4000);
      return { ok: false, error: "busy" };
    }
    quickRunBusy = true;
    try {
      let raw = typeof overrideText === "string" ? overrideText : "";
      if (!raw) {
        try {
          if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.readText === "function") {
            raw = await navigator.clipboard.readText();
          }
        } catch (_) {
          raw = "";
        }
      }
      if (!raw && typeof prompt === "function" && typeof overrideText !== "string") {
        try { raw = prompt("请粘贴 FlowCue 复制的单个分镜 JSON：", "") || ""; } catch (_) {}
      }
      if (!String(raw || "").trim()) {
        showRhToast("⚡ 剪贴板为空，请先在 FlowCue 点击某分镜的「📋 复制JSON」", true, 5000);
        return { ok: false, error: "empty" };
      }

      let tasks = [];
      try {
        tasks = parseTasksJson(raw);
      } catch (e) {
        showRhToast(`⚡ 剪贴板不是有效的任务 JSON：${e.message}`, true, 5000);
        return { ok: false, error: e.message };
      }
      if (!tasks.length) {
        showRhToast("⚡ JSON 中未解析到可执行分镜任务", true, 5000);
        return { ok: false, error: "no_tasks" };
      }

      state.tasks = tasks;
      saveLocalState();
      renderQueueTable();

      const firstTitle = tasks[0].segment_name || tasks[0].model || "Minimax H3-RH Enhanced";
      showRhToast(`⚡ 已读取 ${tasks.length} 个任务（${firstTitle}），正在设置参数、按序传图并生成...`, false, 5000);

      const outcome = await runQueue(state.tasks);
      const firstFail = (outcome?.results || []).find((r) => r.status === "failed");
      if (firstFail) {
        showRhToast(`❌ 生成失败：${firstFail.message || "未知原因"}（点击此提示查看详情）`, true, 15000);
        return { ok: false, error: firstFail.message || "failed", outcome };
      }
      if (outcome?.stopped) {
        showRhToast("⏹ 已停止当前 RunningHub 任务", false, 4000);
        return { ok: false, error: "stopped", outcome };
      }
      showRhToast("✅ 视频生成完成，已触发下载！", false, 6000);
      return { ok: true, outcome };
    } finally {
      quickRunBusy = false;
    }
  }

  function ensureSpaGuard() {
    if (spaGuardTimer || typeof setInterval !== "function") return;
    spaGuardTimer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      const fab = document.getElementById("flow-batch-fab");
      if (document.body && (!fab || !fab.classList?.contains("rh-single-fab") || !document.getElementById("flow-batch-overlay"))) {
        uiMounted = false;
        mountUi();
      }
    }, 6000);
    if (typeof spaGuardTimer?.unref === "function") spaGuardTimer.unref();
  }

  function mountUi() {
    if (!document.body) return;
    const curFab = document.getElementById("flow-batch-fab");
    const hasSingleFab = !!(curFab && curFab.classList?.contains("rh-single-fab"));
    const hasOverlay = !!document.getElementById("flow-batch-overlay");
    if (uiMounted && hasSingleFab && hasOverlay) return;

    let overlay = document.getElementById("flow-batch-overlay");
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.id = "flow-batch-overlay";
      overlay.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.68);backdrop-filter:blur(8px);z-index:2147483640;display:none;align-items:center;justify-content:center;";

      const panel = document.createElement("div");
      panel.id = "flow-batch-panel";
      panel.style.cssText = "width:86vw;max-width:1050px;height:80vh;background:#121216;color:#f3f4f6;border:1px solid rgba(255,255,255,.15);border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:12px;box-sizing:border-box;font-family:Inter,system-ui,sans-serif;";

      const hdr = document.createElement("div");
      hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;";
      const title = document.createElement("div");
      title.style.cssText = "font-size:17px;font-weight:700;";
      title.textContent = `🎬 FlowCue v${RH_SCRIPT_VERSION} · RunningHub (Runow 国际站) 故事视频控制台`;
      const closeBtn = document.createElement("button");
      closeBtn.textContent = "✕ 关闭";
      closeBtn.style.cssText = "background:#374151;color:#fff;border:none;border-radius:6px;padding:6px 12px;cursor:pointer;";
      closeBtn.onclick = () => {
        overlay.classList?.remove("active");
        overlay.style.display = "none";
      };
      hdr.appendChild(title);
      hdr.appendChild(closeBtn);

      const actions = document.createElement("div");
      actions.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;align-items:center;";
      const mkBtn = (txt, bg, fn) => {
        const b = document.createElement("button");
        b.textContent = txt;
        b.style.cssText = `background:${bg};color:#fff;border:none;border-radius:6px;padding:7px 14px;font-weight:600;cursor:pointer;`;
        b.onclick = fn;
        return b;
      };
      actions.appendChild(mkBtn("📥 从剪贴板导入 JSON", "#7c3aed", async () => {
        let raw = "";
        try { raw = await navigator.clipboard.readText(); } catch (_) {
          raw = prompt("请粘贴 FlowCue 导出的 RunningHub JSON 内容：", "") || "";
        }
        if (!raw) return;
        try {
          const list = parseTasksJson(raw);
          if (!list.length) { showRhToast("未解析到有效任务", true); return; }
          state.tasks = list;
          saveLocalState();
          renderQueueTable();
        } catch (e) {
          showRhToast("JSON 解析失败: " + e.message, true);
        }
      }));
      actions.appendChild(mkBtn("🚀 开始队列生成", "#16a34a", () => { runQueue(state.tasks); }));
      actions.appendChild(mkBtn("⏹ 停止", "#dc2626", () => {
        isStopRequested = true;
        try { activeVideoWaitCancel?.(); } catch (_) {}
      }));
      actions.appendChild(mkBtn("⬇️ 下载全部未下载", "#0284c7", async () => {
        const candidates = [...state.tasks, ...state.history].filter((it) => it && it.status === "success" && it.download_status !== "downloaded");
        if (!candidates.length) {
          showRhToast("✅ 当前没有待下载的已生成视频", false, 3500);
          return;
        }
        const seen = new Set();
        let started = 0;
        for (const item of candidates) {
          const k = item.task_id || getTaskDownloadPath(item);
          if (seen.has(k)) continue;
          seen.add(k);
          const r = await manualDownloadTask(item);
          if (r.ok) started++;
        }
        showRhToast(`⬇️ 已触发 ${started} 个未下载视频的浏览器兜底下载`, false, 5000);
      }));
      actions.appendChild(mkBtn("🔍 扫描页面已生成视频", "#0d9488", () => {
        renderPageScanResults();
      }));
      actions.appendChild(mkBtn("🧹 清空列表", "#4b5563", () => {
        if (runningPromise) return;
        state.tasks = [];
        saveLocalState();
        renderQueueTable();
        updatePanelToggleBadge();
      }));

      const scanWrap = document.createElement("div");
      scanWrap.id = "rh-scan-results";
      scanWrap.style.cssText = "display:none;max-height:150px;overflow-y:auto;border:1px solid rgba(45,212,191,.35);border-radius:8px;padding:8px;background:rgba(15,23,42,.8);font-size:12px;";

      const tableWrap = document.createElement("div");
      tableWrap.id = "rh-queue-list";
      tableWrap.style.cssText = "flex:1;overflow-y:auto;border:1px solid rgba(255,255,255,.1);border-radius:8px;padding:8px;font-size:13px;";

      panel.appendChild(hdr);
      panel.appendChild(actions);
      panel.appendChild(scanWrap);
      panel.appendChild(tableWrap);
      overlay.appendChild(panel);
      document.body.appendChild(overlay);
    }

    const openPanel = () => {
      renderQueueTable();
      overlay.classList?.add("active");
      overlay.style.opacity = "1";
      overlay.style.pointerEvents = "auto";
      overlay.style.display = "flex";
    };
    openPanelHandler = openPanel;

    if (!document.getElementById("rh-panel-toggle-btn")) {
      const panelBtn = document.createElement("button");
      panelBtn.id = "rh-panel-toggle-btn";
      panelBtn.type = "button";
      panelBtn.textContent = "📋 控制台";
      panelBtn.title = "打开 FlowCue RunningHub 控制台（查看下载状态 / 断连手动兜底下载并命名）";
      panelBtn.style.cssText = "position:fixed;bottom:174px;right:24px;padding:5px 10px;border-radius:999px;background:rgba(17,24,39,.88);color:#fff;border:1px solid rgba(255,255,255,.26);font-size:11px;font-weight:600;cursor:pointer;box-shadow:0 4px 12px rgba(0,0,0,.32);z-index:2147483635;";
      panelBtn.addEventListener("click", (e) => {
        e.stopPropagation?.();
        openPanel();
      });
      document.body.appendChild(panelBtn);
    }

    // 仅保留单一「橙黄圆底 + 绿色闪电」一键运行按钮，移除无用 ＋ 号与旧双胶囊
    let existingFab = document.getElementById("flow-batch-fab");
    if (existingFab && !existingFab.classList?.contains("rh-single-fab")) {
      existingFab.remove();
      existingFab = null;
    }

    if (!existingFab) {
      const mkSvg = (tag) => (
        typeof document.createElementNS === "function"
          ? document.createElementNS("http://www.w3.org/2000/svg", tag)
          : document.createElement(tag)
      );

      const quickBtn = document.createElement("button");
      quickBtn.id = "flow-batch-fab";
      quickBtn.className = "rh-single-fab";
      quickBtn.type = "button";
      quickBtn.setAttribute("data-rh-fab", "single-quick");
      quickBtn.title = "⚡ 一键执行 RunningHub 分镜：读取剪贴板 JSON → 自动选视频/Minimax H3 → 按序传图 → 发送生成";
      quickBtn.style.cssText = "position:fixed;bottom:112px;right:24px;width:54px;height:54px;border-radius:50%;padding:0;border:2px solid rgba(255,255,255,.58);background:linear-gradient(145deg,#FDBA31 0%,#F59E0B 48%,#EA580C 100%);display:flex;align-items:center;justify-content:center;cursor:pointer;box-shadow:0 8px 24px rgba(234,88,12,.42),inset 0 2px 5px rgba(255,255,255,.48);z-index:2147483635;box-sizing:border-box;";

      const svg = mkSvg("svg");
      svg.setAttribute("viewBox", "0 0 32 32");
      svg.setAttribute("width", "30");
      svg.setAttribute("height", "30");
      svg.style.cssText = "width:30px;height:30px;display:block;pointer-events:none;filter:drop-shadow(0 2px 3px rgba(5,46,22,0.45));";

      const defs = mkSvg("defs");
      const grad = mkSvg("linearGradient");
      grad.setAttribute("id", "rh-bolt-grad");
      grad.setAttribute("x1", "0%");
      grad.setAttribute("y1", "0%");
      grad.setAttribute("x2", "100%");
      grad.setAttribute("y2", "100%");
      const stop1 = mkSvg("stop");
      stop1.setAttribute("offset", "0%");
      stop1.setAttribute("stop-color", "#A3E635");
      const stop2 = mkSvg("stop");
      stop2.setAttribute("offset", "48%");
      stop2.setAttribute("stop-color", "#22C55E");
      const stop3 = mkSvg("stop");
      stop3.setAttribute("offset", "100%");
      stop3.setAttribute("stop-color", "#15803D");
      grad.appendChild(stop1);
      grad.appendChild(stop2);
      grad.appendChild(stop3);
      defs.appendChild(grad);

      const boltPath = mkSvg("path");
      boltPath.setAttribute("d", "M18.2 3.2L7.4 17.4c-.5.65-.04 1.6.78 1.6h6.45l-1.95 9.35c-.18.88.9 1.44 1.54.8L25.1 14.8c.52-.65.06-1.6-.77-1.6h-6.4l1.82-9.2c.18-.88-.9-1.45-1.55-.8z");
      boltPath.setAttribute("fill", "url(#rh-bolt-grad)");
      boltPath.setAttribute("stroke", "#064E3B");
      boltPath.setAttribute("stroke-width", "1.65");
      boltPath.setAttribute("stroke-linejoin", "round");
      boltPath.setAttribute("stroke-linecap", "round");

      svg.appendChild(defs);
      svg.appendChild(boltPath);
      quickBtn.appendChild(svg);

      quickBtn.addEventListener("click", (e) => {
        e.stopPropagation?.();
        quickRunFromClipboard();
      });

      document.body.appendChild(quickBtn);
    }

    uiMounted = true;
    renderQueueTable();
    updatePanelToggleBadge();
    ensureSpaGuard();
  }

  function renderPageScanResults() {
    const box = document.getElementById("rh-scan-results");
    if (!box) return;
    const found = scanPageVideosForFallback();
    box.textContent = "";
    box.style.display = "block";
    const hdr = document.createElement("div");
    hdr.style.cssText = "font-weight:700;color:#5eead4;margin-bottom:6px;";
    hdr.textContent = found.length
      ? `🔍 扫描到页面中 ${found.length} 个已生成视频直链（可选择下方未下载任务直接按规范命名下载）：`
      : "🔍 暂未在当前页面检测到可下载的视频直链，请确认视频已生成完毕。";
    box.appendChild(hdr);
    if (!found.length) return;

    const undownloaded = [...state.tasks, ...state.history].filter((x) => x && x.download_status !== "downloaded");
    const defaultTask = undownloaded[0] || null;
    found.slice(0, 8).forEach((item, idx) => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-bottom:1px solid rgba(255,255,255,.08);";
      const lbl = document.createElement("div");
      lbl.style.cssText = "flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#cbd5e1;";
      lbl.textContent = `[${idx + 1}] ${item.url}`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = defaultTask
        ? `⬇️ 命名为「${getTaskDisplayFilename(defaultTask)}」下载`
        : "⬇️ 下载此视频";
      btn.style.cssText = "background:#0284c7;color:#fff;border:none;border-radius:5px;padding:3px 9px;font-size:11px;cursor:pointer;";
      btn.addEventListener("click", () => {
        const target = defaultTask || {
          task_id: `manual_scan_${Date.now()}_${idx}`,
          segment_name: `视频_${String(idx + 1).padStart(2, "0")}`,
          video_filename: `视频_${String(idx + 1).padStart(2, "0")}.mp4`,
          download_path: `FlowCue_Story/手动扫描/视频_${String(idx + 1).padStart(2, "0")}.mp4`,
          status: "success"
        };
        manualDownloadTask(target, item.url);
      });
      row.appendChild(lbl);
      row.appendChild(btn);
      box.appendChild(row);
    });
  }

  function _downloadBadgeText(t) {
    const ds = t?.download_status || "none";
    if (ds === "downloaded") {
      if (t.download_source === "desktop") return "✅ 已下载(桌面)";
      if (t.download_source === "browser_blob") return "✅ 已下载(页面兜底)";
      return "✅ 已下载(浏览器)";
    }
    if (ds === "downloading") return "⬇️ 下载中...";
    if (ds === "failed") return `❌ 下载失败${t.download_error ? ": " + t.download_error : ""}`;
    if (t?.status === "success") return "⏳ 未下载（可点右侧手动兜底）";
    return "⚪ 待生成";
  }

  function renderQueueTable() {
    updatePanelToggleBadge();
    const wrap = document.getElementById("rh-queue-list");
    if (!wrap) return;
    wrap.textContent = "";

    const activeIds = new Set(state.tasks.map((t) => t?.task_id || getTaskDownloadPath(t)));
    const extraHistory = (state.history || []).filter((h) => h && !activeIds.has(h.task_id || getTaskDownloadPath(h)));
    const combined = [
      ...state.tasks.map((t) => ({ item: t, isHistory: false })),
      ...extraHistory.slice(0, 30).map((h) => ({ item: h, isHistory: true }))
    ];

    if (!combined.length) {
      const empty = document.createElement("div");
      empty.style.cssText = "color:#9ca3af;padding:20px;text-align:center;";
      empty.textContent = "暂无任务。可点击「从剪贴板导入 JSON」，或在 FlowCue 桌面端开启识别直接托管推送。";
      wrap.appendChild(empty);
      return;
    }

    combined.forEach(({ item: t, isHistory }, idx) => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px;border-bottom:1px solid rgba(255,255,255,.08);";
      const left = document.createElement("div");
      left.style.cssText = "flex:1;min-width:0;";
      const fname = getTaskDisplayFilename(t);
      const projTag = t.project_name ? `[${t.project_name}] ` : "";
      const histTag = isHistory ? " [历史]" : "";
      left.textContent = `${idx + 1}. ${projTag}${fname} (${t.duration || 10}s / ${(t.images || []).length}图)${histTag}`;

      const mid = document.createElement("div");
      mid.style.cssText = "display:flex;flex-direction:column;align-items:flex-end;gap:2px;font-size:12px;";
      const genLbl = document.createElement("div");
      genLbl.textContent = `${t.status || "pending"}${t.message ? " - " + t.message : ""}`;
      genLbl.style.color = t.status === "success" ? "#34d399" : (t.status === "failed" ? "#f87171" : "#60a5fa");
      const dlLbl = document.createElement("div");
      dlLbl.textContent = _downloadBadgeText(t);
      dlLbl.style.color = t.download_status === "downloaded" ? "#34d399" : (t.download_status === "failed" ? "#f87171" : "#fbbf24");
      mid.appendChild(genLbl);
      mid.appendChild(dlLbl);

      const right = document.createElement("div");
      const canDownload = !!(t.video_url || t.status === "success" || scanPageVideosForFallback().length > 0);
      if (canDownload) {
        const dlBtn = document.createElement("button");
        dlBtn.type = "button";
        dlBtn.textContent = t.download_status === "downloaded" ? "🔄 重新下载" : "⬇️ 手动下载并命名";
        dlBtn.style.cssText = `background:${t.download_status === "downloaded" ? "#475569" : "#0284c7"};color:#fff;border:none;border-radius:6px;padding:5px 10px;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap;`;
        dlBtn.addEventListener("click", () => {
          manualDownloadTask(t);
        });
        right.appendChild(dlBtn);
      }

      row.appendChild(left);
      row.appendChild(mid);
      row.appendChild(right);
      wrap.appendChild(row);
    });
  }

  // ----------------------------------------------------
  // 5. WebSocket 桌面软件托管桥接（与 Flow 彻底按 platform="runninghub" 隔离）
  // ----------------------------------------------------
  function initRunningHubBridge() {
    if (window.__flowRhBridgeLoaded) return;
    window.__flowRhBridgeLoaded = true;

    const WS_ENDPOINTS = [
      "ws://127.0.0.1:18188",
      "ws://localhost:18188",
      "ws://[::1]:18188",
      "ws://127.0.0.1:8000",
      "ws://localhost:8000",
      "ws://[::1]:8000",
      "ws://127.0.0.1:8765",
      "ws://localhost:8765",
      "ws://[::1]:8765"
    ];
    const clientId = "rh_ext_" + Math.random().toString(36).slice(2, 9);
    const pendingReads = new Map();
    const pendingManualDlAcks = new Map();
    const TITLE_BADGE_RE = /^\[FC-[0-9A-Z]{4,8}[^\]]*\]\s*/;
    const CLOSE_MARK_RE = /^\[FLOWCLOSE-[^\]]*\]\s*/;

    let endpointIdx = 0;
    let socket = null;
    let reconnectTimer = null;
    let handshakeVerified = false;
    let bridgeActive = false;
    let fastReconnectRequested = false;
    let useNativeFallback = false;
    let connectedLogged = false;
    let currentWsUrl = WS_ENDPOINTS[0];
    let identity = { instance_id: "", instance_name: "", browser_session: "" };
    const FC_PID_STORAGE_KEY = "__flowcue_launch_pid";
    function captureLaunchProfileId() {
      let pid = "";
      try {
        if (typeof location !== "undefined") {
          const rawHash = String(location.hash || "");
          if (rawHash.includes("fc_pid=")) {
            const inner = rawHash.startsWith("#") ? rawHash.slice(1) : rawHash;
            const kept = [];
            for (const part of inner.split("&")) {
              if (!part) continue;
              const m = /^fc_pid=([A-Za-z0-9_-]{1,64})$/.exec(part);
              if (m) {
                if (!pid) pid = m[1];
                continue;
              }
              kept.push(part);
            }
            if (pid) {
              try { if (typeof sessionStorage !== "undefined") sessionStorage.setItem(FC_PID_STORAGE_KEY, pid); } catch (_) {}
              try {
                if (typeof history !== "undefined" && typeof history.replaceState === "function") {
                  const newHash = kept.length ? ("#" + kept.join("&")) : "";
                  history.replaceState(history.state, "", location.pathname + location.search + newHash);
                }
              } catch (_) {}
            }
          }
        }
      } catch (_) {}
      if (!pid) {
        try { if (typeof sessionStorage !== "undefined") pid = String(sessionStorage.getItem(FC_PID_STORAGE_KEY) || "").trim(); } catch (_) {}
      }
      return pid;
    }
    const launchProfileId = captureLaunchProfileId();
    function cleanCurrentUrl() {
      if (typeof location === "undefined") return "";
      const raw = String(location.href || "");
      if (!raw.includes("fc_pid=")) return raw;
      try {
        const u = new URL(raw);
        if (u.hash && u.hash.includes("fc_pid=")) {
          const kept = u.hash.slice(1).split("&").filter((p) => p && !/^fc_pid=/.test(p));
          u.hash = kept.length ? ("#" + kept.join("&")) : "";
        }
        return u.toString();
      } catch (_) {
        return raw.replace(/([#&])fc_pid=[^&]*&?/g, "$1").replace(/[&#]+$/, "");
      }
    }

    function _unref(t) {
      if (t && typeof t.unref === "function") t.unref();
      return t;
    }

    let locateBannerTimer = null;
    function showRhLocateBanner(secs) {
      if (typeof document === "undefined" || !document.body) return;
      try {
        let el = document.getElementById("flowcue-rh-locate-banner");
        if (el) el.remove();
        el = document.createElement("div");
        el.id = "flowcue-rh-locate-banner";
        el.style.cssText =
          "position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:2147483647;" +
          "background:#DC2626;color:#FFFFFF;font-weight:bold;font-size:14px;padding:8px 18px;" +
          "border-radius:8px;box-shadow:0 6px 20px rgba(0,0,0,0.35);pointer-events:none;" +
          "font-family:system-ui,-apple-system,sans-serif;";
        const label = identity.instance_id
          ? `[${identity.instance_id}${identity.instance_name ? " " + identity.instance_name : ""}]`
          : clientId;
        el.textContent = `📍 当前定位 RunningHub 浏览器 ${label}`;
        document.body.appendChild(el);
        if (locateBannerTimer) clearTimeout(locateBannerTimer);
        locateBannerTimer = _unref(setTimeout(() => {
          try { el.remove(); } catch (_) {}
        }, Math.max(1000, secs * 1000)));
      } catch (_) {}
    }

    function applyTitleBadge(locatePrefix = false) {
      if (!bridgeActive || !identity.instance_id || typeof document === "undefined") return;
      try {
        const cur = String(document.title || "");
        if (CLOSE_MARK_RE.test(cur)) return;
        const rest = cur.replace(/^📍+\s*/, "").replace(TITLE_BADGE_RE, "");
        const badge = `[${identity.instance_id}${identity.instance_name ? " " + identity.instance_name : ""}] `;
        const want = (locatePrefix ? "📍 " : "") + badge + rest;
        if (cur !== want) document.title = want;
      } catch (_) {}
    }

    function clearTitleBadge() {
      if (typeof document === "undefined") return;
      try {
        const cur = String(document.title || "");
        const cleaned = cur.replace(/^📍+\s*/, "").replace(TITLE_BADGE_RE, "");
        if (cleaned !== cur) document.title = cleaned;
      } catch (_) {}
    }

    class RelayWebSocket {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this._id = "rhws_" + Math.random().toString(36).slice(2, 9);
        this._closed = false;
        this._acked = false;
        this._closeFallbackTimer = null;
        this._ackTimer = null;
        this._openTimer = null;

        this._fireClose = (code, reason) => {
          if (this._closed) return;
          this._closed = true;
          this.readyState = 3;
          if (this._ackTimer) { clearTimeout(this._ackTimer); this._ackTimer = null; }
          if (this._openTimer) { clearTimeout(this._openTimer); this._openTimer = null; }
          if (this._closeFallbackTimer) { clearTimeout(this._closeFallbackTimer); this._closeFallbackTimer = null; }
          window.removeEventListener("message", this._onMsg);
          try {
            this.onclose?.({ code: code || 1006, reason: reason || "" });
          } catch (_) {}
        };

        this._onMsg = (event) => {
          if (event.source !== window || !event.data || event.data.sender !== "flow-isolated-ws" || event.data.id !== this._id) return;
          const d = event.data;
          if (d.event === "ack") {
            this._acked = true;
            if (this._ackTimer) { clearTimeout(this._ackTimer); this._ackTimer = null; }
            return;
          }
          this._acked = true;
          if (this._ackTimer) { clearTimeout(this._ackTimer); this._ackTimer = null; }
          if (d.event === "open") {
            if (this._openTimer) { clearTimeout(this._openTimer); this._openTimer = null; }
            if (this.readyState === 0) {
              this.readyState = 1;
              this.onopen?.();
            }
          } else if (d.event === "message") {
            if (this.readyState === 1) {
              this.onmessage?.({ data: d.data });
            }
          } else if (d.event === "error") {
            this.onerror?.({ type: "error" });
          } else if (d.event === "close") {
            this._fireClose(d.code || 1006, d.reason || "");
          }
        };

        window.addEventListener("message", this._onMsg);
        this._postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        window.postMessage({ sender: "flow-main-ws", id: this._id, op: "open", url }, this._postOrigin);
        this._ackTimer = _unref(setTimeout(() => {
          if (!this._acked) this._fireClose(1006, "relay-no-ack");
        }, 1500));
        this._openTimer = _unref(setTimeout(() => {
          if (this.readyState === 0) {
            try { window.postMessage({ sender: "flow-main-ws", id: this._id, op: "close" }, this._postOrigin); } catch (_) {}
            this._fireClose(1006, "relay-timeout");
          }
        }, 5000));
      }
      send(data) {
        if (this.readyState === 1) {
          window.postMessage({ sender: "flow-main-ws", id: this._id, op: "send", data: String(data) }, this._postOrigin);
        }
      }
      close() {
        if (this._closed || this.readyState >= 2) return;
        this.readyState = 2;
        try { window.postMessage({ sender: "flow-main-ws", id: this._id, op: "close" }, this._postOrigin); } catch (_) {}
        this._closeFallbackTimer = _unref(setTimeout(() => this._fireClose(1000, "client-close"), 250));
      }
    }

    async function loadIdentity(forceRefresh = false) {
      if (!forceRefresh && identity.instance_id) return identity;
      try {
        const r = await Promise.race([
          sendToExtension("getInstanceInfo", {}),
          delay(2500).then(() => null)
        ]);
        if (r && r.instance_id) {
          identity = {
            instance_id: r.instance_id,
            instance_name: r.instance_name || "",
            browser_session: r.browser_session || ""
          };
          if (bridgeActive) applyTitleBadge();
        }
      } catch (_) {}
      return identity;
    }

    function send(obj) {
      try {
        if (socket && socket.readyState === 1) {
          socket.send(JSON.stringify({
            platform: "runninghub",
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
      const acct = readRunningHubAccountInfo();
      send({
        type: "online",
        platform: "runninghub",
        mode: "runninghub",
        client_id: clientId,
        email: acct.email,
        url: cleanCurrentUrl(),
        credits: acct.logged_in === false ? 0 : (acct.credits != null ? acct.credits : 999),
        logged_in: acct.logged_in,
        login_reason: acct.login_reason || "",
        balance_text: acct.balanceText,
        free_quota_available: acct.free_quota_available,
        quota_verified: acct.quota_verified,
        active_mode: acct.active_mode || "",
        active_model: acct.active_model || "",
        quota_text: acct.quota_text
      });
    }

    function markHandshakeVerified(wsUrl) {
      handshakeVerified = true;
      bridgeActive = true;
      desktopConnected = true;
      desktopSendFn = send;
      applyTitleBadge();
      if (!connectedLogged) {
        connectedLogged = true;
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] ✅ 已连接 FlowCue 桌面端 (${wsUrl || currentWsUrl}, ID=${identity.instance_id || clientId})`);
      }
    }

    desktopLocalImageReader = (filePath) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) { resolve(null); return; }
      const reqId = "rh_img_" + Math.random().toString(36).slice(2, 9);
      const timer = _unref(setTimeout(() => { pendingReads.delete(reqId); resolve(null); }, 15000));
      pendingReads.set(reqId, (msg) => { clearTimeout(timer); pendingReads.delete(reqId); resolve(msg); });
      send({ action: "read_local_image", request_id: reqId, path: String(filePath || "") });
    });

    desktopManualDownloadFn = (taskObj, targetUrl, timeoutMs = 4000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1 || !desktopConnected) {
        resolve({ accepted: false });
        return;
      }
      const reqId = "rh_dl_" + Math.random().toString(36).slice(2, 9);
      const timer = _unref(setTimeout(() => {
        pendingManualDlAcks.delete(reqId);
        resolve({ accepted: false });
      }, Math.max(500, Number(timeoutMs) || 4000)));
      pendingManualDlAcks.set(reqId, (ack) => {
        clearTimeout(timer);
        pendingManualDlAcks.delete(reqId);
        resolve(ack || { accepted: false });
      });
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
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      reconnectTimer = _unref(setTimeout(() => {
        reconnectTimer = null;
        connect();
      }, delayMs));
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
        const ackObj = {
          accepted: !!(p.accepted !== undefined ? p.accepted : msg.accepted),
          target_path: String(p.target_path || msg.target_path || "")
        };
        if (ackReqId && pendingManualDlAcks.has(ackReqId)) {
          pendingManualDlAcks.get(ackReqId)?.(ackObj);
        }
        return;
      }
      if (action === "server_hello" || action === "pong" || msg.server === "FlowCue") {
        markHandshakeVerified(wsUrl);
        if (action === "server_hello" || action === "pong") return;
      }
      if (["ping", "get_points", "get_current_url", "locate_browser", "set_instance_name", "reset_instance_id",
           "close_browser", "clear_tasks", "stop_tasks", "run_tasks",
           "mark_task_downloaded", "fallback_browser_download", "manual_download_ack"].includes(action)) {
        markHandshakeVerified(wsUrl);
      }
      if (action === "ping") { send({ type: "pong" }); return; }

      if (action === "get_current_url") {
        const acct = readRunningHubAccountInfo();
        const curUrl = cleanCurrentUrl();
        send({
          action: "get_current_url_response",
          request_id: msg.request_id,
          success: true,
          client_id: clientId,
          email: acct.email,
          url: curUrl,
          platform: "runninghub",
          data: {
            url: curUrl,
            email: acct.email,
            platform: "runninghub",
            client_id: clientId
          }
        });
        return;
      }

      if (action === "get_points") {
        const params = msg.params || {};
        const targetModel = String(params.model || "Minimax H3-RH Enhanced").trim();
        const preLogin = detectRunningHubLoginState();
        if (preLogin.loggedIn !== false && !runningPromise && params.auto_prepare !== false) {
          const preMode = getActiveCreationModeTab();
          const preModel = readCurrentModelChipName();
          const needSwitch = !(preMode.isVideoActive && isModelNameMatchingTarget(preModel, targetModel));
          if (needSwitch) {
            const feeBefore = (document.querySelector(".qcv2-hero-fee-value, .qcv2-hero-fee-pill")?.textContent || "")
              .replace(/\s+/g, " ")
              .trim();
            try {
              const prep = await ensureVideoAndDefaultModel(targetModel);
              if (prep?.ok) {
                const waitStart = Date.now();
                // 切到视频页 + MiniMax H3 后等待 React 刷新费用标签，避免误读切模型前 Seedance 的旧价格（如 988.72积分）
                await waitUntil(() => {
                  const nowFee = (document.querySelector(".qcv2-hero-fee-value, .qcv2-hero-fee-pill")?.textContent || "")
                    .replace(/\s+/g, " ")
                    .trim();
                  if (!nowFee) return false;
                  if (feeBefore && nowFee === feeBefore) {
                    return Date.now() - waitStart >= 1500;
                  }
                  return true;
                }, 3200, 100);
                await delay(150);
              }
            } catch (_) {}
          }
        }
        const acct = readRunningHubAccountInfo(targetModel);
        const curUrl = cleanCurrentUrl();
        const remPts = acct.logged_in === false ? 0 : (acct.credits != null ? acct.credits : 999);
        send({
          action: "get_points_response",
          request_id: msg.request_id,
          success: true,
          client_id: clientId,
          email: acct.email,
          url: curUrl,
          platform: "runninghub",
          logged_in: acct.logged_in,
          login_reason: acct.login_reason || "",
          balance_text: acct.balanceText,
          free_quota_available: acct.free_quota_available,
          quota_verified: acct.quota_verified,
          active_mode: acct.active_mode || "",
          active_model: acct.active_model || "",
          quota_text: acct.quota_text,
          data: {
            remaining_points: remPts,
            email: acct.email,
            url: curUrl,
            client_id: clientId,
            instance_id: identity.instance_id || "",
            instance_name: identity.instance_name || "",
            platform: "runninghub",
            mode: "runninghub",
            logged_in: acct.logged_in,
            login_reason: acct.login_reason || "",
            balance_text: acct.balanceText,
            free_quota_available: acct.free_quota_available,
            quota_verified: acct.quota_verified,
            active_mode: acct.active_mode || "",
            active_model: acct.active_model || "",
            quota_text: acct.quota_text
          }
        });
        return;
      }

      if (action === "locate_browser") {
        const params = msg.params || {};
        const isSilent = !!params.silent;
        const secs = Math.max(1, Math.min(30, Number(params.seconds) || (isSilent ? 2 : 10)));
        if (!isSilent) {
          applyTitleBadge(true);
          showRhLocateBanner(secs);
          _unref(setTimeout(() => applyTitleBadge(false), secs * 1000 + 100));
        } else {
          applyTitleBadge(false);
        }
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
        const oldId = identity.instance_id || "";
        handshakeVerified = true;
        fastReconnectRequested = true;
        const r = await sendToExtension("resetInstanceId", {});
        if (r && r.instance_id) {
          identity = {
            instance_id: r.instance_id,
            instance_name: r.instance_name || "",
            browser_session: r.browser_session || ""
          };
        }
        rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔄 收到桌面端 ID 去重指令：${oldId || "(空)"} → ${identity.instance_id || "(未知)"}，正在快速重连...`);
        applyTitleBadge();
        if (socket) {
          try { socket.close(); } catch (_) {}
        } else {
          scheduleReconnect(250);
        }
        return;
      }

      if (action === "close_browser") {
        const token = String((msg.params || {}).token || "");
        if (token) {
          const cleanTitle = (document.title || "RunningHub").replace(CLOSE_MARK_RE, "");
          document.title = `[${token}] ${cleanTitle}`;
        }
        sendToExtension("closeBrowser", {}).catch(() => {});
        send({ action: "close_browser_response", request_id: msg.request_id, success: true, client_id: clientId });
        return;
      }

      if (action === "clear_tasks") {
        if (!runningPromise) {
          state.tasks = [];
          saveLocalState();
          renderQueueTable();
        }
        send({ action: "clear_tasks_response", request_id: msg.request_id, success: !runningPromise, client_id: clientId, data: { cleared: state.tasks.length } });
        return;
      }

      if (action === "mark_task_downloaded") {
        const p = msg.params || {};
        const matched = markTaskDownloaded(
          { task_id: p.task_id, video_filename: p.video_filename, download_path: p.download_path },
          "desktop",
          "桌面端已下载保存"
        );
        send({ action: "mark_task_downloaded_response", request_id: msg.request_id, success: matched, client_id: clientId });
        return;
      }

      if (action === "fallback_browser_download") {
        const p = msg.params || {};
        let targetTask = [...state.tasks, ...state.history].find((it) => _matchTaskRecord(it, p));
        if (!targetTask) {
          targetTask = {
            task_id: p.task_id || p.download_path || `rh_fb_${Date.now()}`,
            download_path: p.download_path || "",
            video_filename: p.video_filename || "",
            video_url: p.url || p.video_url || "",
            status: "success"
          };
          upsertHistoryTask(targetTask);
        }
        const dlRes = await triggerBrowserTaskDownload(targetTask, {
          manual: false,
          overrideUrl: p.url || p.video_url || targetTask.video_url || "",
          skipDesktop: true
        });
        send({
          action: "fallback_browser_download_response",
          request_id: msg.request_id,
          success: !!dlRes.ok,
          client_id: clientId,
          data: dlRes
        });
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
        const loginCheck = detectRunningHubLoginState();
        if (loginCheck.loggedIn === false) {
          rhWarn(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔒 收到托管任务，但检测到 RunningHub 页面未登录（${loginCheck.reason}），直接跳过生成！`);
          sendOnline();
          showRhToast(`🔒 RunningHub 页面未登录（${loginCheck.reason || "请先登录"}），已跳过当前浏览器`, true, 7000);
          const errMsg = `RunningHub 页面未登录账号${loginCheck.reason ? `（${loginCheck.reason}）` : ""}，已跳过生成`;
          send({
            action: "run_tasks_response",
            request_id: msg.request_id,
            success: false,
            error: errMsg,
            error_code: "NOT_LOGGED_IN",
            logged_in: false,
            login_reason: loginCheck.reason || "RunningHub 页面未登录",
            client_id: clientId,
            data: {
              batch_id: batchId,
              error_code: "NOT_LOGGED_IN",
              logged_in: false,
              login_reason: loginCheck.reason || "RunningHub 页面未登录"
            }
          });
          return;
        }
        sendToExtension("keepTabAwake", {}).catch(() => {});
        if (runningPromise) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "插件正在执行其他任务", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        const incoming = Array.isArray(p.tasks) ? p.tasks : [];
        if (!incoming.length) {
          send({ action: "run_tasks_response", request_id: msg.request_id, success: false, error: "任务列表为空", client_id: clientId, data: { batch_id: batchId } });
          return;
        }
        state.tasks = incoming.map((t) => ({ ...t, status: "pending", download_status: "none", download_source: "", message: "" }));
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
              send({
                type: "hosted_task_status",
                platform: "runninghub",
                batch_id: batchId,
                client_id: clientId,
                ...st
              });
            }
          }
        });
        const notLoggedItem = (outcome?.results || []).find((r) => r && (r.error_code === "NOT_LOGGED_IN" || r.logged_in === false));
        if (notLoggedItem) {
          sendOnline();
        }
        send({
          type: "hosted_batch_finished",
          platform: "runninghub",
          batch_id: batchId,
          client_id: clientId,
          ...(notLoggedItem ? { error_code: "NOT_LOGGED_IN", logged_in: false, login_reason: notLoggedItem.login_reason || notLoggedItem.message || "" } : {}),
          ...outcome
        });
      }
    }

    function connect() {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (socket && (socket.readyState === 0 || socket.readyState === 1)) return;
      const wsUrl = WS_ENDPOINTS[endpointIdx % WS_ENDPOINTS.length];
      currentWsUrl = wsUrl;
      handshakeVerified = false;
      bridgeActive = false;
      connectedLogged = false;

      const canNative = typeof WebSocket === "function";
      const useNative = useNativeFallback && canNative;
      let ws;
      try {
        ws = useNative ? new WebSocket(wsUrl) : new RelayWebSocket(wsUrl);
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
        if (detectRunningHubLoginState().loggedIn === null) {
          _unref(setTimeout(() => {
            if (socket !== ws || ws.readyState !== 1) return;
            if (detectRunningHubLoginState().loggedIn !== null) {
              sendOnline();
            }
          }, 3500));
        }

        Promise.race([sendToExtension("getBgVersion", {}), delay(2000).then(() => null)])
          .then((r) => {
            if (socket !== ws || ws.readyState !== 1) return;
            const ok = !!(r && r.version);
            send({
              type: "bg_status",
              client_id: clientId,
              ok,
              version: (r && r.version) || "",
              ext_version: (r && r.ext_version) || "",
              native_drag: !!(r && r.nativeDrag),
              error: ok ? "" : String((r && r.error) || "插件后台无响应")
            });
          })
          .catch(() => {});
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
        for (const resolver of pendingManualDlAcks.values()) {
          try { resolver({ accepted: false }); } catch (_) {}
        }
        pendingManualDlAcks.clear();
        clearTitleBadge();
        if (wasBridgeActive && !fastReconnectRequested) {
          rhLog(`[FlowCue-RH v${RH_SCRIPT_VERSION}] 🔌 与 FlowCue 桌面端断开 (${wsUrl})，准备重连...`);
          // 若有已生成成功但尚未完成桌面端下载的任务，断连时立即触发浏览器兜底下载并按规范命名
          const orphanTasks = [...state.tasks, ...state.history].filter(
            (t) => t && t.status === "success" && t.video_url && t.download_status === "none" && t._awaitingDesktopDl && !t._autoFallbackTriggered
          );
          if (orphanTasks.length) {
            for (const ot of orphanTasks) {
              ot._autoFallbackTriggered = true;
              ot._awaitingDesktopDl = false;
              triggerBrowserTaskDownload(ot, { manual: false }).catch(() => {});
            }
            showRhToast(`⚠️ 与 FlowCue 断开连接，已为 ${orphanTasks.length} 个未下载视频启动浏览器兜底下载并命名`, false, 7000);
          }
          updatePanelToggleBadge();
        }
        if (fastReconnectRequested) {
          fastReconnectRequested = false;
          useNativeFallback = false;
          scheduleReconnect(250);
          return;
        }
        const reason = String((ev && ev.reason) || "");
        const relayErr = /^(relay-no-ack|relay-disconnected|extension-context-invalidated)/i.test(reason);
        if (!handshakeVerified) {
          if (!useNative && relayErr && canNative) {
            useNativeFallback = true;
            scheduleReconnect(80);
            return;
          }
          useNativeFallback = false;
          endpointIdx++;
          scheduleReconnect(5000);
          return;
        }
        useNativeFallback = false;
        scheduleReconnect(2500);
      };
    }

    const wakeOnVisible = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      if (!socket && !bridgeActive) scheduleReconnect(250);
    };
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", wakeOnVisible);
    }
    if (typeof window.addEventListener === "function") {
      window.addEventListener("focus", wakeOnVisible);
    }

    _unref(setTimeout(connect, 1500));
  }

  // Expose pure DOM helpers for automated unit verification
  window.__rhAutomation = {
    version: RH_SCRIPT_VERSION,
    DEFAULT_VIDEO_WAIT_MS,
    ensureVideoTab,
    ensureVideoAndDefaultModel,
    getActiveCreationModeTab,
    readCurrentModelChipName,
    selectModel,
    selectMode,
    setDurationSlider,
    selectParams,
    findHeroComposerRoot,
    readRefCounterCount,
    getRefPreviewItems,
    getRefCount,
    clearReferences,
    uploadReferenceImagesInOrder,
    buildMentionFragment,
    fillMentionPrompt,
    collectRefBlobUrls,
    collectDomVideoUrls,
    detectRunningHubLoginState,
    readRunningHubAccountInfo,
    parseTasksJson,
    quickRunFromClipboard,
    mountUi,
    waitForSendButtonReady,
    waitForGeneratedVideoUrl,
    detectComposerUploadError,
    getExecutionFailedCardsInfo,
    hasActiveGeneratingCard,
    executeSingleRunningHubTask,
    runQueue,
    isDesktopConnected,
    getTaskDisplayFilename,
    getTaskDownloadPath,
    triggerBrowserTaskDownload,
    manualDownloadTask,
    scanPageVideosForFallback,
    markTaskDownloaded,
    updatePanelToggleBadge,
    getState: () => state
  };

  loadLocalState();
  if (typeof document !== "undefined") {
    const boot = () => {
      mountUi();
      initRunningHubBridge();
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
