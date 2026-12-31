(() => {
if (window.top !== window) return;
// content-isolated.js - 消息桥梁脚本，运行在 ISOLATED 独立世界
const TARGET_ORIGIN = (typeof location !== "undefined" && location && location.origin && location.origin !== "null")
  ? location.origin
  : "*";

// 向后台 Service Worker 发送消息，带有自动重试机制以解决 Service Worker 唤醒延迟/启动失败问题
let extensionContextInvalidated = false;
function notifyContextInvalidated(reason) {
  if (!extensionContextInvalidated) {
    extensionContextInvalidated = true;
    console.warn(`[FlowIsolated] ⚠️ 检测到扩展上下文已重载/失效 (${reason || "Extension context invalidated"})，已通知页面自动自愈刷新。`);
    try {
      window.postMessage({
        sender: "flow-isolated-invalidated",
        reason: String(reason || "extension-context-invalidated")
      }, TARGET_ORIGIN);
    } catch (_) {}
  }
}

function sendMessageToBackground(payload, maxRetries = 5, initialDelay = 500) {
  return new Promise((resolve) => {
    if (extensionContextInvalidated) {
      resolve({ error: "插件上下文失效，请刷新页面重新连接: Extension context invalidated." });
      return;
    }
    let attempt = 0;

    function execute() {
      attempt++;
      
      // 检查当前 context 是否已被销毁（例如扩展重装/重启后旧标签页的脚本）
      if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.sendMessage || !chrome.runtime.id) {
        notifyContextInvalidated("Orphaned Content Script");
        resolve({ error: "插件上下文已失效，请刷新页面重新连接: Extension context invalidated." });
        return;
      }

      try {
        chrome.runtime.sendMessage(payload, (response) => {
          // 检查是否有错误
          const lastError = chrome.runtime.lastError;
          
          if (lastError) {
            const errorMsg = lastError.message || "";
            if (errorMsg.includes("context invalidated") || errorMsg.includes("Extension context invalidated")) {
              notifyContextInvalidated(errorMsg);
              resolve({ error: "插件上下文失效，请刷新页面重新连接: " + errorMsg });
              return;
            }
            console.warn(`[FlowIsolated] 发送消息失败 (尝试 ${attempt}/${maxRetries}): ${errorMsg}`);

            // 对于原生拖放、自动下载等非幂等操作，若后台已收到消息但连接通道关闭（message port closed），绝不重试，避免重复上传或重复下载
            if ((payload?.action === "nativeFileDrag" || payload?.action === "download") && errorMsg.includes("message port closed")) {
              resolve({ ok: true, success: true, warning: errorMsg });
              return;
            }
            if (payload?.action === "nativeFileInputUpload" && errorMsg.includes("message port closed")) {
              resolve({ ok: false, portClosed: true, error: errorMsg });
              return;
            }

            // 如果还没达到最大重试次数，进行延迟重试
            if (attempt < maxRetries) {
              const nextDelay = initialDelay * Math.pow(2, attempt - 1); // 指数退避: 500ms, 1000ms, 2000ms, 4000ms...
              console.log(`[FlowIsolated] 将在 ${nextDelay}ms 后尝试重新发送消息...`);
              setTimeout(execute, nextDelay);
            } else {
              // 达到最大重试次数，返回错误
              resolve({ error: `连接后台失败 (重试 ${maxRetries} 次): ${errorMsg}` });
            }
          } else {
            // 成功获取响应
            resolve(response || { success: true });
          }
        });
      } catch (e) {
        const errorMsg = e.message || "";
        
        if (errorMsg.includes("context invalidated") || errorMsg.includes("Extension context invalidated")) {
          notifyContextInvalidated(errorMsg);
          resolve({ error: "插件上下文失效，请刷新页面重新连接: " + errorMsg });
          return;
        }
        console.error(`[FlowIsolated] sendMessage 捕获到异常 (尝试 ${attempt}/${maxRetries}):`, e);

        if (attempt < maxRetries) {
          const nextDelay = initialDelay * Math.pow(2, attempt - 1);
          setTimeout(execute, nextDelay);
        } else {
          resolve({ error: `发送消息异常: ${errorMsg}` });
        }
      }
    }

    execute();
  });
}

// 已处理的 callbackId 集合，防止主世界重发握手机制导致同一请求（如 nativeFileDrag）被执行两次
const handledCallbackIds = new Set();
const ALLOWED_BRIDGE_ACTIONS = new Set([
  "getBgVersion",
  "getInstanceInfo",
  "resetInstanceId",
  "setInstanceName",
  "focusMyTab",
  "ensureTabActiveSilent",
  "keepTabAwake",
  "setTabZoom",
  "setDockLayout",
  "navigateTab",
  "setActiveTask",
  "clearActiveTask",
  "download",
  "getDownloadStatus",
  "getStorage",
  "setStorage",
  "nativeFileDrag",
  "nativeFileInputUpload",
  "readLocalImage",
  "fetchDesktopLocalImage",
  "saveRemoteVideoToDesktopHttp",
  "uploadVideoChunkHttp",
  "fetchImageDataUrl",
  "fetchFlowVideoBase64",
  "fetchGeminiAudioBase64",
  "nativeClick",
  "nativeKeyPress",
  "nativeHover",
  "closeBrowser",
]);
function isSameOriginWindowEvent(event) {
  if (!event || event.source !== window) return false;
  if (TARGET_ORIGIN !== "*" && event.origin !== TARGET_ORIGIN) return false;
  return true;
}

// 1. 监听来自 MAIN 网页环境的 window.postMessage 消息
window.addEventListener("message", (event) => {
  // 安全校验：只处理当前 window、同源且指定 sender 为 "flow-main" 的消息
  if (!isSameOriginWindowEvent(event) || !event.data || event.data.sender !== "flow-main") {
    return;
  }

  const { callbackId, payload } = event.data;
  if (!payload || typeof payload.action !== "string" || !ALLOWED_BRIDGE_ACTIONS.has(payload.action)) {
    return;
  }
  if (callbackId) {
    // 立即通知主世界：桥接脚本已收到，取消 800ms / 2500ms 重发定时器
    window.postMessage({ sender: "flow-isolated-ack", callbackId }, TARGET_ORIGIN);
    if (handledCallbackIds.has(callbackId)) {
      console.warn(`[FlowIsolated] 忽略重复重发的请求: action=${payload?.action}, callbackId=${callbackId}`);
      return;
    }
    handledCallbackIds.add(callbackId);
    setTimeout(() => handledCallbackIds.delete(callbackId), 120000);
  }
  const isHighFreqAction = payload?.action === "getStorage" || payload?.action === "setStorage" || payload?.action === "getInstanceInfo" || payload?.action === "getBgVersion" || payload?.action === "readLocalImage" || payload?.action === "fetchDesktopLocalImage" || payload?.action === "saveRemoteVideoToDesktopHttp" || payload?.action === "uploadVideoChunkHttp" || payload?.action === "fetchImageDataUrl" || payload?.action === "fetchFlowVideoBase64" || payload?.action === "fetchGeminiAudioBase64";
  if (!isHighFreqAction) {
    console.log(`[FlowIsolated] 收到主页面 postMessage: action=${payload?.action}`);
  }

  // 2. 将消息使用重试机制透传给插件后台 Service Worker
  sendMessageToBackground(payload).then((safeResponse) => {
    if (!isHighFreqAction) {
      console.log(`[FlowIsolated] 收到后台响应并转发回主页面: action=${payload?.action}, response=`, safeResponse);
    } else if (safeResponse && safeResponse.error && !extensionContextInvalidated) {
      console.warn(`[FlowIsolated] 后台操作警告 (${payload?.action}): ${safeResponse.error}`);
    }
    // 3. 将后台返回的结果通过 postMessage 转发回 MAIN 网页环境
    window.postMessage({
      sender: "flow-isolated",
      callbackId: callbackId,
      response: safeResponse
    }, TARGET_ORIGIN);
  });
});

// 监听来自后台 Service Worker 的广播通知 (如下载完成事件)
chrome.runtime.onMessage.addListener((message) => {
  if (message && ["downloadCompleted", "downloadFailed"].includes(message.action)) {
    console.log(`[FlowIsolated] 收到后台广播并转发到主页面: event=${message.action}`, message);
    window.postMessage({
      sender: "flow-isolated-event",
      event: message.action,
      data: message
    }, TARGET_ORIGIN);
  }
});

console.log("%c[FlowIsolated] 消息桥梁脚本已成功注入当前页面！URL=" + location.href, "background: #3b82f6; color: white; padding: 2px 6px; border-radius: 4px; font-weight: bold;");

// ===== WebSocket 中转：MAIN 页面 ⇄ 后台 Service Worker ⇄ ws://127.0.0.1 桌面软件 =====
// 新版 Chrome 的「本地网络访问 (Local Network Access)」会拦截 https 网页直连本机回环地址
// (ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS)，开启 VPN 时尤为常见。改由插件后台建立连接即可绕开网页限制。
const WS_RELAY_URL_RE = /^ws:\/\/(127\.0\.0\.1|localhost|\[::1\]):(18188|8000|8765)\/?$/;
const wsRelayPorts = new Map();
function postWsEvent(id, msg) {
  window.postMessage({ sender: "flow-isolated-ws", id, ...msg }, TARGET_ORIGIN);
}
window.addEventListener("message", (event) => {
  if (!isSameOriginWindowEvent(event) || !event.data || event.data.sender !== "flow-main-ws") return;
  const { id, op } = event.data;
  if (!id || typeof id !== "string") return;

  if (op === "open") {
    const url = String(event.data.url || "");
    if (!WS_RELAY_URL_RE.test(url)) {
      postWsEvent(id, { event: "ack", error: "url-not-allowed" });
      postWsEvent(id, { event: "close", code: 1008, reason: "url-not-allowed" });
      return;
    }
    let port;
    try {
      if (extensionContextInvalidated || typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.connect) {
        throw new Error("Extension context invalidated.");
      }
      port = chrome.runtime.connect({ name: "flowcue-ws" });
    } catch (e) {
      notifyContextInvalidated(String(e?.message || e));
      postWsEvent(id, { event: "ack", error: String(e?.message || e) });
      postWsEvent(id, { event: "close", code: 1006, reason: "extension-context-invalidated: " + String(e?.message || e) });
      return;
    }
    const entry = { port, closed: false, keepAlive: null };
    wsRelayPorts.set(id, entry);
    postWsEvent(id, { event: "ack" });
    port.onMessage.addListener((m) => {
      if (!m || !m.event) return;
      if (m.event === "open" && !entry.keepAlive && !entry.closed) {
        // 仅在真实建连成功后再启动 20 秒保活，避免探测失败时创建无用定时器与唤醒 Service Worker
        entry.keepAlive = setInterval(() => {
          try { port.postMessage({ op: "keepalive" }); } catch (_) {}
        }, 20000);
      }
      postWsEvent(id, m);
      if (m.event === "close") cleanup(id, false);
    });
    port.onDisconnect.addListener(() => {
      // 把浏览器给出的真实原因带回页面（如旧版后台没有中转处理器时：Could not establish connection. Receiving end does not exist.）
      const lastErr = (chrome.runtime.lastError && chrome.runtime.lastError.message) || "";
      if (!entry.closed) postWsEvent(id, { event: "close", code: 1006, reason: "relay-disconnected" + (lastErr ? ": " + lastErr : "") });
      cleanup(id, false);
    });
    try { port.postMessage({ op: "open", url }); } catch (e) {
      postWsEvent(id, { event: "close", code: 1006, reason: String(e?.message || e) });
      cleanup(id, false);
    }
    return;
  }

  const entry = wsRelayPorts.get(id);
  if (!entry) return;
  if (op === "send") {
    try { entry.port.postMessage({ op: "send", data: String(event.data.data ?? "") }); } catch (_) {}
  } else if (op === "close") {
    try { entry.port.postMessage({ op: "close" }); } catch (_) {}
  }
});
function cleanup(id, disconnect) {
  const entry = wsRelayPorts.get(id);
  if (!entry) return;
  entry.closed = true;
  if (entry.keepAlive) clearInterval(entry.keepAlive);
  wsRelayPorts.delete(id);
  if (disconnect) { try { entry.port.disconnect(); } catch (_) {} }
}
window.addEventListener("pagehide", () => {
  for (const id of Array.from(wsRelayPorts.keys())) {
    postWsEvent(id, { event: "close", code: 1001, reason: "pagehide" });
    cleanup(id, true);
  }
});

// ===== 后台抗遮挡时钟桥接（MAIN 页面 ⇄ ISOLATED ⇄ 后台 Service Worker）=====
// 仅在任务运行/上传激活 (op === "enable") 时建立 Port，停用时立即断开，闲置零占用。
let keepAwakeEnabled = false;
let keepAwakePort = null;
let keepAwakeReconnectTimer = null;

function disconnectKeepAwakePort() {
  if (keepAwakeReconnectTimer) {
    clearTimeout(keepAwakeReconnectTimer);
    keepAwakeReconnectTimer = null;
  }
  if (keepAwakePort) {
    const p = keepAwakePort;
    keepAwakePort = null;
    try { p.disconnect(); } catch (_) {}
  }
}

function ensureKeepAwakePort() {
  if (!keepAwakeEnabled) return null;
  if (keepAwakePort) return keepAwakePort;
  if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.connect) return null;
  try {
    const port = chrome.runtime.connect({ name: "flowcue-keepawake" });
    keepAwakePort = port;
    port.onMessage.addListener((m) => {
      if (!m || !m.op) return;
      if (m.op === "fire") {
        window.postMessage({ sender: "flow-isolated-timer", op: "fire", id: m.id }, TARGET_ORIGIN);
      }
    });
    port.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      if (keepAwakePort === port) keepAwakePort = null;
      if (keepAwakeEnabled && !keepAwakeReconnectTimer) {
        keepAwakeReconnectTimer = setTimeout(() => {
          keepAwakeReconnectTimer = null;
          ensureKeepAwakePort();
        }, 1000);
      }
    });
    return port;
  } catch (_) {
    keepAwakePort = null;
    return null;
  }
}

