// background.js - 后台 Service Worker，负责处理下载任务、路径重定向与配置持久化
const BG_SCRIPT_VERSION = "2.1.72";
let activeWsRelayCount = 0;
let activeKeepAwakeCount = 0;
const dockedTabIds = new Set();
// tabId -> { zoom, rectDip, windowId, slotIndex, docked, retryTimers: [], updatedTimer: null, lastZoomFixAt: 0 }
const dockedTabTargets = new Map();

const DOCK_RETRY_DELAYS_MS = [450, 1400, 3000, 5500];

function clearTabRetryTimers(tabId) {
  const entry = dockedTabTargets.get(tabId);
  if (!entry) return;
  if (Array.isArray(entry.retryTimers)) {
    for (const tid of entry.retryTimers) {
      try { clearTimeout(tid); } catch (_) {}
    }
    entry.retryTimers = [];
  }
  if (entry.updatedTimer) {
    try { clearTimeout(entry.updatedTimer); } catch (_) {}
    entry.updatedTimer = null;
  }
}

function isValidRectDip(rectDip) {
  if (!rectDip || typeof rectDip !== "object") return false;
  const left = Number(rectDip.left);
  const top = Number(rectDip.top);
  const width = Number(rectDip.width);
  const height = Number(rectDip.height);
  return (
    Number.isFinite(left) &&
    Number.isFinite(top) &&
    Number.isFinite(width) &&
    Number.isFinite(height) &&
    width >= 120 &&
    height >= 120
  );
}

function normalizeRectDip(rectDip) {
  if (!isValidRectDip(rectDip)) return null;
  return {
    left: Math.round(Number(rectDip.left)),
    top: Math.round(Number(rectDip.top)),
    width: Math.max(120, Math.round(Number(rectDip.width))),
    height: Math.max(120, Math.round(Number(rectDip.height))),
  };
}

function isTaskGenerationPageUrl(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    if (u.protocol !== "https:" && u.protocol !== "http:") return false;
    const h = u.hostname.toLowerCase();
    const p = (u.pathname || "").toLowerCase();
    if (h === "docs.google.com") {
      return p.startsWith("/videos");
    }
    return (
      h === "flow.google.com" || h.endsWith(".flow.google.com") ||
      h === "labs.google" || h.endsWith(".labs.google") ||
      h === "runninghub.ai" || h.endsWith(".runninghub.ai") ||
      h === "chatgpt.com" || h.endsWith(".chatgpt.com") ||
      h === "gemini.google.com" || h.endsWith(".gemini.google.com") ||
      h === "colab.research.google.com" || h.endsWith(".colab.research.google.com") ||
      h === "pixverse.ai" || h.endsWith(".pixverse.ai") ||
      h === "dola.com" || h.endsWith(".dola.com") ||
      h === "muse.ai" || h.endsWith(".muse.ai")
    );
  } catch (_) {
    return false;
  }
}

function isAllowedNavigateUrl(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    if (u.protocol !== "https:") return false;
    const h = u.hostname.toLowerCase();
    return (
      h === "flow.google.com" || h.endsWith(".flow.google.com") ||
      h === "labs.google" || h.endsWith(".labs.google") ||
      h === "docs.google.com" ||
      h === "runninghub.ai" || h.endsWith(".runninghub.ai") ||
      h === "chatgpt.com" || h.endsWith(".chatgpt.com") ||
      h === "gemini.google.com" || h.endsWith(".gemini.google.com") ||
      h === "colab.research.google.com" || h.endsWith(".colab.research.google.com") ||
      h === "pixverse.ai" || h.endsWith(".pixverse.ai") ||
      h === "dola.com" || h.endsWith(".dola.com") ||
      h === "muse.ai" || h.endsWith(".muse.ai")
    );
  } catch (_) {
    return false;
  }
}

async function applyWindowBounds(windowId, rectDip) {
  const rect = normalizeRectDip(rectDip);
  if (windowId == null || !rect || typeof chrome.windows?.update !== "function") {
    return { ok: true, skipped: true, windowId: windowId ?? null, bounds: null };
  }
  try {
    let win = null;
    if (typeof chrome.windows?.get === "function") {
      try { win = await chrome.windows.get(windowId); } catch (_) { win = null; }
    }
    if (win && win.state && win.state !== "normal") {
      await chrome.windows.update(windowId, { state: "normal" });
      await new Promise((r) => setTimeout(r, 60));
    }
    await chrome.windows.update(windowId, {
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height,
      focused: false,
    });
    let after = null;
    if (typeof chrome.windows?.get === "function") {
      try { after = await chrome.windows.get(windowId); } catch (_) { after = null; }
    }
    if (!after) {
      return { ok: true, windowId, bounds: rect };
    }
    const widthOk =
      Math.abs(Number(after.width) - rect.width) <= 40 ||
      (rect.width < 560 && Number(after.width) >= rect.width - 20 && Number(after.width) <= 600);
    const heightOk =
      Math.abs(Number(after.height) - rect.height) <= 40 ||
      (rect.height < 360 && Number(after.height) >= rect.height - 20 && Number(after.height) <= 420);
    const boundsOk = (
      Math.abs(Number(after.left) - rect.left) <= 28 &&
      Math.abs(Number(after.top) - rect.top) <= 28 &&
      widthOk &&
      heightOk
    );
    return {
      ok: boundsOk,
      windowId,
      bounds: {
        left: Number(after.left),
        top: Number(after.top),
        width: Number(after.width),
        height: Number(after.height),
      },
    };
  } catch (e) {
    return { ok: false, error: String(e?.message || e), windowId, bounds: null };
  }
}

async function applyPerTabZoom(tabId, zoomFactor = 0.5, { docked = null } = {}) {
  if (tabId == null) return { ok: false, error: "缺少 tabId", actualZoom: null };
  const rawZ = Number(zoomFactor);
  const clamped = Number.isFinite(rawZ) ? Math.max(0.25, Math.min(2.0, Math.round(rawZ * 100) / 100)) : 0.5;
  if (typeof docked === "boolean") {
    if (docked) dockedTabIds.add(tabId);
    else {
      dockedTabIds.delete(tabId);
      clearTabRetryTimers(tabId);
      dockedTabTargets.delete(tabId);
    }
  }
  try {
    if (typeof chrome.tabs?.setZoomSettings === "function") {
      await chrome.tabs.setZoomSettings(tabId, { mode: "automatic", scope: "per-tab" });
    }
    if (typeof chrome.tabs?.setZoom === "function") {
      await chrome.tabs.setZoom(tabId, clamped);
    }
    let actualZoom = clamped;
    if (typeof chrome.tabs?.getZoom === "function") {
      try {
        const got = await chrome.tabs.getZoom(tabId);
        if (Number.isFinite(Number(got))) actualZoom = Math.round(Number(got) * 100) / 100;
      } catch (_) {}
    }
    const zoomOk = Math.abs(actualZoom - clamped) <= 0.025;
    return { ok: zoomOk, zoom: clamped, actualZoom, tabId };
  } catch (e) {
    return { ok: false, error: String(e?.message || e), zoom: clamped, actualZoom: null, tabId };
  }
}

async function enforceDockLayout(
  tabId,
  windowId,
  {
    zoom = 0.5,
    rectDip = null,
    docked = true,
    slotIndex = null,
    scheduleRetries = true,
    notifyFn = null,
  } = {}
) {
  if (tabId == null) {
    return { ok: false, zoom_ok: false, bounds_ok: false, error: "缺少 tabId", tabId: null, window_id: windowId ?? null };
  }
  const rawZ = Number(zoom);
  const targetZoom = Number.isFinite(rawZ) ? Math.max(0.25, Math.min(2.0, Math.round(rawZ * 100) / 100)) : 0.5;
  const normRect = normalizeRectDip(rectDip);

  if (docked === false) {
    dockedTabIds.delete(tabId);
    clearTabRetryTimers(tabId);
    dockedTabTargets.delete(tabId);
    const zRes = await applyPerTabZoom(tabId, targetZoom, { docked: false });
    return {
      ok: !!zRes.ok,
      zoom_ok: !!zRes.ok,
      bounds_ok: true,
      zoom: targetZoom,
      actual_zoom: zRes.actualZoom,
      bounds: null,
      window_id: windowId ?? null,
      slot_index: slotIndex,
      error: zRes.error || "",
    };
  }

  let effWinId = windowId;
  let tabInfo = null;
  if (typeof chrome.tabs?.get === "function") {
    try {
      tabInfo = await chrome.tabs.get(tabId);
      if (effWinId == null) effWinId = tabInfo?.windowId ?? null;
    } catch (_) {
      tabInfo = null;
    }
  }
  // 严格保护办公浏览器：若该标签页已跳离生成任务页（如切到表格/文档/其他网站），立即解除工位锁定且绝不挪窗/缩放！
  if (tabInfo && tabInfo.url && !isTaskGenerationPageUrl(tabInfo.url)) {
    dockedTabIds.delete(tabId);
    clearTabRetryTimers(tabId);
    dockedTabTargets.delete(tabId);
    return {
      ok: false,
      zoom_ok: false,
      bounds_ok: false,
      error: "当前标签页不在生成任务页面，已跳过工位调整",
      tabId,
      window_id: effWinId,
      slot_index: slotIndex,
    };
  }

  dockedTabIds.add(tabId);
  clearTabRetryTimers(tabId);
  const prev = dockedTabTargets.get(tabId);
  const targetEntry = {
    zoom: targetZoom,
    rectDip: normRect || (prev ? prev.rectDip : null),
    windowId: effWinId,
    slotIndex: slotIndex != null ? slotIndex : (prev ? prev.slotIndex : null),
    docked: true,
    retryTimers: [],
    updatedTimer: null,
    lastZoomFixAt: Date.now(),
    notifyFn: typeof notifyFn === "function" ? notifyFn : (prev ? prev.notifyFn : null),
  };
  dockedTabTargets.set(tabId, targetEntry);

  const runOnce = async () => {
    const cur = dockedTabTargets.get(tabId);
    if (!cur || !cur.docked) return null;
    let liveTab = tabInfo;
    if (typeof chrome.tabs?.get === "function") {
      try {
        liveTab = await chrome.tabs.get(tabId);
      } catch (_) {
        liveTab = null;
      }
    }
    if (liveTab && liveTab.url && !isTaskGenerationPageUrl(liveTab.url)) {
      dockedTabIds.delete(tabId);
      clearTabRetryTimers(tabId);
      dockedTabTargets.delete(tabId);
      return {
        ok: false,
        zoom_ok: false,
        bounds_ok: false,
        error: "标签页已离开生成任务页面，已自动解除工位锁定",
        tabId,
        window_id: cur.windowId ?? null,
        slot_index: cur.slotIndex,
      };
    }
    cur.lastZoomFixAt = Date.now();
    // 仅在目标生成页处于当前窗口激活态（tab.active !== false）时才允许调整 OS 窗口位置与大小，
    // 防止用户切到同窗口其他标签页看表格/文档时被后台任务页强制调小窗口！
    const allowResizeWindow = !(liveTab && liveTab.active === false);
    const bRes = (cur.rectDip && allowResizeWindow)
      ? await applyWindowBounds(cur.windowId, cur.rectDip)
      : { ok: true, skipped: true, windowId: cur.windowId, bounds: null };
    const zRes = await applyPerTabZoom(tabId, cur.zoom, { docked: true });
    const boundsOk = !!bRes.ok;
    const zoomOk = !!zRes.ok;
    return {
      ok: boundsOk && zoomOk,
      zoom_ok: zoomOk,
      bounds_ok: boundsOk,
      zoom: cur.zoom,
      actual_zoom: zRes.actualZoom,
      bounds: bRes.bounds || null,
      window_id: cur.windowId ?? null,
      slot_index: cur.slotIndex,
      error: [bRes.error, zRes.error].filter(Boolean).join("; "),
    };
  };

  const firstRes = await runOnce();
  if (scheduleRetries && firstRes && !firstRes.ok) {
    const cur = dockedTabTargets.get(tabId);
    if (cur && cur.docked) {
      DOCK_RETRY_DELAYS_MS.forEach((delayMs) => {
        const timerId = setTimeout(async () => {
          const latest = dockedTabTargets.get(tabId);
          if (!latest || !latest.docked) return;
          const retryRes = await runOnce();
          if (retryRes && typeof latest.notifyFn === "function") {
            try { latest.notifyFn(retryRes); } catch (_) {}
          }
          if (retryRes && retryRes.ok) {
            clearTabRetryTimers(tabId);
          }
        }, delayMs);
        cur.retryTimers.push(timerId);
      });
    }
  }
  return firstRes || { ok: false, zoom_ok: false, bounds_ok: false, zoom: targetZoom, actual_zoom: null, window_id: effWinId };
}

