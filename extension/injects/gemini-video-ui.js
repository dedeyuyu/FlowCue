// injects/gemini-video-ui.js - Gemini (https://gemini.google.com/app) Video Automation & Hosted Bridge
// Shares the SINGLE WebSocket connection exposed by injects/gemini-music-ui.js via window.__FLOWCUE_GEMINI_BRIDGE__.
// Supports both Gemini React+BaseUI (jslog + span ligature icons) and Legacy Angular Material DOMs.

(function (root) {
  "use strict";

  const isBrowser = typeof window !== "undefined" && typeof document !== "undefined";

  const GEMINI_VIDEO_VERSION = "2.1.72";
  const GEMINI_APP_URL = "https://gemini.google.com/app";
  const MIN_REAL_VIDEO_BLOB_BYTES = 100 * 1024;
  const SETTINGS_KEY = "flowcue_gemini_video_settings_v1";
  const STATE_KEY = "flowcue_gemini_video_state_v1";
  const COOLDOWN_KEY = "flowcue_gemini_video_cooldown_v1";
  const RESUME_KEY = "flowcue_gemini_video_resume_v1";
  const LAST_TASK_KEY = "flowcue_gemini_video_last_task_v1";
  const FAB_POS_KEY = "flowcue_gemini_video_fab_pos_v1";
  const MAX_HISTORY_ITEMS = 80;
  const MAX_LOG_LINES = 160;

  const gvLog = (...args) => {
    try {
      console.log(`[FlowCue-GeminiVideo v${GEMINI_VIDEO_VERSION}]`, ...args);
    } catch (_) {}
  };
  const gvWarn = (...args) => {
    try {
      console.warn(`[FlowCue-GeminiVideo v${GEMINI_VIDEO_VERSION}]`, ...args);
    } catch (_) {}
  };

  // ----------------------------------------------------
  // 0. Trusted Types 安全 HTML 写入封装 & 基础工具
  // ----------------------------------------------------
  let _ttPolicy = null;
  function setSafeHTML(el, html) {
    if (!el) return;
    try {
      if (isBrowser && window.trustedTypes && window.trustedTypes.createPolicy) {
        if (!_ttPolicy) {
          _ttPolicy =
            window.trustedTypes.defaultPolicy ||
            window.trustedTypes.createPolicy("flowcue-gemini-video-html", {
              createHTML: (s) => s,
            });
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

  function normText(value) {
    return String(value || "")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  }

  function sleep(ms) {
    const d = Math.max(0, Number(ms) || 0);
    if (isBrowser && typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(d);
    }
    return new Promise((resolve) => setTimeout(resolve, d));
  }

  function normalizeAspectRatio(raw, fallback = "9:16") {
    const s = normText(raw);
    if (!s) return fallback === "16:9" ? "16:9" : "9:16";
    if (
      s === "16:9" ||
      s.includes("16:9") ||
      s.includes("16/9") ||
      s.includes("landscape") ||
      s.includes("横向") ||
      s.includes("横屏")
    ) {
      return "16:9";
    }
    if (
      s === "9:16" ||
      s.includes("9:16") ||
      s.includes("9/16") ||
      s.includes("portrait") ||
      s.includes("纵向") ||
      s.includes("竖屏")
    ) {
      return "9:16";
    }
    return fallback === "16:9" ? "16:9" : "9:16";
  }

  // ----------------------------------------------------
  // 1. MP4/WebM Blob 旁路捕获器（供 blob: <video> 稳定提取）
  // ----------------------------------------------------
  const recentMp4Blobs = [];
  function installVideoBlobObserver() {
    if (!isBrowser || window.__geminiObjUrlHooked) return;
    if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return;
    window.__geminiObjUrlHooked = true;
    const origCreate = URL.createObjectURL.bind(URL);
    URL.createObjectURL = function (obj) {
      const url = origCreate(obj);
      try {
        if (typeof Blob !== "undefined" && obj instanceof Blob && obj.size >= MIN_REAL_VIDEO_BLOB_BYTES) {
          const mime = String(obj.type || "").toLowerCase();
          const record = () => {
            const now = Date.now();
            while (
              recentMp4Blobs.length &&
              (recentMp4Blobs.length >= 6 || now - recentMp4Blobs[0].ts > 12 * 60 * 1000)
            ) {
              recentMp4Blobs.shift();
            }
            recentMp4Blobs.push({ url: String(url || ""), blob: obj, ts: now, size: obj.size });
          };
          if (mime.includes("video") || mime.includes("mp4") || mime.includes("webm")) {
            record();
          } else if (typeof obj.slice === "function") {
            obj
              .slice(0, 16)
              .arrayBuffer()
              .then((buf) => {
                const u8 = new Uint8Array(buf);
                const isMp4 =
                  u8.length >= 8 && u8[4] === 0x66 && u8[5] === 0x74 && u8[6] === 0x79 && u8[7] === 0x70;
                const isWebm =
                  u8.length >= 4 && u8[0] === 0x1a && u8[1] === 0x45 && u8[2] === 0xdf && u8[3] === 0xa3;
                if (isMp4 || isWebm) record();
              })
              .catch(() => {});
          }
        }
      } catch (_) {}
      return url;
    };
  }

  function findCachedVideoBlobByUrl(url) {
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
  // 2. 错误分类正则（额度耗尽 / 审核拦截 / 临时失败）
  // ----------------------------------------------------
  const RATE_LIMIT_PATTERNS = [
    /已达到(?:每日|今天|今日|当前|视频生成)?(?:的)?(?:上限|限额|限制)/i,
    /视频生成(?:次数|数量)?(?:已)?(?:达|达到)(?:到)?上限/i,
    /(?:每日|今日|今天)?(?:配额|额度)(?:已)?(?:用完|耗尽|达到上限|不足)/i,
    /(?:请|可以)?明天再试/i,
    /reached\s*(?:your|the)\s*(?:daily\s*|video\s*|generation\s*)*limit/i,
    /(?:daily|video\s*generation)\s*(?:limit|quota)\s*(?:reached|exceeded)/i,
    /quota\s*(?:exceeded|exhausted|reached)/i,
    /rate\s*limit(?:ed)?/i,
    /too\s*many\s*requests/i,
    /try\s*again\s*tomorrow/i,
    /limit\s*resets?/i,
  ];

  const POLICY_BLOCK_PATTERNS = [
    /违反(?:了)?(?:我们的|相关|内容)?(?:政策|安全准则|规定|条款)/i,
    /内容政策|安全准则|安全过滤|不安全的内容/i,
    /无法生成(?:此|该|这种|此类)?视频/i,
    /不能生成(?:此|该|这种|此类)?视频/i,
    /涉及敏感|版权限制|未成年人|真实人物/i,
    /violates?\s*(?:our\s*)?(?:content\s*|safety\s*)?(?:polic|guideline)/i,
    /against\s*(?:our\s*)?(?:polic|guideline)/i,
    /(?:content|safety)\s*(?:policy|filter|guideline)/i,
    /(?:cannot|can't|unable\s*to)\s*generate\s*(?:this|that|such)?\s*video/i,
    /unable\s*to\s*generate\s*videos?\s*of/i,
    /harmful\s*content|inappropriate\s*content/i,
  ];

  const TRANSIENT_GEN_ERROR_PATTERNS = [
    /出了点问题|发生(?:了)?错误|暂时无法|服务器繁忙|系统繁忙|网络错误|连接超时|请稍后再试|请重试/i,
    /something\s*went\s*wrong/i,
    /an\s*error\s*occurred/i,
    /temporarily\s*unavailable/i,
    /overloaded|server\s*error|internal\s*error/i,
    /network\s*error|connection\s*(?:lost|error|timed?\s*out)/i,
    /try\s*again\s*later|please\s*try\s*again/i,
  ];

  const FAILED_PATTERNS = [
    /生成失败|创建失败|制作失败|视频失败/i,
    /failed\s*to\s*(?:generate|create)\s*(?:the\s*)?video/i,
    /generation\s*failed/i,
  ];

  function parseResetTimeFromText(text) {
    const s = String(text || "");
    const hm = s.match(/(\d{1,2})\s*[:：]\s*(\d{2})/);
    if (hm) {
      const now = new Date();
      const target = new Date(now);
      target.setHours(Number(hm[1]), Number(hm[2]), 0, 0);
      if (target.getTime() <= now.getTime()) {
        target.setDate(target.getDate() + 1);
      }
      return target.getTime();
    }
    const hrs = s.match(/(\d{1,2})\s*(?:小时|hours?|hrs?)/i);
    if (hrs) {
      return Date.now() + Number(hrs[1]) * 3600 * 1000;
    }
    return Date.now() + 24 * 3600 * 1000;
  }

  function classifyGeminiErrorText(text) {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    if (!clean) return null;
    if (RATE_LIMIT_PATTERNS.some((re) => re.test(clean))) {
      return {
        kind: "QUOTA_EXHAUSTED",
        reason: clean.slice(0, 180),
        resetAtMs: parseResetTimeFromText(clean),
      };
    }
    if (POLICY_BLOCK_PATTERNS.some((re) => re.test(clean))) {
      return {
        kind: "MODERATION_BLOCKED",
        reason: clean.slice(0, 180),
      };
    }
    if (
      TRANSIENT_GEN_ERROR_PATTERNS.some((re) => re.test(clean)) ||
      FAILED_PATTERNS.some((re) => re.test(clean))
    ) {
      return {
        kind: "RETRYABLE_ERROR",
        reason: clean.slice(0, 180),
      };
    }
    return null;
  }

  // ----------------------------------------------------
  // 3. Shadow-DOM 穿透 + 双架构 DOM 探测（React+BaseUI & Angular Material）
  // ----------------------------------------------------
  function queryAllDeep(selector, rootNode = typeof document !== "undefined" ? document : null) {
    const out = [];
    if (!rootNode || typeof rootNode.querySelectorAll !== "function") return out;
    const seen = new Set();

    const walk = (node) => {
      if (!node || typeof node.querySelectorAll !== "function") return;
      try {
        const matched = node.querySelectorAll(selector);
        for (const el of matched) {
          if (!seen.has(el)) {
            seen.add(el);
            out.push(el);
          }
        }
      } catch (_) {}

      let all = [];
      try {
        all = node.querySelectorAll("*");
      } catch (_) {
        all = [];
      }
      for (const child of all) {
        if (child && child.shadowRoot) {
          walk(child.shadowRoot);
        }
      }
    };

    walk(rootNode);
    return out;
  }

  function isElementVisible(el) {
    if (!el) return false;
    if (el.isConnected === false) return false;
    if (el.hidden) return false;
    if (el.getAttribute && el.getAttribute("aria-hidden") === "true" && el.tagName !== "SPAN") {
      // Allow icon spans when inspected indirectly, block hidden containers
      const role = el.getAttribute("role");
      if (!role) return false;
    }
    if (el.style) {
      if (el.style.display === "none" || el.style.visibility === "hidden" || el.style.opacity === "0") {
        return false;
      }
    }
    if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
      try {
        const st = window.getComputedStyle(el);
        if (st && (st.display === "none" || st.visibility === "hidden" || st.opacity === "0")) {
          return false;
        }
      } catch (_) {}
    }
    if (typeof el.getBoundingClientRect === "function") {
      try {
        const rect = el.getBoundingClientRect();
        if (rect && typeof rect.width === "number" && typeof rect.height === "number") {
          return rect.width > 0 && rect.height > 0;
        }
      } catch (_) {}
    }
    return true;
  }

  function isButtonEnabled(el) {
    if (!el) return false;
    if (el.disabled) return false;
    if (el.getAttribute && el.getAttribute("aria-disabled") === "true") return false;
    return true;
  }

  function isInOwnPanel(el) {
    if (!el || typeof el.closest !== "function") return false;
    return Boolean(el.closest("#fc-gemini-root"));
  }

  function isInSidebar(el) {
    if (!el || typeof el.closest !== "function") return false;
    return Boolean(
      el.closest(
        'bard-sidenav, side-navigation-content, mat-sidenav, nav[aria-label], [data-test-id="side-nav"], #fc-gemini-root'
      )
    );
  }

  function elementHasIcon(el, iconNames) {
    if (!el || !iconNames || !iconNames.length) return false;
    const targetSet = new Set(iconNames.map((n) => normText(n)));
    const icons =
      typeof el.querySelectorAll === "function"
        ? Array.from(
            el.querySelectorAll(
              'mat-icon[fonticon], mat-icon[data-mat-icon-name], mat-icon, span[aria-hidden="true"], [data-mat-icon-name]'
            )
          )
        : [];
    for (const ic of icons) {
      const val = normText(
        (ic.getAttribute && (ic.getAttribute("fonticon") || ic.getAttribute("data-mat-icon-name"))) ||
          ic.textContent
      );
      if (val && targetSet.has(val)) return true;
    }
    return false;
  }

  function elementLabelText(el) {
    if (!el) return "";
    const aria = (el.getAttribute && el.getAttribute("aria-label")) || "";
    const desc = (el.getAttribute && el.getAttribute("aria-description")) || "";
    const title = (el.getAttribute && el.getAttribute("title")) || "";
    const txt = el.textContent || "";
    return normText(`${aria} ${desc} ${title} ${txt}`);
  }

  function findFirstVisible(selectors, rootNode = typeof document !== "undefined" ? document : null) {
    if (!rootNode || typeof rootNode.querySelectorAll !== "function") return null;
    for (const sel of selectors) {
      let nodes = [];
      try {
        nodes = rootNode.querySelectorAll(sel);
      } catch (_) {
        continue;
      }
      for (const el of nodes) {
        if (isElementVisible(el) && !isInOwnPanel(el)) return el;
      }
    }
    return null;
  }

  function findByTextAndIcon(selector, textPatterns = [], iconNames = [], rootNode = typeof document !== "undefined" ? document : null, excludePatterns = []) {
    if (!rootNode || typeof rootNode.querySelectorAll !== "function") return null;
    let nodes = [];
    try {
      nodes = Array.from(rootNode.querySelectorAll(selector));
    } catch (_) {
      return null;
    }
    const normEx = excludePatterns.map((p) => normText(p)).filter(Boolean);
    const normPats = textPatterns.map((p) => normText(p)).filter(Boolean);
    for (const el of nodes) {
      if (!isElementVisible(el) || isInOwnPanel(el)) continue;
      const combined = elementLabelText(el);
      if (normEx.some((ex) => combined.includes(ex))) continue;
      if (normPats.some((pat) => combined.includes(pat))) return el;
      if (iconNames.length > 0 && elementHasIcon(el, iconNames)) return el;
    }
    return null;
  }

  function findPromptInput() {
    const selectors = [
      '[data-test-id="prompt-input"][contenteditable="true"]',
      'main form [role="textbox"][contenteditable="true"]',
      'rich-textarea div.ql-editor[contenteditable="true"]',
      'div.ql-editor[role="textbox"][contenteditable="true"]',
      'rich-textarea [contenteditable="true"]',
      'div[role="textbox"][contenteditable="true"]',
    ];
    for (const sel of selectors) {
      const nodes = queryAllDeep(sel);
      for (const el of nodes) {
        if (isElementVisible(el) && !isInSidebar(el)) return el;
      }
    }
    return null;
  }

  function findComposerRoot() {
    const editor = findPromptInput();
    if (editor && typeof editor.closest === "function") {
      const container = editor.closest(
        'form, input-area-v2, input-container, .input-area-container, .text-input-field, fieldset, [class*="input-area"]'
      );
      if (container && !isInSidebar(container)) return container;
      let cur = editor.parentElement;
      for (let i = 0; i < 6 && cur && cur !== document.body; i++) {
        if (!isInSidebar(cur) && typeof cur.querySelectorAll === "function" && cur.querySelectorAll("button").length >= 2) {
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

  function findPlusButton() {
    const scope = findComposerRoot();
    const scopedSelectors = [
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
      'button[aria-label*="Add files" i]',
      'button[aria-haspopup="menu"]:not([data-test-id="bard-mode-menu-button"]):not([jslog*="316870"]):not([jslog*="354351"]):not([jslog*="316871"]):not([jslog*="255043"])',
    ];
    if (scope) {
      const el =
        findFirstVisible(scopedSelectors, scope) ||
        findByTextAndIcon(
          "button",
          ["打开输入菜单", "Open input menu", "上传和工具", "Upload and tools", "添加", "Add"],
          ["plus", "add", "add_2"],
          scope,
          ["新建笔记本", "new notebook", "宽高比", "aspect ratio", "格式", "format", "时长", "duration"]
        );
      if (el && !isInSidebar(el)) return el;
    }

    // 严格全局兜底：绝不使用全局 "plus" 图标匹配，严防误点侧栏「+ 新建笔记本」！
    const strictGlobalSelectors = [
      'button[jslog*="300142"]',
      'button[aria-label*="打开输入菜单"]',
      'button[aria-label*="Open input menu" i]',
      'simplified-input-menu button[aria-label*="上传和工具"]',
      'simplified-input-menu button[aria-label*="Upload and tools" i]',
      "simplified-input-menu button",
      'button[aria-label="上传和工具"]',
      'button[aria-label*="Upload and tools" i]',
    ];
    const strictEl = findFirstVisible(strictGlobalSelectors);
    if (strictEl && !isInSidebar(strictEl)) return strictEl;
    return null;
  }

  function listVisibleMenuPanels() {
    if (typeof document === "undefined") return [];
    const nodes = queryAllDeep(
      'div[role="menu"], gem-menu[role="menu"], div.mat-mdc-menu-panel[role="menu"], div.cdk-overlay-pane [role="menu"], div.cdk-overlay-pane mat-menu'
    );
    return nodes.filter((el) => isElementVisible(el) && !isInOwnPanel(el));
  }

  function isVideoModeSelected() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope) return false;

    const chipByJslog = findFirstVisible(['button[jslog*="255043"]'], scope);
    if (chipByJslog && !isInSidebar(chipByJslog)) return true;

    const aspectChip = findFirstVisible(
      ['button[jslog*="316870"]', 'button[aria-label*="宽高比"]', 'button[aria-label*="Aspect ratio" i]'],
      scope
    );
    if (aspectChip && !isInSidebar(aspectChip)) return true;

    const allBtns = Array.from(scope.querySelectorAll ? scope.querySelectorAll("button") : []);
    for (const b of allBtns) {
      if (!isElementVisible(b) || isInSidebar(b)) continue;
      const aria = normText(b.getAttribute && b.getAttribute("aria-label"));
      if (/(?:取消选择|deselect|remove).*(?:视频|video)/i.test(aria)) return true;
      const txt = normText(b.textContent);
      if (elementHasIcon(b, ["movie", "videocam", "video_spark"]) && (txt === "视频" || txt === "video" || txt.includes("生成视频"))) {
        return true;
      }
    }

    const editor = findPromptInput();
    if (editor && editor.getAttribute) {
      const hint = normText(
        `${editor.getAttribute("aria-label") || ""} ${editor.getAttribute("aria-placeholder") || ""} ${editor.getAttribute("data-placeholder") || ""}`
      );
      if (/描述视频|描述.*视频|describe.*video/i.test(hint)) return true;
    }
    return false;
  }

  function findVideoMenuItemInPanels() {
    const panels = listVisibleMenuPanels();
    const itemSelector =
      '[role="menuitemcheckbox"], [role="menuitem"], gem-menu-item, button[role="menuitem"], button[role="menuitemcheckbox"], .mat-mdc-menu-item';
    const textPats = ["创作视频", "制作视频", "生成视频", "Create video", "Generate video"];
    const iconPats = ["movie", "videocam", "video_spark"];
    const excludePats = ["音乐", "music", "图片", "image"];

    for (const scope of panels) {
      const byJslog = findFirstVisible(['[jslog*="255043"]'], scope);
      if (byJslog) return byJslog;
      const byMatch = findByTextAndIcon(itemSelector, textPats, iconPats, scope, excludePats);
      if (byMatch) return byMatch;
    }
    return null;
  }

  function findToolsSubmenuItemInPanels() {
    const panels = listVisibleMenuPanels();
    const itemSelector =
      '[role="menuitem"], [role="menuitemcheckbox"], gem-menu-item, button[role="menuitem"], .mat-mdc-menu-item';
    for (const scope of panels) {
      const byJslog = findFirstVisible(['[jslog*="308513"]'], scope);
      if (byJslog) return byJslog;
      const byMatch = findByTextAndIcon(
        itemSelector,
        ["更多工具", "More tools", "工具", "Tools"],
        ["tune", "build"],
        scope
      );
      if (byMatch) return byMatch;
    }
    return null;
  }

  function findAspectRatioChip() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope) return null;
    const direct = findFirstVisible(
      ['button[jslog*="316870"]', 'button[aria-label*="宽高比"]', 'button[aria-label*="Aspect ratio" i]'],
      scope
    );
    if (direct && !isInSidebar(direct)) return direct;
    return findByTextAndIcon(
      "button",
      ["16:9", "9:16", "横向", "纵向", "横屏", "竖屏", "aspect ratio", "landscape", "portrait"],
      ["crop_16_9", "crop_9_16"],
      scope,
      ["格式", "format", "时长", "duration"]
    );
  }

  function chipMatchesAspectRatio(chip, targetRatio) {
    if (!chip) return false;
    const label = elementLabelText(chip);
    if (targetRatio === "9:16") {
      return (
        label.includes("9:16") ||
        label.includes("纵向") ||
        label.includes("竖屏") ||
        label.includes("portrait") ||
        elementHasIcon(chip, ["crop_9_16"])
      );
    }
    return (
      label.includes("16:9") ||
      label.includes("横向") ||
      label.includes("横屏") ||
      label.includes("landscape") ||
      elementHasIcon(chip, ["crop_16_9"])
    );
  }

  function findFormatChip() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope) return null;
    const direct = findFirstVisible(
      ['button[jslog*="354351"]', 'button[aria-label*="格式"]', 'button[aria-label*="Format" i]'],
      scope
    );
    if (direct && !isInSidebar(direct)) return direct;
    return findByTextAndIcon(
      "button",
      ["格式", "format"],
      ["drive_video", "gif_box"],
      scope,
      ["宽高比", "aspect ratio", "时长", "duration", "取消选择", "deselect"]
    );
  }

  function chipMatchesVideoFormat(chip) {
    if (!chip) return false;
    const label = elementLabelText(chip);
    if (label.includes("gif")) return false;
    return label.includes("视频") || label.includes("video") || elementHasIcon(chip, ["drive_video"]);
  }

  function findSendButton() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope) return null;
    return (
      findFirstVisible(
        [
          'button.send-button:not([disabled])',
          'button[aria-label*="发送"]:not([aria-disabled="true"]):not([disabled])',
          'button[aria-label*="Send" i]:not([aria-disabled="true"]):not([disabled])',
          'button[aria-label*="提交"]:not([aria-disabled="true"]):not([disabled])',
        ],
        scope
      ) ||
      findByTextAndIcon(
        "button",
        ["发送", "Send message", "Send", "提交"],
        ["send", "arrow_upward"],
        scope,
        ["停止", "stop", "打开输入菜单", "上传"]
      )
    );
  }

  function findStopButton() {
    return findFirstVisible([
      'button[aria-label*="停止"]',
      'button[aria-label*="Stop" i]',
      'button[jslog*="stop"]',
    ]);
  }

  function isGenerating() {
    return Boolean(
      findStopButton() ||
        findFirstVisible(["thinking-overlay", "mat-spinner", "mat-progress-spinner", ".response-loading"])
    );
  }

  function getResponseContainers() {
    if (typeof document === "undefined") return [];
    return queryAllDeep(
      'model-response, response-container, div.response-container-content, [data-test-id="model-response"], message-content'
    ).filter((el) => !isInOwnPanel(el));
  }

  function pressEscapeKey() {
    if (!isBrowser) return;
    try {
      const target = document.activeElement || document.body || document;
      target.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true })
      );
      target.dispatchEvent(
        new KeyboardEvent("keyup", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true })
      );
    } catch (_) {}
  }

  function dismissBlockingPopups() {
    if (!isBrowser) return false;
    const dialogs = queryAllDeep(
      '[role="dialog"], mat-dialog-container, div.cdk-overlay-pane mat-card, div.consent-banner'
    ).filter((el) => isElementVisible(el) && !isInOwnPanel(el));
    const dismissTexts = ["关闭", "知道了", "我知道了", "以后再说", "取消", "close", "got it", "dismiss", "not now", "no thanks"];
    let closed = false;
    for (const dlg of dialogs) {
      if (dlg.querySelector && (dlg.querySelector("rich-textarea") || dlg.querySelector('[data-test-id="prompt-input"]'))) continue;
      if (dlg.getAttribute && dlg.getAttribute("role") === "menu") continue;
      const btns = Array.from(dlg.querySelectorAll ? dlg.querySelectorAll("button") : []).filter(isElementVisible);
      for (const b of btns) {
        const label = elementLabelText(b);
        if (dismissTexts.some((t) => label === t || label.includes(t))) {
          try {
            b.click();
            closed = true;
            break;
          } catch (_) {}
        }
      }
    }
    return closed;
  }

  async function waitForCondition(fn, timeoutMs = 15000, intervalMs = 180, shouldAbort = null) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (typeof shouldAbort === "function" && shouldAbort()) return null;
      const val = fn();
      if (val) return val;
      await sleep(intervalMs);
    }
    try {
      return fn() || null;
    } catch (_) {
      return null;
    }
  }

  async function smartClick(el, { allowNative = false, sendToExtension = null } = {}) {
    if (!el) return false;
    try {
      if (typeof el.scrollIntoView === "function") {
        el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      }
    } catch (_) {
      try { el.scrollIntoView(); } catch (__) {}
    }
    await sleep(30);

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
        clientX: cx,
        clientY: cy,
        button: 0,
      };
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerdown", common));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent(new MouseEvent("mousedown", common));
      }
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerup", common));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent(new MouseEvent("mouseup", common));
      }
      if (typeof el.click === "function") el.click();
      return true;
    } catch (_) {
      try {
        if (typeof el.click === "function") el.click();
        return true;
      } catch (__) {
        return false;
      }
    }
  }

  // ----------------------------------------------------
  // 4. 视频模式 / 画幅 / 格式自动切换（不强制时长芯片）
  // ----------------------------------------------------
  async function ensureVideoModeSelected({ sendToExtension = null, shouldAbort = null } = {}) {
    if (isVideoModeSelected()) return true;
    dismissBlockingPopups();

    let videoItem = null;
    for (let attempt = 1; attempt <= 4; attempt++) {
      if (typeof shouldAbort === "function" && shouldAbort()) {
        throw new Error("任务已手动停止");
      }
      if (isVideoModeSelected()) return true;
      if (attempt >= 2) {
        pressEscapeKey();
        if (typeof sendToExtension === "function") {
          try { await sendToExtension("focusMyTab", { silent: true }, 4000); } catch (_) {}
        }
        await sleep(200);
      }
      const plusBtn = findPlusButton();
      if (!plusBtn) {
        await sleep(400);
        continue;
      }
      await smartClick(plusBtn, { allowNative: attempt >= 3, sendToExtension });
      videoItem = await waitForCondition(findVideoMenuItemInPanels, 3200, 120, shouldAbort);
      if (videoItem) break;
      if (isVideoModeSelected()) return true;

      const toolsSub = findToolsSubmenuItemInPanels();
      if (toolsSub) {
        await smartClick(toolsSub, { allowNative: attempt >= 3, sendToExtension });
        videoItem = await waitForCondition(findVideoMenuItemInPanels, 3500, 120, shouldAbort);
        if (videoItem) break;
        if (isVideoModeSelected()) return true;
      }
      pressEscapeKey();
      await sleep(600);
    }

    if (!videoItem) {
      throw new Error("打开 '+' 菜单后未找到「创作视频」选项（请确认当前账号已开放 Gemini 视频生成功能）");
    }

    await smartClick(videoItem, { allowNative: false, sendToExtension });
    let entered = await waitForCondition(() => isVideoModeSelected(), 6000, 120, shouldAbort);
    if (!entered) {
      await smartClick(videoItem, { allowNative: true, sendToExtension });
      entered = await waitForCondition(() => isVideoModeSelected(), 6000, 120, shouldAbort);
    }
    if (!entered) {
      throw new Error("点击「创作视频」后未进入视频创作模式");
    }
    return true;
  }

  async function ensureAspectRatioSelected(targetRatio, { sendToExtension = null, shouldAbort = null } = {}) {
    const want = normalizeAspectRatio(targetRatio, "9:16");
    const chip = await waitForCondition(findAspectRatioChip, 4500, 150, shouldAbort);
    if (!chip) {
      gvWarn(`未检测到宽高比芯片，跳过切换至 ${want}`);
      return { ok: false, skipped: true, ratio: want };
    }
    if (chipMatchesAspectRatio(chip, want)) {
      return { ok: true, already: true, ratio: want };
    }

    const findOpt = () => {
      const panels = listVisibleMenuPanels();
      const targetJslog = want === "9:16" ? "316864" : "316863";
      const textPats = want === "9:16" ? ["9:16", "纵向", "竖屏", "portrait"] : ["16:9", "横向", "横屏", "landscape"];
      const iconPats = want === "9:16" ? ["crop_9_16"] : ["crop_16_9"];
      const sel = '[role="menuitemradio"], [role="menuitem"], button[role="menuitemradio"], button[role="menuitem"]';
      for (const p of panels) {
        const byJslog = findFirstVisible([`[jslog*="${targetJslog}"]`], p);
        if (byJslog) return byJslog;
        const byMatch = findByTextAndIcon(sel, textPats, iconPats, p);
        if (byMatch) return byMatch;
      }
      return null;
    };

    await smartClick(chip, { allowNative: false, sendToExtension });
    let opt = await waitForCondition(findOpt, 3500, 120, shouldAbort);
    if (!opt) {
      await smartClick(chip, { allowNative: true, sendToExtension });
      opt = await waitForCondition(findOpt, 3500, 120, shouldAbort);
    }
    if (!opt) {
      pressEscapeKey();
      gvWarn(`打开宽高比菜单后未找到 ${want} 选项`);
      return { ok: false, skipped: false, ratio: want };
    }

    await smartClick(opt, { allowNative: false, sendToExtension });
    const applied = await waitForCondition(() => {
      const curChip = findAspectRatioChip();
      return chipMatchesAspectRatio(curChip, want);
    }, 4000, 120, shouldAbort);
    return { ok: Boolean(applied), already: false, ratio: want };
  }

  async function ensureVideoFormatSelected({ enabled = true, sendToExtension = null, shouldAbort = null } = {}) {
    if (!enabled) return { ok: true, skipped: true };
    const chip = findFormatChip();
    if (!chip) {
      // 并非所有 Gemini 账号/版本都显示「格式 (GIF/视频)」按钮，缺失时平滑跳过绝不报错
      return { ok: true, skipped: true };
    }
    if (chipMatchesVideoFormat(chip)) {
      return { ok: true, already: true };
    }

    const findOpt = () => {
      const panels = listVisibleMenuPanels();
      const sel = '[role="menuitemradio"], [role="menuitem"], button[role="menuitemradio"], button[role="menuitem"]';
      for (const p of panels) {
        const byJslog = findFirstVisible(['[jslog*="354352"]'], p);
        if (byJslog) return byJslog;
        const byMatch = findByTextAndIcon(sel, ["视频", "video"], ["drive_video"], p, ["gif"]);
        if (byMatch) return byMatch;
      }
      return null;
    };

    await smartClick(chip, { allowNative: false, sendToExtension });
    let opt = await waitForCondition(findOpt, 3000, 120, shouldAbort);
    if (!opt) {
      await smartClick(chip, { allowNative: true, sendToExtension });
      opt = await waitForCondition(findOpt, 3000, 120, shouldAbort);
    }
    if (!opt) {
      pressEscapeKey();
      return { ok: true, skipped: true };
    }
    await smartClick(opt, { allowNative: false, sendToExtension });
    await waitForCondition(() => chipMatchesVideoFormat(findFormatChip()), 3500, 120, shouldAbort);
    return { ok: true, already: false };
  }

  // ----------------------------------------------------
  // 5. 图片解析与 4 层上传 + JSON 导入解析
  // ----------------------------------------------------
  function parseImportedJsonText(rawText, defaultRatio = "9:16") {
    const txt = String(rawText || "").trim();
    if (!txt) throw new Error("导入内容为空");
    const parsed = JSON.parse(txt);
    const list = [];

    const pushItem = (obj, idx) => {
      if (!obj || typeof obj !== "object") return;
      const prompt = String(obj.prompt || obj.text || obj.positive_prompt || obj.description || "").trim();
      if (!prompt) return;
      const refs = Array.isArray(obj.reference_images)
        ? obj.reference_images
        : Array.isArray(obj.images)
        ? obj.images
        : [];
      list.push({
        task_id: String(obj.task_id || `gemini_local_${Date.now()}_${idx}`),
        segment_name: String(obj.segment_name || obj.name || obj.title || `任务_${idx + 1}`),
        prompt,
        duration: Number(obj.duration || 8),
        aspect_ratio: normalizeAspectRatio(obj.aspect_ratio || obj.ratio || "", defaultRatio),
        reference_images: refs,
        local_image_path: String(obj.local_image_path || obj.image_path || ""),
        image_data_url: String(obj.image_data_url || ""),
        image_filename: String(obj.image_filename || obj.image || ""),
        target_video_path: String(obj.target_video_path || obj.download_path || ""),
        download_path: String(obj.download_path || obj.target_video_path || ""),
        status: "pending",
        message: "",
      });
    };

    if (Array.isArray(parsed)) {
      parsed.forEach((it, i) => {
        if (Array.isArray(it?.tasks)) it.tasks.forEach((sub, j) => pushItem(sub, i * 100 + j));
        else if (Array.isArray(it?.segments)) it.segments.forEach((sub, j) => pushItem(sub, i * 100 + j));
        else pushItem(it, i);
      });
    } else if (Array.isArray(parsed.tasks)) {
      parsed.tasks.forEach((it, i) => pushItem(it, i));
    } else if (Array.isArray(parsed.segments)) {
      parsed.segments.forEach((it, i) => pushItem(it, i));
    } else if (Array.isArray(parsed.batches)) {
      parsed.batches.forEach((b, i) => {
        const sub = Array.isArray(b?.tasks) ? b.tasks : Array.isArray(b?.segments) ? b.segments : [];
        sub.forEach((it, j) => pushItem(it, i * 100 + j));
      });
    } else if (Array.isArray(parsed.projects)) {
      parsed.projects.forEach((p, i) => {
        const sub = Array.isArray(p?.tasks) ? p.tasks : Array.isArray(p?.segments) ? p.segments : [];
        sub.forEach((it, j) => pushItem(it, i * 100 + j));
      });
    } else {
      pushItem(parsed, 0);
    }

    if (!list.length) {
      throw new Error("未在 JSON 中找到包含 prompt 的有效任务");
    }
    return list;
  }

  function basenameFromPath(p) {
    const s = String(p || "").replace(/\\/g, "/");
    const parts = s.split("/");
    return parts[parts.length - 1] || "ref.png";
  }

  function dataUrlToFile(dataUrl, fileName) {
    const parts = String(dataUrl || "").split(",");
    if (parts.length < 2) throw new Error("无效图片 DataURL");
    const mimeMatch = parts[0].match(/data:([^;]+);/i);
    const mime = mimeMatch ? mimeMatch[1] : "image/png";
    const binStr = atob(parts[1]);
    const u8 = new Uint8Array(binStr.length);
    for (let i = 0; i < binStr.length; i++) u8[i] = binStr.charCodeAt(i);
    const cleanName = String(fileName || "ref.png").replace(/[\\/:*?"<>|]+/g, "_");
    return new File([u8], cleanName, { type: mime, lastModified: Date.now() });
  }

  function arrayBufferToBase64(ab) {
    const bytes = new Uint8Array(ab);
    const CHUNK = 0x8000;
    const parts = [];
    for (let i = 0; i < bytes.length; i += CHUNK) {
      parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK)));
    }
    return btoa(parts.join(""));
  }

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
      for (const it of task.reference_images) {
        pushPath(typeof it === "string" ? it : it?.local_image_path || it?.path || it?.local_path || "");
      }
    }
    if (Array.isArray(task.images)) {
      for (const it of task.images) {
        pushPath(typeof it === "string" ? it : it?.local_image_path || it?.path || it?.local_path || "");
      }
    }
    if (!out.length && task.local_image_path) {
      pushPath(task.local_image_path);
    }
    return out;
  }

  function countPendingComposerImages() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return 0;
    const wrapper = scope.parentElement && !isInSidebar(scope.parentElement) ? scope.parentElement : scope;
    const imgs = Array.from(wrapper.querySelectorAll("img")).filter(
      (img) => !isInOwnPanel(img) && isElementVisible(img)
    );
    const removeBtns = Array.from(
      wrapper.querySelectorAll(
        'button[aria-label*="移除"], button[aria-label*="删除"], button[aria-label*="Remove" i], button[aria-label*="Delete" i]'
      )
    ).filter((b) => !isInOwnPanel(b) && isElementVisible(b));
    return Math.max(removeBtns.length, imgs.filter((im) => /^(blob:|data:image\/|https:\/\/)/i.test(String(im.src || ""))).length);
  }

  function hasPendingComposerUploadSpinner() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return false;
    const wrapper = scope.parentElement && !isInSidebar(scope.parentElement) ? scope.parentElement : scope;
    const spinners = wrapper.querySelectorAll(
      '[role="progressbar"], [aria-busy="true"], mat-spinner, mat-progress-spinner, [class*="animate-spin"], [class*="uploading"]'
    );
    for (const s of spinners) {
      if (!isInOwnPanel(s) && isElementVisible(s)) return true;
    }
    return false;
  }

  async function clearComposerStalePreviews() {
    const scope = findComposerRoot() || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return;
    const wrapper = scope.parentElement && !isInSidebar(scope.parentElement) ? scope.parentElement : scope;
    for (let guard = 0; guard < 12; guard++) {
      const btn = findFirstVisible(
        [
          'button[aria-label*="移除图片"]',
          'button[aria-label*="移除附件"]',
          'button[aria-label*="移除"]',
          'button[aria-label*="Remove image" i]',
          'button[aria-label*="Remove attachment" i]',
          'button[aria-label*="Remove file" i]',
          'button[aria-label*="Delete image" i]',
        ],
        wrapper
      );
      if (!btn || isInSidebar(btn)) break;
      try {
        btn.click();
      } catch (_) {}
      await sleep(160);
    }
  }

  function findComposerFileInput() {
    const scope = findComposerRoot();
    const candidates = [];
    if (scope) {
      candidates.push(...queryAllDeep('input[type="file"]', scope));
      if (scope.parentElement && !isInSidebar(scope.parentElement)) {
        candidates.push(...queryAllDeep('input[type="file"]', scope.parentElement));
      }
    }
    if (!candidates.length && typeof document !== "undefined") {
      candidates.push(...queryAllDeep('input[type="file"]'));
    }
    const filtered = candidates.filter((el) => !isInOwnPanel(el) && !isInSidebar(el));
    if (!filtered.length) return null;
    return filtered.find((el) => el.hasAttribute && el.hasAttribute("multiple")) || filtered[0];
  }

  function getVideoSrc(videoEl) {
    if (!videoEl) return "";
    const direct = String(videoEl.currentSrc || videoEl.src || (videoEl.getAttribute && videoEl.getAttribute("src")) || "").trim();
    if (direct) return direct;
    const sourceEl = videoEl.querySelector && videoEl.querySelector("source[src]");
    if (sourceEl) {
      return String(sourceEl.src || (sourceEl.getAttribute && sourceEl.getAttribute("src")) || "").trim();
    }
    return "";
  }

  function listPageVideos() {
    if (typeof document === "undefined") return [];
    return queryAllDeep("video").filter((v) => !isInOwnPanel(v));
  }

  function isVideoReady(videoEl) {
    const src = getVideoSrc(videoEl);
    if (!src || !/^(https:|blob:)/i.test(src)) return false;
    return (
      Number(videoEl.readyState || 0) >= 1 ||
      Number(videoEl.videoWidth || 0) > 0 ||
      Number(videoEl.duration || 0) > 0
    );
  }

  function getTaskDisplayFilename(t) {
    if (!t || typeof t !== "object") return "gemini_video.mp4";
    if (t.video_filename) return String(t.video_filename);
    if (t.target_video_path) {
      const parts = String(t.target_video_path).replace(/\\/g, "/").split("/");
      const last = parts[parts.length - 1];
      if (last) return last.toLowerCase().endsWith(".mp4") ? last : `${last}.mp4`;
    }
    const base = String(t.segment_name || t.name || t.task_id || "gemini_video").replace(/[\\/:*?"<>|\r\n\t]+/g, "_");
    return base.toLowerCase().endsWith(".mp4") ? base : `${base}.mp4`;
  }

  function deriveSafeProjectFolderName(meta) {
    let raw = String((meta && meta.project_name) || "").trim();
    if (!raw && meta && meta.target_video_path) {
      const parts = String(meta.target_video_path).replace(/\\/g, "/").split("/").filter(Boolean);
      const idx = parts.findIndex((p) => p.toLowerCase() === "videos");
      if (idx >= 1) raw = parts[idx - 1];
      else if (parts.length >= 2) raw = parts[parts.length - 2];
    }
    const safe = String(raw || "Gemini_Videos").replace(/[\\/:*?"<>|\r\n\t]+/g, "_").replace(/[.\s]+$/, "").trim();
    return safe || "Gemini_Videos";
  }

  // ----------------------------------------------------
  // 6. 浏览器端运行时初始化（复用 gemini-music-ui.js 单 WS 桥接）
  // ----------------------------------------------------
  function initGeminiVideoAgent() {
    if (!isBrowser) return;
    if (window.__FLOWCUE_GEMINI_VIDEO_INIT__) return;
    window.__FLOWCUE_GEMINI_VIDEO_INIT__ = true;

    installVideoBlobObserver();

    const settings = {
      defaultAspectRatio: "9:16",
      ensureVideoFormat: true,
      autoNewChat: true,
      waitTimeoutMin: 8,
      retryOnTempError: 2,
    };
    const state = {
      isRunning: false,
      tasks: [],
      history: [],
      currentIndex: 0,
      logs: [],
      cooldownUntil: 0,
      cooldownReason: "",
    };

    const localImageMap = new Map();
    const pendingReads = new Map();
    const pendingChunks = new Map();
    let isStopRequested = false;
    let isDrainStopRequested = false;
    let isPaused = false;
    let runningPromise = null;
    let currentTaskPhase = "idle";
    let currentActiveTask = null;
    let liveStatusText = "空闲就绪";
    let manualDownloadBusy = false;

    function getBridge() {
      return window.__FLOWCUE_GEMINI_BRIDGE__ || null;
    }

    function sendToExtension(action, payload = {}, timeoutMs = 45000) {
      const b = getBridge();
      if (b && typeof b.sendToExtension === "function") {
        return b.sendToExtension(action, payload, timeoutMs);
      }
      return Promise.resolve({ ok: false, error: "gemini_bridge_unavailable" });
    }

    function sendWs(obj) {
      const b = getBridge();
      if (b && typeof b.sendWs === "function") return b.sendWs(obj);
      return false;
    }

    function isDesktopConnected() {
      const b = getBridge();
      return Boolean(b && typeof b.isConnected === "function" && b.isConnected());
    }

    function getMediaConfig() {
      const b = getBridge();
      if (b && typeof b.getMediaConfig === "function") return b.getMediaConfig();
      return { mediaHttpUrl: "", mediaToken: "", isSecondaryTab: false, serverClientId: "" };
    }

    function pushLog(msg, level = "info") {
      const ts = new Date().toTimeString().slice(0, 8);
      state.logs.push({ ts, msg, level });
      if (state.logs.length > MAX_LOG_LINES) state.logs.splice(0, state.logs.length - MAX_LOG_LINES);
      if (level === "error" || level === "warn") gvWarn(msg);
      else gvLog(msg);
      renderLogs();
    }

    function showToast(msg, duration = 3000) {
      try {
        let el = document.getElementById("fc-gemini-toast");
        if (!el) {
          el = document.createElement("div");
          el.id = "fc-gemini-toast";
          el.style.cssText =
            "position:fixed;top:16px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#0F172A;color:#F8FAFC;padding:9px 18px;border-radius:10px;font-size:13px;font-weight:600;box-shadow:0 8px 24px rgba(15,23,42,.35);border:1px solid rgba(6,182,212,.55);transition:opacity .25s;pointer-events:none;";
          document.body.appendChild(el);
        }
        el.textContent = String(msg || "");
        el.style.opacity = "1";
        clearTimeout(el._t);
        el._t = setTimeout(() => {
          el.style.opacity = "0";
        }, duration);
      } catch (_) {}
    }

    function loadSettings() {
      try {
        const raw = localStorage.getItem(SETTINGS_KEY);
        if (raw) {
          const obj = JSON.parse(raw);
          if (obj && typeof obj === "object") {
            settings.defaultAspectRatio = normalizeAspectRatio(obj.defaultAspectRatio, "9:16");
            settings.ensureVideoFormat = obj.ensureVideoFormat !== false;
            settings.autoNewChat = obj.autoNewChat !== false;
            settings.waitTimeoutMin = Math.max(3, Math.min(20, Number(obj.waitTimeoutMin) || 8));
            settings.retryOnTempError = Math.max(0, Math.min(5, Number(obj.retryOnTempError ?? 2)));
          }
        }
      } catch (_) {}
    }

    function saveSettings() {
      try {
        localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
      } catch (_) {}
    }

    function loadCooldownState() {
      try {
        const raw = localStorage.getItem(COOLDOWN_KEY);
        if (!raw) return;
        const p = JSON.parse(raw);
        const until = Number(p?.cooldownUntil || 0);
        if (until > Date.now()) {
          state.cooldownUntil = until;
          state.cooldownReason = String(p?.cooldownReason || "Gemini 视频生成额度已达上限");
        } else {
          state.cooldownUntil = 0;
          state.cooldownReason = "";
        }
      } catch (_) {}
    }

    function saveCooldownState(untilMs, reason) {
      state.cooldownUntil = Number(untilMs || 0);
      state.cooldownReason = String(reason || "");
      try {
        localStorage.setItem(
          COOLDOWN_KEY,
          JSON.stringify({
            cooldownUntil: state.cooldownUntil,
            cooldownReason: state.cooldownReason,
          })
        );
      } catch (_) {}
      updateFabBadge();
    }

    function clearCooldownState() {
      saveCooldownState(0, "");
    }

    function isLocalCooldownActive() {
      if (state.cooldownUntil && Date.now() >= state.cooldownUntil) {
        clearCooldownState();
        return false;
      }
      return Boolean(state.cooldownUntil && state.cooldownUntil > Date.now());
    }

    function loadLocalState() {
      loadSettings();
      loadCooldownState();
      try {
        const raw = localStorage.getItem(STATE_KEY);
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
        localStorage.setItem(
          STATE_KEY,
          JSON.stringify({ tasks: slimTasks, history: slimHist, currentIndex: state.currentIndex })
        );
      } catch (_) {}
    }

    function upsertHistoryTask(taskObj) {
      if (!taskObj || typeof taskObj !== "object") return;
      const snap = { ...taskObj, _blob: undefined, video_filename: getTaskDisplayFilename(taskObj), updated_at: Date.now() };
      const tid = snap.task_id || "";
      const idx = state.history.findIndex(
        (h) => (tid && h.task_id === tid) || (snap.target_video_path && h.target_video_path === snap.target_video_path)
      );
      if (idx >= 0) state.history[idx] = { ...state.history[idx], ...snap };
      else {
        state.history.unshift(snap);
        if (state.history.length > MAX_HISTORY_ITEMS) state.history.length = MAX_HISTORY_ITEMS;
      }
    }

    function persistLastTaskMeta(task) {
      if (!task || typeof task !== "object") return;
      const slim = {
        task_id: String(task.task_id || ""),
        batch_id: String(task.batch_id || ""),
        project_name: String(task.project_name || ""),
        segment_name: String(task.segment_name || task.name || ""),
        video_filename: getTaskDisplayFilename(task),
        target_video_path: String(task.target_video_path || ""),
        download_path: String(task.download_path || task.target_video_path || ""),
        updated_at: Date.now(),
      };
      const raw = JSON.stringify(slim);
      try { sessionStorage.setItem(LAST_TASK_KEY, raw); } catch (_) {}
      try { localStorage.setItem(LAST_TASK_KEY, raw); } catch (_) {}
    }

    function readLastTaskMeta() {
      try {
        const s = sessionStorage.getItem(LAST_TASK_KEY) || localStorage.getItem(LAST_TASK_KEY);
        if (s) return JSON.parse(s);
      } catch (_) {}
      return null;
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
      try {
        raw = sessionStorage.getItem(RESUME_KEY) || localStorage.getItem(RESUME_KEY);
      } catch (_) {}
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

    function getStatusSnapshot() {
      const cooling = isLocalCooldownActive();
      const b = getBridge();
      const probe = b && typeof b.probeGeminiPageState === "function" ? b.probeGeminiPageState(Boolean(runningPromise)) : { logged_in: true };
      let quotaText = "🟢 Gemini 就绪";
      if (probe.logged_in === false) {
        quotaText = "🔒 未登录 Gemini";
      } else if (cooling) {
        const dt = new Date(state.cooldownUntil);
        const mm = String(dt.getMonth() + 1).padStart(2, "0");
        const dd = String(dt.getDate()).padStart(2, "0");
        const hh = String(dt.getHours()).padStart(2, "0");
        const mi = String(dt.getMinutes()).padStart(2, "0");
        quotaText = `❄️ 冷却至 ${mm}-${dd} ${hh}:${mi}`;
      } else if (runningPromise) {
        quotaText = `⚡ ${liveStatusText}`;
      }
      return {
        video_busy: Boolean(runningPromise),
        gemini_cooldown: cooling,
        gemini_cooldown_until: cooling ? Math.floor(state.cooldownUntil / 1000) : 0,
        gemini_cooldown_reason: cooling ? state.cooldownReason : "",
        quota_text: quotaText,
      };
    }

    function readLocalImageViaWs(filePath) {
      return new Promise((resolve) => {
        if (!isDesktopConnected()) {
          resolve(null);
          return;
        }
        const reqId = `gv_img_${Math.random().toString(36).slice(2, 9)}`;
        const timer = setTimeout(() => {
          pendingReads.delete(reqId);
          resolve(null);
        }, 25000);
        pendingReads.set(reqId, (msg) => {
          clearTimeout(timer);
          pendingReads.delete(reqId);
          resolve(msg);
        });
        sendWs({ action: "read_local_image", request_id: reqId, path: String(filePath || "") });
      });
    }

    function sendVideoChunkViaWs(payload, timeoutMs = 45000) {
      return new Promise((resolve) => {
        if (!isDesktopConnected()) {
          resolve({ success: false, error: "WebSocket 未连接" });
          return;
        }
        const reqId = `gv_chk_${Math.random().toString(36).slice(2, 9)}_${Date.now().toString(36)}`;
        const timer = setTimeout(() => {
          pendingChunks.delete(reqId);
          resolve({ success: false, error: "桌面分片写入超时" });
        }, timeoutMs);
        pendingChunks.set(reqId, (resp) => {
          clearTimeout(timer);
          pendingChunks.delete(reqId);
          resolve(resp || { success: false, error: "空响应" });
        });
        sendWs({ type: "flow_video_chunk", request_id: reqId, ...payload });
      });
    }

    async function resolveTaskImagesToFiles(task) {
      const files = [];
      const localPaths = [];

      if (task.image_data_url) {
        const fname = task.image_filename || basenameFromPath(task.local_image_path) || "first_frame.png";
        files.push(dataUrlToFile(task.image_data_url, fname));
        if (task.local_image_path) localPaths.push(task.local_image_path);
        return { files, localPaths };
      }

      const paths = extractOrderedImagePaths(task);
      const { mediaHttpUrl, mediaToken } = getMediaConfig();

      for (let i = 0; i < paths.length; i++) {
        const p = paths[i];
        const fname = basenameFromPath(p);
        localPaths.push(p);

        // 1) 单机已选本地目录映射
        const mapped = localImageMap.get(fname.toLowerCase());
        if (mapped) {
          files.push(mapped);
          continue;
        }
        // 2) 桌面端回环 HTTP 读图
        if (mediaHttpUrl && mediaToken) {
          try {
            const resp = await sendToExtension("fetchDesktopLocalImage", { mediaHttpUrl, mediaToken, path: p }, 30000);
            if (resp && resp.ok && resp.dataUrl) {
              files.push(dataUrlToFile(resp.dataUrl, resp.name || fname));
              continue;
            }
          } catch (_) {}
        }
        // 3) 桌面端 WS 读图
        if (isDesktopConnected()) {
          const wsResp = await readLocalImageViaWs(p);
          if (wsResp && wsResp.success && (wsResp.data_url || wsResp.data)) {
            const durl = wsResp.data_url || (String(wsResp.data).startsWith("data:") ? wsResp.data : `data:${wsResp.mime || "image/png"};base64,${wsResp.data}`);
            files.push(dataUrlToFile(durl, wsResp.filename || fname));
            continue;
          }
        }
        // 4) 扩展 background readLocalImage
        const extResp = await sendToExtension("readLocalImage", { path: p }, 30000);
        if (extResp && (extResp.dataUrl || extResp.data_url)) {
          files.push(dataUrlToFile(extResp.dataUrl || extResp.data_url, extResp.filename || fname));
          continue;
        }
        throw new Error(`无法读取参考图 ${fname}`);
      }

      if (!files.length && task.image_filename) {
        const mapped = localImageMap.get(String(task.image_filename).toLowerCase());
        if (mapped) files.push(mapped);
      }

      return { files, localPaths };
    }

    async function waitForComposerImagesSettled(expectedCount, shouldAbort, timeoutMs = 45000) {
      const deadline = Date.now() + timeoutMs;
      let stable = 0;
      while (Date.now() < deadline) {
        if (typeof shouldAbort === "function" && shouldAbort()) return false;
        const cnt = countPendingComposerImages();
        const spinning = hasPendingComposerUploadSpinner();
        if (cnt >= expectedCount && !spinning) {
          stable++;
          if (stable >= 2) return true;
        } else {
          stable = 0;
        }
        await sleep(400);
      }
      return countPendingComposerImages() >= expectedCount && !hasPendingComposerUploadSpinner();
    }

    async function attachImagesToComposer(task, shouldAbort) {
      const { files, localPaths } = await resolveTaskImagesToFiles(task);
      if (!files.length && !localPaths.length) return { ok: true, count: 0 };

      await clearComposerStalePreviews();
      await sleep(200);
      const baselineCount = countPendingComposerImages();
      const targetCount = baselineCount + Math.max(files.length, localPaths.length);

      // 通道 1：<input type="file"> DataTransfer
      if (files.length > 0) {
        const inp = findComposerFileInput();
        if (inp) {
          try {
            const dt = new DataTransfer();
            files.forEach((f) => dt.items.add(f));
            const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "files");
            if (desc && desc.set) desc.set.call(inp, dt.files);
            else inp.files = dt.files;
            inp.dispatchEvent(new Event("input", { bubbles: true }));
            inp.dispatchEvent(new Event("change", { bubbles: true }));
            if (await waitForComposerImagesSettled(targetCount, shouldAbort, 20000)) {
              return { ok: true, count: files.length, method: "file_input" };
            }
          } catch (_) {}
        }
      }

      // 通道 2：ClipboardEvent('paste')
      const editor = findPromptInput();
      if (files.length > 0 && editor && typeof ClipboardEvent === "function") {
        try {
          editor.focus();
          const dt = new DataTransfer();
          files.forEach((f) => dt.items.add(f));
          editor.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt }));
          if (await waitForComposerImagesSettled(targetCount, shouldAbort, 18000)) {
            return { ok: true, count: files.length, method: "paste" };
          }
        } catch (_) {}
      }

      // 通道 3：DragEvent('drop')
      const dropTarget = findPromptInput() || findComposerRoot();
      if (files.length > 0 && dropTarget && typeof DragEvent === "function") {
        try {
          const dt = new DataTransfer();
          files.forEach((f) => dt.items.add(f));
          dropTarget.dispatchEvent(new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt }));
          dropTarget.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt }));
          dropTarget.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
          if (await waitForComposerImagesSettled(targetCount, shouldAbort, 18000)) {
            return { ok: true, count: files.length, method: "drop" };
          }
        } catch (_) {}
      }

      // 通道 4：CDP 原生文件控件注入（零拷贝绝对路径）
      if (localPaths.length > 0) {
        const inp = findComposerFileInput();
        if (inp) {
          inp.setAttribute("data-flowcue-gem-upload", "1");
          const resp = await sendToExtension(
            "nativeFileInputUpload",
            { paths: localPaths, selector: "input[data-flowcue-gem-upload='1'], input[type='file']", force: true },
            45000
          );
          if (resp && !resp.error && (await waitForComposerImagesSettled(targetCount, shouldAbort, 35000))) {
            return { ok: true, count: localPaths.length, method: "cdp_file_input" };
          }
        }
      }

      throw new Error("首帧/参考图上传到 Gemini 失败（已尝试 4 种上传通道）");
    }

    async function writeTextToInput(editor, text) {
      const val = String(text || "").trim();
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
      await sleep(60);
      let inserted = false;
      try {
        inserted = document.execCommand("insertText", false, val);
      } catch (_) {
        inserted = false;
      }
      if (!inserted || !normText(editor.textContent)) {
        editor.textContent = val;
      }
      try {
        editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, data: val, inputType: "insertText" }));
      } catch (_) {
        editor.dispatchEvent(new Event("input", { bubbles: true }));
      }
      editor.dispatchEvent(new Event("change", { bubbles: true }));
      await sleep(220);
    }

    async function submitPromptAndVerify(promptText, baselineResponseCount, shouldAbort) {
      const editor = await waitForCondition(findPromptInput, 10000, 180, shouldAbort);
      if (!editor) throw new Error("未找到 Gemini 视频提示词输入框");
      await writeTextToInput(editor, promptText);

      const hasSubmitted = () => {
        const cur = findPromptInput();
        const emptyNow = cur && !normText(cur.textContent);
        return Boolean(
          emptyNow ||
            isGenerating() ||
            getResponseContainers().length > baselineResponseCount ||
            /\/app\/[^/?#]+/i.test(String(location.pathname || ""))
        );
      };

      for (let attempt = 1; attempt <= 3; attempt++) {
        if (typeof shouldAbort === "function" && shouldAbort()) throw new Error("任务已手动停止");
        const sendBtn = await waitForCondition(findSendButton, 5000, 150, shouldAbort);
        if (sendBtn && isButtonEnabled(sendBtn)) {
          await smartClick(sendBtn, { allowNative: attempt >= 3, sendToExtension });
        } else {
          editor.focus();
          editor.dispatchEvent(
            new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true })
          );
          if (attempt >= 2) {
            await sendToExtension("nativeKeyPress", { key: "Enter" }, 6000).catch(() => {});
          }
        }
        const ok = await waitForCondition(hasSubmitted, 4000, 180, shouldAbort);
        if (ok) return true;
        await sleep(500);
      }
      gvWarn("未检测到明确发送确认信号，继续轮询视频结果...");
      return true;
    }

    async function extractVideoBlob(videoEl, videoSrc) {
      // 1) Blob 旁路缓存
      if (videoSrc.startsWith("blob:")) {
        const cached = findCachedVideoBlobByUrl(videoSrc);
        if (cached && cached.size >= MIN_REAL_VIDEO_BLOB_BYTES) return cached;
      }
      // 2) 页面内 fetch（带登录态 Cookie）
      try {
        const resp = await fetch(videoSrc, { credentials: videoSrc.startsWith("blob:") ? "same-origin" : "include" });
        if (resp.ok) {
          const blob = await resp.blob();
          if (blob && blob.size >= MIN_REAL_VIDEO_BLOB_BYTES) return blob;
        }
      } catch (_) {}
      // 3) SW 后台 fetchFlowVideoBase64 绕跨域
      if (/^https:\/\//i.test(videoSrc)) {
        const r = await sendToExtension("fetchFlowVideoBase64", { url: videoSrc }, 185000);
        if (r && r.ok && r.base64) {
          const bin = atob(r.base64);
          const u8 = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
          const blob = new Blob([u8], { type: "video/mp4" });
          if (blob.size >= MIN_REAL_VIDEO_BLOB_BYTES) return blob;
        }
      }
      throw new Error("无法提取有效视频数据（文件过小或受跨域限制）");
    }

    async function saveBlobToDesktop(blob, targetPath, onProgress) {
      const { mediaHttpUrl, mediaToken } = getMediaConfig();
      const ab = await blob.arrayBuffer();
      const totalMb = (ab.byteLength / (1024 * 1024)).toFixed(2);
      const CHUNK_BYTES = 384 * 1024;

      if (mediaHttpUrl && mediaToken) {
        let uploadId = "";
        try {
          const st = await sendToExtension(
            "uploadVideoChunkHttp",
            { mediaHttpUrl, mediaToken, phase: "start", targetPath, platform: "gemini" },
            25000
          );
          if (!st || !st.success || !st.upload_id) throw new Error(st?.error || "初始化 HTTP 分片上传失败");
          uploadId = st.upload_id;
          for (let off = 0; off < ab.byteLength; off += CHUNK_BYTES) {
            const end = Math.min(off + CHUNK_BYTES, ab.byteLength);
            const b64 = arrayBufferToBase64(ab.slice(off, end));
            const ck = await sendToExtension(
              "uploadVideoChunkHttp",
              { mediaHttpUrl, mediaToken, phase: "chunk", uploadId, dataBase64: b64 },
              60000
            );
            if (!ck || !ck.success) throw new Error(ck?.error || "HTTP 分片写入失败");
            const pct = Math.min(100, Math.floor((end / Math.max(1, ab.byteLength)) * 100));
            onProgress?.(`正在直存目标路径 (${pct}% · ${totalMb} MB)...`);
          }
          const fin = await sendToExtension(
            "uploadVideoChunkHttp",
            { mediaHttpUrl, mediaToken, phase: "finish", uploadId },
            45000
          );
          if (!fin || !fin.success) throw new Error(fin?.error || "HTTP 落盘校验失败");
          return { success: true, saved_path: fin.saved_path || targetPath, size: fin.size || ab.byteLength };
        } catch (httpErr) {
          if (uploadId) {
            sendToExtension("uploadVideoChunkHttp", { mediaHttpUrl, mediaToken, phase: "abort", uploadId }, 8000).catch(() => {});
          }
          pushLog(`⚠️ HTTP 分片直传失败，切换 WS 直传: ${httpErr?.message || httpErr}`, "warn");
        }
      }

      if (!isDesktopConnected()) return { success: false, error: "桌面端未连接" };
      let uploadId = "";
      try {
        const st = await sendVideoChunkViaWs({ phase: "start", target_path: targetPath, platform: "gemini" }, 25000);
        if (!st || !st.success || !st.upload_id) throw new Error(st?.error || "初始化 WS 分片上传失败");
        uploadId = st.upload_id;
        for (let off = 0; off < ab.byteLength; off += CHUNK_BYTES) {
          const end = Math.min(off + CHUNK_BYTES, ab.byteLength);
          const b64 = arrayBufferToBase64(ab.slice(off, end));
          const ck = await sendVideoChunkViaWs({ phase: "chunk", upload_id: uploadId, data: b64 }, 45000);
          if (!ck || !ck.success) throw new Error(ck?.error || "WS 分片写入失败");
        }
        const fin = await sendVideoChunkViaWs({ phase: "finish", upload_id: uploadId }, 45000);
        if (!fin || !fin.success) throw new Error(fin?.error || "WS 落盘校验失败");
        return { success: true, saved_path: fin.saved_path || targetPath, size: fin.size || ab.byteLength };
      } catch (err) {
        if (uploadId) sendVideoChunkViaWs({ phase: "abort", upload_id: uploadId }, 8000).catch(() => {});
        return { success: false, error: String(err?.message || err) };
      }
    }

    function triggerBrowserBlobDownload(blob, filename) {
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename || "gemini_video.mp4";
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      setTimeout(() => {
        try { a.remove(); } catch (_) {}
        try { URL.revokeObjectURL(url); } catch (_) {}
      }, 5000);
    }

    async function saveVideoResult(videoEl, task, onProgress) {
      const videoSrc = getVideoSrc(videoEl);
      if (!videoSrc) throw new Error("视频元素缺少有效地址");
      const targetPath = String(task.target_video_path || task.download_path || "").trim();
      const fname = getTaskDisplayFilename(task);
      const { mediaHttpUrl, mediaToken } = getMediaConfig();

      // 通道 1：桌面端在线且为 https 地址 -> SW 二进制直传落盘
      if (isDesktopConnected() && targetPath && mediaHttpUrl && mediaToken && /^https:\/\//i.test(videoSrc)) {
        const directRes = await sendToExtension(
          "saveRemoteVideoToDesktopHttp",
          { mediaHttpUrl, mediaToken, url: videoSrc, targetPath, platform: "gemini" },
          185000
        );
        if (directRes && directRes.success) {
          return {
            direct_saved: true,
            saved_path: directRes.saved_path || targetPath,
            file_size: directRes.size || 0,
            video_filename: fname,
          };
        }
        pushLog(`⚠️ 直传落盘未成功 (${directRes?.error || ""})，切换 Blob 提取通道`, "warn");
      }

      const blob = await extractVideoBlob(videoEl, videoSrc);
      if (isDesktopConnected() && targetPath) {
        const saveRes = await saveBlobToDesktop(blob, targetPath, onProgress);
        if (saveRes && saveRes.success) {
          return {
            direct_saved: true,
            saved_path: saveRes.saved_path || targetPath,
            file_size: saveRes.size || blob.size,
            video_filename: fname,
          };
        }
        pushLog(`⚠️ 桌面直存失败 (${saveRes?.error || ""})，回退浏览器下载`, "warn");
      }

      const safeProj = deriveSafeProjectFolderName(task);
      const relPath = `FlowCue_Gemini/${safeProj}/${fname}`;
      if (/^https:\/\//i.test(videoSrc)) {
        const dlRes = await sendToExtension(
          "download",
          { url: videoSrc, filename: relPath, task: { platform: "gemini", task_id: String(task.task_id || ""), download_path: relPath } },
          120000
        );
        if (dlRes && !dlRes.error) {
          return { direct_saved: false, saved_path: relPath, file_size: blob.size, video_filename: fname };
        }
      }
      triggerBrowserBlobDownload(blob, fname);
      return { direct_saved: false, saved_path: fname, file_size: blob.size, video_filename: fname };
    }

    async function startFreshChatForNextTask(shouldAbort) {
      const hasResp = getResponseContainers().length > 0;
      const inExisting = /\/app\/[^/?#]+/i.test(String(location.pathname || ""));
      if (!hasResp && !inExisting) return true;

      const newChatBtn = findFirstVisible([
        'button[data-test-id="new-chat-button"]',
        'side-nav-action-button[data-test-id="new-chat-button"] button',
        'a[href="/app"]',
        'button[aria-label*="发起新对话"]',
        'button[aria-label*="新对话"]',
        'button[aria-label*="New chat" i]',
      ]);
      if (newChatBtn) {
        pushLog("🆕 SPA 切换为新对话...");
        await smartClick(newChatBtn, { allowNative: false, sendToExtension });
        const ok = await waitForCondition(
          () => getResponseContainers().length === 0 && !/\/app\/[^/?#]+/i.test(String(location.pathname || "")) && Boolean(findPromptInput()),
          6000,
          180,
          shouldAbort
        );
        if (ok) {
          await sleep(400);
          return true;
        }
      }
      return false;
    }

    async function executeSingleTask(task, { statusHook = null, retryAttempt = 0 } = {}) {
      const label = task.segment_name || task.name || getTaskDisplayFilename(task);
      const maxRetries = Math.max(0, Number(settings.retryOnTempError ?? 2));
      const waitTimeoutMs = Math.max(3, Number(settings.waitTimeoutMin || 8)) * 60 * 1000;
      const targetRatio = normalizeAspectRatio(task.aspect_ratio, settings.defaultAspectRatio);
      currentActiveTask = task;
      persistLastTaskMeta(task);

      const emit = (st) => {
        if (st && st.phase) currentTaskPhase = String(st.phase);
        try { statusHook?.(st); } catch (_) {}
      };
      const shouldAbort = () => isStopRequested;

      const b = getBridge();
      const probe = b && typeof b.probeGeminiPageState === "function" ? b.probeGeminiPageState(true) : { logged_in: true };
      if (probe.logged_in === false) {
        return {
          status: "failed",
          error_code: "NOT_LOGGED_IN",
          logged_in: false,
          message: probe.login_reason || "Gemini 页面未登录",
        };
      }

      if (retryAttempt === 0) {
        emit({ task_id: task.task_id, status: "running", phase: "accepted", message: `已接单，准备进入创作视频模式 (${targetRatio})...` });
      }

      // 步骤 1：切至「+ -> 创作视频」模式
      await ensureVideoModeSelected({ sendToExtension, shouldAbort });
      if (shouldAbort()) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };

      // 步骤 2：切换画幅（默认纵向 9:16）
      const ratioRes = await ensureAspectRatioSelected(targetRatio, { sendToExtension, shouldAbort });
      pushLog(`📐 [${label}] 目标画幅 ${targetRatio} → ${ratioRes.skipped ? "未见画幅芯片已跳过" : ratioRes.ok ? "已确认" : "未确认"}`);
      if (shouldAbort()) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };

      // 步骤 3：确保「格式 -> 视频」（账号无此按钮时平滑跳过）
      await ensureVideoFormatSelected({ enabled: settings.ensureVideoFormat, sendToExtension, shouldAbort });
      if (shouldAbort()) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };

      // 步骤 4：上传首帧/参考图
      const hasImgs = Boolean(
        task.image_data_url || task.image_filename || extractOrderedImagePaths(task).length > 0
      );
      if (hasImgs) {
        liveStatusText = `上传图片 (${label})`;
        updateFabBadge();
        emit({ task_id: task.task_id, status: "running", phase: "uploading", message: "正在上传首帧/参考图..." });
        try {
          const upRes = await attachImagesToComposer(task, shouldAbort);
          pushLog(`🖼️ [${label}] 图片已就绪 (${upRes.count} 张 · ${upRes.method || "ok"})`);
        } catch (upErr) {
          if (shouldAbort()) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };
          if (retryAttempt < maxRetries && !isDrainStopRequested) {
            pushLog(`🔄 [${label}] 图片上传异常，6s 后重试 (${retryAttempt + 1}/${maxRetries}): ${upErr?.message || upErr}`, "warn");
            await sleep(6000);
            return executeSingleTask(task, { statusHook, retryAttempt: retryAttempt + 1 });
          }
          return { status: "failed", error_code: "UPLOAD_FAILED", message: String(upErr?.message || upErr) };
        }
      }

      // 记录基准视频与响应节点
      const baselineVideoSrcs = new Set(listPageVideos().map(getVideoSrc).filter(Boolean));
      const baselineRespCount = getResponseContainers().length;

      // 步骤 5：写入提示词并提交
      liveStatusText = `提交提示词 (${label})`;
      updateFabBadge();
      emit({ task_id: task.task_id, status: "running", phase: "sending", message: "正在填入提示词并提交..." });
      await submitPromptAndVerify(task.prompt, baselineRespCount, shouldAbort);
      if (shouldAbort()) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };

      // 步骤 6：轮询视频完成与错误识别
      const sentAt = Date.now();
      const deadline = sentAt + waitTimeoutMs;
      let lastHeartbeat = 0;
      let notGenSince = 0;
      let foundVideoEl = null;
      let foundStableSrc = "";
      let foundStableAt = 0;

      liveStatusText = `生成中 (${label})`;
      updateFabBadge();
      emit({ task_id: task.task_id, status: "running", phase: "generating", message: "Gemini 正在生成视频..." });

      while (Date.now() < deadline) {
        if (shouldAbort()) return { status: "stopped", error_code: "STOPPED", message: "任务已手动停止" };

        const vids = listPageVideos();
        for (let i = vids.length - 1; i >= 0; i--) {
          const v = vids[i];
          const src = getVideoSrc(v);
          if (!src || baselineVideoSrcs.has(src) || !/^(https:|blob:)/i.test(src)) continue;
          if (isVideoReady(v)) {
            foundVideoEl = v;
            break;
          }
          if (src === foundStableSrc) {
            if (Date.now() - foundStableAt >= 4000) {
              foundVideoEl = v;
              break;
            }
          } else {
            foundStableSrc = src;
            foundStableAt = Date.now();
          }
        }
        if (foundVideoEl) break;

        const generating = isGenerating();
        if (generating) {
          notGenSince = 0;
        } else if (!notGenSince) {
          notGenSince = Date.now();
        }

        // 读取最新回复与弹窗告警做错误分类
        const resps = getResponseContainers();
        const latestTexts = [];
        for (let i = Math.max(baselineRespCount, resps.length - 2); i < resps.length; i++) {
          const t = String(resps[i]?.textContent || "").trim();
          if (t && t.length < 800) latestTexts.push(t);
        }
        const alerts = queryAllDeep('[role="alert"], [role="status"]').filter((el) => isElementVisible(el) && !isInOwnPanel(el));
        for (const al of alerts) {
          const t = String(al?.textContent || "").trim();
          if (t && t.length < 400) latestTexts.push(t);
        }

        for (const txt of latestTexts) {
          const cls = classifyGeminiErrorText(txt);
          if (!cls) continue;
          if (cls.kind === "QUOTA_EXHAUSTED") {
            saveCooldownState(cls.resetAtMs, cls.reason);
            pushLog(`❄️ [${label}] 检测到额度上限，已标记冷却：${cls.reason}`, "warn");
            try { getBridge()?.sendOnline?.(); } catch (_) {}
            return {
              status: "failed",
              error_code: "QUOTA_EXHAUSTED",
              quota_exhausted: true,
              reset_at_ts: Math.floor(cls.resetAtMs / 1000),
              message: cls.reason,
            };
          }
          // 非额度类文本必须等停止生成并稳定 >= 3s 再判错，避免流式中间词误杀
          if (notGenSince && Date.now() - notGenSince >= 3000) {
            if (cls.kind === "MODERATION_BLOCKED") {
              pushLog(`⚠️ [${label}] 内容审核拦截（不冷却账号）：${cls.reason}`, "warn");
              return {
                status: "failed",
                error_code: "MODERATION_BLOCKED",
                moderation_blocked: true,
                message: cls.reason,
              };
            }
            if (cls.kind === "RETRYABLE_ERROR") {
              if (retryAttempt < maxRetries && !isDrainStopRequested) {
                pushLog(`🔄 [${label}] 临时错误 (${cls.reason})，8s 后自动重试 (${retryAttempt + 1}/${maxRetries})...`, "warn");
                await sleep(8000);
                return executeSingleTask(task, { statusHook, retryAttempt: retryAttempt + 1 });
              }
              return { status: "failed", error_code: "RETRYABLE_ERROR", message: cls.reason };
            }
          }
        }

        if (Date.now() - lastHeartbeat >= 10000) {
          lastHeartbeat = Date.now();
          const sec = Math.max(0, Math.round((Date.now() - sentAt) / 1000));
          emit({ task_id: task.task_id, status: "running", phase: "generating", elapsed_sec: sec, message: `Gemini 视频生成中 (${sec}s)...` });
        }
        await sleep(1000);
      }

      if (!foundVideoEl) {
        if (retryAttempt < maxRetries && !isDrainStopRequested) {
          pushLog(`🔄 [${label}] 等待视频超时，8s 后自动重试 (${retryAttempt + 1}/${maxRetries})...`, "warn");
          await sleep(8000);
          return executeSingleTask(task, { statusHook, retryAttempt: retryAttempt + 1 });
        }
        return {
          status: "failed",
          error_code: "TIMEOUT",
          message: `等待 Gemini 生成视频超时（${Math.round(waitTimeoutMs / 60000)} 分钟内未出现新视频）`,
        };
      }

      // 步骤 7：提取并直存目标路径 / 浏览器下载
      liveStatusText = `保存视频 (${label})`;
      updateFabBadge();
      emit({ task_id: task.task_id, status: "running", phase: "downloading", message: "视频已生成，正在提取并直存..." });
      try {
        const saved = await saveVideoResult(foundVideoEl, task, (m) => emit({ task_id: task.task_id, status: "running", phase: "downloading", message: m }));
        const mb = ((saved.file_size || 0) / (1024 * 1024)).toFixed(2);
        pushLog(`✅ [${label}] 视频已${saved.direct_saved ? "直存目标路径" : "保存"} (${mb} MB): ${saved.saved_path}`);
        return {
          status: "success",
          direct_saved: saved.direct_saved,
          saved_path: saved.saved_path,
          target_video_path: saved.saved_path,
          download_path: saved.saved_path,
          video_filename: saved.video_filename,
          file_size: saved.file_size,
          elapsed_sec: Math.round((Date.now() - sentAt) / 1000),
          message: `已完成并保存 (${mb} MB)`,
        };
      } catch (dlErr) {
        return { status: "failed", error_code: "VIDEO_EXTRACT_FAILED", message: `视频提取或保存失败: ${dlErr?.message || dlErr}` };
      }
    }

    async function runQueue(tasks, { batchId = "", isHosted = false, statusHook = null, startIndex = 0 } = {}) {
      if (runningPromise) return runningPromise;

      const runner = (async () => {
        isStopRequested = false;
        isDrainStopRequested = false;
        isPaused = false;
        currentTaskPhase = "idle";
        state.isRunning = true;
        getBridge()?.setKeepAwake?.(true);
        syncStopBtn();
        updateFabBadge();
        renderQueue();

        const results = [];
        let quotaExhausted = false;
        let quotaMeta = null;

        try {
          for (let idx = startIndex; idx < tasks.length; idx++) {
            state.currentIndex = idx;
            while (isPaused && !isStopRequested && !isDrainStopRequested) {
              liveStatusText = "已暂停";
              updateFabBadge();
              await sleep(400);
            }
            if (isStopRequested || isDrainStopRequested) break;
            const t = tasks[idx];
            if (!t || t.status === "success") continue;
            if (batchId && !t.batch_id) t.batch_id = batchId;

            if (settings.autoNewChat) {
              const spaOk = await startFreshChatForNextTask(() => isStopRequested);
              if (!spaOk && (getResponseContainers().length > 0 || /\/app\/[^/?#]+/i.test(String(location.pathname || "")))) {
                const pid = getBridge()?.getLaunchProfileId?.() || "";
                savePendingResume({
                  batchId,
                  isHosted,
                  currentIndex: idx,
                  tasks: tasks.map((x) => ({ ...x, _blob: undefined })),
                });
                saveLocalState();
                window.location.assign(pid ? `${GEMINI_APP_URL}#fc_pid=${encodeURIComponent(pid)}` : GEMINI_APP_URL);
                return { navigatedForNext: true, results };
              }
            }

            t.status = "running";
            t.message = "执行中...";
            upsertHistoryTask(t);
            saveLocalState();
            renderQueue();

            const res = await executeSingleTask(t, { statusHook });
            t.status = res.status;
            t.message = res.message || "";
            t.error_code = res.error_code || "";
            if (res.saved_path) t.saved_path = res.saved_path;
            upsertHistoryTask(t);
            saveLocalState();
            renderQueue();

            const payload = {
              task_id: t.task_id || "",
              segment_name: t.segment_name || t.name || "",
              target_video_path: res.saved_path || t.target_video_path || "",
              download_path: res.saved_path || t.download_path || t.target_video_path || "",
              ...res,
            };
            results.push(payload);
            try { statusHook?.(payload); } catch (_) {}

            if (res.quota_exhausted || res.error_code === "QUOTA_EXHAUSTED") {
              quotaExhausted = true;
              quotaMeta = res;
              break;
            }
            if (res.error_code === "NOT_LOGGED_IN") break;
            if (isStopRequested || isDrainStopRequested) break;
            if (idx + 1 < tasks.length) await sleep(1200);
          }
        } finally {
          const drainFlag = isDrainStopRequested;
          state.isRunning = false;
          isDrainStopRequested = false;
          currentTaskPhase = "idle";
          currentActiveTask = null;
          liveStatusText = quotaExhausted ? "额度耗尽(冷却)" : drainFlag ? "已收尾停止" : "空闲就绪";
          getBridge()?.setKeepAwake?.(isDesktopConnected() ? "passive" : false);
          runningPromise = null;
          saveLocalState();
          renderQueue();
          syncStopBtn();
          updateFabBadge();
          try { getBridge()?.sendOnline?.(); } catch (_) {}
        }

        return {
          navigatedForNext: false,
          stopped: isStopRequested,
          quota_exhausted: quotaExhausted,
          ...(quotaMeta
            ? {
                error_code: "QUOTA_EXHAUSTED",
                reset_at_ts: quotaMeta.reset_at_ts || 0,
                message: quotaMeta.message || "",
              }
            : {}),
          results,
        };
      })();

      runningPromise = runner;
      return runner;
    }

    function requestStop({ force = false } = {}) {
      const inFlight = Boolean(runningPromise && (currentTaskPhase === "generating" || currentTaskPhase === "downloading"));
      if (inFlight && !force && !isDrainStopRequested) {
        isDrainStopRequested = true;
        isPaused = false;
        liveStatusText = "收尾中(等完)";
        pushLog("⏳ [优雅停止] 已停发后续任务，等待当前视频完成保存（再点一次强停）", "warn");
        syncStopBtn();
        updateFabBadge();
        return { mode: "drain", phase: currentTaskPhase };
      }
      isStopRequested = true;
      isDrainStopRequested = false;
      isPaused = false;
      pushLog("⏹ 已停止当前 Gemini 视频任务", "warn");
      syncStopBtn();
      updateFabBadge();
      return { mode: "force", phase: currentTaskPhase };
    }

    async function manualDownloadLatestVideo() {
      if (manualDownloadBusy) return;
      manualDownloadBusy = true;
      try {
        const vids = listPageVideos().filter((v) => Boolean(getVideoSrc(v)));
        if (!vids.length) {
          showToast("⚠️ 当前页面未找到已生成的视频", 3500);
          return;
        }
        const meta = currentActiveTask || state.tasks[state.currentIndex] || readLastTaskMeta() || state.history[0] || {};
        showToast("⬇️ 正在提取最新 Gemini 视频并保存...", 3000);
        const res = await saveVideoResult(vids[vids.length - 1], meta);
        showToast(`✅ 已${res.direct_saved ? "直存" : "保存"}: ${res.video_filename}`, 4000);
        pushLog(`⬇️ [手动下载] 已保存 ${res.saved_path}`);
      } catch (err) {
        showToast(`❌ 手动下载失败: ${err?.message || err}`, 4000);
        pushLog(`❌ [手动下载] 失败: ${err?.message || err}`, "error");
      } finally {
        manualDownloadBusy = false;
      }
    }

    // ----------------------------------------------------
    // 7. 浮动 ⚡ 控制台 UI（可拖拽 + 单机 JSON/剪贴板导入 + 持久设置）
    // ----------------------------------------------------
    function syncStopBtn() {
      const btn = document.getElementById("fc-gemini-stop-btn");
      if (!btn) return;
      if (runningPromise && isDrainStopRequested) {
        btn.textContent = "⏳ 收尾中(强停)";
        btn.style.background = "#D97706";
      } else {
        btn.textContent = "⏹ 停止";
        btn.style.background = "#EF4444";
      }
    }

    function updateFabBadge() {
      const fab = document.getElementById("fc-gemini-fab");
      if (!fab) return;
      const dot = fab.querySelector(".fc-gem-dot");
      const lbl = fab.querySelector(".fc-gem-lbl");
      const cooling = isLocalCooldownActive();
      const b = getBridge();
      const probe = b && typeof b.probeGeminiPageState === "function" ? b.probeGeminiPageState(Boolean(runningPromise)) : { logged_in: true };

      let color = "#64748B";
      let text = "Gemini 单机";
      if (probe.logged_in === false) {
        color = "#EF4444";
        text = "Gemini 未登录";
      } else if (cooling) {
        color = "#0EA5E9";
        text = "Gemini 冷却中";
      } else if (runningPromise) {
        color = "#06B6D4";
        text = liveStatusText;
      } else if (isDesktopConnected()) {
        color = "#10B981";
        const iid = b?.getInstanceInfo?.()?.instance_id || "";
        text = `Gemini 已连${iid ? " · " + iid : ""}`;
      }
      if (dot) dot.style.background = color;
      if (lbl) lbl.textContent = text;

      const connEl = document.getElementById("fc-gemini-conn-badge");
      if (connEl) {
        connEl.textContent = `${isDesktopConnected() ? "🟢 已连桌面" : "⚪ 单机模式"} ｜ ${getStatusSnapshot().quota_text}`;
      }
    }

    function renderQueue() {
      const box = document.getElementById("fc-gemini-queue-list");
      if (!box) return;
      const items = state.tasks.length ? state.tasks : state.history.slice(0, 20);
      if (!items.length) {
        setSafeHTML(
          box,
          '<div style="color:#94A3B8;font-size:12px;padding:16px;text-align:center;">暂无任务（支持全局托管自动派发，或点「⚡ 导入 JSON」单机批量跑）</div>'
        );
        return;
      }
      const stMap = {
        pending: ["⏳ 待执行", "#64748B"],
        running: ["⚡ 生成中", "#0891B2"],
        success: ["✅ 已完成", "#10B981"],
        failed: ["❌ 失败", "#EF4444"],
        stopped: ["⏹ 已停", "#94A3B8"],
      };
      const html = items
        .map((t, i) => {
          const [stTxt, stCol] = stMap[t.status] || [t.status || "待执行", "#64748B"];
          const name = escHtml(t.segment_name || t.name || getTaskDisplayFilename(t));
          const ratio = normalizeAspectRatio(t.aspect_ratio, settings.defaultAspectRatio);
          const msg = escHtml(t.message || "");
          const retryBtn =
            t.status === "failed" || t.status === "stopped"
              ? `<button data-gem-retry="${i}" style="border:none;background:#ECFEFF;color:#0E7490;border-radius:4px;padding:2px 6px;font-size:11px;cursor:pointer;">重试</button>`
              : "";
          return `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;border-bottom:1px solid #F1F5F9;font-size:12px;">
              <div style="min-width:0;flex:1;">
                <div style="font-weight:600;color:#1E293B;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${i + 1}. ${name} <span style="font-weight:400;color:#64748B;">(${ratio})</span></div>
                ${msg ? `<div style="color:#64748B;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${msg}">${msg}</div>` : ""}
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
                <span style="color:${stCol};font-weight:600;font-size:11px;">${stTxt}</span>
                ${retryBtn}
              </div>
            </div>
          `;
        })
        .join("");
      setSafeHTML(box, html);
      box.querySelectorAll("[data-gem-retry]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = Number(btn.getAttribute("data-gem-retry"));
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
      const box = document.getElementById("fc-gemini-log-box");
      if (!box) return;
      const html = state.logs
        .slice(-60)
        .map((l) => {
          const col = l.level === "error" ? "#FCA5A5" : l.level === "warn" ? "#FCD34D" : "#E2E8F0";
          return `<div style="color:${col};line-height:1.45;word-break:break-all;">[${escHtml(l.ts)}] ${escHtml(l.msg)}</div>`;
        })
        .join("");
      setSafeHTML(box, html);
      box.scrollTop = box.scrollHeight;
    }

    function makeDraggable(handle, target) {
      let dragging = false;
      let moved = false;
      let sx = 0;
      let sy = 0;
      let startRight = 16;
      let startBottom = 84;
      handle.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        dragging = true;
        moved = false;
        sx = e.clientX;
        sy = e.clientY;
        const rect = target.getBoundingClientRect();
        startRight = Math.max(8, window.innerWidth - rect.right);
        startBottom = Math.max(8, window.innerHeight - rect.bottom);
        handle.setPointerCapture?.(e.pointerId);
      });
      handle.addEventListener("pointermove", (e) => {
        if (!dragging) return;
        const dx = e.clientX - sx;
        const dy = e.clientY - sy;
        if (Math.abs(dx) > 4 || Math.abs(dy) > 4) moved = true;
        if (!moved) return;
        const nextR = Math.max(8, Math.min(window.innerWidth - 120, startRight - dx));
        const nextB = Math.max(8, Math.min(window.innerHeight - 48, startBottom - dy));
        target.style.right = `${nextR}px`;
        target.style.bottom = `${nextB}px`;
      });
      handle.addEventListener("pointerup", () => {
        if (!dragging) return;
        dragging = false;
        if (moved) {
          try {
            localStorage.setItem(
              FAB_POS_KEY,
              JSON.stringify({ right: target.style.right, bottom: target.style.bottom })
            );
          } catch (_) {}
        }
        handle._fcDragged = moved;
      });
    }

    function mountUi() {
      if (!document.body || document.getElementById("fc-gemini-root")) {
        updateFabBadge();
        return;
      }
      const rootEl = document.createElement("div");
      rootEl.id = "fc-gemini-root";
      rootEl.style.cssText =
        "position:fixed;right:16px;bottom:84px;z-index:2147483641;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Microsoft YaHei',sans-serif;";
      try {
        const savedPos = JSON.parse(localStorage.getItem(FAB_POS_KEY) || "null");
        if (savedPos && savedPos.right && savedPos.bottom) {
          rootEl.style.right = String(savedPos.right);
          rootEl.style.bottom = String(savedPos.bottom);
        }
      } catch (_) {}

      setSafeHTML(
        rootEl,
        `
        <button id="fc-gemini-fab" title="展开/收起 FlowCue Gemini 视频控制台（可拖拽）" style="display:flex;align-items:center;gap:7px;padding:7px 13px;border-radius:999px;border:1px solid rgba(6,182,212,.55);background:rgba(15,23,42,.92);color:#F8FAFC;font-size:12px;font-weight:600;cursor:pointer;box-shadow:0 6px 20px rgba(8,145,178,.32);backdrop-filter:blur(8px);user-select:none;">
          <span style="font-size:13px;">⚡</span>
          <span class="fc-gem-dot" style="width:8px;height:8px;border-radius:50%;background:#64748B;display:inline-block;"></span>
          <span class="fc-gem-lbl">Gemini 就绪</span>
        </button>

        <div id="fc-gemini-panel" style="display:none;position:fixed;right:16px;bottom:128px;width:396px;max-height:78vh;background:#FFFFFF;border:1px solid #CBD5E1;border-radius:14px;box-shadow:0 16px 40px rgba(15,23,42,.24);overflow:hidden;flex-direction:column;">
          <div style="display:flex;align-items:center;justify-content:space-between;padding:10px 14px;background:linear-gradient(135deg,#0891B2,#4F46E5);color:#FFF;">
            <div>
              <div style="font-size:13px;font-weight:700;">💎 FlowCue Gemini 视频控制台 v${GEMINI_VIDEO_VERSION}</div>
              <div id="fc-gemini-conn-badge" style="font-size:11px;opacity:.92;margin-top:2px;">初始化中...</div>
            </div>
            <button id="fc-gemini-close-btn" style="border:none;background:rgba(255,255,255,.18);color:#FFF;width:24px;height:24px;border-radius:6px;cursor:pointer;font-size:13px;">✕</button>
          </div>

          <div style="display:flex;flex-wrap:wrap;gap:6px;padding:9px 12px;background:#F8FAFC;border-bottom:1px solid #E2E8F0;">
            <button id="fc-gemini-clip-run" style="border:none;background:#0891B2;color:#FFF;border-radius:6px;padding:5px 9px;font-size:11px;font-weight:600;cursor:pointer;">📋 剪贴板一键开跑</button>
            <button id="fc-gemini-import-btn" style="border:1px solid #CBD5E1;background:#FFF;color:#0E7490;border-radius:6px;padding:5px 8px;font-size:11px;font-weight:600;cursor:pointer;">⚡ 导入 JSON</button>
            <button id="fc-gemini-dir-btn" title="可选：单机模式批量匹配本地首帧图片目录" style="border:1px solid #CBD5E1;background:#FFF;color:#334155;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">📁 选图目录</button>
            <input id="fc-gemini-dir-input" type="file" webkitdirectory multiple style="display:none;" />
            <input id="fc-gemini-file-input" type="file" accept=".json,application/json" style="display:none;" />
            <button id="fc-gemini-start-btn" style="border:none;background:#10B981;color:#FFF;border-radius:6px;padding:5px 8px;font-size:11px;font-weight:600;cursor:pointer;">▶️ 开始</button>
            <button id="fc-gemini-pause-btn" style="border:1px solid #CBD5E1;background:#FFF;color:#334155;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">⏸️ 暂停</button>
            <button id="fc-gemini-stop-btn" style="border:none;background:#EF4444;color:#FFF;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">⏹ 停止</button>
            <button id="fc-gemini-manual-dl-btn" style="border:none;background:#0D9488;color:#FFF;border-radius:6px;padding:5px 9px;font-size:11px;font-weight:600;cursor:pointer;">⬇️ 手动下载并归位</button>
            <button id="fc-gemini-clear-cd" style="border:1px solid #CBD5E1;background:#FFF;color:#0284C7;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">❄️ 清冷却</button>
            <button id="fc-gemini-new-btn" style="border:1px solid #CBD5E1;background:#FFF;color:#4F46E5;border-radius:6px;padding:5px 8px;font-size:11px;cursor:pointer;">🆕 新对话</button>
          </div>

          <div id="fc-gemini-import-area" style="display:none;padding:8px 12px;background:#F1F5F9;border-bottom:1px solid #E2E8F0;">
            <textarea id="fc-gemini-import-txt" rows="4" placeholder="粘贴任务 JSON（支持数组 / {tasks} / {batches} / {projects}）..." style="width:100%;box-sizing:border-box;font-size:11px;border:1px solid #CBD5E1;border-radius:6px;padding:6px;resize:vertical;"></textarea>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-top:6px;">
              <button id="fc-gemini-import-file" style="border:1px solid #CBD5E1;background:#FFF;color:#334155;border-radius:5px;padding:3px 8px;font-size:11px;cursor:pointer;">选择 .json 文件</button>
              <div style="display:flex;gap:6px;">
                <button id="fc-gemini-import-cancel" style="border:1px solid #CBD5E1;background:#FFF;border-radius:5px;padding:3px 9px;font-size:11px;cursor:pointer;">取消</button>
                <button id="fc-gemini-import-ok" style="border:none;background:#0891B2;color:#FFF;border-radius:5px;padding:3px 10px;font-size:11px;font-weight:600;cursor:pointer;">确认导入</button>
              </div>
            </div>
          </div>

          <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;padding:6px 12px;font-size:11px;color:#475569;border-bottom:1px solid #F1F5F9;">
            <label style="display:flex;align-items:center;gap:3px;">
              画幅
              <select id="fc-gemini-sel-ratio" style="border:1px solid #CBD5E1;border-radius:4px;padding:1px 3px;font-size:11px;">
                <option value="9:16" ${settings.defaultAspectRatio === "9:16" ? "selected" : ""}>9:16 纵向</option>
                <option value="16:9" ${settings.defaultAspectRatio === "16:9" ? "selected" : ""}>16:9 横向</option>
              </select>
            </label>
            <label style="display:flex;align-items:center;gap:3px;cursor:pointer;">
              <input id="fc-gemini-chk-fmt" type="checkbox" ${settings.ensureVideoFormat ? "checked" : ""}> 视频模式
            </label>
            <label style="display:flex;align-items:center;gap:3px;cursor:pointer;">
              <input id="fc-gemini-chk-new" type="checkbox" ${settings.autoNewChat ? "checked" : ""}> 每条新对话
            </label>
            <label style="display:flex;align-items:center;gap:2px;">
              超时<input id="fc-gemini-inp-timeout" type="number" min="3" max="20" value="${settings.waitTimeoutMin}" style="width:34px;border:1px solid #CBD5E1;border-radius:4px;padding:1px 2px;font-size:11px;">分
            </label>
            <label style="display:flex;align-items:center;gap:2px;">
              重试<input id="fc-gemini-inp-retry" type="number" min="0" max="5" value="${settings.retryOnTempError}" style="width:30px;border:1px solid #CBD5E1;border-radius:4px;padding:1px 2px;font-size:11px;">次
            </label>
            <button id="fc-gemini-clear-q" style="border:none;background:transparent;color:#94A3B8;font-size:11px;cursor:pointer;">清空</button>
          </div>

          <div id="fc-gemini-queue-list" style="max-height:210px;overflow-y:auto;background:#FFF;"></div>
          <div id="fc-gemini-log-box" style="height:125px;overflow-y:auto;background:#0F172A;padding:7px 10px;font-family:Consolas,monospace;font-size:11px;"></div>
        </div>
        `
      );
      document.body.appendChild(rootEl);

      const fab = document.getElementById("fc-gemini-fab");
      const panel = document.getElementById("fc-gemini-panel");
      makeDraggable(fab, rootEl);

      fab.addEventListener("click", () => {
        if (fab._fcDragged) {
          fab._fcDragged = false;
          return;
        }
        const show = panel.style.display === "none";
        panel.style.display = show ? "flex" : "none";
        if (show) {
          renderQueue();
          renderLogs();
          updateFabBadge();
        }
      });
      document.getElementById("fc-gemini-close-btn").addEventListener("click", () => {
        panel.style.display = "none";
      });

      document.getElementById("fc-gemini-clip-run").addEventListener("click", async () => {
        try {
          const txt = await navigator.clipboard.readText();
          const imported = parseImportedJsonText(txt, settings.defaultAspectRatio);
          state.tasks = imported;
          state.currentIndex = 0;
          saveLocalState();
          renderQueue();
          showToast(`✅ 已导入 ${imported.length} 条任务，立即开跑！`);
          runQueue(state.tasks, { isHosted: false });
        } catch (e) {
          showToast(`❌ 剪贴板导入失败: ${e?.message || e}`, 4000);
        }
      });

      const importArea = document.getElementById("fc-gemini-import-area");
      document.getElementById("fc-gemini-import-btn").addEventListener("click", () => {
        importArea.style.display = importArea.style.display === "none" ? "block" : "none";
      });
      document.getElementById("fc-gemini-import-cancel").addEventListener("click", () => {
        importArea.style.display = "none";
      });
      document.getElementById("fc-gemini-import-ok").addEventListener("click", () => {
        try {
          const txt = document.getElementById("fc-gemini-import-txt").value;
          const imported = parseImportedJsonText(txt, settings.defaultAspectRatio);
          state.tasks = imported;
          state.currentIndex = 0;
          saveLocalState();
          renderQueue();
          importArea.style.display = "none";
          showToast(`✅ 已导入 ${imported.length} 条任务`);
        } catch (e) {
          showToast(`❌ JSON 解析失败: ${e?.message || e}`, 4000);
        }
      });
      const jsonFileInp = document.getElementById("fc-gemini-file-input");
      document.getElementById("fc-gemini-import-file").addEventListener("click", () => jsonFileInp.click());
      jsonFileInp.addEventListener("change", async () => {
        const f = jsonFileInp.files && jsonFileInp.files[0];
        if (!f) return;
        try {
          const txt = await f.text();
          const imported = parseImportedJsonText(txt, settings.defaultAspectRatio);
          state.tasks = imported;
          state.currentIndex = 0;
          saveLocalState();
          renderQueue();
          importArea.style.display = "none";
          showToast(`✅ 已从文件导入 ${imported.length} 条任务`);
        } catch (e) {
          showToast(`❌ JSON 文件解析失败: ${e?.message || e}`, 4000);
        } finally {
          jsonFileInp.value = "";
        }
      });

      const dirInp = document.getElementById("fc-gemini-dir-input");
      document.getElementById("fc-gemini-dir-btn").addEventListener("click", () => dirInp.click());
      dirInp.addEventListener("change", () => {
        let added = 0;
        for (const f of Array.from(dirInp.files || [])) {
          if (/\.(png|jpe?g|webp|bmp)$/i.test(f.name)) {
            localImageMap.set(f.name.toLowerCase(), f);
            added++;
          }
        }
        showToast(`📁 已缓存 ${added} 张本地参考图`);
        pushLog(`📁 已载入本地目录图片 ${added} 张`);
        dirInp.value = "";
      });

      document.getElementById("fc-gemini-start-btn").addEventListener("click", () => {
        if (runningPromise) {
          if (isPaused) {
            isPaused = false;
            showToast("▶️ 已继续执行");
          }
          return;
        }
        if (!state.tasks.length) {
          showToast("请先导入任务或由桌面软件派发");
          return;
        }
        runQueue(state.tasks, { isHosted: false });
      });
      document.getElementById("fc-gemini-pause-btn").addEventListener("click", () => {
        isPaused = !isPaused;
        showToast(isPaused ? "⏸️ 已暂停（当前条完成后生效）" : "▶️ 已继续");
      });
      document.getElementById("fc-gemini-stop-btn").addEventListener("click", () => requestStop({ force: false }));
      document.getElementById("fc-gemini-manual-dl-btn").addEventListener("click", () => manualDownloadLatestVideo());
      document.getElementById("fc-gemini-clear-cd").addEventListener("click", () => {
        clearCooldownState();
        pushLog("🔓 已手动清除本地 Gemini 冷却标记");
        getBridge()?.sendOnline?.();
        showToast("🔓 已清除冷却标记");
      });
      document.getElementById("fc-gemini-new-btn").addEventListener("click", () => startFreshChatForNextTask(null));
      document.getElementById("fc-gemini-clear-q").addEventListener("click", () => {
        if (runningPromise) {
          showToast("运行中无法清空队列");
          return;
        }
        state.tasks = [];
        state.currentIndex = 0;
        saveLocalState();
        renderQueue();
      });
      document.getElementById("fc-gemini-sel-ratio").addEventListener("change", (ev) => {
        settings.defaultAspectRatio = normalizeAspectRatio(ev.target.value, "9:16");
        saveSettings();
        pushLog(`📐 默认画幅已保存为 ${settings.defaultAspectRatio}`);
      });
      document.getElementById("fc-gemini-chk-fmt").addEventListener("change", (ev) => {
        settings.ensureVideoFormat = Boolean(ev.target.checked);
        saveSettings();
      });
      document.getElementById("fc-gemini-chk-new").addEventListener("change", (ev) => {
        settings.autoNewChat = Boolean(ev.target.checked);
        saveSettings();
      });
      document.getElementById("fc-gemini-inp-timeout").addEventListener("change", (ev) => {
        settings.waitTimeoutMin = Math.max(3, Math.min(20, Number(ev.target.value) || 8));
        saveSettings();
      });
      document.getElementById("fc-gemini-inp-retry").addEventListener("change", (ev) => {
        const v = Number(ev.target.value);
        settings.retryOnTempError = isNaN(v) ? 2 : Math.max(0, Math.min(5, Math.round(v)));
        saveSettings();
      });

      renderQueue();
      renderLogs();
      syncStopBtn();
      updateFabBadge();
    }

    // ----------------------------------------------------
    // 8. 注册到 gemini-music-ui.js 唯一 WebSocket 桥接
    // ----------------------------------------------------
    async function dispatchHostedRun(tasks, batchId) {
      const clientId = getBridge()?.getClientId?.() || "";
      const outcome = await runQueue(tasks, {
        batchId,
        isHosted: true,
        statusHook: (st) => {
          if (isDesktopConnected()) {
            sendWs({ type: "hosted_task_status", platform: "gemini", batch_id: batchId, client_id: clientId, ...st });
          }
        },
      });
      if (outcome && outcome.navigatedForNext) return;
      const notLoggedItem = (outcome?.results || []).find(
        (r) => r && (r.error_code === "NOT_LOGGED_IN" || r.logged_in === false)
      );
      if (notLoggedItem || outcome?.quota_exhausted) {
        getBridge()?.sendOnline?.();
      }
      sendWs({
        type: "hosted_batch_finished",
        platform: "gemini",
        batch_id: batchId,
        client_id: clientId,
        ...(notLoggedItem
          ? { error_code: "NOT_LOGGED_IN", logged_in: false, login_reason: notLoggedItem.message || "" }
          : {}),
        ...(outcome || {}),
      });
    }

    const videoHandler = {
      isBusy: () => Boolean(runningPromise),
      getStatusSnapshot,
      onConnected() {
        updateFabBadge();
      },
      onDisconnected() {
        updateFabBadge();
      },
      onStopTasks(msg) {
        return requestStop({ force: Boolean(msg?.params?.force) });
      },
      async handleMessage(msg) {
        const action = msg.action || msg.type;
        const clientId = getBridge()?.getClientId?.() || "";

        if (action === "read_local_image_response" && msg.request_id && pendingReads.has(msg.request_id)) {
          pendingReads.get(msg.request_id)?.(msg);
          return;
        }
        if (action === "flow_video_chunk_response" && msg.request_id && pendingChunks.has(msg.request_id)) {
          pendingChunks.get(msg.request_id)?.(msg);
          return;
        }
        if (action === "clear_cooldown") {
          clearCooldownState();
          getBridge()?.sendOnline?.();
          sendWs({ action: "clear_cooldown_response", request_id: msg.request_id || "", success: true, client_id: clientId });
          return;
        }
        if (action === "clear_tasks") {
          if (!runningPromise) {
            state.tasks = [];
            saveLocalState();
            renderQueue();
          }
          sendWs({ action: "clear_tasks_response", request_id: msg.request_id || "", success: !runningPromise, client_id: clientId });
          return;
        }
        if (action === "run_tasks" || action === "execute_tasks") {
          const p = action === "execute_tasks" ? msg : msg.params || {};
          const batchId = String(p.batch_id || msg.batch_id || "");
          const b = getBridge();
          const probe = b && typeof b.probeGeminiPageState === "function" ? b.probeGeminiPageState(Boolean(runningPromise)) : { logged_in: true };
          if (probe.logged_in === false) {
            b?.sendOnline?.();
            sendWs({
              action: "run_tasks_response",
              request_id: msg.request_id || "",
              success: false,
              error: `Gemini 页面未登录（${probe.login_reason || "请先登录"}）`,
              error_code: "NOT_LOGGED_IN",
              logged_in: false,
              login_reason: probe.login_reason || "Gemini 页面未登录",
              client_id: clientId,
              data: { batch_id: batchId, error_code: "NOT_LOGGED_IN", logged_in: false },
            });
            return;
          }
          if (runningPromise) {
            sendWs({
              action: "run_tasks_response",
              request_id: msg.request_id || "",
              success: false,
              error: "Gemini 视频模块正在执行上一条任务",
              client_id: clientId,
              data: { batch_id: batchId },
            });
            return;
          }
          const incoming = Array.isArray(p.tasks) ? p.tasks : [];
          if (!incoming.length) {
            sendWs({
              action: "run_tasks_response",
              request_id: msg.request_id || "",
              success: false,
              error: "任务列表为空",
              client_id: clientId,
              data: { batch_id: batchId },
            });
            return;
          }
          state.tasks = incoming.map((t) => ({ ...t, status: "pending", message: "" }));
          state.currentIndex = 0;
          state.tasks.forEach((t) => upsertHistoryTask(t));
          saveLocalState();
          renderQueue();
          updateFabBadge();
          pushLog(`📥 收到桌面端 Gemini 托管任务 ${incoming.length} 条（批次 ${batchId}）`);
          if (msg.request_id) {
            sendWs({
              action: "run_tasks_response",
              request_id: msg.request_id,
              success: true,
              client_id: clientId,
              data: { batch_id: batchId, count: incoming.length },
            });
          }
          getBridge()?.setKeepAwake?.(true);
          dispatchHostedRun(state.tasks, batchId);
        }
      },
    };

    loadLocalState();

    const tryRegister = () => {
      const b = getBridge();
      if (b && typeof b.registerVideoHandler === "function") {
        b.registerVideoHandler(videoHandler);
        return true;
      }
      return false;
    };
    if (!tryRegister()) {
      let tries = 0;
      const t = setInterval(() => {
        tries++;
        if (tryRegister() || tries > 40) clearInterval(t);
      }, 100);
    }

    const boot = () => {
      mountUi();
      const resume = consumePendingResume();
      if (resume && Array.isArray(resume.tasks) && resume.tasks.length) {
        state.tasks = resume.tasks;
        state.currentIndex = Number(resume.currentIndex || 0);
        renderQueue();
        pushLog(`🔄 刷新后自动恢复队列（第 ${state.currentIndex + 1}/${state.tasks.length} 条）...`);
        setTimeout(() => {
          if (resume.isHosted) dispatchHostedRun(state.tasks, resume.batchId || "");
          else runQueue(state.tasks, { batchId: resume.batchId || "", isHosted: false, startIndex: state.currentIndex });
        }, 1200);
      }
    };

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", boot);
    } else {
      boot();
    }
    setInterval(updateFabBadge, 5000);
  }

  const exportedApi = {
    GEMINI_VIDEO_VERSION,
    GEMINI_APP_URL,
    MIN_REAL_VIDEO_BLOB_BYTES,
    normalizeAspectRatio,
    parseImportedJsonText,
    classifyGeminiErrorText,
    queryAllDeep,
    isInSidebar,
    findPromptInput,
    findComposerRoot,
    findPlusButton,
    listVisibleMenuPanels,
    isVideoModeSelected,
    ensureVideoModeSelected,
    ensureAspectRatioSelected,
    ensureVideoFormatSelected,
    findSendButton,
  };

  if (isBrowser) {
    window.__FlowCueGeminiVideo = exportedApi;
    initGeminiVideoAgent();
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exportedApi;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