window.addEventListener("message", (event) => {
  if (!isSameOriginWindowEvent(event) || !event.data || event.data.sender !== "flow-main-timer") return;
  const { op, id, ms } = event.data;
  if (op === "enable") {
    keepAwakeEnabled = true;
    ensureKeepAwakePort();
    return;
  }
  if (op === "disable") {
    keepAwakeEnabled = false;
    disconnectKeepAwakePort();
    return;
  }
  if (!keepAwakeEnabled) return;
  const port = ensureKeepAwakePort();
  if (!port) return;
  if (op === "set") {
    try { port.postMessage({ op: "set", id, ms }); } catch (_) {}
  } else if (op === "clear") {
    try { port.postMessage({ op: "clear", id }); } catch (_) {}
  }
});

window.addEventListener("pagehide", () => {
  keepAwakeEnabled = false;
  disconnectKeepAwakePort();
});

function _isCustomUiHost(hostname) {
  const h = String(hostname || "").toLowerCase();
  return (
    h === "runninghub.ai" ||
    h.endsWith(".runninghub.ai") ||
    h === "chatgpt.com" ||
    h.endsWith(".chatgpt.com") ||
    h === "colab.research.google.com" ||
    h.endsWith(".colab.research.google.com") ||
    h === "gemini.google.com" ||
    h.endsWith(".gemini.google.com") ||
    h === "pixverse.ai" ||
    h.endsWith(".pixverse.ai") ||
    h === "dola.com" ||
    h.endsWith(".dola.com") ||
    h === "muse.ai" ||
    h.endsWith(".muse.ai")
  );
}