function closeSingleWindowReliably(windowId, fallbackTabId = null) {
  const clearUnload = (tabId) => {
    if (tabId == null || !chrome.scripting?.executeScript) return Promise.resolve();
    return chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        try { window.onbeforeunload = null; } catch (_) {}
        try {
          window.addEventListener("beforeunload", (e) => {
            try { e.stopImmediatePropagation(); } catch (_) {}
          }, true);
        } catch (_) {}
      },
    }).catch(() => {});
  };
  const closeWin = () => {
    if (windowId != null && typeof chrome.windows?.remove === "function") {
      chrome.windows.remove(windowId, () => {
        if (chrome.runtime.lastError) {
          chrome.tabs.query({ windowId }, (tabs) => {
            for (const t of (tabs || [])) {
              chrome.tabs.remove(t.id, () => void chrome.runtime.lastError);
            }
          });
        }
      });
      return;
    }
    if (fallbackTabId != null && typeof chrome.tabs?.remove === "function") {
      chrome.tabs.remove(fallbackTabId, () => void chrome.runtime.lastError);
      return;
    }
    chrome.windows.getAll({}, (wins) => {
      for (const w of (wins || [])) {
        chrome.windows.remove(w.id, () => void chrome.runtime.lastError);
      }
    });
  };
  clearUnload(fallbackTabId).finally(() => setTimeout(closeWin, 80));
}

if (chrome.tabs?.onRemoved?.addListener) {
  chrome.tabs.onRemoved.addListener((tabId) => {
    dockedTabIds.delete(tabId);
    clearTabRetryTimers(tabId);
    dockedTabTargets.delete(tabId);
  });
}

if (chrome.tabs?.onUpdated?.addListener) {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
    const target = dockedTabTargets.get(tabId);
    if (!target || !target.docked) return;
    if (changeInfo.url && !isTaskGenerationPageUrl(changeInfo.url)) {
      dockedTabIds.delete(tabId);
      clearTabRetryTimers(tabId);
      dockedTabTargets.delete(tabId);
      return;
    }
    if (tab && tab.url && !isTaskGenerationPageUrl(tab.url)) {
      dockedTabIds.delete(tabId);
      clearTabRetryTimers(tabId);
      dockedTabTargets.delete(tabId);
      return;
    }
    if (changeInfo.status !== "complete" && !changeInfo.url) return;
    if (tab && tab.windowId != null) target.windowId = tab.windowId;
    if (target.updatedTimer) {
      try { clearTimeout(target.updatedTimer); } catch (_) {}
    }
    target.updatedTimer = setTimeout(async () => {
      const latest = dockedTabTargets.get(tabId);
      if (!latest || !latest.docked) return;
      latest.updatedTimer = null;
      const res = await enforceDockLayout(tabId, latest.windowId, {
        zoom: latest.zoom,
        rectDip: latest.rectDip,
        docked: true,
        slotIndex: latest.slotIndex,
        scheduleRetries: false,
        notifyFn: latest.notifyFn,
      });
      if (res && typeof latest.notifyFn === "function") {
        try { latest.notifyFn(res); } catch (_) {}
      }
    }, 280);
  });
}

if (chrome.tabs?.onZoomChange?.addListener) {
  chrome.tabs.onZoomChange.addListener((info) => {
    if (!info || info.tabId == null) return;
    const target = dockedTabTargets.get(info.tabId);
    if (!target || !target.docked) return;
    if (Math.abs(Number(info.newZoomFactor) - target.zoom) <= 0.03) return;
    if (Date.now() - Number(target.lastZoomFixAt || 0) < 900) return;
    target.lastZoomFixAt = Date.now();
    setTimeout(async () => {
      const latest = dockedTabTargets.get(info.tabId);
      if (!latest || !latest.docked) return;
      const zRes = await applyPerTabZoom(info.tabId, latest.zoom, { docked: true });
      if (zRes && typeof latest.notifyFn === "function") {
        try {
          latest.notifyFn({
            ok: !!zRes.ok,
            zoom_ok: !!zRes.ok,
            bounds_ok: true,
            zoom: latest.zoom,
            actual_zoom: zRes.actualZoom,
            window_id: latest.windowId ?? null,
            slot_index: latest.slotIndex,
            error: zRes.error || "",
          });
        } catch (_) {}
      }
    }, 350);
  });
}

