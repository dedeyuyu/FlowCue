(function (root) {
  "use strict";

  const isBrowser = typeof window !== "undefined" && typeof document !== "undefined";

  const EXT_VERSION = "2.1.72";
  const CLIENT_ID_KEY = "__flowcue_gemini_client_id";
  const LAUNCH_PID_KEY = "__flowcue_launch_pid";
  const GEMINI_HOME_URL = "https://gemini.google.com/app";
  const WS_ENDPOINTS = [
    "ws://127.0.0.1:18188",
    "ws://localhost:18188",
    "ws://[::1]:18188",
    "ws://127.0.0.1:8000",
    "ws://localhost:8000",
    "ws://[::1]:8000",
    "ws://127.0.0.1:8765",
    "ws://localhost:8765",
    "ws://[::1]:8765",
  ];
  const EMAIL_RE = /[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/i;
  const BADGE_PREFIX_RE = /^(?:📍\s*)?\[FC-[0-9A-Z]{4,8}(?:\s*·\s*[^\]]+)?\]\s*/i;

  function sleep(ms) {
    const d = Math.max(0, Number(ms) || 0);
    if (isBrowser && typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(d);
    }
    return new Promise((resolve) => setTimeout(resolve, d));
  }

  function gLog(...args) {
    try {
      console.log(`[FlowCue-GeminiMusic v${EXT_VERSION}]`, ...args);
    } catch (_) {}
  }

  function gWarn(...args) {
    try {
      console.warn(`[FlowCue-GeminiMusic v${EXT_VERSION}]`, ...args);
    } catch (_) {}
  }

  function normText(value) {
    return String(value || "")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  }

  function cleanCurrentUrl() {
    if (!isBrowser) return GEMINI_HOME_URL;
    try {
      const hash = String(window.location.hash || "");
      const cleaned = hash
        .replace(/([#&])fc_pid=[^&]+&?/, "$1")
        .replace(/[&#]+$/, "");
      return `${window.location.origin}${window.location.pathname}${window.location.search}${cleaned}`;
    } catch (_) {
      return String(window.location.href || GEMINI_HOME_URL);
    }
  }

  function getOrCreateClientId() {
    if (!isBrowser) return "gemini_node_client";
    try {
      const existing = sessionStorage.getItem(CLIENT_ID_KEY);
      if (existing) return existing;
      const cid = `gemini_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
      sessionStorage.setItem(CLIENT_ID_KEY, cid);
      return cid;
    } catch (_) {
      return `gemini_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
    }
  }

  function readAndStripLaunchPid() {
    if (!isBrowser) return "";
    try {
      const hash = String(window.location.hash || "");
      const m = hash.match(/[#&]fc_pid=([^&]+)/);
      if (m && m[1]) {
        const pid = decodeURIComponent(m[1]).trim();
        if (pid) {
          sessionStorage.setItem(LAUNCH_PID_KEY, pid);
        }
        const cleaned = hash
          .replace(/([#&])fc_pid=[^&]+&?/, "$1")
          .replace(/[&#]+$/, "");
        if (window.history && typeof window.history.replaceState === "function") {
          window.history.replaceState(
            null,
            "",
            window.location.pathname + window.location.search + cleaned
          );
        }
        return pid;
      }
      return String(sessionStorage.getItem(LAUNCH_PID_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function buildBridgeHelpers() {
    const callbacks = new Map();
    let seq = 0;

    if (isBrowser) {
      window.addEventListener("message", (event) => {
        if (event.source !== window) return;
        const data = event.data;
        if (!data || typeof data !== "object") return;
        if (data.sender === "flow-isolated-ack" && data.callbackId) {
          const entry = callbacks.get(data.callbackId);
          if (entry) entry.acked = true;
          return;
        }
        if (data.sender === "flow-isolated" && data.callbackId) {
          const entry = callbacks.get(data.callbackId);
          if (!entry) return;
          callbacks.delete(data.callbackId);
          clearTimeout(entry.timer);
          entry.resolve(data.response || { ok: false, error: "empty_response" });
        }
      });
    }

    function sendToExtension(action, payload = {}, timeoutMs = 45000) {
      if (!isBrowser) {
        return Promise.resolve({ ok: false, error: "not_in_browser" });
      }
      const callbackId = `gmb_${Date.now().toString(36)}_${++seq}`;
      return new Promise((resolve) => {
        const timer = setTimeout(() => {
          callbacks.delete(callbackId);
          resolve({ ok: false, error: `bridge_timeout:${action}` });
        }, timeoutMs);
        callbacks.set(callbackId, { resolve, timer, acked: false });
        try {
          window.postMessage(
            {
              sender: "flow-main",
              callbackId,
              payload: Object.assign({ action }, payload || {}),
            },
            window.location.origin
          );
        } catch (err) {
          callbacks.delete(callbackId);
          clearTimeout(timer);
          resolve({ ok: false, error: String(err && err.message ? err.message : err) });
        }
      });
    }

    return { sendToExtension };
  }

  function createRelayWebSocketClass() {
    const sockets = new Map();
    let seq = 0;

    if (isBrowser) {
      window.addEventListener("message", (event) => {
        if (event.source !== window) return;
        const data = event.data;
        if (!data || data.sender !== "flow-isolated-ws" || !data.id) return;
        const sock = sockets.get(data.id);
        if (!sock) return;

        switch (data.event) {
          case "open":
            sock.readyState = 1;
            if (typeof sock.onopen === "function") sock.onopen({ type: "open" });
            break;
          case "message":
            if (typeof sock.onmessage === "function") {
              sock.onmessage({ type: "message", data: data.data });
            }
            break;
          case "error":
            if (typeof sock.onerror === "function") {
              sock.onerror({ type: "error", message: data.message || "ws_error" });
            }
            break;
          case "close":
            sock.readyState = 3;
            sockets.delete(sock._id);
            if (typeof sock.onclose === "function") {
              sock.onclose({ type: "close", code: data.code || 1006, reason: data.reason || "" });
            }
            break;
          default:
            break;
        }
      });
    }

    return class RelayWebSocket {
      constructor(url) {
        this._id = `gmws_${Date.now().toString(36)}_${++seq}`;
        this.url = url;
        this.readyState = 0;
        this.onopen = null;
        this.onmessage = null;
        this.onerror = null;
        this.onclose = null;
        sockets.set(this._id, this);
        try {
          window.postMessage(
            { sender: "flow-main-ws", id: this._id, op: "open", url },
            window.location.origin
          );
        } catch (err) {
          this.readyState = 3;
          sockets.delete(this._id);
          setTimeout(() => {
            if (typeof this.onerror === "function") this.onerror({ type: "error", message: String(err) });
            if (typeof this.onclose === "function") this.onclose({ type: "close", code: 1006, reason: String(err) });
          }, 0);
        }
      }

      send(text) {
        if (this.readyState !== 1) return;
        window.postMessage(
          { sender: "flow-main-ws", id: this._id, op: "send", data: String(text) },
          window.location.origin
        );
      }

      close(code = 1000, reason = "") {
        if (this.readyState === 3) return;
        this.readyState = 3;
        sockets.delete(this._id);
        window.postMessage(
          { sender: "flow-main-ws", id: this._id, op: "close", code, reason },
          window.location.origin
        );
      }
    };
  }

  function isElementVisible(el) {
    if (!el || typeof el.getBoundingClientRect !== "function") return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function isButtonEnabled(el) {
    if (!el) return false;
    if (el.disabled) return false;
    if (el.getAttribute && el.getAttribute("aria-disabled") === "true") return false;
    return true;
  }

  function findFirstVisible(selectors, rootNode = document) {
    if (!rootNode || typeof rootNode.querySelectorAll !== "function") return null;
    for (const sel of selectors) {
      const nodes = rootNode.querySelectorAll(sel);
      for (const el of nodes) {
        if (isElementVisible(el)) return el;
      }
    }
    return null;
  }

  function findByTextAndIcon(selector, textPatterns, iconNames = [], rootNode = document) {
    if (!rootNode || typeof rootNode.querySelectorAll !== "function") return null;
    const nodes = Array.from(rootNode.querySelectorAll(selector));
    for (const el of nodes) {
      if (!isElementVisible(el)) continue;
      const aria = normText(el.getAttribute("aria-label"));
      const desc = normText(el.getAttribute("aria-description"));
      const title = normText(el.getAttribute("title"));
      const txt = normText(el.textContent);
      const combined = `${aria} ${desc} ${title} ${txt}`;
      const textMatch = textPatterns.some((pat) => {
        const np = normText(pat);
        return np && combined.includes(np);
      });
      if (textMatch) return el;

      if (iconNames.length > 0) {
        const icons = Array.from(
          el.querySelectorAll(
            'mat-icon[fonticon], mat-icon[data-mat-icon-name], mat-icon, span[aria-hidden="true"], [data-mat-icon-name]'
          )
        );
        for (const ic of icons) {
          const fi = normText(
            ic.getAttribute("fonticon") ||
              ic.getAttribute("data-mat-icon-name") ||
              ic.textContent
          );
          if (iconNames.some((n) => fi === normText(n))) return el;
        }
      }
    }
    return null;
  }

  function isInSidebar(el) {
    if (!el || typeof el.closest !== "function") return false;
    return Boolean(
      el.closest(
        'bard-sidenav, side-navigation-content, mat-sidenav, nav[aria-label], [data-test-id="side-nav"], #fc-gemini-root'
      )
    );
  }

  function findComposerEditor() {
    const candidates = [
      '[data-test-id="prompt-input"][contenteditable="true"]',
      'main form [role="textbox"][contenteditable="true"]',
      'rich-textarea div.ql-editor[contenteditable="true"]',
      'div.ql-editor[role="textbox"][contenteditable="true"]',
      'rich-textarea [contenteditable="true"]',
    ];
    for (const sel of candidates) {
      const nodes = document.querySelectorAll(sel);
      for (const el of nodes) {
        if (isElementVisible(el) && !isInSidebar(el)) return el;
      }
    }
    return null;
  }

  function getComposerScope() {
    const editor = findComposerEditor();
    if (editor) {
      const container = editor.closest(
        'form, input-area-v2, input-container, .input-area-container, .text-input-field, fieldset, [class*="input-area"]'
      );
      if (container && !isInSidebar(container)) return container;
      let cur = editor.parentElement;
      for (let i = 0; i < 6 && cur && cur !== document.body; i++) {
        if (!isInSidebar(cur) && cur.querySelectorAll("button").length >= 2) {
          return cur;
        }
        cur = cur.parentElement;
      }
    }
    const explicit = findFirstVisible([
      "main form",
      "input-area-v2",
      "input-container",
      ".input-area-container",
      ".text-input-field",
      "fieldset",
    ]);
    if (explicit && !isInSidebar(explicit)) return explicit;
    return null;
  }

  async function waitForCondition(fn, timeoutMs = 15000, intervalMs = 250, shouldAbort = null) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (typeof shouldAbort === "function" && shouldAbort()) return null;
      const val = fn();
      if (val) return val;
      await sleep(intervalMs);
    }
    return null;
  }

  async function smartClick(el, { allowNative = false, sendToExtension = null } = {}) {
    if (!el) return false;
    try {
      el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    } catch (_) {
      try { el.scrollIntoView(); } catch (__) {}
    }
    await sleep(60);

    const rect = typeof el.getBoundingClientRect === "function" ? el.getBoundingClientRect() : null;
    const cx = rect ? Math.round(rect.left + rect.width / 2) : 0;
    const cy = rect ? Math.round(rect.top + rect.height / 2) : 0;

    if (allowNative && typeof sendToExtension === "function" && cx > 0 && cy > 0) {
      try {
        const res = await sendToExtension("nativeClick", { x: cx, y: cy }, 8000);
        if (res && res.ok) return true;
      } catch (_) {}
    }

    try {
      const common = {
        bubbles: true,
        cancelable: true,
        composed: true,
        view: window,
        clientX: cx,
        clientY: cy,
        button: 0,
      };
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerdown", common));
      }
      el.dispatchEvent(new MouseEvent("mousedown", common));
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerup", common));
      }
      el.dispatchEvent(new MouseEvent("mouseup", common));
      el.click();
      return true;
    } catch (_) {
      try {
        el.click();
        return true;
      } catch (__) {
        return false;
      }
    }
  }

  function pressEscapeKey() {
    if (!isBrowser) return;
    try {
      const target = document.activeElement || document.body || document;
      target.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "Escape",
          code: "Escape",
          keyCode: 27,
          which: 27,
          bubbles: true,
          cancelable: true,
        })
      );
      target.dispatchEvent(
        new KeyboardEvent("keyup", {
          key: "Escape",
          code: "Escape",
          keyCode: 27,
          which: 27,
          bubbles: true,
          cancelable: true,
        })
      );
    } catch (_) {}
  }

  function dismissBlockingPopups() {
    if (!isBrowser) return false;
    const dialogs = Array.from(
      document.querySelectorAll('[role="dialog"], mat-dialog-container, div.cdk-overlay-pane mat-card, div.consent-banner')
    ).filter(isElementVisible);
    const dismissTexts = ["关闭", "知道了", "我知道了", "以后再说", "取消", "close", "got it", "dismiss", "not now", "no thanks"];
    let closed = false;
    for (const dlg of dialogs) {
      // 严禁误关含输入框的主对话区或音乐菜单
      if (dlg.querySelector("rich-textarea") || dlg.getAttribute("role") === "menu") continue;
      const btns = Array.from(dlg.querySelectorAll("button")).filter(isElementVisible);
      for (const b of btns) {
        const label = normText(`${b.getAttribute("aria-label") || ""} ${b.textContent || ""}`);
        if (dismissTexts.some((t) => label === normText(t) || label.includes(normText(t)))) {
          try { b.click(); closed = true; break; } catch (_) {}
        }
      }
    }
    return closed;
  }

  let _activeVideoHandlerRef = null;
  let _musicBusyRef = false;

  function setStatusBadge(text, state = "idle") {
    if (!isBrowser) return;
    const host = document.body || document.documentElement;
    if (!host) return;
    let badge = document.getElementById("__flowcue_gemini_badge");
    if (!badge) {
      badge = document.createElement("div");
      badge.id = "__flowcue_gemini_badge";
      Object.assign(badge.style, {
        position: "fixed",
        right: "14px",
        bottom: "14px",
        zIndex: "2147483640",
        padding: "6px 12px",
        borderRadius: "999px",
        fontSize: "12px",
        fontWeight: "600",
        fontFamily: "system-ui, -apple-system, sans-serif",
        boxShadow: "0 4px 14px rgba(0,0,0,0.22)",
        pointerEvents: "none",
        transition: "all 0.2s ease",
      });
      host.appendChild(badge);
    } else if (document.body && badge.parentNode !== document.body) {
      document.body.appendChild(badge);
    }
    if (_activeVideoHandlerRef && !_musicBusyRef && state !== "running" && state !== "error") {
      badge.style.display = "none";
      return;
    }
    badge.style.display = "block";
    const palette = {
      idle: { bg: "rgba(15, 23, 42, 0.85)", fg: "#e2e8f0" },
      connected: { bg: "rgba(6, 78, 59, 0.90)", fg: "#d1fae5" },
      running: { bg: "rgba(30, 64, 175, 0.92)", fg: "#dbeafe" },
      error: { bg: "rgba(153, 27, 27, 0.92)", fg: "#fee2e2" },
    }[state] || { bg: "rgba(15, 23, 42, 0.85)", fg: "#e2e8f0" };
    badge.style.background = palette.bg;
    badge.style.color = palette.fg;
    badge.textContent = text;
  }

  function showLocateBanner(label, seconds = 6) {
    if (!isBrowser) return;
    const host = document.body || document.documentElement;
    if (!host) return;
    const old = document.getElementById("__flowcue_gemini_locate_banner");
    if (old) old.remove();
    const banner = document.createElement("div");
    banner.id = "__flowcue_gemini_locate_banner";
    Object.assign(banner.style, {
      position: "fixed",
      top: "14px",
      left: "50%",
      transform: "translateX(-50%)",
      zIndex: "2147483645",
      padding: "10px 22px",
      borderRadius: "999px",
      background: "#DC2626",
      color: "#FFFFFF",
      fontSize: "14px",
      fontWeight: "700",
      fontFamily: "system-ui, -apple-system, sans-serif",
      boxShadow: "0 8px 28px rgba(220,38,38,0.45)",
      pointerEvents: "none",
    });
    banner.textContent = `📍 已定位 Gemini 配乐窗口: ${label}`;
    host.appendChild(banner);
    setTimeout(() => {
      try { banner.remove(); } catch (_) {}
    }, Math.max(1500, Number(seconds || 6) * 1000));
  }

  function extractAccountEmail() {
    if (!isBrowser) return "";
    const nodes = document.querySelectorAll(
      'a[aria-label*="@"], button[aria-label*="@"], [aria-label*="Google 账号"], [aria-label*="Google Account"]'
    );
    for (const el of nodes) {
      const aria = String(el.getAttribute("aria-label") || "");
      const m = aria.match(EMAIL_RE);
      if (m && m[0]) return m[0].toLowerCase();
      const title = String(el.getAttribute("title") || "");
      const m2 = title.match(EMAIL_RE);
      if (m2 && m2[0]) return m2[0].toLowerCase();
    }
    return "";
  }

  function isMusicModeSelected() {
    const deselectBtn = findFirstVisible([
      'button[jslog*="297655"]',
      'toolbox-drawer gem-button[data-test-id="deselect-drawer-item-gem-button"] button',
      'toolbox-drawer button[aria-label*="音乐"]',
      'toolbox-drawer button[aria-label*="Music" i]',
      'toolbox-drawer button[jslog*="297655"]',
      'input-area-v2 button[aria-label*="取消选择"][aria-label*="音乐"]',
      'input-area-v2 button[aria-label*="Deselect"][aria-label*="Music" i]',
    ]);
    if (deselectBtn && !isInSidebar(deselectBtn)) return true;
    const editor = findFirstVisible([
      '[data-test-id="prompt-input"][aria-label*="音乐"]',
      '[data-test-id="prompt-input"][aria-placeholder*="音乐"]',
      '[data-test-id="prompt-input"][aria-label*="music" i]',
      '[data-test-id="prompt-input"][aria-placeholder*="music" i]',
      'rich-textarea div.ql-editor[data-placeholder*="描述要创作的音乐"]',
      'rich-textarea div.ql-editor[data-placeholder*="描述你想创作的音乐"]',
      'rich-textarea div.ql-editor[data-placeholder*="Describe the music" i]',
      'rich-textarea div.ql-editor[data-placeholder*="music" i]',
    ]);
    if (editor && !isInSidebar(editor)) return true;
    const vocalChip = findFirstVisible([
      'input-companion-chip button[jslog*="339102"]',
      'input-companion button[jslog*="339102"]',
    ]);
    return Boolean(vocalChip && !isInSidebar(vocalChip));
  }

  function findPlusButton() {
    const scope = getComposerScope();
    const selectors = [
      'button[jslog*="300142"]',
      'button[aria-label*="打开输入菜单"]',
      'button[aria-label*="Open input menu" i]',
      'simplified-input-menu button[aria-label="上传和工具"]',
      'simplified-input-menu button[aria-label*="上传和工具"]',
      'simplified-input-menu button[aria-label*="Upload and tools" i]',
      'simplified-input-menu button[jslog*="300142"]',
      "simplified-input-menu button",
      'button[aria-label="上传和工具"]',
      'button[aria-label*="上传和工具"]',
      'button[aria-label*="Upload and tools" i]',
      'button[aria-label*="添加文件"]',
      'button[aria-label*="添加"]',
      'button[aria-label*="Add files" i]',
      'button[aria-label*="Add" i]',
      'button[aria-haspopup="menu"]:not([data-test-id="bard-mode-menu-button"]):not([jslog*="316870"]):not([jslog*="354351"]):not([jslog*="316871"])',
    ];

    if (scope) {
      const el =
        findFirstVisible(selectors, scope) ||
        findByTextAndIcon(
          "button",
          ["打开输入菜单", "Open input menu", "上传和工具", "Upload and tools", "添加", "Add"],
          ["plus", "add", "add_2"],
          scope
        );
      if (el && !isInSidebar(el)) return el;
    }

    // 仅允许匹配明确的 jslog / simplified-input-menu / 输入菜单 /「上传和工具」按钮，绝不全局搜 "plus" 以防误点侧栏「+ 新建笔记本」
    const strictGlobal = findFirstVisible([
      'button[jslog*="300142"]',
      'button[aria-label*="打开输入菜单"]',
      'button[aria-label*="Open input menu" i]',
      'simplified-input-menu button[aria-label="上传和工具"]',
      'simplified-input-menu button[aria-label*="上传和工具"]',
      'simplified-input-menu button[aria-label*="Upload and tools" i]',
      'simplified-input-menu button[jslog*="300142"]',
      "simplified-input-menu button",
      'button[aria-label="上传和工具"]',
      'button[aria-label*="Upload and tools" i]',
    ]);
    if (strictGlobal && !isInSidebar(strictGlobal)) return strictGlobal;
    return null;
  }

  function findToolsButton() {
    const scope = getComposerScope();
    const toolSelectors = [
      'toolbox-drawer button[aria-label*="工具"]',
      'toolbox-drawer button[aria-label*="Tools" i]',
      "toolbox-drawer button",
      'button[aria-label*="工具"]',
      'button[aria-label*="Tools" i]',
    ];
    if (scope) {
      const el =
        findFirstVisible(toolSelectors, scope) ||
        findByTextAndIcon("button", ["工具", "Tools"], ["tune", "build", "page_info", "handyman"], scope);
      if (el && !isInSidebar(el)) return el;
    }
    const drawerBtn = findFirstVisible([
      'toolbox-drawer button[aria-label*="工具"]',
      'toolbox-drawer button[aria-label*="Tools" i]',
      'toolbox-drawer button:not([data-test-id="deselect-drawer-item-gem-button"])',
    ]);
    if (drawerBtn && !isInSidebar(drawerBtn)) return drawerBtn;
    return null;
  }

  function probeGeminiPageState(isBusy = false) {
    if (!isBrowser) {
      return {
        logged_in: true,
        login_reason: "",
        email: "",
        composer_ready: false,
        page_ready: false,
        busy: Boolean(isBusy),
        url: GEMINI_HOME_URL,
      };
    }
    const href = String(window.location.href || "");
    const email = extractAccountEmail();
    const editor = findComposerEditor();
    const plusBtn = findPlusButton();
    const toolsBtn = findToolsButton();
    const musicSelected = isMusicModeSelected();
    const triggerBtn = plusBtn || toolsBtn;
    const composerReady = Boolean(editor && (musicSelected || (triggerBtn && isButtonEnabled(triggerBtn))));

    let loggedIn = true;
    let loginReason = "";
    if (/accounts\.google\.com/i.test(href)) {
      loggedIn = false;
      loginReason = "当前停留在 Google 登录页，请先登录账号";
    } else if (!editor) {
      const signInBtn = findByTextAndIcon(
        "a, button",
        ["登录", "Sign in", "Log in"],
        [],
        document
      );
      if (signInBtn && !email) {
        loggedIn = false;
        loginReason = "未检测到已登录的 Gemini 输入框，请先登录 Google 账号";
      }
    }

    return {
      logged_in: loggedIn,
      login_reason: loginReason,
      email,
      composer_ready: composerReady,
      page_ready: Boolean(loggedIn && composerReady && !isBusy),
      busy: Boolean(isBusy),
      url: cleanCurrentUrl(),
    };
  }

  async function waitForGeminiComposerReady(timeoutMs = 30000, shouldAbort = null) {
    dismissBlockingPopups();
    const readyEl = await waitForCondition(
      () => {
        if (isMusicModeSelected()) return true;
        const editor = findComposerEditor();
        const trigger = findPlusButton() || findToolsButton();
        if (editor && trigger && isButtonEnabled(trigger)) return trigger;
        return null;
      },
      timeoutMs,
      300,
      shouldAbort
    );
    if (!readyEl) return false;
    await sleep(600);
    return true;
  }

  function listVisibleMenuPanels() {
    return Array.from(
      document.querySelectorAll(
        'div[role="menu"], gem-menu[role="menu"], div.mat-mdc-menu-panel[role="menu"], div.cdk-overlay-pane [role="menu"], div.cdk-overlay-pane mat-menu'
      )
    ).filter((el) => isElementVisible(el) && !el.closest?.("#fc-gemini-root"));
  }

  function findMusicMenuItemInPanels() {
    const panels = listVisibleMenuPanels();
    const scopes = panels.length ? panels : [];
    const itemSelector =
      'gem-menu-item, div[role="menuitemcheckbox"], div[role="menuitem"], button[role="menuitem"], button[role="menuitemcheckbox"], [role="menuitem"], [role="menuitemcheckbox"], .mat-mdc-menu-item';
    const textPats = ["制作音乐", "创作音乐", "生成音乐", "Create music", "Generate music", "Music", "制作音轨"];
    const iconPats = ["music", "music_note", "library_music", "audio_spark", "queue_music"];

    for (const scope of scopes) {
      const hit =
        findFirstVisible(
          ['[jslog*="297655"]', 'gem-menu-item[jslog*="297655"]', 'button[jslog*="297655"]', '[data-test-id*="music" i]'],
          scope
        ) || findByTextAndIcon(itemSelector, textPats, iconPats, scope);
      if (hit) return hit;
    }
    return null;
  }

  function findToolsSubmenuItemInPanels() {
    const panels = listVisibleMenuPanels();
    const itemSelector =
      'gem-menu-item, div[role="menuitem"], div[role="menuitemcheckbox"], button[role="menuitem"], button[role="menuitemcheckbox"], [role="menuitem"], .mat-mdc-menu-item';
    for (const scope of panels) {
      const hit =
        findFirstVisible(['[jslog*="308513"]'], scope) ||
        findByTextAndIcon(itemSelector, ["更多工具", "工具", "More tools", "Tools"], ["tune", "build"], scope);
      if (hit) return hit;
    }
    return null;
  }

  function summarizeVisibleMenuItems() {
    const panels = listVisibleMenuPanels();
    const labels = [];
    for (const p of panels) {
      const items = p.querySelectorAll('gem-menu-item, [role="menuitem"], .mat-mdc-menu-item, button');
      for (const it of items) {
        if (!isElementVisible(it)) continue;
        const txt = String(it.textContent || "").replace(/\s+/g, " ").trim();
        if (txt && txt.length <= 40 && !labels.includes(txt)) {
          labels.push(txt);
        }
      }
    }
    return labels.slice(0, 12).join(" | ");
  }

  async function ensureMusicModeSelected({ sendToExtension = null, shouldAbort = null } = {}) {
    if (isMusicModeSelected()) return;

    dismissBlockingPopups();
    const ready = await waitForGeminiComposerReady(30000, shouldAbort);
    if (isMusicModeSelected()) return;
    if (!ready) {
      throw new Error("未找到 Gemini 底部 '+' 上传与工具按钮（页面可能仍在加载或未登录）");
    }

    let musicItem = null;
    let lastMenuSummary = "";
    const settleWaits = [2500, 3500, 4500, 5500];

    for (let attempt = 1; attempt <= 4; attempt++) {
      if (typeof shouldAbort === "function" && shouldAbort()) {
        throw new Error("任务已手动停止");
      }
      if (isMusicModeSelected()) return;

      dismissBlockingPopups();
      if (attempt >= 2) {
        pressEscapeKey();
        if (typeof sendToExtension === "function") {
          try { await sendToExtension("focusMyTab", { silent: true }, 4000); } catch (_) {}
        }
        await sleep(300);
      }

      const btn = findToolsButton() && attempt % 2 === 0 ? findToolsButton() : (findPlusButton() || findToolsButton());
      if (btn) {
        await smartClick(btn, {
          allowNative: attempt >= 3,
          sendToExtension,
        });
      }

      musicItem = await waitForCondition(findMusicMenuItemInPanels, 3200, 150, shouldAbort);
      if (musicItem) break;
      if (isMusicModeSelected()) return;

      // 检查是否存在「工具 / Tools」子菜单项
      const toolsSub = findToolsSubmenuItemInPanels();
      if (toolsSub) {
        gLog(`尝试展开子菜单「工具」 (第 ${attempt}/4 次)`);
        await smartClick(toolsSub, { allowNative: attempt >= 3, sendToExtension });
        musicItem = await waitForCondition(findMusicMenuItemInPanels, 3500, 150, shouldAbort);
        if (musicItem) break;
        if (isMusicModeSelected()) return;
      }

      lastMenuSummary = summarizeVisibleMenuItems();
      gWarn(`第 ${attempt}/4 次打开菜单未发现「制作音乐」，当前可见项: ${lastMenuSummary || "(空菜单)"}`);
      pressEscapeKey();
      await sleep(settleWaits[attempt - 1] || 3000);
    }

    if (!musicItem) {
      const detail = lastMenuSummary ? `；当前菜单项=[${lastMenuSummary}]` : "";
      throw new Error(`打开 '+' 菜单后未找到「制作音乐」选项（请确认当前账号已开放 Gemini 音乐生成功能${detail}）`);
    }

    await smartClick(musicItem, { allowNative: false, sendToExtension });
    let entered = await waitForCondition(() => isMusicModeSelected(), 6000, 200, shouldAbort);
    if (!entered) {
      await smartClick(musicItem, { allowNative: true, sendToExtension });
      entered = await waitForCondition(() => isMusicModeSelected(), 6000, 200, shouldAbort);
    }
    if (!entered) {
      throw new Error("点击「制作音乐」后未进入音乐创作模式");
    }
  }

  async function ensureInstrumentalSelected({ sendToExtension = null, shouldAbort = null } = {}) {
    const vocalChip = await waitForCondition(() => {
      return (
        findFirstVisible([
          'input-companion-chip button[jslog*="339102"]',
          'input-companion button[jslog*="339102"]',
        ]) ||
        findByTextAndIcon(
          "input-companion-chip button, input-companion button",
          ["人声", "Vocals", "纯音乐", "Instrumental"],
          ["record_voice_over", "voice_over_off"]
        )
      );
    }, 6000, 200, shouldAbort);

    if (!vocalChip) {
      // 某些 Gemini 界面版本不显示人声切换芯片，不抛出异常，由提示词强约束兜底
      return false;
    }

    const chipText = normText(vocalChip.textContent);
    if (chipText.includes("纯音乐") || chipText.includes("instrumental")) {
      return true;
    }

    await smartClick(vocalChip, { allowNative: false, sendToExtension });
    const findInstOpt = () => {
      const panel = findFirstVisible([
        'div.mat-mdc-menu-panel.companion-menu[role="menu"]',
        'div.mat-mdc-menu-panel[role="menu"]',
        'div.cdk-overlay-pane [role="menu"]',
      ]);
      const scope = panel || document;
      return (
        findFirstVisible(
          [
            'input-companion-item[role="menuitemradio"][aria-label="纯音乐"]',
            'input-companion-item[role="menuitemradio"][aria-label*="Instrumental" i]',
          ],
          scope
        ) ||
        findByTextAndIcon(
          'input-companion-item, button[role="menuitemradio"], button[role="menuitem"], [role="menuitemradio"]',
          ["纯音乐", "Instrumental", "No vocals"],
          ["voice_over_off"],
          scope
        )
      );
    };

    let instrumentalOption = await waitForCondition(findInstOpt, 4000, 150, shouldAbort);
    if (!instrumentalOption) {
      await smartClick(vocalChip, { allowNative: true, sendToExtension });
      instrumentalOption = await waitForCondition(findInstOpt, 5000, 150, shouldAbort);
    }
    if (!instrumentalOption) {
      pressEscapeKey();
      gWarn("未找到「纯音乐」选项，继续依赖提示词强约束");
      return false;
    }

    const instClickTarget = instrumentalOption.querySelector("button") || instrumentalOption;
    await smartClick(instClickTarget, { allowNative: false, sendToExtension });
    await waitForCondition(() => {
      const chip = findByTextAndIcon(
        "input-companion-chip button, input-companion button",
        ["纯音乐", "Instrumental"],
        ["voice_over_off"]
      );
      return Boolean(chip);
    }, 4000, 150, shouldAbort);
    return true;
  }

  function findSendButton() {
    const scope = getComposerScope() || document;
    return (
      findFirstVisible(
        [
          'button.send-button:not([disabled])',
          'button[aria-label*="发送"]:not([aria-disabled="true"]):not([disabled])',
          'button[aria-label*="Send" i]:not([aria-disabled="true"]):not([disabled])',
          'button[aria-label*="提交"]:not([aria-disabled="true"]):not([disabled])',
        ],
        scope
      ) || findByTextAndIcon("button", ["发送", "Send message", "Send"], ["send", "arrow_upward"], scope)
    );
  }

  function isGenerationActive() {
    return Boolean(
      findFirstVisible([
        "thinking-overlay",
        'button[aria-label*="停止"]',
        'button[aria-label*="Stop" i]',
        "mat-spinner",
        "mat-progress-spinner",
        ".response-loading",
      ])
    );
  }

  function getResponseContainers() {
    return Array.from(
      document.querySelectorAll(
        'model-response, response-container, div.response-container-content, [data-test-id="model-response"], message-content'
      )
    ).filter((el) => !el.closest?.("#fc-gemini-root"));
  }

  async function startFreshChatIfNeeded({ shouldAbort = null } = {}) {
    const hasResponses = getResponseContainers().length > 0;
    const inExistingChat = /\/app\/[^/?#]+/i.test(String(window.location.pathname || ""));
    if (!hasResponses && !inExistingChat) return;

    const newChatBtn = findFirstVisible([
      'side-nav-action-button[data-test-id="new-chat-button"] button',
      'button[data-test-id="new-chat-button"]',
      'a[href="/app"]',
      'button[aria-label*="发起新对话"]',
      'button[aria-label*="新对话"]',
      'button[aria-label*="New chat" i]',
    ]);
    if (newChatBtn) {
      gLog("SPA 重置为新对话...");
      await smartClick(newChatBtn);
      await waitForCondition(
        () => getResponseContainers().length === 0 && !/\/app\/[^/?#]+/i.test(String(window.location.pathname || "")),
        6000,
        200,
        shouldAbort
      );
      await sleep(500);
    }
  }

  async function fillPromptAndSend(promptText, { sendToExtension = null, shouldAbort = null, baselineResponseCount = 0 } = {}) {
    let finalPrompt = String(promptText || "").trim();
    if (!/instrumental|纯音乐|no\s+vocals|无歌词/i.test(finalPrompt)) {
      finalPrompt = `${finalPrompt}, instrumental only, no vocals, no lyrics`;
    }

    const editor = await waitForCondition(() => findComposerEditor(), 10000, 200, shouldAbort);
    if (!editor) {
      throw new Error("未找到 Gemini 音乐提示词输入框");
    }

    editor.focus();
    try {
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(editor);
      sel.removeAllRanges();
      sel.addRange(range);
      document.execCommand("delete", false, null);
    } catch (_) {}
    if (normText(editor.textContent)) {
      editor.textContent = "";
    }

    await sleep(80);
    let inserted = false;
    try {
      inserted = document.execCommand("insertText", false, finalPrompt);
    } catch (_) {
      inserted = false;
    }
    if (!inserted || !normText(editor.textContent)) {
      editor.textContent = finalPrompt;
    }
    editor.dispatchEvent(
      new InputEvent("input", { bubbles: true, cancelable: true, data: finalPrompt, inputType: "insertText" })
    );
    editor.dispatchEvent(new Event("change", { bubbles: true }));
    await sleep(300);

    const hasSubmitted = () => {
      const curEditor = findComposerEditor();
      const emptyNow = curEditor && !normText(curEditor.textContent);
      return Boolean(emptyNow || isGenerationActive() || getResponseContainers().length > baselineResponseCount);
    };

    const sendBtn = await waitForCondition(() => findSendButton(), 6000, 200, shouldAbort);
    if (sendBtn && isButtonEnabled(sendBtn)) {
      await smartClick(sendBtn, { allowNative: false, sendToExtension });
    } else {
      editor.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "Enter",
          code: "Enter",
          keyCode: 13,
          which: 13,
          bubbles: true,
          cancelable: true,
        })
      );
    }

    let submitted = await waitForCondition(hasSubmitted, 3000, 200, shouldAbort);
    if (!submitted && typeof sendToExtension === "function") {
      const retrySend = findSendButton();
      if (retrySend && isButtonEnabled(retrySend)) {
        await smartClick(retrySend, { allowNative: true, sendToExtension });
      } else {
        editor.focus();
        await sendToExtension("nativeKeyPress", { key: "Enter" }, 6000).catch(() => {});
      }
      submitted = await waitForCondition(hasSubmitted, 4000, 200, shouldAbort);
    }
    if (!submitted) {
      gWarn("未检测到明确的发送确认状态，继续等待 Gemini 响应...");
    }
  }

  function findDownloadButton(baselineCount = 0) {
    const candidates = Array.from(
      document.querySelectorAll(
        'gem-icon-button[fonticonname="download"] button, button[aria-label="下载音乐作品"], button[aria-label*="Download" i]'
      )
    ).filter((el) => {
      if (!isElementVisible(el)) return false;
      const aria = normText(el.getAttribute("aria-label"));
      if (aria.includes("下载音乐作品") || aria.includes("download")) return true;
      return Boolean(el.closest("div.controls"));
    });
    if (candidates.length > baselineCount) {
      return candidates[candidates.length - 1];
    }
    return null;
  }

  function findInlineAudioUrl(baselineResponseCount = 0) {
    const responses = getResponseContainers();
    const newResponses = responses.slice(Math.max(0, baselineResponseCount));
    for (let i = newResponses.length - 1; i >= 0; i--) {
      const resp = newResponses[i];
      const audioEls = Array.from(resp.querySelectorAll("audio[src], audio source[src]"));
      for (const a of audioEls) {
        const src = String(a.getAttribute("src") || a.src || "").trim();
        if (src && /^https:\/\//i.test(src)) return src;
      }
    }
    return "";
  }

  function detectVisibleErrorText(baselineResponseCount = 0) {
    if (isGenerationActive()) return "";
    const responses = getResponseContainers();
    const newResponses = responses.slice(Math.max(0, baselineResponseCount));
    if (newResponses.length > 0) {
      const last = newResponses[newResponses.length - 1];
      const txt = String(last.textContent || "").trim();
      const low = txt.toLowerCase();
      const errorHints = [
        "无法生成",
        "已达到上限",
        "配额",
        "请稍后再试",
        "unable to generate",
        "rate limit",
        "quota",
        "try again later",
        "violates",
        "违反",
      ];
      if (txt.length > 0 && txt.length < 500 && errorHints.some((h) => low.includes(h))) {
        return txt;
      }
    }
    const alerts = Array.from(document.querySelectorAll("div[role='alert']")).filter(isElementVisible);
    for (const al of alerts) {
      const txt = String(al.textContent || "").trim();
      const low = txt.toLowerCase();
      if (
        txt.length > 0 &&
        txt.length < 300 &&
        ["已达到上限", "配额", "rate limit", "quota", "无法生成", "unable to generate"].some((h) => low.includes(h))
      ) {
        return txt;
      }
    }
    return "";
  }

  function installDownloadUrlInterceptor() {
    let armed = false;
    let resolver = null;
    const origFetch = window.fetch;
    const origAnchorClick = HTMLAnchorElement.prototype.click;

    function isMusicUrl(url) {
      const s = String(url || "");
      return (
        s.includes("contribution.usercontent.google.com/download") ||
        /googleusercontent\.com\/.*(download|mp3|audio)/i.test(s) ||
        /\.mp3(\?|$)/i.test(s)
      );
    }

    function maybeResolve(url) {
      if (!armed || !url) return;
      const s = String(url);
      if (isMusicUrl(s) && resolver) {
        const fn = resolver;
        resolver = null;
        armed = false;
        fn(s);
      }
    }

    if (typeof origFetch === "function") {
      window.fetch = function (...args) {
        try {
          const req = args[0];
          const url = typeof req === "string" ? req : (req && req.url) || "";
          maybeResolve(url);
        } catch (_) {}
        return origFetch.apply(this, args);
      };
    }

    HTMLAnchorElement.prototype.click = function (...args) {
      try {
        if (armed && this && this.href && isMusicUrl(this.href)) {
          maybeResolve(this.href);
          // 阻止浏览器弹出“另存为”下载框，由扩展后台静默抓取字节
          return;
        }
      } catch (_) {}
      return origAnchorClick.apply(this, args);
    };

    return {
      armAndWait(timeoutMs = 20000) {
        armed = true;
        return new Promise((resolve) => {
          const timer = setTimeout(() => {
            if (resolver === onUrl) resolver = null;
            armed = false;
            resolve("");
          }, timeoutMs);
          function onUrl(url) {
            clearTimeout(timer);
            resolve(url);
          }
          resolver = onUrl;
        });
      },
      disarm() {
        armed = false;
        resolver = null;
      },
      findRecentPerformanceUrl(sinceTs = 0) {
        try {
          const entries = performance.getEntriesByType("resource") || [];
          for (let i = entries.length - 1; i >= 0; i--) {
            const e = entries[i];
            if (sinceTs && e.startTime < sinceTs) continue;
            if (e && isMusicUrl(e.name)) return e.name;
          }
        } catch (_) {}
        return "";
      },
    };
  }

  function extractFilenameFromUrl(url, fallbackTitle = "gemini_music") {
    try {
      const parsed = new URL(url);
      const fn = parsed.searchParams.get("filename");
      if (fn) return fn;
    } catch (_) {}
    const safe =
      String(fallbackTitle || "gemini_music")
        .replace(/[\\/:*?"<>|]/g, "_")
        .trim() || "gemini_music";
    return `${safe}.mp3`;
  }

  function initGeminiMusicAgent() {
    if (!isBrowser) return;
    if (window.__FLOWCUE_GEMINI_MUSIC_INIT__) return;
    window.__FLOWCUE_GEMINI_MUSIC_INIT__ = true;

    const { sendToExtension } = buildBridgeHelpers();
    const RelayWebSocket = createRelayWebSocketClass();
    const interceptor = installDownloadUrlInterceptor();
    const clientId = getOrCreateClientId();
    const launchProfileId = readAndStripLaunchPid();

    let ws = null;
    let reconnectTimer = null;
    let connectFailCount = 0;
    let busy = false;
    let activeAbortToken = 0;
    let mediaHttpUrl = "";
    let mediaToken = "";
    let serverClientId = "";
    let isSecondaryTab = false;
    let videoHandler = null;
    let instanceInfo = { instance_id: "", instance_name: "", browser_session: "" };
    let bgVersion = "";
    const pendingAckResolvers = new Map();

    function syncBusyRef() {
      _musicBusyRef = Boolean(busy);
    }

    function isVideoBusyNow() {
      try {
        return Boolean(videoHandler && typeof videoHandler.isBusy === "function" && videoHandler.isBusy());
      } catch (_) {
        return false;
      }
    }

    function getVideoStatusSnapshot() {
      try {
        if (videoHandler && typeof videoHandler.getStatusSnapshot === "function") {
          const snap = videoHandler.getStatusSnapshot();
          if (snap && typeof snap === "object") return snap;
        }
      } catch (_) {}
      return {
        video_busy: false,
        gemini_cooldown: false,
        gemini_cooldown_until: 0,
        gemini_cooldown_reason: "",
        quota_text: "",
      };
    }

    function setKeepAwake(active) {
      const next = active === "passive" ? "passive" : Boolean(active);
      try {
        if (typeof window.__flowSetKeepAwake === "function") {
          window.__flowSetKeepAwake(next);
        } else {
          window.__flowKeepAwakeActive = next === true;
        }
      } catch (_) {
        window.__flowKeepAwakeActive = next === true;
      }
      if (next === true) {
        sendToExtension("keepTabAwake", { enabled: true }, 4000).catch(() => {});
      }
    }

    function applyTitleBadge(flash = false) {
      if (!isBrowser || !instanceInfo.instance_id) return;
      try {
        const alias = instanceInfo.instance_name ? ` · ${instanceInfo.instance_name}` : "";
        const prefix = `${flash ? "📍 " : ""}[${instanceInfo.instance_id}${alias}] `;
        const raw = String(document.title || "Gemini").replace(BADGE_PREFIX_RE, "");
        document.title = prefix + raw;
      } catch (_) {}
    }

    const bgVerReady = sendToExtension("getBgVersion", {}, 2500)
      .then((res) => {
        if (res && res.version) bgVersion = String(res.version);
      })
      .catch(() => {});

    const instInfoReady = sendToExtension("getInstanceInfo", {}, 2500)
      .then((res) => {
        if (res && (res.instance_id || res.browser_session)) {
          instanceInfo = {
            instance_id: String(res.instance_id || ""),
            instance_name: String(res.instance_name || ""),
            browser_session: String(res.browser_session || ""),
          };
          applyTitleBadge(false);
        }
      })
      .catch(() => {});

    setInterval(() => {
      if (instanceInfo.instance_id && !document.title.includes(`[${instanceInfo.instance_id}`)) {
        applyTitleBadge(false);
      }
    }, 3000);

    sendToExtension("keepTabAwake", { enabled: true }, 4000).catch(() => {});
    gLog("初始化 Gemini 配乐自动化脚本", { clientId, launchProfileId });

    function sendWs(obj) {
      if (ws && ws.readyState === 1) {
        ws.send(JSON.stringify(obj));
        return true;
      }
      return false;
    }

    function sendOnline() {
      const vSnap = getVideoStatusSnapshot();
      const musicBusy = Boolean(busy);
      const videoBusy = Boolean(vSnap.video_busy);
      const anyBusy = musicBusy || videoBusy;
      const probe = probeGeminiPageState(anyBusy);
      const cooling = Boolean(vSnap.gemini_cooldown);
      const onlinePayload = {
        type: "online",
        client_id: clientId,
        platform: "gemini",
        capabilities: ["music", "video"],
        status: anyBusy ? "busy" : "idle",
        remaining_points: probe.logged_in === false ? 0 : (cooling ? 0 : 100),
        email: probe.email || "",
        logged_in: probe.logged_in,
        login_reason: probe.login_reason || "",
        page_ready: probe.page_ready,
        composer_ready: probe.composer_ready,
        music_busy: musicBusy,
        video_busy: videoBusy,
        busy: anyBusy,
        gemini_cooldown: cooling,
        gemini_cooldown_until: Number(vSnap.gemini_cooldown_until || 0),
        gemini_cooldown_reason: String(vSnap.gemini_cooldown_reason || ""),
        free_quota_available: probe.logged_in === false ? false : !cooling,
        quota_text: vSnap.quota_text || (probe.logged_in === false ? "🔒 未登录 Gemini" : (cooling ? "❄️ Gemini 冷却中" : "🟢 Gemini 就绪")),
        url: probe.url || cleanCurrentUrl(),
        instance_id: instanceInfo.instance_id,
        instance_name: instanceInfo.instance_name,
        browser_session: instanceInfo.browser_session,
        launch_profile_id: launchProfileId,
        ext_version: EXT_VERSION,
        bg_version: bgVersion,
      };
      sendWs(onlinePayload);
      return onlinePayload;
    }

    window.__FLOWCUE_GEMINI_BRIDGE__ = {
      version: EXT_VERSION,
      getClientId: () => clientId,
      getInstanceInfo: () => ({ ...instanceInfo }),
      getLaunchProfileId: () => launchProfileId,
      isConnected: () => Boolean(ws && ws.readyState === 1),
      getMediaConfig: () => ({ mediaHttpUrl, mediaToken, isSecondaryTab, serverClientId }),
      isMusicBusy: () => Boolean(busy),
      setKeepAwake,
      sendToExtension,
      sendWs,
      sendOnline,
      cleanCurrentUrl,
      probeGeminiPageState,
      registerVideoHandler(handler) {
        videoHandler = handler || null;
        _activeVideoHandlerRef = videoHandler;
        // 挂载浮动 ⚡ 视频控制台且配乐空闲时，自动隐藏底部静态配乐胶囊避免遮挡
        if (videoHandler && !busy) {
          const b = document.getElementById("__flowcue_gemini_badge");
          if (b) b.style.display = "none";
        }
        if (ws && ws.readyState === 1) {
          sendOnline();
        }
      },
    };

    function sendStatus(batchId, taskId, status, progressText) {
      sendWs({
        type: "gemini_music_task_status",
        platform: "gemini",
        batch_id: batchId,
        task_id: taskId,
        status,
        progress_text: progressText,
      });
    }

    async function sendResultAndWaitAck(payload, timeoutMs = 20000) {
      const requestId = `gmr_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
      const full = Object.assign(
        {
          type: "gemini_music_task_result",
          platform: "gemini",
          request_id: requestId,
        },
        payload
      );

      return new Promise((resolve) => {
        const timer = setTimeout(() => {
          pendingAckResolvers.delete(requestId);
          resolve({ ok: false, error: "ack_timeout" });
        }, timeoutMs);
        pendingAckResolvers.set(requestId, (ackData) => {
          clearTimeout(timer);
          resolve(ackData || { ok: true });
        });
        if (!sendWs(full)) {
          clearTimeout(timer);
          pendingAckResolvers.delete(requestId);
          resolve({ ok: false, error: "ws_not_connected" });
        }
      });
    }

    function sendBatchFinished(batchId, taskId, ok) {
      sendWs({
        type: "gemini_music_batch_finished",
        platform: "gemini",
        batch_id: batchId,
        task_id: taskId,
        ok: Boolean(ok),
        remaining_points: 100,
      });
    }

    async function runGeminiMusicTask(batchId, task) {
      const taskId = String((task && task.task_id) || "");
      const title = String((task && task.title) || taskId || "bgm");
      const prompt = String((task && task.prompt) || "").trim();
      const myToken = ++activeAbortToken;
      const shouldAbort = () => myToken !== activeAbortToken;

      if (!prompt) {
        const ack = await sendResultAndWaitAck({
          batch_id: batchId,
          task_id: taskId,
          ok: false,
          error: "配乐提示词为空",
        });
        sendBatchFinished(batchId, taskId, false);
        void ack;
        return;
      }

      busy = true;
      syncBusyRef();
      setKeepAwake(true);
      gLog("开始执行配乐任务:", { batchId, taskId, title });
      setStatusBadge(`🎵 FlowCue 配乐生成中: ${title}`, "running");

      let taskSucceeded = false;
      try {
        sendStatus(batchId, taskId, "running", "正在准备新对话与页面...");
        await startFreshChatIfNeeded({ shouldAbort });
        if (shouldAbort()) return;

        const baselineDownloads = Array.from(
          document.querySelectorAll(
            'gem-icon-button[fonticonname="download"] button, button[aria-label="下载音乐作品"], button[aria-label*="Download" i]'
          )
        ).filter(isElementVisible).length;
        const baselineResponseCount = getResponseContainers().length;

        sendStatus(batchId, taskId, "running", "等待 Gemini 页面就绪...");
        const composerReady = await waitForGeminiComposerReady(30000, shouldAbort);
        if (shouldAbort()) return;
        if (!composerReady) {
          throw new Error("等待 Gemini 输入框加载超时（30 秒，页面尚未就绪）");
        }

        sendStatus(batchId, taskId, "running", "正在切换「制作音乐 -> 纯音乐」模式...");
        gLog("步骤 1: 切换「制作音乐 -> 纯音乐」");
        await ensureMusicModeSelected({ sendToExtension, shouldAbort });
        if (shouldAbort()) return;
        await ensureInstrumentalSelected({ sendToExtension, shouldAbort });
        if (shouldAbort()) return;

        sendStatus(batchId, taskId, "running", "正在提交配乐描述词...");
        gLog("步骤 2: 填入纯音乐提示词并发送");
        await fillPromptAndSend(prompt, { sendToExtension, shouldAbort, baselineResponseCount });
        if (shouldAbort()) return;

        const genStart = Date.now();
        const genDeadline = genStart + 300000;
        let downloadBtn = null;
        let inlineAudioUrl = "";
        let lastHeartbeat = 0;

        while (Date.now() < genDeadline) {
          if (shouldAbort()) return;

          downloadBtn = findDownloadButton(baselineDownloads);
          if (downloadBtn) break;

          inlineAudioUrl = findInlineAudioUrl(baselineResponseCount);
          if (inlineAudioUrl) break;

          const errText = detectVisibleErrorText(baselineResponseCount);
          if (errText && Date.now() - genStart > 4000) {
            throw new Error(`Gemini 返回提示: ${errText}`);
          }

          if (Date.now() - lastHeartbeat > 10000) {
            lastHeartbeat = Date.now();
            const waitedSec = Math.max(0, Math.round((Date.now() - genStart) / 1000));
            sendStatus(batchId, taskId, "running", `Gemini 正在生成纯音乐... (已等待 ${waitedSec}s)`);
          }
          await sleep(1000);
        }

        if (!downloadBtn && !inlineAudioUrl) {
          throw new Error("等待 Gemini 生成音乐超时（300 秒内未出现下载按钮）");
        }

        sendStatus(batchId, taskId, "running", "正在抓取并下载纯音频 MP3...");
        let audioUrl = inlineAudioUrl || "";
        if (!audioUrl && downloadBtn) {
          const markTime = performance.now();
          let urlPromise = interceptor.armAndWait(25000);
          await smartClick(downloadBtn, { allowNative: false, sendToExtension });

          const findMp3Menu = () => {
            const panel = findFirstVisible([
              'div.mat-mdc-menu-panel[role="menu"]',
              'div.cdk-overlay-pane [role="menu"]',
            ]);
            const scope = panel || document;
            return (
              findFirstVisible(['button[role="menuitem"][jslog*="307990"]'], scope) ||
              findByTextAndIcon(
                'button[role="menuitem"], [role="menuitem"], .mat-mdc-menu-item',
                ["纯音频", "MP3", "Audio only"],
                ["music_note", "audiotrack", "audio_file"],
                scope
              )
            );
          };

          let mp3MenuBtn = await waitForCondition(findMp3Menu, 4500, 150, shouldAbort);
          if (!mp3MenuBtn) {
            await smartClick(downloadBtn, { allowNative: true, sendToExtension });
            mp3MenuBtn = await waitForCondition(findMp3Menu, 5500, 150, shouldAbort);
          }

          if (!mp3MenuBtn) {
            interceptor.disarm();
            throw new Error("点击「下载音乐作品」后未出现「纯音频 (MP3 音轨)」菜单项");
          }
          await smartClick(mp3MenuBtn, { allowNative: false, sendToExtension });

          audioUrl = await urlPromise;
          if (!audioUrl) {
            await sleep(1200);
            audioUrl = interceptor.findRecentPerformanceUrl(markTime) || findInlineAudioUrl(baselineResponseCount);
          }
        }

        if (!audioUrl) {
          throw new Error("未能捕获 Gemini MP3 下载地址");
        }

        const fetched = await sendToExtension("fetchGeminiAudioBase64", { url: audioUrl }, 95000);
        if (shouldAbort()) return;
        if (!fetched || !fetched.ok || !fetched.base64) {
          throw new Error((fetched && fetched.error) || "后台扩展抓取 MP3 音频数据失败");
        }

        const filename = extractFilenameFromUrl(audioUrl, title);
        const ack = await sendResultAndWaitAck({
          batch_id: batchId,
          task_id: taskId,
          ok: true,
          audio_base64: fetched.base64,
          ext: ".mp3",
          filename,
        });

        if (!ack || ack.ok === false) {
          throw new Error((ack && ack.error) || "FlowCue 保存音乐文件失败");
        }

        taskSucceeded = true;
        setStatusBadge(`✅ 配乐已入库，等待桌面指令...`, "connected");
        sendBatchFinished(batchId, taskId, true);
        // 不立即刷新页面，给桌面端 1.5s 时间发送 close_browser 或派发下一首任务（下一首会走 SPA 发起新对话）
        await sleep(1500);
      } catch (err) {
        if (shouldAbort()) return;
        const msg = String(err && err.message ? err.message : err);
        gWarn("配乐任务失败:", msg);
        setStatusBadge(`❌ 配乐失败: ${msg.slice(0, 36)}`, "error");
        await sendResultAndWaitAck({
          batch_id: batchId,
          task_id: taskId,
          ok: false,
          error: msg,
        });
        sendBatchFinished(batchId, taskId, false);
        await sleep(1200);
      } finally {
        interceptor.disarm();
        if (myToken === activeAbortToken) {
          busy = false;
          syncBusyRef();
          setKeepAwake(ws && ws.readyState === 1 ? "passive" : false);
          if (!taskSucceeded && ws && ws.readyState === 1) {
            setStatusBadge(`🎵 FlowCue 配乐通道已就绪 (v${EXT_VERSION})`, "connected");
          }
        }
      }
    }

    async function connectToServer() {
      if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
      let lastCloseReason = "";
      for (const endpoint of WS_ENDPOINTS) {
        const opened = await new Promise((resolve) => {
          const candidate = new RelayWebSocket(endpoint);
          let settled = false;
          const timer = setTimeout(() => {
            if (!settled) {
              settled = true;
              if (!lastCloseReason) lastCloseReason = "timeout";
              try { candidate.close(); } catch (_) {}
              resolve(null);
            }
          }, 2500);
          candidate.onopen = () => {
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              resolve(candidate);
            }
          };
          candidate.onerror = (evt) => {
            const r = evt && (evt.reason || evt.message);
            if (r) lastCloseReason = String(r);
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              resolve(null);
            }
          };
          candidate.onclose = (evt) => {
            const r = evt && (evt.reason || evt.message);
            if (r) lastCloseReason = String(r);
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              resolve(null);
            }
          };
        });
        if (opened) {
          ws = opened;
          break;
        }
      }

      if (!ws) {
        connectFailCount += 1;
        if (connectFailCount <= 3 || connectFailCount % 5 === 0) {
          gWarn(
            `连接桌面软件未就绪 #${connectFailCount}（已探测 18188/8000/8765，末次原因=${lastCloseReason || "连接被拒绝"}；请确认 FlowCue 已运行且已开启「🔌 开始识别浏览器」）`
          );
        }
        setStatusBadge("FlowCue 未连接（请开启识别）", "idle");
        scheduleReconnect(4000);
        return;
      }

      connectFailCount = 0;
      setStatusBadge(`🎵 FlowCue 配乐通道已就绪 (v${EXT_VERSION})`, "connected");

      ws.onmessage = async (event) => {
        let msg = null;
        try {
          msg = JSON.parse(event.data);
        } catch (_) {
          return;
        }
        if (!msg || typeof msg !== "object") return;
        const msgType = msg.type || msg.action;
        const reqId = msg.request_id || "";

        if (msgType === "server_hello") {
          if (typeof msg.media_http_url === "string" && msg.media_http_url) {
            mediaHttpUrl = msg.media_http_url;
          }
          if (typeof msg.media_token === "string" && msg.media_token) {
            mediaToken = msg.media_token;
          }
          if (typeof msg.client_id === "string" && msg.client_id) {
            serverClientId = msg.client_id;
            isSecondaryTab = msg.client_id.includes("#");
          }
          try {
            if (videoHandler && typeof videoHandler.onConnected === "function") {
              videoHandler.onConnected(msg);
            }
          } catch (_) {}
          return;
        }
        if (msgType === "pong") {
          return;
        }
        if (msgType === "ping") {
          sendWs({ type: "pong" });
          return;
        }

        if (
          msgType === "flow_video_chunk_response" ||
          msgType === "read_local_image_response" ||
          msgType === "clear_tasks" ||
          msgType === "clear_cooldown"
        ) {
          try {
            if (videoHandler && typeof videoHandler.handleMessage === "function") {
              await videoHandler.handleMessage(msg);
            }
          } catch (_) {}
          return;
        }

        if (msgType === "set_tab_zoom_response") {
          return;
        }
        if (msgType === "set_tab_zoom" || msgType === "set_dock_layout") {
          const p = msg.params || {};
          const zoomVal = p.zoom ?? msg.zoom ?? 0.5;
          const dockedVal = typeof p.docked === "boolean" ? p.docked : true;
          const rectDip = p.rect_dip || msg.rect_dip || null;
          const slotIndex = p.slot_index ?? msg.slot_index ?? null;
          sendToExtension("setDockLayout", {
            zoom: zoomVal,
            rectDip,
            docked: dockedVal,
            slotIndex,
          })
            .then((res) => {
              sendWs({
                action: "set_tab_zoom_response",
                request_id: reqId,
                success: Boolean(res && res.ok),
                zoom_ok: Boolean(res && res.zoom_ok),
                bounds_ok: Boolean(res && res.bounds_ok),
                zoom: res && res.zoom != null ? res.zoom : zoomVal,
                actual_zoom: res && res.actual_zoom != null ? res.actual_zoom : null,
                bounds: (res && res.bounds) || null,
                window_id: res && res.window_id != null ? res.window_id : null,
                slot_index: res && res.slot_index != null ? res.slot_index : slotIndex,
                error: (res && res.error) || "",
              });
            })
            .catch(() => {});
          return;
        }

        if (msgType === "gemini_music_task_result_ack" && reqId) {
          const resolver = pendingAckResolvers.get(reqId);
          if (resolver) {
            pendingAckResolvers.delete(reqId);
            const merged = Object.assign({ ok: msg.ok }, msg.params || msg.data || msg);
            if (msg.params && typeof msg.params.ok === "boolean") merged.ok = msg.params.ok;
            else if (msg.data && typeof msg.data.ok === "boolean") merged.ok = msg.data.ok;
            resolver(merged);
          }
          return;
        }

        if (msgType === "get_points") {
          const params = msg.params || {};
          if (params.wake) {
            sendToExtension("keepTabAwake", { enabled: true }, 4000).catch(() => {});
            dismissBlockingPopups();
          }
          const vSnap = getVideoStatusSnapshot();
          const musicBusy = Boolean(busy);
          const videoBusy = Boolean(vSnap.video_busy);
          const anyBusy = musicBusy || videoBusy;
          const cooling = Boolean(vSnap.gemini_cooldown);
          const probe = probeGeminiPageState(anyBusy);
          const quotaText =
            vSnap.quota_text || (probe.logged_in === false ? "🔒 未登录 Gemini" : (cooling ? "❄️ Gemini 冷却中" : "🟢 Gemini 就绪"));
          sendWs({
            action: "get_points_response",
            request_id: reqId,
            success: true,
            client_id: clientId,
            platform: "gemini",
            capabilities: ["music", "video"],
            email: probe.email || "",
            logged_in: probe.logged_in,
            login_reason: probe.login_reason || "",
            page_ready: probe.page_ready,
            composer_ready: probe.composer_ready,
            music_busy: musicBusy,
            video_busy: videoBusy,
            busy: anyBusy,
            gemini_cooldown: cooling,
            gemini_cooldown_until: Number(vSnap.gemini_cooldown_until || 0),
            gemini_cooldown_reason: String(vSnap.gemini_cooldown_reason || ""),
            free_quota_available: probe.logged_in === false ? false : !cooling,
            quota_text: quotaText,
            remaining_points: probe.logged_in === false ? 0 : (cooling ? 0 : 100),
            url: probe.url || cleanCurrentUrl(),
            data: {
              remaining_points: probe.logged_in === false ? 0 : (cooling ? 0 : 100),
              email: probe.email || "",
              logged_in: probe.logged_in,
              login_reason: probe.login_reason || "",
              page_ready: probe.page_ready,
              composer_ready: probe.composer_ready,
              music_busy: musicBusy,
              video_busy: videoBusy,
              busy: anyBusy,
              gemini_cooldown: cooling,
              gemini_cooldown_until: Number(vSnap.gemini_cooldown_until || 0),
              gemini_cooldown_reason: String(vSnap.gemini_cooldown_reason || ""),
              free_quota_available: probe.logged_in === false ? false : !cooling,
              quota_text: quotaText,
              capabilities: ["music", "video"],
              platform: "gemini",
              mode: "gemini",
              url: probe.url || cleanCurrentUrl(),
              instance_id: instanceInfo.instance_id,
              instance_name: instanceInfo.instance_name,
            },
          });
          return;
        }

        if (msgType === "get_current_url") {
          const curUrl = cleanCurrentUrl();
          sendWs({
            action: "get_current_url_response",
            request_id: reqId,
            success: true,
            client_id: clientId,
            platform: "gemini",
            url: curUrl,
            data: { url: curUrl, platform: "gemini", client_id: clientId },
          });
          return;
        }

        if (msgType === "locate_browser") {
          const params = msg.params || {};
          const silent = Boolean(params.silent);
          applyTitleBadge(!silent);
          const r = await sendToExtension("focusMyTab", { silent }, 5000);
          if (!silent) {
            showLocateBanner(instanceInfo.instance_name || instanceInfo.instance_id || clientId, params.seconds || 6);
            setTimeout(() => applyTitleBadge(false), Math.max(1500, Number(params.seconds || 6) * 1000));
          }
          sendWs({
            action: "locate_browser_response",
            request_id: reqId,
            success: true,
            client_id: clientId,
            data: { focused: Boolean(r && r.ok) },
          });
          return;
        }

        if (msgType === "close_browser") {
          sendWs({
            action: "close_browser_response",
            request_id: reqId,
            success: true,
            client_id: clientId,
          });
          sendToExtension("closeBrowser", {}, 5000).catch(() => {});
          return;
        }

        if (msgType === "set_instance_name") {
          const r = await sendToExtension("setInstanceName", { name: String((msg.params || {}).name || "") }, 5000);
          if (r && r.instance_id) {
            instanceInfo.instance_name = String(r.instance_name || "");
          }
          applyTitleBadge(false);
          sendWs({
            action: "set_instance_name_response",
            request_id: reqId,
            success: Boolean(r && r.instance_id),
            client_id: clientId,
          });
          sendOnline();
          return;
        }

        if (msgType === "reset_instance_id") {
          const r = await sendToExtension("resetInstanceId", {}, 5000);
          if (r && r.instance_id) {
            instanceInfo = {
              instance_id: String(r.instance_id || ""),
              instance_name: String(r.instance_name || ""),
              browser_session: String(r.browser_session || ""),
            };
          }
          applyTitleBadge(false);
          if (ws) {
            try { ws.close(); } catch (_) {}
          } else {
            scheduleReconnect(250);
          }
          return;
        }

        if (msgType === "stop_gemini_music") {
          activeAbortToken += 1;
          busy = false;
          syncBusyRef();
          interceptor.disarm();
          setKeepAwake(isVideoBusyNow() ? true : (ws && ws.readyState === 1 ? "passive" : false));
          setStatusBadge(`🎵 FlowCue 配乐通道已就绪 (v${EXT_VERSION})`, "connected");
          sendWs({
            action: "stop_gemini_music_response",
            request_id: reqId,
            success: true,
            client_id: clientId,
          });
          sendOnline();
          return;
        }

        if (msgType === "stop_tasks") {
          activeAbortToken += 1;
          busy = false;
          syncBusyRef();
          interceptor.disarm();
          let vRes = null;
          try {
            if (videoHandler && typeof videoHandler.onStopTasks === "function") {
              vRes = videoHandler.onStopTasks(msg);
            }
          } catch (_) {}
          setKeepAwake(isVideoBusyNow() ? true : (ws && ws.readyState === 1 ? "passive" : false));
          setStatusBadge(`🎵 FlowCue 配乐通道已就绪 (v${EXT_VERSION})`, "connected");
          sendWs({
            action: "stop_tasks_response",
            request_id: reqId,
            success: true,
            mode: (vRes && vRes.mode) || "force",
            phase: (vRes && vRes.phase) || "idle",
            client_id: clientId,
          });
          sendOnline();
          return;
        }

        if (msgType === "run_tasks" || msgType === "execute_tasks") {
          if (busy) {
            sendWs({
              action: "run_tasks_response",
              request_id: reqId,
              success: false,
              error: "当前 Gemini 标签页正在执行配乐任务",
              client_id: clientId,
            });
            return;
          }
          if (!videoHandler || typeof videoHandler.handleMessage !== "function") {
            sendWs({
              action: "run_tasks_response",
              request_id: reqId,
              success: false,
              error: "Gemini 视频模块未初始化",
              client_id: clientId,
            });
            return;
          }
          await videoHandler.handleMessage(msg);
          return;
        }

        if (msgType === "execute_gemini_music_task") {
          gLog("收到桌面端下发的 execute_gemini_music_task:", msg.batch_id, msg.task && msg.task.task_id);
          if (busy) {
            await sendResultAndWaitAck({
              batch_id: String(msg.batch_id || ""),
              task_id: String((msg.task && msg.task.task_id) || ""),
              ok: false,
              error: "当前 Gemini 标签页正在执行另一首配乐任务",
            });
            return;
          }
          if (isVideoBusyNow()) {
            await sendResultAndWaitAck({
              batch_id: String(msg.batch_id || ""),
              task_id: String((msg.task && msg.task.task_id) || ""),
              ok: false,
              error: "当前 Gemini 标签页正在执行视频生成任务",
            });
            return;
          }
          runGeminiMusicTask(String(msg.batch_id || ""), msg.task || {});
        }
      };

      ws.onclose = () => {
        ws = null;
        try {
          if (videoHandler && typeof videoHandler.onDisconnected === "function") {
            videoHandler.onDisconnected();
          }
        } catch (_) {}
        gWarn("WebSocket 连接已断开，准备重连...");
        setStatusBadge("FlowCue 已断开（重连中）", "idle");
        scheduleReconnect(3000);
      };

      await Promise.all([bgVerReady, instInfoReady]);
      const sent = sendOnline();
      gLog("已连接 FlowCue 并发送 online 注册:", {
        endpoint: ws.url,
        instance_id: instanceInfo.instance_id,
        launchProfileId,
        bgVersion,
        page_ready: sent.page_ready,
        email: sent.email,
      });
    }

    function scheduleReconnect(delayMs = 3000) {
      if (reconnectTimer) clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connectToServer();
      }, delayMs);
    }

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => {
        setStatusBadge("FlowCue 配乐插件加载中...", "idle");
        connectToServer();
      });
    } else {
      setStatusBadge("FlowCue 配乐插件加载中...", "idle");
      connectToServer();
    }
  }

  if (isBrowser) {
    initGeminiMusicAgent();
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      GEMINI_HOME_URL,
      EXT_VERSION,
      extractFilenameFromUrl,
      normText,
    };
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
