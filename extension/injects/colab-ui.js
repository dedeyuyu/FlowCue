// injects/colab-ui.js - Google Colab Compute Bridge for FlowCue (MiniMax-H3 GPU Pool)
// Runs in MAIN world on https://colab.research.google.com/* alongside flow-proxy.js

(function () {
  "use strict";
  if (typeof window === "undefined") return;
  if (window.top && window.top !== window) return;

  const host = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
  if (!(host === "colab.research.google.com" || host.endsWith(".colab.research.google.com"))) return;

  const COLAB_SCRIPT_VERSION = "1.1.0";
  const LOG_PREFIX = `[FlowCue-Colab v${COLAB_SCRIPT_VERSION}]`;
  const log = (...args) => { try { console.log(LOG_PREFIX, ...args); } catch (_) {} };
  const warn = (...args) => { try { console.warn(LOG_PREFIX, ...args); } catch (_) {} };

  // Capture #fc_pid=... immediately at document_start before Colab SPA strips the hash
  function extractLaunchPidFromUrl(rawUrl) {
    try {
      const m = String(rawUrl || "").match(/[#&?]fc_pid=([A-Za-z0-9_-]{4,64})/);
      return m ? m[1] : "";
    } catch (_) {
      return "";
    }
  }
  const launchProfileId = extractLaunchPidFromUrl(typeof location !== "undefined" ? location.href : "");

  const extensionCallbacks = new Map();
  const ackedCallbacks = new Set();
  const NON_RETRYABLE = new Set(["closeBrowser", "focusMyTab", "keepTabAwake", "nativeClick", "nativeKeyPress"]);

  function delay(ms) {
    if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(ms);
    }
    return new Promise((r) => setTimeout(r, ms));
  }

  function setKeepAwake(on) {
    try {
      if (typeof window.__flowSetKeepAwake === "function") {
        window.__flowSetKeepAwake(!!on);
      }
    } catch (_) {}
  }

  function sendToExtension(action, data) {
    return new Promise((resolve) => {
      const callbackId = "cb_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
      let settled = false;
      let tRetry = null;
      let tTimeout = null;
      const finish = (resp) => {
        if (settled) return;
        settled = true;
        extensionCallbacks.delete(callbackId);
        ackedCallbacks.delete(callbackId);
        if (tRetry) clearTimeout(tRetry);
        if (tTimeout) clearTimeout(tTimeout);
        resolve(resp);
      };
      extensionCallbacks.set(callbackId, finish);
      const post = () => {
        if (!extensionCallbacks.has(callbackId)) return;
        try {
          const origin = (location && location.origin && location.origin !== "null") ? location.origin : "*";
          window.postMessage({ sender: "flow-main", callbackId, payload: { action, ...(data || {}) } }, origin);
        } catch (err) {
          finish({ error: String(err?.message || err) });
        }
      };
      post();
      if (!NON_RETRYABLE.has(action)) {
        tRetry = setTimeout(() => {
          if (extensionCallbacks.has(callbackId) && !ackedCallbacks.has(callbackId)) post();
        }, 900);
      }
      tTimeout = setTimeout(() => finish({ error: "Extension timeout: " + action }), 15000);
    });
  }

  // Track cross-origin output iframe postMessage signals from deploy script
  let lastOutputReadySignal = null;
  let lastOutputErrorSignal = null;
  function isValidTryCloudflareUrl(u) {
    try {
      const parsed = new URL(String(u || "").trim());
      return parsed.protocol === "https:" && (
        parsed.hostname.endsWith(".trycloudflare.com") ||
        parsed.hostname === "127.0.0.1" ||
        parsed.hostname === "localhost"
      );
    } catch (_) {
      return false;
    }
  }

  function isTrustedColabOutputOrigin(origin) {
    const o = String(origin || "").trim().toLowerCase();
    if (!o || o === "null" || o === "https://colab.research.google.com") return true;
    return /^https:\/\/[a-z0-9.-]+\.googleusercontent\.com$/.test(o);
  }

  window.addEventListener("message", (ev) => {
    if (!ev || !ev.data || typeof ev.data !== "object") return;
    if (ev.source === window) {
      if (ev.data.sender === "flow-isolated-ack" && ev.data.callbackId) {
        ackedCallbacks.add(ev.data.callbackId);
        return;
      }
      if (ev.data.sender === "flow-isolated" && ev.data.callbackId) {
        const cb = extensionCallbacks.get(ev.data.callbackId);
        if (cb) cb(ev.data.response);
        return;
      }
    }
    // Cross-origin Colab output iframe bridge ready/error notifications
    if (ev.data.type === "flowcue_colab_ready") {
      if (!isTrustedColabOutputOrigin(ev.origin)) return;
      const bUrl = String(ev.data.bridge_url || "").trim().replace(/\/+$/, "");
      const bTok = String(ev.data.bridge_token || "").trim();
      if (isValidTryCloudflareUrl(bUrl) && bTok.length >= 8) {
        lastOutputReadySignal = {
          bridge_url: bUrl,
          bridge_token: bTok,
          profile: String(ev.data.profile || ""),
          gpu: String(ev.data.gpu || ""),
          ts: Date.now(),
        };
        log("✅ Captured FLOWCUE_COLAB_READY via output iframe postMessage:", bUrl);
      }
    } else if (ev.data.type === "flowcue_colab_error") {
      if (!isTrustedColabOutputOrigin(ev.origin)) return;
      const errTxt = String(ev.data.error || "").trim();
      if (errTxt) {
        lastOutputErrorSignal = {
          error: errTxt,
          bridge_token: String(ev.data.bridge_token || "").trim(),
          ts: Date.now(),
        };
        warn("❌ Captured FLOWCUE_COLAB_ERROR via output iframe postMessage:", errTxt.slice(0, 300));
      }
    }
  });

  // ── WebSocket Relay via Background SW (same multi-port fallback as runninghub-ui.js) ──
  const WS_URLS = [
    "ws://127.0.0.1:18188",
    "ws://localhost:18188",
    "ws://[::1]:18188",
    "ws://127.0.0.1:8000",
    "ws://localhost:8000",
    "ws://127.0.0.1:8765",
  ];
  let clientId = "colab_" + Math.random().toString(36).slice(2, 10);
  let identity = { instance_id: "", instance_name: "", browser_session: "" };
  let socket = null;
  let connected = false;
  let reconnectTimer = null;
  let uiStatusEl = null;

  class RelayWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      this._closed = false;
      this._acked = false;
      this._id = "ws_colab_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
      this._postOrigin = (location && location.origin && location.origin !== "null") ? location.origin : "*";
      this._onMsg = (ev) => {
        if (!ev || ev.source !== window || !ev.data) return;
        const d = ev.data;
        if (d.sender !== "flow-isolated-ws" || d.id !== this._id) return;
        if (d.event === "ack") {
          this._acked = true;
          if (d.error) this._fireClose(1006, d.error);
        } else if (d.event === "open") {
          if (this.readyState === 0) {
            this.readyState = 1;
            if (typeof this.onopen === "function") this.onopen({});
          }
        } else if (d.event === "message") {
          if (this.readyState === 1 && typeof this.onmessage === "function") {
            this.onmessage({ data: d.data });
          }
        } else if (d.event === "close") {
          this._fireClose(d.code || 1006, d.reason || "");
        }
      };
      window.addEventListener("message", this._onMsg);
      window.postMessage({ sender: "flow-main-ws", id: this._id, op: "open", url }, this._postOrigin);
      setTimeout(() => { if (!this._acked) this._fireClose(1006, "relay-no-ack"); }, 1800);
      setTimeout(() => { if (this.readyState === 0) this._fireClose(1006, "relay-timeout"); }, 5500);
    }
    _fireClose(code, reason) {
      if (this._closed) return;
      this._closed = true;
      this.readyState = 3;
      window.removeEventListener("message", this._onMsg);
      if (typeof this.onclose === "function") this.onclose({ code, reason });
    }
    send(data) {
      if (this.readyState === 1) {
        window.postMessage({ sender: "flow-main-ws", id: this._id, op: "send", data: String(data) }, this._postOrigin);
      }
    }
    close() {
      if (this._closed) return;
      try { window.postMessage({ sender: "flow-main-ws", id: this._id, op: "close" }, this._postOrigin); } catch (_) {}
      this._fireClose(1000, "client-close");
    }
  }

  function cleanColabUrl() {
    try {
      const raw = String(location.href || "");
      return raw.split("?")[0].replace(/#fc_pid=[A-Za-z0-9_-]+/g, "").replace(/&fc_pid=[A-Za-z0-9_-]+/g, "");
    } catch (_) {
      return "";
    }
  }

  function readColabEmail() {
    try {
      const btn = document.querySelector('a[aria-label*="@"], button[aria-label*="@"], [data-email]');
      const raw = btn ? (btn.getAttribute("data-email") || btn.getAttribute("aria-label") || "") : "";
      const m = raw.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
      return m ? m[0].toLowerCase() : "";
    } catch (_) {
      return "";
    }
  }

  function sendWs(obj) {
    if (!socket || socket.readyState !== 1) return;
    socket.send(JSON.stringify({
      platform: "colab",
      instance_id: identity.instance_id,
      instance_name: identity.instance_name,
      browser_session: identity.browser_session,
      ...(launchProfileId ? { launch_profile_id: launchProfileId } : {}),
      ...obj,
    }));
  }

  function isTransientCreateRedirectPage() {
    try {
      const path = String(location.pathname || "/");
      const hash = String(location.hash || "");
      return (path === "/" || path === "") && /create=true/i.test(hash);
    } catch (_) {
      return false;
    }
  }

  let _readyWatchTimer = null;
  function sendOnline(forceReady) {
    const isTransient = !forceReady && isTransientCreateRedirectPage();
    sendWs({
      type: "online",
      platform: "colab",
      mode: "colab",
      client_id: clientId,
      email: readColabEmail(),
      url: cleanColabUrl(),
      page_ready: !isTransient,
    });
    if (isTransient && !_readyWatchTimer) {
      const startedAt = Date.now();
      _readyWatchTimer = setInterval(() => {
        if (!connected) {
          clearInterval(_readyWatchTimer);
          _readyWatchTimer = null;
          return;
        }
        const hasNotebook = !isTransientCreateRedirectPage() ||
          Boolean(document.querySelector("#runtime-menu-button, .monaco-editor"));
        if (hasNotebook || (Date.now() - startedAt > 7000)) {
          clearInterval(_readyWatchTimer);
          _readyWatchTimer = null;
          sendOnline(true);
        }
      }, 500);
    }
  }

  // ── Shadow-DOM-Aware & Closure-Aware Colab DOM Automation Helpers ──
  function deepQueryAll(selector, root = document, maxDepth = 6) {
    const out = [];
    const seen = new Set();
    const visitedRoots = new Set();
    const visit = (node, depth) => {
      if (!node || depth > maxDepth || visitedRoots.has(node)) return;
      visitedRoots.add(node);
      if (node.shadowRoot) visit(node.shadowRoot, depth + 1);
      if (typeof node.querySelectorAll === "function") {
        try {
          for (const el of node.querySelectorAll(selector)) {
            if (!seen.has(el)) {
              seen.add(el);
              out.push(el);
            }
          }
        } catch (_) {}
        try {
          const all = node.querySelectorAll("*");
          for (const el of all) {
            if (el.shadowRoot) visit(el.shadowRoot, depth + 1);
            if (el.tagName === "IFRAME") {
              try {
                if (el.contentDocument) visit(el.contentDocument, depth + 1);
              } catch (_) {}
            }
          }
        } catch (_) {}
      }
    };
    visit(root, 0);
    return out;
  }

  function isElementVisible(el) {
    if (!el || el.isConnected === false) return false;
    try {
      const style = window.getComputedStyle ? getComputedStyle(el) : null;
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
      const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
      if (rect && rect.width <= 0 && rect.height <= 0) return false;
    } catch (_) {}
    return true;
  }

  function realClick(el) {
    if (!el) return false;
    try { if (typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "center", inline: "nearest" }); } catch (_) {}
    try { if (typeof el.focus === "function") el.focus(); } catch (_) {}
    let cx = 0, cy = 0;
    try {
      const r = el.getBoundingClientRect?.();
      if (r && r.width > 0 && r.height > 0) {
        cx = Math.round(r.left + r.width / 2);
        cy = Math.round(r.top + r.height / 2);
      }
    } catch (_) {}
    // Google Colab top menu uses Closure goog-menu-button which opens on mousedown+mouseup, not just .click()
    try {
      if (typeof PointerEvent !== "undefined") {
        el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
        el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0, buttons: 0 }));
      }
      el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
      el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0, buttons: 0 }));
    } catch (_) {}
    try {
      if (typeof el.click === "function") el.click();
      else el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0 }));
    } catch (_) {}
    return true;
  }

  function clickByText(selectors, patterns, root = document) {
    const els = deepQueryAll(selectors, root);
    for (const pat of patterns) {
      const re = pat instanceof RegExp ? pat : new RegExp(pat, "i");
      const visibleHits = els.filter((el) => {
        if (!isElementVisible(el)) return false;
        const txt = String(el.textContent || "").replace(/\s+/g, " ").trim();
        const aria = String(el.getAttribute?.("aria-label") || "").trim();
        return re.test(txt) || re.test(aria);
      });
      if (visibleHits.length > 0) {
        // Prefer the most specific (leaf-most / smallest text) matching element
        visibleHits.sort((a, b) => (a.textContent || "").length - (b.textContent || "").length);
        realClick(visibleHits[0]);
        return visibleHits[0];
      }
    }
    return null;
  }

  async function waitForColabNotebookReady(maxWaitMs = 25000) {
    const t0 = Date.now();
    while (Date.now() - t0 < maxWaitMs) {
      const hasMenu = !!(
        document.querySelector("#runtime-menu-button, #top-toolbar, div[role='menubar'], colab-toolbar-button") ||
        deepQueryAll("#runtime-menu-button, colab-add-code-cell-button, colab-run-button").length > 0
      );
      const hasCellsOrEditor = !!(
        (window.monaco && window.monaco.editor && typeof window.monaco.editor.getModels === "function" && window.monaco.editor.getModels().length > 0) ||
        document.querySelector(".codecell-input-output, .cell.code, .monaco-editor") ||
        deepQueryAll("colab-run-button, colab-add-code-cell-button").length > 0
      );
      if (hasMenu && hasCellsOrEditor) return true;
      if (hasMenu && Date.now() - t0 > 6000) return true;
      await delay(500);
    }
    return false;
  }

  async function openRuntimeMenu() {
    const direct = document.querySelector("#runtime-menu-button") ||
      deepQueryAll('#runtime-menu-button, [id*="runtime-menu"], div[role="menubar"] [role="menuitem"], div[role="menubar"] div.goog-menu-button, div[role="menubar"] button')
        .find((el) => isElementVisible(el) && /^(Runtime|代码执行程序|執行階段)$/i.test(String(el.textContent || el.getAttribute?.("aria-label") || "").trim()));
    if (direct) {
      realClick(direct);
      return direct;
    }
    return clickByText('div[role="menubar"] div, button, [role="menuitem"]', [/^Runtime$/i, /^代码执行程序$/, /^執行階段$/]);
  }

  async function selectGpuRuntime(gpuName) {
    const targetGpu = String(gpuName || "A100").toUpperCase();
    await waitForColabNotebookReady(20000);

    const runtimeBtn = await openRuntimeMenu();
    if (runtimeBtn) await delay(600);
    const changeItem = clickByText(
      '[role="menuitem"], .goog-menuitem, paper-item, mwc-menu-item, md-menu-item, button',
      [/Change runtime type/i, /更改运行时类型/, /變更執行階段類型/]
    );
    if (!changeItem) {
      // Retry opening runtime menu once
      await openRuntimeMenu();
      await delay(600);
      clickByText(
        '[role="menuitem"], .goog-menuitem, paper-item, mwc-menu-item, md-menu-item, button',
        [/Change runtime type/i, /更改运行时类型/, /變更執行階段類型/]
      );
    }
    await delay(900);

    let dialog = null;
    for (let i = 0; i < 6; i++) {
      dialog = deepQueryAll('md-dialog[open], mwc-dialog[open], [role="dialog"], paper-dialog, colab-dialog').find(isElementVisible) || null;
      if (dialog) break;
      await delay(300);
    }
    if (!dialog) {
      return { ok: false, warning: "未找到运行时设置弹窗（可能未打开 Notebook 或菜单未展开）" };
    }

    const GPU_MATCHERS = {
      G4: [/\bG4\b/i, /RTX\s*PRO\s*6000/i, /G4\s*GPU/i],
      H100: [/\bH100\b/i],
      A100: [/\bA100\b/i],
      L4: [/\bL4\b/i],
      T4: [/\bT4\b/i],
    };
    const matchPatterns = GPU_MATCHERS[targetGpu] || [new RegExp(targetGpu.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i")];

    let matchedGpu = false;
    const items = deepQueryAll('label, [role="radio"], md-radio, mwc-radio, option, button, input[type="radio"]', dialog);
    for (const it of items) {
      const txt = String(it.textContent || it.getAttribute?.("aria-label") || it.value || "");
      if (matchPatterns.some((re) => re.test(txt))) {
        realClick(it);
        matchedGpu = true;
        await delay(350);
        break;
      }
    }
    if (!matchedGpu) {
      for (const it of items) {
        const txt = String(it.textContent || it.getAttribute?.("aria-label") || "").trim().toUpperCase();
        if (txt === "GPU" || /\b(G4|H100|A100|L4|T4)\b/.test(txt)) {
          if (matchPatterns.some((re) => re.test(txt)) || targetGpu === "GPU") {
            realClick(it);
            matchedGpu = true;
            await delay(250);
            break;
          }
        }
      }
    }

    const saveBtn = deepQueryAll("button, md-filled-button, md-text-button, mwc-button", dialog).find((b) =>
      isElementVisible(b) && /^(Save|保存|儲存|OK|确定)$/i.test(String(b.textContent || b.getAttribute?.("aria-label") || "").trim())
    );
    let saved = false;
    if (saveBtn && !saveBtn.disabled && saveBtn.getAttribute?.("aria-disabled") !== "true") {
      realClick(saveBtn);
      saved = true;
      await delay(600);
      // Confirm runtime reset modal if Colab warns changing GPU resets runtime
      clickByText('md-dialog button, md-filled-button, md-text-button, [role="dialog"] button', [/^(OK|Confirm|Continue|Yes|确定|确认|继续|是)$/i]);
    } else {
      // Save disabled usually means the target GPU is already selected -> close dialog cleanly
      const cancelBtn = deepQueryAll("button, md-text-button, mwc-button", dialog).find((b) =>
        isElementVisible(b) && /^(Cancel|Close|取消|关闭|關閉)$/i.test(String(b.textContent || b.getAttribute?.("aria-label") || "").trim())
      );
      if (cancelBtn) realClick(cancelBtn);
      else document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
    }
    await delay(500);
    return {
      ok: true,
      gpu: targetGpu,
      matched: matchedGpu,
      saved,
      note: saved ? `已切换至 ${targetGpu}` : (matchedGpu ? `${targetGpu} 已是当前运行时` : `未在弹窗找到 ${targetGpu} 选项，保留当前运行时`),
    };
  }

  function collectNotebookModelOutputs() {
    const texts = [];
    try {
      const nb = window.colab?.global?.notebook || window.colab?.notebook;
      const cells = nb?.model?.cells || nb?.cells || [];
      if (Array.isArray(cells)) {
        for (const c of cells) {
          const outs = c?.outputs || c?.model?.outputs || [];
          if (!Array.isArray(outs)) continue;
          for (const o of outs) {
            if (typeof o?.text === "string") texts.push(o.text);
            else if (Array.isArray(o?.text)) texts.push(o.text.join(""));
            if (o?.data && typeof o.data["text/plain"] === "string") texts.push(o.data["text/plain"]);
            if (Array.isArray(o?.traceback)) texts.push(o.traceback.join("\n"));
          }
        }
      }
    } catch (_) {}
    return texts;
  }

  function autoConfirmColabDialogs() {
    const dialogs = deepQueryAll('md-dialog[open], mwc-dialog[open], [role="dialog"], paper-dialog, colab-dialog').filter(isElementVisible);
    for (const dlg of dialogs) {
      const dlgText = String(dlg.textContent || "");
      // Skip "Change runtime type" or "Disconnect" dialogs
      if (/Hardware accelerator|硬件加速器|硬體加速器|Disconnect and delete|断开连接并删除/i.test(dlgText)) continue;
      const confirmBtn = deepQueryAll("button, md-filled-button, md-text-button, mwc-button", dlg).find((b) => {
        if (!isElementVisible(b) || b.disabled) return false;
        const lbl = String(b.textContent || b.getAttribute?.("aria-label") || "").trim();
        return /^(Run anyway|仍然运行|仍要執行|Continue|继续|繼續|Connect|连接|連線|OK|确定|確認|Yes|是)$/i.test(lbl);
      });
      if (confirmBtn) {
        log("Auto-confirming Colab dialog button:", (confirmBtn.textContent || "").trim());
        realClick(confirmBtn);
      }
    }
  }

  async function injectAndRunCodeCell(code, timeoutSec = 1200, expectedToken = "") {
    const scriptText = String(code || "");
    if (!scriptText.trim()) throw new Error("部署脚本为空");

    lastOutputReadySignal = null;
    lastOutputErrorSignal = null;
    setKeepAwake(true);

    try {
      await waitForColabNotebookReady(25000);

      // 1. Ensure we have an empty code cell (create a new code cell if existing models already have code)
      let injected = false;
      const getMonacoModels = () => {
        try {
          if (window.monaco && window.monaco.editor && typeof window.monaco.editor.getModels === "function") {
            return window.monaco.editor.getModels() || [];
          }
        } catch (_) {}
        return [];
      };

      let models = getMonacoModels();
      const lastModelHasCode = models.length > 0 && String(models[models.length - 1].getValue?.() || "").trim().length > 0;
      if (models.length === 0 || lastModelHasCode) {
        const beforeCnt = models.length;
        let clickedAdd = false;
        const toolbarAdd = document.querySelector("#toolbar-add-code");
        if (toolbarAdd && isElementVisible(toolbarAdd)) {
          realClick(toolbarAdd);
          clickedAdd = true;
        } else if (
          clickByText("button, colab-add-code-cell-button, colab-toolbar-button", [
            /^\+?\s*Code$/i,
            /^\+?\s*代码$/,
            /^\+?\s*程式碼$/,
            /Add code cell/i,
            /添加代码单元格/,
          ])
        ) {
          clickedAdd = true;
        }
        if (clickedAdd) {
          for (let w = 0; w < 10; w++) {
            await delay(300);
            models = getMonacoModels();
            if (models.length > beforeCnt) break;
          }
        }
      }

      // 2. Inject via Monaco editor API
      try {
        if (models.length > 0) {
          const targetModel = models[models.length - 1];
          targetModel.setValue(scriptText);
          injected = true;
          log(`Injected deploy script (${scriptText.length} chars) into Monaco cell #${models.length}`);
        }
      } catch (e) {
        warn("Monaco setValue failed, trying textarea fallback:", e);
      }

      // 3. Fallback: focus active code cell textarea and insert via execCommand / ClipboardEvent
      if (!injected) {
        const cellInput = deepQueryAll(".cell.focused textarea, .monaco-editor textarea, .codecell-input-output textarea").find(Boolean);
        if (cellInput) {
          cellInput.focus();
          try {
            if (document.execCommand("insertText", false, scriptText)) {
              injected = true;
            }
          } catch (_) {}
          if (!injected) {
            try {
              const dt = new DataTransfer();
              dt.setData("text/plain", scriptText);
              cellInput.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
              injected = true;
            } catch (_) {}
          }
        }
      }
      if (!injected) {
        throw new Error("无法将部署脚本写入 Colab 代码单元（请确认分身已登录 Google 并打开了一个 Colab Notebook）");
      }

      await delay(500);

      const startTs = Date.now();
      // 4. Execute the injected cell (focus last cell run button piercing Shadow DOM, fallback Ctrl+Enter / Runtime->Run all)
      const allRunBtns = deepQueryAll(
        ".cell.focused colab-run-button, colab-run-button, button[aria-label*='Run cell' i], button[aria-label*='运行单元格'], button[aria-label*='執行儲存格']"
      ).filter(isElementVisible);
      const runTarget = allRunBtns.length > 0 ? allRunBtns[allRunBtns.length - 1] : null;
      if (runTarget) {
        const innerBtn = (runTarget.shadowRoot && runTarget.shadowRoot.querySelector("button, #run-button, [role='button']")) ||
          runTarget.querySelector?.("button, #run-button, [role='button']") ||
          runTarget;
        realClick(innerBtn);
        log("Triggered Colab run button on cell");
      } else {
        const activeTextarea = deepQueryAll(".cell.focused textarea, .monaco-editor textarea").slice(-1)[0];
        if (activeTextarea) {
          activeTextarea.focus();
          activeTextarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, ctrlKey: true, bubbles: true, cancelable: true }));
          log("Triggered Ctrl+Enter on active code cell");
        } else {
          await openRuntimeMenu();
          await delay(400);
          clickByText('[role="menuitem"], .goog-menuitem', [/Run all/i, /全部运行/, /全部執行/]);
          log("Triggered Runtime -> Run all");
        }
      }

      // 5. Poll for FLOWCUE_COLAB_READY via:
      //    (a) Cross-origin output iframe postMessage (instant & immune to sandbox iframe!)
      //    (b) Colab JS notebook model outputs
      //    (c) Deep DOM + Shadow DOM + same-origin iframe scan
      const deadline = startTs + Math.max(60, Number(timeoutSec) || 1200) * 1000;
      const readyRe = /FLOWCUE_COLAB_READY\|BRIDGE_URL=(https?:\/\/[^|\s]+)\|BRIDGE_TOKEN=([^|\s]+)/i;
      const errMarkerRe = /FLOWCUE_COLAB_ERROR\|([^\n\r]+)/i;
      const expTok = String(expectedToken || "").trim();

      while (Date.now() < deadline) {
        autoConfirmColabDialogs();

        // (a) Check postMessage signal from output iframe
        if (lastOutputReadySignal && lastOutputReadySignal.ts >= startTs - 1000) {
          if (!expTok || lastOutputReadySignal.bridge_token === expTok) {
            return {
              ok: true,
              bridge_url: lastOutputReadySignal.bridge_url,
              bridge_token: lastOutputReadySignal.bridge_token,
              profile: lastOutputReadySignal.profile,
              gpu: lastOutputReadySignal.gpu,
              source: "output_postmessage",
            };
          }
        }
        if (lastOutputErrorSignal && lastOutputErrorSignal.ts >= startTs - 1000) {
          if (!expTok || !lastOutputErrorSignal.bridge_token || lastOutputErrorSignal.bridge_token === expTok) {
            throw new Error(`Colab 部署脚本报错: ${lastOutputErrorSignal.error}`);
          }
        }

        // (b) Check Colab JS notebook model outputs + (c) Deep DOM outputs
        const candidates = [
          ...collectNotebookModelOutputs(),
          ...deepQueryAll(".output_text, .output_area, colab-static-output-renderer, pre").map((el) => String(el.textContent || "")),
        ];
        for (let i = candidates.length - 1; i >= 0; i--) {
          const txt = candidates[i];
          if (!txt) continue;
          const m = txt.match(readyRe);
          if (m) {
            const bUrl = m[1].trim().replace(/\/+$/, "");
            const bTok = m[2].trim();
            if (!expTok || bTok === expTok) {
              return {
                ok: true,
                bridge_url: bUrl,
                bridge_token: bTok,
                output_text: txt.slice(-1500),
                source: "dom_output",
              };
            }
          }
          const em = txt.match(errMarkerRe);
          if (em) {
            throw new Error(`Colab 部署失败: ${em[1].trim()}`);
          }
          if (/Traceback \(most recent call last\)|RuntimeError:/i.test(txt) && /(ComfyUI|cf_bridge|cloudflared|huggingface_hub|nvidia-smi)/i.test(txt)) {
            throw new Error(txt.slice(-800));
          }
        }
        await delay(2000);
      }
      throw new Error("等待 Colab 部署输出超时（未捕获到 BRIDGE_URL，请检查 Colab 单元格输出是否有报错或需要人工确认）");
    } finally {
      setKeepAwake(false);
    }
  }

  async function disconnectAndDeleteRuntime() {
    const runtimeBtn = await openRuntimeMenu();
    if (runtimeBtn) await delay(500);
    const clicked = clickByText('[role="menuitem"], .goog-menuitem, paper-item, md-menu-item', [
      /Disconnect and delete runtime/i,
      /断开连接并删除运行时/,
      /中斷連線並刪除執行階段/,
      /Disconnect runtime/i,
    ]);
    await delay(600);
    clickByText('md-dialog button, md-filled-button, md-text-button, [role="dialog"] button', [/^(Yes|Confirm|OK|是|确定|确认|確定)$/i]);
    return { disconnected: !!clicked };
  }

  // ── RPC Dispatcher (compatible with BOTH standard {action, request_id, params} AND {type: "rpc_request", action, ...}) ──
  async function handleWsMessage(raw) {
    let msg = null;
    try { msg = JSON.parse(raw); } catch (_) { return; }
    if (!msg || typeof msg !== "object") return;

    const action = String(msg.action || msg.type || "");
    if (action === "server_hello") {
      updateStatusBadge(true);
      return;
    }
    if (action === "ping") {
      sendWs({ type: "pong" });
      return;
    }
    if (action === "pong") {
      return;
    }
    if (action === "reset_instance_id") {
      try {
        const r = await sendToExtension("resetInstanceId", {});
        if (r && r.instance_id) {
          identity.instance_id = r.instance_id;
          identity.instance_name = r.instance_name || identity.instance_name;
          identity.browser_session = r.browser_session || identity.browser_session;
          sendOnline();
        }
      } catch (_) {}
      return;
    }

    // Standard PluginServer.send_rpc_action sends { action, request_id, params } WITHOUT type="rpc_request"
    const isRpc = Boolean(msg.action) && (msg.type === undefined || msg.type === "rpc_request");
    if (!isRpc) return;

    const params = msg.params || {};
    const reqId = msg.request_id;
    const reply = (ok, data, error) => {
      sendWs({
        action: `${action}_response`,
        request_id: reqId,
        success: !!ok,
        client_id: clientId,
        url: cleanColabUrl(),
        email: readColabEmail(),
        ...(data ? { data } : {}),
        ...(error ? { error: String(error) } : {}),
      });
    };

    log(`RPC received: ${action} (req=${reqId || "-"})`);
    try {
      if (action === "get_points") {
        reply(true, { credits: 100, remaining_points: 100, email: readColabEmail(), platform: "colab" });
      } else if (action === "get_current_url") {
        reply(true, { url: cleanColabUrl(), email: readColabEmail(), platform: "colab" });
      } else if (action === "set_instance_name") {
        const r = await sendToExtension("setInstanceName", { name: String(params.name || "") });
        if (r && r.ok) identity.instance_name = String(params.name || "");
        updateStatusBadge(true);
        reply(true, { instance_name: identity.instance_name });
      } else if (action === "locate_browser") {
        const r = await sendToExtension("focusMyTab", { silent: !!params.silent });
        reply(true, { focused: !!(r && r.ok) });
      } else if (action === "close_browser") {
        await sendToExtension("closeBrowser", {});
        reply(true, { closed: true });
      } else if (action === "colab_select_gpu") {
        const res = await selectGpuRuntime(params.gpu || "A100");
        reply(true, res);
      } else if (action === "colab_deploy_and_run") {
        const res = await injectAndRunCodeCell(params.code || "", params.timeout_sec || 1200, params.expected_token || "");
        reply(true, res);
      } else if (action === "colab_keepalive_ping") {
        try { document.body && document.body.dispatchEvent(new MouseEvent("mousemove", { bubbles: true })); } catch (_) {}
        reply(true, { alive: true, ts: Date.now() });
      } else if (action === "colab_disconnect_runtime") {
        const res = await disconnectAndDeleteRuntime();
        reply(true, res);
      } else {
        reply(false, null, "Unsupported Colab action: " + action);
      }
    } catch (err) {
      warn(`RPC ${action} failed:`, err);
      reply(false, null, err?.message || String(err));
    }
  }

  // ── Minimal Floating Capsule UI ──
  function ensureStatusBadge() {
    if (uiStatusEl || !document.body) return;
    const box = document.createElement("div");
    box.id = "flowcue-colab-capsule";
    box.style.cssText =
      "position:fixed;bottom:14px;right:14px;z-index:999999;background:rgba(15,23,42,0.9);" +
      "color:#f8fafc;border:1px solid #f59e0b;border-radius:10px;padding:6px 10px;" +
      "font:12px/1.4 system-ui,sans-serif;display:flex;align-items:center;gap:8px;box-shadow:0 4px 12px rgba(0,0,0,0.3);";
    const lbl = document.createElement("span");
    lbl.textContent = "☁️ FlowCue Colab 未连接";
    const btnStop = document.createElement("button");
    btnStop.textContent = "⏹️ 断开释放算力";
    btnStop.style.cssText =
      "background:#dc2626;color:#fff;border:none;border-radius:6px;padding:3px 8px;cursor:pointer;font-size:11px;";
    btnStop.onclick = () => {
      disconnectAndDeleteRuntime().catch((e) => warn("Disconnect err:", e));
    };
    box.appendChild(lbl);
    box.appendChild(btnStop);
    document.body.appendChild(box);
    uiStatusEl = lbl;
  }

  function updateStatusBadge(isOk) {
    ensureStatusBadge();
    if (!uiStatusEl) return;
    uiStatusEl.textContent = isOk
      ? `☁️ FlowCue Colab 已连接 (${identity.instance_name || identity.instance_id || clientId})`
      : "☁️ FlowCue Colab 重连中...";
  }

  let connectingWs = false;
  async function connectWs(idx = 0) {
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    if (connectingWs || (socket && (socket.readyState === 0 || socket.readyState === 1))) return;
    connectingWs = true;
    try {
      const r = await sendToExtension("getInstanceInfo", {});
      if (r && r.instance_id) {
        identity = {
          instance_id: r.instance_id,
          instance_name: r.instance_name || "",
          browser_session: r.browser_session || "",
        };
      }
    } catch (_) {}

    if (socket && (socket.readyState === 0 || socket.readyState === 1)) {
      connectingWs = false;
      return;
    }
    const url = WS_URLS[idx % WS_URLS.length];
    let curSock;
    try {
      curSock = new RelayWebSocket(url);
      socket = curSock;
    } catch (e) {
      connectingWs = false;
      scheduleReconnect(idx + 1);
      return;
    }
    connectingWs = false;
    curSock.onopen = () => {
      if (socket !== curSock) return;
      connected = true;
      updateStatusBadge(true);
      sendOnline();
      log("WS connected:", url, launchProfileId ? `(fc_pid=${launchProfileId})` : "");
    };
    curSock.onmessage = (ev) => {
      if (socket !== curSock) return;
      handleWsMessage(ev.data);
    };
    curSock.onclose = () => {
      if (socket !== curSock) return;
      socket = null;
      connected = false;
      updateStatusBadge(false);
      scheduleReconnect(idx + 1);
    };
  }

  function scheduleReconnect(nextIdx) {
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(() => connectWs(nextIdx), 3000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { ensureStatusBadge(); connectWs(0); });
  } else {
    ensureStatusBadge();
    connectWs(0);
  }
})();