// 扩展重载/升级后，自动刷新已打开的 Flow / PixVerse / Dola / Gemini / RunningHub / ChatGPT 标签页，彻底消除 "Extension context invalidated" 僵尸页
const AUTO_HEAL_URL_PATTERNS = [
  "https://chatgpt.com/*",
  "https://flow.google.com/*",
  "https://labs.google/*",
  "https://docs.google.com/videos/*",
  "https://gemini.google.com/*",
  "https://www.runninghub.ai/*",
  "https://runninghub.ai/*",
  "https://colab.research.google.com/*",
  "https://app.pixverse.ai/*",
  "https://pixverse.ai/*",
  "https://www.dola.com/*",
  "https://dola.com/*",
  "https://muse.ai/*",
  "https://*.muse.ai/*",
];
let tabsAutoHealedForVer = "";
async function reloadOpenTargetTabsAfterExtensionUpdate(reasonTag = "update") {
  const curVer = (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || BG_SCRIPT_VERSION;
  if (tabsAutoHealedForVer === curVer) return;
  tabsAutoHealedForVer = curVer;
  try {
    const tabs = await chrome.tabs.query({ url: AUTO_HEAL_URL_PATTERNS });
    if (!Array.isArray(tabs) || !tabs.length) return;
    console.log(`[Background] 🔄 扩展已更新至 v${curVer} (${reasonTag})，自动刷新 ${tabs.length} 个已打开目标标签页以恢复插件桥梁...`);
    for (const t of tabs) {
      if (t && t.id != null) {
        try { chrome.tabs.reload(t.id, {}, () => void chrome.runtime.lastError); } catch (_) {}
      }
    }
  } catch (_) {}
}

chrome.runtime?.onInstalled?.addListener((details) => {
  const r = String((details && details.reason) || "");
  if (r === "update" || r === "install") {
    // 兼容旧版 background.js 触发 chrome.runtime.reload() 升级后，立刻唤醒所有已打开的 ChatGPT/Flow/RH 标签页
    setTimeout(() => {
      reloadOpenTargetTabsAfterExtensionUpdate(r).catch(() => {});
    }, 250);
  }
});

// 兜底：部分浏览器以 unpacked reload 重载时若未触发 onInstalled，根据 flowcue_auto_reloaded_ver 标记补做一次单次刷新
(async () => {
  try {
    const curVer = (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || "";
    if (!curVer) return;
    const st = await chrome.storage.local.get(["flowcue_auto_reloaded_ver", "flowcue_auto_reloaded_at", "flowcue_healed_tabs_ver"]);
    const recentlyReloaded = !st.flowcue_auto_reloaded_at || (Date.now() - Number(st.flowcue_auto_reloaded_at) < 45000);
    if (st && st.flowcue_auto_reloaded_ver === curVer && st.flowcue_healed_tabs_ver !== curVer && recentlyReloaded) {
      await chrome.storage.local.set({ flowcue_healed_tabs_ver: curVer });
      setTimeout(() => {
        reloadOpenTargetTabsAfterExtensionUpdate("sw_boot").catch(() => {});
      }, 300);
    }
  } catch (_) {}
})();

function isTrustedExtensionSender(sender) {
  if (!sender || sender.id !== chrome.runtime.id) return false;
  const rawUrl = String(sender.url || sender.tab?.url || sender.origin || "").trim();
  if (!rawUrl) return false;
  try {
    const u = new URL(rawUrl);
    if (u.protocol === "chrome-extension:" && u.hostname === chrome.runtime.id) return true;
    if (u.protocol !== "https:") return false;
    const h = u.hostname.toLowerCase();
    return (
      h === "flow.google.com" || h.endsWith(".flow.google.com") ||
      h === "labs.google" || h.endsWith(".labs.google") ||
      h === "docs.google.com" ||
      h === "runninghub.ai" || h.endsWith(".runninghub.ai") ||
      h === "chatgpt.com" || h.endsWith(".chatgpt.com") ||
      h === "gemini.google.com" || h.endsWith(".gemini.google.com") ||
      h === "colab.research.google.com" || h.endsWith(".colab.research.google.com") ||
      h === "pixverse.ai" || h.endsWith(".pixverse.ai") ||
      h === "dola.com" || h.endsWith(".dola.com") ||
      h === "muse.ai" || h.endsWith(".muse.ai")
    );
  } catch (_) {
    return false;
  }
}

function redactUrlForLog(rawUrl) {
  try {
    const u = new URL(String(rawUrl || ""));
    return u.search ? `${u.origin}${u.pathname}?[REDACTED]` : `${u.origin}${u.pathname}`;
  } catch (_) {
    return String(rawUrl || "").split("?")[0];
  }
}

// 1. 监听来自 content-isolated.js 的消息
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!isTrustedExtensionSender(sender) || !message || typeof message.action !== "string") {
    return;
  }
  // 后台版本握手：用于检测「网页脚本已更新但插件后台仍是旧版本」的情况
  if (message.action === "getBgVersion") {
    const loadedVer = (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || "";
    if (message.checkDiskUpdate) {
      checkDiskManifestAndAutoReload(loadedVer).catch(() => {});
    }
    // relay: true 表示本后台带有「WebSocket 中转」处理器（chrome.runtime.onConnect "flowcue-ws"），页面据此决定是否走中转
    sendResponse({
      version: `${BG_SCRIPT_VERSION}-perf-rework-smooth`,
      relay: true,
      ext_version: loadedVer,
      nativeDrag: !!(chrome.debugger && chrome.debugger.attach)
    });
    return;
  }

  // ===== 浏览器唯一 ID（每个浏览器配置独立，一旦生成永久保存，用于桌面软件精确识别/定位浏览器）=====
  if (message.action === "getInstanceInfo") {
    getInstanceInfo().then(sendResponse).catch(err => sendResponse({ error: String(err?.message || err) }));
    return true;
  }
  if (message.action === "resetInstanceId") {
    chrome.storage.local.remove(["flowcue_instance_id"], () => {
      getInstanceInfo().then(sendResponse).catch(err => sendResponse({ error: String(err?.message || err) }));
    });
    return true;
  }
  if (message.action === "setInstanceName") {
    const name = String(message.name || "").trim().slice(0, 40);
    chrome.storage.local.set({ flowcue_instance_name: name }, () => {
      getInstanceInfo().then(sendResponse).catch(err => sendResponse({ error: String(err?.message || err) }));
    });
    return true;
  }
  // 独立设置当前标签页缩放比例（per-tab scope，绝不污染用户平时手动浏览）
  if (message.action === "setTabZoom") {
    applyPerTabZoom(sender.tab?.id, message.zoom, {
      docked: typeof message.docked === "boolean" ? message.docked : null
    })
      .then(sendResponse)
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }
  // 统一工位分格 + 独立缩放强兜底
  if (message.action === "setDockLayout") {
    enforceDockLayout(sender.tab?.id, sender.tab?.windowId, {
      zoom: message.zoom ?? 0.5,
      rectDip: message.rect_dip || message.rectDip || null,
      docked: typeof message.docked === "boolean" ? message.docked : true,
      slotIndex: message.slot_index ?? message.slotIndex ?? null,
      scheduleRetries: true,
    })
      .then(sendResponse)
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }
  // 原窗原地跳链复用（绝不开第 2 个窗口）
  if (message.action === "navigateTab") {
    const tabId = sender.tab?.id;
    const targetUrl = String(message.url || "").trim();
    if (tabId == null || !isAllowedNavigateUrl(targetUrl)) {
      sendResponse({ ok: false, error: "目标链接不在受信任域名白名单内" });
      return;
    }
    try {
      chrome.tabs.update(tabId, { url: targetUrl }, () => {
        const err = chrome.runtime.lastError;
        sendResponse({ ok: !err, error: err ? err.message : "", url: targetUrl });
      });
    } catch (e) {
      sendResponse({ ok: false, error: String(e?.message || e) });
    }
    return true;
  }
  // 把本标签页所在窗口切到最前面并激活该标签页（固定工位静默唤醒时不抢占 OS 前台焦点）
  if (message.action === "focusMyTab") {
    const tabId = sender.tab?.id;
    const windowId = sender.tab?.windowId;
    const noWindowFocus =
      !!message.noWindowFocus ||
      (!!message.silent && tabId != null && dockedTabIds.has(tabId) && !message.forceFocus);
    (async () => {
      try {
        if (windowId != null) {
          const w = await chrome.windows.get(windowId);
          if (noWindowFocus) {
            if (w && w.state === "minimized") {
              await chrome.windows.update(windowId, { state: "normal" });
            }
          } else {
            const upd = { focused: true, drawAttention: !message.silent };
            if (w && w.state === "minimized") upd.state = "normal";
            await chrome.windows.update(windowId, upd);
          }
        }
        if (tabId != null) await chrome.tabs.update(tabId, { active: true, autoDiscardable: false });
        sendResponse({ ok: true, noWindowFocus });
      } catch (e) {
        sendResponse({ ok: false, error: String(e?.message || e) });
      }
    })();
    return true;
  }

  // 静默激活标签页（绝不调用 focused:true 或 Page.bringToFront，避免多浏览器焦点争夺与主线程死锁）
  if (message.action === "ensureTabActiveSilent") {
    const tabId = sender.tab?.id;
    const windowId = sender.tab?.windowId;
    (async () => {
      try {
        if (windowId != null) {
          const w = await chrome.windows.get(windowId);
          if (w && w.state === "minimized") {
            await chrome.windows.update(windowId, { state: "normal", focused: false });
          }
        }
        if (tabId != null) {
          await chrome.tabs.update(tabId, { active: true, autoDiscardable: false });
        }
        if (message.focusEmulation && tabId != null && chrome.debugger && typeof chrome.debugger.attach === "function") {
          const target = { tabId };
          let attachedHere = false;
          try {
            await chrome.debugger.attach(target, "1.3");
            attachedHere = true;
            await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: true });
            await new Promise((r) => setTimeout(r, 80));
          } catch (_) {
          } finally {
            if (attachedHere) {
              try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: false }); } catch (_) {}
              try { await chrome.debugger.detach(target); } catch (_) {}
            }
          }
        }
        sendResponse({ ok: true, silent: true, noWindowFocus: true });
      } catch (e) {
        sendResponse({ ok: false, error: String(e?.message || e) });
      }
    })();
    return true;
  }

  // 防后台休眠保活：禁止浏览器丢弃标签页，若窗口处于最小化状态则自动恢复展开为普通窗口
  if (message.action === "keepTabAwake") {
    const tabId = sender.tab?.id;
    const windowId = sender.tab?.windowId;
    (async () => {
      try {
        if (windowId != null) {
          const w = await chrome.windows.get(windowId);
          if (w && w.state === "minimized") {
            await chrome.windows.update(windowId, { state: "normal" });
          }
        }
        if (tabId != null) {
          await chrome.tabs.update(tabId, { active: true, autoDiscardable: false });
        }
        sendResponse({ ok: true });
      } catch (e) {
        sendResponse({ ok: false, error: String(e?.message || e) });
      }
    })();
    return true;
  }
  // 兼容旧桥接消息；不再用全局当前任务重命名任何下载。
  if (["setActiveTask", "clearActiveTask"].includes(message.action)) {
    sendResponse({ success: true });
    return;
  }

  // 避免把 setStorage/getStorage 等大体积状态对象完整写入控制台造成内存长期驻留
  if (
    message.action === "setStorage" ||
    message.action === "getStorage" ||
    message.action === "readLocalImage" ||
    message.action === "fetchDesktopLocalImage" ||
    message.action === "saveRemoteVideoToDesktopHttp" ||
    message.action === "uploadVideoChunkHttp" ||
    message.action === "fetchImageDataUrl" ||
    message.action === "fetchFlowVideoBase64" ||
    message.action === "fetchGeminiAudioBase64"
  ) {
    // 静默高频存储与读取日志
  } else {
    const safeLogSummary = {
      action: message.action,
      ...(message.filename ? { filename: message.filename } : {}),
      ...(message.url ? { url: redactUrlForLog(message.url) } : {}),
      ...(message.downloadId != null ? { downloadId: message.downloadId } : {}),
    };
    console.log(`[Background] 📥 收到来自 content-isolated 的消息: action=${message.action}`, safeLogSummary);
  }

  if (message.action === "download") {
    handleDownload(message.url, message.filename, {
      ...message.task,
      tabId: sender.tab?.id,
      frameId: sender.frameId,
      tabUrl: sender.tab?.url || sender.url || sender.origin || "",
      senderOrigin: sender.origin || ""
    })
      .then(result => {
        console.log(`[Background] handleDownload 处理完毕返回:`, result);
        sendResponse(result);
      })
      .catch(err => {
        console.error(`[Background] handleDownload 处理异常:`, err);
        sendResponse({ error: err.message });
      });
    return true; // 保持通道开启以进行异步响应
  }

  if (message.action === "getDownloadStatus") {
    chrome.downloads.search({ id: message.downloadId }).then(items => {
      const item = items[0];
      console.log(`[Background] 查询 downloadId=${message.downloadId} 结果:`, item ? { state: item.state, error: item.error } : "不存在");
      sendResponse(item ? { state: item.state, error: item.error } : { error: "下载记录不存在" });
    }).catch(err => {
      console.error(`[Background] 查询 downloadId=${message.downloadId} 失败:`, err);
      sendResponse({ error: err.message });
    });
    return true;
  }

  if (message.action === "getStorage") {
    chrome.storage.local.get(message.keys, (result) => {
      sendResponse(result);
    });
    return true;
  }

  if (message.action === "setStorage") {
    chrome.storage.local.set(message.data, () => {
      sendResponse({ success: true });
    });
    return true;
  }

  // 本地图片原生拖放上传：通过 Chrome DevTools 协议把「本地绝对路径」作为真实文件拖进 Flow 页面
  if (message.action === "nativeFileDrag") {
    const tabId = sender.tab?.id;
    if (tabId == null) { sendResponse({ ok: false, error: "无法识别当前标签页" }); return; }
    dispatchNativeFileDrag(tabId, message.paths, message.x, message.y, !!message.force)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err), code: err?.code || "" }));
    return true;
  }

  // 本地图片原生文件控件上传：通过 Chrome DevTools 协议 DOM.setFileInputFiles 直接向 Flow <input type="file"> 填入本地路径
  if (message.action === "nativeFileInputUpload") {
    const tabId = sender.tab?.id;
    if (tabId == null) { sendResponse({ ok: false, error: "无法识别当前标签页" }); return; }
    dispatchNativeFileInputUpload(tabId, message.paths, message.selector, !!message.force)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err), code: err?.code || "" }));
    return true;
  }

  // 备用本地图片字节读取（当部分多开/指纹浏览器禁用或占用 chrome.debugger 无法原生拖放时，供网页 <input type="file"> 兜底上传使用）
  if (message.action === "readLocalImage") {
    readLocalImageAsDataUrl(message.path)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 经由桌面端受认证回环二进制 HTTP 读取本地图片（绕开 WebSocket 大 JSON）
  if (message.action === "fetchDesktopLocalImage") {
    fetchDesktopLocalImageHttp(message.mediaHttpUrl, message.mediaToken, message.path)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 经由 SW 直接抓取远端视频并以二进制流 POST 到桌面端回环 HTTP（零 Base64、零 WS 堵塞）
  if (message.action === "saveRemoteVideoToDesktopHttp") {
    saveRemoteVideoToDesktopHttp(message.mediaHttpUrl, message.mediaToken, message.url, message.targetPath, message.platform)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ success: false, error: String(err?.message || err) }));
    return true;
  }

  // 经由桌面端回环二进制 HTTP 上传视频分片（绕开 WebSocket 主通道）
  if (message.action === "uploadVideoChunkHttp") {
    uploadVideoChunkHttp(message.mediaHttpUrl, message.mediaToken, message.phase, message.uploadId, message.targetPath, message.platform, message.dataBase64)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ success: false, error: String(err?.message || err) }));
    return true;
  }

  // 抓取 ChatGPT / OAI CDN 图片为 base64 Data URL（绕开前端 canvas 跨域污染限制）
  if (message.action === "fetchImageDataUrl") {
    fetchRemoteImageAsDataUrl(message.url)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 抓取 Google Flow / Vids 受 Cookie 保护的视频为 base64（供桌面端 WebSocket 分片直存，绕开 Chrome 下载另存为弹框）
  if (message.action === "fetchFlowVideoBase64") {
    fetchFlowVideoAsBase64(message.url)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 抓取 Gemini 网页生成音乐的 MP3 字节为 base64（绕开跨域与下载弹窗，直接写入 FlowCue 本地音乐库）
  if (message.action === "fetchGeminiAudioBase64") {
    fetchGeminiAudioAsBase64(message.url)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 原生硬件级鼠标点击保底：通过 Chrome DevTools 协议发出 isTrusted=true 的真实鼠标点击
  if (message.action === "nativeClick") {
    const tabId = sender.tab?.id;
    if (tabId == null) { sendResponse({ ok: false, error: "无法识别当前标签页" }); return; }
    dispatchNativeClick(tabId, message.x, message.y)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 原生硬件级按键保底（如 Enter 提交）：通过 Chrome DevTools 协议发出 isTrusted=true 的真实键盘事件
  if (message.action === "nativeKeyPress") {
    const tabId = sender.tab?.id;
    if (tabId == null) { sendResponse({ ok: false, error: "无法识别当前标签页" }); return; }
    dispatchNativeKey(tabId, message.key || "Enter")
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 原生硬件级鼠标悬停：用于唤醒 Google Flow 视频缩略图 (img.thumbnail) 的懒加载 <video> 标签
  if (message.action === "nativeHover") {
    const tabId = sender.tab?.id;
    if (tabId == null) { sendResponse({ ok: false, error: "无法识别当前标签页" }); return; }
    dispatchNativeHover(tabId, message.x, message.y)
      .then(r => sendResponse(r))
      .catch(err => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  // 桌面软件「账号积分管理」：关闭本浏览器（关闭该浏览器配置下的所有窗口）
  if (message.action === "closeBrowser") {
    sendResponse({ success: true });
    setTimeout(() => {
      // 优先尝试关闭整个窗口
      chrome.windows.getAll({}, (wins) => {
        if (wins && wins.length > 0) {
            for (const w of wins) {
                chrome.windows.remove(w.id, () => {
                    // 如果关闭窗口失败（某些指纹浏览器可能拦截），则降级为关闭当前所有标签页
                    if (chrome.runtime.lastError) {
                        chrome.tabs.query({windowId: w.id}, (tabs) => {
                            for (const t of tabs) {
                                chrome.tabs.remove(t.id, () => void chrome.runtime.lastError);
                            }
                        });
                    }
                });
            }
        } else {
            // 保底关闭
            chrome.tabs.query({}, (tabs) => {
                for (const t of tabs) {
                    chrome.tabs.remove(t.id, () => void chrome.runtime.lastError);
                }
            });
        }
      });
    }, 200);
    return;
  }
});

// ===== 浏览器唯一 ID =====
// instance_id   : 存在 chrome.storage.local，每个浏览器配置（多开的每个浏览器）独立且永久不变，如 FC-7K3QX
// browser_session: 存在 chrome.storage.session，浏览器每次启动都会变化；
//                  用于区分「同一浏览器的两个标签页」与「被复制出来的浏览器配置（ID 重复）」
const ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";
function randomCode(len) {
  const buf = new Uint32Array(len);
  crypto.getRandomValues(buf);
  return Array.from(buf, n => ID_ALPHABET[n % ID_ALPHABET.length]).join("");
}
let memSessionId = "";
async function getBrowserSessionId() {
  try {
    if (chrome.storage.session) {
      const r = await chrome.storage.session.get(["flowcue_browser_session"]);
      if (r && r.flowcue_browser_session) return r.flowcue_browser_session;
      const sid = "S" + randomCode(8);
      await chrome.storage.session.set({ flowcue_browser_session: sid });
      return sid;
    }
  } catch (_) {}
  if (!memSessionId) memSessionId = "S" + randomCode(8);
  return memSessionId;
}
let instanceLock = Promise.resolve();
function getInstanceInfo() {
  const p = instanceLock.then(getInstanceInfoUnsafe);
  instanceLock = p.catch(() => {});
  return p;
}
async function getInstanceInfoUnsafe() {
  const r = await chrome.storage.local.get(["flowcue_instance_id", "flowcue_instance_name"]);
  let id = r.flowcue_instance_id;
  if (!id || !/^FC-[0-9A-Z]{4,8}$/.test(id)) {
    id = "FC-" + randomCode(5);
    await chrome.storage.local.set({ flowcue_instance_id: id });
  }
  return {
    instance_id: id,
    instance_name: r.flowcue_instance_name || "",
    browser_session: await getBrowserSessionId(),
    extension_id: chrome.runtime.id,
    user_agent: navigator.userAgent
  };
}

// ===== 本地已解压插件目录更新自检：磁盘 manifest.json 版本升级后自动 reload 刷新 chrome://extensions 版本号 =====
let diskCheckInFlight = false;
async function checkDiskManifestAndAutoReload(loadedVer) {
  if (diskCheckInFlight || !loadedVer || !chrome.runtime.reload) return;
  diskCheckInFlight = true;
  try {
    const resp = await fetch(chrome.runtime.getURL("manifest.json"), { cache: "no-store" });
    if (!resp.ok) return;
    const diskManifest = await resp.json();
    const diskVer = String((diskManifest && diskManifest.version) || "").trim();
    if (!diskVer || (diskVer === loadedVer && diskVer === BG_SCRIPT_VERSION)) return;

    const stored = await chrome.storage.local.get(["flowcue_auto_reloaded_ver"]);
    if (stored && stored.flowcue_auto_reloaded_ver === diskVer) return;

    // 若当前本扩展有正在进行中的任务保活通道或活跃下载，暂缓重载以免中途杀掉正在执行的任务；
    // 空闲待命连接 (activeWsRelayCount > 0 但 activeKeepAwakeCount === 0) 允许立即热重载并自动刷新恢复连接！
    if (activeKeepAwakeCount > 0) {
      return;
    }
    const activeDls = await chrome.downloads.search({ state: "in_progress" });
    if (Array.isArray(activeDls) && activeDls.some(d => d && d.byExtensionId === chrome.runtime.id)) {
      return;
    }

    await chrome.storage.local.set({ flowcue_auto_reloaded_ver: diskVer, flowcue_auto_reloaded_at: Date.now() });
    console.log(`[Background] 🔄 检测到本地插件目录已升级 (${loadedVer} -> ${diskVer})，自动重载扩展并刷新目标页...`);
    setTimeout(() => {
      try { chrome.runtime.reload(); } catch (_) {}
    }, 300);
  } catch (_) {
  } finally {
    diskCheckInFlight = false;
  }
}

// 2.0 原生文件拖放（移植自 FlowStudio 插件的已验证方案）
// 原理：普通网页脚本 new File()/DataTransfer 伪造的拖放事件 isTrusted=false，Flow 会忽略；
// 而 Chrome DevTools 协议 Input.dispatchDragEvent 由浏览器内核发出「真实」拖放，
// 并且 data.files 直接接收本地绝对路径，浏览器自己读取文件，效果等同于用户从资源管理器拖入。
const dragLanes = new Map();
const recentTabDrags = new Map();
const DRAG_DEDUP_WINDOW_MS = 15000;

function serialByTab(tabId, fn) {
  const prev = dragLanes.get(tabId) || Promise.resolve();
  const p = prev.catch(() => {}).then(fn);
  dragLanes.set(tabId, p.catch(() => {}));
  return p;
}

async function readLocalImageAsDataUrl(rawPath) {
  const p = String(rawPath || "").trim();
  if (!p || /^(\\\\|\/\/)/.test(p) || !/^([a-zA-Z]:[\\/]|\/(?!\/))/.test(p)) {
    throw new Error("安全拦截：无效的本地图片绝对路径（禁止 UNC 网络路径）");
  }
  if (/[\0\r\n]/.test(p) || /(?:^|[\\/])\.\.(?:[\\/]|$)/.test(p)) {
    throw new Error("安全拦截：本地图片路径不允许包含路径遍历或控制字符");
  }
  const MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp"
  };
  const dot = p.lastIndexOf(".");
  const ext = dot !== -1 ? p.substring(dot).toLowerCase() : "";
  const mime = MIME_BY_EXT[ext];
  if (!mime) {
    throw new Error("安全拦截：仅支持读取本地图片文件 (.jpg, .jpeg, .png, .webp, .bmp)");
  }

  const normalized = p.replace(/\\/g, "/");
  const fileUrl = "file:///" + encodeURI(normalized.replace(/^\/+/, "")).replace(/#/g, "%23").replace(/\?/g, "%3F");

  let resp;
  try {
    resp = await fetch(fileUrl);
  } catch (e) {
    throw new Error("扩展未开启「允许访问文件网址」(file://) 权限或文件不存在: " + String(e?.message || e));
  }
  if (!resp.ok) {
    throw new Error(`读取本地图片失败 (HTTP ${resp.status})`);
  }
  const buf = await resp.arrayBuffer();
  if (!buf || buf.byteLength === 0) {
    throw new Error("本地图片文件为空");
  }
  if (buf.byteLength > 50 * 1024 * 1024) {
    throw new Error("本地图片超过 50MB 限制");
  }
  const bytes = new Uint8Array(buf);
  const CHUNK = 0x8000;
  const parts = [];
  for (let i = 0; i < bytes.length; i += CHUNK) {
    parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK)));
  }
  const b64 = btoa(parts.join(""));
  const name = normalized.substring(normalized.lastIndexOf("/") + 1);
  return { ok: true, dataUrl: `data:${mime};base64,${b64}`, name, mime, size: buf.byteLength };
}

function validateImagePathsForUpload(paths) {
  const clean = [...new Set((paths || []).map(String).map(s => s.trim()).filter(Boolean))];
  if (!clean.length) throw new Error("没有可上传的本地文件路径");

  const ALLOWED_IMAGE_EXTS = new Set([".jpg", ".jpeg", ".png", ".webp", ".bmp"]);
  const validFiles = clean.filter(p => {
    if (/^(\\\\|\/\/)/.test(p)) return false;
    if (!/^([a-zA-Z]:[\\/]|\/(?!\/))/.test(p)) return false;
    if (/[\0\r\n]/.test(p) || /(?:^|[\\/])\.\.(?:[\\/]|$)/.test(p)) return false;
    const dot = p.lastIndexOf(".");
    return dot !== -1 && ALLOWED_IMAGE_EXTS.has(p.substring(dot).toLowerCase());
  });
  if (!validFiles.length) {
    throw new Error("安全拦截：仅允许上传合法绝对路径的本地图片文件 (.jpg, .jpeg, .png, .webp, .bmp)");
  }
  return { clean: validFiles, validFiles };
}

async function runDebuggerImageOp(tabId, paths, dedupTag, force, methodLabel, opFn) {
  const { clean, validFiles } = validateImagePathsForUpload(paths);
  const dedupKey = `${dedupTag}::${tabId}::${validFiles.map(f => f.toLowerCase()).sort().join("|")}`;

  return serialByTab(tabId, async () => {
    const lastAt = recentTabDrags.get(dedupKey) || 0;
    if (!force && Date.now() - lastAt < DRAG_DEDUP_WINDOW_MS) {
      console.warn(`[Background] 🛡️ 拦截到 ${DRAG_DEDUP_WINDOW_MS / 1000}s 内重复的 ${methodLabel} 请求，已忽略 (tabId=${tabId}, files=${validFiles.length})`);
      return { ok: true, count: clean.length, method: `${methodLabel}_dedup`, dedup: true };
    }

    if (!chrome.debugger || typeof chrome.debugger.attach !== "function") {
      const err = new Error("当前浏览器不支持 chrome.debugger 接口");
      err.code = "DEBUGGER_UNSUPPORTED";
      throw err;
    }

    const target = { tabId };
    let attachedHere = false;
    try {
      try {
        await chrome.debugger.attach(target, "1.3");
        attachedHere = true;
      } catch (e) {
        const emsg = String(e?.message || e);
        if (/another debugger/i.test(emsg)) {
          const occupiedErr = new Error(`当前标签页已被其他调试器占用 (${emsg})`);
          occupiedErr.code = "DEBUGGER_OCCUPIED";
          throw occupiedErr;
        }
        if (!/already attached/i.test(emsg)) throw e;
      }
      try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: true }); } catch (_) {}

      const result = await opFn(target, validFiles, clean);

      recentTabDrags.set(dedupKey, Date.now());
      setTimeout(() => {
        if ((recentTabDrags.get(dedupKey) || 0) <= Date.now() - DRAG_DEDUP_WINDOW_MS) {
          recentTabDrags.delete(dedupKey);
        }
      }, DRAG_DEDUP_WINDOW_MS + 1000);
      return result;
    } finally {
      if (attachedHere) {
        try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: false }); } catch (_) {}
        try { await chrome.debugger.detach(target); } catch (_) {}
      }
    }
  });
}