// 4. 守护保底：若主世界 UI 脚本未能成功挂载悬浮按钮，由独立世界兜底注入
function ensureFabMounted() {
  if (typeof document === "undefined") return;
  const h = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
  if (_isCustomUiHost(h)) return;
  if (document.getElementById("flow-batch-fab")) return;
  
  const targetParent = document.body || document.documentElement;
  if (!targetParent) return;

  const fab = document.createElement("div");
  fab.id = "flow-batch-fab";
  fab.title = "打开批量生成助手";
  fab.style.cssText = "position: fixed !important; bottom: 120px !important; right: 24px !important; width: 56px !important; height: 56px !important; border-radius: 50% !important; background: linear-gradient(135deg, #8b5cf6, #3b82f6) !important; box-shadow: 0 8px 32px rgba(139, 92, 246, 0.6), inset 0 2px 4px rgba(255, 255, 255, 0.3) !important; display: flex !important; align-items: center !important; justify-content: center !important; cursor: pointer !important; z-index: 2147483630 !important; border: 2px solid rgba(255, 255, 255, 0.2) !important; box-sizing: border-box !important;";
  
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "28");
  svg.setAttribute("height", "28");
  svg.style.cssText = "width: 28px !important; height: 28px !important; fill: #ffffff !important; pointer-events: none !important;";
  
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", "M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z");
  path.setAttribute("fill", "#ffffff");
  
  svg.appendChild(path);
  fab.appendChild(svg);
  
  fab.addEventListener("click", () => {
    console.log("[FlowIsolated] 用户点击了 FAB 悬浮按钮，正在打开控制面板...");
    const overlay = document.getElementById("flow-batch-overlay");
    if (overlay) {
      overlay.style.cssText = "position: fixed !important; top: 0 !important; left: 0 !important; width: 100vw !important; height: 100vh !important; background: rgba(0, 0, 0, 0.75) !important; backdrop-filter: blur(12px) !important; z-index: 2147483640 !important; display: flex !important; align-items: center !important; justify-content: center !important; opacity: 1 !important; pointer-events: auto !important;";
      overlay.classList.add("active");
    }
    const panel = document.getElementById("flow-batch-panel");
    if (panel) {
      panel.style.cssText = "width: 92vw !important; height: 88vh !important; max-width: 1400px !important; background: #121216 !important; border: 1px solid rgba(255, 255, 255, 0.15) !important; border-radius: 20px !important; box-shadow: 0 24px 64px rgba(0, 0, 0, 0.8) !important; display: flex !important; flex-direction: column !important; color: #f3f4f6 !important; overflow: hidden !important; z-index: 2147483641 !important; pointer-events: auto !important;";
    }
    window.postMessage({ sender: "flow-isolated-open-panel" }, TARGET_ORIGIN);
  });

  targetParent.appendChild(fab);
  console.log("[FlowIsolated] 已通过独立世界成功兜底挂载 FAB 悬浮按钮！", fab);
}

const _rhHost = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
if (!_isCustomUiHost(_rhHost)) {
  setTimeout(ensureFabMounted, 500);
  setTimeout(ensureFabMounted, 1500);
  setTimeout(ensureFabMounted, 4000);
  setInterval(() => {
    if (typeof document !== "undefined" && !document.hidden) ensureFabMounted();
  }, 8000);
}


})();