async function dispatchNativeFileDrag(tabId, paths, x, y, force = false) {
  return runDebuggerImageOp(tabId, paths, "drag", force, "chrome_debugger_native_drag", async (target, validFiles, clean) => {
    const dragData = {
      items: [],
      files: validFiles,
      dragOperationsMask: 1
    };
    const px = Number.isFinite(Number(x)) ? Math.round(Number(x)) : 640;
    const py = Number.isFinite(Number(y)) ? Math.round(Number(y)) : 420;
    await chrome.debugger.sendCommand(target, "Input.dispatchDragEvent", { type: "dragEnter", x: px, y: py, data: dragData });
    await new Promise(r => setTimeout(r, 80));
    await chrome.debugger.sendCommand(target, "Input.dispatchDragEvent", { type: "dragEnter", x: px + 2, y: py + 2, data: dragData });
    await chrome.debugger.sendCommand(target, "Input.dispatchDragEvent", { type: "dragOver", x: px + 2, y: py + 2, data: dragData });
    await new Promise(r => setTimeout(r, 80));
    await chrome.debugger.sendCommand(target, "Input.dispatchDragEvent", { type: "drop", x: px + 2, y: py + 2, data: dragData });
    await new Promise(r => setTimeout(r, 100));
    console.log(`[Background] ✅ 原生拖放已发送 ${clean.length} 个文件 @(${px},${py})`);
    return { ok: true, count: clean.length, method: "chrome_debugger_native_drag" };
  });
}

async function dispatchNativeFileInputUpload(tabId, paths, selector, force = false) {
  return runDebuggerImageOp(tabId, paths, "input", force, "chrome_debugger_file_input", async (target, validFiles, clean) => {
    const { root } = await chrome.debugger.sendCommand(target, "DOM.getDocument", { depth: 0 });
    const sel = selector || "input[data-flowcue-upload-target='1'], input[type='file']";
    const { nodeId } = await chrome.debugger.sendCommand(target, "DOM.querySelector", {
      nodeId: root.nodeId,
      selector: sel
    });
    if (!nodeId) {
      throw new Error(`未在页面 DOM 中找到文件上传控件 (${sel})`);
    }
    await chrome.debugger.sendCommand(target, "DOM.setFileInputFiles", {
      nodeId,
      files: validFiles
    });
    await new Promise(r => setTimeout(r, 120));
    console.log(`[Background] ✅ 原生文件控件已注入 ${clean.length} 个文件 (${sel})`);
    return { ok: true, count: clean.length, method: "chrome_debugger_file_input" };
  });
}

async function dispatchNativeClick(tabId, x, y) {
  const px = Number.isFinite(Number(x)) ? Math.round(Number(x)) : 0;
  const py = Number.isFinite(Number(y)) ? Math.round(Number(y)) : 0;
  if (px <= 0 || py <= 0) return { ok: false, error: "无效的点击坐标" };

  return serialByTab(tabId, async () => {
    const target = { tabId };
    let attachedHere = false;
    try {
      try {
        await chrome.debugger.attach(target, "1.3");
        attachedHere = true;
      } catch (e) {
        const emsg = String(e?.message || e);
        if (/another debugger/i.test(emsg)) {
          const occupiedErr = new Error(`当前标签页已打开开发者工具或其他调试器 (${emsg})`);
          occupiedErr.code = "DEBUGGER_OCCUPIED";
          throw occupiedErr;
        }
        if (!/already attached/i.test(emsg)) throw e;
      }
      try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: true }); } catch (_) {}
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseMoved", x: px, y: py, button: "none", buttons: 0
      });
      await new Promise(r => setTimeout(r, 35));
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mousePressed", x: px, y: py, button: "left", buttons: 1, clickCount: 1
      });
      await new Promise(r => setTimeout(r, 45));
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseReleased", x: px, y: py, button: "left", buttons: 0, clickCount: 1
      });
      console.log(`[Background] ✅ 原生硬件点击已发送 @(${px},${py})`);
      return { ok: true, method: "chrome_debugger_native_click" };
    } finally {
      if (attachedHere) {
        try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: false }); } catch (_) {}
        try { await chrome.debugger.detach(target); } catch (_) {}
      }
    }
  });
}

async function dispatchNativeKey(tabId, rawKey = "Enter") {
  const key = String(rawKey || "Enter");
  const isEnter = key.toLowerCase() === "enter";
  const vk = isEnter ? 13 : (key.toLowerCase() === "escape" ? 27 : 0);
  const code = isEnter ? "Enter" : (key.toLowerCase() === "escape" ? "Escape" : key);
  const text = isEnter ? "\r" : "";

  return serialByTab(tabId, async () => {
    const target = { tabId };
    let attachedHere = false;
    try {
      try {
        await chrome.debugger.attach(target, "1.3");
        attachedHere = true;
      } catch (e) {
        const emsg = String(e?.message || e);
        if (/another debugger/i.test(emsg)) {
          const occupiedErr = new Error(`当前标签页已打开开发者工具或其他调试器 (${emsg})`);
          occupiedErr.code = "DEBUGGER_OCCUPIED";
          throw occupiedErr;
        }
        if (!/already attached/i.test(emsg)) throw e;
      }
      try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: true }); } catch (_) {}
      await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent", {
        type: "rawKeyDown",
        key,
        code,
        windowsVirtualKeyCode: vk,
        nativeVirtualKeyCode: vk,
        ...(text ? { text, unmodifiedText: text } : {})
      });
      await new Promise(r => setTimeout(r, 35));
      await chrome.debugger.sendCommand(target, "Input.dispatchKeyEvent", {
        type: "keyUp",
        key,
        code,
        windowsVirtualKeyCode: vk,
        nativeVirtualKeyCode: vk
      });
      console.log(`[Background] ✅ 原生硬件按键已发送: ${key}`);
      return { ok: true, method: "chrome_debugger_native_key" };
    } finally {
      if (attachedHere) {
        try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: false }); } catch (_) {}
        try { await chrome.debugger.detach(target); } catch (_) {}
      }
    }
  });
}

async function dispatchNativeHover(tabId, x, y) {
  const px = Number.isFinite(Number(x)) ? Math.round(Number(x)) : 0;
  const py = Number.isFinite(Number(y)) ? Math.round(Number(y)) : 0;
  if (px <= 0 || py <= 0) return { ok: false, error: "无效的悬停坐标" };

  return serialByTab(tabId, async () => {
    const target = { tabId };
    let attachedHere = false;
    try {
      try {
        await chrome.debugger.attach(target, "1.3");
        attachedHere = true;
      } catch (e) {
        const emsg = String(e?.message || e);
        if (/another debugger/i.test(emsg)) {
          const occupiedErr = new Error(`当前标签页已打开开发者工具或其他调试器 (${emsg})`);
          occupiedErr.code = "DEBUGGER_OCCUPIED";
          throw occupiedErr;
        }
        if (!/already attached/i.test(emsg)) throw e;
      }
      try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: true }); } catch (_) {}
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseMoved", x: Math.max(1, px - 12), y: Math.max(1, py - 12), button: "none", buttons: 0
      });
      await new Promise(r => setTimeout(r, 40));
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseMoved", x: px, y: py, button: "none", buttons: 0
      });
      await new Promise(r => setTimeout(r, 40));
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseMoved", x: px + 3, y: py + 2, button: "none", buttons: 0
      });
      console.log(`[Background] ✅ 原生硬件悬停已发送 @(${px},${py})`);
      return { ok: true, method: "chrome_debugger_native_hover" };
    } finally {
      if (attachedHere) {
        try { await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: false }); } catch (_) {}
        try { await chrome.debugger.detach(target); } catch (_) {}
      }
    }
  });
}

// 记录近期已发起的自动下载（按 submissionId/mediaId/filename 去重），彻底杜绝同一视频触发两次 chrome.downloads.download
const recentAutoDownloads = new Map();
// 内存级同步文件名映射，消除 onDeterminingFilename 先于 storage.session/download 回调触发时的竞态丢目录问题
const pendingDownloadFilenamesByUrl = new Map();
const pendingDownloadFilenamesById = new Map();

function rememberPendingDownloadFilename(url, targetFilename, downloadId = null) {
  const now = Date.now();
  if (pendingDownloadFilenamesByUrl.size > 200) {
    for (const [k, v] of pendingDownloadFilenamesByUrl.entries()) {
      if (now - v.ts > 600000) pendingDownloadFilenamesByUrl.delete(k);
    }
  }
  if (pendingDownloadFilenamesById.size > 200) {
    for (const [k, v] of pendingDownloadFilenamesById.entries()) {
      if (now - v.ts > 600000) pendingDownloadFilenamesById.delete(k);
    }
  }
  if (url && targetFilename) {
    pendingDownloadFilenamesByUrl.set(url, { filename: targetFilename, ts: now });
  }
  if (downloadId != null && targetFilename) {
    pendingDownloadFilenamesById.set(downloadId, { filename: targetFilename, ts: now });
  }
}

// 2. 处理直接下载逻辑
async function handleDownload(url, filename, task) {
  try {
    console.log(`[Background] 🎬 handleDownload 启动: URL=${redactUrlForLog(url)}, Filename=${filename}`);
    const isManual = !!(task && task.manual);
    // 规范化文件名中的斜杠，防止创建非法的多层级路径
    if (!isManual && (!task?.mediaId || !task.submissionId || !task.taskId || !filename || filename !== task.download_path)) {
      console.error("[Background] ❌ 拒绝下载: 缺少媒体 ID 或任务文件名绑定", { task, filename });
      throw new Error("缺少媒体 ID 或任务文件名绑定，拒绝下载");
    }
    if (isManual && !filename) {
      throw new Error("缺少目标文件名");
    }
    const parsed = new URL(url);
    const isVidsHost = (
      parsed.hostname.endsWith(".usercontent.google.com") ||
      parsed.hostname.endsWith(".googleusercontent.com") ||
      parsed.hostname === "docs.google.com" ||
      parsed.hostname === "storage.googleapis.com"
    );
    const isGoogleFlowHost = (
      parsed.hostname === "flow-content.google" ||
      parsed.hostname === "flow.google.com" ||
      parsed.hostname.endsWith(".flow.google.com") ||
      parsed.hostname === "labs.google" ||
      parsed.hostname.endsWith(".labs.google") ||
      parsed.hostname.endsWith(".googlevideo.com")
    );
    const isRunningHubTab = (
      /^https?:\/\/(?:[a-z0-9-]+\.)?runninghub\.ai(?:\/|$)/i.test(String(task?.tabUrl || "")) ||
      /^https?:\/\/(?:[a-z0-9-]+\.)?runninghub\.ai$/i.test(String(task?.senderOrigin || ""))
    );
    const dlHost = parsed.hostname.toLowerCase();
    const isRunningHubCdnHost = (
      dlHost === "runninghub.ai" ||
      dlHost.endsWith(".runninghub.ai") ||
      dlHost.endsWith(".xiaoyaoyou.com") ||
      dlHost.endsWith(".myqcloud.com") ||
      dlHost.endsWith(".minimax.io") ||
      dlHost.endsWith(".minimaxi.com") ||
      dlHost.endsWith(".volces.com") ||
      dlHost.endsWith(".byteimg.com") ||
      dlHost.endsWith(".aliyuncs.com") ||
      dlHost.endsWith(".amazonaws.com") ||
      dlHost.endsWith(".cloudfront.net") ||
      dlHost.endsWith(".r2.dev") ||
      dlHost.endsWith(".cloudflarestorage.com")
    );
    const isRunningHubHost = (
      parsed.protocol === "https:" &&
      isRunningHubCdnHost &&
      (isRunningHubTab || task?.platform === "runninghub")
    );
    const isPixVerseTab = (
      /^https?:\/\/(?:[a-z0-9-]+\.)?pixverse\.ai(?:\/|$)/i.test(String(task?.tabUrl || "")) ||
      /^https?:\/\/(?:[a-z0-9-]+\.)?pixverse\.ai$/i.test(String(task?.senderOrigin || ""))
    );
    const isPixVerseCdnHost = (
      dlHost === "pixverse.ai" ||
      dlHost.endsWith(".pixverse.ai") ||
      dlHost === "pixverse.video" ||
      dlHost.endsWith(".pixverse.video") ||
      dlHost.endsWith(".aliyuncs.com") ||
      dlHost.endsWith(".cloudfront.net") ||
      dlHost.endsWith(".amazonaws.com")
    );
    const isPixVerseHost = (
      parsed.protocol === "https:" &&
      isPixVerseCdnHost &&
      (isPixVerseTab || task?.platform === "pixverse")
    );
    const isDolaTab = (
      /^https?:\/\/(?:[a-z0-9-]+\.)?dola\.com(?:\/|$)/i.test(String(task?.tabUrl || "")) ||
      /^https?:\/\/(?:[a-z0-9-]+\.)?dola\.com$/i.test(String(task?.senderOrigin || ""))
    );
    const isDolaCdnHost = (
      dlHost === "dola.com" ||
      dlHost.endsWith(".dola.com") ||
      dlHost.endsWith(".ibyteimg.com") ||
      dlHost.endsWith(".byteimg.com") ||
      dlHost.endsWith(".volces.com") ||
      dlHost.endsWith(".tiktokcdn.com") ||
      dlHost.endsWith(".ciciai.com")
    );
    const isDolaHost = (
      parsed.protocol === "https:" &&
      isDolaCdnHost &&
      (isDolaTab || task?.platform === "dola")
    );
    const isMuseTab = (
      /^https?:\/\/(?:[a-z0-9-]+\.)?muse\.ai(?:\/|$)/i.test(String(task?.tabUrl || "")) ||
      /^https?:\/\/(?:[a-z0-9-]+\.)?muse\.ai$/i.test(String(task?.senderOrigin || ""))
    );
    const isMuseCdnHost = (
      dlHost === "muse.ai" ||
      dlHost.endsWith(".muse.ai") ||
      dlHost === "meta.ai" ||
      dlHost.endsWith(".meta.ai") ||
      dlHost.endsWith(".metaaivm.com") ||
      dlHost.endsWith(".fbcdn.net")
    );
    const isMuseHost = (
      parsed.protocol === "https:" &&
      isManual &&
      isMuseCdnHost &&
      (isMuseTab || task?.platform === "muse")
    );
    const isStoryThirdPartyHost = isRunningHubHost || isPixVerseHost || isDolaHost || isMuseHost;
    if (parsed.protocol !== "https:" || (!isVidsHost && !isGoogleFlowHost && !isStoryThirdPartyHost)) {
      console.error(`[Background] ❌ 拒绝下载: 协议或域名不在受信任的白名单中: ${parsed.protocol}//${parsed.hostname}`);
      throw new Error(`下载域名不受信任 (${parsed.hostname})，已安全拦截`);
    }

    if (!isManual && !isStoryThirdPartyHost && parsed.hostname === "flow-content.google" && (!parsed.searchParams.get("Signature") || !parsed.searchParams.get("Expires"))) {
      console.error(`[Background] ❌ 拒绝下载: flow-content.google 视频直链缺少完整 CDN 签名参数 (Expires/Signature): ${redactUrlForLog(url)}`);
      throw new Error("视频直链缺少完整签名参数，等待有效签名直链");
    }

    const mediaId = parsed.hostname === "flow-content.google" ? parsed.pathname.match(/^\/video\/([a-zA-Z0-9_-]+)$/)?.[1] :
      (parsed.hostname === "flow.google.com" || parsed.hostname.endsWith(".flow.google.com")) && parsed.pathname.startsWith("/asb/") ?
        parsed.pathname.match(/^\/asb\/([a-zA-Z0-9_-]+)/)?.[1] :
      parsed.hostname === "labs.google" && parsed.pathname === "/fx/api/trpc/media.getMediaUrlRedirect" ?
        ((parsed.searchParams.get("name") || "").split("/media/").pop().replace(/^media\//, "")) :
      (isVidsHost || isStoryThirdPartyHost || parsed.hostname.endsWith(".googlevideo.com")) ? task.mediaId : null;
    console.log(`[Background] URL 解析出的 mediaId: ${mediaId}, task.mediaId: ${task?.mediaId}, isVidsHost: ${isVidsHost}, isStoryThirdPartyHost: ${isStoryThirdPartyHost}, isManual: ${isManual}`);
    if (!isManual && !isStoryThirdPartyHost && mediaId !== task.mediaId) {
      console.error(`[Background] ❌ 拒绝下载: 下载地址的媒体 ID (${mediaId}) 与任务 (${task.mediaId}) 不一致`);
      throw new Error("下载地址的媒体 ID 与任务不一致");
    }
    const sanitizedFilename = filename
      .replace(/\\/g, "/")
      .replace(/^\/+/, "")
      .split("/")
      .map(part => {
        let p = part.replace(/[\x00-\x1f<>:"|?*]/g, "_").trim().replace(/[.\s]+$/, "").trim();
        if (/^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/i.test(p)) p = `_${p}`;
        return p;
      })
      .filter(Boolean)
      .join("/");
    if (sanitizedFilename.split("/").some(part => !part || part === "." || part === ".." || /[<>:"|?*]/.test(part))) {
      console.error(`[Background] ❌ 拒绝下载: 文件名包含非法字符: ${sanitizedFilename}`);
      throw new Error("下载文件名无效");
    }
    if (!sanitizedFilename.toLowerCase().endsWith(".mp4")) {
      console.error(`[Background] ❌ 拒绝下载: 仅允许下载 .mp4 视频文件: ${sanitizedFilename}`);
      throw new Error("文件类型不安全，仅允许 .mp4 视频");
    }

    // 自动下载幂等去重保护：防止同一视频因重复消息或并发检测触发两次下载（产生 (1).mp4）
    const dedupKey = !isManual ? `${task.submissionId || ""}::${task.mediaId || mediaId || ""}::${sanitizedFilename}` : null;
    const mediaFileKey = !isManual ? `${task.mediaId || mediaId || ""}::${sanitizedFilename}` : null;
    if (!isManual) {
      const now = Date.now();
      for (const [k, v] of recentAutoDownloads.entries()) {
        if (now - v.ts > 300000) recentAutoDownloads.delete(k);
      }
      const existing = (dedupKey && recentAutoDownloads.get(dedupKey)) || (mediaFileKey && recentAutoDownloads.get(mediaFileKey));
      if (existing && (now - existing.ts < 300000)) {
        console.warn(`[Background] 🛡️ 拦截到重复的自动下载请求 (${sanitizedFilename}, mediaId=${mediaId})，直接复用已有下载请求!`);
        return await existing.promise;
      }
    }

    const executeDownload = async () => {
      // 在 Chrome 触发文件命名事件之前同时写入内存映射与 session 存储，确保 onDeterminingFilename 100% 命中 Flow/<任务名>/<文件名>.mp4
      rememberPendingDownloadFilename(url, sanitizedFilename);
      await chrome.storage.session.set({ [`filename_${url}`]: sanitizedFilename });
      console.log(`[Background] 🚀 开始调用 Chrome API 下载视频: URL=${redactUrlForLog(url)}, Filename=${sanitizedFilename}`);
      
      const tryChromeDownload = (targetFilename) => new Promise((resolve) => {
        rememberPendingDownloadFilename(url, targetFilename);
        chrome.downloads.download({
          url: url,
          filename: targetFilename,
          conflictAction: 'uniquify',
          saveAs: false
        }, async (downloadId) => {
          try {
            if (chrome.runtime.lastError) {
              console.error(`[Background] ❌ chrome.downloads.download (${targetFilename}) 失败:`, chrome.runtime.lastError.message);
              resolve({ error: chrome.runtime.lastError.message });
            } else {
              rememberPendingDownloadFilename(url, targetFilename, downloadId);
              console.log(`[Background] ✅ chrome.downloads.download 已启动，分配 ID=${downloadId}, Filename=${targetFilename}`);
              await chrome.storage.session.set({ [`download_${downloadId}`]: { ...task, filename: targetFilename, sanitizedFilename, url } });
              resolve({ success: true, downloadId: downloadId, filename: targetFilename });
              // 下载可能在关联信息落盘之前就完成。
              const items = await chrome.downloads.search({ id: downloadId });
              if (items[0]?.state === "complete" || items[0]?.state === "interrupted") {
                await notifyDownload(downloadId, items[0].state, items[0].error);
              }
            }
          } catch (err) {
            console.error("[Background] 下载跟踪失败", err);
            resolve({ error: err.message });
          }
        });
      });

      let res = await tryChromeDownload(sanitizedFilename);
      // 若任务文件夹名称过长触发 Windows 路径长度限制，优先在 Flow/<截短任务名>/<文件名>.mp4 内重试，尽量保留 Flow/<任务名> 结构
      if (!res.success && sanitizedFilename.includes("/")) {
        const segs = sanitizedFilename.split("/");
        const leaf = segs[segs.length - 1];
        if (segs.length >= 3 && segs[0].toLowerCase() === "flow" && segs[1].length > 48) {
          const shortFolder = segs[1].slice(0, 48).replace(/[.\s]+$/, "").trim() || "Task";
          const shortened = `Flow/${shortFolder}/${leaf}`;
          console.warn(`[Background] ⚠️ 路径过长导致下载失败，自动缩短任务目录重试: ${shortened}`);
          await chrome.storage.session.set({ [`filename_${url}`]: shortened });
          res = await tryChromeDownload(shortened);
        }
        // 仍失败时再降级至顶级根目录重试（合拍任务保留在 合拍/，其余保留在 Flow/）
        if (!res.success) {
          const topRoot = segs[0] === "合拍" ? "合拍" : "Flow";
          const flowLeaf = `${topRoot}/${task?.flatFilename || leaf}`;
          console.warn(`[Background] ⚠️ 多级子目录下载失败，降级至 ${topRoot} 根目录重试: ${flowLeaf}`);
          await chrome.storage.session.set({ [`filename_${url}`]: flowLeaf });
          res = await tryChromeDownload(flowLeaf);
        }
      }
      if (!res.success && !isManual) {
        if (dedupKey) recentAutoDownloads.delete(dedupKey);
        if (mediaFileKey) recentAutoDownloads.delete(mediaFileKey);
      }
      return res;
    };

    const dlPromise = executeDownload();
    if (!isManual) {
      const entry = { ts: Date.now(), promise: dlPromise };
      if (dedupKey) recentAutoDownloads.set(dedupKey, entry);
      if (mediaFileKey) recentAutoDownloads.set(mediaFileKey, entry);
    }
    return await dlPromise;
  } catch (e) {
    console.error(`[Background] 下载函数捕获到异常:`, e);
    return { error: e.message };
  }
}

// 只处理本扩展发起、精确 URL/下载 ID 已登记的下载。
chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  if (item.byExtensionId !== chrome.runtime.id) { suggest(); return; }
  const memHit =
    pendingDownloadFilenamesById.get(item.id)?.filename ||
    pendingDownloadFilenamesByUrl.get(item.url)?.filename ||
    (item.finalUrl ? pendingDownloadFilenamesByUrl.get(item.finalUrl)?.filename : null);
  if (memHit) {
    console.log(`[Background] 📝 onDeterminingFilename (内存命中): ID=${item.id}, 匹配目标文件名=${memHit}`);
    suggest({ filename: memHit, conflictAction: "uniquify" });
    return;
  }
  const keys = [`download_${item.id}`, `filename_${item.url}`];
  if (item.finalUrl) keys.push(`filename_${item.finalUrl}`);
  chrome.storage.session.get(keys).then(saved => {
    const filename = saved[`download_${item.id}`]?.filename || saved[`filename_${item.url}`] || (item.finalUrl ? saved[`filename_${item.finalUrl}`] : null);
    console.log(`[Background] 📝 onDeterminingFilename: ID=${item.id}, URL=${redactUrlForLog(item.url)}, 匹配目标文件名=${filename}`);
    if (filename) suggest({ filename, conflictAction: "uniquify" });
    else suggest();
  }).catch(() => suggest());
  return true;
});

// 按下载 ID 保存归属，标签页切换或 Service Worker 重启不会串任务。
async function notifyDownload(id, state, error) {
  const key = `download_${id}`;
  const saved = await chrome.storage.session.get(key);
  const task = saved[key];
  if (!task || task.tabId == null) return;
  if (state !== "complete" && task.sanitizedFilename) {
    recentAutoDownloads.delete(`${task.submissionId || ""}::${task.mediaId || ""}::${task.sanitizedFilename}`);
    recentAutoDownloads.delete(`${task.mediaId || ""}::${task.sanitizedFilename}`);
  }
  try {
    console.log(`[Background] 📢 notifyDownload: 通知标签页 tabId=${task.tabId}, downloadId=${id}, state=${state}, error=${error}`);
    await chrome.tabs.sendMessage(task.tabId, {
      action: state === "complete" ? "downloadCompleted" : "downloadFailed",
      downloadId: id, task, error: error || "下载中断"
    }, { frameId: task.frameId ?? 0 });
    await chrome.storage.session.remove(key);
  } catch (err) { console.warn("[Background] 下载通知未送达", err); }
}
chrome.downloads.onChanged.addListener(delta => {
  if (["complete", "interrupted"].includes(delta.state?.current)) {
    console.log(`[Background] 🔄 downloads.onChanged: ID=${delta.id}, state=${delta.state?.current}, error=${delta.error?.current || '无'}`);
    notifyDownload(delta.id, delta.state.current, delta.error?.current);
  }
});

// ===== WebSocket 中转（解决 Chrome「本地网络访问 / Local Network Access」拦截）=====
// 网页 (https://flow.google.com 等) 直接连接 ws://127.0.0.1 会被新版 Chrome 拦截：
//   net::ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS（开启 VPN / TUN 模式时尤为常见）。
// 插件后台拥有 host_permissions（ws://127.0.0.1/*、ws://localhost/*），由后台建立连接后通过 Port 转发给页面。
const FLOWCUE_WS_URL_RE = /^ws:\/\/(127\.0\.0\.1|localhost|\[::1\]):(18188|8000|8765)\/?$/;
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "flowcue-ws") return;
  if (!isTrustedExtensionSender(port.sender)) {
    try { port.disconnect(); } catch (_) {}
    return;
  }
  activeWsRelayCount += 1;
  let ws = null;
  let portAlive = true;
  let swWsKeepAlive = null;
  const clearWsKeepAlive = () => {
    if (swWsKeepAlive !== null) {
      clearInterval(swWsKeepAlive);
      swWsKeepAlive = null;
    }
  };
  const post = (msg) => {
    if (!portAlive) return;
    try { port.postMessage(msg); } catch (_) { portAlive = false; }
  };
  port.onDisconnect.addListener(() => {
    activeWsRelayCount = Math.max(0, activeWsRelayCount - 1);
    portAlive = false;
    clearWsKeepAlive();
    void chrome.runtime.lastError;
    try { if (ws && ws.readyState <= 1) ws.close(1000, "page-disconnected"); } catch (_) {}
    ws = null;
  });
  port.onMessage.addListener((m) => {
    if (!m || !m.op) return;
    if (m.op === "open") {
      if (ws) return;
      const url = String(m.url || "");
      if (!FLOWCUE_WS_URL_RE.test(url)) {
        post({ event: "close", code: 1008, reason: "url-not-allowed" });
        return;
      }
      try {
        ws = new WebSocket(url);
      } catch (e) {
        post({ event: "close", code: 1006, reason: String(e?.message || e) });
        return;
      }
      const sock = ws;
      let everOpened = false;
      let closedPosted = false;
      const postClose = (code, reason) => {
        if (closedPosted) return;
        closedPosted = true;
        clearWsKeepAlive();
        post({ event: "close", code: code || 1006, reason: reason || "", opened: everOpened });
        if (ws === sock) ws = null;
        try { if (portAlive) port.disconnect(); } catch (_) {}
        portAlive = false;
      };
      sock.onopen = () => {
        everOpened = true;
        post({ event: "open" });
        clearWsKeepAlive();
        swWsKeepAlive = setInterval(() => {
          if (!portAlive || ws !== sock || sock.readyState !== 1) {
            clearWsKeepAlive();
            return;
          }
          try { chrome.runtime.getPlatformInfo?.(() => void chrome.runtime.lastError); } catch (_) {}
          try { sock.send('{"type":"ping"}'); } catch (_) {}
        }, 18000);
      };
      sock.onmessage = (ev) => {
        const rawData = typeof ev.data === "string" ? ev.data : "";
        if (
          rawData &&
          (rawData.includes('"set_tab_zoom"') ||
            rawData.includes('"set_dock_layout"') ||
            rawData.includes('"navigate_tab"') ||
            rawData.includes('"close_browser"'))
        ) {
          try {
            const parsed = JSON.parse(rawData);
            const act = parsed && parsed.action;
            const tabId = port.sender?.tab?.id;
            const windowId = port.sender?.tab?.windowId;
            const reqId = String((parsed && parsed.request_id) || "");

            if (act === "set_tab_zoom" || act === "set_dock_layout") {
              const zoomVal = parsed.params?.zoom ?? parsed.zoom ?? 0.5;
              const dockedVal = typeof parsed.params?.docked === "boolean" ? parsed.params.docked : true;
              const rectDip = parsed.params?.rect_dip || parsed.rect_dip || null;
              const slotIndex = parsed.params?.slot_index ?? parsed.slot_index ?? null;
              const sendAck = (res, ackReqId = "") => {
                try {
                  if (sock.readyState === 1 && res) {
                    sock.send(JSON.stringify({
                      action: "set_tab_zoom_response",
                      request_id: ackReqId,
                      success: !!res.ok,
                      zoom_ok: !!res.zoom_ok,
                      bounds_ok: !!res.bounds_ok,
                      zoom: res.zoom,
                      actual_zoom: res.actual_zoom,
                      bounds: res.bounds || null,
                      window_id: res.window_id ?? windowId ?? null,
                      slot_index: res.slot_index ?? slotIndex,
                      error: res.error || "",
                    }));
                  }
                } catch (_) {}
              };
              enforceDockLayout(tabId, windowId, {
                zoom: zoomVal,
                rectDip,
                docked: dockedVal,
                slotIndex,
                scheduleRetries: true,
                notifyFn: (retryRes) => sendAck(retryRes, ""),
              }).then((res) => sendAck(res, reqId));
              return;
            }

            if (act === "navigate_tab") {
              const targetUrl = String(parsed.params?.url || parsed.url || "").trim();
              if (tabId == null || !isAllowedNavigateUrl(targetUrl)) {
                try {
                  if (sock.readyState === 1) {
                    sock.send(JSON.stringify({
                      action: "navigate_tab_response",
                      request_id: reqId,
                      success: false,
                      error: "目标链接不在受信任域名白名单内",
                    }));
                  }
                } catch (_) {}
                return;
              }
              chrome.tabs.update(tabId, { url: targetUrl }, () => {
                const err = chrome.runtime.lastError;
                try {
                  if (sock.readyState === 1) {
                    sock.send(JSON.stringify({
                      action: "navigate_tab_response",
                      request_id: reqId,
                      success: !err,
                      url: targetUrl,
                      error: err ? err.message : "",
                    }));
                  }
                } catch (_) {}
              });
              return;
            }

            if (act === "close_browser") {
              dockedTabIds.delete(tabId);
              clearTabRetryTimers(tabId);
              dockedTabTargets.delete(tabId);
              try {
                if (sock.readyState === 1) {
                  sock.send(JSON.stringify({
                    action: "close_browser_response",
                    request_id: reqId,
                    success: true,
                    direct_bg: true,
                    window_id: windowId ?? null,
                  }));
                }
              } catch (_) {}
              closeSingleWindowReliably(windowId ?? null, tabId ?? null);
              return;
            }
          } catch (_) {}
        }
        post({ event: "message", data: rawData });
      };
      sock.onerror = () => {
        post({ event: "error" });
        // 个别环境连接失败时只触发 error、迟迟没有 close：主动补发 close，页面不必等 12 秒超时
        setTimeout(() => { if (sock.readyState !== 1) { try { sock.close(); } catch (_) {} postClose(1006, "connect-failed"); } }, 250);
      };
      sock.onclose = (ev) => postClose(ev.code, ev.reason);
    
    } else if (m.op === "send") {
      try {
        if (ws && ws.readyState === 1) {
          ws.send(String(m.data ?? ""));
        } else {
          console.warn(`[Background] ⚠️ WS 中转发送被跳过（连接未就绪 readyState=${ws ? ws.readyState : "null"}）`);
        }
      } catch (sendErr) {
        console.warn("[Background] ⚠️ WS 中转发送异常:", sendErr);
      }
    } else if (m.op === "close") {
      try { if (ws && ws.readyState <= 1) ws.close(1000, "client-close"); } catch (_) {}
    } else if (m.op === "keepalive") {
      try { chrome.runtime.getPlatformInfo?.(() => void chrome.runtime.lastError); } catch (_) {}
    }
  });
});

function isAllowedGptImageFetchUrl(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    if (u.protocol !== "https:") return false;
    const h = u.hostname.toLowerCase();
    return (
      h === "chatgpt.com" ||
      h.endsWith(".chatgpt.com") ||
      h === "oaiusercontent.com" ||
      h.endsWith(".oaiusercontent.com") ||
      h === "oaistatic.com" ||
      h.endsWith(".oaistatic.com") ||
      h === "openai.com" ||
      h.endsWith(".openai.com") ||
      /^(?:oai|dalle|openai|chatgpt)[a-z0-9-]*\.blob\.core\.windows\.net$/.test(h) ||
      h === "flow.google.com" ||
      h.endsWith(".flow.google.com") ||
      h === "flow-content.google" ||
      h.endsWith(".flow-content.google") ||
      h === "labs.google" ||
      h.endsWith(".labs.google") ||
      h.endsWith(".googleusercontent.com") ||
      h.endsWith(".usercontent.google.com") ||
      h === "storage.googleapis.com"
    );
  } catch (_) {
    return false;
  }
}

function sniffImageMimeFromBytes(bytes, headerMime = "") {
  if (!bytes || bytes.length < 12) return "";
  // PNG: 89 50 4E 47 0D 0A 1A 0A
  if (bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4E && bytes[3] === 0x47) return "image/png";
  // JPEG: FF D8 FF
  if (bytes[0] === 0xFF && bytes[1] === 0xD8 && bytes[2] === 0xFF) return "image/jpeg";
  // WEBP: RIFF....WEBP
  if (
    bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46 &&
    bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50
  ) return "image/webp";
  // GIF: GIF8
  if (bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x38) return "image/gif";
  // 排除 HTML / JSON / XML 错误页
  let i = 0;
  while (i < Math.min(64, bytes.length) && (bytes[i] === 32 || bytes[i] === 9 || bytes[i] === 10 || bytes[i] === 13)) i++;
  if (i < bytes.length && (bytes[i] === 60 || bytes[i] === 123)) return "";
  const hm = String(headerMime || "").split(";")[0].trim().toLowerCase();
  if (hm.startsWith("image/")) return hm;
  return "";
}

async function fetchRemoteImageAsDataUrl(rawUrl) {
  if (!isAllowedGptImageFetchUrl(rawUrl)) {
    return { ok: false, error: "不允许抓取非 ChatGPT / oaiusercontent 的 HTTPS 图片地址" };
  }
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ac ? setTimeout(() => { try { ac.abort(); } catch (_) {} }, 110000) : null;
  let resp;
  try {
    const isAzureBlob = /\.blob\.core\.windows\.net$/i.test(new URL(rawUrl).hostname);
    resp = await fetch(rawUrl, { credentials: isAzureBlob ? "omit" : "include", signal: ac ? ac.signal : undefined });
  } catch (e) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: e && e.name === "AbortError" ? "后台抓图超时 (110s)" : String(e?.message || e) };
  }
  if (resp.url && !isAllowedGptImageFetchUrl(resp.url)) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: "安全拦截：图片抓取重定向到非白名单域名" };
  }
  if (!resp.ok) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: `HTTP ${resp.status} ${resp.statusText || ""}`.trim() };
  }
  let buf;
  try {
    buf = await resp.arrayBuffer();
  } catch (e) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: e && e.name === "AbortError" ? "后台读图体超时 (110s)" : String(e?.message || e) };
  } finally {
    if (timer) clearTimeout(timer);
  }
  const bytes = new Uint8Array(buf);
  if (bytes.length < 100) {
    return { ok: false, error: `抓取图片字节过小 (${bytes.length} bytes)` };
  }
  const rawType = (resp.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  const mime = sniffImageMimeFromBytes(bytes, rawType);
  if (!mime) {
    return { ok: false, error: `抓取内容非有效图片格式 (content-type=${rawType || "unknown"}, size=${bytes.length})` };
  }
  // Chunked conversion avoids call-stack overflow on large PNGs
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  const b64 = btoa(binary);
  return { ok: true, dataUrl: `data:${mime};base64,${b64}`, mime, size: bytes.length };
}

function isAllowedFlowVideoFetchUrl(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    if (u.protocol !== "https:") return false;
    const h = u.hostname.toLowerCase();
    return (
      h === "flow-content.google" ||
      h === "flow.google.com" ||
      h.endsWith(".flow.google.com") ||
      h === "labs.google" ||
      h.endsWith(".labs.google") ||
      h === "docs.google.com" ||
      h === "gemini.google.com" ||
      h.endsWith(".gemini.google.com") ||
      h === "storage.googleapis.com" ||
      h.endsWith(".googlevideo.com") ||
      h.endsWith(".googleusercontent.com") ||
      h.endsWith(".usercontent.google.com") ||
      h === "muse.ai" ||
      h.endsWith(".muse.ai") ||
      h === "meta.ai" ||
      h.endsWith(".meta.ai") ||
      h.endsWith(".metaaivm.com") ||
      h.endsWith(".fbcdn.net")
    );
  } catch (_) {
    return false;
  }
}

function isAllowedLoopbackMediaBaseUrl(rawBase) {
  try {
    const u = new URL(String(rawBase || "").trim());
    return u.protocol === "http:" && u.hostname === "127.0.0.1" && Number(u.port) > 0;
  } catch (_) {
    return false;
  }
}

async function fetchDesktopLocalImageHttp(mediaHttpUrl, mediaToken, filePath) {
  if (!isAllowedLoopbackMediaBaseUrl(mediaHttpUrl) || !mediaToken) {
    return { ok: false, error: "桌面端二进制 HTTP 通道未就绪" };
  }
  const url = `${String(mediaHttpUrl).replace(/\/+$/, "")}/api/media/local_image?path=${encodeURIComponent(String(filePath || ""))}`;
  const resp = await fetch(url, {
    method: "GET",
    headers: { "X-FlowCue-Token": String(mediaToken) },
  });
  if (!resp.ok) {
    let errText = `HTTP ${resp.status}`;
    try {
      const j = await resp.json();
      if (j && j.error) errText = String(j.error);
    } catch (_) {}
    return { ok: false, error: errText };
  }
  const mime = (resp.headers.get("content-type") || "image/png").split(";")[0].trim() || "image/png";
  const buf = await resp.arrayBuffer();
  if (!buf || !buf.byteLength) return { ok: false, error: "读取到空图片数据" };
  const bytes = new Uint8Array(buf);
  const CHUNK = 0x8000;
  const parts = [];
  for (let i = 0; i < bytes.length; i += CHUNK) {
    parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK)));
  }
  const b64 = btoa(parts.join(""));
  const norm = String(filePath || "").replace(/\\/g, "/");
  const name = norm.substring(norm.lastIndexOf("/") + 1) || "image.png";
  return { ok: true, dataUrl: `data:${mime};base64,${b64}`, name, mime, size: buf.byteLength };
}

async function saveRemoteVideoToDesktopHttp(mediaHttpUrl, mediaToken, rawVideoUrl, targetPath, platform) {
  if (!isAllowedLoopbackMediaBaseUrl(mediaHttpUrl) || !mediaToken) {
    return { success: false, error: "桌面端二进制 HTTP 通道未就绪" };
  }
  if (!isAllowedFlowVideoFetchUrl(rawVideoUrl)) {
    return { success: false, error: "不允许抓取非白名单视频地址" };
  }
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ac ? setTimeout(() => { try { ac.abort(); } catch (_) {} }, 180000) : null;
  try {
    const dlResp = await fetch(rawVideoUrl, { credentials: "include", signal: ac ? ac.signal : undefined });
    if (dlResp.url && !isAllowedFlowVideoFetchUrl(dlResp.url)) {
      return { success: false, error: "安全拦截：视频抓取重定向到非白名单域名" };
    }
    if (!dlResp.ok) {
      return { success: false, error: `HTTP ${dlResp.status} ${dlResp.statusText || ""}`.trim() };
    }
    const buf = await dlResp.arrayBuffer();
    if (!buf || buf.byteLength < 10240) {
      return { success: false, error: `抓取的视频内容过小 (${buf ? buf.byteLength : 0} bytes)` };
    }
    const saveUrl = `${String(mediaHttpUrl).replace(/\/+$/, "")}/api/media/save_video?target_path=${encodeURIComponent(String(targetPath || ""))}&platform=${encodeURIComponent(String(platform || ""))}`;
    const upResp = await fetch(saveUrl, {
      method: "POST",
      headers: {
        "X-FlowCue-Token": String(mediaToken),
        "Content-Type": "application/octet-stream",
      },
      body: buf,
    });
    const j = await upResp.json().catch(() => ({}));
    if (!upResp.ok || !j.success) {
      return { success: false, error: j.error || `HTTP ${upResp.status}` };
    }
    return { success: true, saved_path: j.saved_path || targetPath, size: j.size || buf.byteLength };
  } catch (e) {
    return { success: false, error: String(e?.message || e) };
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function uploadVideoChunkHttp(mediaHttpUrl, mediaToken, phase, uploadId, targetPath, platform, dataBase64) {
  if (!isAllowedLoopbackMediaBaseUrl(mediaHttpUrl) || !mediaToken) {
    return { success: false, error: "桌面端二进制 HTTP 通道未就绪" };
  }
  const qp = new URLSearchParams();
  qp.set("phase", String(phase || ""));
  if (uploadId) qp.set("upload_id", String(uploadId));
  if (targetPath) qp.set("target_path", String(targetPath));
  if (platform) qp.set("platform", String(platform));
  const url = `${String(mediaHttpUrl).replace(/\/+$/, "")}/api/media/video_chunk?${qp.toString()}`;
  let body = undefined;
  const headers = { "X-FlowCue-Token": String(mediaToken) };
  if (String(phase || "").toLowerCase() === "chunk" && dataBase64) {
    const bin = atob(String(dataBase64));
    const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    body = u8;
    headers["Content-Type"] = "application/octet-stream";
  }
  const resp = await fetch(url, { method: "POST", headers, body });
  const j = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    return { success: false, error: j.error || `HTTP ${resp.status}`, upload_id: j.upload_id || uploadId || "" };
  }
  return j;
}

async function fetchFlowVideoAsBase64(rawUrl) {
  if (!isAllowedFlowVideoFetchUrl(rawUrl)) {
    return { ok: false, error: "不允许抓取非白名单视频地址" };
  }
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ac ? setTimeout(() => { try { ac.abort(); } catch (_) {} }, 180000) : null;
  let resp;
  try {
    resp = await fetch(rawUrl, { credentials: "include", signal: ac ? ac.signal : undefined });
  } catch (e) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: e && e.name === "AbortError" ? "后台拉取视频流超时 (180s)" : String(e?.message || e) };
  }
  if (resp.url && !isAllowedFlowVideoFetchUrl(resp.url)) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: "安全拦截：视频抓取重定向到非白名单域名" };
  }
  if (!resp.ok) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: `HTTP ${resp.status} ${resp.statusText || ""}`.trim() };
  }
  const ctype = (resp.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  if (ctype.startsWith("text/") || ctype === "application/xml" || ctype === "application/json") {
    if (timer) clearTimeout(timer);
    return { ok: false, error: `非视频响应类型 (${ctype})` };
  }
  let buf;
  try {
    buf = await resp.arrayBuffer();
  } catch (e) {
    return { ok: false, error: e && e.name === "AbortError" ? "后台读取视频体超时 (180s)" : String(e?.message || e) };
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!buf || buf.byteLength < 10240) {
    return { ok: false, error: `抓取的视频内容过小 (${buf ? buf.byteLength : 0} bytes)` };
  }
  if (buf.byteLength > 250 * 1024 * 1024) {
    return { ok: false, error: "视频体积超过 250MB 限制" };
  }
  const bytes = new Uint8Array(buf);
  // 排除 HTML/XML 错误页
  let firstNonWs = 0;
  while (firstNonWs < Math.min(64, bytes.length) && (bytes[firstNonWs] === 32 || bytes[firstNonWs] === 9 || bytes[firstNonWs] === 10 || bytes[firstNonWs] === 13)) {
    firstNonWs++;
  }
  if (firstNonWs < bytes.length && (bytes[firstNonWs] === 60 || bytes[firstNonWs] === 123)) {
    return { ok: false, error: "响应为网页或报错文本，非有效视频文件" };
  }
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return { ok: true, base64: btoa(binary), size: bytes.length, finalUrl: resp.url || rawUrl };
}

async function fetchGeminiAudioAsBase64(rawUrl) {
  if (!isAllowedFlowVideoFetchUrl(rawUrl)) {
    return { ok: false, error: "不允许抓取非 Google 白名单音频地址" };
  }
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ac ? setTimeout(() => { try { ac.abort(); } catch (_) {} }, 90000) : null;
  let resp;
  try {
    resp = await fetch(rawUrl, { credentials: "include", signal: ac ? ac.signal : undefined });
  } catch (e) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: e && e.name === "AbortError" ? "后台拉取音频流超时 (90s)" : String(e?.message || e) };
  }
  if (resp.url && !isAllowedFlowVideoFetchUrl(resp.url)) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: "安全拦截：音频抓取重定向到非白名单域名" };
  }
  if (!resp.ok) {
    if (timer) clearTimeout(timer);
    return { ok: false, error: `HTTP ${resp.status} ${resp.statusText || ""}`.trim() };
  }
  const ctype = (resp.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  if (ctype.startsWith("text/") || ctype === "application/xml" || ctype === "application/json") {
    if (timer) clearTimeout(timer);
    return { ok: false, error: `非音频响应类型 (${ctype})` };
  }
  let buf;
  try {
    buf = await resp.arrayBuffer();
  } catch (e) {
    return { ok: false, error: e && e.name === "AbortError" ? "后台读取音频体超时 (90s)" : String(e?.message || e) };
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!buf || buf.byteLength < 4096) {
    return { ok: false, error: `抓取的音频内容过小 (${buf ? buf.byteLength : 0} bytes)` };
  }
  if (buf.byteLength > 80 * 1024 * 1024) {
    return { ok: false, error: "音频体积超过 80MB 限制" };
  }
  const bytes = new Uint8Array(buf);
  let firstNonWs = 0;
  while (firstNonWs < Math.min(64, bytes.length) && (bytes[firstNonWs] === 32 || bytes[firstNonWs] === 9 || bytes[firstNonWs] === 10 || bytes[firstNonWs] === 13)) {
    firstNonWs++;
  }
  if (firstNonWs < bytes.length && (bytes[firstNonWs] === 60 || bytes[firstNonWs] === 123)) {
    return { ok: false, error: "响应为网页或报错文本，非有效音频文件" };
  }
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return { ok: true, base64: btoa(binary), size: bytes.length, mime: ctype || "audio/mpeg", finalUrl: resp.url || rawUrl };
}

// ===== 后台抗遮挡高精度时钟通道（解决窗口被遮挡后页面 setTimeout/setInterval/rAF 被限频至 1s~60s）=====
// 仅在插件执行上传或批量生成任务期间按需建连；任务结束立即断开，闲置时零占用。
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "flowcue-keepawake") return;
  if (!isTrustedExtensionSender(port.sender)) {
    try { port.disconnect(); } catch (_) {}
    return;
  }
  activeKeepAwakeCount += 1;
  let portAlive = true;
  const timers = new Map();
  const tabId = port.sender?.tab?.id;
  if (tabId != null) {
    try { chrome.tabs.update(tabId, { autoDiscardable: false }).catch(() => {}); } catch (_) {}
  }
  const post = (msg) => {
    if (!portAlive) return;
    try { port.postMessage(msg); } catch (_) { portAlive = false; }
  };
  // 由 Service Worker 自身每 18 秒发一次心跳，防止长任务等待期间 Service Worker 进入休眠
  const swHeartbeat = setInterval(() => {
    if (!portAlive) return;
    post({ op: "heartbeat", t: Date.now() });
  }, 18000);

  port.onDisconnect.addListener(() => {
    activeKeepAwakeCount = Math.max(0, activeKeepAwakeCount - 1);
    portAlive = false;
    void chrome.runtime.lastError;
    clearInterval(swHeartbeat);
    for (const handle of timers.values()) clearTimeout(handle);
    timers.clear();
  });

  port.onMessage.addListener((m) => {
    if (!m || !m.op || !portAlive) return;
    if (m.op === "set") {
      const id = m.id;
      if (id == null) return;
      const ms = Math.max(0, Math.min(60000, Math.round(Number(m.ms) || 0)));
      const prev = timers.get(id);
      if (prev != null) clearTimeout(prev);
      const handle = setTimeout(() => {
        timers.delete(id);
        post({ op: "fire", id });
      }, ms);
      timers.set(id, handle);
    } else if (m.op === "clear") {
      const id = m.id;
      const prev = timers.get(id);
      if (prev != null) {
        clearTimeout(prev);
        timers.delete(id);
      }
    } else if (m.op === "ping") {
      post({ op: "pong", t: Date.now() });
    }
  });
});
